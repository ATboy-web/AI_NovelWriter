"""技能目录自检脚本（`scripts/check_skills.py`）的测试。

## 守的是什么

自检脚本是「技能库能不能用」的守门员，它自己必须先被证明**抓得到坏包**：
每个检查项都配一组好 / 坏夹具，正向用例（好夹具零问题）与反证用例（坏夹具必须报出
对应问题）缺一不可 —— 否则判据写错时脚本会永远「通过」。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import check_skills as cs  # noqa: E402

GOOD_ENTRY = "---\nname: good-skill\ndescription: 示例技能。适用于自检。\n---\n\n# 示例\n\n## 规则\n"


def _write(root: Path, rel: str, text: str = "x") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_good_skill(root: Path) -> Path:
    _write(root, "SKILL.md", GOOD_ENTRY)
    _write(root, "references/rule.md", "# 规则\n正文\n")
    _write(root, "scripts/detect.py", "print('ok')\n")
    _write(
        root,
        "INDEX.md",
        "# 技能索引\n\n## 规则\n- [规则正文](references/rule.md) — 示例\n\n## 工具\n- `scripts/detect.py` 检测\n",
    )
    return root


class TestAuditSkill:
    def test_good_skill_passes(self, tmp_path: Path):
        root = make_good_skill(tmp_path / "good")
        assert cs.audit_skill(root) == []

    def test_missing_dir(self, tmp_path: Path):
        issues = cs.audit_skill(tmp_path / "nope")
        assert len(issues) == 1 and "不是目录" in issues[0]

    def test_missing_entry_file(self, tmp_path: Path):
        root = tmp_path / "empty"
        root.mkdir()
        assert cs.audit_skill(root) == ["缺少 SKILL.md"]

    def test_missing_frontmatter(self, tmp_path: Path):
        root = tmp_path / "s"
        _write(root, "SKILL.md", "# 只有正文\n")
        issues = cs.audit_skill(root)
        assert any("缺少 YAML frontmatter" in i for i in issues)
        assert not any("必填字段" in i for i in issues), "没有 frontmatter 时不必重复报字段缺失"

    def test_missing_required_fields(self, tmp_path: Path):
        root = tmp_path / "s"
        _write(root, "SKILL.md", "---\nname: only-name\n---\n正文\n")
        issues = cs.audit_skill(root)
        assert issues == ["frontmatter 缺少必填字段：description"]

    def test_blank_name_and_missing_description(self, tmp_path: Path):
        root = tmp_path / "s"
        _write(root, "SKILL.md", '---\nname: "   "\n---\n正文\n')
        issues = cs.audit_skill(root)
        assert "frontmatter 缺少必填字段：name" in issues
        assert "frontmatter 缺少必填字段：description" in issues

    def test_control_char_in_entry(self, tmp_path: Path):
        root = make_good_skill(tmp_path / "s")
        _write(root, "SKILL.md", GOOD_ENTRY + "正文\x07尾\n")
        issues = cs.audit_skill(root)
        assert any("SKILL.md 含控制字符 0x07" in i for i in issues)

    def test_control_char_in_reference(self, tmp_path: Path):
        root = make_good_skill(tmp_path / "s")
        _write(root, "references/bad.md", "坏\x00内容\n")
        issues = cs.audit_skill(root)
        assert any("references/bad.md 含控制字符 0x00" in i for i in issues)

    def test_binary_asset_control_chars_ignored(self, tmp_path: Path):
        root = make_good_skill(tmp_path / "s")
        asset = root / "assets" / "x.png"
        asset.parent.mkdir(parents=True)
        asset.write_bytes(b"\x89PNG\x00\x01\x02")
        assert cs.audit_skill(root) == []

    def test_skipped_dirs_ignored(self, tmp_path: Path):
        root = make_good_skill(tmp_path / "s")
        _write(root, "__pycache__/bad.md", "缓存\x00\n")
        _write(root, "node_modules/pkg/readme.md", "依赖\x07\n")
        assert cs.audit_skill(root) == []

    def test_entry_too_large(self, tmp_path: Path, monkeypatch):
        root = make_good_skill(tmp_path / "s")
        monkeypatch.setattr(cs, "MAX_ENTRY_BYTES", 10)
        issues = cs.audit_skill(root)
        assert len(issues) == 1 and "超过大小上限" in issues[0]

    def test_total_size_too_large(self, tmp_path: Path, monkeypatch):
        root = make_good_skill(tmp_path / "s")
        monkeypatch.setattr(cs, "MAX_SKILL_BYTES", 1)
        issues = cs.audit_skill(root)
        assert any("技能总体积超过上限" in i for i in issues)

    def test_large_reference_skipped_from_control_scan(self, tmp_path: Path, monkeypatch):
        root = tmp_path / "s"
        _write(root, "SKILL.md", "---\nname: tiny\ndescription: 短\n---\n正文\n")
        _write(root, "references/big.md", "大\x07" * 200)
        monkeypatch.setattr(cs, "MAX_ENTRY_BYTES", 120)
        issues = cs.audit_skill(root)
        assert not any("控制字符" in i for i in issues)

    def test_index_dead_link(self, tmp_path: Path):
        root = make_good_skill(tmp_path / "s")
        _write(root, "INDEX.md", "## 规则\n- [不存在](references/missing.md)\n")
        issues = cs.audit_skill(root)
        assert issues == ["INDEX.md 引用的文件不存在：references/missing.md"]

    def test_index_unsafe_paths(self, tmp_path: Path):
        root = make_good_skill(tmp_path / "s")
        _write(root, "INDEX.md", "## 规则\n- [越界](../escape.md)\n- [绝对](/etc/passwd)\n")
        issues = cs.audit_skill(root)
        assert any("越界路径：../escape.md" in i for i in issues)
        assert any("越界路径：/etc/passwd" in i for i in issues)

    def test_index_without_entries(self, tmp_path: Path):
        root = make_good_skill(tmp_path / "s")
        _write(root, "INDEX.md", "# 标题\n\n只有说明\n")
        issues = cs.audit_skill(root)
        assert "INDEX.md 未解析出任何文件条目" in issues

    def test_index_control_char(self, tmp_path: Path):
        root = make_good_skill(tmp_path / "s")
        _write(root, "INDEX.md", "# 索引\x01\n- [规则](references/rule.md)\n")
        issues = cs.audit_skill(root)
        assert any("INDEX.md 含控制字符 0x01" in i for i in issues)

    def test_index_too_large(self, tmp_path: Path, monkeypatch):
        root = tmp_path / "s"
        _write(root, "SKILL.md", "---\nname: tiny\ndescription: 短\n---\n正文\n")
        _write(root, "INDEX.md", "# 索引\n- [规则](references/rule.md)\n" + "填充" * 100)
        monkeypatch.setattr(cs, "MAX_ENTRY_BYTES", 120)
        issues = cs.audit_skill(root)
        assert any("INDEX.md 超过大小上限" in i for i in issues)

    def test_index_read_failure_reported(self, tmp_path: Path, monkeypatch):
        root = make_good_skill(tmp_path / "s")
        original = Path.read_text

        def fake_read_text(self, *args, **kwargs):
            if self.name == "INDEX.md":
                raise OSError("坏了")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", fake_read_text)
        issues = cs.audit_skill(root)
        assert any("读取 INDEX.md 失败" in i for i in issues)

    def test_entry_read_failure_reported(self, tmp_path: Path, monkeypatch):
        root = tmp_path / "s"
        _write(root, "SKILL.md", GOOD_ENTRY)
        original = Path.read_text

        def fake_read_text(self, *args, **kwargs):
            if self.name == "SKILL.md":
                raise OSError("坏了")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", fake_read_text)
        issues = cs.audit_skill(root)
        assert any("读取 SKILL.md 失败" in i for i in issues)


class TestAuditLibrary:
    def test_good_library_passes(self, tmp_path: Path):
        make_good_skill(tmp_path / "skills" / "good-skill")
        skills, library = cs.audit_library(tmp_path / "skills")
        assert skills == {"good-skill": []}
        assert library == []

    def test_not_a_directory(self, tmp_path: Path):
        skills, library = cs.audit_library(tmp_path / "nope")
        assert skills == {}
        assert library and "不是目录" in library[0]

    def test_duplicate_names_reported(self, tmp_path: Path):
        root = tmp_path / "skills"
        _write(root / "a", "SKILL.md", "---\nname: Dup\ndescription: 甲\n---\n正文\n")
        _write(root / "b", "SKILL.md", "---\nname: dup\ndescription: 乙\n---\n正文\n")
        skills, library = cs.audit_library(root)
        assert library == ["name 重复：dup（a、b）"]
        assert any("重复" in i for i in skills["a"])
        assert any("重复" in i for i in skills["b"])

    def test_duplicate_ignores_skills_without_name(self, tmp_path: Path):
        root = tmp_path / "skills"
        _write(root / "a", "SKILL.md", "---\ndescription: 甲\n---\n正文\n")
        _write(root / "b", "SKILL.md", "---\ndescription: 乙\n---\n正文\n")
        skills, library = cs.audit_library(root)
        assert library == []
        assert any("必填字段：name" in i for i in skills["a"])

    def test_skipped_dirs_not_treated_as_skills(self, tmp_path: Path):
        root = tmp_path / "skills"
        make_good_skill(root / "good-skill")
        _write(root, "__pycache__/x.md", "x")
        skills, library = cs.audit_library(root)
        assert list(skills) == ["good-skill"]
        assert library == []


class TestMain:
    def test_good_dir_returns_zero(self, tmp_path: Path, capsys):
        root = make_good_skill(tmp_path / "skill" / "good-skill")
        assert cs.main([str(root)]) == 0
        out = capsys.readouterr().out
        assert "good-skill" in out and "通过" in out

    def test_bad_dir_returns_one(self, tmp_path: Path, capsys):
        root = tmp_path / "skill"
        _write(root, "SKILL.md", "没有 frontmatter\n")
        assert cs.main([str(root)]) == 1
        out = capsys.readouterr().out
        assert "✗" in out and "未通过" in out

    def test_library_dir_reports_duplicates(self, tmp_path: Path, capsys):
        library_root = tmp_path / "skills"
        _write(library_root / "a", "SKILL.md", "---\nname: same\ndescription: 甲\n---\n正文\n")
        _write(library_root / "b", "SKILL.md", "---\nname: same\ndescription: 乙\n---\n正文\n")
        assert cs.main([str(library_root)]) == 1
        out = capsys.readouterr().out
        assert "name 重复" in out

    def test_explicit_missing_path_returns_one(self, tmp_path: Path, capsys):
        assert cs.main([str(tmp_path / "missing")]) == 1
        assert "目录不存在" in capsys.readouterr().out

    def test_default_missing_dir_skips_with_zero(self, tmp_path: Path, monkeypatch, capsys):
        monkeypatch.setattr(cs, "default_skills_dir", lambda: tmp_path / "absent")
        assert cs.main([]) == 0
        assert "跳过" in capsys.readouterr().out

    def test_json_output(self, tmp_path: Path, capsys):
        root = make_good_skill(tmp_path / "skill" / "good-skill")
        assert cs.main([str(root), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload[0]["ok"] is True
        assert payload[0]["skills"] == {"good-skill": []}

    def test_json_output_for_skipped_default(self, tmp_path: Path, monkeypatch, capsys):
        monkeypatch.setattr(cs, "default_skills_dir", lambda: tmp_path / "absent")
        assert cs.main(["--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload[0]["skipped"] is True

    def test_json_output_for_explicit_missing(self, tmp_path: Path, capsys):
        assert cs.main([str(tmp_path / "missing"), "--json"]) == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload[0]["error"] == "目录不存在"
