"""连续性检查的配置策略：阈值解析 + 带配置的检查入口（W1/W2 生产接线）。

## 为什么单独一层

`app.domain.continuity_rules` 只给纯函数（默认阈值是模块常量），
`app.consistency.check_all` 负责拼装；二者都不该知道"用户配置里把阈值调成了几"。
审校输出（`app/generation_ui.py`）与 `check_consistency` 工具（`app/novel_agent.py`）
都需要同一套读取规则 —— 放在这里，两边只调一个函数。

## 配置键（默认值见 `app.config_defaults.py`）

- `consistency_max_idle`：伏笔沉睡超过几章仍未回收 ⇒ 提示（`>= 0`，0 = 埋下下一章就提示）；
- `consistency_absent_core_gap` / `consistency_absent_other_gap`：核心 / 其他角色
  连续几章未在时间线出场 ⇒ 提示（必须 `>= 1`）；
- `consistency_genre_thresholds`：`{题材: {"max_idle": ..., "absent_core_gap": ...,
  "absent_other_gap": ...}}`（也支持 `"default"` 键）。与文风体检的题材覆盖同口径：
  命中题材用题材表、否则回退 `"default"`，再叠加在全局键之上。

非法值（bool / 非数字 / 越界 / 非映射形状）一律**回退上一层**，不抛错 ——
配置写坏不能把审校与工具调用带崩。
"""

from __future__ import annotations

from typing import Any, Dict, Mapping

from app.application.config_read import safe_get
from app.application.threshold_presets import continuity_genre_preset
from app.consistency import check_all
from app.domain.continuity_rules import ABSENT_CORE_GAP, ABSENT_OTHER_GAP
from app.domain.foreshadow import DEFAULT_MAX_IDLE

__all__ = [
    "DEFAULT_THRESHOLDS",
    "check_consistency",
    "consistency_thresholds",
]

#: 域层默认值（与 `app.config_defaults.DEFAULT_CONFIG` 的同名键相等，测试互校）
DEFAULT_THRESHOLDS: Dict[str, int] = {
    "max_idle": DEFAULT_MAX_IDLE,
    "absent_core_gap": ABSENT_CORE_GAP,
    "absent_other_gap": ABSENT_OTHER_GAP,
}

_CONFIG_KEYS: Dict[str, str] = {
    "max_idle": "consistency_max_idle",
    "absent_core_gap": "consistency_absent_core_gap",
    "absent_other_gap": "consistency_absent_other_gap",
}

_MINIMUMS: Dict[str, int] = {
    "max_idle": 0,
    "absent_core_gap": 1,
    "absent_other_gap": 1,
}


def _as_bounded_int(value: Any, default: int, minimum: int) -> int:
    """读成整数并检查下界；bool / 非数字 / 越界都回退 `default`。"""
    if isinstance(value, bool):
        return default
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number >= minimum else default


def _apply_overrides(target: Dict[str, int], overrides: Any) -> None:
    if not isinstance(overrides, Mapping):
        return
    for key, minimum in _MINIMUMS.items():
        if key in overrides:
            target[key] = _as_bounded_int(overrides[key], target[key], minimum)


def consistency_thresholds(config: Any = None, genre: str = "") -> Dict[str, int]:
    """解析最终阈值：域默认值 → 题材内置放宽 → 全局配置键 → 用户题材覆盖。

    用户显式配置（无论全局键还是题材表）始终优先于题材内置默认；
    未配置时按题材放宽默认，避免把叙事驱动型好稿判坏（B6 / §6.4）。
    """
    resolved: Dict[str, int] = dict(DEFAULT_THRESHOLDS)
    _apply_overrides(resolved, continuity_genre_preset(genre))
    for key, default in DEFAULT_THRESHOLDS.items():
        raw = safe_get(config, _CONFIG_KEYS[key], resolved[key])
        resolved[key] = _as_bounded_int(raw, resolved[key], _MINIMUMS[key])

    overrides = safe_get(config, "consistency_genre_thresholds", {})
    if not isinstance(overrides, Mapping):
        return resolved
    name = str(genre or "").strip()
    picked = overrides.get(name) if name else None
    if not isinstance(picked, Mapping):
        picked = overrides.get("default")
    _apply_overrides(resolved, picked)
    return resolved


def check_consistency(
    novel_dir: Any,
    chapter: int,
    text: str,
    *,
    config: Any = None,
    genre: str = "",
) -> Dict[str, Any]:
    """按配置阈值跑完整连续性检查（`app.consistency.check_all` 的带配置入口）。"""
    thresholds = consistency_thresholds(config, genre)
    return check_all(
        novel_dir,
        chapter,
        text,
        max_idle=thresholds["max_idle"],
        core_gap=thresholds["absent_core_gap"],
        other_gap=thresholds["absent_other_gap"],
    )
