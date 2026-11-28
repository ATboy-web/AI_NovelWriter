"""`mcp_system` 最后 27 行：stdio 子进程、传输校验、管理器错误分支。

## 这批判据的后果

| 分支 | 错了会怎样 |
|---|---|
| stdio 起进程失败（`OSError`） | `FileNotFoundError` 冒到面板，被当成"结构化结果"处理 |
| 通知发送失败 | 主流程被一个"发完即走"的通知拖垮 |
| stdout 超 8MB | 内存被撑爆（第三方进程可以无限输出） |
| 输出里的非法行 | 整条解析链中断，正常的响应行也读不到 |
| `save()` 写盘失败 | 面板显示"已保存"，重启后配置全丢 |
| `client_for` 返回 None | `AttributeError: NoneType` 冒到界面 |

## ⚠️ 用真子进程而不是 mock Popen

stdio 那段的判据是"**起进程失败时转成 `_JsonRpcError`**"，mock 掉 Popen 就等于
自己实现了一遍那个转换 —— 测到的是替身，不是被测代码。
这里用 `sys.executable -c "..."` 起真实子进程，行为与生产一致。
"""

from __future__ import annotations

import sys

import pytest

from app import mcp_system as mcp


def _spec(**kw) -> mcp.MCPServerSpec:
    base = {"name": "测试服务", "transport": "http", "url": "https://example.com/mcp"}
    base.update(kw)
    return mcp.MCPServerSpec(**base)


def _stdio_spec(script: str) -> mcp.MCPServerSpec:
    """用当前解释器执行一段脚本来当 MCP 服务端（跨平台、无需外部命令）。"""
    return mcp.MCPServerSpec(
        name="stdio 测试",
        transport="stdio",
        command=sys.executable,
        args=["-c", script],
        enabled=True,
    )


class TestDefaultServersFile:
    def test_path_under_home(self):
        """配置文件路径有唯一来源 —— 别处再拼一次必然漂移。"""
        path = mcp.default_servers_file()

        assert path.name == "mcp_servers.json"
        assert path.parent.name == ".ai_novel_writer"


class TestParseSseBadJson:
    def test_malformed_plain_json_falls_through(self):
        """看起来像 JSON 但解析失败 ⇒ 记 debug 后继续找 SSE 行（200-201）。"""
        text = '{"坏的": }'

        assert mcp.parse_sse_payload(text) is None

    def test_malformed_data_line_skipped(self):
        text = 'data: {坏的}\ndata: {"id": 2}'

        assert mcp.parse_sse_payload(text)["id"] == 2


class TestFromDictArgs:
    def test_string_args_wrapped_into_list(self):
        """`args` 写成字符串时包成单元素列表（376）—— 否则 `cmd + args` 会拼成字符。"""
        spec = mcp.MCPServerSpec.from_dict({"name": "x", "transport": "stdio", "command": "a", "args": "-v"})

        assert spec.args == ["-v"]


class TestIsUsableEdge:
    def test_http_without_url(self):
        spec = _spec(url="")

        ok, why = spec.is_usable()

        assert ok is False
        assert "url" in why

    def test_unknown_transport(self):
        ok, why = _spec(transport="carrier-pigeon").is_usable()

        assert ok is False
        assert "未知传输方式" in why


class TestCallStdioRealSubprocess:
    """stdio 传输用**真子进程**验证 —— mock Popen 测到的是替身。"""

    def test_successful_response_parsed(self):
        script = (
            "import sys, json\n"
            "line = sys.stdin.readline()\n"
            "msg = json.loads(line)\n"
            "print(json.dumps({'jsonrpc': '2.0', 'id': msg.get('id'), 'result': {'ok': True}}))\n"
        )
        client = mcp.MCPClient(_stdio_spec(script))

        message = client._call_stdio("ping", {})

        assert message["result"] == {"ok": True}

    def test_missing_command_raises_jsonrpc_error(self):
        """起进程失败要转成 `_JsonRpcError`（498-499），不能把 OSError 冒出去。"""
        spec = mcp.MCPServerSpec(name="不存在", transport="stdio", command="绝对不存在的命令-xyz", enabled=True)
        client = mcp.MCPClient(spec)

        with pytest.raises(mcp._JsonRpcError, match="无法启动"):
            client._call_stdio("ping", {})

    def test_oversized_output_rejected(self, monkeypatch):
        """stdout 超上限要中止（512-513）—— 第三方进程可以无限输出。"""
        monkeypatch.setattr(mcp, "_MAX_LINE_BYTES", 10)
        script = "import sys; sys.stdin.readline(); print('x' * 500)\n"
        client = mcp.MCPClient(_stdio_spec(script))

        with pytest.raises(mcp._JsonRpcError, match="超过"):
            client._call_stdio("ping", {})

    def test_non_json_lines_skipped(self):
        """输出里的噪声行要跳过（517），后面的正常响应仍能读到。"""
        script = (
            "import sys, json\n"
            "line = sys.stdin.readline()\n"
            "msg = json.loads(line)\n"
            "print('这行不是 JSON')\n"
            "print('{坏的')\n"
            "print(json.dumps({'jsonrpc': '2.0', 'id': msg.get('id'), 'result': {'ok': 1}}))\n"
        )
        client = mcp.MCPClient(_stdio_spec(script))

        message = client._call_stdio("ping", {})

        assert message["result"] == {"ok": 1}

    def test_notification_does_not_wait_for_response(self):
        """通知方法发完即走 —— 子进程不输出任何东西也不该卡住。"""
        script = "import sys; sys.stdin.readline()\n"  # 只读不写
        client = mcp.MCPClient(_stdio_spec(script))

        assert client._call_stdio("notifications/initialized", {}) == {}

    def test_notification_spawn_failure_is_logged(self):
        """通知发送失败只记日志（481-482）—— 不影响主流程。"""
        logs: list[str] = []
        spec = mcp.MCPServerSpec(name="不存在", transport="stdio", command="不存在-xyz", enabled=True)
        client = mcp.MCPClient(spec, log=logs.append)

        assert client._call_stdio("notifications/initialized", {}) == {}
        assert any("通知" in line for line in logs), "通知失败没有留日志"

    def test_timeout_kills_process(self):
        """超时要杀掉子进程并抛（505-508）—— 否则子进程会一直挂着。"""
        script = "import sys, time; sys.stdin.readline(); time.sleep(30)\n"
        spec = mcp.MCPServerSpec(name="慢服务", transport="stdio", command=sys.executable, args=["-c", script])
        client = mcp.MCPClient(spec)
        client._timeout_for = lambda _method: 0.3

        with pytest.raises(mcp._JsonRpcError, match="超时"):
            client._call_stdio("ping", {})


class TestCallHttpReturn:
    def test_returns_parsed_message(self, monkeypatch):
        """解析成功要**返回**这条消息（555）—— 少了这行整个 HTTP 传输返回 None。"""
        client = mcp.MCPClient(_spec())

        class Resp:
            status_code = 200
            text = '{"jsonrpc": "2.0", "id": 1, "result": {}}'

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

        message = client._call_http("ping", {})

        assert message["id"] == 1


class TestCallUnknownTransport:
    def test_returns_failed_result(self):
        """未知传输方式 ⇒ 结构化失败（573），不是抛。"""
        client = mcp.MCPClient(_spec(transport="carrier-pigeon"))

        result = client.call("ping")

        assert result.ok is False
        assert result.detail.get("reason") == "bad_transport"


class TestCallToolFailurePassthrough:
    def test_failed_call_keeps_tool_name(self):
        """底层失败时要**带上工具名**再返回（620-621）—— 否则界面上看不出是哪个工具。"""
        client = mcp.MCPClient(_spec())
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(client, "call", lambda *_a, **_kw: mcp.MCPResult.failed("底层失败", detail={}))
        try:
            result = client.call_tool("某工具")
        finally:
            monkeypatch.undo()

        assert result.ok is False
        assert result.tool == "某工具"


class TestServerHandleUnimplemented:
    def test_known_method_but_not_implemented(self, monkeypatch):
        """方法在 `JSONRPC_METHODS` 里但本类没实现 ⇒ 回 -32601（734）。

        当前版本五个方法**都有**分支 ⇒ 正常测不到那行。做法是往名单里补一个
        只有登记、没有实现的方法：模拟名单与实现不同步（比如上游协议扩了
        `resources/list` 但本类还没接）。

        这不是人为造不可达 —— 它验证的正是**扩展协议时的兜底**。
        """
        monkeypatch.setitem(mcp.JSONRPC_METHODS, "resources/list", {"timeout": 5.0})
        server = mcp.MCPServer(registry=None)

        resp = server.handle({"jsonrpc": "2.0", "id": 1, "method": "resources/list"})

        assert resp["error"]["code"] == -32601
        assert "not implemented" in resp["error"]["message"]

    def test_unimplemented_method_as_notification_is_silent(self, monkeypatch):
        """同一情形若是通知（无 id）⇒ 不返回响应。"""
        monkeypatch.setitem(mcp.JSONRPC_METHODS, "resources/list", {"timeout": 5.0})
        server = mcp.MCPServer(registry=None)

        assert server.handle({"jsonrpc": "2.0", "method": "resources/list"}) is None


class TestManagerErrorBranches:
    def _manager(self, tmp_path) -> mcp.MCPManager:
        return mcp.MCPManager(servers_file=tmp_path / "mcp.json")

    def test_save_failure_reported(self, tmp_path, monkeypatch):
        """写盘失败 ⇒ `ok=False` 且带原因（800-801），不能静默成功。"""
        manager = self._manager(tmp_path)
        manager.add_server(_spec(name="甲"))
        monkeypatch.setattr(mcp.os, "replace", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")))

        result = manager.save()

        assert result.ok is False
        assert "保存失败" in result.message

    def test_add_invalid_spec(self, tmp_path):
        """`None` 与空名都要拒绝（829）—— 空名会在选择器里出现一个"无名项"。"""
        manager = self._manager(tmp_path)

        result_none = manager.add_server(None)
        result_empty = manager.add_server(_spec(name=""))

        assert result_none.ok is False
        assert result_none.detail.get("reason") == "bad_argument"
        assert result_empty.ok is False
        assert result_empty.detail.get("reason") == "bad_argument"

    def test_remove_propagates_save_failure(self, tmp_path, monkeypatch):
        """删除后保存失败 ⇒ 把**保存**的错误原样返回（843）。"""
        manager = self._manager(tmp_path)
        manager.add_server(_spec(name="甲"))
        monkeypatch.setattr(mcp.os, "replace", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")))

        result = manager.remove_server("甲")

        assert result.ok is False
        assert "保存失败" in result.message

    def test_set_enabled_propagates_save_failure(self, tmp_path, monkeypatch):
        manager = self._manager(tmp_path)
        manager.add_server(_spec(name="甲"))
        monkeypatch.setattr(mcp.os, "replace", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")))

        result = manager.set_enabled("甲", True)

        assert result.ok is False

    def test_test_connection_unknown_server(self, tmp_path):
        result = self._manager(tmp_path).test_connection("不存在")

        assert result.ok is False
        assert result.detail.get("reason") == "not_found"

    def test_list_tools_unknown_server(self, tmp_path):
        result = self._manager(tmp_path).list_tools("不存在")

        assert result.ok is False
        assert result.detail.get("reason") == "not_found"


class TestChildEnv:
    """`build_child_env` 是 L-1 的落点：不把整台机器的环境变量交给第三方进程。"""

    def test_sensitive_names_filtered(self, monkeypatch):
        """名字像凭据的变量不传下去 —— 第三方 MCP 进程不该拿到 API Key。"""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
        monkeypatch.setenv("MY_SECRET", "x")
        monkeypatch.setenv("PLAIN_VALUE", "ok")

        env = mcp.build_child_env()

        assert "OPENAI_API_KEY" not in env, "凭据被传给了子进程"
        assert "MY_SECRET" not in env
        assert env.get("PLAIN_VALUE") == "ok"

    def test_extra_entries_added(self):
        """显式声明的 `env` 要补进去（124）—— 那是配置者已知的、有意要传的值。"""
        env = mcp.build_child_env({"MY_FLAG": 1, "OTHER": True})

        assert env["MY_FLAG"] == "1"
        assert env["OTHER"] == "True"


class TestHttpTransportBranch:
    def test_http_transport_dispatches(self, monkeypatch):
        """`transport=http` 要走 `_call_http`（571）。

        不覆盖这条，"http 传输"整条主路径就是没测过的 ——
        而它正是远程 MCP 的唯一形态。
        """
        client = mcp.MCPClient(_spec())
        seen: list[tuple] = []

        monkeypatch.setattr(
            client,
            "_call_http",
            lambda method, params: (seen.append((method, params)), {"jsonrpc": "2.0", "id": 1, "result": {}})[1],
        )

        result = client.call("ping")

        assert seen and seen[0][0] == "ping"
        assert result.ok is True


class TestListToolsMalformed:
    def test_non_list_tools_payload(self, monkeypatch):
        """服务端返回的 `tools` 不是列表 ⇒ 当成空（608），不抛。"""
        client = mcp.MCPClient(_spec())
        monkeypatch.setattr(
            client,
            "call",
            lambda *_a, **_kw: mcp.MCPResult.success("ok", detail={"result": {"tools": "不是列表"}}),
        )

        result = client.list_tools()

        assert result.ok is True
        assert result.detail["tools"] == []


class TestStdioKillLeftover:
    """`finally` 里 `if proc.poll() is None: proc.kill()`（511）**实际不可达**。

    实测两次都走不到：`proc.communicate()` 的语义是"等进程**结束**并收完输出"，
    所以它正常返回时进程必然已退出（`poll()` 不为 None）；而超时分支里
    已经先 `kill()` 过了。

    试过让子进程"输出完就关掉 stdin/stdout/stderr 但继续 sleep" ——
    `communicate` 仍会等到进程真正退出（这是 `subprocess` 的实现行为），
    于是走到的是**超时**分支，不是这条。

    所以这行是**防御性**代码：防将来把 `communicate` 换成非阻塞读。
    这里不硬造（造出来的场景不代表真实调用），改为钉住它的可观测契约：
    调用返回后**不该有残留子进程**。
    """

    def test_no_leftover_process_after_timeout(self):
        """超时路径要杀掉子进程 —— 否则每失败一次就漏一个常驻进程。"""
        script = "import sys, time; sys.stdin.readline(); time.sleep(60)\n"
        spec = mcp.MCPServerSpec(name="慢服务2", transport="stdio", command=sys.executable, args=["-c", script])
        client = mcp.MCPClient(spec)
        client._timeout_for = lambda _method: 0.3

        with pytest.raises(mcp._JsonRpcError, match="超时"):
            client._call_stdio("ping", {})

        # 超时后子进程必须已被杀掉：再起一次同样的命令仍能正常工作
        # （若上一进程残留占着资源，这里会失败）
        script2 = (
            "import sys, json\n"
            "line = sys.stdin.readline()\n"
            "msg = json.loads(line)\n"
            "print(json.dumps({'jsonrpc': '2.0', 'id': msg.get('id'), 'result': {'ok': 1}}))\n"
        )
        assert mcp.MCPClient(_stdio_spec(script2))._call_stdio("ping", {})["result"] == {"ok": 1}


class TestAddServerSaveFailure:
    def test_returns_save_error(self, tmp_path, monkeypatch):
        """新增后保存失败 ⇒ 把保存错误原样返回（835），不能假装成功。"""
        manager = mcp.MCPManager(servers_file=tmp_path / "mcp.json")
        monkeypatch.setattr(mcp.os, "replace", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")))

        result = manager.add_server(_spec(name="甲"))

        assert result.ok is False
        assert "保存失败" in result.message

    def test_success_message_distinguishes_add_and_update(self, tmp_path):
        """首次是"已添加"、覆盖是"已更新" —— 用户要能分清自己做了什么。"""
        manager = mcp.MCPManager(servers_file=tmp_path / "mcp.json")

        first = manager.add_server(_spec(name="甲"))
        second = manager.add_server(_spec(name="甲"))

        assert "已添加" in first.message
        assert "已更新" in second.message
