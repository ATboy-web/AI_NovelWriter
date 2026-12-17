"""文风体检的展示模型：指标条 + 违规列表 + 原文定位（W3 面板用）。

## 为什么单独一层

`app.domain.prose.prose_lint` 产出的是"给了哪些问题"，面板要展示的却是：

- **指标条**：6 项可度量指标各自的实测值、阈值、是否越界（以及样本不足时明说跳过）；
- **违规列表**：按严重度排好序的条目（中文规则名、图标、原句、建议）；
- **点击定位**：把违规的原句片段还原成正文里的字符区间与 Tk Text 索引。

把这些计算留在 Tk 面板里，测试就得先建窗口；抽成纯函数后可以穷举阈值边界
（warning 与 ok 只差一条线），面板只负责把行渲染成控件。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Dict, List, Optional, Tuple

from app.application.prose_check import effective_prose_thresholds, lint_enabled, review_prose_lint
from app.domain.prose import LintReport, thresholds_for

__all__ = [
    "ISSUE_LABELS",
    "SEVERITY_LABELS",
    "IssueRow",
    "MetricRow",
    "ProseView",
    "build_prose_view",
    "issue_label",
    "locate_index",
    "locate_indices",
    "locate_span",
]

#: 违规规则 id → 面板上显示的中文规则名
ISSUE_LABELS: Dict[str, str] = {
    "omniscient_narration": "全知视角出戏词",
    "dialog_ratio_low": "对话占比偏低",
    "long_sentences": "超长句偏多",
    "paragraph_too_dense": "段落过密",
    "ai_adverb_density_high": "AI腔副词偏多",
    "transition_overuse": "句首过渡词偏多",
    "metaphor_overuse": "比喻偏多",
}

SEVERITY_LABELS: Dict[str, str] = {"critical": "阻断", "warning": "提示"}


def issue_label(code: str) -> str:
    """规则 id → 中文标签；未知 id 原样返回（新规则未登记也看得见）。"""
    text = str(code or "")
    return ISSUE_LABELS.get(text, text)


@dataclass(frozen=True)
class MetricRow:
    """一条指标条的数据。`bar_ratio` / `limit_ratio` 是柱宽与阈值刻度（0–1）。"""

    key: str
    label: str
    value: float
    display: str
    limit: Optional[float]
    limit_display: str
    bar_ratio: float
    limit_ratio: Optional[float]
    status: str
    hint: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @property
    def warn(self) -> bool:
        return self.status == "warn"


@dataclass(frozen=True)
class IssueRow:
    """违规列表的一行（`badge` 直接给 Treeview 的「程度」列）。"""

    index: int
    severity: str
    icon: str
    code: str
    label: str
    message: str
    evidence: str = ""
    suggestion: str = ""
    value: Optional[float] = None

    @property
    def badge(self) -> str:
        return f"{self.icon} {SEVERITY_LABELS.get(self.severity, self.severity)}"


@dataclass(frozen=True)
class ProseView:
    """一次体检在面板上的全部可展示状态。"""

    enabled: bool
    has_content: bool
    language: str
    summary: str
    metrics: Tuple[MetricRow, ...] = ()
    issues: Tuple[IssueRow, ...] = ()
    report: Optional[LintReport] = None


def _clamp01(value: float) -> float:
    return 0.0 if value <= 0 else 1.0 if value >= 1 else value


def _bar(value: float, limit: float) -> Tuple[float, Optional[float]]:
    """把实测值与阈值映射到同一根 0–1 的柱（留 25% 余量显示越界部分）。"""
    scale = max(float(value), float(limit), 1e-9) * 1.25
    return round(_clamp01(float(value) / scale), 4), round(_clamp01(float(limit) / scale), 4)


def _is_english(language: str) -> bool:
    return str(language or "").lower().startswith("en")


def _language_label(language: str) -> str:
    return "英文" if _is_english(language) else "中文"


def _merged_thresholds(report: LintReport, config: Any, genre: str) -> Dict[str, Any]:
    thresholds = thresholds_for(report.language)
    thresholds.update(effective_prose_thresholds(config, genre, report.language))
    return thresholds


def _metric_rows(report: LintReport, config: Any, genre: str) -> List[MetricRow]:
    metrics = report.metrics or {}
    thresholds = _merged_thresholds(report, config, genre)
    is_en = _is_english(report.language)
    char_unit = "词" if is_en else "字"
    #: 英文稿的「字数」指非空白字符数；密度分母同理，统一显示「千字符」
    char_label = "字符" if is_en else "字"
    density_unit = "千字符" if is_en else "千字"
    rows: List[MetricRow] = []

    def upper_row(key: str, label: str, value: float, limit: float, display: str, limit_display: str) -> MetricRow:
        bar, lim = _bar(value, limit)
        warn = value > limit
        return MetricRow(
            key=key,
            label=label,
            value=float(value),
            display=display,
            limit=float(limit),
            limit_display=limit_display,
            bar_ratio=bar,
            limit_ratio=lim,
            status="warn" if warn else "ok",
        )

    dialog = float(metrics.get("dialog_ratio", 0.0) or 0.0)
    dialog_min = float(thresholds.get("dialog_ratio_min", 0.0) or 0.0)
    bar, lim = _bar(dialog, dialog_min)
    min_chars = int(thresholds.get("min_chars_for_style", 0) or 0)
    chars = int(metrics.get("chars", 0) or 0)
    if chars < min_chars:
        dialog_status = "skip"
        dialog_hint = f"样本不足（需 ≥{min_chars} {char_label}），暂不判定"
    elif dialog < dialog_min:
        dialog_status = "warn"
        dialog_hint = ""
    else:
        dialog_status = "ok"
        dialog_hint = ""
    rows.append(
        MetricRow(
            key="dialog_ratio",
            label="对话占比",
            value=dialog,
            display=f"{dialog:.0%}",
            limit=dialog_min,
            limit_display=f"下限 {dialog_min:.0%}",
            bar_ratio=bar,
            limit_ratio=lim,
            status=dialog_status,
            hint=dialog_hint,
        )
    )

    sentence_max = int(thresholds.get("sentence_max", 0) or 0)
    max_sentence = int(metrics.get("max_sentence_len", 0) or 0)
    max_row = upper_row(
        "max_sentence_len",
        "最长句",
        max_sentence,
        sentence_max,
        f"{max_sentence} {char_unit}",
        f"上限 {sentence_max} {char_unit}",
    )
    # 规则判的是「超长句占比 > 20%」而非单句超限：孤立一个长句不应标黄成警告，
    # 否则摘要写「未发现违规」而指标条发黄，读者会以为体检自相矛盾；降为 info。
    if max_row.status == "warn" and not any(issue.code == "long_sentences" for issue in report.issues):
        max_row = replace(max_row, status="info", hint="单句超限，未达占比")
    rows.append(max_row)

    para_max = int(thresholds.get("para_max", 0) or 0)
    max_para = int(metrics.get("max_para_sentences", 0) or 0)
    rows.append(
        upper_row(
            "max_para_sentences",
            "段内最多句数",
            max_para,
            para_max,
            f"{max_para} 句",
            f"上限 {para_max} 句",
        )
    )

    for key, label, limit_key in (
        ("ai_adverb_density", "AI腔副词密度", "ai_adverb_max_per_1000"),
        ("transition_density", "句首过渡词密度", "transition_max_per_1000"),
        ("metaphor_density", "比喻密度", "metaphor_max_per_1000"),
    ):
        value = float(metrics.get(key, 0.0) or 0.0)
        limit = float(thresholds.get(limit_key, 0.0) or 0.0)
        rows.append(
            upper_row(
                key,
                label,
                value,
                limit,
                f"{value:.1f}/{density_unit}",
                f"上限 {limit:.1f}/{density_unit}",
            )
        )
    return rows


def _issue_rows(report: LintReport) -> List[IssueRow]:
    """critical 排在前面；同严重度保持规则原顺序（稳定排序）。"""
    ordered = sorted(
        enumerate(report.issues or ()),
        key=lambda pair: (0 if pair[1].severity == "critical" else 1, pair[0]),
    )
    rows: List[IssueRow] = []
    for index, (_original, issue) in enumerate(ordered):
        severity = "critical" if issue.severity == "critical" else "warning"
        rows.append(
            IssueRow(
                index=index,
                severity=severity,
                icon="🔴" if severity == "critical" else "🟡",
                code=str(issue.code or ""),
                label=issue_label(issue.code),
                message=str(issue.message or ""),
                evidence=str(issue.evidence or ""),
                suggestion=str(issue.suggestion or ""),
                value=issue.value,
            )
        )
    return rows


def _summary(report: LintReport, issues: List[IssueRow]) -> str:
    metrics = report.metrics or {}
    chars = int(metrics.get("chars", 0) or 0)
    sentences = int(metrics.get("sentence_count", 0) or 0)
    lang = _language_label(report.language)
    char_label = "字符" if _is_english(report.language) else "字"
    if not issues:
        return f"{chars} {char_label} · {sentences} 句 · {lang} · 未发现违规"
    critical = sum(1 for row in issues if row.severity == "critical")
    warnings = len(issues) - critical
    return f"{chars} {char_label} · {sentences} 句 · {lang} · {len(issues)} 项违规（阻断 {critical} / 提示 {warnings}）"


def build_prose_view(content: str, *, config: Any = None, genre: str = "") -> ProseView:
    """把正文变成面板视图模型；开关关闭 / 空文本 / 无违规都有明确状态。"""
    body = str(content or "")
    if not lint_enabled(config):
        return ProseView(
            enabled=False,
            has_content=bool(body.strip()),
            language="zh",
            summary="文风体检已关闭（prose_lint_enabled=False）",
        )
    if not body.strip():
        return ProseView(
            enabled=True,
            has_content=False,
            language="zh",
            summary="没有可体检的正文",
        )
    report = review_prose_lint(body, config=config, genre=genre)
    if report is None:  # pragma: no cover - 开关已在上方判过；防御配置在两次读之间变化
        return ProseView(
            enabled=False,
            has_content=True,
            language="zh",
            summary="文风体检已关闭（prose_lint_enabled=False）",
        )
    issues = _issue_rows(report)
    return ProseView(
        enabled=True,
        has_content=True,
        language=report.language,
        summary=_summary(report, issues),
        metrics=tuple(_metric_rows(report, config, genre)),
        issues=tuple(issues),
        report=report,
    )


def locate_span(content: str, evidence: str) -> Optional[Tuple[int, int]]:
    """在正文里找违规原句的字符区间；找不到返回 `None`。

    先整段精确找；`evidence` 可能被 `_first_snippet` 截断/折叠过首尾空白，
    再退化到逐行（长度 ≥4）查找 —— 太短的行会把无关文本匹配进来，不做。
    """
    body = str(content or "")
    needle = str(evidence or "").strip()
    if not body or not needle:
        return None
    start = body.find(needle)
    if start >= 0:
        return start, start + len(needle)
    for line in needle.splitlines():
        part = line.strip()
        if len(part) >= 4:
            start = body.find(part)
            if start >= 0:
                return start, start + len(part)
    return None


def locate_index(content: str, offset: int) -> str:
    """一维字符偏移 → Tk Text 的 `"行.列"` 索引（行从 1 起，列从 0 起）。"""
    body = str(content or "")
    try:
        position = int(offset)
    except (TypeError, ValueError):
        position = 0
    position = max(0, min(position, len(body)))
    line = body.count("\n", 0, position) + 1
    last_newline = body.rfind("\n", 0, position)
    column = position if last_newline < 0 else position - last_newline - 1
    return f"{line}.{column}"


def locate_indices(content: str, evidence: str) -> Optional[Tuple[str, str]]:
    """原句 → Tk Text 的 `(起始索引, 结束索引)`；找不到返回 `None`。"""
    span = locate_span(content, evidence)
    if span is None:
        return None
    start, end = span
    return locate_index(content, start), locate_index(content, end)
