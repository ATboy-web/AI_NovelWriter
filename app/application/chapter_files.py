"""章节文件读写用例（应用层）：供「章节分析」面板导入 / 预览 / 加载章节。

## 为什么单独成模块

面板层不允许直接依赖 `app.storage`（分层守卫会拦）；把「编码回退读取、章号分配、
原子写盘、单文件失败不中断整批」这些与 Tk 无关的规则放到应用层后：

- 面板只负责选文件、显示结果与日志；
- 章号分配规则只有一处：`max(现有数字章号) + 1`（**不是**文件个数 + 1，
  否则 `chapter_0001` + `chapter_0003` 会算出 `0003` 覆盖旧章）；
- 所有落盘统一走 `atomic_write_text`，不会留下半截章节文件。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Iterable, Optional

from app.storage import atomic_write_text

from .save_chapter import chapter_file_name

__all__ = [
    "ErrorReporter",
    "file_size_kb",
    "import_chapter_paths",
    "next_chapter_number",
    "parse_chapter_number",
    "read_chapter_text",
]

#: 章节目录里的标准命名：chapter_0001.txt（导入编号与解析共用同一个口径）
_CHAPTER_FILE_RE = re.compile(r"^chapter_(\d+)\.txt$")

#: 错误回报签名：`(人读消息)`；面板把它接到 `self._log`，不传则静默跳过坏文件
ErrorReporter = Callable[[str], None]


def read_chapter_text(path: Path | str) -> str:
    """读文本文件：UTF-8 优先，失败退回 GBK；两种都读不了才抛异常。"""
    target = Path(path)
    try:
        return target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return target.read_text(encoding="gbk")


def parse_chapter_number(path: Path | str) -> Optional[int]:
    """从 `chapter_0003.txt` 解析章号；不符合标准命名的文件返回 `None`。"""
    match = _CHAPTER_FILE_RE.match(Path(path).name)
    return int(match.group(1)) if match else None


def next_chapter_number(chapters_dir: Path | str) -> int:
    """下一个可用章号 = 现有最大章号 + 1；扫描失败按空目录从 1 开始。"""
    directory = Path(chapters_dir)
    highest = 0
    try:
        for path in directory.glob("chapter_*.txt"):
            number = parse_chapter_number(path)
            if number is not None:
                highest = max(highest, number)
    except OSError:
        return 1
    return highest + 1


def file_size_kb(path: Path | str) -> float:
    """文件大小（KB）；文件在列目录后消失时返回 0，不让整个列表刷新失败。"""
    try:
        return Path(path).stat().st_size / 1024
    except OSError:
        return 0.0


def import_chapter_paths(
    chapters_dir: Path | str,
    source_paths: Iterable[str | Path],
    *,
    on_error: Optional[ErrorReporter] = None,
) -> int:
    """把一批文本文件按「现有最大章号 + 1」开始写入 `chapters_dir`，返回成功数量。

    单文件读/写失败只回报并继续，不中断整批（与原面板行为一致，但去掉了重复实现，
    并且失败的文件不会推进章号，避免出现跳号）。
    """
    directory = Path(chapters_dir)
    directory.mkdir(parents=True, exist_ok=True)
    next_num = next_chapter_number(directory)

    imported = 0
    for raw_path in source_paths:
        source = Path(raw_path)
        try:
            content = read_chapter_text(source)
        except (OSError, UnicodeDecodeError) as exc:
            if on_error is not None:
                on_error(f"无法读取文件: {source.name}: {exc}")
            continue
        dest = directory / chapter_file_name(next_num)
        try:
            atomic_write_text(dest, content)
        except OSError as exc:
            if on_error is not None:
                on_error(f"保存章节失败: {source.name}: {exc}")
            continue
        next_num += 1
        imported += 1
    return imported
