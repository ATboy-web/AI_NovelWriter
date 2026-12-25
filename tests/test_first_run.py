"""首次启动引导（`app/first_run.py`）的回归测试。

重点把两类"静默失败"钉住：

1. **标记文件出问题时不该把用户锁在外面**：损坏 / 缺失 / 版本过期 ⇒ 全部当作
   "没看过引导"；
2. **标记写不进去不许抛给调用方**：目录只读 / 磁盘满 ⇒ `mark_completed` 返回
   `False`，应用照常启动。
"""

from __future__ import annotations

import inspect
import json

from app import first_run


class TestMarker:
    def test_missing_file_means_not_completed(self, tmp_path):
        assert first_run.is_completed(tmp_path / "nope.json") is False

    def test_round_trip(self, tmp_path):
        marker = tmp_path / "first_run.json"
        assert first_run.is_completed(marker) is False
        assert first_run.mark_completed(marker) is True
        assert first_run.is_completed(marker) is True

        data = json.loads(marker.read_text(encoding="utf-8"))
        assert data["version"] == first_run.MARKER_VERSION
        assert data["completed_at"]

    def test_corrupt_json_treated_as_not_completed(self, tmp_path):
        marker = tmp_path / "first_run.json"
        marker.write_text("{ 不是 JSON", encoding="utf-8")
        assert first_run.is_completed(marker) is False

    def test_non_dict_json_treated_as_not_completed(self, tmp_path):
        marker = tmp_path / "first_run.json"
        marker.write_text("[1, 2, 3]", encoding="utf-8")
        assert first_run.is_completed(marker) is False

    def test_older_marker_version_means_re_show(self, tmp_path):
        """升级后（MARKER_VERSION 变大）老用户应该再看一遍引导。"""
        marker = tmp_path / "first_run.json"
        marker.write_text(json.dumps({"version": first_run.MARKER_VERSION - 1}), encoding="utf-8")
        assert first_run.is_completed(marker) is False

    def test_newer_marker_version_still_completed(self, tmp_path):
        """回滚到旧版应用时：标记里记的是更高版本，不该反复弹引导。"""
        marker = tmp_path / "first_run.json"
        marker.write_text(json.dumps({"version": first_run.MARKER_VERSION + 5}), encoding="utf-8")
        assert first_run.is_completed(marker) is True

    def test_bad_version_value(self, tmp_path):
        marker = tmp_path / "first_run.json"
        marker.write_text(json.dumps({"version": "abc"}), encoding="utf-8")
        assert first_run.is_completed(marker) is False

    def test_mark_completed_creates_parent_dir(self, tmp_path):
        marker = tmp_path / "nested" / "dir" / "first_run.json"
        assert first_run.mark_completed(marker) is True
        assert marker.exists()

    def test_mark_completed_never_raises_on_unwritable(self, tmp_path, monkeypatch):
        """写不进去只返回 False，绝不抛（否则首次启动会直接崩）。"""
        marker = tmp_path / "first_run.json"

        from app import storage

        def boom(*_a, **_k):
            raise OSError("磁盘满")

        monkeypatch.setattr(storage, "atomic_write_json", boom)
        assert first_run.mark_completed(marker) is False

    def test_mark_completed_uses_atomic_write(self):
        """守卫：标记文件是"读回来还要用"的状态，必须走 atomic_write_json 而非裸写。"""
        src = inspect.getsource(first_run.mark_completed)
        assert "atomic_write_json" in src
        assert "open(target" not in src

    def test_reset_makes_it_show_again(self, tmp_path):
        marker = tmp_path / "first_run.json"
        first_run.mark_completed(marker)
        assert first_run.is_completed(marker) is True
        first_run.reset(marker)
        assert first_run.is_completed(marker) is False

    def test_reset_missing_file_is_noop(self, tmp_path):
        first_run.reset(tmp_path / "absent.json")  # 不抛即可

    def test_default_path_is_under_app_home(self):
        path = first_run.default_marker_path()
        assert path.name == "first_run.json"
        assert path.parent.name == ".ai_novel_writer"


class TestWelcomeContent:
    def test_steps_are_non_empty(self):
        steps = first_run.welcome_steps()
        assert len(steps) >= 3
        for s in steps:
            assert s.title and s.detail

    def test_actions_are_known(self):
        """动作名必须能被界面层的 `_on_welcome_action` 处理。"""
        valid = {"settings", "new_novel"}
        for s in first_run.welcome_steps():
            assert s.action in valid or s.action.startswith("panel:"), f"未知动作 {s.action}"

    def test_first_step_is_configure_ai(self):
        """顺序原则：先配 AI（没配什么都点不动），再新建。"""
        steps = first_run.welcome_steps()
        assert steps[0].action == "settings"
        assert steps[1].action == "new_novel"

    def test_mentions_panel_count(self):
        """文案里的面板数必须与注册表实际数量一致（防再一次"21 vs 22"）。"""
        from app.ui.panels import registry

        registry.reset_registry()
        try:
            count = len(registry.load_panels())
        finally:
            registry.reset_registry()
            registry.load_panels()
        text = first_run.welcome_text()
        assert f"{count} 个面板" in text, f"引导文案的面板数与注册表({count})不一致"

    def test_welcome_text_contains_all_titles(self):
        text = first_run.welcome_text()
        for s in first_run.welcome_steps():
            assert s.title in text


class TestEntryPointsWired:
    """引导必须真的能弹出来 —— 只有函数没有调用点 = 等于不存在。"""

    def test_run_schedules_welcome(self):
        from app.shell_ui import ShellMixin

        src = inspect.getsource(ShellMixin.run)
        assert "_maybe_show_welcome" in src
        assert "mainloop" in src

    def test_help_menu_has_welcome(self):
        from app.navigation import NavigationManager

        src = inspect.getsource(NavigationManager.create_menu)
        assert "新手引导" in src
        assert "_show_welcome" in src

    def test_manual_open_does_not_mark_completed(self):
        """主动从菜单打开（manual=True）不得写标记、也不得改坏已有状态。"""
        from app.shell_ui import ShellMixin

        src = inspect.getsource(ShellMixin._show_welcome)
        assert "manual" in src
        assert "if not manual:" in src

    def test_every_menu_action_is_handled(self):
        from app.shell_ui import ShellMixin

        src = inspect.getsource(ShellMixin._on_welcome_action)
        for s in first_run.welcome_steps():
            if s.action.startswith("panel:"):
                assert 'startswith("panel:")' in src
            else:
                assert f'action == "{s.action}"' in src, f"引导动作 {s.action} 没有对应的处理分支"

    def test_mark_completed_called_only_on_close(self):
        from app.shell_ui import ShellMixin

        src = inspect.getsource(ShellMixin._show_welcome)
        # 标记只在 _close 内写（点关闭/知道了），不能在打开时就写
        assert "mark_completed" in src
        open_pos = src.find("def _close")
        mark_pos = src.find("mark_completed")
        assert open_pos != -1 and mark_pos > open_pos
