"""`BasePanel` 的容错分支（档 3：面板崩了整页不能用）。

## 为什么这些方法值得单独测

它们是**五个面板共用的**：`_set_detail` 在 lineage / mcp / plugin / rework / skills
里逐字相同（"临时解除只读 → 清空 → 写入 → 恢复只读"）。这种公共代码一旦出错，
五个面板同时坏，而现象是"详情区不刷新"或"面板直接崩"。

判据重点在**最坏情况下不崩**：
- `_detail` 还不存在（事件早于 build）⇒ 静默返回
- 控件已销毁 ⇒ 吞掉异常
- 没有 `app.root` ⇒ `_host_widget` 返回 None 而不是 AttributeError
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.ui.panels import ui_kit
from app.ui.panels.base import BasePanel


class FakeText:
    """只实现 `_set_detail` 用到的那四个方法。"""

    def __init__(self, *, fail_on: str | None = None):
        self.state = "disabled"
        self.content = ""
        self.calls: list[str] = []
        self._fail_on = fail_on

    def config(self, **kwargs):
        if self._fail_on == "config" or "destroyed" in kwargs:
            raise RuntimeError("控件已销毁")
        self.calls.append(f"config:{kwargs.get('state', '')}")
        if "state" in kwargs:
            self.state = kwargs["state"]

    def delete(self, *_args):
        if self._fail_on == "delete":
            raise RuntimeError("控件已销毁")
        self.calls.append("delete")
        self.content = ""

    def insert(self, _index, text):
        if self._fail_on == "insert":
            raise RuntimeError("控件已销毁")
        self.calls.append("insert")
        self.content = text


class FakeApp:
    def __init__(self, *, root: Any = None):
        self.root = root


class Panel(BasePanel):
    panel_key = "test_base_panel"
    title = "测试面板"

    def build(self, parent):
        self.mark_built(True)
        return parent


class TestSetDetail:
    def test_missing_widget_is_noop(self):
        """事件可能早于 build —— "详情没刷新"远好过"面板崩掉"。"""
        panel = Panel(FakeApp())

        panel._set_detail("内容")  # 不抛即通过

    def test_writes_and_restores_readonly(self):
        text = FakeText()
        panel = Panel(FakeApp())
        panel._detail = text

        panel._set_detail("第 3 章：评分 88")

        assert text.content == "第 3 章：评分 88"
        assert text.state == "disabled", "写完没有恢复只读 —— 用户能直接把详情区改成可编辑"
        assert text.calls == ["config:normal", "delete", "insert", "config:disabled"]

    def test_destroyed_widget_is_swallowed(self):
        panel = Panel(FakeApp())
        panel._detail = FakeText(fail_on="insert")

        panel._set_detail("内容")  # 不抛即通过

    def test_empty_text_still_clears(self):
        text = FakeText()
        text.content = "旧内容"
        panel = Panel(FakeApp())
        panel._detail = text

        panel._set_detail("")

        assert text.content == ""


class TestHostWidget:
    def test_prefers_app_root(self):
        root = object()
        panel = Panel(FakeApp(root=root))

        assert panel._host_widget() is root

    def test_falls_back_to_tool_content_frame(self):
        frame = object()

        class AppWithFrame:
            root = None
            tool_content_frame = frame

        panel = Panel(AppWithFrame())

        assert panel._host_widget() is frame

    def test_none_when_app_missing_root(self):
        panel = Panel(None)

        assert panel._host_widget() is None


class TestNotify:
    def test_toast_targets_container(self, monkeypatch):
        seen: list = []
        monkeypatch.setattr(ui_kit, "toast", lambda target, text, **kw: seen.append((target, text, kw)))
        container = object()
        panel = Panel(FakeApp())
        panel.container = container

        panel.notify("已保存", kind="success")

        assert seen and seen[0][0] is container
        assert seen[0][1] == "已保存"

    def test_toast_falls_back_to_host_widget(self, monkeypatch):
        seen: list = []
        monkeypatch.setattr(ui_kit, "toast", lambda target, text, **kw: seen.append(target))
        root = object()
        panel = Panel(FakeApp(root=root))

        panel.notify("提示")

        assert seen[0] is root


class TestBuiltFlag:
    """`is_built` 是**属性**不是方法（写成 `is_built()` 会 TypeError）。"""

    def test_not_built_initially(self):
        assert Panel(FakeApp()).is_built is False

    def test_mark_built(self):
        panel = Panel(FakeApp())
        panel.mark_built(True)

        assert panel.is_built is True

    def test_mark_unbuilt(self):
        panel = Panel(FakeApp())
        panel.mark_built(True)
        panel.mark_built(False)

        assert panel.is_built is False


class TestStatusAndConfirm:
    def test_status_without_bar_is_safe(self):
        """宿主没注入状态栏时静默返回 —— 面板不该因为没状态栏就崩。"""
        panel = Panel(FakeApp())

        panel.set_status("就绪")  # 不抛即通过

    def test_status_goes_to_host_bar(self):
        seen: list = []

        class Bar:
            def set(self, text, kind):
                seen.append((text, kind))

        panel = Panel(FakeApp())
        panel._status_bar = Bar()

        panel.set_status("出错", kind="error")

        assert seen == [("出错", "error")]


class TestFocusSearch:
    """`Ctrl+F` 的落点：优先本面板的搜索框，否则广度遍历找 `_ui_kit_search` 标记的控件。"""

    def _panel(self, **attrs):
        panel = Panel(FakeApp())
        for key, value in attrs.items():
            setattr(panel, key, value)
        return panel

    def test_direct_search_entry(self):
        class Entry:
            def __init__(self):
                self.focused = False

            def focus_set(self):
                self.focused = True

        entry = Entry()
        panel = self._panel(_toolkit_search_entry=entry)

        assert panel.focus_search() is True
        assert entry.focused is True

    def test_direct_entry_tcl_error_returns_false(self):
        """控件已销毁时 `focus_set` 抛 TclError —— 降级成 False，不能炸。"""
        import tkinter as tk

        class Dead:
            def focus_set(self):
                raise tk.TclError("已销毁")

        panel = self._panel(_toolkit_search_entry=Dead())

        assert panel.focus_search() is False

    def test_no_container(self):
        assert Panel(FakeApp()).focus_search() is False

    def test_finds_marked_child(self):
        class Child:
            _ui_kit_search = True

            def __init__(self):
                self.focused = False

            def focus_set(self):
                self.focused = True

        target = Child()

        class Container:
            def winfo_children(self):
                return [target]

        panel = self._panel(container=Container())

        assert panel.focus_search() is True
        assert target.focused is True

    def test_walks_into_grandchildren(self):
        """搜索框可能嵌在 tool_content_frame 里两三层 —— 必须递归找。"""

        class Leaf:
            _ui_kit_search = True

            def __init__(self):
                self.focused = False

            def focus_set(self):
                self.focused = True

        leaf = Leaf()

        class Mid:
            def winfo_children(self):
                return [leaf]

        class Root:
            def winfo_children(self):
                return [Mid()]

        panel = self._panel(container=Root())

        assert panel.focus_search() is True

    def test_returns_false_when_no_marked_child(self):
        class Child:
            def winfo_children(self):
                return []

        class Container:
            def winfo_children(self):
                return [Child()]

        assert self._panel(container=Container()).focus_search() is False

    def test_winfo_children_tcl_error_returns_false(self):
        import tkinter as tk

        class Dead:
            def winfo_children(self):
                raise tk.TclError("已销毁")

        assert self._panel(container=Dead()).focus_search() is False

    def test_marked_child_focus_error_returns_false(self):
        import tkinter as tk

        class Child:
            _ui_kit_search = True

            def focus_set(self):
                raise tk.TclError("已销毁")

        class Container:
            def winfo_children(self):
                return [Child()]

        assert self._panel(container=Container()).focus_search() is False

    def test_falls_back_to_tool_content_frame(self):
        class Child:
            _ui_kit_search = True

            def __init__(self):
                self.focused = False

            def focus_set(self):
                self.focused = True

        target = Child()

        class Frame:
            def winfo_children(self):
                return [target]

        panel = self._panel(tool_content_frame=Frame())

        assert panel.focus_search() is True


class TestOpenNovelDir:
    """打开另一个作品要**交给宿主**的 `_load_novel` —— 自己拼流程必然漏步骤。"""

    def test_empty_dir_returns_false(self):
        assert Panel(FakeApp()).open_novel_dir("") is False
        assert Panel(FakeApp()).open_novel_dir(None) is False

    def test_no_host_loader(self):
        """宿主没提供入口时返回 False 并告警（调用方据此提示）。"""
        assert Panel(FakeApp()).open_novel_dir("/tmp/novel") is False

    def test_delegates_to_host(self, tmp_path):
        seen: list[Path] = []

        class Host:
            root = None
            tool_content_frame = None

            def _load_novel(self, path):
                seen.append(path)

        panel = Panel(Host())

        assert panel.open_novel_dir(tmp_path) is True
        assert seen == [tmp_path]

    def test_loader_failure_returns_false(self):
        class Host:
            root = None
            tool_content_frame = None

            def _load_novel(self, *_a):
                raise RuntimeError("作品损坏")

        assert Panel(Host()).open_novel_dir("/tmp/x") is False

    def test_non_callable_loader_is_ignored(self):
        class Host:
            root = None
            tool_content_frame = None
            _load_novel = "不是可调用对象"

        assert Panel(Host()).open_novel_dir("/tmp/x") is False


class TestAttributeProxying:
    """属性代理：面板可以直接写 `self.ai_client`，与 v2 写法一致。"""

    def test_read_forwards_to_host(self):
        class Host:
            ai_client = "AI-CLIENT"
            root = None
            tool_content_frame = None

        panel = Panel(Host())

        assert panel.ai_client == "AI-CLIENT"

    def test_dunder_is_not_proxied(self):
        """`copy` / `pickle` 会探测一堆 dunder，转发只会得到迷惑的 AttributeError。"""

        class Host:
            root = None
            tool_content_frame = None

        panel = Panel(Host())

        with pytest.raises(AttributeError):
            panel.__deepcopy__

    def test_unbound_panel_raises_readable_error(self):
        panel = Panel(None)

        with pytest.raises(AttributeError, match="未绑定宿主"):
            panel.ai_client

    def test_local_write_does_not_leak_to_host(self):
        class Host:
            root = None
            tool_content_frame = None

        panel = Panel(Host())
        panel.some_local = 1

        assert "some_local" not in vars(panel.app), "面板写属性漏到了宿主身上"

    def test_proxy_writes_class_forwards(self):
        class Host:
            root = None
            tool_content_frame = None
            shared = 0

        class ProxyPanel(Panel):
            panel_key = "test_proxy_panel"
            proxy_writes = True

        panel = ProxyPanel(Host())
        panel.shared = 42

        assert panel.app.shared == 42

    def test_proxy_writes_still_keeps_private_locally(self):
        class Host:
            root = None
            tool_content_frame = None

        class ProxyPanel(Panel):
            panel_key = "test_proxy_private_panel"
            proxy_writes = True

        panel = ProxyPanel(Host())
        panel._secret = "x"

        assert panel.__dict__["_secret"] == "x"
        assert not hasattr(panel.app, "_secret")


class TestDetach:
    def test_detach_clears_host_and_built_flag(self):
        class Host:
            root = None
            tool_content_frame = None

        panel = Panel(Host())
        panel.mark_built(True)

        panel.detach()

        assert panel.__dict__["app"] is None
        assert panel.is_built is False

    def test_on_hide_exception_still_detaches(self):
        """`on_hide` 抛错也要完成脱离 —— 否则宿主退出时留着半死面板。"""

        class Host:
            root = None
            tool_content_frame = None

        class BadPanel(Panel):
            panel_key = "test_bad_detach_panel"

            def on_hide(self):
                raise RuntimeError("on_hide 坏了")

        panel = BadPanel(Host())

        with pytest.raises(RuntimeError):
            panel.detach()

        assert panel.__dict__["app"] is None, "on_hide 抛错后没有脱离宿主"


class TestBuildNotImplemented:
    def test_base_build_raises(self):
        panel = Panel(FakeApp())

        with pytest.raises(NotImplementedError, match="build"):
            BasePanel.build(panel, None)


class TestConfirmAndApply:
    """`confirm_and_apply` 是"删除/卸载"类不可逆操作的统一形态。

    此前 `mcp_panel._on_remove` 与 `plugin_panel._on_uninstall` 是逐字相同的两份副本
    （取选中项 → 确认 → 调管理器 → 按 `ok` 报结果），差别只有文案与方法名。
    """

    class Result:
        def __init__(self, ok, message="完成"):
            self.ok = ok
            self.message = message

    def test_cancelled_does_not_run_action(self, monkeypatch):
        from app import dialogs

        monkeypatch.setattr(dialogs, "confirm", lambda *_a, **_kw: False)
        ran: list[bool] = []
        panel = Panel(FakeApp())

        result = panel.confirm_and_apply(prompt="确定删除？", title="删除", action=lambda: ran.append(True))

        assert result is False
        assert ran == [], "用户取消后仍然执行了动作"

    def test_confirmed_runs_action_and_reports(self, monkeypatch):
        from app import dialogs

        monkeypatch.setattr(dialogs, "confirm", lambda *_a, **_kw: True)
        seen: list[tuple] = []
        panel = Panel(FakeApp())
        panel._set_effect = lambda text, kind: seen.append((text, kind))

        result = panel.confirm_and_apply(prompt="确定？", title="删除", action=lambda: self.Result(True, "已删除"))

        assert result is True
        assert seen == [("已删除", "success")]

    def test_failure_reports_error_kind(self, monkeypatch):
        from app import dialogs

        monkeypatch.setattr(dialogs, "confirm", lambda *_a, **_kw: True)
        seen: list[tuple] = []
        panel = Panel(FakeApp())
        panel._set_effect = lambda text, kind: seen.append((text, kind))

        panel.confirm_and_apply(prompt="确定？", title="删除", action=lambda: self.Result(False, "删不掉"))

        assert seen == [("删不掉", "error")]

    def test_missing_effect_setter_is_silent(self, monkeypatch):
        """子类没实现 `_set_effect` 时静默跳过状态栏更新 —— 不因此中断操作。"""
        from app import dialogs

        monkeypatch.setattr(dialogs, "confirm", lambda *_a, **_kw: True)
        panel = Panel(FakeApp())

        assert panel.confirm_and_apply(prompt="确定？", title="x", action=lambda: self.Result(True)) is True


class TestAttachEvents:
    """订阅范围：`topics` 参数优先；都为空时不订阅任何主题。"""

    def _panel(self, topics=()):
        class P(Panel):
            panel_key = "test_attach_panel"
            topics_of_interest = topics

        return P(FakeApp())

    def test_empty_topics_subscribes_nothing(self):
        class Bus:
            def __init__(self):
                self.calls = []

            def subscribe(self, topic, handler):
                self.calls.append(topic)
                return lambda: None

        bus = Bus()

        assert self._panel().attach_events(bus) == []
        assert bus.calls == []

    def test_uses_class_topics(self):
        class Bus:
            def __init__(self):
                self.calls = []

            def subscribe(self, topic, handler):
                self.calls.append(topic)
                return lambda: None

        bus = Bus()
        panel = self._panel(topics=("novel.opened", "chapter.saved"))

        panel.attach_events(bus)

        assert bus.calls == ["novel.opened", "chapter.saved"]

    def test_explicit_topics_override_class(self):
        class Bus:
            def __init__(self):
                self.calls = []

            def subscribe(self, topic, handler):
                self.calls.append(topic)
                return lambda: None

        bus = Bus()
        panel = self._panel(topics=("a",))

        panel.attach_events(bus, topics=("b",))

        assert bus.calls == ["b"]

    def test_wildcard_collapses_to_single(self):
        """通配已覆盖一切 —— 与具体主题同订会让同一事件投递两遍。"""
        from app.events import WILDCARD

        class Bus:
            def __init__(self):
                self.calls = []

            def subscribe(self, topic, handler):
                self.calls.append(topic)
                return lambda: None

        bus = Bus()
        panel = self._panel(topics=(WILDCARD, "novel.opened"))

        panel.attach_events(bus)

        assert bus.calls == [WILDCARD]
