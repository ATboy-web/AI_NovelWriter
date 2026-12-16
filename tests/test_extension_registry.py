"""`app/extension_registry.py`（插件 / MCP 共用的扩展层）的测试。

## 这组用例锁住什么

两套扩展（插件、MCP 服务器）此前各写一份「名 → 条目 + 启用状态 + JSON 落盘 +
名字校验」。漂移出来的都是**真缺陷**：

| 缺陷 | 后果 |
|---|---|
| 插件状态裸写 `open(..., "w")` | 写一半掉电 ⇒ `plugins.json` 截断 ⇒ 重启后所有插件"未启用" |
| MCP 名字只禁前导 `.` / `_`，`a..b` 放行 | 与插件名的安全判据不一致，解释不清"为什么这个能过" |
| 两份 `list(self._x.values())` / `if x.enabled` | 一边加了过滤另一边忘了，面板看到的和实际执行的不一样 |

所以本文件不只测共享层的纯函数，还**钉住两个管理器确实在用它**
（源码级断言：手写落盘 / 手写过滤不得回潮）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app import extension_registry as er
from app import mcp_system as mcp
from app import plugin_system as ps

sys.path.insert(0, str(Path(__file__).parent))
import _source_scan as _scan  # noqa: E402


class _Item:
    """满足 `ExtensionItem` 协议的最小条目。"""

    def __init__(self, name: str, enabled: bool = False):
        self.name = name
        self.enabled = enabled


# ============================================================ 条目协议


class TestExtensionItemProtocol:
    def test_manager_items_satisfy_the_protocol(self, tmp_path):
        """真实条目（`Plugin` / `MCPServerSpec`）都必须满足扩展条目协议。"""
        src = tmp_path / "插件甲"
        src.mkdir()
        (src / "plugin.json").write_text(json.dumps({"name": "插件甲"}), encoding="utf-8")
        (src / "main.py").write_text("def get_tools():\n    return []\n", encoding="utf-8")

        assert isinstance(ps.Plugin(src), er.ExtensionItem)
        assert isinstance(mcp.MCPServerSpec(name="示例", command="python"), er.ExtensionItem)

    def test_plain_object_is_not_an_item(self):
        assert not isinstance(object(), er.ExtensionItem)


# ============================================================ 注册表


class TestExtensionRegistry:
    def test_register_get_and_iterate_in_insertion_order(self):
        registry = er.ExtensionRegistry[_Item]()
        first, second = _Item("甲"), _Item("乙", enabled=True)

        assert registry.register(first) is False, "首次登记不算「覆盖」"
        assert registry.register(second) is False

        assert len(registry) == 2
        assert "甲" in registry and "丙" not in registry
        assert registry.get("乙") is second
        assert registry.get("丙") is None
        assert registry.names() == ["甲", "乙"]
        assert registry.all() == [first, second]
        assert list(registry) == [first, second], "遍历顺序必须与登记顺序一致（面板行序稳定）"

    def test_register_reports_replacement(self):
        registry = er.ExtensionRegistry[_Item]()
        registry.register(_Item("甲"))

        assert registry.register(_Item("甲", enabled=True)) is True, "同名再登记应报告「覆盖了」"

        assert len(registry) == 1
        assert registry.get("甲").enabled is True

    def test_enabled_filters_by_item_flag(self):
        registry = er.ExtensionRegistry[_Item]()
        registry.register(_Item("甲", enabled=True))
        registry.register(_Item("乙", enabled=False))
        registry.register(_Item("丙", enabled=True))

        assert [item.name for item in registry.enabled()] == ["甲", "丙"]
        assert registry.enabled_names() == {"甲", "丙"}

    def test_set_enabled_toggles_item_and_reports_missing(self):
        registry = er.ExtensionRegistry[_Item]()
        item = _Item("甲")
        registry.register(item)

        assert registry.set_enabled("甲", True) is item
        assert item.enabled is True
        assert registry.set_enabled("甲", False) is item
        assert item.enabled is False

        assert registry.set_enabled("不存在", True) is None

    def test_unregister_returns_removed_item_or_none(self):
        registry = er.ExtensionRegistry[_Item]()
        item = _Item("甲")
        registry.register(item)

        assert registry.unregister("甲") is item
        assert registry.unregister("甲") is None
        assert len(registry) == 0

    def test_clear_empties_registry(self):
        registry = er.ExtensionRegistry[_Item]()
        registry.register(_Item("甲"))
        registry.register(_Item("乙"))

        registry.clear()

        assert registry.all() == []
        assert registry.names() == []

    def test_shared_dict_stays_the_same_object(self):
        """传入外部 dict 时共享**同一个对象**（`PluginManager.plugins` 是公开属性）。"""
        backing: dict[str, _Item] = {}
        registry = er.ExtensionRegistry(backing)

        registry.register(_Item("甲"))
        assert backing["甲"] is registry.get("甲"), "写入必须落进外部 dict"

        backing["乙"] = _Item("乙", enabled=True)
        assert registry.get("乙") is backing["乙"], "外部直接插入也要能被注册表看到"
        assert [item.name for item in registry.enabled()] == ["乙"]

        registry.clear()
        assert backing == {}, "clear 清的就是外部那个 dict"


# ============================================================ 状态文件


class TestJsonStateFile:
    def test_missing_file_returns_default(self, tmp_path):
        store = er.JsonStateFile(tmp_path / "absent.json", label="测试")

        assert store.read(default={"ok": False}) == {"ok": False}
        assert store.read(default=None) is None

    def test_round_trip_keeps_chinese(self, tmp_path):
        store = er.JsonStateFile(tmp_path / "nested" / "state.json", label="测试")

        store.write({"enabled": ["写作插件"]})

        assert json.loads((tmp_path / "nested" / "state.json").read_text(encoding="utf-8")) == {"enabled": ["写作插件"]}
        assert "写作插件" in (tmp_path / "nested" / "state.json").read_text(encoding="utf-8")
        assert store.read() == {"enabled": ["写作插件"]}

    def test_null_content_returns_default(self, tmp_path):
        path = tmp_path / "null.json"
        path.write_text("null", encoding="utf-8")

        assert er.JsonStateFile(path).read(default={}) == {}
        assert er.JsonStateFile(path).read() is None

    def test_corrupt_file_returns_default(self, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text("{ 坏掉的", encoding="utf-8")

        assert er.JsonStateFile(path, label="测试").read(default={"enabled": []}) == {"enabled": []}

    def test_corrupt_main_falls_back_to_backup(self, tmp_path):
        """主文件坏了但 `.bak` 可用 ⇒ 用备份（与全仓 `read_json_with_backup` 同口径）。"""
        path = tmp_path / "state.json"
        path.write_text("{ 坏掉的", encoding="utf-8")
        (tmp_path / "state.json.bak").write_text('{"enabled": ["甲"]}', encoding="utf-8")

        assert er.JsonStateFile(path).read(default={}) == {"enabled": ["甲"]}

    def test_write_failure_raises_oserror(self, tmp_path, monkeypatch):
        store = er.JsonStateFile(tmp_path / "state.json")

        def boom(*_a, **_kw):
            raise OSError("磁盘满")

        monkeypatch.setattr(er, "atomic_write_json", boom)

        with pytest.raises(OSError):
            store.write({"enabled": []})


# ============================================================ 名字校验


class TestSanitizeExtensionName:
    @staticmethod
    def _alnum(name: str) -> bool:
        return name.isalnum()

    def test_accepts_and_strips(self):
        assert er.sanitize_extension_name("abc", char_ok=self._alnum) == "abc"
        assert er.sanitize_extension_name("  名称  ", char_ok=lambda _s: True) == "名称"

    @pytest.mark.parametrize("bad", [None, "", "   "])
    def test_rejects_empty(self, bad):
        assert er.sanitize_extension_name(bad, char_ok=self._alnum) is None

    def test_length_boundary(self):
        assert er.sanitize_extension_name("a" * er.MAX_EXTENSION_NAME_LENGTH, char_ok=self._alnum) is not None
        assert er.sanitize_extension_name("a" * (er.MAX_EXTENSION_NAME_LENGTH + 1), char_ok=self._alnum) is None

    @pytest.mark.parametrize("bad", ["a/b", "a\\b", "a\x00b"])
    def test_rejects_path_separators_and_nul(self, bad):
        assert er.sanitize_extension_name(bad, char_ok=lambda _s: True) is None

    @pytest.mark.parametrize("bad", [".hidden", "..", "a..b"])
    def test_rejects_dot_tricks(self, bad):
        assert er.sanitize_extension_name(bad, char_ok=lambda _s: True) is None

    def test_forbid_leading_only_applies_when_asked(self):
        assert er.sanitize_extension_name("_x", char_ok=lambda _s: True) == "_x"
        assert er.sanitize_extension_name("_x", char_ok=lambda _s: True, forbid_leading="_") is None
        assert er.sanitize_extension_name("x_", char_ok=lambda _s: True, forbid_leading="_") == "x_"

    def test_charset_is_delegated(self):
        assert er.sanitize_extension_name("a b", char_ok=self._alnum) is None
        assert er.sanitize_extension_name("a b", char_ok=lambda _s: True) == "a b"

    def test_two_extensions_now_share_the_structural_rules(self):
        """统一之后：插件名与 MCP 服务器名对 `..` / 前导点同一判据。"""
        assert ps.sanitize_plugin_name("a..b") is None
        assert mcp.sanitize_server_name("a..b") is None, "统一前 MCP 侧放行 a..b，与插件名不一致"
        assert ps.sanitize_plugin_name(".hidden") is None
        assert mcp.sanitize_server_name(".hidden") is None

    def test_each_extension_keeps_its_own_charset(self):
        """字符集**不**统一：插件允许中文标点，MCP 额外禁前导 `_`。"""
        assert ps.sanitize_plugin_name("作者·插件（改良）") == "作者·插件（改良）"
        assert mcp.sanitize_server_name("作者·插件（改良）") is None, "MCP 字符集只到 ASCII + 汉字"
        assert ps.sanitize_plugin_name("_x") == "_x"
        assert mcp.sanitize_server_name("_x") is None


# ============================================================ 两套管理器接线


def _write_plugin(root: Path, name: str) -> Path:
    plugin_dir = root / name
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.json").write_text(
        json.dumps({"name": name, "version": "1.0.0", "entry": "main.py"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (plugin_dir / "main.py").write_text('def get_tools():\n    return [{"name": "示例工具"}]\n', encoding="utf-8")
    return plugin_dir


class TestManagersUseSharedRegistry:
    def test_plugin_manager_reads_wrong_shapes_as_all_disabled(self, tmp_path):
        """状态文件被改成列表 / `enabled` 不是名单 ⇒ 全部未启用（而不是构造时崩掉）。"""
        state_file = tmp_path / "plugins.json"
        mgr = ps.PluginManager(plugins_dir=tmp_path / "plugins", state_file=state_file)
        assert mgr._load_state() == set()

        state_file.write_text('["甲"]', encoding="utf-8")
        assert mgr._load_state() == set(), "列表没有 enabled 字段，不能抛 AttributeError"

        state_file.write_text('{"enabled": "甲乙"}', encoding="utf-8")
        assert mgr._load_state() == set(), "字符串不是名单，不能拆成单字"

        state_file.write_text('{"enabled": ["甲"]}', encoding="utf-8")
        assert mgr._load_state() == {"甲"}

    def test_plugin_enable_round_trips_through_shared_state_file(self, tmp_path):
        plugins_dir = tmp_path / "plugins"
        state_file = tmp_path / "plugins.json"
        _write_plugin(plugins_dir, "甲插件")
        mgr = ps.PluginManager(plugins_dir=plugins_dir, state_file=state_file)

        result = mgr.enable("甲插件")

        assert result.ok is True
        assert mgr.get("甲插件").enabled is True
        assert json.loads(state_file.read_text(encoding="utf-8")) == {"enabled": ["甲插件"]}
        assert ps.PluginManager(plugins_dir=plugins_dir, state_file=state_file).get("甲插件").enabled is True

    def test_plugin_entries_live_in_the_shared_dict(self, tmp_path):
        """`mgr.plugins` 与注册表是同一个字典 —— 面板/测试直接写它也要生效。"""
        plugins_dir = tmp_path / "plugins"
        _write_plugin(plugins_dir, "甲插件")
        mgr = ps.PluginManager(plugins_dir=plugins_dir, state_file=tmp_path / "plugins.json")

        assert list(mgr.plugins) == ["甲插件"]
        assert mgr._registry is not None
        assert "甲插件" in mgr._registry

        outside = ps.Plugin(_write_plugin(tmp_path / "outside", "外部插件"))
        mgr.plugins["外部插件"] = outside
        assert mgr.get("外部插件") is outside

    def test_mcp_add_and_remove_go_through_shared_registry(self, tmp_path):
        servers_file = tmp_path / "mcp_servers.json"
        mgr = mcp.MCPManager(servers_file=servers_file)
        spec = mcp.MCPServerSpec(name="本地服务", command="python", enabled=False)

        added = mgr.add_server(spec)
        assert added.ok is True
        assert mgr.get("本地服务") is spec
        assert [s.name for s in mgr.all_servers()] == ["本地服务"]
        assert json.loads(servers_file.read_text(encoding="utf-8"))["servers"][0]["name"] == "本地服务"
        assert not servers_file.with_suffix(".json.tmp").exists(), "原子写不该留下临时文件"

        removed = mgr.remove_server("本地服务")
        assert removed.ok is True
        assert mgr.all_servers() == []

    def test_mcp_enabled_filter_matches_shared_registry(self, tmp_path):
        mgr = mcp.MCPManager(servers_file=tmp_path / "mcp_servers.json")
        mgr.add_server(mcp.MCPServerSpec(name="开", command="python", enabled=True))
        mgr.add_server(mcp.MCPServerSpec(name="关", command="python", enabled=False))

        assert [s.name for s in mgr.enabled_servers()] == ["开"]

    def test_both_managers_delegate_to_the_shared_layer(self):
        """源码级：手写落盘 / 手写过滤不得回潮。"""
        for rel in ("app/plugin_system.py", "app/mcp_system.py"):
            code = _scan.code_only(rel)
            assert "ExtensionRegistry(" in code, f"{rel} 没走共享注册表"
            assert "JsonStateFile(" in code, f"{rel} 没走共享状态文件"
            assert "sanitize_extension_name(" in code, f"{rel} 没走共享名字校验"
            assert "json.dump(" not in code, f"{rel} 又自己写状态文件了"
        assert "os.replace(" not in _scan.code_only("app/mcp_system.py"), "原子写统一交给 storage"


# ============================================================ 能力元数据（W9）


class _CapItem:
    """带能力元数据的扩展条目（`capability` / `default_enabled` / `requires`）。"""

    def __init__(
        self,
        name,
        enabled: bool = False,
        *,
        capability="",
        default_enabled=False,
        requires=(),
    ):
        self.name = name
        self.enabled = enabled
        self.capability = capability
        self.default_enabled = default_enabled
        self.requires = requires


class TestNormalizeRequires:
    def test_splits_string_on_common_separators(self):
        """字符串形状按中英文逗号 / 分号 / 空白切分，去重保序。"""
        assert er.normalize_requires("a, b；c\nb，d;e\ta") == ("a", "b", "c", "d", "e")

    def test_accepts_any_sequence_and_dedupes_in_order(self):
        assert er.normalize_requires(["b", "a", "b"]) == ("b", "a")
        assert er.normalize_requires(("x", "x", "y")) == ("x", "y")
        assert er.normalize_requires({"only"}) == ("only",)
        assert er.normalize_requires(frozenset({"one"})) == ("one",)

    def test_blank_items_and_non_strings_are_handled(self):
        assert er.normalize_requires("") == ()
        assert er.normalize_requires("   ") == ()
        assert er.normalize_requires(["", "  ", "x", 42]) == ("x", "42"), "空项丢弃，非字符串按 str 处理"

    @pytest.mark.parametrize("bad", [None, 42, {"a": 1}, object()])
    def test_other_shapes_become_empty_tuple(self, bad):
        assert er.normalize_requires(bad) == ()


class TestEntryMetadata:
    def test_explicit_capability_wins_and_is_stripped(self):
        assert er.entry_capability(_CapItem("甲", capability="  plugin:x  ")) == "plugin:x"

    def test_missing_or_blank_capability_falls_back_to_name(self):
        assert er.entry_capability(_CapItem("甲")) == "甲"
        assert er.entry_capability(_CapItem("甲", capability="   ")) == "甲"
        assert er.entry_capability(_Item("乙")) == "乙", "老条目（无 capability 属性）零迁移"

    def test_non_string_capability_or_name_degrades_to_empty(self):
        assert er.entry_capability(_CapItem("甲", capability=object())) == "甲"
        assert er.entry_capability(_CapItem(123, capability="")) == "", "非字符串名字不能原样返回 int"

    def test_default_enabled_only_accepts_real_bools(self):
        assert er.entry_default_enabled(_CapItem("甲", default_enabled=True)) is True
        assert er.entry_default_enabled(_CapItem("甲", default_enabled=False)) is False
        assert er.entry_default_enabled(_CapItem("甲", default_enabled="yes")) is False, "真值字符串不算声明"
        assert er.entry_default_enabled(_Item("甲")) is False

    def test_requires_goes_through_the_normalizer(self):
        assert er.entry_requires(_CapItem("甲", requires=("mcp:a",))) == ("mcp:a",)
        assert er.entry_requires(_CapItem("甲", requires="mcp:a, mcp:b")) == ("mcp:a", "mcp:b")
        assert er.entry_requires(_Item("甲")) == ()


class TestRegistryCapabilities:
    def test_enabled_capabilities_skips_disabled_and_dedupes(self):
        registry = er.ExtensionRegistry()
        registry.register(_CapItem("甲", enabled=True, capability="plugin:甲"))
        registry.register(_CapItem("乙", enabled=False, capability="plugin:乙"))
        registry.register(_CapItem("丙", enabled=True, capability="plugin:甲"))
        registry.register(_CapItem("", enabled=True, capability=""))
        assert registry.enabled_capabilities() == ["plugin:甲"]

    def test_enabled_capabilities_falls_back_to_name_for_legacy_items(self):
        registry = er.ExtensionRegistry()
        registry.register(_Item("甲", enabled=True))
        registry.register(_Item("乙", enabled=False))
        assert registry.enabled_capabilities() == ["甲"]

    def test_capability_rows_report_metadata(self):
        registry = er.ExtensionRegistry()
        registry.register(
            _CapItem("甲", enabled=True, capability="plugin:甲", default_enabled=True, requires=("mcp:a",))
        )
        registry.register(_Item("乙", enabled=False))

        assert registry.capability_rows() == [
            {
                "name": "甲",
                "capability": "plugin:甲",
                "enabled": True,
                "default_enabled": True,
                "requires": ["mcp:a"],
            },
            {"name": "乙", "capability": "乙", "enabled": False, "default_enabled": False, "requires": []},
        ]
