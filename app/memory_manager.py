"""
长上下文记忆管理模块 - 分层架构，支持5000章小说
"""

import atexit
import json
import math
import re
import shutil
import threading
import time
import weakref
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

try:
    from loguru import logger
except ImportError:
    import logging

    logger = logging.getLogger(__name__)

from app.events import TOPIC_CHARACTER_CHANGED, TOPIC_TIMELINE_CHANGED
from app.storage import (
    STATUS_BACKUP,
    STATUS_CORRUPT,
    atomic_write_json,
    atomic_write_text,
    read_json_with_backup,
)


class CharacterDataGuardError(RuntimeError):
    """拒绝以空集合覆盖既有角色档案（角色名是小说内容资产，不得被清空）。"""


class CharacterDataCorruptError(RuntimeError):
    """角色档案损坏且无可用备份。"""


# P0-1 配套：模块级 weakref 注册表 + 单一 atexit 钩子。
# 避免每个实例各自 atexit.register(self.flush) 造成对象被强引用无法回收、
# 且进程退出时对已删除目录重复落盘报错。
_flush_registry = weakref.WeakSet()
_atexit_registered = False


def _register_flush(mm):
    global _atexit_registered
    _flush_registry.add(mm)
    if not _atexit_registered:
        atexit.register(_flush_all_on_exit)
        _atexit_registered = True


def _flush_all_on_exit():
    for mm in list(_flush_registry):
        try:
            mm.flush()
        except Exception as _silent_e:
            logger.debug(f"[memory_manager] 捕获异常: {_silent_e}")


# ===== 索引「读盘合并写回」（W5）=====
#
# 为什么写回前要读盘：倒排索引/评分表是**派生但昂贵**的数据（重建要全量扫 chunks），
# 两个入口同时持有 `MemoryManager`（桌面窗口 + 后台脚本、或两个面板各建一个实例）时，
# 各自的 `_inverted_index` 只在启动时读了一次磁盘。A 写盘后 B 再写，B 内存里的旧
# 字典会把 A 新增的关键词整片抹掉。写前把磁盘版本读回来与本地合并，能把"整片丢"
# 降级成"只可能漏掉同一瞬间的极小窗口"。
#
# 合并规则（`merge_index_maps`）：
#   dict            → 递归合并（仅磁盘有的键保留）
#   list[dict] 带 id → 按 id 合并（本地字段覆盖同 id 的磁盘条目，新 id 追加）
#   list            → 保序并集（磁盘顺序在前，本地新增追加）
#   数字             → 取较大值（引用次数/重要性都是单调不减的计数器）
#   其它标量         → 本地优先（本地代表"我刚写下的值"）

_INDEX_LOCKS_GUARD = threading.Lock()
_INDEX_LOCKS: Dict[str, threading.Lock] = {}


def _index_lock_for(path: Path) -> threading.Lock:
    """同一索引文件在**进程内**串行化读-合并-写（跨进程不在此设计目标内）。"""
    try:
        key = str(Path(path).resolve())
    except OSError:
        key = str(path)
    with _INDEX_LOCKS_GUARD:
        lock = _INDEX_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _INDEX_LOCKS[key] = lock
        return lock


def read_index_json(path: Path) -> Optional[Dict[str, Any]]:
    """读磁盘上的索引/评分字典；不存在、损坏、不是字典都返回 `None`。"""
    try:
        if not Path(path).is_file():
            return None
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _merge_lists(local: List[Any], remote: List[Any]) -> List[Any]:
    """列表合并：带 `id` 的字典列表按 id 合并，其余按保序并集。"""
    if all(isinstance(item, Mapping) and "id" in item for item in local + remote) and (local or remote):
        merged: List[Any] = [dict(item) for item in remote]
        index = {str(item.get("id")): pos for pos, item in enumerate(merged)}
        for item in local:
            key = str(item.get("id"))
            if key in index:
                merged[index[key]] = merge_index_maps(item, merged[index[key]])
            else:
                index[key] = len(merged)
                merged.append(dict(item))
        return merged
    merged_plain: List[Any] = list(remote)
    for item in local:
        if item not in merged_plain:
            merged_plain.append(item)
    return merged_plain


def merge_index_maps(local: Any, remote: Any) -> Any:
    """把本地内存里的索引与磁盘版本合并（规则见上方注释）。"""
    if isinstance(local, Mapping) and isinstance(remote, Mapping):
        merged_dict: Dict[str, Any] = {str(key): value for key, value in remote.items()}
        for key, value in local.items():
            text_key = str(key)
            if text_key in merged_dict:
                merged_dict[text_key] = merge_index_maps(value, merged_dict[text_key])
            else:
                merged_dict[text_key] = value
        return merged_dict
    if isinstance(local, list) and isinstance(remote, list):
        return _merge_lists(local, remote)
    if isinstance(local, (int, float)) and isinstance(remote, (int, float)):
        if isinstance(local, bool) or isinstance(remote, bool):
            return local
        return max(local, remote)
    return local


# 章节类文档 id：`chapter_00012` / `chapter_12` / `ch_7`（前缀 + 可选 0 填充数字）
_CHAPTER_ID_RE = re.compile(r"^(?:chapter|ch)[_-]?0*(\d+)$", re.IGNORECASE)


def _as_number(value: Any, default: float = 0.0) -> float:
    """把任意 JSON 值转成有限浮点数；bool / 非数字 / NaN / ∞ 一律退回 `default`。

    W5：相关性计算以前对脏字段是「直接算」——`importance` 存成字符串时
    `"5" / 10` 抛 TypeError，整次 `retrieve_relevant` 跟着崩。脏数据不该让检索失败。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return float(default)
    number = float(value)
    if not math.isfinite(number):
        return float(default)
    return number


def _clamp_unit(value: float) -> float:
    """把得分钳到 [0, 1]（各因子与总分都约定在这个区间内）。"""
    return max(0.0, min(1.0, value))


class MemoryManager:
    """长上下文记忆管理器 - 分层架构，支持5000章小说

    分层架构：
    1. 全局摘要 - 整个故事的核心概述 (1个文件)
    2. 卷级摘要 - 每100章为一卷的概述 (50个文件)
    3. 弧线摘要 - 重要剧情弧线的概述 (200个文件)
    4. 章节摘要 - 每章的详细摘要 (5000个文件)

    核心机制：
    1. RAG检索 - 倒排索引+关键词匹配，支持百万级检索
    2. 语义去重 - 相似记忆自动合并
    3. 记忆评分 - 根据重要性/新鲜度/引用次数打分
    4. 知识图谱 - 角色关系+事件时间线
    5. 分页加载 - 按需加载，不全部读入内存
    6. 角色活跃度 - 按活跃度加载角色卡片
    """

    VOLUME_SIZE = 100  # 每卷100章（配置未给 `chapters_per_volume` 时的默认值）

    # W5：检索相关性的五因子权重（和为 1，总分因此天然落在 0~1）
    RELEVANCE_WEIGHTS = {
        "keyword": 0.40,
        "chapter": 0.15,
        "importance": 0.20,
        "freshness": 0.15,
        "ref": 0.10,
    }
    # 章节距离的半衰期：相隔 30 章的文档，章节因子从 1.0 衰减到 0.5
    CHAPTER_DECAY_HALF_LIFE = 30.0
    # 引用计数的半饱和点：refs/(refs+5)，0→0、5→0.5，之后边际递减但永不封顶
    REF_HALF_POINT = 5.0

    # P1-1: 中文常见停用词提为类常量，避免每次调用重建
    _STOPWORDS = frozenset(
        {
            "的",
            "了",
            "在",
            "是",
            "我",
            "有",
            "和",
            "就",
            "不",
            "人",
            "都",
            "一",
            "一个",
            "上",
            "也",
            "很",
            "到",
            "说",
            "要",
            "去",
            "你",
            "会",
            "着",
            "没有",
            "看",
            "好",
            "自己",
            "这",
            "他",
            "她",
            "它",
            "们",
            "那",
            "被",
            "把",
            "可以",
            "这个",
            "那个",
            "什么",
            "怎么",
            "因为",
            "所以",
            "但是",
            "然后",
        }
    )
    # 有界关键词缓存（跨实例共享纯函数结果）
    # M6: 类级共享 → 必须加锁，否则并发下 clear/写读交错会读到半构造状态、
    # 或在上限边界反复清空导致命中率塌陷。
    _KW_CACHE: Dict[str, tuple] = {}
    _KW_CACHE_MAX = 512
    _KW_CACHE_LOCK = threading.Lock()

    def __init__(self, novel_dir: Path, config: Any = None):
        self.novel_dir = novel_dir
        self.config = config
        #: 每卷章节数：来自配置 `chapters_per_volume`（设置页可改），非法/缺失回退 `VOLUME_SIZE`
        self.volume_size = self._resolve_volume_size(config)
        self.memory_dir = novel_dir / "memory"
        self.memory_dir.mkdir(exist_ok=True)

        # 全局摘要
        self.global_summary_file = self.memory_dir / "global_summary.txt"
        # 章节摘要目录
        self.chapters_dir = self.memory_dir / "chapters"
        self.chapters_dir.mkdir(exist_ok=True)
        # 卷级摘要目录 (新增)
        self.volumes_dir = self.memory_dir / "volumes"
        self.volumes_dir.mkdir(exist_ok=True)
        # 弧线摘要目录 (新增)
        self.arcs_dir = self.memory_dir / "arcs"
        self.arcs_dir.mkdir(exist_ok=True)
        # 角色档案（含关系图）
        self.characters_file = self.memory_dir / "characters.json"
        # 世界观设定
        self.settings_file = self.memory_dir / "settings.json"
        # 事件时间线目录 (改为分页存储)
        self.timeline_dir = self.memory_dir / "timeline"
        self.timeline_dir.mkdir(exist_ok=True)
        # 记忆块分页存储 (改为分页)
        self.chunks_dir = self.memory_dir / "chunks"
        self.chunks_dir.mkdir(exist_ok=True)
        # 倒排索引 (新增，替代全量遍历)
        self.inverted_index_file = self.memory_dir / "inverted_index.json"
        # 关键词索引
        self.index_file = self.memory_dir / "index.json"
        # 记忆评分
        self.scores_file = self.memory_dir / "scores.json"
        # 角色活跃度 (新增)
        self.character_activity_file = self.memory_dir / "character_activity.json"

        # 缓存
        self._inverted_index_load_failed = False  # 索引损坏标记（M5）：置位后禁止用空索引覆盖
        self._inverted_index = self._load_inverted_index()
        self._scores = self._load_scores()
        self._character_activity = self._load_character_activity()
        # 角色档案损坏标记：读侧降级为空并对外暴露（见 characters_health / save_characters）
        self._characters_corrupt = False
        self._current_page = 0  # 当前chunks页
        self._chunks_cache = []  # 当前页的chunks缓存

        # 线程锁 - 保护共享状态（RLock：允许同一线程嵌套获取，如 add_chunk→merge_chunk）
        self._lock = threading.RLock()

        # P0-1: 倒排索引落盘使用独立写入计数器（此前用词典大小 %100，词表饱和后永不落盘）
        self._index_write_count = 0
        self._index_save_interval = 50
        # P1-5: 评分批量落盘，避免每次引用都全量写盘
        self._scores_dirty = 0
        self._scores_save_threshold = 20
        # P1-6: chunk_id -> 页码 内存索引，避免 _merge_chunk 全量扫描
        self._chunk_page_index: Dict[str, int] = {}
        self._chunk_index_built = False

        # v3 P4：领域事件出口（见 set_event_sink / _emit）。
        # 默认 None = 不广播，因此本类在单测、CLI、后端服务里保持零副作用。
        self.event_sink = None

        # 退出时强制落盘，避免索引/评分丢失（模块级 WeakSet 注册，单钩子）
        _register_flush(self)

    @classmethod
    def _resolve_volume_size(cls, config: Any) -> int:
        """解析每卷章节数：读 `chapters_per_volume`，非法值回退 `VOLUME_SIZE`。

        与设置页 Spinbox 的范围一致（10–500）；bool 是 int 的子类，单独挡掉。
        """
        if config is None:
            return cls.VOLUME_SIZE
        try:
            raw = config.get("chapters_per_volume", cls.VOLUME_SIZE)
        except Exception:  # noqa: BLE001 - 配置对象形状不对按默认
            return cls.VOLUME_SIZE
        if isinstance(raw, bool):
            return cls.VOLUME_SIZE
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return cls.VOLUME_SIZE
        return value if 10 <= value <= 500 else cls.VOLUME_SIZE

    # ===== 领域事件出口（v3 §2.3）=====

    def set_event_sink(self, sink) -> None:
        """接入事件出口：写盘成功后广播领域事件。

        `sink` 只需具备 `publish(topic, payload)` —— 与 `NovelStore(events=...)`
        （v3 A7）**同一套鸭子类型约定**，应用传的是 `EventBus.sink()` 门面
        （`app/events/bus.py`），它内部按调用线程自动选路：
        `add_event` / `save_characters` 大量在后台线程被调用（本仓 40 处
        `threading.Thread`），而 Tk 只能在主线程碰。

        传 `None` 表示关闭广播（默认值），因此本类在单测、CLI、后端服务里
        保持零副作用。
        """
        self.event_sink = sink

    def _emit(self, topic: str, payload: dict) -> None:
        """广播一个领域事件；**任何异常都不得影响写盘结果**（写盘才是主职责）。"""
        sink = getattr(self, "event_sink", None)
        if sink is None:
            return
        try:
            sink.publish(topic, payload)
        except Exception as e:  # noqa: BLE001 - 广播是尽力而为的旁路
            logger.debug(f"[memory_manager] 事件 {topic} 广播失败（忽略）: {e}")

    def flush(self):
        """强制将内存状态落盘（索引 + 评分）"""
        try:
            # 目录可能已被清理（如临时目录），此时无需落盘
            if not self.memory_dir.exists():
                return
            with self._lock:
                self._save_inverted_index()
                if self._scores_dirty:
                    self._save_scores()
                    self._scores_dirty = 0
        except Exception as e:
            logger.warning(f"[记忆] flush 落盘失败: {e}")

    # ===== 初始化加载方法 =====

    def _load_inverted_index(self) -> Dict:
        if self.inverted_index_file.exists():
            try:
                return json.loads(self.inverted_index_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
                # 不再静默：索引读坏了意味着检索会退化，必须可观测（M5）
                logger.warning(f"[memory_manager] 倒排索引不可读，本次以空索引继续: {e}")
                self._inverted_index_load_failed = True
        return {}

    def _save_inverted_index(self):
        """原子写入倒排索引，并拒绝用空索引覆盖已有的非空索引。

        旧实现是非原子的 `write_text`；一旦写坏，`_load_inverted_index` 会吞掉
        异常返回 `{}`，随后任何一次落盘都会把空索引写回 —— 检索索引被永久清零
        （与角色库「读空→写空」同构，见 CODE_REVIEW_ROUND3 M5）。
        """
        if not self._inverted_index and not self._inverted_index_load_failed:
            try:
                if self.inverted_index_file.exists() and self.inverted_index_file.stat().st_size > 2:
                    logger.error(
                        "[memory_manager] 拒绝以空倒排索引覆盖已有索引"
                        f"（{self.inverted_index_file.name}）；如需重建请显式删除该文件"
                    )
                    return
            except OSError as exc:
                # ❗ 查不出大小就**不能写**。旧实现这里只记 debug 然后继续往下走，
                # 于是 `stat()` 失败（杀毒软件锁文件、只读挂载、路径过长）时
                # 仍会用空索引覆盖已有索引 —— 正是上面那段守卫要防的事，
                # 被异常路径整个绕过去了，且日志里只有一行 debug。
                logger.warning(f"[memory_manager] 无法检查倒排索引大小，拒绝覆盖（{exc}）")
                return
        # W5：写前读回磁盘版本合并（见 `merge_index_maps` 注释），进程内按文件加锁。
        # ❗ 但**读坏过就不合并**：`_inverted_index_load_failed` 置位时内存里是重建的索引，
        # 再和磁盘上的坏/旧数据合并等于把刚洗掉的污染又捞回来，也永远修不好索引。
        with _index_lock_for(self.inverted_index_file):
            on_disk = read_index_json(self.inverted_index_file)
            merged: Any = self._inverted_index
            if not self._inverted_index_load_failed and isinstance(on_disk, dict):
                try:
                    merged = merge_index_maps(self._inverted_index, on_disk)
                except Exception as exc:  # noqa: BLE001 - 合并失败退回本地版本（至少不丢本次写入）
                    logger.debug(f"[memory_manager] 倒排索引合盘失败，按本地版本写回: {exc}")
                    merged = self._inverted_index
            atomic_write_json(self.inverted_index_file, merged, indent=None)
            if isinstance(merged, dict):
                # 让内存视图包含磁盘上别的实例写入的关键词，后续检索立刻能命中
                self._inverted_index = merged

    def _load_character_activity(self) -> Dict:
        if self.character_activity_file.exists():
            try:
                return json.loads(self.character_activity_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
                logger.warning(f"[memory_manager] 角色活跃度文件不可读，本次重置: {e}")
        return {}

    def _save_character_activity(self):
        atomic_write_json(self.character_activity_file, self._character_activity, indent=None)

    # ===== 卷级摘要管理 =====

    def _chapter_to_volume(self, chapter_num: int) -> int:
        """章节号转卷号（每卷 `self.volume_size` 章，配置 `chapters_per_volume`）"""
        return (chapter_num - 1) // self.volume_size + 1

    def save_volume_summary(self, volume_num: int, summary: str):
        """保存卷级摘要"""
        file = self.volumes_dir / f"volume_{volume_num:03d}.txt"
        atomic_write_text(file, summary)

    def get_volume_summary(self, volume_num: int) -> str:
        """获取卷级摘要"""
        file = self.volumes_dir / f"volume_{volume_num:03d}.txt"
        if file.exists():
            return file.read_text(encoding="utf-8")
        return ""

    def get_current_volume_summary(self, chapter_num: int) -> str:
        """获取当前卷的摘要"""
        vol = self._chapter_to_volume(chapter_num)
        return self.get_volume_summary(vol)

    def auto_generate_volume_summary(self, volume_num: int, ai_client=None):
        """自动生成卷级摘要（汇总该卷所有章节摘要）"""
        start_ch = (volume_num - 1) * self.volume_size + 1
        end_ch = volume_num * self.volume_size

        summaries = []
        for ch_num in range(start_ch, end_ch + 1):
            ch_sum = self.get_chapter_summary(ch_num)
            if ch_sum:
                summaries.append(f"第{ch_num}章: {ch_sum[:100]}")

        if not summaries:
            return ""

        # 简单拼接（如果有AI可以进一步压缩）
        summary = f"第{volume_num}卷 (第{start_ch}-{end_ch}章):\n" + "\n".join(summaries)
        self.save_volume_summary(volume_num, summary)
        return summary

    # ===== 弧线摘要管理 =====

    def save_arc_summary(self, arc_name: str, summary: str, chapters: List[int] = None):
        """保存弧线摘要"""
        safe_name = "".join(c for c in arc_name if c.isalnum() or c in "_ -")[:30]
        file = self.arcs_dir / f"arc_{safe_name}.json"
        data = {
            "name": arc_name,
            "summary": summary,
            "chapters": chapters or [],
            "updated_at": datetime.now().isoformat(),
        }
        atomic_write_json(file, data, indent=2)

    def get_arc_summary(self, arc_name: str) -> str:
        """获取弧线摘要"""
        safe_name = "".join(c for c in arc_name if c.isalnum() or c in "_ -")[:30]
        file = self.arcs_dir / f"arc_{safe_name}.json"
        if file.exists():
            data = json.loads(file.read_text(encoding="utf-8"))
            return data.get("summary", "")
        return ""

    def get_all_arcs(self) -> List[Dict]:
        """获取所有弧线"""
        arcs = []
        for f in self.arcs_dir.glob("arc_*.json"):
            try:
                arcs.append(json.loads(f.read_text(encoding="utf-8")))
            except (FileNotFoundError, json.JSONDecodeError) as _silent_e:
                logger.debug(f"[memory_manager] 捕获异常: {_silent_e}")
        return arcs

    # ===== 核心记忆保存 =====

    def save_global_summary(self, summary: str):
        atomic_write_text(self.global_summary_file, summary)

    def get_global_summary(self) -> str:
        if self.global_summary_file.exists():
            return self.global_summary_file.read_text(encoding="utf-8")
        return ""

    def save_chapter_summary(self, chapter_num: int, summary: str):
        file = self.chapters_dir / f"chapter_{chapter_num:05d}.txt"
        atomic_write_text(file, summary)

        # 同时保存到 summaries/ 目录（给用户查看）
        summary_dir = self.novel_dir / "summaries"
        summary_dir.mkdir(exist_ok=True)
        summary_file = summary_dir / f"chapter_{chapter_num:05d}_summary.txt"
        atomic_write_text(summary_file, f"第{chapter_num}章摘要\n\n{summary}")

        # 更新倒排索引
        self._update_inverted_index(f"chapter_{chapter_num:05d}", summary)
        # 更新记忆评分
        self._update_score(f"chapter_{chapter_num:05d}", "summary", importance=8)
        # 检查是否需要自动生成卷级摘要
        if chapter_num % self.volume_size == 0:
            vol = self._chapter_to_volume(chapter_num)
            self.auto_generate_volume_summary(vol)

    def get_chapter_summary(self, chapter_num: int) -> str:
        file = self.chapters_dir / f"chapter_{chapter_num:05d}.txt"
        if file.exists():
            return file.read_text(encoding="utf-8")
        return ""

    def get_recent_summaries(self, count: int = 5) -> str:
        """获取最近N章的摘要"""
        chapters = sorted(self.chapters_dir.glob("chapter_*.txt"), reverse=True)
        summaries = []
        for ch in chapters[:count]:
            num_str = ch.stem.split("_")[1]
            content = ch.read_text(encoding="utf-8")
            summaries.append(f"第{num_str}章摘要：\n{content}")
            self._increment_reference(f"chapter_{num_str}")
        return "\n\n".join(reversed(summaries))

    def get_chapter_range_summary(self, start: int, end: int) -> str:
        """获取章节范围的摘要（分页加载）"""
        summaries = []
        for ch_num in range(start, min(end + 1, start + 50)):  # 最多50章
            ch_sum = self.get_chapter_summary(ch_num)
            if ch_sum:
                summaries.append(f"第{ch_num}章: {ch_sum[:80]}")
        return "\n".join(summaries) if summaries else ""

    # ===== 角色活跃度管理 =====

    def _touch_activity(self, char_name: str, chapter_num: int) -> None:
        """在内存里更新一个角色的出场记录（**不加锁、不落盘**，由调用方负责）。

        抽出来是为了让"单个角色"（`update_character_activity`）与
        "一批角色"（`_record_character_activity`）共用同一套规则：
        去重、只保留最近 100 次出场、`last_seen` 取最大。
        """
        if char_name not in self._character_activity:
            self._character_activity[char_name] = {"appearances": [], "last_seen": chapter_num, "importance": 5}
        activity = self._character_activity[char_name]
        if chapter_num not in activity["appearances"]:
            activity["appearances"].append(chapter_num)
            # 只保留最近100次出场
            if len(activity["appearances"]) > 100:
                activity["appearances"] = activity["appearances"][-100:]
        activity["last_seen"] = chapter_num

    def update_character_activity(self, char_name: str, chapter_num: int):
        """更新角色活跃度"""
        with self._lock:
            self._touch_activity(char_name, chapter_num)
            self._save_character_activity()

    def _record_character_activity(self, names, chapter_num: int) -> None:
        """把一条事件涉及的角色登记为"本章出场"（一批角色只落盘一次）。

        为什么在 `add_event` 里接线：`add_event` 是**唯一**携带 `characters` 的写入口。
        在此之前 `update_character_activity` **没有任何生产调用方**（只有测试调用），
        于是真实小说里 `memory/character_activity.json` 一直是空的 ——
        时间线面板的"人物轨迹"只能靠事件源兜底反推出现章。

        ⚠️ 轨迹是**锦上添花**的数据：任何失败都只记日志，绝不能让事件本身的落盘受影响。
        """
        try:
            with self._lock:
                for name in names:
                    if name:
                        self._touch_activity(str(name), chapter_num)
                self._save_character_activity()
        except (OSError, TypeError, ValueError) as e:
            logger.warning(f"[memory_manager] 更新角色活跃度失败（不影响事件）: {type(e).__name__}: {e}")

    def get_active_characters(self, chapter_num: int, window: int = 50) -> List[str]:
        """获取最近活跃的角色（按活跃度排序）"""
        with self._lock:
            active = []
            for name, activity in self._character_activity.items():
                last_seen = activity.get("last_seen", 0)
                if chapter_num - last_seen <= window:
                    count = len([c for c in activity.get("appearances", []) if c >= chapter_num - window])
                    active.append((name, count, last_seen))

            # 按出场次数排序
            active.sort(key=lambda x: x[1], reverse=True)
            return [name for name, _, _ in active[:10]]  # 返回前10个活跃角色

    # ===== RAG检索 - 倒排索引优化 =====

    def _update_inverted_index(self, doc_id: str, content: str):
        """更新倒排索引"""
        with self._lock:
            keywords = self._extract_keywords(content)
            for kw in keywords:
                if kw not in self._inverted_index:
                    self._inverted_index[kw] = []
                if doc_id not in self._inverted_index[kw]:
                    self._inverted_index[kw].append(doc_id)
            # P0-1: 用独立写入计数器决定落盘时机（每 N 次写入落盘一次）
            self._index_write_count += 1
            if self._index_write_count % self._index_save_interval == 0:
                self._save_inverted_index()

    def retrieve_relevant(self, query: str, top_k: int = 5, current_chapter: Optional[int] = None) -> List[Dict]:
        """RAG检索：使用倒排索引快速查找

        使用倒排索引避免遍历所有chunks，支持百万级检索。
        `current_chapter` 是"当前写到第几章"的锚点（W5）：给了就按它算章节距离，
        不给就从评分表推断（见 `_resolve_anchor_chapter`）；两者都拿不到时该因子取中性值。
        """
        query_keywords = set(self._extract_keywords(query))
        if not query_keywords:
            return []
        anchor = self._resolve_anchor_chapter(current_chapter)

        # 使用倒排索引快速找到候选文档（加锁读取共享索引）
        with self._lock:
            candidate_ids = set()
            for kw in query_keywords:
                if kw in self._inverted_index:
                    candidate_ids.update(self._inverted_index[kw])

        # 如果没有索引，降级为遍历章节摘要
        if not candidate_ids:
            return self._fallback_search(query_keywords, top_k, current_chapter=anchor)

        # P1-2: 限制候选规模，避免超长命中集导致大量文件读盘
        if len(candidate_ids) > 300:
            candidate_ids = list(candidate_ids)[:300]

        # P1-2: 单次调用内缓存已读取的文档内容
        doc_cache: Dict[str, str] = {}

        # 计算候选文档的相关性
        scored = []
        for doc_id in candidate_ids:
            content = doc_cache.get(doc_id)
            if content is None:
                content = self._get_document_content(doc_id)
                doc_cache[doc_id] = content
            if content:
                # P1-4: 从 _scores 回填 created_at / importance，恢复 freshness/importance 权重
                meta = self._scores.get(doc_id, {})
                chunk = {
                    "id": doc_id,
                    "content": content,
                    "created_at": meta.get("created_at", ""),
                    "importance": meta.get("importance", 5),
                }
                score = self._calculate_relevance(chunk, query_keywords, anchor)
                if score > 0:
                    scored.append({**chunk, "relevance": score})

        scored.sort(key=lambda x: x["relevance"], reverse=True)
        top = scored[:top_k]

        # P1-5: 引用计数在内存累加，按阈值批量落盘（见 _increment_reference）
        for chunk in top:
            self._increment_reference(chunk.get("id", ""))

        return top

    def _fallback_search(self, query_keywords: set, top_k: int, current_chapter: Optional[int] = None) -> List[Dict]:
        """降级搜索：遍历最近的章节摘要（P1-3: 仅扫摘要、限制数量）"""
        scored = []
        anchor = self._resolve_anchor_chapter(current_chapter)
        chapters = sorted(self.chapters_dir.glob("chapter_*.txt"), reverse=True)
        for ch_file in chapters[:100]:  # 只搜索最近100章摘要（摘要文件，非全文）
            try:
                content = ch_file.read_text(encoding="utf-8")
                doc_id = ch_file.stem
                meta = self._scores.get(doc_id, {})
                chunk = {
                    "id": doc_id,
                    "content": content,
                    "created_at": meta.get("created_at", ""),
                    "importance": meta.get("importance", 5),
                }
                score = self._calculate_relevance(chunk, query_keywords, anchor)
                if score > 0:
                    scored.append({**chunk, "relevance": score})
            except Exception as e:
                logger.debug(f"跳过章节文件 {ch_file.name}: {e}")

        scored.sort(key=lambda x: x["relevance"], reverse=True)
        return scored[:top_k]

    def _get_document_content(self, doc_id: str) -> str:
        """获取文档内容（支持不同类型的文档）"""
        # 章节摘要
        if doc_id.startswith("chapter_"):
            # 支持 chapter_1 和 chapter_00001 两种格式
            file = self.chapters_dir / f"{doc_id}.txt"
            if not file.exists():
                # 尝试补零格式
                try:
                    num = int(doc_id.split("_", 1)[1])
                    file = self.chapters_dir / f"chapter_{num:05d}.txt"
                except (ValueError, IndexError) as _silent_e:
                    logger.debug(f"[memory_manager] 捕获异常: {_silent_e}")
            if file.exists():
                return file.read_text(encoding="utf-8")
        # 卷级摘要
        elif doc_id.startswith("volume_"):
            file = self.volumes_dir / f"{doc_id}.txt"
            if file.exists():
                return file.read_text(encoding="utf-8")
        # 弧线摘要
        elif doc_id.startswith("arc_"):
            file = self.arcs_dir / f"{doc_id}.json"
            if file.exists():
                data = json.loads(file.read_text(encoding="utf-8"))
                return data.get("summary", "")
        return ""

    @staticmethod
    def _chapter_number_of(doc_id: str) -> int:
        """从 `chapter_00012` / `ch_12` 这类文档 id 里取出章号；取不到返回 0。"""
        if not doc_id:
            return 0
        match = _CHAPTER_ID_RE.match(doc_id)
        return int(match.group(1)) if match else 0

    def _latest_chapter_number(self) -> int:
        """当前已写到第几章：取评分表里出现过的最大章号（没有记录返回 0）。

        `save_chapter` 每保存一章都会给 `chapter_<num>` 记一次引用，所以评分表
        天然带了一份"写到哪儿了"的进度；只读内存字典，不扫盘。
        """
        latest = 0
        for doc_id in self._scores:
            chapter = self._chapter_number_of(str(doc_id))
            if chapter > latest:
                latest = chapter
        return latest

    def _resolve_anchor_chapter(self, current_chapter: Optional[int]) -> int:
        """确定"当前写作章"锚点：调用方给了合法章号就用它，否则从评分表推断（0=未知）。"""
        if isinstance(current_chapter, int) and not isinstance(current_chapter, bool) and current_chapter > 0:
            return current_chapter
        return self._latest_chapter_number()

    @staticmethod
    def _keyword_overlap_score(overlap: set, query_keywords: set) -> float:
        """按词长加权的查询覆盖率（0~1）。

        `_extract_keywords` 产出 2~4 字 n-gram：命中「封印之剑」比命中「雨夜」
        更有说服力，所以按 `min(len, 4)` 加权再求覆盖率；旧实现等权计数，
        一个 4 字短语和它的 2 字切片得分相同，长词被稀释。
        """
        if not query_keywords:
            return 0.0
        total_weight = sum(min(max(len(str(kw)), 1), 4) for kw in query_keywords)
        hit_weight = sum(min(max(len(str(kw)), 1), 4) for kw in overlap)
        return hit_weight / total_weight

    def _chapter_proximity_score(self, doc_id: Any, anchor: int) -> float:
        """章节距离得分：与锚点章的章距越近越高（0.5 = 章号/锚点未知的中性值）。

        章距取绝对值：重新生成早期章节时锚点会小于后面已写好的章，
        对称距离才能让"离这一章最近的摘要"排前面，而不是把未来章节全算成 1.0。
        """
        chapter = self._chapter_number_of(doc_id if isinstance(doc_id, str) else "")
        if chapter <= 0 or anchor <= 0:
            return 0.5
        gap = abs(anchor - chapter)
        return _clamp_unit(2 ** (-gap / self.CHAPTER_DECAY_HALF_LIFE))

    def _calculate_relevance(self, chunk: Dict, query_keywords: set, current_chapter: int = 0) -> float:
        """计算记忆块与查询的相关性分数（0~1）。

        W5：五个因子按 `RELEVANCE_WEIGHTS` 线性组合（权重和 = 1）：
        keyword（按词长加权的查询覆盖）/ chapter（章节距离衰减）/ importance /
        freshness（7 天半衰期）/ ref（`refs/(refs+5)` 双曲饱和）。
        每个因子都对脏字段做了防御，任何一项缺失或类型不对只影响它自己。
        `current_chapter` 为 0 表示锚点未知，章节因子取中性值 0.5。
        """
        content = chunk.get("content", "")
        content_keywords = set(self._extract_keywords(content if isinstance(content, str) else ""))

        overlap = query_keywords & content_keywords
        keyword_score = self._keyword_overlap_score(overlap, query_keywords)

        importance = _clamp_unit(_as_number(chunk.get("importance", 5), default=5.0) / 10.0)
        freshness = _clamp_unit(self._calc_freshness(chunk.get("created_at", "")))
        doc_id = chunk.get("id", "")
        chapter_score = self._chapter_proximity_score(doc_id, current_chapter)

        meta = self._scores.get(doc_id if isinstance(doc_id, str) else "", {})
        ref_count = max(_as_number(meta.get("references", 0), default=0.0) if isinstance(meta, Mapping) else 0.0, 0.0)
        ref_score = ref_count / (ref_count + self.REF_HALF_POINT)

        weights = self.RELEVANCE_WEIGHTS
        total = (
            keyword_score * weights["keyword"]
            + chapter_score * weights["chapter"]
            + importance * weights["importance"]
            + freshness * weights["freshness"]
            + ref_score * weights["ref"]
        )
        return round(_clamp_unit(total), 4)

    def _calc_freshness(self, created_at: str) -> float:
        """计算新鲜度得分（指数衰减，7 天半衰期，结果钳到 0~1）。

        时钟回拨或未来时间戳会让 `days_ago` 变负，旧实现 `2 ** (-days/7)` 因此大于 1，
        把"还没发生的时间"算得比刚写的还新鲜；这里把负天数按 0 处理并钳到 1。
        """
        if not created_at:
            return 0.5
        try:
            created = datetime.fromisoformat(created_at)
            days_ago = max((datetime.now() - created).days, 0)
        except (ValueError, TypeError):
            return 0.5
        return _clamp_unit(2 ** (-days_ago / 7))

    # ===== 记忆块（Chunks）分页管理 =====

    def _get_chunks_page(self, page: int, page_size: int = 100) -> List[Dict]:
        """获取指定页的chunks（分页加载）"""
        page_file = self.chunks_dir / f"page_{page:04d}.json"
        if page_file.exists():
            try:
                return json.loads(page_file.read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError) as _silent_e:
                logger.debug(f"[memory_manager] 捕获异常: {_silent_e}")
        return []

    def _save_chunks_page(self, page: int, chunks: List[Dict]):
        """保存指定页的chunks"""
        page_file = self.chunks_dir / f"page_{page:04d}.json"
        atomic_write_json(page_file, chunks, indent=1)

    def _get_total_chunk_count(self) -> int:
        """获取chunks总数"""
        pages = list(self.chunks_dir.glob("page_*.json"))
        if not pages:
            return 0
        last_page = sorted(pages)[-1]
        try:
            chunks = json.loads(last_page.read_text(encoding="utf-8"))
            return (len(pages) - 1) * 100 + len(chunks)
        except (FileNotFoundError, ValueError):
            return 0

    def add_chunk(
        self, chunk_type: str, content: str, importance: int = 5, tags: List[str] = None, related_to: List[str] = None
    ):
        """添加记忆块（分页存储，P1-6: 读改写加锁 + 维护页索引）"""
        with self._lock:
            # 去重检查（只检查最近几页）
            existing = self._find_similar_chunk(content)
            if existing:
                self._merge_chunk(existing["id"], content, tags)
                return existing["id"]

            chunk = {
                "id": f"{chunk_type}_{int(time.time() * 1000)}",
                "type": chunk_type,
                "content": content,
                "importance": importance,
                "tags": tags or [],
                "related_to": related_to or [],
                "created_at": datetime.now().isoformat(),
                "references": 0,
            }

            # 找到当前页
            total = self._get_total_chunk_count()
            current_page = total // 100
            page_chunks = self._get_chunks_page(current_page)
            page_chunks.append(chunk)
            self._save_chunks_page(current_page, page_chunks)

            # 维护 id -> page 内存索引
            if self._chunk_index_built:
                self._chunk_page_index[chunk["id"]] = current_page

            # 更新倒排索引
            self._update_inverted_index(chunk["id"], content)
            self._update_score(chunk["id"], chunk_type, importance)

            return chunk["id"]

    def _ensure_chunk_index(self):
        """P1-6: 构建并缓存 chunk_id -> page 的内存索引（一次扫描）"""
        if self._chunk_index_built:
            return
        for page_file in sorted(self.chunks_dir.glob("page_*.json")):
            try:
                page_num = int(page_file.stem.split("_")[1])
            except (ValueError, IndexError):
                continue
            try:
                for chunk in json.loads(page_file.read_text(encoding="utf-8")):
                    self._chunk_page_index[chunk.get("id", "")] = page_num
            except (FileNotFoundError, json.JSONDecodeError):
                continue
        self._chunk_index_built = True

    def _find_similar_chunk(self, content: str, threshold: float = 0.7) -> Optional[Dict]:
        """查找相似的记忆块（只检查最近几页）"""
        content_keywords = set(self._extract_keywords(content))
        if not content_keywords:
            return None

        # 只检查最近3页（300个chunks）
        total = self._get_total_chunk_count()
        max_page = total // 100
        for page in range(max(0, max_page - 2), max_page + 1):
            for chunk in self._get_chunks_page(page):
                chunk_keywords = set(self._extract_keywords(chunk.get("content", "")))
                if not chunk_keywords:
                    continue
                overlap = len(content_keywords & chunk_keywords)
                similarity = overlap / max(min(len(content_keywords), len(chunk_keywords)), 1)
                if similarity > threshold:
                    return chunk
        return None

    def _merge_chunk(self, chunk_id: str, new_content: str, new_tags: List[str] = None):
        """合并记忆块（P1-6: 优先用 id->page 索引，回退时才全量扫描）"""
        with self._lock:
            self._ensure_chunk_index()
            page = self._chunk_page_index.get(chunk_id)
            if page is not None:
                pages_to_try = [page]
            else:
                total = self._get_total_chunk_count()
                pages_to_try = list(range(total // 100 + 1))

            for p in pages_to_try:
                page_chunks = self._get_chunks_page(p)
                for chunk in page_chunks:
                    if chunk["id"] == chunk_id:
                        if new_content not in chunk["content"]:
                            chunk["content"] += f"\n\n[更新]\n{new_content}"
                        if new_tags:
                            chunk["tags"] = list(set(chunk.get("tags", []) + new_tags))
                        chunk["updated_at"] = datetime.now().isoformat()
                        self._save_chunks_page(p, page_chunks)
                        return
            self._save_inverted_index()

    # ===== 事件时间线（分页存储）=====

    def _get_timeline_page(self, chapter_num: int) -> int:
        """章节号转时间线页码（每100章一页）"""
        return (chapter_num - 1) // 100

    def add_event(
        self,
        chapter_num: int,
        event: str,
        event_type: str = "story",
        characters_involved: List[str] = None,
        location: str = "",
        story_time: str = "",
        arc: str = "",
        source: str = "auto",
        confidence: str = "high",
    ):
        """添加事件到时间线（分页存储）。

        v3 P4b 新增 5 个**可选**字段（`location` 地点 / `story_time` 故事内时间 /
        `arc` 所属弧线 / `source` auto|manual / `confidence` high|low）：
        原实现只有 `chapter + event + type + characters + timestamp`，
        时间线面板要显示"在哪、什么时候"就无从取。全部带默认值 ⇒
        既有调用点（`novel_agent` / `chapter_ui` 等）无需改动，老数据也照常可读。
        """
        page = self._get_timeline_page(chapter_num)
        page_file = self.timeline_dir / f"timeline_{page:03d}.json"

        events = []
        if page_file.exists():
            try:
                events = json.loads(page_file.read_text(encoding="utf-8"))
                if not isinstance(events, list):
                    # 内容不是列表同样是"读不出来"，按损坏处理（见下方说明）
                    raise ValueError(f"分页内容不是列表：{type(events).__name__}")
            except (OSError, json.JSONDecodeError, ValueError) as _silent_e:
                # 🔴 **读失败绝不能当成"这一页是空的"**。
                # 旧实现这里只记 debug，然后照常用 `events = []` 往下走 ——
                # 于是紧接着的 `atomic_write_json(page_file, events)` 会把
                # 一整页历史事件**覆盖成只剩新加的这一条**。
                # 分页损坏（磁盘错误、手工编辑出错、进程被杀在写一半）本来就
                # 是可诊断的问题，但被这一覆盖后，数据就真的没了。
                # 现在的判据：读不出来就不写，让原文件留在磁盘上可人工修复，
                # 并把原因记成 warning（debug 级别在这个场景太轻）。
                logger.warning(
                    f"[memory_manager] 时间线分页不可读，已跳过本次写入以保护现有事件: {page_file.name}: {_silent_e}"
                )
                return

        events.append(
            {
                "chapter": chapter_num,
                "event": event,
                "type": event_type,
                "characters": characters_involved or [],
                "timestamp": datetime.now().isoformat(),
                "location": location or "",
                "story_time": story_time or "",
                "arc": arc or "",
                "source": source or "auto",
                "confidence": confidence or "high",
            }
        )

        atomic_write_json(page_file, events, indent=1)

        # v3 P4 后：把事件里的角色登记为本章出场（轨迹数据的唯一采集点，见 _record_character_activity）
        if characters_involved:
            self._record_character_activity(characters_involved, chapter_num)

        # v3 P4：时间线面板据此增量追加（见 app/ui/panels/timeline_panel.py）
        self._emit(
            TOPIC_TIMELINE_CHANGED,
            {
                "novel_dir": str(self.novel_dir),
                "chapter": chapter_num,
                "event": event,
                "type": event_type,
                "characters": list(characters_involved or []),
                "page_file": str(page_file),
            },
        )

    def annotate_event(self, chapter_num: int, event: str, **fields) -> bool:
        """给既有事件补写人工字段（地点 / 故事内时间 / 弧线 / 置信度）。

        为什么要单独一个方法而不是让面板直接改 JSON：
        分页文件是 `add_event` 在锁内读-改-写的对象，面板裸写会与它竞争
        （后者覆盖前者，丢事件）。这里复用同一把锁与同一个原子写
        （`storage.atomic_write_json`）。

        Returns:
            True 表示确实改了至少一个字段；False 表示没找到该事件、
            或没有合法字段可写（调用方据此提示，而不是假装成功）。
        """
        allowed = {"location", "story_time", "arc", "source", "confidence"}
        changes = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not changes:
            return False

        page = self._get_timeline_page(chapter_num)
        page_file = self.timeline_dir / f"timeline_{page:03d}.json"

        with self._lock:
            if not page_file.exists():
                return False
            try:
                events = json.loads(page_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as _silent_e:
                logger.warning(f"[memory_manager] 标注事件失败（分页不可读）: {_silent_e}")
                return False
            if not isinstance(events, list):
                return False

            hit = False
            record_type = "story"
            for record in events:
                if not isinstance(record, dict):
                    continue
                if int(record.get("chapter", -1) or -1) != int(chapter_num):
                    continue
                if str(record.get("event", "")) != str(event):
                    continue
                record_type = str(record.get("type", "story") or "story")
                for key, value in changes.items():
                    if record.get(key) != value:
                        record[key] = value
                        hit = True
            if not hit:
                return False

            atomic_write_json(page_file, events, indent=1)

        self._emit(
            TOPIC_TIMELINE_CHANGED,
            {
                "novel_dir": str(self.novel_dir),
                "chapter": chapter_num,
                "event": event,
                # 这里必须是事件**自身**的类型：先前误填成 `changes.get("arc", "")`，
                # 于是订阅方看到"type=第一卷"这种非类型值（面板只是刷新，但载荷语义是错的）。
                "type": record_type,
                "characters": [],
                "page_file": str(page_file),
                "annotated": sorted(changes),
            },
        )
        return True

    def get_timeline(self, from_chapter: int = 0, to_chapter: int = None) -> List[Dict]:
        """获取时间线（按范围加载）"""
        if to_chapter is None:
            to_chapter = from_chapter + 200 if from_chapter > 0 else 999999

        all_events = []
        start_page = self._get_timeline_page(from_chapter)
        end_page = self._get_timeline_page(to_chapter)

        for page in range(start_page, end_page + 1):
            page_file = self.timeline_dir / f"timeline_{page:03d}.json"
            if page_file.exists():
                try:
                    events = json.loads(page_file.read_text(encoding="utf-8"))
                    for e in events:
                        ch = e.get("chapter", 0)
                        if from_chapter <= ch <= to_chapter:
                            all_events.append(e)
                except (FileNotFoundError, json.JSONDecodeError) as _silent_e:
                    logger.debug(f"[memory_manager] 捕获异常: {_silent_e}")

        return sorted(all_events, key=lambda e: (e.get("chapter", 0), e.get("timestamp", "")))

    # ===== 角色档案和关系图 =====

    def save_characters(self, characters: dict, allow_empty: bool = False, force: bool = False):
        """保存角色档案：原子写 + `.bak` 轮转 + **非空守卫**。

        为什么要守卫：角色名是小说内容资产（当前数据量 286 个）。此前
        `save_characters` 是"直接覆盖"，任何调用方只要先读到 `{}`（文件损坏、
        竞态、或只拿到新生成的一批角色）就会把整库角色清掉；实测
        `app/novel_agent.py` 的角色生成流程正是以"新批次"整体覆盖
        （见 docs/OPTIMIZATION_ROUND2.md R1/R3）。

        因此：新集合为空而磁盘上仍有角色时**拒绝写入并抛错**；确实需要清空
        的调用方必须显式传 `allow_empty=True`。若磁盘文件已损坏、内容不可确认，
        则先把损坏文件留档为 `characters.corrupt-<时间戳>.json`，再拒绝写入，
        避免灭失。

        另有一道"降级读之后禁止盲写"的闸门（V1/V4）：只要本进程发生过一次
        `get_characters()` 返回空字典的**降级读**（`_characters_corrupt=True`，
        即主文件与 `.bak` 都不可解析），后续任何写盘都是"基于不完整认知的覆盖"。
        此时即使待写集合非空也拒绝（如 `_auto_detect_characters` 只拿到新识别
        的一批、或 `mutate_characters` 在空底座上只加了 1 个角色），必须先留档
        损坏文件；确需继续的调用方显式传 `force=True`。

        Args:
            allow_empty: 允许以空集合覆盖（"清空角色库"这一显式意图）。
            force: 跳过"降级读之后的盲写"闸门（仍会先留档损坏文件）。
        """
        characters = characters or {}

        # --- 闸门 1：降级读之后禁止盲写（V1/V4）---
        # 注意：force=True 只跳过"拒绝"，**不跳过留档** —— 只要本进程发生过降级读，
        # 那份不可解析的旧文件就必须先落一份 `.corrupt-<时间戳>.json` 快照，
        # 否则一次 force 写入会把证据彻底覆盖掉（与本文档字符串的承诺一致）。
        if getattr(self, "_characters_corrupt", False):
            archived = self._archive_corrupt_characters()
            archived_name = archived.name if archived else "（留档失败）"
            if not force:
                msg = (
                    f"角色档案此前读取失败（主文件与备份均不可解析：{self.characters_file}），"
                    f"已留档为 {archived_name}；"
                    f"拒绝基于不完整的角色集合写入 {len(characters)} 个条目，"
                    "如确需继续请显式传 force=True"
                )
                logger.error(f"[memory_manager] {msg}")
                raise CharacterDataGuardError(msg)
            logger.warning(
                f"[memory_manager] 角色档案此前读取失败，已留档为 {archived_name}；"
                f"按 force=True 继续写入 {len(characters)} 个条目"
            )

        # --- 闸门 2：禁止空集合覆盖既有角色（R3）---
        if not characters and not allow_empty:
            existing, status = read_json_with_backup(self.characters_file, default=None)
            if status == STATUS_CORRUPT:
                archived = self._archive_corrupt_characters()
                msg = (
                    f"角色档案损坏、内容无法确认（{self.characters_file}），"
                    f"已留档为 {archived.name if archived else '（留档失败）'}；"
                    "拒绝以空集合覆盖，如确需重置请显式传 allow_empty=True"
                )
                logger.error(f"[memory_manager] {msg}")
                raise CharacterDataGuardError(msg)
            if isinstance(existing, dict) and existing:
                msg = (
                    f"拒绝以空集合覆盖 {len(existing)} 个既有角色（{self.characters_file}）；"
                    "如确需清空请显式传 allow_empty=True"
                )
                logger.error(f"[memory_manager] {msg}")
                raise CharacterDataGuardError(msg)

        atomic_write_json(self.characters_file, characters, backup=True)
        self._characters_corrupt = False

        # v3 P4：角色/传记/时间线面板据此刷新。
        # 只在写盘成功之后广播 —— 上面两道闸门抛错时不会走到这里，
        # 面板不会被"其实没写成功"的假事件叫醒。
        self._emit(
            TOPIC_CHARACTER_CHANGED,
            {
                "novel_dir": str(self.novel_dir),
                "count": len(characters),
                "file": str(self.characters_file),
            },
        )

    def _archive_corrupt_characters(self) -> Optional[Path]:
        """把无法解析的角色档案留档，供人工恢复；返回留档路径。

        同一秒内可能被连续调用（拒绝写盘 + 用户重试），因此带序号去重，
        确保每一次留档都独立成文件、不会覆盖上一份快照。
        """
        try:
            if not self.characters_file.exists():
                return None
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            base = f"{self.characters_file.stem}.corrupt-{stamp}"
            dst = self.characters_file.with_name(f"{base}.json")
            seq = 1
            while dst.exists():
                dst = self.characters_file.with_name(f"{base}_{seq}.json")
                seq += 1
            shutil.copy2(self.characters_file, dst)
            logger.warning(f"[memory_manager] 已留档损坏的角色档案: {dst.name}")
            return dst
        except OSError as e:
            logger.error(f"[memory_manager] 留档损坏角色档案失败: {e}")
            return None

    def get_characters(self, raise_on_corrupt: bool = False) -> dict:
        """读取角色档案；损坏时回退 `.bak`。

        读侧保持"降级不崩"（生成流程会在热路径上调用它），但会置
        `_characters_corrupt` 标记，使后续 `save_characters` 不会拿一个空结果
        去覆盖磁盘上的既有角色。需要感知损坏的调用方可传
        `raise_on_corrupt=True`。
        """
        data, status = read_json_with_backup(self.characters_file, default=None)

        if status == STATUS_CORRUPT:
            self._characters_corrupt = True
            msg = f"角色档案损坏且无可用备份: {self.characters_file}"
            logger.error(f"[memory_manager] {msg}")
            if raise_on_corrupt:
                raise CharacterDataCorruptError(msg)
            return {}

        if status == STATUS_BACKUP:
            self._characters_corrupt = False
            logger.warning(
                f"[memory_manager] {self.characters_file.name} 不可读，已回退 {self.characters_file.name}.bak"
            )

        return data if isinstance(data, dict) else {}

    def mutate_characters(self, mutator, allow_empty: bool = False) -> dict:
        """在锁内完成「读-改-写」，消除并发丢失更新。

        此前 `update_character` 与 `character_ui` 的传记流程都是"先读全量、
        改、再写全量"，窗口内其它线程（章节生成自动建角色）写入的结果会被
        静默覆盖（R4）。所有对角色集的增量修改都应走这里。

        Args:
            mutator: ``f(characters: dict) -> dict | None``；返回 None 表示
                     沿用就地修改后的 `characters`。
        """
        with self._lock:
            current = self.get_characters()
            updated = mutator(current)
            if updated is None:
                updated = current
            self.save_characters(updated, allow_empty=allow_empty)
            return updated

    def update_character(self, name: str, data: dict):
        """更新角色信息（锁内读-改-写），自动检测关系变化"""

        def _mutate(characters: dict):
            old_data = characters.get(name, {})
            if isinstance(old_data, dict) and isinstance(data, dict):
                merged = dict(old_data)
                merged.update(data)
                characters[name] = merged
            else:
                characters[name] = data

        self.mutate_characters(_mutate)

        # 检测关系变化并记录
        if "relationships" in data:
            for rel_name, rel_type in data["relationships"].items():
                self.add_event(
                    chapter_num=0,
                    event=f"角色关系更新: {name} ↔ {rel_name} ({rel_type})",
                    event_type="character",
                    characters_involved=[name, rel_name],
                )

    # ===== 记忆评分和衰减 =====

    def _update_score(self, item_id: str, item_type: str, importance: int = 5):
        """更新记忆评分（P1-5: 批量落盘）"""
        with self._lock:
            if item_id not in self._scores:
                self._scores[item_id] = {
                    "type": item_type,
                    "importance": importance,
                    "references": 0,
                    "created_at": datetime.now().isoformat(),
                }
            self._scores[item_id]["importance"] = max(self._scores[item_id].get("importance", 5), importance)
            self._mark_scores_dirty()

    def _increment_reference(self, item_id: str):
        """增加引用计数（P1-5: 内存累加，按阈值批量落盘）"""
        with self._lock:
            if item_id not in self._scores:
                self._scores[item_id] = {
                    "type": "unknown",
                    "importance": 5,
                    "references": 0,
                    "created_at": datetime.now().isoformat(),
                }
            self._scores[item_id]["references"] = self._scores[item_id].get("references", 0) + 1
            self._scores[item_id]["last_referenced"] = datetime.now().isoformat()
            self._mark_scores_dirty()

    def _mark_scores_dirty(self):
        """标记评分已变更；达到阈值时批量落盘（调用方需持锁）"""
        self._scores_dirty += 1
        if self._scores_dirty >= self._scores_save_threshold:
            self._save_scores()
            self._scores_dirty = 0

    def _save_scores(self):
        # ❗ 原子写：评分表是"哪些章节值得召回"的依据，
        # 裸 `open(..., "w")` 中途被杀会留下半截 JSON ⇒ 下次加载失败 ⇒
        # **整份检索评分静默清零**（表现为"记忆突然变笨了"）。
        # W5：与倒排索引同样"读盘合并后写回"（检索即强化产生的引用计数是单调计数器，
        # 合并时数字取较大值 ⇒ 不会把另一实例累计的引用次数抹小）。
        with _index_lock_for(self.scores_file):
            on_disk = read_index_json(self.scores_file)
            merged: Any = self._scores
            if isinstance(on_disk, dict):
                try:
                    merged = merge_index_maps(self._scores, on_disk)
                except Exception as exc:  # noqa: BLE001 - 合并失败退回本地版本
                    logger.debug(f"[memory_manager] 评分表合盘失败，按本地版本写回: {exc}")
                    merged = self._scores
            atomic_write_json(self.scores_file, merged, indent=2)
            if isinstance(merged, dict) and merged is not self._scores:
                self._scores = merged

    def _load_scores(self) -> dict:
        if self.scores_file.exists():
            try:
                with open(self.scores_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return data if isinstance(data, dict) else {}
            except (OSError, json.JSONDecodeError) as e:
                logger.warning(f"[memory_manager] 记忆评分读取失败: {e}")
        return {}

    # ===== 记忆健康检查 =====

    def health_check(self) -> Dict:
        """检查记忆系统的健康状况

        参考Supermemory的质量控制思路：
        1. 检测矛盾信息
        2. 检测衰减严重的记忆
        3. 检测孤立记忆（无关联）
        4. 统计记忆状态
        """
        total_chunks = self._get_total_chunk_count()
        total_chapters = len(list(self.chapters_dir.glob("chapter_*.txt")))
        total_volumes = len(list(self.volumes_dir.glob("volume_*.txt")))

        report = {
            "total_chunks": total_chunks,
            "total_chapters": total_chapters,
            "total_volumes": total_volumes,
            "total_characters": len(self.get_characters()),
            "total_arcs": len(list(self.arcs_dir.glob("arc_*.json"))),
            "stale_chunks": [],
            "orphan_chunks": [],
            "recommendations": [],
        }

        # 检测衰减（只检查最近几页）
        total = self._get_total_chunk_count()
        max_page = total // 100
        for page in range(max(0, max_page - 2), max_page + 1):
            for chunk in self._get_chunks_page(page):
                score = self._scores.get(chunk.get("id", ""), {})
                refs = score.get("references", 0)
                created = score.get("created_at", "")
                freshness = self._calc_freshness(created)
                if freshness < 0.2 and refs < 2:
                    report["stale_chunks"].append(
                        {
                            "id": chunk["id"],
                            "type": chunk.get("type", ""),
                            "freshness": round(freshness, 3),
                        }
                    )

        # 生成建议
        if report["stale_chunks"]:
            report["recommendations"].append(f"有 {len(report['stale_chunks'])} 条记忆已衰减")
        if total_chunks > 5000:
            report["recommendations"].append("记忆块超过5000个，建议归档旧章节记忆")
        if total_chapters > 100 and total_volumes == 0:
            report["recommendations"].append(f"已有{total_chapters}章但无卷级摘要，建议生成卷级摘要")

        return report

    # ===== 关键词提取和搜索 =====

    @staticmethod
    def _extract_keywords(text: str) -> List[str]:
        """提取关键词（简易分词）

        P1-1: 命中缓存直接返回，避免同一文本在 update_index / calculate_relevance /
        find_similar_chunk 中被重复分词；停用词为类常量，不再每次重建。
        """
        if not text:
            return []
        cached = MemoryManager._KW_CACHE.get(text)
        if cached is not None:
            return list(cached)

        stopwords = MemoryManager._STOPWORDS
        # 提取2-4字词组（优化版本：使用集合去重，减少内存分配）
        cleaned = []
        for c in text:
            if "\u4e00" <= c <= "\u9fff" or c.isalnum():
                cleaned.append(c)
            else:
                cleaned.append(" ")
        cleaned = "".join(cleaned)

        # 使用集合去重，避免重复计数
        seen = set()
        keywords = []
        text_len = len(cleaned)
        for i in range(text_len):
            for _n in (2, 3, 4):
                if i + _n <= text_len:
                    word = cleaned[i : i + _n]
                    if word not in stopwords and word not in seen and all("\u4e00" <= c <= "\u9fff" for c in word):
                        seen.add(word)
                        keywords.append(word)

        # 按出现位置排序（前面的更重要）
        result = keywords[:30]
        # 有界缓存：仅在文本长度可控时缓存，避免海量长文本占用内存
        if len(text) <= 4000:
            with MemoryManager._KW_CACHE_LOCK:
                if len(MemoryManager._KW_CACHE) >= MemoryManager._KW_CACHE_MAX:
                    MemoryManager._KW_CACHE.clear()
                MemoryManager._KW_CACHE[text] = tuple(result)
        return result

    def get_settings(self) -> dict:
        if self.settings_file.exists():
            with open(self.settings_file, "r", encoding="utf-8") as f:
                return json.load(f)
        return {}

    def save_settings(self, settings: dict):
        """保存世界观设定 - 同时保存JSON和Markdown两个版本"""
        # 保存JSON版本（给AI看）
        atomic_write_json(self.settings_file, settings, indent=2)

        # 保存Markdown版本（给用户看）
        md_file = self.settings_file.parent / "settings.md"
        try:
            atomic_write_text(md_file, "# 世界观设定\n\n" + self._format_settings_md(settings))
        except OSError as e:
            logger.warning(f"[memory_manager] 保存世界观 Markdown 版本失败: {e}")

    def get_meta(self, key: str = None, default=None):
        """获取小说元数据"""
        meta_file = self.novel_dir / "meta.json"
        if meta_file.exists():
            try:
                with open(meta_file, "r", encoding="utf-8") as f:
                    meta = json.load(f)
            except (OSError, json.JSONDecodeError) as e:
                logger.warning(f"[memory_manager] meta.json 读取失败，按空元数据处理: {e}")
                meta = {}
            if key:
                return meta.get(key, default)
            return meta
        return default if key else {}

    def set_meta(self, key: str, value):
        """设置小说元数据字段（原子写：旧实现直接 open('w') 会在写入中途崩溃时留下截断文件）"""
        meta_file = self.novel_dir / "meta.json"
        meta = {}
        if meta_file.exists():
            try:
                with open(meta_file, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    meta = loaded
            except (OSError, json.JSONDecodeError) as e:
                logger.warning(f"[memory_manager] meta.json 损坏，重建: {e}")
        meta[key] = value
        atomic_write_json(meta_file, meta, indent=2)

    def _format_settings_md(self, settings: dict, level: int = 0) -> str:
        """将settings字典格式化为Markdown

        R21：入参**不再假定一定是 dict**。本函数是 `save_settings` 的最后一跳，
        一旦这里抛异常，整个世界观保存都会失败（JSON 已写、Markdown 没写，
        用户看到的是"保存了一半"）。而"AI 返回顶层数组"是可复现的输入
        （`parse_json_response` 期望 dict 时也会返回 list）。
        调用点已加守卫，这里再做一层兜底，非 dict 直接给出可读提示而不是崩。
        """
        if not isinstance(settings, dict):
            return f"（无法格式化为 Markdown：期望字典，实际收到 {type(settings).__name__}）\n"
        lines = []
        for key, value in settings.items():
            if isinstance(value, dict):
                lines.append(f"{'#' * (level + 2)} {key}\n")
                lines.append(self._format_settings_md(value, level + 1))
            elif isinstance(value, list):
                lines.append(f"**{key}:**\n")
                for item in value:
                    if isinstance(item, dict):
                        for k, v in item.items():
                            lines.append(f"- **{k}:** {v}")
                    else:
                        lines.append(f"- {item}")
                lines.append("")
            else:
                lines.append(f"**{key}:** {value}\n")
        return "\n".join(lines)

    def update_index(self, chapter_num: int, keywords: List[str]):
        index = self._load_index()
        index[str(chapter_num)] = keywords
        # ❗ 原子写：关键词索引损坏 ⇒ `search_by_keyword` 全面失效，
        # 而它是"按关键词召回历史章节"的唯一入口。
        atomic_write_json(self.index_file, index, indent=2)

    def search_by_keyword(self, keyword: str) -> List[int]:
        index = self._load_index()
        results = []
        for ch_num, keywords in index.items():
            if keyword in keywords:
                results.append(int(ch_num))
        return sorted(results)

    def _load_index(self) -> dict:
        if self.index_file.exists():
            try:
                with open(self.index_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return data if isinstance(data, dict) else {}
            except (OSError, json.JSONDecodeError) as e:
                logger.warning(f"[memory_manager] 章节关键词索引读取失败: {e}")
        return {}

    # ===== 智能上下文构建 =====

    def build_smart_context(self, chapter_num: int, query: str = "", max_items: int = 10) -> str:
        """智能构建上下文 - 核心RAG方法

        优先级排序：
        1. 当前查询相关的记忆块（RAG检索）
        2. 最近章节的事件时间线
        3. 高频引用的角色信息
        4. 世界观设定
        """
        parts = []

        # 1. RAG检索相关记忆
        if query:
            relevant = self.retrieve_relevant(query, top_k=5)
            if relevant:
                items = []
                for r in relevant:
                    items.append(
                        f"[{r.get('type', '')}|相关性{r.get('relevance', 0):.2f}] {r.get('content', '')[:200]}"
                    )
                parts.append("【相关记忆】\n" + "\n\n".join(items))

        # 2. 最近时间线事件（使用分页加载）
        recent_events = self.get_timeline(from_chapter=max(1, chapter_num - 5), to_chapter=chapter_num)
        if recent_events:
            event_lines = []
            for e in recent_events[-10:]:
                event_lines.append(f"第{e.get('chapter', 0)}章: {e.get('event', '')}")
            parts.append("【故事时间线（最近）】\n" + "\n".join(event_lines))

        # 3. 活跃角色（按活跃度排序）
        characters = self.get_characters()
        if characters:
            active_names = self.get_active_characters(chapter_num, window=50)
            char_lines = []
            for name in active_names[:5]:
                if name in characters:
                    info = characters[name]
                    if isinstance(info, dict):
                        char_lines.append(f"- {name}: {info.get('personality', '')[:50]}")
                    else:
                        char_lines.append(f"- {name}: {str(info)[:50]}")
            if not char_lines:
                # 降级到引用次数排序
                for name, info in list(characters.items())[:5]:
                    if isinstance(info, dict):
                        char_lines.append(f"- {name}: {info.get('personality', '')[:50]}")
                    else:
                        char_lines.append(f"- {name}: {str(info)[:50]}")
            if char_lines:
                parts.append("【活跃角色】\n" + "\n".join(char_lines))

        # 4. 世界观
        settings = self.get_settings()
        if settings:
            settings_text = json.dumps(settings, ensure_ascii=False, indent=2)[:500]
            parts.append(f"【世界观】\n{settings_text}")

        return "\n\n---\n\n".join(parts)
