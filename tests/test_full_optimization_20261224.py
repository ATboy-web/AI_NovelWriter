"""「除了移动端，剩下全面优化」的回归测试（2026-12-24）。

覆盖本轮为「已实现但没入口」能力补的界面/调用点，每条断言都指向
**真实调用链可达**，而不是只断言"类里有这个方法"：

| 能力 | 本轮补的入口 | 本文件对应类 |
|---|---|---|
| `ForeshadowLedger.resolve/abandon` | 新增第 22 个面板「伏笔账本」 | `TestForeshadowPanel` |
| `ReworkStore.read_version/list_versions/archive_dir/by_status` | 回炉面板：归档查看 / 目录 / 筛选 | `TestReworkPanelEntryPoints` |
| `CloudStorageManager.sync_novel` | 云端对话框「增量同步」按钮 | `TestCloudSyncEntry` |
| `ReadingManager.update_reading_progress/delete_bookmark` | 阅读器进度恢复 + 删书签 + 统一导入导出 | `TestReaderProgressAndBookmarks` |
| `MCPServer`（纯 JSON-RPC） | MCP 面板「本应用 MCP 工具自检」 | `TestMcpSelfCheckEntry` |
| `ImageGenerator.list_models` | 设置页生图模型下拉 + 拉取按钮 | `TestImageModelDropdown` |
| `SceneDetector.detect_for_volume` | 菜单「整卷名场面检测」 | `TestVolumeSceneDetection` |
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import _source_scan as _scan  # noqa: E402
import _tk_harness  # noqa: E402

REPO_ROOT = Path(__file__).parent.parent


def _code(rel: str) -> str:
    return _scan.code_only(rel)


# ====================================================================== 伏笔账本面板


class TestForeshadowPanel:
    def test_panel_is_registered_as_22nd(self):
        from app.ui.panels import registry

        registry.reset_registry()
        try:
            specs = registry.load_panels()
            keys = [s.key for s in specs]
            assert "foreshadow" in keys, "伏笔账本面板没有登记"
            assert len(keys) == len(set(keys)) == 22
            assert registry.LOAD_FAILURES == []
        finally:
            registry.reset_registry()
            registry.load_panels()

    def test_panel_is_packaged(self):
        spec = _scan.read("installer/novel_app.spec")
        assert "app.ui.panels.foreshadow_panel" in spec, "spec 的 hiddenimports 没列伏笔面板"

    def test_registry_module_lists_it(self):
        from app.ui.panels.registry import NATIVE_PANEL_MODULES

        assert "app.ui.panels.foreshadow_panel" in NATIVE_PANEL_MODULES

    def test_panel_calls_resolve_and_abandon(self):
        """核心：resolve / abandon 不得再是零生产调用。"""
        code = _code("app/ui/panels/foreshadow_panel.py")
        assert "ledger.resolve(" in code, "面板没调用账本回收"
        assert "ledger.abandon(" in code, "面板没调用账本放弃"
        assert "ledger.add(" in code, "面板没有新增伏笔的路径"

    def test_entry_rows_cover_all_statuses(self):
        from app.domain.foreshadow import ForeshadowItem
        from app.ui.panels.foreshadow_panel import STATUS_LABELS, entry_rows

        items = [
            ForeshadowItem(id="a", text="未回收的伏笔", planted_chapter=3, status="open", importance="major"),
            ForeshadowItem(
                id="b",
                text="已回收的伏笔",
                planted_chapter=2,
                resolved_chapter=9,
                status="resolved",
                importance="normal",
            ),
            ForeshadowItem(id="c", text="已放弃的伏笔", planted_chapter=5, status="abandoned", importance="minor"),
        ]
        rows = entry_rows(items)
        assert [r[0] for r in rows] == ["a", "b", "c"]
        assert rows[0][1][0] == STATUS_LABELS["open"] and rows[0][1][2] == "—"
        assert rows[1][1][2] == "第9章" and rows[1][1][3] == "普通"
        assert rows[2][1][0] == STATUS_LABELS["abandoned"] and rows[2][1][3] == "次要"
        # 长文本截断到 80 字，避免撑爆列宽
        long_item = ForeshadowItem(id="d", text="字" * 200, planted_chapter=1, status="open")
        assert len(entry_rows([long_item])[0][1][4]) == 80

    def test_entry_detail_lines_flags_dormant(self):
        from app.domain.foreshadow import ForeshadowItem
        from app.ui.panels.foreshadow_panel import entry_detail_lines

        item = ForeshadowItem(id="a", text="玉佩的来历", planted_chapter=2, status="open", tags=("道具",), note="别忘")
        lines = entry_detail_lines(item, at_chapter=40, dormant=True)
        joined = "\n".join(lines)
        assert "已悬置 38 章" in joined, "没有算出悬置章数"
        assert "沉睡阈值" in joined, "沉睡告警没有显示"
        assert "标签：道具" in joined and "备注：别忘" in joined
        assert "回收：" in joined

        resolved = ForeshadowItem(id="b", text="已兑现", planted_chapter=2, resolved_chapter=10, status="resolved")
        joined2 = "\n".join(entry_detail_lines(resolved, at_chapter=40))
        assert "不可再回收或放弃" in joined2
        assert "已悬置" not in joined2, "已结案的伏笔不该再报悬置"

    def test_validation_rules(self):
        from app.ui.panels.foreshadow_panel import ForeshadowPanel

        assert ForeshadowPanel._validate_chapter("3") is None
        assert ForeshadowPanel._validate_chapter("") is not None
        assert ForeshadowPanel._validate_chapter("abc") is not None
        assert ForeshadowPanel._validate_chapter("0") is not None
        assert ForeshadowPanel._validate_resolve_chapter("5", 3) is None
        assert ForeshadowPanel._validate_resolve_chapter("2", 3), "回收章早于埋设章必须被拦住"

    @pytest.mark.skipif(not _tk_harness.tk_available(), reason="无可用 Tk 环境")
    def test_builds_in_real_tk_and_lists_ledger(self, tmp_path):
        import tkinter as tk

        from app.application.foreshadow_ledger import ForeshadowLedger
        from app.ui.panels.foreshadow_panel import ForeshadowPanel

        novel = tmp_path / "试作"
        (novel / "memory").mkdir(parents=True)
        ledger = ForeshadowLedger(novel)
        ledger.add("玉佩的来历", 2)
        ledger.add("师父的旧伤", 4)

        class _App:
            def __init__(self):
                self.current_novel_dir = novel
                self.current_chapter = 5
                self.logs = []

            def _log(self, message):
                self.logs.append(message)

        root = _tk_harness.create_root()
        try:
            frame = tk.Frame(root)
            panel = ForeshadowPanel(_App())
            panel.build(frame)
            assert panel.is_built is True
            assert panel._items and len(panel._items) == 2
            assert len(panel._tree.get_children("")) == 2
            assert "共 2 条" in panel._count_badge.cget("text")
            # 未选中 → 两个动作按钮都应置灰
            assert str(panel._resolve_btn.cget("state")) == tk.DISABLED
            assert str(panel._abandon_btn.cget("state")) == tk.DISABLED
            # 选中未回收条目 → 按钮启用
            panel._tree.selection_set(panel._items[0].id)
            panel._on_pick()
            assert str(panel._resolve_btn.cget("state")) == tk.NORMAL
            panel.detach()
        finally:
            root.destroy()

    def test_build_without_novel_is_graceful(self):
        """未绑定作品时 build 不抛异常（空态由 `_on_refresh` 短路）。"""
        code = _code("app/ui/panels/foreshadow_panel.py")
        assert "请先新建或打开一本小说" in code


# ====================================================================== 回炉面板入口


class TestReworkPanelEntryPoints:
    def test_archive_view_and_filter_exist(self):
        code = _code("app/ui/panels/rework_panel.py")
        assert "store.list_versions(" in code, "没接入 list_versions"
        assert "store.read_version(" in code, "没接入 read_version"
        assert "store.archive_dir" in code, "没接入 archive_dir"
        assert "store.by_status(" in code, "没接入 by_status"
        assert "查看归档…" in code and "打开归档目录" in code

    def test_validate_version_rules(self):
        from app.ui.panels.rework_panel import ReworkPanel

        versions = [{"version": 1}, {"version": 2}]
        assert ReworkPanel._validate_version("2", versions) is None
        assert ReworkPanel._validate_version("", versions) is not None
        assert ReworkPanel._validate_version("x", versions) is not None
        assert ReworkPanel._validate_version("3", versions), "不存在的版本号必须被拦住"

    def test_filter_switches_to_by_status(self):
        """筛选=「全部」时走 `all()`，其余走 `by_status()`。"""
        code = _code("app/ui/panels/rework_panel.py")
        assert "store.by_status(*statuses) if statuses else store.all()" in code


# ====================================================================== 云同步入口


class TestCloudSyncEntry:
    def test_sync_button_and_action_exist(self):
        code = _code("app/toolkit_ui.py")
        assert "def do_sync()" in code
        assert "self.cloud_storage.sync_novel(" in code, "增量同步没有接到 CloudStorageManager"
        assert 'text="增量同步"' in code
        # 三个动作都走统一的后台传输包装（含日志与弹窗）
        assert code.count("self._run_cloud_transfer(") >= 3

    def test_sync_uses_distinct_log_and_dialog_text(self):
        code = _code("app/toolkit_ui.py")
        assert "增量同步成功" in code and "增量同步失败" in code

    def test_title_mentions_all_three(self):
        code = _code("app/toolkit_ui.py")
        assert 'dialog.title("云端上传 / 下载 / 增量同步")' in code


# ====================================================================== 阅读器进度与书签


class TestReaderProgressAndBookmarks:
    def test_progress_save_and_restore_wired(self):
        code = _code("app/reader_ui.py")
        assert "update_reading_progress(" in code, "没保存阅读进度"
        assert "get_reading_history()" in code, "没读取历史进度用于恢复"
        assert "def _restore_reading_progress(" in code
        assert "def _save_reading_progress(" in code
        assert "def _current_progress_percent(" in code

    def test_scroll_events_bound(self):
        code = _code("app/reader_ui.py")
        assert "_on_reader_scroll_stop" in code
        assert 'bind("<ButtonRelease-1>"' in code or 'bind("<MouseWheel>"' in code

    def test_delete_bookmark_and_manager_delegation(self):
        code = _code("app/reader_ui.py")
        assert "delete_bookmark(" in code, "删书签没有接 ReadingManager"
        assert "def _delete_bookmark(" in code
        assert 'text="删除书签"' in code
        # 导入/导出统一委托给管理类（原先自己读写 JSON，两份实现会漂移）
        assert "import_bookmarks(" in code and "export_bookmarks(" in code

    def test_load_book_restores_position(self):
        code = _code("app/reader_ui.py")
        assert "if not position:" in code
        assert "_restore_reading_progress(file_path)" in code

    def test_progress_percent_is_clamped_and_total_guard(self):
        """`_current_progress_percent` 必须有除零/越界保护。"""
        code = _code("app/reader_ui.py")
        assert "if total_lines <= 0:" in code, "没有总行数 <= 0 的保护（会 ZeroDivisionError）"
        assert "min(100," in code, "百分比没有上限夹紧"
        assert "get_reading_history()" in code
        # 恢复时同样夹在 0–100，防历史里被写进越界值
        block = code[code.index("def _restore_reading_progress") : code.index("def _import_book")]
        assert "min(100," in block and "max(0," in block


# ====================================================================== MCP 自检入口


class TestMcpSelfCheckEntry:
    def test_self_check_button_creates_server(self):
        code = _code("app/ui/panels/mcp_panel.py")
        assert "from app.mcp_system import MCPServer" in code
        assert "MCPServer(" in code
        assert '"initialize"' in code and '"tools/list"' in code
        assert "本应用 MCP 工具自检" in code

    def test_self_check_uses_host_agent_tools(self):
        code = _code("app/ui/panels/mcp_panel.py")
        assert '"tools"' in code and '"agent"' in code


# ====================================================================== 生图模型下拉


class TestImageModelDropdown:
    # 拆分批次 2：设置对话框已平移到 `app/settings_dialog_ui.py`
    def test_settings_page_uses_combobox_and_probe(self):
        src = (REPO_ROOT / "app" / "settings_dialog_ui.py").read_text(encoding="utf-8")
        assert "img_model_combo" in src and "ttk.Combobox" in src
        assert "gen.list_models()" in src, "拉取模型列表没有接 ImageGenerator"
        assert "拉取模型列表" in src

    def test_save_writes_combobox_variable(self):
        src = (REPO_ROOT / "app" / "settings_dialog_ui.py").read_text(encoding="utf-8")
        assert 'self.config.set("img_model", img_model_var.get().strip())' in src
        assert "img_model_entry" not in src, "旧 Entry 的引用应已全部移除（否则保存时 NameError）"

    def test_probe_does_not_mutate_config(self):
        """拉取模型只探测，不得把未保存的界面值写进 config。"""
        code = _code("app/settings_dialog_ui.py")
        block = code[code.index("def refresh_image_models") : code.index('text="拉取模型列表"')]
        assert "config.set(" not in block, "探测过程改了配置（取消设置会留下脏值）"
        assert "_ProbeConfig" in block, "没有用只读配置代理做探测"


# ====================================================================== 整卷名场面


class TestVolumeSceneDetection:
    def test_menu_entry_exists(self):
        code = _code("app/navigation.py")
        assert "整卷名场面检测" in code
        assert "self.app._detect_volume_scenes" in code

    def test_method_calls_detect_for_volume_with_volume_size(self):
        code = _code("app/toolkit_ui.py")
        assert "def _detect_volume_scenes(" in code
        assert "SceneDetector.detect_for_volume(" in code
        assert "volume_size=size" in code

    def test_detect_for_volume_honours_volume_size(self):
        from app.scene_detector import SceneDetector

        text = "两军大战，剑光冲天而起，众人震撼。"
        scenes = SceneDetector.detect_for_volume([text, text], 0, volume_size=50)
        assert scenes and scenes[0]["chapter"] == 1
        scenes2 = SceneDetector.detect_for_volume([text, text], 1, volume_size=50)
        assert scenes2 and scenes2[0]["chapter"] == 51, "卷内章号没有按 volume_size 换算"
        # 非法值回退默认 100
        scenes3 = SceneDetector.detect_for_volume([text], 1, volume_size=0)
        assert scenes3[0]["chapter"] == 101

    def test_scene_prompt_helpers_are_pure(self):
        from app.scene_detector import build_scene_prompt_text, scene_prompt_filename

        scene = {
            "type": "battle",
            "text": "两人在城下大战",
            "prompt": "two warriors, epic battle",
            "aspect_ratio": "16:9",
            "size": "1024x576",
            "shot_type": "long shot",
            "composition": "rule of thirds",
            "style": "dramatic",
            "characters": ["甲", "乙"],
        }
        body = build_scene_prompt_text(scene, 7)
        assert "章节: 第7章" in body and "类型: 战斗场面" in body
        assert "人物: 甲, 乙" in body and "AI提示词:\ntwo warriors, epic battle" in body
        assert scene_prompt_filename(scene, 7, 2) == "ch0007_battle_2_prompt.txt"

    def test_single_chapter_prompt_writer_reuses_helpers(self):
        """单章与整卷同一份拼装/命名，不能两份实现漂移。"""
        code = _code("app/toolkit_ui.py")
        assert code.count("build_scene_prompt_text(") >= 2
        assert code.count("scene_prompt_filename(") >= 2
        assert "scene_type_cn" not in code, "旧的内联字典应已移除（唯一来源在 scene_detector）"


# ====================================================================== onefile 临时目录清理


class TestRuntimeCleanup:
    """`app/runtime_cleanup.py`：只删陈旧 `_MEI*`，宁可漏不可误删。"""

    def _make(self, root: Path, name: str, age_hours: float) -> Path:
        import os
        import time

        d = root / name
        d.mkdir()
        (d / "stale.txt").write_text("x", encoding="utf-8")
        t = time.time() - age_hours * 3600
        os.utime(d, (t, t))
        return d

    def test_removes_only_stale_mei_directories(self, tmp_path):
        from app.runtime_cleanup import cleanup_stale_mei_dirs

        old = self._make(tmp_path, "_MEI123456", 48)
        fresh = self._make(tmp_path, "_MEI999999", 1)
        other = self._make(tmp_path, "not_mei_dir", 48)

        removed = cleanup_stale_mei_dirs(tmp_path, min_age_hours=24)

        assert [Path(p).name for p in removed] == ["_MEI123456"]
        assert not old.exists()
        assert fresh.exists(), "龄期内的目录可能属于另一个正在运行的实例，不能删"
        assert other.exists(), "非 _MEI 前缀一律不动"
        assert (fresh / "stale.txt").exists()

    def test_protected_and_own_dir_are_skipped(self, tmp_path):
        from app.runtime_cleanup import cleanup_stale_mei_dirs

        guarded = self._make(tmp_path, "_MEI000001", 48)
        removed = cleanup_stale_mei_dirs(tmp_path, min_age_hours=24, protected=[guarded])
        assert removed == [] and guarded.exists()

    def test_own_meipass_is_never_removed(self, tmp_path, monkeypatch):
        from app import runtime_cleanup

        own = self._make(tmp_path, "_MEI555555", 48)
        monkeypatch.setattr(runtime_cleanup.sys, "_MEIPASS", str(own), raising=False)
        monkeypatch.setattr(runtime_cleanup, "self_mei_dir", lambda: own.resolve())

        removed = runtime_cleanup.cleanup_stale_mei_dirs(tmp_path, min_age_hours=0)
        assert removed == [] and own.exists(), "删掉自己的解包目录 = 运行中崩掉"

    def test_rmtree_failure_is_silent(self, tmp_path, monkeypatch):
        from app import runtime_cleanup

        target = self._make(tmp_path, "_MEI777777", 48)

        def _boom(_path):
            raise PermissionError("被占用")

        monkeypatch.setattr(runtime_cleanup.shutil, "rmtree", _boom)
        removed = runtime_cleanup.cleanup_stale_mei_dirs(tmp_path, min_age_hours=0)
        assert removed == [] and target.exists()

    def test_skips_symlinks_and_non_directories(self, tmp_path):
        from app.runtime_cleanup import cleanup_stale_mei_dirs

        plain = tmp_path / "_MEI_file"
        plain.write_text("i am a file", encoding="utf-8")
        removed = cleanup_stale_mei_dirs(tmp_path, min_age_hours=0)
        assert removed == [] and plain.exists()

    def test_missing_root_is_graceful(self, tmp_path):
        from app.runtime_cleanup import cleanup_stale_mei_dirs

        assert cleanup_stale_mei_dirs(tmp_path / "no-such-dir") == []

    def test_bad_min_age_is_tolerated(self, tmp_path):
        from app.runtime_cleanup import cleanup_stale_mei_dirs

        d = self._make(tmp_path, "_MEI111111", 48)
        removed = cleanup_stale_mei_dirs(tmp_path, min_age_hours="oops")  # type: ignore[arg-type]
        assert [Path(p).name for p in removed] == ["_MEI111111"] and not d.exists()

    def test_frozen_start_only_runs_when_frozen(self, monkeypatch):
        from app import runtime_cleanup

        monkeypatch.delattr(runtime_cleanup.sys, "frozen", raising=False)
        assert runtime_cleanup.cleanup_for_frozen_start() == []

        called = {"n": 0}

        def _fake():
            called["n"] += 1
            return ["x"]

        monkeypatch.setattr(runtime_cleanup.sys, "frozen", True, raising=False)
        monkeypatch.setattr(runtime_cleanup, "cleanup_stale_mei_dirs", _fake)
        assert runtime_cleanup.cleanup_for_frozen_start() == ["x"]
        assert called["n"] == 1

    def test_frozen_start_swallows_errors(self, monkeypatch):
        from app import runtime_cleanup

        monkeypatch.setattr(runtime_cleanup.sys, "frozen", True, raising=False)

        def _boom(*_a, **_k):
            raise RuntimeError("清理炸了")

        monkeypatch.setattr(runtime_cleanup, "cleanup_stale_mei_dirs", _boom)
        assert runtime_cleanup.cleanup_for_frozen_start() == []

    def test_entrypoint_hook_is_installed_in_main(self):
        code = _code("novel_app.py")
        assert "cleanup_for_frozen_start()" in code
        assert 'if __name__ == "__main__":' in code


# ====================================================================== 生产 compose 密钥强制


class TestProdComposeRequiredVars:
    """`docker-compose.prod.yml` 的密钥类变量必须 `:?` 强制，不能 `:-` 静默回落。"""

    REQUIRED = ("JWT_SECRET", "DB_PASSWORD", "API_KEYS", "REDIS_PASSWORD", "GRAFANA_PASSWORD")

    def _text(self) -> str:
        return (REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")

    def test_secret_vars_use_required_syntax(self):
        text = self._text()
        for var in self.REQUIRED:
            assert f"${{{var}:?" in text, f"{var} 必须用 :? 强制（否则生产会静默用空值启动）"
            assert f"${{{var}:-" not in text, f"{var} 不得保留 :- 默认值"

    @pytest.mark.parametrize("var", REQUIRED)
    def test_all_occurrences_are_strict(self, var):
        text = self._text()
        hits = [line.strip() for line in text.splitlines() if f"${{{var}" in line]
        assert hits, f"{var} 应在 compose 中出现"
        assert all(":?" in h for h in hits), f"{var} 有地方仍是非强制写法：{hits}"

    def test_non_secret_toggles_keep_defaults(self):
        text = self._text()
        assert "${ENABLE_AUTH:-true}" in text
        assert "${CORS_ORIGINS:-" in text


# ====================================================================== 主窗口快捷键


class TestMainWindowShortcuts:
    """快捷键 8 条：每条都得指向真实存在的处理器。"""

    EXPECTED = (
        ("<Control-s>", "_save_chapter"),
        ("<Control-n>", "_new_novel"),
        ("<Control-o>", "_open_novel"),
        ("<Control-e>", "_show_settings"),
        ("<F11>", "_open_fullscreen_writer"),
        ("<F1>", "_show_help"),
        ("<Control-q>", "_on_close"),
        ("<F5>", "_refresh_active_panel"),
    )

    def test_all_bindings_present_and_targets_exist(self):
        from novel_app import NovelWriterApp

        code = _code("novel_app.py")
        for seq, handler in self.EXPECTED:
            assert f'bind("{seq}", lambda e: self.{handler}())' in code, f"{seq} 未绑定到 {handler}"
            assert hasattr(NovelWriterApp, handler), f"{seq} 指向的 {handler} 不存在（快捷键会静默失效）"

    def test_f5_refresh_falls_back_without_panel_host(self):
        from app.toolkit_ui import ToolkitUIMixin

        class _Stub:
            panel_host = None

            def __init__(self):
                self.refreshed = 0

            def _refresh_toolkit(self):
                self.refreshed += 1

        stub = _Stub()
        ToolkitUIMixin._refresh_active_panel(stub)
        assert stub.refreshed == 1

    def test_f5_refresh_prefers_panel_host(self):
        from app.toolkit_ui import ToolkitUIMixin

        class _Host:
            def __init__(self):
                self.refreshed = 0

            def refresh(self):
                self.refreshed += 1

        host = _Host()

        class _Stub:
            panel_host = host

            def _refresh_toolkit(self):  # pragma: no cover - 不应被走到
                raise AssertionError("有面板宿主时应只刷面板")

        ToolkitUIMixin._refresh_active_panel(_Stub())
        assert host.refreshed == 1


# ====================================================================== nginx 死路由清理


class TestNginxProdConf:
    """`nginx/nginx.prod.conf` 不得保留指向后端不存在路由的 location。

    背景：原配置有 `location /api/novel/auth/login`（限流 zone=login、
    代理到 `novel_service/api/v1/auth/login`），但后端**没有**该端点
    （S5 声明：全仓无 /login /token，鉴权走静态 API_KEYS）。
    这种"配置里有、后端没有"的转发不会报错，只会把请求顺利变成 404，
    且让「登录接口已限流」的假象留在运维配置里 —— 这类静默失真必须被锁住。
    """

    @staticmethod
    def _effective_lines() -> list[str]:
        """剥离 `#` 注释行，只留生效配置行。"""
        text = (REPO_ROOT / "nginx" / "nginx.prod.conf").read_text(encoding="utf-8")
        return [ln for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]

    def test_no_login_location_left(self):
        lines = self._effective_lines()
        joined = "\n".join(lines)
        assert "location /api/novel/auth/login" not in joined, "死路由占位不应留在生效配置里"
        assert "/api/v1/auth/login" not in joined, "proxy_pass 仍指向后端不存在的登录端点"

    def test_no_orphan_limit_req_zone(self):
        """没有 `limit_req zone=X` 引用的 zone 定义不得留在配置里。"""
        lines = self._effective_lines()
        defined = {m.group(1) for ln in lines if (m := re.search(r"limit_req_zone\s+\S+\s+zone=([A-Za-z0-9_]+):", ln))}
        used = {m.group(1) for ln in lines if (m := re.search(r"limit_req\s+zone=([A-Za-z0-9_]+)", ln))}
        assert defined, "配置里应至少有一个 zone 定义"
        assert defined == used, f"zone 定义与引用不一致：定义={defined} 引用={used}"
