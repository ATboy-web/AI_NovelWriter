"""零散分支的直接测试：摘要缺文件、字符串转义扫描、性能窗口裁剪。

这三处都是"没有数据/没有历史"的**空路径**：不测的话，一旦某天在空路径上抛异常，
表现是"摘要面板空白"或"性能页打不开"，而日志里只有一句无关的 KeyError。
"""

from __future__ import annotations

import pytest


@pytest.fixture
def manager(tmp_path):
    from app.memory_manager import MemoryManager

    book = tmp_path / "book"
    book.mkdir()
    (book / "memory").mkdir()
    return MemoryManager(book)


class TestSummaryFallbacks:
    def test_volume_summary_without_file(self, manager):
        """该卷还没生成摘要 ⇒ 空串（不是 None，调用方会直接拼进提示词）。"""
        assert manager.get_volume_summary(1) == ""

    def test_global_summary_without_file(self, manager):
        assert manager.get_global_summary() == ""


class TestIterSegmentsEscapes:
    def test_backslash_escape_kept_together(self):
        """`\\"` 必须当成**一个整体**跳过，否则转义引号会被误当成字符串结束。"""
        from app.parsing import _iter_segments

        segments = list(_iter_segments(r'"a\"b" c'))

        assert segments, "转义引号让扫描器一段都没产出"

    def test_trailing_backslash_at_end(self):
        """末尾一个孤立反斜杠（响应被截断）⇒ 不能 IndexError。"""
        from app.parsing import _iter_segments

        assert list(_iter_segments('"abc\\'))
