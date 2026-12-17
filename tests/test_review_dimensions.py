"""W6 评审维度配置表：17 维 / 四组叙事轴 / 权重 / 提示词维度派生。

配置表是单一来源：`review_store.DIMENSIONS` 不再自己写一份 5 字段字面量，
而是从这张表的 `prompt_field` 取；其余 12 个扩展维度先登记（来源与权重），
等基线样本足够再接提示词，避免改提示词把旧评分口径作废。
"""

from __future__ import annotations

import pytest

from app.domain import review_dimensions as rd
from app.domain.review_dimensions import (
    GROUP_ORDER,
    LEGACY_PROMPT_ORDER,
    REVIEW_DIMENSIONS,
    ReviewDimension,
    all_dimensions,
    dimension,
    extension_dimensions,
    group_weights,
    prompt_dimension_labels,
    prompt_dimensions,
    validate_catalog,
    weights,
)


class TestCatalogShape:
    def test_catalog_is_valid_and_has_17_dimensions(self):
        assert validate_catalog() == []
        assert len(REVIEW_DIMENSIONS) == 17
        assert all_dimensions() is REVIEW_DIMENSIONS
        assert len({item.key for item in REVIEW_DIMENSIONS}) == 17
        assert [item.group for item in REVIEW_DIMENSIONS] == [
            "情节结构",
            "情节结构",
            "情节结构",
            "情节结构",
            "人物关系",
            "人物关系",
            "人物关系",
            "人物关系",
            "文风表达",
            "文风表达",
            "文风表达",
            "文风表达",
            "文风表达",
            "世界与连续性",
            "世界与连续性",
            "世界与连续性",
            "世界与连续性",
        ]

    def test_every_dimension_has_label_weight_and_known_source(self):
        allowed_sources = {"review", "prose_lint", "continuity", "foreshadow_ledger"}

        assert all(item.label for item in REVIEW_DIMENSIONS)
        assert all(item.weight > 0 for item in REVIEW_DIMENSIONS)
        assert {item.source for item in REVIEW_DIMENSIONS} == allowed_sources
        assert all(item.group in GROUP_ORDER for item in REVIEW_DIMENSIONS)

    def test_dimension_lookup_hit_and_miss(self):
        hit = dimension("foreshadow_payoff")
        missing = dimension("not_a_dimension")

        assert hit is not None and hit.label == "伏笔埋设回收" and hit.source == "foreshadow_ledger"
        assert missing is None
        assert dimension("") is None


class TestWeightsAndGroups:
    def test_weight_fractions_sum_to_one(self):
        table = weights()

        assert list(table) == [item.key for item in REVIEW_DIMENSIONS]
        assert sum(table.values()) == pytest.approx(1.0)
        assert table["plot_logic"] == 0.12
        assert table["pacing"] == 0.08
        assert table["foreshadow_payoff"] == 0.04
        assert all(0 < value < 1 for value in table.values())

    def test_group_weights_follow_group_order_and_sum_to_one(self):
        groups = group_weights()

        assert list(groups) == list(GROUP_ORDER)
        assert groups == {
            "情节结构": 0.31,
            "人物关系": 0.26,
            "文风表达": 0.26,
            "世界与连续性": 0.17,
        }
        assert round(sum(groups.values()), 10) == 1.0


class TestPromptDerivation:
    def test_prompt_dimensions_preserve_legacy_order_and_labels(self):
        prompted = prompt_dimensions()
        labels = prompt_dimension_labels()

        assert [item.prompt_field for item in prompted] == list(LEGACY_PROMPT_ORDER)
        assert list(labels) == [
            "character_consistency",
            "plot_logic",
            "writing_quality",
            "emotional_impact",
            "pacing",
        ]
        assert labels == {
            "character_consistency": "角色一致性",
            "plot_logic": "情节逻辑",
            "writing_quality": "文笔质量",
            "emotional_impact": "情感冲击",
            "pacing": "叙事节奏",
        }

    def test_extension_dimensions_are_the_other_twelve(self):
        extensions = extension_dimensions()

        assert len(extensions) == 12
        assert all(item.prompt_field == "" for item in extensions)
        assert {item.key for item in extensions}.isdisjoint({item.key for item in prompt_dimensions()})
        assert {item.key for item in extensions} | {item.key for item in prompt_dimensions()} == {
            item.key for item in REVIEW_DIMENSIONS
        }

    def test_review_store_dimensions_come_from_the_catalog(self):
        from app.review_store import DIMENSIONS

        assert DIMENSIONS == prompt_dimension_labels()
        assert list(DIMENSIONS) == list(prompt_dimension_labels())
        # 落盘 5 维都必须在配置表里是已接入提示词的维度
        by_key = {item.key: item for item in REVIEW_DIMENSIONS}
        assert all(by_key[key].prompt_field == key for key in DIMENSIONS)


class TestCatalogValidation:
    def test_invalid_catalog_reports_every_kind_of_problem(self, monkeypatch):
        bad = (
            ReviewDimension("a", "", "未知组", 0, prompt_field="x"),
            ReviewDimension("a", "标签", "情节结构", 10, prompt_field="p"),
        )
        monkeypatch.setattr(rd, "REVIEW_DIMENSIONS", bad)

        problems = validate_catalog()

        assert "维度 key 有重复" in problems
        assert any("维度数量应为 17" in p for p in problems)
        assert any("权重总分应为 100" in p for p in problems)
        assert any("a 权重必须为正数" in p for p in problems)
        assert any("a 的分组未知" in p for p in problems)
        assert any("a 缺少中文名" in p for p in problems)
        assert "prompt_field 集合与 LEGACY_PROMPT_ORDER 不一致" in problems
