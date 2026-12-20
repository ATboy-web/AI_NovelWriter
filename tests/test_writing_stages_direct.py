"""`app.application.writing_stages` 的**直接**测试：四个写作阶段各自独立可验。

此前这个模块只有 45% 的行被"自己"覆盖，其余靠 `test_novel_agent_*` 的整链编排
顺带跑到。但它是"每个 Agent 怎么拼提示词、怎么校验返回"的**唯一实现**，
改一行提示词就可能让整本书的语气变掉，而集成测试只断言"出了稿"。

本文件按阶段拆开，钉住四类契约：
- 场景/情节/正文/评审/修订各自的**输入依赖**（settings 形状、主角锁定、前一章衔接）；
- 提示词里必须出现的关键段落（少一段就是"输入太薄"）；
- 失败形态（评审拿到非 JSON ⇒ 分数必须是 None，不许回落成 70）；
- 修订稿过短 ⇒ 保留原文（不能把半截稿写进书里）。
"""

from __future__ import annotations

import json

import pytest

from app.application.writing_stages import (
    AnalyzePlot,
    BuildWorldScene,
    EvaluateReview,
    GenerateDraft,
    ReviseDraft,
    StageDeps,
)


class _Memory:
    def __init__(self, settings=None, meta=None, novel_dir=None):
        self._settings = settings
        self._meta = meta or {}
        self.novel_dir = novel_dir

    def get_settings(self):
        return self._settings

    def get_meta(self, key, default=""):
        return self._meta.get(key, default)


class _AI:
    def __init__(self, response="", error: Exception | None = None):
        self.response = response
        self.error = error
        self.calls: list[dict] = []

    def chat(self, messages, **kwargs):
        self.calls.append({"messages": messages, **kwargs})
        if self.error is not None:
            raise self.error
        return self.response


def _deps(ai=None, memory=None, long_chapter=None, context="上下文", style="冷峻", model="m") -> StageDeps:
    return StageDeps(
        ai=ai or _AI(),
        memory=memory or _Memory(),
        log=lambda _m: None,
        build_context=lambda *_a, **_kw: context,
        writing_style=lambda: style,
        long_chapter=long_chapter,
        model_name=model,
    )


# ------------------------------------------------------------ BuildWorldScene


class TestBuildWorldScene:
    def test_known_regions_limited_to_three(self):
        deps = _deps(memory=_Memory({"world": {"已知区域": ["甲", "乙", "丙", "丁"]}}))

        assert BuildWorldScene(deps).execute(1, {}) == "世界观场景: 甲, 乙, 丙"

    def test_string_region_treated_as_single(self):
        """写成字符串时当**一个**区域 —— 否则 `join` 会把字逐字拆开。"""
        deps = _deps(memory=_Memory({"world": {"已知区域": "青云山"}}))

        assert BuildWorldScene(deps).execute(1, {}) == "世界观场景: 青云山"

    def test_blank_items_dropped(self):
        deps = _deps(memory=_Memory({"world": {"已知区域": ["甲", "  ", "", "乙"]}}))

        # 先按前三项截断、再清理空白 ⇒ 只剩「甲」（乙 在第四位，本来就不该出现）
        assert BuildWorldScene(deps).execute(1, {}) == "世界观场景: 甲"

    def test_tuple_accepted(self):
        deps = _deps(memory=_Memory({"world": {"已知区域": ("甲", "乙")}}))

        assert "甲, 乙" in BuildWorldScene(deps).execute(1, {})

    @pytest.mark.parametrize(
        "settings",
        [
            None,
            "不是字典",
            {"world": "不是字典"},
            {"world": {"已知区域": {"甲": 1}}},
            {"world": {"已知区域": 123}},
            {},
        ],
    )
    def test_untrusted_shapes_return_empty(self, settings):
        """`settings.json` 是用户可编辑的，形状不可信 —— 一律降级为空串，不抛。"""
        deps = _deps(memory=_Memory(settings))

        assert BuildWorldScene(deps).execute(1, {}) == ""


# ------------------------------------------------------------------ AnalyzePlot


class TestAnalyzePlotShortOutline:
    @pytest.mark.parametrize(("chapter", "expected"), [(1, "opening"), (3, "opening")])
    def test_opening_for_first_chapters(self, chapter, expected):
        assert AnalyzePlot(_deps()).execute(chapter, "标题", "太短")["type"] == expected

    def test_ending_on_tens(self):
        """第 10/20/… 章按"卷末收束"处理，节奏才能对上。"""
        assert AnalyzePlot(_deps()).execute(10, "标题", "太短")["type"] == "ending"

    def test_default_writing(self):
        assert AnalyzePlot(_deps()).execute(5, "标题", "太短")["type"] == "writing"


class TestAnalyzePlotWithAI:
    def test_dict_response_normalized(self):
        ai = _AI(json.dumps({"type": "action", "pace": "fast", "foreshadowing": ["刀"]}, ensure_ascii=False))
        deps = _deps(ai=ai)

        result = AnalyzePlot(deps).execute(4, "标题", "这是一段足够长的大纲内容，用来触发 AI 分支。")

        assert result["type"] == "action"
        assert ai.calls[0]["thinking_enabled"] is False, "情节分析不该开思考（慢且容易空）"

    def test_non_dict_response_falls_back(self):
        """AI 返回顶层数组 ⇒ 非 dict ⇒ 走默认值（不能把 list 交给下游 `.get`）。"""
        result = AnalyzePlot(_deps(ai=_AI("[1, 2, 3]"))).execute(
            4, "标题", "这是一段足够长的大纲内容，用来触发 AI 分支。"
        )

        assert result == {"type": "writing", "pace": "medium", "foreshadowing": []}

    def test_exception_logged_and_falls_back(self):
        logs: list[str] = []
        deps = _deps(ai=_AI(error=RuntimeError("网络断了")))
        deps.log = logs.append

        result = AnalyzePlot(deps).execute(4, "标题", "这是一段足够长的大纲内容，用来触发 AI 分支。")

        assert result["type"] == "writing"
        assert any("分析失败" in line for line in logs), "就地吞掉异常却没有任何日志"


# ---------------------------------------------------------------- GenerateDraft


class TestGenerateDraft:
    def test_builds_context_when_missing(self):
        built: list[int] = []
        deps = _deps(ai=_AI("正文"))
        deps.build_context = lambda chapter, *a, **kw: built.append(chapter) or "自动上下文"

        GenerateDraft(deps).execute(2, "标题", "大纲", 1000)

        assert built == [2]

    def test_protagonist_lock_in_system(self):
        ai = _AI("正文")
        deps = _deps(ai=ai, memory=_Memory(meta={"protagonist": "林寒"}))

        GenerateDraft(deps).execute(2, "标题", "大纲", 1000)

        assert "主角锁定" in ai.calls[0]["system"]
        assert "林寒" in ai.calls[0]["system"]

    def test_prev_ending_extracted_from_context(self):
        """没显式给 `prev_ending` 时，从上下文里捞「前一章结尾」块。"""
        ai = _AI("正文")
        context = "【前一章·第1章结尾 — 必须衔接】\n上一章的最后一句。\n【其他】"
        deps = _deps(ai=ai, context=context)

        GenerateDraft(deps).execute(2, "标题", "大纲", 1000)

        user_content = ai.calls[0]["messages"][0]["content"]
        assert "上一章的最后一句。" in user_content, "没有从上下文里提取前一章结尾"

    def test_prev_ending_given_uses_direct_branch(self):
        ai = _AI("正文")
        deps = _deps(ai=ai)

        GenerateDraft(deps).execute(2, "标题", "大纲", 1000, prev_ending="结尾句。")

        assert ai.calls[0]["messages"][0]["content"].startswith("【前一章结尾")

    def test_long_chapter_delegated(self):
        called: list[tuple] = []

        def long_chapter(*args):
            called.append(args)
            return "长章正文"

        deps = _deps(ai=_AI("不该用到"), long_chapter=long_chapter)

        result = GenerateDraft(deps).execute(2, "标题", "大纲", 4000)

        assert result == "长章正文"
        assert called, "超过 3000 字却没有交给分段续写"

    def test_normal_call_disables_reasoning_fallback(self):
        ai = _AI("正文内容")
        deps = _deps(ai=ai)

        result = GenerateDraft(deps).execute(2, "标题", "大纲", 1200)

        assert result == "正文内容"
        assert ai.calls[0]["allow_reasoning_fallback"] is False, "正文不许拿思考笔记当成品"
        assert ai.calls[0]["max_tokens"] >= 8192

    def test_empty_response_returns_empty_string(self):
        assert GenerateDraft(_deps(ai=_AI(""))).execute(2, "标题", "大纲", 1200) == ""


# ---------------------------------------------------------------- EvaluateReview


class TestEvaluateReview:
    def _review_ai(self, payload) -> _AI:
        return _AI(payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False))

    def test_feedback_section_injected(self):
        ai = self._review_ai({"overall_score": 80, "issues": [], "suggestions": []})
        deps = _deps(ai=ai)

        EvaluateReview(deps).execute(2, "正文", previous_feedback="上轮问题: 节奏慢")

        assert "上次审校反馈" in ai.calls[0]["system"]

    def test_long_content_reviewed_in_full(self):
        """6000 字以内不退化为抽样：整章全文一次送审（抽样会漏中段）。"""
        ai = self._review_ai({"overall_score": 80})
        deps = _deps(ai=ai)

        EvaluateReview(deps).execute(2, "字" * 6000)

        prompt = ai.calls[0]["messages"][0]["content"]
        assert "中间省略" not in prompt
        assert "字" in prompt and len(prompt) >= 6000

    def test_score_parsed(self, tmp_path):
        deps = _deps(
            ai=self._review_ai({"overall_score": 88, "issues": ["a"], "suggestions": ["b"], "strengths": ["c"]}),
            memory=_Memory(novel_dir=tmp_path),
        )

        result = EvaluateReview(deps).execute(2, "正文")

        assert result["overall_score"] == 88
        assert result["issues"] == ["a"]

    def test_invalid_json_gives_none_not_seventy(self, tmp_path):
        """🔴 解析不出来 ⇒ 分数必须是 None。回落成 70 会把"评审失败"记成"及格"。"""
        deps = _deps(ai=_AI("完全不是 JSON"), memory=_Memory(novel_dir=tmp_path))

        result = EvaluateReview(deps).execute(2, "正文")

        assert result["overall_score"] is None
        assert result.get("error"), "评审失败必须带可读原因"

    def test_parser_raising_is_treated_as_failure(self, monkeypatch, tmp_path):
        """解析器自己抛错（超长数字串会抛 ValueError）⇒ 记成评审失败，不冒出主流程。"""
        import app.application.writing_stages as ws

        monkeypatch.setattr(ws, "parse_json_response", lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("超长数字")))
        deps = _deps(ai=_AI('{"overall_score": 90}'), memory=_Memory(novel_dir=tmp_path))

        result = EvaluateReview(deps).execute(2, "正文")

        assert result["overall_score"] is None

    def test_non_dict_parse_result_flagged(self, monkeypatch, tmp_path):
        """解析出顶层数组 ⇒ 必须标成类型异常并给 None（不能拿 list 当评分）。"""
        import app.application.writing_stages as ws

        monkeypatch.setattr(ws, "parse_json_response", lambda *_a, **_kw: [1, 2])
        deps = _deps(ai=_AI("[1, 2]"), memory=_Memory(novel_dir=tmp_path))

        result = EvaluateReview(deps).execute(2, "正文")

        assert result["overall_score"] is None
        assert "类型异常" in str(result.get("error"))

    def test_criteria_failure_does_not_abort(self, monkeypatch, tmp_path):
        """技能库判据取不到 ⇒ 用最小判据继续评，不能整章放弃评审。"""
        import app.writing_presets as presets

        def boom():
            raise RuntimeError("判据库坏了")

        monkeypatch.setattr(presets, "review_criteria", boom)
        logs: list[str] = []
        deps = _deps(ai=self._review_ai({"overall_score": 75}), memory=_Memory(novel_dir=tmp_path))
        deps.log = logs.append

        result = EvaluateReview(deps).execute(2, "正文")

        assert result["overall_score"] == 75
        assert any("最小判据" in line for line in logs)


# ------------------------------------------------------------------ ReviseDraft


class TestReviseDraft:
    def test_prompt_contains_review_lists(self):
        ai = _AI("修订后的完整正文。" * 20)
        deps = _deps(ai=ai)

        ReviseDraft(deps).execute(
            2,
            "原文。" * 20,
            {"strengths": ["优点"], "issues": ["问题"], "suggestions": ["建议"]},
            "大纲",
        )

        prompt = ai.calls[0]["messages"][0]["content"]
        assert "优点" in prompt and "问题" in prompt and "建议" in prompt

    def test_context_built_when_missing(self):
        built: list[int] = []
        deps = _deps(ai=_AI("修订稿" * 30))
        deps.build_context = lambda chapter, *a, **kw: built.append(chapter) or "自动上下文"

        ReviseDraft(deps).execute(2, "原文。" * 30, {}, "大纲")

        assert built == [2]

    def test_protagonist_and_prev_ending_hints(self):
        ai = _AI("修订稿" * 30)
        deps = _deps(ai=ai, memory=_Memory(meta={"protagonist": "林寒"}))

        ReviseDraft(deps).execute(2, "原文。" * 30, {}, "大纲", prev_ending="上一章最后一句。")

        system = ai.calls[0]["system"]
        assert "林寒" in system
        assert "上一章最后一句。" in system

    def test_original_up_to_limit_sent_in_full(self):
        """≤12000 字原文全文进入修订提示词（不再 5000 字就抽样）。"""
        ai = _AI("修订稿" * 2000)
        original = "原" * 8000
        deps = _deps(ai=ai)

        ReviseDraft(deps).execute(2, original, {}, "大纲")

        prompt = ai.calls[0]["messages"][0]["content"]
        assert "中间省略" not in prompt
        assert len(prompt) >= 8000

    def test_very_long_original_sampled_with_notice(self):
        """超过 12000 字才抽样，并明确告知"未展示部分必须原样保留"。"""
        ai = _AI("修订稿" * 5000)
        original = "原" * 16000
        deps = _deps(ai=ai)

        ReviseDraft(deps).execute(2, original, {}, "大纲")

        prompt = ai.calls[0]["messages"][0]["content"]
        assert "中间省略" in prompt
        assert "未展示部分必须原样保留" in prompt
        assert len(prompt) < 16000

    def test_short_revision_keeps_original(self):
        """修订稿不到原文一半 ⇒ 视为截断，保留原文（否则半截稿覆盖整章）。"""
        original = "原文。" * 500
        deps = _deps(ai=_AI("太短"))

        assert ReviseDraft(deps).execute(2, original, {}, "大纲") == original

    def test_empty_response_keeps_original(self):
        original = "原文。" * 500

        assert ReviseDraft(_deps(ai=_AI(""))).execute(2, original, {}, "大纲") == original

    def test_reasoning_fallback_disabled(self):
        ai = _AI("修订稿" * 3000)
        deps = _deps(ai=ai)

        ReviseDraft(deps).execute(2, "原文。" * 500, {}, "大纲")

        assert ai.calls[0]["allow_reasoning_fallback"] is False, "修订稿不许拿思考笔记当成品"
