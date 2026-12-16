"""工具治理策略：轮次上限解析 + 工具返回值 JSON 校验 + 能力开关判据。

## 为什么需要这一层

Agent 的工具调用是三个**开放式**入口：

1. **轮次**：模型/编排可以反复要求"再调一个工具"，没有上限就是无限循环
   —— 每轮都是真金白银的调用与等待。`DEFAULT_CONFIG["max_tool_rounds"]` 给了默认值 30，
   但配置可能是 `None`、字符串、负数、布尔，或被改成 99999：
   解析必须"写错回默认、过大要封顶"。
2. **返回值**：工具结果要经 MCP / JSON 协议传给下一环。返回 `set`、`Path`、
   自定义对象或 `NaN` 的结果看似"拿到了"，实际上序列化就会炸在更远的地方；
   而且炸的时候离出错点很远，排查成本高。
3. **能力开关**：扩展（插件 / MCP）声明的能力可启停；工具声明的能力未启用时
   不该进工具表、也不该被调到 —— 判据只写一处（`capability_allowed`），
   避免工具表放行、调用处拦截这种自相矛盾。

本模块只放**纯判断**：不执行工具、不记日志、不碰磁盘，方便单测与复用。
有状态的那部分（轮次计数 / 重试 / 记诊断）在 `app.application.tool_governance`。
"""

from __future__ import annotations

import inspect
import json
from typing import Any, Iterable

from app.application.config_read import safe_get

__all__ = [
    "DEFAULT_MAX_TOOL_ROUNDS",
    "MAX_TOOL_ROUNDS_CEILING",
    "RETRY_ERROR_PARAM",
    "accepts_retry_error",
    "capability_allowed",
    "max_tool_rounds",
    "validate_tool_payload",
]

#: 未配置 / 配置非法时的工具轮次上限（与 `config_defaults.DEFAULT_CONFIG` 一致）。
DEFAULT_MAX_TOOL_ROUNDS = 30

#: 硬上限：配置写再大也不能超过它（防止把"防失控"改成"不设限"）。
MAX_TOOL_ROUNDS_CEILING = 200

#: 重试时回传「上次返回值为什么没通过 JSON 校验」的关键字参数名。
#: 工具函数若声明了它（或 `**kwargs`），重试时会把错误描述传进去。
RETRY_ERROR_PARAM = "_retry_error"


def max_tool_rounds(config: Any) -> int:
    """读取 `max_tool_rounds`：非法/缺失回退默认 30，超过硬上限钳到 200。"""
    raw = safe_get(config, "max_tool_rounds", DEFAULT_MAX_TOOL_ROUNDS)
    if isinstance(raw, bool):
        return DEFAULT_MAX_TOOL_ROUNDS
    try:
        rounds = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MAX_TOOL_ROUNDS
    if rounds < 1:
        return DEFAULT_MAX_TOOL_ROUNDS
    return min(rounds, MAX_TOOL_ROUNDS_CEILING)


def validate_tool_payload(payload: Any) -> str:
    """校验工具返回值能否按 JSON 传输（MCP 协议要求）。

    返回错误描述；**空串 = 通过**。用 `allow_nan=False` 把 `NaN`/`Infinity`
    也算作不合法 —— 它们在 Python 里能 `json.dumps` 出来，但不是合法 JSON，
    下游浏览器 / 其它语言解析器会直接报错。
    """
    try:
        json.dumps(payload, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        return str(exc) or type(exc).__name__
    return ""


def accepts_retry_error(func: Any) -> bool:
    """工具函数是否接受 `_retry_error` 关键字（显式声明或 `**kwargs`）。

    不接受时重试**不带**该参数 —— 否则工具会因"意外的关键字参数"失败，
    把一次可重试的校验错误变成硬错误（`Tool.execute` 会把 TypeError 吞成失败结果）。
    """
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return False
    for param in signature.parameters.values():
        if param.name == RETRY_ERROR_PARAM or param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
    return False


def capability_allowed(capability: str, enabled: Iterable[str]) -> bool:
    """工具声明的能力是否在「当前已启用能力」内 —— 工具表/工具调用共用的唯一判据。

    三条规则，按顺序：

    1. 未声明能力（空串 / 纯空白）⇒ **内置核心工具**，永远放行；
    2. 精确命中 `enabled` 中的任一项 ⇒ 放行；
    3. 只声明了分组名（不含 `:`，如 `mcp`）⇒ 只要启用了该分组下任一能力
       （`mcp:filesystem`）就放行。

    ❗ 第 3 条只对"分组写法"生效：声明 `mcp:ghost` 的工具**不会**因为
    `mcp:filesystem` 启用而被放行 —— 精确能力与分组能力是两回事。
    """
    name = str(capability or "").strip()
    if not name:
        return True
    names = {str(item).strip() for item in (enabled or ()) if str(item).strip()}
    if name in names:
        return True
    if ":" in name:
        return False
    prefix = f"{name}:"
    return any(item.startswith(prefix) for item in names)
