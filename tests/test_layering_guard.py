"""分层守卫（`scripts/check_layering.py`）的测试。

## 守的是什么

`docs/ARCHITECTURE_BOUNDARY.md` 的"单向依赖"此前只是文档：preflight 只查**循环**
（hard cycle），而"领域层 import 面板""面板直接调 AI"这类**反向依赖可以没有环**。
实测 domain/ports/application 当前零违规 —— 这个事实值得用检查钉住，
否则下一个 PR 会悄悄破坏，而且破坏后不报错、只是"改面板就得重测领域"。

## 两种用例缺一不可

- **正向**：真实仓库 `scan()` 出来没有"基线之外"的违规；
- **反证**：造一棵合成目录树，塞进必然违规的 import，断言检查器**能抓到**
  （否则判据写错也会一直"通过"）。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import check_layering as cl  # noqa: E402


class TestRealRepository:
    def test_no_new_violations(self):
        """2026-12-15 起基线已清空（0 条）：出现任何跨层依赖都该红。"""
        violations = cl.scan()
        known, new = cl.split_new(violations, cl.load_baseline())

        assert not new, "出现新的跨层依赖：\n" + "\n".join(f"  {v['path']}:{v['line']} → {v['module']}" for v in new)

    def test_baseline_is_empty(self):
        """历史存量已清零；基线必须保持 0 条（阻止"悄悄记账"式回退）。"""
        assert cl.load_baseline() == set(), (
            "分层基线不应再有豁免；若确需新增，先评审并同步本测试（目前只减不增 ⇒ 已减到 0）"
        )

    def test_baseline_has_no_stale_entries(self):
        """基线里过期的条目要及时删 —— 否则基线会变成"永远不清"的垃圾桶。"""
        known, _ = cl.split_new(cl.scan(), cl.load_baseline())
        stale = cl.load_baseline() - {(v["path"], v["module"]) for v in known}

        assert not stale, "基线里有已不存在的条目：" + "; ".join(f"{p}::{m}" for p, m in stale)

    def test_core_layers_are_actually_clean(self):
        """domain / ports / application 必须**零**违规（这条不给基线豁免）。"""
        clean_rules = {cl.RULES[0].name, cl.RULES[1].name}
        offenders = [v for v in cl.scan() if v["rule"] in clean_rules]

        assert not offenders, offenders


def _write(root: Path, relative: str, source: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


class TestDetectsViolations:
    def test_domain_importing_panels_is_caught(self, tmp_path):
        _write(tmp_path, "app/domain/rules.py", "from app.ui.panels.base import PanelBase\n")

        assert cl.scan(tmp_path), "领域层 import 面板没有被抓到"

    def test_domain_relative_import_is_caught(self, tmp_path):
        """`from ..panels import x` 是相对导入 —— 解析错了就会静默漏报。"""
        _write(tmp_path, "app/domain/rules.py", "from ..panels import base  # noqa: F401\n")

        found = cl.scan(tmp_path)
        assert found and found[0]["module"] == "app.panels", found

    def test_domain_relative_import_of_the_new_panel_path_is_caught(self, tmp_path):
        """搬迁后的新路径同样要抓到：`from ..ui.panels import base` 解析成 `app.ui.panels`。"""
        _write(tmp_path, "app/domain/rules.py", "from ..ui.panels import base  # noqa: F401\n")

        found = cl.scan(tmp_path)
        assert found and found[0]["module"] == "app.ui.panels", found

    def test_legacy_panel_path_is_still_policed(self, tmp_path):
        """兼容层 `app/panels` 仍受同一条规则约束 —— 防止有人把实现搬回旧目录。"""
        _write(tmp_path, "app/panels/rework.py", "from app.ai_client import AIClient\n")

        assert cl.scan(tmp_path), "旧面板路径下的越界依赖没有被抓到"

    def test_application_importing_tkinter_is_caught(self, tmp_path):
        _write(tmp_path, "app/application/stage.py", "import tkinter as tk\n")

        assert cl.scan(tmp_path)

    def test_panel_calling_ai_client_is_caught(self, tmp_path):
        """面板直接调 AI 是最该拦的一类（本轮基线的第一优先清理项）。"""
        _write(tmp_path, "app/ui/panels/rework.py", "from app.ai_client import AIClient\n")

        assert cl.scan(tmp_path)

    def test_clean_tree_has_no_violations(self, tmp_path):
        _write(tmp_path, "app/domain/rules.py", "from app.ports.path_probe import Probe\n")
        _write(tmp_path, "app/ui/panels/ui.py", "import tkinter as tk\n")

        assert cl.scan(tmp_path) == []

    def test_prefix_similarity_is_not_a_match(self, tmp_path):
        """`app.ui.panels_v2` 不是 `app.ui.panels` —— 前缀匹配必须按模块边界。"""
        _write(tmp_path, "app/domain/rules.py", "from app.ui.panels_v2 import thing\n")

        assert cl.scan(tmp_path) == []


class TestBaselineSemantics:
    def test_baseline_entry_suppresses(self, tmp_path):
        _write(tmp_path, "app/ui/panels/x.py", "from app.storage import read_json\n")
        violations = cl.scan(tmp_path)
        baseline = {(v["path"], v["module"]) for v in violations}

        known, new = cl.split_new(violations, baseline)

        assert len(known) == 1 and new == []

    def test_entry_outside_baseline_fails(self, tmp_path):
        _write(tmp_path, "app/ui/panels/x.py", "from app.storage import read_json\n")

        _known, new = cl.split_new(cl.scan(tmp_path), set())

        assert new, "基线为空时任何违规都应算新增"

    def test_baseline_file_parsing(self, tmp_path):
        path = tmp_path / "baseline.txt"
        path.write_text("# 注释\napp/ui/panels/x.py::app.storage\n\n", encoding="utf-8")

        assert cl.load_baseline(path) == {("app/ui/panels/x.py", "app.storage")}

    def test_main_passes_on_real_repository(self):
        """真实仓库的存量都在基线内 ⇒ CLI 退出码 0（preflight 直接调它）。"""
        assert cl.main([]) == 0

    def test_main_fails_when_new_violation_appears(self, monkeypatch):
        """反证：出现基线之外的一条 ⇒ 退出码 1，否则 preflight 那一步等于摆设。"""
        fake = [{"rule": "探针", "path": "app/ui/panels/x.py", "line": 1, "module": "app.ui.panels.base"}]
        monkeypatch.setattr(cl, "scan", lambda root=cl.REPO_ROOT: fake)
        monkeypatch.setattr(cl, "load_baseline", lambda path=cl.BASELINE: set())

        assert cl.main([]) == 1
