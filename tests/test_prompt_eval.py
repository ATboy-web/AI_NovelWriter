"""提示词/成稿离线评估器（`app/application/prompt_eval.py`）的回归。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from app.application.prompt_eval import (
    collect_slop_issues,
    duplicate_paragraph_ratio,
    evaluate_sample,
    evaluate_samples,
    summarize_directory,
)

REPO = Path(__file__).resolve().parent.parent

GOOD_SAMPLE = """夜雨敲着窗纸，檐下滴水连成一线。

“把灯挪开。”林风说。他没有回头，只把指节压在桌沿上。

灯影一晃，墙上的影子歪了。他把那枚铜钥匙推过桌面，钥匙在木头上刮出很短的一声。"""

BAD_SAMPLE = """众所周知，在这个世界上，命运早已注定。

这是一段用来凑字数的重复段落，用来凑字数的重复段落。

这是一段用来凑字数的重复段落，用来凑字数的重复段落。

总而言之，这一切，才刚刚开始。"""


class TestEvaluateSample:
    def test_clean_sample_scores_better_than_slop_sample(self):
        good = evaluate_sample(GOOD_SAMPLE)
        bad = evaluate_sample(BAD_SAMPLE)

        assert good["chars"] > 0 and good["sentence_count"] >= 3
        assert bad["slop_hard"] > good["slop_hard"], "堆满套话的样本应命中更多 hard 反 AI 腔"
        assert bad["duplicate_paragraph_ratio"] > good["duplicate_paragraph_ratio"]
        assert good["slop_soft"] <= 1

    def test_metrics_include_rhythm_fields(self):
        card = evaluate_sample(GOOD_SAMPLE)
        assert "short_sentence_ratio" in card and "sentence_len_cv" in card
        assert "avg_sentence_len" in card and "dialog_ratio" in card

    def test_reference_adds_detail_retention(self):
        card = evaluate_sample("林风在3号渡口等她。", reference="林风在3号渡口等她。", names=["林风"])
        assert card["detail_ok"] is True and card["detail_ratio"] == 1.0

        lost = evaluate_sample("他在码头等人。", reference="林风在3号渡口等她。", names=["林风"])
        assert lost["detail_ok"] is False and lost["detail_missing"]

    def test_duplicate_paragraph_ratio(self):
        text = "这一段足够长所以会被计入重复统计的一整段话。\n\n这一段足够长所以会被计入重复统计的一整段话。\n\n另一段也足够长但不是重复的内容用来凑数的一整段。"
        assert duplicate_paragraph_ratio(text) == round(1 / 3, 3)

    def test_collect_slop_issues_returns_all_hits(self):
        issues = collect_slop_issues(BAD_SAMPLE)
        assert any("众所周知" in issue or "在这个" in issue for issue in issues)

    def test_batch_evaluation_and_cli(self, tmp_path):
        cards = evaluate_samples([{"name": "good", "text": GOOD_SAMPLE}, ("bad", BAD_SAMPLE)])
        assert [card["name"] for card in cards] == ["good", "bad"]
        assert cards[1]["slop_hard"] > cards[0]["slop_hard"]

        sample_dir = tmp_path / "samples"
        sample_dir.mkdir()
        (sample_dir / "draft.txt").write_text(GOOD_SAMPLE, encoding="utf-8")
        (sample_dir / "draft.reference.txt").write_text(GOOD_SAMPLE, encoding="utf-8")

        proc = subprocess.run(
            [sys.executable, str(REPO / "scripts" / "eval_prompts.py"), str(sample_dir), "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=str(REPO),
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr
        payload = json.loads(proc.stdout)
        assert payload[0]["name"].endswith("draft.txt")
        assert payload[0]["detail_ok"] is True

    def test_summarize_directory_pairs_reference_and_skips_noise(self, tmp_path):
        """`summarize_directory` 的目录约定：只收 .txt/.md；同名 `.reference.txt` 自动配对；
        其它后缀、子目录与 `.reference.txt` 自身不单独成样本。"""
        sample_dir = tmp_path / "samples"
        sample_dir.mkdir()
        (sample_dir / "a.txt").write_text(GOOD_SAMPLE, encoding="utf-8")
        (sample_dir / "a.reference.txt").write_text(GOOD_SAMPLE, encoding="utf-8")
        (sample_dir / "b.md").write_text(BAD_SAMPLE, encoding="utf-8")
        (sample_dir / "notes.json").write_text("{}", encoding="utf-8")
        (sample_dir / "sub").mkdir()

        cards = summarize_directory(sample_dir)

        assert [card["name"] for card in cards] == ["a.txt", "b.md"]
        # a.txt 配到了 a.reference.txt（同内容）⇒ 细节守恒 100%；b.md 无参考 ⇒ 不算 detail 字段
        assert cards[0]["detail_ok"] is True and cards[0]["detail_ratio"] == 1.0
        assert "detail_ratio" not in cards[1]
        assert cards[1]["slop_hard"] > cards[0]["slop_hard"]

    def test_collect_slop_issues_survives_broken_processor(self, monkeypatch):
        """词表/处理器坏掉时评估工具不应抛错（返回空列表，评估照常跑完）。"""
        import app.application.prompt_eval as pe

        class _Boom:
            def check_text(self, _text):
                raise RuntimeError("词表坏了")

        monkeypatch.setattr(pe, "AntiSlopProcessor", _Boom)
        assert collect_slop_issues(GOOD_SAMPLE) == []
