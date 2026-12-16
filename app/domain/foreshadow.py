"""伏笔账本的领域规则：数据结构、状态判定与校验（纯函数，只依赖标准库）。

## 为什么伏笔需要一本"账"

此前"未回收的伏笔"是从全局摘要里按关键词（"伏笔/悬念/秘密"）抓句子拼出来的，
有三个治不好的问题：

1. **不可核对**：同一句话每章都会被重新抓出来，模型不知道哪条已经回收；
2. **不可关闭**：第 8 章埋的线在第 30 章揭晓后，关键词仍然命中原句；
3. **不可度量**：想知道"哪些线索已经沉睡了 20 章没提"只能靠人翻。

账本把伏笔变成一条有 id、有埋设章、有状态、有回收章的记录：

    open ──resolve(chapter)──▶ resolved
      └───abandon(reason)───▶ abandoned

## 设计口径（可与参考实现对照）

- **id 由内容派生**（`fs-<埋设章:04d>-<文本 sha1 前 8 位>`）：同一章重复登记同一条伏笔
  是幂等操作，不依赖内存里的自增序号 —— 进程重启、两处同时调用都不会造出重复条目。
- **状态流转集中在这里**（`apply_resolve` / `apply_abandon`），账本只负责存取；
  这样"回收章不能早于埋设章"这类规则可以被穷举测试，不必先造一份磁盘状态。
- **沉睡按"距埋设章的章差"算**（`dormant_chapters`），不按"被提到的次数"算 ——
  后者需要句级追踪，在正文里不可靠。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from typing import Any, Iterable, List, Mapping, Optional, Tuple

__all__ = [
    "DEFAULT_MAX_IDLE",
    "IMPORTANCE_LEVELS",
    "STATUS_ABANDONED",
    "STATUS_OPEN",
    "STATUS_RESOLVED",
    "VALID_STATUSES",
    "ForeshadowItem",
    "apply_abandon",
    "apply_resolve",
    "dormant_chapters",
    "is_dormant",
    "is_open_at",
    "make_item_id",
    "normalize_item",
    "normalize_text",
    "validate_item",
]

#: 伏笔状态
STATUS_OPEN = "open"
STATUS_RESOLVED = "resolved"
STATUS_ABANDONED = "abandoned"
VALID_STATUSES: Tuple[str, ...] = (STATUS_OPEN, STATUS_RESOLVED, STATUS_ABANDONED)

#: 重要度：只影响上下文里的展示顺序与标记，不做权重计算
IMPORTANCE_LEVELS: Tuple[str, ...] = ("major", "normal", "minor")

#: 默认"沉睡多少章算异常"的阈值：埋设后**超过** 3 章未回收（章差 > 3）才提示
DEFAULT_MAX_IDLE = 3


def normalize_text(text: Any) -> str:
    """伏笔文本归一化：压缩所有空白，去掉首尾空白。"""
    return " ".join(str(text or "").split())


def make_item_id(text: Any, planted_chapter: int) -> str:
    """由"埋设章 + 文本"派生稳定 id。

    同一章同一句话永远得到同一个 id —— 账本据此做幂等登记
    （重复调用 `add` 不会产生第二条），也不怕进程重启后序号归零。
    """
    cleaned = normalize_text(text)
    digest = hashlib.sha1(cleaned.encode("utf-8")).hexdigest()[:8]
    return f"fs-{int(planted_chapter):04d}-{digest}"


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_tags(value: Any) -> Tuple[str, ...]:
    if isinstance(value, str):
        items: Iterable[Any] = [value]
    elif isinstance(value, (list, tuple, set)):
        items = value
    else:
        return ()
    seen: List[str] = []
    for item in items:
        cleaned = normalize_text(item)
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return tuple(seen)


@dataclass(frozen=True)
class ForeshadowItem:
    """一条伏笔记录。

    `resolved_chapter` 为 0 表示尚未回收；`status` 取 `open / resolved / abandoned`。
    """

    id: str
    text: str
    planted_chapter: int
    resolved_chapter: int = 0
    status: str = STATUS_OPEN
    importance: str = "normal"
    tags: Tuple[str, ...] = ()
    note: str = ""

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "text": self.text,
            "planted_chapter": self.planted_chapter,
            "resolved_chapter": self.resolved_chapter,
            "status": self.status,
            "importance": self.importance,
            "tags": list(self.tags),
            "note": self.note,
        }


def normalize_item(raw: Any) -> Optional[ForeshadowItem]:
    """把磁盘/模型给出的任意字典收敛成合法 `ForeshadowItem`。

    缺文本、缺合法埋设章 ⇒ 返回 `None`（调用方跳过该条）；
    其它字段坏掉时退回默认（状态非法归 `open`，重要度非法归 `normal`），
    不因为一个字段格式错误把整条伏笔丢掉。
    状态是 `resolved` 但回收章缺失/早于埋设章时**退回 `open`** ——
    宁可不认"已回收"，也不能让一条未真正回收的线索从账本里消失。
    """
    if isinstance(raw, ForeshadowItem):
        return raw
    if not isinstance(raw, Mapping):
        return None
    text = normalize_text(raw.get("text"))
    planted = _as_int(raw.get("planted_chapter"), 0)
    if not text or planted < 1:
        return None
    status = str(raw.get("status", STATUS_OPEN) or STATUS_OPEN).strip()
    if status not in VALID_STATUSES:
        status = STATUS_OPEN
    resolved = _as_int(raw.get("resolved_chapter"), 0)
    if status == STATUS_RESOLVED and resolved < planted:
        status = STATUS_OPEN
        resolved = 0
    if status != STATUS_RESOLVED:
        resolved = resolved if resolved >= planted else 0
    importance = str(raw.get("importance", "normal") or "normal").strip()
    if importance not in IMPORTANCE_LEVELS:
        importance = "normal"
    item_id = normalize_text(raw.get("id")) or make_item_id(text, planted)
    return ForeshadowItem(
        id=item_id,
        text=text,
        planted_chapter=planted,
        resolved_chapter=resolved,
        status=status,
        importance=importance,
        tags=_as_tags(raw.get("tags")),
        note=str(raw.get("note", "") or ""),
    )


def validate_item(item: ForeshadowItem) -> List[str]:
    """校验一条伏笔记录，返回错误列表（空列表 = 合法）。"""
    errors: List[str] = []
    if not normalize_text(item.text):
        errors.append("伏笔文本不能为空")
    if not isinstance(item.planted_chapter, int) or isinstance(item.planted_chapter, bool) or item.planted_chapter < 1:
        errors.append("埋设章节必须是正整数")
    if item.status not in VALID_STATUSES:
        errors.append(f"未知状态：{item.status}")
    if item.importance not in IMPORTANCE_LEVELS:
        errors.append(f"未知重要度：{item.importance}")
    if item.resolved_chapter and item.resolved_chapter < item.planted_chapter:
        errors.append("回收章节不能早于埋设章节")
    if item.status == STATUS_RESOLVED and not item.resolved_chapter:
        errors.append("已回收伏笔必须填写回收章节")
    return errors


def is_open_at(item: ForeshadowItem, chapter: int) -> bool:
    """该伏笔在第 `chapter` 章写作时是否"悬而未决"。

    埋设章本身不算（刚埋下还没到回收的时候）；只在 `chapter >= 埋设章` 时为真。
    """
    if item.status != STATUS_OPEN:
        return False
    try:
        current = int(chapter)
    except (TypeError, ValueError):
        return False
    return item.planted_chapter <= current


def dormant_chapters(item: ForeshadowItem, at_chapter: int) -> int:
    """截至第 `at_chapter` 章，这条伏笔已沉睡了几个章差；未埋下/已关闭返回 0。"""
    if not is_open_at(item, at_chapter):
        return 0
    return max(0, int(at_chapter) - item.planted_chapter)


def is_dormant(item: ForeshadowItem, at_chapter: int, max_idle: int = DEFAULT_MAX_IDLE) -> bool:
    """是否沉睡超阈值：章差**严格大于** `max_idle`（默认超过 3 章未回收）。"""
    if max_idle < 0:
        return False
    return dormant_chapters(item, at_chapter) > max_idle


def apply_resolve(item: ForeshadowItem, chapter: int) -> ForeshadowItem:
    """把伏笔标记为已回收，返回**新对象**（不改原对象）。

    回收章节不能早于埋设章，否则抛 `ValueError` —— 静默接受会造出一份
    "第 2 章回收了第 8 章的伏笔"的账本，比报错更糟。同章回收是合法的。
    已回收的条目再次回收是幂等操作（章节相同直接返回原对象）。
    """
    planted = item.planted_chapter
    resolved = _as_int(chapter, 0)
    if resolved < planted:
        raise ValueError(f"回收章节（{resolved}）不能早于埋设章节（{planted}）")
    if item.status == STATUS_RESOLVED and item.resolved_chapter == resolved:
        return item
    return replace(item, status=STATUS_RESOLVED, resolved_chapter=resolved)


def apply_abandon(item: ForeshadowItem, reason: str = "") -> ForeshadowItem:
    """放弃（不再回收）一条伏笔。已回收的不能放弃 —— 先撤销回收再放弃是另一件事。"""
    if item.status == STATUS_RESOLVED:
        raise ValueError("已回收的伏笔不能标记为放弃")
    return replace(item, status=STATUS_ABANDONED, note=str(reason or ""))
