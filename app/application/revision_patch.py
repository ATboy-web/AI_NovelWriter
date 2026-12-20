"""修订补丁协议：模型只返回"改哪句 → 换成什么"，由代码做确定性替换。

## 为什么

修订阶段的旧契约是"看着部分原文，输出整章完整修订稿"：
- 原文 >5000 字时模型只看到抽样（头/中/尾），却被要求补全没看见的中段 ⇒ 幻觉/重复；
- 即使看全，整章重写也容易连带改坏没问题的句子、丢掉专名与数字。

新协议（参考 deai-writing / writing-loop 的"最小改动 + 保留事实"）：
模型可输出 `{"edits": [{"target": "原文逐字片段", "replacement": "替换后"}]}`，
这里严格解析并用 `str.replace(target, replacement, 1)` 应用 —— 找不到的 target 跳过并报告，
**绝不猜测改写**。模型若不按协议（直接返回整章正文），调用方回退旧的全量文本路径。
"""

from __future__ import annotations

import json
import re
from typing import Any, List, Optional, Sequence, Tuple

__all__ = ["apply_revision_edits", "parse_revision_edits"]

_FENCE_RE = re.compile(r"^```[A-Za-z0-9_-]*\s*\n?(.*?)\n?```$", re.DOTALL)


def parse_revision_edits(response: Any) -> Optional[List[Tuple[str, str]]]:
    """严格解析 `{"edits": [{"target": ..., "replacement": ...}]}`。

    非该形状（普通正文、坏 JSON、目标为空、replacement 非字符串）返回 `None`，
    由调用方按旧的全量文本路径处理。`edits` 为空数组返回 `[]`。
    """
    if not isinstance(response, str):
        return None
    raw = response.strip()
    if raw.startswith("```"):
        match = _FENCE_RE.match(raw)
        if match:
            raw = match.group(1).strip()
    if not raw.startswith("{"):
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if set(data) - {"edits", "reason"} or "edits" not in data:
        return None
    items = data.get("edits")
    if not isinstance(items, list):
        return None
    edits: List[Tuple[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        target = item.get("target")
        replacement = item.get("replacement")
        if not isinstance(target, str) or not target.strip():
            continue
        if not isinstance(replacement, str):
            continue
        edits.append((target, replacement))
    return edits


def apply_revision_edits(original: str, edits: Sequence[Tuple[str, str]]) -> Tuple[str, int, List[str]]:
    """顺序应用补丁；返回 `(新文本, 成功处数, 未命中的 target 列表)`。

    未命中（不存在的 target）不猜位置、不模糊匹配 —— 只记录并跳过，
    让"模型引用原句"这个契约保持可审计。
    """
    text = original or ""
    applied = 0
    missing: List[str] = []
    for target, replacement in edits:
        if not target or target not in text:
            missing.append(target[:40])
            continue
        text = text.replace(target, replacement, 1)
        applied += 1
    return text, applied, missing
