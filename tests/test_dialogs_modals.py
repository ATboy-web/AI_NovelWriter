"""`dialogs.edit_items` / `show_text` 的接线与静默语义（不依赖真实 Tk）。

## 为什么这两段必须测

它们是**所有**「列表编辑」与「长文本展示」的唯一入口：

| 判据 | 破了会怎样 |
|---|---|
| 静默模式返回 `None` | 自动流程卡死在弹窗上（界面不动、日志无错、只能强杀） |
| 取消返回 `None` vs 清空返回 `[]` | 调用方无法区分"用户取消"和"用户删光了" |
| `allow_empty=False` 时拦住空列表 | 保存出空列表，覆盖掉用户原有配置 |
| 「保存」绑 `submit`、「取消」绑 `destroy` | 点保存其实是取消（改动全丢） |

做法：`_prepare` 返一个替身窗口，各控件构造器换成记录型替身，
`wait_window` 立刻返回 —— 于是"点保存/取消"变成对绑定的直接调用。
"""

from __future__ import annotations

import tkinter as tk

import pytest

from app import dialogs as dlg


class FakeWidget:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.options = dict(kwargs)
        self.packs: list[dict] = []
        self.binds: list[tuple] = []
        self.text = kwargs.get("text", "")
        self.inserted: list[tuple] = []
        self.deleted: list[tuple] = []
        self.state = None
        self.destroyed = 0
        self._selection: tuple[int, ...] = ()

    # 几何 / 生命周期
    def pack(self, **kwargs):
        self.packs.append(kwargs)
        return self

    def geometry(self, *_a):
        pass

    def title(self, *_a):
        pass

    def configure(self, **kwargs):
        if "state" in kwargs:
            self.state = kwargs["state"]
        if "text" in kwargs:
            self.text = kwargs["text"]

    def config(self, **kwargs):
        self.configure(**kwargs)

    def bind(self, event, handler):
        self.binds.append((event, handler))

    def destroy(self):
        self.destroyed += 1

    def grab_set(self):
        pass

    def wait_window(self, *_a):
        pass

    def focus_set(self):
        pass

    def winfo_toplevel(self):
        return self

    def winfo_x(self):
        return 0

    def winfo_y(self):
        return 0

    def winfo_width(self):
        return 100

    def winfo_height(self):
        return 100

    def winfo_screenwidth(self):
        return 800

    def winfo_screenheight(self):
        return 600

    # Listbox 协议
    def insert(self, index, value):
        if isinstance(index, str):  # Text.insert("1.0", text)
            self.inserted.append((index, value))
            return
        self.inserted.append((index, value))

    def delete(self, first, last=None):
        """`refresh()` 每次都先 `delete(0, END)` —— 替身必须真的清空，
        否则条目会跨刷新累积（表现为"删了没删掉"）。"""
        self.deleted.append((first, last))
        if first == 0 and (last == tk.END or last is None):
            self.inserted = [(i, v) for i, v in self.inserted if i == "1.0"]
            self._selection = ()

    def curselection(self):
        return self._selection

    def selection_set(self, index):
        self._selection = (index,)

    def selection_clear(self, *_a):
        self._selection = ()

    @property
    def _items(self) -> list[str]:
        """Listbox 语义的条目（Text 的 `insert("1.0", …)` 不算）。"""
        return [value for index, value in self.inserted if index != "1.0"]

    def size(self):
        return len(self._items)

    def get(self, first, last=None):
        items = self._items
        if last is None:
            return items[first]
        return items[first:last]

    def see(self, *_a):
        pass

    def activate(self, *_a):
        pass

    def yview(self, *_a):
        pass

    def set(self, *_a):
        pass

    def clipboard_clear(self):
        pass

    def clipboard_append(self, *_a):
        pass


class FakeVar:
    def __init__(self, value=None):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


@pytest.fixture
def fake_ui(monkeypatch):
    """把 dialogs 的控件构造器换成替身，并让 `_prepare` 返回替身窗口。"""
    created: list[tuple[str, FakeWidget]] = []
    window = FakeWidget()

    def make(kind):
        def factory(*args, **kwargs):
            widget = FakeWidget(*args, **kwargs)
            widget.kind = kind  # ← 替身要记得自己是什么（Text 与 Listbox 的 insert 语义不同）
            created.append((kind, widget))
            return widget

        return factory

    for name in ("Frame", "Label", "Button", "Listbox", "Text", "Scrollbar", "Toplevel"):
        monkeypatch.setattr(dlg.tk, name, make(name), raising=False)
    monkeypatch.setattr(dlg.tk, "StringVar", lambda *a, **kw: FakeVar(*a, **kw), raising=False)
    monkeypatch.setattr(dlg, "_prepare", lambda *_a, **_kw: window)
    monkeypatch.setattr(dlg, "_center_on_parent", lambda *_a: None)
    return created, window


def _buttons(created) -> dict[str, FakeWidget]:
    return {w.options.get("text", ""): w for kind, w in created if kind == "Button"}


class TestEditItemsSilent:
    def test_silent_returns_none(self, monkeypatch):
        """🔴 静默模式必须返回 `None`（等同取消）—— 否则调用方以为"用户确认保存了"。"""
        monkeypatch.setattr(dlg, "_prepare", lambda *_a, **_kw: None)

        assert dlg.edit_items(None, "编辑", ["甲"]) is None


class TestEditItemsFlow:
    def test_save_closes_window_with_non_empty_list(self, fake_ui):
        """非空列表点「保存」应当关闭窗口（= `submit` 走通、结果已写入）。

        ⚠️ 无法直接断言返回值：替身的 `wait_window` 立刻返回，函数早已结束。
        所以判据换成"窗口被关闭"—— `submit` 里只有写入结果之后才 `destroy`。
        """
        created, window = fake_ui

        dlg.edit_items(None, "编辑", ["甲", "乙"])
        _buttons(created)["保存"].options["command"]()

        assert window.destroyed == 1

    def test_cancel_closes_without_saving(self, fake_ui):
        """「取消」绑的是 `win.destroy`，同样关窗但不写结果。"""
        created, window = fake_ui

        dlg.edit_items(None, "编辑", ["甲"])
        _buttons(created)["取消"].options["command"]()

        assert window.destroyed == 1

    def test_hint_label_created(self, fake_ui):
        created, _win = fake_ui

        dlg.edit_items(None, "编辑", ["甲"], hint="每行一条")

        labels = [w for kind, w in created if kind == "Label"]
        assert any("每行一条" in str(w.options.get("text", w.text)) for w in labels)

    def test_listbox_receives_initial_items(self, fake_ui):
        created, _win = fake_ui

        dlg.edit_items(None, "编辑", ["甲", "乙"])

        listbox = next(w for kind, w in created if kind == "Listbox")
        assert listbox._items == ["甲", "乙"]

    def test_empty_list_blocked_when_not_allowed(self, fake_ui):
        """`allow_empty=False` + 空列表 ⇒ 点保存要报错、不关闭窗口。"""
        created, window = fake_ui

        dlg.edit_items(None, "编辑", [], allow_empty=False)
        _buttons(created)["保存"].options["command"]()

        labels = [w for kind, w in created if kind == "Label"]
        # 提示文字是 `configure(text=...)` 设的，构造时的 `text` 仍是空串
        assert any("不能为空" in str(w.text) for w in labels), "空列表没有被拦住"
        assert window.destroyed == 0, "报错的同时把窗口关了"

    def test_double_click_and_delete_bound(self, fake_ui):
        created, _win = fake_ui

        dlg.edit_items(None, "编辑", ["甲"])

        listbox = next(w for kind, w in created if kind == "Listbox")
        events = {event for event, _handler in listbox.binds}
        assert "<Double-Button-1>" in events
        assert "<Delete>" in events

    def test_does_not_mutate_input(self, fake_ui):
        source = ["甲", "乙"]

        dlg.edit_items(None, "编辑", source)

        assert source == ["甲", "乙"]


class TestShowText:
    def test_silent_returns_immediately(self, monkeypatch):
        """静默模式不弹窗、不阻塞。"""
        monkeypatch.setattr(dlg, "_prepare", lambda *_a, **_kw: None)

        assert dlg.show_text(None, "预览", "正文") is None

    def test_text_inserted_and_disabled(self, fake_ui):
        """只读但可选中复制 —— 插入后必须转 D​ISABLED，否则用户会误以为能改。"""
        created, _win = fake_ui

        dlg.show_text(None, "预览", "正文内容")

        body = next(w for kind, w in created if kind == "Text")
        assert ("1.0", "正文内容") in body.inserted
        assert body.state == tk.DISABLED

    def test_copyable_adds_copy_button(self, fake_ui):
        created, _win = fake_ui

        dlg.show_text(None, "预览", "x", copyable=True)

        assert "复制全部" in _buttons(created)

    def test_not_copyable_omits_copy_button(self, fake_ui):
        created, _win = fake_ui

        dlg.show_text(None, "预览", "x", copyable=False)

        assert "复制全部" not in _buttons(created)

    def test_close_button_bound_to_destroy(self, fake_ui):
        created, window = fake_ui

        dlg.show_text(None, "预览", "x")
        _buttons(created)["关闭"].options["command"]()

        assert window.destroyed == 1

    def test_copy_callback_receives_full_text(self, fake_ui):
        created, window = fake_ui
        seen: list[str] = []

        dlg.show_text(None, "预览", "长文本", on_copy=seen.append)
        _buttons(created)["复制全部"].options["command"]()

        assert seen == ["长文本"]
        assert window.destroyed == 1, "传了 on_copy 时复制完应关闭窗口"

    def test_clipboard_failure_is_swallowed(self, fake_ui):
        """剪贴板被别的程序占用时 `clipboard_append` 抛 TclError —— 不能因此崩。"""
        created, _win = fake_ui
        original = FakeWidget.clipboard_append

        def boom(self, *_a):
            raise tk.TclError("剪贴板被占用")

        FakeWidget.clipboard_append = boom
        try:
            dlg.show_text(None, "预览", "x")
            _buttons(created)["复制全部"].options["command"]()  # 不抛即通过
        finally:
            FakeWidget.clipboard_append = original

    def test_empty_text_is_tolerated(self, fake_ui):
        created, _win = fake_ui

        dlg.show_text(None, "预览", "")

        body = next(w for kind, w in created if kind == "Text")
        assert ("1.0", "") in body.inserted


class TestEditItemsOperations:
    """行内操作：新增 / 编辑 / 删除 / 上移 / 下移。

    逻辑在 `_ItemListModel` 里（已有测试覆盖），这里测的是**接线**：
    按钮 → 闭包 → 模型 → 重画。绑错就是"点删除删了别的行"。
    """

    def _buttons(self, created):
        return {w.options.get("text", ""): w for kind, w in created if kind == "Button"}

    def _listbox(self, created):
        return next(w for kind, w in created if kind == "Listbox")

    def test_operations_without_selection_are_noops(self, fake_ui, monkeypatch):
        """无选中时点编辑/删除/上移/下移都不能抛（也改不了列表）。"""
        created, window = fake_ui
        monkeypatch.setattr(dlg, "ask_text", lambda *_a, **_kw: "不该被调用")

        dlg.edit_items(None, "编辑", ["甲"])
        buttons = self._buttons(created)
        for label in ("编辑", "删除", "上移", "下移"):
            buttons[label].options["command"]()

        assert window.destroyed == 0

    def test_add_item_appends(self, fake_ui, monkeypatch):
        created, _win = fake_ui
        monkeypatch.setattr(dlg, "ask_text", lambda *_a, **_kw: "丙")

        dlg.edit_items(None, "编辑", ["甲"])
        self._buttons(created)["新增"].options["command"]()

        assert "丙" in self._listbox(created)._items

    def test_add_item_cancelled_does_nothing(self, fake_ui, monkeypatch):
        created, _win = fake_ui
        monkeypatch.setattr(dlg, "ask_text", lambda *_a, **_kw: None)

        dlg.edit_items(None, "编辑", ["甲"])
        self._buttons(created)["新增"].options["command"]()

        assert self._listbox(created)._items == ["甲"]

    def test_edit_selected_replaces_value(self, fake_ui, monkeypatch):
        created, _win = fake_ui
        monkeypatch.setattr(dlg, "ask_text", lambda *_a, **_kw: "改过了")

        dlg.edit_items(None, "编辑", ["甲", "乙"])
        listbox = self._listbox(created)
        listbox.selection_set(1)
        self._buttons(created)["编辑"].options["command"]()

        assert "改过了" in listbox._items

    def test_remove_selected_drops_row(self, fake_ui):
        created, _win = fake_ui

        dlg.edit_items(None, "编辑", ["甲", "乙"])
        listbox = self._listbox(created)
        listbox.selection_set(0)
        self._buttons(created)["删除"].options["command"]()

        assert "甲" not in listbox._items

    def test_move_down_swaps_order(self, fake_ui):
        created, _win = fake_ui

        dlg.edit_items(None, "编辑", ["甲", "乙"])
        self._listbox(created).selection_set(0)
        self._buttons(created)["下移"].options["command"]()

        assert self._listbox(created)._items == ["乙", "甲"]

    def test_move_up_at_top_is_noop(self, fake_ui):
        created, _win = fake_ui

        dlg.edit_items(None, "编辑", ["甲", "乙"])
        self._listbox(created).selection_set(0)
        self._buttons(created)["上移"].options["command"]()

        assert self._listbox(created)._items == ["甲", "乙"]
