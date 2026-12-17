"""W5 索引/评分"写前读盘合并"测试。

同一部小说可能被两个 `MemoryManager` 实例同时写（后台生成线程 + UI 线程，
或两个进程先后保存）。旧实现是**整份覆盖**：

- 后台刚给第 12 章写了 40 个关键词，UI 线程手里的旧索引一落盘，第 12 章就搜不到了；
- 检索强化累计的 `references` 被旧快照写回成一个更小的数，"越常召回越优先"失灵。

W5 改成"读盘 → 三路合并（dict 递归 / 带 id 的 list 按 id / 数字取 max）→ 原子写回"，
并用按文件粒度的进程内锁把「读-合并-写」串起来。本文件按"工具函数 → 单文件合并 → 并发"组织。
"""

from __future__ import annotations

import gc
import json
import threading
from pathlib import Path

import app.memory_manager as mm_mod
from app.memory_manager import MemoryManager, _index_lock_for, merge_index_maps, read_index_json


class TestReadIndexJson:
    def test_missing_file_returns_none(self, tmp_path):
        assert read_index_json(tmp_path / "没有这个文件.json") is None

    def test_corrupt_json_returns_none(self, tmp_path):
        target = tmp_path / "bad.json"
        target.write_text("{坏", encoding="utf-8")
        assert read_index_json(target) is None

    def test_non_dict_json_returns_none(self, tmp_path):
        target = tmp_path / "list.json"
        target.write_text("[1, 2]", encoding="utf-8")
        assert read_index_json(target) is None

    def test_non_utf8_bytes_return_none(self, tmp_path):
        target = tmp_path / "binary.json"
        target.write_bytes(b"\xff\xfe\x00\x01")
        assert read_index_json(target) is None

    def test_directory_returns_none(self, tmp_path):
        assert read_index_json(tmp_path) is None

    def test_valid_dict_is_returned(self, tmp_path):
        target = tmp_path / "ok.json"
        target.write_text(json.dumps({"林风": ["chapter_00001"]}), encoding="utf-8")
        assert read_index_json(target) == {"林风": ["chapter_00001"]}


class TestMergeIndexMaps:
    """三路合并规则：dict 递归 / 带 id 的 list 按 id / 数字 max / 其它本地优先。"""

    def test_dicts_merge_recursively(self):
        local = {"a": {"x": 1}, "b": 2}
        remote = {"a": {"y": 3}, "c": 4}
        assert merge_index_maps(local, remote) == {"a": {"x": 1, "y": 3}, "b": 2, "c": 4}

    def test_remote_only_keys_are_kept(self):
        assert merge_index_maps({"新": 1}, {"旧": 2}) == {"旧": 2, "新": 1}

    def test_local_scalar_wins_over_remote_scalar(self):
        assert merge_index_maps({"k": "new"}, {"k": "old"}) == {"k": "new"}

    def test_numbers_take_max(self):
        assert merge_index_maps(3, 5) == 5
        assert merge_index_maps(5, 3) == 5
        assert merge_index_maps(2, 2.5) == 2.5

    def test_bool_is_not_treated_as_number(self):
        assert merge_index_maps(True, 5) is True
        assert merge_index_maps(5, True) == 5

    def test_non_mapping_local_is_returned_as_is(self):
        assert merge_index_maps([1, 2], {"a": 1}) == [1, 2]
        assert merge_index_maps("x", 1) == "x"

    def test_non_list_remote_returns_local(self):
        assert merge_index_maps([1], {"a": 1}) == [1]

    def test_keys_are_stringified(self):
        assert merge_index_maps({1: "a"}, {"1": "b"}) == {"1": "a"}


class TestMergeLists:
    def test_id_lists_merge_by_id_remote_order_first(self):
        local = [{"id": "b", "refs": 2}, {"id": "c", "v": 1}]
        remote = [{"id": "a", "v": 0}, {"id": "b", "refs": 5, "extra": 1}]
        merged = merge_index_maps(local, remote)
        assert merged == [
            {"id": "a", "v": 0},
            {"id": "b", "refs": 5, "extra": 1},
            {"id": "c", "v": 1},
        ]

    def test_plain_lists_union_preserving_order(self):
        assert merge_index_maps(["x", "y"], ["y", "z"]) == ["y", "z", "x"]

    def test_empty_lists(self):
        assert merge_index_maps([], []) == []
        assert merge_index_maps([], [{"id": "a"}]) == [{"id": "a"}]
        assert merge_index_maps([{"id": "a"}], []) == [{"id": "a"}]

    def test_mixed_lists_fall_back_to_union(self):
        assert merge_index_maps([{"id": "a"}], [{"x": 1}]) == [{"x": 1}, {"id": "a"}]

    def test_merged_items_are_copies(self):
        local = [{"id": "a", "v": 1}]
        merged = merge_index_maps(local, [{"id": "a", "v": 1}])
        merged[0]["v"] = 9
        assert local[0]["v"] == 1, "合并结果不该与本地列表共享字典"


class TestIndexLock:
    def test_same_path_returns_same_lock(self, tmp_path):
        target = tmp_path / "index.json"
        assert _index_lock_for(target) is _index_lock_for(target)

    def test_different_paths_get_different_locks(self, tmp_path):
        assert _index_lock_for(tmp_path / "a.json") is not _index_lock_for(tmp_path / "b.json")

    def test_resolve_failure_falls_back_to_raw_path(self, tmp_path, monkeypatch):
        def _boom(self):
            raise OSError("路径解析失败")

        monkeypatch.setattr(Path, "resolve", _boom)
        target = tmp_path / "weird.json"
        lock = _index_lock_for(target)
        assert lock is not None
        assert _index_lock_for(target) is lock


class TestInvertedIndexMergeOnSave:
    def test_keeps_disk_entries_and_syncs_memory(self, tmp_path):
        mm = MemoryManager(tmp_path)
        mm.inverted_index_file.write_text(json.dumps({"旧词": ["chapter_00001"]}), encoding="utf-8")
        mm._inverted_index = {"新词": ["chapter_00002"]}

        mm._save_inverted_index()

        on_disk = json.loads(mm.inverted_index_file.read_text(encoding="utf-8"))
        assert on_disk == {"旧词": ["chapter_00001"], "新词": ["chapter_00002"]}
        assert mm._inverted_index == on_disk, "内存视图应同步磁盘上别处写入的关键词"

    def test_same_keyword_lists_are_unioned(self, tmp_path):
        mm = MemoryManager(tmp_path)
        mm.inverted_index_file.write_text(json.dumps({"雨夜": ["chapter_00001"]}), encoding="utf-8")
        mm._inverted_index = {"雨夜": ["chapter_00002"]}

        mm._save_inverted_index()

        on_disk = json.loads(mm.inverted_index_file.read_text(encoding="utf-8"))
        assert on_disk == {"雨夜": ["chapter_00001", "chapter_00002"]}

    def test_duplicate_doc_id_not_repeated(self, tmp_path):
        mm = MemoryManager(tmp_path)
        mm.inverted_index_file.write_text(json.dumps({"雨夜": ["chapter_00001"]}), encoding="utf-8")
        mm._inverted_index = {"雨夜": ["chapter_00001", "chapter_00002"]}

        mm._save_inverted_index()

        on_disk = json.loads(mm.inverted_index_file.read_text(encoding="utf-8"))
        assert on_disk == {"雨夜": ["chapter_00001", "chapter_00002"]}

    def test_corrupt_disk_is_replaced(self, tmp_path):
        mm = MemoryManager(tmp_path)
        mm.inverted_index_file.write_text("{坏", encoding="utf-8")
        mm._inverted_index = {"新词": ["chapter_00002"]}

        mm._save_inverted_index()

        assert json.loads(mm.inverted_index_file.read_text(encoding="utf-8")) == {"新词": ["chapter_00002"]}

    def test_non_dict_disk_is_replaced(self, tmp_path):
        mm = MemoryManager(tmp_path)
        mm.inverted_index_file.write_text("[1, 2]", encoding="utf-8")
        mm._inverted_index = {"新词": ["chapter_00002"]}

        mm._save_inverted_index()

        assert json.loads(mm.inverted_index_file.read_text(encoding="utf-8")) == {"新词": ["chapter_00002"]}

    def test_merge_failure_falls_back_to_local(self, tmp_path, monkeypatch):
        mm = MemoryManager(tmp_path)
        mm.inverted_index_file.write_text(json.dumps({"旧词": ["chapter_00001"]}), encoding="utf-8")
        mm._inverted_index = {"新词": ["chapter_00002"]}
        monkeypatch.setattr(mm_mod, "merge_index_maps", lambda *_a: (_ for _ in ()).throw(RuntimeError("合并炸了")))

        mm._save_inverted_index()

        assert json.loads(mm.inverted_index_file.read_text(encoding="utf-8")) == {"新词": ["chapter_00002"]}

    def test_load_failed_skips_merge(self, tmp_path):
        mm = MemoryManager(tmp_path)
        mm.inverted_index_file.write_text(json.dumps({"旧词": ["chapter_00001"]}), encoding="utf-8")
        mm._inverted_index = {"新词": ["chapter_00002"]}
        mm._inverted_index_load_failed = True

        mm._save_inverted_index()

        assert json.loads(mm.inverted_index_file.read_text(encoding="utf-8")) == {"新词": ["chapter_00002"]}


class TestScoresMergeOnSave:
    def test_disk_only_entries_kept_and_numbers_maxed(self, tmp_path):
        mm = MemoryManager(tmp_path)
        mm.scores_file.write_text(
            json.dumps(
                {
                    "chapter_00001": {"references": 5, "importance": 9},
                    "chapter_00002": {"references": 1},
                }
            ),
            encoding="utf-8",
        )
        mm._scores = {
            "chapter_00001": {"references": 2, "importance": 3},
            "chapter_00003": {"references": 1},
        }

        mm._save_scores()

        on_disk = json.loads(mm.scores_file.read_text(encoding="utf-8"))
        assert on_disk["chapter_00001"] == {"references": 5, "importance": 9}
        assert on_disk["chapter_00002"] == {"references": 1}
        assert on_disk["chapter_00003"] == {"references": 1}
        assert mm._scores["chapter_00002"] == {"references": 1}, "内存视图应包含磁盘上的旧条目"
        assert mm._scores["chapter_00001"]["references"] == 5

    def test_corrupt_disk_is_replaced(self, tmp_path):
        mm = MemoryManager(tmp_path)
        mm.scores_file.write_text("{坏", encoding="utf-8")
        mm._scores = {"chapter_00001": {"references": 1}}

        mm._save_scores()

        assert json.loads(mm.scores_file.read_text(encoding="utf-8")) == {"chapter_00001": {"references": 1}}

    def test_merge_failure_falls_back_to_local(self, tmp_path, monkeypatch):
        mm = MemoryManager(tmp_path)
        mm.scores_file.write_text(json.dumps({"旧": {"references": 9}}), encoding="utf-8")
        mm._scores = {"新": {"references": 1}}
        monkeypatch.setattr(mm_mod, "merge_index_maps", lambda *_a: (_ for _ in ()).throw(RuntimeError("合并炸了")))

        mm._save_scores()

        assert json.loads(mm.scores_file.read_text(encoding="utf-8")) == {"新": {"references": 1}}
        assert mm._scores == {"新": {"references": 1}}


class TestTwoInstanceSafety:
    def test_two_instances_do_not_clobber_each_other(self, tmp_path):
        first = MemoryManager(tmp_path)
        second = MemoryManager(tmp_path)

        first._inverted_index = {"甲": ["chapter_00001"]}
        first._save_inverted_index()
        second._inverted_index = {"乙": ["chapter_00002"]}
        second._save_inverted_index()

        on_disk = json.loads(second.inverted_index_file.read_text(encoding="utf-8"))
        assert on_disk == {"甲": ["chapter_00001"], "乙": ["chapter_00002"]}
        assert "甲" in second._inverted_index, "后写者应能看到先写者的关键词（检索不用等重启）"

    def test_two_instances_scores_accumulate(self, tmp_path):
        first = MemoryManager(tmp_path)
        second = MemoryManager(tmp_path)

        first._scores = {"chapter_00001": {"references": 1, "importance": 5}}
        first._save_scores()
        second._scores = {"chapter_00002": {"references": 1, "importance": 5}}
        second._save_scores()

        on_disk = json.loads(second.scores_file.read_text(encoding="utf-8"))
        assert set(on_disk) == {"chapter_00001", "chapter_00002"}

    def test_concurrent_saves_keep_every_key(self, tmp_path):
        # Windows 实测：前面的 Tk 等用例留下的循环垃圾若恰好在工作线程里触发 GC，
        # CPython 可能在 json.dumps 中发生原生崩溃（0x80000003）。起线程前在主线程
        # 先回收干净，避免把主线程对象的析构拖进并发工作线程。
        gc.collect()
        managers = [MemoryManager(tmp_path) for _ in range(8)]
        errors: list[BaseException] = []

        def worker(idx: int) -> None:
            try:
                manager = managers[idx]
                for _ in range(5):
                    manager._inverted_index = {f"词{idx}": [f"doc{idx}"]}
                    manager._save_inverted_index()
                    manager._scores = {f"doc{idx}": {"references": 1}}
                    manager._save_scores()
            except BaseException as exc:  # noqa: BLE001 - 线程里的异常要带回主线程断言
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(idx,)) for idx in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        assert not errors, f"并发写盘抛异常：{errors}"
        index_on_disk = json.loads(managers[0].inverted_index_file.read_text(encoding="utf-8"))
        scores_on_disk = json.loads(managers[0].scores_file.read_text(encoding="utf-8"))
        assert set(index_on_disk) == {f"词{idx}" for idx in range(8)}
        assert set(scores_on_disk) == {f"doc{idx}" for idx in range(8)}
