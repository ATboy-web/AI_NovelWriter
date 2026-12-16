"""W9 工具调用治理器 + `NovelAgent` 接线。

## 锁住的三件事（与报告的验收条目一一对应）

1. **超轮次终止**：预算用尽后不再执行工具、返回结构化失败，并且**只记一条**诊断
   （每轮刷一条会把日志淹掉，真正有用的那条反而找不到）；
2. **禁用能力不进工具表**：`capability` 未启用的工具不出现在 `available_tools()`，
   按名字调也会被拒（与工具表同一条判据，避免"表里藏起来、按名字却调得动"）；
3. **坏 JSON 重试一次后放弃**：结果不能按 JSON 传输时，把错误通过 `_retry_error`
   回传重试一次；仍坏则回报失败、**不把坏值当结果**；工具不接受该参数时不重试。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app import novel_agent as na
from app.application.tool_governance import ToolCallGovernor
from app.application.tool_policy import DEFAULT_MAX_TOOL_ROUNDS
from app.novel_agent import NovelAgent, Tool, ToolRegistry


def make_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(Tool("ok", "正常工具", lambda **kw: {"got": kw}))
    return registry


class _Diag:
    """记录 `log(category, event, data)` 的诊断替身。"""

    def __init__(self) -> None:
        self.entries: list[tuple] = []

    def log(self, category, event, data=None):
        self.entries.append((category, event, data))

    @property
    def events(self) -> list[str]:
        return [entry[1] for entry in self.entries]


class _StubTool:
    capability = ""
    func = None


class _StubRegistry:
    """`get` 返回一个没有可调用 `func` 的工具定义：用来打"无法重试"那条分支。"""

    def __init__(self, result):
        self.result = result

    def get(self, _name):
        return _StubTool()

    def call(self, _name, **_kwargs):
        return self.result


# ============================================================ 轮次预算


class TestRoundBudget:
    def test_calls_within_budget_pass(self):
        governor = ToolCallGovernor()
        registry = make_registry()

        assert governor.call(registry, "ok", {}, limit=2)["success"] is True
        assert governor.call(registry, "ok", {}, limit=2)["success"] is True
        assert governor.used == 2

    def test_kwargs_default_to_empty_dict(self):
        governor = ToolCallGovernor()

        result = governor.call(make_registry(), "ok", limit=3)

        assert result["result"] == {"got": {}}

    def test_over_limit_is_rejected_and_not_executed(self):
        governor = ToolCallGovernor()
        registry = make_registry()
        governor.call(registry, "ok", {}, limit=1)

        result = governor.call(registry, "ok", {}, limit=1)

        assert result["success"] is False
        assert result["reason"] == "round_limit"
        assert result["tool"] == "ok"
        assert "上限" in result["error"]
        assert governor.used == 1, "被拒绝的调用不占预算"

    def test_over_limit_logs_and_writes_diag_once(self):
        logs: list[str] = []
        diag = _Diag()
        governor = ToolCallGovernor(log=logs.append, diag=lambda: diag)
        registry = make_registry()
        governor.call(registry, "ok", {}, limit=1)

        for _ in range(3):
            governor.call(registry, "ok", {}, limit=1)

        assert diag.events == ["tool_rounds_exhausted"], "超限诊断只记一次，不能每轮刷一条"
        assert diag.entries[0][0] == "WARN"
        assert diag.entries[0][2] == {"tool": "ok", "limit": 1, "used": 1}
        assert len([m for m in logs if "上限" in m]) == 1

    def test_reset_restores_budget(self):
        governor = ToolCallGovernor()
        registry = make_registry()
        governor.call(registry, "ok", {}, limit=1)
        assert governor.call(registry, "ok", {}, limit=1)["success"] is False

        governor.reset()

        assert governor.used == 0
        assert governor.call(registry, "ok", {}, limit=1)["success"] is True


# ============================================================ 能力放行


class TestCapabilityGate:
    def test_disabled_capability_is_blocked(self):
        registry = ToolRegistry()
        registry.register(Tool("mcp_tool", "外部工具", lambda: "ok", capability="mcp:filesystem"))
        diag = _Diag()
        governor = ToolCallGovernor(diag=lambda: diag)

        result = governor.call(registry, "mcp_tool", {}, limit=5, capabilities=[])

        assert result["success"] is False
        assert result["reason"] == "capability_disabled"
        assert "mcp:filesystem" in result["error"]
        assert governor.used == 0, "被能力拦下的调用不占轮次预算"
        assert diag.events == ["tool_capability_blocked"]

    def test_enabled_capability_runs(self):
        registry = ToolRegistry()
        registry.register(Tool("mcp_tool", "外部工具", lambda: "ok", capability="mcp:filesystem"))
        governor = ToolCallGovernor()

        result = governor.call(registry, "mcp_tool", {}, limit=5, capabilities=["mcp:filesystem"])

        assert result["success"] is True

    def test_group_capability_matches_any_child(self):
        registry = ToolRegistry()
        registry.register(Tool("list_mcp", "列工具", lambda: "ok", capability="mcp"))
        governor = ToolCallGovernor()

        assert governor.call(registry, "list_mcp", {}, limit=5, capabilities=["mcp:filesystem"])["success"] is True
        blocked = governor.call(registry, "list_mcp", {}, limit=5, capabilities=[])
        assert blocked["reason"] == "capability_disabled"

    def test_no_filter_when_capabilities_is_none(self):
        registry = ToolRegistry()
        registry.register(Tool("mcp_tool", "外部工具", lambda: "ok", capability="mcp:filesystem"))

        result = ToolCallGovernor().call(registry, "mcp_tool", {}, limit=5, capabilities=None)

        assert result["success"] is True

    def test_missing_tool_is_not_blocked_by_capability(self):
        result = ToolCallGovernor().call(ToolRegistry(), "ghost", {}, limit=5, capabilities=[])

        assert result["success"] is False
        assert "not found" in result["error"]

    def test_mock_registry_is_treated_as_core_tool(self):
        """老测试用 MagicMock 当注册中心：`get()` 返回的是 Mock 对象而不是字符串能力名。"""
        registry = MagicMock()
        registry.call.return_value = {"success": True}

        result = ToolCallGovernor().call(registry, "any", {}, limit=5, capabilities=[])

        assert result["success"] is True


# ============================================================ 返回值校验


class TestPayloadValidation:
    def test_bad_payload_retries_once_with_error_and_recovers(self):
        seen: list[str] = []

        def flaky(content="", _retry_error=""):
            seen.append(_retry_error)
            if _retry_error:
                return "可序列化的结果"
            return {1, 2}  # set 不能按 JSON 传

        registry = ToolRegistry()
        registry.register(Tool("flaky", "第一次坏、带错修好", flaky))
        governor = ToolCallGovernor()

        result = governor.call(registry, "flaky", {"content": "x"}, limit=3)

        assert result["success"] is True
        assert result["result"] == "可序列化的结果"
        assert len(seen) == 2, "只重试一次"
        assert seen[0] == ""
        assert "set" in seen[1], "重试必须带上上次的校验错误"
        assert governor.used == 1, "重试算同一次调用，不另占轮次"

    def test_bad_payload_gives_up_after_one_retry(self):
        calls: list[dict] = []

        def always_bad(**kwargs):
            calls.append(kwargs)
            return {1, 2}

        registry = ToolRegistry()
        registry.register(Tool("always_bad", "永远返回 set", always_bad))
        diag = _Diag()
        logs: list[str] = []
        governor = ToolCallGovernor(log=logs.append, diag=lambda: diag)

        result = governor.call(registry, "always_bad", {}, limit=3)

        assert result["success"] is False
        assert result["reason"] == "invalid_payload"
        assert result["retried"] is True
        assert "JSON" in result["error"]
        assert len(calls) == 2, "只重试一次，不能无限重试"
        assert diag.events == ["tool_payload_invalid"]
        assert diag.entries[0][2]["retried"] is True
        assert any("JSON" in m for m in logs)

    def test_tool_without_retry_param_is_not_retried(self):
        calls: list[int] = []

        def no_retry():
            calls.append(1)
            return {1, 2}

        registry = ToolRegistry()
        registry.register(Tool("no_retry", "不接受重试参数", no_retry))

        result = ToolCallGovernor().call(registry, "no_retry", {}, limit=3)

        assert result["success"] is False
        assert result["reason"] == "invalid_payload"
        assert result["retried"] is False
        assert len(calls) == 1, "工具不接受 `_retry_error` 时不该再调一次"

    def test_non_callable_func_skips_retry(self):
        registry = _StubRegistry({"success": True, "result": {1, 2}})

        result = ToolCallGovernor().call(registry, "bad", {}, limit=3)

        assert result["reason"] == "invalid_payload"
        assert result["retried"] is False


# ============================================================ 诊断不可用


class TestDiagIsolation:
    def test_default_diag_is_none_and_log_is_silent(self):
        """不注入 log/diag 也能跑（默认静默）——治理器不该要求调用方必须先配好诊断。"""
        registry = ToolRegistry()
        registry.register(Tool("bad", "永远返回 set", lambda **kw: {1, 2}))

        result = ToolCallGovernor().call(registry, "bad", {}, limit=3)

        assert result["reason"] == "invalid_payload"

    def test_diag_builder_raising_is_swallowed(self):
        registry = ToolRegistry()
        registry.register(Tool("bad", "永远返回 set", lambda **kw: {1, 2}))

        def _boom():
            raise RuntimeError("诊断日志还没初始化")

        result = ToolCallGovernor(diag=_boom).call(registry, "bad", {}, limit=3)

        assert result["reason"] == "invalid_payload"

    def test_diag_returning_none_is_skipped(self):
        registry = ToolRegistry()
        registry.register(Tool("bad", "永远返回 set", lambda **kw: {1, 2}))

        result = ToolCallGovernor(diag=lambda: None).call(registry, "bad", {}, limit=3)

        assert result["reason"] == "invalid_payload"

    def test_diag_log_failure_is_swallowed(self):
        class _BrokenDiag:
            def log(self, *_a, **_kw):
                raise OSError("磁盘满了")

        registry = ToolRegistry()
        registry.register(Tool("bad", "永远返回 set", lambda **kw: {1, 2}))

        result = ToolCallGovernor(diag=lambda: _BrokenDiag()).call(registry, "bad", {}, limit=3)

        assert result["reason"] == "invalid_payload"


# ============================================================ NovelAgent 接线


class _FakeAI:
    """`NovelAgent.__init__` 会建 `AgentOrchestrator`，后者读 `ai.metrics`。"""

    def __init__(self):
        self.metrics = self

    def chat(self, *_a, **_kw):
        return "正文"

    def record(self, *_a, **_kw):
        pass


class _FakeMemory:
    def __init__(self, novel_dir):
        self.novel_dir = novel_dir

    def get_characters(self, *_a, **_kw):
        return {}


@pytest.fixture
def make_agent(tmp_path):
    def _make(config=None):
        return NovelAgent(_FakeAI(), _FakeMemory(tmp_path), log_callback=lambda _m: None, config=config)

    return _make


class TestAgentToolGovernance:
    def test_round_budget_comes_from_config(self, make_agent):
        assert make_agent(None).max_tool_rounds == DEFAULT_MAX_TOOL_ROUNDS
        assert make_agent({"max_tool_rounds": 5}).max_tool_rounds == 5

    def test_round_budget_is_enforced(self, make_agent):
        agent = make_agent({"max_tool_rounds": 1})

        first = agent.call_tool("check_consistency", content="正文")
        second = agent.call_tool("check_consistency", content="正文")

        assert first["success"] is True
        assert second["success"] is False
        assert second["reason"] == "round_limit"

    def test_over_limit_writes_exactly_one_diagnostic(self, monkeypatch, make_agent):
        diag = _Diag()
        monkeypatch.setattr(na, "_diag_logger", lambda: diag)
        agent = make_agent({"max_tool_rounds": 1})
        agent.call_tool("check_consistency", content="正文")

        for _ in range(3):
            agent.call_tool("check_consistency", content="正文")

        assert diag.events == ["tool_rounds_exhausted"]

    def test_generate_resets_round_budget(self, monkeypatch, make_agent):
        """新的一章 = 新的预算：不清零的话第二章一开写就被拒。"""
        agent = make_agent({"max_tool_rounds": 1})
        agent.call_tool("check_consistency", content="正文")
        assert agent._tool_guard().used == 1

        class _StubRunner:
            last_quality = None
            last_fitness = None
            needs_human_review = False

            def __init__(self, deps):
                self.deps = deps

            def execute(self, *_args):
                return "正文"

        monkeypatch.setattr(na, "GenerateWithCollaboration", lambda deps: _StubRunner(deps))

        assert agent.generate_with_collaboration(1, "标题", "大纲", 1000) == "正文"
        assert agent._tool_guard().used == 0

    def test_collaboration_uses_the_governed_entry(self, make_agent):
        agent = make_agent(None)
        deps = agent._collaboration_deps()

        assert deps.call_tool == agent.call_tool, "编排的工具调用必须走受治理入口，而不是裸 `tools.call`"

    def test_agent_without_init_still_gets_a_governor(self):
        """既有测试用 `NovelAgent.__new__` 造替身（跳过 `__init__`）：治理器要按需补建。"""
        agent = NovelAgent.__new__(NovelAgent)
        agent.tools = ToolRegistry()
        agent.tools.register(Tool("ping", "回声", lambda: "pong"))
        agent.log = lambda _message: None

        assert not hasattr(agent, "max_tool_rounds")
        assert agent.call_tool("ping")["result"] == "pong"
        assert agent._tool_guard().used == 1

    def test_capability_disabled_tool_is_rejected(self, monkeypatch, make_agent):
        monkeypatch.setattr(NovelAgent, "_plugin_capabilities", staticmethod(lambda: []))
        monkeypatch.setattr(NovelAgent, "_mcp_capabilities", staticmethod(lambda: []))
        agent = make_agent(None)

        result = agent.call_tool("list_mcp_tools")

        assert result["success"] is False
        assert result["reason"] == "capability_disabled"
        assert "mcp" in result["error"]


# ============================================================ 工具表按能力过滤


class TestToolTableCapabilities:
    def test_disabled_capability_tool_is_not_listed(self, monkeypatch, make_agent):
        monkeypatch.setattr(NovelAgent, "_plugin_capabilities", staticmethod(lambda: []))
        monkeypatch.setattr(NovelAgent, "_mcp_capabilities", staticmethod(lambda: []))
        agent = make_agent(None)
        agent.tools.register(Tool("extra", "插件工具", lambda: "ok", capability="plugin:去油文风"))

        names = {item["name"] for item in agent.available_tools()}

        assert "extra" not in names, "能力未启用的插件工具不该进工具表"
        assert "check_consistency" in names, "内置工具（无 capability）不受能力开关影响"
        assert "list_mcp_tools" not in names, "没有任何 MCP 能力启用时，MCP 工具不进过滤后的工具表"

    def test_enabled_capabilities_bring_tools_back(self, monkeypatch, make_agent):
        monkeypatch.setattr(NovelAgent, "_plugin_capabilities", staticmethod(lambda: ["plugin:去油文风"]))
        monkeypatch.setattr(NovelAgent, "_mcp_capabilities", staticmethod(lambda: ["mcp:filesystem"]))
        agent = make_agent(None)
        agent.tools.register(Tool("extra", "插件工具", lambda: "ok", capability="plugin:去油文风"))

        names = {item["name"] for item in agent.available_tools()}

        assert {"extra", "list_mcp_tools", "call_mcp_tool", "check_consistency"} <= names

    def test_unfiltered_listing_keeps_every_tool(self, make_agent):
        agent = make_agent(None)

        tools = {item["name"]: item for item in agent.tools.list_tools()}

        assert {"list_mcp_tools", "call_mcp_tool", "check_consistency"} <= set(tools)
        assert tools["call_mcp_tool"]["capability"] == "mcp"
        assert tools["check_consistency"].get("capability") is None, "内置工具的条目形状保持不变"

    def test_agent_type_filter_and_capability_filter_compose(self, monkeypatch, make_agent):
        monkeypatch.setattr(NovelAgent, "_plugin_capabilities", staticmethod(lambda: []))
        monkeypatch.setattr(NovelAgent, "_mcp_capabilities", staticmethod(lambda: []))
        agent = make_agent(None)

        general = agent.available_tools("general")
        names = {item["name"] for item in general}

        assert "get_characters" in names
        assert "list_mcp_tools" not in names


# ============================================================ 能力来源


class TestEnabledCapabilities:
    @staticmethod
    def _mgr(caps):
        class _M:
            def enabled_capabilities(self):
                return list(caps)

        return _M()

    def test_collects_from_managers_dedupes_and_skips_blank(self, monkeypatch, make_agent):
        from app import mcp_system as mcp_mod
        from app import plugin_system as ps

        monkeypatch.setattr(ps, "loaded_plugin_manager", lambda: self._mgr(["", "plugin:a", "plugin:b"]))
        monkeypatch.setattr(mcp_mod, "loaded_mcp_manager", lambda: self._mgr(["plugin:b", "mcp:x"]))

        assert make_agent(None).enabled_capabilities() == ["plugin:a", "plugin:b", "mcp:x"]

    def test_no_manager_means_no_capability(self, monkeypatch):
        from app import mcp_system as mcp_mod
        from app import plugin_system as ps

        monkeypatch.setattr(ps, "loaded_plugin_manager", lambda: None)
        monkeypatch.setattr(mcp_mod, "loaded_mcp_manager", lambda: None)

        assert NovelAgent._plugin_capabilities() == []
        assert NovelAgent._mcp_capabilities() == []

    def test_manager_errors_are_swallowed(self, monkeypatch):
        from app import mcp_system as mcp_mod
        from app import plugin_system as ps

        def _boom():
            raise RuntimeError("管理器坏了")

        monkeypatch.setattr(ps, "loaded_plugin_manager", _boom)
        monkeypatch.setattr(mcp_mod, "loaded_mcp_manager", _boom)

        assert NovelAgent._plugin_capabilities() == []
        assert NovelAgent._mcp_capabilities() == []
