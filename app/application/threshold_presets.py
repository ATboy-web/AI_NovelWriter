"""题材级阈值默认（《参考库评审》B6 / §6.4）。

## 为什么只放宽、不收紧

「对话占比 40% / 句长 25 字 / 伏笔沉睡 3 章」是网文平台的经验值，
但不同题材的合法写法差异很大：玄幻/仙侠/历史常有大段设定与景物叙述，
对话天然少、句子更长；悬疑/推理的叙事密度又不同于都市对白流。

这里给每个**题材族**一组保守的**放宽**默认：

- 叙事驱动（玄幻 / 仙侠 / 奇幻 / 科幻 / 历史 / 军事 / 武侠 / 末日 / 废土 / 克苏鲁 / 赛博 / 蒸汽朋克）：
  对话占比下限 0.40 → 0.25、句长上限 25 → 30 字；连续性伏笔 `max_idle` 3 → 5 章、
  核心 / 其他角色缺席 8 / 12 → 10 / 15 章；
- 悬疑 / 推理 / 惊悚 / 恐怖 / 灵异：对话下限 40% → 30%、句长上限 25 → 28 字；伏笔 `max_idle` 3 → 4；
- 都市 / 言情 / 青春 / 校园 / 婚恋 / 纯爱 / 职场 / 轻小说 / 游戏 / 同人：对话下限 40% → 35%。

**所有内置预设相对默认值都只放宽不收紧** —— 否则"按题材给默认"本身就会
制造新的误杀，与 §6.4「避免把好稿判坏」相违背。用户显式配置始终优先
（`prose_lint_genre_thresholds` / `consistency_genre_thresholds`）。

纯数据 + 纯函数：只依赖标准库。
"""

from __future__ import annotations

from typing import Any, Dict, Tuple

__all__ = [
    "CONTINUITY_GENRE_PRESETS",
    "GENRE_FAMILIES",
    "PROSE_GENRE_PRESETS",
    "continuity_genre_preset",
    "genre_family",
    "prose_genre_preset",
]

#: 题材族 → 命中关键词（子串匹配，按表序先命中先算）
GENRE_FAMILIES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (
        "narrative",
        (
            "玄幻",
            "仙侠",
            "奇幻",
            "科幻",
            "历史",
            "军事",
            "武侠",
            "末日",
            "末世",
            "废土",
            "克苏鲁",
            "赛博",
            "蒸汽朋克",
        ),
    ),
    ("suspense", ("悬疑", "推理", "惊悚", "恐怖", "灵异")),
    ("dialogue", ("都市", "言情", "青春", "校园", "婚恋", "纯爱", "职场", "轻小说", "游戏", "同人")),
)

#: 文风体检的题材放宽阈值（键名同 `domain.prose.prose_lint` 的 thresholds）
PROSE_GENRE_PRESETS: Dict[str, Dict[str, Any]] = {
    "narrative": {"dialog_ratio_min": 0.25, "sentence_max": 30},
    "suspense": {"dialog_ratio_min": 0.30, "sentence_max": 28},
    "dialogue": {"dialog_ratio_min": 0.35},
}

#: 连续性检查的题材放宽阈值（键名同 `application.consistency_policy.DEFAULT_THRESHOLDS`）
CONTINUITY_GENRE_PRESETS: Dict[str, Dict[str, int]] = {
    "narrative": {"max_idle": 5, "absent_core_gap": 10, "absent_other_gap": 15},
    "suspense": {"max_idle": 4},
    "dialogue": {},
}


def genre_family(genre: Any) -> str:
    """题材名 → 题材族（``narrative`` / ``suspense`` / ``dialogue``）；未知返回空串。"""
    name = str(genre or "").strip()
    if not name:
        return ""
    for family, keywords in GENRE_FAMILIES:
        if any(keyword in name for keyword in keywords):
            return family
    return ""


def prose_genre_preset(genre: Any) -> Dict[str, Any]:
    """文风体检的内置题材放宽阈值（返回副本，调用方可安全更新）。"""
    return dict(PROSE_GENRE_PRESETS.get(genre_family(genre), {}))


def continuity_genre_preset(genre: Any) -> Dict[str, int]:
    """连续性检查的内置题材放宽阈值（返回副本）。"""
    return dict(CONTINUITY_GENRE_PRESETS.get(genre_family(genre), {}))
