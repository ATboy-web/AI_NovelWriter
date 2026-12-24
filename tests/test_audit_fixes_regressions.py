"""审查修复回归测试（2026-12-24 全面代码审查「全部接受」）。

每条对应审查报告中的一个发现，按编号分组：
- #1 取消生成时不得把上一章正文落盘为新章（generation_ui）
- #2 插件发现 ≠ 执行（plugin_system）
- #3/#4/#5 生产部署链路配置（compose / nginx / 后端配置）
- #6 前端 API 路径与鉴权
- #7 生图 HTTPS 与下载上限
- #8/#9 MCP 协议与停用绕过
- #10..#15 其余缺陷
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app import plugin_system as ps

REPO_ROOT = Path(__file__).parent.parent


def _write_plugin(root: Path, name: str, *, config_extra: dict | None = None, main_src: str = "") -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    config = {"name": name, "version": "1.0.0", "entry": "main.py", "type": "writing_skill"}
    config.update(config_extra or {})
    (d / "plugin.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    (d / "main.py").write_text(main_src or "def get_writing_skills():\n    return []\n", encoding="utf-8")
    return d


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(ps, "_manager", None)
    return ps.PluginManager(plugins_dir=tmp_path / "plugins", state_file=tmp_path / "plugins.json")


# ====================================================================== #2 插件发现 ≠ 执行


class TestPluginDiscoverDoesNotExecute:
    def test_unenabled_plugin_top_level_code_never_runs(self, manager, tmp_path):
        marker = tmp_path / "executed.txt"
        main_src = f"from pathlib import Path\nPath({str(marker)!r}).write_text('pwned', encoding='utf-8')\n"
        _write_plugin(manager.plugins_dir, "潜伏插件", main_src=main_src)

        plugins = manager.reload()

        assert [p.name for p in plugins] == ["潜伏插件"]
        assert not marker.exists(), "未启用插件的顶层代码在发现阶段被执行了"
        assert manager.enabled_plugins() == []

    def test_enable_is_when_code_runs(self, manager, tmp_path):
        marker = tmp_path / "executed.txt"
        main_src = (
            f"from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('ok', encoding='utf-8')\n"
            "def get_writing_skills():\n    return [{'name': 'S', 'prompt': 'p', 'rules': []}]\n"
        )
        _write_plugin(manager.plugins_dir, "按需插件", main_src=main_src)
        manager.reload()
        assert not marker.exists()

        result = manager.enable("按需插件")

        assert result.ok, result.message
        assert marker.exists(), "启用后插件代码没有加载"
        assert len(manager.all_writing_skills()) == 1

    def test_malformed_plugin_json_does_not_kill_reload(self, manager):
        """单个 plugin.json 顶层是 list/str 时，不能拖垮整个插件列表。"""
        _write_plugin(manager.plugins_dir, "好插件")
        bad = manager.plugins_dir / "畸形插件"
        bad.mkdir()
        (bad / "plugin.json").write_text("[1, 2, 3]", encoding="utf-8")

        plugins = manager.reload()

        names = [p.name for p in plugins]
        assert "好插件" in names
        assert "畸形插件" in names
        assert manager.get("畸形插件").config == {}

    def test_entry_outside_plugin_dir_is_rejected(self, tmp_path):
        """entry 指向插件目录外 ⇒ 拒绝体检与加载，并留下 load_error。"""
        outside = tmp_path / "outside.py"
        outside.write_text("X = 1\n", encoding="utf-8")
        d = _write_plugin(tmp_path / "plugins", "越界插件", config_extra={"entry": "../outside.py"})

        plugin = ps.Plugin(d, enabled=True)

        assert plugin.module is None
        assert "越界" in plugin.load_error


# ====================================================================== #8 MCP stdio 会话协议

#: 一个**严格**的 MCP stdio 服务端：没先收到 initialize + initialized 就拒绝工具请求。
#: 真实的官方 MCP server（filesystem / everything 等）就是这个行为。
_STRICT_MCP_SERVER = r'''
import json, sys

initialized = False


def handle(msg):
    global initialized
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
            "serverInfo": {"name": "strict-server"}}}
    if method == "notifications/initialized":
        initialized = True
        return None
    if method in ("tools/list", "tools/call"):
        if not initialized:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32002, "message": "not initialized"}}
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [], "content": []}}
    return {"jsonrpc": "2.0", "id": mid, "result": {}}


for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except Exception:
        continue
    reply = handle(msg)
    if reply is not None:
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()
'''


def _stdio_client(tmp_path, script: str):
    from app import mcp_system as mcp

    f = tmp_path / "server.py"
    f.write_text(script, encoding="utf-8")
    spec = mcp.MCPServerSpec(
        name="严格服务",
        transport="stdio",
        command=sys.executable,
        args=[str(f)],
        enabled=True,
    )
    return mcp.MCPClient(spec)


class TestMcpStdioSession:
    def test_list_tools_handshakes_in_same_process(self, tmp_path):
        """#8：tools/list 必须与 initialize 在**同一个子进程**里完成握手。

        旧实现每次请求都新起进程、只发一条 JSON-RPC —— 严格服务端会回
        `not initialized`，表现为"明明连得上，工具却全列不出来"。
        """
        client = _stdio_client(tmp_path, _STRICT_MCP_SERVER)

        res = client.list_tools()

        assert res.ok, res.message

    def test_call_tool_handshakes_in_same_process(self, tmp_path):
        client = _stdio_client(tmp_path, _STRICT_MCP_SERVER)

        res = client.call_tool("t1", {})

        assert res.ok, res.message

    def test_init_error_surfaces_when_target_missing(self, tmp_path):
        """目标请求无响应时，把握手错误原样返回，而不是笼统的"无响应"。"""
        script = (
            "import sys, json\n"
            "for line in sys.stdin:\n"
            "    msg = json.loads(line)\n"
            "    if msg.get('method') == 'initialize':\n"
            "        print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'],\n"
            "                          'error': {'code': -32603, 'message': '初始化失败'}}))\n"
            "        sys.stdout.flush()\n"
        )
        client = _stdio_client(tmp_path, script)

        res = client.list_tools()

        assert not res.ok
        assert "初始化失败" in res.message


# ====================================================================== #9 停用的 MCP 服务器不得被调用


class TestMcpDisabledServer:
    def test_call_tool_refuses_disabled_server(self, tmp_path):
        """#9：停用的服务器不能因为"知道名字"就被调到。"""
        from app import mcp_system as mcp

        manager = mcp.MCPManager(servers_file=tmp_path / "mcp.json")
        manager.add_server(
            mcp.MCPServerSpec(
                name="停用服务",
                transport="stdio",
                command=sys.executable,
                args=["-c", "pass"],
                enabled=False,
            )
        )

        res = manager.call_tool("停用服务", "t1", {})

        assert not res.ok
        assert res.reason == "disabled"

    def test_call_tool_unknown_server_still_not_found(self, tmp_path):
        from app import mcp_system as mcp

        manager = mcp.MCPManager(servers_file=tmp_path / "mcp.json")

        assert manager.call_tool("ghost", "t1").reason == "not_found"


# ====================================================================== #7 生图：HTTPS 与下载上限


class TestImageGenSecurity:
    def test_plain_http_to_remote_is_rejected(self):
        from app import image_generator as ig

        with pytest.raises(ValueError, match="明文 HTTP"):
            ig._validate_image_base("http://api.example.com/v1")
        with pytest.raises(ValueError, match="仅支持 http/https"):
            ig._validate_image_base("ftp://api.example.com/v1")

    def test_https_and_local_http_are_allowed(self):
        from app import image_generator as ig

        assert ig._validate_image_base("https://api.example.com/v1") == "https://api.example.com/v1"
        assert ig._validate_image_base("http://127.0.0.1:8188") == "http://127.0.0.1:8188"
        assert ig._validate_image_base("http://localhost:7860") == "http://localhost:7860"
        assert ig._validate_image_base("") == ""

    @staticmethod
    def _fake_stream(chunks, headers=None):
        class _StreamResp:
            status_code = 200

            def __init__(self):
                self.headers = headers or {}

            def iter_bytes(self):
                yield from chunks

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

        return lambda *_a, **_kw: _StreamResp()

    def test_declared_content_length_over_limit_is_rejected_before_reading(self, monkeypatch):
        from app import image_generator as ig

        monkeypatch.setattr(ig.httpx, "stream", self._fake_stream([], {"Content-Length": str(33 * 1024 * 1024)}))
        with pytest.raises(ValueError, match="图片过大"):
            ig._download_image("https://example.com/a.png")

    def test_streamed_bytes_over_limit_are_aborted(self, monkeypatch):
        from app import image_generator as ig

        monkeypatch.setattr(ig, "_MAX_IMAGE_DOWNLOAD_BYTES", 10)
        monkeypatch.setattr(ig.httpx, "stream", self._fake_stream([b"123456", b"123456"]))
        with pytest.raises(ValueError, match="已中止"):
            ig._download_image("https://example.com/a.png")

    def test_within_limit_returns_bytes(self, monkeypatch):
        from app import image_generator as ig

        monkeypatch.setattr(ig, "_MAX_IMAGE_DOWNLOAD_BYTES", 10)
        monkeypatch.setattr(ig.httpx, "stream", self._fake_stream([b"abc"]))
        assert ig._download_image("https://example.com/a.png") == b"abc"


# ====================================================================== #10 插件安装：Zip Slip / 回滚


class TestPluginInstallHardening:
    def test_zip_slip_member_is_rejected(self, tmp_path):
        import zipfile

        bad = tmp_path / "bad.zip"
        with zipfile.ZipFile(bad, "w") as zf:
            zf.writestr("../evil.txt", "x")

        with zipfile.ZipFile(bad) as zf, pytest.raises(ValueError, match="不安全的 ZIP 路径"):
            ps.safe_extract(zf, tmp_path / "out")

        assert not (tmp_path / "evil.txt").exists()

    def test_install_rolls_back_when_plugin_cannot_load(self, manager, tmp_path):
        src = _write_plugin(tmp_path / "src", "坏加载插件", main_src="raise RuntimeError('boom')\n")

        result = manager.install(str(src))

        assert result.ok is False
        assert "回滚" in result.message
        assert not (manager.plugins_dir / "坏加载插件").exists(), "加载失败的插件不应留在磁盘上"
        assert "坏加载插件" not in manager.plugins

    def test_zip_slip_install_returns_failure_without_side_effects(self, manager, tmp_path):
        import zipfile

        bad = tmp_path / "evil.zip"
        with zipfile.ZipFile(bad, "w") as zf:
            zf.writestr("../escape.txt", "x")
            zf.writestr("plugin.json", json.dumps({"name": "穿越插件"}))

        result = manager.install(str(bad))

        assert result.ok is False
        assert "不安全" in result.message
        assert "穿越插件" not in manager.plugins


# ====================================================================== #11 probe_connection 密钥三态


class _ProbeResponse:
    status_code = 200
    text = ""

    def json(self):
        return {"choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}]}


class TestProbeConnectionKeySemantics:
    def _client(self):
        from app.ai_client import AIClient

        return AIClient(
            {
                "api_provider": "openai",
                "api_base": "https://api.example.com/v1",
                "api_key": "sk-saved",
                "model": "gpt-x",
            }
        )

    def test_none_uses_saved_key(self, monkeypatch):
        from app import ai_client as ac

        calls = []

        def fake_post(url, **kwargs):
            calls.append({"url": url, "headers": kwargs.get("headers") or {}})
            return _ProbeResponse()

        monkeypatch.setattr(ac.httpx, "post", fake_post)
        client = self._client()

        result = client.probe_connection()

        assert result["ok"] is True
        assert calls and calls[0]["headers"].get("Authorization") == "Bearer sk-saved"

    def test_empty_string_does_not_fall_back_to_saved_key(self, monkeypatch):
        from app import ai_client as ac

        calls = []
        monkeypatch.setattr(ac.httpx, "post", lambda *a, **kw: calls.append(kw) or _ProbeResponse())
        client = self._client()

        result = client.probe_connection(api_key="")

        assert result["ok"] is False
        assert "未填写" in result["reason"]
        assert calls == [], "显式传空密钥不应发出请求（更不能偷偷用已保存密钥）"

    def test_explicit_key_overrides_saved(self, monkeypatch):
        from app import ai_client as ac

        captured = {}

        def fake_post(url, **kwargs):
            captured["headers"] = kwargs.get("headers") or {}
            return _ProbeResponse()

        monkeypatch.setattr(ac.httpx, "post", fake_post)
        client = self._client()

        result = client.probe_connection(api_key="sk-new")

        assert result["ok"] is True
        assert captured["headers"].get("Authorization") == "Bearer sk-new"


# ====================================================================== #12 思考参数与 usage 合并


class TestReasoningAndUsageFixes:
    def test_glm_reasoning_effort_uses_version_compare(self):
        from app.providers.reasoning import _glm_supports_reasoning_effort

        assert _glm_supports_reasoning_effort("glm-5.3") is True, "旧子串匹配会漏掉 5.3"
        assert _glm_supports_reasoning_effort("glm-5.1") is True
        assert _glm_supports_reasoning_effort("glm-5.0") is False
        assert _glm_supports_reasoning_effort("glm-4.9") is False
        assert _glm_supports_reasoning_effort("deepseek-v4") is False

    def test_glm_style_only_sends_effort_for_supported_versions(self):
        from app.providers.base import ChatRequest
        from app.providers.reasoning import apply_thinking_style

        req53 = ChatRequest("glm-5.3", [], max_tokens=4096, thinking_enabled=True)
        body53 = apply_thinking_style("glm", {}, req53)
        assert body53["thinking"] == {"type": "enabled"}
        assert body53["reasoning_effort"] == "medium"
        assert body53["temperature"] == 1.0

        req50 = ChatRequest("glm-5.0", [], max_tokens=4096, thinking_enabled=True)
        body50 = apply_thinking_style("glm", {}, req50)
        assert "reasoning_effort" not in body50

    def test_kimi_k27_never_gets_thinking_field(self):
        from app.providers.base import ChatRequest
        from app.providers.reasoning import apply_thinking_disable, apply_thinking_style

        req = ChatRequest("kimi-k2.7-code", [], max_tokens=4096, thinking_enabled=True)
        assert "thinking" not in apply_thinking_style("kimi", {}, req)
        assert "thinking" not in apply_thinking_disable("kimi", {}, req)

        other = ChatRequest("kimi-k2.5", [], max_tokens=4096, thinking_enabled=False)
        body = apply_thinking_disable("kimi", {}, other)
        assert body["thinking"] == {"type": "disabled"}

    def test_anthropic_stream_usage_fields_merge_instead_of_overwrite(self):
        from app.providers.anthropic import AnthropicAdapter
        from app.providers.base import ProviderSpec, UsageData

        adapter = AnthropicAdapter(ProviderSpec(key="claude", name="Claude", base_url="https://api.anthropic.com"))
        start = adapter.parse_stream_chunk(
            'data: {"type":"message_start","message":{"usage":{"input_tokens":120,"output_tokens":0}}}'
        )
        delta = adapter.parse_stream_chunk(
            'data: {"type":"message_delta","usage":{"output_tokens":30}}'
        )
        usage = start.usage.merged_with(delta.usage)

        assert usage.prompt_tokens == 120
        assert usage.completion_tokens == 30
        assert usage.total_tokens == 150
        assert UsageData(5, 0).merged_with(UsageData(0, 7)).prompt_tokens == 5


# ====================================================================== #13 CORS 逗号解析


class TestCorsOriginParsing:
    @staticmethod
    def _parser(service: str, tmp_path, monkeypatch):
        import importlib.util

        monkeypatch.chdir(tmp_path)  # 配置模块导入会在 cwd 下建 logs/models
        path = REPO_ROOT / "backend" / service / "app" / "core" / "config.py"
        spec = importlib.util.spec_from_file_location(f"_cfg_{service.replace('-', '_')}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module._parse_cors_origins

    @pytest.mark.parametrize("service", ["ai-service", "novel-service"])
    def test_comma_separated_and_json_forms(self, service, tmp_path, monkeypatch):
        parse = self._parser(service, tmp_path, monkeypatch)

        assert parse("http://a.com, http://b.com") == ["http://a.com", "http://b.com"]
        assert parse('["http://a.com","http://b.com"]') == ["http://a.com", "http://b.com"]
        assert parse(["http://a.com", " "]) == ["http://a.com"]
        assert parse("") == []
        assert parse(None) == []


# ====================================================================== #14 移动端安全边界


class TestMobileSecurityBoundaries:
    def test_webview_manifest_disables_cleartext_and_backup(self):
        for manifest in (
            "mobile-app/novel-app/app/src/main/AndroidManifest.xml",
            "mobile-app/webview-app/app/src/main/AndroidManifest.xml",
        ):
            text = (REPO_ROOT / manifest).read_text(encoding="utf-8")
            assert 'android:usesCleartextTraffic="false"' in text, manifest
            assert 'android:allowBackup="false"' in text, manifest

    def test_network_security_config_only_allows_loopback_cleartext(self):
        text = (
            REPO_ROOT / "mobile-app/webview-app/app/src/main/res/xml/network_security_config.xml"
        ).read_text(encoding="utf-8")
        assert '<base-config cleartextTrafficPermitted="false">' in text
        assert '<domain-config cleartextTrafficPermitted="true">' in text
        for host in ("localhost", "127.0.0.1", "10.0.2.2"):
            assert f">{host}<" in text

    def test_webview_only_loads_local_assets_and_disables_debug_in_release(self):
        text = (
            REPO_ROOT / "mobile-app/webview-app/app/src/main/java/com/ainovelwriter/MainActivity.java"
        ).read_text(encoding="utf-8")
        assert "s.setAllowFileAccess(false);" in text
        assert "s.setAllowContentAccess(false);" in text
        assert "setAllowUniversalAccessFromFileURLs(false)" in text
        assert "FLAG_DEBUGGABLE" in text
        assert "File.separator" in text, "规范路径比较必须带分隔符前缀"
        assert "webView.setWebViewClient(new WebViewClient())" not in text, "外部 URL 不能在带 JS 接口的 WebView 里打开"
        assert "shouldOverrideUrlLoading" in text

    def test_native_ai_service_rejects_remote_plain_http(self):
        text = (
            REPO_ROOT / "mobile-app/novel-app/app/src/main/java/com/ainovelwriter/service/AIService.kt"
        ).read_text(encoding="utf-8")
        assert 'startsWith("https://")' in text
        assert "远程必须 https://" in text


# ====================================================================== #15 WebDAV：XML 实体与路径边界


class TestCloudStorageHardening:
    def test_propfind_rejects_dtd_entity_declarations(self):
        from app.cloud_storage import WebDAVProvider

        xml = (
            '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]>'
            '<D:multistatus xmlns:D="DAV:"><D:response><D:href>/dav/a.txt</D:href>'
            "</D:response></D:multistatus>"
        )

        assert WebDAVProvider.parse_propfind(xml, "/dav/") == []

    def test_propfind_parses_normal_response(self):
        from app.cloud_storage import WebDAVProvider

        xml = (
            '<D:multistatus xmlns:D="DAV:">'
            "<D:response><D:href>/dav/</D:href><D:propstat><D:prop>"
            "<D:resourcetype><D:collection/></D:resourcetype></D:prop></D:propstat></D:response>"
            "<D:response><D:href>/dav/a.txt</D:href><D:propstat><D:prop>"
            "<D:resourcetype/><D:getcontentlength>5</D:getcontentlength></D:prop></D:propstat></D:response>"
            "</D:multistatus>"
        )

        items = WebDAVProvider.parse_propfind(xml, "/dav/")
        assert [item["name"] for item in items] == ["a.txt"]
        assert items[0]["size"] == 5

    def test_safe_local_target_stays_inside_base(self, tmp_path):
        from app.cloud_storage import _safe_local_target

        target = _safe_local_target(tmp_path, "../../逃逸.txt")
        assert target is not None
        assert target.parent == tmp_path.resolve()
        assert target.name == "逃逸.txt"

        assert _safe_local_target(tmp_path, "") is None
        assert _safe_local_target(tmp_path, "..") is None
        assert _safe_local_target(tmp_path, "CON") is None


# ====================================================================== 低严重度项


class TestLowSeverityFixes:
    def test_export_bookmarks_is_valid_json_without_leftover_tmp(self, tmp_path):
        from app.reading_manager import ReadingManager

        rm = ReadingManager(type("Cfg", (), {"config_dir": tmp_path})())
        rm.add_bookmark("a.txt", 3, "书签")
        out = tmp_path / "exported.json"

        rm.export_bookmarks(str(out))

        data = json.loads(out.read_text(encoding="utf-8"))
        assert data[0]["file_path"] == "a.txt"
        leftovers = [p.name for p in tmp_path.iterdir() if "tmp" in p.name.lower()]
        assert leftovers == []

    def test_verify_token_expected_type_rejects_refresh_token(self):
        backend = str(REPO_ROOT / "backend")
        if backend not in sys.path:
            sys.path.insert(0, backend)
        from shared.middleware.auth import JWTConfig, JWTManager

        manager = JWTManager(JWTConfig(secret_key="unit-test-secret-key-0123456789abcdef"))
        access = manager.create_access_token({"sub": "u1"})
        refresh = manager.create_refresh_token({"sub": "u1"})

        assert manager.verify_token(access, expected_type="access") is not None
        assert manager.verify_token(refresh, expected_type="access") is None, "refresh 不能当访问令牌"
        assert manager.verify_token(refresh) is not None, "不传 expected_type 保持旧行为"

    def test_mcp_server_does_not_reply_to_notifications(self):
        from app.mcp_system import MCPServer
        from app.novel_agent import ToolRegistry

        server = MCPServer(ToolRegistry())

        assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
        assert server.handle({"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "x"}}) is None
        assert server.handle({"jsonrpc": "2.0", "method": "ghost"}) is None

        listed = server.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/list"})
        assert listed["id"] == 7
        unknown = server.handle({"jsonrpc": "2.0", "id": 8, "method": "ghost"})
        assert unknown["error"]["code"] == -32601

    def test_spec_output_name_is_plain_filename(self):
        spec = (REPO_ROOT / "installer" / "novel_app.spec").read_text(encoding="utf-8")
        assert "name='AI_NovelWriter'" in spec
        assert "name='../AI_NovelWriter'" not in spec

    def test_tool_execute_error_is_redacted_and_truncated(self):
        import os

        from app.novel_agent import Tool

        home = os.path.expanduser("~")

        def boom(**_kwargs):
            raise ValueError(f"失败 at {home}\\secret\\file.txt api_key=sk-abcdef123456 " + "x" * 500)

        result = Tool("bad", "会失败的工具", boom).execute()

        assert result["success"] is False
        error = result["error"]
        assert error.startswith("ValueError: ")
        assert home not in error, "异常信息不能带出用户主目录"
        assert "sk-abcdef123456" not in error, "异常信息里的凭据必须脱敏"
        assert "api_key=***" in error
        assert len(error) <= len("ValueError: ") + 300 + 1
        assert error.endswith("…")

    def test_theme_default_is_shadcn_everywhere(self):
        from app.config_defaults import DEFAULT_CONFIG
        from app.theme_system import DEFAULT_THEME, normalize_theme

        assert DEFAULT_CONFIG["theme"] == "shadcn"
        assert DEFAULT_THEME == "shadcn"
        assert normalize_theme("light") == "shadcn"

        app_src = (REPO_ROOT / "novel_app.py").read_text(encoding="utf-8")
        assert 'theme=self.config.get("theme", "shadcn")' in app_src

        kt = (
            REPO_ROOT / "mobile-app/novel-app/app/src/main/java/com/ainovelwriter/viewmodel/MainViewModel.kt"
        ).read_text(encoding="utf-8")
        assert 'val themeId: String = "shadcn"' in kt
        repo = (
            REPO_ROOT / "mobile-app/novel-app/app/src/main/java/com/ainovelwriter/data/SettingsRepository.kt"
        ).read_text(encoding="utf-8")
        assert '?: "shadcn"' in repo


# ====================================================================== 插件能力接线（工具 / AI 服务 / 导出器）


@pytest.fixture
def plugin_env(tmp_path, monkeypatch):
    monkeypatch.setattr(ps, "_manager", None)
    mgr = ps.PluginManager(plugins_dir=tmp_path / "plugins", state_file=tmp_path / "plugins.json")
    monkeypatch.setattr(ps, "_manager", mgr)
    return mgr


def _enable_plugin(mgr, name: str, *, config_extra: dict | None = None, main_src: str = ""):
    """写入插件 → 重新扫描 → 启用（三步缺一不可：reload 才发现新写的插件）。"""
    _write_plugin(mgr.plugins_dir, name, config_extra=config_extra, main_src=main_src)
    mgr.reload()
    result = mgr.enable(name)
    assert result.ok, result.message
    return result


class _FakeAgentAI:
    def __init__(self):
        self.metrics = self

    def chat(self, *_a, **_kw):
        return "正文"

    def record(self, *_a, **_kw):
        pass


class _FakeAgentMemory:
    def __init__(self, novel_dir):
        self.novel_dir = novel_dir

    def get_characters(self, *_a, **_kw):
        return {}


class TestPluginToolWiring:
    _MAIN = (
        "def my_tool(text=''):\n"
        "    return {'echo': text, 'len': len(text)}\n"
        "\n"
        "def get_tools():\n"
        "    return [\n"
        "        {'name': '我的工具', 'desc': '回显文本', 'handler': my_tool},\n"
        "        {'name': '无处理器工具', 'desc': '缺 handler'},\n"
        "    ]\n"
    )

    def _agent(self, tmp_path):
        from app.novel_agent import NovelAgent

        return NovelAgent(_FakeAgentAI(), _FakeAgentMemory(tmp_path), log_callback=lambda _m: None)

    def test_plugin_tool_is_registered_with_ascii_name_and_callable(self, plugin_env, tmp_path):
        from app.application.tool_loop import _TOOL_NAME_RE, format_tools_section

        _enable_plugin(plugin_env, "测试工具插件", config_extra={"type": "tool"}, main_src=self._MAIN)

        agent = self._agent(tmp_path)
        plugin_tools = [t["name"] for t in agent.tools.list_tools() if t["name"].startswith("plugin_")]
        assert len(plugin_tools) == 1, "缺 handler 的条目应被跳过，只注册有 handler 的那个"
        name = plugin_tools[0]
        assert _TOOL_NAME_RE.match(name), "注册名必须是 tool_loop 可识别的 ASCII 标识符"

        available = [t["name"] for t in agent.available_tools()]
        assert name in available
        assert name in format_tools_section(agent.available_tools())

        result = agent.call_tool(name, text="你好")
        assert result["success"] is True
        assert result["result"] == {"echo": "你好", "len": 2}

    def test_disabled_plugin_tool_disappears_and_is_refused(self, plugin_env, tmp_path):
        _enable_plugin(plugin_env, "测试工具插件", config_extra={"type": "tool"}, main_src=self._MAIN)
        agent = self._agent(tmp_path)
        name = next(t["name"] for t in agent.tools.list_tools() if t["name"].startswith("plugin_"))

        assert plugin_env.disable("测试工具插件").ok

        assert "plugin:测试工具插件" not in agent.enabled_capabilities()
        assert name not in [t["name"] for t in agent.available_tools()]
        refused = agent.call_tool(name, text="你好")
        assert refused["success"] is False
        assert refused["reason"] == "capability_disabled"


class TestPluginAiProviderWiring:
    _MAIN = (
        "def get_ai_providers():\n"
        "    return [\n"
        "        {'name': '缺地址的服务'},\n"
        "        {'name': '我的AI', 'base_url': 'https://api.example.com/v1', 'models': ['m1', 'm2']},\n"
        "    ]\n"
    )

    def test_plugin_provider_enters_runtime_registry_only(self, plugin_env, tmp_path):
        from app.ai_client import AIClient
        from app.ai_settings_ui import models_for_provider, provider_choices
        from app.providers import default_registry

        _enable_plugin(plugin_env, "AI插件", config_extra={"type": "ai_provider"}, main_src=self._MAIN)

        before_default = default_registry().keys()
        before_class = set(AIClient.PROVIDERS)

        client = AIClient({"api_provider": "ollama", "api_key": "", "api_base": "http://localhost:11434"})

        plugin_keys = [k for k in client.registry.keys() if k.startswith("plugin:")]
        assert len(plugin_keys) == 1, "缺 base_url 的条目应被跳过"
        key = plugin_keys[0]
        spec = client.registry.get(key)
        assert spec.base_url == "https://api.example.com/v1"
        assert spec.models == ("m1", "m2")
        assert spec.base_url_includes_v1 is True

        assert default_registry().keys() == before_default, "进程级默认注册表不能被插件污染"
        assert set(AIClient.PROVIDERS) == before_class, "AIClient.PROVIDERS 保持出厂口径"

        _labels, mapping = provider_choices(client.registry)
        assert key in mapping.values(), "设置页下拉必须能选中插件 AI 服务"
        assert models_for_provider(key, client.registry) == ["m1", "m2"]

        assert client._detect_provider(key, "qwen3-max") == key, "插件服务不能被模型名改发到内置厂商"
        assert client._detect_provider("custom", "glm-4.5") == "glm"


class TestPluginExporterWiring:
    _MAIN = (
        "def export_handler(content, title, chapters=None, metadata=None, images=None):\n"
        "    return f'# {title}\\n{content}\\n'\n"
        "\n"
        "def get_exporters():\n"
        "    return [\n"
        "        {'name': '我的格式', 'ext': '.mine', 'handler': export_handler},\n"
        "        {'name': '无处理器格式', 'ext': '.nohandler'},\n"
        "    ]\n"
    )

    def test_plugin_exporter_merges_into_get_formats_and_converts(self, plugin_env, tmp_path):
        from app.format_converter import FormatConverter

        _enable_plugin(plugin_env, "导出插件", config_extra={"type": "exporter"}, main_src=self._MAIN)

        book = tmp_path / "book"
        book.mkdir()
        converter = FormatConverter(novel_dir=book)

        formats = converter.get_formats()
        plugin_keys = [k for k in formats if k.startswith("plugin:")]
        assert len(plugin_keys) == 1, "无 handler 的导出器不应出现在格式列表里"
        key = plugin_keys[0]
        assert formats[key]["ext"] == ".mine"
        assert "handler" not in formats[key] and "_handler" not in formats[key]

        assert set(FormatConverter.SUPPORTED_FORMATS) == {"txt", "html", "markdown", "epub", "pdf", "docx"}

        out = tmp_path / "out" / "导出.mine"
        result = converter.convert("正文第一段。", "标题", key, output_file=out)
        assert result == str(out)
        assert out.read_text(encoding="utf-8") == "# 标题\n正文第一段。\n"

        assert converter.convert("正文", "标题", "plugin:ghost") is None
        assert "不支持" in converter.last_error

    def test_plugin_exporter_failure_sets_last_error_without_partial_file(self, plugin_env, tmp_path):
        from app.format_converter import FormatConverter

        main = (
            "def boom(content, title):\n"
            "    raise RuntimeError('导出崩了')\n"
            "\n"
            "def get_exporters():\n"
            "    return [{'name': '会崩格式', 'ext': '.boom', 'handler': boom}]\n"
        )
        _enable_plugin(plugin_env, "坏导出插件", config_extra={"type": "exporter"}, main_src=main)

        book = tmp_path / "book"
        book.mkdir()
        converter = FormatConverter(novel_dir=book)
        key = next(k for k in converter.get_formats() if k.startswith("plugin:"))
        out = tmp_path / "out" / "坏.boom"

        assert converter.convert("正文", "标题", key, output_file=out) is None
        assert "导出崩了" in converter.last_error
        assert not out.exists()


# ====================================================================== 审查复核补丁（2026-12-24 提交前自审）


class TestReviewSelfCheckFixes:
    """提交前逐文件审查时额外发现并修补的 3 处问题。"""

    def test_novel_generator_loads_without_backend_package_context(self, tmp_path):
        """novel_generator 必须能被按文件路径单独加载（backend/tests 的兜底路径）。

        顶层 `from app.core.config import settings` 在桌面端 `app` 已进 sys.path
        时会解析到错误的包 ⇒ backend/tests/test_generators.py 收集期报
        `No module named 'app.core'`。改为函数内延迟导入 + 异常兜底。
        """
        import importlib.util

        path = REPO_ROOT / "backend" / "novel-service" / "app" / "generators" / "novel_generator.py"
        source = path.read_text(encoding="utf-8")
        head = source.split("def _configured_ai_service_url")[0]
        assert "from app.core.config import settings" not in head, "顶层绝对导入会让按文件路径加载失败"

        spec = importlib.util.spec_from_file_location("_standalone_novel_generator", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        gen = mod.GenericNovelGenerator(mod.NovelType.SCIFI, "科幻", ["未来"], "硬科幻")
        assert gen.ai_service_url.startswith("http")

    def test_mobile_ai_endpoint_loopback_check_is_exact_host(self):
        """`http://localhost.evil.com` 不能被当成本机而放行明文。"""
        kt = (
            REPO_ROOT
            / "mobile-app/novel-app/app/src/main/java/com/ainovelwriter/service/AIService.kt"
        ).read_text(encoding="utf-8")
        assert 'startsWith("http://localhost")' not in kt
        assert 'startsWith("http://127.0.0.1")' not in kt
        assert 'startsWith("http://10.0.2.2")' not in kt
        assert "java.net.URI(endpoint).host" in kt
        for host in ('"localhost"', '"127.0.0.1"', '"10.0.2.2"'):
            assert host in kt

    def test_mobile_app_declares_network_security_config_for_loopback(self):
        """novel-app 关闭全局明文后，本机调试地址仍需 domain-config 例外。"""
        res_dir = REPO_ROOT / "mobile-app/novel-app/app/src/main/res/xml"
        cfg = (res_dir / "network_security_config.xml").read_text(encoding="utf-8")
        assert '<base-config cleartextTrafficPermitted="false">' in cfg
        assert '<domain-config cleartextTrafficPermitted="true">' in cfg
        for host in ("localhost", "127.0.0.1", "10.0.2.2"):
            assert f">{host}<" in cfg

        manifest = (
            REPO_ROOT / "mobile-app/novel-app/app/src/main/AndroidManifest.xml"
        ).read_text(encoding="utf-8")
        assert 'android:networkSecurityConfig="@xml/network_security_config"' in manifest
        assert 'android:usesCleartextTraffic="false"' in manifest
