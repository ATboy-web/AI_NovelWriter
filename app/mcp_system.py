"""MCP（Model Context Protocol）支持（v3.2 新增）。

## 先澄清一件容易误解的事

本仓 **早就有 MCP 形状的内部约定**，只是没有 MCP 传输层：

| 已有 | 位置 | 说明 |
|---|---|---|
| `AgentMessage` | `novel_agent.py:197` | 注释就写着"参考MCP协议" |
| `Tool` / `ToolRegistry` | `novel_agent.py:220/240` | 有 `input_schema`、有 `list_tools(agent_type)` / `call(tool_name, **kwargs)` |
| `MessageRole` | `novel_agent.py:187` | 含 `TOOL` 角色 |

所以本模块**不重新发明工具系统**，而是：

> 把已有的 `Tool` / `ToolRegistry` **接到真正的 MCP 线路上** ——
> 一边是 **客户端**（连外部 MCP server，把它的工具变成本应用可调用的工具），
> 一边是 **服务端**（把本应用自己的工具按 MCP 规范暴露出去）。

这正是"接线"而不是"又一次注册即遗忘"：如果没有真实消费者，
本模块会和被删掉的 `plugin_system.py` 一样，只是又一个漂亮的空壳。

## 设计约束（与仓内既有惯例对齐）

1. **注册表驱动** —— 支持的传输方式与 JSON-RPC 方法各有一张表，
   新增一种传输 / 一个方法只改表一处（同 `PLUGIN_TYPES` / `ProviderRegistry`）。
2. **结构化结果** —— `MCPResult`（`ok` / `message` / `detail` / `as_dict()`），
   仿 `BalanceResult` / `PluginResult` / `ImageGenResult`。
3. **路径唯一来源** —— `default_servers_file()`；别在面板或 UI 里再拼一次。
4. **懒加载 + 失败即降级** —— `get_mcp_manager()` 构造失败返回 `None`，
   绝不让 MCP 不可用拖垮应用启动。
5. **不阻塞界面** —— 连外部 server 要起进程 / 发网络请求，全部走 `BackgroundRunner`。

## 安全边界（不承诺做不到的事）

MCP server 有两种来源，风险完全不同，必须分开说：

- **stdio server**：本应用会**启动一个本地进程**（`command` + `args`）。
  它和插件一样是"以本应用同等权限运行的代码"。本模块能做的是：
  把要执行的命令行**在启用前原文展示**、默认**不启用**、
  启用状态持久化以便审计 —— **不能**沙箱化它。
- **HTTP server**：一次出网请求。会带上你在配置里写的 headers
  （可能含 API Key）—— 面板必须**明确提示**这一点。

结论：本模块的定位是**让"将执行什么"变得可见**，而不是"让不可信 server 变安全"。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from loguru import logger

from app.extension_registry import (
    ExtensionRegistry,
    JsonStateFile,
    normalize_requires,
    sanitize_extension_name,
)

__all__ = [
    "TRANSPORTS",
    "TRANSPORT_LABELS",
    "JSONRPC_METHODS",
    "MCP_PROTOCOL_VERSION",
    "MCPResult",
    "MCPToolInfo",
    "MCPServerSpec",
    "MCPClient",
    "MCPServer",
    "MCPManager",
    "default_servers_file",
    "sanitize_server_name",
    "build_child_env",
    "is_sensitive_env_name",
    "parse_sse_payload",
    "extract_rpc_result",
    "build_initialize_params",
    "build_tools_list_params",
    "build_tools_call_params",
    "get_mcp_manager",
    "reset_mcp_manager",
]

#: MCP 协议版本（2024-11-05 是当前被广泛实现的一版）。
MCP_PROTOCOL_VERSION = "2024-11-05"

#: 允许明文 http 的本机主机名（本地 MCP server）。
_ALLOWED_INSECURE_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})

#: 子进程**不继承**的敏感环境变量（L-1）。
#:
#: `stdio` 传输会启动一个第三方进程，旧实现把 `os.environ` 整个传下去 ——
#: 于是 MCP server 能读到本机的 `OPENAI_API_KEY` / `AWS_SECRET_ACCESS_KEY` /
#: GitHub token 等。这里按"名字像凭据就不传"的保守规则剥离，
#: 同时保留 `MCP_SPEC.env` 允许用户显式补充（那本来就是配置者已知的内容）。
_SENSITIVE_ENV_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "AUTH", "COOKIE")


def _is_loopback_url(url: str) -> bool:
    """URL 的主机是否是本机回环地址。"""
    from urllib.parse import urlparse

    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host in _ALLOWED_INSECURE_HOSTS


def is_sensitive_env_name(name: str) -> bool:
    """环境变量名是否"看起来像凭据"。"""
    upper = str(name).upper()
    return any(marker in upper for marker in _SENSITIVE_ENV_MARKERS)


def build_child_env(extra: Optional[dict] = None) -> dict[str, str]:
    """构造子进程环境：剥离敏感变量 + 合并配置里显式声明的 `env`（L-1）。

    用户显式在 `mcp_servers.json` 的 `env` 里写下的值**会保留** ——
    那是配置者主动交给该 server 的，与"被动继承整台机器所有密钥"是两回事。
    """
    env = {str(k): str(v) for k, v in os.environ.items() if not is_sensitive_env_name(k)}
    for key, value in (extra or {}).items():
        env[str(key)] = str(value)
    return env


#: 支持的传输方式 → 说明（「新增一种传输只改这里一处」）。
TRANSPORTS: dict[str, str] = {
    "stdio": "本地进程（command + args，走标准输入输出）",
    "http": "远程 HTTP 服务（JSON-RPC over HTTP）",
}

TRANSPORT_LABELS: dict[str, str] = dict(TRANSPORTS)

#: JSON-RPC 方法表：方法名 → (是否通知、默认超时秒)。
#: 与 `ProviderRegistry` 同构 —— 路由靠查表，不靠 if/elif 长链。
JSONRPC_METHODS: dict[str, dict[str, Any]] = {
    "initialize": {"notification": False, "timeout": 15.0, "desc": "握手，协商协议版本与能力"},
    "notifications/initialized": {"notification": True, "timeout": 5.0, "desc": "握手完成通知"},
    "tools/list": {"notification": False, "timeout": 20.0, "desc": "列出服务端可用工具"},
    "tools/call": {"notification": False, "timeout": 120.0, "desc": "调用服务端某个工具"},
    "ping": {"notification": False, "timeout": 10.0, "desc": "连通性探测"},
}

#: 服务器名白名单：字母 / 数字 / 中文 / 下划线 / 连字符 / 点。
_SERVER_NAME_PATTERN_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.")


#: 单次 stdio 调用的最大等待秒数（超过判定为挂死并 kill）。
_STDIO_CALL_TIMEOUT = 120.0

#: 读取一行响应的上限（防止服务端狂刷输出撑爆内存）。
_MAX_LINE_BYTES = 8 * 1024 * 1024


def default_servers_file() -> Path:
    """MCP 服务器配置文件的唯一来源 —— 别在别处再拼一次这个路径。"""
    return Path.home() / ".ai_novel_writer" / "mcp_servers.json"


def sanitize_server_name(name: str) -> Optional[str]:
    """校验服务器名：非空、≤64、只含白名单字符、不以下划线/点开头。

    结构性判据（长度 / 路径分隔符 / `..` / 前导点）与插件名共用
    `extension_registry.sanitize_extension_name`，本函数只给 MCP 这一侧的字符集
    （ASCII 字母数字 + `_-.` + 汉字）并额外禁止前导 `_`。
    返回清洗后的名字，非法返回 `None`。
    """
    return sanitize_extension_name(
        name,
        char_ok=lambda cleaned: all(ch in _SERVER_NAME_PATTERN_CHARS or ("\u4e00" <= ch <= "\u9fff") for ch in cleaned),
        forbid_leading="_",
    )


def parse_sse_payload(text: str) -> Optional[dict]:
    """从 SSE 风格的响应体里取出第一条 JSON-RPC 消息。

    MCP 的 Streamable HTTP 传输会返回 `event: message\\ndata: {...}`。
    兼容三种形态：
    1. 纯 JSON（`{"jsonrpc": ...}`）
    2. 单条 SSE（`data: {...}`）
    3. 多行 SSE（取第一条带 `data:` 的行）

    取不到返回 `None`。
    """
    if not text:
        return None
    stripped = text.strip()
    if not stripped:
        return None
    # 形态 1：纯 JSON
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError as exc:
            logger.debug(f"[mcp_system] 已忽略异常（json.JSONDecodeError）：{exc}")
    # 形态 2/3：SSE
    for line in stripped.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[len("data:") :].strip()
        if not payload:
            continue
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return None


def extract_rpc_result(message: dict) -> tuple[bool, Any, str]:
    """把一条 JSON-RPC 响应拆成 `(ok, result, error_text)`。

    这是**唯一**的判据点 —— 别在客户端各方法里各写一遍。
    """
    if not isinstance(message, dict):
        return False, None, "响应不是 JSON 对象"
    if "error" in message and message["error"]:
        err = message["error"]
        if isinstance(err, dict):
            text = f"{err.get('code', '?')}: {err.get('message', '未知错误')}"
        else:
            text = str(err)
        return False, None, text
    if "result" not in message:
        return False, None, "响应缺少 result 字段"
    return True, message["result"], ""


def build_initialize_params(client_name: str = "ai-novel-writer") -> dict:
    """构造 `initialize` 请求参数。"""
    return {
        "protocolVersion": MCP_PROTOCOL_VERSION,
        "capabilities": {"tools": {}},
        "clientInfo": {"name": client_name, "version": "1.0"},
    }


def build_tools_list_params(cursor: str = "") -> dict:
    """构造 `tools/list` 请求参数（cursor 为空则不带分页字段）。"""
    params: dict[str, Any] = {}
    if cursor:
        params["cursor"] = cursor
    return params


def build_tools_call_params(tool_name: str, arguments: Optional[dict] = None) -> dict:
    """构造 `tools/call` 请求参数。"""
    return {"name": tool_name, "arguments": dict(arguments or {})}


@dataclass
class MCPResult:
    """MCP 操作结果（结构化）。

    仿 `BalanceResult` / `PluginResult`：界面能直接展示"为什么失败"，
    而不是只拿到一个 `None` 或一句异常字符串。
    """

    ok: bool
    message: str = ""
    detail: dict = field(default_factory=dict)
    server: str = ""
    tool: str = ""

    @classmethod
    def success(cls, message: str = "", **detail: Any) -> "MCPResult":
        return cls(ok=True, message=message, detail=dict(detail))

    @classmethod
    def failed(cls, message: str, **detail: Any) -> "MCPResult":
        return cls(ok=False, message=message, detail=dict(detail))

    @classmethod
    def not_configured(cls, message: str = "未配置任何 MCP 服务器") -> "MCPResult":
        return cls(ok=False, message=message, detail={"reason": "not_configured"})

    @classmethod
    def timeout(cls, message: str, **detail: Any) -> "MCPResult":
        d = dict(detail)
        d["reason"] = "timeout"
        return cls(ok=False, message=message, detail=d)

    @property
    def reason(self) -> str:
        return str(self.detail.get("reason", "") or "")

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "message": self.message,
            "detail": self.detail,
            "server": self.server,
            "tool": self.tool,
        }

    def __bool__(self) -> bool:
        return self.ok


@dataclass
class MCPToolInfo:
    """一个 MCP 工具的描述（服务端返回的 `tools/list` 条目）。"""

    name: str
    description: str = ""
    input_schema: dict = field(default_factory=dict)
    server: str = ""

    @classmethod
    def from_wire(cls, raw: dict, server: str = "") -> "MCPToolInfo":
        schema = raw.get("inputSchema") or raw.get("input_schema") or {}
        return cls(
            name=str(raw.get("name", "")),
            description=str(raw.get("description", "") or ""),
            input_schema=schema if isinstance(schema, dict) else {},
            server=server,
        )

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
            "server": self.server,
        }


@dataclass
class MCPServerSpec:
    """一个 MCP 服务器的配置（来自 `mcp_servers.json` 的一条）。"""

    name: str
    transport: str = "stdio"
    command: str = ""
    args: list = field(default_factory=list)
    url: str = ""
    headers: dict = field(default_factory=dict)
    env: dict = field(default_factory=dict)
    enabled: bool = False
    description: str = ""
    # W9 能力元数据（老配置缺这些键时按默认值补齐，读回不报错）
    capability: str = ""
    default_enabled: bool = False
    requires: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # 未声明（或只写了空白）时退回 `mcp:<name>`；另外两个字段按语义归一。
        declared = str(self.capability or "").strip()
        self.capability = declared or f"mcp:{self.name}"
        self.default_enabled = bool(self.default_enabled)
        self.requires = normalize_requires(self.requires)

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "transport": self.transport,
            "command": self.command,
            "args": list(self.args),
            "url": self.url,
            "headers": dict(self.headers),
            "env": dict(self.env),
            "enabled": self.enabled,
            "description": self.description,
            "capability": self.capability,
            "default_enabled": self.default_enabled,
            "requires": list(self.requires),
        }

    @classmethod
    def from_dict(cls, raw: dict) -> Optional["MCPServerSpec"]:
        if not isinstance(raw, dict):
            return None
        name = sanitize_server_name(str(raw.get("name", "")))
        if not name:
            return None
        transport = str(raw.get("transport", "stdio") or "stdio").strip().lower()
        if transport not in TRANSPORTS:
            transport = "stdio"
        args = raw.get("args") or []
        if not isinstance(args, list):
            args = [str(args)]
        headers = raw.get("headers") or {}
        env = raw.get("env") or {}
        return cls(
            name=name,
            transport=transport,
            command=str(raw.get("command", "") or ""),
            args=[str(a) for a in args],
            url=str(raw.get("url", "") or ""),
            headers=dict(headers) if isinstance(headers, dict) else {},
            env=dict(env) if isinstance(env, dict) else {},
            enabled=bool(raw.get("enabled", False)),
            description=str(raw.get("description", "") or ""),
            capability=str(raw.get("capability", "") or ""),
            default_enabled=bool(raw.get("default_enabled", False)),
            requires=normalize_requires(raw.get("requires")),
        )

    def is_usable(self) -> tuple[bool, str]:
        """这条配置是否足以发起连接（不实际连）。"""
        if self.transport == "stdio":
            if not self.command:
                return False, "stdio 传输缺少 command"
            if shutil.which(self.command) is None and not os.path.isabs(self.command):
                return False, f"找不到可执行文件：{self.command}"
            return True, ""
        if self.transport == "http":
            if not self.url:
                return False, "http 传输缺少 url"
            if not (self.url.startswith("http://") or self.url.startswith("https://")):
                return False, "url 必须以 http:// 或 https:// 开头"
            # L-2：明文 http 只允许本机。远程 MCP 的 headers 里通常带 Bearer token，
            # 用 http 等于把凭据明文发到网络上。
            if self.url.startswith("http://") and not _is_loopback_url(self.url):
                return False, "远程 MCP 必须使用 https（http 会把 headers 里的凭据明文发出）"
            return True, ""
        return False, f"未知传输方式：{self.transport}"

    def command_line(self) -> str:
        """给用户看的、将被执行的完整命令行（用于启用前展示）。"""
        if self.transport != "stdio":
            return self.url
        parts = [self.command] + list(self.args)
        return " ".join(p if " " not in p else f'"{p}"' for p in parts)


class _JsonRpcError(Exception):
    """内部：一次 JSON-RPC 往返失败。"""


class MCPClient:
    """连一个 MCP 服务器。

    两种传输：

    - `stdio`：起本地进程，按行读写 JSON-RPC（MCP 的标准 stdio 传输）。
    - `http`：POST JSON-RPC 到 `url`，响应体可能是纯 JSON 或 SSE。

    **每次调用起一个短命连接，用完即关**。理由：MCP server 的常驻连接
    需要处理进程僵死、管道半闭、并发复用等一堆状态；本应用对 MCP 的调用
    是**低频**的（列工具 / 按需调工具），短命连接的实现复杂度和故障面都小得多。
    """

    def __init__(self, spec: MCPServerSpec, log: Callable[[str], None] = None):
        self.spec = spec
        self._log = log or (lambda _m: None)
        self._counter = 0
        self._lock = threading.Lock()

    # ---------- JSON-RPC 信封 ----------

    def _next_id(self) -> int:
        with self._lock:
            self._counter += 1
            return self._counter

    def _envelope(self, method: str, params: Optional[dict]) -> dict:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not JSONRPC_METHODS.get(method, {}).get("notification", False):
            msg["id"] = self._next_id()
        return msg

    @staticmethod
    def _with_id(msg: dict, msg_id: int) -> dict:
        """给一条请求消息指定固定的 id（用于在同一进程里配对多条响应）。"""
        out = dict(msg)
        out["id"] = msg_id
        return out

    def _timeout_for(self, method: str) -> float:
        return float(JSONRPC_METHODS.get(method, {}).get("timeout", 30.0))

    # ---------- stdio ----------

    def _spawn_stdio(self) -> subprocess.Popen:
        cmd = [self.spec.command] + list(self.spec.args)
        # L-1：不把整台机器的环境变量交给第三方进程（见 build_child_env 的说明）
        env = build_child_env(self.spec.env)
        # ❗ 起进程本身会失败（命令不存在、没有执行权限、路径含非法字符）。
        # 不在这里兜住的话，`FileNotFoundError` 会一路冒到调用方 ——
        # 而调用方（面板）已经把它当"结构化结果"处理了。
        try:
            return subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
        except (OSError, ValueError) as e:
            raise _JsonRpcError(f"无法启动 {self.spec.command}：{e}") from None

    def _communicate_stdio(self, proc: subprocess.Popen, text: str, timeout: float, method: str) -> tuple[str, str]:
        """写入并等待子进程退出，超时则 kill（不留常驻进程）。"""
        try:
            stdout, stderr = proc.communicate(text, timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.communicate()
            except Exception as cleanup_exc:  # noqa: BLE001 - 清理阶段的失败不影响超时判定
                logger.debug(
                    f"[MCP] 超时后清理 {method} 子进程失败（忽略）: {type(cleanup_exc).__name__}: {cleanup_exc}"
                )
            raise _JsonRpcError(f"{method} 超时（>{timeout:.0f}s）") from None
        finally:
            # 不可达：`communicate()` 会一直等到子进程退出（这一点在
            # tests/test_mcp_system_stdio.py 里用真子进程验证过），超时分支则
            # 已在上面 `proc.kill()` 过。留作"将来改用非阻塞读"时的清理位。
            if proc.poll() is None:  # pragma: no cover - communicate 等进程结束
                proc.kill()
        if len(stdout or "") > _MAX_LINE_BYTES:
            raise _JsonRpcError("服务端输出超过 8MB，已中止")
        return stdout or "", stderr or ""

    @staticmethod
    def _extract_messages(stdout: str) -> list[dict]:
        """从子进程输出里挑出 JSON-RPC 响应（跳过日志等噪声行）。"""
        messages: list[dict] = []
        for line in (stdout or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(message, dict) and ("result" in message or "error" in message):
                messages.append(message)
        return messages

    @staticmethod
    def _no_response_error(stderr: str) -> "_JsonRpcError":
        detail = (stderr or "").strip()[:400]
        return _JsonRpcError("服务端未返回有效 JSON-RPC 响应" + (f"（stderr: {detail}）" if detail else ""))

    def _call_stdio(self, method: str, params: Optional[dict]) -> dict:
        """单条 JSON-RPC 往返（`initialize` / 通知 / 直接调用用）。"""
        payload = self._envelope(method, params)
        text = json.dumps(payload, ensure_ascii=False) + "\n"
        if JSONRPC_METHODS.get(method, {}).get("notification", False):
            # 通知：发完即走，不等响应；超时也要 kill，否则每发一次就漏一个进程
            try:
                proc = self._spawn_stdio()
            except _JsonRpcError as e:
                self._log(f"[MCP] 通知 {method} 发送失败：{e}")
                return {}
            try:
                proc.communicate(text, timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.communicate()
                except Exception as cleanup_exc:  # noqa: BLE001 - 清理阶段的失败不影响超时判定
                    logger.debug(f"[MCP] 通知超时后清理 {method} 子进程失败（忽略）: {type(cleanup_exc).__name__}")
                self._log(f"[MCP] 通知 {method} 超时，已终止子进程")
            except Exception as e:  # noqa: BLE001 - 通知失败不影响主流程
                self._log(f"[MCP] 通知 {method} 发送失败：{e}")
            finally:
                if proc.poll() is None:
                    proc.kill()
            return {}
        proc = self._spawn_stdio()
        stdout, stderr = self._communicate_stdio(proc, text, self._timeout_for(method), method)
        messages = self._extract_messages(stdout)
        if messages:
            return messages[0]
        raise self._no_response_error(stderr)

    def _call_stdio_session(self, method: str, params: Optional[dict]) -> dict:
        """在**同一个子进程**里完成 MCP stdio 会话握手，再发目标请求。

        MCP 规范要求客户端先 `initialize` → `notifications/initialized`，
        之后才能 `tools/list` / `tools/call`。旧实现每次只发一条请求就关进程，
        严格实现的服务端会拒绝这种"没握手"的请求 —— 表现为"明明连得上，
        却所有工具都报错"。这里把三步打包进同一次 `communicate`：
        子进程按顺序读到三条消息，响应按 id 配对取回目标那一条。
        """
        init_id = 1
        target_id = 2
        steps = [
            self._with_id(self._envelope("initialize", build_initialize_params()), init_id),
            self._envelope("notifications/initialized", None),
            self._with_id(self._envelope(method, params), target_id),
        ]
        text = "".join(json.dumps(msg, ensure_ascii=False) + "\n" for msg in steps)
        proc = self._spawn_stdio()
        stdout, stderr = self._communicate_stdio(proc, text, self._timeout_for(method), method)
        messages = self._extract_messages(stdout)
        target = next((m for m in messages if m.get("id") == target_id), None)
        if target is not None:
            return target
        # 目标请求没响应：若握手本身失败，把握手错误原样返回（可读性好过"无响应"）
        handshake = next((m for m in messages if m.get("id") == init_id), None)
        if handshake is not None and handshake.get("error"):
            return handshake
        raise self._no_response_error(stderr)

    def _call_stdio_initialize(self) -> dict:
        """在同一个子进程里完成 `initialize` + `notifications/initialized`。"""
        init_id = 1
        steps = [
            self._with_id(self._envelope("initialize", build_initialize_params()), init_id),
            self._envelope("notifications/initialized", None),
        ]
        text = "".join(json.dumps(msg, ensure_ascii=False) + "\n" for msg in steps)
        proc = self._spawn_stdio()
        stdout, stderr = self._communicate_stdio(proc, text, self._timeout_for("initialize"), "initialize")
        messages = self._extract_messages(stdout)
        if messages:
            return messages[0]
        raise self._no_response_error(stderr)

    # ---------- http ----------

    def _call_http(self, method: str, params: Optional[dict]) -> dict:
        try:
            import httpx
        except ImportError as e:  # pragma: no cover - httpx 是运行依赖
            raise _JsonRpcError(f"缺少 httpx，无法走 HTTP 传输：{e}") from None
        # L-2：即使调用方绕过 `is_usable()` 直接调 `call()`，这里也再拦一次 ——
        # 安全判据不能只挂在"界面会不会先检查"上。
        if self.spec.url.startswith("http://") and not _is_loopback_url(self.spec.url):
            raise _JsonRpcError("远程 MCP 必须使用 https（http 会把 headers 里的凭据明文发出）")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        headers.update({str(k): str(v) for k, v in (self.spec.headers or {}).items()})
        payload = self._envelope(method, params)
        timeout = self._timeout_for(method)
        try:
            with httpx.Client(timeout=timeout) as client:
                response = client.post(self.spec.url, json=payload, headers=headers)
        except Exception as e:  # noqa: BLE001 - 统一转成内部异常
            raise _JsonRpcError(f"HTTP 请求失败：{e}") from None
        if response.status_code >= 400:
            raise _JsonRpcError(f"HTTP {response.status_code}：{response.text[:200]}")
        message = parse_sse_payload(response.text)
        if message is None:
            raise _JsonRpcError(f"响应无法解析为 JSON-RPC：{response.text[:200]}")
        return message

    # ---------- 公开 API ----------

    def _call_once(self, method: str, params: Optional[dict]) -> dict:
        """按传输方式发一次 JSON-RPC（不含会话语义）。"""
        if self.spec.transport == "stdio":
            return self._call_stdio(method, params)
        if self.spec.transport == "http":
            return self._call_http(method, params)
        raise _JsonRpcError(f"未知传输方式：{self.spec.transport}")

    def _call_with_session(self, method: str, params: Optional[dict]) -> dict:
        """stdio 下把握手（initialize + initialized）与目标请求放进同一次会话。"""
        if self.spec.transport != "stdio":
            return self._call_once(method, params)
        if method == "initialize":
            return self._call_stdio_initialize()
        if method in ("notifications/initialized",) or JSONRPC_METHODS.get(method, {}).get("notification", False):
            return self._call_stdio(method, params)
        return self._call_stdio_session(method, params)

    def call(self, method: str, params: Optional[dict] = None, *, _with_session: bool = True) -> MCPResult:
        """发起一次 JSON-RPC 往返，返回结构化结果。"""
        if method not in JSONRPC_METHODS:
            return MCPResult.failed(
                f"未登记的 MCP 方法：{method}",
                reason="unknown_method",
                known=sorted(JSONRPC_METHODS),
            )
        if self.spec.transport not in TRANSPORTS:
            return MCPResult.failed(f"未知传输方式：{self.spec.transport}", reason="bad_transport")
        try:
            if _with_session:
                message = self._call_with_session(method, params)
            else:
                message = self._call_once(method, params)
        except _JsonRpcError as e:
            text = str(e)
            if "超时" in text:
                return MCPResult.timeout(text, method=method)
            return MCPResult.failed(text, reason="rpc_error", method=method)
        ok, result, err = extract_rpc_result(message)
        if not ok:
            return MCPResult.failed(err, reason="rpc_error", method=method)
        out = MCPResult.success(f"{method} 成功", method=method, result=result)
        return out

    def initialize(self) -> MCPResult:
        """握手：协商协议版本与能力。"""
        res = self.call("initialize", build_initialize_params())
        if not res.ok:
            return res
        info = (res.detail.get("result") or {}) if isinstance(res.detail.get("result"), dict) else {}
        server_info = info.get("serverInfo") if isinstance(info, dict) else None
        res.message = f"已连接 {self.spec.name}"
        if isinstance(server_info, dict) and server_info.get("name"):
            res.detail["server_info"] = server_info
            res.message = f"已连接 {server_info.get('name')}"
        return res

    def list_tools(self) -> MCPResult:
        """列出服务端工具，结果里带 `tools`（`MCPToolInfo` 列表）。"""
        res = self.call("tools/list", build_tools_list_params())
        if not res.ok:
            return res
        raw = res.detail.get("result") or {}
        items = raw.get("tools") if isinstance(raw, dict) else None
        if not isinstance(items, list):
            items = []
        tools = [MCPToolInfo.from_wire(item, server=self.spec.name) for item in items if isinstance(item, dict)]
        res.detail["tools"] = tools
        res.message = f"发现 {len(tools)} 个工具"
        return res

    def call_tool(self, tool_name: str, arguments: Optional[dict] = None) -> MCPResult:
        """调用服务端的一个工具。"""
        if not tool_name:
            return MCPResult.failed("工具名不能为空", reason="bad_argument")
        res = self.call("tools/call", build_tools_call_params(tool_name, arguments))
        if not res.ok:
            res.tool = tool_name
            return res
        res.tool = tool_name
        raw = res.detail.get("result") or {}
        # MCP 工具结果有两种形态：直接内容列表，或 {"content": [...], "isError": bool}
        if isinstance(raw, dict):
            res.detail["is_error"] = bool(raw.get("isError", False))
            res.message = self._render_content(raw.get("content"))
        res.detail["raw"] = raw
        return res

    @staticmethod
    def _render_content(content: Any) -> str:
        """把 MCP 的 content 列表渲染成人类可读文本。"""
        if not content:
            return "（无内容）"
        if isinstance(content, str):
            return content
        chunks = []
        for block in content if isinstance(content, list) else [content]:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    chunks.append(str(block.get("text", "")))
                else:
                    chunks.append(json.dumps(block, ensure_ascii=False)[:500])
            else:
                chunks.append(str(block))
        return "\n".join(c for c in chunks if c) or "（无内容）"

    def ping(self) -> MCPResult:
        """连通性探测。"""
        return self.call("ping", None)


class MCPServer:
    """把本应用自己的 `ToolRegistry` 暴露成 MCP 服务端（进程内语义）。

    为什么要有服务端：只有"能连别人"是单向的 —— 那意味着本应用只能当消费者。
    有了服务端，`novel_agent` 注册的工具（`detect_scenes` / `get_characters` …）
    就能按标准 `tools/list` + `tools/call` 被**任何** MCP 客户端访问。

    本类**不绑定监听端口**（那会把桌面应用变成网络服务，安全面完全不同）。
    它只实现"收到一条 JSON-RPC 消息 → 回一条 JSON-RPC 消息"的纯函数语义，
    这样既可被进程内调用、也可在未来被任意传输层（stdio / http）挂载。
    """

    def __init__(self, registry, name: str = "ai-novel-writer", version: str = "1.0"):
        self.registry = registry
        self.name = name
        self.version = version

    def handle(self, message: dict) -> Optional[dict]:
        """处理一条 JSON-RPC 消息。

        规范：**通知（没有 id）不返回响应**（返回 `None`）。
        未知方法回 `-32601`（Method not found）—— 与 JSON-RPC 2.0 一致。
        """
        if not isinstance(message, dict):
            return self._error(None, -32600, "Invalid Request")
        msg_id = message.get("id")
        method = str(message.get("method", ""))
        params = message.get("params") or {}
        is_notification = "id" not in message or msg_id is None

        if method not in JSONRPC_METHODS:
            if is_notification:
                return None
            return self._error(msg_id, -32601, f"Method not found: {method}")

        if method == "initialize":
            result = {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": self.name, "version": self.version},
            }
            return None if is_notification else self._ok(msg_id, result)

        if method == "notifications/initialized":
            return None

        if method == "ping":
            return None if is_notification else self._ok(msg_id, {})

        if method == "tools/list":
            tools = self.registry.list_tools(None) if self.registry else []
            wire = [
                {
                    "name": t.get("name", ""),
                    "description": t.get("description", ""),
                    "inputSchema": t.get("input_schema") or {"type": "object", "properties": {}},
                }
                for t in tools
            ]
            return None if is_notification else self._ok(msg_id, {"tools": wire})

        if method == "tools/call":
            name = str(params.get("name", "")) if isinstance(params, dict) else ""
            arguments = params.get("arguments") if isinstance(params, dict) else {}
            if not isinstance(arguments, dict):
                arguments = {}
            if not self.registry:
                if is_notification:
                    return None
                return self._error(msg_id, -32603, "本应用无可暴露的工具注册中心")
            outcome = self.registry.call(name, **arguments)
            # 通知（无 id）不返回响应 —— 即使调用失败也不能回 error，否则客户端
            # 会把它当成某条请求的响应，造成 request id 错配。
            if is_notification:
                return None
            if not outcome.get("success"):
                # 工具不存在 → 按 MCP 语义回 isError 的内容，而不是协议错误
                text = str(outcome.get("error", "未知错误"))
                return self._ok(
                    msg_id,
                    {"content": [{"type": "text", "text": text}], "isError": True},
                )
            payload = outcome.get("result")
            text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, default=str)
            return self._ok(msg_id, {"content": [{"type": "text", "text": text}], "isError": False})

        # ⚠️ 这条兜底也必须遵守"通知不回响应"：方法**登记在** `JSONRPC_METHODS`
        # 里但本类没实现时（上游协议扩展了 `resources/list` 之类、本类还没接），
        # 若来的是通知（无 id），返回 error 会违反 JSON-RPC 2.0 ——
        # 客户端会把它当成"对某条请求的响应"，进而错配 request id。
        if is_notification:
            return None
        return self._error(msg_id, -32601, f"Method not implemented: {method}")

    @staticmethod
    def _ok(msg_id: Any, result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _error(msg_id: Any, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


class MCPManager:
    """MCP 服务器集合的管理器：读配置 / 启停 / 列工具 / 调工具。

    配置文件（`default_servers_file()`）形如：

    ```json
    {
      "servers": [
        {"name": "filesystem", "transport": "stdio",
         "command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
         "enabled": true},
        {"name": "remote", "transport": "http", "url": "https://example.com/mcp",
         "headers": {"Authorization": "Bearer xxx"}, "enabled": false}
      ]
    }
    ```
    """

    def __init__(self, servers_file: Optional[Path] = None, log: Callable[[str], None] = None):
        self.servers_file = Path(servers_file) if servers_file else default_servers_file()
        self._log = log or (lambda _m: None)
        self._specs: dict[str, MCPServerSpec] = {}
        self._registry: ExtensionRegistry[MCPServerSpec] = ExtensionRegistry(self._specs)
        self._store = JsonStateFile(self.servers_file, label="MCP")
        self._tool_cache: dict[str, list[MCPToolInfo]] = {}
        self._load()

    # ---------- 配置读写 ----------

    def _load(self) -> None:
        """读配置文件。文件不存在 / 损坏都不抛 —— MCP 不可用不该拖垮启动。"""
        self._registry.clear()
        raw = self._store.read(default=None)
        if raw is None:
            return
        entries = raw.get("servers") if isinstance(raw, dict) else raw
        if not isinstance(entries, list):
            self._log("[MCP] 配置文件格式不对（期望 servers 数组），已忽略")
            return
        for item in entries:
            spec = MCPServerSpec.from_dict(item)
            if spec is None:
                continue
            self._registry.register(spec)

    def save(self) -> MCPResult:
        """把当前配置写回磁盘（原子写：唯一临时文件 + `os.replace`）。"""
        payload = {"servers": [spec.as_dict() for spec in self._registry.all()]}
        try:
            self._store.write(payload)
        except OSError as e:
            return MCPResult.failed(f"保存失败：{e}", reason="io_error")
        return MCPResult.success(f"已保存 {len(self._registry)} 个服务器配置")

    def reload(self) -> MCPResult:
        self._load()
        self._tool_cache.clear()
        return MCPResult.success(f"已重新加载 {len(self._registry)} 个服务器配置")

    # ---------- 查询 / 启停 ----------

    def all_servers(self) -> list[MCPServerSpec]:
        return self._registry.all()

    def get(self, name: str) -> Optional[MCPServerSpec]:
        return self._registry.get(name)

    def enabled_servers(self) -> list[MCPServerSpec]:
        return self._registry.enabled()

    def enabled_capabilities(self) -> list[str]:
        """已启用服务器声明的能力名（去重保序）—— Agent 工具表按它过滤。"""
        return self._registry.enabled_capabilities()

    def add_server(self, spec: MCPServerSpec) -> MCPResult:
        """新增 / 覆盖一个服务器配置。"""
        if spec is None or not spec.name:
            return MCPResult.failed("服务器名非法", reason="bad_argument")
        existed = self._registry.register(spec)
        self._tool_cache.pop(spec.name, None)
        res = self.save()
        if not res.ok:
            return res
        return MCPResult.success(
            f"{'已更新' if existed else '已添加'}服务器 {spec.name}",
            name=spec.name,
            updated=existed,
        )

    def remove_server(self, name: str) -> MCPResult:
        if self._registry.unregister(name) is None:
            return MCPResult.failed(f"没有名为 {name} 的服务器", reason="not_found")
        self._tool_cache.pop(name, None)
        res = self.save()
        if not res.ok:
            return res
        return MCPResult.success(f"已删除服务器 {name}", name=name)

    def set_enabled(self, name: str, enabled: bool) -> MCPResult:
        spec = self._registry.get(name)
        if spec is None:
            return MCPResult.failed(f"没有名为 {name} 的服务器", reason="not_found")
        if enabled:
            usable, why = spec.is_usable()
            if not usable:
                return MCPResult.failed(f"无法启用：{why}", reason="not_usable", name=name)
        self._registry.set_enabled(name, bool(enabled))
        res = self.save()
        if not res.ok:
            return res
        if not enabled:
            self._tool_cache.pop(name, None)
        return MCPResult.success(f"{'已启用' if enabled else '已停用'} {name}", name=name, enabled=bool(enabled))

    # ---------- 连接 / 调用 ----------

    def client_for(self, name: str) -> Optional[MCPClient]:
        spec = self._registry.get(name)
        if spec is None:
            return None
        return MCPClient(spec, log=self._log)

    def test_connection(self, name: str) -> MCPResult:
        """握手测试（不起长连接，用完即关）。"""
        client = self.client_for(name)
        if client is None:
            return MCPResult.failed(f"没有名为 {name} 的服务器", reason="not_found")
        res = client.initialize()
        res.server = name
        if res.ok:
            listing = client.list_tools()
            if listing.ok:
                tools = listing.detail.get("tools") or []
                self._tool_cache[name] = tools
                res.detail["tool_count"] = len(tools)
                res.message = f"连接成功，共 {len(tools)} 个工具"
        return res

    def list_tools(self, name: str, *, use_cache: bool = True) -> MCPResult:
        """列出某个 server 的工具（默认走缓存，避免每次开面板都拉一遍）。"""
        if use_cache and name in self._tool_cache:
            tools = self._tool_cache[name]
            return MCPResult.success(f"发现 {len(tools)} 个工具（缓存）", tools=tools, cached=True)
        client = self.client_for(name)
        if client is None:
            return MCPResult.failed(f"没有名为 {name} 的服务器", reason="not_found")
        res = client.list_tools()
        res.server = name
        if res.ok:
            self._tool_cache[name] = res.detail.get("tools") or []
        return res

    def call_tool(self, server: str, tool_name: str, arguments: Optional[dict] = None) -> MCPResult:
        """调用某个 server 的工具。

        #9：目标服务器必须处于**启用**状态。旧实现只看"配置里有没有这个名字"，
        于是 Agent 拿到一个工具名（例如来自历史对话或上一轮已缓存的工具表）
        就能调到用户已停用的服务器 —— 停用对它只是"不出现在工具表里"，
        按名字仍然调得动。这里补上唯一判据，与 `enabled_servers()` 同口径。
        """
        spec = self._registry.get(server)
        if spec is None:
            return MCPResult.failed(f"没有名为 {server} 的服务器", reason="not_found")
        if not spec.enabled:
            return MCPResult.failed(
                f"MCP 服务器 {server} 已停用，不能调用其工具",
                reason="disabled",
                server=server,
            )
        client = self.client_for(server)
        if client is None:
            return MCPResult.failed(f"没有名为 {server} 的服务器", reason="not_found")
        res = client.call_tool(tool_name, arguments)
        res.server = server
        return res

    def list_all_tools(self, *, use_cache: bool = True) -> MCPResult:
        """把**所有已启用** server 的工具汇总成一张扁平列表（面板与 Agent 共用）。"""
        enabled = self.enabled_servers()
        if not enabled:
            return MCPResult.not_configured("没有已启用的 MCP 服务器")
        rows: list[MCPToolInfo] = []
        failures: list[dict] = []
        for spec in enabled:
            res = self.list_tools(spec.name, use_cache=use_cache)
            if not res.ok:
                failures.append({"server": spec.name, "error": res.message})
                continue
            rows.extend(res.detail.get("tools") or [])
        detail: dict[str, Any] = {"tools": rows, "failures": failures}
        if not rows and failures:
            return MCPResult.failed(
                f"{len(failures)} 个服务器连接失败",
                reason="all_failed",
                **detail,
            )
        msg = f"共 {len(rows)} 个 MCP 工具（来自 {len(enabled)} 个服务器）"
        if failures:
            msg += f"，{len(failures)} 个失败"
        return MCPResult.success(msg, **detail)

    def clear_cache(self) -> None:
        self._tool_cache.clear()


# ---------- 模块级单例（懒加载 + 失败即降级） ----------

_manager: Optional[MCPManager] = None


def get_mcp_manager() -> Optional[MCPManager]:
    """拿到全局管理器；构造失败返回 `None`（绝不抛）。

    懒加载 + 吞异常，和 `get_plugin_manager()` 同一策略 ——
    MCP 不可用只是少一个功能，不该让应用起不来。
    """
    global _manager
    if _manager is None:
        try:
            _manager = MCPManager()
        except Exception as e:  # noqa: BLE001 - 见 docstring
            logger.warning(f"[MCP] 管理器初始化失败：{e}")
            return None
    return _manager


def loaded_mcp_manager() -> Optional[MCPManager]:
    """**已经创建**的管理器；不会触发懒建（没有就返回 `None`）。

    与 `plugin_system.loaded_plugin_manager` 同口径：只读路径（Agent 工具表按
    能力过滤）不能因为"看一眼能力清单"就去读用户目录里的 `mcp_servers.json`。
    """
    return _manager


def reset_mcp_manager() -> None:
    """清空单例（**仅供测试**：真实运行中不该有人调它）。"""
    global _manager
    _manager = None
