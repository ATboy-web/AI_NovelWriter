"""`app/application/layout_store.py`（布局落盘用例）的测试。

`app/ui/panels/layout.py::save` 原先自己 `from app.storage import atomic_write_json`
（分层守卫的基线项）；搬到应用层后行为必须一字不变：
- 成功：必要时建父目录、原子写、返回 `True`；
- 失败（目标是目录 / 内容不可序列化 / 无权限）：收敛成 `False`，**不抛异常** ——
  布局保存失败绝不能中断用户的写作流程。
"""

from __future__ import annotations

import json
from pathlib import Path

from app.application.layout_store import save_layout


class TestSaveLayout:
    def test_writes_payload_and_creates_parent_dirs(self, tmp_path):
        target = tmp_path / "深层" / "目录" / "panel_layout.json"

        assert save_layout(target, {"mode": "split", "ratio": 0.4}) is True

        assert json.loads(target.read_text(encoding="utf-8")) == {"mode": "split", "ratio": 0.4}

    def test_target_is_directory_returns_false(self, tmp_path):
        assert save_layout(tmp_path, {"mode": "single"}) is False

    def test_unserializable_payload_returns_false(self, tmp_path):
        target = tmp_path / "panel_layout.json"

        assert save_layout(target, {"bad": object()}) is False
        assert not target.exists()

    def test_accepts_mapping_payload(self, tmp_path):
        """签名收 `Mapping`：`PanelLayout.to_dict()` 之外传只读映射也应可用。"""
        from types import MappingProxyType

        target = tmp_path / "panel_layout.json"

        assert save_layout(target, MappingProxyType({"mode": "single"})) is True
        assert json.loads(target.read_text(encoding="utf-8")) == {"mode": "single"}


class TestPanelLayoutSaveParity:
    def test_panel_layout_save_uses_the_use_case(self, tmp_path):
        """`app.ui.panels.layout.save` 仍产出同一份文件，失败仍返回 False。"""
        from app.ui.panels.layout import PanelLayout, save

        target = tmp_path / "layout.json"
        layout = PanelLayout(mode="split", primary="timeline", secondary="biography", ratio=0.6)

        assert save(layout, target) is True
        assert json.loads(target.read_text(encoding="utf-8"))["primary"] == "timeline"
        assert save(layout, tmp_path) is False

    def test_default_path_is_under_home(self):
        from app.ui.panels.layout import default_path

        assert default_path() == Path.home() / ".ai_novel_writer" / "panel_layout.json"
