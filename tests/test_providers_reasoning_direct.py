"""`app.providers.reasoning` 的**直接**测试（不经过任何上层编排）。

为什么要单独一个文件：这个模块此前只有 37% 的行被"直接"覆盖，其余靠
`test_providers_registry` / `test_ai_client_*` 等**顺带**跑到。一旦那些测试改了，
思考模式的参数就会静默退化 —— 而它的失败形态是"思考吃光 token，正文为空"，
在界面上表现为"模型没输出"，极难定位。

本文件按"每种风格 × 开启/关闭 × 大/小 token 预算"把参数形态钉死。
"""

from __future__ import annotations

import pytest

from app.providers.base import ChatRequest, ProviderSpec
from app.providers.reasoning import (
    THINKING_DISABLERS,
    THINKING_MIN_TOKENS,
    THINKING_STYLES,
    ReasoningAdapter,
    apply_thinking_disable,
    apply_thinking_style,
)


def _req(model: str = "m", **kw) -> ChatRequest:
    return ChatRequest(model=model, messages=[{"role": "user", "content": "hi"}], **kw)


# ------------------------------------------------------------------ 开启思考


class TestEnableStyles:
    def test_deepseek_sets_thinking_and_drops_temperature(self):
        body = {"model": "deepseek-chat", "temperature": 0.8}

        apply_thinking_style("deepseek", body, _req("deepseek-chat", reasoning_effort="high"))

        assert body["thinking"] == {"type": "enabled"}
        assert body["reasoning_effort"] == "high"
        assert "temperature" not in body, "思考模式下 DeepSeek 不接受 temperature"

    @pytest.mark.parametrize("model", ["glm-5.2", "GLM-5.1-air"])
    def test_glm_supported_versions_send_reasoning_effort(self, model):
        body = {}

        apply_thinking_style("glm", body, _req(model, reasoning_effort="low"))

        assert body["thinking"] == {"type": "enabled"}
        assert body["reasoning_effort"] == "low"
        assert body["temperature"] == 1.0, "GLM 思考模式下 temperature 必须为 1.0"

    def test_glm_old_version_omits_reasoning_effort(self):
        body = {}

        apply_thinking_style("glm", body, _req("glm-4-plus", reasoning_effort="high"))

        assert body["thinking"] == {"type": "enabled"}
        assert "reasoning_effort" not in body, "5.2 以下不支持 reasoning_effort，发了会 400"
        assert body["temperature"] == 1.0

    def test_qwen_uses_boolean_switch_and_budget(self):
        body = {}

        apply_thinking_style("qwen", body, _req("qwen-max", max_tokens=3000))

        assert body["enable_thinking"] is True
        assert body["thinking_budget"] == 1500, "思考预算默认取 max_tokens 的一半"

    def test_kimi_k27_refuses_thinking_param(self):
        """`kimi-k2.7` 始终思考，传 thinking 会报错 —— 必须原样不动。"""
        body = {"model": "kimi-k2.7-code", "temperature": 0.3}

        apply_thinking_style("kimi", body, _req("kimi-k2.7-code"))

        assert "thinking" not in body
        assert body["temperature"] == 0.3, "提前返回时不该动 temperature"

    def test_kimi_other_models_send_keep_all(self):
        body = {"temperature": 0.3}

        apply_thinking_style("kimi", body, _req("kimi-k2"))

        assert body["thinking"] == {"type": "enabled", "keep": "all"}
        assert "temperature" not in body


# ------------------------------------------------------------------ 关闭思考


class TestDisableStyles:
    def test_deepseek_disable_is_explicit(self):
        """🔴 必须显式 `{"type": "disabled"}`：省略该字段服务端会**默认开启**。"""
        body = {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}

        apply_thinking_disable("deepseek", body, _req())

        assert body["thinking"] == {"type": "disabled"}
        assert "reasoning_effort" not in body

    def test_glm_disable(self):
        body = {"reasoning_effort": "high"}

        apply_thinking_disable("glm", body, _req())

        assert body["thinking"] == {"type": "disabled"}
        assert "reasoning_effort" not in body

    def test_kimi_disable_shares_glm_shape(self):
        body = {}

        apply_thinking_disable("kimi", body, _req())

        assert body["thinking"] == {"type": "disabled"}

    def test_qwen_disable_clears_budget(self):
        body = {"enable_thinking": True, "thinking_budget": 1024}

        apply_thinking_disable("qwen", body, _req())

        assert body["enable_thinking"] is False
        assert "thinking_budget" not in body


class TestUnknownStyleIsNoop:
    def test_unknown_style_returns_body_untouched(self):
        """没有该风格 ⇒ 原样返回（即使 UI 打开思考，也不发未定义字段）。"""
        body = {"model": "m"}

        result = apply_thinking_style("不存在的风格", body, _req())

        assert result is body
        assert body == {"model": "m"}


class TestStyleTablesAreComplete:
    def test_every_style_has_a_disabler(self):
        """凡 `THINKING_STYLES` 里有的风格，`THINKING_DISABLERS` 必须有 ——
        否则那家的"关闭"是空操作（向服务端默认值投降）。"""
        assert set(THINKING_STYLES) <= set(THINKING_DISABLERS)


# --------------------------------------------------------------- adapter 集成


class TestReasoningAdapterBuildRequest:
    def _adapter(self, style: str = "deepseek") -> ReasoningAdapter:
        spec = ProviderSpec(key="probe", name="探针", base_url="https://example.test", thinking_style=style)
        return ReasoningAdapter(spec)

    def test_large_budget_keeps_thinking(self):
        adapter = self._adapter("deepseek")

        prepared = adapter.build_request(_req("deepseek-chat", thinking_enabled=True, max_tokens=THINKING_MIN_TOKENS))

        assert prepared.json_body["thinking"] == {"type": "enabled"}

    def test_small_budget_forces_thinking_off(self):
        """低于阈值一律关闭：思考会把预算吃光，`content` 为空。"""
        adapter = self._adapter("deepseek")

        prepared = adapter.build_request(_req("deepseek-chat", thinking_enabled=True, max_tokens=200))

        assert prepared.json_body["thinking"] == {"type": "disabled"}, "小预算没有强制关闭思考"

    def test_thinking_disabled_by_caller(self):
        adapter = self._adapter("qwen")

        prepared = adapter.build_request(_req("qwen-max", thinking_enabled=False, max_tokens=4096))

        assert prepared.json_body["enable_thinking"] is False

    def test_unknown_style_still_disables(self):
        """没有风格（openai 等）时关闭路径是 no-op，但不能抛。"""
        adapter = self._adapter("")

        prepared = adapter.build_request(_req("gpt-4o", thinking_enabled=False))

        assert "thinking" not in prepared.json_body
