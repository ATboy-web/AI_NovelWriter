"""缺口目录抽查：章号分配必须从「现有最大号 + 1」开始，导入不得覆盖旧章。

旧实现用 `len(existing) + 1`，目录存在缺口时（例如 0001 与 0003）会算出 0003，
把已有章节覆盖掉。这里抽多组缺口形态，既校验纯函数 `next_chapter_number`，
也走一遍 `import_chapter_paths` 完整导入并逐字节确认旧章内容未变。
"""

from __future__ import annotations

import pytest

from app.application import chapter_files as cf_mod
from app.application.chapter_files import import_chapter_paths, next_chapter_number


def _make_chapters(tmp_path, numbers):
    chapters = tmp_path / "chapters"
    chapters.mkdir()
    before = {}
    for number in numbers:
        path = chapters / f"chapter_{number:04d}.txt"
        text = f"旧章-{number}-原始正文"
        path.write_text(text, encoding="utf-8")
        before[path.name] = text
    return chapters, before


@pytest.mark.parametrize(
    ("existing", "expected_next"),
    [
        ((), 1),
        ((1,), 2),
        ((1, 3), 4),
        ((2, 7), 8),
        ((1, 2, 4, 9), 10),
        ((3, 4, 5), 6),
    ],
)
def test_next_chapter_number_uses_max_suffix_not_count(tmp_path, existing, expected_next):
    chapters, _before = _make_chapters(tmp_path, existing)

    assert next_chapter_number(chapters) == expected_next


@pytest.mark.parametrize("existing", [(1, 3), (2, 7), (1, 4, 9), ()])
def test_import_into_gap_directory_never_overwrites_old_chapters(tmp_path, existing):
    chapters, before = _make_chapters(tmp_path, existing)
    sources = []
    for label in ("新甲", "新乙"):
        source = tmp_path / f"{label}.txt"
        source.write_text(f"{label}正文", encoding="utf-8")
        sources.append(source)

    imported = import_chapter_paths(chapters, sources)

    assert imported == 2
    for name, original in before.items():
        assert (chapters / name).read_text(encoding="utf-8") == original, f"{name} 被覆盖了"
    start = max(existing, default=0) + 1
    assert (chapters / f"chapter_{start:04d}.txt").read_text(encoding="utf-8") == "新甲正文"
    assert (chapters / f"chapter_{start + 1:04d}.txt").read_text(encoding="utf-8") == "新乙正文"
    assert len(list(chapters.glob("chapter_*.txt"))) == len(existing) + 2


class TestImportErrorReporting:
    """单文件读写失败只回报并继续：坏文件既不中断整批，也不推进章号（否则跳号）。"""

    def test_unreadable_source_reports_and_skips(self, tmp_path):
        chapters = tmp_path / "chapters"
        good = tmp_path / "好.txt"
        good.write_text("正常正文", encoding="utf-8")
        # GBK 双字节被截断 ⇒ UTF-8 解码失败、GBK 也读不出
        broken = tmp_path / "坏.txt"
        broken.write_bytes(b"\xff\xfe\x00\xd8")

        errors: list[str] = []
        imported = import_chapter_paths(chapters, [broken, good], on_error=errors.append)

        assert imported == 1
        assert len(errors) == 1 and "无法读取文件" in errors[0]
        # 坏文件不占章号：好文件仍然落在 0001
        assert (chapters / "chapter_0001.txt").read_text(encoding="utf-8") == "正常正文"

    def test_unreadable_source_without_reporter_is_skipped_silently(self, tmp_path):
        chapters = tmp_path / "chapters"
        broken = tmp_path / "坏.txt"
        broken.write_bytes(b"\xff\xfe\x00\xd8")

        assert import_chapter_paths(chapters, [broken]) == 0
        assert not list(chapters.glob("chapter_*.txt"))

    def test_write_failure_reports_and_skips(self, tmp_path, monkeypatch):
        chapters = tmp_path / "chapters"
        good = tmp_path / "好.txt"
        good.write_text("正常正文", encoding="utf-8")

        def boom(*_a, **_k):
            raise OSError("磁盘满了")

        monkeypatch.setattr(cf_mod, "atomic_write_text", boom)
        errors: list[str] = []

        assert import_chapter_paths(chapters, [good], on_error=errors.append) == 0
        assert len(errors) == 1 and "保存章节失败" in errors[0]

    def test_write_failure_without_reporter_is_skipped_silently(self, tmp_path, monkeypatch):
        chapters = tmp_path / "chapters"
        good = tmp_path / "好.txt"
        good.write_text("正常正文", encoding="utf-8")
        monkeypatch.setattr(cf_mod, "atomic_write_text", lambda *_a, **_k: (_ for _ in ()).throw(OSError("满")))

        assert import_chapter_paths(chapters, [good]) == 0
