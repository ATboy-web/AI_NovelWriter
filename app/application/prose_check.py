"""审校阶段的文风体检接入：读配置开关、按题材覆盖阈值、给审校阶段提供报告。

## 为什么单独一层

`app.domain.prose.prose_lint` 是纯函数，不知道"用户有没有开这个功能""这本书是什么题材"。
把配置解析放在应用层，审校阶段（`EvaluateReview`）只调一个函数，
测试也可以直接传 `config=None` 走默认。

## 配置键（见 `app/config_defaults.py`）

- `prose_lint_enabled`：总开关，默认开；关了就不体检、不注入、不入记录；
- `prose_lint_block`：是否允许 critical 级结论**阻断**生成通过（默认关）；
- `prose_lint_genre_thresholds`：`{题材: {阈值键: 值}}`，按题材覆盖默认阈值。
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

from app.application.config_read import safe_get
from app.application.threshold_presets import prose_genre_preset
from app.domain.prose import LintReport, detect_language, prose_lint, thresholds_for

__all__ = [
    "effective_prose_thresholds",
    "lint_block_enabled",
    "lint_enabled",
    "review_prose_lint",
    "thresholds_for_genre",
]


def lint_enabled(config: Any) -> bool:
    """文风体检总开关（默认开）。"""
    return bool(safe_get(config, "prose_lint_enabled", True))


def lint_block_enabled(config: Any) -> bool:
    """是否允许 critical 级结论阻断通过（默认关）。"""
    return bool(safe_get(config, "prose_lint_block", False))


def thresholds_for_genre(config: Any, genre: str = "") -> Dict[str, Any]:
    """取该题材的阈值覆盖；没有配置/题材为空/形状不对都返回空字典。"""
    raw = safe_get(config, "prose_lint_genre_thresholds", {})
    if not isinstance(raw, Mapping):
        return {}
    name = str(genre or "").strip()
    if name:
        specific = raw.get(name)
        if isinstance(specific, Mapping):
            return dict(specific)
    default = raw.get("default")
    return dict(default) if isinstance(default, Mapping) else {}


def effective_prose_thresholds(config: Any = None, genre: str = "", language: str = "zh") -> Dict[str, Any]:
    """生效阈值覆盖：题材内置放宽默认 ← 用户 `prose_lint_genre_thresholds` 显式覆盖。

    内置题材预设只对中文阈值做放宽；英文默认本身已更宽（对话 25% / 句长 30 词），
    题材预设套到英文时再取一次 min/max，保证不会反而收紧。用户显式配置始终原样生效。
    """
    merged = prose_genre_preset(genre)
    if merged and str(language or "").lower().startswith("en"):
        base = thresholds_for("en")
        if "dialog_ratio_min" in merged:
            merged["dialog_ratio_min"] = min(merged["dialog_ratio_min"], base["dialog_ratio_min"])
        if "sentence_max" in merged:
            merged["sentence_max"] = max(merged["sentence_max"], base["sentence_max"])
    merged.update(thresholds_for_genre(config, genre))
    return merged


def review_prose_lint(content: str, *, config: Any = None, genre: str = "") -> Optional[LintReport]:
    """审校用体检：开关关闭返回 `None`（调用方据此跳过注入与入记录）。"""
    if not lint_enabled(config):
        return None
    thresholds = effective_prose_thresholds(config, genre, detect_language(content))
    return prose_lint(content, thresholds or None)
