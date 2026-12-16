"""连续性规则引擎的领域规则（纯函数，只依赖标准库）。

## 为什么单独成模块

`app.consistency` 原有的三类检查（年龄/性别/阵营/时间线合理性）都建立在
"本章文本 + 角色档案"上，判据是**正则句式**；而"已死角色又出场""重要角色长期缺席"
"时间线出现未来事件"这类规则建立在**跨章状态**上，输入是事件流而不是句式。

两者的共同点是：**都不需要磁盘、不需要 AI、可以穷举测试**，所以判据本身放在
domain 里，由 `app.consistency` 负责读盘与拼装结果。

## 返回形状（与 `ConsistencyIssue` 一一对应）

每个函数返回 `List[dict]`，键为：

    kind, character, claimed, recorded, evidence, severity,
    chapter, note, rule_id, suggestion

`severity` 采用三级语义：`critical`（阻断：几乎确定是矛盾）/ `warning`（请核对）/
`info`（提示）。`app.consistency` 在组装 `ConsistencyIssue` 时把 `critical` 映射为
历史词表里的 `high`、`warning` 映射为 `low`（旧测试与旧界面按这两个值判断），
`info` 原样保留。

## 稳定 `rule_id`

`rule_id` 是给机器用的：诊断日志、面板筛选、以及"这条规则被关掉了"都以它为准，
所以**一旦发布不再改名**（`RULE_IDS` 里有全集，测试会钉住这一点）。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "ABSENT_CORE_GAP",
    "ABSENT_OTHER_GAP",
    "DEFAULT_DEATH_GUARDS",
    "RULE_ABSENT_CHARACTER",
    "RULE_DEAD_CHARACTER_ACTIVE",
    "RULE_DORMANT_FORESHADOW",
    "RULE_IDS",
    "RULE_TIMELINE_REGRESSION",
    "SEVERITY_CRITICAL",
    "SEVERITY_INFO",
    "SEVERITY_WARNING",
    "character_last_seen",
    "check_absent_character",
    "check_dead_character_active",
    "check_timeline_regression",
    "death_chapter_of",
    "is_character_dead",
]

#: 规则 id（稳定标识，不得改名）
RULE_DEAD_CHARACTER_ACTIVE = "dead_character_active"
RULE_ABSENT_CHARACTER = "absent_character"
RULE_DORMANT_FORESHADOW = "dormant_foreshadow"
RULE_TIMELINE_REGRESSION = "timeline_regression"
RULE_IDS: Tuple[str, ...] = (
    RULE_DEAD_CHARACTER_ACTIVE,
    RULE_ABSENT_CHARACTER,
    RULE_DORMANT_FORESHADOW,
    RULE_TIMELINE_REGRESSION,
)

#: 三级严重度
SEVERITY_CRITICAL = "critical"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"

#: 连续多少章未出场算"缺席"：主视角人物/反派更敏感
ABSENT_CORE_GAP = 8
ABSENT_OTHER_GAP = 12

#: 角色档案里表示"已死亡"的取值（英文/中文都收）
_DEAD_TOKENS = ("死亡", "已死", "已故", "dead", "deceased", "died")

#: 出现这些词的句子不判"已死角色又行动"：它们表明是回忆、遗物、幻象或传闻。
#: 这是防误报的关键 —— 回忆章、托梦、墓地对话在长篇里非常常见。
DEFAULT_DEATH_GUARDS: Tuple[str, ...] = (
    "回忆",
    "想起",
    "曾经",
    "当年",
    "生前",
    "遗",
    "墓",
    "尸",
    "骨灰",
    "魂",
    "鬼",
    "梦",
    "幻",
    "据说",
    "传说",
    "倘若",
    "如果他还",
)

_CORE_CATEGORIES = ("主角", "女主角", "男主角")


# ====================================================================== 角色死亡状态


def _as_positive_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def death_chapter_of(info: Any) -> Optional[int]:
    """从角色档案条目判断"是否已死、第几章死的"。

    返回：`None` = 在世（或档案没写）；`0` = 已死但没记录死亡章；
    `N` = 第 N 章死亡。
    """
    if not isinstance(info, Mapping):
        return None
    for key in ("death_chapter", "died_chapter"):
        chapter = _as_positive_int(info.get(key))
        if chapter:
            return chapter
    tokens = [
        str(info.get("status", "") or ""),
        str(info.get("state", "") or ""),
        str(info.get("life_status", "") or ""),
    ]
    if any(token.strip().lower() in _DEAD_TOKENS for token in tokens if token.strip()):
        return 0
    if info.get("alive") is False or info.get("is_alive") is False:
        return 0
    return None


def is_character_dead(info: Any) -> bool:
    return death_chapter_of(info) is not None


def _split_sentences(text: str) -> List[str]:
    """按句末标点/换行切句，保留原句用于举证。"""
    found: List[str] = []
    buffer: List[str] = []
    for char in text or "":
        if char in "\r\n":
            if buffer:
                found.append("".join(buffer).strip())
                buffer = []
            continue
        buffer.append(char)
        if char in "。！？!?":
            sentence = "".join(buffer).strip()
            if sentence:
                found.append(sentence)
            buffer = []
    if buffer:
        found.append("".join(buffer).strip())
    return [s for s in found if s]


def _issue(
    *,
    kind: str,
    character: str,
    claimed: str,
    recorded: str,
    evidence: str,
    severity: str,
    chapter: int,
    note: str,
    rule_id: str,
    suggestion: str,
) -> Dict[str, Any]:
    return {
        "kind": kind,
        "character": character,
        "claimed": claimed,
        "recorded": recorded,
        "evidence": evidence,
        "severity": severity,
        "chapter": chapter,
        "note": note,
        "rule_id": rule_id,
        "suggestion": suggestion,
    }


# ====================================================================== 已死角色出场


def check_dead_character_active(
    text: str,
    characters: Mapping[str, Mapping[str, Any]],
    chapter: int,
    *,
    guards: Sequence[str] = DEFAULT_DEATH_GUARDS,
) -> List[Dict[str, Any]]:
    """角色档案记为已死亡，本章正文里却仍在行动 ⇒ `critical`。

    保守判据（三条同时满足才报）：
    1. 角色名至少两个字（单字名会匹配到大量无关词）；
    2. 出现该名的句子里**没有**回忆/遗物/幻象一类的提示词（`guards`）；
    3. 当前章号晚于死亡章（死亡当章及之前出现是正常的）。

    只报"句子里有这个名字"，不判施动者。误报可由作者一眼排除，
    漏报（已死角色复活却没提示）才是长篇的硬伤。
    """
    issues: List[Dict[str, Any]] = []
    if not text or not isinstance(characters, Mapping):
        return issues
    sentences = _split_sentences(text)
    for name, info in characters.items():
        if not name or len(str(name)) < 2:
            continue
        death = death_chapter_of(info)
        if death is None:
            continue
        # 死亡当章及之前都算"还活着"；0 表示死亡章未知 ⇒ 按"已死"处理
        if death > 0 and chapter and chapter <= death:
            continue
        for sentence in sentences:
            if str(name) not in sentence:
                continue
            if any(guard in sentence for guard in guards):
                continue
            recorded = f"第 {death} 章已死亡" if death else "档案：已死亡"
            issues.append(
                _issue(
                    kind="角色状态",
                    character=str(name),
                    claimed="本章登场行动",
                    recorded=recorded,
                    evidence=sentence,
                    severity=SEVERITY_CRITICAL,
                    chapter=chapter,
                    note=f"角色档案记为死亡，但第 {chapter} 章正文里仍有活动描写",
                    rule_id=RULE_DEAD_CHARACTER_ACTIVE,
                    suggestion="若为回忆/幻象/易容/同名，请改写成带提示词的句式；否则核对死亡记录或修改本章",
                )
            )
    return issues


# ====================================================================== 重要角色缺席


def _event_chapter(event: Mapping[str, Any]) -> int:
    return _as_positive_int(event.get("chapter"))


def _event_characters(event: Mapping[str, Any]) -> List[str]:
    names: List[str] = []
    raw = event.get("characters")
    if isinstance(raw, str):
        raw = [raw]
    if isinstance(raw, Iterable):
        names.extend(str(item).strip() for item in raw if str(item).strip())
    single = str(event.get("character", "") or "").strip()
    if single:
        names.append(single)
    return names


def character_last_seen(events: Iterable[Mapping[str, Any]]) -> Dict[str, int]:
    """从时间线事件计算每个角色最后一次出场的章号（最大章号）。"""
    last: Dict[str, int] = {}
    for event in events or []:
        if not isinstance(event, Mapping):
            continue
        chapter = _event_chapter(event)
        if chapter <= 0:
            continue
        for name in _event_characters(event):
            if chapter > last.get(name, 0):
                last[name] = chapter
    return last


def _is_core_character(name: str, info: Mapping[str, Any]) -> bool:
    category = str(info.get("category", "") or "")
    if category in _CORE_CATEGORIES or "反派" in category:
        return True
    if str(info.get("faction", "") or "") == "反派":
        return True
    return str(info.get("role", "") or "") in ("protagonist", "antagonist")


def check_absent_character(
    characters: Mapping[str, Mapping[str, Any]],
    events: Iterable[Mapping[str, Any]],
    chapter: int,
    *,
    core_gap: int = ABSENT_CORE_GAP,
    other_gap: int = ABSENT_OTHER_GAP,
) -> List[Dict[str, Any]]:
    """重要角色长期未出场 ⇒ `warning`。

    只在**时间线里有过记录**的角色上判：一个从没进过时间线的角色，
    缺席是因为"事件还没抽出来"，不是剧情问题，报出来只是噪音。
    已死亡角色不判缺席。
    """
    issues: List[Dict[str, Any]] = []
    if not isinstance(characters, Mapping) or chapter <= 0:
        return issues
    last_seen = character_last_seen(events)
    for name, info in characters.items():
        if not name or not isinstance(info, Mapping):
            continue
        if str(info.get("category", "") or "") == "无名小卒":
            continue
        if is_character_dead(info):
            continue
        last = last_seen.get(str(name))
        if last is None:
            continue
        gap = chapter - last
        threshold = core_gap if _is_core_character(str(name), info) else other_gap
        if gap <= threshold:
            continue
        issues.append(
            _issue(
                kind="角色缺席",
                character=str(name),
                claimed=f"已连续 {gap} 章未出场",
                recorded=f"时间线最后一次记录：第 {last} 章",
                evidence=f"时间线最后记录：第 {last} 章（阈值 {threshold} 章）",
                severity=SEVERITY_WARNING,
                chapter=chapter,
                note=f"超过 {threshold} 章未出场，读者可能已经忘了这条线",
                rule_id=RULE_ABSENT_CHARACTER,
                suggestion="安排一次出场或交代其去向；若该角色线已收束，可在档案里标注",
            )
        )
    return issues


# ====================================================================== 时间线倒挂


def check_timeline_regression(events: Sequence[Mapping[str, Any]], chapter: int) -> List[Dict[str, Any]]:
    """时间线里出现**晚于当前章**的事件 ⇒ `warning`。

    典型成因：抽取时模型写错章号、复制粘贴上一章的记录、或提前登记了未来剧情。
    不判"章号回退"（插叙/回忆是合法写法，`check_timeline_sanity` 已有意放行）。
    """
    issues: List[Dict[str, Any]] = []
    if chapter <= 0:
        return issues
    for event in events or []:
        if not isinstance(event, Mapping):
            continue
        event_chapter = _event_chapter(event)
        if event_chapter <= chapter:
            continue
        text = str(event.get("event", "") or "")
        issues.append(
            _issue(
                kind="时间线",
                character="",
                claimed=f"第 {event_chapter} 章的事件",
                recorded=f"当前正文只到第 {chapter} 章",
                evidence=text or "(无事件描述)",
                severity=SEVERITY_WARNING,
                chapter=event_chapter,
                note="时间线里存在晚于当前章节的事件，可能是章号写错或提前登记",
                rule_id=RULE_TIMELINE_REGRESSION,
                suggestion="核对事件章号；若是计划中的未来事件，请移到大纲而不是时间线",
            )
        )
    return issues
