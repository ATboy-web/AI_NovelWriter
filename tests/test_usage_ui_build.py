"""`usage_ui` 的面板构建与按钮接线（不依赖真实 Tk）。

## 为什么用假控件测构建代码

`_build_usage_tab` / `_build_usage_table` 里藏着三类会**静默坏掉**的接线：

| 接线 | 坏了的表现 |
|---|---|
| 5 个按钮的 `command` | 点了没反应（或点"刷新"实际去查余额） |
| 5 张表的 `columns` 与 `widths` 长度 | `zip(strict=True)` 会抛，但**改错顺序**不会 |
| 按钮配色（accent/success 用白字） | 深色主题上看不清字 |

这些都不需要真的显示窗口 —— 把 `tk.Frame` / `tk.Label` / `ttk.Treeview` 换成
记录型替身即可，判据落在"传了什么参数、绑了什么回调"。
"""

from __future__ import annotations

import tkinter as tk

import pytest

from app import usage_ui as uu


class FakeWidget:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.options = dict(kwargs)
        self.packs: list[dict] = []
        self.children: list = []
        self.headings: list[tuple] = []
        self.columns: list[tuple] = []

    def pack(self, **kwargs):
        self.packs.append(kwargs)
        return self

    def add(self, child, **kwargs):
        self.children.append((child, kwargs))

    def heading(self, column, **kwargs):
        self.headings.append((column, kwargs))

    def column(self, column, **kwargs):
        self.columns.append((column, kwargs))

    def configure(self, **kwargs):
        pass

    def yview(self, *_a):
        pass

    def set(self, *_a):
        pass


class FakeVar:
    def __init__(self, value=None):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


@pytest.fixture
def patched(monkeypatch):
    created: list[tuple[str, FakeWidget]] = []

    def make(kind):
        def factory(*args, **kwargs):
            widget = FakeWidget(*args, **kwargs)
            created.append((kind, widget))
            return widget

        return factory

    for name in ("Frame", "Label", "Button"):
        monkeypatch.setattr(uu.tk, name, make(name), raising=False)
    monkeypatch.setattr(uu.tk, "StringVar", lambda *a, **kw: FakeVar(*a, **kw), raising=False)
    monkeypatch.setattr(uu.ttk, "Notebook", make("Notebook"), raising=False)
    monkeypatch.setattr(uu.ttk, "Treeview", make("Treeview"), raising=False)
    monkeypatch.setattr(uu.ttk, "Scrollbar", make("Scrollbar"), raising=False)
    return created


class Panel(uu.UsagePanelMixin):
    """只实现构建所需的最小宿主。"""

    def __init__(self):
        self.ai_client = None
        self.refresh_count = 0

    def _subscribe_usage_events(self):
        self.subscribed = True

    def _refresh_usage_panel(self):
        self.refresh_count += 1

    def _export_usage_csv(self):
        pass

    def _query_balance_async(self):
        pass

    def _open_usage_dir(self):
        pass

    def _copy_usage_summary(self):
        pass


def _kinds(created) -> list[str]:
    return [kind for kind, _w in created]


class TestBuildTab:
    def test_creates_all_five_tables(self, patched):
        """5 张表（章/服务/任务/模型/价目）少一张就是"某一维用量看不到"。"""
        Panel()._build_usage_tab(FakeWidget())

        assert _kinds(patched).count("Treeview") == 5

    def test_notebook_holds_all_tables(self, patched):
        Panel()._build_usage_tab(FakeWidget())

        notebook = next(w for kind, w in patched if kind == "Notebook")
        titles = [kwargs.get("text", "").strip() for _child, kwargs in notebook.children]
        assert titles == ["按章", "按服务", "按任务", "按模型", "价目表"]

    def test_subscribes_and_refreshes_once(self, patched):
        panel = Panel()

        panel._build_usage_tab(FakeWidget())

        assert panel.subscribed is True
        assert panel.refresh_count == 1, "构建完没有立刻刷新（首屏会是空的）"

    def test_summary_vars_initialized(self, patched):
        panel = Panel()

        panel._build_usage_tab(FakeWidget())

        assert panel.usage_summary_var.get() == "（暂无用量记录）"
        assert panel.usage_balance_var.get().startswith("余额")

    def test_five_buttons_created(self, patched):
        Panel()._build_usage_tab(FakeWidget())

        assert _kinds(patched).count("Button") == 5

    def test_button_commands_bound_correctly(self, patched):
        """按钮顺序与回调必须一一对应 —— 绑错就是"点刷新去查余额"。"""
        Panel()._build_usage_tab(FakeWidget())
        buttons = {w.options["text"]: w.options["command"] for kind, w in patched if kind == "Button"}

        assert set(buttons) == {"🔄 刷新", "📤 导出 CSV", "💰 查询余额", "📂 打开目录", "📋 复制概览"}
        panel = Panel()
        panel._build_usage_tab(FakeWidget())
        buttons = {w.options["text"]: w.options["command"] for kind, w in patched if kind == "Button"}
        expected = {
            "🔄 刷新": panel._refresh_usage_panel,
            "📤 导出 CSV": panel._export_usage_csv,
            "💰 查询余额": panel._query_balance_async,
            "📂 打开目录": panel._open_usage_dir,
            "📋 复制概览": panel._copy_usage_summary,
        }
        for text, handler in expected.items():
            assert buttons[text].__func__ is handler.__func__, f"{text} 绑错回调"

    def test_tables_assigned_to_attributes(self, patched):
        panel = Panel()

        panel._build_usage_tab(FakeWidget())

        for name in (
            "usage_chapter_tree",
            "usage_provider_tree",
            "usage_task_tree",
            "usage_model_tree",
            "usage_price_tree",
        ):
            assert getattr(panel, name) is not None, f"{name} 没有赋值（刷新时无处写数据）"


class TestUsageButton:
    def test_accent_uses_white_text(self, patched):
        """强调色按钮上用 `text_primary` 会看不清 —— 深色主题下几乎不可见。"""
        panel = Panel()
        container = FakeWidget()

        panel._usage_button(container, "刷新", lambda: None, uu.UIStyle.COLORS["accent"])

        button = next(w for kind, w in patched if kind == "Button")
        assert button.options["fg"] == "white"

    def test_plain_bg_uses_text_primary(self, patched):
        panel = Panel()

        panel._usage_button(FakeWidget(), "导出", lambda: None, uu.UIStyle.COLORS["bg_light"])

        button = next(w for kind, w in patched if kind == "Button")
        assert button.options["fg"] == uu.UIStyle.COLORS["text_primary"]

    def test_packed_left(self, patched):
        panel = Panel()

        panel._usage_button(FakeWidget(), "刷新", lambda: None, uu.UIStyle.COLORS["bg_light"])

        button = next(w for kind, w in patched if kind == "Button")
        assert button.packs and button.packs[0].get("side") == tk.LEFT

    def test_command_passed_through(self, patched):
        panel = Panel()
        called: list[bool] = []

        panel._usage_button(FakeWidget(), "刷新", lambda: called.append(True), uu.UIStyle.COLORS["bg_light"])
        next(w for kind, w in patched if kind == "Button").options["command"]()

        assert called == [True]


class TestBuildUsageTable:
    def test_all_columns_get_heading_and_width(self, patched):
        """每列都要有 heading 与 width —— 漏一列就显示成空白表头。"""
        tree = Panel()._build_usage_table(FakeWidget(), " 测试 ", ("甲", "乙"), (10, 20))

        assert [c for c, _kw in tree.headings] == ["甲", "乙"]
        assert [c for c, _kw in tree.columns] == ["甲", "乙"]

    def test_widths_applied_in_order(self, patched):
        tree = Panel()._build_usage_table(FakeWidget(), " t ", ("甲", "乙", "丙"), (11, 22, 33))

        widths = [kw["width"] for _c, kw in tree.columns]
        assert widths == [11, 22, 33]

    def test_text_columns_are_left_aligned(self, patched):
        """长文本列（服务/模型/成本）必须左对齐，居中会截断数字看不清。"""
        tree = Panel()._build_usage_table(FakeWidget(), " t ", ("服务", "调用"), (100, 60))

        anchors = {c: kw["anchor"] for c, kw in tree.columns}
        assert anchors["服务"] == tk.W
        assert anchors["调用"] == tk.CENTER

    def test_scrollbar_wired_to_tree(self, patched):
        Panel()._build_usage_table(FakeWidget(), " t ", ("甲",), (10,))

        assert _kinds(patched).count("Scrollbar") == 1

    def test_header_only_columns(self, patched):
        tree = Panel()._build_usage_table(FakeWidget(), " t ", ("甲",), (10,))

        assert tree.headings and tree.headings[0][1].get("text") == "甲"
