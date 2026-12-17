"""章节分析面板的文风体检 UI：指标条 + 违规列表 + 点击定位原句（W3 面板落点）。

面板在 `ChapterAnalysisPanelMixin` 里，生产里由 `LegacyPanelAdapter` 通过宿主
（`NovelWriterApp` 混入同一 Mixin）访问；这里用真实 Tk 却**不起整个应用**：

- 大多数用例直接建一个混入面板的小宿主，验证控件与交互；
- 最后一条走真实旧面板适配器（`_make_adapter_class`），确认生产路径同样可用。

断言集中在用户真正能看到/点到的行为：
6 根指标条画出来且带阈值刻度、违规表按严重度着色、选中一条后详情出原句/建议、
正文（或章节预览）里对应原句被高亮；开关关闭与内部异常都只是降级，不炸面板。
"""

from __future__ import annotations

import gc
import re
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import _tk_harness  # noqa: E402

import app.ui.panels.chapter_analysis_panel as chapter_analysis_panel  # noqa: E402
from app.application import chapter_files  # noqa: E402
from app.ui.panels.chapter_analysis_panel import ChapterAnalysisPanelMixin  # noqa: E402
from app.ui_style import UIStyle  # noqa: E402

BAD_TEXT = "众所周知，这座城已经建了三百年。\n" + "\n".join(
    ["这是一段没有任何对白的叙述文字，用来检验对话占比偏低的提示。"] * 10
)
CLEAN_TEXT = "“走吧。”她说。\n他点点头，推开了门。"

EN_CLEAN = "\n".join(
    [
        "“Are you waiting for the ferry?” the old man asked.",
        "“Yes,” she said. “Do you know when it arrives?”",
        "“Before dark,” he said. “It always comes before dark.”",
        "“Where are you going?” she asked.",
        "“Across,” the man said. “My brother lives on the other side.”",
        "“I have never been across,” she said. “Is it very different?”",
        "“Not very,” he said. “The houses are smaller. The wind is the same.”",
        "“My name is Mara,” she said. “What is your name?”",
        "“People call me the ferryman,” he said. “That is enough.”",
        "“Do you have a boat of your own?” she asked.",
        "“I did once,” he said. “Now I row for the village.”",
        "“Why did you sell it?” she asked.",
        "“I needed the money,” he said. “And the river is wide.”",
        "She looked at the water and pulled her coat tighter.",
        "“Will you come back?” he asked.",
        "“I think so,” she said. “My aunt is waiting for me.”",
    ]
)

EN_BAD = "\n".join(
    [
        "The reader may wonder why the old door was locked that night.",
        "However, nobody in the house answered the bell at all.",
        "However, the rain kept falling on the roof without stopping.",
        "However, the hall remained empty and cold for a long time.",
        "However, a lamp was burning on the table in the corner.",
        "However, she waited by the window and said nothing more.",
        "However, she did not answer him at all.",
        "However, the door stayed shut until dawn.",
        "Actually, the clock struck midnight and the house grew still.",
        "Actually, a floorboard creaked somewhere above the stairs.",
        "Actually, the wind pushed the shutter open and then closed it.",
        "Actually, nobody came down the hall to check on the noise.",
        "Actually, the fire had burned low and the room felt colder.",
        "Actually, she thought about leaving but stayed by the window.",
        "It was like a long dark corridor without doors and without windows, and it was like a story that had "
        "no ending because the writer kept adding more rooms and more shadows and more old pictures on the wall "
        "like a museum of forgotten things and nobody ever stopped him.",
        "She looked like a stranger in that room. The floor seemed like ice. The sky was like ink. "
        "The rain sounded like drums. The house stood like a tomb. The night felt like a dream.",
        "She said nothing and waited for the morning to come.",
    ]
)

EN_LONG = (
    "It was like a dream and it was like a song and it was like a picture and it was like a story that "
    "never ended because the writer kept writing and writing without stopping for anyone at all in the "
    "whole wide world. It was like that."
)


@pytest.fixture
def root():
    try:
        window = _tk_harness.create_root()
    except _tk_harness.TkUnavailable:
        pytest.skip("无显示环境，跳过文风体检面板 Tk 测试")
    try:
        yield window
    finally:
        try:
            window.destroy()
        except tk.TclError:
            pass
        # 根销毁后立即在主线程回收 Tcl 对象环：否则延迟 GC 可能恰好在后面
        # 并发测试的工作线程里触发，Windows 上表现为原生崩溃（0x80000003）。
        gc.collect()


class _Memory:
    def __init__(self, genre: str = "", *, fail: bool = False):
        self.genre = genre
        self.fail = fail

    def get_meta(self, key: str, default=""):
        if self.fail:
            raise ValueError("meta 损坏")
        return self.genre if key == "genre" else default


class _AnalysisHost(ChapterAnalysisPanelMixin):
    """够用的面板宿主：真实 Tk 控件 + 配置/作品目录 + 日志。"""

    def __init__(self, root: tk.Tk, novel_dir: Path, *, config=None, memory=None):
        self.root = root
        self.config = config
        self.current_novel_dir = novel_dir
        self.memory = memory
        self.logs: list[str] = []
        self.word_count_var = tk.StringVar(master=root, value="0")
        self.chapter_title_var = tk.StringVar(master=root, value="")
        self.current_chapter = 0
        self.content_text = tk.Text(root, height=6, width=60)
        self.tool_content_frame = tk.Frame(root)
        self.tool_content_frame.pack(fill=tk.BOTH, expand=True)
        self._build_chapter_analysis_tool()

    def _log(self, message: str) -> None:
        self.logs.append(message)


def _novel_dir(tmp_path: Path, content: str = BAD_TEXT) -> Path:
    novel = tmp_path / "novel"
    chapters = novel / "chapters"
    chapters.mkdir(parents=True, exist_ok=True)
    (chapters / "chapter_0001.txt").write_text(content, encoding="utf-8")
    return novel


def _host(root, tmp_path, *, content: str = BAD_TEXT, config=None, memory=None) -> _AnalysisHost:
    host = _AnalysisHost(root, _novel_dir(tmp_path, content), config=config, memory=memory)
    root.update_idletasks()
    return host


def _select_file(host: _AnalysisHost) -> None:
    host.ch_file_listbox.selection_set(0)
    host.ch_file_listbox.activate(0)
    host._on_chapter_file_select()


def _tree_rows(host: _AnalysisHost) -> list[tuple]:
    tree = host.ch_lint_tree
    return [tuple(tree.item(iid, "values")) for iid in tree.get_children()]


class TestPanelBuild:
    def test_build_creates_metric_bars_issue_table_and_detail(self, root, tmp_path):
        host = _host(root, tmp_path, content=CLEAN_TEXT)

        assert isinstance(host.ch_lint_summary, tk.Label)
        assert isinstance(host.ch_lint_metrics, tk.Frame)
        assert isinstance(host.ch_lint_tree, ttk.Treeview)
        assert isinstance(host.ch_lint_detail, tk.Label)

        assert "选择章节" in host.ch_lint_summary.cget("text")
        assert host.ch_lint_metrics.winfo_children() == [], "未分析前不画指标条"
        assert host.ch_lint_tree.get_children() == ()
        assert "选择一条违规" in host.ch_lint_detail.cget("text")

        headings = [host.ch_lint_tree.heading(col, "text") for col in ("severity", "rule", "message")]
        assert headings == ["程度", "规则", "问题"]
        assert str(host.ch_lint_tree.cget("style")) == "Panel.Treeview"

    def test_analyze_chapter_content_no_longer_embeds_lint_text(self, root, tmp_path):
        """体检改用独立控件后，工具推荐文本不应再把整份报告拼一遍（避免重复展示）。"""
        host = _host(root, tmp_path, content=CLEAN_TEXT)

        text = host._analyze_chapter_content(BAD_TEXT)

        assert "文风体检" not in text
        assert "桥段库" in text or "风格转换" in text


class TestFileSelectionRendering:
    def test_selecting_chapter_renders_six_metric_bars_with_limit_markers(self, root, tmp_path):
        host = _host(root, tmp_path, content=BAD_TEXT)

        _select_file(host)

        view = host._lint_view
        assert view.has_content is True and view.enabled is True
        assert len(view.metrics) == 6
        assert [row.key for row in host._lint_rendered_metrics] == [
            "dialog_ratio",
            "max_sentence_len",
            "max_para_sentences",
            "ai_adverb_density",
            "transition_density",
            "metaphor_density",
        ]
        assert len(host._lint_metric_canvases) == 6
        for canvas in host._lint_metric_canvases:
            assert int(canvas.cget("width")) == chapter_analysis_panel.LINT_BAR_WIDTH
            assert len(canvas.find_all()) >= 1, "每根指标条至少画出阈值刻度线"
        assert any(len(canvas.find_all()) >= 2 for canvas in host._lint_metric_canvases), "超阈值项应画出填充矩形"
        first_line = host.ch_lint_metrics.winfo_children()[0]
        labels = [child.cget("text") for child in first_line.winfo_children() if isinstance(child, tk.Label)]
        assert labels[0] == "对话占比"
        assert "下限 40%" in labels[1]
        assert "样本不足" not in labels[1]

    def test_issue_table_lists_critical_first_with_severity_tags(self, root, tmp_path):
        host = _host(root, tmp_path, content=BAD_TEXT)

        _select_file(host)

        rows = _tree_rows(host)
        assert rows, "含全知旁白的章节必须有违规行"
        assert rows[0][0] == "🔴 阻断" and rows[0][1] == "全知视角出戏词"
        assert "全知视角" in rows[0][2]
        assert all(row[0] == "🟡 提示" for row in rows[1:])
        assert len(host._lint_issue_rows) == len(rows)
        first_iid = host.ch_lint_tree.get_children()[0]
        assert "critical" in host.ch_lint_tree.item(first_iid, "tags")
        for iid in host.ch_lint_tree.get_children()[1:]:
            assert "warning" in host.ch_lint_tree.item(iid, "tags")
        assert str(host.ch_lint_tree.tag_configure("critical", "foreground")) == UIStyle.COLORS["error_text"]
        assert str(host.ch_lint_tree.tag_configure("warning", "foreground")) == UIStyle.COLORS["warning_text"]
        assert "项违规" in host.ch_lint_summary.cget("text")
        assert "阻断 1" in host.ch_lint_summary.cget("text")

    def test_clean_chapter_shows_no_rows_and_no_findings(self, root, tmp_path):
        host = _host(root, tmp_path, content=CLEAN_TEXT)

        _select_file(host)

        assert host._lint_issue_rows == []
        assert host.ch_lint_tree.get_children() == ()
        assert "未发现违规" in host.ch_lint_summary.cget("text")
        assert "没有需要定位的违规" in host.ch_lint_detail.cget("text")
        assert len(host._lint_metric_canvases) == 6


class TestIssueSelectionAndLocation:
    def test_analyze_chapter_editor_then_click_issue_highlights_editor(self, root, tmp_path):
        host = _host(root, tmp_path, content=CLEAN_TEXT)
        host.content_text.insert("1.0", BAD_TEXT)

        host._analyze_chapter_editor()

        assert host.ch_lint_tree.get_children(), "分析编辑区后应有违规行"
        assert "项违规" in host.ch_lint_summary.cget("text")
        host.ch_lint_tree.selection_set("0")
        host._on_lint_issue_select()

        detail = host.ch_lint_detail.cget("text")
        assert "【全知视角出戏词】" in detail
        assert "原句：" in detail and "建议：" in detail
        assert "未在当前编辑区/预览中找到原句" not in detail

        ranges = host.content_text.tag_ranges("lint_hit")
        assert len(ranges) == 2, "编辑区里应有一处高亮区间"
        highlighted = host.content_text.get(ranges[0], ranges[1])
        assert "众所周知" in highlighted
        assert any("已定位违规原句" in line for line in host.logs)

    def test_click_issue_falls_back_to_preview_when_editor_differs(self, root, tmp_path):
        host = _host(root, tmp_path, content=BAD_TEXT)
        _select_file(host)
        assert host.content_text.get("1.0", "end-1c").strip() == "", "编辑区此时为空"

        host.ch_lint_tree.selection_set("0")
        host._on_lint_issue_select()

        ranges = host.ch_preview.tag_ranges("lint_hit")
        assert len(ranges) == 2, "编辑区没有原句时应高亮章节预览中的那一句"
        assert "众所周知" in host.ch_preview.get(ranges[0], ranges[1])
        assert "未在当前编辑区/预览中找到原句" not in host.ch_lint_detail.cget("text")

    def test_click_issue_with_missing_sentence_explains_in_detail(self, root, tmp_path):
        host = _host(root, tmp_path, content=CLEAN_TEXT)
        host.content_text.insert("1.0", BAD_TEXT)
        host._analyze_chapter_editor()
        host.ch_lint_tree.selection_set("0")
        host._on_lint_issue_select()
        assert host.content_text.tag_ranges("lint_hit")

        host.content_text.delete("1.0", tk.END)
        host.content_text.insert("1.0", CLEAN_TEXT)
        host._on_lint_issue_select()

        detail = host.ch_lint_detail.cget("text")
        assert "未在当前编辑区/预览中找到原句" in detail
        assert host.content_text.tag_ranges("lint_hit") == ()

    def test_selecting_issue_without_selection_is_a_noop(self, root, tmp_path):
        host = _host(root, tmp_path, content=BAD_TEXT)
        _select_file(host)
        before = host.ch_lint_detail.cget("text")

        host.ch_lint_tree.selection_remove(*host.ch_lint_tree.get_children())
        host._on_lint_issue_select()

        assert host.ch_lint_detail.cget("text") == before

    def test_reanalyze_clears_previous_editor_highlight(self, root, tmp_path):
        host = _host(root, tmp_path, content=CLEAN_TEXT)
        host.content_text.insert("1.0", BAD_TEXT)
        host._analyze_chapter_editor()
        host.ch_lint_tree.selection_set("0")
        host._on_lint_issue_select()
        assert host.content_text.tag_ranges("lint_hit")

        host.content_text.delete("1.0", tk.END)
        host.content_text.insert("1.0", CLEAN_TEXT)
        host._analyze_chapter_editor()

        assert host.content_text.tag_ranges("lint_hit") == ()
        assert host.ch_lint_tree.get_children() == ()


class TestThresholdsAndDegradation:
    def test_genre_override_changes_rendered_limit_and_issue(self, root, tmp_path):
        config = {"prose_lint_genre_thresholds": {"悬疑": {"sentence_max": 5}}}
        host = _host(root, tmp_path, content=CLEAN_TEXT, config=config, memory=_Memory("悬疑"))
        host.content_text.insert("1.0", "风从山口灌进来吹得檐下铁马乱响。\n他推开木门走进屋里。")

        host._analyze_chapter_editor()

        rows = {row.key: row for row in host._lint_rendered_metrics}
        assert rows["max_sentence_len"].limit == 5
        assert rows["max_sentence_len"].status == "warn"
        assert rows["max_sentence_len"].limit_display == "上限 5 字"
        texts = [
            child.cget("text")
            for line in host.ch_lint_metrics.winfo_children()
            for child in line.winfo_children()
            if isinstance(child, tk.Label)
        ]
        assert any("上限 5 字" in text for text in texts)
        assert any(row[1] == "超长句偏多" for row in _tree_rows(host))

    def test_broken_memory_meta_falls_back_to_default_thresholds(self, root, tmp_path):
        host = _host(root, tmp_path, content=CLEAN_TEXT, memory=_Memory(fail=True))
        host.content_text.insert("1.0", BAD_TEXT)

        host._analyze_chapter_editor()

        assert host._lint_view.metrics[1].limit == 25
        assert host.ch_lint_tree.get_children(), "题材读取失败不应让体检停摆"

    def test_disabled_switch_clears_bars_and_rows(self, root, tmp_path):
        host = _host(root, tmp_path, content=BAD_TEXT, config={"prose_lint_enabled": False})

        _select_file(host)

        assert "已关闭" in host.ch_lint_summary.cget("text")
        assert host.ch_lint_metrics.winfo_children() == []
        assert host._lint_metric_canvases == []
        assert host.ch_lint_tree.get_children() == ()
        assert "没有需要定位的违规" in host.ch_lint_detail.cget("text")

    def test_view_build_failure_is_logged_and_shown_without_raising(self, root, tmp_path, monkeypatch):
        host = _host(root, tmp_path, content=CLEAN_TEXT)

        def boom(*_a, **_kw):
            raise RuntimeError("体检炸了")

        monkeypatch.setattr(chapter_analysis_panel, "build_prose_view", boom)

        view = host._update_prose_lint(BAD_TEXT)

        assert view.enabled is False
        assert "失败（已忽略）" in view.summary and "体检炸了" in view.summary
        assert any("文风体检失败" in line for line in host.logs)
        assert "失败（已忽略）" in host.ch_lint_summary.cget("text")
        assert host.ch_lint_tree.get_children() == ()

    def test_render_failure_is_logged_and_does_not_raise(self, root, tmp_path, monkeypatch):
        host = _host(root, tmp_path, content=CLEAN_TEXT)

        def boom(*_a, **_kw):
            raise RuntimeError("渲染炸了")

        monkeypatch.setattr(host, "_render_lint_view", boom)

        view = host._update_prose_lint(BAD_TEXT)

        assert view.enabled is True, "视图本身构建成功，只是渲染失败"
        assert any("文风体检渲染失败" in line for line in host.logs)


class TestLegacyAdapterProductionPath:
    def test_legacy_adapter_builds_and_renders_on_host(self, root, tmp_path):
        """生产里面板挂在旧适配器上，宿主才是拥有 Mixin 方法的 `NovelWriterApp`。"""
        from app.ui.panels.legacy import LEGACY_PANEL_SPECS, _make_adapter_class

        spec = next(item for item in LEGACY_PANEL_SPECS if item.key == "chapters")
        adapter_cls = _make_adapter_class(spec)

        class _AppHost(ChapterAnalysisPanelMixin):
            def __init__(self):
                self.root = root
                self.config = None
                self.current_novel_dir = _novel_dir(tmp_path, BAD_TEXT)
                self.memory = None
                self.logs = []
                self.content_text = tk.Text(root, height=5, width=50)
                self.word_count_var = tk.StringVar(master=root, value="0")
                self.chapter_title_var = tk.StringVar(master=root, value="")
                self.current_chapter = 0

            def _log(self, message):
                self.logs.append(message)

        host = _AppHost()
        adapter = adapter_cls(host)
        frame = tk.Frame(root)
        frame.pack()
        adapter.build(frame)
        root.update_idletasks()

        assert adapter.is_built is True
        assert host.ch_file_listbox.size() == 1
        host.ch_file_listbox.selection_set(0)
        host._on_chapter_file_select()

        assert host.ch_lint_tree.get_children(), "经旧适配器渲染也必须出现违规行"
        assert len(host._lint_metric_canvases) == 6
        host.ch_lint_tree.selection_set("0")
        host._on_lint_issue_select()
        assert host.ch_preview.tag_ranges("lint_hit"), "点击违规应能在预览里定位原句"


class TestEnglishManuscriptPanel:
    """英文稿同样走同一份面板：6 根指标条用英文阈值与单位，违规表照常逐条展示与定位。"""

    def test_english_clean_chapter_bars_and_summary_use_english_units(self, root, tmp_path):
        host = _host(root, tmp_path, content=EN_CLEAN)

        _select_file(host)

        view = host._lint_view
        assert view.language == "en"
        assert "660 字符" in host.ch_lint_summary.cget("text")
        assert "英文" in host.ch_lint_summary.cget("text")
        assert "未发现违规" in host.ch_lint_summary.cget("text")
        assert host.ch_lint_tree.get_children() == ()
        assert len(host._lint_metric_canvases) == 6
        assert all(row.status == "ok" for row in host._lint_rendered_metrics)

        rows = {row.key: row for row in host._lint_rendered_metrics}
        assert rows["dialog_ratio"].display == "66%"
        assert rows["dialog_ratio"].limit_display == "下限 25%"
        assert rows["max_sentence_len"].display == "10 词"
        assert rows["max_sentence_len"].limit_display == "上限 30 词"
        assert rows["max_para_sentences"].limit_display == "上限 4 句"
        assert rows["ai_adverb_density"].limit_display == "上限 8.0/千字符"
        assert rows["transition_density"].limit_display == "上限 6.0/千字符"
        assert rows["metaphor_density"].limit_display == "上限 15.0/千字符"
        assert rows["ai_adverb_density"].display.endswith("/千字符")

    def test_english_bad_chapter_renders_bars_violation_table_and_preview_highlight(self, root, tmp_path):
        host = _host(root, tmp_path, content=EN_BAD)

        _select_file(host)

        summary = host.ch_lint_summary.cget("text")
        assert " 字符 · " in summary and "英文" in summary
        assert "项违规（阻断 1" in summary

        rows = {row.key: row for row in host._lint_rendered_metrics}
        assert rows["dialog_ratio"].status == "warn"
        assert rows["dialog_ratio"].limit_display == "下限 25%"
        assert rows["max_sentence_len"].status == "info", "孤立的单句超限只做提示，不是违规警告"
        assert rows["max_sentence_len"].display == "50 词"
        assert rows["max_sentence_len"].limit_display == "上限 30 词"
        assert rows["max_para_sentences"].status == "warn"
        assert rows["ai_adverb_density"].status == "warn"
        assert rows["ai_adverb_density"].display.endswith("/千字符")
        assert rows["transition_density"].status == "warn"
        assert rows["transition_density"].limit_display == "上限 6.0/千字符"
        assert len(host._lint_metric_canvases) == 6

        table = _tree_rows(host)
        assert table[0][0] == "🔴 阻断" and table[0][1] == "全知视角出戏词"
        assert "the reader may" in table[0][2]
        assert all(row[0] == "🟡 提示" for row in table[1:])
        labels = {row[1] for row in table}
        assert {"对话占比偏低", "段落过密", "AI腔副词偏多", "句首过渡词偏多"} <= labels
        # 表格里的密度提示文案也用英文单位
        by_code = {row.code: row for row in host._lint_view.issues}
        assert "/ 千字符" in by_code["ai_adverb_density_high"].message
        assert "/ 千字符" in by_code["transition_overuse"].message
        assert "However / Moreover / Therefore" in by_code["transition_overuse"].suggestion

        host.ch_lint_tree.selection_set("0")
        host._on_lint_issue_select()

        ranges = host.ch_preview.tag_ranges("lint_hit")
        assert len(ranges) == 2 and "The reader may" in host.ch_preview.get(ranges[0], ranges[1])
        detail = host.ch_lint_detail.cget("text")
        assert "【全知视角出戏词】" in detail and "原句：" in detail and "建议：" in detail
        assert "The reader may" in detail
        assert any("已定位违规原句" in line for line in host.logs)

    def test_english_warning_without_evidence_does_not_claim_sentence_missing(self, root, tmp_path):
        host = _host(root, tmp_path, content=EN_BAD)
        _select_file(host)

        # 先选有原句的 critical 行产生高亮，再选没有原句的「对话占比偏低」
        host.ch_lint_tree.selection_set("0")
        host._on_lint_issue_select()
        assert host.ch_preview.tag_ranges("lint_hit")

        dialog_iid = next(
            iid
            for iid in host.ch_lint_tree.get_children()
            if host.ch_lint_tree.item(iid, "values")[1] == "对话占比偏低"
        )
        host.ch_lint_tree.selection_set(dialog_iid)
        host._on_lint_issue_select()

        detail = host.ch_lint_detail.cget("text")
        assert "【对话占比偏低】" in detail
        assert "未在当前编辑区/预览中找到原句" not in detail
        assert host.ch_preview.tag_ranges("lint_hit") == (), "切到无原句的违规行应清掉上一次高亮"

    def test_english_long_sentence_and_metaphor_rows_show_word_and_char_units(self, root, tmp_path):
        host = _host(root, tmp_path, content=EN_CLEAN)
        host.content_text.insert("1.0", EN_LONG)

        host._analyze_chapter_editor()

        by_code = {row.code: row for row in host._lint_view.issues}
        assert {"long_sentences", "metaphor_overuse"} <= set(by_code)
        assert "超过 30 词" in by_code["long_sentences"].message
        assert "/ 千字符" in by_code["metaphor_overuse"].message
        rows = {row.key: row for row in host._lint_rendered_metrics}
        assert rows["max_sentence_len"].status == "warn"
        assert rows["max_sentence_len"].display == "44 词"
        assert rows["max_sentence_len"].limit_display == "上限 30 词"
        assert rows["metaphor_density"].status == "warn"
        assert rows["metaphor_density"].display.endswith("/千字符")

        labels = [row[1] for row in _tree_rows(host)]
        assert "超长句偏多" in labels and "比喻偏多" in labels
        long_iid = next(
            iid for iid in host.ch_lint_tree.get_children() if host.ch_lint_tree.item(iid, "values")[1] == "超长句偏多"
        )
        host.ch_lint_tree.selection_set(long_iid)
        host._on_lint_issue_select()
        assert host.content_text.tag_ranges("lint_hit"), "英文原句也要能在编辑区高亮定位"
        assert "【超长句偏多】" in host.ch_lint_detail.cget("text")


class TestWorkbenchLayoutPolish:
    def _walk(self, widget):
        yield widget
        for child in widget.winfo_children():
            yield from self._walk(child)

    def test_metric_card_surface_and_scrollable_host(self, root, tmp_path):
        host = _host(root, tmp_path)

        assert str(host.ch_lint_metrics.master.cget("bg")) == UIStyle.COLORS["bg_card"]
        assert str(host.ch_lint_summary.master.cget("bg")) == UIStyle.COLORS["bg_card"]
        canvases = [w for w in self._walk(host.tool_content_frame) if isinstance(w, tk.Canvas)]
        assert canvases, "章节工作台应包在可滚动容器中（小窗口不被裁掉）"

    def test_editor_analysis_method_name_is_unique_across_mixins(self):
        """面板的「分析当前章节」不能被 MRO 里更靠前的写作技能同名方法截胡。"""
        from app.ui.panels.chapter_analysis_panel import ChapterAnalysisPanelMixin
        from app.writing_skills_panel import WritingSkillsPanelMixin

        class _Mixed(WritingSkillsPanelMixin, ChapterAnalysisPanelMixin):
            pass

        assert hasattr(ChapterAnalysisPanelMixin, "_analyze_chapter_editor")
        assert not hasattr(ChapterAnalysisPanelMixin, "_analyze_current_chapter")
        assert _Mixed._analyze_chapter_editor is ChapterAnalysisPanelMixin._analyze_chapter_editor
        assert _Mixed._analyze_current_chapter is WritingSkillsPanelMixin._analyze_current_chapter

        app_dir = Path(__file__).resolve().parent.parent / "app"
        definitions = [
            path.name
            for path in app_dir.rglob("*.py")
            if re.search(r"^\s+def _analyze_chapter_editor\b", path.read_text(encoding="utf-8"), re.M)
        ]
        assert definitions == ["chapter_analysis_panel.py"]

    def test_empty_novel_shows_friendly_empty_state(self, root):
        host = _AnalysisHost(root, None)

        texts = [str(w.cget("text")) for w in self._walk(host.tool_content_frame) if isinstance(w, tk.Label)]
        assert "还没有打开作品" in texts
        assert any("先新建或打开一部小说" in text for text in texts)


class TestChapterImportRobustness:
    def test_next_chapter_number_uses_max_suffix_not_count(self, tmp_path):
        chapters = tmp_path / "chapters"
        chapters.mkdir()
        (chapters / "chapter_0001.txt").write_text("一", encoding="utf-8")
        (chapters / "chapter_0003.txt").write_text("三", encoding="utf-8")
        (chapters / "chapter_notes.txt").write_text("非标准命名", encoding="utf-8")

        assert chapter_files.next_chapter_number(chapters) == 4, "有缺口时不能按文件个数算成 0003"
        assert chapter_files.parse_chapter_number(chapters / "chapter_0003.txt") == 3
        assert chapter_files.parse_chapter_number(chapters / "chapter_notes.txt") is None
        assert chapter_files.next_chapter_number(tmp_path / "不存在") == 1

    def test_read_text_fallback_and_size_helpers(self, tmp_path):
        utf8_file = tmp_path / "utf8.txt"
        utf8_file.write_text("中文内容", encoding="utf-8")
        gbk_file = tmp_path / "gbk.txt"
        gbk_file.write_bytes("旧编码内容".encode("gbk"))
        bad_file = tmp_path / "bad.txt"
        bad_file.write_bytes(b"\xff\xff")

        assert chapter_files.read_chapter_text(utf8_file) == "中文内容"
        assert chapter_files.read_chapter_text(gbk_file) == "旧编码内容"
        with pytest.raises(UnicodeDecodeError):
            chapter_files.read_chapter_text(bad_file)
        assert chapter_files.file_size_kb(utf8_file) > 0
        assert chapter_files.file_size_kb(tmp_path / "不存在") == 0.0

    def test_callbackless_import_and_glob_failure_are_safe(self, tmp_path, monkeypatch):
        empty = tmp_path / "empty"
        empty.mkdir()
        assert chapter_files.import_chapter_paths(empty, [tmp_path / "missing.txt"]) == 0

        def denied(_self, _pattern):
            raise OSError("目录不可读")

        monkeypatch.setattr(chapter_files.Path, "glob", denied)
        assert chapter_files.next_chapter_number(empty) == 1

    def test_import_uses_gap_safe_numbers_and_gbk_fallback(self, root, tmp_path):
        host = _host(root, tmp_path)
        host.current_novel_dir.mkdir(parents=True, exist_ok=True)
        chapters = host.current_novel_dir / "chapters"
        (chapters / "chapter_0003.txt").write_text("旧三", encoding="utf-8")
        gbk_source = tmp_path / "旧稿.txt"
        gbk_source.write_bytes("中文导入".encode("gbk"))

        imported = host._import_chapter_paths([gbk_source, tmp_path / "不存在.txt"])

        assert imported == 1
        assert (chapters / "chapter_0004.txt").read_text(encoding="utf-8") == "中文导入"
        assert (chapters / "chapter_0003.txt").read_text(encoding="utf-8") == "旧三", "缺口后的既有章节不得被覆盖"
        assert any("无法读取文件" in line for line in host.logs)
        host._refresh_chapter_files()
        assert host.ch_file_listbox.size() == 3

    def test_import_write_failure_skips_file_without_aborting_batch(self, root, tmp_path, monkeypatch):
        host = _host(root, tmp_path)
        source_a = tmp_path / "a.txt"
        source_b = tmp_path / "b.txt"
        source_a.write_text("甲", encoding="utf-8")
        source_b.write_text("乙", encoding="utf-8")
        real_write = chapter_files.atomic_write_text
        calls: list[Path] = []

        def flaky(dest, text, *args, **kwargs):
            calls.append(Path(dest))
            if len(calls) == 1:
                raise OSError("磁盘满")
            return real_write(dest, text, *args, **kwargs)

        monkeypatch.setattr(chapter_files, "atomic_write_text", flaky)

        assert host._import_chapter_paths([source_a, source_b]) == 1
        assert any("保存章节失败" in line for line in host.logs)
        assert (host.current_novel_dir / "chapters" / "chapter_0002.txt").read_text(encoding="utf-8") == "乙"

    def test_load_chapter_without_numeric_suffix_does_not_crash(self, root, tmp_path):
        host = _host(root, tmp_path)
        weird = host.current_novel_dir / "chapters" / "chapter_draft.txt"
        weird.write_text("草稿正文", encoding="utf-8")
        host._refresh_chapter_files()
        host.ch_file_listbox.selection_set(1)

        host._load_chapter_to_editor()

        assert host.content_text.get("1.0", "end-1c") == "草稿正文"
        assert any("文件名无章号" in line for line in host.logs)


class TestRecommendationQuoteDetection:
    def test_curly_and_corner_quotes_are_counted_as_dialogue(self):
        content = "“甲”" * 3 + "「乙」" * 2
        text = ChapterAnalysisPanelMixin._analyze_chapter_content(object(), content)

        assert "【对话推演】" in text, "中文弯引号/直角引号应和 ASCII 直引号一样计入对白"
