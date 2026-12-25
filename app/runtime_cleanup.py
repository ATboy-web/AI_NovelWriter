"""打包运行时清理：回收 onefile 遗留的 `_MEI*` 临时解包目录。

## 为什么需要它

PyInstaller onefile 的 EXE 每次启动都把整个包解压到
`%TEMP%/_MEIxxxxxx`，正常退出时由 bootloader 自己删掉 —— 但：

- 崩溃 / 被任务管理器结束 / 断电 / 被强杀时，bootloader 来不及清理；
- 用户误以为"关掉了"，其实还有一个子进程活着（onefile 是个父子双进程结构），
  目录被占住也删不掉。

残留是**整包体量**（几十 MB 一份），日积月累能把 `%TEMP%` 撑到几个 GB，
表现为"磁盘越用越少 / 清理工具报一堆 _MEI"。

## 清理策略（宁可漏，不可误删）

| 判据 | 做法 |
|---|---|
| 只认名字 | 仅 `_MEI` 前缀的目录（PyInstaller 的解包目录固定命名） |
| 只认位置 | 仅系统临时目录的直接子目录（`tempfile.gettempdir()`） |
| 跳过自己 | `sys._MEIPASS` —— 运行中的本进程解包目录，删了就崩 |
| 有龄期门槛 | 默认 24 小时前的才动（避免误伤**另一个正在运行的实例**） |
| 删不掉就跳过 | 目录/文件被占用（`PermissionError` / `OSError`）时静默跳过 |
| 只在冻结态跑 | 源码运行时（`pytest` / 开发）**根本不调它**，避免动到测试现场 |

每一步都可单测：函数把 `temp_dir` / `min_age_hours` / `now` 都做成参数，
不依赖真实 `%TEMP%` 也能穷举。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterable, List, Optional

from loguru import logger

__all__ = ["MEI_PREFIX", "DEFAULT_MIN_AGE_HOURS", "cleanup_stale_mei_dirs", "self_mei_dir"]

#: PyInstaller onefile 的解包目录前缀（bootloader 写死 `_MEI`）
MEI_PREFIX = "_MEI"

#: 默认只清理这个龄期之前的目录（小时）。24h 足以避开"另一个正在运行的实例"。
DEFAULT_MIN_AGE_HOURS = 24


def self_mei_dir() -> Optional[Path]:
    """当前进程自己的解包目录（非冻结态返回 `None`）。"""
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return None
    try:
        return Path(base).resolve()
    except OSError:  # pragma: no cover - 路径解析失败属环境故障
        return None


def _is_under_mei_dir(candidate: Path, mei: Optional[Path]) -> bool:
    if mei is None:
        return False
    try:
        candidate.resolve().relative_to(mei)
        return True
    except (ValueError, OSError):
        return False


def cleanup_stale_mei_dirs(
    temp_dir: Optional[os.PathLike | str] = None,
    *,
    min_age_hours: float = DEFAULT_MIN_AGE_HOURS,
    now: Optional[float] = None,
    protected: Optional[Iterable[os.PathLike | str]] = None,
) -> List[str]:
    """删除临时目录里**陈旧**的 `_MEI*` 解包目录，返回实际被删掉的路径。

    参数
    ----
    temp_dir : 临时目录根（默认 `tempfile.gettempdir()`）。只扫它的直接子项。
    min_age_hours : 只清 mtime 早于"现在 - 这个小时数"的目录。
    now : 当前时间戳（测试注入；默认 `time.time()`）。
    protected : 额外要跳过的路径（默认自动保护 `sys._MEIPASS`）。

    任何一项失败（非目录、被占用、权限不足）都只是**不删**，绝不抛异常 ——
    启动路径上的清理不该让应用起不来。
    """
    root = Path(temp_dir) if temp_dir is not None else Path(tempfile.gettempdir())
    if not root.is_dir():
        return []

    try:
        hours = float(min_age_hours)
    except (TypeError, ValueError):
        hours = 0.0
    cutoff = (time.time() if now is None else float(now)) - max(0.0, hours) * 3600.0

    keep: list[Path] = []
    own = self_mei_dir()
    if own is not None:
        keep.append(own)
    for extra in protected or ():
        try:
            keep.append(Path(extra).resolve())
        except OSError:  # pragma: no cover
            continue

    removed: List[str] = []
    try:
        entries = list(root.iterdir())
    except OSError as exc:
        logger.debug(f"[运行时清理] 无法列出临时目录 {root}：{exc}")
        return removed

    for entry in entries:
        name = entry.name
        # 只认 PyInstaller 的解包目录（大小写不敏感：Windows 文件系统语义）
        if not (name.startswith(MEI_PREFIX) or name.lower().startswith(MEI_PREFIX.lower())):
            continue
        try:
            if entry.is_symlink() or not entry.is_dir():
                continue
        except OSError:
            continue
        # 跳过自己 / 显式保护项
        if any(_is_under_mei_dir(entry, kept) or _same(entry, kept) for kept in keep):
            continue
        # 龄期门槛：新目录可能属于另一个正在运行的实例
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            continue
        if mtime > cutoff:
            continue
        # 删：Windows 下被占用的文件会让 rmtree 抛 PermissionError / OSError —— 静默跳过
        try:
            shutil.rmtree(entry)
            removed.append(str(entry))
        except OSError as exc:
            logger.debug(f"[运行时清理] 跳过（占用/权限）：{entry} · {type(exc).__name__}: {exc}")

    if removed:
        logger.info(f"[运行时清理] 已回收 {len(removed)} 个陈旧 _MEI 解包目录")
    return removed


def _same(a: Path, b: Path) -> bool:
    """路径是否指向同一位置（大小写不敏感地比较；解析失败就按字面比）。"""
    try:
        return a.resolve() == b.resolve()
    except OSError:  # pragma: no cover
        return os.path.normcase(str(a)) == os.path.normcase(str(b))


def cleanup_for_frozen_start() -> List[str]:
    """应用启动入口用：只有处于 PyInstaller 冻结态才执行清理。

    源码运行（开发 / pytest）时**直接返回** —— 否则单测会去动真实 `%TEMP%` 里
    别人的目录，测试现场会被破坏。
    """
    if not getattr(sys, "frozen", False):
        return []
    try:
        return cleanup_stale_mei_dirs()
    except Exception as exc:  # noqa: BLE001 - 启动路径：清理失败绝不阻断启动
        logger.debug(f"[运行时清理] 清理失败（忽略）：{exc}")
        return []
