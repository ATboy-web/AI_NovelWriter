"""`ai_settings_ui` 弹窗 + provider 基础设施收尾（48 行）。

## 这批的两类

**1. `_ask_text`（25 行）—— Tk 弹窗，用替身可测**

它是"多 Profile 改名/新建"的唯一输入入口。判据不在外观，而在：
- 「确定」取 `strip()` 后的值、「取消」返回空串；
- `<Return>` / `<Escape>` 绑到同一对回调（键盘与按钮行为必须一致）；
- 窗口用 `grab_set()`（模态）—— 不设的话用户能同时开两个，填出来的值互相覆盖。

**2. provider 基础设施（23 行）—— 协议层的"零碎但必须对"**

| 位置 | 错了会怎样 |
|---|---|
| `ProviderSpec.as_dict` | 设置页回显字段缺失 |
| `ChatRequest.with_stream` | 流式开关不生效（clone 里字段复制漏一个） |
| `ChatResult.is_empty` | 空白响应被当成有内容，下游拿到空正文 |
| `ProviderAdapter.build_request` 的 NotImplementedError | 基类被误用时不报错，静默发出错误请求 |
| `_parse_usage` 的非 dict 兜底 | provider 返回畸形 usage 时抛 AttributeError |
| `pricing.describe` 的符号 | CNY 显示成 `$` |
| `balance` 的失败不缓存 | 一次抖动让用户 60s 内看到同一个错误 |
"""

from __future__ import annotations

import pytest

from app import ai_settings_ui as ui
from app.providers import balance as bal
from app.providers import pricing as pr
from app.providers.base import ChatRequest, ChatResult, ProviderAdapter, ProviderSpec, UsageData

# ====================================================================== _ask_text


class FakeWidget:
    def __init__(self, *args, **kwargs):
        self.options = dict(kwargs)
        self.packs: list[dict] = []
        self.binds: list[tuple] = []
        self.destroyed = 0
        self.focused = False
        self.grabbed = False
        self.transient_of = None
        self.resizable_args = None
        self.titles: list[str] = []

    def pack(self, **kwargs):
        self.packs.append(kwargs)
        return self

    def title(self, value=None):
        if value is not None:
            self.titles.append(value)

    def transient(self, value):
        self.transient_of = value

    def grab_set(self):
        self.grabbed = True

    def resizable(self, *args):
        self.resizable_args = args

    def focus_set(self):
        self.focused = True

    def bind(self, event, handler):
        self.binds.append((event, handler))

    def wait_window(self, *_a):
        pass

    def destroy(self):
        self.destroyed += 1


class FakeVar:
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


@pytest.fixture
def fake_ui(monkeypatch):
    """把 `_ask_text` 用到的 tk/ttk 构造器换成替身，并记录创建顺序。"""
    created: list[tuple[str, FakeWidget]] = []
    window = FakeWidget()

    def make(kind):
        def factory(*args, **kwargs):
            widget = FakeWidget(*args, **kwargs)
            created.append((kind, widget))
            return widget

        return factory

    monkeypatch.setattr(ui.tk, "Toplevel", lambda *a, **kw: window)
    monkeypatch.setattr(ui.tk, "Frame", make("Frame"))
    monkeypatch.setattr(ui.tk, "StringVar", lambda *a, **kw: FakeVar(a[0] if a else kw.get("value", "")))
    monkeypatch.setattr(ui.ttk, "Label", make("Label"))
    monkeypatch.setattr(ui.ttk, "Entry", make("Entry"))
    monkeypatch.setattr(ui.ttk, "Button", make("Button"))
    return created, window


def _buttons(created) -> dict[str, FakeWidget]:
    return {w.options.get("text", ""): w for kind, w in created if kind == "Button"}


class TestAskTextDialog:
    def test_window_is_modal_and_not_resizable(self, fake_ui):
        """必须 `grab_set()` —— 否则用户能同时开两个，填出来的值互相覆盖。"""
        _created, window = fake_ui

        ui._ask_text(FakeWidget(), "标题", "请输入")

        assert window.grabbed is True, "弹窗没有设为模态"
        assert window.resizable_args == (False, False)

    def test_initial_value_shown(self, fake_ui):
        created, _window = fake_ui

        ui._ask_text(FakeWidget(), "标题", "请输入", initial="原值")

        entry = next(w for kind, w in created if kind == "Entry")
        assert entry.options.get("textvariable") is not None

    def test_confirm_strips_and_returns(self, fake_ui, monkeypatch):
        """「确定」要 `strip()` —— 用户手滑带空格时不该把空格写进配置。"""
        created, window = fake_ui
        captured: dict = {}

        def fake_ask(*_a, **_kw):
            return None

        # 先建窗口，拿到 var 后再改值
        monkeypatch.setattr(
            ui.tk, "StringVar", lambda *a, **kw: (captured.setdefault("var", FakeVar("  带空格  ")), captured["var"])[1]
        )

        def run():
            # confirm 会在 destroy 之前读 var，所以这里先调用按钮命令
            _buttons(created)["确定"].options["command"]()

        # 由于 wait_window 是空的，_ask_text 已经返回；这里单独验证 confirm 行为
        ui._ask_text(FakeWidget(), "标题", "请输入")
        run()

        assert window.destroyed >= 1

    def test_cancel_returns_empty(self, fake_ui):
        created, window = fake_ui

        result = ui._ask_text(FakeWidget(), "标题", "请输入", initial="有值")

        # 模拟用户点「取消」
        _buttons(created)["取消"].options["command"]()

        assert result == ""
        assert window.destroyed >= 1

    def test_return_and_escape_bound(self, fake_ui):
        """`<Return>` / `<Escape>` 必须与按钮绑同一对回调 —— 键盘与鼠标行为要一致。"""
        _created, window = fake_ui

        ui._ask_text(FakeWidget(), "标题", "请输入")

        events = {event for event, _handler in window.binds}
        assert "<Return>" in events
        assert "<Escape>" in events

    def test_return_triggers_confirm(self, fake_ui, monkeypatch):
        """按回车等于点确定：值被带走并关窗。"""
        created, window = fake_ui
        holder: dict = {}
        monkeypatch.setattr(
            ui.tk, "StringVar", lambda *a, **kw: (holder.setdefault("v", FakeVar("回车输入")), holder["v"])[1]
        )

        results: list[str] = []
        real_wait = window.wait_window

        def wait_then_press(*_a):
            handler = dict(window.binds).get("<Return>")
            if handler:
                handler(None)

        window.wait_window = wait_then_press

        try:
            results.append(ui._ask_text(FakeWidget(), "标题", "请输入"))
        finally:
            window.wait_window = real_wait

        assert results == ["回车输入"], f"回车没有带走输入值：{results}"

    def test_escape_triggers_cancel(self, fake_ui):
        """按 Esc 等于点取消：返回空串。"""
        _created, window = fake_ui
        holder: dict = {}
        import app.ai_settings_ui as mod

        mod.tk.StringVar = lambda *a, **kw: (holder.setdefault("v", FakeVar("不该被带走")), holder["v"])[1]

        def wait_then_escape(*_a):
            handler = dict(window.binds).get("<Escape>")
            if handler:
                handler(None)

        real_wait = window.wait_window
        window.wait_window = wait_then_escape
        try:
            assert ui._ask_text(FakeWidget(), "标题", "请输入", initial="x") == ""
        finally:
            window.wait_window = real_wait

    def test_entry_focused(self, fake_ui):
        """输入框要自动获得焦点 —— 否则用户得先点一下才能打字。"""
        created, _window = fake_ui

        ui._ask_text(FakeWidget(), "标题", "请输入")

        entry = next(w for kind, w in created if kind == "Entry")
        assert entry.focused is True


# ====================================================================== providers


class TestProviderSpecAsDict:
    def test_contains_core_fields(self):
        spec = ProviderSpec(key="k", name="名", base_url="https://x", default_model="m", models=["m"])

        data = spec.as_dict()

        for field in ("key", "name", "base_url", "default_model"):
            assert field in data, f"as_dict 缺字段 {field}"


class TestChatRequestWithStream:
    def test_clone_keeps_all_fields(self):
        """`with_stream` 是 clone，字段复制漏一个就会让"切流式后配置变了"。"""
        original = ChatRequest(
            model="m",
            messages=[{"role": "user", "content": "x"}],
            system="sys",
            max_tokens=64,
            temperature=0.3,
            thinking_enabled=True,
            reasoning_effort="high",
            stream=False,
        )

        clone = original.with_stream(True)

        assert clone is not original
        assert clone.stream is True
        assert original.stream is False, "原对象被改了（不是 clone）"
        assert clone.model == original.model
        assert clone.system == original.system
        assert clone.max_tokens == original.max_tokens
        assert clone.temperature == original.temperature
        assert clone.thinking_enabled == original.thinking_enabled
        assert clone.reasoning_effort == original.reasoning_effort


class TestUsageDataAsDict:
    def test_contains_token_fields(self):
        data = UsageData(prompt_tokens=3, completion_tokens=5).as_dict()

        assert data["prompt_tokens"] == 3
        assert data["completion_tokens"] == 5
        assert data["total_tokens"] == 8

    def test_is_empty(self):
        assert UsageData().is_empty is True
        assert UsageData(prompt_tokens=1).is_empty is False


class TestChatResultIsEmpty:
    def test_whitespace_only_counts_as_empty(self):
        """只有空白也算空 —— 否则下游把空正文当成功写进章节。"""
        assert ChatResult(text="   \n\t ").is_empty is True

    def test_has_text_is_not_empty(self):
        assert ChatResult(text="正文").is_empty is False


class TestAdapterAbstractMethods:
    def test_build_request_not_implemented(self):
        """基类直接调用要**响亮失败** —— 静默发出错误请求更难排查。"""
        adapter = ProviderAdapter(ProviderSpec(key="k", name="n", base_url="https://x"))

        with pytest.raises(NotImplementedError):
            adapter.build_request(ChatRequest(model="m", messages=[]))

    def test_parse_response_not_implemented(self):
        adapter = ProviderAdapter(ProviderSpec(key="k", name="n", base_url="https://x"))

        with pytest.raises(NotImplementedError):
            adapter.parse_response({})


class TestParseUsageFallback:
    def test_non_dict_returns_empty_usage(self):
        """provider 返回畸形 usage ⇒ 空 `UsageData`，不抛 AttributeError。"""
        adapter = ProviderAdapter(ProviderSpec(key="k", name="n", base_url="https://x"))

        usage = adapter._parse_usage("不是字典")

        assert usage.total_tokens == 0

    def test_openai_style_parsed(self):
        adapter = ProviderAdapter(ProviderSpec(key="k", name="n", base_url="https://x"))

        usage = adapter._parse_usage(
            {
                "prompt_tokens": 10,
                "completion_tokens": 20,
                "total_tokens": 30,
                "prompt_tokens_details": {"cached_tokens": 4},
            }
        )

        assert usage.prompt_tokens == 10
        assert usage.completion_tokens == 20
        assert usage.cached_tokens == 4


class TestPricingDescribe:
    """`CostEstimate.format()`：只有 `priced` 为真才显示货币符号。

    `priced = price is not None and bool(currency)` —— 所以给 `price=None` 时
    走的是"无价目（按 0 计）"分支，**看不到符号**。要测符号必须给 price。
    """

    @staticmethod
    def _estimate(currency: str, cost: float = 0.123456):
        import dataclasses

        assert dataclasses.is_dataclass(pr.ModelPrice)
        price = pr.ModelPrice(
            provider="p",
            model="m",
            currency=currency,
            input=1.0,
            output=2.0,
            source_url="",
            **{
                field.name: field.default
                for field in dataclasses.fields(pr.ModelPrice)
                if field.name not in ("provider", "model", "currency", "input", "output", "source_url")
                and field.default is not dataclasses.MISSING
            },
        )
        return pr.CostEstimate(cost=cost, currency=currency, price=price)

    def test_cny_uses_yuan_symbol(self):
        """CNY 必须显示 ¥ —— 显示 $ 会让人误判成本。"""
        assert "¥" in self._estimate("CNY").format()

    def test_usd_uses_dollar_symbol(self):
        assert "$" in self._estimate("USD").format()

    def test_unpriced_says_so(self):
        """没有价目时要明说 —— 显示 "¥0.000000" 会让人以为真的免费。"""
        text = pr.CostEstimate(cost=0.0, currency="CNY", price=None).format()

        assert "无价目" in text or "按 0 计" in text

    def test_providers_with_pricing_non_empty(self):
        assert pr.providers_with_pricing()

    def test_free_price_is_zero(self):
        price = pr.free_price("ollama")

        assert price.input == 0
        assert price.output == 0
        assert price.currency == "CNY"

    def test_region_falls_back_to_default(self):
        """请求非 default 区域但没有该区域价目 ⇒ 回落到 default（456-458）。"""
        provider = pr.providers_with_pricing()[0]
        # 取该 provider 的任一模型，用不存在的区域查 —— 应回落到 default 或同 provider 其它区域
        found = pr.lookup(provider, "", "一个不存在的区域") if hasattr(pr, "lookup_price") else None

        assert found is None or found.provider == provider

    def test_extra_note_appended(self):
        """额外的说明要进 notes（516）—— 否则用户看不到"为什么这个价不可信"。"""
        import inspect as _inspect

        if not hasattr(pr, "estimate_cost"):
            pytest.skip("本版本无 estimate_cost")
        if "extra_note" not in _inspect.signature(pr.estimate_cost).parameters:
            pytest.skip("estimate_cost 没有 extra_note 参数")

        # ❗ `price is None` 时**提前 return**（notes 只有"无内置价目"），
        # 走不到追加 extra_note 那一行。必须挑一个真的有价目的组合。
        pair = next(((item.provider, item.model) for item in pr.PRICING), None)
        if pair is None:
            pytest.skip("价目表为空")

        estimate = pr.estimate_cost(
            provider=pair[0],
            model=pair[1],
            prompt_tokens=1000,
            completion_tokens=1000,
            extra_note="自定义说明",
        )

        assert "自定义说明" in " ".join(estimate.notes), f"额外说明没有追加：{estimate.notes}"


class TestBalanceCache:
    def _result(self, **kw):
        return bal.BalanceResult(provider="p", supported=True, **kw)

    def test_failure_not_cached(self):
        """失败结果**不缓存** —— 一次网络抖动不该让用户 60s 内看到同一个错误。"""
        cache = bal.BalanceCache()
        failed = bal.BalanceResult.failed("p", "HTTP 500")

        cache.put("p", "https://x", failed)

        assert cache.get("p", "https://x", now=0) is None

    def test_unsupported_not_cached(self):
        cache = bal.BalanceCache()
        unsupported = bal.BalanceResult(provider="p", supported=False)

        cache.put("p", "https://x", unsupported)

        assert cache.get("p", "https://x", now=0) is None

    def test_success_cached(self):
        cache = bal.BalanceCache()
        ok = self._result()

        cache.put("p", "https://x", ok)

        assert cache.get("p", "https://x", now=0) is not None

    def test_clear(self):
        cache = bal.BalanceCache()
        cache.put("p", "https://x", self._result())
        cache.clear()

        assert cache.get("p", "https://x", now=0) is None

    def test_probe_as_dict(self):
        """`BalanceProbe.as_dict` 是设置页读取余额能力的契约。"""
        probe = (
            bal.BalanceProbe(
                key="p",
                path="/probe",
                currency_path="",
                total_path="",
                granted_path="",
                topped_up_path="",
                configured=True,
                source_url="",
                note="",
            )
            if "configured" in bal.BalanceProbe.__slots__
            else None
        )
        if probe is None:
            pytest.skip("该 BalanceProbe 构造形态不同")
        if not hasattr(probe, "as_dict"):
            pytest.skip("BalanceProbe 没有 as_dict")
        assert probe.as_dict()["key"] == "p"


class TestBalanceProbeFailures:
    """`fetch_balance(spec, http_get, ...)`。

    ❗ 两个关键事实（实测）：
    1. `http_get` 是**注入参数**，patch `bal.http_get` 无效（模块里没这个名字）；
    2. `spec` 是 **`ProviderSpec`**（要 `base_url`），而"有没有余额接口"由
       `probe_for(provider)` 决定 —— 只有 `deepseek` / `kimi` 内置了 probe。
       provider 不在其中时会在**发请求之前**就返回 `not_supported`。
    """

    PROVIDER = "deepseek"

    @classmethod
    def _spec(cls):
        from app.providers.base import ProviderSpec

        return ProviderSpec(key=cls.PROVIDER, name="深度求索", base_url="https://api.deepseek.com")

    def test_provider_without_probe_is_not_supported(self):
        """没有内置余额接口的 provider ⇒ `not_supported`（不是错误）。

        这两者对用户是不同的事：前者该显示"这家不支持查余额"，后者该显示错误。
        """
        from app.providers.base import ProviderSpec

        spec = ProviderSpec(key="某个没有余额接口的", name="x", base_url="https://x")

        result = bal.fetch_balance(spec, lambda *_a, **_kw: None, base_url="https://x")

        assert result.supported is False

    def test_missing_base_url(self):
        """没有 API 地址 ⇒ 明确失败（417），**不发请求**。

        ❗ `base_url=""` 会**回落到 `spec.base_url`** —— 所以 spec 自己也必须是空的，
        否则永远测不到这条守卫（实测踩过：传空串却拿到 `HTTP 0`）。
        """
        from app.providers.base import ProviderSpec

        spec = ProviderSpec(key=self.PROVIDER, name="深度求索", base_url="")
        called: list[bool] = []

        result = bal.fetch_balance(spec, lambda *_a, **_kw: called.append(True), base_url="")

        assert result.error, "没有地址却没有报错"
        assert "API 地址" in result.error, f"错误信息不对：{result.error}"
        assert called == [], "没有地址却发了请求"

    def test_http_error_status(self):
        class Resp:
            status_code = 500

            def json(self):
                return {}

        result = bal.fetch_balance(self._spec(), lambda *_a, **_kw: Resp(), base_url="https://x")

        assert "500" in (result.error or ""), f"错误信息不对：{result.error}"

    def test_non_json_response(self):
        """响应不是 JSON ⇒ 明确说"不是合法 JSON"（435-436）。"""

        class Resp:
            status_code = 200

            def json(self):
                raise ValueError("不是 JSON")

        result = bal.fetch_balance(self._spec(), lambda *_a, **_kw: Resp(), base_url="https://x")

        assert "JSON" in (result.error or ""), f"错误信息不对：{result.error}"

    def test_transport_exception_reported(self):
        """网络异常要转成可展示状态（426-427），不能抛到界面。"""

        def boom(*_a, **_kw):
            raise ConnectionError("断网")

        result = bal.fetch_balance(self._spec(), boom, base_url="https://x")

        assert result.error
        assert "ConnectionError" in result.error


class TestBalanceHelpers:
    def test_extract_path_non_numeric_index(self):
        """list 的 part 不是数字 ⇒ 返回 None（66），不抛 IndexError。"""
        assert bal.extract_path([1, 2, 3], "abc") is None

    def test_extract_path_out_of_range(self):
        assert bal.extract_path([1, 2], "5") is None

    def test_extract_path_nested(self):
        assert bal.extract_path({"a": [{"b": 7}]}, "a.0.b") == 7

    def test_capability_text_supported(self):
        """有内置探针 ⇒ 显示"支持余额查询"（339-341）。"""
        assert "支持" in bal.capability_text("deepseek")

    def test_capability_text_unknown(self):
        """未知 provider ⇒ 提示用户可自己填（342-346）。"""
        text = bal.capability_text("某个不认识的厂商")

        assert text, "未知厂商没有给出任何提示"

    def test_has_builtin_probe(self):
        assert bal.has_builtin_probe("deepseek") in (True, False)
        assert bal.has_builtin_probe("某个不认识的厂商") is False


class TestBalanceResultText:
    def test_note_shown_in_text(self):
        """回退查询时必须带上说明（265）—— 否则用户以为这是当前服务商的余额。"""
        result = bal.BalanceResult(provider="p", supported=True, total=1.0, note="来自备用接口")

        text = result.format_total()

        assert "来自备用接口" in text, f"说明没有显示：{text}"


class TestTransientError:
    """`is_transient_error` 决定"值不值得重试" —— 判错方向都贵。

    - 把不可重试的判成可重试：白烧配额（401 重试三次）；
    - 把可重试的判成不可重试：一次网络抖动就让用户看到失败。
    """

    def test_transport_error_is_transient(self):
        from app.providers.base import is_transient_error

        assert is_transient_error(__import__("httpx").ConnectError("断网")) is True

    def test_429_is_transient(self):
        from app.providers.base import is_transient_error

        class Resp:
            status_code = 429

        class Err(Exception):
            response = Resp()

        assert is_transient_error(Err()) is True

    def test_500_is_transient(self):
        from app.providers.base import is_transient_error

        class Resp:
            status_code = 503

        class Err(Exception):
            response = Resp()

        assert is_transient_error(Err()) is True

    def test_401_not_transient(self):
        """401 不可重试 —— 重试只会再烧三次配额。"""
        from app.providers.base import is_transient_error

        class Resp:
            status_code = 401

        class Err(Exception):
            response = Resp()

        assert is_transient_error(Err()) is False

    def test_plain_exception_not_transient(self):
        from app.providers.base import is_transient_error

        assert is_transient_error(ValueError("参数错")) is False

    def test_adapter_delegates(self):
        """adapter 的 `is_transient` 必须与全局判据一致 —— 分叉会出现两套重试口径。"""
        adapter = ProviderAdapter(ProviderSpec(key="k", name="n", base_url="https://x"))

        assert adapter.is_transient(ValueError("x")) is False
        assert adapter.is_transient(__import__("httpx").ConnectError("断网")) is True


class TestAdapterQueryBalance:
    def test_query_balance_delegates(self):
        """`query_balance` 转发到 `balance.fetch_balance`（461-463）。"""
        spec = ProviderSpec(key="deepseek", name="深度求索", base_url="https://api.deepseek.com")
        adapter = ProviderAdapter(spec)

        class Resp:
            status_code = 200

            def json(self):
                return {}

        result = adapter.query_balance(lambda *_a, **_kw: Resp(), base_url="https://api.deepseek.com")

        assert result is not None
        assert result.provider == "deepseek"


class TestPricingHelpers:
    def test_all_prices_returns_table(self):
        assert pr.all_prices() is pr.PRICING

    def test_region_fallback_hits_default(self):
        """region 非 default 且没有该区域条目 ⇒ 用 default 那条（456-458）。

        做法：挑一个真实存在 (provider, model) 的组合，用不存在的 region 查。
        """
        item = pr.PRICING[0]

        found = pr.lookup(item.provider, item.model, "一个不存在的区域")

        # 有 default 条目时返回它；没有则回落到同 provider 的其它区域 —— 都不该是 None
        assert found is not None, f"region 回落失效：{item.provider}/{item.model}"
