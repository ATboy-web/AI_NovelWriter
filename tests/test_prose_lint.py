"""确定性文风体检（W3）：`app.domain.prose` 的 `prose_metrics` / `prose_lint` 与配置接入层。

为什么要有"不调模型"的体检：审校模型的评分是主观的，同一章两次评审可能差 15 分。
把"对话占比、超长句、墙段、AI 腔副词密度、句首过渡词、比喻密度、全知出戏词"
这 7 类可数指标抽成纯函数，结果可复现、可测试、可进记录，审校拿它当客观输入。

本文件钉住：
- 指标口径（对话只数引号内、句长中文按字/英文按词、密度按每千字）；
- 7 类结论各自的触发条件与严重度（只有全知出戏词是 critical）；
- 阈值可被调用方局部覆盖，中文/英文各一套默认；
- `LintReport` 的序列化/渲染形状；
- 配置层 `prose_check` 的开关、题材覆盖与容错；
- `EvaluateReview` 把体检注入审校提示词并写进评审记录。
"""

from __future__ import annotations

import json
import time

import pytest

from app.domain.prose import (
    AI_ADVERBS_ZH,
    DEFAULT_THRESHOLDS,
    DEFAULT_THRESHOLDS_EN,
    METAPHOR_MARKERS_ZH,
    OMNISCIENT_TERMS_ZH,
    TRANSITION_BLACKLIST_ZH,
    LintIssue,
    LintReport,
    detect_language,
    prose_lint,
    prose_metrics,
    thresholds_for,
)


class TestLanguageDetection:
    def test_chinese_text_is_zh(self):
        assert detect_language("林风推开门，屋里一片漆黑。") == "zh"

    def test_english_text_is_en(self):
        assert detect_language("The wind howled through the empty valley.") == "en"

    def test_blank_defaults_to_zh(self):
        assert detect_language("") == "zh"
        assert detect_language("   \n  ") == "zh"
        assert detect_language(None) == "zh"

    def test_mixed_text_threshold(self):
        # 汉字占比不到 15% ⇒ 当英文处理
        assert detect_language("Chapter 1: The Beginning 第一章") == "en"
        assert detect_language("Chapter 1: The Beginning 第一章 风起云涌 天黑") == "zh"


class TestInternalHelpers:
    def test_cjk_ratio_of_blank_text_is_zero(self):
        from app.domain.prose import _cjk_ratio

        assert _cjk_ratio("   \n\t") == 0.0
        assert _cjk_ratio(None) == 0.0

    def test_split_sentences_handles_newline_and_unterminated_tail(self):
        from app.domain.prose import _split_sentences

        assert _split_sentences("第一句没有标点\n第二句。", "zh") == ["第一句没有标点", "第二句。"]
        assert _split_sentences("句尾没有标点", "zh") == ["句尾没有标点"]

    def test_count_terms_skips_empty_terms(self):
        from app.domain.prose import _count_terms

        hits = _count_terms("仿佛仿佛缓缓", ["", None, "仿佛", "缓缓", "没出现"])

        assert hits == {"仿佛": 2, "缓缓": 1}

    def test_first_snippet_case_insensitive_fallback_and_missing(self):
        from app.domain.prose import _first_snippet

        assert _first_snippet("The quick brown fox", "QUICK") == "The quick brown fox"
        assert _first_snippet("The quick brown fox", "不存在") == ""


class TestMetricsShape:
    def test_known_small_sample(self):
        text = "“你来了。”他说。\n\n风很冷。"
        metrics = prose_metrics(text)

        assert metrics["language"] == "zh"
        assert metrics["chars"] == 13
        assert metrics["paragraph_count"] == 2
        # “你来了。”他说。 → 切句时右引号不是句末标点，按 `。` 切成 2 句（共 3 句）
        assert metrics["sentence_count"] == 3
        assert metrics["max_para_sentences"] == 2
        assert metrics["max_sentence_len"] == 5
        assert metrics["avg_sentence_len"] == pytest.approx(13 / 3, abs=0.1)
        assert metrics["dialog_ratio"] == pytest.approx(4 / 13, abs=0.001)
        assert metrics["ai_adverb_density"] == 0.0
        assert metrics["transition_density"] == 0.0
        assert metrics["metaphor_density"] == 0.0

    def test_empty_text_is_all_zero(self):
        metrics = prose_metrics("")

        assert metrics["chars"] == 0 and metrics["sentence_count"] == 0
        assert metrics["paragraph_count"] == 0
        assert metrics["avg_sentence_len"] == 0.0 and metrics["max_sentence_len"] == 0
        assert metrics["dialog_ratio"] == 0.0

    def test_explicit_language_overrides_detection(self):
        assert prose_metrics("hello world", language="zh")["language"] == "zh"

    def test_english_sentence_length_counts_words(self):
        text = "The quick brown fox jumps over the lazy dog. It runs away."

        metrics = prose_metrics(text)

        assert metrics["language"] == "en"
        assert metrics["sentence_count"] == 2
        assert metrics["max_sentence_len"] == 9

    def test_dialog_counts_all_quote_styles(self):
        text = '“甲”「乙」『丙』"丁" 戊'

        metrics = prose_metrics(text)

        # 13 个非空白字符里 4 个在引号内
        assert metrics["dialog_ratio"] == pytest.approx(4 / 13, abs=0.001)

    def test_density_terms(self):
        # 17 个字里「仿佛」「缓缓」各 1 次 ⇒ AI 腔副词密度 2000/17；「仿佛」同时是比喻标记
        text = "他仿佛看见一束光缓缓照进来落在桌上"

        metrics = prose_metrics(text)

        assert metrics["ai_adverb_density"] == pytest.approx(round(2000 / len(text), 2), rel=0.05)
        assert metrics["metaphor_density"] == pytest.approx(round(1000 / len(text), 2), rel=0.05)


class TestThresholdTables:
    def test_zh_defaults_shape(self):
        for key in (
            "dialog_ratio_min",
            "sentence_max",
            "long_sentence_ratio_max",
            "para_max",
            "ai_adverb_max_per_1000",
            "transition_max_per_1000",
            "metaphor_max_per_1000",
            "min_chars_for_style",
            "ai_adverbs",
            "omniscient_terms",
            "transition_blacklist",
            "metaphor_markers",
        ):
            assert key in DEFAULT_THRESHOLDS

    def test_en_defaults_differ_in_expected_ways(self):
        assert DEFAULT_THRESHOLDS_EN["sentence_max"] > DEFAULT_THRESHOLDS["sentence_max"]
        assert DEFAULT_THRESHOLDS_EN["para_max"] > DEFAULT_THRESHOLDS["para_max"]
        assert DEFAULT_THRESHOLDS_EN["metaphor_max_per_1000"] > DEFAULT_THRESHOLDS["metaphor_max_per_1000"]

    def test_thresholds_for_returns_copy(self):
        zh = thresholds_for("zh")
        zh["sentence_max"] = 999

        assert DEFAULT_THRESHOLDS["sentence_max"] != 999
        assert thresholds_for("zh-CN")["sentence_max"] == DEFAULT_THRESHOLDS["sentence_max"]
        assert thresholds_for("en-US")["sentence_max"] == DEFAULT_THRESHOLDS_EN["sentence_max"]
        assert thresholds_for(None)["sentence_max"] == DEFAULT_THRESHOLDS["sentence_max"]

    def test_word_lists_are_non_empty_and_unique(self):
        for words in (AI_ADVERBS_ZH, OMNISCIENT_TERMS_ZH, TRANSITION_BLACKLIST_ZH, METAPHOR_MARKERS_ZH):
            assert words and len(words) == len(set(words))


class TestLintCleanText:
    def test_empty_text_has_no_issue(self):
        report = prose_lint("")

        assert report.ok is True and report.issues == []
        assert report.has_critical is False

    def test_short_clean_dialogue_passes(self):
        report = prose_lint("“走吧。”她说。\n\n他点点头，推开了门。")

        assert report.ok is True, f"短文本被误报了：{[i.code for i in report.issues]}"
        assert "✅ 未发现明显文风问题" in report.format_text()

    def test_white_text_with_relaxed_thresholds_is_clean(self):
        text = "他缓缓走进屋。"
        report = prose_lint(
            text,
            {
                "dialog_ratio_min": 0.0,
                "ai_adverb_max_per_1000": 1000,
                "metaphor_max_per_1000": 1000,
                "transition_max_per_1000": 1000,
            },
        )

        assert report.ok is True


class TestLintRules:
    def test_omniscient_is_only_critical(self):
        report = prose_lint("众所周知，这座城已经建了三百年。")

        assert report.has_critical is True
        issue = report.blocking[0]
        assert issue.code == "omniscient_narration" and issue.severity == "critical"
        assert "众所周知" in issue.message and "众所周知" in issue.evidence
        assert issue.suggestion
        assert report.codes() == ["omniscient_narration"]
        assert report.warnings() == []

    def test_multiple_omniscient_terms_listed_in_message(self):
        report = prose_lint("众所周知，显而易见，这不可能。")

        assert "众所周知、显而易见" in report.blocking[0].message
        assert report.blocking[0].value == 2.0

    def test_dialog_ratio_low_only_for_long_text(self):
        body = "他走进屋子，四处看了看，然后坐了下来，一动不动地望着窗外。" * 12

        short = prose_lint("他走进屋子，四处看了看。")
        long = prose_lint(body)

        assert "dialog_ratio_low" not in short.codes(), "短片段不应判对话占比"
        assert "dialog_ratio_low" in long.codes()
        issue = next(i for i in long.issues if i.code == "dialog_ratio_low")
        assert issue.severity == "warning" and issue.value == 0.0
        assert "40%" in issue.message

    def test_dialog_ratio_low_respects_min_chars_override(self):
        report = prose_lint("他走进屋子，四处看了看。", {"min_chars_for_style": 5, "dialog_ratio_min": 0.9})

        assert "dialog_ratio_low" in report.codes()

    def test_long_sentence_ratio(self):
        text = "这是一句非常非常长的句子。" + "短句。" * 6
        report = prose_lint(text, {"sentence_max": 10, "long_sentence_ratio_max": 0.1})

        assert "long_sentences" in report.codes()
        issue = next(i for i in report.issues if i.code == "long_sentences")
        assert "1/7" in issue.message and issue.evidence
        assert issue.value == pytest.approx(1 / 7, abs=0.002)

    def test_default_sentence_max_is_twenty_five(self):
        long_sentence = "他" + "很" * 30 + "。"
        report = prose_lint(long_sentence)

        assert "long_sentences" in report.codes()

    def test_paragraph_too_dense(self):
        report = prose_lint("甲。乙。丙。丁。")

        assert "paragraph_too_dense" in report.codes()
        issue = next(i for i in report.issues if i.code == "paragraph_too_dense")
        assert "1 个段落" in issue.message and "4 句" in issue.message
        assert issue.value == 4.0

    def test_paragraph_density_respects_custom_para_max(self):
        assert "paragraph_too_dense" not in prose_lint("甲。乙。丙。", {"para_max": 3}).codes()
        assert "paragraph_too_dense" in prose_lint("甲。乙。丙。", {"para_max": 2}).codes()

    def test_ai_adverb_density(self):
        report = prose_lint("他仿佛缓缓走来，似乎极其疲惫。" * 3)

        assert "ai_adverb_density_high" in report.codes()
        issue = next(i for i in report.issues if i.code == "ai_adverb_density_high")
        assert "仿佛" in issue.evidence and "×" in issue.evidence
        assert issue.suggestion

    def test_transition_overuse_counts_sentence_starts(self):
        report = prose_lint("然而他没有回头。因此两人错过。总而言之结束了。")

        assert "transition_overuse" in report.codes()
        issue = next(i for i in report.issues if i.code == "transition_overuse")
        assert issue.value > 6.0

    def test_metaphor_overuse(self):
        report = prose_lint("她的眼睛像是星星。月光犹如流水。")

        assert "metaphor_overuse" in report.codes()
        issue = next(i for i in report.issues if i.code == "metaphor_overuse")
        assert "像是" in issue.evidence

    def test_thresholds_partial_override_keeps_other_defaults(self):
        report = prose_lint("然而他走了。" * 4, {"transition_max_per_1000": 1000})

        assert "transition_overuse" not in report.codes()
        assert "metaphor_overuse" not in report.codes()

    def test_english_thresholds_applied_for_english_text(self):
        text = "However, he left. Therefore, nothing changed at all in the old town."

        report = prose_lint(text)

        assert report.language == "en"
        assert "transition_overuse" in report.codes()


class TestEnglishCopyUnits:
    """英文稿的所有展示文案用「字符 / 词 / 千字符」，不再混用中文的「字 / 千字」。"""

    def test_english_format_text_uses_char_and_word_units(self):
        report = LintReport(
            language="en",
            metrics={
                "chars": 660,
                "dialog_ratio": 0.66,
                "avg_sentence_len": 6.2,
                "max_sentence_len": 10,
            },
        )

        text = report.format_text()

        assert "字符 660" in text
        assert "平均句长 6.2 词" in text and "最长句 10 词" in text
        assert "字数 660" not in text

    def test_english_density_messages_and_transition_suggestion(self):
        report = prose_lint(
            "However, he left. Actually, she stayed.",
            {"transition_max_per_1000": 0.0, "ai_adverb_max_per_1000": 0.0},
        )
        by_code = {issue.code: issue for issue in report.issues}

        assert report.language == "en"
        assert "/ 千字符" in by_code["transition_overuse"].message
        assert " / 千字（" not in by_code["transition_overuse"].message
        assert "However / Moreover / Therefore" in by_code["transition_overuse"].suggestion
        assert "/ 千字符" in by_code["ai_adverb_density_high"].message

    def test_english_long_and_metaphor_messages_use_word_and_char_units(self):
        text = (
            "It was like a dream and it was like a song and it was like a picture and it was like a story "
            "that never ended because the writer kept writing and writing without stopping for anyone at "
            "all in the whole wide world. It was like that."
        )
        report = prose_lint(text)
        by_code = {issue.code: issue for issue in report.issues}

        assert report.language == "en"
        assert {"long_sentences", "metaphor_overuse"} <= set(by_code)
        assert "超过 30 词" in by_code["long_sentences"].message
        assert "超过 30 字" not in by_code["long_sentences"].message
        assert "/ 千字符" in by_code["metaphor_overuse"].message

    def test_chinese_messages_keep_original_units_and_suggestion(self):
        long_report = prose_lint("然而" + "这是一段没有任何标点的长句子" * 3 + "。")
        density_report = prose_lint("然而他走了。" * 5)

        long_issue = next(issue for issue in long_report.issues if issue.code == "long_sentences")
        density_issue = next(issue for issue in density_report.issues if issue.code == "transition_overuse")

        assert long_report.language == "zh" and density_report.language == "zh"
        assert "超过 25 字" in long_issue.message
        assert " / 千字（" in density_issue.message and "千字符" not in density_issue.message
        assert "然而/不过/因此" in density_issue.suggestion


class TestReportSerialization:
    def _report(self):
        issue = LintIssue(
            code="omniscient_narration",
            severity="critical",
            message="出现全知视角出戏词：众所周知",
            evidence="众所周知……",
            suggestion="删去作者旁白",
            value=1.0,
        )
        return LintReport(
            language="zh",
            metrics={"chars": 120, "dialog_ratio": 0.25, "avg_sentence_len": 12.0, "max_sentence_len": 20},
            issues=[issue],
        )

    def test_issue_as_dict(self):
        data = self._report().issues[0].as_dict()

        assert data == {
            "code": "omniscient_narration",
            "severity": "critical",
            "message": "出现全知视角出戏词：众所周知",
            "evidence": "众所周知……",
            "suggestion": "删去作者旁白",
            "value": 1.0,
        }

    def test_report_as_dict(self):
        data = self._report().as_dict()

        assert data["ok"] is False
        assert data["language"] == "zh"
        assert data["blocking"][0]["code"] == "omniscient_narration"
        assert data["blocking_codes"] == ["omniscient_narration"]
        assert len(data["issues"]) == 1
        assert data["metrics"]["chars"] == 120

    def test_report_properties(self):
        report = self._report()

        assert report.ok is False
        assert report.has_critical is True
        assert report.warnings() == []
        assert report.codes() == ["omniscient_narration"]

    def test_format_text_lists_metrics_and_issues(self):
        text = self._report().format_text()

        assert text.startswith("文风体检")
        assert "字数 120" in text and "对话占比 25%" in text and "最长句 20" in text
        assert "🔴 [omniscient_narration] 出现全知视角出戏词：众所周知" in text
        assert "    建议：删去作者旁白" in text

    def test_format_text_warning_mark(self):
        report = LintReport(issues=[LintIssue(code="long_sentences", severity="warning", message="太长")])

        text = report.format_text()

        assert "🟡 [long_sentences] 太长" in text

    def test_default_report_is_clean(self):
        report = LintReport()

        assert report.ok is True and report.blocking == [] and report.format_text().endswith("✅ 未发现明显文风问题")


class TestPerformanceBudget:
    def test_ten_thousand_chars_is_fast(self):
        """回归守护：体检是每章同步跑的，纯 Python 扫描必须保持线性且够快。"""
        unit = "林风缓缓推开门，屋里一片漆黑，他仿佛听见远处传来钟声。\n"
        text = unit * (10000 // len(unit))

        start = time.perf_counter()
        report = prose_lint(text)
        elapsed = time.perf_counter() - start

        assert report.metrics["chars"] > 9000
        assert elapsed < 0.5, f"一万字体检耗时 {elapsed:.3f}s 太慢"


# ============================================================ 配置接入层


class _Cfg(dict):
    def get(self, key, default=None):
        return super().get(key, default)


class TestProseCheck:
    def test_switches_default_on_and_unblocked(self):
        from app.application.prose_check import lint_block_enabled, lint_enabled

        for config in (None, {}, "不是字典", _Cfg({"prose_lint_enabled": False})):
            if isinstance(config, _Cfg):
                assert lint_enabled(config) is False
            else:
                assert lint_enabled(config) is True
        assert lint_block_enabled(None) is False
        assert lint_block_enabled({"prose_lint_block": True}) is True

    def test_broken_config_object_falls_back(self):
        from app.application.prose_check import lint_enabled, thresholds_for_genre

        class _Boom:
            def get(self, *_a, **_kw):
                raise RuntimeError("配置还没加载好")

        assert lint_enabled(_Boom()) is True
        assert thresholds_for_genre(_Boom(), "玄幻") == {}
        assert thresholds_for_genre(object(), "玄幻") == {}

    def test_genre_thresholds_lookup_order(self):
        from app.application.prose_check import thresholds_for_genre

        config = {
            "prose_lint_genre_thresholds": {
                "玄幻": {"sentence_max": 40},
                "default": {"sentence_max": 30},
            }
        }

        assert thresholds_for_genre(config, "玄幻") == {"sentence_max": 40}
        assert thresholds_for_genre(config, "科幻") == {"sentence_max": 30}
        assert thresholds_for_genre(config, "") == {"sentence_max": 30}
        assert thresholds_for_genre({"prose_lint_genre_thresholds": "坏形状"}, "玄幻") == {}
        assert thresholds_for_genre({"prose_lint_genre_thresholds": {"玄幻": "坏"}}, "玄幻") == {}

    def test_review_prose_lint_disabled_returns_none(self):
        from app.application.prose_check import review_prose_lint

        assert review_prose_lint("众所周知，这不行。", config={"prose_lint_enabled": False}) is None

    def test_review_prose_lint_uses_genre_overrides(self):
        from app.application.prose_check import review_prose_lint

        text = "众所周知，这不行。"

        plain = review_prose_lint(text)
        raised = review_prose_lint(
            text,
            config={"prose_lint_genre_thresholds": {"悬疑": {"omniscient_terms": ("别的词",)}}},
            genre="悬疑",
        )

        assert plain is not None and plain.has_critical is True
        assert raised is not None and raised.codes() == []


# ============================================================ 审校阶段接线


class _Memory:
    def __init__(self, novel_dir=None, meta=None):
        self.novel_dir = novel_dir
        self._meta = meta or {}

    def get_meta(self, key, default=""):
        return self._meta.get(key, default)


class _AI:
    def __init__(self, response):
        self.response = response
        self.last_system = ""
        self.calls = 0

    def chat(self, messages, **kwargs):
        self.calls += 1
        self.last_system = kwargs.get("system", "")
        return self.response


def _stage_deps(ai, memory, config=None, logs=None):
    from app.application.writing_stages import StageDeps

    return StageDeps(
        ai=ai,
        memory=memory,
        log=(logs if logs is not None else (lambda _m: None)),
        build_context=lambda *_a, **_kw: "上下文",
        writing_style=lambda: "",
        long_chapter=None,
        model_name="m",
        config=config,
    )


REVIEW_JSON = json.dumps(
    {
        "character_consistency": 80,
        "plot_logic": 80,
        "writing_quality": 80,
        "emotional_impact": 80,
        "pacing": 80,
        "overall_score": 80,
        "strengths": [],
        "issues": [],
        "suggestions": [],
        "is_acceptable": True,
    }
)


class TestEvaluateReviewLintIntegration:
    def test_critical_lint_injected_into_prompt_and_record(self, tmp_path):
        from app.application.writing_stages import EvaluateReview

        ai = _AI(REVIEW_JSON)
        logs: list[str] = []
        memory = _Memory(novel_dir=tmp_path, meta={"genre": "玄幻"})
        deps = _stage_deps(ai, memory, config={"prose_lint_enabled": True}, logs=logs.append)

        record = EvaluateReview(deps).execute(3, "众所周知，这座城很古老。")

        assert "【文风体检（确定性检测）】" in ai.last_system
        assert "omniscient_narration" in ai.last_system
        assert record["lint"]["blocking_codes"] == ["omniscient_narration"]
        assert any("文风体检阻断级问题" in line for line in logs)
        saved = json.loads((tmp_path / "memory" / "reviews" / "chapter_003.json").read_text(encoding="utf-8"))
        assert saved["lint"]["blocking_codes"] == ["omniscient_narration"]

    def test_disabled_lint_not_injected(self, tmp_path):
        from app.application.writing_stages import EvaluateReview

        ai = _AI(REVIEW_JSON)
        deps = _stage_deps(ai, _Memory(novel_dir=tmp_path), config={"prose_lint_enabled": False})

        record = EvaluateReview(deps).execute(3, "众所周知，这座城很古老。")

        assert "【文风体检" not in ai.last_system
        assert record["lint"] == {}

    def test_clean_text_has_empty_lint_section(self, tmp_path):
        from app.application.writing_stages import EvaluateReview

        ai = _AI(REVIEW_JSON)
        deps = _stage_deps(ai, _Memory(novel_dir=tmp_path), config={"prose_lint_enabled": True})

        record = EvaluateReview(deps).execute(3, "“走吧。”她说。")

        assert "【文风体检" not in ai.last_system, "无结论时不必给模型塞一段「未发现问题」"
        assert record["lint"]["ok"] is True and record["lint"]["issues"] == []

    def test_prompt_still_contains_previous_feedback(self, tmp_path):
        from app.application.writing_stages import EvaluateReview

        ai = _AI(REVIEW_JSON)
        deps = _stage_deps(ai, _Memory(novel_dir=tmp_path), config=None)

        EvaluateReview(deps).execute(3, "他走了。", previous_feedback="上次说节奏太慢")

        assert "上次审校反馈（请重点关注）" in ai.last_system
        assert "上次说节奏太慢" in ai.last_system

    def test_lint_exception_does_not_break_review(self, tmp_path, monkeypatch):
        from app.application import prose_check
        from app.application.writing_stages import EvaluateReview

        def boom(*_a, **_kw):
            raise RuntimeError("体检炸了")

        monkeypatch.setattr(prose_check, "review_prose_lint", boom)
        ai = _AI(REVIEW_JSON)
        logs: list[str] = []
        deps = _stage_deps(ai, _Memory(novel_dir=tmp_path), config={}, logs=logs.append)

        record = EvaluateReview(deps).execute(3, "他走了。")

        assert record["overall_score"] == 80.0
        assert any("文风体检失败（忽略）" in line for line in logs)
        assert record["lint"] == {}

    def test_memory_without_get_meta_tolerated(self, tmp_path):
        from app.application.writing_stages import EvaluateReview

        class _Bare:
            novel_dir = None

        ai = _AI(REVIEW_JSON)
        deps = _stage_deps(ai, _Bare(), config=None)

        record = EvaluateReview(deps).execute(1, "他走了。")

        assert record["overall_score"] == 80.0
