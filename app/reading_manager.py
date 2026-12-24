"""
阅读管理模块 - 支持多种格式的小说阅读
"""

import json
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

try:
    from loguru import logger
except ImportError:
    import logging

    logger = logging.getLogger(__name__)

from .config import AppConfig
from .storage import atomic_write_json

# 文件格式支持（条件导入）
try:
    from ebooklib import epub

    EPUB_SUPPORT = True
except ImportError:
    EPUB_SUPPORT = False

try:
    import pypdf as _pdf_lib
except ImportError:
    try:
        import PyPDF2 as _pdf_lib
    except ImportError:
        _pdf_lib = None

PDF_SUPPORT = _pdf_lib is not None

try:
    from docx import Document

    DOCX_SUPPORT = True
except ImportError:
    DOCX_SUPPORT = False


class ReadingManager:
    """阅读管理器 - 支持多种格式的小说阅读"""

    SUPPORTED_FORMATS = {
        ".txt": "TXT文本文件",
        ".epub": "EPUB电子书",
        ".pdf": "PDF文档",
        ".docx": "Word文档",
        ".md": "Markdown文件",
    }

    def __init__(self, config: AppConfig):
        self.config = config
        self.books_dir = config.config_dir / "books"
        self.books_dir.mkdir(exist_ok=True)
        self.bookmarks_file = config.config_dir / "bookmarks.json"
        self.reading_history_file = config.config_dir / "reading_history.json"

        # 阅读设置
        self.font_size = 16
        self.font_family = "微软雅黑"
        self.line_spacing = 1.5
        self.bg_color = "#f5f0e8"  # 米白色背景
        self.text_color = "#2c2c2c"
        self.theme = "light"  # light/dark/sepia

    def get_supported_formats(self) -> List[str]:
        """获取支持的文件格式"""
        return list(self.SUPPORTED_FORMATS.keys())

    def import_book(self, file_path: str) -> Optional[Dict]:
        """导入书籍到书库"""
        path = Path(file_path)
        if not path.exists():
            return None

        ext = path.suffix.lower()
        if ext not in self.SUPPORTED_FORMATS:
            return None

        # 路径安全检查 - 防止路径遍历攻击
        try:
            resolved = path.resolve()
            books_resolved = self.books_dir.resolve()
            # #15：旧实现用 `str(resolved).startswith(str(books_resolved))` 判断
            # "文件是否在书库目录内"，字符串前缀会把 `/books-evil/x.txt`
            # 误判成在 `/books` 内（`/books` 是 `/books-evil` 的前缀）。
            # `Path.is_relative_to` 按路径段比较，没有这个误判。
            if not resolved.is_relative_to(books_resolved):
                # 如果文件不在书库目录内，使用时间戳前缀避免覆盖
                import time

                safe_name = f"{int(time.time())}_{path.name}"
            else:
                safe_name = path.name
        except (OSError, ValueError):
            safe_name = path.name

        # 复制到书库（源文件已在书库内时跳过，避免 SameFileError）
        dest = self.books_dir / safe_name
        if not (dest.exists() and dest.samefile(path)):
            shutil.copy2(path, dest)

        # 提取元数据
        meta = self._extract_metadata(dest, ext)
        meta["file_path"] = str(dest)
        meta["import_date"] = datetime.now().isoformat()
        meta["last_read"] = None
        meta["progress"] = 0

        return meta

    def _extract_metadata(self, file_path: Path, ext: str) -> Dict:
        """提取书籍元数据"""
        meta = {
            "title": file_path.stem,
            "author": "未知",
            "format": ext,
            "size": file_path.stat().st_size,
            "pages": 0,
            "chapters": [],
        }

        try:
            if ext == ".txt":
                # 尝试读取前几行获取标题
                with open(file_path, "r", encoding="utf-8") as f:
                    lines = [f.readline().strip() for _ in range(10)]
                    # 寻找标题行
                    for line in lines:
                        if line and len(line) < 50 and not line.startswith(("第", "章", "卷")):
                            meta["title"] = line
                            break

            elif ext == ".epub" and EPUB_SUPPORT:
                book = epub.read_epub(str(file_path))
                meta["title"] = (
                    book.get_metadata("DC", "title")[0][0] if book.get_metadata("DC", "title") else file_path.stem
                )
                meta["author"] = (
                    book.get_metadata("DC", "creator")[0][0] if book.get_metadata("DC", "creator") else "未知"
                )
                # 获取章节列表
                for item in book.get_items():
                    if item.get_type() == 9:  # ITEM_DOCUMENT
                        meta["chapters"].append(item.get_name())

            elif ext == ".pdf" and PDF_SUPPORT:
                with open(file_path, "rb") as f:
                    reader = _pdf_lib.PdfReader(f)
                    meta["pages"] = len(reader.pages)
                    if reader.metadata:
                        meta["title"] = reader.metadata.title or file_path.stem
                        meta["author"] = reader.metadata.author or "未知"

            elif ext == ".docx" and DOCX_SUPPORT:
                doc = Document(str(file_path))
                # 获取段落数作为页数估计
                meta["pages"] = len(doc.paragraphs) // 50  # 估计每页50段落

        except Exception as e:
            logger.error(f"提取元数据失败: {e}")

        return meta

    def read_book(self, file_path: str, page: int = 0) -> Optional[str]:
        """读取书籍内容"""
        path = Path(file_path)
        if not path.exists():
            return None

        ext = path.suffix.lower()

        try:
            if ext == ".txt":
                with open(file_path, "r", encoding="utf-8") as f:
                    content = f.read()
                return content

            elif ext == ".epub" and EPUB_SUPPORT:
                book = epub.read_epub(str(file_path))
                content = []
                for item in book.get_items():
                    if item.get_type() == 9:  # ITEM_DOCUMENT
                        html = item.get_content().decode("utf-8", errors="ignore")
                        text = re.sub(r"<[^>]+>", "", html)
                        text = re.sub(r"\s+", " ", text).strip()
                        if text:
                            content.append(text)
                return "\n\n".join(content)

            elif ext == ".pdf" and PDF_SUPPORT:
                with open(file_path, "rb") as f:
                    reader = _pdf_lib.PdfReader(f)
                    content = []
                    for i, page in enumerate(reader.pages):
                        try:
                            text = page.extract_text()
                            if text and text.strip():
                                content.append(text)
                        except Exception as _silent_e:
                            logger.debug(f"[reading_manager] 捕获异常: {_silent_e}")
                    return "\n\n".join(content)

            elif ext == ".docx" and DOCX_SUPPORT:
                doc = Document(str(file_path))
                content = []
                for para in doc.paragraphs:
                    if para.text.strip():
                        content.append(para.text)
                return "\n\n".join(content)

            elif ext == ".md":
                with open(file_path, "r", encoding="utf-8") as f:
                    return f.read()

        except Exception as e:
            logger.error(f"读取书籍失败: {e}")
            return None

        return None

    def get_bookmarks(self) -> List[Dict]:
        """获取所有书签。

        文件损坏 / 根节点不是列表时按空列表处理并记 warning（旧实现裸 `json.load`
        会把 `JSONDecodeError` 冒到 Tk 回调，书签面板直接报错打不开）。
        """
        return self._read_json_list(self.bookmarks_file)

    @staticmethod
    def _read_json_list(path: Path) -> List[Dict]:
        """读取 JSON 列表文件；缺失/损坏/非列表都返回 `[]`（不抛异常）。"""
        try:
            if not path.exists():
                return []
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            logger.warning(f"[阅读管理] 读取 {path.name} 失败，按空列表处理：{exc}")
            return []
        if not isinstance(data, list):
            logger.warning(f"[阅读管理] {path.name} 根节点应为列表，实际是 {type(data).__name__}，按空列表处理")
            return []
        return data

    def add_bookmark(self, file_path: str, position: int, title: str = ""):
        """添加书签（原子写盘：旧实现裸写，写一半被杀会留下截断的 bookmarks.json）。"""
        bookmarks = self.get_bookmarks()
        bookmark = {
            "id": int(time.time() * 1000),
            "file_path": file_path,
            "position": position,
            "title": title or f"书签 {len(bookmarks) + 1}",
            "created_at": datetime.now().isoformat(),
        }
        bookmarks.append(bookmark)
        atomic_write_json(self.bookmarks_file, bookmarks, indent=2)
        return bookmark

    def delete_bookmark(self, bookmark_id: int):
        """删除书签（原子写盘）。"""
        bookmarks = self.get_bookmarks()
        bookmarks = [b for b in bookmarks if isinstance(b, dict) and b.get("id") != bookmark_id]
        atomic_write_json(self.bookmarks_file, bookmarks, indent=2)

    def get_reading_history(self) -> List[Dict]:
        """获取阅读历史（损坏/非列表按空列表处理，理由同 `get_bookmarks`）。"""
        return self._read_json_list(self.reading_history_file)

    def update_reading_progress(self, file_path: str, position: int, progress: float):
        """更新阅读进度（原子写盘；旧实现裸写，写一半截断后下次读返回空 ⇒ 进度全丢）。"""
        history = self.get_reading_history()

        # 查找现有记录
        found = False
        for record in history:
            if isinstance(record, dict) and record.get("file_path") == file_path:
                record["position"] = position
                record["progress"] = progress
                record["last_read"] = datetime.now().isoformat()
                found = True
                break

        # 添加新记录
        if not found:
            history.append(
                {
                    "file_path": file_path,
                    "position": position,
                    "progress": progress,
                    "last_read": datetime.now().isoformat(),
                }
            )

        # 保存
        atomic_write_json(self.reading_history_file, history, indent=2)

    def get_library_books(self) -> List[Dict]:
        """获取书库中的所有书籍"""
        books = []
        for file in self.books_dir.iterdir():
            if file.is_file() and file.suffix.lower() in self.SUPPORTED_FORMATS:
                meta = self._extract_metadata(file, file.suffix.lower())
                meta["file_path"] = str(file)
                books.append(meta)
        return books

    def search_in_book(self, file_path: str, keyword: str) -> List[Dict]:
        """在书籍中搜索关键词"""
        content = self.read_book(file_path)
        if not content:
            return []

        results = []
        lines = content.split("\n")
        for i, line in enumerate(lines):
            if keyword.lower() in line.lower():
                results.append(
                    {
                        "line_number": i + 1,
                        "content": line.strip(),
                        "context": lines[max(0, i - 1) : i + 2],  # 上下文
                    }
                )

        return results

    def export_bookmarks(self, file_path: str):
        """导出书签到文件（原子写：临时文件 + `os.replace`，中途失败不会留下半截 JSON）。"""
        bookmarks = self.get_bookmarks()
        atomic_write_json(file_path, bookmarks, indent=2)

    def import_bookmarks(self, file_path: str):
        """从文件导入书签（与现有书签合并、按 id 去重）。

        容错（本轮加固）：
        - 导入文件读不了 / 根节点不是列表 ⇒ 直接返回（旧实现抛 `JSONDecodeError`/`TypeError`）；
        - 条目不是对象或缺少 `id` ⇒ 跳过 / 补一个新 id —— 旧实现 `bookmark["id"]`
          遇坏条目直接 `KeyError`，整批导入中断；
        - 写盘改走 `atomic_write_json`，避免合并后的书签只写了一半。
        """
        data = self._read_json_list(Path(file_path))
        if not data:
            return

        existing = self.get_bookmarks()
        existing_ids = {b.get("id") for b in existing if isinstance(b, dict)}
        changed = False

        # 合并书签，避免重复
        for bookmark in data:
            if not isinstance(bookmark, dict):
                continue
            bid = bookmark.get("id")
            if bid is None:
                bid = int(time.time() * 1000)
                bookmark = {**bookmark, "id": bid}
            if bid not in existing_ids:
                existing.append(bookmark)
                existing_ids.add(bid)
                changed = True

        if changed:
            atomic_write_json(self.bookmarks_file, existing, indent=2)
