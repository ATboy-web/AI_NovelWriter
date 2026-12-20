"""全模态化：所有 AI 服务商按多模态/Vision + 文生图配置（2026-12-20）。

覆盖：
- 每个内置 provider 的 `Capabilities.vision/image_generation` 均为 True，且声明了生图模型/端点；
- `img_provider="auto"` 跟随当前 AI 服务商（key/base/model 解析），默认配置为 auto；
- 显式选择任一服务商 key 也能生图（复用 `img_api_key` / 当前 `api_key` / `api_base` 覆盖）；
- OpenAI 兼容 `/images/generations` 请求与 b64/url 两种响应、`response_format` 400 自动重试一次；
- 本地 ComfyUI / SD API 与 disabled 旧行为不回退；管理界面暴露 auto + 各服务商 + 图片 Key。
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest
import respx

from app.config_defaults import DEFAULT_CONFIG
from app.image_generator import (
    AUTO_PROVIDER,
    ImageGenerator,
    parse_image_payload,
)
from app.providers.registry import default_registry

REPO = Path(__file__).resolve().parent.parent


class _Cfg:
    def __init__(self, values=None):
        self._v = dict(values or {})

    def get(self, key, default=None):
        return self._v.get(key, default)


def _gen(**values):
    return ImageGenerator(_Cfg(values))


class TestAllProvidersAreMultimodal:
    def test_every_builtin_provider_declares_vision_and_image_generation(self):
        for spec in default_registry().specs():
            assert spec.supports.vision is True, spec.key
            assert spec.supports.image_generation is True, spec.key
            caps = spec.supports.as_dict()
            assert caps["vision"] is True and caps["image_generation"] is True

    def test_every_builtin_provider_has_image_model_and_endpoint(self):
        for spec in default_registry().specs():
            if spec.key == "custom":
                continue  # 自定义端点由用户填 img_model/model
            assert spec.image_model, f"{spec.key} 缺内置生图模型"
            assert spec.resolved_image_model() == spec.image_model
            assert spec.resolved_image_url().startswith("https://") or spec.resolved_image_url().startswith("http://")
            assert spec.resolved_image_url().endswith("/images/generations")

    def test_image_endpoint_handles_v1_dedup_and_ollama(self):
        reg = default_registry()
        assert reg.get("openai").resolved_image_url() == "https://api.openai.com/v1/images/generations"
        assert reg.get("deepseek").resolved_image_url() == "https://api.deepseek.com/images/generations"
        assert reg.get("ollama").resolved_image_url() == "http://localhost:11434/v1/images/generations"
        assert reg.get("claude").resolved_image_url() == "https://api.anthropic.com/v1/images/generations"

    def test_settings_capability_summary_mentions_multimodal(self):
        from app.ai_settings_ui import describe_capabilities

        spec = default_registry().get("deepseek")
        text = describe_capabilities(spec.supports.as_dict(), spec.note)
        assert "多模态" in text
        assert "支持文生图" in text


class TestAutoProviderResolution:
    def test_default_config_is_auto(self):
        assert DEFAULT_CONFIG["img_provider"] == AUTO_PROVIDER == "auto"

    def test_auto_follows_current_ai_provider(self):
        gen = _gen(img_provider="auto", api_provider="deepseek", api_key="sk-12345678", model="deepseek-chat")
        assert gen.provider() == "deepseek"
        assert gen.backend() is None and gen.provider_spec().key == "deepseek"
        assert gen.base_url() == "https://api.deepseek.com"
        assert gen.model_name() == "deepseek-v4-flash"
        # `_headers()` 只服务本地 ComfyUI/SDAPI；AI 服务商走 `_provider_headers(spec)`
        assert gen._provider_headers(gen.provider_spec())["Authorization"] == "Bearer sk-12345678"

        result = gen.check_backend()
        assert result.ok is True and result.provider == "deepseek"
        assert "deepseek-v4-flash" in result.message

    def test_auto_uses_current_api_base_and_provider_headers(self):
        gen = _gen(
            img_provider="auto",
            api_provider="qwen",
            api_key="sk-qwen-123",
            api_base="https://dashscope.aliyuncs.com/compatible-mode/v1/",
            model="qwen3-max",
        )
        assert gen.base_url() == "https://dashscope.aliyuncs.com/compatible-mode/v1"
        assert gen.model_name() == "qwen-image"
        headers = gen._provider_headers(gen.provider_spec())
        assert headers["Authorization"] == "Bearer sk-qwen-123"
        assert headers["Content-Type"] == "application/json"

    def test_explicit_other_provider_uses_img_key_and_spec_base(self):
        gen = _gen(
            img_provider="openai",
            api_provider="deepseek",
            api_key="sk-main-should-not-leak",
            img_api_key="sk-openai-123",
        )
        assert gen.provider() == "openai"
        assert gen.base_url() == "https://api.openai.com/v1"
        assert gen.model_name() == "gpt-image-1"
        headers = gen._provider_headers(gen.provider_spec())
        assert headers["Authorization"] == "Bearer sk-openai-123"
        assert "sk-main" not in headers["Authorization"]

    def test_explicit_other_provider_without_img_key_warns(self):
        gen = _gen(img_provider="openai", api_provider="deepseek", api_key="sk-deepseek-123")
        result = gen.check_backend()
        assert result.ok is False
        assert "API Key" in result.message and "auto" in result.message

    def test_ollama_auto_needs_no_key(self):
        gen = _gen(img_provider="auto", api_provider="ollama")
        assert gen.provider() == "ollama"
        assert gen.base_url() == "http://localhost:11434"
        assert gen.model_name() == "flux1-schnell"
        result = gen.check_backend()
        assert result.ok is True and "flux1-schnell" in result.message

    def test_claude_uses_x_api_key_header(self):
        gen = _gen(img_provider="claude", api_provider="claude", api_key="sk-ant-12345678")
        headers = gen._provider_headers(gen.provider_spec())
        assert headers["x-api-key"] == "sk-ant-12345678"
        assert "Authorization" not in headers
        assert "anthropic-version" in headers

    def test_img_model_and_base_can_override_provider_defaults(self):
        gen = _gen(
            img_provider="openai",
            api_provider="openai",
            api_key="sk-openai-123",
            img_api_base="https://proxy.example.com/v1/",
            img_model="custom-image-model",
        )
        assert gen.base_url() == "https://proxy.example.com/v1"
        assert gen.model_name() == "custom-image-model"

    def test_list_models_returns_builtin_image_model_without_network(self):
        gen = _gen(img_provider="auto", api_provider="glm", api_key="sk-glm-12345678")
        assert gen.list_models() == ["cogview-4"]

    def test_disabled_empty_and_unknown_still_safe(self):
        assert _gen(img_provider="disabled").is_configured() is False
        assert _gen(img_provider="").provider() == "disabled"
        assert _gen(img_provider="nope").check_backend().ok is False
        assert "未知后端" in _gen(img_provider="nope").check_backend().message


class TestParseImagePayload:
    def test_b64_and_url_and_images_alias(self):
        assert parse_image_payload({"data": [{"b64_json": "abc"}]}) == ("b64", "abc", "")
        assert parse_image_payload({"data": [{"url": "https://x/img.png"}]}) == ("url", "https://x/img.png", "")
        assert parse_image_payload({"images": ["abc"]}) == ("b64", "abc", "")

    @pytest.mark.parametrize(
        "bad",
        [
            None,
            [],
            {},
            {"data": []},
            {"data": [1]},
            {"data": [{}]},
            {"error": {"message": "quota exceeded"}},
            {"error": "bad key"},
        ],
    )
    def test_malformed_payloads_return_readable_error(self, bad):
        kind, value, error = parse_image_payload(bad)
        assert kind == "" and value == "" and error


class TestGenerateViaProvider:
    def test_openai_compatible_b64_success(self):
        png = base64.b64encode(b"fake-png").decode()
        gen = _gen(img_provider="auto", api_provider="openai", api_key="sk-openai-123", img_model="gpt-image-1")
        with respx.mock:
            route = respx.post("https://api.openai.com/v1/images/generations").mock(
                return_value=httpx.Response(200, json={"data": [{"b64_json": png}]})
            )
            result = gen.generate_result("一只猫在雨里", width=512, height=512)

        assert result.ok is True, result.message
        assert result.data == b"fake-png"
        assert result.provider == "openai"
        assert result.message == "OpenAI 生成成功（512×512）"
        req = route.calls[0].request
        assert req.headers["Authorization"] == "Bearer sk-openai-123"
        body = json.loads(req.content)
        assert body == {
            "model": "gpt-image-1",
            "prompt": "一只猫在雨里",
            "n": 1,
            "size": "512x512",
            "response_format": "b64_json",
        }

    def test_response_format_400_retries_once_without_param(self):
        gen = _gen(img_provider="auto", api_provider="openai", api_key="sk-openai-123")
        with respx.mock:
            first = respx.post("https://api.openai.com/v1/images/generations").mock(
                side_effect=[
                    httpx.Response(400, text="unknown parameter: response_format"),
                    httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(b"ok").decode()}]}),
                ]
            )
            result = gen.generate_result("prompt", width=256, height=256)
        assert result.ok is True and result.data == b"ok"
        assert len(first.calls) == 2
        second_body = json.loads(first.calls[1].request.content)
        assert "response_format" not in second_body

    def test_url_response_downloads_image_bytes(self):
        gen = _gen(img_provider="auto", api_provider="openai", api_key="sk-openai-123")
        with respx.mock:
            respx.post("https://api.openai.com/v1/images/generations").mock(
                return_value=httpx.Response(200, json={"data": [{"url": "https://cdn.example.com/a.png"}]})
            )
            get_route = respx.get("https://cdn.example.com/a.png").mock(
                return_value=httpx.Response(200, content=b"png-url-bytes")
            )
            result = gen.generate_result("prompt", width=256, height=256)
        assert result.ok is True and result.data == b"png-url-bytes"
        assert get_route.called

    def test_http_error_and_malformed_response_are_reported(self):
        gen = _gen(img_provider="auto", api_provider="openai", api_key="sk-openai-123")
        with respx.mock:
            respx.post("https://api.openai.com/v1/images/generations").mock(
                return_value=httpx.Response(429, text="rate limited")
            )
            result = gen.generate_result("prompt")
        assert result.ok is False
        assert "HTTP 429" in result.error and "rate limited" in result.message

        with respx.mock:
            respx.post("https://api.openai.com/v1/images/generations").mock(
                return_value=httpx.Response(200, json={"data": []})
            )
            result2 = gen.generate_result("prompt")
        assert result2.ok is False and "data" in result2.error

    def test_missing_api_key_is_actionable(self):
        gen = _gen(img_provider="openai", api_provider="deepseek")
        result = gen.generate_result("prompt")
        assert result.ok is False
        assert "API Key" in result.error and "HTTP" not in result.error

    def test_ollama_auto_uses_local_image_endpoint(self):
        png = base64.b64encode(b"local-img").decode()
        gen = _gen(img_provider="auto", api_provider="ollama")
        with respx.mock:
            route = respx.post("http://localhost:11434/v1/images/generations").mock(
                return_value=httpx.Response(200, json={"data": [{"b64_json": png}]})
            )
            result = gen.generate_result("prompt", width=512, height=512)
        assert result.ok is True and result.provider == "ollama" and result.data == b"local-img"
        body = json.loads(route.calls[0].request.content)
        assert body["model"] == "flux1-schnell"

    def test_generate_to_novel_saves_via_provider(self, tmp_path):
        png = base64.b64encode(b"img-bytes").decode()
        gen = _gen(img_provider="auto", api_provider="openai", api_key="sk-openai-123")
        with respx.mock:
            respx.post("https://api.openai.com/v1/images/generations").mock(
                return_value=httpx.Response(200, json={"data": [{"b64_json": png}]})
            )
            result = gen.generate_to_novel("prompt", tmp_path, "cover", width=512, height=512)
        assert result.ok is True and result.path.exists()
        assert result.path.read_bytes() == b"img-bytes"


class TestImageSettingsUiExposesMultimodalConfig:
    def test_provider_dropdown_dynamic_and_api_key_field_saved(self):
        src = (REPO / "app" / "lifecycle_ui.py").read_text(encoding="utf-8")
        assert '"auto"' in src and "provider_keys" in src
        assert "img_api_key_entry" in src
        assert 'self.config.set("img_api_key"' in src
        assert "全模态" in src
