"""评审维度配置表（W6）：17 个审稿维度、四组叙事轴、权重与判据来源。

## 为什么需要这张表

评审提示词现在只让模型输出 5 个字段（`review_store.DIMENSIONS`），而「一版比一版好」
需要能对照同一套维度看趋势。参考库（novel-craft 17 维审稿表 / mythpen 六叙事维度）
把这套维度分得更细：除了模型主观打分，有些维度其实**已经有确定性信号**可以佐证
（句式节奏 → 文风体检、时间线合理 → 连续性规则、伏笔回收 → 伏笔账本）。

**首版只做配置表，不改提示词结构**：
- `prompt_field` 非空的 5 项是当前 Reviewer 提示词真实输出的字段（与
  `review_store.DIMENSIONS` 同源派生，保证落盘与展示一致）；
- 其余 12 项为扩展维度（`prompt_field=""`），先登记语义、来源与权重，
  等基线样本足够再接入提示词或综合分，避免"改一次提示词把旧分数作废"。

## 权重口径

`weight` 是**整数分值**（17 项合计 100），避免浮点误差导致总和 0.9999；
`weights()` 给出小数占比供综合分/面板使用。分组权重由 `group_weights()` 汇总：
情节结构 31 / 人物关系 26 / 文风表达 26 / 世界与连续性 17。

`source` 说明该维度的判据来自哪里：`review`（模型评审）、`prose_lint`（文风体检）、
`continuity`（连续性规则）、`foreshadow_ledger`（伏笔账本）。扩展维度的来源
只是声明"将来可由谁供证"，不会自动改变评分。

纯数据 + 纯函数：只依赖标准库，不 import `app.*` / `tkinter`。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, Iterator, List, Optional

__all__ = [
    "GROUP_ORDER",
    "LEGACY_PROMPT_ORDER",
    "REVIEW_DIMENSIONS",
    "ReviewDimension",
    "all_dimensions",
    "dimension",
    "extension_dimensions",
    "group_weights",
    "prompt_dimension_labels",
    "prompt_dimensions",
    "validate_catalog",
    "weights",
]


@dataclass(frozen=True)
class ReviewDimension:
    """一个审稿维度的静态定义。"""

    key: str
    label: str
    group: str
    weight: int
    prompt_field: str = ""
    source: str = "review"


#: 四个叙事轴（顺序即面板/报告分组顺序）
GROUP_ORDER: tuple[str, ...] = ("情节结构", "人物关系", "文风表达", "世界与连续性")

#: 当前 Reviewer 提示词真正请求并落盘的 5 个字段（顺序与 `review_store.DIMENSIONS` 一致）
LEGACY_PROMPT_ORDER: tuple[str, ...] = (
    "character_consistency",
    "plot_logic",
    "writing_quality",
    "emotional_impact",
    "pacing",
)

#: 17 个审稿维度（weight 合计 100；prompt_field 非空 = 已接入当前提示词）
REVIEW_DIMENSIONS: tuple[ReviewDimension, ...] = (
    # ---- 情节结构（31）
    ReviewDimension("plot_logic", "情节逻辑", "情节结构", 12, prompt_field="plot_logic"),
    ReviewDimension("conflict_escalation", "冲突升级", "情节结构", 6),
    ReviewDimension("pacing", "叙事节奏", "情节结构", 8, prompt_field="pacing"),
    ReviewDimension("chapter_hook", "章末钩子", "情节结构", 5),
    # ---- 人物关系（26）
    ReviewDimension("character_consistency", "角色一致性", "人物关系", 12, prompt_field="character_consistency"),
    ReviewDimension("character_growth", "人物成长", "人物关系", 5),
    ReviewDimension("relationship_tension", "关系张力", "人物关系", 4),
    ReviewDimension("dialogue_authenticity", "对白贴合度", "人物关系", 5),
    # ---- 文风表达（26）
    ReviewDimension("writing_quality", "文笔质量", "文风表达", 10, prompt_field="writing_quality"),
    ReviewDimension("emotional_impact", "情感冲击", "文风表达", 6, prompt_field="emotional_impact"),
    ReviewDimension("sentence_rhythm", "句式节奏", "文风表达", 3, source="prose_lint"),
    ReviewDimension("ai_tone_control", "AI腔控制", "文风表达", 4, source="prose_lint"),
    ReviewDimension("metaphor_freshness", "比喻新鲜度", "文风表达", 3, source="prose_lint"),
    # ---- 世界与连续性（17）
    ReviewDimension("world_consistency", "世界观一致性", "世界与连续性", 5),
    ReviewDimension("setting_consistency", "设定细节一致", "世界与连续性", 4, source="continuity"),
    ReviewDimension("timeline_sanity", "时间线合理", "世界与连续性", 4, source="continuity"),
    ReviewDimension("foreshadow_payoff", "伏笔埋设回收", "世界与连续性", 4, source="foreshadow_ledger"),
)


def all_dimensions() -> tuple[ReviewDimension, ...]:
    """全部 17 个维度（返回元组，调用方不能改到配置表本身）。"""
    return REVIEW_DIMENSIONS


def _iter_in_order(keys: Iterable[str]) -> Iterator[ReviewDimension]:
    by_key = {item.key: item for item in REVIEW_DIMENSIONS}
    for key in keys:
        item = by_key.get(key)
        if item is not None:
            yield item


def dimension(key: str) -> Optional[ReviewDimension]:
    """按 key 查维度；未知 key 返回 `None`（不抛错）。"""
    for item in REVIEW_DIMENSIONS:
        if item.key == key:
            return item
    return None


def prompt_dimensions() -> tuple[ReviewDimension, ...]:
    """已接入当前 Reviewer 提示词的 5 个维度（按 `LEGACY_PROMPT_ORDER` 顺序）。"""
    return tuple(_iter_in_order(LEGACY_PROMPT_ORDER))


def extension_dimensions() -> tuple[ReviewDimension, ...]:
    """尚未接入提示词的 12 个扩展维度（保持配置表顺序）。"""
    return tuple(item for item in REVIEW_DIMENSIONS if not item.prompt_field)


def prompt_dimension_labels() -> Dict[str, str]:
    """`review_store.DIMENSIONS` 的单一来源：`{字段名: 中文名}`，顺序与提示词一致。"""
    return {item.prompt_field: item.label for item in prompt_dimensions()}


def weights() -> Dict[str, float]:
    """各维度权重（0–1 小数，17 项合计 1.0）。"""
    return {item.key: item.weight / 100.0 for item in REVIEW_DIMENSIONS}


def group_weights() -> Dict[str, float]:
    """四个叙事轴的权重合计（0–1，顺序同 `GROUP_ORDER`）。"""
    totals = {group: 0 for group in GROUP_ORDER}
    for item in REVIEW_DIMENSIONS:
        totals[item.group] = totals.get(item.group, 0) + item.weight
    return {group: totals[group] / 100.0 for group in GROUP_ORDER}


def validate_catalog() -> List[str]:
    """校验配置表自身的一致性；返回问题列表（空 = 合法）。供单测与未来的自检脚本用。"""
    problems: List[str] = []
    keys = [item.key for item in REVIEW_DIMENSIONS]
    if len(keys) != len(set(keys)):
        problems.append("维度 key 有重复")
    if len(REVIEW_DIMENSIONS) != 17:
        problems.append(f"维度数量应为 17，实际 {len(REVIEW_DIMENSIONS)}")
    total = sum(item.weight for item in REVIEW_DIMENSIONS)
    if total != 100:
        problems.append(f"权重总分应为 100，实际 {total}")
    for item in REVIEW_DIMENSIONS:
        if item.weight <= 0:
            problems.append(f"{item.key} 权重必须为正数")
        if item.group not in GROUP_ORDER:
            problems.append(f"{item.key} 的分组未知：{item.group}")
        if not item.label:
            problems.append(f"{item.key} 缺少中文名")
    prompted = {item.prompt_field for item in REVIEW_DIMENSIONS if item.prompt_field}
    if prompted != set(LEGACY_PROMPT_ORDER):
        problems.append("prompt_field 集合与 LEGACY_PROMPT_ORDER 不一致")
    return problems
