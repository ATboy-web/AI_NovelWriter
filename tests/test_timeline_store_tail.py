"""`timeline_store` 最后 27 行：损坏跳过、同步失败、追踪构建容错。

## 这批判据的后果

它是"时间线"的唯一数据入口。坏法都指向同一个结果：**面板上一片空白但没有任何提示**。

| 分支 | 错了会怎样 |
|---|---|
| 分页/世界线损坏时 `continue` | 一条坏文件让整条时间线读不出来 |
| `sync` 写盘失败要如实标记 | 面板显示"已同步"，实际磁盘上还是旧内容 |
| `merge_events` 跳过畸形手工行 | 手工补的一条坏记录让整次合并崩掉 |
| `character_tracks` 跳过非 dict | 角色活动文件被手改坏后，追踪页全空 |
| `lineage_chronicle` 父代读不出要跳过 | 父代损坏时子代时间线也打不开 |

## ⚠️ 按实测行为写

`SyncResult.describe()` 只在**写入后**给详细信息；未写入时只说原因。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app import timeline_store as ts


@pytest.fixture
def store(tmp_path) -> ts.TimelineStore:
    book = tmp_path / "book"
    (book / "timeline").mkdir(parents=True)
    return ts.TimelineStore(novel_dir=book)


class TestSyncResultShape:
    def test_as_dict_keys(self):
        result = ts.SyncResult(world_line="main.json", total=3, added=1)

        data = result.as_dict()

        for key in ("world_line", "total", "added"):
            assert key in data

    def test_describe_unwritten(self):
        """未写入时只给原因 —— 不能让人误以为"同步了但没变化"。"""
        result = ts.SyncResult(world_line="main.json", written=False, reason="无新事件")

        text = result.describe()

        assert "未写入" in text
        assert "无新事件" in text

    def test_describe_unwritten_without_reason(self):
        result = ts.SyncResult(world_line="main.json", written=False)

        assert "无变化" in result.describe()

    def test_describe_written(self):
        result = ts.SyncResult(world_line="main.json", written=True, total=10, added=3, kept_manual=2, dropped=1)

        text = result.describe()

        assert "事件共 10 条" in text
        assert "新增 3" in text
        assert "保留手工 2" in text
        assert "移除失联 1" in text


class TestScanDirTolerance:
    def test_none_dir(self):
        """`None` 目录返回空（不抛）—— 作品未打开时就该什么都没。"""
        assert ts.TimelineStore._scan_dir(None) == ((), [])

    def test_subdirectory_skipped(self, tmp_path):
        """名字匹配前后缀但是**目录** ⇒ 跳过（283 行）。

        ❗ 目录必须叫 `xxx.json`：直接叫 `sub` 会被前面的 suffix 过滤挡掉，
        根本走不到 `is_file()` 那一行（用例会假绿）。
        """
        (tmp_path / "dir.json").mkdir()
        (tmp_path / "a.json").write_text("{}", encoding="utf-8")

        sig, files = ts.TimelineStore._scan_dir(tmp_path)

        assert [f.name for f in files] == ["a.json"]
        assert len(sig) == 1

    def test_prefix_and_suffix_filter(self, tmp_path):
        (tmp_path / "page_1.json").write_text("{}", encoding="utf-8")
        (tmp_path / "page_2.txt").write_text("x", encoding="utf-8")
        (tmp_path / "other.json").write_text("{}", encoding="utf-8")

        _sig, files = ts.TimelineStore._scan_dir(tmp_path, prefix="page_", suffix=".json")

        assert [f.name for f in files] == ["page_1.json"]

    def test_stat_oserror_skipped(self, tmp_path, monkeypatch):
        """`entry.stat()` 抛 OSError ⇒ 跳过那一条（285-286），其余照常。"""
        (tmp_path / "a.json").write_text("{}", encoding="utf-8")
        (tmp_path / "b.json").write_text("{}", encoding="utf-8")

        real_scandir = ts.os.scandir

        class BadEntry:
            name = "b.json"

            def is_file(self):
                return True

            def stat(self):
                raise OSError("文件被占用")

        class Wrapper:
            def __init__(self, path):
                self._real = real_scandir(path)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self._real.close()
                return False

            def __iter__(self):
                for entry in self._real:
                    if entry.name == "b.json":
                        yield BadEntry()
                    else:
                        yield entry

        monkeypatch.setattr(ts.os, "scandir", lambda path: Wrapper(path))

        _sig, files = ts.TimelineStore._scan_dir(tmp_path)

        assert [f.name for f in files] == ["a.json"], "坏文件的 stat 没有跳过"

    def test_scandir_oserror_returns_empty(self, tmp_path, monkeypatch):
        """整个目录读不了 ⇒ 返回空（不是抛）。"""
        monkeypatch.setattr(ts.os, "scandir", lambda _p: (_ for _ in ()).throw(OSError("权限不足")))

        assert ts.TimelineStore._scan_dir(tmp_path) == ((), [])


class TestParsePagesTolerance:
    def _write(self, path: Path, payload: Any) -> Path:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_non_list_payload_skipped(self, store, tmp_path):
        """分页文件是 dict 而不是 list ⇒ 跳过（346）。"""
        page = self._write(tmp_path / "page_1.json", {"events": []})

        assert store._parse_pages([page]) == []

    def test_non_dict_record_skipped(self, store, tmp_path):
        page = self._write(tmp_path / "page_2.json", ["不是字典", {"chapter": 1, "event": "甲"}])

        events = store._parse_pages([page])

        assert len(events) == 1
        assert events[0].event == "甲"

    def test_invalid_record_skipped(self, store, tmp_path):
        """`from_record` 抛 TypeError/ValueError ⇒ 跳过那一条（352-353）。"""
        page = self._write(tmp_path / "page_3.json", [{"chapter": "不是数字", "event": "乙"}])

        assert store._parse_pages([page]) == []

    def test_sorted_by_chapter_then_time(self, store, tmp_path):
        page = self._write(
            tmp_path / "page_4.json",
            [
                {"chapter": 3, "event": "丙", "timestamp": "2026-01-01"},
                {"chapter": 1, "event": "甲", "timestamp": "2026-01-02"},
                {"chapter": 1, "event": "乙", "timestamp": "2026-01-01"},
            ],
        )

        events = store._parse_pages([page])

        assert [e.chapter for e in events] == [1, 1, 3]
        assert events[0].event == "乙"


class TestParseWorldLinesTolerance:
    def test_corrupt_file_skipped(self, store, tmp_path):
        """世界线文件损坏 ⇒ 跳过并告警（409-410），不放弃其它文件。"""
        (tmp_path / "broken.json").write_text("{ 坏", encoding="utf-8")
        (tmp_path / "good.json").write_text(json.dumps({"name": "好", "events": []}), encoding="utf-8")

        lines = store._parse_world_lines([tmp_path / "broken.json", tmp_path / "good.json"])

        assert len(lines) == 1
        assert lines[0]["name"] == "好"

    def test_non_dict_payload_skipped(self, store, tmp_path):
        (tmp_path / "arr.json").write_text("[]", encoding="utf-8")

        assert store._parse_world_lines([tmp_path / "arr.json"]) == []

    def test_defaults_filled(self, store, tmp_path):
        (tmp_path / "no-name.json").write_text("{}", encoding="utf-8")

        lines = store._parse_world_lines([tmp_path / "no-name.json"])

        assert lines[0]["name"] == "no-name"
        assert lines[0]["events"] == []


class TestReadWorldLineFallbacks:
    def test_no_path_returns_skeleton(self, store, monkeypatch):
        """路径不合法时返回空骨架（423）—— 面板可以直接画，不用判 None。"""
        monkeypatch.setattr(store, "world_line_path", lambda _n: None)

        data = store.read_world_line("随意名字")

        assert isinstance(data, dict)
        assert data["events"] == []

    def test_corrupt_returns_skeleton(self, store):
        """损坏时返回空骨架 + 告警（427），**不是抛错**。

        否则面板一打开时间线页就崩。
        """
        path = store.world_line_path("main.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{ 坏", encoding="utf-8")

        data = store.read_world_line("main.json")

        assert isinstance(data, dict)
        assert data["events"] == []


class TestMergeEventsTolerance:
    def test_bad_manual_row_skipped(self, store):
        """手工行 chapter 不是数字 ⇒ 跳过（481-482），其它照常合并。

        ❗ 手工事件在 `world_line["events"]` 里，靠 `source == SOURCE_MANUAL` 识别，
        不是单独的 `manual` 键。
        """
        world = {
            "events": [
                {"chapter": "坏", "event": "乙", "source": ts.SOURCE_MANUAL},
                {"chapter": 1, "event": "好", "source": ts.SOURCE_MANUAL},
            ]
        }

        merged, _result = store.merge_events(world, memory_events=[])

        assert [row["event"] for row in merged] == ["好"], "畸形手工行没有被跳过"

    def test_manual_kept_when_not_in_source(self, store):
        """人工内容不可被同步抹掉 —— 这是 merge 的第一硬要求。"""
        world = {"events": [{"chapter": 2, "event": "手工补的事件", "source": ts.SOURCE_MANUAL}]}

        merged, result = store.merge_events(world, memory_events=[])

        assert any(row.get("event") == "手工补的事件" for row in merged)
        assert result.kept_manual == 1

    def test_manual_duplicating_source_is_skipped(self, store):
        """同一事件既在事件源又在手工表 ⇒ 以事件源为准（485 行），避免重复行。"""
        source = ts.TimelineEvent(chapter=1, event="同一事件", timestamp="2026-01-01")
        world = {"events": [{"chapter": 1, "event": "同一事件", "source": ts.SOURCE_MANUAL, "note": "手工备注"}]}

        merged, result = store.merge_events(world, memory_events=[source])

        assert len(merged) == 1, "同一事件出现了两行"
        assert result.kept_manual == 0, "被事件源覆盖的手工条目仍计入 kept_manual"

    def test_event_without_name_is_ignored_in_previous(self, store):
        """旧 events 里 `event` 为空的行不参与比对（497 行）。"""
        world = {"events": [{"chapter": 1, "event": "", "source": "auto"}]}

        merged, result = store.merge_events(world, memory_events=[])

        assert merged == []
        assert result.dropped == 0, "空名行被算成了被移除"

    def test_auto_rows_are_rebuilt(self, store):
        """`auto` 条目不保留，由事件源重建 —— `dropped` 记被替换掉的数量。"""
        world = {"events": [{"chapter": 9, "event": "旧的自动条目", "source": "auto"}]}

        merged, result = store.merge_events(world, memory_events=[])

        assert merged == []
        assert result.dropped == 1


class TestSyncWriteFailure:
    def test_write_error_marks_unwritten(self, store, monkeypatch):
        """写盘失败 ⇒ `written=False` 且带原因（530-533）。

        不能静默成功：面板会显示"已同步"，而磁盘上还是旧内容。
        """
        # ❗ `sync` 会先比"合并结果是否与现存 events 相同"，相同则**提前返回**
        # （reason="事件已是最新"）。所以必须先塞一条真实事件，才走得到写盘分支。
        monkeypatch.setattr(
            store,
            "read_memory_events",
            lambda: [ts.TimelineEvent(chapter=1, event="新增事件", timestamp="2026-01-01")],
        )
        monkeypatch.setattr(
            ts,
            "atomic_write_json",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")),
        )

        result = store.sync("main.json")

        assert result.written is False
        assert "写入失败" in result.reason


class TestAnnotateFailure:
    def test_memory_exception_returns_false(self, store, monkeypatch):
        """`annotate_event` 抛异常 ⇒ 返回 False 并记日志（582-584）。

        面板按钮不该因为数据问题崩掉。

        ❗ `annotate` 内部会**新建** `MemoryManager(self.novel_dir)`，
        patch `store.events` 完全无效 —— 要打在 `MemoryManager` 类上。
        """
        from app import memory_manager as mm

        monkeypatch.setattr(
            mm.MemoryManager,
            "annotate_event",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("标注后端坏了")),
        )

        assert store.annotate(1, "某事件", note="备注") is False

    def test_no_novel_dir_returns_false(self):
        assert ts.TimelineStore(novel_dir=None).annotate(1, "事件") is False


class TestBranchTreeTolerance:
    def test_non_dict_branch_skipped(self, store, monkeypatch):
        """`branches` 里有非 dict 项 ⇒ 跳过（621）。"""
        monkeypatch.setattr(store, "read_world_lines", lambda: [{"branches": ["坏", {"chapter": 2}]}])

        tree = store.branch_tree()

        assert isinstance(tree, list)


class TestCharacterTracksTolerance:
    def test_non_dict_activity_skipped(self, store, monkeypatch):
        """角色活动值不是 dict ⇒ 跳过（712），其余角色照常出轨道。"""
        monkeypatch.setattr(
            store,
            "character_activity",
            lambda: {"林风": "坏数据", "苏雪": {"appearances": [1, 2, 2]}},
        )

        tracks = store.character_tracks()

        assert "苏雪" in tracks, "正常角色被坏数据带没了"
        assert tracks["苏雪"]["appearances"] == [1, 2], "出现章节没有去重排序"

    def test_empty(self, store, monkeypatch):
        monkeypatch.setattr(store, "character_activity", lambda: {})

        assert store.character_tracks() == {}


class TestChronicleParentTolerance:
    def test_parent_read_failure_skipped(self, store, monkeypatch):
        """父代时间线读不出 ⇒ 跳过并告警（815-816），子代自己照常出编年。

        ❗ 必须先让 `meta()` 里有 `lineage.parent_novel`，否则
        802 行那个 `if` 直接把整段跳过了 —— 用例会假绿。
        """
        logs: list[str] = []
        monkeypatch.setattr(ts.logger, "warning", logs.append)
        monkeypatch.setattr(
            store,
            "meta",
            lambda: {"lineage": {"generation": 2, "parent_novel": "父代作品"}},
        )

        class BadParent:
            def read_memory_events(self):
                raise RuntimeError("父代数据损坏")

        chronicle = store._build_chronicle(BadParent())

        assert isinstance(chronicle, list)
        assert any("父代时间线失败" in str(line) for line in logs), "父代读失败没有留下告警"

    def test_no_lineage_returns_empty(self, store, monkeypatch):
        """没有 lineage 信息 ⇒ 空编年（不抛）。"""
        monkeypatch.setattr(store, "meta", lambda: {})

        assert store._build_chronicle(None) == []
