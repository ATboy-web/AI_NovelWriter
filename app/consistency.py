"""长篇一致性校验 —— 用已有的角色档案/时间线，查本章有没有「说出与设定不同的事实」。

## 为什么这件事最值得做

长篇 AI 写作的头号杀手不是文笔，是**前后矛盾**：第 3 章说林默 18 岁，第 30 章
说他 24 岁却只过了三个月；第 10 章写他是剑宗弟子，第 40 章变成散修。

而项目里**数据早就有了**：`memory/characters.json`（286 个角色，含 age/gender/faction）、
`memory/timeline/*.json`（123 条事件）。缺的只是一个"比对器"。

## 三条硬原则

**1. 只报可定位的冲突，不做猜测。**
每条问题都要能给出「本章原句」与「记录值」。给不出原句的一律不报 ——
"感觉这段有点矛盾"对作者毫无用处，只会消耗信任。

**2. 保守阈值，宁可漏报不可误报。**
年龄差 5 岁以内不报（角色会成长、作者会四舍五入）；性别/阵营只在**明确表述**
（"是男性""是反派"）时才判，不靠"他/她"代词推断（代词指向经常是别人的）。

**3. 只提示，不阻断、不改稿。**
一致性判断最终要人来定 —— "他突然变成 40 岁"可能是回忆、是易容、是另一个人同名。
所以本模块产出 `ConsistencyIssue` 列表，由调用方决定怎么呈现。

## 做不到的部分（如实记录）

`settings.json` 目前的实际内容是 `{"raw": "<AI 原始输出>"}`，**没有结构化**，
所以「世界观规则是否被违反」这一类做不了。要做必须先让设定结构化
（把 raw 拆成 已知区域/规则/势力/历史 等字段），那是另一件事。
本模块只做**角色属性**与**时间线合理性**两类可机判项。

## 规则引擎（2026-12 增补）

除上述基于句式的检查，本模块还聚合来自两个来源的规则：

- `app.domain.continuity_rules`：已死角色又出场（`critical`）、重要角色长期缺席
  （`warning`）、时间线出现未来事件（`warning`）；
- `app.application.foreshadow_ledger`：沉睡超过阈值未回收的伏笔（`warning`）。

统一入口是 `check_all`（旧入口 `check_chapter` 保持原样，只做句式与时间线 sanity）。

**严重度词表**：历史字段值是 `high` / `low`，新增 `info`。领域规则用
`critical / warning / info` 表达三级语义，组装时 `critical → high`、`warning → low`
（映射表 `RULE_SEVERITY_MAP`）。`summary` 同时保留 `high` / `low` 与新增的 `info`，
旧调用方不需要改；`ok` 只取决于有没有阻断级问题（`high` / `critical`）。

**规则 id**：每条问题带稳定 `rule_id`（见 `RULE_IDS`），另有 `suggestion` 给出
可操作的下一步。`evidence`（本章原句或时间线依据）仍然是必填 —— 给不出依据的
问题不报。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from loguru import logger

from app.domain import continuity_rules as rules
from app.domain.foreshadow import DEFAULT_MAX_IDLE, dormant_chapters

__all__ = [
    "ConsistencyIssue",
    "SEVERITY_LABELS",
    "SEVERITY_ICONS",
    "RULE_IDS",
    "check_all",
    "check_character_properties",
    "check_chapter",
    "check_dormant_foreshadow",
    "check_timeline_sanity",
    "format_issues",
    "load_characters",
    "load_timeline",
    "normalize_severity",
]

#: 严重度：`high` 是"几乎确定冲突"，`low` 是"值得看一眼"，`info` 是"提示"。
SEVERITY_LABELS: Dict[str, str] = {
    "high": "疑似冲突",
    "low": "请核对",
    "info": "提示",
    "critical": "严重冲突",
    "warning": "请核对",
}

#: 严重度图标（`format_issues` 每条问题前的标记）
SEVERITY_ICONS: Dict[str, str] = {
    "high": "🔴",
    "critical": "🔴",
    "low": "🟡",
    "warning": "🟡",
    "info": "🔵",
}

#: 领域规则三级词表 → 本模块历史词表
RULE_SEVERITY_MAP: Dict[str, str] = {
    "critical": "high",
    "warning": "low",
    "info": "info",
}

#: 本模块规则 id（`character_age` 等三类句式规则 + 领域规则）
RULE_CHARACTER_AGE = "character_age"
RULE_CHARACTER_GENDER = "character_gender"
RULE_CHARACTER_FACTION = "character_faction"
RULE_TIMELINE_SANITY = "timeline_sanity"
RULE_IDS: tuple[str, ...] = (
    RULE_CHARACTER_AGE,
    RULE_CHARACTER_GENDER,
    RULE_CHARACTER_FACTION,
    RULE_TIMELINE_SANITY,
    *rules.RULE_IDS,
)


def normalize_severity(severity: Any) -> str:
    """把任意严重度收敛到本模块词表（`high` / `low` / `info`）。

    未知值归 `low` —— 宁可"请核对"也不要误报成阻断级。
    """
    token = str(severity or "").strip().lower()
    if token in ("high", "critical"):
        return "high"
    if token == "info":
        return "info"
    return "low"


#: 年龄允许的偏差（岁）。角色会成长，作者也会四舍五入 —— 差几岁不算矛盾。
AGE_TOLERANCE = 5

#: 中文数字 → 阿拉伯数字（只覆盖 1–99，够用于年龄）。
_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}

#: 明确的性别表述 → 归一化。
#:
#: ❗ **刻意不含**「少年 / 少女 / 男子 / 女子」：它们是**人物称谓**，不是该角色的
#: 性别属性。实测在真实作品上跑 1094 章，「少女」这一类造成了 118 条误报
#: （全部指向同一个男性角色：句子里出现了另一个少女，但被算在他头上）。
#: 只保留「男性 / 女性」这种**属性词**，且要求紧邻角色名（见 `_gender_issue`）。
_GENDER_PATTERNS: tuple[tuple[str, str], ...] = (
    ("男性", "男"),
    ("女性", "女"),
)

#: 阵营表述 → 归一化。同样要求句式支撑（`<名>是/属于 <阵营>`）。
_FACTION_PATTERNS: tuple[tuple[str, str], ...] = (
    ("反派", "反派"),
    ("正派", "正派"),
    ("中立", "中立"),
)

#: 归属动词：只有「是/为/属于/加入/投靠」后面的阵营词才算该角色的阵营。
_BELONG_VERBS = "是为属于加入投靠成为"


def _cn_to_int(text: str) -> Optional[int]:
    """把「十八」「二十四」「九」这类中文数字转成整数。失败返回 `None`。"""
    body = str(text or "").strip()
    if not body:
        return None
    if body.isdigit():
        return int(body)
    if "十" not in body:
        return _CN_DIGITS.get(body)
    head, _, tail = body.partition("十")
    tens = _CN_DIGITS.get(head, None) if head else 1
    ones = _CN_DIGITS.get(tail, None) if tail else 0
    if tens is None or ones is None:
        return None
    return tens * 10 + ones


@dataclass
class ConsistencyIssue:
    """一条疑似冲突。**必须带 `evidence`（本章原句）才能构造**。"""

    kind: str
    character: str
    claimed: str
    recorded: str
    evidence: str
    severity: str = "high"
    chapter: int = 0
    note: str = ""
    #: 稳定规则 id（见 `RULE_IDS`）；旧调用点不填也能用
    rule_id: str = ""
    #: 可操作的下一步建议（`format_issues` 会渲染成"建议：…"）
    suggestion: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "character": self.character,
            "claimed": self.claimed,
            "recorded": self.recorded,
            "evidence": self.evidence,
            "severity": self.severity,
            "chapter": self.chapter,
            "note": self.note,
            "rule_id": self.rule_id,
            "suggestion": self.suggestion,
        }


def _issue_from_rule(data: Mapping[str, Any], chapter: int) -> ConsistencyIssue:
    """领域规则返回的 dict → `ConsistencyIssue`（严重度映射回历史词表）。"""
    return ConsistencyIssue(
        kind=str(data.get("kind", "") or ""),
        character=str(data.get("character", "") or ""),
        claimed=str(data.get("claimed", "") or ""),
        recorded=str(data.get("recorded", "") or ""),
        evidence=str(data.get("evidence", "") or ""),
        severity=normalize_severity(data.get("severity")),
        chapter=int(data.get("chapter", chapter) or chapter),
        note=str(data.get("note", "") or ""),
        rule_id=str(data.get("rule_id", "") or ""),
        suggestion=str(data.get("suggestion", "") or ""),
    )


# ====================================================================== 数据读取


def load_characters(novel_dir: Any) -> Dict[str, Dict[str, Any]]:
    """读角色档案。文件缺失/损坏返回空字典（一致性校验是增强项）。"""
    if not novel_dir:
        return {}
    path = Path(novel_dir) / "memory" / "characters.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning(f"[一致性] 角色档案读取失败：{exc}")
        return {}
    return {name: info for name, info in data.items() if isinstance(info, dict)} if isinstance(data, dict) else {}


def load_timeline(novel_dir: Any) -> List[Dict[str, Any]]:
    """读全部时间线事件（跨分页合并）。"""
    if not novel_dir:
        return []
    base = Path(novel_dir) / "memory" / "timeline"
    if not base.is_dir():
        return []
    events: List[Dict[str, Any]] = []
    for path in sorted(base.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning(f"[一致性] 跳过损坏时间线 {path.name}：{exc}")
            continue
        if isinstance(data, list):
            events.extend(item for item in data if isinstance(item, dict))
    return events


# ====================================================================== 句子切分


def _sentences(text: str) -> List[str]:
    """按句末标点切句，保留原句用于举证。"""
    body = text or ""
    found: List[str] = []
    buffer: List[str] = []
    for char in body:
        if char in "\n\r":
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


# ====================================================================== 角色属性比对


#: 角色名与「岁」之间不得出现「的」——「看着四十岁的老人」里的岁数不是他的。
#: 角色名与「岁」之间不得出现「的」——「看着四十岁的老人」里的岁数不是他的；
#: 「岁」后面也不能紧跟「的」（"四十岁的老人"是定语，不是属性陈述）。
_AGE_RE_TEMPLATE = r"{name}[^。！？\n的]{{0,8}}?(\d{{1,3}}|{cn})\s*岁(?!\s*的)"

_CN_NUM = "[一二三四五六七八九十]{1,3}"


def check_character_properties(
    text: str,
    characters: Dict[str, Dict[str, Any]],
    chapter: int = 0,
) -> List[ConsistencyIssue]:
    """比对本章文本里的角色属性表述与角色档案。

    只做三类：**年龄 / 性别 / 阵营**。武器与属性数值在正文里极少被明确写出，
    强行抽取只会产生噪音，故不做。
    """
    issues: List[ConsistencyIssue] = []
    sentences = _sentences(text)

    for name, info in characters.items():
        if not name or len(name) < 2:
            # 单字名（"王"）在正文里会匹配到大量无关词，直接跳过
            continue
        for sentence in sentences:
            if name not in sentence:
                continue

            # 同句出现多个已知角色 ⇒ 性别/阵营这类"属性词"指向不确定，跳过。
            # 年龄不受影响：`<名>...N岁` 的句式约束已经足够强。
            others = sum(1 for other in characters if other != name and other in sentence)
            issue = _age_issue(name, info, sentence, chapter)
            if issue is None and others == 0:
                issue = _gender_issue(name, info, sentence, chapter)
            if issue is None and others == 0:
                issue = _faction_issue(name, info, sentence, chapter)
            if issue is not None:
                issues.append(issue)
    return issues


def _age_issue(name: str, info: Dict[str, Any], sentence: str, chapter: int) -> Optional[ConsistencyIssue]:
    recorded = info.get("age")
    if not isinstance(recorded, (int, float)) or recorded <= 0:
        return None
    pattern = _AGE_RE_TEMPLATE.format(name=re.escape(name), cn=_CN_NUM)
    match = re.search(pattern, sentence)
    if not match:
        return None
    claimed = _cn_to_int(match.group(1))
    if claimed is None:
        return None
    if abs(claimed - float(recorded)) <= AGE_TOLERANCE:
        return None
    return ConsistencyIssue(
        kind="年龄",
        character=name,
        claimed=f"{claimed} 岁",
        recorded=f"{recorded:g} 岁",
        evidence=sentence,
        severity="high",
        chapter=chapter,
        note=f"差值 {abs(claimed - float(recorded)):.0f} 岁，超出容忍 {AGE_TOLERANCE} 岁；若为回忆/易容/同名角色请忽略",
        rule_id=RULE_CHARACTER_AGE,
        suggestion="核对本章年龄表述；若角色确实随时间成长，请更新角色档案的 age",
    )


def _gender_issue(name: str, info: Dict[str, Any], sentence: str, chapter: int) -> Optional[ConsistencyIssue]:
    recorded = str(info.get("gender", "") or "").strip()
    if recorded not in ("男", "女"):
        return None
    for token, gender in _GENDER_PATTERNS:
        if gender == recorded:
            continue
        # 句式约束：性别词必须**紧跟在角色名后**（可隔"是/为/，/"）。
        # 放宽成"句子里出现该词"会把"林风看着那个女性走过来"判成林风是女性。
        pattern = re.escape(name) + r"\s*[，,]?\s*[是为]?\s*" + re.escape(token)
        if re.search(pattern, sentence):
            return ConsistencyIssue(
                kind="性别",
                character=name,
                claimed=gender,
                recorded=recorded,
                evidence=sentence,
                severity="high",
                chapter=chapter,
                note=f"「{token}」与档案性别不一致",
                rule_id=RULE_CHARACTER_GENDER,
                suggestion="确认是否笔误；若为女扮男装等设定，请在角色档案里补充说明",
            )
    return None


def _faction_issue(name: str, info: Dict[str, Any], sentence: str, chapter: int) -> Optional[ConsistencyIssue]:
    recorded = str(info.get("faction", "") or "").strip()
    if not recorded:
        return None
    for token, faction in _FACTION_PATTERNS:
        if faction == recorded:
            continue
        # 句式约束：`<名>是/属于/加入 <阵营>` —— "林风杀了反派"不算他的阵营
        pattern = re.escape(name) + r"[^。！？\n]{0,6}?[" + _BELONG_VERBS + r"]\s*[^。！？\n]{0,4}?" + re.escape(token)
        if re.search(pattern, sentence):
            return ConsistencyIssue(
                kind="阵营",
                character=name,
                claimed=faction,
                recorded=recorded,
                evidence=sentence,
                severity="low",
                chapter=chapter,
                note=f"「{token}」与档案阵营不一致（可能是有意转变，请核对）",
                rule_id=RULE_CHARACTER_FACTION,
                suggestion="若为剧情中的阵营转变，请更新角色档案的 faction；否则改回原阵营表述",
            )
    return None


# ====================================================================== 时间线合理性


def check_timeline_sanity(events: Sequence[Dict[str, Any]]) -> List[ConsistencyIssue]:
    """时间线的两类硬问题：章节号非正、事件完全重复。

    刻意**不做**"章节号必须递增"：插叙、回忆、补写都会让章节号回退，
    那是正常写法，不是错误。
    """
    issues: List[ConsistencyIssue] = []
    seen: set[tuple[int, str]] = set()

    for event in events:
        chapter = event.get("chapter")
        text = str(event.get("event", "") or "")
        if not isinstance(chapter, int):
            continue
        if chapter <= 0:
            issues.append(
                ConsistencyIssue(
                    kind="时间线",
                    character="",
                    claimed=f"第 {chapter} 章",
                    recorded="章节号应为正整数",
                    evidence=text or "(无事件描述)",
                    severity="low",
                    chapter=chapter,
                    note="章节号为 0 或负数，通常是自动记录时没拿到章号",
                    rule_id=RULE_TIMELINE_SANITY,
                    suggestion="在时间线面板里把该事件的章号改成正确的正整数",
                )
            )
        key = (chapter, text)
        if text and key in seen:
            issues.append(
                ConsistencyIssue(
                    kind="时间线",
                    character="",
                    claimed="重复记录",
                    recorded="同一章同一事件只应记一次",
                    evidence=text,
                    severity="low",
                    chapter=chapter,
                    note="同一事件被写了两次，可能是重复生成导致",
                    rule_id=RULE_TIMELINE_SANITY,
                    suggestion="在时间线面板里删除重复的那一条",
                )
            )
        seen.add(key)
    return issues


# ====================================================================== 汇总入口


def _summarize(issues: Sequence[ConsistencyIssue], characters_checked: int, timeline_events: int) -> Dict[str, Any]:
    """把问题列表汇总成 `summary` 字典。

    `high` = 阻断级（`high`），`low` = 待核对（`low`），`info` = 提示。
    三档互斥且覆盖全部（`total == high + low + info`）。
    """
    high = sum(1 for i in issues if i.severity == "high")
    low = sum(1 for i in issues if i.severity == "low")
    info = sum(1 for i in issues if i.severity == "info")
    return {
        "total": len(issues),
        "high": high,
        "low": low,
        "info": info,
        "characters_checked": characters_checked,
        "timeline_events": timeline_events,
    }


def check_chapter(novel_dir: Any, chapter: int, text: str) -> Dict[str, Any]:
    """对一章做完整的一致性检查。

    Returns:
        `{"ok", "chapter", "issues", "summary", "checked"}` —— `ok` 只表示
        **没有 high 级问题**；`low` 级不判不合格。
    """
    characters = load_characters(novel_dir)
    property_issues = check_character_properties(text, characters, chapter=chapter)

    events = load_timeline(novel_dir)
    # 时间线合理性是**整库**属性，与本章文本无关；但仍随每次检查一并报出，
    # 因为它只有在写新章时才容易被发现
    timeline_issues = check_timeline_sanity(events)

    issues = property_issues + timeline_issues
    return {
        "ok": not any(i.severity == "high" for i in issues),
        "chapter": chapter,
        "issues": [i.as_dict() for i in issues],
        "summary": _summarize(issues, len(characters), len(events)),
        "checked": {
            "characters": bool(characters),
            "timeline": bool(events),
            # 设定一致性做不了，显式说明，别让人以为"没报就是没问题"
            "settings": "未检查（settings.json 尚未结构化）",
        },
    }


def check_dormant_foreshadow(
    novel_dir: Any, chapter: int, *, max_idle: int = DEFAULT_MAX_IDLE
) -> List[ConsistencyIssue]:
    """沉睡超过 `max_idle` 章仍未回收的伏笔（`warning`）。

    账本不存在或没有可判定条目时返回空列表 —— 没有账本 ≠ 有问题。
    """
    from app.application.foreshadow_ledger import ForeshadowLedger

    ledger = ForeshadowLedger.open(novel_dir)
    if ledger is None:
        return []
    issues: List[ConsistencyIssue] = []
    for item in ledger.dormant(chapter, max_idle=max_idle):
        idle = dormant_chapters(item, chapter)
        issues.append(
            ConsistencyIssue(
                kind="伏笔",
                character="",
                claimed=f"第 {item.planted_chapter} 章埋设",
                recorded=f"已沉睡 {idle} 章（阈值 {max_idle} 章）",
                evidence=item.text,
                severity="low",
                chapter=chapter,
                note="长线伏笔超过阈值未回收，可能是被遗忘的线索，也可能是有意延后",
                rule_id=rules.RULE_DORMANT_FORESHADOW,
                suggestion="在后续章节安排回收；已回收的伏笔由情节分析的 resolved 自动结清，长期不用可忽略本条",
            )
        )
    return issues


def _apply_state_to_characters(
    characters: Dict[str, Dict[str, Any]], novel_dir: Any, chapter: int
) -> Dict[str, Dict[str, Any]]:
    """把时间线 `changes` 投影出的角色状态合并进角色档案副本（只覆盖生死相关字段）。

    为什么只覆盖生死字段：`changes` 是自由文本值（realm="筑基"），而一致性规则
    目前只消费 age/gender/faction/生死；把任意字段直接盖到档案上会和句式规则
    的类型假设（age 必须是数字）冲突。
    """
    from app.application.chapter_state import project_state
    from app.domain.chapter_state import split_state_key

    if chapter <= 1:
        # 第 1 章之前没有历史状态；本章事件描述的是本章内发生的事，不能拿来判本章开头
        return characters
    try:
        state = project_state(novel_dir, chapter - 1)["state"]
    except Exception:  # noqa: BLE001 - 投影只是增强，坏掉退回原档案
        return characters
    if not state:
        return characters
    merged = {name: (dict(info) if isinstance(info, Mapping) else info) for name, info in characters.items()}
    for key, fields in state.items():
        subject_type, subject_id = split_state_key(key)
        if subject_type not in ("character", "角色"):
            continue
        info = merged.get(subject_id)
        if not isinstance(info, dict):
            continue
        for field_name in ("status", "state", "life_status", "alive", "is_alive", "death_chapter", "died_chapter"):
            if field_name in fields:
                info[field_name] = fields[field_name]
    return merged


def check_all(
    novel_dir: Any,
    chapter: int,
    text: str,
    *,
    max_idle: int = DEFAULT_MAX_IDLE,
    core_gap: int = rules.ABSENT_CORE_GAP,
    other_gap: int = rules.ABSENT_OTHER_GAP,
    include_rules: bool = True,
) -> Dict[str, Any]:
    """完整连续性检查：句式规则 + 领域规则 + 伏笔账本，一次汇总。

    与 `check_chapter` 的返回结构一致，额外多一个 `rules` 字段（本次命中的
    规则 id 列表，去重排序），便于诊断与面板筛选。

    阈值参数（`max_idle` / `core_gap` / `other_gap`）留作显式注入；
    从配置读取的入口见 `app.application.consistency_policy.check_consistency`。
    """
    base = check_chapter(novel_dir, chapter, text)
    characters = load_characters(novel_dir)
    events = load_timeline(novel_dir)
    all_issues: List[ConsistencyIssue] = [_issue_from_rule(item, chapter) for item in (base.get("issues") or [])]

    if include_rules:
        # 时间线里的结构化状态变更（`changes`）优先于档案里的静态记录
        characters = _apply_state_to_characters(characters, novel_dir, chapter)
        extra: List[ConsistencyIssue] = []
        extra.extend(
            _issue_from_rule(raw, chapter) for raw in rules.check_dead_character_active(text, characters, chapter)
        )
        extra.extend(
            _issue_from_rule(raw, chapter)
            for raw in rules.check_absent_character(characters, events, chapter, core_gap=core_gap, other_gap=other_gap)
        )
        extra.extend(_issue_from_rule(raw, chapter) for raw in rules.check_timeline_regression(events, chapter))
        extra.extend(check_dormant_foreshadow(novel_dir, chapter, max_idle=max_idle))
        # 句式检查里已有的同一条（如时间线 sanity）不重复报：按 (rule_id, evidence, character) 去重
        seen = {(i.rule_id, i.evidence, i.character) for i in all_issues}
        for issue in extra:
            key = (issue.rule_id, issue.evidence, issue.character)
            if key in seen:
                continue
            seen.add(key)
            all_issues.append(issue)

    return {
        "ok": not any(i.severity == "high" for i in all_issues),
        "chapter": chapter,
        "issues": [i.as_dict() for i in all_issues],
        "summary": _summarize(all_issues, len(characters), len(events)),
        "rules": sorted({i.rule_id for i in all_issues if i.rule_id}),
        "checked": {
            "characters": bool(characters),
            "timeline": bool(events),
            "foreshadow": True,
            "rules": include_rules,
            # 设定一致性做不了，显式说明，别让人以为"没报就是没问题"
            "settings": "未检查（settings.json 尚未结构化）",
        },
    }


def format_issues(result: Dict[str, Any]) -> str:
    """渲染成人读文本。"""
    summary = result.get("summary") or {}
    lines = [
        f"一致性检查 · 第 {result.get('chapter', 0)} 章",
        f"核对 {summary.get('characters_checked', 0)} 个角色 / {summary.get('timeline_events', 0)} 条时间线事件",
        f"结果：{summary.get('high', 0)} 条疑似冲突 / {summary.get('low', 0)} 条待核对",
    ]
    if summary.get("info"):
        lines.append(f"提示：{summary['info']} 条（不阻断）")
    checked = result.get("checked") or {}
    if checked.get("settings"):
        lines.append(f"未覆盖：{checked['settings']}")

    issues = result.get("issues") or []
    if not issues:
        lines.append("")
        lines.append("✅ 未发现可定位的前后矛盾")
        return "\n".join(lines)

    for issue in issues:
        severity = str(issue.get("severity", "low") or "low")
        label = SEVERITY_LABELS.get(severity, severity)
        icon = SEVERITY_ICONS.get(severity, "")
        who = f"{issue.get('character', '')}：" if issue.get("character") else ""
        lines.append("")
        lines.append(
            f"[{icon}{label}] {issue.get('kind', '')} · {who}{issue.get('claimed', '')}"
            f"（档案：{issue.get('recorded', '')}）"
        )
        lines.append(f"    原句：{issue.get('evidence', '')}")
        if issue.get("note"):
            lines.append(f"    说明：{issue['note']}")
        if issue.get("suggestion"):
            lines.append(f"    建议：{issue['suggestion']}")
    return "\n".join(lines)
