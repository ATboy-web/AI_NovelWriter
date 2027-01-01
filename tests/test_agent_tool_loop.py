"""Agent 自主选工具（W9 补口）的回归测试。

覆盖：
- `format_tools_section`：工具表渲染（过滤非法/空表、必填参数标记、能力过滤后的输入）；
- `parse_tool_calls`：严格识别 `tool_calls` JSON，绝不吞普通正文；
- `execute_tool_calls`：异常隔离、超长结果截断、单轮最多 3 个调用；
- `GenerateDraft` 集成：工具表注入 system、tool_calls → 执行 → 结果回灌 → 最终正文；
- 轮次上限：最多 3 轮 + 一次强制出正文；仍输出工具指令时放弃草稿而不是把 JSON 当正文；
- `NovelAgent._stage_deps()` 真的把 `available_tools` / `call_tool` 接进 Writer 阶段。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import _source_scan as _scan  # noqa: E402

from app.application.tool_loop import (  # noqa: E402
    MAX_CALLS_PER_ROUND,
    MAX_RESULT_CHARS,
    MAX_TOOL_ROUNDS_PER_TURN,
    chat_with_tools,
    execute_tool_calls,
    format_tools_section,
    parse_tool_calls,
)
from app.application.writing_stages import GenerateDraft, StageDeps  # noqa: E402

_TOOLS = [
    {
        "name": "get_outline",
        "description": "获取章节大纲",
        "category": "general",
        "input_schema": {
            "type": "object",
            "properties": {"chapter_num": {"type": "integer"}},
            "required": ["chapter_num"],
        },
    },
    {"name": "get_characters", "description": "获取角色列表", "category": "general", "input_schema": {}},
    {"name": "bad name!", "description": "非法工具名", "category": "general", "input_schema": {}},
    "不是字典",
]


class _ScriptedAI:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    def chat(self, messages, system="", **kwargs):
        self.calls.append({"messages": [dict(m) for m in messages], "system": system, "kwargs": kwargs})
        return self.replies.pop(0) if self.replies else ""


class _Mem:
    def get_meta(self, key, default=""):
        return default


def _deps(ai, *, tools=None, call_tool=None):
    return StageDeps(
        ai=ai,
        memory=_Mem(),
        log=lambda _m: None,
        build_context=lambda *_a, **_k: "",
        writing_style=lambda: "",
        available_tools=(lambda: tools) if tools is not None else None,
        call_tool=call_tool,
    )


def _call(name="get_outline", arguments=None):
    return json.dumps(
        {"tool_calls": [{"name": name, "arguments": arguments if arguments is not None else {"chapter_num": 2}}]},
        ensure_ascii=False,
    )


# ====================================================================== 纯函数


class TestFormatToolsSection:
    def test_empty_or_invalid_tools_yield_empty_string(self):
        assert format_tools_section(None) == ""
        assert format_tools_section([]) == ""
        assert format_tools_section([{"name": "bad name"}, "x", {}]) == ""

    def test_renders_names_params_and_required_marker(self):
        text = format_tools_section(_TOOLS)
        assert "【可用工具（可选）】" in text
        assert "- get_outline(chapter_num*)：获取章节大纲" in text
        assert "- get_characters()：获取角色列表" in text
        assert "bad name" not in text
        assert "最多连续 3 轮" in text

    def test_malformed_input_schema_is_tolerated(self):
        """`input_schema` 不是 dict / properties 的键不是字符串 ⇒ 不崩，只是参数列表为空或跳过坏键。"""
        text = format_tools_section(
            [
                {"name": "get_outline", "description": "坏 schema", "input_schema": "不是对象"},
                {
                    "name": "get_characters",
                    "description": "混合键",
                    "input_schema": {"properties": {"name": {}, 1: {}, "": {}}},
                },
            ]
        )
        assert "- get_outline()：坏 schema" in text
        assert "- get_characters(name)：混合键" in text

    def test_tool_table_comes_from_available_tools_after_capability_filter(self):
        """真正注入的是 `available_tools()` 的结果：不存在未启用能力的工具。"""
        from app.novel_agent import NovelAgent, Tool, ToolRegistry

        registry = ToolRegistry()
        registry.register(Tool("get_outline", "获取章节大纲", lambda: None))
        registry.register(Tool("list_mcp_tools", "MCP", lambda: None, capability="mcp"))
        agent = NovelAgent.__new__(NovelAgent)
        agent.tools = registry
        agent._plugin_capabilities = staticmethod(lambda: [])
        agent._mcp_capabilities = staticmethod(lambda: [])
        text = format_tools_section(agent.available_tools())
        assert "get_outline" in text and "list_mcp_tools" not in text


class TestParseToolCalls:
    def test_plain_prose_is_never_a_tool_call(self):
        assert parse_tool_calls("这是很长的正文，里面有 JSON 两个字。") == []
        assert parse_tool_calls('她念出咒语："{"tool_calls": []}"') == []

    def test_non_tool_json_object_is_not_intercepted(self):
        assert parse_tool_calls('{"overall_score": 90, "issues": []}') == []
        assert parse_tool_calls('{"tool_calls": [], "extra": 1}') == []
        assert parse_tool_calls('{"tool_calls": [], "reason": "查一下"}') == []

    def test_valid_tool_calls_and_fenced_json(self):
        raw = '```json\n{"tool_calls": [{"name": "get_outline", "arguments": {"chapter_num": 2}}]}\n```'
        assert parse_tool_calls(raw) == [{"name": "get_outline", "arguments": {"chapter_num": 2}}]

    def test_singular_tool_call_alias_is_accepted(self):
        raw = '{"tool_call": {"name": "get_characters", "arguments": {}}}'
        assert parse_tool_calls(raw) == [{"name": "get_characters", "arguments": {}}]

    def test_invalid_entries_are_dropped(self):
        raw = json.dumps(
            {
                "tool_calls": [
                    {"name": "bad name", "arguments": {}},
                    {"name": "get_outline", "arguments": "不是对象"},
                    {"name": "get_outline", "arguments": None},
                    {"name": "get_characters"},
                    5,
                ]
            }
        )
        assert parse_tool_calls(raw) == [
            {"name": "get_outline", "arguments": {}},
            {"name": "get_characters", "arguments": {}},
        ]

    def test_calls_are_capped_per_round(self):
        raw = json.dumps({"tool_calls": [{"name": "get_characters", "arguments": {}}] * (MAX_CALLS_PER_ROUND + 5)})
        assert len(parse_tool_calls(raw)) == MAX_CALLS_PER_ROUND

    def test_bad_json_and_non_string_inputs(self):
        assert parse_tool_calls("{broken") == []
        assert parse_tool_calls(None) == []
        assert parse_tool_calls(123) == []

    def test_json_array_and_reason_only_payloads_are_rejected(self):
        """顶层是数组 / 只有 reason 没有 tool_calls ⇒ 不是工具指令，返回空。"""
        assert parse_tool_calls("[1, 2, 3]") == []
        assert parse_tool_calls("[]") == []
        assert parse_tool_calls('{"reason": "只是想说明一下"}') == []

    def test_tool_calls_field_not_a_list_returns_empty(self):
        """`tool_calls` 不是列表（如字符串 / null）⇒ 归一化后为空。"""
        assert parse_tool_calls('{"tool_calls": "get_outline"}') == []
        assert parse_tool_calls('{"tool_calls": null}') == []


class TestExecuteToolCalls:
    def test_executes_and_renders_results(self):
        seen = []

        def call_tool(name, **kwargs):
            seen.append((name, kwargs))
            return {"success": True, "result": "夜渡\n江上遇袭"}

        lines, records = execute_tool_calls([{"name": "get_outline", "arguments": {"chapter_num": 2}}], call_tool)
        assert seen == [("get_outline", {"chapter_num": 2})]
        assert lines == ['- get_outline({"chapter_num": 2}) → {"success": true, "result": "夜渡\\n江上遇袭"}']
        assert records[0]["result"]["result"] == "夜渡\n江上遇袭"

    def test_exception_is_returned_to_model_not_raised(self):
        def call_tool(name, **kwargs):
            raise RuntimeError("工具炸了")

        lines, records = execute_tool_calls([{"name": "get_outline", "arguments": {}}], call_tool)
        assert "RuntimeError: 工具炸了" in lines[0]
        assert records[0]["result"]["success"] is False

    def test_long_result_is_truncated(self):
        lines, _ = execute_tool_calls(
            [{"name": "get_outline", "arguments": {}}],
            lambda _n, **_k: {"success": True, "result": "长" * (MAX_RESULT_CHARS * 2)},
        )
        assert "已截断" in lines[0]
        assert len(lines[0]) < MAX_RESULT_CHARS + 400

    def test_non_serializable_result_falls_back_to_str(self):
        """结果里有 json 无法序列化的对象（如自定义对象 / NaN）时退回 `str()`，不能抛错。"""
        lines, _ = execute_tool_calls(
            [{"name": "get_outline", "arguments": {}}],
            lambda _n, **_k: {"ok": float("nan"), "obj": object()},
        )
        assert lines and "get_outline" in lines[0]

    def test_non_serializable_arguments_fall_back_to_str(self):
        """arguments 里有不可 JSON 序列化的值时，渲染行退回 `str()` 而不是抛错。"""
        lines, records = execute_tool_calls(
            [{"name": "get_outline", "arguments": {"obj": object()}}],
            lambda _n, **_k: {"success": True},
        )
        assert lines and "get_outline" in lines[0]
        assert records[0]["arguments"]["obj"] is not None

    def test_empty_calls_and_non_dict_entries(self):
        """空列表 / 非 dict 条目：不执行任何调用，返回空结果。"""
        lines, records = execute_tool_calls([], lambda _n, **_k: {})
        assert lines == [] and records == []
        lines2, records2 = execute_tool_calls([{"name": "get_outline", "arguments": "不是字典"}], lambda _n, **_k: {})
        assert len(lines2) == 1 and records2[0]["arguments"] == {}


class TestChatWithTools:
    """`chat_with_tools` 的入口边界：没有可调用工具时零额外请求、原样返回首轮响应。"""

    def test_non_callable_call_tool_returns_response_untouched(self):
        class _AI:
            def __init__(self):
                self.calls = []

            def chat(self, *a, **k):
                self.calls.append((a, k))
                return "不该被调用"

        ai = _AI()
        response = '{"tool_calls": [{"name": "get_outline", "arguments": {}}]}'
        out = chat_with_tools(ai, "sys", "prompt", response, None, max_tokens=100)
        assert out == response, "call_tool 不可调用时应原样返回，不发起额外请求"
        assert ai.calls == []

    def test_prose_response_passes_through_without_extra_chat(self):
        class _AI:
            def __init__(self):
                self.calls = []

            def chat(self, *a, **k):
                self.calls.append((a, k))
                return "不该被调用"

        ai = _AI()
        out = chat_with_tools(ai, "sys", "prompt", "这是正文。", lambda _n, **_k: {}, max_tokens=100)
        assert out == "这是正文。"
        assert ai.calls == []

    def test_rounds_execute_then_return_prose(self):
        class _AI:
            def __init__(self):
                self.calls = []

            def chat(self, *a, **k):
                self.calls.append((a, k))
                return "最终正文。"

        ai = _AI()
        seen = []

        def call_tool(name, **kw):
            seen.append((name, kw))
            return {"success": True, "result": "大纲内容"}

        response = '{"tool_calls": [{"name": "get_outline", "arguments": {"chapter_num": 2}}]}'
        out = chat_with_tools(ai, "sys", "prompt", response, call_tool, max_tokens=100, label="第2章")
        assert out == "最终正文。"
        assert seen == [("get_outline", {"chapter_num": 2})]
        assert len(ai.calls) == 1

    def test_forced_round_still_tool_json_returns_empty(self):
        """轮次用尽后强制出正文仍只给工具指令 ⇒ 返回空串（不能把工具 JSON 当正文写进书里）。"""

        class _AI:
            def chat(self, *a, **k):
                return '{"tool_calls": [{"name": "get_outline", "arguments": {}}]}'

        ai = _AI()
        response = '{"tool_calls": [{"name": "get_outline", "arguments": {}}]}'
        out = chat_with_tools(ai, "sys", "prompt", response, lambda _n, **_k: {"success": True}, max_tokens=100)
        assert out == ""


# ====================================================================== Writer 集成


class TestWriterToolLoop:
    def test_tools_section_injected_into_system(self):
        ai = _ScriptedAI(["正文内容"])
        GenerateDraft(_deps(ai, tools=_TOOLS, call_tool=lambda _n, **_k: {})).execute(1, "标题", "大纲内容", 500)

        system = ai.calls[0]["system"]
        assert "【可用工具（可选）】" in system and "get_outline(chapter_num*)" in system
        assert "请根据以上上下文信息创作小说章节。" in system
        # 缓存前缀必须仍在 system 开头、且工具段在动态段之后
        assert system.index("你是一位专业的小说作家") < system.index("【可用工具（可选）】")

    def test_no_tools_means_no_section_and_no_loop(self):
        ai = _ScriptedAI(["正文内容"])
        GenerateDraft(_deps(ai)).execute(1, "标题", "大纲内容", 500)

        assert "【可用工具（可选）】" not in ai.calls[0]["system"]
        assert len(ai.calls) == 1

    def test_tool_call_round_feeds_result_back_and_returns_prose(self):
        ai = _ScriptedAI([_call(), "他推开门，看见满屋的血。"])
        seen = []

        def call_tool(name, **kwargs):
            seen.append((name, kwargs))
            return {"success": True, "result": "夜渡\n江上遇袭"}

        content = GenerateDraft(_deps(ai, tools=_TOOLS, call_tool=call_tool)).execute(2, "第二章", "大纲内容", 500)

        assert content == "他推开门，看见满屋的血。"
        assert seen == [("get_outline", {"chapter_num": 2})]
        assert len(ai.calls) == 2
        second_messages = ai.calls[1]["messages"]
        assert [m["role"] for m in second_messages] == ["user", "assistant", "user"]
        assert "【工具调用结果】" in second_messages[-1]["content"]
        assert "夜渡\\n江上遇袭" in second_messages[-1]["content"]
        assert "# 第二章" not in str(second_messages)

    def test_multiple_rounds_are_capped_then_forced_to_prose(self):
        replies = [_call()] * (MAX_TOOL_ROUNDS_PER_TURN + 1) + ["最终正文"]
        ai = _ScriptedAI(replies)
        called = []

        def call_tool(name, **kwargs):
            called.append(name)
            return {"success": True, "result": "ok"}

        content = GenerateDraft(_deps(ai, tools=_TOOLS, call_tool=call_tool)).execute(1, "标题", "大纲内容", 500)
        assert content == "最终正文"
        assert len(called) == MAX_TOOL_ROUNDS_PER_TURN, "强制出正文那一轮不得再执行工具"
        assert len(ai.calls) == MAX_TOOL_ROUNDS_PER_TURN + 2  # 初次 + 3 轮回灌 + 1 次强制出正文

    def test_stubborn_tool_json_is_not_returned_as_prose(self):
        ai = _ScriptedAI([_call()] * (MAX_TOOL_ROUNDS_PER_TURN + 3))
        logs: list[str] = []
        deps = _deps(ai, tools=_TOOLS, call_tool=lambda _n, **_k: {"success": True, "result": "ok"})
        deps.log = logs.append

        content = GenerateDraft(deps).execute(1, "标题", "大纲内容", 500)

        assert content == "", "工具调用 JSON 绝不能当正文写进书里"
        assert any("放弃本次草稿" in line for line in logs)


class TestStageDepsWiring:
    def test_stage_deps_exposes_available_tools_and_call_tool(self):
        from app.novel_agent import NovelAgent

        agent = NovelAgent.__new__(NovelAgent)
        agent.config = None
        agent.ai = object()
        agent.memory = object()
        agent.log = lambda _m: None
        agent._get_writing_style_prompt = lambda: ""
        agent._generate_long_chapter = lambda *_a, **_k: ""
        agent.available_tools = lambda: []
        agent.call_tool = lambda *_a, **_k: {}

        deps = agent._stage_deps()
        assert deps.available_tools is agent.available_tools
        assert deps.call_tool is agent.call_tool

    def test_writer_reads_tool_table_and_calls_tool_governed_entry(self):
        """源码级防回退：Writer 阶段接上 `available_tools`，`_stage_deps` 必须传入两个入口。"""
        stage_src = _scan.code_only("app/application/writing_stages.py")
        assert "format_tools_section" in stage_src
        assert "self._run_tool_loop(" in stage_src
        agent_src = _scan.code_only("app/novel_agent.py")
        assert "available_tools=self.available_tools" in agent_src
        assert "call_tool=self.call_tool" in agent_src
