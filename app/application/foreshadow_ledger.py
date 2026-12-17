"""伏笔账本的读写用例：`<作品>/memory/foreshadow.json`。

## 职责边界

- **领域规则在 `app.domain.foreshadow`**：状态流转、沉睡判定、校验都是纯函数；
- **本模块只管存取与编排**：读盘容错、原子写盘、幂等登记、变更通知；
- **不依赖 `MemoryManager`**：账本是一个独立的小文件，任何拿到作品目录的地方
  都能读写它（上下文组装、一致性检查、生成流程末尾），不必先构造一个记忆管理器。

## 文件格式（`ledger_version = 1`）

```json
{"version": 1, "items": [{"id": "fs-0003-1a2b3c4d", "text": "...", "planted_chapter": 3,
                           "resolved_chapter": 0, "status": "open", "importance": "normal",
                           "tags": [], "note": ""}]}
```

读盘时也接受**裸列表**（早期手工写下的文件），损坏/缺失都退回空账本并记告警 ——
账本是增强信息，不能因为它坏掉就让上下文组装或生成流程失败。

## 为什么不做文件锁

账本写入走 `atomic_write_json`（写临时文件 + 原子替换），读者永远看到完整 JSON。
多进程同时写会**后写覆盖先写**：本项目同一作品只由单进程（一个桌面实例）打开，
跨进程并发不在设计目标内；真需要时应在调用方加文件锁，而不是在这里引入平台相关依赖。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Union

from loguru import logger

from app.domain.foreshadow import (
    DEFAULT_MAX_IDLE,
    IMPORTANCE_LEVELS,
    STATUS_ABANDONED,
    STATUS_OPEN,
    STATUS_RESOLVED,
    ForeshadowItem,
    apply_abandon,
    apply_resolve,
    dormant_chapters,
    is_dormant,
    is_open_at,
    make_item_id,
    normalize_item,
    normalize_text,
    validate_item,
)
from app.events import TOPIC_FORESHADOW_CHANGED
from app.storage import atomic_write_json

__all__ = [
    "LEDGER_REL",
    "LEDGER_VERSION",
    "ForeshadowLedger",
    "foreshadow_notifier",
    "ledger_path",
]

#: 账本相对作品目录的位置
LEDGER_REL = Path("memory") / "foreshadow.json"

#: 落盘格式版本（结构不兼容变更时递增）
LEDGER_VERSION = 1

#: 变更通知回调签名：`(event, item)`，event 取 `added / resolved / abandoned`
Notifier = Callable[[str, ForeshadowItem], None]


def ledger_path(novel_dir: Union[str, Path]) -> Path:
    """作品目录 → 账本文件路径。只做路径拼接，不碰磁盘。"""
    return Path(novel_dir) / LEDGER_REL


def foreshadow_notifier(sink: Any, novel_dir: Any = None) -> Optional[Notifier]:
    """把账本变更（`added / resolved / abandoned`）桥接成领域事件 `foreshadow.changed`（W1）。

    `sink` 只需有 `publish(topic, payload)`（`MemoryManager.set_event_sink` 注入的
    `EventSink` 即是）；缺失/形状不对返回 `None`，与「没有订阅者」同义。
    本函数不加锁、不吞异常：`ForeshadowLedger._emit` 已统一隔离订阅方故障，
    事件发布失败绝不能把已落盘的伏笔变更变成失败。
    """
    publish = getattr(sink, "publish", None)
    if not callable(publish):
        return None
    target = str(novel_dir or "")

    def _notify(event: str, item: ForeshadowItem) -> None:
        publish(
            TOPIC_FORESHADOW_CHANGED,
            {"event": event, "item": item.as_dict(), "novel_dir": target},
        )

    return _notify


class ForeshadowLedger:
    """伏笔账本。构造即读盘（容错）；每次变更后原子写回。"""

    def __init__(self, novel_dir: Union[str, Path], *, notify: Optional[Notifier] = None) -> None:
        self.novel_dir = Path(novel_dir)
        self.path = ledger_path(self.novel_dir)
        self._notify = notify
        self._items: Dict[str, ForeshadowItem] = {}
        self._load()

    # ------------------------------------------------------------------ 打开

    @classmethod
    def open(cls, novel_dir: Any, *, notify: Optional[Notifier] = None) -> Optional["ForeshadowLedger"]:
        """容错入口：`novel_dir` 不是真实路径（`None` / Mock / 别的对象）时返回 `None`。

        集成点（上下文组装、情节分析、一致性检查）用这个入口，就不必各自
        判断"调用方给的是不是 Mock" —— 传进 `Path(Mock)` 会直接抛 `TypeError`，
        而那只该导致"没有账本可用"，不该中断主流程。
        """
        if not isinstance(novel_dir, (str, Path)):
            return None
        try:
            return cls(novel_dir, notify=notify)
        except OSError as exc:  # pragma: no cover - 目录不可读属环境故障
            logger.warning(f"[伏笔账本] 打开失败（按无账本处理）：{exc}")
            return None

    # ------------------------------------------------------------------ 读盘

    def _load(self) -> None:
        self._items = {}
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning(f"[伏笔账本] 读取失败，按空账本处理：{exc}")
            return
        rows: Iterable[Any]
        if isinstance(data, dict):
            rows = data.get("items") or []
        elif isinstance(data, list):
            rows = data
        else:
            rows = []
        for raw in rows:
            item = normalize_item(raw)
            if item is None or item.id in self._items:
                continue
            self._items[item.id] = item

    # ------------------------------------------------------------------ 写盘

    def _save(self) -> bool:
        """原子写回账本。失败记告警并返回 `False` —— 内存里的变更仍然生效。"""
        payload = {
            "version": LEDGER_VERSION,
            "items": [item.as_dict() for item in self.all()],
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(self.path, payload, indent=2)
        except OSError as exc:
            logger.warning(f"[伏笔账本] 写盘失败（本次变更仅存在于内存）：{exc}")
            return False
        return True

    def _emit(self, event: str, item: ForeshadowItem) -> None:
        """通知订阅方。回调异常就地吞掉 —— 通知失败不能把已落盘的变更变成失败。"""
        if self._notify is None:
            return
        try:
            self._notify(event, item)
        except Exception as exc:  # noqa: BLE001 - 订阅方故障不得影响账本写入
            logger.debug(f"[伏笔账本] 变更通知失败（忽略）：{exc}")

    # ------------------------------------------------------------------ 查询

    def all(self) -> List[ForeshadowItem]:
        """全部条目（按埋设章、再按 id 排序，保证渲染顺序稳定）。"""
        return sorted(self._items.values(), key=lambda i: (i.planted_chapter, i.id))

    def get(self, item_id: str) -> Optional[ForeshadowItem]:
        return self._items.get(str(item_id or ""))

    def __len__(self) -> int:
        return len(self._items)

    def open_at(self, chapter: int) -> List[ForeshadowItem]:
        """截至第 `chapter` 章仍悬而未决的伏笔（按重要度优先、再按埋设章）。"""
        items = [item for item in self._items.values() if is_open_at(item, chapter)]
        return self._sorted_open(items)

    def open_items(self) -> List[ForeshadowItem]:
        """全部未回收条目（不按章号过滤，供"不知道当前章号"的调用点使用）。"""
        return self._sorted_open([item for item in self._items.values() if item.status == STATUS_OPEN])

    @staticmethod
    def _sorted_open(items: Iterable[ForeshadowItem]) -> List[ForeshadowItem]:
        rank = {"major": 0, "normal": 1, "minor": 2}
        return sorted(items, key=lambda i: (rank.get(i.importance, 1), i.planted_chapter, i.id))

    def dormant(self, at_chapter: int, max_idle: int = DEFAULT_MAX_IDLE) -> List[ForeshadowItem]:
        """沉睡超阈值的伏笔（章差严格大于 `max_idle`），最久的排前面。"""
        items = [item for item in self._items.values() if is_dormant(item, at_chapter, max_idle)]
        return sorted(items, key=lambda i: (-dormant_chapters(i, at_chapter), i.id))

    # ------------------------------------------------------------------ 变更

    def add(
        self,
        text: Any,
        chapter: int,
        *,
        importance: str = "normal",
        tags: Iterable[str] = (),
        note: str = "",
    ) -> ForeshadowItem:
        """登记一条伏笔（**幂等**：同一章同一文本已在账上时返回既有条目）。

        非法输入抛 `ValueError`（空文本 / 章号非正 / 未知重要度）：
        这是调用方的编程错误，静默丢弃会让"埋了却查不到"更难排查。
        """
        cleaned = normalize_text(text)
        if not cleaned:
            raise ValueError("伏笔文本不能为空")
        try:
            planted = int(chapter)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"埋设章节必须是正整数，收到 {chapter!r}") from exc
        if planted < 1:
            raise ValueError(f"埋设章节必须是正整数，收到 {chapter!r}")
        if importance not in IMPORTANCE_LEVELS:
            raise ValueError(f"未知重要度：{importance!r}（可选 {', '.join(IMPORTANCE_LEVELS)}）")

        for existing in self._items.values():
            if existing.planted_chapter == planted and existing.text == cleaned and existing.status != STATUS_ABANDONED:
                return existing

        # 幂等 id 由「文本 + 章号」派生；同章同文本若只剩一条 abandoned 旧记录，
        # 说明作者放弃后又重新埋下，保留旧记录并用后缀区分，不能覆盖历史。
        base_id = make_item_id(cleaned, planted)
        item_id = base_id
        suffix = 1
        while item_id in self._items:
            suffix += 1
            item_id = f"{base_id}-{suffix}"

        item = ForeshadowItem(
            id=item_id,
            text=cleaned,
            planted_chapter=planted,
            importance=importance,
            tags=tuple(str(t).strip() for t in tags if str(t).strip()),
            note=str(note or ""),
        )
        errors = validate_item(item)
        if errors:
            raise ValueError("；".join(errors))
        self._items[item.id] = item
        self._save()
        self._emit("added", item)
        return item

    def add_many(
        self,
        chapter: int,
        entries: Iterable[Any],
        *,
        importance: str = "normal",
    ) -> List[ForeshadowItem]:
        """批量登记（供情节分析阶段自动入账）。

        条目可以是字符串，也可以是 `{"text": ..., "importance": ..., "tags": ...}`。
        空条目/形状不对的条目**跳过**（模型输出不可信，不能因为一条坏数据让整批失败）；
        批次内重复文本只登记一次。
        """
        results: List[ForeshadowItem] = []
        seen_ids: set[str] = set()
        for entry in entries or []:
            if isinstance(entry, str):
                text: Any = entry
                level = importance
                tags: Iterable[str] = ()
            elif isinstance(entry, Mapping):
                text = entry.get("text", "")
                level = str(entry.get("importance", importance) or importance)
                tags = entry.get("tags") or ()
            else:
                # 模型偶尔会把数字/None 混进列表——那不是伏笔，直接跳过
                continue
            cleaned = normalize_text(text)
            if not cleaned:
                continue
            if level not in IMPORTANCE_LEVELS:
                level = "normal"
            try:
                item = self.add(cleaned, chapter, importance=level, tags=tags)
            except ValueError:
                continue
            if item.id in seen_ids:
                continue
            seen_ids.add(item.id)
            results.append(item)
        return results

    def resolve(self, item_id: str, chapter: int) -> Optional[ForeshadowItem]:
        """回收一条伏笔。条目不存在返回 `None`；回收章早于埋设章抛 `ValueError`。"""
        item = self._items.get(str(item_id or ""))
        if item is None:
            return None
        updated = apply_resolve(item, chapter)
        if updated is item:
            return item
        self._items[item.id] = updated
        self._save()
        self._emit("resolved", updated)
        return updated

    def abandon(self, item_id: str, reason: str = "") -> Optional[ForeshadowItem]:
        """放弃一条伏笔。条目不存在返回 `None`；已回收的抛 `ValueError`。"""
        item = self._items.get(str(item_id or ""))
        if item is None:
            return None
        updated = apply_abandon(item, reason)
        self._items[item.id] = updated
        self._save()
        self._emit("abandoned", updated)
        return updated

    # ------------------------------------------------------------------ 渲染

    def context_block(self, chapter: Optional[int], *, limit: int = 6, max_chars: int = 800) -> str:
        """渲染成给 Writer 看的上下文段落；无未回收伏笔时返回空串。

        只列 `open_at(chapter)` 的条目（`chapter=None` 时列全部未回收条目）：
        已回收/已放弃的不再提示，否则模型会反复"回收"同一件事。
        """
        items = self.open_at(chapter) if chapter is not None else self.open_items()
        if not items:
            return ""
        lines = ["【未回收伏笔】"]
        used = len(lines[0]) + 1
        for item in items[: max(1, int(limit))]:
            mark = "★" if item.importance == "major" else ""
            line = f"{mark}- 第{item.planted_chapter}章埋设：{item.text}"
            if used + len(line) + 1 > max_chars:
                break
            lines.append(line)
            used += len(line) + 1
        if len(lines) == 1:
            return ""
        return "\n".join(lines)

    def status_counts(self) -> Dict[str, int]:
        """按状态计数（面板/诊断用）。"""
        counts = {STATUS_OPEN: 0, STATUS_RESOLVED: 0, STATUS_ABANDONED: 0}
        for item in self._items.values():
            counts[item.status] = counts.get(item.status, 0) + 1
        return counts
