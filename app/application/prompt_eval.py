"""提示词/成稿离线评估：一组可复现的量化指标，用于改提示词前后对比。

## 为什么

此前只有"提示词字数基线"（锁定成本），没有"成稿质量"口径 —— 改提示词只能靠感觉。
这里把已有确定性资产（文风体检、hard/soft 反 AI 腔规则、事实守恒、重复段落）拼成
一份**可机读**评分卡，任何固定样例集（正例/反例）都能跑出同口径数字：

- `lint_issue_count` / `critical_issue_count`：确定性文风体检命中数（越低越好）
- `slop_hard` / `slop_soft`：反 AI 腔分级命中（hard 才扣分，soft 只提示）
- `short_sentence_ratio` / `sentence_len_cv` / `avg_sentence_len`：节奏多样性
  （参考 writing-loop：既反对通篇超长句，也反对碎句成瘾）
- `duplicate_paragraph_ratio`：重复段落（凑字数/复读）
- `detail_ok` / `detail_ratio`：与参考原文相比，角色名/数字/短引语的守恒率
  （参考 ZeroSlop 的 source-detail gate，用于评估修订提示词）

不调用任何模型；用 `scripts/eval_prompts.py` 可批量跑文件。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from app.domain.prose import detail_retention, prose_lint
from app.writing_skills import AntiSlopProcessor, split_slop_issues

__all__ = ["collect_slop_issues", "duplicate_paragraph_ratio", "evaluate_sample", "evaluate_samples"]


def _flatten_slop(checked: Any) -> List[str]:
    issues: List[str] = []
    if isinstance(checked, dict):
        for key, values in checked.items():
            if key == "suggestions" or not isinstance(values, list):
                continue
            issues.extend(str(item) for item in values)
    return issues


def collect_slop_issues(text: str) -> List[str]:
    """跑确定性反 AI 腔词表，返回全部命中（含 soft；调用方可再按 `split_slop_issues` 分级）。"""
    try:
        checked = AntiSlopProcessor().check_text(text or "")
    except Exception:  # noqa: BLE001 - 评估工具不该因词表坏掉中断
        return []
    return _flatten_slop(checked)


def duplicate_paragraph_ratio(text: str) -> float:
    """重复段落占比（相同/仅空白不同的长段落 ≥ 20 字的重复次数 / 总段落数）。"""
    paragraphs = [re.sub(r"\s+", "", para) for para in (text or "").splitlines() if len(para.strip()) >= 20]
    if not paragraphs:
        return 0.0
    seen: set[str] = set()
    duplicates = 0
    for para in paragraphs:
        if para in seen:
            duplicates += 1
        else:
            seen.add(para)
    return round(duplicates / len(paragraphs), 3)


def evaluate_sample(
    text: str,
    *,
    reference: str = "",
    names: Optional[Sequence[str]] = None,
    language: Optional[str] = None,
) -> Dict[str, Any]:
    """对一段成稿算评估分；`reference` 非空时附带事实守恒率（比较 text 是否保住原文细节）。"""
    body = text or ""
    report = prose_lint(body, language=language)
    slop_issues = collect_slop_issues(body)
    hard, soft = split_slop_issues(slop_issues)
    metrics = report.metrics
    card: Dict[str, Any] = {
        "chars": int(metrics.get("chars", 0)),
        "sentence_count": int(metrics.get("sentence_count", 0)),
        "lint_issue_count": len(report.issues),
        "critical_issue_count": sum(1 for issue in report.issues if issue.severity == "critical"),
        "lint_codes": [issue.code for issue in report.issues],
        "slop_hard": len(hard),
        "slop_soft": len(soft),
        "avg_sentence_len": float(metrics.get("avg_sentence_len", 0.0)),
        "short_sentence_ratio": float(metrics.get("short_sentence_ratio", 0.0)),
        "sentence_len_cv": float(metrics.get("sentence_len_cv", 0.0)),
        "dialog_ratio": float(metrics.get("dialog_ratio", 0.0)),
        "duplicate_paragraph_ratio": duplicate_paragraph_ratio(body),
    }
    if reference:
        ok, ratio, missing = detail_retention(reference, body, names=names or ())
        card.update({"detail_ok": ok, "detail_ratio": round(ratio, 3), "detail_missing": missing[:8]})
    return card


def evaluate_samples(samples: Iterable[Any]) -> List[Dict[str, Any]]:
    """批量评估：`samples` 可为 `{name, text, reference?}` 字典或 `(name, text)` 序列。"""
    cards: List[Dict[str, Any]] = []
    for index, sample in enumerate(samples, start=1):
        if isinstance(sample, dict):
            name = str(sample.get("name") or f"sample-{index}")
            text = str(sample.get("text") or "")
            reference = str(sample.get("reference") or "")
            names = sample.get("names")
        else:
            name, text = sample[0], sample[1]
            reference, names = "", None
        card = evaluate_sample(text, reference=reference, names=names, language=None)
        card["name"] = name
        cards.append(card)
    return cards


def summarize_directory(path: str | Path) -> List[Dict[str, Any]]:
    """读取目录下 `.txt/.md` 并按文件名排序批量评估（`reference:` 前缀文件按同基名匹配）。"""
    root = Path(path)
    samples: List[Dict[str, Any]] = []
    for file in sorted(root.glob("*")):
        if file.suffix.lower() not in {".txt", ".md"} or file.name.endswith(".reference.txt"):
            continue
        ref_file = file.with_name(f"{file.stem}.reference{file.suffix}")
        samples.append(
            {
                "name": file.name,
                "text": file.read_text(encoding="utf-8", errors="replace"),
                "reference": ref_file.read_text(encoding="utf-8", errors="replace") if ref_file.exists() else "",
            }
        )
    return evaluate_samples(samples)
