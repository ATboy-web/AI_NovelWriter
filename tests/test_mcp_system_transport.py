"""`mcp_system` 的传输校验与解析（档 2/4：MCP 连不上 / 凭据明文外发）。

## 这个模块的两条硬要求

1. **远程必须 https**：headers 里常带凭据，`http://` 等于明文外发。
   守卫必须落在 `_call_http` 里，而不是只靠"界面会不会先检查"
   （调用方可以绕过 `is_usable()` 直接 `call()`）。
2. **SSE 三种形态都要能解析**：纯 JSON / 单条 `data:` / 多行 SSE。
   少一种就表现为"服务器明明返回了，客户端说解析失败"。

另外：JSON-RPC 规范里**通知（无 id）不返回响应**，未知方法回 `-32601`。
"""

from __future__ import annotations

import pytest

from app import mcp_system as mcp


def _spec(**kw) -> mcp.MCPServerSpec:
    base = {"name": "测试服务", "transport": "http", "url": "https://example.com/mcp"}
    base.update(kw)
    return mcp.MCPServerSpec(**base)


class TestLoopback:
    @pytest.mark.parametrize("url", ["http://localhost:8080/x", "http://127.0.0.1:8080", "http://[::1]:9000"])
    def test_loopback_recognized(self, url):
        assert mcp._is_loopback_url(url) is True

    @pytest.mark.parametrize("url", ["http://example.com", "https://example.com", "http://192.168.1.9"])
    def test_non_loopback(self, url):
        assert mcp._is_loopback_url(url) is False

    def test_unparsable_url_is_not_loopback(self):
        """解析失败要**当成不安全**（fail-closed）。"""
        assert mcp._is_loopback_url("http://[::1") is False


class TestParseSSE:
    def test_empty(self):
        assert mcp.parse_sse_payload("") is None
        assert mcp.parse_sse_payload("   ") is None

    def test_plain_json(self):
        assert mcp.parse_sse_payload('{"jsonrpc": "2.0", "id": 1}')["id"] == 1

    def test_single_sse_line(self):
        assert mcp.parse_sse_payload('event: message\ndata: {"id": 2}')["id"] == 2

    def test_multiline_takes_first_payload(self):
        text = 'data: {"id": 3}\ndata: {"id": 4}'

        assert mcp.parse_sse_payload(text)["id"] == 3

    def test_garbage_returns_none(self):
        assert mcp.parse_sse_payload("这不是 JSON，也不是 SSE") is None

    def test_non_object_json_returns_none(self):
        """数组/字符串不是合法 JSON-RPC 消息。"""
        assert mcp.parse_sse_payload("[1, 2]") is None


class TestExtractRpcResult:
    def test_non_dict(self):
        ok, result, err = mcp.extract_rpc_result("字符串")

        assert ok is False and result is None and err

    def test_error_dict(self):
        ok, _result, err = mcp.extract_rpc_result({"error": {"code": -32601, "message": "Method not found"}})

        assert ok is False
        assert "-32601" in err

    def test_error_string(self):
        ok, _result, err = mcp.extract_rpc_result({"error": "服务端炸了"})

        assert ok is False and "炸了" in err

    def test_missing_result(self):
        ok, _result, err = mcp.extract_rpc_result({"id": 1})

        assert ok is False
        assert "result" in err

    def test_success(self):
        ok, result, err = mcp.extract_rpc_result({"result": {"tools": []}})

        assert ok is True and result == {"tools": []} and err == ""


class TestServerSpec:
    def test_http_requires_https(self):
        ok, why = _spec(url="http://example.com/mcp").is_usable()

        assert ok is False
        assert "https" in why

    def test_loopback_http_allowed(self):
        ok, _why = _spec(url="http://127.0.0.1:8080/mcp").is_usable()

        assert ok is True

    def test_stdio_requires_command(self):
        ok, why = _spec(transport="stdio", command="", url="").is_usable()

        assert ok is False
        assert "command" in why

    def test_enabled_flag_does_not_affect_usability(self):
        """`enabled` 是**管理器**层的开关，`is_usable` 只判"配置够不够连"。

        两件事混在一起会让"先配好再启用"这种正常流程走不通。
        """
        ok, _why = _spec(enabled=False).is_usable()

        assert ok is True

    def test_as_dict_roundtrip(self):
        spec = _spec(headers={"Authorization": "Bearer x"}, description="说明")

        restored = mcp.MCPServerSpec.from_dict(spec.as_dict())

        assert restored.url == spec.url
        assert restored.headers == spec.headers
        assert restored.description == "说明"

    def test_from_dict_ignores_unknown_keys(self):
        """旧配置里多出来的字段不能让加载崩掉。"""
        spec = mcp.MCPServerSpec.from_dict({"name": "x", "transport": "http", "url": "https://a", "没见过": 1})

        assert spec.name == "x"


class TestCallHttpGuards:
    def test_plain_http_to_remote_refused(self):
        """🔴 即使调用方绕过 `is_usable()` 直接调 `call()`，这里也必须拦。"""
        client = mcp.MCPClient(_spec(url="http://example.com/mcp"))

        with pytest.raises(mcp._JsonRpcError, match="https"):
            client._call_http("tools/list", None)

    def test_http_error_status(self, monkeypatch):
        client = mcp.MCPClient(_spec())

        class Resp:
            status_code = 500
            text = "服务器内部错误"

        class FakeClient:
            def __init__(self, **_kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, *_a, **_kw):
                return Resp()

        import httpx

        monkeypatch.setattr(httpx, "Client", FakeClient)

        with pytest.raises(mcp._JsonRpcError, match="500"):
            client._call_http("tools/list", None)

    def test_unparsable_response(self, monkeypatch):
        client = mcp.MCPClient(_spec())

        class Resp:
            status_code = 200
            text = "这不是 JSON-RPC"

        class FakeClient:
            def __init__(self, **_kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, *_a, **_kw):
                return Resp()

        import httpx

        monkeypatch.setattr(httpx, "Client", FakeClient)

        with pytest.raises(mcp._JsonRpcError, match="解析"):
            client._call_http("tools/list", None)

    def test_connection_error_wrapped(self, monkeypatch):
        client = mcp.MCPClient(_spec())

        class FakeClient:
            def __init__(self, **_kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, *_a, **_kw):
                raise ConnectionError("拒绝连接")

        import httpx

        monkeypatch.setattr(httpx, "Client", FakeClient)

        with pytest.raises(mcp._JsonRpcError, match="HTTP 请求失败"):
            client._call_http("tools/list", None)


class TestRenderContent:
    def test_empty(self):
        assert mcp.MCPClient._render_content(None) == "（无内容）"

    def test_string_passthrough(self):
        assert mcp.MCPClient._render_content("直接文本") == "直接文本"

    def test_text_blocks_joined(self):
        content = [{"type": "text", "text": "第一段"}, {"type": "text", "text": "第二段"}]

        assert mcp.MCPClient._render_content(content) == "第一段\n第二段"

    def test_non_text_block_serialized(self):
        """非文本块（图片/资源）要序列化后截断 —— 不能直接丢掉。"""
        rendered = mcp.MCPClient._render_content([{"type": "image", "data": "x" * 2000}])

        assert "image" in rendered
        assert len(rendered) <= 600

    def test_plain_items_stringified(self):
        assert mcp.MCPClient._render_content([1, 2]) == "1\n2"


class TestCallToolGuards:
    def test_empty_tool_name(self):
        client = mcp.MCPClient(_spec())

        result = client.call_tool("")

        assert result.ok is False

    def test_wire_tool_uses_input_schema_field(self):
        """对外只认 `inputSchema`（MCP 规范字段名）—— 写成 `parameters` 别人读不到。"""
        tool = mcp.MCPToolInfo.from_wire(
            {"name": "t", "description": "说明", "inputSchema": {"type": "object"}}, server="srv"
        )

        assert tool.as_dict()["input_schema"] == {"type": "object"}
        assert tool.as_dict()["name"] == "t"

    def test_wire_tool_without_schema_defaults(self):
        tool = mcp.MCPToolInfo.from_wire({"name": "t"}, server="srv")

        assert isinstance(tool.as_dict()["input_schema"], dict)


class TestServerHandle:
    """JSON-RPC 服务端语义：通知不回响应、未知方法 -32601。"""

    def _server(self):
        return mcp.MCPServer(registry=None, name="测试", version="1.0")

    def test_notification_returns_none(self):
        """规范：**没有 id 的消息不返回响应**。"""
        assert self._server().handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    def test_unknown_method_with_id(self):
        resp = self._server().handle({"jsonrpc": "2.0", "id": 1, "method": "没这个方法"})

        assert resp["error"]["code"] == -32601

    def test_unknown_method_as_notification_is_silent(self):
        assert self._server().handle({"jsonrpc": "2.0", "method": "没这个方法"}) is None

    def test_invalid_request(self):
        resp = self._server().handle("不是字典")

        assert resp["error"]["code"] == -32600

    def test_initialize(self):
        resp = self._server().handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})

        assert resp["result"]["protocolVersion"]
        assert "capabilities" in resp["result"]

    def test_ping(self):
        resp = self._server().handle({"jsonrpc": "2.0", "id": 2, "method": "ping"})

        assert resp["id"] == 2
        assert "result" in resp


class TestManager:
    def _manager(self, tmp_path) -> mcp.MCPManager:
        return mcp.MCPManager(servers_file=tmp_path / "mcp.json")

    def test_add_and_remove(self, tmp_path):
        manager = self._manager(tmp_path)
        spec = _spec()

        manager.add_server(spec)

        assert manager.get(spec.name) is not None

        manager.remove_server(spec.name)

        assert manager.get(spec.name) is None

    def test_save_and_reload(self, tmp_path):
        manager = self._manager(tmp_path)
        spec = _spec(name="持久化服务")
        manager.add_server(spec)
        manager.save()

        fresh = self._manager(tmp_path)
        fresh.reload()

        assert fresh.get("持久化服务") is not None

    def test_set_enabled_persists(self, tmp_path):
        manager = self._manager(tmp_path)
        spec = _spec(name="开关服务")
        manager.add_server(spec)

        manager.set_enabled("开关服务", False)

        assert manager.get("开关服务").enabled is False

    def test_enabled_servers_filters(self, tmp_path):
        manager = self._manager(tmp_path)
        manager.add_server(_spec(name="开", enabled=True))
        manager.add_server(_spec(name="关", enabled=False))

        names = [s.name for s in manager.enabled_servers()]

        assert names == ["开"]

    def test_remove_unknown_returns_failed_result(self, tmp_path):
        result = self._manager(tmp_path).remove_server("不存在")

        assert result.ok is False
        assert result.detail.get("reason") == "not_found"

    def test_corrupt_config_does_not_crash(self, tmp_path):
        path = tmp_path / "mcp.json"
        path.write_text("{ 坏", encoding="utf-8")

        manager = self._manager(tmp_path)
        manager.reload()

        assert manager.all_servers() == []
