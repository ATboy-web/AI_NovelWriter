"""审校策略配置解析：`review_mode` / `review_fitness_threshold` / `review_max_rounds`。

## 为什么需要这一层

W6 在 `DEFAULT_CONFIG` 里加了三个键（见 `app/config_defaults.py`），但"配置里写了"
到"协作编排真的按它跑"之间还差一段**防御式读取**：`config` 可能是 `AppConfig`、
普通 dict、`None`，测试里还会塞 Mock；值也可能是字符串、`None`、负数。

解析规则（都是"偏向保守"的）：

- `review_mode(config)`：只认 `free` / `industrial`，其余一律回退 `free`
  —— 配置写错不能悄悄把用户升级成更严格的门禁。
- `review_fitness_threshold(config)`：`(0, 1]` 的浮点（支持 `"0.8"` 这类数字字符串），
  缺失或非法回退 `0.72`。
- `review_max_rounds(config)`：`1..10` 的整数；缺失/非法返回 `None`，
  由调用方回退到 `NovelAgent.MAX_REVISION_ROUNDS`（测试会改那个类属性）。
"""

from __future__ import annotations

from typing import Any, Optional

from app.application.config_read import safe_get, safe_unit_float

__all__ = [
    "DEFAULT_FITNESS_THRESHOLD",
    "DEFAULT_REVIEW_MODE",
    "MAX_REVIEW_ROUNDS_CEILING",
    "REVIEW_MODES",
    "review_fitness_threshold",
    "review_max_rounds",
    "review_mode",
]

REVIEW_MODES = ("free", "industrial")
DEFAULT_REVIEW_MODE = "free"
DEFAULT_FITNESS_THRESHOLD = 0.72
MAX_REVIEW_ROUNDS_CEILING = 10


def review_mode(config: Any) -> str:
    """审校模式：`free`（只看模型分）或 `industrial`（再加综合分门禁）。"""
    raw = safe_get(config, "review_mode", DEFAULT_REVIEW_MODE)
    if isinstance(raw, str):
        mode = raw.strip().lower()
        if mode in REVIEW_MODES:
            return mode
    return DEFAULT_REVIEW_MODE


def review_fitness_threshold(config: Any) -> float:
    """综合分阈值（0–1）：非法或越界回退默认 `0.72`。"""
    raw = safe_get(config, "review_fitness_threshold", DEFAULT_FITNESS_THRESHOLD)
    parsed = safe_unit_float(raw)
    return parsed if parsed is not None else DEFAULT_FITNESS_THRESHOLD


def review_max_rounds(config: Any) -> Optional[int]:
    """审校轮次上限（1..10）；缺失/非法返回 `None` 让调用方用类默认值。"""
    raw = safe_get(config, "review_max_rounds", None)
    if isinstance(raw, bool):
        return None
    try:
        rounds = int(raw)
    except (TypeError, ValueError):
        return None
    if rounds < 1:
        return None
    return min(rounds, MAX_REVIEW_ROUNDS_CEILING)
