"""章节状态投影的存取层：读时间线里的结构化变更 → 折叠 → 渲染 / 派生缓存。

## 职责边界

- 折叠规则在 `app.domain.chapter_state`（纯函数）；
- 本模块只做三件事：**读** `memory/timeline/*.json` 里的 `changes`、
  **写**派生缓存 `memory/cache/chapter_state.json`、**渲染**成提示词段落。

## 缓存为什么是"派生文件"

`memory/cache/` 下的文件都能由时间线事件重新算出，删掉不影响正确性。
分支目录不继承父代缓存（`create_branch` 不复制 `memory/cache/`），
需要时按分支自己的事件重算 —— 缓存过期比没有缓存更糟。

## 读盘约定

直接扫 `memory/timeline/*.json` 的原始 JSON（与 `app.consistency.load_timeline`
一致），而不是经过 `TimelineStore`：后者把事件规整成 `TimelineEvent`，
未声明的 `changes` 字段会在转换时丢失，而它正是投影的输入。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Union

from loguru import logger

from app.domain.chapter_state import changes_of, fold_state, split_state_key
from app.storage import atomic_write_json

__all__ = [
    "CACHE_REL",
    "StateProjection",
    "cache_path",
    "load_state_changes",
    "project_state",
    "state_block",
    "write_cache",
]

#: 派生缓存的相对路径（作品目录下）
CACHE_REL = Path("memory") / "cache" / "chapter_state.json"
CACHE_VERSION = 1

#: 单条状态块默认最多列几个主语 / 多少字
DEFAULT_BLOCK_LIMIT = 8
DEFAULT_BLOCK_CHARS = 600


def cache_path(novel_dir: Union[str, Path]) -> Path:
    return Path(novel_dir) / CACHE_REL


def load_state_changes(novel_dir: Any) -> List[Dict[str, Any]]:
    """读全部结构化状态变更（按章号升序；损坏文件跳过并记告警）。"""
    if not isinstance(novel_dir, (str, Path)) or str(novel_dir) == "":
        return []
    base = Path(novel_dir) / "memory" / "timeline"
    if not base.is_dir():
        return []
    collected: List[Dict[str, Any]] = []
    for path in sorted(base.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning(f"[章节状态] 跳过损坏时间线 {path.name}：{exc}")
            continue
        if not isinstance(data, (list, tuple)):
            continue
        for event in data:
            if isinstance(event, Mapping):
                collected.extend(changes_of(event))
    return collected


def project_state(novel_dir: Any, chapter: Optional[int] = None) -> Dict[str, Any]:
    """截至第 `chapter` 章的状态投影（`chapter=None` 表示全部已记录变更）。"""
    try:
        changes = load_state_changes(novel_dir)
    except Exception as exc:  # noqa: BLE001 - 投影是增强信息，读失败按"无变更"处理
        logger.warning(f"[章节状态] 读取变更失败（忽略）：{exc}")
        changes = []
    target = chapter if chapter is not None else None
    state = fold_state(changes, up_to_chapter=target)
    return {"chapter": target, "state": state, "change_count": len(changes)}


def write_cache(novel_dir: Any, chapter: Optional[int] = None) -> Optional[Path]:
    """把投影结果写成派生缓存文件；失败返回 `None`（缓存只是加速，不影响正确性）。"""
    if not isinstance(novel_dir, (str, Path)) or str(novel_dir) == "":
        return None
    try:
        result = project_state(novel_dir, chapter)
        payload = {
            "version": CACHE_VERSION,
            "chapter": result["chapter"],
            "change_count": result["change_count"],
            "state": result["state"],
        }
        target = cache_path(novel_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(target, payload, indent=2)
        return target
    except (OSError, ValueError, TypeError) as exc:
        logger.warning(f"[章节状态] 写缓存失败（忽略）：{exc}")
        return None


def _render_value(value: Any) -> str:
    if value is None:
        return "无"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def state_block(
    novel_dir: Any,
    chapter: Optional[int],
    *,
    limit: int = DEFAULT_BLOCK_LIMIT,
    max_chars: int = DEFAULT_BLOCK_CHARS,
) -> str:
    """把截至 `chapter` 的状态渲染成给 Writer 看的段落；无状态返回空串。

    只用作**补充**：没有 `changes` 的老作品返回空串，调用方据此跳过注入。
    """
    if not isinstance(novel_dir, (str, Path)) or str(novel_dir) == "":
        return ""
    try:
        state = fold_state(load_state_changes(novel_dir), up_to_chapter=chapter)
    except Exception as exc:  # noqa: BLE001 - 投影失败只是少一段上下文
        logger.warning(f"[章节状态] 投影失败（忽略）：{exc}")
        return ""
    if not state:
        return ""
    lines = ["【当前状态（截至前一章，时间线累计）】"]
    used = len(lines[0])
    for key in sorted(state)[: max(1, int(limit or 1))]:
        subject_type, subject_id = split_state_key(key)
        fields = state[key]
        rendered = "；".join(f"{name}={_render_value(value)}" for name, value in sorted(fields.items()))
        line = f"- {subject_id}（{subject_type}）：{rendered}"
        if len(lines) > 1 and used + len(line) > max_chars:
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines) if len(lines) > 1 else ""


class StateProjection:
    """绑定一个作品目录的投影视图（便于测试与调用方少传参数）。"""

    def __init__(self, novel_dir: Union[str, Path]) -> None:
        self.novel_dir = novel_dir

    @classmethod
    def open(cls, novel_dir: Any) -> Optional["StateProjection"]:
        if not isinstance(novel_dir, (str, Path)) or str(novel_dir) == "":
            return None
        return cls(novel_dir)

    def at(self, chapter: Optional[int]) -> Dict[str, Dict[str, Any]]:
        return project_state(self.novel_dir, chapter)["state"]

    def block(self, chapter: Optional[int], **kwargs: Any) -> str:
        return state_block(self.novel_dir, chapter, **kwargs)

    def refresh(self, chapter: Optional[int] = None) -> Optional[Path]:
        return write_cache(self.novel_dir, chapter)
