"""DynamicRateLimiter.dispatch 行为测试（2026-12-24 补测）。

## 为什么补这份

`backend/tests/test_shared_middleware.py` 里关于限流的用例**只调辅助方法**
（`_get_endpoint_category` / `_estimate_chapter_length` / `_get_dynamic_limits`），
而真正决定「超限是否返回 429、放行响应是否带 `X-RateLimit-*` 头、健康检查是否豁免」
的 `dispatch` 主体（约 70 行）覆盖率是 **0**。

一份恒放行的中间件和一份恒拒绝的中间件，在旧测试下都看不出来 ——
限流正是「安全/配额保护」类的行为，必须直接验证。
"""

import sys
from pathlib import Path

import httpx
import pytest

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from shared.middleware.rate_limiter import (  # noqa: E402
    DynamicRateLimiter,
    RateLimitConfig,
)


async def _echo_app(scope, receive, send):
    """最小 ASGI 应用：固定返回 200 ok。"""
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/plain")],
        }
    )
    await send({"type": "http.response.body", "body": b"ok"})


async def _call(middleware, path="/api/v1/thing", *, body=None, method="GET"):
    transport = httpx.ASGITransport(app=middleware)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        if body is not None:
            return await client.request(method, path, content=body, headers={"content-type": "application/json"})
        return await client.request(method, path)


def _enabled_limiter(default_limit=1):
    """启用的限流器，默认每类窗口只给 1 次。"""
    cfg = RateLimitConfig()
    cfg.ENABLED = True
    cfg.DEFAULT_RULES = dict(cfg.DEFAULT_RULES)
    cfg.DEFAULT_RULES["default"] = (default_limit, 60)
    cfg.DEFAULT_RULES["generate"] = (default_limit, 60)
    cfg.DEFAULT_RULES["health"] = (default_limit, 60)
    return DynamicRateLimiter(_echo_app, config=cfg)


class TestDispatchAllowsAndHeaders:
    @pytest.mark.asyncio
    async def test_allowed_request_carries_rate_limit_headers(self):
        resp = await _call(_enabled_limiter(), "/api/v1/thing")
        assert resp.status_code == 200
        assert resp.headers["X-RateLimit-Limit"] == "1"
        assert resp.headers["X-RateLimit-Remaining"] == "0"
        assert "X-RateLimit-Reset" in resp.headers

    @pytest.mark.asyncio
    async def test_remaining_decrements_while_under_limit(self):
        limiter = _enabled_limiter(default_limit=3)
        first = await _call(limiter, "/api/v1/thing")
        second = await _call(limiter, "/api/v1/thing")
        assert first.headers["X-RateLimit-Remaining"] == "2"
        assert second.headers["X-RateLimit-Remaining"] == "1"


class TestDispatchBlocks:
    @pytest.mark.asyncio
    async def test_second_request_gets_429_with_retry_after(self):
        limiter = _enabled_limiter()
        await _call(limiter, "/api/v1/thing")
        second = await _call(limiter, "/api/v1/thing")
        assert second.status_code == 429
        body = second.json()
        assert body["error"] == "Too Many Requests"
        assert body["limit"] == 1
        assert body["category"] == "default"
        assert body["retry_after"] >= 0
        assert second.headers["Retry-After"] == str(body["retry_after"])
        assert second.headers["X-RateLimit-Remaining"] == "0"

    @pytest.mark.asyncio
    async def test_clients_are_isolated_by_key(self):
        limiter = _enabled_limiter(default_limit=1)
        await _call(limiter, "/api/v1/thing")
        # 同一客户端同类别第二次 → 429（确认不是"全局一次即全站限流"的假实现）
        assert (await _call(limiter, "/api/v1/thing")).status_code == 429
        # 另一个类别（generate）仍有独立额度
        assert (await _call(limiter, "/api/v1/generate/x")).status_code == 200


class TestDispatchExemptions:
    @pytest.mark.asyncio
    async def test_health_category_is_exempt(self):
        limiter = _enabled_limiter()
        for _ in range(3):
            resp = await _call(limiter, "/health")
            assert resp.status_code == 200, "健康检查不应被限流（探针会被误杀）"

    @pytest.mark.asyncio
    async def test_docs_paths_are_exempt(self):
        limiter = _enabled_limiter()
        for path in ("/docs", "/redoc", "/openapi.json"):
            resp = await _call(limiter, path)
            assert resp.status_code == 200, f"{path} 不应被限流"

    @pytest.mark.asyncio
    async def test_disabled_by_config_passes_without_headers(self):
        limiter = DynamicRateLimiter(_echo_app, config=RateLimitConfig())
        resp = await _call(limiter, "/api/v1/thing")
        assert resp.status_code == 200
        assert "X-RateLimit-Limit" not in resp.headers


class TestDispatchBodyEstimation:
    @pytest.mark.asyncio
    async def test_generate_with_json_body_passes_through(self):
        """生成类 POST 带 body：读 body 估字数这条路径要走通（解析失败会打崩请求）。"""
        limiter = _enabled_limiter(default_limit=5)
        resp = await _call(
            limiter,
            "/api/v1/generate/chapter",
            body=b'{"max_tokens": 3000}',
            method="POST",
        )
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_malformed_json_body_does_not_break_request(self):
        """body 不是 JSON 时，估算分支必须吞异常，不能把请求打成 500。"""
        limiter = _enabled_limiter(default_limit=5)
        resp = await _call(limiter, "/api/v1/generate/chapter", body=b"{not json", method="POST")
        assert resp.status_code == 200, "坏 JSON 的估算分支不应阻断请求"

    @pytest.mark.asyncio
    async def test_empty_body_passes_through(self):
        limiter = _enabled_limiter(default_limit=5)
        resp = await _call(limiter, "/api/v1/generate/chapter", method="POST")
        assert resp.status_code == 200
