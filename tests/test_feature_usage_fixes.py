"""功能使用审计修复（docs/FEATURE_USAGE_AUDIT_20261217.md §6）的行为回归。

每组用例对应一项修复：
1. 协作生成的一致性检查传全文 + 工具结果并入审校 issues；
2. 伏笔账本的 `resolve` 由情节分析的 `resolved` 驱动结清；
3. `get_outline` / `detect_scenes` / `generate_summary` 三个工具的实现纠正；
4. 生成链路经 `SaveChapter` 落盘并广播 `chapter.saved`；
5. 设置页三个开关（`chapters_per_volume` / `auto_summary` / `smart_context`）真实生效；
6. 退出时调用 `PanelHost.detach_all()`；
7. 分支大纲走 `NovelStore.write_outline`、分支章节走 `SaveChapter`；
8. 主题常量统一（`novel.meta_changed` 登记、面板订阅用常量）。
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest

from app.application.collaboration import (
    CollaborationDeps,
    GenerateWithCollaboration,
    consistency_findings,
)
from app.application.save_chapter import CHAPTER_FILE_FMT, chapter_file_name
from app.events import (
    TOPIC_CHAPTER_SAVED,
    TOPIC_NOVEL_CLOSED,
    TOPIC_NOVEL_META_CHANGED,
    TOPIC_NOVEL_OPENED,
    EventBus,
)

sys.path.insert(0, str(Path(__file__).parent))
import _source_scan as _scan  # noqa: E402


# --------------------------------------------------------------------- 工具函数


def _write_novel(tmp_path, *, characters=None, events=None):
    """写最小作品数据（角色档案 + 时间线分页）供 check_all 使用。"""
    memory = tmp_path / "memory"
    (memory / "timeline").mkdir(parents=True, exist_ok=True)
    if characters is not None:
        (memory / "characters.json").write_text(json.dumps(characters, ensure_ascii=False), encoding="utf-8")
    if events is not None:
        (memory / "timeline" / "all.json").write_text(json.dumps(events, ensure_ascii=False), encoding="utf-8")


@pytest.fixture(autouse=True)
def _isolate_skill_library(monkeypatch):
    """隔离技能库/预设的全局状态，避免用例受用户目录或其它测试影响。"""
    from app import writing_presets as writing_presets_mod
    from app import writing_skills as writing_skills_mod

    manager = writing_skills_mod.writing_skill_manager
    monkeypatch.setattr(manager, "get_writing_context", lambda *_a, **_kw: "")
    monkeypatch.setattr(manager, "plugin_skill_context", lambda *_a, **_kw: "")
    monkeypatch.setattr(manager, "learn_from_chapter", lambda *_a, **_kw: None)
    monkeypatch.setattr(writing_presets_mod, "get_preset_manager", lambda *_a, **_kw: None)


# ============================================================ 1. 一致性检查接线


class TestConsistencyFindingsParser:
    def test_clean_report_is_not_a_finding(self):
        report = (
            "一致性检查 · 第 3 章\n核对 1 个角色 / 0 条时间线事件\n"
            "结果：0 条疑似冲突 / 0 条待核对\n\n✅ 未发现可定位的前后矛盾"
        )
        found, text = consistency_findings({"success": True, "result": report})
        assert found is False and "未发现" in text

    def test_conflict_count_is_a_finding(self):
        report = "一致性检查 · 第 3 章\n结果：1 条疑似冲突 / 0 条待核对\n..."
        found, _ = consistency_findings({"success": True, "result": report})
        assert found is True

    def test_info_only_report_is_a_finding(self):
        report = "一致性检查 · 第 3 章\n结果：0 条疑似冲突 / 0 条待核对\n提示：2 条（不阻断）\n"
        found, _ = consistency_findings({"success": True, "result": report})
        assert found is True

    def test_tool_failure_and_skipped_reports_are_not_findings(self):
        found, detail = consistency_findings({"success": False, "error": "预算用尽"})
        assert found is False and detail == "预算用尽"

        skipped = {"success": True, "result": "一致性检查跳过：没有作品目录"}
        assert consistency_findings(skipped)[0] is False

        assert consistency_findings("坏值") == (False, "")


class TestCollaborationConsistencyWiring:
    def _deps(self, *, call_tool, quality_threshold=60, max_rounds=2):
        conversations: list[tuple[str, str, str]] = []
        logs: list[str] = []
        revision_memory: list[dict] = []
        review_scores = iter([30, 95])

        def reviewer_evaluate(chapter_num, content, previous_feedback=""):
            return {"overall_score": next(review_scores), "issues": [], "suggestions": []}

        deps = CollaborationDeps(
            log=logs.append,
            record_conversation=lambda agent, action, content: conversations.append((agent, action, content)),
            reset_conversation=lambda: None,
            analyze_plot=lambda *_a, **_k: {"type": "writing"},
            build_context=lambda *_a, **_k: "",
            world_builder=lambda *_a, **_k: "",
            writer_generate=lambda *_a, **_k: _LONG_CONTENT,
            writer_revise=lambda *_a, **_k: _LONG_CONTENT,
            reviewer_evaluate=reviewer_evaluate,
            call_anti_slop_check=lambda _content: [],
            call_tool=call_tool,
            emit_timing=lambda *_a, **_k: None,
            revision_memory=revision_memory,
            log_lock=threading.Lock(),
            quality_threshold=quality_threshold,
            max_rounds=max_rounds,
        )
        return deps, logs, conversations, revision_memory

    def test_full_text_is_passed_and_findings_reach_review_issues(self, tmp_path):
        _write_novel(
            tmp_path,
            characters={"林风": {"age": 20, "category": "主角"}},
            events=[{"chapter": 1, "characters": ["林风"]}],
        )
        from app.application.consistency_policy import check_consistency
        from app.consistency import format_issues

        seen: dict = {}

        def call_tool(name, **kwargs):
            seen[name] = kwargs
            result = check_consistency(tmp_path, kwargs["chapter"], kwargs["content"])
            return {"success": True, "result": format_issues(result)}

        deps, logs, conversations, revision_memory = self._deps(call_tool=call_tool)
        GenerateWithCollaboration(deps).execute(3, "第三章", "一段足够长的大纲内容", word_count=800)

        assert seen["check_consistency"]["content"] == _LONG_CONTENT, "必须传全文，不能截断成前 500 字"
        assert len(_LONG_CONTENT) > 500
        assert revision_memory, "首轮 30 分触发修订，应有修订记忆"
        merged = [str(item) for item in revision_memory[0]["issues"]]
        assert any("[一致性检查]" in item for item in merged), f"一致性结果未并入审校 issues：{merged!r}"
        report = next(item for item in merged if "[一致性检查]" in item)
        assert "林风" in report and ("年龄" in report or "岁" in report)
        assert ("Tool", "consistency") in [(a, act) for a, act, _c in conversations]
        assert any("一致性检查" in line for line in logs)

    def test_tool_failure_is_logged_not_merged(self):
        def call_tool(name, **kwargs):
            return {"success": False, "error": "轮次上限"}

        deps, logs, conversations, revision_memory = self._deps(call_tool=call_tool)
        GenerateWithCollaboration(deps).execute(1, "第一章", "一段足够长的大纲内容", word_count=800)

        assert any("一致性检查未执行" in line for line in logs)
        assert ("Tool", "error") in [(a, act) for a, act, _c in conversations]
        merged = [str(item) for item in revision_memory[0]["issues"]]
        assert not any("[一致性检查]" in item for item in merged)


# ============================================================ 2. 伏笔 resolve 接线


class TestForeshadowResolveWiring:
    def _deps(self, tmp_path, response):
        from app.application.writing_stages import StageDeps

        class _AI:
            def chat(self, messages, **kwargs):
                return response

        class _Memory:
            def __init__(self):
                self.novel_dir = tmp_path
                self.event_sink = None

            def get_settings(self):
                return {}

            def get_meta(self, key, default=""):
                return default

        return StageDeps(
            ai=_AI(),
            memory=_Memory(),
            log=lambda _m: None,
            build_context=lambda *_a, **_kw: "上下文",
            writing_style=lambda: "",
            long_chapter=None,
            model_name="m",
        )

    def test_resolved_list_settles_ledger_and_dormant_check(self, tmp_path):
        from app.application.foreshadow_ledger import ForeshadowLedger
        from app.application.writing_stages import AnalyzePlot
        from app.consistency import check_dormant_foreshadow

        ledger = ForeshadowLedger.open(tmp_path)
        ledger.add("门后的影子", 1, importance="major")
        ledger.add("旧线头", 1, importance="normal")
        assert "门后的影子" in ledger.context_block(2)

        response = json.dumps(
            {"type": "writing", "resolved": ["门后的影子"], "foreshadowing": []},
            ensure_ascii=False,
        )
        AnalyzePlot(self._deps(tmp_path, response)).execute(3, "第三章", "一段足够长的大纲内容，用来触发 AI 分支。")

        items = {item.text: item for item in ForeshadowLedger.open(tmp_path).all()}
        assert items["门后的影子"].status == "resolved"
        assert items["门后的影子"].resolved_chapter == 3
        assert "门后的影子" not in ForeshadowLedger.open(tmp_path).context_block(3)
        assert items["旧线头"].status == "open"

        issues = check_dormant_foreshadow(tmp_path, 6, max_idle=1)
        assert {issue.evidence for issue in issues} == {"旧线头"}
        suggestion = issues[0].suggestion
        assert "abandoned" not in suggestion and "伏笔账本" not in suggestion, "不再指引不存在的 UI 入口"
        assert "resolved" in suggestion

    def test_resolved_failure_is_swallowed(self, tmp_path, monkeypatch):
        from app.application import foreshadow_ledger as mod
        from app.application.writing_stages import AnalyzePlot

        class _BrokenLedger:
            @staticmethod
            def open(*_a, **_kw):
                raise RuntimeError("账本写不进")

        monkeypatch.setattr(mod, "ForeshadowLedger", _BrokenLedger)
        logs: list[str] = []
        deps = self._deps(tmp_path, json.dumps({"type": "writing", "resolved": ["线索"]}))
        deps.log = logs.append
        result = AnalyzePlot(deps).execute(3, "第三章", "一段足够长的大纲内容，用来触发 AI 分支。")
        assert result["type"] == "writing"
        assert any("伏笔入账失败" in line for line in logs)


# ============================================================ 3. 工具实现纠正


class _StubMemory:
    def __init__(self, tmp_path):
        self.novel_dir = tmp_path
        self._summaries: dict[int, str] = {}
        self.saved: list[tuple[int, str]] = []

    def get_chapter_summary(self, chapter_num):
        return self._summaries.get(int(chapter_num), "")

    def save_chapter_summary(self, chapter_num, summary):
        self._summaries[int(chapter_num)] = summary
        self.saved.append((int(chapter_num), summary))


class _StubAI:
    def __init__(self, reply="少年离村，夜渡遇袭。"):
        self.reply = reply
        self.calls: list[dict] = []

    def chat(self, messages, system="", **kwargs):
        self.calls.append({"system": system, "messages": messages})
        return self.reply


class TestAgentToolImplementations:
    def _agent(self, tmp_path):
        from app.novel_agent import NovelAgent

        agent = NovelAgent.__new__(NovelAgent)
        agent.memory = _StubMemory(tmp_path)
        agent.ai = _StubAI()
        agent.log = lambda _m: None
        return agent

    def test_get_outline_reads_outline_json(self, tmp_path):
        from app.novel_store import NovelStore

        agent = self._agent(tmp_path)
        assert agent._tool_get_outline(1) == "无"
        NovelStore(tmp_path).write_outline(
            [
                {"chapter": 1, "title": "开端", "summary": "少年离村"},
                {"chapter": 2, "title": "夜渡", "summary": "江上遇袭"},
            ]
        )
        assert agent._tool_get_outline(2) == "夜渡\n江上遇袭"
        overview = agent._tool_get_outline(0)
        assert "第1章 开端" in overview and "第2章 夜渡" in overview
        assert agent._tool_get_outline(9) == "无"

    def test_detect_scenes_really_detects_and_does_not_write_timeline(self, tmp_path):
        agent = self._agent(tmp_path)
        assert agent._tool_detect_scenes("", 1) == []
        result = agent._tool_detect_scenes("两军在城下大战，剑光冲天而起，众人震撼。", 4)
        assert isinstance(result, list) and result
        assert all({"chapter", "type", "keyword", "text"} <= set(item) for item in result)
        assert all(item["chapter"] == 4 for item in result)
        # `_StubMemory` 没有 add_event —— 旧实现写时间线的副作用在这里会直接抛错。
        assert not hasattr(agent.memory, "add_event")

    def test_generate_summary_generates_and_saves(self, tmp_path):
        agent = self._agent(tmp_path)
        assert agent._tool_generate_summary(2) == "无"
        summary = agent._tool_generate_summary(2, "正文内容" * 30)
        assert summary == "少年离村，夜渡遇袭。"
        assert agent.memory.saved == [(2, summary)]
        assert agent.ai.calls and "摘要" in agent.ai.calls[0]["system"]
        assert agent._tool_generate_summary(2) == summary, "无正文时读取已保存摘要"


# ============================================================ 4. 生成链落盘与事件


_LONG_CONTENT = "山风吹过长廊，远处传来钟声。" * 45 + "林风今年六十岁。"


class _SinkRecorder:
    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    def publish(self, topic, payload=None):
        self.events.append((topic, payload))


class _FakeGenerationApp:
    def __init__(self, novel_dir):
        self.current_novel_dir = novel_dir
        self.events = _SinkRecorder()
        self.logs: list[str] = []

    def _log(self, message):
        self.logs.append(message)

    def _publish_event(self, topic, payload=None):
        events = getattr(self, "events", None)
        if events is not None:
            events.publish(topic, payload)


class TestGeneratedChapterSave:
    def _app(self, tmp_path):
        from app.chapter_ui import ChapterUIMixin

        app = _FakeGenerationApp(tmp_path)
        app._announce_chapter_saved = ChapterUIMixin._announce_chapter_saved.__get__(app)
        return app

    def test_save_generated_chapter_writes_via_save_chapter_and_broadcasts(self, tmp_path):
        from app.generation_ui import GenerationMixin

        app = self._app(tmp_path)
        assert GenerationMixin._save_generated_chapter(app, 2, "  第二章正文  ") is True

        path = tmp_path / "chapters" / chapter_file_name(2)
        assert path.read_text(encoding="utf-8") == "第二章正文"
        assert app.events.events == [(TOPIC_CHAPTER_SAVED, {"novel_dir": str(tmp_path), "chapter": 2, "words": 5})]

    def test_empty_generated_content_is_rejected_without_event(self, tmp_path):
        from app.generation_ui import GenerationMixin

        app = self._app(tmp_path)
        assert GenerationMixin._save_generated_chapter(app, 2, "   ") is False
        assert not (tmp_path / "chapters" / chapter_file_name(2)).exists()
        assert app.events.events == []
        assert any("保存失败" in line for line in app.logs)

    def test_chapter_file_name_matches_save_chapter(self):
        assert chapter_file_name(7) == CHAPTER_FILE_FMT.format(7) == "chapter_0007.txt"


# ============================================================ 5. 三个开关真实生效


class TestSettingsSwitchesAreWired:
    def test_chapters_per_volume_drives_volume_numbering(self, tmp_path):
        from app.memory_manager import MemoryManager

        for name in ("a", "b", "c"):
            (tmp_path / name).mkdir()
        default = MemoryManager(tmp_path / "a")
        assert default.volume_size == 100
        assert default._chapter_to_volume(101) == 2

        configured = MemoryManager(tmp_path / "b", config={"chapters_per_volume": 50})
        assert configured.volume_size == 50
        assert configured._chapter_to_volume(50) == 1
        assert configured._chapter_to_volume(51) == 2

        for bad in (3, 999, "abc", True, None):
            assert MemoryManager(tmp_path / "c", config={"chapters_per_volume": bad}).volume_size == 100

    def test_auto_summary_false_skips_summary_ai_and_keeps_fallback(self, tmp_path):
        from app.memory_manager import MemoryManager
        from app.novel_agent import NovelAgent

        memory = MemoryManager(tmp_path, config={"auto_summary": False})
        ai = _StubAI()
        agent = NovelAgent.__new__(NovelAgent)
        agent.ai = ai
        agent.memory = memory
        agent.log = lambda _m: None
        agent.config = {"auto_summary": False}
        agent._update_character_progression = lambda *_a, **_k: None

        content = "正文内容" * 100
        agent.finalize_chapter(1, content, quality=80)

        assert not any("摘要" in call["system"] for call in ai.calls), "关闭后不应再调模型生成摘要"
        assert memory.get_chapter_summary(1) == content[:200]

    def test_auto_summary_default_still_generates(self, tmp_path):
        from app.memory_manager import MemoryManager
        from app.novel_agent import NovelAgent

        memory = MemoryManager(tmp_path)
        ai = _StubAI()
        agent = NovelAgent.__new__(NovelAgent)
        agent.ai = ai
        agent.memory = memory
        agent.log = lambda _m: None
        agent.config = None
        agent._update_character_progression = lambda *_a, **_k: None

        agent.finalize_chapter(1, "正文内容" * 100, quality=80)
        assert any("摘要" in call["system"] for call in ai.calls)
        assert memory.get_chapter_summary(1) == "少年离村，夜渡遇袭。"

    def test_smart_context_false_skips_semantic_retrieval(self, tmp_path):
        from app.application.build_context import BuildContext

        class _Memory:
            novel_dir = tmp_path

            def __init__(self):
                self.retrieve_called = 0

            def get_global_summary(self):
                return ""

            def get_current_volume_summary(self, chapter_num):
                return ""

            def get_characters(self):
                return {}

            def get_active_characters(self, chapter_num, window=50):
                return []

            def get_recent_summaries(self, count=5):
                return []

            def retrieve_relevant(self, query, top_k=3):
                self.retrieve_called += 1
                return []

        off_memory = _Memory()
        text = BuildContext(off_memory, smart=False).execute(1, "前文内容", writing_phase="writing")
        assert off_memory.retrieve_called == 0
        assert "前文内容" in text

        on_memory = _Memory()
        BuildContext(on_memory, smart=True).execute(1, "前文内容", writing_phase="writing")
        assert on_memory.retrieve_called == 1

        from app.novel_agent import NovelAgent

        agent = NovelAgent.__new__(NovelAgent)
        agent.memory = _Memory()
        agent.log = lambda _m: None
        agent.config = {"smart_context": False, "context_window": 8000}
        agent._build_context(1, "前文内容")
        assert agent.memory.retrieve_called == 0


# ============================================================ 6. 退出收尾


class TestExitDetachesPanels:
    def test_on_close_detaches_panel_host_before_destroy(self, monkeypatch):
        from app import shell_ui
        from app.shell_ui import ShellMixin

        order: list[str] = []

        class _Host:
            def detach_all(self):
                order.append("detach")

        class _Root:
            def destroy(self):
                order.append("destroy")

        class _App:
            panel_host = _Host()
            root = _Root()

            def _flush_performance_report(self):
                order.append("flush")

            _on_close = ShellMixin._on_close

        monkeypatch.setattr(shell_ui.dialogs, "askyesno", lambda *_a, **_k: True)
        _App()._on_close()
        assert order == ["detach", "flush", "destroy"]

    def test_on_close_cancel_does_nothing(self, monkeypatch):
        from app import shell_ui
        from app.shell_ui import ShellMixin

        order: list[str] = []

        class _Host:
            def detach_all(self):
                order.append("detach")

        class _Root:
            def destroy(self):
                order.append("destroy")

        class _App:
            panel_host = _Host()
            root = _Root()

            def _flush_performance_report(self):
                order.append("flush")

            _on_close = ShellMixin._on_close

        monkeypatch.setattr(shell_ui.dialogs, "askyesno", lambda *_a, **_k: False)
        _App()._on_close()
        assert order == []

    def test_detach_failure_does_not_block_exit(self, monkeypatch):
        from app import shell_ui
        from app.shell_ui import ShellMixin

        order: list[str] = []

        class _Host:
            def detach_all(self):
                raise RuntimeError("面板收尾坏了")

        class _Root:
            def destroy(self):
                order.append("destroy")

        class _App:
            panel_host = _Host()
            root = _Root()

            def _flush_performance_report(self):
                order.append("flush")

            _on_close = ShellMixin._on_close

        monkeypatch.setattr(shell_ui.dialogs, "askyesno", lambda *_a, **_k: True)
        _App()._on_close()
        assert order == ["flush", "destroy"]


# ============================================================ 7. 分支写盘与主题常量


class TestBranchWritesAndTopics:
    def test_branch_outline_uses_novel_store_and_chapter_uses_save_chapter(self):
        code = _scan.code_only("app/timeline_ui.py")
        assert 'outline.json").write_text' not in code, "分支大纲仍有裸写"
        assert "write_outline(outline)" in code
        assert "SaveChapter().execute(branch_dir" in code
        assert "ch_file.write_text" not in code

    def test_write_meta_publishes_registered_topic(self, tmp_path):
        from app.novel_store import NovelStore

        bus = EventBus(name="meta-t")
        seen: list[dict] = []
        bus.subscribe(TOPIC_NOVEL_META_CHANGED, lambda topic, payload: seen.append(payload))
        NovelStore(tmp_path, events=bus.sink()).write_meta({"title": "书"})
        assert seen and seen[0]["path"].endswith("meta.json")

    def test_panel_topics_use_constants(self):
        from app.ui.panels.import_panel import ImportPanel
        from app.ui.panels.rework_panel import ReworkPanel

        assert ImportPanel.topics_of_interest == (TOPIC_NOVEL_OPENED, TOPIC_NOVEL_CLOSED)
        assert ReworkPanel.topics_of_interest == (TOPIC_CHAPTER_SAVED, TOPIC_NOVEL_OPENED, TOPIC_NOVEL_CLOSED)
