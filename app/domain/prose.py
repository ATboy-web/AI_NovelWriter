"""散文质量规则（纯函数，只读参数）。

## 为什么在 domain

这些判断与"用哪个模型""存到哪"无关，是**文本本身的性质**：
一句结尾到底算不算断在半句，是可以在纸面上判定的。
放进 domain 之后，它可以在任何上下文里被穷举测试（不需要 Agent、不需要网络）。

## 两块内容

1. **终稿形态守卫**（`looks_truncated` / `looks_like_planning`）：判断一段模型输出
   到底是不是小说正文、有没有断在半句；
2. **确定性文风体检**（`prose_metrics` / `prose_lint`）：不调模型的"体检表" ——
   字数、对话占比、句长分布、段落密度、AI 腔副词与过渡词密度、比喻密度。
   它给审校阶段一份**可复现**的输入：同一段文字永远得到同一份报告
   （模型评审有随机性，工具检测没有）。

## 阈值口径

阈值集中在 `DEFAULT_THRESHOLDS`（中文）/ `DEFAULT_THRESHOLDS_EN`（英文），
调用方可以传部分覆盖（`prose_lint(text, {"sentence_max": 30})`）。
**刻意分语言**：英文以"词"计句长、对话占比阈值也低得多，拿中文阈值套英文
会把每句都判成超长句。

首版只有 `critical` 级会阻断生成（全知视角出戏词 `omniscient_narration`）；
其余（对话偏少、长句偏多、段落过密、副词/过渡词/比喻过密）都是 `warning`，
只作为审校输入与提示 —— 文风偏好因题材而异，硬拦会误伤。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "AI_ADVERBS_ZH",
    "DEFAULT_THRESHOLDS",
    "DEFAULT_THRESHOLDS_EN",
    "LintIssue",
    "LintReport",
    "METAPHOR_MARKERS_ZH",
    "OMNISCIENT_TERMS_ZH",
    "PLANNING_STRONG",
    "PLANNING_WEAK",
    "TRANSITION_BLACKLIST_ZH",
    "detail_retention",
    "detect_language",
    "looks_like_planning",
    "looks_truncated",
    "protected_details",
    "prose_lint",
    "prose_metrics",
    "strip_invisible_chars",
    "thresholds_for",
]


#: 不可见字符：零宽/方向控制/词连接/变体选择等（模型输出"暗记"、剪藏残留常见）。
#: 参考 deai-writing 的字符级门禁：正文里出现它们没有任何正当用途，直接清掉。
_INVISIBLE_CHARS_RE = re.compile(
    "[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\ufe00-\ufe0f\U000e0000-\U000e007f]"
)


def strip_invisible_chars(text: str) -> str:
    """移除不可见 Unicode 字符（零宽、bidi 控制、变体选择符等）。非字符串原样按空串处理。"""
    if not text:
        return ""
    if not isinstance(text, str):
        return ""
    return _INVISIBLE_CHARS_RE.sub("", text)


_PROTECTED_NUMBER_RE = re.compile(r"(?<!\d)\d+(?:\.\d+)?(?!\d)")
_PROTECTED_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{2,}")
_PROTECTED_QUOTE_RE = re.compile(r"[“\"「『《]([^”\"」』》\n]{1,12})[”\"」』》]")


def protected_details(text: str, names: Optional[Sequence[str]] = None) -> set[str]:
    """抽出修订时不应丢失的「硬细节」：角色名、数字、英文术语、短引号原话。

    为什么只取这些而不是全部实词：修订会合理改写措辞；但**专名/数字/短引语**
    一旦没了就是事实变化（ZeroSlop 的 source-detail gate 思路）。
    """
    body = text or ""
    tokens: set[str] = set()
    tokens.update(match.group(0) for match in _PROTECTED_NUMBER_RE.finditer(body) if len(match.group(0)) <= 20)
    # 只保护"像一个词"的英文术语：3–40 字符。超长连续字母（如测试里的 "xxxx…"）不是事实细节
    tokens.update(match.group(0) for match in _PROTECTED_LATIN_RE.finditer(body) if 3 <= len(match.group(0)) <= 40)
    tokens.update(match.group(1).strip() for match in _PROTECTED_QUOTE_RE.finditer(body))
    for name in names or ():
        cleaned = str(name or "").strip()
        if cleaned and cleaned in body:
            tokens.add(cleaned)
    return {token for token in tokens if token}


def detail_retention(
    original: str, revised: str, names: Optional[Sequence[str]] = None
) -> Tuple[bool, float, List[str]]:
    """修订稿是否保住了原文的硬细节（返回 `(是否通过, 保留比例, 丢失清单)`）。

    阈值 0.8：允许修订删一点冗余提及，但丢失超过两成（且至少 1 个）即视为
    "改坏了事实"，调用方应回退原文而不是把丢信息的稿子交给用户。
    """
    tokens = protected_details(original, names)
    if not tokens:
        return True, 1.0, []
    revised_body = revised or ""
    missing = sorted(token for token in tokens if token not in revised_body)
    kept = len(tokens) - len(missing)
    ratio = kept / len(tokens)
    return ratio >= 0.8, ratio, missing


def looks_truncated(text: str) -> bool:
    """判断文本末尾是否**明显断在半句**（而不是"只是没以句号结尾"）。

    判据刻意保守 —— 只有同时满足"没有句末标点"且"末尾字符不可能收尾"
    才返回 `True`。因为**误判的代价不对称**：
    漏判一个真断句 ⇒ 结尾略突兀；误判一个完整结尾 ⇒ 追加一段无关文字、
    把好结尾改坏（即烂尾）。后者严重得多。
    """
    tail = (text or "").rstrip()
    if not tail:
        return False
    last = tail[-1]
    # 能收尾的字符：句末标点 + 引号 + 省略号 + 破折号 + 英文句点
    closers = set("。！？…—.!?~」』】》\"'")
    if last in closers:
        return False
    # 中文逗号/顿号/分号/冒号结尾 ⇒ 明确还在句中
    if last in set("，、；：,;:"):
        return True
    # 其余（多为汉字或字母）⇒ 无法确定，按"完整"处理（见上面的代价不对称）
    return False


PLANNING_STRONG = (
    "用户希望我",
    "用户要求续写",
    "用户要求我",
    "字数控制",
    "正文开始",
    "让我起草",
    "这个感觉方向",
    "我倾向于：",
    "具体设计：",
    "字数控制在",
)
PLANNING_WEAK = (
    "让我想想",
    "让我再想",
    "让我回顾",
    "让我理一下",
    "让我构思",
    "或者更好",
    "或者更直接",
    "那我尽量",
    "这就悬了",
    "嗯，这",
    "好，我这样写",
    "我需要写约",
    "让我写一个更自然",
)


def looks_like_planning(text: str) -> bool:
    """判断文本是否是模型的**创作规划/内心独白**，而不是小说正文。

    为什么不能只看长度或只看一个词：
    - 正文里可以有 `"让我想想。"`（角色对白）——单命中会误杀；
    - 规划文字的特征是**成片出现**的元话语（"用户希望我…""或者更好…""字数控制…"）。

    因此判据：
    1. 任一强特征词出现 ⇒ 是规划；
    2. 弱特征词命中 ≥2 个 ⇒ 是规划；
    3. ≥3 行以全角括号包裹（`（他先回杂役房…）` 这类舞台说明）⇒ 是规划。
    """
    body = text or ""
    if not body.strip():
        return False
    if any(marker in body for marker in PLANNING_STRONG):
        return True
    weak_hits = sum(1 for marker in PLANNING_WEAK if marker in body)
    if weak_hits >= 2:
        return True
    bracket_lines = sum(
        1 for line in body.splitlines() if line.strip().startswith("（") and line.strip().endswith("）")
    )
    return bracket_lines >= 3


# ====================================================================== 确定性文风体检

#: 中文 AI 腔副词（高频出现通常意味着"模型味的描写"）
AI_ADVERBS_ZH: Tuple[str, ...] = (
    "仿佛",
    "似乎",
    "不禁",
    "不由得",
    "竟然",
    "居然",
    "缓缓",
    "微微",
    "淡淡",
    "显然",
    "其实",
    "几乎",
)

#: 全知视角出戏词（作者旁白/对读者说话）—— 首版唯一会**阻断**（critical）的规则
OMNISCIENT_TERMS_ZH: Tuple[str, ...] = (
    "读者可能会想",
    "读者不禁",
    "不得不说",
    "众所周知",
    "显而易见",
    "毫无疑问",
    "值得一提的是",
    "不可否认",
    "可以想象",
)

#: 句首滥用过渡词（只统计出现在句首的；句中自然使用不算）
TRANSITION_BLACKLIST_ZH: Tuple[str, ...] = (
    "然而",
    "不过",
    "尽管如此",
    "与此同时",
    "总而言之",
    "综上所述",
    "换句话说",
    "因此",
)

#: 比喻标记（中文）
METAPHOR_MARKERS_ZH: Tuple[str, ...] = ("仿佛", "似乎", "犹如", "宛如", "好似", "如同", "像是", "似的")

#: 中文默认阈值
DEFAULT_THRESHOLDS: Dict[str, Any] = {
    #: 对话占比下限（引号内非空白字符 / 全文非空白字符）
    "dialog_ratio_min": 0.40,
    #: 单句字数上限（中文按字计）—— 超过即"超长句"
    "sentence_max": 25,
    #: 超长句占比上限
    "long_sentence_ratio_max": 0.20,
    #: 单段句子数上限（一段塞超过这么多句 = 墙段）
    "para_max": 3,
    #: AI 腔副词密度上限（每千字）
    "ai_adverb_max_per_1000": 8.0,
    #: 句首过渡词密度上限（每千字）
    "transition_max_per_1000": 6.0,
    #: 比喻密度上限（每千字）
    "metaphor_max_per_1000": 12.0,
    #: 文本短于此长度时不做"对话占比"这类比例判断（几百字的片段比例没有意义）
    "min_chars_for_style": 300,
    "ai_adverbs": AI_ADVERBS_ZH,
    "omniscient_terms": OMNISCIENT_TERMS_ZH,
    "transition_blacklist": TRANSITION_BLACKLIST_ZH,
    "metaphor_markers": METAPHOR_MARKERS_ZH,
}

#: 英文默认阈值：句长按**词**计、对话占比阈值更低（英文小说对白占比天然低于中文网文）
DEFAULT_THRESHOLDS_EN: Dict[str, Any] = {
    "dialog_ratio_min": 0.25,
    "sentence_max": 30,
    "long_sentence_ratio_max": 0.20,
    "para_max": 4,
    "ai_adverb_max_per_1000": 8.0,
    "transition_max_per_1000": 6.0,
    "metaphor_max_per_1000": 15.0,
    "min_chars_for_style": 600,
    "ai_adverbs": ("however", "moreover", "furthermore", "actually", "basically", "clearly", "simply", "indeed"),
    "omniscient_terms": ("the reader may", "as you know", "it is worth noting", "needless to say"),
    "transition_blacklist": ("however", "moreover", "furthermore", "in addition", "therefore", "overall"),
    "metaphor_markers": ("like", "as if", "as though", "seemed like"),
}


def thresholds_for(language: str) -> Dict[str, Any]:
    """按语言取一份阈值的**副本**（调用方可以放心改）。"""
    base = DEFAULT_THRESHOLDS_EN if str(language or "").lower().startswith("en") else DEFAULT_THRESHOLDS
    return dict(base)


@dataclass(frozen=True)
class LintIssue:
    """一条文风体检结论。`value` 是触发该条的实测值（便于面板显示"12.5 低 vs 阈值 0.40"）。"""

    code: str
    severity: str
    message: str
    evidence: str = ""
    suggestion: str = ""
    value: Optional[float] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "evidence": self.evidence,
            "suggestion": self.suggestion,
            "value": self.value,
        }


@dataclass
class LintReport:
    """一次体检的结果：指标 + 结论列表。"""

    language: str = "zh"
    metrics: Dict[str, Any] = field(default_factory=dict)
    issues: List[LintIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """没有任何结论（包括 warning）才算"干净"。"""
        return not self.issues

    @property
    def blocking(self) -> List[LintIssue]:
        """阻断级结论（只有 `critical`）。"""
        return [issue for issue in self.issues if issue.severity == "critical"]

    @property
    def has_critical(self) -> bool:
        return any(issue.severity == "critical" for issue in self.issues)

    def warnings(self) -> List[LintIssue]:
        return [issue for issue in self.issues if issue.severity == "warning"]

    def codes(self) -> List[str]:
        return [issue.code for issue in self.issues]

    def as_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "language": self.language,
            "metrics": dict(self.metrics),
            "blocking": [issue.as_dict() for issue in self.blocking],
            "blocking_codes": [issue.code for issue in self.blocking],
            "issues": [issue.as_dict() for issue in self.issues],
        }

    def format_text(self) -> str:
        """渲染成人读文本（审校输入/面板用）。英文稿的单位用「字符 / 词」。"""
        metrics = self.metrics
        is_en = str(self.language or "").lower().startswith("en")
        char_label = "字符" if is_en else "字数"
        length_unit = "词" if is_en else "字"
        lines = [
            "文风体检",
            (
                f"{char_label} {metrics.get('chars', 0)} / 对话占比 {metrics.get('dialog_ratio', 0):.0%}"
                f" / 平均句长 {metrics.get('avg_sentence_len', 0)} {length_unit}"
                f" / 最长句 {metrics.get('max_sentence_len', 0)} {length_unit}"
                f" / 短句占比 {metrics.get('short_sentence_ratio', 0):.0%}"
            ),
        ]
        for issue in self.issues:
            mark = "🔴" if issue.severity == "critical" else "🟡"
            lines.append(f"{mark} [{issue.code}] {issue.message}")
            if issue.suggestion:
                lines.append(f"    建议：{issue.suggestion}")
        if not self.issues:
            lines.append("✅ 未发现明显文风问题")
        return "\n".join(lines)


#: 中文引号配对：开 → 闭
_QUOTE_PAIRS: Dict[str, str] = {"“": "”", "「": "」", "『": "』", "‘": "’"}

#: 句末标点（中英共用）
_SENTENCE_ENDS = set("。！？!?…\n")


def _cjk_ratio(text: str) -> float:
    """文本里汉字占非空白字符的比例（用于语言判定）。"""
    compact = re.sub(r"\s+", "", text or "")
    if not compact:
        return 0.0
    cjk = sum(1 for ch in compact if "\u4e00" <= ch <= "\u9fff")
    return cjk / len(compact)


def detect_language(text: str) -> str:
    """粗判语言：汉字占比 ≥ 15% 记 `zh`，否则 `en`。空文本按 `zh`（默认阈值）。"""
    body = text or ""
    if not body.strip():
        return "zh"
    return "zh" if _cjk_ratio(body) >= 0.15 else "en"


def _split_sentences(text: str, language: str) -> List[str]:
    """切句：中文按句末标点与换行；英文按 `.!?` 后跟空白或换行。"""
    body = text or ""
    if language == "en":
        parts = re.split(r"(?<=[.!?])\s+|\n+", body)
        return [part.strip() for part in parts if part.strip()]
    found: List[str] = []
    buffer: List[str] = []
    for char in body:
        if char in "\r\n":
            if buffer:
                found.append("".join(buffer).strip())
                buffer = []
            continue
        buffer.append(char)
        if char in _SENTENCE_ENDS:
            sentence = "".join(buffer).strip()
            if sentence:
                found.append(sentence)
            buffer = []
    if buffer:
        found.append("".join(buffer).strip())
    return [s for s in found if s]


def _sentence_length(sentence: str, language: str) -> int:
    """句长：中文按非空白字符数；英文按词数。"""
    if language == "en":
        return len(sentence.split())
    return len(re.sub(r"\s+", "", sentence))


def _dialog_chars(text: str) -> int:
    """引号内的非空白字符数（不处理嵌套引号 —— 小说正文里几乎不出现）。"""
    total = 0
    closer = ""
    for char in text or "":
        if closer:
            if char == closer:
                closer = ""
            elif not char.isspace():
                total += 1
            continue
        if char in _QUOTE_PAIRS:
            closer = _QUOTE_PAIRS[char]
        elif char == '"':
            closer = '"'
    return total


def _count_terms(text: str, terms: Sequence[str]) -> Dict[str, int]:
    """逐词计数（只保留命中过的）。空词条跳过。"""
    hits: Dict[str, int] = {}
    for term in terms or ():
        if not term:
            continue
        count = text.count(term)
        if count:
            hits[term] = count
    return hits


def _density(count: int, chars: int) -> float:
    """每千字密度（保留两位小数）。"""
    if chars <= 0:
        return 0.0
    return round(count * 1000.0 / chars, 2)


def _first_snippet(text: str, needle: str, width: int = 30) -> str:
    """取命中词所在的一小段原文作为证据。找不到返回空串。

    先按原样找；英文场景下命中词被转成小写后再找时，退回不区分大小写定位。
    """
    index = text.find(needle)
    if index < 0 and needle:
        index = text.lower().find(str(needle).lower())
    if index < 0:
        return ""
    start = max(0, index - width // 3)
    return text[start : start + width].strip()


def _analyze(
    body: str, language: str, config: Mapping[str, Any]
) -> Tuple[Dict[str, Any], List[str], List[int], List[int]]:
    """一次扫描算出全部指标与中间结果（`prose_metrics` 与 `prose_lint` 共用）。"""
    chars = len(re.sub(r"\s+", "", body))
    paragraphs = [line.strip() for line in body.splitlines() if line.strip()]
    sentences = _split_sentences(body, language)
    lengths = [_sentence_length(sentence, language) for sentence in sentences]
    para_sentence_counts = [len(_split_sentences(para, language)) for para in paragraphs]
    dialog_chars = _dialog_chars(body)
    # 英文词表是小写，正文里句首的 However / The reader may 首字母大写 ⇒ 英文不区分大小写匹配；
    # 中文没有大小写，原样匹配（也避免逐字复制正文带来的额外开销）。
    fold = language == "en"

    def _terms(key: str) -> Sequence[str]:
        raw = config.get(key) or ()
        return [str(term).lower() for term in raw if term] if fold else raw

    haystack = body.lower() if fold else body
    adverb_hits = _count_terms(haystack, _terms("ai_adverbs"))
    transition_terms = _terms("transition_blacklist")
    transition_hits = 0
    for sentence in sentences:
        head = sentence.lower() if fold else sentence
        if any(head.startswith(term) for term in transition_terms):
            transition_hits += 1
    metaphor_hits = _count_terms(haystack, _terms("metaphor_markers"))

    # 节奏指标（参考 writing-loop 的句长分布/短句落锤口径，用于提示词与评估而非硬拦）
    short_limit = 8 if language == "en" else 12
    short_count = sum(1 for length in lengths if 0 < length <= short_limit)
    mean_len = sum(lengths) / len(lengths) if lengths else 0.0
    variance = sum((length - mean_len) ** 2 for length in lengths) / len(lengths) if lengths else 0.0

    metrics: Dict[str, Any] = {
        "language": language,
        "chars": chars,
        "paragraph_count": len(paragraphs),
        "sentence_count": len(sentences),
        "avg_sentence_len": round(mean_len, 1) if lengths else 0.0,
        "max_sentence_len": max(lengths) if lengths else 0,
        "short_sentence_ratio": round(short_count / len(lengths), 3) if lengths else 0.0,
        "sentence_len_cv": round((variance**0.5) / mean_len, 2) if mean_len else 0.0,
        "max_para_sentences": max(para_sentence_counts) if para_sentence_counts else 0,
        "dialog_ratio": round(dialog_chars / chars, 3) if chars else 0.0,
        "ai_adverb_density": _density(sum(adverb_hits.values()), chars),
        "transition_density": _density(transition_hits, chars),
        "metaphor_density": _density(sum(metaphor_hits.values()), chars),
    }
    return metrics, sentences, lengths, para_sentence_counts


def prose_metrics(text: str, language: Optional[str] = None) -> Dict[str, Any]:
    """确定性文风指标（不调模型）。

    返回键：`language / chars / paragraph_count / sentence_count / avg_sentence_len /
    max_sentence_len / max_para_sentences / dialog_ratio / ai_adverb_density /
    transition_density / metaphor_density`。
    """
    body = text or ""
    lang = language or detect_language(body)
    metrics, _sentences, _lengths, _paras = _analyze(body, lang, thresholds_for(lang))
    return metrics


def _threshold_float(config: Mapping[str, Any], base: Mapping[str, Any], key: str, fallback: float) -> float:
    """取浮点阈值；非法值退回语言默认（`base`）里的同名值或 `fallback`。

    阈值可被用户配置覆盖（`prose_lint_genre_thresholds` / 调用方入参）。
    旧实现直接 `float(config.get(...))`：配置被手改成 `"30%"`、`null`、
    `"abc"` 之类非数字时抛 `ValueError` —— 体检在展示层被当成"体检失败"，
    整份报告消失（一个坏配置废掉整条链）。这里对单键做容错，其余键照常生效。
    """
    raw = config.get(key, base.get(key, fallback))
    try:
        return float(raw)
    except (TypeError, ValueError):
        return float(base.get(key, fallback))


def _threshold_int(config: Mapping[str, Any], base: Mapping[str, Any], key: str, fallback: int) -> int:
    """取整数阈值（容错口径同 `_threshold_float`；`"25.0"` 这类值也能接受）。"""
    return int(_threshold_float(config, base, key, float(fallback)))


def prose_lint(
    text: str,
    thresholds: Optional[Mapping[str, Any]] = None,
    *,
    language: Optional[str] = None,
) -> LintReport:
    """对一段正文做确定性文风体检。

    `thresholds` 只需给出要覆盖的键（其余取语言默认）。
    空文本返回空报告（不报"对话占比过低"这种对空串无意义的问题）。
    """
    body = text or ""
    lang = language or detect_language(body)
    base = thresholds_for(lang)
    config = dict(base)
    if thresholds:
        config.update(dict(thresholds))
    metrics, sentences, lengths, para_sentence_counts = _analyze(body, lang, config)
    chars = metrics["chars"]
    issues: List[LintIssue] = []
    if chars <= 0:
        return LintReport(language=lang, metrics=metrics, issues=issues)

    # 1) 全知视角出戏词 —— 唯一 critical：作者旁白直接打破沉浸，且可直接删改
    fold = lang == "en"
    length_unit = "词" if fold else "字"
    density_unit = "千字符" if fold else "千字"
    haystack = body.lower() if fold else body
    omni_terms = config.get("omniscient_terms") or ()
    omni_hits = [
        (str(term).lower() if fold else term)
        for term in omni_terms
        if term and (str(term).lower() if fold else term) in haystack
    ]
    if omni_hits:
        issues.append(
            LintIssue(
                code="omniscient_narration",
                severity="critical",
                message=f"出现全知视角出戏词：{'、'.join(omni_hits[:5])}",
                evidence=_first_snippet(body, omni_hits[0]),
                suggestion="删去作者旁白，或改写为角色视角内的感知与推测",
                value=float(len(omni_hits)),
            )
        )

    # 2) 对话占比（只在足够长的文本上判）
    min_chars = _threshold_int(config, base, "min_chars_for_style", 300)
    dialog_ratio = float(metrics["dialog_ratio"])
    dialog_min = _threshold_float(config, base, "dialog_ratio_min", 0.40)
    if chars >= min_chars and dialog_ratio < dialog_min:
        issues.append(
            LintIssue(
                code="dialog_ratio_low",
                severity="warning",
                message=f"对话占比 {dialog_ratio:.0%} 低于下限 {dialog_min:.0%}",
                suggestion="增加人物对白、缩短纯说明段落；若本章本就是独处/战斗，可忽略",
                value=dialog_ratio,
            )
        )

    # 3) 超长句
    sentence_max = _threshold_int(config, base, "sentence_max", 25)
    over = [(sentence, length) for sentence, length in zip(sentences, lengths) if length > sentence_max]
    if sentences:
        ratio = len(over) / len(sentences)
        long_ratio_max = _threshold_float(config, base, "long_sentence_ratio_max", 0.20)
        if ratio > long_ratio_max:
            longest = max(over, key=lambda pair: pair[1])[0] if over else ""
            issues.append(
                LintIssue(
                    code="long_sentences",
                    severity="warning",
                    message=(
                        f"{len(over)}/{len(sentences)} 句超过 {sentence_max} {length_unit}（占比 {ratio:.0%}，"
                        f"上限 {long_ratio_max:.0%}）"
                    ),
                    evidence=longest[:40],
                    suggestion="把长句拆成短句，或在中间加动作/停顿",
                    value=round(ratio, 3),
                )
            )

    # 4) 段落过密
    para_max = _threshold_int(config, base, "para_max", 3)
    dense = [count for count in para_sentence_counts if count > para_max]
    if dense:
        issues.append(
            LintIssue(
                code="paragraph_too_dense",
                severity="warning",
                message=f"{len(dense)} 个段落塞了超过 {para_max} 句（最多一段 {max(dense)} 句）",
                suggestion="在段内动作/视角切换处断行，一段只推进一个节拍",
                value=float(max(dense)),
            )
        )

    # 5) AI 腔副词密度
    adverb_terms = (
        [str(term).lower() for term in (config.get("ai_adverbs") or ()) if term]
        if fold
        else (config.get("ai_adverbs") or ())
    )
    adverb_hits = _count_terms(haystack, adverb_terms)
    adverb_density = float(metrics["ai_adverb_density"])
    adverb_max = _threshold_float(config, base, "ai_adverb_max_per_1000", 8.0)
    if adverb_density > adverb_max:
        top = sorted(adverb_hits.items(), key=lambda pair: (-pair[1], pair[0]))[:5]
        issues.append(
            LintIssue(
                code="ai_adverb_density_high",
                severity="warning",
                message=(f"AI 腔副词密度 {adverb_density} / {density_unit}（上限 {adverb_max}）"),
                evidence="、".join(f"{term}×{count}" for term, count in top),
                suggestion="删掉不承担信息的副词，改用具体动作或细节",
                value=adverb_density,
            )
        )

    # 6) 句首过渡词密度
    transition_density = float(metrics["transition_density"])
    transition_max = _threshold_float(config, base, "transition_max_per_1000", 6.0)
    if transition_density > transition_max:
        issues.append(
            LintIssue(
                code="transition_overuse",
                severity="warning",
                message=(f"句首过渡词密度 {transition_density} / {density_unit}（上限 {transition_max}）"),
                suggestion=(
                    "删去句首的 However / Moreover / Therefore，让句子靠语义衔接"
                    if fold
                    else "删去句首的『然而/不过/因此』，让句子靠语义衔接"
                ),
                value=transition_density,
            )
        )

    # 7) 比喻密度
    metaphor_terms = (
        [str(term).lower() for term in (config.get("metaphor_markers") or ()) if term]
        if fold
        else (config.get("metaphor_markers") or ())
    )
    metaphor_hits = _count_terms(haystack, metaphor_terms)
    metaphor_density = float(metrics["metaphor_density"])
    metaphor_max = _threshold_float(config, base, "metaphor_max_per_1000", 12.0)
    if metaphor_density > metaphor_max:
        top = sorted(metaphor_hits.items(), key=lambda pair: (-pair[1], pair[0]))[:5]
        issues.append(
            LintIssue(
                code="metaphor_overuse",
                severity="warning",
                message=(f"比喻密度 {metaphor_density} / {density_unit}（上限 {metaphor_max}）"),
                evidence="、".join(f"{term}×{count}" for term, count in top),
                suggestion="保留最新鲜的一两处比喻，其余改成直接描写",
                value=metaphor_density,
            )
        )

    return LintReport(language=lang, metrics=metrics, issues=issues)
