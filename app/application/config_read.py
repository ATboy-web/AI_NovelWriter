"""防御式读取配置值（应用层共用）。

## 为什么单独一个文件

`config` 在不同调用点的形状并不统一：生产是 `AppConfig`（有 `.get(key, default)`），
单测里可能是普通 dict、`None`，甚至 Mock。W3/W6 都要从配置里读开关与阈值，
如果每处都写 `config.get(...)`，任何一处漏判都会在**生成主链路**上抛
`AttributeError` / `TypeError`。

本模块只做一件事：怎么都读出一个可用的值——读不到、形状不对、`.get` 抛异常，
一律回退到调用方给的默认值。
"""

from __future__ import annotations

import math
from typing import Any

__all__ = ["safe_get", "safe_unit_float"]


def safe_get(config: Any, key: str, default: Any = None) -> Any:
    """读 `config[key]`；`None` / 没有 `.get` / `.get` 抛异常 / 值为 `None` 都回退默认。"""
    if config is None:
        return default
    getter = getattr(config, "get", None)
    if not callable(getter):
        return default
    try:
        value = getter(key, default)
    except Exception:  # noqa: BLE001 - 配置读取失败不该阻断主流程
        return default
    return default if value is None else value


def safe_unit_float(value: Any) -> float | None:
    """把配置值转成 `(0, 1]` 内的浮点；bool / 非数字 / NaN / ∞ / 越界返回 `None`。"""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or not (0.0 < number <= 1.0):
        return None
    return number
