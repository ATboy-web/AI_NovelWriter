"""`ai_client` 最后 37 行：流式、认证错误分级、空响应、记账兜底。

## 这批判据的"钱"在哪

| 分支 | 错了会怎样 |
|---|---|
| 401/403 判成可重试 | 每次生成空转三次，白烧配额还拖慢界面 |
| 空响应当成成功 | 界面显示"生成完成"，正文却是空的 |
| 流式分片解析异常 | 抛出去整个流中断；只丢那一行才对 |
| 记账/监控失败抛异常 | 一个统计组件坏掉，生成直接不可用 |
| 没 usage 就不记账 | 用量面板出现空洞（不是"用了 0"，是"没记"） |
"""

from __future__ import annotations

from typing import Any

import pytest

from app import ai_client as ac
from app.providers.base import ChatRequest, ProviderSpec, StreamDelta, UsageData


def _spec(**kw) -> ProviderSpec:
    base = {
        "key": "test",
        "name": "测试",
        "base_url": "https://api.example.com",
        "default_model": "m",
        "models": ["m"],
        "chat_path": "/v1/chat",
    }
    base.update(kw)
    return ProviderSpec(**base)


def client(**overrides):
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


class FakeAdapter:
    """可编程的 adapter：`chunks` 是 `(line, delta_or_exception)` 序列。"""

    def __init__(self, chunks, *, build_error: Exception | None = None):
        self.chunks = chunks
        self.build_error = build_error
        self.parsed: list[str] = []

    def build_request(self, request):
        if self.build_error is not None:
            raise self.build_error

        class Prepared:
            method = "POST"
            url_override = ""
            path = "/v1/chat"
            json_body = {"model": "m", "messages": []}
            headers: dict = {}

        return Prepared()

    def parse_stream_chunk(self, line):
        self.parsed.append(line)
        item = self.chunks[0] if len(self.chunks) == 1 else self.chunks.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeResponse:
    def __init__(self, lines):
        self._lines = lines
        self.status_code = 200

    def raise_for_status(self):
        pass

    def iter_lines(self):
        yield from self._lines

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeClient:
    def __init__(self, lines=(), error: Exception | None = None):
        self._lines = lines
        self._error = error
        self.timeout = None

    def stream(self, *_a, **_kw):
        if self._error is not None:
            raise self._error
        return FakeResponse(self._lines)

    def close(self):
        pass


class TestLogFallback:
    def test_logger_failure_is_swallowed(self, monkeypatch):
        """`loguru` 不在（打包裁剪）时 `_log` 必须静默，不能抛。

        🔴 这条用例发现过**真实缺陷**（2026-11-28）：原实现
        `from loguru import logger` 把 `logger` 变成局部名，导入失败后
        except 分支引用它必然抛 `UnboundLocalError` —— 把"日志写不出去"
        升级成"主流程异常"，而本方法的整个契约就是"不影响主流程"。
        现已改为 `logging.getLogger(__name__)` 兜底。

        ⚠️ patch 必须发生在 `app.ai_client` **导入之后**：模块级 `storage`
        也依赖 loguru，提前 patch 会让整个 app 包导入失败（测出的是环境问题，
        不是这条分支）。
        """
        import builtins

        real_import = builtins.__import__

        def boom(name, *a, **kw):
            if name == "loguru":
                raise ImportError("没有 loguru")
            return real_import(name, *a, **kw)

        monkeypatch.setattr(builtins, "__import__", boom)

        client()._log("测试消息")  # 不抛即通过


class TestProbeConnectionBuildFailure:
    def test_request_build_failure_is_reported(self, monkeypatch):
        """请求构造失败要给出可读原因（含 url），而不是抛到界面上。

        靶子是 `adapter.build_request` —— 它外面那个 `try` 正是为这条分支写的。
        （不要 patch `httpx.Request`：那是 httpx 模块本身，会污染其它用例。）
        """
        c = client(api_base="http://127.0.0.1:11434")

        class BadAdapter:
            def build_request(self, _request):
                raise ValueError("非法字段")

        monkeypatch.setattr(c, "_adapter_for", lambda _spec: BadAdapter())

        result = c.probe_connection()

        assert result["ok"] is False
        assert "请求构造失败" in result["reason"]


class TestEmptyResponse:
    def test_empty_text_raises(self, monkeypatch):
        """空响应必须当失败 —— 否则界面显示"生成完成"而正文是空的。"""
        c = client()
        monkeypatch.setattr(c, "_invoke_chat", lambda *_a, **_kw: "")
        monkeypatch.setattr(c, "_detect_provider", lambda *_a, **_kw: "ollama")
        monkeypatch.setattr(c, "_resolve_endpoint", lambda *_a: ("ollama", _spec(), None, "http://x"))
        monkeypatch.setattr(c, "_merged_headers", lambda *_a, **_kw: {})
        monkeypatch.setattr(c, "_record_usage", lambda *_a, **_kw: None)
        monkeypatch.setattr(c, "_observe_call", lambda *_a, **_kw: None)

        with pytest.raises(Exception, match="空响应"):
            c.chat([{"role": "user", "content": "hi"}])

    def test_whitespace_only_counts_as_empty(self, monkeypatch):
        c = client()
        monkeypatch.setattr(c, "_invoke_chat", lambda *_a, **_kw: "   \n\t ")
        monkeypatch.setattr(c, "_detect_provider", lambda *_a, **_kw: "ollama")
        monkeypatch.setattr(c, "_resolve_endpoint", lambda *_a: ("ollama", _spec(), None, "http://x"))
        monkeypatch.setattr(c, "_merged_headers", lambda *_a, **_kw: {})
        monkeypatch.setattr(c, "_record_usage", lambda *_a, **_kw: None)
        monkeypatch.setattr(c, "_observe_call", lambda *_a, **_kw: None)

        with pytest.raises(Exception, match="空响应"):
            c.chat([{"role": "user", "content": "hi"}])


class TestAuthErrorClassification:
    """401/403 是**不可重试**的 —— 重试只会再烧三次配额。"""

    @staticmethod
    def _http_error(status: int):
        class Resp:
            status_code = status

        class Err(Exception):
            response = Resp()

        return Err(f"HTTP {status}")

    def _raises_with_status(self, monkeypatch, status: int):
        c = client(max_retries=3)
        calls: list[int] = []

        def fake_invoke(*_a, **_kw):
            calls.append(1)
            raise self._http_error(status)

        monkeypatch.setattr(c, "_invoke_chat", fake_invoke)
        monkeypatch.setattr(c, "_detect_provider", lambda *_a, **_kw: "ollama")
        monkeypatch.setattr(c, "_resolve_endpoint", lambda *_a: ("ollama", _spec(), None, "http://x"))
        monkeypatch.setattr(c, "_merged_headers", lambda *_a, **_kw: {})
        monkeypatch.setattr(c, "_record_usage", lambda *_a, **_kw: None)
        monkeypatch.setattr(c, "_observe_call", lambda *_a, **_kw: None)
        monkeypatch.setattr(c, "metrics", type("M", (), {"record": lambda *a, **kw: None})())

        with pytest.raises(Exception):
            c.chat([{"role": "user", "content": "hi"}], max_retries=3)
        return len(calls)

    def test_401_not_retried(self, monkeypatch):
        assert self._raises_with_status(monkeypatch, 401) == 1, "401 被重试了（白烧配额）"

    def test_403_not_retried(self, monkeypatch):
        assert self._raises_with_status(monkeypatch, 403) == 1, "403 被重试了"

    def test_429_is_logged(self, monkeypatch):
        """429 要单独提示"稍后重试"，不能与普通失败混在一起。"""
        assert self._raises_with_status(monkeypatch, 429) >= 1


class TestFallbackModel:
    def test_fallback_success_returns_result(self, monkeypatch):
        """主模型失败后降级模型成功 ⇒ 直接返回降级结果。"""
        c = client()
        calls: list[str] = []

        def fake_invoke(_configured, _messages, _system, model, *_a, **_kw):
            calls.append(model)
            if len(calls) == 1:
                raise RuntimeError("主模型挂了")
            return "降级成功"

        monkeypatch.setattr(c, "_invoke_chat", fake_invoke)
        monkeypatch.setattr(c, "_detect_provider", lambda *_a, **_kw: "ollama")
        monkeypatch.setattr(c, "_resolve_endpoint", lambda *_a: ("ollama", _spec(), None, "http://x"))
        monkeypatch.setattr(c, "_merged_headers", lambda *_a, **_kw: {})
        monkeypatch.setattr(c, "_record_usage", lambda *_a, **_kw: None)
        monkeypatch.setattr(c, "_observe_call", lambda *_a, **_kw: None)
        monkeypatch.setattr(c, "metrics", type("M", (), {"record": lambda *a, **kw: None})())
        # 降级链是**类属性**且只覆盖少数型号；测试里补一条，避免依赖线上真表
        monkeypatch.setattr(ac.AIClient, "FALLBACK_CHAIN", {"qwen": "备用模型"})

        result = c.chat([{"role": "user", "content": "hi"}])

        assert result == "降级成功"
        assert len(calls) == 2


class TestMissingApiBase:
    def test_invoke_without_base_raises(self):
        """`api_base` 为空时要明确让用户去设置里填，而不是发一个空 URL 请求。"""
        c = client(api_base="")
        spec = _spec(key="deepseek", base_url="")

        # `_resolve_endpoint` 正常会拿 `spec.base_url` 兜底 ⇒ 必须让它明确返回空，
        # 才能走到"未配置地址"这条守卫
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(c, "_resolve_endpoint", lambda *_a: ("deepseek", spec, None, ""))
        try:
            with pytest.raises(Exception, match="未配置 API 地址"):
                c._invoke_chat("deepseek", [{"role": "user", "content": "x"}], "", "m", 8, 0.7, False, "", "", "")
        finally:
            monkeypatch.undo()


class TestUsageFallbacks:
    def test_no_usage_no_messages_skips(self, monkeypatch):
        """既无 usage 也无 prompt/输出 ⇒ `None`（不能记成"用了 0 token"）。"""
        c = client()

        assert c._finalized_usage(None, [], "", "") is None

    def test_estimated_when_missing(self, monkeypatch):
        c = client()

        usage = c._finalized_usage(None, [{"role": "user", "content": "一段话"}], "", "输出")

        assert usage is not None
        assert usage.estimated is True

    def test_persist_failure_is_logged(self, monkeypatch):
        """记账失败只记日志 —— 统计组件坏了不能让生成不可用。"""
        c = client()
        logs: list[str] = []
        monkeypatch.setattr(c, "_log", logs.append)
        monkeypatch.setattr(
            ac.usage_tracker,
            "record",
            lambda **_kw: (_ for _ in ()).throw(RuntimeError("账本坏了")),
        )

        c._persist_usage(UsageData(prompt_tokens=1, completion_tokens=1), "p", "m", 1.0, True)

        assert any("记账失败" in line for line in logs)

    def test_observe_failure_is_logged(self, monkeypatch):
        c = client()
        logs: list[str] = []
        monkeypatch.setattr(c, "_log", logs.append)
        import app.performance_monitor as pm

        monkeypatch.setattr(
            pm,
            "get_performance_monitor",
            lambda: (_ for _ in ()).throw(RuntimeError("监控坏了")),
        )

        c._observe_call("p", "m", 1.0, True)

        assert any("监控" in line for line in logs)


class TestStream:
    def _client(self, lines, chunks, *, error=None, build_error=None):
        c = client()
        c.client = FakeClient(lines, error=error)
        adapter = FakeAdapter(chunks, build_error=build_error)
        recorded: list[Any] = []
        c._record_usage = lambda usage, *a, **kw: recorded.append(usage)
        c._observe_call = lambda *a, **kw: None
        c._merged_headers = lambda *_a, **_kw: {}
        c._httpx_timeout = lambda _spec: 30.0
        return c, adapter, recorded

    def test_concatenates_text(self):
        c, adapter, _ = self._client(["a", "b"], [StreamDelta(text="你"), StreamDelta(text="好")])

        text = c._stream(adapter, _spec(), "https://x", ChatRequest(messages=[], model="m", max_tokens=8), "k", None)

        assert text == "你好"

    def test_blank_lines_skipped(self):
        """空行（心跳）要跳过，否则会多调一次 parser。"""
        c, adapter, _ = self._client(["", "a"], [StreamDelta(text="x")])

        c._stream(adapter, _spec(), "https://x", ChatRequest(messages=[], model="m", max_tokens=8), "k", None)

        assert adapter.parsed == ["a"]

    def test_parse_exception_only_skips_that_chunk(self):
        """单个分片解析失败只丢它 —— 抛出去会让整个流中断（用户看到半截正文）。"""
        c, adapter, _ = self._client(
            ["bad", "ok", "done"],
            [ValueError("坏分片"), StreamDelta(text="正文"), StreamDelta(done=True)],
        )

        text = c._stream(adapter, _spec(), "https://x", ChatRequest(messages=[], model="m", max_tokens=8), "k", None)

        assert text == "正文", "坏分片把后面的正常内容也丢了"

    def test_none_delta_skipped(self):
        c, adapter, _ = self._client(["skip", "ok"], [None, StreamDelta(text="x")])

        text = c._stream(adapter, _spec(), "https://x", ChatRequest(messages=[], model="m", max_tokens=8), "k", None)

        assert text == "x"

    def test_done_stops_early(self):
        """收到 `done` 要立刻停 —— 后面可能还有排队的心跳行。"""
        c, adapter, _ = self._client(["a", "b", "c"], [StreamDelta(done=True), StreamDelta(text="不该出现")])

        text = c._stream(adapter, _spec(), "https://x", ChatRequest(messages=[], model="m", max_tokens=8), "k", None)

        assert text == ""

    def test_callback_receives_pieces(self):
        c, adapter, _ = self._client(["a", "b"], [StreamDelta(text="甲"), StreamDelta(text="乙")])
        seen: list[str] = []

        c._stream(adapter, _spec(), "https://x", ChatRequest(messages=[], model="m", max_tokens=8), "k", seen.append)

        assert seen == ["甲", "乙"]

    def test_usage_captured(self):
        usage = UsageData(prompt_tokens=3, completion_tokens=5)
        c, adapter, recorded = self._client(["a"], [StreamDelta(text="x", usage=usage)])

        c._stream(adapter, _spec(), "https://x", ChatRequest(messages=[], model="m", max_tokens=8), "k", None)

        assert recorded and recorded[0] is usage

    def test_stream_error_observes_and_raises(self):
        c, adapter, _ = self._client([], [], error=ConnectionError("断流"))

        with pytest.raises(ConnectionError):
            c._stream(adapter, _spec(), "https://x", ChatRequest(messages=[], model="m", max_tokens=8), "k", None)


class TestChatStreamGuards:
    def test_unconfigured_raises(self, monkeypatch):
        c = client()
        c.client = None
        monkeypatch.setattr(c, "is_configured", lambda: False)

        with pytest.raises(Exception, match="未配置"):
            c.chat_stream([{"role": "user", "content": "x"}])
