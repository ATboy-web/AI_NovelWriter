"""`host` 的选择器与布局行（不依赖真实 Tk）。

## 为什么这两段值得用假控件测

它们是**宿主级**的接线代码，坏起来全是静默的：

| 漏了 | 用户看到 |
|---|---|
| `_title_to_key` 没建对 | 「右栏」下拉选谁都不生效 |
| mode 单选钮的 `command` 没绑对 | 点「分栏」没反应 |
| `_mode_var` 初值不等于当前布局 | 界面显示单栏、实际是分栏 |

`build_selector` 只调 `tk.Frame/Label/Radiobutton` 的构造与 `pack`，
`_build_layout_row` 只在 `isinstance(parent, tk.Misc)` 时才铺控件 ——
两段都能用替身把**结构**测掉，不需要真的显示窗口。

`_build_layout_row` 的 `isinstance` 判据用 `MagicMock(spec=tk.Misc)` 满足：
mock 会把 `__class__` 设成 spec，`isinstance` 因此为真，而不必真建窗口。
"""

from __future__ import annotations

import tkinter as tk
from unittest.mock import MagicMock

import pytest

from app.ui.panels import host as host_module
from app.ui.panels import registry
from app.ui.panels.host import MODE_SINGLE, MODE_SPLIT, PanelHost


class FakeWidget:
    """记录构造参数与 pack 调用。"""

    def __init__(self, *args, **kwargs):
        self.args = args
        self.options = dict(kwargs)
        self.packs: list[dict] = []
        self.configured: list[dict] = []
        self._items: dict = {}

    def pack(self, **kwargs):
        self.packs.append(kwargs)
        return self

    def config(self, **kwargs):
        self.configured.append(kwargs)

    def configure(self, **kwargs):
        self.configured.append(kwargs)

    def __getitem__(self, key):
        return self._items.setdefault(key, FakeWidget())

    def winfo_children(self):
        return []

    def cget(self, key):
        return "" if key == "bg" else ""


class FakeVar:
    def __init__(self, value=None):
        self.value = value
        self.trace_calls: list = []

    def get(self):
        return self.value

    def set(self, value):
        self.value = value

    def trace_add(self, *_a):
        self.trace_calls.append(_a)


@pytest.fixture
def patched_tk(monkeypatch):
    """把 host 模块里的 tk 构造器换成替身，并记录每次创建。"""
    created: list[tuple[str, FakeWidget]] = []

    def make(kind):
        def factory(*args, **kwargs):
            widget = FakeWidget(*args, **kwargs)
            created.append((kind, widget))
            return widget

        return factory

    for name in ("Frame", "Label", "Radiobutton", "OptionMenu"):
        monkeypatch.setattr(host_module.tk, name, make(name), raising=False)
    monkeypatch.setattr(host_module.tk, "StringVar", lambda *a, **kw: FakeVar(*a, **kw), raising=False)
    return created


class FakeApp:
    def __init__(self):
        self.ai_client = object()
        self.current_novel_dir = None
        self.event_bus = None


def _host():
    return PanelHost(FakeApp(), FakeWidget())


def _kinds(created) -> list[str]:
    return [kind for kind, _w in created]


class TestBuildSelector:
    def test_no_parent_returns_none(self):
        host = _host()
        host.selector_parent = None

        assert host.build_selector() is None

    def test_creates_one_row_per_group(self, patched_tk):
        """一行一个分组 —— 分组多时不能挤成一行（否则选择器撑爆）。"""
        host = _host()

        assert host.build_selector(FakeWidget()) is not None

        # 只数分组行：`_build_layout_row` 在非 Tk 容器上直接返回（不建 Frame），
        # 所以这里应当是恰好 `groups` 个 —— 布局行由 `TestBuildLayoutRow` 单独覆盖。
        groups = len(list(registry.grouped()))
        assert _kinds(patched_tk).count("Frame") == groups, "分组行数与注册表分组数不一致"

    def test_select_var_created_once(self, patched_tk):
        host = _host()
        parent = FakeWidget()

        host.build_selector(parent)
        first = host.select_var
        host.build_selector(parent)

        assert host.select_var is first, "重复构建时重建了 StringVar（旧绑定会失效）"

    def test_radio_buttons_bound_to_each_panel(self, patched_tk):
        """每个面板一个单选钮，且 `value` 必须是它的 key。"""
        host = _host()

        host.build_selector(FakeWidget())

        values = {
            widget.options.get("value")
            for kind, widget in patched_tk
            if kind == "Radiobutton" and widget.options.get("value") not in (MODE_SINGLE, MODE_SPLIT)
        }
        expected = {spec.key for spec in registry.all_panels()}
        assert values == expected, "有面板没有单选钮（或 value 不是 key）"

    def test_radio_command_bound_to_that_panel(self, patched_tk):
        """点单选钮要切到**那个**面板 —— `command` 绑错就等于点了没反应。

        ⚠️ 这里只验绑定（`partial` 的目标与参数），**不真的调用**：
        `select()` 会实例化真实面板，那是 Tk 环境的事，掺进来会让本文件失去
        "无 Tk 也能跑"的性质。
        """
        host = _host()
        host.build_selector(FakeWidget())
        target = registry.all_panels()[0]

        button = next(w for kind, w in patched_tk if kind == "Radiobutton" and w.options.get("value") == target.key)
        command = button.options["command"]

        assert getattr(command, "func", None) == host.select
        assert getattr(command, "args", ()) == (target.key,)


class TestBuildLayoutRow:
    def test_non_tk_parent_returns_none(self):
        """非 Tk 容器（测试替身）直接返回 —— 这是无 Tk 环境的既定行为。"""
        assert _host()._build_layout_row(FakeWidget()) is None

    def test_tk_parent_builds_row(self, patched_tk):
        parent = MagicMock(spec=tk.Misc)

        row = _host()._build_layout_row(parent)

        assert row is not None
        assert "Frame" in _kinds(patched_tk)

    def test_mode_var_initialized_from_layout(self, patched_tk):
        host = _host()
        host._layout.mode = MODE_SPLIT

        host._build_layout_row(MagicMock(spec=tk.Misc))

        assert host._mode_var.get() == MODE_SPLIT, "界面初值与真实布局不一致"

    def test_mode_buttons_switch_layout(self, patched_tk, monkeypatch):
        host = _host()
        switched: list[str] = []
        monkeypatch.setattr(host, "set_layout_mode", lambda mode: switched.append(mode))

        host._build_layout_row(MagicMock(spec=tk.Misc))
        buttons = [w for kind, w in patched_tk if kind == "Radiobutton"]
        for button in buttons:
            button.options["command"]()

        assert switched == [MODE_SINGLE, MODE_SPLIT], "布局按钮没绑对 set_layout_mode"

    def test_title_to_key_covers_all_panels(self, patched_tk):
        """标题→key 映射缺项 ⇒ 右栏下拉里选不到那个面板。"""
        host = _host()

        host._build_layout_row(MagicMock(spec=tk.Misc))

        expected = {spec.title: spec.key for spec in registry.all_panels()}
        assert host._title_to_key == expected

    def test_visible_description_filters_only_generated_legacy_note(self):
        class _Spec:
            def __init__(self, description=""):
                self.description = description

        visible = host_module._visible_description

        assert (
            visible(_Spec("连接外部 MCP 服务器并把它们的工具接入本应用"))
            == "连接外部 MCP 服务器并把它们的工具接入本应用"
        )
        assert visible(_Spec("  带空白的说明  ")) == "带空白的说明"
        assert visible(_Spec("v2 面板 FooMixin.build() 迁移而来")) == ""
        assert visible(_Spec("本面板从旧版迁移而来，保留手写说明")) == "本面板从旧版迁移而来，保留手写说明"
        assert visible(_Spec(None)) == ""
        assert visible(_Spec("")) == ""
        assert visible(object()) == ""

    def test_option_menu_configured(self, patched_tk):
        """`OptionMenu` 的字体/底色要设好，否则在深色主题里是白底黑字。"""
        _host()._build_layout_row(MagicMock(spec=tk.Misc))

        options = [w for kind, w in patched_tk if kind == "OptionMenu"]
        assert options
        assert options[0].configured, "OptionMenu 没有配置样式"

    def test_secondary_widget_synced(self, patched_tk):
        """建完行要立刻同步下拉显示 —— 否则显示的是空字符串。"""
        host = _host()
        host._layout.mode = MODE_SINGLE

        host._build_layout_row(MagicMock(spec=tk.Misc))

        assert host._secondary_var is not None
