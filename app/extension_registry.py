"""扩展公共层：插件与 MCP 服务器共用的「注册 / 启停 / 落盘 / 名字校验」。

## 为什么需要它

`plugin_system.py` 与 `mcp_system.py` 各自实现了一套「名 → 扩展条目 + 启用状态 +
JSON 配置落盘」的注册表。两份实现已经漂移出**真实缺陷**，不是风格问题：

| 关注点 | 插件（旧） | MCP（旧） | 现在 |
|---|---|---|---|
| 写盘 | `open(..., "w")` 裸写，写一半掉电 = `plugins.json` 截断 | 手写 `.tmp` + `os.replace` | `JsonStateFile.write` → `atomic_write_json` |
| 读盘 | 损坏 → 空集 + 告警 | 损坏 → 空 + 回调日志 | `JsonStateFile.read`（同一判据，含 `.bak` 回退） |
| 名字结构 | 禁 `/ \\`、`..`、前导点 | 只禁前导 `.` / `_`，`a..b` 放行 | `sanitize_extension_name` 同一套结构判据 |
| 条目集合 | 各写一遍 `list(dict.values())` / `[... for x if x.enabled]` | 同 | `ExtensionRegistry` |

## 只收两边共有的那部分

两套扩展**不同**的东西留在各自模块里：插件要解压 ZIP、回滚安装目录；
MCP 要起进程、走 JSON-RPC、缓存工具列表。一个"统一接口"若把装 / 连 / 调也揉进来，
等于把两套逻辑硬塞进一个类 —— 本模块只管四件两边都有的小事：

1. **有哪些扩展**（`ExtensionRegistry`：按 `item.name` 建索引，保持插入顺序）；
2. **哪些开着**（就是条目自身的 `enabled` 字段 —— 不另存一份集合，避免两个真相源）；
3. **怎么安全地记到磁盘上**（`JsonStateFile`：容错读 + 原子写）；
4. **名字怎么算合法**（`sanitize_extension_name`：结构判据统一，字符集仍各管各的）。

「存什么」两边本就不同（插件只存 `{"enabled": [...]}`，MCP 存全量 server 配置），
由各自的 `read/write` 组装 payload —— 本模块不替它们决定 schema。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Generic, Iterator, Optional, Protocol, TypeVar, runtime_checkable

from loguru import logger

from app.storage import atomic_write_json, read_json_with_backup

__all__ = [
    "MAX_EXTENSION_NAME_LENGTH",
    "ExtensionItem",
    "ExtensionRegistry",
    "JsonStateFile",
    "sanitize_extension_name",
]

#: 扩展名（插件名 / MCP 服务器名）长度上限 —— 两边原本各写了一个 64。
MAX_EXTENSION_NAME_LENGTH = 64

#: 结构上**绝不**允许出现在扩展名里的字符：路径分隔符与 NUL（写盘路径由它拼出来）。
_FORBIDDEN_NAME_CHARS = ("/", "\\", "\x00")


@runtime_checkable
class ExtensionItem(Protocol):
    """扩展条目的最小契约。

    `Plugin` 与 `MCPServerSpec` 都天然满足：都叫 `name`、都有 `enabled`。
    """

    name: str
    enabled: bool


T = TypeVar("T", bound=ExtensionItem)


class ExtensionRegistry(Generic[T]):
    """「名 → 扩展条目」的有序注册表。

    - 索引键是 `item.name`，遍历顺序 = 登记顺序（面板行序稳定，不随 hash 抖动）；
    - 「启用」直接读 `item.enabled`，注册表不另存一份 —— `PluginManager` 的
      `_enabled_names` 是**持久化**用的名字集合（含暂时不在盘上的插件），不是同一件事；
    - 变更不落盘：持久化时机由调用方决定（如 MCP 的 `add_server` 要"存不上就回滚"）。
    """

    def __init__(self, items: Optional[dict[str, T]] = None) -> None:
        # 传入外部字典时与它共享**同一个对象**：`PluginManager.plugins` 是公开属性，
        # 面板与测试都直接读写它，不能退化成一份"影子副本"。
        self._items: dict[str, T] = items if items is not None else {}

    # ---- 查询

    def __contains__(self, name: object) -> bool:
        return name in self._items

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[T]:
        return iter(self._items.values())

    def get(self, name: str) -> Optional[T]:
        return self._items.get(name)

    def names(self) -> list[str]:
        return list(self._items)

    def all(self) -> list[T]:
        return list(self._items.values())

    def enabled(self) -> list[T]:
        """已启用的条目（按登记顺序）。"""
        return [item for item in self._items.values() if item.enabled]

    def enabled_names(self) -> set[str]:
        return {name for name, item in self._items.items() if item.enabled}

    # ---- 变更

    def register(self, item: T) -> bool:
        """登记条目，返回**是否覆盖了同名旧条目**（调用方据此说"已更新"/"已添加"）。"""
        replaced = item.name in self._items
        self._items[item.name] = item
        return replaced

    def unregister(self, name: str) -> Optional[T]:
        """移除并返回被移除的条目（不存在返回 `None`）。"""
        return self._items.pop(name, None)

    def set_enabled(self, name: str, enabled: bool) -> Optional[T]:
        """改条目的启用标记；条目不存在返回 `None`（调用方据此报"不存在"）。"""
        item = self._items.get(name)
        if item is None:
            return None
        item.enabled = bool(enabled)
        return item

    def clear(self) -> None:
        self._items.clear()


class JsonStateFile:
    """一个扩展配置文件：**容错读** + **原子写**。

    两份配置（插件状态、MCP 服务器表）都是用户可见、可手改的 JSON：
    - 读的时候坏文件必须当"空配置"而不是抛 —— 构造抛了 ⇒ `get_*_manager()`
      返回 `None` ⇒ 整个扩展功能从界面上消失，用户只看到"不可用"；
    - 写的时候必须原子替换 —— 半截 JSON 会让**所有**已配置的扩展一次性失效。
    """

    def __init__(self, path: Any, *, label: str = "扩展"):
        self.path = Path(path)
        self.label = label

    def read(self, default: Any = None) -> Any:
        """读 JSON；缺失/损坏返回 `default`（损坏走告警，可回退 `.bak`）。"""
        data, status = read_json_with_backup(self.path, default=None)
        if status == "corrupt":
            logger.warning(f"[{self.label}] 状态文件损坏，按未配置处理：{self.path}")
            return default
        if data is None:  # `missing`，或文件内容就是 `null`
            return default
        return data

    def write(self, payload: Any) -> None:
        """原子写回；失败抛 `OSError`，由调用方转成各自的结果对象。"""
        atomic_write_json(self.path, payload, indent=2)


def sanitize_extension_name(
    name: Any,
    *,
    char_ok: Callable[[str], bool],
    forbid_leading: str = "",
) -> Optional[str]:
    """扩展名（插件名 / MCP 服务器名）共用的**结构**校验 + 各自的**字符集**判据。

    共用判据（此前两处各写一半，已经分叉）：
    - 去首尾空白后非空，长度 ≤ `MAX_EXTENSION_NAME_LENGTH`；
    - 不含路径分隔符 `/` `\\` 与 NUL —— 名字会被拿去拼目录/文件名；
    - 不含 `..`、不以 `.` 开头（相对路径与隐藏目录）。

    字符集由 `char_ok` 给出，**不**统一：插件允许中文标点（`·（）《》` 这类
    正常命名），MCP 只允许 ASCII 与汉字并额外禁前导 `_` —— 放宽任何一边都是
    真实的风险，收紧任何一边都会拒掉用户已有的合法配置。
    """
    if not name:
        return None
    cleaned = str(name).strip()
    if not cleaned or len(cleaned) > MAX_EXTENSION_NAME_LENGTH:
        return None
    if any(ch in cleaned for ch in _FORBIDDEN_NAME_CHARS):
        return None
    if cleaned.startswith(".") or ".." in cleaned:
        return None
    if forbid_leading and cleaned.startswith(tuple(forbid_leading)):
        return None
    if not char_ok(cleaned):
        return None
    return cleaned
