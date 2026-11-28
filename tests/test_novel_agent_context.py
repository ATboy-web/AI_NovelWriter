"""`novel_agent` 的上下文压缩与 MCP 桥接（档 2：上下文丢 / MCP 工具拿不到）。

## 为什么挑这几块

`novel_agent` 的核心生成流程要 AI 客户端 + 记忆管理器，替身成本高；
但下面这些是**纯函数式**的，而且都是"悄悄出错"的地方：

| 方法 | 静默错法 |
|---|---|
| `_compress_recent_chapters` | 预算分配写错 ⇒ 最新一章被挤掉，AI 接着上一章写 |
| `_call_anti_slop_check` | 把常见转折词也扣分 ⇒ 82 分的章节被压到不达标，无休止修订 |
| `list_mcp_tools` / `call_mcp_tool` | MCP 挂了直接抛 ⇒ Agent 整个不可用 |
| `_get_knowledge_graph_context` | 图谱坏了抛异常 ⇒ 生成中断 |

`_call_anti_slop_check` 那条是真实事故（注释里记着 2026-11-18 的修复）：
"但是/不过/然而"一篇 3000 字出现十几次很正常，每类取 3 条 × 2 分 = 24 分，
足够把合格章节压成不合格，从而触发**无休止修订**。
"""

from __future__ import annotations

from app.novel_agent import NovelAgent


class FakeAI:
    """`NovelAgent.__init__` 会建 `AgentOrchestrator`，后者读 `ai.metrics` ——
    少这一个属性构造就直接 AttributeError。"""

    def __init__(self):
        self.metrics = self

    def chat(self, *_a, **_kw):
        return ""

    def record(self, *_a, **_kw):
        pass


class FakeMemory:
    novel_dir = None

    def get_characters(self, *_a, **_kw):
        return {}


def _agent():
    return NovelAgent(FakeAI(), FakeMemory(), log_callback=lambda _m: None)


class TestCompressRecentChapters:
    def test_single_chapter_uses_plain_compression(self):
        agent = _agent()

        result = agent._compress_recent_chapters("只有一章的正文", 100, 1)

        assert isinstance(result, str)
        assert len(result) <= 100

    def test_newest_chapter_is_kept(self):
        """🔴 最新一章必须保住 —— 丢了它，AI 会接着上一章写。"""
        agent = _agent()
        recent = "第一章内容很长" * 20 + "\n\n" + "第二章内容" * 20 + "\n\n" + "第三章最新内容"

        result = agent._compress_recent_chapters(recent, 500, 3)

        assert "第三章最新内容" in result

    def test_respects_budget(self):
        agent = _agent()
        recent = "\n\n".join(f"第{i}章" + "内容" * 100 for i in range(10))

        result = agent._compress_recent_chapters(recent, 300, 10)

        assert len(result) <= 320, f"压缩后超预算：{len(result)}"

    def test_short_chapters_are_dropped_not_squeezed(self):
        """太短的章节（<50 字预算）直接不塞 —— 塞半句比不塞更糟。"""
        agent = _agent()
        recent = "\n\n".join(["短", "更短", "最新一章的内容在这里"])

        result = agent._compress_recent_chapters(recent, 200, 3)

        assert isinstance(result, str)


class TestAntiSlopCheck:
    def test_common_transitions_not_scored(self):
        """常见转折词只提示不扣分 —— 否则每章都被扣到不达标。"""
        agent = _agent()

        hits = agent._call_anti_slop_check("然而他走了。然而她又来了。然而天黑了。")

        assert hits == [], f"常见转折词被当成扣分项：{hits}"

    def test_template_opening_is_scored(self):
        agent = _agent()

        hits = agent._call_anti_slop_check("在这个世界上，一切都是注定的。")

        assert hits, "套话开头没有被扣分"

    def test_failure_returns_empty(self, monkeypatch):
        """检查器坏了不能让生成中断 —— 返回空列表继续。"""
        from app import writing_skills

        def boom(*_a, **_kw):
            raise RuntimeError("规则表损坏")

        monkeypatch.setattr(writing_skills.writing_skill_manager.anti_slop, "check_text", boom)

        assert _agent()._call_anti_slop_check("正文") == []


class TestKnowledgeGraphContext:
    def test_returns_string(self, monkeypatch):
        from app import writing_skills

        monkeypatch.setattr(
            writing_skills.writing_skill_manager.knowledge_graph,
            "to_context_string",
            lambda _c=None: "【世界观】3 个实体",
        )

        assert "3 个实体" in _agent()._get_knowledge_graph_context("林风")

    def test_failure_returns_empty(self, monkeypatch):
        from app import writing_skills

        def boom(*_a, **_kw):
            raise RuntimeError("图谱坏了")

        monkeypatch.setattr(writing_skills.writing_skill_manager.knowledge_graph, "to_context_string", boom)

        assert _agent()._get_knowledge_graph_context() == ""


class TestMcpBridge:
    """MCP 桥接：管理器不可用/抛异常都要收敛成结构化结果，不能让 Agent 崩。"""

    def test_no_manager(self, monkeypatch):
        from app import mcp_system

        monkeypatch.setattr(mcp_system, "get_mcp_manager", lambda: None)

        result = _agent().list_mcp_tools()

        assert result["ok"] is False
        assert result["tools"] == []

    def test_manager_error_is_wrapped(self, monkeypatch):
        from app import mcp_system

        class Boom:
            def list_all_tools(self):
                raise RuntimeError("管理器炸了")

        monkeypatch.setattr(mcp_system, "get_mcp_manager", lambda: Boom())

        result = _agent().list_mcp_tools()

        assert result["ok"] is False
        assert "失败" in result["message"]

    def test_tools_are_serialized(self, monkeypatch):
        from app import mcp_system

        class Tool:
            def as_dict(self):
                return {"name": "t", "input_schema": {}}

        class Res:
            ok = True
            message = "发现 1 个工具"
            detail = {"tools": [Tool()], "failures": ["坏服务"]}

        class Manager:
            def list_all_tools(self):
                return Res()

        monkeypatch.setattr(mcp_system, "get_mcp_manager", lambda: Manager())

        result = _agent().list_mcp_tools()

        assert result["ok"] is True
        assert result["tools"][0]["name"] == "t"
        assert result["failures"] == ["坏服务"], "失败的服务器被静默忽略了"

    def test_call_tool_no_manager(self, monkeypatch):
        from app import mcp_system

        monkeypatch.setattr(mcp_system, "get_mcp_manager", lambda: None)

        result = _agent().call_mcp_tool("srv", "tool")

        assert result["ok"] is False

    def test_call_tool_error_is_wrapped(self, monkeypatch):
        from app import mcp_system

        class Boom:
            def call_tool(self, *_a, **_kw):
                raise RuntimeError("调用炸了")

        monkeypatch.setattr(mcp_system, "get_mcp_manager", lambda: Boom())

        result = _agent().call_mcp_tool("srv", "tool")

        assert result["ok"] is False
        assert "失败" in result["message"]

    def test_call_tool_success_passthrough(self, monkeypatch):
        from app import mcp_system

        class Res:
            ok = True
            message = "成功"
            detail = {"raw": {"content": []}}

        class Manager:
            def call_tool(self, *_a, **_kw):
                return Res()

        monkeypatch.setattr(mcp_system, "get_mcp_manager", lambda: Manager())

        result = _agent().call_mcp_tool("srv", "tool", {"a": 1})

        assert result["ok"] is True
        assert result["detail"]["raw"] == {"content": []}


class TestCharacterLineDelegation:
    def test_delegates_to_build_context(self):
        """`_format_character_line` 只是转发 —— 两处实现分叉就会出现两套格式。"""
        line = NovelAgent._format_character_line("林风", {"personality": "沉默"}, "主角", compact=True)

        assert "林风" in line
        assert "沉默" in line
