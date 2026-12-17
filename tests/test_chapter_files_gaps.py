"""缺口目录抽查：章号分配必须从「现有最大号 + 1」开始，导入不得覆盖旧章。

旧实现用 `len(existing) + 1`，目录存在缺口时（例如 0001 与 0003）会算出 0003，
把已有章节覆盖掉。这里抽多组缺口形态，既校验纯函数 `next_chapter_number`，
也走一遍 `import_chapter_paths` 完整导入并逐字节确认旧章内容未变。
"""

from __future__ import annotations

import pytest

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
