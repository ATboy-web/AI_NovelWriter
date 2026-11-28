"""`skill_library` 最后 45 行：解析容错、状态落盘失败、卸载守卫。

## 这批判据的共同点

它们都是"坏输入下还能不能给出可读结果"：

| 场景 | 要求 |
|---|---|
| frontmatter 行解析不了 | 记 `warnings` 并跳过那一行，**不能整包失败** |
| 目录读取 OSError | 跳过该层继续（一个坏目录不该让整个技能库消失） |
| `SKILL.md` 读失败 | 带原因返回空技能 |
| 落盘失败（状态/删除） | 返回 `SkillResult(ok=False)`，而不是抛 |
| 卸载目标越界 | 拒绝删除（`key` 来自可手改的状态文件） |

`Skill` 的 `signature` / `as_dict` / `MatchResult.as_dict` 这类小属性也在这里补齐 ——
它们是"界面/CLI 读结构化数据"的接口，缺测就等于没契约。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import skill_library as sl

GOOD_MD = """---
name: 去 AI 味
description: 让文本更像人写的
---

## 改写规则

### 规则一：不要用空词
- 避免"显然"
- 避免"众所周知"
- 避免"不难看出"
"""


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setattr(sl, "_library", None)
    return sl.SkillLibrary(skills_dir=tmp_path / "skills", registry_file=tmp_path / "skills.json")


def _skill_dir(root: Path, name: str = "demo", body: str = GOOD_MD) -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(body, encoding="utf-8")
    return d


class TestDataClassShapes:
    def test_param_signature_without_value(self):
        param = sl.SkillParam(flag="--dry-run")

        assert "--dry-run" in param.signature()

    def test_param_signature_with_value(self):
        param = sl.SkillParam(flag="--output", takes_value=True)

        assert "<值>" in param.signature()

    def test_skill_as_dict_has_expected_keys(self):
        skill = sl.parse_skill(_skill_dir(Path("/tmp")) if False else Path("."))

        data = skill.as_dict()

        for key in ("key", "name", "rules", "enabled"):
            assert key in data

    def test_match_result_as_dict(self):
        result = sl.MatchResult(key="demo", score=1.23456, reasons=["命中触发词"])

        data = result.as_dict()

        assert data["score"] == 1.235, "分数没有四舍五入（前端显示会很长）"
        assert data["reasons"] == ["命中触发词"]


class TestPromptWithoutRules:
    def test_skill_without_injectable_rules_says_so(self):
        """没有可注入规则时**要明确说出来** —— 否则用户以为"启用了但没反应"。"""
        d = tempdir_with_skill_without_rules()

        skill = sl.parse_skill(d)
        text = skill.to_prompt(max_chars=800)

        assert "没有可注入的规则" in text


def tempdir_with_skill_without_rules() -> Path:
    import tempfile

    root = Path(tempfile.mkdtemp())
    return _skill_dir(root, "无规则", body="---\nname: 无规则\n---\n\n正文没有任何标题层级。\n")


class TestFrontmatterTolerance:
    def test_unparsable_line_is_warned_and_skipped(self):
        """坏行要进 `warnings` 并跳过 —— 整包失败会让用户看不到其它规则。"""
        text = "---\nname: x\n这一行没有冒号\n---\n\n## 规则\n"

        _meta, _body, warnings = sl.parse_frontmatter(text)

        assert any("无法解析" in w for w in warnings)

    def test_blank_lines_ignored(self):
        text = "---\nname: x\n\n\ndescription: y\n---\n"

        meta, _body, warnings = sl.parse_frontmatter(text)

        assert meta["name"] == "x"
        assert warnings == []

    def test_no_frontmatter_returns_body(self):
        meta, body, _warnings = sl.parse_frontmatter("只有正文")

        assert meta == {}
        assert body == "只有正文"


class TestScenarioExtraction:
    def test_duplicate_titles_not_repeated(self):
        """同一场景标题出现两次只记一次 —— 否则触发词权重被虚高。"""
        body = "## 触发场景\n\n### 改稿\n### 改稿\n"

        scenarios = sl.extract_scenarios(body)

        assert len(scenarios) == len(set(scenarios))


class TestRootAndScanTolerance:
    def test_unreadable_dir_is_skipped(self, tmp_path, monkeypatch):
        """某一层目录读不了 ⇒ 跳过它继续找（不是整体失败）。"""
        _skill_dir(tmp_path / "wrap", "inner")
        real_iterdir = Path.iterdir

        def boom(self, *a, **kw):
            if self.name == "wrap":
                raise OSError("权限不足")
            return real_iterdir(self, *a, **kw)

        monkeypatch.setattr(Path, "iterdir", boom)

        assert sl.find_skill_root(tmp_path) is None

    def test_classify_empty_rel(self):
        """`rel.parts` 为空时给 `other`（不能抛）。"""
        result = sl._classify_file(Path(""), 10)

        assert result.role == "other"

    def test_scan_skips_unreadable_stat(self, tmp_path, monkeypatch):
        """某条 `stat()` 失败 ⇒ 跳过那一条，其余照常收录。"""
        root = _skill_dir(tmp_path)
        (root / "broken.txt").write_text("x", encoding="utf-8")
        real_stat = Path.stat
        real_is_file = Path.is_file

        # `_walk` 同时用 `is_dir()` 与 `is_file()`（两者内部都调 stat，抛错会直接冒出去）；
        # 这两个对目标文件短路（分别是 False/True），把靶子留给 `_scan_files` 的 `stat()`。
        real_is_dir = Path.is_dir

        def is_dir_spy(self, *a, **kw):
            if self.name == "broken.txt":
                return False
            return real_is_dir(self, *a, **kw)

        def is_file_spy(self, *a, **kw):
            if self.name == "broken.txt":
                return True
            return real_is_file(self, *a, **kw)

        def boom(self, *a, **kw):
            if self.name == "broken.txt":
                raise OSError("占用")
            return real_stat(self, *a, **kw)

        monkeypatch.setattr(Path, "is_dir", is_dir_spy)
        monkeypatch.setattr(Path, "is_file", is_file_spy)
        monkeypatch.setattr(Path, "stat", boom)

        files = sl._scan_files(root, [])

        assert [f.path for f in files] == ["SKILL.md"], "坏文件没有跳过（或好文件被误伤）"

    def test_walk_skips_unreadable_subdir(self, tmp_path, monkeypatch):
        """`_walk` 用 `Path.iterdir()`；某层读不了 ⇒ `continue` 跳过该层。"""
        root = _skill_dir(tmp_path)
        (root / "sub").mkdir()
        real_iterdir = Path.iterdir

        def boom(self, *a, **kw):
            if self.name == "sub":
                raise OSError("权限不足")
            return real_iterdir(self, *a, **kw)

        monkeypatch.setattr(Path, "iterdir", boom)

        files = list(sl._walk(root))

        assert files, "跳过坏目录时把好文件也丢了"


class TestParseSkillReadFailure:
    def test_read_failure_reports_reason(self, tmp_path, monkeypatch):
        d = _skill_dir(tmp_path)
        real_read = Path.read_text

        def boom(self, *a, **kw):
            if str(self).endswith("SKILL.md"):
                raise OSError("文件被占用")
            return real_read(self, *a, **kw)

        monkeypatch.setattr(Path, "read_text", boom)

        skill = sl.parse_skill(d)

        assert any("读取" in w for w in skill.warnings)
        assert skill.entry is None

    def test_unreadable_script_is_skipped(self, tmp_path, monkeypatch):
        """脚本读不出来 ⇒ 跳过它继续（参数抽取退化到文档，但整包仍可用）。"""
        d = _skill_dir(tmp_path)
        (d / "run.py").write_text("def main(): pass", encoding="utf-8")
        real_read = Path.read_text

        def boom(self, *a, **kw):
            if self.name == "run.py":
                raise OSError("占用")
            return real_read(self, *a, **kw)

        monkeypatch.setattr(Path, "read_text", boom)

        skill = sl.parse_skill(d)

        assert skill.entry is not None, "坏脚本把整包解析搞失败了"
        assert isinstance(skill.params, list)


class TestMatching:
    def test_trigger_token_gets_boost(self, tmp_path):
        """命中**触发词**的权重高于普通词 —— 否则排序等于按字数。"""
        d = _skill_dir(tmp_path)
        skill = sl.parse_skill(d)
        skill.triggers = ["改稿"]

        with_trigger = sl.match_skill(skill, "帮我改稿")
        without = sl.match_skill(skill, "帮我看看")

        assert with_trigger.score > without.score

    def test_no_match_returns_zero_score(self, tmp_path):
        skill = sl.parse_skill(_skill_dir(tmp_path))
        skill.triggers = []
        skill.scenarios = []

        result = sl.match_skill(skill, "")

        assert result.score == 0.0


class TestRegistryFailures:
    def test_missing_registry_returns_empty(self, lib):
        assert lib._read_state() in ({}, {})

    def test_corrupt_registry_returns_empty(self, lib):
        lib.registry_file.parent.mkdir(parents=True, exist_ok=True)
        lib.registry_file.write_text("{ 坏", encoding="utf-8")

        assert lib._read_state() == {}

    def test_reload_survives_parse_exception(self, lib, monkeypatch):
        """`parse_skill` 抛异常 ⇒ 记 `load_failures` 并继续（不能让整库打不开）。"""
        _skill_dir(lib.skills_dir, "好的")
        _skill_dir(lib.skills_dir, "坏的")

        real = sl.parse_skill

        def boom(path):
            if path.name == "坏的":
                raise RuntimeError("解析炸了")
            return real(path)

        monkeypatch.setattr(sl, "parse_skill", boom)

        lib.reload()

        assert len(lib.all_skills()) == 1
        assert any("坏的" in str(item) for item in lib.load_failures)

    def test_library_copy_wins_over_reference(self, lib):
        """库内副本与登记目录同名 ⇒ 库内优先（用户显式导入的那份）。"""
        _skill_dir(lib.skills_dir, "同名")
        external = _skill_dir(lib.skills_dir.parent / "external", "同名")
        lib.registry_file.parent.mkdir(parents=True, exist_ok=True)
        lib.registry_file.write_text(
            json.dumps({"同名": {"mode": "ref", "source": str(external)}}, ensure_ascii=False),
            encoding="utf-8",
        )

        lib.reload()

        skills = lib.all_skills()
        assert len(skills) == 1
        assert skills[0].mode == "copy", "登记目录顶掉了库内副本"


class TestEnablePersistFailure:
    def test_save_failure_returns_result(self, lib, monkeypatch):
        """落盘失败返回 `ok=False` —— 界面得能提示"没保存住"。"""
        _skill_dir(lib.skills_dir, "demo")
        lib.reload()
        key = lib.all_skills()[0].key

        def boom(*_a, **_kw):
            raise OSError("只读")

        monkeypatch.setattr(lib, "_write_state", boom)

        result = lib.set_enabled(key, True)

        assert result.ok is False
        assert "失败" in result.message


class TestInstallGuards:
    def test_unsupported_source_type(self, lib, tmp_path):
        """既不是目录也不是 ZIP ⇒ 明确拒绝（不静默返回 True）。"""
        target = tmp_path / "a.txt"
        target.write_text("x", encoding="utf-8")

        result = lib.install(str(target))

        assert result.ok is False
        assert "不支持" in result.message

    def test_dir_without_entry_reports_warnings(self, lib, tmp_path):
        src = tmp_path / "空"
        src.mkdir()

        result = lib.install(str(src))

        assert result.ok is False
        assert "SKILL.md" in result.message

    def test_register_bad_source_reports_warnings(self, lib, tmp_path):
        """`register`（引用模式）遇到解析不出入口的目录也要拒绝并说明原因。"""
        src = tmp_path / "无入口"
        src.mkdir()

        result = lib.register(str(src))

        assert result.ok is False
        assert result.message

    def test_register_save_failure(self, lib, tmp_path, monkeypatch):
        src = _skill_dir(tmp_path / "src", "引用技能")

        def boom(*_a, **_kw):
            raise OSError("只读")

        monkeypatch.setattr(lib, "_write_state", boom)

        result = lib.register(str(src))

        assert result.ok is False
        assert "状态" in result.message


class TestUninstallGuards:
    def test_ref_kind_only_unregisters(self, lib, tmp_path):
        """引用模式卸载只删登记 —— 不能去删别处的源目录。"""
        src = _skill_dir(tmp_path / "src", "引用技能")
        lib.register(str(src))
        lib.reload()
        key = lib.all_skills()[0].key

        result = lib.uninstall(key)

        assert result.ok is True
        assert src.exists(), "引用模式把源目录删了"

    def test_rmtree_failure_reported(self, lib, tmp_path, monkeypatch):
        src = _skill_dir(tmp_path / "src", "删不掉")
        lib.install(str(src))
        lib.reload()
        key = lib.all_skills()[0].key

        def boom(*_a, **_kw):
            raise OSError("文件被占用")

        monkeypatch.setattr(sl.shutil, "rmtree", boom)

        result = lib.uninstall(key)

        assert result.ok is False
        assert "删除失败" in result.message

    def test_state_save_failure_after_delete(self, lib, tmp_path, monkeypatch):
        """文件删了但状态存不上 ⇒ 要如实说"已删除但保存状态失败"。"""
        src = _skill_dir(tmp_path / "src", "删了但状态没好")
        lib.install(str(src))
        lib.reload()
        key = lib.all_skills()[0].key

        def boom(*_a, **_kw):
            raise OSError("只读")

        monkeypatch.setattr(lib, "_write_state", boom)

        result = lib.uninstall(key)

        assert result.ok is False
        assert "状态" in result.message


class TestPromptAndPreviewEdges:
    def test_prompt_skips_skill_without_block(self, lib, monkeypatch):
        """`to_prompt` 返回空串的技能不占预算（直接 continue）。"""
        _skill_dir(lib.skills_dir, "空块", body="---\nname: 空块\n---\n")
        lib.reload()
        lib.set_enabled(lib.all_skills()[0].key, True)
        monkeypatch.setattr(sl.Skill, "to_prompt", lambda self, max_chars=800: "")

        assert lib.prompt_context(text="写点东西") == ""

    def test_preview_unknown_key(self, lib):
        assert lib.preview("根本没有")["ok"] is False
