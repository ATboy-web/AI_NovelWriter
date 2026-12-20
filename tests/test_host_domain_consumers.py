"""宿主对"曾无人订阅"的四类领域事件的消费（2026-12-20 清理）。

原先 `outline.changed` / `config.changed` / `foreshadow.changed` / `biography.generated`
只发布、无人订阅（审计 §3.9）。现在由 `PanelHost` 统一消费：
- 大纲写盘 → 刷新主界面章节大纲列表；
- 设置保存 → 刷新状态栏；
- 伏笔回收/放弃 → 运行日志留一行（新增不刷屏）；
- 传记生成 → 刷新角色卡片（传记会回写角色档案）。
"""

from __future__ import annotations

import pytest

from app.events import (
    TOPIC_BIOGRAPHY_GENERATED,
    TOPIC_CONFIG_CHANGED,
    TOPIC_FORESHADOW_CHANGED,
    TOPIC_OUTLINE_CHANGED,
    EventBus,
)
from app.ui.panels import host as host_module
from app.ui.panels.host import PanelHost


class _Widget:
    def __init__(self, *args, **kwargs):
        self.children: list = []
        self.destroyed = 0

    def winfo_children(self):
        return []

    def destroy(self):
        self.destroyed += 1

    def pack(self, **_kw):
        pass

    def pack_forget(self):
        pass

    def cget(self, key):
        return ""


class _App:
    def __init__(self):
        self.event_bus = None
        self.calls: list[tuple[str, str]] = []

    def _log(self, message):
        self.calls.append(("log", message))

    def _refresh_outline_list(self):
        self.calls.append(("outline", ""))

    def _update_status(self):
        self.calls.append(("status", ""))

    def _update_char_display(self):
        self.calls.append(("chars", ""))


@pytest.fixture
def host_env(monkeypatch):
    monkeypatch.setattr(host_module.tk, "Frame", lambda *a, **kw: _Widget())
    monkeypatch.setattr(host_module.tk, "PanedWindow", lambda *a, **kw: _Widget(), raising=False)
    bus = EventBus(name="consumer-test")
    app = _App()
    host = PanelHost(app, _Widget(), bus=bus)
    return host, app, bus


class TestHostConsumesReservedTopics:
    def test_all_four_topics_have_a_subscriber(self, host_env):
        _host, _app, bus = host_env
        for topic in (
            TOPIC_OUTLINE_CHANGED,
            TOPIC_CONFIG_CHANGED,
            TOPIC_FORESHADOW_CHANGED,
            TOPIC_BIOGRAPHY_GENERATED,
        ):
            assert bus.has_subscribers(topic), f"{topic} 仍无订阅者"

    def test_outline_changed_refreshes_outline_list(self, host_env):
        _host, app, bus = host_env
        bus.publish(TOPIC_OUTLINE_CHANGED, {"count": 3})
        assert ("outline", "") in app.calls

    def test_config_changed_refreshes_status_bar(self, host_env):
        _host, app, bus = host_env
        bus.publish(TOPIC_CONFIG_CHANGED, {})
        assert ("status", "") in app.calls

    def test_biography_generated_refreshes_character_cards(self, host_env):
        _host, app, bus = host_env
        bus.publish(TOPIC_BIOGRAPHY_GENERATED, {"character": "林风"})
        assert ("chars", "") in app.calls

    def test_foreshadow_added_is_quiet_but_resolved_logs(self, host_env):
        _host, app, bus = host_env
        bus.publish(TOPIC_FORESHADOW_CHANGED, {"event": "added", "item": {"text": "门后的影子"}})
        assert not any(kind == "log" for kind, _ in app.calls)

        bus.publish(TOPIC_FORESHADOW_CHANGED, {"event": "resolved", "item": {"text": "门后的影子"}})
        bus.publish(TOPIC_FORESHADOW_CHANGED, {"event": "abandoned", "item": {"text": "旧线头"}})
        logs = [msg for kind, msg in app.calls if kind == "log"]
        assert any("已回收" in m and "门后的影子" in m for m in logs)
        assert any("已放弃" in m and "旧线头" in m for m in logs)

    def test_handlers_tolerate_app_without_hooks(self, monkeypatch):
        monkeypatch.setattr(host_module.tk, "Frame", lambda *a, **kw: _Widget())
        monkeypatch.setattr(host_module.tk, "PanedWindow", lambda *a, **kw: _Widget(), raising=False)
        bus = EventBus(name="bare-app")
        app = type("BareApp", (), {"event_bus": None, "_log": lambda self, _m: None})()
        PanelHost(app, _Widget(), bus=bus)

        for topic in (
            TOPIC_OUTLINE_CHANGED,
            TOPIC_CONFIG_CHANGED,
            TOPIC_BIOGRAPHY_GENERATED,
            TOPIC_FORESHADOW_CHANGED,
        ):
            bus.publish(topic, {"event": "resolved", "item": {"text": "x"}})

    def test_detach_all_unsubscribes_consumers(self, host_env):
        host, app, bus = host_env
        host.detach_all()
        before = list(app.calls)
        bus.publish(TOPIC_OUTLINE_CHANGED, {})
        bus.publish(TOPIC_CONFIG_CHANGED, {})
        bus.publish(TOPIC_BIOGRAPHY_GENERATED, {})
        assert app.calls == before
