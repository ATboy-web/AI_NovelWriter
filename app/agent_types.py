"""智能体领域类型与工具协议（从 `app/novel_agent.py` 平移，拆分批次 5a）。

搬出内容：`MessageRole` / `AgentMessage` / `Tool` / `ToolRegistry` /
`_plugin_tool_identifier` / `_safe_tool_error` / `_TOOL_ERROR_MAX_CHARS`。
`app/novel_agent.py` 仍 `from .agent_types import ...` **再导出**，既有
`from app.novel_agent import Tool, ToolRegistry, AgentMessage, MessageRole`
的调用方与测试无需改动。

⚠️ 本模块自带 `logger` 兜底（loguru → 标准库 logging）。`app/novel_agent.py`
的同名兜底另有守卫 `tests/test_import_fallbacks.py` 直接探测其源码，
**不要把两边的 logger 语义合并/挪走**。
"""

try:
    from loguru import logger
except ImportError:
    import logging

    logger = logging.getLogger(__name__)

import hashlib
import re
from datetime import datetime
from enum import Enum
from typing import Callable, Dict, Iterable, List, Optional

from .application.tool_policy import capability_allowed

# ===== 标准化通信协议 (参考 MCP/A2A) =====


class MessageRole(Enum):
    SYSTEM = "system"
    PLOT = "plot_designer"
    WORLD = "world_builder"
    WRITER = "writer"
    REVIEWER = "reviewer"
    EDITOR = "editor"
    TOOL = "tool"


class AgentMessage:
    """标准化Agent消息 - 参考MCP协议"""

    def __init__(self, role: MessageRole, action: str, content: str, metadata: Dict = None):
        self.role = role
        self.action = action
        self.content = content
        self.metadata = metadata or {}
        self.timestamp = datetime.now().isoformat()

    def to_dict(self) -> Dict:
        return {
            "role": self.role.value,
            "action": self.action,
            "content": self.content[:300],
            "metadata": self.metadata,
            "timestamp": self.timestamp,
        }


# ===== 标准化工具系统 (参考 MCP Tool协议) =====

#: 工具异常回灌给模型/界面的最大长度（超长只留前缀，完整堆栈在诊断日志里）。
_TOOL_ERROR_MAX_CHARS = 300


def _plugin_tool_identifier(plugin_name: str, raw_name: str, index: int) -> str:
    """把插件声明的工具名规范化为 `tool_loop` 可识别的 ASCII 标识符。

    `app.application.tool_loop._TOOL_NAME_RE` 只接受 `^[A-Za-z_][A-Za-z0-9_]*$`。
    插件文档示例里的「我的工具」这类中文名若原样注册，会出现在 `list_tools()`
    里却被提示词格式化与调用解析静默丢弃（"看得见、调不动"）。这里统一生成：

        plugin_<插件名ASCII片段>_<原工具名ASCII片段>_<hash>

    片段为空时用 `p` / `t` 占位；hash 取 `插件名/原名/序号`，保证不同插件的
    同名工具不互相覆盖，且每次加载得到同一个名字（模型可以稳定记住）。
    """

    def _slug(text: str, limit: int) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9]+", "_", str(text or "")).strip("_").lower()
        return cleaned[:limit]

    plugin_part = _slug(plugin_name, 16) or "p"
    tool_part = _slug(raw_name, 20) or "t"
    digest = hashlib.sha1(f"{plugin_name}:{raw_name}:{index}".encode("utf-8")).hexdigest()[:6]
    return f"plugin_{plugin_part}_{tool_part}_{digest}"


def _safe_tool_error(exc: Exception) -> str:
    """把工具异常转成「类型: 脱敏截断摘要」，可直接回灌给模型或界面。

    工具失败信息会进模型上下文与界面日志，原始 `str(e)` 可能带出本机路径、
    请求 URL 或凭据碎片；这里只保留异常类型与脱敏后的前 300 字。
    """
    try:
        from .diagnostic_logger import redact_text

        detail = redact_text(str(exc))
    except Exception:
        detail = str(exc)
    try:
        import os

        home = os.path.expanduser("~")
        if home and len(home) > 3:
            detail = detail.replace(home, "~").replace(home.replace("\\", "/"), "~")
    except Exception as home_exc:  # noqa: BLE001 - 路径脱敏是锦上添花，失败时保留原始摘要
        logger.debug(f"[工具] 本机路径脱敏失败（保留原始摘要）: {type(home_exc).__name__}")
    if len(detail) > _TOOL_ERROR_MAX_CHARS:
        detail = detail[:_TOOL_ERROR_MAX_CHARS] + "…"
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


class Tool:
    """标准化工具定义"""

    def __init__(
        self,
        name: str,
        description: str,
        func: Callable,
        input_schema: Dict = None,
        category: str = "general",
        capability: str = "",
    ):
        self.name = name
        self.description = description
        self.func = func
        self.input_schema = input_schema or {}
        self.category = category
        # W9：能力名。空串 = 内置核心工具（不受能力开关影响）；
        # 非空时只有「该能力已启用」才会出现在过滤后的工具表里、也才调得动。
        # 约定 `<kind>` 或 `<kind>:<name>`（如 `mcp`、`mcp:filesystem`、`plugin:去油文风`）；
        # 声明 `<kind>`（分组）表示「该 kind 下任一能力启用即可用」——
        # 判据唯一实现在 `application.tool_policy.capability_allowed`。
        self.capability = str(capability or "").strip()

    def execute(self, **kwargs) -> Dict:
        try:
            result = self.func(**kwargs)
            return {"success": True, "result": result, "tool": self.name}
        except Exception as e:
            # 失败信息会原样回灌给模型/界面：只回「异常类型 + 脱敏截断后的摘要」，
            # 避免把内部绝对路径、请求 URL 或凭据碎片带进上下文（诊断日志里另有完整堆栈）。
            return {"success": False, "error": _safe_tool_error(e), "tool": self.name}


class ToolRegistry:
    """工具注册中心 - 参考MCP工具列表"""

    def __init__(self):
        self._tools: Dict[str, Tool] = {}

    def register(self, tool: Tool):
        self._tools[tool.name] = tool
        return self

    def get(self, tool_name: str) -> Optional[Tool]:
        """按名字取工具定义（找不到返回 `None`）—— 工具治理要看它的 `capability` / `func`。"""
        return self._tools.get(tool_name)

    def list_tools(self, agent_type: str = None, enabled_capabilities: Optional[Iterable[str]] = None) -> List[Dict]:
        """列出工具元数据。

        `enabled_capabilities=None`（默认）**不做能力过滤** —— 保持旧行为，
        也是「对外全量暴露」（MCP 服务端 `tools/list`）的口径；
        传入能力名集合时，声明了 capability 而该能力未启用的工具会被剔除。
        """
        tools = []
        for name, tool in self._tools.items():
            if agent_type and tool.category != agent_type and tool.category != "general":
                continue
            if enabled_capabilities is not None and not capability_allowed(tool.capability, enabled_capabilities):
                continue
            entry = {
                "name": tool.name,
                "description": tool.description,
                "category": tool.category,
                "input_schema": tool.input_schema,
            }
            # 只对声明了能力的工具多写一个键：老工具的输出形状保持不变。
            if tool.capability:
                entry["capability"] = tool.capability
            tools.append(entry)
        return tools

    def call(self, tool_name: str, **kwargs) -> Dict:
        if tool_name not in self._tools:
            return {"success": False, "error": f"Tool '{tool_name}' not found"}
        return self._tools[tool_name].execute(**kwargs)
