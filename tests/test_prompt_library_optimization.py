"""集中提示词库、审校分块、长章注入与题材/风格档案的回归（2026-12-20 优化）。"""

from __future__ import annotations

import json

import pytest

from app.application.long_chapter import GenerateLongChapter
from app.application.writing_stages import EvaluateReview, GenerateDraft, StageDeps
from app.prompt_library import (
    GENRE_STYLE_HINTS,
    PROMPT_LIBRARY_VERSION,
    TEMPLATES,
    build_writer_system,
    fingerprint,
    fingerprints,
    genre_style_block,
    render,
)

_EXPECTED_FINGERPRINTS = {
    "characters": "0c5e8cb3eecd",
    "long_chapter": "45761152fc0a",
    "outline": "0a13e9eb40cd",
    "outline_continuation": "2aea1cf2db61",
    "plot_designer": "d1f21306071e",
    "reviewer": "fb5b5b797035",
    "reviser": "429d70855363",
    "settings": "b4963153c2c4",
    "writer": "efea997bad0b",
}


class _AI:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    def chat(self, messages, system="", **kwargs):
        self.calls.append({"messages": [dict(m) for m in messages], "system": system, "kwargs": kwargs})
        if not self.replies:
            return ""
        if len(self.replies) == 1:
            return self.replies[0]
        return self.replies.pop(0)


class _Mem:
    def __init__(self, novel_dir=None, meta=None, chars=None):
        self.novel_dir = novel_dir
        self._meta = meta or {}
        self._chars = chars or {}

    def get_meta(self, key, default=""):
        return self._meta.get(key, default)

    def get_characters(self):
        return self._chars

    def get_settings(self):
        return {}


def _deps(ai, memory=None):
    return StageDeps(
        ai=ai,
        memory=memory or _Mem(),
        log=lambda _m: None,
        build_context=lambda *_a, **_k: "",
        writing_style=lambda: "",
    )


# ====================================================================== 提示词库


class TestPromptLibrary:
    def test_version_and_fingerprints_are_pinned(self):
        assert PROMPT_LIBRARY_VERSION == "2026-12-20.1"
        assert fingerprints() == _EXPECTED_FINGERPRINTS
        assert all(fingerprint(name) == value for name, value in _EXPECTED_FINGERPRINTS.items())

    def test_writer_prompt_has_positive_first_and_de_ai_checks(self):
        text = TEMPLATES["writer"]
        assert "正向要求" in text and "必须避免的 AI 腔" in text
        assert "短句落锤" in text, "缺少节奏要求（writing-loop：短句落锤/长短交替）"
        assert "不是A，而是B" in text, "缺少二元对照自查（ZeroSlop/deai）"
        assert "写法对照" in text, "缺少正反 micro-example"
        assert "[[genre_block]]" in text and "[[style_sample_block]]" in text

    def test_reviewer_prompt_requires_actionable_evidence(self):
        text = TEMPLATES["reviewer"]
        assert "可定位" in text
        assert "二元对照" in text and "无依据引述" in text
        assert "[[criteria]]" in text
        assert "issues / suggestions 写法示例" in text

    def test_reviser_prompt_prefers_patch_and_fact_preservation(self):
        text = TEMPLATES["reviser"]
        assert "edits" in text and "逐字保留" in text
        assert "保留作者原有语气" in text

    def test_long_chapter_prompt_includes_rhythm_guidance(self):
        text = TEMPLATES["long_chapter"]
        assert "短句落锤" in text and "[[context]]" in text and "[[protagonist_hint]]" in text

    def test_render_handles_placeholders_and_missing(self):
        assert render("a[[x]]b[[y]]", x="1") == "a1b"
        assert render("no placeholder", x="1") == "no placeholder"


class TestGenreHints:
    @pytest.mark.parametrize(
        ("genre", "sub", "needle"),
        [
            ("玄幻", "东方玄幻", "力量体系"),
            ("都市", "", "生活质感"),
            ("科幻", "", "设定有边界"),
            ("悬疑", "", "线索公平"),
            ("言情", "现代言情", "情绪推进"),
        ],
    )
    def test_known_genres_get_specific_hint(self, genre, sub, needle):
        block = genre_style_block(genre, sub)
        assert "【题材特征】" in block and needle in block

    def test_unknown_or_empty_genre_falls_back(self):
        assert "保持大纲规定的题材语域" in genre_style_block("")
        assert "保持大纲规定的题材语域" in genre_style_block("不存在的题材")
        assert set(GENRE_STYLE_HINTS) >= {"玄幻", "都市", "科幻", "悬疑", "言情"}

    def test_genre_block_injected_into_writer_system(self):
        text = build_writer_system(genre_block=genre_style_block("玄幻"), word_count=1500)
        assert "【题材特征】（玄幻）" in text and "力量体系" in text
        assert "1500" in text


class TestWriterPromptInjectionFromMemory:
    def test_style_dna_injected_as_style_only_not_facts(self, tmp_path):
        (tmp_path / "风格DNA.json").write_text(
            json.dumps(
                {
                    "name": "测试指纹",
                    "person": "第一人称",
                    "tone": "冷峻克制",
                    "sentence": {"mean": 18, "cv": 0.4},
                    "favorite_marks": ["——"],
                    "banned_words": ["赋能"],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        ai = _AI("正文")
        memory = _Mem(novel_dir=tmp_path, meta={"genre": "悬疑", "sub_genre": "推理"})
        GenerateDraft(_deps(ai, memory)).execute(1, "标题", "一段大纲", 800)

        system = ai.calls[0]["system"]
        assert "【题材特征】（悬疑·推理）" in system
        assert "【作者风格 DNA】" in system and "第一人称" in system
        assert "只提供语气、节奏与人称，不提供事实" in system, "风格样例不得被当成事实来源"

    def test_no_dna_keeps_prompt_lean(self):
        ai = _AI("正文")
        GenerateDraft(_deps(ai, _Mem())).execute(1, "标题", "一段大纲", 800)
        assert "【作者风格 DNA】" not in ai.calls[0]["system"]

    def test_style_dna_read_failure_does_not_break_generation(self, tmp_path, monkeypatch):
        import app.style_dna as style_dna

        monkeypatch.setattr(style_dna, "load_style_dna", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("坏")))
        ai = _AI("正文")
        result = GenerateDraft(_deps(ai, _Mem(novel_dir=tmp_path))).execute(1, "标题", "大纲", 800)
        assert result == "正文"


# ====================================================================== PromptManager 收编


class TestPromptManagerFacade:
    def test_legacy_template_library_is_now_backed_by_single_source(self):
        from app.ai_client import PromptManager

        assert PromptManager.NOVEL_PROMPTS["writer"]["system"] == TEMPLATES["writer"]
        assert PromptManager.NOVEL_PROMPTS["reviewer"]["system"] == TEMPLATES["reviewer"]
        assert PromptManager.NOVEL_PROMPTS["reviser"]["system"] == TEMPLATES["reviser"]
        assert PromptManager.get_prompt("writer") == TEMPLATES["writer"]
        assert PromptManager.get_prompt("unknown") == ""

    def test_get_prompt_renders_placeholders(self):
        from app.ai_client import PromptManager

        rendered = PromptManager.get_prompt("settings")  # no placeholders
        assert rendered == TEMPLATES["settings"]
        rendered = PromptManager.get_prompt("outline", count=12)
        assert "为 12 章生成大纲" in rendered and "[[count]]" not in rendered


# ====================================================================== 审校分块与合并


class TestReviewChunking:
    def test_short_chapter_is_reviewed_once(self, tmp_path):
        ai = _AI(json.dumps({"overall_score": 88, "issues": ["节奏偏慢"], "suggestions": ["压缩"]}))
        record = EvaluateReview(_deps(ai, _Mem(novel_dir=tmp_path))).execute(1, "一" * 1000)
        assert len(ai.calls) == 1
        assert record["overall_score"] == 88

    def test_long_chapter_is_reviewed_in_chunks_and_merged(self, tmp_path):
        first = json.dumps(
            {"overall_score": 60, "issues": ["前半段问题"], "suggestions": ["改A"], "is_acceptable": False}
        )
        second = json.dumps(
            {"overall_score": 90, "issues": ["后半段问题"], "suggestions": ["改B"], "is_acceptable": True}
        )
        ai = _AI(first, second)
        record = EvaluateReview(_deps(ai, _Mem(novel_dir=tmp_path))).execute(2, "正文。" * 2500)

        assert len(ai.calls) == 2, "7000 字应分成两块全量审校"
        assert record["overall_score"] == pytest.approx(75.0)
        assert record["issues"] == ["[第1段] 前半段问题", "[第2段] 后半段问题"]
        assert record["suggestions"] == ["[第1段] 改A", "[第2段] 改B"]
        assert record["is_acceptable"] is False

    def test_any_chunk_failure_fails_whole_review(self, tmp_path):
        ai = _AI(json.dumps({"overall_score": 80}), json.dumps({"overall_score": None}))
        record = EvaluateReview(_deps(ai, _Mem(novel_dir=tmp_path))).execute(2, "正文。" * 2500)

        assert record["overall_score"] is None
        assert "分块审校第2块" in record["error"]

    def test_chunks_cover_all_content_without_ellipsis(self, tmp_path):
        content = "开头标记" + "中" * 6500 + "结尾标记"
        ai = _AI(json.dumps({"overall_score": 80}), json.dumps({"overall_score": 80}))
        EvaluateReview(_deps(ai, _Mem(novel_dir=tmp_path))).execute(2, content)

        joined = "\n".join(call["messages"][0]["content"] for call in ai.calls)
        assert "开头标记" in joined and "结尾标记" in joined
        assert "中间省略" not in joined


# ====================================================================== 长章路径


def _long_body(tag: str = "正文") -> str:
    return tag + "风从山口吹进来，带着湿冷的泥土味。他没有回头，只把手里的灯举高了一点。" * 6


class TestLongChapterPath:
    def test_first_segment_gets_full_context_not_1500_cut(self):
        ai = _AI(_long_body("甲"), _long_body("乙"))
        context = "上下文标记" + "细" * 4000
        agent = GenerateLongChapter(ai, _Mem(), log=lambda _m: None)

        result = agent.execute(1, "标题", "大纲", word_count=4000, context=context)

        first_system = ai.calls[0]["system"]
        assert context in first_system, "首段上下文被截断了"
        assert "严密续写" in first_system and "短句落锤" in first_system
        assert len(ai.calls) == 2
        assert "甲" in result and "乙" in result

    def test_later_segments_get_core_context_budget(self):
        ai = _AI(_long_body("甲"), _long_body("乙"))
        context = "上下文标记" + "细" * 5000
        agent = GenerateLongChapter(ai, _Mem(), log=lambda _m: None)
        agent.execute(1, "标题", "大纲", word_count=4000, context=context)

        second_system = ai.calls[1]["system"]
        assert "上下文标记" in second_system
        assert len(second_system) < len(context) + 1000, "后续段不应每段重复塞满整章上下文"

    def test_tools_are_injected_and_loop_executes_in_long_chapter(self):
        call_reply = json.dumps({"tool_calls": [{"name": "get_outline", "arguments": {"chapter_num": 3}}]})
        ai = _AI(call_reply, _long_body("续"))
        called: list[tuple[str, dict]] = []

        def call_tool(name, **kwargs):
            called.append((name, kwargs))
            return {"success": True, "result": "第三章大纲：夜渡"}

        agent = GenerateLongChapter(
            ai,
            _Mem(),
            log=lambda _m: None,
            available_tools=lambda: [{"name": "get_outline", "description": "获取章节大纲", "input_schema": {}}],
            call_tool=call_tool,
        )
        result = agent.execute(3, "夜渡", "大纲", word_count=2000, context="上下文")

        assert called == [("get_outline", {"chapter_num": 3})]
        assert "【可用工具（可选）】" in ai.calls[0]["system"]
        assert "续" in result and "tool_calls" not in result
