"""模型自主选工具：工具表 → 提示词 → `tool_calls` 解析 → 受治理调用 → 结果回灌。

## 为什么需要这一层

W9 已建好工具注册与治理（轮次预算 / 能力放行 / 返回值 JSON 校验），
`test_tool_governance.py` 也把治理器测得很细；但 `available_tools()` 一直没有
生产消费方 —— **模型根本不知道有哪些工具**，于是"Agent 自主选工具"只停在了
注册表里，`max_tool_rounds` 预算也永远触不到。

本模块补的就是最后一段接线，放在应用层、不依赖 Tk / 网络，可独立单测：

- :func:`format_tools_section` —— 把 `ToolRegistry.list_tools()` 的条目渲染成提示词段，
  只列**当前已启用能力过滤后**的工具（与 `call_tool` 的能力判据同一个来源）；
- :func:`parse_tool_calls` —— **严格**识别模型输出里的
  ``{"tool_calls": [{"name": ..., "arguments": {...}}]}``：
  普通正文（哪怕是合法 JSON 的其它对象）一律不拦截，避免把正文误当指令；
- :func:`execute_tool_calls` —— 通过注入的 `call_tool`（`NovelAgent.call_tool`，
  受 `ToolCallGovernor` 的 `max_tool_rounds` 预算约束）逐个执行并把结果压缩成文本，
  供调用方作为下一轮 user 消息回灌给模型。

## 为什么最多三轮、每轮最多三个

模型可能反复"再查一次"，每轮都是真金白银的调用与等待。这里先设一个**编排序**上限
（3 轮 × 3 调用），治理器的 `max_tool_rounds`（默认 30）仍是最后一道闸门 ——
即使模型不守格式，也刷不出预算。
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Sequence, Tuple

__all__ = [
    "MAX_CALLS_PER_ROUND",
    "MAX_RESULT_CHARS",
    "MAX_TOOL_ROUNDS_PER_TURN",
    "chat_with_tools",
    "execute_tool_calls",
    "format_tools_section",
    "parse_tool_calls",
]

#: 一次生成里最多连续几轮工具调用（超过后要求模型直接输出正文）
MAX_TOOL_ROUNDS_PER_TURN = 3

#: 每轮最多接受几个 tool_call（超出的忽略）
MAX_CALLS_PER_ROUND = 3

#: 单个工具结果回灌给模型时的最大字符数（防止一次查询把上下文吃掉）
MAX_RESULT_CHARS = 1200

#: 工具名（与注册名一致）：只允许标识符，杜绝提示词注入拼进奇怪的名字
_TOOL_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
#: 代码围栏：```json ... ``` / ``` ... ```
_FENCE_RE = re.compile(r"^```[A-Za-z0-9_-]*\s*\n?(.*?)\n?```$", re.DOTALL)


def _schema_params(tool: Dict[str, Any]) -> str:
    """从 `input_schema` 抽参数名列表（仅展示用，不做校验）。"""
    schema = tool.get("input_schema")
    if not isinstance(schema, dict):
        return ""
    properties = schema.get("properties")
    if not isinstance(properties, dict) or not properties:
        return ""
    required = schema.get("required") if isinstance(schema.get("required"), list) else []
    parts = []
    for name in properties:
        if not isinstance(name, str) or not name:
            continue
        parts.append(f"{name}*" if name in required else str(name))
    return ", ".join(parts)


def format_tools_section(tools: Sequence[Dict[str, Any]] | None) -> str:
    """把工具表渲染成注入 Writer 提示词的段落；无可用工具时返回空串。"""
    lines: List[str] = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        name = tool.get("name")
        if not isinstance(name, str) or not _TOOL_NAME_RE.match(name):
            continue
        desc = str(tool.get("description") or "").strip()
        params = _schema_params(tool)
        lines.append(f"- {name}({params})：{desc}" if desc else f"- {name}({params})")
    if not lines:
        return ""

    header = [
        "【可用工具（可选）】",
        "需要核对作品数据（大纲 / 角色 / 出场 / 场景 / 一致性等）时，可以**只输出**下面的 JSON 请求调用工具，"
        "不要同时输出正文：",
        '{"tool_calls": [{"name": "工具名", "arguments": {"参数名": "值"}}]}',
        "系统会执行工具并把结果发回给你；收到结果后再继续创作。不需要工具时直接输出正文即可。",
        f"限制：最多连续 {MAX_TOOL_ROUNDS_PER_TURN} 轮、每轮最多 {MAX_CALLS_PER_ROUND} 个调用；"
        "带 * 的参数必填。可用工具：",
    ]
    return "\n".join(header + lines)


def _strip_fence(text: str) -> str:
    raw = text.strip()
    if raw.startswith("```"):
        match = _FENCE_RE.match(raw)
        if match:
            return match.group(1).strip()
    return raw


def _normalize_calls(raw_calls: Any) -> List[Dict[str, Any]]:
    calls: List[Dict[str, Any]] = []
    if not isinstance(raw_calls, list):
        return calls
    for item in raw_calls:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        arguments = item.get("arguments", item.get("args", {}))
        if arguments is None:
            arguments = {}
        if not isinstance(name, str) or not _TOOL_NAME_RE.match(name):
            continue
        if not isinstance(arguments, dict):
            continue
        calls.append({"name": name, "arguments": arguments})
        if len(calls) >= MAX_CALLS_PER_ROUND:
            break
    return calls


def parse_tool_calls(text: Any) -> List[Dict[str, Any]]:
    """从模型输出中严格解析 `tool_calls`。

    只接受顶层是对象且**只包含** `tool_calls`（兼容 `tool_call` / `reason` 两个已知键）的
    JSON —— 正文里出现别的 JSON（如审校结果、世界设定）不能被误当作工具调用。
    解析失败 / 形状不对一律返回空列表（按"模型没有调用工具"处理）。
    """
    if not isinstance(text, str):
        return []
    raw = _strip_fence(text)
    if not raw.startswith("{"):
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    allowed_keys = {"tool_calls", "tool_call", "reason"}
    if set(data) - allowed_keys:
        return []
    if "tool_calls" in data:
        return _normalize_calls(data.get("tool_calls"))
    if "tool_call" in data:
        single = data.get("tool_call")
        return _normalize_calls([single] if isinstance(single, dict) else single)
    return []


def _render_result(result: Any) -> str:
    try:
        rendered = json.dumps(result, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        rendered = str(result)
    if len(rendered) > MAX_RESULT_CHARS:
        rendered = rendered[:MAX_RESULT_CHARS] + f"…（已截断，原长 {len(rendered)} 字符）"
    return rendered


def chat_with_tools(
    ai: Any,
    system: str,
    prompt: str,
    response: str,
    call_tool: Callable[..., Any] | None,
    *,
    max_tokens: int,
    log: Callable[[str], None] | None = None,
    label: str = "",
    max_rounds: int = MAX_TOOL_ROUNDS_PER_TURN,
) -> str:
    """从已有首轮响应开始处理工具调用循环，返回最终正文。

    - 模型没输出 `tool_calls` ⇒ **原样返回**（零额外调用）；
    - 有 ⇒ 执行、回灌、再次请求；最多 `max_rounds` 轮 + 一次强制出正文；
    - 强制后仍只输出工具指令 ⇒ 返回空串（不能把工具 JSON 当正文写进书里）。
    短章 Writer 与长章分段续写共用这一实现（先前只有短章接了工具）。
    """
    if not callable(call_tool):
        return response
    log = log or (lambda _message: None)
    messages: List[Dict[str, Any]] = [{"role": "user", "content": prompt}]

    def _chat() -> str:
        return ai.chat(
            messages,
            system=system,
            max_tokens=max_tokens,
            thinking_enabled=False,
            allow_reasoning_fallback=False,
        )

    for _round in range(max(1, int(max_rounds))):
        calls = parse_tool_calls(response)
        if not calls:
            return response
        lines, _records = execute_tool_calls(calls, call_tool)
        log(f"[Writer] {label}工具调用：{', '.join(c['name'] for c in calls)}")
        messages.append({"role": "assistant", "content": response})
        messages.append(
            {
                "role": "user",
                "content": (
                    "【工具调用结果】\n"
                    + "\n".join(lines)
                    + "\n\n请基于以上结果继续：需要再调用工具就只输出工具调用 JSON；"
                    "不需要就直接输出本章正文（不要解释工具调用过程）。"
                ),
            }
        )
        response = _chat()
    if parse_tool_calls(response):
        messages.append({"role": "assistant", "content": response})
        messages.append({"role": "user", "content": "工具调用已达上限，请不要再调用工具，直接输出本章正文。"})
        response = _chat()
    if parse_tool_calls(response):
        log(f"[Writer] {label}工具调用轮次用尽仍返回工具指令，放弃本次草稿")
        return ""
    return response


def execute_tool_calls(
    calls: Sequence[Dict[str, Any]],
    call_tool: Callable[..., Any],
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """逐个执行工具调用，返回 `(回灌给模型的文本行, 结构化记录)`。

    单次调用抛异常或返回 `success=False` 都不中断整轮：失败结果照常回灌给模型，
    由模型决定下一步；治理器（预算/能力/校验）在 `call_tool` 内部生效。
    """
    lines: List[str] = []
    records: List[Dict[str, Any]] = []
    for call in list(calls)[:MAX_CALLS_PER_ROUND]:
        name = str(call.get("name") or "")
        arguments = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
        try:
            result = call_tool(name, **arguments)
        except Exception as exc:  # noqa: BLE001 - 工具失败要回灌给模型，而不是打断生成
            result = {"success": False, "error": f"{type(exc).__name__}: {exc}"}
        try:
            args_text = json.dumps(arguments, ensure_ascii=False)
        except (TypeError, ValueError):
            args_text = str(arguments)
        lines.append(f"- {name}({args_text}) → {_render_result(result)}")
        records.append({"name": name, "arguments": arguments, "result": result})
    return lines, records
