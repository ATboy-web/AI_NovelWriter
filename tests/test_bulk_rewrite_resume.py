"""`bulk_rewrite` 的断点、取消与落盘（档 1：整书重写，跑一半崩了要能续）。

## 这个模块的钱都花在"重复调用"上

它逐章调模型（真金白银）。所以三个东西决定它值不值得用：

| 判据 | 错了会怎样 |
|---|---|
| 断点日志（`_record`）**原子写** | 裸写被杀留下半截 JSON ⇒ 下次读不出 ⇒ **已重写的章全部重做** |
| 已完成的章按**指纹**跳过 | 指纹算错 ⇒ 跳过了没重写的，或重做了已完成的 |
| 取消是**正常路径**（不抛到顶层） | 一抛出，已完成章的统计就丢了 |

另外 `rewrite_chapter` 的落盘必须原子 —— 半章文件"看起来像完成了"，
用户可能直接拿去用，而段落只到一半。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from app import bulk_rewrite as br
from app.bulk_rewrite import BulkRewriter


def _book(tmp_path: Path, chapters: dict[int, str]) -> Path:
    book = tmp_path / "book"
    chapters_dir = book / "chapters"
    chapters_dir.mkdir(parents=True)
    for number, text in chapters.items():
        (chapters_dir / f"chapter_{number:04d}.txt").write_text(text, encoding="utf-8")
    return book


def _rewriter(book: Path, *, ai=None, out: Path | None = None, force: bool = False):
    return BulkRewriter(
        novel_dir=book,
        ai_client=ai,
        output_dir=out if out is not None else book / "rewritten",
        chunk_hanzi=200,
        force=force,
    )


class FakeToken:
    def __init__(self, cancelled: bool = False):
        self.cancelled = cancelled

    def raise_if_cancelled(self):
        if self.cancelled:
            raise br.CancelledError("已取消")


class TestChapterFiles:
    def test_no_dir(self, tmp_path):
        assert BulkRewriter(novel_dir=tmp_path, ai_client=None).chapter_files() == []

    def test_ignores_non_matching_names(self, tmp_path):
        book = _book(tmp_path, {1: "第一章正文" * 20})
        (book / "chapters" / "notes.txt").write_text("无关", encoding="utf-8")

        rows = _rewriter(book).chapter_files()

        assert [n for n, _p in rows] == [1]

    def test_sorted_by_number(self, tmp_path):
        book = _book(tmp_path, {3: "三" * 100, 1: "一" * 100, 2: "二" * 100})

        assert [n for n, _p in _rewriter(book).chapter_files()] == [1, 2, 3]


class TestPlan:
    def test_counts_chapters_and_hanzi(self, tmp_path):
        book = _book(tmp_path, {1: "正文" * 100, 2: "正文" * 50})

        plan = _rewriter(book).plan()

        assert plan.chapters == 2
        assert plan.hanzi > 0
        assert plan.todo_chapters == 2

    def test_empty_chapter_skipped(self, tmp_path):
        """空正文不计数 —— 否则计划里会多一章、进度条永远差一格。"""
        book = _book(tmp_path, {1: "正文" * 100, 2: "   \n\n"})

        assert _rewriter(book).plan().chapters == 1

    def test_done_chapters_counted(self, tmp_path):
        book = _book(tmp_path, {1: "正文" * 100})
        rewriter = _rewriter(book)
        body = rewriter.chapter_files()[0][1].read_text(encoding="utf-8")

        rewriter._record(1, "done", fingerprint=rewriter._fingerprint(body))
        plan = rewriter.plan()

        assert plan.done_chapters == 1
        assert plan.todo_chapters == 0

    def test_unreadable_chapter_skipped(self, tmp_path, monkeypatch):
        book = _book(tmp_path, {1: "正文" * 100})
        real = Path.read_text

        def boom(self, *a, **kw):
            if "chapter_0001" in str(self):
                raise OSError("占用")
            return real(self, *a, **kw)

        monkeypatch.setattr(Path, "read_text", boom)

        assert _rewriter(book).plan().chapters == 0


class TestRecordAndResume:
    def test_atomic_log_write(self, tmp_path):
        book = _book(tmp_path, {1: "正文" * 100})
        rewriter = _rewriter(book)

        rewriter._record(1, "done", fingerprint="abc")

        log = json.loads(rewriter._log_path.read_text(encoding="utf-8"))
        assert log["chapters"]["1"]["status"] == "done"
        assert log["chapters"]["1"]["fingerprint"] == "abc"

    def test_write_failure_is_logged_not_raised(self, tmp_path, monkeypatch):
        """日志写不进去只告警 —— 重写本身不能因此中断。"""
        book = _book(tmp_path, {1: "正文" * 100})
        rewriter = _rewriter(book)

        def boom(*_a, **_kw):
            raise OSError("磁盘满")

        monkeypatch.setattr(br, "atomic_write_json", boom)

        rewriter._record(1, "done")  # 不抛即通过

    def test_no_log_path_is_noop(self, tmp_path):
        book = _book(tmp_path, {1: "正文" * 100})
        rewriter = _rewriter(book)
        rewriter._log_path = None

        rewriter._record(1, "done")

    def test_fingerprint_change_invalidates_done(self, tmp_path):
        """章节内容变了 ⇒ 指纹变 ⇒ 不跳过。这是"续跑"与"改了正文"的分界。"""
        book = _book(tmp_path, {1: "旧正文" * 100})
        rewriter = _rewriter(book)
        rewriter._record(1, "done", fingerprint="过时的指纹")

        assert rewriter._is_done(1, rewriter.chapter_files()[0][1].read_text(encoding="utf-8")) is False

    def test_force_ignores_done(self, tmp_path):
        book = _book(tmp_path, {1: "正文" * 100})
        rewriter = _rewriter(book, force=True)
        body = rewriter.chapter_files()[0][1].read_text(encoding="utf-8")
        rewriter._record(1, "done", fingerprint=rewriter._fingerprint(body))

        assert rewriter._is_done(1, body) is False


class TestPauseAndCancel:
    def test_wait_returns_when_not_paused(self, tmp_path):
        book = _book(tmp_path, {1: "正文" * 100})
        rewriter = _rewriter(book)
        rewriter._pause_event.set()

        rewriter._wait_if_paused(None)  # 立即返回

    def test_wait_raises_on_cancel(self, tmp_path):
        """暂停等待期间也必须响应取消 —— 否则"暂停中取消"会卡死。"""
        book = _book(tmp_path, {1: "正文" * 100})
        rewriter = _rewriter(book)
        rewriter._pause_event.clear()

        with pytest.raises(br.CancelledError):
            rewriter._wait_if_paused(FakeToken(cancelled=True))

    def test_prev_tail_missing_chapter(self, tmp_path):
        book = _book(tmp_path, {2: "第二章" * 100})

        assert _rewriter(book)._prev_tail(2) == ""

    def test_prev_tail_returns_tail(self, tmp_path):
        book = _book(tmp_path, {1: "前面内容" * 100, 2: "第二章" * 50})

        tail = _rewriter(book)._prev_tail(2)

        assert tail
        assert len(tail) <= br.PREV_TAIL_CHARS

    def test_prev_tail_unreadable(self, tmp_path, monkeypatch):
        book = _book(tmp_path, {1: "一" * 100, 2: "二" * 50})
        real = Path.read_text

        def boom(self, *a, **kw):
            if "chapter_0001" in str(self):
                raise OSError("占用")
            return real(self, *a, **kw)

        monkeypatch.setattr(Path, "read_text", boom)

        assert _rewriter(book)._prev_tail(2) == ""


class TestStyleBlock:
    def test_cached(self, tmp_path):
        book = _book(tmp_path, {1: "正文" * 100})
        rewriter = _rewriter(book)

        first = rewriter._style_block()
        second = rewriter._style_block()

        assert first is second, "风格块每次重算（每章一次，几十章就是几十次解析）"

    def test_preset_failure_returns_empty(self, tmp_path, monkeypatch):
        book = _book(tmp_path, {1: "正文" * 100})
        rewriter = _rewriter(book)
        import app.writing_presets as wp

        monkeypatch.setitem(wp.PRESETS, "deai-full", None)

        assert rewriter._style_block() == ""


class TestRewriteChapter:
    def _stub_chunk(self, rewriter, *, ok=True, text="重写后的正文"):
        calls: list = []

        def fake(chapter, chunk, index, prev_tail, before_text, after, token):
            calls.append(index)
            return (ok, text, "" if ok else "模型拒绝")

        rewriter.rewrite_chunk = fake
        return calls

    def test_read_failure(self, tmp_path):
        book = _book(tmp_path, {1: "正文" * 100})
        rewriter = _rewriter(book)

        status = rewriter.rewrite_chapter(1, book / "chapters" / "不存在.txt")

        assert status == "failed"
        assert rewriter.stats.failed == 1
        assert rewriter.stats.failures

    def test_already_done_is_skipped(self, tmp_path):
        book = _book(tmp_path, {1: "正文" * 100})
        rewriter = _rewriter(book)
        path = rewriter.chapter_files()[0][1]
        body = path.read_text(encoding="utf-8")
        rewriter._record(1, "done", fingerprint=rewriter._fingerprint(body))

        status = rewriter.rewrite_chapter(1, path)

        assert status == "skipped"
        assert rewriter.stats.skipped == 1

    def test_empty_body_fails(self, tmp_path):
        """`force` 是**构造参数**，不是 `rewrite_chapter` 的入参。"""
        book = _book(tmp_path, {1: "   \n\n"})
        rewriter = _rewriter(book, force=True)
        path = rewriter.chapter_files()[0][1]

        assert rewriter.rewrite_chapter(1, path) == "failed"

    def test_success_writes_atomically_and_records(self, tmp_path):
        book = _book(tmp_path, {1: "第一章\n\n" + "正文段落。" * 40})
        rewriter = _rewriter(book)
        path = rewriter.chapter_files()[0][1]
        self._stub_chunk(rewriter, text="重写后的段落。" * 5)

        status = rewriter.rewrite_chapter(1, path)

        assert status == "done"
        out = rewriter.out_dir / "chapter_0001.txt"
        assert out.exists()
        assert "重写后的段落" in out.read_text(encoding="utf-8")
        log = json.loads(rewriter._log_path.read_text(encoding="utf-8"))
        assert log["chapters"]["1"]["status"] == "done"

    def test_chunk_failure_marks_failed(self, tmp_path):
        book = _book(tmp_path, {1: "正文" * 200})
        rewriter = _rewriter(book)
        path = rewriter.chapter_files()[0][1]
        self._stub_chunk(rewriter, ok=False)

        status = rewriter.rewrite_chapter(1, path)

        assert status == "failed"
        assert rewriter.stats.failures
        assert not (rewriter.out_dir / "chapter_0001.txt").exists(), "失败却写了半章"

    def test_cancel_mid_way(self, tmp_path):
        book = _book(tmp_path, {1: "正文" * 400})
        rewriter = _rewriter(book)
        path = rewriter.chapter_files()[0][1]
        self._stub_chunk(rewriter)

        status = rewriter.rewrite_chapter(1, path, token=FakeToken(cancelled=True))

        assert status == "cancelled"

    def test_cancelled_error_from_chunk_is_normal_path(self, tmp_path):
        """`CancelledError` 在块里被抛 ⇒ 记 cancelled 返回，**不向上抛**。

        抛出去的话已完成章的统计就丢了。
        """
        book = _book(tmp_path, {1: "正文" * 200})
        rewriter = _rewriter(book)
        path = rewriter.chapter_files()[0][1]

        def boom(*_a, **_kw):
            raise br.CancelledError("取消")

        rewriter.rewrite_chunk = boom

        assert rewriter.rewrite_chapter(1, path) == "cancelled"

    def test_no_output_dir_fails(self, tmp_path):
        book = _book(tmp_path, {1: "正文" * 200})
        rewriter = _rewriter(book)
        rewriter.out_dir = None
        path = rewriter.chapter_files()[0][1]
        self._stub_chunk(rewriter)

        assert rewriter.rewrite_chapter(1, path) == "failed"

    def test_write_failure_reported(self, tmp_path, monkeypatch):
        book = _book(tmp_path, {1: "正文" * 200})
        rewriter = _rewriter(book)
        path = rewriter.chapter_files()[0][1]
        self._stub_chunk(rewriter)

        def boom(*_a, **_kw):
            raise OSError("磁盘满")

        monkeypatch.setattr(br, "atomic_write_text", boom)

        assert rewriter.rewrite_chapter(1, path) == "failed"


class TestRun:
    def test_no_ai_raises(self, tmp_path):
        book = _book(tmp_path, {1: "正文" * 100})

        with pytest.raises(br.ReworkError):
            _rewriter(book).run()

    def test_cancel_before_start_returns_empty_stats(self, tmp_path):
        book = _book(tmp_path, {1: "正文" * 100})
        rewriter = _rewriter(book, ai=object())

        stats = rewriter.run(token=FakeToken(cancelled=True))

        assert stats.done == 0

    def test_chapter_filter(self, tmp_path):
        book = _book(tmp_path, {1: "一" * 200, 2: "二" * 200})
        rewriter = _rewriter(book, ai=object())
        seen: list[int] = []
        rewriter.rewrite_chapter = lambda number, *_a, **_kw: (seen.append(number), "done")[1]

        rewriter.run(chapters=[2])

        assert seen == [2]

    def test_cancelled_chapter_stops_loop(self, tmp_path):
        book = _book(tmp_path, {1: "一" * 200, 2: "二" * 200})
        rewriter = _rewriter(book, ai=object())
        seen: list[int] = []

        def fake(number, *_a, **_kw):
            seen.append(number)
            return "cancelled"

        rewriter.rewrite_chapter = fake

        rewriter.run()

        assert seen == [1], "取消后仍在继续跑下一章（会继续烧配额）"

    def test_progress_callback_receives_final_event(self, tmp_path):
        book = _book(tmp_path, {1: "一" * 200})
        rewriter = _rewriter(book, ai=object())
        rewriter.rewrite_chapter = lambda *_a, **_kw: "done"
        events: list = []

        rewriter.run(on_progress=events.append)

        assert events
        assert events[-1].status == "done"


class TestPauseEventThreadSafety:
    def test_pause_event_is_threading_event(self, tmp_path):
        """暂停用 `threading.Event` 而不是 bool —— 跨线程改 bool 不可见。"""
        book = _book(tmp_path, {1: "正文" * 100})

        assert isinstance(_rewriter(book)._pause_event, type(threading.Event()))
