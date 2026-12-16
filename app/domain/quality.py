"""成稿综合分（fitness）：把"模型打分 / 文风体检 / 字数 / 重复度"合成一个 0–1 的数。

## 为什么需要它

审校阶段只看 `overall_score`（模型给的印象分）会有两个洞：

1. **高分但没写完**：模型给 88 分，实际字数只有目标的 40%；
2. **高分但有硬伤**：模型漏掉了确定性体检能抓到的问题（全知视角旁白、段落过密）。

`fitness` 把这几个维度合成一个可比较的标量，供"工业模式"下判定是否通过 /
是否继续修订。"自由模式"（默认）不看它 —— 写作是创作，不应被单一标量绑架。

## 组成与权重

| 分量 | 来源 | 默认权重 | 缺失时 |
|---|---|---|---|
| `review` | 评审维度分均值 / 100 | 0.55 | 权重剔除后重新归一 |
| `length` | 字数与目标字数的高斯贴近度 | 0.20 | 同上 |
| `lint` | 确定性文风体检（critical 扣 0.25 / warning 扣 0.08） | 0.15 | 同上 |
| `repetition` | 重复度（0–1，越高越差） | 0.10 | 同上 |

**缺失分量的权重要重新归一**，不能按 0 计入 —— 否则"没有体检报告"会被算成
"体检不及格"，工业模式会无休止地触发修订。
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence

__all__ = [
    "DEFAULT_WEIGHTS",
    "LINT_CRITICAL_PENALTY",
    "LINT_WARNING_PENALTY",
    "fitness",
    "fitness_breakdown",
    "gaussian",
    "length_score",
    "lint_score",
]

#: 默认权重（合起来为 1；缺失分量的权重会在计算时按比例分给其余分量）
DEFAULT_WEIGHTS: Dict[str, float] = {
    "review": 0.55,
    "length": 0.20,
    "lint": 0.15,
    "repetition": 0.10,
}

#: 单条体检结论的扣分
LINT_CRITICAL_PENALTY = 0.25
LINT_WARNING_PENALTY = 0.08

#: 字数贴近度的默认相对标准差（目标的 15%，至少 50 字）
_LENGTH_SIGMA_RATIO = 0.15
_LENGTH_SIGMA_MIN = 50.0


def gaussian(actual: float, target: float, sigma: float) -> float:
    """以 `target` 为中心、`sigma` 为标准差的高斯贴近度（取值 (0, 1]）。

    `sigma <= 0` 时退化为"是否相等"（相等 1.0，否则 0.0），不做除零。
    """
    try:
        a = float(actual)
        t = float(target)
        s = float(sigma)
    except (TypeError, ValueError):
        return 0.0
    if s <= 0:
        return 1.0 if abs(a - t) < 1e-9 else 0.0
    delta = (a - t) / s
    return math.exp(-0.5 * delta * delta)


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _numeric_scores(review_scores: Any) -> list[float]:
    """从评审分里取出可用的数值（容忍 dict / 序列 / 嵌套 dict 的 dimensions）。"""
    if review_scores is None:
        return []
    values: Iterable[Any]
    if isinstance(review_scores, Mapping):
        # 兼容直接传 review 结果：{"dimensions": {...}, "overall": 80}
        nested = review_scores.get("dimensions") if "dimensions" in review_scores else None
        if isinstance(nested, Mapping) and nested:
            values = nested.values()
        else:
            values = review_scores.values()
    elif isinstance(review_scores, (list, tuple, set)):
        values = review_scores
    else:
        values = [review_scores]
    out: list[float] = []
    for value in values:
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (int, float)) and value == value:  # 排除 NaN
            out.append(float(value))
    return out


def length_score(word_count: Any, target_words: Any) -> Optional[float]:
    """字数贴近度（0–1）；目标字数缺失/非正返回 `None`（视为"没有可用分量"）。"""
    try:
        target = float(target_words)
        actual = float(word_count)
    except (TypeError, ValueError):
        return None
    if target <= 0:
        return None
    sigma = max(target * _LENGTH_SIGMA_RATIO, _LENGTH_SIGMA_MIN)
    return gaussian(actual, target, sigma)


def lint_score(lint_report: Any) -> Optional[float]:
    """文风体检得分（0–1）。`lint_report` 可以是 `LintReport` 或它的 `as_dict()`。

    `None` 表示"没有体检"（权重剔除）；空问题列表得 1.0。
    """
    if lint_report is None:
        return None
    issues: Sequence[Any]
    if hasattr(lint_report, "issues"):
        issues = list(getattr(lint_report, "issues") or [])
        severities = [str(getattr(issue, "severity", "") or "") for issue in issues]
    elif isinstance(lint_report, Mapping):
        raw = lint_report.get("issues")
        if not isinstance(raw, list):
            raw = lint_report.get("blocking") if isinstance(lint_report.get("blocking"), list) else []
        severities = [str((item.get("severity") if isinstance(item, Mapping) else "") or "warning") for item in raw]
    else:
        return None
    penalty = 0.0
    for severity in severities:
        if severity == "critical":
            penalty += LINT_CRITICAL_PENALTY
        elif severity == "warning":
            penalty += LINT_WARNING_PENALTY
    return _clamp01(1.0 - penalty)


def fitness_breakdown(
    *,
    review_scores: Any,
    lint_report: Any = None,
    word_count: Any = None,
    target_words: Any = None,
    repetition: Optional[float] = None,
    weights: Optional[Mapping[str, float]] = None,
) -> Dict[str, Any]:
    """综合分及其分项（`{"total", "components", "weights"}`）。

    `components` 只含可用分量；`weights` 是归一化后的实际权重。
    """
    raw: Dict[str, Optional[float]] = {}
    scores = _numeric_scores(review_scores)
    raw["review"] = _clamp01((sum(scores) / len(scores)) / 100.0) if scores else None
    raw["length"] = length_score(word_count, target_words)
    raw["lint"] = lint_score(lint_report)
    if isinstance(repetition, bool) or repetition is None:
        raw["repetition"] = None
    else:
        try:
            raw["repetition"] = 1.0 - _clamp01(float(repetition))
        except (TypeError, ValueError):
            raw["repetition"] = None

    configured = dict(DEFAULT_WEIGHTS)
    if weights:
        for key, value in weights.items():
            try:
                configured[str(key)] = max(0.0, float(value))
            except (TypeError, ValueError):
                continue

    available = {key: value for key, value in raw.items() if value is not None}
    weight_sum = sum(configured.get(key, 0.0) for key in available)
    if not available or weight_sum <= 0:
        return {"total": 0.0, "components": {}, "weights": {}}

    normalised = {key: configured.get(key, 0.0) / weight_sum for key in available}
    total = sum(available[key] * normalised[key] for key in available)
    return {
        "total": round(_clamp01(total), 4),
        "components": {key: round(value, 4) for key, value in available.items()},
        "weights": {key: round(value, 4) for key, value in normalised.items()},
    }


def fitness(
    *,
    review_scores: Any,
    lint_report: Any = None,
    word_count: Any = None,
    target_words: Any = None,
    repetition: Optional[float] = None,
    weights: Optional[Mapping[str, float]] = None,
) -> float:
    """综合分（0–1）。没有可用分量时返回 0.0。"""
    return float(
        fitness_breakdown(
            review_scores=review_scores,
            lint_report=lint_report,
            word_count=word_count,
            target_words=target_words,
            repetition=repetition,
            weights=weights,
        )["total"]
    )
