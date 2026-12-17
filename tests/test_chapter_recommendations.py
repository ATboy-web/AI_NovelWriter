"""章节工具推荐领域规则（`app/domain/chapter_recommendations.py`）。

规则从面板 Mixin 抽到领域层后，关键词、命中阈值与推荐文案都是可独立断言的常量；
这里穷举每条规则的「差一个不触发 / 刚好触发」、规则顺序、篇幅边界与中文引号口径，
并确认面板 `_analyze_chapter_content` 仍只是委托（输出与旧版一致）。
"""

from __future__ import annotations

import pytest

from app.domain import chapter_recommendations as cr


class TestRuleConstants:
    def test_keyword_lists_have_no_duplicates_and_thresholds_are_positive(self):
        keyword_groups = (
            cr.BATTLE_KEYWORDS,
            cr.EMOTION_KEYWORDS,
            cr.CULTIVATION_KEYWORDS,
            cr.ENTRANCE_KEYWORDS,
            cr.SCENE_KEYWORDS,
            cr.APPEARANCE_KEYWORDS,
            cr.CHASE_KEYWORDS,
            cr.HOT_TOPIC_KEYWORDS,
        )
        for keywords in keyword_groups:
            assert len(keywords) == len(set(keywords)), f"关键词表存在重复：{keywords}"
        for threshold in (
            cr.BATTLE_MIN_HITS,
            cr.EMOTION_MIN_HITS,
            cr.CULTIVATION_MIN_HITS,
            cr.ENTRANCE_MIN_HITS,
            cr.DIALOGUE_MIN_MARKS,
            cr.SCENE_MIN_HITS,
            cr.APPEARANCE_MIN_HITS,
            cr.CHASE_MIN_HITS,
        ):
            assert threshold > 0

    def test_dialogue_marks_cover_ascii_and_chinese_quotes(self):
        assert set(cr.DIALOGUE_MARKS) == {'"', "“", "”", "「", "」"}


class TestLengthBoundaries:
    def test_exact_thresholds_have_no_length_style_hint(self):
        for length in (cr.SHORT_CHAPTER_THRESHOLD, cr.LONG_CHAPTER_THRESHOLD):
            content = "甲" * length
            assert cr.recommend_chapter_tools(content) == "\n\n".join(cr.FALLBACK_RECOMMENDATIONS)

    def test_below_short_threshold_gets_short_hint_and_no_fallback(self):
        content = "甲" * (cr.SHORT_CHAPTER_THRESHOLD - 1)
        assert cr.recommend_chapter_tools(content) == cr.SHORT_CHAPTER_RECOMMENDATION.format(
            word_count=cr.SHORT_CHAPTER_THRESHOLD - 1
        )

    def test_above_long_threshold_gets_long_hint_and_no_fallback(self):
        content = "甲" * (cr.LONG_CHAPTER_THRESHOLD + 1)
        assert cr.recommend_chapter_tools(content) == cr.LONG_CHAPTER_RECOMMENDATION.format(
            word_count=cr.LONG_CHAPTER_THRESHOLD + 1
        )


class TestRuleHitThresholds:
    @pytest.mark.parametrize(
        ("keywords", "min_hits", "expected"),
        [
            (cr.BATTLE_KEYWORDS, cr.BATTLE_MIN_HITS, cr.BATTLE_RECOMMENDATIONS),
            (cr.EMOTION_KEYWORDS, cr.EMOTION_MIN_HITS, cr.EMOTION_RECOMMENDATIONS),
            (cr.CULTIVATION_KEYWORDS, cr.CULTIVATION_MIN_HITS, cr.CULTIVATION_RECOMMENDATIONS),
            (cr.ENTRANCE_KEYWORDS, cr.ENTRANCE_MIN_HITS, cr.ENTRANCE_RECOMMENDATIONS),
            (cr.SCENE_KEYWORDS, cr.SCENE_MIN_HITS, cr.SCENE_RECOMMENDATIONS),
            (cr.APPEARANCE_KEYWORDS, cr.APPEARANCE_MIN_HITS, cr.APPEARANCE_RECOMMENDATIONS),
            (cr.CHASE_KEYWORDS, cr.CHASE_MIN_HITS, cr.CHASE_RECOMMENDATIONS),
        ],
    )
    def test_each_rule_triggers_exactly_at_min_hits(self, keywords, min_hits, expected):
        below = "".join(keywords[: min_hits - 1])
        at = "".join(keywords[:min_hits])
        # 避免意外命中别的规则：只用单字/短词并补足长度到 1500..5000 之间（不触发篇幅提示）
        below = below.ljust(cr.SHORT_CHAPTER_THRESHOLD, "□")
        at = at.ljust(cr.SHORT_CHAPTER_THRESHOLD, "□")

        below_text = cr.recommend_chapter_tools(below)
        at_text = cr.recommend_chapter_tools(at)

        assert cr.FALLBACK_RECOMMENDATIONS[0] in below_text
        for item in expected:
            assert item in at_text
        assert cr.FALLBACK_RECOMMENDATIONS[0] not in at_text

    def test_hot_topic_any_keyword(self):
        base = "甲" * cr.SHORT_CHAPTER_THRESHOLD
        for keyword in cr.HOT_TOPIC_KEYWORDS:
            text = cr.recommend_chapter_tools(base + keyword)
            assert cr.HOT_TOPIC_RECOMMENDATION in text

    def test_fallback_only_when_no_rule_matches(self):
        content = "甲" * 2000
        assert cr.recommend_chapter_tools(content) == "\n\n".join(cr.FALLBACK_RECOMMENDATIONS)

    def test_rule_order_matches_legacy_output(self):
        content = (
            "".join(cr.BATTLE_KEYWORDS[: cr.BATTLE_MIN_HITS])
            + "".join(cr.EMOTION_KEYWORDS[: cr.EMOTION_MIN_HITS])
            + "".join(cr.CULTIVATION_KEYWORDS[: cr.CULTIVATION_MIN_HITS])
            + "".join(cr.ENTRANCE_KEYWORDS[: cr.ENTRANCE_MIN_HITS])
            + '"' * cr.DIALOGUE_MIN_MARKS
            + "".join(cr.SCENE_KEYWORDS[: cr.SCENE_MIN_HITS])
            + "".join(cr.APPEARANCE_KEYWORDS[: cr.APPEARANCE_MIN_HITS])
            + "".join(cr.CHASE_KEYWORDS[: cr.CHASE_MIN_HITS])
            + cr.HOT_TOPIC_KEYWORDS[0]
        )
        expected = [
            *cr.BATTLE_RECOMMENDATIONS,
            *cr.EMOTION_RECOMMENDATIONS,
            *cr.CULTIVATION_RECOMMENDATIONS,
            *cr.ENTRANCE_RECOMMENDATIONS,
            *cr.DIALOGUE_RECOMMENDATIONS,
            *cr.SCENE_RECOMMENDATIONS,
            *cr.APPEARANCE_RECOMMENDATIONS,
            *cr.CHASE_RECOMMENDATIONS,
            cr.SHORT_CHAPTER_RECOMMENDATION.format(word_count=len(content)),
            cr.HOT_TOPIC_RECOMMENDATION,
        ]
        assert cr.recommend_chapter_tools(content) == "\n\n".join(expected)


class TestDialogueQuotes:
    @pytest.mark.parametrize("pair", ['""', "“”", "「」"])
    def test_only_dialogue_quotes_trigger_dialogue_rule(self, pair):
        enough = pair * (cr.DIALOGUE_MIN_MARKS // 2)
        not_enough = pair * (cr.DIALOGUE_MIN_MARKS // 2 - 1)
        enough = enough.ljust(cr.SHORT_CHAPTER_THRESHOLD, "□")
        not_enough = not_enough.ljust(cr.SHORT_CHAPTER_THRESHOLD, "□")

        assert "【对话推演】" in cr.recommend_chapter_tools(enough)
        assert "【对话推演】" not in cr.recommend_chapter_tools(not_enough)


class TestPanelDelegation:
    def test_panel_method_is_pure_delegation(self):
        from app.ui.panels.chapter_analysis_panel import ChapterAnalysisPanelMixin

        text = "战 斗 杀，爱 恨 泪，搞笑"
        assert ChapterAnalysisPanelMixin._analyze_chapter_content(object(), text) == cr.recommend_chapter_tools(text)
