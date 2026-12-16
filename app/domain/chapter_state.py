"""章节状态投影的领域模型（纯函数，只依赖标准库）。

## 为什么需要"投影"

时间线事件是**按章追加的描述性日志**（"林风在青云山突破"），它回答的是
"发生过什么"；写作时更需要回答"**现在是什么状态**"——林风是否已死、他在哪、
他的境界是什么。让模型每次翻几十条事件自己推，既容易漏，也浪费上下文。

做法是把"状态变更"作为事件的可选结构化字段 `changes`：

```json
{"chapter": 12, "event": "林风突破筑基", "changes": [
  {"subject_type": "character", "subject_id": "林风", "field": "realm",
   "from": "炼气", "to": "筑基", "reason": "破境"}
]}
```

- **老事件没有 `changes` 就直接跳过**：描述性日志本身不是状态变更，硬抽只会抽错；
- **折叠规则**：按变更的 `chapter` 升序（同章按出现顺序）依次应用，同一
  `(主语, 字段)` 后写胜出；
- **`to` 为 `None` 表示删除该字段**（例如某件物品被毁 ⇒ 状态里不再有它）。

本模块不做 IO：读事件、写缓存都在 `app.application.chapter_state`。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

__all__ = [
    "CHANGE_KEYS",
    "DEFAULT_SUBJECT_TYPE",
    "changes_of",
    "fold_state",
    "normalize_change",
    "split_state_key",
    "state_at",
    "state_key",
]

#: 一条状态变更规范化后的键
CHANGE_KEYS: Tuple[str, ...] = ("chapter", "subject_type", "subject_id", "field", "from", "to", "reason")

#: 变更里缺 `subject_type` 时的默认值（人名是主要主语）
DEFAULT_SUBJECT_TYPE = "character"


def _as_chapter(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def _clean_text(value: Any) -> str:
    return " ".join(str(value if value is not None else "").split())


def normalize_change(raw: Any, chapter: Any = 0) -> Optional[Dict[str, Any]]:
    """把一条原始变更规范化；缺主语/字段或完全无法定位的返回 `None`。

    `chapter` 是所属事件的章号：变更自己没写章号时沿用它。
    """
    if not isinstance(raw, Mapping):
        return None
    subject_id = _clean_text(raw.get("subject_id"))
    field_name = _clean_text(raw.get("field"))
    if not subject_id or not field_name:
        return None
    change_chapter = _as_chapter(raw.get("chapter")) or _as_chapter(chapter)
    subject_type = _clean_text(raw.get("subject_type")) or DEFAULT_SUBJECT_TYPE
    return {
        "chapter": change_chapter,
        "subject_type": subject_type,
        "subject_id": subject_id,
        "field": field_name,
        "from": raw.get("from"),
        "to": raw.get("to"),
        "reason": _clean_text(raw.get("reason")),
    }


def changes_of(event: Any) -> List[Dict[str, Any]]:
    """取出一条事件携带的结构化变更（`changes` / `state_changes`），并逐条规范化。

    事件本身不是字典、或没有变更字段时返回空列表。
    """
    if not isinstance(event, Mapping):
        return []
    raw = event.get("changes")
    if raw is None:
        raw = event.get("state_changes")
    if not isinstance(raw, (list, tuple)):
        return []
    parent_chapter = event.get("chapter")
    found: List[Dict[str, Any]] = []
    for entry in raw:
        change = normalize_change(entry, parent_chapter)
        if change is not None:
            found.append(change)
    return found


def state_key(subject_type: Any, subject_id: Any) -> str:
    """状态表的键：`{类型}:{主语}`。"""
    return f"{_clean_text(subject_type) or DEFAULT_SUBJECT_TYPE}:{_clean_text(subject_id)}"


def split_state_key(key: Any) -> Tuple[str, str]:
    """`state_key` 的逆运算；没有冒号时整段当主语，类型取默认值。"""
    text = str(key or "")
    head, sep, tail = text.partition(":")
    if not sep:
        return DEFAULT_SUBJECT_TYPE, text
    return head or DEFAULT_SUBJECT_TYPE, tail


def _iter_changes(items: Iterable[Any]) -> List[Tuple[int, int, Dict[str, Any]]]:
    """把「事件列表」或「扁平变更列表」统一摊平成 `(章号, 原序, 变更)`。"""
    flattened: List[Tuple[int, int, Dict[str, Any]]] = []
    index = 0
    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        if "changes" in item or "state_changes" in item:
            batch = changes_of(item)
        elif "subject_id" in item and "field" in item:
            single = normalize_change(item, item.get("chapter"))
            batch = [single] if single is not None else []
        else:
            batch = []
        for change in batch:
            flattened.append((int(change.get("chapter") or 0), index, change))
            index += 1
    return flattened


def fold_state(events: Iterable[Any], up_to_chapter: Optional[int] = None) -> Dict[str, Dict[str, Any]]:
    """折叠出状态表 `{"类型:主语": {字段: 值}}`。

    `up_to_chapter` 给定时只应用章号不超过它的变更（`None` = 应用全部）；
    章号 ≤ 0 的变更无法定位时间，直接忽略。空状态的主语不会出现在结果里。
    """
    limit = _as_chapter(up_to_chapter) if up_to_chapter is not None else None
    if up_to_chapter is not None and limit == 0:
        # 显式给了非正章号 ⇒ 视为"还没到任何一章"，不应泄露全部状态
        return {}
    state: Dict[str, Dict[str, Any]] = {}
    for chapter, _order, change in sorted(_iter_changes(events), key=lambda row: (row[0], row[1])):
        if chapter < 1:
            continue
        if limit is not None and chapter > limit:
            continue
        bucket = state.setdefault(state_key(change["subject_type"], change["subject_id"]), {})
        field_name = change["field"]
        if change.get("to") is None:
            # `to` 为空 = 显式删除（对象被毁/状态清零），不是"设成 None"
            bucket.pop(field_name, None)
        else:
            bucket[field_name] = change["to"]
    return {key: fields for key, fields in state.items() if fields}


def state_at(events: Iterable[Any], chapter: Any) -> Dict[str, Dict[str, Any]]:
    """截至第 `chapter` 章结束时的状态表；章号无效返回空表。"""
    target = _as_chapter(chapter)
    if target < 1:
        return {}
    return fold_state(events, up_to_chapter=target)
