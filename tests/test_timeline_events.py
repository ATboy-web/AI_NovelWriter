"""`app/application/timeline_events.py`（时间线事件用例）的测试。

## 这组用例锁住什么

这两件事原先写在 `panels/timeline_panel.py` 里（面板直接 `MemoryManager(...)` /
`read_json_with_backup(...)`）：
- **写入**：事件字段可能缺键或为 `None`，归一规则必须一致（否则老调用方与抽取结果
  落进时间线后字段类型不同）；宿主注入的 `memory` 要复用，没注入才新建。
- **白名单**：角色名读不到（缺文件/损坏/异常）只能降级成空表，不能拖垮抽取。

分层守卫（`scripts/check_layering.py`）只拦"面板再 import 存储/领域"，
搬出来之后行为是否等价由本文件钉住。
"""

from __future__ import annotations

import json

import pytest

from app.application import timeline_events as te


class _FakeMemory:
    """记录 `add_event` 调用参数的替身（不碰磁盘）。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.sink = None
        self.sink_calls = 0

    def set_event_sink(self, sink) -> None:
        self.sink = sink
        self.sink_calls += 1

    def add_event(self, chapter_num, event, **kwargs) -> None:
        self.calls.append((chapter_num, event, kwargs))


class _ExplodingMemory:
    def add_event(self, *args, **kwargs):
        raise RuntimeError("磁盘满了")


class TestAppendExtractedEvents:
    def test_reuses_injected_memory_and_normalizes_fields(self):
        memory = _FakeMemory()
        events = [
            {"chapter": "3", "event": "主角立誓", "type": None, "characters": ["甲"], "location": None},
            {
                "chapter": 3,
                "event": "老友重逢",
                "type": "relationship",
                "characters": None,
                "location": "客栈",
                "story_time": "第三日",
                "arc": "复仇",
                "source": "manual",
                "confidence": "high",
            },
        ]

        written = te.append_extracted_events(events, memory=memory, novel_dir="/不该被用到", sink=object())

        assert written == 2
        assert memory.sink_calls == 0, "宿主已注入 memory 时不得再改它的 sink"
        first = memory.calls[0]
        assert first[0] == 3 and first[1] == "主角立誓"
        assert first[2] == {
            "event_type": "story",
            "characters_involved": ["甲"],
            "location": "",
            "story_time": "",
            "arc": "",
            "source": "auto",
            "confidence": "low",
        }
        second = memory.calls[1]
        assert second[2]["event_type"] == "relationship"
        assert second[2]["characters_involved"] == []
        assert second[2]["location"] == "客栈"
        assert second[2]["story_time"] == "第三日"
        assert second[2]["arc"] == "复仇"
        assert second[2]["source"] == "manual"
        assert second[2]["confidence"] == "high"

    def test_empty_events_writes_nothing(self):
        memory = _FakeMemory()

        assert te.append_extracted_events([], memory=memory) == 0
        assert memory.calls == []

    def test_builds_memory_manager_when_not_injected(self, tmp_path):
        """未注入时按 `novel_dir` 新建，并把 `sink` 接为事件接收端 —— 事件真的落盘。"""
        novel = tmp_path / "试作"
        novel.mkdir()
        sink = _FakeMemory()

        written = te.append_extracted_events(
            [{"chapter": 1, "event": "开篇"}],
            memory=None,
            novel_dir=novel,
            sink=sink,
        )

        assert written == 1
        page = novel / "memory" / "timeline" / "timeline_000.json"
        assert page.is_file()
        stored = json.loads(page.read_text(encoding="utf-8"))
        assert stored and stored[0]["event"] == "开篇"
        assert stored[0]["source"] == "auto" and stored[0]["confidence"] == "low"

    def test_missing_novel_dir_raises_instead_of_writing_somewhere(self):
        """`novel_dir=None` 是调用约定错误：宁可抛错让面板提示，也不该落进别处。"""
        with pytest.raises(TypeError):
            te.append_extracted_events([{"chapter": 1, "event": "开篇"}], memory=None, novel_dir=None)

    def test_write_error_propagates_to_caller(self):
        """写盘失败不在这里吞掉：由面板决定怎么提示用户（带章节号）。"""
        with pytest.raises(RuntimeError, match="磁盘满了"):
            te.append_extracted_events(
                [{"chapter": 1, "event": "开篇"}],
                memory=_ExplodingMemory(),
            )


class TestWhitelistLookup:
    def test_reads_keys_from_characters_json(self, tmp_path):
        novel = tmp_path / "试作"
        (novel / "memory").mkdir(parents=True)
        (novel / "memory" / "characters.json").write_text(
            json.dumps({"甲": {"importance": 9}, "乙": {"importance": 3}}, ensure_ascii=False),
            encoding="utf-8",
        )

        assert te.known_characters(novel) == ["甲", "乙"]

    @pytest.mark.parametrize("novel_dir", [None, ""])
    def test_no_novel_dir_returns_empty(self, novel_dir):
        assert te.known_characters(novel_dir) == []

    def test_missing_file_returns_empty(self, tmp_path):
        novel = tmp_path / "试作"
        novel.mkdir()

        assert te.known_characters(novel) == []

    def test_corrupt_json_falls_back_to_empty(self, tmp_path):
        novel = tmp_path / "试作"
        (novel / "memory").mkdir(parents=True)
        (novel / "memory" / "characters.json").write_text("{坏掉的 JSON", encoding="utf-8")

        assert te.known_characters(novel) == []

    def test_non_dict_payload_returns_empty(self, tmp_path):
        novel = tmp_path / "试作"
        (novel / "memory").mkdir(parents=True)
        (novel / "memory" / "characters.json").write_text('["甲", "乙"]', encoding="utf-8")

        assert te.known_characters(novel) == []

    def test_unexpected_read_error_falls_back_to_empty(self, monkeypatch, tmp_path):
        def boom(*args, **kwargs):
            raise OSError("设备不可用")

        monkeypatch.setattr(te, "read_json_with_backup", boom)

        assert te.known_characters(tmp_path) == []
