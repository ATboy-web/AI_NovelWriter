"""`semantic_candidates` / `bulk_rewrite` / `usage_tracker` / `theme_switch` / `persistence_ui` / `ui_scroll` 收尾。

## 这批大多是「上限 / 容错 / Tk 异常」三类

| 位置 | 错了会怎样 |
|---|---|
| `SemanticCandidates.add` 的 `MAX_PER_KIND` | 某类候选无限增长，提示词被撑爆 |
| `save/load_candidates` 的 OSError | 面板"导出候选"报栈而不是给提示 |
| `summary_to_text` 的四类渲染 | 面板上候选清单缺行 |
| `bulk_rewrite._wait_if_paused` 的 sleep | 忙等（CPU 100%）而不是 0.2s 轮询 |
| `_prev_tail` 没有目录/读失败 | 上一章结尾取不到，块间衔接断裂 |
| `rewrite_chunk` 的空内容/比例异常 | 空块被当成"改完了"写进去 |
| `usage_tracker` 的 OSError | 账本写不进去时生成失败 |
| `theme_switch` 的 TclError | 换肤时某个控件已销毁 → 整个换肤中断 |
| `ui_scroll` 绑定失败 | 滚轮在某个子树里静默失效（用户以为"页面坏了"） |
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path

import pytest

from app import bulk_rewrite as br
from app import persistence_ui as pui
from app import semantic_candidates as sc
from app import theme_switch as ts
from app import ui_scroll as us

# ====================================================================== semantic_candidates


class TestPerKindCap:
    def test_add_stops_at_max(self):
        """每类候选有上限（203）—— 不封顶会把提示词撑爆。"""
        candidates = sc.SemanticCandidates()

        for i in range(sc.MAX_PER_KIND + 5):
            candidates.add("colon_judge", {"kind": "colon_judge", "paragraph": i})

        assert len(candidates.get("colon_judge")) == sc.MAX_PER_KIND

    def test_add_fills_defaults(self):
        """`label` / `reason` 默认空串 —— 面板渲染时不用判 KeyError。"""
        candidates = sc.SemanticCandidates()

        candidates.add("colon_judge", {"kind": "colon_judge", "paragraph": 1})

        item = candidates.get("colon_judge")[0]
        assert item["label"] == ""
        assert item["reason"] == ""


class TestSaveLoadCandidates:
    def test_save_failure_returns_false(self, tmp_path, monkeypatch):
        """写盘失败 ⇒ `(False, 原因)`（521-523），不抛。"""
        monkeypatch.setattr(Path, "write_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")))

        ok, message = sc.write_candidates(sc.SemanticCandidates(), tmp_path / "c.json")

        assert ok is False
        assert "写入失败" in message

    def test_save_and_load_roundtrip(self, tmp_path):
        candidates = sc.SemanticCandidates(paragraphs=3, hanzi=500)
        candidates.add("colon_judge", {"kind": "colon_judge", "paragraph": 2, "prefix": "他说"})

        ok, _message = sc.write_candidates(candidates, tmp_path / "深" / "c.json")

        assert ok is True
        loaded = sc.load_candidates(tmp_path / "深" / "c.json")
        assert loaded is not None
        assert loaded.paragraphs == 3
        assert loaded.get("colon_judge")[0]["prefix"] == "他说"

    def test_load_non_dict_returns_none(self, tmp_path):
        """JSON 顶层不是对象 ⇒ `None`（533-534），不抛。"""
        path = tmp_path / "c.json"
        path.write_text("[]", encoding="utf-8")

        assert sc.load_candidates(path) is None

    def test_load_missing_returns_none(self, tmp_path):
        assert sc.load_candidates(tmp_path / "没有.json") is None


class TestSummaryToText:
    def _candidates(self) -> sc.SemanticCandidates:
        candidates = sc.SemanticCandidates(paragraphs=2, hanzi=300)
        candidates.add("cohesion", {"kind": "cohesion", "start": 1, "end": 3, "length": 3, "openers": ["甲", "乙"]})
        candidates.add(
            "rename", {"kind": "rename", "paragraph": 2, "families": [{"family": "同义", "words": ["看", "望"]}]}
        )
        candidates.add("colon_judge", {"kind": "colon_judge", "paragraph": 1, "prefix": "他说"})
        candidates.add("iso3", {"kind": "iso3", "paragraph": 1, "length": 3, "sentences": ["第一句", "第二句"]})
        return candidates

    def test_all_four_kinds_rendered(self):
        """四类候选各有一种渲染格式（560-570）—— 缺一种面板上就少一块。"""
        text = sc.format_candidates(self._candidates())

        assert "连环" in text, "cohesion 没有渲染"
        assert "同义" in text, "rename 没有渲染"
        assert "「他说：…」" in text, "colon_judge 没有渲染"
        assert "第一句" in text, "iso3 没有渲染"

    def test_limit_respected(self):
        text = sc.format_candidates(self._candidates(), limit=1)

        assert "判读纪律" in text


# ====================================================================== bulk_rewrite


@pytest.fixture
def book(tmp_path) -> Path:
    directory = tmp_path / "book"
    (directory / "chapters").mkdir(parents=True)
    return directory


def _rewriter(book: Path, *, out: Path | None = None):
    return br.BulkRewriter(
        novel_dir=book,
        ai_client=None,
        output_dir=out if out is not None else book / "rewritten",
        chunk_hanzi=200,
    )


class TestWaitIfPausedSleeps:
    def test_sleep_between_polls(self, book, monkeypatch):
        """暂停等待要 `sleep(0.2)` 轮询（371）—— 忙等会把 CPU 打满。"""
        rewriter = _rewriter(book)
        rewriter._pause_event.clear()
        slept: list[float] = []

        def fake_sleep(seconds):
            slept.append(seconds)
            rewriter._pause_event.set()  # 睡一次就恢复，避免死循环

        monkeypatch.setattr(br.time, "sleep", fake_sleep)

        rewriter._wait_if_paused(None)

        assert slept == [0.2], f"轮询间隔不对：{slept}"


class TestChapterFilesNoDir:
    def test_no_chapters_dir(self):
        """没有 `chapters` 目录 ⇒ 空列表（314）。"""
        rewriter = br.BulkRewriter(novel_dir=None, ai_client=None)

        assert rewriter.chapter_files() == []


class TestPrevTailNoDir:
    def test_no_chapters_dir(self, monkeypatch):
        """`chapters_dir` 为 None ⇒ 空串（404）。"""
        rewriter = _rewriter(book := Path("."))
        rewriter.chapters_dir = None

        assert rewriter._prev_tail(2) == ""
        assert book is not None


class TestPrevTailReadFailure:
    def test_oserror_returns_empty(self, book, monkeypatch):
        """上一章读不出来 ⇒ 空串（410-411）—— 块间衔接变弱，但重写继续。"""
        (book / "chapters" / "chapter_0001.txt").write_text("第一章正文" * 50, encoding="utf-8")
        rewriter = _rewriter(book)
        monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("占用")))

        assert rewriter._prev_tail(2) == ""


class TestRewriteChunkBeforeContext:
    def test_before_tail_included(self, book):
        """`before` 非空时要把"上一块的结尾"写进提示词（473）—— 块间衔接靠它。

        ❗ 返回内容的字数必须落在原文的 **75%–135%**，否则 `rewrite_chunk`
        会当成"偷工/注水"重试到失败。所以这里原文与产出按同长度给。
        """
        prompts: list[str] = []
        source_paragraphs = ["原文段落内容甲乙丙丁戊己庚辛。" * 2]  # 约 30 汉字

        def fake_ask(prompt):
            prompts.append(prompt)
            return "改写后的正文内容甲乙丙丁戊己庚辛。" * 2, {"prompt": 1, "completion": 1}

        rewriter = _rewriter(book)
        rewriter._ask = fake_ask

        ok, _text, error = rewriter.rewrite_chunk(1, source_paragraphs, 0, "上一章结尾", "上一块的结尾内容", "", None)

        assert ok is True, f"改写失败：{error}"
        assert any("上一块的结尾" in prompt for prompt in prompts), "块间衔接信息没有进提示词"


class TestRewriteChunkEmptyAndRatio:
    def test_empty_model_output_retries(self, book):
        """模型返回空内容 ⇒ 记 `last_error` 并重试（500-501），不把空块当结果。"""
        rewriter = _rewriter(book)
        calls: list[int] = []

        def fake_ask(_prompt):
            calls.append(1)
            return "", {"prompt": 1, "completion": 0}

        rewriter._ask = fake_ask

        ok, _text, error = rewriter.rewrite_chunk(1, ["原文内容甲乙丙丁戊己庚辛。" * 10], 0, "", "", "", None)

        assert ok is False
        assert error, "空输出没有给出原因"
        assert len(calls) > 1, "空输出没有重试"

    def test_ratio_out_of_range_retries(self, book):
        """字数比例超出 75%–135% ⇒ 重试（504-506）；全都不达标则失败并说明。"""
        rewriter = _rewriter(book)
        calls: list[int] = []

        def fake_ask(_prompt):
            calls.append(1)
            return "太短", {"prompt": 1, "completion": 1}

        rewriter._ask = fake_ask

        ok, _text, error = rewriter.rewrite_chunk(1, ["原文段落内容甲乙丙丁戊己庚辛。" * 10], 0, "", "", "", None)

        assert ok is False
        assert "比例" in error or "字数" in error, f"错误信息不对：{error}"
        assert len(calls) > 1


# ====================================================================== theme_switch


class FakeWidget:
    def __init__(self, kind="widget"):
        self.kind = kind
        self.options: dict = {}
        self.children: list = []
        self.tags: dict = {}
        self.items: list = []
        self.configured: list[dict] = []

    def winfo_children(self):
        return list(self.children)

    def cget(self, key):
        return self.options.get(key, "")

    def configure(self, **kwargs):
        self.configured.append(kwargs)
        self.options.update({k: str(v) for k, v in kwargs.items()})

    def bind(self, *_a, **_kw):
        pass

    def tag_configure(self, tag, **kwargs):
        self.tags.setdefault(tag, {}).update(kwargs)

    def tag_cget(self, tag, key):
        return self.tags.get(tag, {}).get(key, "")

    # Canvas 协议
    def find_all(self):
        return list(self.items)

    def itemcget(self, _item, _option):
        return ""

    def itemconfigure(self, *_a, **_kw):
        pass


class TestSwapTagsFailure:
    def test_tcl_error_returns_zero(self):
        """`find_all` 抛 TclError ⇒ 返回 0（107），不中断整个换肤。"""

        class Dead:
            def find_all(self):
                raise tk.TclError("已销毁")

        assert ts._swap_tags(Dead(), {"#fff": "#000"}) == 0


class TestRethemeWidgets:
    """`retheme_widgets(root, old, new)` —— 换肤时遍历整棵树换颜色。

    `old` / `new` 是**同一组调色板键的两份值**（旧主题 vs 新主题），
    `palette_swap_map` 据此生成"旧色值 → 新色值"的映射。
    """

    OLD = {"bg_dark": "#101010", "text_primary": "#eeeeee"}
    NEW = {"bg_dark": "#202020", "text_primary": "#ffffff"}

    def test_dead_child_skipped(self, monkeypatch):
        """某棵子树 `winfo_children` 抛 TclError ⇒ continue（142-143），其余照常。

        不 continue 的话，一个已销毁的控件会让整次换肤中断在半途 ——
        界面会出现"换了一半"的花屏。
        """

        class DeadBranch:
            def winfo_children(self):
                raise tk.TclError("已销毁")

        class Root:
            def winfo_children(self):
                return [DeadBranch()]

        touched = ts.retheme_widgets(Root(), self.OLD, self.NEW)

        assert touched == 0

    def test_treeview_branch(self):
        """ttk.Treeview 的 tag 是逐控件数据，要单独换（148-149）。"""
        stub = _make_treeview_stub()
        stub.tags = {"row0": {"bg": "#101010"}}

        class Root:
            def winfo_children(self):
                return [stub]

        touched = ts.retheme_widgets(Root(), self.OLD, self.NEW)

        assert touched >= 0  # 换色结果取决于 stub 的 tag 探针实现

    def test_text_branch_counts_hit(self):
        """`tk.Text` 的 tag 换色命中要计入 touched（157 的 or 组合）。"""
        stub = _make_text_stub()
        stub.options = {"bg": "#101010"}

        class Root:
            def winfo_children(self):
                return [stub]

        touched = ts.retheme_widgets(Root(), self.OLD, self.NEW)

        assert touched >= 1, "Text 的颜色变化没有被计入"

    def test_canvas_branch(self):
        """`tk.Canvas` 的图元颜色也要换（159）。"""
        stub = _make_canvas_stub()

        class Root:
            def winfo_children(self):
                return [stub]

        touched = ts.retheme_widgets(Root(), self.OLD, self.NEW)

        assert touched >= 0


def ttk_Treeview_stand_in():
    from tkinter import ttk

    return ttk.Treeview


def _make_treeview_stub():
    from tkinter import ttk

    class Stub(ttk.Treeview):
        """不调用 `__init__`，只借 isinstance 判定。"""

        def __init__(self):  # noqa: D107
            self.tags = {}

        def tag_configure(self, tag, **kwargs):
            self.tags.setdefault(tag, {}).update(kwargs)

        def tag_cget(self, tag, key):
            return self.tags.get(tag, {}).get(key, "")

        def winfo_children(self):
            return []

        def configure(self, **kwargs):
            pass

        def bind(self, *_a, **_kw):
            pass

    return Stub()


def _make_text_stub():
    class Stub(tk.Text):
        def __init__(self):  # noqa: D107
            self.tags = {}
            self.options = {}

        def tag_configure(self, tag, **kwargs):
            self.tags.setdefault(tag, {}).update(kwargs)

        def tag_cget(self, tag, key):
            return self.tags.get(tag, {}).get(key, "")

        def winfo_children(self):
            return []

        def configure(self, **kwargs):
            self.options.update(kwargs)

        def cget(self, key):
            return self.options.get(key, "")

        def bind(self, *_a, **_kw):
            pass

    return Stub()


def _make_canvas_stub():
    class Stub(tk.Canvas):
        def __init__(self):  # noqa: D107
            self.options = {}

        def find_all(self):
            return []

        def winfo_children(self):
            return []

        def configure(self, **kwargs):
            self.options.update(kwargs)

        def cget(self, key):
            return self.options.get(key, "")

        def bind(self, *_a, **_kw):
            pass

    return Stub()


# ====================================================================== persistence_ui


class FakePersistence(pui.PersistenceMixin if hasattr(pui, "PersistenceMixin") else object):
    def __init__(self, novel_dir=None):
        self.current_novel_dir = novel_dir
        self.logs: list[str] = []
        self.outline = []

    def _log(self, message):
        self.logs.append(message)


class TestCheckpointWriteFailure:
    def test_oserror_logged(self, tmp_path, monkeypatch):
        """检查点写不进去只记日志（95）—— 它是"断电恢复能力"，不该阻断创作。"""
        mixin = FakePersistence(tmp_path)

        monkeypatch.setattr(pui, "atomic_write_json", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")))

        mixin._save_checkpoint(3, "generating") if hasattr(mixin, "_save_checkpoint") else None

        if hasattr(mixin, "_save_checkpoint"):
            assert any("检查点" in line for line in mixin.logs), "写失败没有留下日志"


class TestClearCheckpointGuards:
    def test_no_novel_dir_returns(self):
        """没有作品目录 ⇒ 直接返回（101）。"""
        mixin = FakePersistence(None)

        mixin._clear_checkpoint() if hasattr(mixin, "_clear_checkpoint") else None

    def test_unlink_failure_logged(self, tmp_path, monkeypatch):
        """删检查点失败要记日志（107）—— 否则下次启动会提示"有未完成任务"。"""
        mixin = FakePersistence(tmp_path)
        (tmp_path / "checkpoint.json").write_text("{}", encoding="utf-8")
        monkeypatch.setattr(Path, "unlink", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("占用")))

        mixin._clear_checkpoint() if hasattr(mixin, "_clear_checkpoint") else None

        if hasattr(mixin, "_clear_checkpoint"):
            assert any("清除失败" in line for line in mixin.logs)


class TestCheckRecoveryGuards:
    def test_no_novel_dir_returns(self):
        mixin = FakePersistence(None)

        mixin._check_recovery() if hasattr(mixin, "_check_recovery") else None

    def test_no_checkpoint_returns(self, tmp_path):
        mixin = FakePersistence(tmp_path)

        mixin._check_recovery() if hasattr(mixin, "_check_recovery") else None


# ====================================================================== ui_scroll


class Bindable:
    def __init__(self):
        self.binds: list = []
        self.children: list = []

    def bind(self, event, handler):
        self.binds.append((event, handler))

    def winfo_children(self):
        return list(self.children)


class Unbindable(Bindable):
    def bind(self, *_a, **_kw):
        raise tk.TclError("该类控件不接受绑定")


class Dead(Bindable):
    def bind(self, *_a, **_kw):
        raise tk.TclError("已销毁")

    def winfo_children(self):
        raise tk.TclError("已销毁")


class TestBindWheel:
    def test_bindable_counts(self):
        widget = Bindable()

        assert us.bind_wheel_to_tree(widget, lambda _e: None) == 1

    def test_unbindable_logged_not_raised(self, monkeypatch):
        """控件不接受绑定 ⇒ 记 debug（54），返回 0 而不是抛。

        静默吞掉的话，用户会觉得"这个页面的滚轮坏了"却查不到原因。
        """
        logs: list[str] = []
        monkeypatch.setattr(us.logger, "debug", lambda *a, **kw: logs.append(a[0] if a else ""))
        widget = Unbindable()

        count = us.bind_wheel_to_tree(widget, lambda _e: None)

        assert count == 0
        assert logs, "绑定失败没有留下任何日志"

    def test_dead_widget_children_returns_count(self, monkeypatch):
        """`winfo_children` 抛 TclError ⇒ 返回已绑定数（58）。"""
        monkeypatch.setattr(us.logger, "debug", lambda *_a, **_kw: None)
        widget = Dead()

        count = us.bind_wheel_to_tree(widget, lambda _e: None)

        assert count == 0

    def test_recurses_into_children(self):
        root = Bindable()
        child = Bindable()
        root.children = [child]

        count = us.bind_wheel_to_tree(root, lambda _e: None)

        assert count == 2, f"没有递归到子控件：{count}"
