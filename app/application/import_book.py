"""旧书导入用例：抽取 → 校验 → 待审回执 → 逐条批准 → 入库。

## 流程（每一步都有闸门）

| 步 | 做什么 | 闸门 |
|---|---|---|
| 1 | `read_source_text` 读文件（txt / md 直读；docx / epub / pdf 复用 `ReadingManager.read_book`） | 不存在 / 不支持的后缀 / 过大 / 空内容 ⇒ 直接失败 |
| 2 | `build_extraction_messages` 让 AI 按约定的 JSON 结构抽取角色 / 世界观 / 时间线 | — |
| 3 | `parse_extraction` → `validate_extraction` | **不合 schema 就带错误重试一次**；仍不过 ⇒ 失败，**不写盘** |
| 4 | `build_receipt` 生成 `pending_import.json` | 同名且内容不同 ⇒ 标 `conflict`（旧值 / 新值并列），**不改已有数据** |
| 5 | `ImportBook.approve(item_id, choice=...)` 逐条批准 | 冲突未选 `new` / `old` ⇒ 拒绝写入并回报；`reject` ⇒ 只改状态、绝不写库；重复批准 ⇒ 幂等返回 |

## 为什么「先落回执、再人工批准」

旧书导入的抽取结果**是模型猜的**：猜错的名字写进角色库、猜错的事件写进时间线，
会污染之后所有章节的上下文。所以抽取结果一律先进待审文件（每条都带原文片段
`snippet` 供核对），人点了批准才真正写 `memory/characters.json` /
`settings.json` / `timeline/`。

这借鉴了 Notter 的两条流程模式：
- **Review Receipt（人审闸门）**：机器产出先进「待批回执」，人批准才生效；
- **Merge Engine（冲突并列）**：同键不同值时把「旧值 / 新值」都摆出来让人选。
  **首版不做模糊匹配自动合并** —— 只做同名冲突标记，宁可多问一次也不猜。

## 写入走哪条路

- 角色：`MemoryManager.mutate_characters`（锁内读-改-写 + 防丢失闸门）
- 世界观：`MemoryManager.save_settings`（同时落 `settings.md`）
- 时间线：`MemoryManager.add_event`（分页存储 + 角色活跃度采集）
- 回执本身：`storage.atomic_write_json`（写半截不会留下坏 JSON）

## 幂等

- 已批准 / 已拒绝的条目再点一次 ⇒ 只回报状态，**不重复写**（时间线不会多出事件）；
- 与库中完全一致的条目（`duplicate`）⇒ 批准也不写，只标「已存在相同内容」；
- 回执按条目 `id` 定位，持久化在作品目录的 `pending_import.json`。
"""

from __future__ import annotations

import copy
import stat
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from loguru import logger

from app.parsing import parse_json_response
from app.storage import atomic_write_json, read_json_with_backup

__all__ = [
    "DECISION_NEW",
    "DECISION_OLD",
    "EXTRACTION_SYSTEM",
    "KIND_CHARACTER",
    "KIND_LABELS",
    "KIND_TIMELINE",
    "KIND_WORLD",
    "KINDS",
    "MAX_EXTRACT_CHARS",
    "MAX_EXTRACT_TOKENS",
    "MAX_SOURCE_BYTES",
    "PENDING_FILENAME",
    "RECEIPT_VERSION",
    "STATUS_APPROVED",
    "STATUS_LABELS",
    "STATUS_PENDING",
    "STATUS_REJECTED",
    "SUPPORTED_EXTENSIONS",
    "ImportBook",
    "build_extraction_messages",
    "build_receipt",
    "extract_items",
    "find_item",
    "item_counts",
    "load_receipt",
    "parse_extraction",
    "pending_path",
    "probe_existing",
    "read_source_text",
    "retry_messages",
    "validate_extraction",
]

# ====================================================================== 常量

#: 待审回执的固定文件名（作品目录下）
PENDING_FILENAME = "pending_import.json"
RECEIPT_VERSION = 1

#: 单个源文件的大小上限 —— 防误选巨型文件把内存吃满（抽取本来也只取前一段）
MAX_SOURCE_BYTES = 20 * 1024 * 1024
#: 送进模型的正文字数上限（超出部分截断，并在回执 `source.truncated` 里如实标注）
MAX_EXTRACT_CHARS = 12000
#: 抽取请求的输出上限（三类条目加起来通常远小于此）
MAX_EXTRACT_TOKENS = 6000

KIND_CHARACTER = "character"
KIND_WORLD = "world"
KIND_TIMELINE = "timeline"
KINDS = (KIND_CHARACTER, KIND_WORLD, KIND_TIMELINE)
KIND_LABELS = {KIND_CHARACTER: "角色", KIND_WORLD: "世界观", KIND_TIMELINE: "时间线"}

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_LABELS = {STATUS_PENDING: "待审", STATUS_APPROVED: "已批准", STATUS_REJECTED: "已拒绝"}

#: 冲突时的两种选择（对应「采用新值」/「保留旧值」）
DECISION_NEW = "new"
DECISION_OLD = "old"

SUPPORTED_TEXT_EXTENSIONS = (".txt", ".md", ".markdown")
SUPPORTED_EXTENSIONS = SUPPORTED_TEXT_EXTENSIONS + (".docx", ".epub", ".pdf")

#: AI 输出顶层键 → 条目类型（顺序即回执里的分组顺序）
_TOP_KEYS: dict[str, str] = {"characters": KIND_CHARACTER, "world": KIND_WORLD, "timeline": KIND_TIMELINE}

#: `snippet`（原文片段）在回执里的长度上限 —— 够核对即可，不抄整段原文
_SNIPPET_LIMIT = 200

#: 探针用的「键不存在」哨兵（与 JSON 里的 `null` 区分开）
_MISSING = object()


def _now() -> str:
    return datetime.now().isoformat()


# ====================================================================== 读源文件


def _decode_bytes(raw: bytes) -> str:
    """按常见中文编码依次尝试解码；都失败才带替换字符兜底。"""
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _read_via_reading_manager(path: Path) -> str:
    """docx / epub / pdf 复用 `ReadingManager.read_book` 的读取能力。

    用 `ReadingManager.__new__` 绕开 `__init__`：后者会 `mkdir` 用户书库目录
    （`config.config_dir / books`），而 `read_book` 本身**不依赖任何实例状态**
    （只看后缀 + 模块级可选依赖）—— 只为读一个文件就在用户目录建目录不合适。
    """
    from app.reading_manager import ReadingManager

    reader = ReadingManager.__new__(ReadingManager)
    return reader.read_book(str(path)) or ""


def read_source_text(path: Any, *, max_chars: Optional[int] = None) -> dict:
    """读取待导入的旧书正文。

    返回 `{"ok", "text", "title", "chars", "source_chars", "truncated", "error"}`：
    - `title` 固定取文件名（去后缀），调用方可覆盖；
    - `chars` 是真正送进模型的正文字数，`source_chars` 是文件全文长度；
    - `max_chars=None` 用 `MAX_EXTRACT_CHARS`；显式传 `<= 0` 表示不截断。
    失败时 `ok=False`、`error` 给出人话原因，其它字段为空。
    """
    result: dict[str, Any] = {
        "ok": False,
        "text": "",
        "title": "",
        "chars": 0,
        "source_chars": 0,
        "truncated": False,
        "error": "",
    }
    try:
        file_path = Path(str(path))
    except (TypeError, ValueError):
        result["error"] = "文件路径无效"
        return result
    result["title"] = file_path.stem

    try:
        info = file_path.stat()
    except FileNotFoundError:
        result["error"] = f"找不到文件：{file_path}"
        return result
    except OSError as exc:
        result["error"] = f"读取文件信息失败：{exc}"
        return result
    if not stat.S_ISREG(info.st_mode):
        result["error"] = f"不是文件：{file_path}"
        return result

    suffix = file_path.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        result["error"] = f"不支持的文件类型：{suffix or '（无后缀）'}（支持 {' / '.join(SUPPORTED_EXTENSIONS)}）"
        return result

    size = info.st_size
    if size > MAX_SOURCE_BYTES:
        result["error"] = f"文件过大（{size} 字节 > 上限 {MAX_SOURCE_BYTES} 字节）"
        return result
    if size == 0:
        result["error"] = "文件内容为空"
        return result

    try:
        if suffix in SUPPORTED_TEXT_EXTENSIONS:
            text = _decode_bytes(file_path.read_bytes())
        else:
            text = _read_via_reading_manager(file_path)
    except OSError as exc:
        result["error"] = f"读取文件失败：{exc}"
        return result

    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        result["error"] = "读不到正文（文件为空，或该格式缺少可选依赖）"
        return result

    source_chars = len(text)
    limit = MAX_EXTRACT_CHARS if max_chars is None else int(max_chars)
    truncated = limit > 0 and source_chars > limit
    if truncated:
        text = text[:limit]

    result.update(ok=True, text=text, chars=len(text), source_chars=source_chars, truncated=truncated)
    return result


# ====================================================================== 提示词与 schema


#: 抽取用的系统提示词 —— 约定即 schema（`validate_extraction` 严格按它校验）。
EXTRACTION_SYSTEM = """你是严谨的小说资料整理员。要从给定的旧书正文里抽取三类结构化资料，供作者核对后录入写作系统。

只输出一个 JSON 对象，不要解释文字、不要 Markdown 代码围栏。结构如下：

{
  "characters": [
    {"name": "角色名", "value": {"gender": "男/女/未知", "age": 25, "personality": "性格", "background": "背景"}, "snippet": "支撑这个人物的原文片段"}
  ],
  "world": [
    {"name": "设定项名称（如地理 / 势力 / 修炼体系）", "value": {"概述": "..."}, "snippet": "支撑这个设定的原文片段"}
  ],
  "timeline": [
    {"name": "事件的一句话描述", "value": {"chapter": 1, "characters": ["角色名"], "location": "地点", "story_time": "故事内时间"}, "snippet": "支撑这件事的原文片段"}
  ]
}

硬性要求：
- 三个键都可省略，但至少给出其中一个数组；确实没有内容就给空数组 []
- name 不能为空；characters 的 value 必须是非空对象；world 的 value 可以是对象 / 字符串 / 数组
- timeline 的 value.chapter 是正整数（判断不了时写 1），value.characters 是字符串数组
- snippet 必须逐字摘自正文（不超过 80 字），不可编造；找不到就写空字符串
- 不要虚构正文里没有的人名、设定或事件"""


def build_extraction_messages(
    text: str, *, title: str = "", existing_names: Iterable[str] = ()
) -> list[dict[str, str]]:
    """组装抽取请求的 `messages`（系统提示词单独放 `EXTRACTION_SYSTEM`）。"""
    names = [str(name).strip() for name in (existing_names or ()) if str(name).strip()]
    lines = [f"书名：{title or '（未命名）'}"]
    if names:
        # 已有角色名只作为「同名沿用」提示，太多会挤掉正文，最多列 80 个
        lines.append("已有角色（同名请沿用，不要另起别名）：" + "、".join(names[:80]))
    body = str(text or "")
    lines.append(f"待抽取正文（共 {len(body)} 字）：")
    lines.append("<<<")
    lines.append(body)
    lines.append(">>>")
    lines.append("请按约定的 JSON 结构输出抽取结果。")
    return [{"role": "user", "content": "\n".join(lines)}]


def retry_messages(messages: Iterable[Mapping[str, Any]], reply: Any, problems: Iterable[str]) -> list[dict[str, str]]:
    """校验失败后的第二次请求：把上一次的回复与**具体错误**一起带回去。

    模型最常见的失败是「结构缺键 / value 形状不对」—— 只重发原题往往会再犯一次；
    把上一次输出和校验器报的错一起贴回去，相当于「带错误信息的重试」。
    """
    detail = "；".join(str(p) for p in (problems or ())) or "格式不符合约定"
    return [
        *[dict(message) for message in messages],
        {"role": "assistant", "content": str(reply or "")},
        {
            "role": "user",
            "content": f"上一次输出未通过校验：{detail}。\n请只返回修正后的完整 JSON（不要解释、不要代码围栏）。",
        },
    ]


def _valid_chapter(value: Any) -> bool:
    """`chapter` 只接受正整数或能转成正整数的数字字符串（排除 bool）。"""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value > 0
    if isinstance(value, str):
        return value.strip().isdigit() and int(value.strip()) > 0
    return False


def validate_extraction(data: Any) -> list[str]:
    """按 schema 校验 AI 抽取结果，返回问题列表（空 = 通过）。

    所有问题**一次性收齐**（不是遇到第一个就返回）：重试时整份错误清单都贴给模型，
    一次就能改完，而不是一条一条地来回试。
    """
    if not isinstance(data, dict):
        return [f"顶层必须是 JSON 对象，实际是 {type(data).__name__}"]

    problems: list[str] = []
    seen_groups = 0
    total_entries = 0

    for key, kind in _TOP_KEYS.items():
        if key not in data:
            continue
        seen_groups += 1
        entries = data[key]
        if not isinstance(entries, list):
            problems.append(f"{key} 必须是数组")
            continue
        total_entries += len(entries)
        for index, entry in enumerate(entries):
            where = f"{key}[{index}]"
            if not isinstance(entry, dict):
                problems.append(f"{where} 必须是对象")
                continue
            name = entry.get("name")
            if not isinstance(name, str) or not name.strip():
                problems.append(f"{where}.name 必须是非空字符串")
                continue
            snippet = entry.get("snippet", "")
            if snippet is not None and not isinstance(snippet, str):
                problems.append(f"{where}.snippet 必须是字符串")
            value = entry.get("value")
            if kind == KIND_CHARACTER:
                if not isinstance(value, dict) or not value:
                    problems.append(f"{where}.value 必须是非空对象")
            elif kind == KIND_WORLD:
                if value is None or (isinstance(value, (str, dict, list)) and len(value) == 0):
                    problems.append(f"{where}.value 不能为空")
                elif not isinstance(value, (str, dict, list)):
                    problems.append(f"{where}.value 必须是对象 / 字符串 / 数组")
            else:
                if not isinstance(value, dict):
                    problems.append(f"{where}.value 必须是对象")
                    continue
                chapter = value.get("chapter", 1)
                if not _valid_chapter(chapter):
                    problems.append(f"{where}.value.chapter 必须是正整数")
                cast = value.get("characters")
                if cast is not None and (not isinstance(cast, list) or any(not isinstance(c, str) for c in cast)):
                    problems.append(f"{where}.value.characters 必须是字符串数组")

    if not seen_groups:
        problems.append("缺少 characters / world / timeline 任一键")
    elif total_entries == 0 and not problems:
        problems.append("未抽取到任何条目（三个数组都是空的）")
    return problems


def parse_extraction(raw: Any) -> tuple[Optional[dict], list[str]]:
    """把 AI 原始回复解析成 `(data, problems)`。

    `problems` 为空才算通过；解析失败时 `data` 为 `None`。
    """
    if not isinstance(raw, str) or not raw.strip():
        return None, ["AI 没有返回内容"]
    data = parse_json_response(raw, None)
    if data is None:
        return None, ["AI 返回的内容无法解析为 JSON"]
    # `is_list=False` 不拒收顶层数组（见 tests/test_parse_type_contract.py），必须自己守卫
    if not isinstance(data, dict):
        return None, [f"顶层必须是 JSON 对象，实际是 {type(data).__name__}"]
    problems = validate_extraction(data)
    return data, problems


# ====================================================================== 条目归一


def _snippet_of(entry: Mapping[str, Any]) -> str:
    snippet = str(entry.get("snippet", "") or "").strip()
    if len(snippet) > _SNIPPET_LIMIT:
        snippet = snippet[:_SNIPPET_LIMIT] + "…"
    return snippet


def _chapter_of(value: Any) -> int:
    """把 timeline 的 chapter 归一成正整数（非法值按 1 处理 —— 校验阶段已拦过）。"""
    raw = value.get("chapter", 1) if isinstance(value, Mapping) else 1
    try:
        chapter = int(str(raw).strip()) if not isinstance(raw, bool) else 1
    except (TypeError, ValueError):
        chapter = 1
    return chapter if chapter > 0 else 1


def _timeline_value(entry: Mapping[str, Any]) -> dict[str, Any]:
    value = entry.get("value")
    payload = value if isinstance(value, Mapping) else {}
    cast = payload.get("characters")
    if isinstance(cast, list):
        characters = [str(member).strip() for member in cast if str(member).strip()]
    else:
        characters = []
    event_type = str(payload.get("type", "story") or "story").strip() or "story"
    return {
        "chapter": _chapter_of(payload),
        "characters": characters,
        "location": str(payload.get("location", "") or "").strip(),
        "story_time": str(payload.get("story_time", "") or "").strip(),
        "arc": str(payload.get("arc", "") or "").strip(),
        "type": event_type,
    }


def _blank_item(kind: str, name: str, value: Any, snippet: str) -> dict[str, Any]:
    return {
        "id": "",
        "kind": kind,
        "name": name,
        "value": value,
        "snippet": snippet,
        "status": STATUS_PENDING,
        "conflict": None,
        "duplicate": False,
        "decision": "",
        "applied": False,
        "applied_at": "",
        "updated_at": "",
    }


def extract_items(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """把校验过的抽取结果归一成条目列表（同批次同名条目合并，保序）。

    - id：角色 / 世界观 = `<kind>:<name>`；时间线 = `timeline:<chapter>:<name>`；
    - 同批次里重复的同名条目**合并**而不是报错：角色字段取并集（先到的为准），
      snippet 取第一个非空的 —— 模型常把同一个人分两段写。
    """
    items: list[dict[str, Any]] = []
    index_by_id: dict[str, dict[str, Any]] = {}
    raw = data if isinstance(data, Mapping) else {}

    for key, kind in _TOP_KEYS.items():
        entries = raw.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            name = str(entry.get("name", "") or "").strip()
            if not name:
                continue
            snippet = _snippet_of(entry)
            if kind == KIND_CHARACTER:
                value: Any = {str(k): copy.deepcopy(v) for k, v in (entry.get("value") or {}).items()}
                item_id = f"{KIND_CHARACTER}:{name}"
            elif kind == KIND_WORLD:
                value = copy.deepcopy(entry.get("value"))
                item_id = f"{KIND_WORLD}:{name}"
            else:
                value = _timeline_value(entry)
                item_id = f"{KIND_TIMELINE}:{value['chapter']}:{name}"

            existing = index_by_id.get(item_id)
            if existing is not None:
                if kind == KIND_CHARACTER:
                    for field, field_value in value.items():
                        existing["value"].setdefault(field, field_value)
                if not existing["snippet"] and snippet:
                    existing["snippet"] = snippet
                continue

            item = _blank_item(kind, name, value, snippet)
            item["id"] = item_id
            items.append(item)
            index_by_id[item_id] = item
    return items


# ====================================================================== 回执


def _compare(existing: Any, incoming: Any) -> tuple[Optional[dict], bool]:
    """旧值 vs 新值：不存在 → 无冲突；完全一致 → duplicate；否则 → conflict。"""
    if existing is _MISSING:
        return None, False
    if existing == incoming:
        return None, True
    return {"existing": existing, "incoming": incoming}, False


def probe_existing(
    items: Iterable[dict[str, Any]],
    *,
    characters: Optional[Mapping[str, Any]] = None,
    settings: Optional[Mapping[str, Any]] = None,
    timeline_events: Optional[Iterable[Any]] = None,
) -> list[dict[str, Any]]:
    """拿现有库核对条目：写入 `conflict`（旧值/新值）与 `duplicate`，并返回同一批条目。

    就地修改（回执里的条目就是被核对的对象），也方便调用方在**批准那一刻**再核对一次。
    """
    existing_chars = characters if isinstance(characters, Mapping) else {}
    existing_world = settings if isinstance(settings, Mapping) else {}
    seen_timeline: set[tuple[int, str]] = set()
    for event in timeline_events or ():
        if isinstance(event, Mapping):
            try:
                chapter = int(event.get("chapter", 0) or 0)
            except (TypeError, ValueError):
                chapter = 0
            seen_timeline.add((chapter, str(event.get("event", "") or "").strip()))

    for item in items:
        kind = item.get("kind")
        name = str(item.get("name", ""))
        if kind == KIND_CHARACTER:
            existing = existing_chars.get(name, _MISSING) if name in existing_chars else _MISSING
            item["conflict"], item["duplicate"] = _compare(existing, item.get("value"))
        elif kind == KIND_WORLD:
            existing = existing_world.get(name, _MISSING) if name in existing_world else _MISSING
            item["conflict"], item["duplicate"] = _compare(existing, item.get("value"))
        elif kind == KIND_TIMELINE:
            payload = item.get("value") if isinstance(item.get("value"), Mapping) else {}
            chapter = _chapter_of(payload)
            item["conflict"] = None
            item["duplicate"] = (chapter, name.strip()) in seen_timeline
    return list(items)


def build_receipt(
    data: Mapping[str, Any],
    *,
    characters: Optional[Mapping[str, Any]] = None,
    settings: Optional[Mapping[str, Any]] = None,
    timeline_events: Optional[Iterable[Any]] = None,
    title: str = "",
    source: Optional[Mapping[str, Any]] = None,
    created_at: str = "",
) -> dict[str, Any]:
    """抽取结果 + 现有库 ⇒ 一份可落盘的待审回执。"""
    items = probe_existing(
        extract_items(data),
        characters=characters,
        settings=settings,
        timeline_events=timeline_events,
    )
    return {
        "version": RECEIPT_VERSION,
        "title": str(title or ""),
        "source": dict(source or {}),
        "created_at": created_at or _now(),
        "items": items,
    }


def pending_path(novel_dir: Any) -> Path:
    """回执文件路径（作品目录下固定文件名）。"""
    return Path(novel_dir) / PENDING_FILENAME


def load_receipt(novel_dir: Any) -> Optional[dict[str, Any]]:
    """读作品目录下的待审回执；没有 / 损坏 / 形状不对都返回 `None`。

    单独提成只读函数：面板的「查看待审条目」只需要作品目录，不该为此建 `MemoryManager`。
    """
    path = pending_path(novel_dir)
    data, status = read_json_with_backup(path, default=None)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        if status not in ("missing", "ok"):
            logger.warning(f"[import_book] 待审回执不可用（status={status}）：{path}")
        return None
    return data


def find_item(receipt: Optional[Mapping[str, Any]], item_id: str) -> Optional[dict[str, Any]]:
    """按 id 找条目（找不到返回 None）。"""
    if not isinstance(receipt, Mapping):
        return None
    for item in receipt.get("items") or ():
        if isinstance(item, dict) and item.get("id") == item_id:
            return item
    return None


def item_counts(receipt: Optional[Mapping[str, Any]]) -> dict[str, int]:
    """回执的计数摘要（面板徽标 / 日志用）。"""
    counts = {
        "total": 0,
        "pending": 0,
        "approved": 0,
        "rejected": 0,
        "conflict": 0,
        "duplicate": 0,
        "applied": 0,
    }
    if not isinstance(receipt, Mapping):
        return counts
    for item in receipt.get("items") or ():
        if not isinstance(item, Mapping):
            continue
        counts["total"] += 1
        status = str(item.get("status", STATUS_PENDING))
        if status in counts:
            counts[status] += 1
        if item.get("conflict") is not None:
            counts["conflict"] += 1
        if item.get("duplicate"):
            counts["duplicate"] += 1
        if item.get("applied"):
            counts["applied"] += 1
    return counts


# ====================================================================== 用例对象


class ImportBook:
    """旧书导入：抽取 + 待审回执 + 逐条批准 / 拒绝。

    `memory` 需要提供：`novel_dir`、`get_characters`、`mutate_characters`、
    `get_settings`、`save_settings`、`add_event`、`get_timeline`（即 `MemoryManager`）。
    `ai` 只需要 `chat(messages, system=..., max_tokens=...)` —— 与 `AIClient` 同形。
    """

    def __init__(self, ai: Any, memory: Any, log: Optional[Callable[[str], None]] = None) -> None:
        self.ai = ai
        self.memory = memory
        self.log = log or (lambda _message: None)
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ 路径

    @property
    def receipt_path(self) -> Path:
        return pending_path(self.memory.novel_dir)

    # ------------------------------------------------------------------ 抽取

    def extract_file(self, path: Any, *, title: Optional[str] = None, max_chars: Optional[int] = None) -> dict:
        """读文件 → 抽取。读不到正文时直接失败（不写任何东西）。"""
        read = read_source_text(path, max_chars=max_chars)
        if not read["ok"]:
            return {"ok": False, "error": read["error"], "attempts": 0}
        source = {
            "path": str(Path(str(path))),
            "chars": read["chars"],
            "source_chars": read["source_chars"],
            "truncated": read["truncated"],
        }
        return self.extract(read["text"], title=title if title is not None else read["title"], source=source)

    def extract(self, text: str, *, title: str = "", source: Optional[Mapping[str, Any]] = None) -> dict:
        """对正文做 AI 抽取；schema 不过重试一次；**仍不过就不写盘**。"""
        body = str(text or "").strip()
        if not body:
            return {"ok": False, "error": "没有可抽取的正文", "attempts": 0}
        if self.ai is None:
            return {"ok": False, "error": "没有可用的 AI 客户端", "attempts": 0}

        messages = build_extraction_messages(body, title=title, existing_names=self._existing_names())
        attempts = 1

        reply, error = self._request(messages)
        if error:
            return {"ok": False, "error": error, "attempts": attempts}
        data, problems = parse_extraction(reply)

        if problems:
            self.log(f"[导入] 抽取结果校验未通过（第 1 次）：{'；'.join(problems)} —— 带错误重试一次")
            attempts = 2
            reply, error = self._request(retry_messages(messages, reply, problems))
            if error:
                return {"ok": False, "error": error, "attempts": attempts, "problems": problems}
            data, problems = parse_extraction(reply)

        if problems or not isinstance(data, dict):
            detail = "；".join(problems) if problems else "AI 返回内容不是对象"
            self.log(f"[导入] 抽取结果仍不合 schema：{detail}")
            return {
                "ok": False,
                "error": f"抽取结果未通过校验：{detail}",
                "problems": list(problems),
                "attempts": attempts,
            }

        receipt = build_receipt(
            data,
            title=title,
            source=source,
            created_at=_now(),
            **self._existing_snapshot(),
        )
        with self._lock:
            previous = self.load_receipt()
            path = self._save_receipt(receipt)
        counts = item_counts(receipt)
        self.log(
            f"[导入] 抽取完成：共 {counts['total']} 条（冲突 {counts['conflict']} / 已存在 {counts['duplicate']}）"
        )
        return {
            "ok": True,
            "receipt": receipt,
            "path": str(path),
            "attempts": attempts,
            "counts": counts,
            "replaced": previous is not None,
        }

    def _request(self, messages: list[dict[str, str]]) -> tuple[str, str]:
        """发一次抽取请求，返回 `(reply, error)`；异常转成人话错误（不抛给调用方）。"""
        try:
            reply = self.ai.chat(
                messages,
                system=EXTRACTION_SYSTEM,
                max_tokens=MAX_EXTRACT_TOKENS,
                thinking_enabled=False,
            )
        except Exception as exc:  # noqa: BLE001 - 模型服务的任何异常都只该表现为"这次抽取失败"
            logger.warning(f"[import_book] 调用 AI 失败：{type(exc).__name__}: {exc}")
            return "", f"调用 AI 失败：{exc}"
        if reply is None:
            return "", "AI 没有返回内容"
        return str(reply), ""

    # ------------------------------------------------------------------ 回执读写

    def load_receipt(self) -> Optional[dict]:
        """读待审回执；没有 / 损坏 / 形状不对都返回 `None`。"""
        return load_receipt(self.memory.novel_dir)

    def _save_receipt(self, receipt: dict) -> Path:
        path = self.receipt_path
        atomic_write_json(path, receipt, backup=True)
        return path

    # ------------------------------------------------------------------ 现有库快照

    def _existing_names(self) -> list[str]:
        """现有角色名（提示词里的「同名沿用」白名单）；读不到就当空表。"""
        try:
            chars = self.memory.get_characters()
        except Exception as exc:  # noqa: BLE001 - 白名单只是增强，失败不阻断抽取
            logger.debug(f"[import_book] 读取现有角色失败（忽略）：{exc}")
            return []
        return [str(name) for name in chars] if isinstance(chars, dict) else []

    def _existing_snapshot(self) -> dict[str, Any]:
        """现有库的三个视图 —— `probe_existing` 的入参形状。"""
        try:
            chars = self.memory.get_characters()
        except Exception as exc:  # noqa: BLE001 - 读不到按"空库"处理（只会少标冲突，不会写错）
            logger.debug(f"[import_book] 读取角色失败（按空库处理）：{exc}")
            chars = {}
        try:
            settings = self.memory.get_settings()
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[import_book] 读取世界观失败（按空处理）：{exc}")
            settings = {}
        try:
            timeline = self.memory.get_timeline()
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[import_book] 读取时间线失败（按空处理）：{exc}")
            timeline = []
        return {
            "characters": chars if isinstance(chars, dict) else {},
            "settings": settings if isinstance(settings, dict) else {},
            "timeline_events": timeline if isinstance(timeline, list) else [],
        }

    # ------------------------------------------------------------------ 批准 / 拒绝

    def reject(self, item_id: str) -> dict:
        """拒绝一条：只改回执状态，**绝不碰角色 / 世界观 / 时间线**。"""
        with self._lock:
            receipt = self.load_receipt()
            if receipt is None:
                return {"ok": False, "error": "没有待审的导入回执"}
            item = find_item(receipt, item_id)
            if item is None:
                return {"ok": False, "error": f"回执里没有条目：{item_id}"}
            if item.get("status") == STATUS_APPROVED:
                return {"ok": False, "error": "该条目已批准，不能再拒绝"}
            if item.get("status") == STATUS_REJECTED:
                return {"ok": True, "already": True, "item": item}
            item["status"] = STATUS_REJECTED
            item["applied"] = False
            item["updated_at"] = _now()
            self._save_receipt(receipt)
            return {"ok": True, "already": False, "item": item}

    def approve(self, item_id: str, *, choice: str = "") -> dict:
        """批准一条并写入库；冲突条目必须带 `choice`（`new` 采用新值 / `old` 保留旧值）。"""
        with self._lock:
            receipt = self.load_receipt()
            if receipt is None:
                return {"ok": False, "error": "没有待审的导入回执"}
            item = find_item(receipt, item_id)
            if item is None:
                return {"ok": False, "error": f"回执里没有条目：{item_id}"}
            if item.get("status") == STATUS_REJECTED:
                return {"ok": False, "error": "该条目已被拒绝 —— 如需写入请重新抽取"}
            if item.get("status") == STATUS_APPROVED:
                return {
                    "ok": True,
                    "already": True,
                    "applied": bool(item.get("applied")),
                    "note": "该条目已批准过，未重复写入",
                    "item": item,
                }

            # 批准那一刻**重新核对现有库**：回执可能是几分钟前生成的，库可能已经变了
            probe_existing([item], **self._existing_snapshot())
            chosen = str(choice or "").strip().lower()
            if chosen not in ("", DECISION_NEW, DECISION_OLD):
                return {"ok": False, "error": f"未知选择：{choice}（只支持 new / old）"}
            if item.get("conflict") is not None and not chosen:
                item["updated_at"] = _now()
                self._save_receipt(receipt)
                return {
                    "ok": False,
                    "error": "该条目与现有数据冲突，请选择「采用新值（new）」或「保留旧值（old）」",
                    "conflict": item["conflict"],
                    "item": item,
                }

            try:
                result = self._apply(item, chosen)
            except Exception as exc:  # noqa: BLE001 - 写库失败（如角色档案损坏）转成回报，回执保持待审
                logger.warning(f"[import_book] 写入条目失败：{type(exc).__name__}: {exc}")
                return {"ok": False, "error": f"写入失败：{type(exc).__name__}: {exc}", "item": item}

            stamp = _now()
            item["status"] = STATUS_APPROVED
            item["decision"] = chosen if item.get("conflict") is not None else ""
            item["applied"] = bool(result.get("applied"))
            item["applied_at"] = stamp
            item["updated_at"] = stamp
            self._save_receipt(receipt)
            self.log(f"[导入] 已批准 {item_id} —— {result.get('note', '')}")
            return {
                "ok": True,
                "already": False,
                "applied": item["applied"],
                "note": result.get("note", ""),
                "item": item,
            }

    def _apply(self, item: dict[str, Any], choice: str) -> dict[str, Any]:
        """把一条已获批的条目写进库。返回 `{"applied": bool, "note": str}`。"""
        if item.get("duplicate"):
            return {"applied": False, "note": "库中已有相同内容，未重复写入"}
        if item.get("conflict") is not None and choice == DECISION_OLD:
            return {"applied": False, "note": "按你的选择保留旧值"}

        kind = item.get("kind")
        name = str(item.get("name", ""))
        value = item.get("value")

        if kind == KIND_CHARACTER:
            payload = dict(value or {})

            def _mutate(characters: dict) -> dict:
                characters[name] = dict(payload)
                return characters

            self.memory.mutate_characters(_mutate)
            return {"applied": True, "note": "已写入角色档案"}

        if kind == KIND_WORLD:
            settings = self.memory.get_settings()
            if not isinstance(settings, dict):
                settings = {}
            settings[name] = copy.deepcopy(value)
            self.memory.save_settings(settings)
            return {"applied": True, "note": "已写入世界观设定"}

        if kind == KIND_TIMELINE:
            payload = value if isinstance(value, Mapping) else {}
            cast = payload.get("characters")
            self.memory.add_event(
                _chapter_of(payload),
                name,
                event_type=str(payload.get("type", "story") or "story"),
                characters_involved=list(cast) if isinstance(cast, list) else [],
                location=str(payload.get("location", "") or ""),
                story_time=str(payload.get("story_time", "") or ""),
                arc=str(payload.get("arc", "") or ""),
                source="import",
                confidence="low",
            )
            return {"applied": True, "note": "已写入时间线"}

        return {"applied": False, "note": f"未知条目类型：{kind}"}
