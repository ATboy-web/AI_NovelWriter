"""`scripts/release_notes.py` 的守卫。

## 为什么这个脚本需要单独测

它**只在推 `v*` 标签时运行**，平时任何测试都碰不到它。历史上它的失败形态
都是"静默的"：

- Windows runner 控制台是 cp1252，`print` 中文抛 `UnicodeEncodeError`，
  而且崩点在**写完文件之后** ⇒ `Create Release` 被跳过，Release 根本不存在；
- 预发布标签（`v3.4.2-rc1`）按精确版本匹配 CHANGELOG ⇒ `KeyError`，
  同样导致 Release 建不出来。

两者都只能等真的发版才暴露 ⇒ 用测试把「版本解析 / 预发布回落 / 报错路径」钉住。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import release_notes as rn  # noqa: E402

SAMPLE = """# 更新日志

## v3.4.2 (2026-12-04)

**本次发布的定位**：CI 修复。

- 条目一

## v3.4.1 (2026-11-20)

旧版本内容。
"""


class TestBaseVersion:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("3.4.2-rc1", "3.4.2"),
            ("3.4.2-rc2", "3.4.2"),
            ("3.4.2-beta", "3.4.2"),
            ("3.4.2.a1", "3.4.2"),
            ("v3.4.2-rc1", "3.4.2"),
            ("3.4.2", "3.4.2"),
            ("  3.4.2  ", "3.4.2"),
        ],
    )
    def test_strips_prerelease_suffix(self, raw, expected):
        assert rn.base_version(raw) == expected

    def test_is_prerelease(self):
        assert rn.is_prerelease("3.4.2-rc1") is True
        assert rn.is_prerelease("3.4.2") is False


class TestChangelogSection:
    def test_exact_match(self):
        section = rn.changelog_section("3.4.1", SAMPLE)

        assert "旧版本内容" in section
        assert "v3.4.2" not in section, "把下一节的内容也吞进来了"

    def test_missing_version_raises(self):
        with pytest.raises(KeyError, match="找不到版本"):
            rn.changelog_section("9.9.9", SAMPLE)

    def test_empty_section_raises(self):
        empty = "# 更新日志\n\n## v1.0.0\n\n## v0.9.0\n\n有内容\n"

        with pytest.raises(KeyError, match="是空的"):
            rn.changelog_section("1.0.0", empty)


@pytest.fixture
def sample_changelog(tmp_path, monkeypatch):
    """把 CHANGELOG 指到临时文件 —— 不要 patch changelog_section 本身，那会递归。"""
    path = tmp_path / "CHANGELOG.md"
    path.write_text(SAMPLE, encoding="utf-8")
    monkeypatch.setattr(rn, "CHANGELOG", path)
    return path


class TestBuildReleaseNotes:
    def test_final_release_has_no_banner(self, sample_changelog):
        notes = rn.build_release_notes("3.4.2", "2026-12-04")

        assert "预发布" not in notes
        assert "v3.4.2" in notes
        assert "下载" in notes, "尾部（下载表/系统要求/反馈）丢了"

    def test_prerelease_falls_back_to_base_section(self, sample_changelog):
        """预发布标签没有独立条目 ⇒ 取基础版本的正文，并打预发布横幅。"""
        notes = rn.build_release_notes("3.4.2-rc1", "2026-12-04")

        assert "预发布" in notes and "rc1" in notes
        assert "条目一" in notes, "没有回落到基础版本的 CHANGELOG 条目"
        assert "`v3.4.2`" in notes

    def test_prerelease_of_missing_base_still_raises(self, sample_changelog):
        with pytest.raises(KeyError):
            rn.build_release_notes("9.9.9-rc1")


class TestMainExitCode:
    def test_success_writes_file(self, tmp_path, sample_changelog):
        out = tmp_path / "notes.md"

        code = rn.main(["3.4.2-rc1", "--out", str(out), "--date", "2026-12-04"])

        assert code == 0
        assert "预发布" in out.read_text(encoding="utf-8")

    def test_missing_version_returns_1(self):
        """缺条目必须**非零退出**：否则 CI 会拿着空正文继续建 Release。"""
        assert rn.main(["9.9.9"]) == 1
