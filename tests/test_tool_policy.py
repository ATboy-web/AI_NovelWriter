"""W9 工具治理的纯函数：轮次上限解析、返回值 JSON 校验、重试参数判据、能力放行判据。

这些判据是 `application.tool_governance`（有状态那半）与 `NovelAgent`
（接线那半）共用的地基，所以边界值必须在这里钉死：

| 判据 | 写错的代价 |
|---|---|
| `max_tool_rounds` | 配置写成 `0` / `"abc"` / `True` 若被当成合法值 ⇒ 要么工具一次都调不了，要么把"防失控"变成"不设限" |
| `validate_tool_payload` | `NaN` 在 Python 能 `json.dumps`、却不是合法 JSON ⇒ 炸在下游，离出错点很远 |
| `accepts_retry_error` | 不带判断就传 `_retry_error` ⇒ 工具报"意外的关键字参数"，可重试错误变成硬错误 |
| `capability_allowed` | 表里藏了工具却按名字调得动（或反之）⇒ 能力开关形同虚设 |
"""

from __future__ import annotations

from app.application.tool_policy import (
    DEFAULT_MAX_TOOL_ROUNDS,
    MAX_TOOL_ROUNDS_CEILING,
    RETRY_ERROR_PARAM,
    accepts_retry_error,
    capability_allowed,
    max_tool_rounds,
    validate_tool_payload,
)


class TestMaxToolRounds:
    def test_config_value_is_used(self):
        assert max_tool_rounds({"max_tool_rounds": 12}) == 12

    def test_numeric_string_is_accepted(self):
        assert max_tool_rounds({"max_tool_rounds": "7"}) == 7

    def test_float_truncates(self):
        assert max_tool_rounds({"max_tool_rounds": 4.9}) == 4

    def test_missing_key_or_none_config_uses_default(self):
        assert max_tool_rounds(None) == DEFAULT_MAX_TOOL_ROUNDS
        assert max_tool_rounds({}) == DEFAULT_MAX_TOOL_ROUNDS
        assert max_tool_rounds({"max_tool_rounds": None}) == DEFAULT_MAX_TOOL_ROUNDS

    def test_ceiling_caps_runaway_values(self):
        assert max_tool_rounds({"max_tool_rounds": 99999}) == MAX_TOOL_ROUNDS_CEILING
        assert max_tool_rounds({"max_tool_rounds": "100000"}) == MAX_TOOL_ROUNDS_CEILING

    def test_invalid_values_fall_back_to_default(self):
        for bad in (0, -3, "abc", True, False, [], {}, object()):
            assert max_tool_rounds({"max_tool_rounds": bad}) == DEFAULT_MAX_TOOL_ROUNDS

    def test_config_object_with_get_is_supported(self):
        class _Cfg:
            def get(self, key, default=None):
                return 5 if key == "max_tool_rounds" else default

        assert max_tool_rounds(_Cfg()) == 5


class TestValidateToolPayload:
    def test_plain_json_payload_passes(self):
        assert validate_tool_payload({"success": True, "result": [1, 2]}) == ""
        assert validate_tool_payload("文本") == ""

    def test_non_serializable_object_reports_reason(self):
        error = validate_tool_payload({"success": True, "result": {1, 2}})

        assert error and "set" in error

    def test_nan_is_rejected(self):
        error = validate_tool_payload({"value": float("nan")})

        assert error, "NaN 在 Python 能 dumps 出来，但不是合法 JSON，必须被拒"

    def test_empty_exception_message_falls_back_to_type_name(self, monkeypatch):
        from app.application import tool_policy as tp

        def _boom(*_a, **_kw):
            raise ValueError("")

        monkeypatch.setattr(tp.json, "dumps", _boom)

        assert tp.validate_tool_payload({"a": 1}) == "ValueError"


class TestAcceptsRetryError:
    def test_retry_param_name_is_pinned(self):
        """`accepts_retry_error` 认的名字与治理器传参用的名字必须是同一个常量。"""
        assert RETRY_ERROR_PARAM == "_retry_error"

    def test_explicit_param_is_detected(self):
        def tool(content="", _retry_error=""):
            return content

        assert accepts_retry_error(tool) is True

    def test_kwargs_is_detected(self):
        def tool(**kwargs):
            return kwargs

        assert accepts_retry_error(tool) is True

    def test_plain_tool_is_rejected(self):
        def tool(content=""):
            return content

        assert accepts_retry_error(tool) is False

    def test_uninspectable_values_are_rejected(self):
        assert accepts_retry_error(object()) is False
        assert accepts_retry_error(42) is False


class TestCapabilityAllowed:
    def test_blank_capability_is_always_allowed(self):
        assert capability_allowed("", []) is True
        assert capability_allowed("   ", []) is True
        assert capability_allowed(None, None) is True

    def test_exact_match(self):
        assert capability_allowed("mcp", ["mcp"]) is True
        assert capability_allowed("mcp:filesystem", ["mcp:filesystem"]) is True

    def test_group_matches_any_child(self):
        assert capability_allowed("mcp", ["mcp:filesystem"]) is True
        assert capability_allowed("mcp", ["plugin:x", "mcp:远程"]) is True

    def test_group_does_not_match_other_kinds(self):
        assert capability_allowed("mcp", ["plugin:x"]) is False

    def test_exact_capability_does_not_match_sibling(self):
        assert capability_allowed("mcp:ghost", ["mcp:filesystem"]) is False

    def test_disabled_or_blank_entries(self):
        assert capability_allowed("plugin:去油文风", []) is False
        assert capability_allowed("mcp", None) is False
        assert capability_allowed("mcp", ["", "   "]) is False
