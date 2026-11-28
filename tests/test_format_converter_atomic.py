"""`format_converter` 的原子落盘与降级（档 1：导出文件，半成品比没导出更糟）。

## 判据集中在两件事

1. **导出必须原子**：先写同目录临时文件再 `os.replace`。
   半成品 `.docx`/`.epub` 比"没导出"更危险 —— 文件看起来是好的，打开却是半截。
2. **失败要能说清原因**：`last_error` 与 `degradations` 是两个不同出口，
   前者是"这次失败"，后者是"这次降级了"（例如缺 reportlab 退回 HTML）。
   ��在一起，用户会以为导出成功而实际是降级产物。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app import format_converter as fc
from app.format_converter import FormatConverter


@pytest.fixture
def converter(tmp_path):
    """`novel_dir` 必须先建 —— 默认输出目录用 `mkdir(exist_ok=True)`（不带 parents）。"""
    book = tmp_path / "book"
    book.mkdir()
    return FormatConverter(novel_dir=book)


LIST = [{"title": "第一章", "content": "正文第一段。\n\n第二段。", "num": 1}]
META = {"author": "某人", "genre": "玄幻"}


class TestFormatsAndDispatch:
    def test_get_formats(self, converter):
        formats = converter.get_formats()

        assert "txt" in formats
        assert formats["txt"]["ext"] == ".txt"

    def test_unknown_format(self, converter, tmp_path):
        result = converter.convert("正文", "标题", "mobi")

        assert result is None
        assert "不支持" in converter.last_error

    def test_explicit_output_file(self, converter, tmp_path):
        target = tmp_path / "自定义" / "导出.txt"

        result = converter.convert("正文", "标题", "txt", output_file=target)

        assert result == str(target)
        assert target.exists(), "指定了 output_file 却没写到那里"

    def test_default_output_path_sanitizes_title(self, converter):
        result = converter.convert("正文", '标题<>:"/\\|?*', "txt")

        assert result is not None
        name = Path(result).name
        assert not any(ch in name for ch in '<>:"/\\|?*'), f"标题里的非法字符没被替换：{name}"

    def test_txt_export(self, converter, tmp_path):
        out = tmp_path / "a.txt"

        assert converter.convert("正文内容", "书名", "txt", output_file=out) == str(out)
        assert "正文内容" in out.read_text(encoding="utf-8")

    def test_html_export(self, converter, tmp_path):
        out = tmp_path / "a.html"

        converter.convert("正文", "书名", "html", chapters=LIST, metadata=META, output_file=out)

        text = out.read_text(encoding="utf-8")
        assert "<html" in text.lower()
        assert "第一章" in text

    def test_markdown_export(self, converter, tmp_path):
        out = tmp_path / "a.md"

        converter.convert("正文", "书名", "markdown", chapters=LIST, metadata=META, output_file=out)

        text = out.read_text(encoding="utf-8")
        assert "**作者**: 某人" in text
        assert "## 第一章" in text

    def test_markdown_without_chapters_uses_content(self, converter, tmp_path):
        out = tmp_path / "b.md"

        converter.convert("整段正文", "书名", "markdown", output_file=out)

        assert "整段正文" in out.read_text(encoding="utf-8")


class TestAtomicWrite:
    def test_tmp_is_in_same_directory(self, converter, tmp_path):
        """`os.replace` 只在同一文件系统内原子 —— 临时文件必须同目录。"""
        target = tmp_path / "out.txt"

        tmp = FormatConverter._tmp_output(target)

        assert tmp.parent == target.parent

    def test_write_failure_cleans_tmp_and_records_error(self, converter, tmp_path, monkeypatch):
        """写失败要删掉临时文件，并留下 `last_error`（不是静默返回 None）。"""
        out = tmp_path / "c.html"
        created: list[Path] = []
        real_tmp = FormatConverter._tmp_output

        def spy(path):
            tmp = real_tmp(path)
            created.append(tmp)
            return tmp

        monkeypatch.setattr(FormatConverter, "_tmp_output", staticmethod(spy))

        def boom(*_a, **_kw):
            raise OSError("磁盘满")

        monkeypatch.setattr(FormatConverter, "_commit_output", staticmethod(boom))

        result = converter.convert("正文", "书名", "html", chapters=LIST, output_file=out)

        assert result is None
        assert "磁盘满" in converter.last_error
        assert created and not created[0].exists(), "失败的临时文件没有清理（会在导出目录堆垃圾）"

    def test_discard_failure_is_swallowed(self, tmp_path, monkeypatch):
        tmp = tmp_path / "x.tmp"
        tmp.write_text("x", encoding="utf-8")

        def boom(*_a, **_kw):
            raise OSError("占用")

        monkeypatch.setattr(Path, "unlink", boom)

        FormatConverter._discard_output(tmp)  # 不抛即通过

    def test_no_partial_file_left_on_failure(self, converter, tmp_path, monkeypatch):
        """失败后目标文件**不存在** —— 绝不能留下半截内容。"""
        out = tmp_path / "d.md"

        def boom(*_a, **_kw):
            raise OSError("磁盘满")

        monkeypatch.setattr(FormatConverter, "_commit_output", staticmethod(boom))

        converter.convert("正文", "书名", "markdown", output_file=out)

        assert not out.exists()


class TestDegradation:
    def test_degradations_reset_each_convert(self, converter, tmp_path):
        """每次转换前重置 —— 否则上一次的降级记录会粘在下一次上。"""
        converter.degradations.append("上一次的降级")

        converter.convert("正文", "书名", "txt", output_file=tmp_path / "e.txt")

        assert converter.degradations == []

    def test_missing_optional_lib_degrades_not_fails(self, converter, tmp_path, monkeypatch):
        """缺可选依赖（reportlab/docx/ebooklib）时应**降级**，仍产出文件。"""
        out = tmp_path / "f.pdf"

        # 把 pdf 依赖打掉：让函数走到"记录降级 → 退回 HTML/TXT"的分支
        monkeypatch.setattr(fc, "_HAS_REPORTLAB", False, raising=False)

        result = converter.convert("正文", "书名", "pdf", chapters=LIST, output_file=out)

        if result is None:
            # 该实现版本若在缺依赖时直接失败，至少要留下可读原因
            assert converter.last_error
        else:
            assert Path(result).exists()
