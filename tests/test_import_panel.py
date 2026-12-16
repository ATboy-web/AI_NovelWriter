"""旧书导入面板（`app/ui/panels/import_panel.py`）测试。

分两层（与 `test_skill_library_panel.py` 同一约定）：

- **纯函数层**：表格行 / 详情文本 / 状态与冲突文案，脱离 Tk 单测；
- **面板层**：真实 Tk 构建 + 假宿主（真 `MemoryManager` + 假 AI）走完
  「选文件 → 抽取 → 批准 / 拒绝」，验证面板只是用例对象的壳：
  批准才写库、冲突必须显式选新 / 旧、拒绝绝不碰库。
"""

from __future__ import annotations

import json
import sys
import tkinter as tk
from pathlib import Path

import _tk_harness
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.application.import_book import (  # noqa: E402
    DECISION_NEW,
    DECISION_OLD,
    ImportBook,
    item_counts,
    load_receipt,
)
from app.memory_manager import MemoryManager  # noqa: E402
from app.ui.panels import import_panel as ip  # noqa: E402

REPO_ROOT = Path(__file__).parent.parent


# ====================================================================== 夹具 / 辅助


class _FakeAI:
    """按队列吐回复的假 AI（与 `test_import_book` 同形，独立一份避免跨测试依赖）。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    def chat(self, messages, system="", **kwargs):
        self.calls.append({"messages": messages, "system": system, "kwargs": kwargs})
        if not self.replies:
            raise AssertionError("测试假 AI 的回复队列空了 —— 调用次数超出预期")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


class _SyncRunner:
    """同步替身：不另起线程，直接执行并回调（让流程可确定性断言）。"""

    def __init__(self):
        self.calls = 0

    def submit(self, work, *args, on_success=None, on_error=None, on_finally=None, **_kwargs):
        self.calls += 1
        try:
            result = work(*args)
        except Exception as exc:  # noqa: BLE001 - 与 BackgroundRunner 的 on_error 同义
            if on_error:
                on_error(exc)
        else:
            if on_success:
                on_success(result)
        finally:
            if on_finally:
                on_finally()


class _HostApp:
    """最小宿主：面板只从这里取作品目录 / 记忆库 / AI 客户端 / 日志。"""

    def __init__(self, root, novel_dir=None, memory=None, ai=None):
        self.root = root
        self.current_novel_dir = str(novel_dir) if novel_dir else None
        self.memory = memory
        self.ai_client = ai
        self.logs: list[str] = []

    def _log(self, message, *_args, **_kwargs):
        self.logs.append(str(message))


def _payload() -> dict:
    return {
        "characters": [
            {
                "name": "张三",
                "value": {"gender": "男", "age": 25, "personality": "寡言", "background": "渔村少年"},
                "snippet": "张三蹲在船头补网，一句话也不说。",
            }
        ],
        "world": [
            {"name": "修炼体系", "value": {"概述": "炼气、筑基、金丹三境"}, "snippet": "修行分三境：炼气、筑基、金丹。"}
        ],
        "timeline": [
            {
                "name": "张三离乡",
                "value": {"chapter": 2, "characters": ["张三"], "location": "青石渡", "story_time": "初春"},
                "snippet": "初春那天，张三背起行囊离开了青石渡。",
            }
        ],
    }


def _reply(**overrides) -> str:
    payload = _payload()
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


def _item(**overrides) -> dict:
    base = {
        "id": "character:张三",
        "kind": "character",
        "name": "张三",
        "value": {"gender": "男"},
        "snippet": "张三蹲在船头。",
        "status": "pending",
        "conflict": None,
        "duplicate": False,
        "decision": "",
        "applied": False,
        "applied_at": "",
        "updated_at": "",
    }
    base.update(overrides)
    return base


def _make_panel(root, novel_dir=None, memory=None, ai=None):
    app = _HostApp(root, novel_dir=novel_dir, memory=memory, ai=ai)
    panel = ip.ImportPanel(app)
    holder = tk.Frame(root)
    holder.pack(fill=tk.BOTH, expand=True)
    panel.build(holder)
    return panel, app


def _seed_receipt(novel_dir, *, payload=None, replies=None):
    """在 `novel_dir` 里生成一份真实待审回执（走 ImportBook 正式路径）。"""
    memory = MemoryManager(novel_dir)
    ai = _FakeAI(replies if replies is not None else [json.dumps(payload or _payload(), ensure_ascii=False)])
    result = ImportBook(ai, memory).extract("张三蹲在船头补网。")
    assert result["ok"], result
    return memory, ai


def _seed_conflict(novel_dir):
    """预置一个与抽取结果不同的同名角色 —— 回执里该条目会带 conflict。"""
    memory = MemoryManager(novel_dir)
    existing = {"gender": "女", "age": 40, "personality": "泼辣", "background": "船厂主"}
    memory.mutate_characters(lambda chars: chars.__setitem__("张三", existing) or chars)
    ai = _FakeAI([_reply()])
    result = ImportBook(ai, memory).extract("张三蹲在船头补网。")
    assert result["ok"], result
    return memory, ai


def _detail_text(panel) -> str:
    return str(panel._detail.get("1.0", "end"))


def _effect(panel) -> str:
    return str(panel._effect_line.cget("text"))


def _mounted_texts(root) -> dict[str, str]:
    """收集 `{可见文字: 几何管理器}`；管理器为空串表示没被挂载（用户看不到）。"""
    out: dict[str, str] = {}
    stack = [root]
    while stack:
        widget = stack.pop()
        try:
            stack.extend(widget.winfo_children())
        except Exception:  # noqa: BLE001
            continue
        try:
            text = str(widget.cget("text"))
        except Exception:  # noqa: BLE001
            continue
        if text.strip():
            try:
                out[text.strip()] = widget.winfo_manager()
            except Exception:  # noqa: BLE001
                out[text.strip()] = "?"
    return out


def _tk_ok() -> bool:
    return _tk_harness.tk_available()


# ====================================================================== 纯函数：文件类型 / 文案


class TestFileDialogTypes:
    def test_pattern_covers_every_supported_extension(self):
        types = ip.file_dialog_types()
        assert types[0][0] == "旧书文件"
        for extension in ("*.txt", "*.md", "*.markdown", "*.docx", "*.epub", "*.pdf"):
            assert extension in types[0][1], f"文件选择框缺 {extension}"
        assert types[-1] == ("所有文件", "*.*")


class TestChoiceLabel:
    def test_known_choices(self):
        assert ip.choice_label(DECISION_NEW) == "采用新值（new）"
        assert ip.choice_label(DECISION_OLD) == "保留旧值（old）"

    def test_whitespace_and_case_are_normalized(self):
        assert ip.choice_label("  OLD ") == "保留旧值（old）"

    def test_unknown_or_empty_returns_blank(self):
        assert ip.choice_label("") == ""
        assert ip.choice_label(None) == ""
        assert ip.choice_label("maybe") == ""


class TestConflictLabel:
    def test_plain_item(self):
        assert ip.conflict_label(_item()) == "—"

    def test_conflict_item(self):
        assert ip.conflict_label(_item(conflict={"existing": 1, "incoming": 2})) == "冲突（需选新/旧）"

    def test_duplicate_item(self):
        assert ip.conflict_label(_item(duplicate=True)) == "重复（不写入）"

    def test_non_mapping_is_tolerated(self):
        assert ip.conflict_label(None) == "—"


class TestStatusLabel:
    def test_pending(self):
        assert ip.status_label(_item()) == "待审"

    def test_pending_duplicate_says_already_in_store(self):
        assert ip.status_label(_item(duplicate=True)) == "待审·库中已有"

    def test_approved_with_and_without_write(self):
        assert ip.status_label(_item(status="approved", applied=True)) == "已批准·已写入"
        assert ip.status_label(_item(status="approved", applied=False)) == "已批准·未写入"

    def test_rejected(self):
        assert ip.status_label(_item(status="rejected")) == "已拒绝"

    def test_unknown_status_falls_back_to_raw(self):
        assert ip.status_label(_item(status="weird")) == "weird"

    def test_non_mapping_is_tolerated(self):
        assert ip.status_label(None) == "—"


# ====================================================================== 纯函数：表格行


class TestReceiptRows:
    def test_none_or_broken_receipt_gives_no_rows(self):
        assert ip.receipt_rows(None) == []
        assert ip.receipt_rows({"items": "乱写"}) == []

    def test_rows_carry_kind_name_status_and_conflict(self):
        receipt = {
            "items": [
                _item(),
                _item(id="world:修炼体系", kind="world", name="修炼体系"),
                _item(
                    id="timeline:2:张三离乡",
                    kind="timeline",
                    name="张三离乡",
                    conflict={"existing": {}, "incoming": {}},
                ),
            ]
        }
        rows = ip.receipt_rows(receipt)
        assert [iid for iid, _ in rows] == ["character:张三", "world:修炼体系", "timeline:2:张三离乡"]
        assert rows[0][1] == ("角色", "张三", "待审", "—")
        assert rows[1][1][0] == "世界观"
        assert rows[2][1][0] == "时间线"
        assert rows[2][1][3] == "冲突（需选新/旧）"

    def test_skips_broken_and_duplicate_ids(self):
        receipt = {"items": [None, "x", _item(id=""), _item(), _item(name="重复的")]}
        rows = ip.receipt_rows(receipt)
        assert len(rows) == 1

    def test_unknown_kind_shows_raw_kind_or_dash(self):
        assert ip.receipt_rows({"items": [_item(id="x:1", kind="weird")]})[0][1][0] == "weird"
        assert ip.receipt_rows({"items": [_item(id="x:2", kind="")]})[0][1][0] == "—"


# ====================================================================== 纯函数：值渲染 / 详情


class TestFormatValue:
    def test_character_fields_are_rendered_one_per_line(self):
        text = ip.format_value(
            "character",
            {"gender": "男", "age": 25, "tags": ["沉稳", "寡言"], "dead": False, "note": None, "meta": {"a": 1}},
        )
        lines = text.splitlines()
        assert lines[0] == "  gender：男"
        assert "  age：25" in lines
        assert "  tags：沉稳、寡言" in lines
        assert "  dead：否" in lines
        assert "  note：（空）" in lines
        assert '  meta：{"a": 1}' in lines

    def test_empty_character_value(self):
        assert ip.format_value("character", {}) == "（空）"

    def test_character_with_plain_string_value_is_shown_as_text(self):
        assert ip.format_value("character", "修炼天赋极高") == "修炼天赋极高"

    def test_timeline_value_is_rendered_by_field(self):
        text = ip.format_value(
            "timeline",
            {
                "chapter": 2,
                "characters": ["张三", "李四"],
                "location": "青石渡",
                "story_time": "初春",
                "arc": "起步",
                "type": "story",
            },
        )
        lines = text.splitlines()
        assert lines[0] == "  章节：第 2 章"
        assert "  人物：张三、李四" in lines
        assert "  地点：青石渡" in lines
        assert "  故事内时间：初春" in lines
        assert "  弧线：起步" in lines
        assert "  类型：story" in lines

    def test_timeline_missing_optionals_are_omitted(self):
        text = ip.format_value("timeline", {"chapter": 1, "characters": [], "location": "", "type": "story"})
        assert "人物：（未标注）" in text
        assert "地点" not in text and "弧线" not in text

    def test_timeline_non_list_cast_falls_back_to_text(self):
        assert "人物：张三" in ip.format_value("timeline", {"chapter": 1, "characters": "张三"})

    def test_world_string_and_object(self):
        assert ip.format_value("world", "修炼体系") == "修炼体系"
        text = ip.format_value("world", {"概述": "三境"})
        assert '"概述"' in text and "\n" in text

    def test_none_is_empty(self):
        assert ip.format_value("world", None) == "（空）"


class TestItemDetailLines:
    def test_empty_item_gives_no_lines(self):
        assert ip.item_detail_lines({}) == []
        assert ip.item_detail_lines(None) == []

    def test_plain_item_has_core_sections(self):
        lines = dict(ip.item_detail_lines(_item()))
        assert lines["类型"] == "角色"
        assert lines["名称"] == "张三"
        assert lines["条目 ID"] == "character:张三"
        assert lines["状态"] == "待审"
        assert lines["原文片段"] == "张三蹲在船头。"
        assert "gender：男" in lines["抽取值"]

    def test_conflict_shows_old_and_new_values(self):
        item = _item(conflict={"existing": {"gender": "女"}, "incoming": {"gender": "男"}})
        lines = dict(ip.item_detail_lines(item))
        assert "冲突" in lines
        assert "gender：女" in lines["现有值（旧）"]
        assert "gender：男" in lines["抽取值（新）"]
        assert "重复" not in lines

    def test_duplicate_message(self):
        lines = dict(ip.item_detail_lines(_item(duplicate=True)))
        assert "重复" in lines and "冲突" not in lines

    def test_decision_is_rendered_when_known(self):
        lines = dict(ip.item_detail_lines(_item(decision=DECISION_OLD)))
        assert lines["已选"] == "保留旧值（old）"
        assert "已选" not in dict(ip.item_detail_lines(_item(decision="??")))

    def test_applied_at_is_rendered(self):
        lines = dict(
            ip.item_detail_lines(_item(status="approved", applied=True, applied_at="2026-12-15T10:20:30.123456"))
        )
        assert lines["写入时间"] == "2026-12-15 10:20:30"
        assert "写入时间" not in dict(ip.item_detail_lines(_item(status="approved", applied=True)))

    def test_missing_snippet_is_marked(self):
        assert dict(ip.item_detail_lines(_item(snippet="")))["原文片段"] == "（未提供）"


class TestDetailText:
    def test_multiline_value_starts_on_its_own_line(self):
        text = ip.detail_text(_item())
        assert text.startswith("类型：角色\n名称：张三")
        assert "抽取值：\n  gender：男" in text

    def test_single_line_value_stays_inline(self):
        text = ip.detail_text(_item(kind="world", value="修炼体系"))
        assert "抽取值：修炼体系" in text


# ====================================================================== 面板：登记 / 打包


class TestPanelRegistration:
    def test_panel_is_registered(self):
        from app.ui.panels import registry

        assert "app.ui.panels.import_panel" in registry.NATIVE_PANEL_MODULES
        registry.load_panels()
        spec = registry.get("import")
        assert spec is not None
        assert spec.title == "旧书导入"
        assert spec.category == "运维"
        assert spec.order == 63

    def test_spec_lists_dynamic_imports(self):
        spec = (REPO_ROOT / "installer" / "novel_app.spec").read_text(encoding="utf-8")
        assert "'app.ui.panels.import_panel'" in spec
        assert "'app.application.import_book'" in spec


# ====================================================================== 面板：Tk


@pytest.mark.skipif(not _tk_ok(), reason="无显示环境")
class TestPanelBuilds:
    def test_build_without_host_shows_open_novel_hint(self):
        root = _tk_harness.create_root()
        try:
            panel = ip.ImportPanel()
            body = panel.build(root)
            assert panel.is_built and body is not None
            assert panel._tree.get_children("") == ()
            assert str(panel._count_badge.cget("text")) == "未打开作品"
            assert "还没有打开作品" in _detail_text(panel)
            for name in ("_approve_btn", "_approve_new_btn", "_approve_old_btn", "_reject_btn"):
                assert str(getattr(panel, name).cget("state")) == "disabled"
        finally:
            root.destroy()

    def test_build_with_novel_dir_and_no_receipt(self, tmp_path):
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path, memory=MemoryManager(tmp_path))
            assert panel._tree.get_children("") == ()
            assert str(panel._count_badge.cget("text")) == "暂无待审回执"
            assert "还没有待审的导入回执" in _detail_text(panel)
        finally:
            root.destroy()

    def test_mounted_controls_are_visible(self, tmp_path):
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path)
            found = _mounted_texts(root)
            for label in (
                "选择旧书文件",
                "开始抽取",
                "刷新",
                "批准写入",
                "采用新值写入",
                "保留旧值写入",
                "拒绝",
            ):
                assert label in found, f"面板缺按钮：{label}"
                assert found[label], f"按钮「{label}」未被挂载（用户看不到）"
            for title in ("待审条目", "条目详情"):
                assert found.get(title), f"小标题「{title}」未被挂载"
        finally:
            root.destroy()

    def test_receipt_rows_are_listed_and_first_item_selected(self, tmp_path):
        root = _tk_harness.create_root()
        try:
            memory, ai = _seed_receipt(tmp_path)
            panel, _app = _make_panel(root, novel_dir=tmp_path, memory=memory, ai=ai)
            children = panel._tree.get_children("")
            assert len(children) == 3
            assert children[0] == "character:张三"
            assert panel._tree.selection() == ("character:张三",)
            detail = _detail_text(panel)
            assert "原文片段" in detail and "张三蹲在船头" in detail
            badge = str(panel._count_badge.cget("text"))
            assert "共 3 条" in badge and "待审 3" in badge
            assert "来源：" in str(panel._hint_line.cget("text"))
            # 普通待审条目：只有「批准写入」与「拒绝」可用
            assert str(panel._approve_btn.cget("state")) == "normal"
            assert str(panel._approve_new_btn.cget("state")) == "disabled"
            assert str(panel._approve_old_btn.cget("state")) == "disabled"
            assert str(panel._reject_btn.cget("state")) == "normal"
        finally:
            root.destroy()


@pytest.mark.skipif(not _tk_ok(), reason="无显示环境")
class TestPanelExtractFlow:
    def test_select_file_then_extract_writes_receipt_only(self, tmp_path, monkeypatch):
        book_file = tmp_path / "旧书.txt"
        book_file.write_text("张三蹲在船头补网，一句话也不说。", encoding="utf-8")
        monkeypatch.setattr(ip.filedialog, "askopenfilename", lambda **_kwargs: str(book_file))
        memory = MemoryManager(tmp_path)
        ai = _FakeAI([_reply()])

        root = _tk_harness.create_root()
        try:
            panel, app = _make_panel(root, novel_dir=tmp_path, memory=memory, ai=ai)
            panel._runner = _SyncRunner()
            panel._on_select_file()
            assert str(book_file) in str(panel._source_line.cget("text"))
            assert "已选择文件" in _effect(panel)

            panel._on_extract()

            assert "抽取完成" in _effect(panel) and "3 条待审" in _effect(panel)
            assert panel._busy is False
            assert len(panel._tree.get_children("")) == 3
            assert "共 3 条" in str(panel._count_badge.cget("text"))
            assert "旧书" in str(panel._hint_line.cget("text"))
            # 抽取只落回执，绝不写库
            assert load_receipt(tmp_path) is not None
            assert memory.get_characters() == {}
            assert memory.get_settings() == {}
            assert memory.get_timeline() == []
            assert any("抽取完成" in log for log in app.logs)
        finally:
            root.destroy()

    def test_cancelled_file_dialog_changes_nothing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ip.filedialog, "askopenfilename", lambda **_kwargs: "")
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path)
            panel._on_select_file()
            assert panel._source_path == ""
            assert "尚未选择旧书文件" in str(panel._source_line.cget("text"))
        finally:
            root.destroy()

    def test_extract_requires_novel_memory_ai_and_file(self, tmp_path):
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root)
            panel._on_extract()
            assert "请先打开一部作品" in _effect(panel)

            panel2, _app2 = _make_panel(root, novel_dir=tmp_path)
            panel2._on_extract()
            assert "记忆库" in _effect(panel2)

            memory = MemoryManager(tmp_path)
            panel3, _app3 = _make_panel(root, novel_dir=tmp_path, memory=memory)
            panel3._on_extract()
            assert "AI 客户端" in _effect(panel3)

            panel4, _app4 = _make_panel(root, novel_dir=tmp_path, memory=memory, ai=_FakeAI([]))
            panel4._on_extract()
            assert "请先点「选择旧书文件」" in _effect(panel4)

            panel4._source_path = str(tmp_path / "旧书.txt")
            panel4._busy = True
            panel4._on_extract()
            assert "正在抽取上一个文件" in _effect(panel4)
        finally:
            root.destroy()

    def test_invalid_twice_reports_problem_and_leaves_no_receipt(self, tmp_path):
        source = tmp_path / "旧书.txt"
        source.write_text("张三蹲在船头补网。", encoding="utf-8")
        memory = MemoryManager(tmp_path)
        ai = _FakeAI(["完全不是 JSON", "依然不是 JSON"])
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path, memory=memory, ai=ai)
            panel._runner = _SyncRunner()
            panel._source_path = str(source)
            panel._on_extract()
            assert "抽取失败" in _effect(panel)
            detail = _detail_text(panel)
            assert "没有被改动" in detail
            assert not (tmp_path / "pending_import.json").exists()
            assert panel._tree.get_children("") == ()
        finally:
            root.destroy()

    def test_non_dict_result_and_raised_error_are_reported(self, tmp_path):
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path)
            panel._after_extract("不是字典")
            assert "非预期结果" in _effect(panel)
            panel._on_extract_error(RuntimeError("boom"))
            assert "RuntimeError: boom" in _effect(panel)
        finally:
            root.destroy()


@pytest.mark.skipif(not _tk_ok(), reason="无显示环境")
class TestPanelDecisions:
    def test_approve_writes_character_and_is_idempotent(self, tmp_path):
        memory, ai = _seed_receipt(tmp_path)
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path, memory=memory, ai=ai)
            panel._on_approve()
            assert "已批准写入" in _effect(panel)
            assert memory.get_characters()["张三"]["gender"] == "男"
            assert "已批准·已写入" in str(panel._tree.item("character:张三", "values")[2])
            assert "写入时间" in _detail_text(panel)

            # 再批一次：幂等（不重复写入，也不报错）
            panel._on_approve()
            assert "已处理过" in _effect(panel)
            assert list(memory.get_characters()) == ["张三"]
        finally:
            root.destroy()

    def test_approve_timeline_adds_event(self, tmp_path):
        memory, ai = _seed_receipt(tmp_path)
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path, memory=memory, ai=ai)
            panel._select("timeline:2:张三离乡")
            panel._on_approve()
            assert "已批准写入" in _effect(panel)
            events = memory.get_timeline()
            assert any(event.get("event") == "张三离乡" and int(event.get("chapter", 0)) == 2 for event in events)
        finally:
            root.destroy()

    def test_conflict_requires_explicit_choice(self, tmp_path):
        memory, ai = _seed_conflict(tmp_path)
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path, memory=memory, ai=ai)
            assert panel._tree.selection() == ("character:张三",)
            assert str(panel._approve_btn.cget("state")) == "disabled"
            assert str(panel._approve_new_btn.cget("state")) == "normal"
            assert str(panel._approve_old_btn.cget("state")) == "normal"
            detail = _detail_text(panel)
            assert "现有值（旧）" in detail and "抽取值（新）" in detail

            # 直接绕过按钮调批准：用例层必须拦住（界面置灰只是体验）
            panel._on_approve()
            assert "冲突" in _effect(panel) and "采用新值" in _effect(panel)
            assert memory.get_characters()["张三"]["gender"] == "女"

            # 选「保留旧值」：批准但按选择不写
            panel._on_approve_old()
            assert "已批准（未写入）" in _effect(panel)
            assert memory.get_characters()["张三"]["gender"] == "女"
            assert "已批准·未写入" in str(panel._tree.item("character:张三", "values")[2])
            assert "保留旧值（old）" in _detail_text(panel)
        finally:
            root.destroy()

    def test_conflict_new_value_overwrites(self, tmp_path):
        memory, ai = _seed_conflict(tmp_path)
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path, memory=memory, ai=ai)
            panel._on_approve_new()
            assert "已批准写入" in _effect(panel)
            assert memory.get_characters()["张三"]["gender"] == "男"
        finally:
            root.destroy()

    def test_reject_marks_receipt_but_never_touches_store(self, tmp_path):
        memory, ai = _seed_receipt(tmp_path)
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path, memory=memory, ai=ai)
            panel._select("world:修炼体系")
            panel._on_reject()
            assert "已拒绝该条目" in _effect(panel)
            assert memory.get_settings() == {}
            assert "已拒绝" in str(panel._tree.item("world:修炼体系", "values")[2])
            assert str(panel._reject_btn.cget("state")) == "disabled"

            # 已拒绝条目再批：用例层拒绝
            panel._on_approve()
            assert "批准失败" in _effect(panel) and "已被拒绝" in _effect(panel)
        finally:
            root.destroy()

    def test_approved_item_cannot_be_rejected(self, tmp_path):
        memory, ai = _seed_receipt(tmp_path)
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path, memory=memory, ai=ai)
            panel._on_approve()
            assert "已批准写入" in _effect(panel)
            panel._on_reject()
            assert "已批准写入，不能再拒绝" in _effect(panel)
        finally:
            root.destroy()

    def test_missing_selection_and_stale_receipt_are_reported(self, tmp_path):
        memory, ai = _seed_receipt(tmp_path)
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path, memory=memory, ai=ai)
            panel._tree.selection_remove(*panel._tree.selection())
            panel._on_approve()
            assert "请先在左侧选中一个条目" in _effect(panel)
            panel._on_reject()
            assert "请先在左侧选中一个条目" in _effect(panel)

            panel._select("character:张三")
            panel._receipt = {"items": []}  # 模拟回执被外部改写
            panel._on_approve()
            assert "回执里没有这个条目" in _effect(panel)
            panel._on_reject()
            assert "回执里没有这个条目" in _effect(panel)
        finally:
            root.destroy()

    def test_missing_memory_blocks_approve_and_reject(self, tmp_path):
        memory, ai = _seed_receipt(tmp_path)
        root = _tk_harness.create_root()
        try:
            panel, app = _make_panel(root, novel_dir=tmp_path, memory=memory, ai=ai)
            app.memory = None
            panel._on_approve()
            assert "无法写入作品库" in _effect(panel)
            panel._on_reject()
            assert "无法拒绝条目" in _effect(panel)
        finally:
            root.destroy()

    def test_write_failure_keeps_item_pending(self, tmp_path, monkeypatch):
        memory, ai = _seed_receipt(tmp_path)

        def boom(_mutator):
            raise RuntimeError("disk full")

        monkeypatch.setattr(memory, "mutate_characters", boom)
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path, memory=memory, ai=ai)
            panel._on_approve()
            assert "批准失败" in _effect(panel) and "disk full" in _effect(panel)
            assert "待审" in str(panel._tree.item("character:张三", "values")[2])
            assert str(panel._approve_btn.cget("state")) == "normal"
        finally:
            root.destroy()

    def test_unexpected_exceptions_from_use_case_are_reported(self, tmp_path, monkeypatch):
        memory, ai = _seed_receipt(tmp_path)

        class _BoomBook:
            def __init__(self, _ai, _memory, log=None):
                self.log = log

            def approve(self, _item_id, *, choice=""):
                raise RuntimeError("approve boom")

            def reject(self, _item_id):
                raise RuntimeError("reject boom")

        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path, memory=memory, ai=ai)
            monkeypatch.setattr(ip, "ImportBook", _BoomBook)
            panel._on_approve()
            assert "批准失败" in _effect(panel) and "approve boom" in _effect(panel)
            panel._on_reject()
            assert "拒绝失败" in _effect(panel) and "reject boom" in _effect(panel)
        finally:
            root.destroy()

    def test_refresh_keeps_selection_and_events_reload(self, tmp_path):
        root = _tk_harness.create_root()
        try:
            panel, app = _make_panel(root, novel_dir=tmp_path, memory=MemoryManager(tmp_path))
            assert panel._tree.get_children("") == ()
            _seed_receipt(tmp_path)  # 外部生成回执后，on_show 应能读到
            panel.on_show()
            assert len(panel._tree.get_children("")) == 3
            panel._select("world:修炼体系")
            panel._on_refresh()
            assert panel._tree.selection() == ("world:修炼体系",)

            panel.on_event("chapter.saved")
            assert len(panel._tree.get_children("")) == 3
            app.current_novel_dir = None
            panel.on_event("novel.closed")
            assert panel._tree.get_children("") == ()
            assert str(panel._count_badge.cget("text")) == "未打开作品"
        finally:
            root.destroy()

    def test_counts_badge_reports_empty_receipt(self, tmp_path):
        from app.storage import atomic_write_json

        atomic_write_json(tmp_path / "pending_import.json", {"version": 1, "title": "", "source": {}, "items": []})
        root = _tk_harness.create_root()
        try:
            panel, _app = _make_panel(root, novel_dir=tmp_path, memory=MemoryManager(tmp_path))
            assert str(panel._count_badge.cget("text")) == "回执为空"
            assert "没有可审的条目" in _detail_text(panel)
            assert item_counts(load_receipt(tmp_path))["total"] == 0
        finally:
            root.destroy()
