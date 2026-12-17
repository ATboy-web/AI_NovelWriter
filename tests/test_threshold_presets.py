"""题材级阈值默认（B6 / §6.4）：只放宽不收紧、用户配置优先、与体检/连续性实际生效。

背景：对话比 40% / 句长 25 字 / 沉睡 3 章 / 缺席 8·12 章都是特定平台经验值；
题材不同，合法写法差异很大。内置题材预设只做**保守放宽**，避免把好稿判坏；
用户显式配置始终优先于内置预设。
"""

from __future__ import annotations

from app.application.consistency_policy import check_consistency, consistency_thresholds
from app.application.prose_check import effective_prose_thresholds, review_prose_lint
from app.application.prose_view import build_prose_view
from app.application.threshold_presets import (
    CONTINUITY_GENRE_PRESETS,
    GENRE_FAMILIES,
    PROSE_GENRE_PRESETS,
    continuity_genre_preset,
    genre_family,
    prose_genre_preset,
)
from app.domain.continuity_rules import ABSENT_CORE_GAP, ABSENT_OTHER_GAP, RULE_DORMANT_FORESHADOW
from app.domain.foreshadow import DEFAULT_MAX_IDLE
from app.domain.prose import DEFAULT_THRESHOLDS, DEFAULT_THRESHOLDS_EN

LONG_TEXT = "\n".join(
    [
        "他沿着长街往北走了很久才在一扇斑驳的木门前慢慢停下来。",
        "他推门进去。",
        "他沿着长街往北走了很久才在一扇斑驳的木门前慢慢停下来。",
        "屋里很冷。",
    ]
)


class TestGenreFamilies:
    def test_genre_family_matches_known_families_and_unknown(self):
        assert genre_family("玄幻") == "narrative"
        assert genre_family("东方玄幻") == "narrative"
        assert genre_family("悬疑") == "suspense"
        assert genre_family("都市言情") == "dialogue"
        assert genre_family("不存在的题材") == ""
        assert genre_family("") == ""
        assert genre_family(None) == ""
        assert genre_family("  科幻  ") == "narrative", "前后空白先剥掉"
        assert genre_family("科幻悬疑") == "narrative", "按 GENRE_FAMILIES 表序先命中先算"

    def test_families_and_presets_are_consistent(self):
        assert [name for name, _keywords in GENRE_FAMILIES] == ["narrative", "suspense", "dialogue"]
        assert set(PROSE_GENRE_PRESETS) == {"narrative", "suspense", "dialogue"}
        assert set(CONTINUITY_GENRE_PRESETS) == {"narrative", "suspense", "dialogue"}

    def test_presets_return_copies(self):
        prose = prose_genre_preset("玄幻")
        prose["sentence_max"] = 999
        continuity = continuity_genre_preset("玄幻")
        continuity["max_idle"] = 999

        assert prose_genre_preset("玄幻")["sentence_max"] == 30
        assert continuity_genre_preset("玄幻")["max_idle"] == 5
        assert prose_genre_preset("未知") == {}
        assert continuity_genre_preset("未知") == {}

    def test_presets_only_relax_defaults_never_tighten(self):
        """B6 底线：内置题材默认相对语言/全局默认只能放宽，不能更严。"""
        for preset in PROSE_GENRE_PRESETS.values():
            if "dialog_ratio_min" in preset:
                assert preset["dialog_ratio_min"] <= DEFAULT_THRESHOLDS["dialog_ratio_min"]
            if "sentence_max" in preset:
                assert preset["sentence_max"] >= DEFAULT_THRESHOLDS["sentence_max"]
        # 英文默认已更宽：经过语言钳制后也不得比英文默认更严
        for genre in ("玄幻", "悬疑", "都市", "未知"):
            merged = effective_prose_thresholds(None, genre, "en")
            if "dialog_ratio_min" in merged:
                assert merged["dialog_ratio_min"] <= DEFAULT_THRESHOLDS_EN["dialog_ratio_min"]
            if "sentence_max" in merged:
                assert merged["sentence_max"] >= DEFAULT_THRESHOLDS_EN["sentence_max"]
        for preset in CONTINUITY_GENRE_PRESETS.values():
            assert preset.get("max_idle", DEFAULT_MAX_IDLE) >= DEFAULT_MAX_IDLE
            assert preset.get("absent_core_gap", ABSENT_CORE_GAP) >= ABSENT_CORE_GAP
            assert preset.get("absent_other_gap", ABSENT_OTHER_GAP) >= ABSENT_OTHER_GAP


class TestProseEffectiveThresholds:
    def test_builtin_preset_applies_without_user_config(self):
        assert effective_prose_thresholds(None, "玄幻") == {"dialog_ratio_min": 0.25, "sentence_max": 30}
        assert effective_prose_thresholds(None, "悬疑") == {"dialog_ratio_min": 0.30, "sentence_max": 28}
        assert effective_prose_thresholds(None, "都市") == {"dialog_ratio_min": 0.35}
        assert effective_prose_thresholds(None, "未知") == {}
        assert effective_prose_thresholds(None) == {}

    def test_user_genre_override_wins_over_builtin_preset(self):
        config = {"prose_lint_genre_thresholds": {"玄幻": {"sentence_max": 40}}}

        merged = effective_prose_thresholds(config, "玄幻")

        assert merged == {"dialog_ratio_min": 0.25, "sentence_max": 40}, "用户只改句长，其余保留题材放宽值"

    def test_default_table_applies_after_builtin_preset(self):
        config = {"prose_lint_genre_thresholds": {"default": {"dialog_ratio_min": 0.20}}}

        assert effective_prose_thresholds(config, "玄幻") == {
            "dialog_ratio_min": 0.20,
            "sentence_max": 30,
        }

    def test_english_presets_are_clamped_so_they_never_tighten(self):
        assert effective_prose_thresholds(None, "玄幻", "en") == {
            "dialog_ratio_min": 0.25,
            "sentence_max": 30,
        }
        assert effective_prose_thresholds(None, "悬疑", "en") == {
            "dialog_ratio_min": 0.25,
            "sentence_max": 30,
        }, "悬疑的 30%/28 比英文默认 25%/30 更严，取 min/max 后回到英文默认"
        assert effective_prose_thresholds(None, "都市", "en") == {"dialog_ratio_min": 0.25}
        # 用户显式配置不被钳制：用户就是要把英文阈值调严也可以
        explicit = {"prose_lint_genre_thresholds": {"悬疑": {"sentence_max": 12}}}
        assert effective_prose_thresholds(explicit, "悬疑", "en")["sentence_max"] == 12

    def test_review_prose_lint_uses_narrative_preset(self):
        default_codes = review_prose_lint(LONG_TEXT).codes()
        narrative_codes = review_prose_lint(LONG_TEXT, genre="玄幻").codes()

        assert "long_sentences" in default_codes, "默认 25 字上限应提示超长句"
        assert "long_sentences" not in narrative_codes, "玄幻放宽到 30 字后不再误杀 27 字长句"

    def test_prose_view_displays_effective_preset_limits(self):
        default_view = build_prose_view(LONG_TEXT)
        narrative_view = build_prose_view(LONG_TEXT, genre="玄幻")
        strict_view = build_prose_view(
            LONG_TEXT,
            genre="玄幻",
            config={"prose_lint_genre_thresholds": {"玄幻": {"sentence_max": 5}}},
        )
        english_view = build_prose_view("A short English sentence for testing.", genre="都市")

        def rows(view):
            return {row.key: row for row in view.metrics}

        assert rows(default_view)["max_sentence_len"].limit_display == "上限 25 字"
        assert rows(default_view)["dialog_ratio"].limit_display == "下限 40%"
        assert rows(narrative_view)["max_sentence_len"].limit_display == "上限 30 字"
        assert rows(narrative_view)["dialog_ratio"].limit_display == "下限 25%"
        assert "long_sentences" not in [row.code for row in narrative_view.issues]
        assert rows(strict_view)["max_sentence_len"].limit_display == "上限 5 字"
        assert rows(strict_view)["max_sentence_len"].status == "warn"
        assert "long_sentences" in [row.code for row in strict_view.issues]
        assert rows(english_view)["dialog_ratio"].limit_display == "下限 25%", "英文不被都市预设收紧到 35%"
        assert rows(english_view)["max_sentence_len"].limit_display == "上限 30 词"


class TestContinuityEffectiveThresholds:
    def test_builtin_continuity_presets(self):
        assert consistency_thresholds(None, "玄幻") == {
            "max_idle": 5,
            "absent_core_gap": 10,
            "absent_other_gap": 15,
        }
        assert consistency_thresholds(None, "悬疑") == {
            "max_idle": 4,
            "absent_core_gap": ABSENT_CORE_GAP,
            "absent_other_gap": ABSENT_OTHER_GAP,
        }
        assert consistency_thresholds(None, "都市") == {
            "max_idle": DEFAULT_MAX_IDLE,
            "absent_core_gap": ABSENT_CORE_GAP,
            "absent_other_gap": ABSENT_OTHER_GAP,
        }

    def test_explicit_user_config_overrides_builtin_genre_preset(self):
        assert consistency_thresholds({"consistency_max_idle": 1}, "玄幻")["max_idle"] == 1
        assert (
            consistency_thresholds({"consistency_genre_thresholds": {"玄幻": {"max_idle": 2}}}, "玄幻")["max_idle"] == 2
        )
        assert (
            consistency_thresholds({"consistency_genre_thresholds": {"default": {"max_idle": 7}}}, "玄幻")["max_idle"]
            == 7
        )
        # 全局显式值覆盖内置预设，但用户题材表仍可再覆盖它
        both = {"consistency_max_idle": 1, "consistency_genre_thresholds": {"玄幻": {"max_idle": 9}}}
        assert consistency_thresholds(both, "玄幻")["max_idle"] == 9

    def test_narrative_preset_avoids_dormant_foreshadow_false_positive(self, tmp_path):
        from app.application.foreshadow_ledger import ForeshadowLedger

        (tmp_path / "memory").mkdir()
        ForeshadowLedger.open(tmp_path).add("古井的钥匙", 1)

        default = check_consistency(tmp_path, 6, "普通的一章。")
        narrative = check_consistency(tmp_path, 6, "普通的一章。", genre="玄幻")
        explicit = check_consistency(tmp_path, 6, "普通的一章。", config={"consistency_max_idle": 1}, genre="玄幻")

        assert RULE_DORMANT_FORESHADOW in default["rules"], "默认 3 章：沉睡 5 章应提示"
        assert RULE_DORMANT_FORESHADOW not in narrative["rules"], "玄幻放宽到 5 章：边界 5 不报"
        assert RULE_DORMANT_FORESHADOW in explicit["rules"], "用户显式 max_idle=1 优先于题材预设"
