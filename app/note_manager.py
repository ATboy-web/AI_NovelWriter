"""笔记管理模块 - 文档笔记、工程笔记、便笺本。

## 数据可靠性约定（本轮加固）

三类笔记都是用户手写的文本，但旧实现有三个数据层问题：

1. **读坏文件直接抛异常**：`get_*` 用裸 `json.load`，笔记文件一旦被写坏（断电/
   手工编辑/两个窗口同时写），`JSONDecodeError` 会一路冒到 Tk 回调 ——
   表现为点开笔记面板就报错，且因为"先读后写"，用户再也无法新增笔记。
   现在统一走 `_read_list`：损坏时记 warning 并返回 `[]`（当作"暂无笔记"）。
2. **写盘非原子**：旧实现 `open(path, "w") + json.dump`，写一半被杀会留下截断
   JSON，正好触发上面的损坏场景。现在统一走 `storage.atomic_write_json`
   （临时文件 + os.replace）。
3. **根节点类型不校验**：手工把文件改成 `{}` 后，`notes.append(...)` 会抛
   `AttributeError`。`_read_list` 只接受 list，其余一律按空列表处理。
"""

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from loguru import logger

from .config import AppConfig
from .storage import atomic_write_json


class NoteManager:
    """笔记管理器 - 文档笔记、工程笔记、便笺本"""

    def __init__(self, novel_dir: Optional[Path] = None, config: Optional[AppConfig] = None):
        self.novel_dir = novel_dir
        self.config = config

        # 便笺本（全局共享）
        if config:
            self.sticky_file = config.config_dir / "sticky_notes.json"
        else:
            self.sticky_file = Path.home() / ".ai_novel_writer" / "sticky_notes.json"

        # 工程笔记和文档笔记在 novel_dir 下
        if novel_dir:
            self.notes_dir = novel_dir / "notes"
            self.notes_dir.mkdir(exist_ok=True)
            self.project_note_file = self.notes_dir / "_project_notes.json"
            self.doc_notes_dir = self.notes_dir / "docs"
            self.doc_notes_dir.mkdir(exist_ok=True)

    # ===== 内部：安全的列表读盘 / 原子写盘 =====

    @staticmethod
    def _read_list(path: Path) -> List[Dict]:
        """读取 JSON 列表文件；文件缺失/损坏/根节点不是列表都返回 `[]`。

        笔记是"读不出来就当没有"也不影响作品数据的低风险文件（与
        `characters.json` 的"损坏拒绝覆盖"口径不同），所以这里选择宽容降级并记
        warning，让面板仍能打开、用户仍能继续记录；损坏文件本身保留在原地供人工救回。
        """
        try:
            if not path.exists():
                return []
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            logger.warning(f"[笔记] 读取失败（{path.name}），按空列表处理：{exc}")
            return []
        if not isinstance(data, list):
            logger.warning(f"[笔记] {path.name} 根节点应为列表，实际是 {type(data).__name__}，按空列表处理")
            return []
        return data

    @staticmethod
    def _write_list(path: Path, items: List[Dict]) -> None:
        """原子写入 JSON 列表（临时文件 + os.replace，写一半被杀不会留下截断文件）。"""
        atomic_write_json(path, items, indent=2, ensure_ascii=False)

    # ===== 便笺本（全局）=====

    def get_sticky_notes(self) -> List[Dict]:
        return self._read_list(self.sticky_file)

    def save_sticky_notes(self, notes: List[Dict]):
        self._write_list(self.sticky_file, notes)

    def add_sticky_note(self, content: str, tags: List[str] = None) -> Dict:
        notes = self.get_sticky_notes()
        note = {
            "id": int(time.time() * 1000),
            "content": content,
            "tags": tags or [],
            "created_at": datetime.now().isoformat(),
        }
        notes.append(note)
        self.save_sticky_notes(notes)
        return note

    def delete_sticky_note(self, note_id: int):
        notes = self.get_sticky_notes()
        notes = [n for n in notes if n.get("id") != note_id]
        self.save_sticky_notes(notes)

    # ===== 工程笔记 =====

    def get_project_notes(self) -> List[Dict]:
        if not self.novel_dir:
            return []
        return self._read_list(self.project_note_file)

    def save_project_notes(self, notes: List[Dict]):
        if not self.novel_dir:
            return
        self._write_list(self.project_note_file, notes)

    def add_project_note(self, title: str, content: str) -> Dict:
        notes = self.get_project_notes()
        note = {
            "id": int(time.time() * 1000),
            "title": title,
            "content": content,
            "created_at": datetime.now().isoformat(),
            "updated_at": datetime.now().isoformat(),
        }
        notes.append(note)
        self.save_project_notes(notes)
        return note

    def update_project_note(self, note_id: int, title: str = None, content: str = None):
        notes = self.get_project_notes()
        for n in notes:
            if isinstance(n, dict) and n.get("id") == note_id:
                if title is not None:
                    n["title"] = title
                if content is not None:
                    n["content"] = content
                n["updated_at"] = datetime.now().isoformat()
                break
        self.save_project_notes(notes)

    def delete_project_note(self, note_id: int):
        notes = self.get_project_notes()
        # 顺手剔除非 dict 的脏条目：它们既无 id 也无法渲染，留着只会在 UI 层再炸一次
        notes = [n for n in notes if isinstance(n, dict) and n.get("id") != note_id]
        self.save_project_notes(notes)

    # ===== 文档笔记 =====

    def get_doc_notes(self, chapter_num: int) -> List[Dict]:
        if not self.novel_dir:
            return []
        note_file = self.doc_notes_dir / f"chapter_{chapter_num:04d}.json"
        return self._read_list(note_file)

    def save_doc_notes(self, chapter_num: int, notes: List[Dict]):
        if not self.novel_dir:
            return
        note_file = self.doc_notes_dir / f"chapter_{chapter_num:04d}.json"
        self._write_list(note_file, notes)

    def add_doc_note(self, chapter_num: int, content: str, position: int = 0) -> Dict:
        notes = self.get_doc_notes(chapter_num)
        note = {
            "id": int(time.time() * 1000),
            "content": content,
            "position": position,
            "created_at": datetime.now().isoformat(),
        }
        notes.append(note)
        self.save_doc_notes(chapter_num, notes)
        return note

    def delete_doc_note(self, chapter_num: int, note_id: int):
        notes = self.get_doc_notes(chapter_num)
        notes = [n for n in notes if isinstance(n, dict) and n.get("id") != note_id]
        self.save_doc_notes(chapter_num, notes)

    # ===== 便笺发送到工程 =====

    def send_sticky_to_project(self, note_id: int, target: str = "project"):
        """将便笺内容发送到工程笔记"""
        sticky_notes = self.get_sticky_notes()
        note = None
        for n in sticky_notes:
            if isinstance(n, dict) and n.get("id") == note_id:
                note = n
                break
        if note and self.novel_dir:
            content = str(note.get("content", "") or "")
            self.add_project_note(title=f"来自便笺 - {content[:20]}", content=content)
