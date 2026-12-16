"""工具调用治理器：轮次预算 + 能力放行 + 返回值 JSON 校验（坏值带错重试一次）。

## 为什么需要它

`ToolRegistry.call` 是**原语**：给名字就执行 —— 没有预算、不看能力开关、
也不检查返回值能不能按 JSON 传输。协作编排（每轮审校都会调一次工具）
直接拿它当循环体用，会同时露出三个口子：

1. **没有上限**：编排/模型可以无限"再来一轮"，每一轮都是真金白银的调用与等待；
2. **停用的能力照样能调**：工具表里藏起来只是"看不见"，按名字仍然调得动；
3. **坏返回值被当成功**：`set` / `Path` / `NaN` / 自定义对象在 `json.dumps` 时才炸，
   而且炸在很远的下游，排查成本极高；重试若不带错误信息，只会原样再错一遍。

所以把这三件事收进一个有状态、依赖可注入的小治理器：

- 轮次计数（**每章归零**，见 `reset()`）；超限直接拒绝，并且**只记一次**诊断，
  避免"每轮都写一条"把日志刷满；
- 能力放行：与工具表用**同一个** `capability_allowed` 判据；
- 返回值校验：不过关时把错误描述通过 `_retry_error` 回传给工具重试一次
  （仅当工具函数接受该参数），仍不过关 ⇒ **不把坏值当结果**，回报结构化失败。

`registry` 只需满足接口 `.get(name)`（返回带 `capability` / `func` 的工具定义）
与 `.call(name, **kwargs)`；日志与诊断都是注入的回调 —— 因此这套逻辑可以
完全脱离 `NovelAgent` 单测。
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Optional

from app.application.tool_policy import (
    DEFAULT_MAX_TOOL_ROUNDS,
    RETRY_ERROR_PARAM,
    accepts_retry_error,
    capability_allowed,
    validate_tool_payload,
)

__all__ = ["ToolCallGovernor"]


class ToolCallGovernor:
    """一次生成会话内的工具调用预算与返回值校验。"""

    def __init__(
        self,
        log: Optional[Callable[[str], None]] = None,
        diag: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._log = log or (lambda _message: None)
        #: 诊断日志**取值函数**（不是实例）：`reset_logger()` 会换掉全局单例，
        #: 缓存实例会指向旧目录 —— 现象是"日志明明该写却没写"，且只在测试里出现。
        self._diag = diag
        self._used = 0
        self._limit_notified = False

    @property
    def used(self) -> int:
        """已执行的工具调用次数（同一次调用的重试**不**另计一轮）。"""
        return self._used

    def reset(self) -> None:
        """预算归零（每章生成开始时调用：新的一章是新的预算）。"""
        self._used = 0
        self._limit_notified = False

    def call(
        self,
        registry: Any,
        tool_name: str,
        kwargs: Optional[dict] = None,
        limit: int = DEFAULT_MAX_TOOL_ROUNDS,
        capabilities: Optional[Iterable[str]] = None,
    ) -> dict:
        """执行一次受治理的工具调用，返回结果字典（**不抛异常**）。

        `capabilities=None` 表示不做能力过滤（与 `ToolRegistry.list_tools` 同口径）。
        """
        payload = dict(kwargs or {})
        if capabilities is not None:
            raw_capability = getattr(registry.get(tool_name), "capability", "")
            # 只认字符串：旧测试用 MagicMock 当注册中心，取其 `capability` 会得到一个
            # Mock 对象 —— 必须按「未声明能力」处理，否则内置工具会被误判成"能力未启用"。
            capability = raw_capability if isinstance(raw_capability, str) else ""
            if not capability_allowed(capability, capabilities):
                return self._blocked(tool_name, capability)
        if self._used >= limit:
            return self._over_limit(tool_name, limit)

        self._used += 1
        result = registry.call(tool_name, **payload)
        error = validate_tool_payload(result)
        if not error:
            return result

        func = getattr(registry.get(tool_name), "func", None)
        retried = False
        if callable(func) and accepts_retry_error(func):
            retried = True
            retry_payload = dict(payload)
            retry_payload[RETRY_ERROR_PARAM] = error
            result = registry.call(tool_name, **retry_payload)
            error = validate_tool_payload(result)
            if not error:
                return result
        return self._invalid(tool_name, error, retried)

    # ---- 拒绝路径：结构化失败 + 一条诊断

    def _blocked(self, tool_name: str, capability: str) -> dict:
        message = f"工具 '{tool_name}' 所属能力未启用：{capability}"
        self._log(f"[工具治理] {message}")
        self._write_diag("tool_capability_blocked", {"tool": tool_name, "capability": capability})
        return {
            "success": False,
            "error": message,
            "tool": tool_name,
            "reason": "capability_disabled",
        }

    def _over_limit(self, tool_name: str, limit: int) -> dict:
        message = f"工具调用轮次已达上限（{limit} 次），已终止"
        if not self._limit_notified:
            self._limit_notified = True
            self._log(f"[工具治理] {message}：{tool_name}")
            self._write_diag(
                "tool_rounds_exhausted",
                {"tool": tool_name, "limit": limit, "used": self._used},
            )
        return {
            "success": False,
            "error": message,
            "tool": tool_name,
            "reason": "round_limit",
        }

    def _invalid(self, tool_name: str, error: str, retried: bool) -> dict:
        message = f"工具 '{tool_name}' 的返回值无法按 JSON 传输：{error}"
        self._log(f"[工具治理] {message}")
        self._write_diag(
            "tool_payload_invalid",
            {"tool": tool_name, "error": error, "retried": retried},
        )
        return {
            "success": False,
            "error": message,
            "tool": tool_name,
            "reason": "invalid_payload",
            "retried": retried,
        }

    def _write_diag(self, event: str, data: dict) -> None:
        """写一条诊断；**诊断不可用 / 写失败都不影响调用方**（治理不该把主流程带崩）。"""
        if self._diag is None:
            return
        try:
            diag = self._diag()
        except Exception:  # noqa: BLE001 - 见 docstring
            return
        if diag is None:
            return
        try:
            diag.log("WARN", event, data)
        except Exception:  # noqa: BLE001 - 同上
            return
