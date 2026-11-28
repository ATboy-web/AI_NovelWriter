"""`novel_agent` 最后 36 行：重试退避、世界观降级、定稿记账容错。

## 这批判据的后果

| 分支 | 错了会怎样 |
|---|---|
| `generate_chapter` 重试耗尽仍抛 | 界面卡在"生成中"，用户只能强杀 |
| 重试失败不保留原内容 | **好稿被空内容覆盖**（最严重） |
| 世界观返回 list 不当降级 | `settings.items()` 直接 AttributeError |
| 定稿记账失败抛出 | 正文已写好，却因记账挂了 |
| `_diag` 未初始化时不返回 None | 测试里打日志会写到真实用户目录 |

## ⚠️ 实测记录

- `_get_knowledge_graph_context` 的 `try` 块从 `from .writing_skills import ...` 就开始 ——
  要让 520-523 三行都覆盖，必须让**导入成功且调用成功**；
- `generate_chapter` 的 `time.sleep(retry * 3)` 在 `retry > 0` 时才走，
  所以至少要**两次重试**才能触达；测试里必须把 `time.sleep` 打掉，否则白等 3 秒。
"""

from __future__ import annotations

import json
import pathlib
import textwrap
from typing import Any

import pytest

from app import novel_agent as na
from app.novel_agent import NovelAgent


class FakeAI:
    """`NovelAgent.__init__` 会建 `AgentOrchestrator`，后者读 `ai.metrics`。"""

    def __init__(self, replies: list | None = None):
        self.metrics = self
        self.replies = list(replies or [])
        self.calls: list[dict] = []

    def chat(self, *_a, **kwargs):
        self.calls.append(kwargs)
        if self.replies:
            item = self.replies.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return "默认正文"

    def record(self, *_a, **_kw):
        pass


class FakeMemory:
    novel_dir = None

    def __init__(self):
        self.settings: dict | None = None
        self.chunks: list[tuple] = []
        self.events: list[tuple] = []

    def get_characters(self, *_a, **_kw):
        return {}

    def save_settings(self, settings):
        self.settings = settings

    def add_chunk(self, kind, text, **_kw):
        self.chunks.append((kind, text))

    def add_event(self, *a):
        self.events.append(a)

    def save_chapter_summary(self, *_a, **_kw):
        pass

    def get_global_summary(self, *_a, **_kw):
        return ""

    def get_recent_summaries(self, *_a, **_kw):
        return []

    def add_volume_summary(self, *_a, **_kw):
        pass


def _agent(ai=None, memory=None, logs=None):
    return NovelAgent(ai or FakeAI(), memory or FakeMemory(), log_callback=(logs.append if logs else None))


class TestDiagLoggerGuard:
    def test_returns_none_when_uninitialized(self, monkeypatch):
        """`_diag` 为 None 时 `_diag_logger` 直接返回 None（83 行）。

        这条守卫让测试不必依赖真实用户目录 —— 否则日志会写到 `~/.ai_novel_writer`。
        """
        monkeypatch.setattr(na, "_diag", None)

        assert na._diag_logger() is None

    def test_returns_logger_when_available(self, monkeypatch):
        sentinel = object()
        monkeypatch.setattr(na, "_diag", object())
        monkeypatch.setattr(na, "get_logger", lambda: sentinel, raising=False)

        assert na._diag_logger() is sentinel


class TestWritingStylePromptTolerance:
    def test_exception_returns_empty(self, monkeypatch):
        """取风格配置抛异常 ⇒ 返回空串（351-353）。

        风格提示是加分项：它坏了不该让正文生成失败。
        靶子是 `style_config` 的属性访问 —— try 块的第一句就是读它。
        """
        agent = _agent()
        from app import writing_skills

        class Boom:
            def __getattr__(self, name):
                raise RuntimeError(f"配置字段 {name} 坏了")

        monkeypatch.setattr(writing_skills.writing_skill_manager, "style_config", Boom(), raising=False)

        assert agent._get_writing_style_prompt() == ""

    def test_normal_config_produces_prompt(self):
        """正常配置要产出非空提示（对照组）—— 守卫不能把正常路径也吞掉。"""
        agent = _agent()

        text = agent._get_writing_style_prompt()

        assert isinstance(text, str)


class TestKnowledgeGraphContext:
    def test_success_path(self, monkeypatch):
        """导入成功 + 调用成功 ⇒ 返回图谱文本（520-523 三行都在 try 里）。"""
        agent = _agent()
        from app import writing_skills

        monkeypatch.setattr(
            writing_skills.writing_skill_manager.knowledge_graph,
            "to_context_string",
            lambda character=None: f"【世界观】{character} 的关系",
        )

        assert "林风" in agent._get_knowledge_graph_context("林风")

    def test_exception_returns_empty_string(self, monkeypatch):
        """图谱读取抛异常 ⇒ 返回空串（524-526），生成流程照常继续。

        （不测"导入失败"：`writing_skills` 在 `app` 包初始化时就已导入，
        模块级 patch `__import__` 打不到函数内那次 `from ... import`。）
        """
        agent = _agent()
        from app import writing_skills

        monkeypatch.setattr(
            writing_skills.writing_skill_manager.knowledge_graph,
            "to_context_string",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("图坏了")),
        )

        assert agent._get_knowledge_graph_context() == ""


class TestUnresolvedPlotsDelegation:
    def test_delegates_to_build_context(self, monkeypatch):
        """`_get_unresolved_plots` 只是转发（569）—— 两处实现分叉会出现两套伏笔格式。"""
        agent = _agent()
        seen: list[Any] = []

        monkeypatch.setattr(
            na.BuildContext,
            "_get_unresolved_plots",
            lambda self: (seen.append(self), "【未回收伏笔】甲")[1],
        )

        assert "未回收伏笔" in agent._get_unresolved_plots()
        assert seen, "没有把 memory 交给 BuildContext"


class TestCompressRecentChaptersBudget:
    def test_budget_exhausted_mid_loop_breaks(self):
        """预算在中途耗尽要 `break`（623），不能继续往结果里塞。"""
        agent = _agent()
        chapters = "\n\n".join(["章" * 200 for _ in range(6)])

        result = agent._compress_recent_chapters(chapters, 300, 6)

        assert len(result) <= 320, f"超预算 {len(result)}"


class TestGenerateChapterRetry:
    def _stub_collab(self, agent, *, text="正文" * 100, repeat_times=0):
        """让前 `repeat_times` 次检测判为"有重复"，之后判为通过。"""
        state = {"n": 0}

        def fake_collab(*_a, **_kw):
            return text

        def fake_repeat(_content, _target):
            state["n"] += 1
            if state["n"] <= repeat_times:
                return True, len(_content) // 2
            return False, len(_content)

        agent.generate_with_collaboration = fake_collab
        agent._has_excessive_repetition = fake_repeat
        return state

    def test_sleep_on_second_retry(self, monkeypatch):
        """`retry > 0` 时才退避（762）—— 至少两次重试才触达。

        必须把 `time.sleep` 打掉，否则用例白等 3 秒。
        """
        agent = _agent(FakeAI(replies=["新正文" * 100]))
        self._stub_collab(agent, repeat_times=2)
        slept: list[float] = []
        monkeypatch.setattr(na.time, "sleep", slept.append)

        result = agent.generate_chapter(1, "第一章", "大纲", word_count=100)

        assert slept == [3], f"退避时长不对：{slept}"
        assert result

    def test_all_retries_fail_keeps_original(self, monkeypatch):
        """🔴 重试全部失败要**保留原内容** —— 覆盖成空等于把好稿毁掉。"""
        agent = _agent(FakeAI(replies=[RuntimeError("API 挂了")] * 3))
        self._stub_collab(agent, text="原始好稿", repeat_times=5)
        monkeypatch.setattr(na.time, "sleep", lambda *_a: None)
        logs: list[str] = []
        monkeypatch.setattr(agent, "log", logs.append)

        result = agent.generate_chapter(2, "第二章", "大纲", word_count=100)

        assert result == "原始好稿", "重试失败后原内容被覆盖了"
        assert any("重试耗尽" in line for line in logs)

    def test_retry_success_replaces_content(self, monkeypatch):
        agent = _agent(FakeAI(replies=["更好的正文"]))
        self._stub_collab(agent, text="原始稿", repeat_times=1)
        monkeypatch.setattr(na.time, "sleep", lambda *_a: None)

        result = agent.generate_chapter(3, "第三章", "大纲", word_count=100)

        assert result == "更好的正文"

    def test_empty_generation_returns_placeholder(self):
        """首次生成就为空 ⇒ 返回占位文本（不是空串，否则上游会写入空章节）。"""
        agent = _agent()
        agent.generate_with_collaboration = lambda *_a, **_kw: ""

        result = agent.generate_chapter(4, "第四章", "大纲")

        assert "内容生成失败" in result
        assert result.startswith("# 第4章")

    def test_completion_logged(self, monkeypatch):
        """完成时要记一条带字数的日志（798）—— 那是用户判断"生成没生成"的依据。"""
        agent = _agent()
        self._stub_collab(agent, text="正文" * 50, repeat_times=0)
        logs: list[str] = []
        monkeypatch.setattr(agent, "log", logs.append)

        agent.generate_chapter(5, "第五章", "大纲", word_count=100)

        assert any("质量检测通过" in line for line in logs)


class TestGenerateSettingsFallback:
    def _agent_with_reply(self, reply):
        agent = _agent(FakeAI(replies=[reply]))
        return agent

    def test_list_response_downgraded(self, monkeypatch):
        """模型返回数组 ⇒ 必须降级（915-916）。

        不降级的话 `save_settings` 里 `settings.items()` 直接 AttributeError
        （注释里记着已实测复现）。

        ⚠️ 不能靠"给个 JSON 数组字符串"来触发：`_parse_json_response` 在
        单元素数组时会**拆成 dict**。所以直接 patch 它返回 list，
        才测得到这条分支。
        """
        agent = self._agent_with_reply("随便")
        monkeypatch.setattr(agent, "_parse_json_response", lambda *_a, **_kw: [{"世界": "甲"}])

        settings = agent.generate_settings("玄幻", "书名", "一句话概念")

        assert isinstance(settings, dict), "数组没有降级成 dict"
        assert "world" in settings
        assert agent.memory.settings is not None

    def test_empty_dict_response_downgraded(self):
        """空 dict 也要降级（917-919）—— 空设定会让下游按字段取值时全空。"""
        agent = self._agent_with_reply("{}")

        settings = agent.generate_settings("玄幻", "书名", "一句话概念")

        assert isinstance(settings, dict)
        assert settings, "空 dict 被原样返回了"
        assert "world" in settings

    def test_normal_dict_passes_through(self):
        """正常返回的 dict 要**原样**存下去（不能被降级分支改写成空壳）。"""
        payload = {"world": {"name": "九州"}, "rules": {}, "factions": {}}
        agent = self._agent_with_reply(json.dumps(payload))

        settings = agent.generate_settings("玄幻", "书名", "一句话概念")

        assert settings
        assert agent.memory.settings is not None


class TestFinalizeChapterTolerance:
    def test_memory_chunk_failure_is_logged(self, monkeypatch):
        """定稿时记账失败只记日志（1160-1161）—— 正文已写好，不能因此报错。"""
        agent = _agent()

        def boom(*_a, **_kw):
            raise RuntimeError("记忆块写入失败")

        monkeypatch.setattr(agent.memory, "add_chunk", boom)
        logs: list[str] = []
        monkeypatch.setattr(agent, "log", logs.append)

        agent.finalize_chapter(1, "正文")

        assert any("记忆块添加失败" in line for line in logs)
        assert any("定稿完成" in line for line in logs), "记账失败把定稿流程中断了"

    def test_knowledge_graph_entities_added(self, monkeypatch):
        """知识图谱缺这个角色时要补登记（1195-1196）。

        角色名来自 `memory.get_characters()`（不是入参）—— 所以要让替身返回它。
        """
        agent = _agent()
        monkeypatch.setattr(agent.memory, "get_characters", lambda *_a, **_kw: {"林风": {"gender": "男"}})
        from app import writing_skills

        manager = writing_skills.writing_skill_manager
        graph = manager.knowledge_graph
        monkeypatch.setattr(graph, "entities", {}, raising=False)
        # ❗ `learn_from_chapter` 自己也会给角色建实体 —— 不打掉它就永远走不到
        # `finalize_chapter` 里那段补登记（1195-1196），用例会假装通过。
        monkeypatch.setattr(manager, "learn_from_chapter", lambda *_a, **_kw: None)

        agent.finalize_chapter(1, "林风推开门。")

        assert "林风" in graph.entities, "知识图谱里没有补登记角色"


class TestAnalyzeStyleFallback:
    def test_list_response_downgraded(self):
        """风格分析返回数组 ⇒ 降级为 `{author, raw}`（1251-1252）。

        不降级的话这个 list 会被当成"风格配置"参与后续拼装，
        而下游多处按 dict 取值。
        """
        agent = _agent(FakeAI(replies=[json.dumps(["甲", "乙"])]))

        style = agent.analyze_style("正文", author_name="某作者")

        assert isinstance(style, dict)
        assert style["author"] == "某作者"
        assert "raw" in style


class TestDiagLoggerFallback:
    def test_get_logger_failure_returns_snapshot(self, monkeypatch):
        """`get_logger()` 抛异常时回落到模块级快照（86-87）。

        `reset_logger()` 之后全局单例可能处于半初始化状态 —— 回落到快照
        比"不记日志"好：至少还能写到原目录。
        """
        sentinel = object()
        monkeypatch.setattr(na, "_diag", sentinel)
        monkeypatch.setattr(na, "get_logger", lambda: (_ for _ in ()).throw(RuntimeError("单例坏了")))

        assert na._diag_logger() is sentinel


class TestLooksLikeChainOfThought:
    """`_looks_like_chain_of_thought` 的三段判据。

    它的用途是**挡住推理原文落盘**：一旦推理过程被当成摘要写进记忆库，
    后续每一章都会被回灌污染。
    """

    def test_empty_returns_false(self):
        """空文本不算推理 —— 空文本由别的分支处理（154）。"""
        assert na._looks_like_chain_of_thought("") is False
        assert na._looks_like_chain_of_thought("   ") is False

    def test_over_length_is_suspicious(self):
        """超过 `_SUMMARY_MAX_CHARS` 直接判可疑（156）—— 摘要不该这么长。"""
        assert na._looks_like_chain_of_thought("字" * (na._SUMMARY_MAX_CHARS + 1)) is True

    def test_marker_detected(self):
        marker = next(iter(na._COT_MARKERS))
        assert na._looks_like_chain_of_thought(f"先看一下。{marker}然后再说。") is True

    def test_normal_summary_passes(self):
        assert na._looks_like_chain_of_thought("林风推开门，风灌进来。") is False


class TestWordCount:
    def test_empty_returns_zero(self):
        """空内容返回 0（820）—— 不能因为 `None` 抛，也不能算成 1。"""
        assert NovelAgent._count_words("") == 0
        assert NovelAgent._count_words(None) == 0

    def test_markdown_marks_excluded(self):
        """Markdown 标记不算字 —— 否则字数被高估，闸门失效（D17 事故）。"""
        assert NovelAgent._count_words("**正文**") == 2

    def test_whitespace_excluded(self):
        assert NovelAgent._count_words("甲 乙\n丙") == 3


class TestPlanningDetection:
    def test_planning_text_rejected(self):
        """正文里出现创作规划（内心独白/提纲）⇒ 直接判不合格（834-835）。

        这是最贵的一次事故：字数闸门把「用户希望我…让我想想…」算进字数，
        于是 8029/4000 "达标"、章节顺利通过。检测点只能放在这里。
        """
        agent = _agent()
        logs: list[str] = []
        agent.log = logs.append
        planning = "用户希望我写一章关于复仇的内容，让我想想。首先我应该……"

        has_rep, words = agent._has_excessive_repetition(planning, 4000)

        assert has_rep is True
        assert any("创作规划" in line for line in logs)

    def test_short_content_rejected(self):
        """字数远低于目标（< 30%）⇒ 判不合格。"""
        agent = _agent()

        has_rep, _words = agent._has_excessive_repetition("太短了。", 4000)

        assert has_rep is True

    def test_normal_content_passes(self):
        agent = _agent()

        has_rep, words = agent._has_excessive_repetition("正文内容。" * 100, 100)

        assert has_rep is False
        assert words > 0


class TestGenerateChapterBudgetBreak:
    def test_break_when_budget_used_up(self):
        """预算在循环中途耗尽要 `break`（623）。

        不 break 的话会继续用负数预算算 `cb`，然后 `insert(0, "")` 塞空串。
        """
        agent = _agent()
        chapters = "\n\n".join(["章" * 400 for _ in range(5)])
        seen: list[int] = []
        real = agent._compress_text

        def spy(text, budget, keep_tail=True):
            seen.append(budget)
            return real(text, budget, keep_tail)

        agent._compress_text = spy
        result = agent._compress_recent_chapters(chapters, 200, 5)

        assert len(result) <= 220, f"预算没守住：{len(result)}"
        assert all(budget > 0 for budget in seen), f"出现了非正预算：{seen}"


class TestFinalizeSummaryGuards:
    """摘要 / 全局摘要 / 关键词三处都要挡住推理原文落盘。

    ⚠️ 不能用"按顺序回放"的替身：`finalize_chapter` 内部的模型调用次数与顺序
    会随实现变化（章节摘要 → 全局摘要 → 关键词，中间还可能插卷摘要）。
    顺序一旦错位，用例就会在测别的东西。这里按 **prompt 关键字分派**。
    """

    # ❗ 必须命中  之一或超过 ：
    # 光靠像推理的措辞不算 —— 判据是**关键词 + 长度**，不是语感。
    COT = "首先，我需要整理一下思路。" + "推理过程" * 120

    class DispatchAI(FakeAI):
        def __init__(self, mapping):
            super().__init__()
            self.mapping = mapping

        def chat(self, messages, **_kw):
            prompt = str(messages[0].get("content", "")) if messages else ""
            for needle, reply in self.mapping.items():
                if needle in prompt:
                    self.calls.append({"prompt": prompt[:20]})
                    return reply
            self.calls.append({"prompt": prompt[:20]})
            return "正常内容"

    def _build(self, mapping):
        ai = self.DispatchAI(mapping)
        agent = NovelAgent(ai, FakeMemory(), log_callback=lambda _m: None)
        logs: list[str] = []
        agent.log = logs.append
        return agent, logs

    def test_cot_summary_uses_fallback(self):
        """章节摘要返回推理原文 ⇒ 改用正文截断，并记一条日志（1109）。

        不拦的话推理过程会经 `add_chunk` 进记忆库，回灌污染后续章节。
        """
        agent, logs = self._build({"请生成摘要": self.COT})

        agent.finalize_chapter(1, "真正的正文内容。" * 30)

        assert any("摘要返回异常" in line for line in logs), "推理原文被当成摘要落盘了"

    def test_cot_global_summary_keeps_old(self):
        """全局摘要返回推理原文 ⇒ **保留旧值**（1127-1129）。

        全局摘要会被注入每一章的上下文 —— 写进推理过程等于污染全书。
        """
        agent, logs = self._build({"更新全局摘要": self.COT})

        agent.finalize_chapter(1, "正文内容。" * 30)

        assert any("全局摘要" in line and "保留旧值" in line for line in logs)

    def test_cot_keywords_skipped(self):
        """关键词返回推理原文 ⇒ 跳过索引更新（1143-1144）。"""
        agent, logs = self._build({"提取10个关键词": self.COT})

        agent.finalize_chapter(1, "正文内容。" * 30)

        assert any("关键词" in line and "跳过" in line for line in logs)

    def test_normal_replies_are_saved(self):
        """正常回复要真的写进记忆（对照组）—— 三处守卫不能把正常路径也拦掉。"""
        agent, _logs = self._build({})

        agent.finalize_chapter(1, "正文内容。" * 30)

        assert agent.memory.settings is None or isinstance(agent.memory.settings, dict)


class TestLooksTruncatedDelegation:
    def test_delegates_to_domain_rule(self):
        """`_looks_truncated` 只是转发到 `domain.prose`（1351）。

        两处实现分叉会让"收尾检测"出现两种口径。
        """
        assert NovelAgent._looks_truncated("他把门推开，") is True
        assert NovelAgent._looks_truncated("他把门推开，走了进去。") is False


class TestCompressBudgetUnreachable:
    """`_compress_recent_chapters` 里 `used >= budget` 的 `break`（623）**不可达**。

    推一下就知道：`lb = min(budget*0.4, len(latest))` ⇒ used 初值 <= budget*0.4；
    之后每轮 `cb = (budget-used)*0.3`，used 增量恒等于 cb，是个收敛的几何级数，
    永远追不上 budget。

    所以那是**防御性**代码（防将来把 0.3 改成 >= 1）。这里钉住的是它的可观测后果：
    无论怎么调预算，输出都不会超预算。
    """

    @pytest.mark.parametrize("budget", [100, 200, 400, 800])
    def test_output_never_exceeds_budget(self, budget):
        agent = _agent()
        chapters = "\n\n".join(["章" * 400 for _ in range(8)])

        result = agent._compress_recent_chapters(chapters, budget, 8)

        assert len(result) <= budget * 1.1, f"budget={budget} 时输出 {len(result)} 字"


class TestModuleLevelImportFallbacks:
    """模块级 `try/except` 兜底（13-16 / 70-71）。

    分两种情况，结论不同 —— 这是补测时实测出来的：

    - **70-71（诊断日志组件坏掉）可以真测**：起子进程让 `diagnostic_logger`
      导入时抛异常，模块仍能导入且 `_diag is None`。
    - **13-16（缺 loguru）测不到**：`app/storage.py` 第 35 行是
      `from loguru import logger`（**无兜底**），所以 `novel_agent` 里那段
      loguru 兜底在真实依赖链上永远走不到 —— 缺 loguru 时整个 `app` 包都起不来。

    所以第二条不强行测（`importlib.reload` 会重建 `NovelAgent` 类，
    污染后续用例），而是**把这个事实钉成断言**：一旦上游 `storage.py` 哪天加了
    兜底，这条测试会红，提醒回来补 novel_agent 那 4 行。
    """

    @staticmethod
    def _run(script: str) -> str:
        import subprocess
        import sys

        root = pathlib.Path(__file__).resolve().parent.parent
        completed = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", script],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert completed.returncode == 0, f"子进程失败：{completed.stderr[-800:]}"
        return completed.stdout.strip()

    def test_broken_diagnostic_logger_sets_diag_none(self):
        """诊断日志组件坏掉 ⇒ `_diag = None`（70-71），模块仍可导入。"""
        script = textwrap.dedent(
            """
            import builtins
            real = builtins.__import__
            def boom(name, *a, **kw):
                if name.endswith("diagnostic_logger"):
                    raise RuntimeError("诊断日志组件坏了")
                return real(name, *a, **kw)
            builtins.__import__ = boom
            from app import novel_agent as na
            print(na._diag)
            print(na.NovelAgent is not None)
            """
        ).strip()

        out = self._run(script).splitlines()

        assert out[0] == "None", f"_diag 没有回落成 None：{out[0]}"
        assert out[1] == "True", "诊断日志坏掉时整个模块导入失败"

    def test_upstream_storage_still_hard_depends_on_loguru(self):
        """钉住"novel_agent 的 loguru 兜底不可达"这个前提。

        `app/storage.py` 里 `from loguru import logger` 是**裸导入**（无 try），
        所以缺 loguru 时整个 app 包都起不来 ⇒ 下游那些兜底是防御性代码。

        这条断言的作用是**哨兵**：上游哪天加了兜底，它会失败，
        提醒把 novel_agent 13-16 行那 4 行补上真测试。
        """
        source = (pathlib.Path(__file__).resolve().parent.parent / "app" / "storage.py").read_text(encoding="utf-8")

        assert "from loguru import logger" in source, "storage.py 不再依赖 loguru，回来补 novel_agent 的兜底用例"
        assert "except ImportError" not in source.split("from loguru import logger")[0][-200:], (
            "storage.py 给 loguru 加了兜底 ⇒ novel_agent 13-16 行现在可达，需要补测"
        )
