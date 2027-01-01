"""七牛云适配 + 并发控制（2027-01）回归测试。

覆盖四块新行为：

1. `qiniu` provider 注册表条目（地址 / 模型 / 思考能力）与 `_detect_provider`
   不再把 `deepseek/…` 这类聚合平台模型 id 劫持到原厂地址；
2. 七牛思考参数风格（默认必须显式关闭；qwen 系走 `enable_thinking`）；
3. `max_concurrency` / `request_interval` 配置字段与 `RequestThrottle` 闸门；
4. 429 `free_campaign_global_limit` 的用户可读文案。
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager

import pytest

from app import ai_client as ac
from app.providers import ChatRequest, ProviderSpec, default_registry
from app.request_throttle import RequestThrottle


def _client(**overrides):
    cfg = {
        "api_provider": "ollama",
        "api_base": "http://127.0.0.1:11434",
        "model": "qwen",
        "api_key": "",
        "timeout": 600,
        "connect_timeout": 10,
        "max_retries": 0,
    }
    cfg.update(overrides)
    return ac.AIClient(cfg)


# ============================================================ 1. 注册表与路由


class TestQiniuSpec:
    def test_spec_is_registered_with_correct_endpoint(self):
        spec = default_registry().get("qiniu")
        assert spec is not None, "qiniu provider 未注册"
        assert spec.base_url == "https://api.qnaigc.com/v1"
        assert spec.base_url_includes_v1 is True
        assert spec.resolved_url() == "https://api.qnaigc.com/v1/chat/completions"
        # 用户显式填了带 /v1 的地址也不重复拼接
        assert spec.resolved_url("https://api.qnaigc.com/v1") == "https://api.qnaigc.com/v1/chat/completions"

    def test_default_model_and_free_model_are_offered(self):
        spec = default_registry().get("qiniu")
        assert spec.default_model == "deepseek/deepseek-v4.1-flash-1214"
        assert spec.default_model in spec.models
        assert "qiniu/conatus-free" in spec.models
        assert spec.supports.as_dict().get("thinking") is True

    def test_uses_reasoning_adapter_with_qiniu_style(self):
        adapter = default_registry().adapter("qiniu")
        assert adapter.spec.thinking_style == "qiniu"


class TestProviderDetection:
    def test_namespaced_models_keep_configured_provider(self):
        """`deepseek/deepseek-v4.1-flash-1214` 带 `/` ⇒ 属于聚合平台命名空间。"""
        c = _client(api_provider="qiniu", model="deepseek/deepseek-v4.1-flash-1214")
        assert c._detect_provider("qiniu", "deepseek/deepseek-v4.1-flash-1214") == "qiniu"
        assert c._detect_provider("qiniu", "qiniu/conatus-free") == "qiniu"
        # 自定义网关场景下同理：带前缀的模型名不能把请求改发到原厂
        assert c._detect_provider("custom", "deepseek/deepseek-v4.1-flash-1214") == "custom"

    def test_qiniu_keeps_plain_vendor_names_too(self):
        c = _client(api_provider="qiniu", model="deepseek-v3")
        assert c._detect_provider("qiniu", "deepseek-v3") == "qiniu"
        assert c._detect_provider("qiniu", "qwen3-max") == "qiniu"
        assert c._detect_provider("qiniu", "glm-4.5") == "qiniu"

    def test_legacy_detection_still_works_without_slash(self):
        c = _client()
        assert c._detect_provider("openai", "glm-5") == "glm"
        assert c._detect_provider("openai", "qwen3-max") == "qwen"
        assert c._detect_provider("openai", "deepseek-v4") == "deepseek"


# ============================================================ 2. 七牛思考参数


class TestQiniuThinkingStyle:
    @staticmethod
    def _adapter():
        return default_registry().adapter("qiniu")

    def test_disabled_by_default_for_deepseek_style_models(self):
        body = (
            self._adapter()
            .build_request(
                ChatRequest(model="deepseek/deepseek-v4.1-flash-1214", messages=[{"role": "user", "content": "hi"}])
            )
            .json_body
        )
        assert body["thinking"] == {"type": "disabled"}
        assert "reasoning_effort" not in body

    def test_disabled_by_default_for_conatus_free(self):
        body = (
            self._adapter()
            .build_request(ChatRequest(model="qiniu/conatus-free", messages=[{"role": "user", "content": "hi"}]))
            .json_body
        )
        assert body["thinking"] == {"type": "disabled"}

    def test_enabled_adds_thinking_switch(self):
        body = (
            self._adapter()
            .build_request(
                ChatRequest(
                    model="qiniu/conatus-free",
                    messages=[{"role": "user", "content": "hi"}],
                    max_tokens=4096,
                    thinking_enabled=True,
                    reasoning_effort="high",
                )
            )
            .json_body
        )
        assert body["thinking"] == {"type": "enabled"}
        # 七牛文档只声明 thinking 开关；不乱发各模型支持不一的 reasoning_effort
        assert "reasoning_effort" not in body

    def test_small_max_tokens_forces_thinking_off(self):
        body = (
            self._adapter()
            .build_request(
                ChatRequest(
                    model="deepseek/deepseek-v4.1-flash-1214",
                    messages=[{"role": "user", "content": "hi"}],
                    max_tokens=500,
                    thinking_enabled=True,
                )
            )
            .json_body
        )
        assert body["thinking"] == {"type": "disabled"}

    def test_qwen_models_use_enable_thinking(self):
        adapter = self._adapter()
        off = adapter.build_request(
            ChatRequest(model="qwen/qwen3.7-max", messages=[{"role": "user", "content": "hi"}])
        ).json_body
        assert off["enable_thinking"] is False
        assert "thinking" not in off
        assert "thinking_budget" not in off

        on = adapter.build_request(
            ChatRequest(
                model="qwen/qwen3.7-max",
                messages=[{"role": "user", "content": "hi"}],
                max_tokens=4096,
                thinking_enabled=True,
            )
        ).json_body
        assert on["enable_thinking"] is True
        assert on["thinking_budget"] == 2048
        assert "thinking" not in on


# ============================================================ 3. 429 文案


class TestFreeCampaignLimitMessage:
    class _Resp:
        status_code = 429

        def __init__(self, payload=None, exc=None):
            self._payload = payload
            self._exc = exc

        def json(self):
            if self._exc is not None:
                raise self._exc
            return self._payload

    class _Err(Exception):
        def __init__(self, payload=None, exc=None, response=True):
            super().__init__("HTTP 429")
            if response:
                self.response = TestFreeCampaignLimitMessage._Resp(payload, exc)

    def test_explain_status_mentions_global_limit(self):
        msg = ac.AIClient._explain_status(429, '{"error":{"code":"free_campaign_global_limit"}}')
        assert "free_campaign_global_limit" in msg
        assert "全局限流" in msg

    def test_explain_status_generic_429_unchanged(self):
        assert "频繁" in ac.AIClient._explain_status(429, "boom")

    def test_response_error_code_extracts_code(self):
        err = self._Err(payload={"error": {"code": "free_campaign_global_limit"}})
        assert ac.AIClient._response_error_code(err) == "free_campaign_global_limit"

    def test_response_error_code_tolerates_bad_shapes(self):
        assert ac.AIClient._response_error_code(self._Err(response=False)) == ""
        assert ac.AIClient._response_error_code(self._Err(exc=ValueError("not json"))) == ""
        assert ac.AIClient._response_error_code(self._Err(payload=["x"])) == ""
        assert ac.AIClient._response_error_code(self._Err(payload={"error": "oops"})) == ""
        assert ac.AIClient._response_error_code(self._Err(payload={"error": {"code": 123}})) == ""

    def test_chat_turns_global_limit_into_actionable_error(self, monkeypatch):
        c = _client(
            api_provider="qiniu",
            api_base="https://api.qnaigc.com/v1",
            model="qiniu/conatus-free",
            api_key="sk-1234567890",
        )
        monkeypatch.setattr(c, "_detect_provider", lambda *_a, **_kw: "ollama")
        logs = []
        monkeypatch.setattr(c, "_log", logs.append)

        def boom(*_a, **_kw):
            raise self._Err(payload={"error": {"code": "free_campaign_global_limit"}})

        monkeypatch.setattr(c, "_invoke_chat", boom)
        with pytest.raises(Exception, match="free_campaign_global_limit"):
            c.chat([{"role": "user", "content": "hi"}])
        assert any("全局限流" in line for line in logs), "日志里应有可读的限流说明"

    def test_chat_other_429_keeps_original_exception(self, monkeypatch):
        c = _client()
        monkeypatch.setattr(c, "_detect_provider", lambda *_a, **_kw: "ollama")
        monkeypatch.setattr(c, "_log", lambda *_a, **_kw: None)

        def boom(*_a, **_kw):
            raise self._Err(payload={"error": {"code": "rate_limit_exceeded_error"}})

        monkeypatch.setattr(c, "_invoke_chat", boom)
        with pytest.raises(self._Err):
            c.chat([{"role": "user", "content": "hi"}])


# ============================================================ 4. 并发控制


class TestRequestLimitsConfig:
    def test_defaults(self):
        assert _client()._request_limits() == (1, 0.0)

    def test_reads_values_and_clamps_negatives(self):
        assert _client(max_concurrency="4", request_interval="0.5")._request_limits() == (4, 0.5)
        assert _client(max_concurrency=0)._request_limits() == (0, 0.0)
        assert _client(max_concurrency=-3, request_interval=-1)._request_limits() == (0, 0.0)
        assert _client(max_concurrency="bad", request_interval="bad")._request_limits() == (1, 0.0)


class TestRequestThrottle:
    def test_max_concurrency_one_serializes(self):
        throttle = RequestThrottle()
        order = []
        a_inside = threading.Event()
        release = threading.Event()

        def a():
            with throttle.slot(1, 0.0):
                a_inside.set()
                release.wait(timeout=2)
                order.append("a")

        def b():
            with throttle.slot(1, 0.0):
                order.append("b")

        ta = threading.Thread(target=a)
        ta.start()
        assert a_inside.wait(1), "线程 A 没拿到名额"
        tb = threading.Thread(target=b)
        tb.start()
        time.sleep(0.08)
        assert order == [], "并发上限 1 时 B 不该在 A 释放前进入"
        assert throttle.inflight == 1
        release.set()
        ta.join(2)
        tb.join(2)
        assert order == ["a", "b"]
        assert throttle.inflight == 0

    def test_zero_means_unlimited(self):
        throttle = RequestThrottle()
        entered = threading.Event()
        release = threading.Event()

        def a():
            with throttle.slot(0, 0.0):
                entered.set()
                release.wait(timeout=2)

        ta = threading.Thread(target=a)
        ta.start()
        assert entered.wait(1)
        with throttle.slot(0, 0.0):
            assert throttle.inflight == 2, "max_concurrency=0 应允许并发"
        release.set()
        ta.join(2)
        assert throttle.inflight == 0

    def test_min_interval_spaces_requests(self):
        throttle = RequestThrottle()
        stamps = []
        for _ in range(3):
            with throttle.slot(0, 0.05):
                stamps.append(time.monotonic())
        assert stamps[1] - stamps[0] >= 0.04
        assert stamps[2] - stamps[1] >= 0.04

    def test_slot_releases_on_exception(self):
        throttle = RequestThrottle()
        with pytest.raises(RuntimeError):
            with throttle.slot(1, 0.0):
                raise RuntimeError("boom")
        assert throttle.inflight == 0
        with throttle.slot(1, 0.0):
            assert throttle.inflight == 1
        assert throttle.inflight == 0

    def test_get_and_reset_singleton(self):
        from app import request_throttle as rt

        first = rt.get_request_throttle()
        assert rt.get_request_throttle() is first
        second = rt.reset_request_throttle()
        assert second is not first
        assert rt.get_request_throttle() is second


class TestSendUsesThrottle:
    class _Prepared:
        json_body = {"model": "m", "messages": []}
        headers: dict = {}

    class _Adapter:
        def build_request(self, _req):
            return TestSendUsesThrottle._Prepared()

        def parse_response(self, _data):
            return "ok"

        def auth_headers(self, api_key):
            return {"Authorization": f"Bearer {api_key}"}

        def is_transient(self, _exc):
            return False

    class _FakeHttp:
        def __init__(self):
            self.calls = []

        def post(self, url, **kwargs):
            self.calls.append((url, kwargs))

            class R:
                status_code = 200

                def raise_for_status(self):
                    pass

                def json(self):
                    return {"ok": True}

            return R()

    def test_send_passes_configured_limits_to_gate(self, monkeypatch):
        recorded = []

        @contextmanager
        def fake_slot(max_concurrency, min_interval):
            recorded.append((max_concurrency, min_interval))
            yield

        class _Gate:
            slot = staticmethod(fake_slot)

        monkeypatch.setattr(ac, "get_request_throttle", lambda: _Gate())
        c = _client(max_concurrency=2, request_interval=0.5)
        c.client = self._FakeHttp()
        spec = ProviderSpec(
            key="test",
            name="t",
            base_url="https://api.example.com",
            chat_path="/chat/completions",
            base_url_includes_v1=True,
        )
        req = ChatRequest(model="m", messages=[{"role": "user", "content": "hi"}])
        result = c._send(self._Adapter(), spec, "https://api.example.com/v1", req, "key")
        assert result == "ok"
        assert recorded == [(2, 0.5)]
        assert c.client.calls[0][0] == "https://api.example.com/v1/chat/completions"


# ============================================================ 5. 配置字段


class TestConfigFields:
    @pytest.fixture
    def cfg(self, tmp_path, monkeypatch):
        from app.config import AppConfig

        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        return AppConfig()

    def test_defaults_present_in_profile(self, cfg):
        assert cfg.get("max_concurrency") == 1
        assert cfg.get("request_interval") == 0.0
        assert cfg.profiles()["default"]["max_concurrency"] == 1

    def test_valid_values_round_trip(self, cfg):
        cfg.set("max_concurrency", 4)
        assert cfg.get("max_concurrency") == 4
        cfg.set("max_concurrency", "2")
        assert cfg.get("max_concurrency") == 2
        cfg.set("max_concurrency", 0)
        assert cfg.get("max_concurrency") == 0
        cfg.set("request_interval", "1.5")
        assert cfg.get("request_interval") == 1.5
        cfg.set("request_interval", 0)
        assert cfg.get("request_interval") == 0.0

    @pytest.mark.parametrize(
        "key,value",
        [
            ("max_concurrency", 33),
            ("max_concurrency", -1),
            ("max_concurrency", "abc"),
            ("request_interval", -0.1),
            ("request_interval", 121.0),
            ("request_interval", "abc"),
        ],
    )
    def test_invalid_values_rejected(self, cfg, key, value):
        with pytest.raises(ValueError):
            cfg.set(key, value)
