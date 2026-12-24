"""`plugin_system` 最后 23 行：体检降噪、安装拒绝路径、卸载越界守卫。

## 这个模块的定位（写用例前必须先记住）

`audit_plugin` 是**告知机制，不是安全边界** —— 插件代码仍以应用同等权限运行。
所以这里要守的不是"能不能拦住恶意代码"，而是：

| 判据 | 错了会怎样 |
|---|---|
| `open` 只在**调用位置**才算高危 | 插件读个配置文件就被标成 high，用户学会忽略告警 |
| 安装失败要收敛成 `PluginResult` | 任何一种异常冒出去，面板按钮就崩了 |
| ZIP 损坏要明确说"已损坏" | 报成"下载失败"会让人重试下载（无用） |
| 装完**不自动启用** | 用户没看到风险提示就被启用 |
| 加载失败要回滚目录 | 目录里躺着一个永远启不起来的插件 |
| 卸载只允许删插件根目录内 | 配置被改成 `..` 就能删上层目录 |

## ⚠️ 按实测行为写

`PluginManager(plugins_dir=..., state_file=...)` 两个参数都可注入 —— 这是它
可测的前提。不注入就会动真实用户目录（`~/.ai_novel_writer/plugins`）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import plugin_system as ps

GOOD_ENTRY = """\
import json


def register():
    return {"name": "demo"}
"""

#: `open` 作为**值**被引用但不调用 —— 应当被降噪。
#:
#: ❗ 必须让 `open` 真的出现在 `hit_names` 里（`OPENER = open` 产生
#: `ast.Name(id="open")`）。只是"没用 open"的文件根本不会进 dangerous，
#: 降噪分支（284）走不到，用例会假绿 —— 这一点实测踩过。
OPEN_NOT_CALLED = """\
OPENER = open


def read(path):
    return OPENER
"""

#: 真正调用 `open(...)` —— 应当保留 high
OPEN_CALLED = """\
def read_all(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()
"""

DANGEROUS_BOTH = """\
import socket
import subprocess


def boom():
    subprocess.run(["ls"])
    return socket.socket()
"""


@pytest.fixture
def manager(tmp_path, monkeypatch) -> ps.PluginManager:
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    return ps.PluginManager(
        plugins_dir=tmp_path / "plugins",
        state_file=tmp_path / "plugins_state.json",
    )


def _make_plugin(root: Path, name: str = "demo", entry: str = GOOD_ENTRY, **manifest) -> Path:
    directory = root / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "main.py").write_text(entry, encoding="utf-8")
    (directory / "plugin.json").write_text(
        json.dumps({"name": name, "version": "1.0", "entry": "main.py", **manifest}, ensure_ascii=False),
        encoding="utf-8",
    )
    return directory


class TestAuditOpenDowngrade:
    """`open` 的降噪（284）—— 这条是"告警可信度"的关键。

    插件读配置用 `open` 极常见。不降噪的话每个插件都是 high，
    用户会很快学会无视告警 —— 那比不告警更糟。
    """

    def test_open_without_call_is_dropped(self, tmp_path):
        entry = tmp_path / "main.py"
        entry.write_text(OPEN_NOT_CALLED, encoding="utf-8")

        audit = ps.audit_plugin(entry)

        assert not any(symbol == "open" for symbol, _why in audit.dangerous), (
            "只在属性位置出现 open 就被标高危（噪声会让告警失去意义）"
        )

    def test_open_with_call_is_kept(self, tmp_path):
        entry = tmp_path / "main.py"
        entry.write_text(OPEN_CALLED, encoding="utf-8")

        audit = ps.audit_plugin(entry)

        assert any(symbol == "open" for symbol, _why in audit.dangerous), "真正调用了 open 却没报"


class TestAuditBothCategories:
    def test_bare_import_detected(self, tmp_path):
        """裸 `import socket` 不产生属性访问节点 —— 只看属性会漏报（注释记着实测漏报过）。"""
        entry = tmp_path / "main.py"
        entry.write_text(DANGEROUS_BOTH, encoding="utf-8")

        audit = ps.audit_plugin(entry)

        symbols = {symbol for symbol, _why in audit.dangerous}
        assert "socket" in symbols or "socket.socket" in symbols, "裸 import socket 没有被识别"
        assert "subprocess.run" in symbols or "subprocess" in symbols, "subprocess 没有被识别"

    def test_risk_level_high_for_dangerous(self, tmp_path):
        entry = tmp_path / "main.py"
        entry.write_text(DANGEROUS_BOTH, encoding="utf-8")

        assert ps.audit_plugin(entry).risk_level == "high"

    def test_clean_plugin_is_safe(self, tmp_path):
        entry = tmp_path / "main.py"
        entry.write_text(GOOD_ENTRY, encoding="utf-8")

        assert ps.audit_plugin(entry).risk_level != "high"


class TestLoadConfig:
    def test_missing_plugin_json_returns_empty(self, tmp_path):
        """插件目录里没有 `plugin.json` ⇒ 返回空 dict（377），不抛。

        这决定了 Plugin 能否"先建对象、再看 config" —— 抛的话列表页就画不出来。
        """
        empty_dir = tmp_path / "空插件目录"
        empty_dir.mkdir()

        plugin = ps.Plugin(empty_dir, enabled=False)

        assert plugin.config == {}, f"缺 plugin.json 时 config 不是空 dict：{plugin.config}"


class TestLoadModuleSpecFailure:
    def test_unusable_spec_sets_load_error(self, tmp_path, monkeypatch):
        """`spec_from_file_location` 返回 None ⇒ 记 `load_error` 并返回（395-396）。

        不记的话面板只能显示"加载失败"而说不出原因，用户无法自查。
        """
        plugin_dir = _make_plugin(tmp_path / "src")

        monkeypatch.setattr(ps.importlib.util, "spec_from_file_location", lambda *_a, **_kw: None)

        plugin = ps.Plugin(plugin_dir, enabled=False)
        plugin.ensure_loaded()

        assert plugin.module is None
        assert plugin.load_error, "加载失败但 load_error 是空的"


class TestReloadBranches:
    def test_missing_dir_returns_empty(self, manager, tmp_path):
        """插件根目录不存在 ⇒ 返空列表（519）—— 首次启动就是这个状态。"""
        manager.plugins_dir = tmp_path / "根本没有这个目录"

        assert manager.reload() == []

    def test_files_in_dir_skipped(self, manager):
        """根目录里的散落文件要跳过（522）—— 只认目录。"""
        manager.plugins_dir.mkdir(parents=True, exist_ok=True)
        (manager.plugins_dir / "readme.txt").write_text("x", encoding="utf-8")
        _make_plugin(manager.plugins_dir, "真的插件")

        plugins = manager.reload()

        assert [p.name for p in plugins] == ["真的插件"]


class TestAllPlugins:
    def test_returns_list(self, manager):
        _make_plugin(manager.plugins_dir)
        manager.reload()

        plugins = manager.all_plugins()

        assert isinstance(plugins, list)
        assert len(plugins) == 1


class TestWritingSkillsAndLibraries:
    def test_non_dict_skill_skipped(self, manager, monkeypatch):
        """插件返回的写作技能不是 dict ⇒ 跳过（575）。

        不跳过的话 `dict(skill)` 会抛，整批技能都读不出来。

        ❗ 遍历的是 `enabled_plugins()`（未启用的插件不贡献技能）——
        patch `all_plugins` 不会生效，用例会假绿。
        """
        plugin = type(
            "P",
            (),
            {"name": "x", "get_writing_skills": staticmethod(lambda: ["不是字典", {"name": "好的"}])},
        )()
        monkeypatch.setattr(manager, "enabled_plugins", lambda: [plugin])

        skills = manager.all_writing_skills()

        assert [s["name"] for s in skills] == ["好的"]
        assert skills[0]["plugin"] == "x", "技能没有带来源插件名（面板无法显示出处）"

    def test_non_dict_library_skipped(self, manager, monkeypatch):
        """插件返回的素材库不是 dict ⇒ 跳过（587）。"""
        plugin = type("P", (), {"name": "x", "get_library": staticmethod(lambda: "不是字典")})()
        monkeypatch.setattr(manager, "enabled_plugins", lambda: [plugin])

        assert manager.all_libraries() == {}


class TestInstallDispatch:
    def test_http_source_goes_to_url_installer(self, manager, monkeypatch):
        """`http(s)` 来源走下载安装（632）。"""
        called: list[str] = []
        monkeypatch.setattr(manager, "_install_from_url", lambda url: (called.append(url), ps.PluginResult(True))[1])

        manager.install("https://example.com/plugin.zip")

        assert called == ["https://example.com/plugin.zip"]

    def test_unexpected_exception_wrapped(self, manager, monkeypatch):
        """任何未预期异常都要收敛成 `PluginResult`（641-642）。

        冒出去的话面板按钮直接崩 —— 而安装失败是**常态**（来源打错、网盘挂了）。
        """

        def boom(_source):
            raise RuntimeError("谁也没想到的错误")

        monkeypatch.setattr(manager, "_install_from_directory", boom)

        result = manager.install("./某个目录")

        assert result.ok is False
        assert "安装失败" in result.message
        assert "RuntimeError" in result.message, "错误类型没写进 message，排查时看不出是哪类问题"

    def test_unsupported_scheme_rejected(self, manager):
        """`file://` / `ftp://` 一律拒绝 —— 前者绕过"用户显式提供 URL"的前提。"""
        result = manager.install("file:///etc/passwd")

        assert result.ok is False
        assert "协议" in result.message


class TestDownloadLoop:
    def test_empty_chunk_breaks(self, tmp_path, monkeypatch):
        """`read()` 返回空即结束（682）—— 不 break 就是死循环。

        这条在真网络里每次都会走到（EOF 就是空 chunk），属于热路径。
        """
        dest = tmp_path / "out.bin"

        class FakeResponse:
            headers: dict = {}

            def __init__(self):
                self._chunks = [b"abc", b"", "不该被读到".encode()]

            def read(self, _size):
                return self._chunks.pop(0)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr("urllib.request.urlopen", lambda *_a, **_kw: FakeResponse())

        ps.PluginManager._download_to("https://example.com/p.zip", dest)

        assert dest.read_bytes() == b"abc", "空 chunk 之后仍在继续读"

    def test_declared_size_rejected(self, tmp_path, monkeypatch):
        dest = tmp_path / "out.bin"

        class FakeResponse:
            headers = {"Content-Length": str(10**12)}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr("urllib.request.urlopen", lambda *_a, **_kw: FakeResponse())

        with pytest.raises(ValueError, match="过大"):
            ps.PluginManager._download_to("https://example.com/p.zip", dest)


class TestInstallFromZip:
    def test_bad_zip_reported(self, manager, tmp_path):
        """ZIP 损坏 ⇒ 明确说"已损坏"（701-702）。

        报成"下载失败"会让用户去重试下载（无用），而实际是文件本身坏了。
        """
        broken = tmp_path / "broken.zip"
        broken.write_bytes("not a zip at all".encode())

        result = manager._install_from_zip(broken)

        assert result.ok is False
        assert "损坏" in result.message or "有效" in result.message

    def test_missing_zip_reported(self, manager, tmp_path):
        result = manager._install_from_zip(tmp_path / "没有这个.zip")

        assert result.ok is False

    def test_bad_zipfile_from_zipfile_open(self, manager, tmp_path, monkeypatch):
        """`is_zipfile` 通过但 `ZipFile` 抛 `BadZipFile` ⇒ 明确说已损坏（701-702）。

        正常路径下 `is_zipfile` 已经把坏文件挡住了，所以这条是**竞态兜底**：
        判断与打开之间文件被替换/截断（下载工具还在写、杀毒软件动了它）。
        用 patch 精确复现那个窗口。
        """
        candidate = tmp_path / "race.zip"
        candidate.write_bytes(b"PK\x03\x04")  # 有 ZIP 魔数，但内容不完整

        monkeypatch.setattr(ps.zipfile, "is_zipfile", lambda _p: True)
        monkeypatch.setattr(
            ps.zipfile, "ZipFile", lambda *_a, **_kw: (_ for _ in ()).throw(ps.zipfile.BadZipFile("截断"))
        )

        result = manager._install_from_zip(candidate)

        assert result.ok is False
        assert "损坏" in result.message, f"没有明确说是损坏：{result.message}"

    def test_zip_without_manifest_reported(self, manager, tmp_path):
        """ZIP 能解但里面没有 `plugin.json` ⇒ 报"未找到有效插件"。"""
        import zipfile as zf

        archive = tmp_path / "empty.zip"
        with zf.ZipFile(str(archive), "w") as handle:
            handle.writestr("readme.txt", "没有插件清单")

        result = manager._install_from_zip(archive)

        assert result.ok is False
        assert "未找到" in result.message

    def test_valid_zip_installs(self, manager, tmp_path):
        """完整 ZIP 能装成（对照组）—— 守卫不能把正常路径也拦掉。"""
        import zipfile as zf

        archive = tmp_path / "good.zip"
        with zf.ZipFile(str(archive), "w") as handle:
            handle.writestr(
                "plugin.json",
                json.dumps({"name": "压缩包插件", "version": "1.0", "entry": "main.py"}, ensure_ascii=False),
            )
            handle.writestr("main.py", GOOD_ENTRY)

        result = manager._install_from_zip(archive)

        assert result.ok is True, f"正常 ZIP 装不上：{result.message}"
        assert "压缩包插件" in manager.plugins


class TestInstallFromDirectoryGuard:
    def test_resolve_oserror_only_debugged(self, manager, monkeypatch):
        """路径解析失败只记 debug（721-722）—— 继续尝试安装，由后续步骤报错。"""
        logs: list[str] = []
        monkeypatch.setattr(ps.logger, "debug", logs.append)
        source = _make_plugin(manager.plugins_dir.parent / "src", "来自外部的插件")

        real_resolve = Path.resolve

        def boom(self, *a, **kw):
            if "plugins" in str(self):
                raise OSError("路径不可解析")
            return real_resolve(self, *a, **kw)

        monkeypatch.setattr(Path, "resolve", boom)

        manager._install_from_directory(source)

        assert any("OSError" in str(line) or "路径" in str(line) for line in logs)


class TestInstallIntoStore:
    def test_copytree_failure_reported(self, manager, monkeypatch):
        """复制失败 ⇒ 明确报错（750-751），不留半成品目录。"""
        source = _make_plugin(manager.plugins_dir.parent / "src", "复制会失败的插件")
        monkeypatch.setattr(ps.shutil, "copytree", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")))

        result = manager._install_into_store(source)

        assert result.ok is False
        assert "复制插件失败" in result.message

    def test_high_risk_appends_audit_summary(self, manager):
        """高危插件的提示里要带**体检摘要**（762）—— 只说"有风险"用户无法判断。

        注意：装完**不自动启用**（这条是 M 系列事故的修复），
        所以这里只验提示文案与 enabled 状态。
        """
        source = _make_plugin(manager.plugins_dir.parent / "src", "高危插件", entry=DANGEROUS_BOTH)

        result = manager._install_into_store(source)

        assert result.ok is True
        assert "静态体检" in result.security_warning, "高危插件没有附体检摘要"
        assert manager.plugins["高危插件"].enabled is False, "装完自动启用了"

    def test_duplicate_name_refused(self, manager):
        source = _make_plugin(manager.plugins_dir.parent / "src", "重复插件")
        manager._install_into_store(source)

        result = manager._install_into_store(source)

        assert result.ok is False
        assert "已存在" in result.message

    def test_never_removes_existing_dir(self, manager):
        """🔴 M-9：目录已存在时**绝不** rmtree（那会删掉另一个插件）。"""
        source = _make_plugin(manager.plugins_dir.parent / "src", "占位插件")
        existing = manager.plugins_dir / "占位插件"
        existing.mkdir(parents=True, exist_ok=True)
        (existing / "别人的文件.txt").write_text("不要删我", encoding="utf-8")

        result = manager._install_into_store(source)

        assert result.ok is False
        assert (existing / "别人的文件.txt").exists(), "既有目录被删了（M-9 事故重演）"


class TestFindPluginDir:
    def test_direct_hit(self, tmp_path):
        """根层就有 `plugin.json` ⇒ 直接返回根（788）。

        `_make_plugin` 会建子目录，所以这里手工在根层铺文件。
        """
        (tmp_path / "plugin.json").write_text('{"name": "直连"}', encoding="utf-8")

        found = ps.PluginManager._find_plugin_dir(tmp_path)

        assert found == tmp_path

    def test_single_nested_layer(self, tmp_path):
        """GitHub 归档会多包一层目录（788 行直连命中后，这里测嵌套）。"""
        _make_plugin(tmp_path, "release")

        found = ps.PluginManager._find_plugin_dir(tmp_path)

        assert found is not None
        assert (found / "plugin.json").exists()

    def test_nothing_found(self, tmp_path):
        (tmp_path / "空目录").mkdir()

        assert ps.PluginManager._find_plugin_dir(tmp_path) is None


class TestUninstallGuards:
    def test_unknown_plugin(self, manager):
        assert manager.uninstall("不存在").ok is False

    def test_path_check_oserror_reported(self, manager, monkeypatch):
        """路径校验抛 OSError ⇒ 明确拒绝（805-806），不能当成"可以删"。"""
        source = _make_plugin(manager.plugins_dir.parent / "src", "删不掉")
        manager._install_into_store(source)

        def boom(self, *a, **kw):
            raise OSError("路径不可解析")

        monkeypatch.setattr(Path, "resolve", boom)

        result = manager.uninstall("删不掉")

        assert result.ok is False
        assert "路径校验失败" in result.message

    def test_outside_path_refused(self, manager):
        """配置被改成根目录之外 ⇒ 拒绝删除。"""
        source = _make_plugin(manager.plugins_dir.parent / "src", "越界插件")
        manager._install_into_store(source)
        # `plugin_dir` 是普通属性，但直接指向根目录更贴近"配置被改坏"的现实
        manager.plugins["越界插件"].plugin_dir = Path("/")

        result = manager.uninstall("越界插件")

        assert result.ok is False
        assert "拒绝删除" in result.message
