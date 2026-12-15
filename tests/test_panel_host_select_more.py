"""`host` 的 select/popout 交互补齐（承 `test_panel_host_popout.py`）。

## 这一批守的是"同一面板不能有两个容器"

`select()` 命中已脱出面板时**只放提示、不重建** —— 否则同一面板会同时活在
宿主区和独立窗口里，两份控件争同一份状态。

## 也是"占位提示不能空白"

`_render_popout_notice` 必须经过 `ui_kit` 造占位块：少了它宿主区一片空白，
用户以为面板坏了。
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from typing import Any

import pytest

from app.ui.panels import host as host_module
from app.ui.panels import registry
from app.ui.panels.base import BasePanel
from app.ui.panels.host import MODE_SINGLE, MODE_SPLIT, PanelHost


class FakeWidget:
    def __init__(self, *args, **kwargs):
        self.options = dict(kwargs)
        self.packs: list[dict] = []
        self.destroyed = 0
        self.children: list[Any] = []

    def pack(self, **kwargs):
        self.packs.append(kwargs)
        return self

    def pack_forget(self):
        pass

    def destroy(self):
        self.destroyed += 1
        self.children.clear()

    def winfo_children(self):
        return [c for c in self.children if c.destroyed == 0]

    def cget(self, key):
        return "" if key == "bg" else ""

    def configure(self, **kwargs):
        pass

    def protocol(self, name, handler):
        pass

    def title(self, *_a):
        pass

    def geometry(self, *_a):
        pass

    def minsize(self, *_a):
        pass

    def deiconify(self):
        pass

    def lift(self):
        pass

    def focus_set(self):
        pass

    def update_idletasks(self):
        pass

    def winfo_width(self):
        return 1


class TkLike(FakeWidget):
    """`isinstance(x, tk.Misc)` 为真。"""

    __class__ = tk.Misc


class FakeApp:
    def __init__(self):
        self.ai_client = object()
        self.current_novel_dir = None
        self.event_bus = None


class Probe(BasePanel):
    key = "host-more-probe"
    title = "探针"
    category = "运维"

    def __init__(self, app=None):
        super().__init__(app)
        self.events: list[str] = []

    def build(self, parent):
        self.mark_built()
        return parent

    def on_show(self):
        self.events.append("show")

    def on_hide(self):
        self.events.append("hide")


class Other(BasePanel):
    key = "host-more-other"
    title = "另一个"
    category = "运维"

    def build(self, parent):
        self.mark_built()
        return parent


@pytest.fixture
def registered():
    registry.register(Probe)
    registry.register(Other)
    try:
        yield
    finally:
        registry.PANEL_REGISTRY.pop("host-more-probe", None)
        registry.PANEL_REGISTRY.pop("host-more-other", None)


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setattr(host_module.tk, "Frame", lambda *a, **kw: FakeWidget(*a, **kw))
    monkeypatch.setattr(host_module.tk, "Toplevel", lambda *a, **kw: FakeWidget(*a, **kw), raising=False)
    return PanelHost(FakeApp(), FakeWidget())


class TestSelectPopoutBranch:
    def test_selects_popped_out_panel_without_rebuild(self, host, registered, monkeypatch):
        """命中已脱出面板：放提示 + 提窗口 + 同步选择器，内容不重建。"""
        notices: list[str] = []
        raised: list[str] = []
        monkeypatch.setattr(host, "_render_popout_notice", lambda key, spec: notices.append(key))
        monkeypatch.setattr(host, "_raise_popout", raised.append)

        class Var:
            def __init__(self):
                self.value = None

            def set(self, value):
                self.value = value

        var = Var()
        host.select_var = var
        host._popouts["host-more-probe"] = FakeWidget()

        assert host.select("host-more-probe") is True
        assert notices == ["host-more-probe"], "宿主区没有放「它在别处」的提示"
        assert host._current == "host-more-probe"
        assert var.value == "host-more-probe", "选择器没同步"
        assert raised == ["host-more-probe"], "没有把独立窗口提到前面"


class TestToggleAndHide:
    def test_toggle_routes_by_state(self, host, registered, monkeypatch):
        """不在独立窗口 ⇒ 走 `pop_out`；在里面 ⇒ 走 `pop_in`。"""
        monkeypatch.setattr(host, "pop_out", lambda _k: "out")
        monkeypatch.setattr(host, "pop_in", lambda _k: "in")

        assert host.toggle_pop_out("host-more-probe") == "out"

        host._popouts["host-more-probe"] = FakeWidget()
        assert host.toggle_pop_out("host-more-probe") == "in"

    def test_hide_calls_on_hide(self, host, registered):
        panel = host._panel_for(registry.get("host-more-probe"))
        host._frames["host-more-probe"] = FakeWidget()

        host._hide("host-more-probe")

        assert panel.events == ["hide"]

    def test_popped_out_keys_listed(self, host):
        host._popouts["a"] = FakeWidget()
        host._popouts["b"] = FakeWidget()

        assert host.popped_out_keys() == ("a", "b")
        assert host.is_popped_out("a") is True
        assert host.is_popped_out("c") is False


class TestApplyLayout:
    def test_unknown_primary_falls_back(self, host, registered):
        from app.ui.panels.layout import PanelLayout

        assert host.apply_layout(PanelLayout(mode=MODE_SINGLE, primary="根本没有这个面板")) is True
        assert host._layout.primary in registry.PANEL_REGISTRY

    def test_mode_var_synced(self, host, registered):
        from app.ui.panels.layout import PanelLayout

        class Var:
            def __init__(self):
                self.value = None

            def set(self, value):
                self.value = value

        var = Var()
        host._mode_var = var

        host.apply_layout(PanelLayout(mode=MODE_SINGLE, primary="host-more-probe"))

        assert var.value == MODE_SINGLE


class TestSecondaryVarSync:
    def test_set_secondary_syncs_mode_var(self, host, registered):
        class Var:
            def __init__(self):
                self.value = None

            def set(self, value):
                self.value = value

        var = Var()
        host._mode_var = var
        host._layout = host._layout.copy(primary="host-more-probe", mode=MODE_SINGLE)

        host.set_secondary("host-more-other")

        assert var.value == MODE_SPLIT


class TestPopoutNoticeBuild:
    def test_notice_uses_ui_kit(self, host, registered, monkeypatch):
        """占位提示要经过 `ui_kit` —— 少了它宿主区就是一片空白。"""
        import app.ui.panels.ui_kit as ui_kit

        calls: list[tuple] = []
        # `empty_state(frame, text, hint, glyph=…, action_text=…, action_command=…)`
        monkeypatch.setattr(
            ui_kit,
            "empty_state",
            lambda *args, **kwargs: calls.append((args, kwargs)) or FakeWidget(),
            raising=False,
        )
        frame = FakeWidget()
        host._frames["host-more-probe"] = frame

        host._render_popout_notice("host-more-probe", registry.get("host-more-probe"))

        assert calls, "占位提示没有经过 ui_kit（外观会与其它面板不一致）"
        args, kwargs = calls[0]
        assert "已在独立窗口" in args[1], "占位文案没说清面板去哪了"
        assert kwargs.get("action_text"), "没有「收回」入口"
        assert frame.packs, "占位提示没有 pack 进 frame"


class TestPopOutFailurePaths:
    def test_toplevel_tcl_error_returns_false(self, host, registered, monkeypatch):
        monkeypatch.setattr(host, "container", TkLike())

        def boom(*_a, **_kw):
            raise tk.TclError("无法创建窗口")

        monkeypatch.setattr(host_module.tk, "Toplevel", boom)

        assert host.pop_out("host-more-probe") is False

    def test_built_panel_gets_on_hide_before_move(self, host, registered, monkeypatch):
        """脱出前要给面板 `on_hide()` —— 负责停定时器的面板需要被通知。"""
        monkeypatch.setattr(host, "container", TkLike())
        monkeypatch.setattr(host, "_build_with_chrome", lambda *_a, **_kw: None)
        panel = host._panel_for(registry.get("host-more-probe"))
        panel.mark_built(True)

        host.pop_out("host-more-probe")

        assert "hide" in panel.events

    def test_current_panel_gets_notice(self, host, registered, monkeypatch):
        notices: list[str] = []
        monkeypatch.setattr(host, "container", TkLike())
        monkeypatch.setattr(host, "_build_with_chrome", lambda *_a, **_kw: None)
        monkeypatch.setattr(host, "_render_popout_notice", lambda key, spec: notices.append(key))
        host._current = "host-more-probe"

        host.pop_out("host-more-probe")

        assert notices == ["host-more-probe"]

    def test_pop_in_current_panel_selects_again(self, host, registered, monkeypatch):
        """收回**当前**面板 ⇒ 要走 `select()` 重建，而不是只删记账。"""
        monkeypatch.setattr(host, "container", TkLike())
        monkeypatch.setattr(host, "_build_with_chrome", lambda *_a, **_kw: None)
        host.pop_out("host-more-probe")
        host._current = "host-more-probe"
        selected: list[str] = []
        monkeypatch.setattr(host, "select", lambda key: (selected.append(key), True)[1])
        monkeypatch.setattr(host, "_notify_layout_changed", lambda: None)

        assert host.pop_in("host-more-probe") is True
        assert selected == ["host-more-probe"], "收回时没有重建面板（宿主区会空着）"


class TestChromePolishLog:
    def test_legacy_panel_is_polished_with_count(self, registered, monkeypatch):
        """`_build_with_chrome` 对 legacy 面板润色后要记条 debug（含控件数）。

        这条**必须用真实 Tk**：外壳要 `tk.Frame` / `ui_kit.button` / `StatusBar`，
        那些是 `ui_kit` 里的真实构造，替身顶不上（会报 `master.tk` 缺失）。
        无显示环境时 skip —— 该分支本身就是 Tk 专属行为。
        """
        import sys

        sys.path.insert(0, str(Path(__file__).parent))
        from _tk_harness import TkUnavailable, create_root

        try:
            root = create_root()
        except TkUnavailable:
            pytest.skip("无显示环境，跳过真实 Tk 外壳用例")

        try:
            import app.ui.panels.ui_kit as ui_kit

            seen: list[int] = []
            monkeypatch.setattr(ui_kit, "polish_legacy", lambda _w: (seen.append(7), 7)[1])
            monkeypatch.setattr(registry.PanelSpec, "legacy", property(lambda self: True))

            host = PanelHost(FakeApp(), root)
            spec = registry.get("host-more-probe")
            panel = host._panel_for(spec)
            frame = tk.Frame(root)

            host._build_with_chrome(panel, spec, frame)

            assert panel.is_built is True
            assert seen == [7], "legacy 面板没被润色"
            assert getattr(panel, "_chrome_content", None) is not None, "外壳没有把内容区交给面板"
        finally:
            root.destroy()
