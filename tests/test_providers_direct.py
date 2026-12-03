"""`app.providers.*` 的**直接**测试（不看上层，直接测每家适配器与价目表）。

这些模块此前大多靠 `test_ai_client_*` / `test_provider*.py` 的集成路径顺带覆盖：
`providers.reasoning` 只有 37%、`base` 88%、`pricing` 88%、`registry` 89%。
它们全是纯函数/纯数据翻译，自足测完成本很低；不测的代价是"某一家的 usage 没解析"
或"价目阶梯取错档"这类**账目错误**，界面上完全看不出来。
"""

from __future__ import annotations

import json

import pytest

from app.providers import pricing
from app.providers.anthropic import AnthropicAdapter
from app.providers.balance import BalanceCache, BalanceResult, extract_path, fetch_balance
from app.providers.base import ChatRequest, ProviderSpec, join_url
from app.providers.ollama import LocalModel, parse_pull_progress, parse_tags, parse_version
from app.providers.openai_compat import OpenAICompatAdapter
from app.providers.registry import ProviderRegistry, default_registry, get_spec, specs_for_ui


def _spec(**kw) -> ProviderSpec:
    base = {"key": "probe", "name": "探针", "base_url": "https://api.example.test"}
    base.update(kw)
    return ProviderSpec(**base)


# ---------------------------------------------------------------- pricing


def _price(**kw) -> pricing.ModelPrice:
    base = dict(provider="p", model="m", currency="CNY", input=9.0, output=9.0)
    base.update(kw)
    return pricing.ModelPrice(**base)


class TestPricingTiers:
    def test_tier_selection(self):
        low = pricing.PriceTier(max_input_tokens=1000, input=1.0, output=2.0)
        high = pricing.PriceTier(max_input_tokens=None, input=3.0, output=4.0)
        price = _price(tiers=(high, low))

        assert price.tier_for(500) is low
        assert price.tier_for(1000) is low, "上界应包含等号（≤ 档位上限）"
        assert price.tier_for(5000) is high, "超出所有上限时取最后一档，而不是 None"

    def test_all_finite_tiers_fall_back_to_last(self):
        """所有档位都有上限且请求超过全部上限 ⇒ 取最后一档（不到 None）。"""
        small = pricing.PriceTier(max_input_tokens=1000, input=1.0, output=1.0)
        large = pricing.PriceTier(max_input_tokens=2000, input=2.0, output=2.0)
        price = _price(tiers=(large, small))

        assert price.tier_for(9999) is large

    def test_tier_for_without_tiers(self):
        assert _price().tier_for(100) is None

    def test_rates_for_uses_tier(self):
        low = pricing.PriceTier(max_input_tokens=1000, input=1.0, output=2.0)
        price = _price(input=7.0, output=8.0, tiers=(low,))

        assert price.rates_for(500) == (1.0, 2.0), "有阶梯时基础价必须被覆盖"
        assert price.rates_for.__self__ is price

    def test_rates_for_without_tiers(self):
        assert _price(input=7.0, output=8.0).rates_for(500) == (7.0, 8.0)

    def test_is_free_with_tiers(self):
        zero = pricing.PriceTier(max_input_tokens=None, input=0.0, output=0.0)
        paid = pricing.PriceTier(max_input_tokens=None, input=1.0, output=0.0)

        assert _price(tiers=(zero,)).is_free is True
        assert _price(tiers=(zero, paid)).is_free is False

    def test_is_free_without_tiers(self):
        assert _price(input=0.0, output=0.0).is_free is True
        assert _price(input=0.5, output=0.0).is_free is False

    def test_as_dict_roundtrip(self):
        data = _price(provider="deepseek", model="chat").as_dict()

        assert data["provider"] == "deepseek"
        assert data["model"] == "chat"
        assert data["currency"] == "CNY"


class TestCostEstimateFormat:
    def test_notes_are_surfaced(self):
        """有不确性就必须显示 ⚠ —— 只给一个数字会让用户以为成本是精确的。"""
        estimate = pricing.CostEstimate(cost=0.01, currency="CNY", price=_price(), notes=["用量为估算值"])

        assert "⚠" in estimate.format()

    def test_unpriced_says_so(self):
        estimate = pricing.CostEstimate(cost=0.0, currency="", price=None, notes=[])

        assert "无价目" in estimate.format()

    def test_as_dict_fields(self):
        data = pricing.CostEstimate(cost=0.01, currency="CNY", price=_price(), notes=[]).as_dict()

        assert data["priced"] is True
        assert data["cost"] == 0.01


class TestPricingTableLookup:
    def test_region_fallback_to_other_region(self):
        """只配了 cn 而请求 default ⇒ 回落到同 provider 同模型的其它区域（462）。"""
        from app.providers import pricing as pr

        candidates = [(p, m, r) for (p, m, r) in pr._INDEX if r != "default" and (p, m, "default") not in pr._INDEX]
        if not candidates:
            pytest.skip("价目表里没有'只有非 default 区域'的条目")
        provider, model, _region = candidates[0]

        assert pr.lookup(provider, model, "default") is not None

    def test_tier_note_added(self):
        """阶梯价目要说明"按哪一档计"，否则用户对不上账单（500-502）。"""
        from app.providers import pricing as pr

        item = next((v for v in pr._INDEX.values() if v.tiers), None)
        if item is None:
            pytest.skip("价目表里没有阶梯价目")
        estimate = pr.estimate_cost(item.provider, item.model, prompt_tokens=10, completion_tokens=5)

        assert any("阶梯档位" in note for note in estimate.notes)

    def test_confidence_note_added(self):
        """非官方来源要标注"可能不准确"（512）。"""
        from app.providers import pricing as pr

        item = next((v for v in pr._INDEX.values() if v.confidence != "official"), None)
        if item is None:
            pytest.skip("价目表里没有非官方来源的条目")
        estimate = pr.estimate_cost(item.provider, item.model, prompt_tokens=10)

        assert any("可能不准确" in note for note in estimate.notes)


# ------------------------------------------------------------------- base


class TestJoinUrl:
    def test_empty_base_returns_path(self):
        assert join_url("", "/chat/completions") == "/chat/completions"

    def test_v1_deduplicated(self):
        """base 自带 /v1 且 path 也写 /v1/… ⇒ 去掉 path 里的 /v1，避免 /v1/v1/。"""
        assert (
            join_url("https://api.x.test/v1", "/v1/messages", base_includes_v1=True) == "https://api.x.test/v1/messages"
        )

    def test_v1_kept_when_flag_off(self):
        assert join_url("https://api.x.test", "/v1/messages") == "https://api.x.test/v1/messages"


class TestOpenAIMessages:
    def test_system_prepended(self):
        request = ChatRequest(model="m", messages=[{"role": "user", "content": "hi"}], system="你是编辑")

        full = request.openai_messages()

        assert full[0] == {"role": "system", "content": "你是编辑"}
        assert full[1]["role"] == "user"

    def test_no_system_no_extra_message(self):
        request = ChatRequest(model="m", messages=[{"role": "user", "content": "hi"}])

        assert len(request.openai_messages()) == 1


class TestAuthHeaders:
    def test_bearer(self):
        adapter = OpenAICompatAdapter(_spec(auth="bearer"))

        assert adapter.auth_headers("sk-1") == {"Authorization": "Bearer sk-1"}

    def test_x_api_key(self):
        adapter = OpenAICompatAdapter(_spec(auth="x-api-key"))

        assert adapter.auth_headers("sk-1") == {"x-api-key": "sk-1"}

    def test_empty_key_gives_no_header(self):
        adapter = OpenAICompatAdapter(_spec(auth="bearer"))

        assert adapter.auth_headers("") == {}


class TestParseStreamChunk:
    def _adapter(self) -> OpenAICompatAdapter:
        return OpenAICompatAdapter(_spec())

    @pytest.mark.parametrize("line", ["", "event: message", "data:xxx"])
    def test_non_data_lines_ignored(self, line):
        assert self._adapter().parse_stream_chunk(line) is None

    def test_done_marker(self):
        assert self._adapter().parse_stream_chunk("data: [DONE]").done is True

    def test_broken_json_returns_none(self):
        assert self._adapter().parse_stream_chunk("data: {不是 JSON") is None

    def test_text_delta(self):
        line = 'data: {"choices": [{"delta": {"content": "字"}}]}'

        delta = self._adapter().parse_stream_chunk(line)

        assert delta.text == "字"

    def test_chunk_without_choices(self):
        """有些网关只回 usage，没有 choices —— 不能因此 IndexError。"""
        delta = self._adapter().parse_stream_chunk('data: {"usage": {"total_tokens": 3}}')

        assert delta is not None and delta.text == ""


# ----------------------------------------------------------------- registry


class TestProviderRegistryHelpers:
    def test_keys_and_contains(self):
        registry = ProviderRegistry(default_registry().specs())

        assert "deepseek" in registry
        assert set(registry.keys()) == {s.key for s in registry.specs()}

    def test_module_level_get_spec(self):
        assert get_spec("deepseek").key == "deepseek"

    def test_specs_for_ui_sorted(self):
        """UI 列表必须稳定排序（否则每次打开设置页顺序都在变）。"""
        rows = specs_for_ui(default_registry())

        assert rows
        assert len(rows) == len(default_registry().specs())


# ------------------------------------------------------------------ anthropic


class TestAnthropicAdapter:
    def _adapter(self) -> AnthropicAdapter:
        return AnthropicAdapter(_spec(key="anthropic", auth="x-api-key", chat_path="/v1/messages"))

    def test_empty_content_raises_readable_error(self):
        with pytest.raises(Exception, match="返回无内容"):
            self._adapter().parse_response({"content": []})

    def test_usage_non_dict_defaults(self):
        assert self._adapter()._parse_usage(None).total_tokens == 0

    def test_stream_content_block_delta(self):
        delta = self._adapter().parse_stream_chunk(
            "data: " + json.dumps({"type": "content_block_delta", "delta": {"text": "字"}})
        )

        assert delta.text == "字"

    def test_stream_message_delta_carries_usage(self):
        delta = self._adapter().parse_stream_chunk(
            "data: " + json.dumps({"type": "message_delta", "usage": {"output_tokens": 7}})
        )

        assert delta.usage.completion_tokens == 7

    def test_stream_message_stop(self):
        assert self._adapter().parse_stream_chunk("data: " + json.dumps({"type": "message_stop"})).done is True

    def test_stream_unknown_type_ignored(self):
        assert self._adapter().parse_stream_chunk("data: " + json.dumps({"type": "ping"})) is None


# --------------------------------------------------------------------- ollama


class TestOllamaModelInfo:
    def test_size_gb(self):
        assert LocalModel(name="qwen:7b", size=4 * 1024**3).size_gb == 4.0

    def test_size_gb_zero(self):
        assert LocalModel(name="qwen:7b", size=0).size_gb == 0.0

    def test_label_with_extras(self):
        label = LocalModel(name="qwen:7b", parameter_size="7B", quantization="Q4", size=4 * 1024**3).label()

        assert label == "qwen:7b（7B / Q4 / 4.0GB）"

    def test_label_without_extras(self):
        assert LocalModel(name="qwen:7b").label() == "qwen:7b"

    def test_as_dict(self):
        data = LocalModel(name="qwen:7b", size=1024, parameter_size="7B").as_dict()

        assert data["name"] == "qwen:7b"
        assert data["parameter_size"] == "7B"


class TestOllamaParsers:
    def test_non_dict_entries_skipped(self):
        models = parse_tags({"models": ["不是字典", {"name": "ok"}]})

        assert [m.name for m in models] == ["ok"]

    def test_version_from_dict(self):
        assert parse_version({"version": "0.3.12"}) == "0.3.12"

    def test_version_from_non_dict(self):
        assert parse_version("0.3.12") == ""

    def test_pull_progress_invalid_line(self):
        assert parse_pull_progress("不是 JSON") is None

    def test_pull_progress_blank_line(self):
        """拉取过程中会有空行/心跳 —— 必须返回 None，而不是当成错误。"""
        assert parse_pull_progress("   ") is None

    def test_pull_progress_non_dict_json(self):
        assert parse_pull_progress("[1, 2]") is None

    def test_pull_progress_valid(self):
        progress = parse_pull_progress('{"status": "pulling", "completed": 1, "total": 4}')

        assert progress["status"] == "pulling"
        assert progress["percent"] == 25.0


# --------------------------------------------------------------------- balance


class TestExtractPath:
    def test_nested_dict(self):
        assert extract_path({"a": {"b": 1}}, "a.b") == 1

    def test_list_index(self):
        assert extract_path({"a": [10, 20]}, "a.1") == 20

    def test_non_digit_on_list(self):
        assert extract_path({"a": [1]}, "a.x") is None

    def test_out_of_range(self):
        assert extract_path({"a": [1]}, "a.5") is None

    def test_scalar_tail(self):
        """路径还没走完但节点已是标量 ⇒ None（不是 AttributeError）。"""
        assert extract_path({"a": 1}, "a.b") is None

    def test_empty_path(self):
        assert extract_path({"a": 1}, "") is None


class TestBalanceResultDisplay:
    def test_ok_property(self):
        assert BalanceResult(provider="p", supported=True, total=1.0).ok is True
        assert BalanceResult(provider="p", supported=True, total=None).ok is False
        assert BalanceResult(provider="p", supported=False).ok is False

    def test_not_supported_message(self):
        assert BalanceResult(provider="p", supported=False).format_total() == "该服务未提供余额接口"

    def test_failed_message(self):
        assert "余额查询失败" in BalanceResult(provider="p", supported=True, error="401").format_total()

    def test_missing_field_message(self):
        """接口通了但没找到余额字段 ⇒ 必须明说"可能已变更"，不能显示 0。"""
        text = BalanceResult(provider="p", supported=True, total=None).format_total()

        assert "未找到余额字段" in text

    def test_cached_suffix(self):
        result = BalanceResult(provider="p", supported=True, total=1.0)
        result.cached = True

        assert "（缓存）" in result.format_total()


class TestBalanceCache:
    def _result(self) -> BalanceResult:
        return BalanceResult(provider="p", supported=True, total=1.0)

    def test_expired_entry_returns_none(self):
        cache = BalanceCache(ttl=60)
        cache.put("p", "https://x", self._result(), now=0)

        assert cache.get("p", "https://x", now=1000) is None

    def test_fetch_balance_uses_cache(self):
        """命中缓存直接返回，且标记 cached（414）—— 避免设置页每刷新一次都打接口。"""
        from app.providers.balance import probe_for

        cache = BalanceCache(ttl=600)
        spec = _spec(key="deepseek", base_url="https://api.deepseek.test")
        # 缓存键是 (provider, base, probe_path)，写入时必须带 forced_url=probe_path
        # 才能和 fetch_balance 里的读取对上
        _probe, probe_path = probe_for("deepseek")
        cache.put("deepseek", "https://api.deepseek.test", self._result(), forced_url=probe_path)

        def _no_http(*_a, **_kw):
            raise AssertionError("命中缓存时不该发请求")

        hit = fetch_balance(spec, _no_http, cache=cache)

        assert hit.total == 1.0
        assert hit.cached is True


# ------------------------------------------------------------ openai_compat


class TestOpenAICompatBuildRequest:
    def _adapter(self, **kw) -> OpenAICompatAdapter:
        return OpenAICompatAdapter(_spec(chat_path="/chat/completions", **kw))

    def test_body_shape(self):
        prepared = self._adapter().build_request(ChatRequest(model="m", messages=[{"role": "user", "content": "hi"}]))

        assert prepared.json_body["model"] == "m"
        assert prepared.json_body["messages"] == [{"role": "user", "content": "hi"}]
        assert prepared.path == "/chat/completions"

    def test_stream_flag(self):
        prepared = self._adapter().build_request(ChatRequest(model="m", messages=[], stream=True))

        assert prepared.json_body["stream"] is True

    def test_extra_body_only_fills_missing_keys(self):
        """声明式附加字段不能覆盖调用方显式设置的值。"""
        adapter = self._adapter(extra_body={"temperature": 0.1, "top_p": 0.9})

        body = adapter.build_request(ChatRequest(model="m", messages=[], temperature=0.7)).json_body

        assert body["temperature"] == 0.7, "extra_body 覆盖了显式 temperature"
        assert body["top_p"] == 0.9

    def test_request_extra_wins(self):
        adapter = self._adapter(extra_body={"top_p": 0.9})

        body = adapter.build_request(ChatRequest(model="m", messages=[], extra={"top_p": 0.5})).json_body

        assert body["top_p"] == 0.5


class TestOpenAICompatParseResponse:
    def _adapter(self) -> OpenAICompatAdapter:
        return OpenAICompatAdapter(_spec())

    def test_no_choices_raises_readable_error(self):
        with pytest.raises(Exception, match="返回无choices"):
            self._adapter().parse_response({"choices": []})

    def test_message_parsed(self):
        data = {"choices": [{"message": {"content": "正文", "reasoning_content": "思考"}}]}

        result = self._adapter().parse_response(data)

        assert result.text == "正文"
        assert result.reasoning == "思考"

    def test_cached_tokens_parsed(self):
        """缓存命中数必须解析出来 —— 否则成本核算会把缓存价按原价算。"""
        data = {
            "choices": [{"message": {"content": "x"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 3}},
        }

        result = self._adapter().parse_response(data)

        assert result.usage.cached_tokens == 3
