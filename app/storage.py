"""统一原子写与 JSON 读盘工具（第二轮优化新增）。

背景
----
项目里"原子写"被重复实现了 4 次（`persistence_ui._atomic_write` /
`_atomic_json_write` / `memory_manager.save_characters` /
`character_system.save_character` / `novel_agent` 的角色落盘），且都使用
`Path.with_suffix('.tmp')` 生成临时名 —— 同目录下 `settings.json` 与
`settings.md` 会同时映射到 `settings.tmp`，并发写会互相破坏（见
docs/OPTIMIZATION_ROUND2.md R7）。

本模块提供单一定义：
- 临时名唯一（`<name>.<pid>.<tid>.<uuid8>.tmp`），不同文件/线程/进程互不干扰
- `os.replace` 原子替换，杜绝"写一半被截断"
- `write_json` 可选轮转 `.bak`，为损坏回退提供依据
- `read_json_with_backup` **返回状态而不是静默兜底**，让调用方能区分
  「文件不存在」与「文件损坏」，避免"读到空 → 写回空 → 清库"的级联事故

本模块为纯 I/O 工具：不依赖 `app` 内其它模块，也不依赖 GUI。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, Tuple

from loguru import logger

__all__ = [
    "atomic_write_text",
    "atomic_write_json",
    "backup_file",
    "read_json",
    "archive_corrupt_file",
    "read_json_object",
    "read_json_with_backup",
    "safe_filename",
]

# 文件名中非法或危险的字符（Windows 不允许 / \ : * ? " < > |）
_ILLEGAL_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*]')

# Windows 保留设备名：以这些名字作为「第一个点之前的部分」时，路径指向设备而非文件。
# `CON.json` 在 Windows 上仍然是控制台设备 —— 只过滤扩展名之外的部分是不够的。
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

# 单个文件名片段的长度上限。留出余量给后缀（如 `.json`、`.corrupt-<时间戳>.json`），
# 且必须小于 NTFS/ext4 的 255 字节上限。
_MAX_NAME_LENGTH = 120


def safe_filename(name: str, max_length: int = _MAX_NAME_LENGTH) -> str:
    """把任意字符串（角色名等）转成安全的单层文件名片段。

    处理项（按顺序）：
    1. 非法字符 ``[<>:"/\\|?*]`` → ``_``
    2. 目录穿越序列 ``..`` → ``_``（避免被用作路径拼接时逃逸目录）
    3. 控制字符（``\\x00`` 等）剔除 —— Windows 上传入会直接 ``ValueError``
    4. 首尾空白与**尾部点**剥离 —— Win32 会自动剥除 ``name.`` 的尾点，
       导致"写进去的名字"与"能打开的名字"不一致
    5. Windows 保留设备名加前缀 ``_`` 规避
    6. 超长截断并追加内容哈希，保证既不超限、又不会把两个不同名字截成同一个

    注意：调用方若需保证「不同名字 → 不同文件」，仍应自行处理大小写不敏感
    文件系统上的碰撞（``Alice`` 与 ``alice`` 在 Windows 上同文件）。
    """
    safe = _ILLEGAL_FILENAME_CHARS.sub("_", str(name))
    safe = safe.replace("..", "_")
    safe = "".join(ch for ch in safe if ch >= " " and ch != "\x7f")
    safe = safe.strip().strip(".")
    if not safe:
        return "unnamed"

    # 保留设备名判定看「第一个点之前的部分」，中英文均需考虑大小写
    if safe.split(".")[0].upper() in _WINDOWS_RESERVED_NAMES:
        safe = "_" + safe

    if len(safe) > max_length:
        digest = hashlib.sha1(safe.encode("utf-8")).hexdigest()[:8]
        safe = safe[: max_length - 9] + "_" + digest
    return safe


# 状态常量：read_json_with_backup 的第二个返回值
STATUS_OK = "ok"
STATUS_MISSING = "missing"
STATUS_BACKUP = "backup"
STATUS_CORRUPT = "corrupt"

# 读盘时视为"内容不可用"的异常集合
_READ_ERRORS = (json.JSONDecodeError, OSError, UnicodeDecodeError, ValueError)


def _unique_tmp_path(path: Path) -> Path:
    """生成与目标文件同目录的唯一临时路径。

    不用 `with_suffix('.tmp')`：那会丢掉原扩展名，导致同目录下的
    `a.json` 与 `a.txt` 争用同一个 `a.tmp`。
    """
    return path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")


# Windows 上杀毒/索引器会在临时文件刚关闭时短暂持有句柄，`os.replace` 随即抛
# `PermissionError`（WinError 5 拒绝访问）；实测 10ms 后重试即成功（W5 并发落盘
# 压测里 8 线程写同一索引文件复现了 2~6 次/轮）。有界重试让瞬时占用自愈，
# 真正失败（目标被目录占位、只读目录）重试完仍会把异常原样抛出，不静默。
_REPLACE_ATTEMPTS = 5
_REPLACE_BACKOFF_SECONDS = 0.02


def _replace_with_retry(src: Path, dst: Path) -> None:
    """`os.replace` + 针对 `PermissionError` 的有界退避重试。"""
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(_REPLACE_BACKOFF_SECONDS * (attempt + 1))


def atomic_write_text(
    path,
    text: str,
    encoding: str = "utf-8",
    fsync: bool = True,
    mode: Optional[int] = None,
) -> Path:
    """原子写入文本：写临时文件 → （可选）chmod → fsync → `os.replace` 覆盖目标。

    替换走 `_replace_with_retry`：Windows 下目标被瞬时占用（杀毒扫描等）会自愈重试。

    `mode` 在**替换之前**施加于临时文件，因此目标文件不会出现"权限尚且宽松"
    的窗口期（存密钥的配置文件依赖这一点）。非 POSIX 平台上 chmod 语义有限，
    失败不阻断写入。

    任一步失败都会清理临时文件并把异常抛给调用方（不静默）。
    """
    path = Path(path)
    if path.parent and not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _unique_tmp_path(path)
    try:
        with open(tmp, "w", encoding=encoding) as f:
            f.write(text)
            f.flush()
            if fsync:
                os.fsync(f.fileno())
        if mode is not None:
            try:
                os.chmod(tmp, mode)
            except (OSError, AttributeError) as exc:
                logger.debug(f"[storage] 已忽略异常（(OSError, AttributeError)）：{exc}")
        _replace_with_retry(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError as exc:
            logger.debug(f"[storage] 已忽略异常（OSError）：{exc}")
        raise
    return path


def backup_file(path, suffix: str = ".bak", validate: bool = False) -> Optional[Path]:
    """把现有文件轮转为备份（原子：临时文件 + `os.replace`）。文件不存在返回 None。

    `validate=True` 时，若现有文件无法解析为 JSON 则**跳过轮转**并返回 None ——
    否则「主文件已损坏」的场景会把损坏内容复制成 `.bak`，把最后一份可用备份
    也一起毁掉，使 `read_json_with_backup` 的损坏回退彻底失效。
    """
    path = Path(path)
    if not path.exists() or not path.is_file():
        return None
    if validate:
        try:
            read_json(path)
        except _READ_ERRORS:
            return None
    dst = path.with_name(path.name + suffix)
    tmp = _unique_tmp_path(dst)
    try:
        shutil.copy2(path, tmp)
        os.replace(tmp, dst)
    except BaseException:
        try:
            tmp.unlink()
        except OSError as exc:
            logger.debug(f"[storage] 已忽略异常（OSError）：{exc}")
        raise
    return dst


def atomic_write_json(
    path,
    data: Any,
    *,
    indent: int = 2,
    ensure_ascii: bool = False,
    backup: bool = False,
    fsync: bool = True,
    mode: Optional[int] = None,
) -> Path:
    """原子写入 JSON。`backup=True` 时先轮转 `.bak`（仅当现有内容可解析）。

    轮转带 `validate=True`：主文件已损坏时保留既有 `.bak` 不动，避免用坏内容
    覆盖掉唯一可回退的副本。
    """
    path = Path(path)
    if backup:
        backup_file(path, validate=True)
    return atomic_write_text(
        path,
        json.dumps(data, indent=indent, ensure_ascii=ensure_ascii),
        fsync=fsync,
        mode=mode,
    )


def read_json(path) -> Any:
    """读取 JSON，失败时原样抛出（供需要感知错误的上层使用）。"""
    with open(Path(path), "r", encoding="utf-8") as f:
        return json.load(f)


def read_json_object(path) -> Optional[dict]:
    """读取 JSON 对象；文件缺失、内容损坏或根节点不是对象时返回 None，**绝不抛异常**。

    这是 `config._read_raw` 与 `secure_config._read_raw` 的唯一实现 ——
    那两处此前是逐字相同的两份副本（读盘 → 解析 → 只认 dict），
    改一处忘一处就会让"配置文件坏了怎么办"在两个入口表现不一致。
    """
    try:
        if not Path(path).exists():
            return None
        data = read_json(path)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def archive_corrupt_file(path) -> Optional[Path]:
    """把无法解析的文件**复制**留档为 `<stem>.corrupt-<时间戳>.json`，返回留档路径。

    为什么是复制而不是改名：调用方通常还要继续处理原路径（例如
    `secure_config` 会把无法解密的密文原样保留），改名会让它的后续步骤落空。

    同一秒内多次留档会自动加序号（`_1`、`_2`…），不覆盖既有留档。
    任何失败都返回 None —— 留档是尽力而为，**不能反过来阻断启动**。
    """
    try:
        src = Path(path)
        if not src.exists():
            return None
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = f"{src.stem}.corrupt-{stamp}"
        dst = src.with_name(f"{base}.json")
        seq = 1
        while dst.exists():
            dst = src.with_name(f"{base}_{seq}.json")
            seq += 1
        dst.write_bytes(src.read_bytes())
        return dst
    except OSError:
        return None


def read_json_with_backup(path, default: Any = None) -> Tuple[Any, str]:
    """读取 JSON，主文件不可用时回退 `.bak`。

    Returns:
        (数据, 状态)，状态取值见 STATUS_* 常量：
        - ``ok``      主文件正常
        - ``backup``  主文件不可用，已回退到 `.bak`
        - ``missing`` 主文件与备份都不存在（返回 default）
        - ``corrupt`` 主文件与备份都无法解析（返回 default，调用方应告警/阻断写入）
    """
    path = Path(path)
    bak = path.with_name(path.name + ".bak")

    if not path.exists():
        if bak.exists():
            try:
                return read_json(bak), STATUS_BACKUP
            except _READ_ERRORS as exc:
                logger.debug(f"[storage] 已忽略异常（_READ_ERRORS）：{exc}")
        return default, STATUS_MISSING

    try:
        return read_json(path), STATUS_OK
    except _READ_ERRORS as exc:
        logger.debug(f"[storage] 已忽略异常（_READ_ERRORS）：{exc}")

    if bak.exists():
        try:
            return read_json(bak), STATUS_BACKUP
        except _READ_ERRORS as exc:
            logger.debug(f"[storage] 已忽略异常（_READ_ERRORS）：{exc}")
    return default, STATUS_CORRUPT
