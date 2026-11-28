"""`skill_library` 剩 13 行：数据形状、折叠块、场景去重、权重归一。

## 为什么这些尾巴值得补

| 项 | 缺失后果 |
|---|---|
| `SkillFile.as_dict` | 面板列资源文件时字段名漂移 |
| frontmatter 折叠块（`description: >`） | 多行描述被截成一行（触发词丢失） |
| 场景去重 | 同一场景重复计入 ⇒ 匹配权重虚高 |
| `_match_terms` 的触发词权重 | 排序退化成"按字数" |
| 安装/登记时的 `warnings` 分支 | 用户只知道"装失败"，不知道为什么 |
| 卸载越界守卫 | 状态文件被改成 `..` 就能删到库外 |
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


class TestSkillFileShape:
    def test_as_dict(self):
        data = sl.SkillFile(path="scripts/run.py", role="script", size=42).as_dict()

        assert data == {"path": "scripts/run.py", "role": "script", "size": 42}

    def test_classify_empty_parts(self):
        """`rel` 没有组成部分时给 `other`（不抛）。"""
        result = sl._classify_file(Path("."), 5)

        assert result.role == "other"


class TestFrontmatterBlocks:
    def test_folded_block_keeps_all_lines(self):
        """`description: >` 之后的缩进行要拼起来 —— 只取第一行会丢触发词。"""
        text = "---\nname: x\ndescription: >\n  第一句\n  第二句\n---\n正文\n"

        meta, body, _warnings = sl.parse_frontmatter(text)

        assert "第一句" in meta["description"]
        assert "第二句" in meta["description"]
        assert body.strip() == "正文"

    def test_literal_block_marker(self):
        text = "---\nname: x\ndescription: |\n  甲\n  乙\n---\n"

        meta, _body, _warnings = sl.parse_frontmatter(text)

        assert "甲" in meta["description"] and "乙" in meta["description"]

    def test_key_without_value(self):
        """`key:` 后面直接跟下一个 key ⇒ 值为空串，不能丢这个 key。"""
        text = "---\nname: x\ntags:\nversion: 1.0\n---\n"

        meta, _body, _warnings = sl.parse_frontmatter(text)

        assert meta["tags"] == ""
        assert meta["version"] == "1.0"

    def test_quoted_value_unwrapped(self):
        text = '---\nname: "带引号"\n---\n'

        meta, _body, _warnings = sl.parse_frontmatter(text)

        assert meta["name"] == "带引号"

    def test_comment_lines_skipped(self):
        text = "---\n# 注释\nname: x\n---\n"

        meta, _body, warnings = sl.parse_frontmatter(text)

        assert meta["name"] == "x"
        assert warnings == []


class TestScenarioDedup:
    def test_description_and_section_same_title(self):
        """description 里的场景与章节标题重复时只留一份。"""
        description = "适用于改稿。"
        sections = [{"title": "适用于改稿", "body": ""}, {"title": "适用于改稿", "body": ""}]

        scenarios = sl.extract_scenarios(description, sections)

        assert len(scenarios) == len(set(scenarios))

    def test_section_without_hint_ignored(self):
        sections = [{"title": "附录", "body": ""}]

        assert sl.extract_scenarios("", sections) == []


class TestMatchWeights:
    def _skill(self, tmp_path) -> sl.Skill:
        skill = sl.parse_skill(_skill_dir(tmp_path))
        skill.triggers = ["改稿"]
        skill.scenarios = ["适用于长篇小说改稿"]
        return skill

    def test_trigger_outweighs_rule_title(self, tmp_path):
        """触发词权重 3.0 > 规则标题 1.0 —— 否则排序等于按字数。"""
        skill = self._skill(tmp_path)
        skill.scenarios = []
        skill.rules = []

        hit_trigger = sl.match_skill(skill, "帮我改稿")
        skill.triggers = []
        empty = sl.match_skill(skill, "帮我改稿")

        assert hit_trigger.score > empty.score

    def test_scenario_token_matched(self, tmp_path):
        """场景句按标点切词，2~12 字的分词才进匹配表。

        `适用于长篇小说改稿`（9 字）会被 `，,、（）()：:。；;` 切成一整段 ⇒ 可匹配。
        """
        skill = self._skill(tmp_path)
        skill.triggers = []
        skill.scenarios = ["长篇小说改稿", "适用于连载"]

        result = sl.match_skill(skill, "长篇小说改稿求助")

        assert result.score > 0, "场景分词没有被纳入匹配表"


class TestStateReadFailures:
    def test_registry_not_dict(self, lib):
        lib.registry_file.parent.mkdir(parents=True, exist_ok=True)
        lib.registry_file.write_text("[]", encoding="utf-8")

        assert lib._read_state() == {}

    def test_registry_missing(self, lib):
        assert lib._read_state() == {}


class TestInstallWarningBranches:
    def test_install_dir_with_unparsable_entry(self, lib, tmp_path):
        """目录里有 `SKILL.md` 但解析不出入口 ⇒ 把 warnings 原样报给用户。"""
        src = tmp_path / "坏包"
        src.mkdir()
        (src / "SKILL.md").write_bytes(b"\xff\xfe" + "无效".encode("utf-16-le"))
        real = sl.parse_skill

        def fake(path):
            skill = real(path)
            skill.entry = None
            skill.warnings = ["入口文件损坏"]
            return skill

        lib_parse = sl.parse_skill
        sl.parse_skill = fake
        try:
            result = lib.install(str(src))
        finally:
            sl.parse_skill = lib_parse

        assert result.ok is False
        assert "入口文件损坏" in result.message

    def test_register_with_unparsable_entry(self, lib, tmp_path):
        src = tmp_path / "坏包2"
        src.mkdir()
        (src / "SKILL.md").write_text("", encoding="utf-8")
        real = sl.parse_skill

        def fake(path):
            skill = real(path)
            skill.entry = None
            skill.warnings = ["没有可注入内容"]
            return skill

        sl.parse_skill = fake
        try:
            result = lib.register(str(src))
        finally:
            sl.parse_skill = real

        assert result.ok is False
        assert "没有可注入内容" in result.message


class TestResultAsDict:
    def test_skill_result_as_dict(self):
        """`SkillResult.as_dict` 是面板统一处理结果的对象契约（与 PluginResult 同形）。"""
        data = sl.SkillResult(ok=True, message="好了", skill_key="demo").as_dict()

        assert data["ok"] is True
        assert data["skill_key"] == "demo"


class TestFrontmatterMultiKey:
    def test_two_keys_in_a_row(self):
        """连续两个 key ⇒ 第一个走 `flush()` 落库，第二个继续收集。

        不覆盖这条，折叠块与普通值混写时第一段会被悄悄吃掉。
        """
        text = "---\nname: x\nversion: 1.0\n---\n"

        meta, _body, _warnings = sl.parse_frontmatter(text)

        assert meta == {"name": "x", "version": "1.0"}

    def test_block_then_plain_key(self):
        text = "---\ndescription: >\n  甲\n  乙\nname: x\n---\n"

        meta, _body, _warnings = sl.parse_frontmatter(text)

        assert "甲" in meta["description"]
        assert meta["name"] == "x"


class TestScenarioAppend:
    def test_scenario_from_section_title(self):
        scenarios = sl.extract_scenarios("", [{"title": "适用场景：长篇改稿", "body": ""}])

        assert scenarios == ["适用场景：长篇改稿"]


class TestClassifyRoles:
    @pytest.mark.parametrize(
        ("rel", "role"),
        [
            ("assets/logo.png", "asset"),
            ("images/a.png", "asset"),
            ("examples/demo.md", "example"),
            ("docs/x.md", "reference"),
            ("README.md", "doc"),
        ],
    )
    def test_role_by_directory(self, rel, role):
        assert sl._classify_file(Path(rel), 10).role == role


class TestStateWrongShape:
    def test_skills_not_dict(self, lib):
        """`{"skills": []}` 这种半坏结构 ⇒ 当成空状态，而不是抛。"""
        lib.registry_file.parent.mkdir(parents=True, exist_ok=True)
        lib.registry_file.write_text(json.dumps({"skills": []}), encoding="utf-8")

        assert lib._read_state() == {}


class TestUninstallOutsidePath:
    def test_target_outside_skills_dir_refused(self, lib, tmp_path):
        """🔴 `key` 来自可手改的状态文件 —— 越界必须拒绝删除。"""
        _skill_dir(lib.skills_dir, "正常")
        lib.reload()
        outside = tmp_path / "outside"
        outside.mkdir()

        # 直接往内部表塞一条会越界的 key（模拟状态文件被改成 `../outside`）
        skill = lib.all_skills()[0]
        escaped = sl.Skill(key="../outside", name="越界", root=outside, mode="copy")
        lib._skills["../outside"] = escaped
        assert skill is not None

        result = lib.uninstall("../outside")

        assert result.ok is False
        assert "拒绝删除" in result.message
        assert outside.exists()
