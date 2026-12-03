"""`app.biography` 的**直接**测试：这个模块是纯逻辑，必须能独立验证。

此前它只有 40% 的行被"直接"覆盖，其余靠传记面板的集成测试顺带跑到。
而这里的函数全都是**纯函数 + 落盘读写**，完全可以自足测完；不测的后果是
提示词悄悄少了几类材料（"输入太薄"的老问题会复发），而界面看起来一切正常。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from app.biography import (
    BIOGRAPHIES_DIR,
    STORIES_DIR,
    build_biography_prompt,
    character_rows,
    filter_characters,
    load_biography_json,
    material_summary,
    read_story_arcs,
    split_sections,
    story_arcs_from_sections,
    structured_biography,
)

CHARS = {
    "张三": {
        "category": "主角",
        "faction": "正道",
        "importance": 9,
        "biography": "已写",
        "personality": "沉稳",
        "background": "出身寒门",
        "goal": "复仇",
        "relationship_to_main": "本人",
    },
    "李四": {"category": "配角", "faction": "中立", "importance": 3, "biography_file": "lisi.json"},
    "王五": {"category": "配角", "faction": "正道", "importance": 7},
    "赵六": "不是字典",
}


# ------------------------------------------------------------------ 筛选


class TestFilterCharacters:
    def test_no_conditions_keeps_all(self):
        assert set(filter_characters(CHARS)) == {"张三", "李四", "王五", "赵六"}

    def test_keyword_matches_name(self):
        assert set(filter_characters(CHARS, keyword="张")) == {"张三"}

    def test_keyword_matches_background(self):
        """关键词也要匹配设定摘要 —— 只匹配名字会漏掉"记得设定但记不得名字"。"""
        assert set(filter_characters(CHARS, keyword="寒门")) == {"张三"}

    def test_keyword_matches_personality_goal_relationship(self):
        for kw in ("沉稳", "复仇", "本人"):
            assert set(filter_characters(CHARS, keyword=kw)) == {"张三"}, kw

    def test_keyword_case_insensitive_and_stripped(self):
        chars = {"Alice": {"background": "From The North"}}
        assert set(filter_characters(chars, keyword="  NORTH ")) == {"Alice"}

    def test_category_filter(self):
        assert set(filter_characters(CHARS, category="配角")) == {"李四", "王五"}

    def test_faction_filter(self):
        assert set(filter_characters(CHARS, faction="正道")) == {"张三", "王五"}

    def test_only_with_biography_accepts_file_or_text(self):
        """`biography`（正文）与 `biography_file`（外部文件）都算"有传记"。"""
        assert set(filter_characters(CHARS, only_with_biography=True)) == {"张三", "李四"}

    def test_non_dict_entry_treated_as_empty(self):
        result = filter_characters(CHARS, category="主角")
        assert "赵六" not in result


# ------------------------------------------------------------------ 表格行


class TestCharacterRows:
    def test_sorted_by_importance_desc_then_name(self):
        rows = character_rows({"乙": {"importance": 3}, "甲": {"importance": 3}, "丙": {"importance": 9}})

        # 同重要度按角色名（码位序）：乙(U+4E59) 在 甲(U+7532) 之前
        assert [r[1][0] for r in rows] == ["丙", "乙", "甲"]

    def test_iid_prefixed(self):
        assert character_rows({"张三": {}})[0][0] == "ch张三"

    def test_missing_fields_use_placeholder(self):
        row = character_rows({"张三": {}})[0][1]

        assert row[1:] == ("—", "—", "5", "—")

    def test_non_numeric_importance_does_not_crash(self):
        """重要度被手改成非数字 ⇒ 排序按默认 5，显示仍保留原值（不吞用户内容）。"""
        rows = character_rows({"甲": {"importance": "很高"}, "乙": {"importance": 9}})

        assert [r[1][0] for r in rows] == ["乙", "甲"]
        assert rows[1][1][3] == "很高"

    def test_non_dict_entry_rendered_as_placeholders(self):
        """值不是字典（characters.json 被手改坏）⇒ 渲染成占位符，不是白屏。"""
        rows = character_rows({"赵六": "不是字典"})

        assert rows[0][1] == ("赵六", "—", "—", "5", "—")

    def test_biography_marker(self):
        rows = dict((r[1][0], r[1][4]) for r in character_rows(CHARS))

        assert rows["张三"] == "✓"
        assert rows["李四"] == "✓"
        assert rows["王五"] == "—"


# ------------------------------------------------------------------ 素材摘要


class TestMaterialSummary:
    def test_empty_materials_warn(self):
        text = material_summary([], [])

        assert "素材：无" in text and "偏泛" in text

    def test_counts_rendered(self):
        text = material_summary([1, 2], [object(), object()], [{"content": "x"}])

        assert "出场章节 2 章" in text and "（1、2）" in text
        assert "相关事件 2 条" in text
        assert "记忆检索命中 1 段" in text

    def test_story_arcs_line_only_when_present(self):
        assert "手工故事线" not in material_summary([1], [])
        assert "手工故事线 2 段" in material_summary([1], [], story_arcs=[{}, {}])

    def test_long_chapter_list_truncated(self):
        """章节号超过 8 个要打省略号 —— 否则 286 章会把侧栏撑爆。"""
        text = material_summary(list(range(1, 12)), [])

        assert "…" in text
        assert "11" not in text.split("（")[1].split("）")[0]


# ------------------------------------------------------------------ 提示词


class TestBuildBiographyPrompt:
    def test_renders_profile_fields(self):
        text = build_biography_prompt("张三", CHARS["张三"], word_count=800)

        assert "「张三」" in text and "约 800 字" in text
        assert "- 分类：主角" in text
        assert "- 性格：沉稳" in text

    def test_falsy_fields_skipped(self):
        text = build_biography_prompt("甲", {"age": 0, "gender": ""})

        assert "- 年龄" not in text and "- 性别" not in text

    def test_weapon_mapping_rendered(self):
        text = build_biography_prompt("甲", {"weapon": {"name": "青锋", "quality": "上品"}})

        assert "- 武器：青锋（上品）" in text

    def test_events_from_mapping_and_object(self):
        events = [{"chapter": 2, "event": "入门"}, SimpleNamespace(chapter=3, event="试炼")]

        text = build_biography_prompt("甲", {}, events=events)

        assert "- 第2章：入门" in text
        assert "- 第3章：试炼" in text

    def test_story_arcs_included_with_warning(self):
        text = build_biography_prompt("甲", {}, story_arcs=[{"title": "出身", "content": "寒门"}])

        assert "须保持一致" in text
        assert "- 出身：寒门" in text

    def test_non_mapping_arcs_ignored(self):
        text = build_biography_prompt("甲", {}, story_arcs=["不是字典"])

        assert "作者手写的既有故事线" not in text

    def test_anchors_included_and_truncated(self):
        text = build_biography_prompt("甲", {}, anchors=[{"content": "片段" * 400}])

        assert "从已写正文检索到的片段" in text
        assert len(text) < 3000, "anchor 没有按 600 字截断"


# ------------------------------------------------------------------ 分段


class TestSplitSections:
    def test_empty_text(self):
        assert split_sections("") == []
        assert split_sections("   \n\n") == []

    def test_no_heading_single_section(self):
        sections = split_sections("第一段\n\n第二段")

        assert sections == [{"id": "sec1", "title": "正文", "content": "第一段\n\n第二段"}]

    def test_headings_split(self):
        sections = split_sections("## 出身\n寒门\n\n## 转折\n入门")

        assert [s["title"] for s in sections] == ["出身", "转折"]
        assert sections[1]["content"] == "入门"
        assert sections[1]["id"] == "sec2"

    def test_empty_heading_falls_back_to_default_title(self):
        sections = split_sections("##\n正文内容")

        assert sections[0]["title"] == "正文"

    def test_blank_chunk_dropped(self):
        """两个标题之间没内容 ⇒ 不产出空段（否则 story_arcs 会出现空条目）。"""
        sections = split_sections("## 甲\n\n## 乙\n内容")

        assert [s["title"] for s in sections] == ["乙"]


class TestStoryArcsFromSections:
    def test_converts_and_filters_empty(self):
        arcs = story_arcs_from_sections(
            [{"title": "甲", "content": "内容"}, {"title": "乙", "content": "  "}, {"content": "无标题"}]
        )

        assert arcs == [{"title": "甲", "content": "内容"}, {"title": "", "content": "无标题"}]


# ------------------------------------------------------------------ 结构化


class TestStructuredBiography:
    def test_defaults(self):
        data = structured_biography("张三", [])

        assert data["name"] == "张三"
        assert data["version"] == 1
        assert data["sections"] == []
        assert data["arcs"] == []
        assert data["sources"] == {"chapters": [], "timeline_events": [], "anchors": []}

    def test_sources_passed_through(self):
        data = structured_biography(
            "甲",
            [{"id": "sec1"}],
            sources={"arcs": ["出身"], "chapters": [1, 2], "timeline_events": ["e"], "anchors": ["a"]},
            provider="deepseek",
            model="chat",
            tokens=120,
            generated_at="2026-12-03",
        )

        assert data["arcs"] == ["出身"]
        assert data["sources"]["chapters"] == [1, 2]
        assert (data["provider"], data["model"], data["tokens"]) == ("deepseek", "chat", 120)


# ------------------------------------------------------------------ 落盘读取


class TestReadStoryArcs:
    def test_guard_without_dir_or_name(self):
        assert read_story_arcs("", "") == {"name": "", "story_arcs": [], "notes": ""}

    def test_missing_file_defaults(self, tmp_path):
        assert read_story_arcs(tmp_path, "张三")["story_arcs"] == []

    def test_valid_file_filled_with_defaults(self, tmp_path):
        path = tmp_path / STORIES_DIR / "张三.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"story_arcs": [{"title": "出身"}]}), encoding="utf-8")

        data = read_story_arcs(tmp_path, "张三")

        assert data["name"] == "张三", "缺失的 name 没有按角色名补上"
        assert data["notes"] == ""

    def test_corrupt_file_defaults(self, tmp_path):
        path = tmp_path / STORIES_DIR / "张三.json"
        path.parent.mkdir(parents=True)
        path.write_text("{ 坏", encoding="utf-8")

        assert read_story_arcs(tmp_path, "张三")["story_arcs"] == []


class TestLoadBiographyJson:
    def test_guard_without_dir_or_name(self):
        assert load_biography_json(None, "张三") is None

    def test_valid(self, tmp_path):
        path = tmp_path / BIOGRAPHIES_DIR / "张三.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"name": "张三", "sections": []}), encoding="utf-8")

        assert load_biography_json(tmp_path, "张三")["name"] == "张三"

    def test_corrupt_returns_none(self, tmp_path):
        path = tmp_path / BIOGRAPHIES_DIR / "张三.json"
        path.parent.mkdir(parents=True)
        path.write_text("{ 坏", encoding="utf-8")

        assert load_biography_json(tmp_path, "张三") is None, "损坏的传记被当成有效数据返回"
