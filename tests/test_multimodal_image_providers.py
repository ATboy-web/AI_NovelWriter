"""全模态与文生图：按**各家真实能力**声明与接线（2026-12-24 逐家核实）。

覆盖：
- `Capabilities.vision` 全内置为 True（看图），`image_generation` 只有真实提供生图的 6 家为 True；
- 每家真实声明了 `image_model` / 端点；能力为 False 的服务商给出可操作提示且**不发请求**；
- 各家请求体字段差异：OpenAI（不传 response_format）、智谱（不传）、百炼（size + b64_json）、
  SiliconFlow（`image_size` + `images[0].url`）、Together（`width`/`height` + `base64`）；
- `img_provider="auto"` 跟随当前 AI 服务商；`response_format` 400 自动重试一次；
- 本地 ComfyUI / SD API 与 disabled 旧行为不回退；界面暴露 auto + 服务商 + 图片 Key。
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

#: 逐家核对官方文档后，真实提供文生图接口的服务商（含实验性 ollama 与自定义端点）
IMAGE_CAPABLE = ("openai", "glm", "qwen", "dashscope", "siliconflow", "together", "ollama", "custom")
#: 官方只有"看图"没有"画图"的服务商
NO_IMAGE_API = ("deepseek", "kimi", "mimo", "claude", "groq")


class _Cfg:
    def __init__(self, values=None):
        self._v = dict(values or {})

    def get(self, key, default=None):
        return self._v.get(key, default)


def _gen(**values):
    return ImageGenerator(_Cfg(values))


class TestVerifiedCapabilities:
    def test_every_builtin_provider_sees_images(self):
        """看图（vision）确实是全网共识：各家都有多模态输入。"""
        for spec in default_registry().specs():
            assert spec.supports.vision is True, spec.key

    def test_image_generation_only_where_api_really_exists(self):
        reg = default_registry()
        capable = {spec.key for spec in reg.specs() if spec.supports.image_generation}
        assert capable == set(IMAGE_CAPABLE)
        for key in NO_IMAGE_API:
            assert reg.get(key).supports.image_generation is False, key

    def test_image_capable_providers_declare_model_and_endpoint(self):
        reg = default_registry()
        for key in IMAGE_CAPABLE:
            spec = reg.get(key)
            if key == "custom":
                assert spec.image_model == ""  # 用户自填
                continue
            assert spec.image_model, f"{key} 缺内置生图模型"
            assert spec.resolved_image_model() == spec.image_model
            url = spec.resolved_image_url()
            assert url.startswith("https://") or url.startswith("http://")
            assert url.endswith("/images/generations")

    def test_retired_and_invalid_image_models_are_not_advertised(self):
        """`gpt-image-1` 已下线；旧 `qwen-image` 不在百炼的合法枚举里。"""
        reg = default_registry()
        assert reg.get("openai").image_model != "gpt-image-1"
        assert reg.get("openai").image_model.startswith("gpt-image-")
        assert reg.get("qwen").image_model != "qwen-image"
        assert reg.get("qwen").image_model.startswith("qwen-image-")
        # ollama 里没有 flux1-schnell 这个模型名
        assert reg.get("ollama").image_model == "z-image"

    def test_image_endpoint_handles_v1_dedup_and_ollama(self):
        reg = default_registry()
        assert reg.get("openai").resolved_image_url() == "https://api.openai.com/v1/images/generations"
        assert reg.get("glm").resolved_image_url() == "https://open.bigmodel.cn/api/paas/v4/images/generations"
        assert (
            reg.get("qwen").resolved_image_url()
            == "https://dashscope.aliyuncs.com/compatible-mode/v1/images/generations"
        )
        assert reg.get("siliconflow").resolved_image_url() == "https://api.siliconflow.cn/v1/images/generations"
        assert reg.get("together").resolved_image_url() == "https://api.together.xyz/v1/images/generations"
        assert reg.get("ollama").resolved_image_url() == "http://localhost:11434/v1/images/generations"

    def test_unverified_providers_no_longer_claim_image_url(self):
        """没有生图接口的服务商，其 image_path 不应被当成可用端点宣传。"""
        reg = default_registry()
        assert reg.get("deepseek").supports.image_generation is False
        assert reg.get("claude").supports.image_generation is False

    def test_settings_capability_summary_reports_per_provider_truth(self):
        from app.ai_settings_ui import describe_capabilities

        reg = default_registry()
        with_img = describe_capabilities(reg.get("openai").supports.as_dict(), reg.get("openai").note)
        assert "支持看图（多模态）" in with_img
        assert "支持文生图" in with_img

        no_img = describe_capabilities(reg.get("deepseek").supports.as_dict(), reg.get("deepseek").note)
        assert "支持看图（多模态）" in no_img
        assert "不支持文生图" in no_img


class TestAutoProviderResolution:
    def test_default_config_is_auto(self):
        assert DEFAULT_CONFIG["img_provider"] == AUTO_PROVIDER == "auto"

    def test_auto_follows_current_ai_provider_with_image_api(self):
        gen = _gen(img_provider="auto", api_provider="openai", api_key="sk-12345678", model="gpt-4o")
        assert gen.provider() == "openai"
        assert gen.backend() is None and gen.provider_spec().key == "openai"
        assert gen.base_url() == "https://api.openai.com/v1"
        assert gen.model_name() == "gpt-image-2.5-flare"
        assert gen._provider_headers(gen.provider_spec())["Authorization"] == "Bearer sk-12345678"

        result = gen.check_backend()
        assert result.ok is True and result.provider == "openai"
        assert "gpt-image-2.5-flare" in result.message

    def test_auto_on_text_only_provider_reports_unsupported(self):
        """这是本轮修正的核心：deepseek 没有生图接口，不能老老实实说"已就绪"。"""
        gen = _gen(img_provider="auto", api_provider="deepseek", api_key="sk-deepseek-123")
        assert gen.provider() == "deepseek"
        result = gen.check_backend()
        assert result.ok is False
        assert result.error == "image_unsupported"
        assert "没有文生图接口" in result.message
        # 且不能因为"缺 key"或"HTTP 404"误导用户
        assert "API Key" not in result.message

    def test_auto_uses_current_api_base_and_provider_headers(self):
        gen = _gen(
            img_provider="auto",
            api_provider="qwen",
            api_key="sk-qwen-123",
            api_base="https://dashscope.aliyuncs.com/compatible-mode/v1/",
            model="qwen3-max",
        )
        assert gen.base_url() == "https://dashscope.aliyuncs.com/compatible-mode/v1"
        assert gen.model_name() == "qwen-image-3.0-pro"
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
        assert gen.model_name() == "gpt-image-2.5-flare"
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
        assert gen.model_name() == "z-image"
        result = gen.check_backend()
        assert result.ok is True and "z-image" in result.message

    def test_claude_uses_x_api_key_header_for_chat(self):
        """Claude 仍可用 x-api-key 调对话（只是没有生图）。"""
        gen = _gen(img_provider="claude", api_provider="claude", api_key="sk-ant-12345678")
        headers = gen._provider_headers(gen.provider_spec())
        assert headers["x-api-key"] == "sk-ant-12345678"
        assert "Authorization" not in headers
        assert "anthropic-version" in headers
        result = gen.check_backend()
        assert result.ok is False and result.error == "image_unsupported"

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
        assert gen.list_models() == ["glm-image"]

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

    def test_siliconflow_images_of_objects(self):
        """硅基流动返回 `{"images":[{"url": ...}]}`，元素是对象而不是字符串。"""
        got = parse_image_payload({"images": [{"url": "https://sf/x.png"}], "seed": 0})
        assert got == ("url", "https://sf/x.png", "")
        got_b64 = parse_image_payload({"images": [{"b64_json": "abc"}]})
        assert got_b64 == ("b64", "abc", "")

    @pytest.mark.parametrize(
        "bad",
        [
            None,
            [],
            {},
            {"data": []},
            {"data": [1]},
            {"data": [{}]},
            {"images": []},
            {"images": [{}]},
            {"images": [1]},
            {"error": {"message": "quota exceeded"}},
            {"error": "bad key"},
        ],
    )
    def test_malformed_payloads_return_readable_error(self, bad):
        kind, value, error = parse_image_payload(bad)
        assert kind == "" and value == "" and error


class TestProviderSpecificRequestBodies:
    """逐家核对官方文档后的请求体字段差异（这是最容易静默失败的地方）。"""

    def test_openai_omits_response_format(self):
        gen = _gen(img_provider="auto", api_provider="openai", api_key="sk-openai-123")
        body = gen._image_request_body(gen.provider_spec(), "gpt-image-2.5-flare", "猫", 1024, 1024)
        assert body == {"model": "gpt-image-2.5-flare", "prompt": "猫", "n": 1, "size": "1024x1024"}
        assert "response_format" not in body

    def test_glm_uses_size_and_omits_response_format(self):
        gen = _gen(img_provider="auto", api_provider="glm", api_key="sk-glm-12345678")
        body = gen._image_request_body(gen.provider_spec(), "glm-image", "猫", 1280, 1280)
        assert body["size"] == "1280x1280"
        assert "response_format" not in body

    def test_qwen_uses_size_plus_b64_json(self):
        gen = _gen(img_provider="auto", api_provider="qwen", api_key="sk-qwen-12345678")
        body = gen._image_request_body(gen.provider_spec(), "qwen-image-3.0-pro", "猫", 1024, 1024)
        assert body["size"] == "1024x1024"
        assert body["response_format"] == "b64_json"

    def test_siliconflow_uses_image_size_key(self):
        gen = _gen(img_provider="auto", api_provider="siliconflow", api_key="sk-sf-12345678")
        spec = gen.provider_spec()
        assert spec.image_size_key == "image_size"
        body = gen._image_request_body(spec, "Qwen/Qwen-Image", "猫", 1328, 1328)
        assert body["image_size"] == "1328x1328" and "size" not in body
        assert "response_format" not in body

    def test_together_uses_width_height_and_base64(self):
        gen = _gen(img_provider="auto", api_provider="together", api_key="sk-tg-12345678")
        spec = gen.provider_spec()
        assert spec.image_size_key == "width"
        body = gen._image_request_body(spec, "black-forest-labs/FLUX.1-schnell", "猫", 1024, 768)
        assert body["width"] == 1024 and body["height"] == 768
        assert "size" not in body
        assert body["response_format"] == "base64"


class TestGenerateViaProvider:
    def test_openai_compatible_b64_success(self):
        png = base64.b64encode(b"fake-png").decode()
        gen = _gen(img_provider="auto", api_provider="openai", api_key="sk-openai-123")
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
            "model": "gpt-image-2.5-flare",
            "prompt": "一只猫在雨里",
            "n": 1,
            "size": "512x512",
        }

    def test_siliconflow_url_shape_downloads(self):
        gen = _gen(img_provider="auto", api_provider="siliconflow", api_key="sk-sf-12345678")
        with respx.mock:
            route = respx.post("https://api.siliconflow.cn/v1/images/generations").mock(
                return_value=httpx.Response(200, json={"images": [{"url": "https://cdn.sf/a.png"}]})
            )
            respx.get("https://cdn.sf/a.png").mock(return_value=httpx.Response(200, content=b"sf-bytes"))
            result = gen.generate_result("prompt", width=1328, height=1328)
        assert result.ok is True and result.data == b"sf-bytes"
        body = json.loads(route.calls[0].request.content)
        assert body["image_size"] == "1328x1328" and body["model"] == "Qwen/Qwen-Image"

    def test_together_base64_response(self):
        png = base64.b64encode(b"tg-bytes").decode()
        gen = _gen(img_provider="auto", api_provider="together", api_key="sk-tg-12345678")
        with respx.mock:
            route = respx.post("https://api.together.xyz/v1/images/generations").mock(
                return_value=httpx.Response(200, json={"data": [{"b64_json": png}]})
            )
            result = gen.generate_result("prompt", width=1024, height=1024)
        assert result.ok is True and result.data == b"tg-bytes"
        body = json.loads(route.calls[0].request.content)
        assert body["width"] == 1024 and body["response_format"] == "base64"

    def test_glm_url_response_downloads(self):
        gen = _gen(img_provider="auto", api_provider="glm", api_key="sk-glm-12345678")
        with respx.mock:
            respx.post("https://open.bigmodel.cn/api/paas/v4/images/generations").mock(
                return_value=httpx.Response(200, json={"data": [{"url": "https://cdn.glm/a.png"}]})
            )
            respx.get("https://cdn.glm/a.png").mock(return_value=httpx.Response(200, content=b"glm-bytes"))
            result = gen.generate_result("prompt", width=1280, height=1280)
        assert result.ok is True and result.data == b"glm-bytes"

    def test_response_format_400_retries_once_without_param(self):
        gen = _gen(img_provider="auto", api_provider="qwen", api_key="sk-qwen-12345678")
        with respx.mock:
            first = respx.post("https://dashscope.aliyuncs.com/compatible-mode/v1/images/generations").mock(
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
        gen = _gen(img_provider="auto", api_provider="qwen", api_key="sk-qwen-12345678")
        with respx.mock:
            respx.post("https://dashscope.aliyuncs.com/compatible-mode/v1/images/generations").mock(
                return_value=httpx.Response(200, json={"data": [{"url": "https://cdn.example.com/a.png"}]})
            )
            get_route = respx.get("https://cdn.example.com/a.png").mock(
                return_value=httpx.Response(200, content=b"png-url-bytes")
            )
            result = gen.generate_result("prompt", width=256, height=256)
        assert result.ok is True and result.data == b"png-url-bytes"
        assert get_route.called
        # 下载对象存储链接时不带鉴权头
        assert "Authorization" not in get_route.calls[0].request.headers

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

    def test_unsupported_provider_never_sends_request(self):
        """能力为 False 时必须在发请求前拦下（否则用户看到的是 404，无从判断）。"""
        gen = _gen(img_provider="auto", api_provider="deepseek", api_key="sk-deepseek-123")
        with respx.mock:
            route = respx.post("https://api.deepseek.com/images/generations").mock(
                return_value=httpx.Response(200, json={"data": [{"b64_json": "x"}]})
            )
            result = gen.generate_result("prompt")
        assert result.ok is False
        assert result.error == "image_unsupported"
        assert not route.called

    @pytest.mark.parametrize("provider", NO_IMAGE_API)
    def test_all_text_only_providers_are_blocked(self, provider):
        gen = _gen(img_provider="auto", api_provider=provider, api_key="sk-x-12345678")
        result = gen.generate_result("prompt")
        assert result.ok is False and result.error == "image_unsupported"
        assert "没有文生图接口" in result.message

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
        assert body["model"] == "z-image"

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
        # 拆分批次 2：设置对话框已平移到 `app/settings_dialog_ui.py`
        src = (REPO / "app" / "settings_dialog_ui.py").read_text(encoding="utf-8")
        assert '"auto"' in src and "provider_keys" in src
        assert "img_api_key_entry" in src
        assert 'self.config.set("img_api_key"' in src
        # 文案必须说明"不是全部服务商都能生图"，避免再次误导用户
        assert "没有文生图接口" in src or "无生图接口" in src
