"""离线评估提示词产出的成稿质量（不调模型）。

用法：
    python scripts/eval_prompts.py tests/fixtures/prompt_eval
    python scripts/eval_prompts.py draft1.txt draft2.md --json

每个文本文件输出一份评分卡（文风体检命中、反 AI 腔 hard/soft、节奏指标、
重复段落占比）；同目录下若存在 `<名>.reference.txt`，额外给事实守恒率
（角色名/数字/短引语保留比例，用于评估修订提示词）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))

from app.application.prompt_eval import evaluate_samples  # noqa: E402


def _collect(targets: list[str]) -> list[dict]:
    samples: list[dict] = []
    for raw in targets:
        path = Path(raw)
        if not path.exists():
            print(f"跳过不存在的路径：{path}", file=sys.stderr)
            continue
        files = sorted(p for p in path.rglob("*") if p.suffix.lower() in {".txt", ".md"}) if path.is_dir() else [path]
        for file in files:
            if file.name.endswith(".reference.txt"):
                continue
            reference = file.with_name(f"{file.stem}.reference{file.suffix}")
            samples.append(
                {
                    "name": str(file),
                    "text": file.read_text(encoding="utf-8", errors="replace"),
                    "reference": reference.read_text(encoding="utf-8", errors="replace") if reference.exists() else "",
                }
            )
    return samples


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="离线评估提示词成稿质量（不调用模型）")
    parser.add_argument("targets", nargs="+", help="一个或多个文本文件/目录")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    samples = _collect(args.targets)
    if not samples:
        print("没有可评估的文本文件")
        return 1
    cards = evaluate_samples(samples)
    if args.json:
        print(json.dumps(cards, ensure_ascii=False, indent=2))
        return 0
    for card in cards:
        print(
            f"{card['name']}: chars={card['chars']} lint={card['lint_issue_count']} "
            f"(critical={card['critical_issue_count']}) slop={card['slop_hard']}/{card['slop_soft']} "
            f"avg_sent={card['avg_sentence_len']} short_ratio={card['short_sentence_ratio']} "
            f"dup_para={card['duplicate_paragraph_ratio']}"
            + (f" detail={card.get('detail_ratio')}" if "detail_ratio" in card else "")
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
