"""章节分析面板接入 W3 确定性文风体检（报告 W3「面板展示指标条与违规列表」）。

`_analyze_chapter_content` 不碰 Tk 控件（纯字符串进 / 字符串出），
因此可以在无显示环境下直接验证；面板失败不影响既有工具推荐。
"""

from __future__ import annotations

from app.ui.panels.chapter_analysis_panel import ChapterAnalysisPanelMixin


class _Panel(ChapterAnalysisPanelMixin):
    def __init__(self, config=None):
        self.config = config
        self.logs: list[str] = []

    def _log(self, message: str) -> None:
        self.logs.append(message)


def test_bad_prose_shows_lint_block_and_suggestion():
    panel = _Panel()

    text = panel._analyze_chapter_content("众所周知，这座城已经建了三百年。")

    assert "【文风体检（确定性）】" in text
    assert "文风体检" in text and "omniscient_narration" in text
    assert "建议：" in text


def test_clean_prose_reports_no_findings_and_config_can_disable():
    panel = _Panel()

    clean = panel._analyze_chapter_content("“走吧。”她说。\n他点点头，推开了门。")
    disabled = _Panel(config={"prose_lint_enabled": False})._analyze_chapter_content("众所周知。")

    assert "未发现明显文风问题" in clean
    assert "文风体检" not in disabled


def test_lint_failure_does_not_break_recommendations(monkeypatch):
    import app.application.prose_check as prose_check

    def boom(*_a, **_kw):
        raise RuntimeError("体检炸了")

    monkeypatch.setattr(prose_check, "prose_summary", boom)
    panel = _Panel()

    text = panel._analyze_chapter_content("剑客拔剑，斩向对手。")

    assert "【风格转换】" in text, "体检失败不能吞掉既有工具推荐"
    assert "文风体检" not in text
    assert any("文风体检失败" in line for line in panel.logs)
