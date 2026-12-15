"""用例：时间线事件的写入与角色白名单读取。

## 为什么从面板里搬出来

`panels/timeline_panel._record_extracted` 原先在宿主尚未提供 `MemoryManager` 时就地
`from app.memory_manager import MemoryManager` 新建一份，`_known_characters` 还直接读
`memory/characters.json`。两处都让面板知道了"事件源怎么构造、角色库文件在哪"——
按分层约定（`docs/ARCHITECTURE_BOUNDARY.md`），面板只做输入与展示，这属于应用层编排。

搬出来之后：
- 面板只调用 `append_extracted_events` / `known_characters`；
- 宿主注入了 `memory` 就复用（同一份事件源，不另建）；没注入由本用例兜底；
- 领域实现（`MemoryManager` / 存储格式）变化只改这里，不动面板。

## 刻意不做的事

- **不判空、不吞写入异常**：`events` 为空或写盘失败怎么提示用户，由面板决定
  （它才知道该把消息放到详情区还是日志）；这里只负责"写"并返回条数；
- **不广播事件**：写成功后由面板调 `_store().invalidate()` / `reload()` 刷新视图。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping

from loguru import logger

from app.memory_manager import MemoryManager
from app.storage import read_json_with_backup

__all__ = ["append_extracted_events", "known_characters"]


def append_extracted_events(
    events: Iterable[Mapping[str, Any]],
    *,
    memory: Any = None,
    novel_dir: Any = None,
    sink: Any = None,
) -> int:
    """把从正文抽取的事件逐条写进事件源（`MemoryManager.add_event`），返回写入条数。

    `memory` 是宿主已经持有的 `MemoryManager`：传了就用它（同一份事件源，不另建）；
    未注入时按 `novel_dir` 建一份，并把 `sink` 接为事件接收端（宿主的事件总线）。
    解析出的字段可能缺键或为 `None`，统一在这里归一成 `add_event` 期望的字符串。
    """
    manager = memory
    if manager is None:
        # `novel_dir` 缺失时 `Path(None)` 抛 TypeError，由调用方面板转成"写入失败"提示 ——
        # 这是调用约定错误（没打开小说不该走到抽取），不在这里悄悄兜成空目录。
        manager = MemoryManager(Path(novel_dir))
        manager.set_event_sink(sink)
    count = 0
    for event in events:
        manager.add_event(
            int(event["chapter"]),
            str(event["event"]),
            event_type=str(event.get("type", "story") or "story"),
            characters_involved=list(event.get("characters") or []),
            location=str(event.get("location", "") or ""),
            story_time=str(event.get("story_time", "") or ""),
            arc=str(event.get("arc", "") or ""),
            source=str(event.get("source", "auto") or "auto"),
            confidence=str(event.get("confidence", "low") or "low"),
        )
        count += 1
    return count


def known_characters(novel_dir: Any) -> list[str]:
    """已知角色名（抽取提示词的白名单），避免模型自造名字污染角色库。

    读 `memory/characters.json` 的键；未打开小说、文件缺失或损坏都返回空表 ——
    白名单只是提示词增强，读不到不该阻断抽取。
    """
    if not novel_dir:
        return []
    try:
        data, status = read_json_with_backup(Path(novel_dir) / "memory" / "characters.json", default=None)
        if status == "corrupt" or not isinstance(data, dict):
            return []
        return [str(name) for name in data]
    except Exception as exc:  # noqa: BLE001 - 白名单失败只降级为"无白名单"
        logger.debug(f"[timeline_events] 读取角色白名单失败（忽略）: {exc}")
        return []
