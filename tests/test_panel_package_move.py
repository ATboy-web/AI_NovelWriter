"""面板包搬迁（`app/panels` → `app/ui/panels`）与兼容层的守卫。

## 为什么要有这一组断言

搬迁本身是 `git mv`，风险全在两处：

1. **实现留在旧目录** —— 两层目录里长出两份实现，是最容易重新长出来的坏状态。
   所以断言 `app/panels/` 下只剩 `__init__.py`，且这个文件里**没有类、只有一个转发函数**。
2. **兼容层变成了"复制一份"** —— 若 `app/panels/__init__.py` 写成
   `from app.ui.panels import *`，`app.panels.base.BasePanel` 与
   `app.ui.panels.base.BasePanel` 会是**两个不同的类**：`isinstance` 判假，
   `registry.register()` 还会因"同一个 key 被两个类占用"直接抛错
   （`NATIVE_PANEL_MODULES` 是字符串动态导入，这类事故极难靠人眼发现）。

所以下面钉三件事：**新目录是真实实现**、**旧路径是同一对象（`is` 相等）**、
**全仓不再出现旧字面量**（除白名单里的兼容层与两条规则）。
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import _source_scan as _scan  # noqa: E402

REPO_ROOT = Path(__file__).parent.parent
NEW_DIR = REPO_ROOT / "app" / "ui" / "panels"
OLD_DIR = REPO_ROOT / "app" / "panels"

#: 允许出现旧路径字面量的文件（其余一律不许）
STALE_ALLOWED = {
    "app/panels/__init__.py",  # 兼容层本体
    "app/ui/__init__.py",  # 文档里说明"旧路径留了兼容层"
    "scripts/check_layering.py",  # 规则里新旧路径都查（防实现搬回旧目录）
    "tests/test_layering_guard.py",  # 显式覆盖旧路径的抓取用例
    "tests/test_panel_package_move.py",  # 本文件
}


class TestNewLocationIsTheRealOne:
    def test_package_file_lives_under_ui(self):
        import app.ui.panels as pkg

        assert Path(pkg.__file__).resolve() == (NEW_DIR / "__init__.py").resolve()

    def test_panel_modules_moved_to_the_new_directory(self):
        names = {p.name for p in NEW_DIR.glob("*.py")}
        assert len(names) >= 27, f"app/ui/panels 下应有 27 个模块（搬迁时清点），实际 {len(names)}"
        for expected in ("__init__.py", "base.py", "registry.py", "legacy.py", "host.py", "layout.py", "ui_kit.py"):
            assert expected in names, f"{expected} 没有跟着搬过来"

    def test_old_directory_keeps_only_the_shim(self):
        left = sorted(p.name for p in OLD_DIR.glob("*.py"))
        assert left == ["__init__.py"], f"旧目录里剩了不该有的文件：{left}"


class TestCompatLayerIsAliasNotCopy:
    def test_old_package_is_the_new_package(self):
        import app.panels as old
        import app.ui.panels as new

        assert old is new, "app.panels 必须是 app.ui.panels 本身，而不是另一份副本"

    def test_every_submodule_alias_is_the_same_object(self):
        import app.panels  # noqa: F401  # 触发兼容层登记

        for path in sorted(NEW_DIR.glob("*.py")):
            if path.stem == "__init__":
                continue
            new_mod = importlib.import_module(f"app.ui.panels.{path.stem}")
            old_mod = importlib.import_module(f"app.panels.{path.stem}")
            assert old_mod is new_mod, f"app.panels.{path.stem} 与 app.ui.panels.{path.stem} 不是同一个模块对象"

    def test_classes_from_both_paths_are_identical(self):
        from app.panels.base import BasePanel as OldBase
        from app.panels.host import PanelHost as OldHost

        from app.ui.panels.base import BasePanel as NewBase
        from app.ui.panels.host import PanelHost as NewHost

        assert OldBase is NewBase
        assert OldHost is NewHost

    def test_registry_survives_both_import_paths(self):
        """两条路径同时被用时，20 个面板仍只登记一次（不会因"重复类"抛错）。"""
        from app.ui.panels import registry

        registry.reset_registry()
        try:
            specs = registry.load_panels()
            keys = [s.key for s in specs]
            assert len(keys) == len(set(keys)) == 20, f"面板登记数异常：{keys}"
            assert registry.LOAD_FAILURES == []
        finally:
            registry.reset_registry()
            registry.load_panels()

    def test_registration_tables_point_at_the_new_path(self):
        from app.ui.panels.legacy import LEGACY_PANEL_SPECS
        from app.ui.panels.registry import NATIVE_PANEL_MODULES

        assert all(m.startswith("app.ui.panels.") for m in NATIVE_PANEL_MODULES), NATIVE_PANEL_MODULES
        assert len(NATIVE_PANEL_MODULES) >= 8
        assert all(s.module.startswith("app.ui.panels.") for s in LEGACY_PANEL_SPECS), LEGACY_PANEL_SPECS
        assert len(LEGACY_PANEL_SPECS) == 12


class TestShimOnlyForwards:
    def test_shim_has_no_class_and_a_single_helper(self):
        code = _scan.code_only("app/panels/__init__.py")
        assert "class " not in code, "兼容层里不许再长出类（实现必须在 app/ui/panels）"
        assert _scan.count_normalized(code, "def _alias_submodules") == 1

    def test_shim_re_exports_nothing_relative(self):
        """`from .xxx import` 会以旧包名再加载一份模块 —— 正是要避免的"两份对象"。"""
        code = _scan.code_only("app/panels/__init__.py")
        assert "from ." not in code, "兼容层不许用相对导入再导出（会得到第二份模块对象）"

    def test_shim_swaps_sys_modules_to_the_target(self):
        code = _scan.code_only("app/panels/__init__.py")
        assert _scan.count_normalized(code, "sys.modules[__name__] = sys.modules[_NEW_PACKAGE]") == 1
        assert _scan.count_normalized(code, 'importlib.import_module(f"{_NEW_PACKAGE}.{info.name}")') == 1


class TestNoStaleOldPathInSource:
    def test_no_python_source_still_uses_the_old_path(self):
        hits: list[str] = []
        for path in sorted(REPO_ROOT.rglob("*.py")):
            rel = path.relative_to(REPO_ROOT).as_posix()
            if "__pycache__" in rel or rel.startswith(("installer/build/", ".venv/", "node_modules/")):
                continue
            if rel in STALE_ALLOWED:
                continue
            if not (rel.startswith(("app/", "tests/", "scripts/")) or rel == "novel_app.py"):
                continue
            text = _scan.code_only(rel)
            if "app.panels" in text or "app/panels" in text:
                hits.append(rel)

        assert hits == [], f"这些文件还在用旧路径（应改成 app.ui.panels）：{hits}"

    def test_build_and_coverage_configs_point_at_the_new_path(self):
        spec = _scan.read("installer/novel_app.spec")
        assert "app.ui.panels" in spec
        assert "'app.panels" not in spec, "spec 的 hiddenimports 还挂着旧路径"

        coverage_cfg = _scan.read("pyproject.toml")
        assert '"app/ui/panels/' in coverage_cfg
        assert '"app/panels/' not in coverage_cfg, "覆盖率 omit 还写着旧路径（搬走后排除项会失效）"

    def test_coverage_omit_entries_all_exist(self):
        """omit 里的每个路径都得真实存在 —— 否则排除项失效会让覆盖率假性变化。"""
        text = _scan.read("pyproject.toml")
        start = text.index("omit = [")
        end = text.index("]", start)
        block = text[start:end]
        missing = []
        for line in block.splitlines():
            stripped = line.strip().rstrip(",")
            if stripped.startswith('"app/') and stripped.endswith('.py"'):
                rel = stripped.strip('"')
                if not (REPO_ROOT / rel).is_file():
                    missing.append(rel)
        assert missing == [], f"覆盖率 omit 里有不存在的文件：{missing}"
