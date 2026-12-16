"""技能索引（`INDEX.md`）解析与「按需读取建议」测试。

## 守的是什么

1. **`INDEX.md` 只是声明**：解析必须只产出「分类 → 文件路径」，不读正文；
   外部链接 / 页内锚点 / 代码块里的示例都不能被当成技能文件引用。
2. **旧技能不受影响**：没有 `INDEX.md` 时 `Skill.index` 为空、告警不多一条。
3. **建议有依据**：`match_skill` 的 `suggested_files` 必须来自 `INDEX.md`，
   命中词相关的排前面，同分保持作者顺序；不预读文件正文。
4. **面板要看得见**：详情区展示「按需读取」与「解析告警」，匹配报告展示「建议先读」。
"""

from __future__ import annotations

from pathlib import Path

from test_skill_library import write_skill

from app.skill_library import (
    IndexEntry,
    MatchResult,
    Skill,
    _is_external_target,
    _looks_like_index_path,
    _missing_index_files,
    _normalize_index_path,
    _strip_index_note,
    match_skill,
    parse_index_markdown,
    parse_skill,
    suggest_read_files,
)
from app.ui.panels.skill_library_panel import match_report, skill_detail_lines


def _write(root: Path, rel: str, text: str = "x") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


INDEX_TEXT = """# 技能索引

## 写作阶段

- [去AI味规则](references/tone.md) — 成稿后清理
- `references/dialogue.md` 对话润色说明
- references/structure.md：结构检查

## 工具

- [检测脚本](scripts/detect.py)
- [官网](https://example.com/x) 外部链接不算
- [锚点](#写作阶段) 页内跳转不算
"""


class TestParseIndexMarkdown:
    def test_empty_text(self):
        assert parse_index_markdown("") == []

    def test_parses_categories_and_three_forms(self):
        entries = parse_index_markdown(INDEX_TEXT)
        assert [(e.category, e.path) for e in entries] == [
            ("写作阶段", "references/tone.md"),
            ("写作阶段", "references/dialogue.md"),
            ("写作阶段", "references/structure.md"),
            ("工具", "scripts/detect.py"),
        ]
        tone = entries[0]
        assert tone.title == "去AI味规则"
        assert tone.note == "成稿后清理"
        assert entries[1].title == "" and entries[1].note == "对话润色说明"
        assert entries[2].note == "结构检查"
        assert entries[3].title == "检测脚本"

    def test_as_dict_shape(self):
        data = parse_index_markdown(INDEX_TEXT)[0].as_dict()
        assert data == {
            "category": "写作阶段",
            "path": "references/tone.md",
            "title": "去AI味规则",
            "note": "成稿后清理",
        }

    def test_first_h1_is_title_and_later_h1_is_category(self):
        entries = parse_index_markdown("# 文档标题\n- references/a.md\n# 第二分类\n- references/b.md\n")
        assert [(e.category, e.path) for e in entries] == [
            ("", "references/a.md"),
            ("第二分类", "references/b.md"),
        ]

    def test_heading_without_any_entry_is_just_title(self):
        entries = parse_index_markdown("# 只有标题\n## 空分类\n")
        assert entries == []

    def test_fenced_code_block_skipped(self):
        text = "## 规则\n```markdown\n- [示例](references/fake.md)\n```\n- [真](references/real.md)\n"
        entries = parse_index_markdown(text)
        assert [e.path for e in entries] == ["references/real.md"]

    def test_dedupe_same_path_keeps_first(self):
        text = "## 规则\n- [一](references/a.md)\n- [二](references/a.md) 另一处说明\n- [三](REFERENCES/A.MD)\n"
        entries = parse_index_markdown(text)
        assert len(entries) == 1
        assert entries[0].title == "一"

    def test_anchor_target_keeps_file_path(self):
        entries = parse_index_markdown("## 规则\n- [小节](references/a.md#sec)\n")
        assert entries[0].path == "references/a.md"

    def test_angle_bracket_target_and_backslash_path(self):
        entries = parse_index_markdown("## 规则\n- [反斜杠](references\\win.md)\n- [尖括号](<references/angle.md>)\n")
        assert [e.path for e in entries] == ["references/win.md", "references/angle.md"]

    def test_link_with_anchor_only_skipped(self):
        assert parse_index_markdown("## 规则\n- [跳转](#rule)\n") == []

    def test_link_with_empty_target_skipped(self):
        assert parse_index_markdown("## 规则\n- [空](<>)\n") == []

    def test_backtick_non_path_then_bare_path(self):
        entries = parse_index_markdown("## 规则\n- `--fast` 见 references/a.md 参数说明\n")
        assert [e.path for e in entries] == ["references/a.md"]
        assert entries[0].note == "--fast 见 参数说明" or "参数说明" in entries[0].note

    def test_backtick_non_path_only_ignored(self):
        assert parse_index_markdown("## 规则\n- `--fast` 开关\n") == []

    def test_line_without_path_ignored(self):
        assert parse_index_markdown("## 规则\n- 这里只有纯说明文字\n") == []

    def test_empty_backtick_token_ignored(self):
        assert parse_index_markdown("## 规则\n- `   ` 空白\n") == []

    def test_link_title_in_brackets(self):
        entries = parse_index_markdown('## 规则\n- [标题](references/a.md "提示")\n')
        assert entries[0].title == "标题" and entries[0].path == "references/a.md"


class TestPathHelpers:
    def test_is_external_target(self):
        assert _is_external_target("") is True
        assert _is_external_target(None) is True
        assert _is_external_target("https://example.com") is True
        assert _is_external_target("http://x") is True
        assert _is_external_target("mailto:a@b.c") is True
        assert _is_external_target("#anchor") is True
        assert _is_external_target("//cdn/x") is True
        assert _is_external_target("references/a.md") is False

    def test_normalize_index_path(self):
        assert _normalize_index_path("./references/a.md") == "references/a.md"
        assert _normalize_index_path("././references/a.md") == "references/a.md"
        assert _normalize_index_path(" references\\a.md ") == "references/a.md"
        assert _normalize_index_path("<references/a.md>") == "references/a.md"
        assert _normalize_index_path("") == ""

    def test_looks_like_index_path(self):
        assert _looks_like_index_path("references/a.md") is True
        assert _looks_like_index_path("SKILL.md") is True
        assert _looks_like_index_path("--flag") is False
        assert _looks_like_index_path("v1.2") is False
        assert _looks_like_index_path("python references/a.md") is False
        assert _looks_like_index_path("https://x/a.md") is False
        assert _looks_like_index_path("/abs/a.md") is False
        assert _looks_like_index_path("") is False
        assert _looks_like_index_path("a\\b.md") is True

    def test_strip_index_note(self):
        assert _strip_index_note("- — 规则说明") == "规则说明"
        assert _strip_index_note("：说明 —") == "说明"
        assert _strip_index_note("") == ""

    def test_missing_index_files_handles_unsafe_and_dupes(self, tmp_path: Path):
        (tmp_path / "references").mkdir()
        (tmp_path / "references" / "ok.md").write_text("x", encoding="utf-8")
        entries = [
            IndexEntry(category="", path="references/ok.md"),
            IndexEntry(category="", path="references/ok.md"),
            IndexEntry(category="", path=""),
            IndexEntry(category="", path="/etc/passwd"),
            IndexEntry(category="", path="../escape.md"),
            IndexEntry(category="", path="references/gone.md"),
            IndexEntry(category="", path="references/gone.md"),
        ]
        assert _missing_index_files(tmp_path, entries) == ["/etc/passwd", "../escape.md", "references/gone.md"]


class TestParseSkillIndex:
    def test_without_index_keeps_old_shape(self, tmp_path: Path):
        skill = parse_skill(write_skill(tmp_path / "s"))
        assert skill.index == []
        assert not any("INDEX" in w for w in skill.warnings)
        assert skill.as_dict()["index"] == []

    def test_index_parsed_into_skill_and_dict(self, tmp_path: Path):
        root = write_skill(tmp_path / "s")
        for rel in ("references/tone.md", "references/dialogue.md", "references/structure.md"):
            _write(root, rel)
        _write(root, "INDEX.md", INDEX_TEXT)
        skill = parse_skill(root)
        assert [e.path for e in skill.index] == [
            "references/tone.md",
            "references/dialogue.md",
            "references/structure.md",
            "scripts/detect.py",
        ]
        assert not any("INDEX" in w for w in skill.warnings)
        data = skill.as_dict()
        assert data["index"][0]["path"] == "references/tone.md"

    def test_missing_referenced_files_warn(self, tmp_path: Path):
        root = write_skill(tmp_path / "s")
        _write(
            root,
            "INDEX.md",
            "## 分类\n- [a](references/a.md)\n- [b](references/b.md)\n- [c](references/c.md)\n- [d](references/d.md)\n",
        )
        skill = parse_skill(root)
        warnings = [w for w in skill.warnings if "INDEX.md" in w]
        assert len(warnings) == 1
        assert "references/a.md" in warnings[0]
        assert "等 4 个" in warnings[0]

    def test_three_missing_no_suffix(self, tmp_path: Path):
        root = write_skill(tmp_path / "s")
        _write(root, "INDEX.md", "## 分类\n- [a](references/a.md)\n- [b](references/b.md)\n- [c](references/c.md)\n")
        skill = parse_skill(root)
        warning = next(w for w in skill.warnings if "INDEX.md 引用" in w)
        assert "等" not in warning

    def test_index_without_entries_warns(self, tmp_path: Path):
        root = write_skill(tmp_path / "s")
        _write(root, "INDEX.md", "# 技能索引\n\n只有说明，没有任何文件列表。\n")
        skill = parse_skill(root)
        assert any("未解析出任何文件条目" in w for w in skill.warnings)

    def test_read_error_warns(self, tmp_path: Path, monkeypatch):
        root = write_skill(tmp_path / "s")
        _write(root, "INDEX.md", INDEX_TEXT)
        original = Path.read_text

        def fake_read_text(self, *args, **kwargs):
            if self.name == "INDEX.md":
                raise OSError("磁盘坏了")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", fake_read_text)
        skill = parse_skill(root)
        assert any("读取 INDEX.md 失败" in w for w in skill.warnings)


def _indexed_skill() -> Skill:
    return Skill(
        key="demo",
        name="示例",
        triggers=["去AI味"],
        index=[
            IndexEntry(category="结构", path="references/structure.md", title="结构检查"),
            IndexEntry(category="去AI味", path="references/tone.md", title="去AI味规则"),
            IndexEntry(category="去AI味", path="references/tone.md", title="重复条目，应被去掉"),
            IndexEntry(category="对话", path="references/dialogue.md", title="对话润色"),
        ],
    )


class TestSuggestReadFiles:
    def test_no_index_returns_empty(self):
        assert suggest_read_files(Skill(key="k", name="K"), ["去AI味"]) == ()

    def test_limit_zero_returns_empty(self):
        assert suggest_read_files(_indexed_skill(), ["去AI味"], limit=0) == ()

    def test_hit_related_entry_ranks_first_and_dupes_removed(self):
        picked = suggest_read_files(_indexed_skill(), ["去AI味"])
        assert picked == ("references/tone.md", "references/structure.md", "references/dialogue.md")

    def test_limit_caps_result(self):
        assert suggest_read_files(_indexed_skill(), ["去AI味"], limit=1) == ("references/tone.md",)

    def test_blank_hits_keep_author_order(self):
        assert suggest_read_files(_indexed_skill(), ["", "  "], limit=2) == (
            "references/structure.md",
            "references/tone.md",
        )

    def test_no_hits_keep_author_order(self):
        assert suggest_read_files(_indexed_skill())[0] == "references/structure.md"


class TestMatchSuggestion:
    def test_match_carries_suggested_files(self):
        result = match_skill(_indexed_skill(), "请帮我把这段稿子去AI味")
        assert result.reasons == ("去AI味",)
        assert result.suggested_files[0] == "references/tone.md"

    def test_match_without_hits_still_returns_index_order(self):
        result = match_skill(_indexed_skill(), "完全无关的技术文档")
        assert result.score == 0.0
        assert result.suggested_files[0] == "references/structure.md"

    def test_no_index_no_suggestion(self):
        skill = Skill(key="k", name="K", triggers=["去AI味"], index=[])
        result = match_skill(skill, "去AI味")
        assert result.suggested_files == ()

    def test_match_result_as_dict_has_suggested_files(self):
        data = MatchResult(key="k", score=0.5, reasons=("x",), suggested_files=("a.md",)).as_dict()
        assert data["suggested_files"] == ["a.md"]
        assert MatchResult(key="k", score=0.5).as_dict()["suggested_files"] == []


class TestPanelShowsIndex:
    def test_detail_lines_show_read_plan_and_warnings(self):
        info = {
            "index": [
                {"category": "写作", "path": "references/a.md"},
                {"category": "写作", "path": "references/b.md"},
                {"category": "", "path": "references/c.md"},
            ],
            "warnings": ["告警一", "告警二", "告警三", "告警四"],
        }
        lines = dict(skill_detail_lines(info))
        plan = lines["按需读取"]
        assert "写作" in plan and "未分类" in plan
        assert "references/a.md" in plan
        assert "先读索引里列出的文件" in plan
        assert "告警一" in lines["解析告警"] and "等 4 条" in lines["解析告警"]

    def test_detail_lines_short_index_no_suffix(self):
        info = {"index": [{"category": "写作", "path": "references/a.md"}], "warnings": ["只有一条"]}
        lines = dict(skill_detail_lines(info))
        assert "等" not in lines["按需读取"]
        assert "等" not in lines["解析告警"]
        assert lines["解析告警"] == "只有一条"

    def test_detail_lines_without_index_omits_line(self, tmp_path: Path):
        info = parse_skill(write_skill(tmp_path / "s")).as_dict()
        lines = dict(skill_detail_lines(info))
        assert "按需读取" not in lines
        assert "解析告警" not in lines

    def test_match_report_shows_suggested_files(self):
        text = match_report(
            [MatchResult(key="demo", score=0.5, reasons=("去AI味",), suggested_files=("references/tone.md",))],
            {"demo": "示例"},
            300,
        )
        assert "建议先读：references/tone.md" in text

    def test_match_report_without_suggestion_unchanged(self):
        text = match_report([MatchResult(key="k", score=0.2)], {"k": "K"}, 10)
        assert "建议先读" not in text
