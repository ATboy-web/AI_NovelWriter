"""`host` 最后 37 行：脱出/收回、布局切换、以及 Tk 异常降级。

## 这些行为为什么值得单测

| 行为 | 坏了会怎样 |
|---|---|
| `pop_out` 建窗失败要回退 | 留下一个**空窗口**，用户以为面板坏了 |
| `pop_out` 脱出右栏 ⇒ 降级单栏 | 留一个空右栏，看上去像"面板丢了" |
| `set_secondary` 拒绝三个非法值 | 同一面板占两栏 ⇒ 两份控件争同一份状态 |
| `_restage` 右栏建不起来 ⇒ 降级 | 空框比单栏更让人困惑 |
| `_frame_for` 的 `cget` 抛 TclError | 控件已销毁时拿不到 bg，整个渲染中断 |

做法：把 `tk.Toplevel` / `tk.Frame` 换成替身，`_build_with_chrome` 用
可编程的成功/失败，判据落在"状态是否一致、有没有留残骸"。
"""

from __future__ import annotations

import tkinter as tk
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
        self.protocols: dict[str, Any] = {}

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
        self.protocols[name] = handler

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

    def sash_coord(self, *_a):
        return (0, 0)


class FakeApp:
    def __init__(self):
        self.ai_client = object()
        self.current_novel_dir = None
        self.event_bus = None


class Probe(BasePanel):
    key = "host-last-probe"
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
    key = "host-last-other"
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
        registry.PANEL_REGISTRY.pop("host-last-probe", None)
        registry.PANEL_REGISTRY.pop("host-last-other", None)
        registry.PANEL_REGISTRY.pop("host-last-never", None)


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setattr(host_module.tk, "Frame", lambda *a, **kw: FakeWidget(*a, **kw))
    monkeypatch.setattr(host_module.tk, "Toplevel", lambda *a, **kw: FakeWidget(*a, **kw), raising=False)
    monkeypatch.setattr(
        host_module.tk, "StringVar", lambda *a, **kw: type("V", (), {"_v": None, "set": lambda s, v: None})()
    )
    return PanelHost(FakeApp(), FakeWidget())


class TestSecondarySelection:
    def test_title_maps_to_key(self, host, registered):
        """下拉框给的是**标题**，必须换成 key 再停靠 —— 换错就等于选谁都不生效。"""
        host._title_to_key = {"探针": "host-last-probe"}
        host.select("host-last-other")

        host._on_secondary_selected("探针")

        assert host._layout.secondary == "host-last-probe"

    def test_unknown_title_is_ignored(self, host, registered):
        host._title_to_key = {}

        host._on_secondary_selected("不存在的标题")  # 不抛即通过

        assert host._layout.secondary == ""


class TestLegacyChromeRepolish:
    """迁移面板的 `on_show()` 会重建控件，润色必须跟着重跑（否则切回来"掉皮"）。"""

    def test_repolish_after_on_show(self, host, registered, monkeypatch):
        """`spec.legacy` 为真时，`on_show` 之后必须再润色一次。

        `legacy` 是 `PanelSpec` 的 **property**（由 `panel_cls.legacy_migration` 派生），
        不是字段；而用 `type()` 造子类会触发 `BasePanel.__init_subclass__` 的
        **自动注册**（同一 key 直接抛 ValueError）。所以这里直接临时替换 property。
        """
        import app.ui.panels.ui_kit as ui_kit

        polished: list[Any] = []
        monkeypatch.setattr(ui_kit, "polish_legacy", lambda widget: polished.append(widget) or 3)
        monkeypatch.setattr(registry.PanelSpec, "legacy", property(lambda self: True))

        spec = registry.get("host-last-probe")
        panel = host._panel_for(spec)
        panel.mark_built(True)
        panel._chrome_content = FakeWidget()
        # ❗ 还有第二个条件：`isinstance(frame, tk.Misc)`。
        # 假 Frame 不满足 ⇒ 必须先把它塞进 `_frames` 缓存，`_frame_for` 才会原样返回。
        host._frames["host-last-probe"] = _TkLikeWidget()

        host._render(spec, "host-last-probe")

        assert panel.events == ["show"], "on_show 没有被调用（判断分支没走到）"
        assert polished, "legacy 面板重建后没有重新润色（会掉回系统默认色）"


class TestRefresh:
    def test_no_key_returns_false(self, host, monkeypatch):
        monkeypatch.setattr(registry, "default_key", lambda: "")

        assert host.refresh() is False

    def test_rebuild_popout_missing_window(self, host, registered):
        """窗口已被 WM 关掉但记账还在 ⇒ 返回 False，不抛。"""
        host._popouts.pop("host-last-probe", None)

        assert host._rebuild_popout("host-last-probe") is False

    def test_rebuild_popout_build_failure(self, host, registered, monkeypatch):
        host._popouts["host-last-probe"] = FakeWidget()
        host._panel_for(registry.get("host-last-probe"))

        def boom(*_a, **_kw):
            raise RuntimeError("面板构建失败")

        monkeypatch.setattr(host, "_build_with_chrome", boom)

        assert host._rebuild_popout("host-last-probe") is False

    def test_rebuild_popout_success(self, host, registered, monkeypatch):
        host._popouts["host-last-probe"] = FakeWidget()
        host._panel_for(registry.get("host-last-probe"))
        monkeypatch.setattr(host, "_build_with_chrome", lambda *_a, **_kw: None)

        assert host._rebuild_popout("host-last-probe") is True


class TestPopOut:
    def test_unknown_key(self, host):
        assert host.pop_out("host-last-never") is False

    def test_non_tk_container(self, host, registered):
        """测试替身容器 ⇒ 返回 False（既定行为，不抛）。"""
        host.container = FakeWidget()

        assert host.pop_out("host-last-probe") is False

    def test_build_failure_cleans_up(self, host, registered, monkeypatch):
        """🔴 建窗失败要**回退干净** —— 留一个空窗口比报错更糟。"""
        monkeypatch.setattr(host, "container", _TkLikeWidget())

        def boom(*_a, **_kw):
            raise RuntimeError("构建失败")

        monkeypatch.setattr(host, "_build_with_chrome", boom)

        assert host.pop_out("host-last-probe") is False
        assert "host-last-probe" not in host._popouts, "失败后仍记账成已脱出"

    def test_popped_out_secondary_downgrades_to_single(self, host, registered, monkeypatch):
        """脱出的正是右栏面板 ⇒ 分栏失去意义，必须降级单栏（否则留空框）。"""
        monkeypatch.setattr(host, "container", _TkLikeWidget())
        monkeypatch.setattr(host, "_build_with_chrome", lambda *_a, **_kw: None)
        host._layout = host._layout.copy(mode=MODE_SPLIT, secondary="host-last-probe")

        host.pop_out("host-last-probe")

        assert host._layout.mode == MODE_SINGLE
        assert host._layout.secondary == ""

    def test_repeated_pop_out_raises_existing(self, host, registered, monkeypatch):
        monkeypatch.setattr(host, "container", _TkLikeWidget())
        monkeypatch.setattr(host, "_build_with_chrome", lambda *_a, **_kw: None)
        host.pop_out("host-last-probe")

        assert host.pop_out("host-last-probe") is True


class TestPopIn:
    def test_missing_window(self, host):
        assert host.pop_in("host-last-never") is False

    def test_removes_from_popped_list(self, host, registered, monkeypatch):
        monkeypatch.setattr(host, "container", _TkLikeWidget())
        monkeypatch.setattr(host, "_build_with_chrome", lambda *_a, **_kw: None)
        host.pop_out("host-last-probe")

        assert host.pop_in("host-last-probe") is True
        assert "host-last-probe" not in host._layout.popped_out

    def test_raise_missing_window_is_noop(self, host):
        host._raise_popout("host-last-never")  # 不抛即通过


class TestLayoutMode:
    def test_invalid_mode(self, host):
        assert host.set_layout_mode("三栏") is False

    def test_split_with_single_panel_fails(self, host, monkeypatch):
        """注册表只有一个面板时不能分栏 —— 返回 False 而不是硬分。"""
        original = registry.all_panels
        monkeypatch.setattr(registry, "all_panels", lambda: original()[:1])

        assert host.set_layout_mode(MODE_SPLIT) is False

    def test_same_mode_is_idempotent(self, host, registered):
        host.set_layout_mode(MODE_SINGLE)

        assert host.set_layout_mode(MODE_SINGLE) is True

    def test_switch_updates_mode_var(self, host, registered):
        class Var:
            def __init__(self):
                self.value = None

            def set(self, value):
                self.value = value

        var = Var()
        host._mode_var = var

        host.set_layout_mode(MODE_SPLIT)

        assert var.value == MODE_SPLIT, "切换后单选钮没同步（界面显示单栏、实际分栏）"


class TestSetSecondary:
    def test_unknown_key(self, host, registered):
        assert host.set_secondary("host-last-never") is False

    def test_same_as_primary_refused(self, host, registered):
        """同一面板不能占两栏 —— 两份控件争同一份状态。"""
        host._layout = host._layout.copy(primary="host-last-probe")

        assert host.set_secondary("host-last-probe") is False

    def test_popped_out_refused(self, host, registered, monkeypatch):
        monkeypatch.setattr(host, "container", _TkLikeWidget())
        monkeypatch.setattr(host, "_build_with_chrome", lambda *_a, **_kw: None)
        host.pop_out("host-last-other")

        assert host.set_secondary("host-last-other") is False

    def test_auto_switches_to_split(self, host, registered):
        host._layout = host._layout.copy(primary="host-last-probe", mode=MODE_SINGLE)

        assert host.set_secondary("host-last-other") is True
        assert host._layout.mode == MODE_SPLIT


class TestDefaultSecondary:
    def test_unknown_primary_category(self, host, registered, monkeypatch):
        host._layout = host._layout.copy(primary="host-last-never")

        candidate = host._default_secondary()

        assert candidate in {spec.key for spec in registry.all_panels()}

    def test_no_candidates_returns_empty(self, host, registered, monkeypatch):
        """除主栏外全都脱出了 ⇒ 返回空串（不硬塞一个已在别处的面板）。"""
        specs = registry.all_panels()
        host._layout = host._layout.copy(primary=specs[0].key)
        host._popouts = {spec.key: FakeWidget() for spec in specs[1:]}

        assert host._default_secondary() == ""


class TestStageAndSash:
    def test_sash_released_without_paned(self, host):
        host._paned = None

        host._on_sash_released(None)  # 不抛即通过

    def test_sash_released_updates_ratio(self, host):
        class Paned(FakeWidget):
            def winfo_width(self):
                return 100

            def sash_coord(self, *_a):
                return (40, 0)

        host._paned = Paned()

        host._on_sash_released(None)

        assert 0 < host._layout.ratio < 1

    def test_restage_downgrades_when_secondary_fails(self, host, registered, monkeypatch):
        """右栏面板建不起来 ⇒ 降级单栏，不留空框。"""
        host._layout = host._layout.copy(mode=MODE_SPLIT, secondary="host-last-other")
        monkeypatch.setattr(host, "select", lambda _k: True)
        monkeypatch.setattr(host, "_render", lambda *_a: False)
        monkeypatch.setattr(host, "_apply_ratio", lambda: None)

        host._restage()

        assert host._layout.mode == MODE_SINGLE

    def test_destroy_stage_skips_popouts(self, host, registered):
        """脱出面板的控件在独立窗口里 —— 清舞台时不能通知它 on_hide、也不标待重建。"""
        panel = host._panel_for(registry.get("host-last-probe"))
        panel.mark_built(True)
        host._popouts["host-last-probe"] = FakeWidget()

        host._destroy_stage()

        assert panel.events == [], "脱出面板被误通知 on_hide"
        assert panel.is_built is True


class TestFrameFor:
    def test_cget_tcl_error_falls_back_to_plain_frame(self, host, registered):
        """容器已销毁时 `cget("bg")` 抛 TclError —— 必须降级建无 bg 的 Frame。"""

        class DeadCget(FakeWidget):
            def cget(self, _key):
                raise tk.TclError("已销毁")

        host.container = DeadCget()

        frame = host._frame_for("host-last-probe")

        assert frame is not None


class _TkLikeWidget(FakeWidget):
    """`isinstance(x, tk.Misc)` 为真的替身 —— 用 `MagicMock(spec=...)` 的思路，
    但保留 FakeWidget 的行为（`MagicMock` 的 `winfo_children` 会返回 Mock 列表）。"""

    __class__ = tk.Misc

    def __init__(self):
        super().__init__()
