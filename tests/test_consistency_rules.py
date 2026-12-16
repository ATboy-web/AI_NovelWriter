"""连续性规则引擎（W2）：`app.domain.continuity_rules` + `app.consistency` 的规则拼装。

原有 `app.consistency` 只看"本章文本 + 角色档案"的句式（年龄/性别/阵营）；
新增三类**跨章状态**规则：
- 已死角色又在本章行动（critical → high）；
- 重要角色连续多章未在时间线出现（warning → low）；
- 时间线里出现晚于当前章的事件（warning → low）；
外加伏笔账本的沉睡条目（low）。

本文件既钉领域判据（纯函数、可穷举），也钉 `check_all` 的汇总形状，
以及旧 `check_chapter` / `format_issues` 不被新字段破坏。
"""

from __future__ import annotations

import json

import pytest

from app.domain import continuity_rules as cr
from app.domain.continuity_rules import (
    ABSENT_CORE_GAP,
    ABSENT_OTHER_GAP,
    RULE_ABSENT_CHARACTER,
    RULE_DEAD_CHARACTER_ACTIVE,
    RULE_DORMANT_FORESHADOW,
    RULE_IDS,
    RULE_TIMELINE_REGRESSION,
    character_last_seen,
    check_absent_character,
    check_dead_character_active,
    check_timeline_regression,
    death_chapter_of,
    is_character_dead,
)

# ============================================================ 领域规则：死亡状态


class TestDeathChapterDetection:
    def test_alive_or_unknown_is_none(self):
        assert death_chapter_of({"age": 20, "status": "正常"}) is None
        assert death_chapter_of(None) is None
        assert death_chapter_of("不是字典") is None

    def test_explicit_chapter_wins(self):
        assert death_chapter_of({"death_chapter": 12, "status": "死亡"}) == 12
        assert death_chapter_of({"died_chapter": "7"}) == 7

    def test_bool_is_not_a_chapter(self):
        """`True` 是 int 子类，不能当"第 1 章死亡"。"""
        assert death_chapter_of({"death_chapter": True}) is None
        assert death_chapter_of({"death_chapter": False}) is None
        assert death_chapter_of({"death_chapter": -3}) is None

    @pytest.mark.parametrize("field", ["status", "state", "life_status"])
    @pytest.mark.parametrize("value", ["死亡", "已死", "已故", "dead", "Deceased", "DIED"])
    def test_dead_tokens_detected(self, field, value):
        assert death_chapter_of({field: value}) == 0
        assert is_character_dead({field: value}) is True

    def test_alive_flags(self):
        assert death_chapter_of({"alive": False}) == 0
        assert death_chapter_of({"is_alive": False}) == 0
        assert death_chapter_of({"alive": True}) is None


class TestDeadCharacterRule:
    def test_reports_active_dead_character(self):
        chars = {"林风": {"status": "死亡", "death_chapter": 3}}

        issues = check_dead_character_active("林风推开门，走了进去。", chars, 5)

        assert len(issues) == 1
        issue = issues[0]
        assert issue["rule_id"] == RULE_DEAD_CHARACTER_ACTIVE
        assert issue["severity"] == "critical"
        assert issue["kind"] == "角色状态" and issue["character"] == "林风"
        assert issue["evidence"] == "林风推开门，走了进去。"
        assert "第 3 章已死亡" in issue["recorded"]
        assert issue["suggestion"]

    def test_death_chapter_itself_is_allowed(self):
        chars = {"林风": {"death_chapter": 3}}

        assert check_dead_character_active("林风推开门。", chars, 3) == []
        assert len(check_dead_character_active("林风推开门。", chars, 4)) == 1

    def test_unknown_death_chapter_counts_as_dead(self):
        chars = {"林风": {"status": "已故"}}

        issues = check_dead_character_active("林风推开门。", chars, 1)

        assert len(issues) == 1 and "档案：已死亡" in issues[0]["recorded"]

    @pytest.mark.parametrize(
        "guard", ["他回忆起林风的话。", "林风生前最爱这把剑。", "梦里林风又回来了。", "据说林风还活着。"]
    )
    def test_memory_guards_suppress_false_positive(self, guard):
        chars = {"林风": {"death_chapter": 2}}

        assert check_dead_character_active(guard, chars, 9) == []

    def test_custom_guards_can_be_empty(self):
        chars = {"林风": {"death_chapter": 2}}

        issues = check_dead_character_active("他回忆起林风。", chars, 9, guards=())

        assert len(issues) == 1

    def test_short_names_alive_chars_and_empty_text_skipped(self):
        chars = {"王": {"death_chapter": 1}, "李四": {"status": "正常"}}

        assert check_dead_character_active("王走了，李四也走了。", chars, 9) == []
        assert check_dead_character_active("", {"林风": {"death_chapter": 1}}, 9) == []
        assert check_dead_character_active("林风来了。", "不是字典", 9) == []

    def test_multiple_sentences_each_evidence(self):
        chars = {"林风": {"death_chapter": 1}}

        issues = check_dead_character_active("林风走进院子。风很大。\n林风又开口了！", chars, 5)

        assert [i["evidence"] for i in issues] == ["林风走进院子。", "林风又开口了！"]

    def test_newline_without_punctuation_still_splits_and_tail_is_checked(self):
        """换行本身也是断句符；句尾没有句末标点时最后一句也不能漏检。"""
        chars = {"林风": {"death_chapter": 1}}

        issues = check_dead_character_active("林风没有句号就换行\n林风还留在末尾没有标点", chars, 5)

        assert [i["evidence"] for i in issues] == ["林风没有句号就换行", "林风还留在末尾没有标点"]


class TestAbsentCharacterRule:
    def _chars(self):
        return {
            "林风": {"category": "主角"},
            "苏雪": {"category": "配角"},
            "老王": {"category": "无名小卒"},
            "黑煞": {"category": "配角", "faction": "反派"},
            "阿炳": {"category": "配角", "death_chapter": 2},
            "无名": {"category": "配角"},
        }

    def _events(self):
        return [
            {"chapter": 1, "event": "林风出场", "characters": ["林风", "苏雪", "老王"]},
            {"chapter": 2, "event": "黑煞现身", "character": "黑煞"},
            {"chapter": 3, "event": "阿炳死了", "characters": "阿炳"},
        ]

    def test_character_last_seen_merges_both_fields(self):
        assert character_last_seen(self._events()) == {"林风": 1, "苏雪": 1, "老王": 1, "黑煞": 2, "阿炳": 3}

    def test_bad_events_ignored(self):
        events = [None, "字符串", {"chapter": 0, "characters": ["甲"]}, {"chapter": "坏", "character": "乙"}]

        assert character_last_seen(events) == {}

    def test_core_and_other_thresholds(self):
        # 第 10 章：林风（主角，阈值 8）落后 9 章 ⇒ 报；苏雪/黑煞（阈值 12）落后 9/8 章 ⇒ 不报
        at_ten = check_absent_character(self._chars(), self._events(), 10)
        assert [i["character"] for i in at_ten] == ["林风"]

        # 第 16 章：苏雪落后 15 章、黑煞落后 14 章，双双超过 12
        issues = check_absent_character(self._chars(), self._events(), 16)
        by_name = {i["character"]: i for i in issues}

        assert set(by_name) == {"林风", "苏雪", "黑煞"}, f"不该报：无名小卒/已死/无记录；实际：{by_name}"
        assert by_name["林风"]["claimed"] == f"已连续 {16 - 1} 章未出场"
        assert by_name["黑煞"]["claimed"] == f"已连续 {16 - 2} 章未出场"
        assert all(i["severity"] == "warning" and i["rule_id"] == RULE_ABSENT_CHARACTER for i in by_name.values())
        assert "阈值 8" in by_name["林风"]["evidence"]
        assert "阈值 12" in by_name["苏雪"]["evidence"]

    def test_boundary_equal_to_threshold_not_reported(self):
        chars = {"林风": {"category": "主角"}}
        events = [{"chapter": 1, "characters": ["林风"]}]

        assert check_absent_character(chars, events, 1 + ABSENT_CORE_GAP) == []
        assert len(check_absent_character(chars, events, 1 + ABSENT_CORE_GAP + 1)) == 1

    def test_other_threshold_boundary(self):
        chars = {"苏雪": {"category": "配角"}}
        events = [{"chapter": 1, "characters": ["苏雪"]}]

        assert check_absent_character(chars, events, 1 + ABSENT_OTHER_GAP) == []
        assert len(check_absent_character(chars, events, 1 + ABSENT_OTHER_GAP + 1)) == 1

    def test_core_roles_include_protagonist_antagonist_and_faction(self):
        chars = {
            "甲": {"role": "protagonist"},
            "乙": {"role": "antagonist"},
            "丙": {"category": "女主角"},
            "丁": {"category": "反派"},
            "戊": {"category": "配角"},
        }
        events = [{"chapter": 1, "characters": list(chars)}]

        issues = check_absent_character(chars, events, 10)

        assert {i["character"] for i in issues} == {"甲", "乙", "丙", "丁"}, "只有非核心的「戊」用了 12 章阈值"

    def test_invalid_chapter_returns_empty(self):
        assert check_absent_character({"林风": {"category": "主角"}}, [], 0) == []
        assert check_absent_character({}, [], 99) == []
        assert check_absent_character("坏", [], 99) == []

    def test_malformed_character_entries_are_skipped(self):
        chars = {"": {"category": "主角"}, "坏值": "不是字典", "林风": {"category": "主角"}}
        events = [{"chapter": 1, "characters": ["林风"]}]

        issues = check_absent_character(chars, events, 30)

        assert [i["character"] for i in issues] == ["林风"]


class TestTimelineRegressionRule:
    def test_future_event_flagged(self):
        events = [{"chapter": 3, "event": "大战"}, {"chapter": 8, "event": "伏击"}, {"chapter": 5, "event": "抵达"}]

        issues = check_timeline_regression(events, 5)

        assert len(issues) == 1
        issue = issues[0]
        assert issue["rule_id"] == RULE_TIMELINE_REGRESSION
        assert issue["chapter"] == 8 and issue["severity"] == "warning"
        assert issue["claimed"] == "第 8 章的事件" and "只到第 5 章" in issue["recorded"]
        assert issue["evidence"] == "伏击"

    def test_event_without_text_gets_placeholder(self):
        issues = check_timeline_regression([{"chapter": 9}], 2)

        assert issues and issues[0]["evidence"] == "(无事件描述)"

    def test_past_events_and_bad_inputs_ignored(self):
        assert check_timeline_regression([{"chapter": 3, "event": "x"}], 0) == []
        assert check_timeline_regression([{"chapter": 0, "event": "x"}, "垃圾", None], 5) == []
        assert check_timeline_regression([], 5) == []


class TestRuleIdStability:
    def test_rule_ids_are_frozen(self):
        assert RULE_IDS == (
            "dead_character_active",
            "absent_character",
            "dormant_foreshadow",
            "timeline_regression",
        )
        assert RULE_DORMANT_FORESHADOW in RULE_IDS

    def test_constants(self):
        assert (ABSENT_CORE_GAP, ABSENT_OTHER_GAP) == (8, 12)
        assert cr.SEVERITY_CRITICAL == "critical" and cr.SEVERITY_WARNING == "warning" and cr.SEVERITY_INFO == "info"


# ============================================================ consistency 拼装


class TestSeverityMapping:
    def test_known_tokens(self):
        from app.consistency import normalize_severity

        assert normalize_severity("critical") == "high"
        assert normalize_severity("HIGH") == "high"
        assert normalize_severity("warning") == "low"
        assert normalize_severity("info") == "info"
        assert normalize_severity("莫名其妙") == "low"
        assert normalize_severity(None) == "low"

    def test_rule_ids_cover_both_universes(self):
        from app.consistency import RULE_IDS as ALL

        for rule_id in (
            "character_age",
            "character_gender",
            "character_faction",
            "timeline_sanity",
            *RULE_IDS,
        ):
            assert rule_id in ALL
        assert len(ALL) == len(set(ALL)) == 8


def _write_novel(tmp_path, characters=None, events=None):
    memory = tmp_path / "memory"
    (memory / "timeline").mkdir(parents=True, exist_ok=True)
    if characters is not None:
        (memory / "characters.json").write_text(json.dumps(characters, ensure_ascii=False), encoding="utf-8")
    if events is not None:
        (memory / "timeline" / "all.json").write_text(json.dumps(events, ensure_ascii=False), encoding="utf-8")


class TestCheckAllIntegration:
    def test_combines_all_sources_and_dedupes(self, tmp_path):
        from app.application.foreshadow_ledger import ForeshadowLedger
        from app.consistency import check_all

        _write_novel(
            tmp_path,
            characters={"林风": {"age": 20, "category": "主角", "status": "死亡", "death_chapter": 2}},
            events=[
                {"chapter": 1, "event": "林风出场", "characters": ["林风"]},
                {"chapter": 9, "event": "未来的事"},
            ],
        )
        ledger = ForeshadowLedger.open(tmp_path)
        ledger.add("沉睡的旧线索", 1)
        text = "林风今年六十岁。林风推门而入。"

        result = check_all(tmp_path, 5, text)

        rules_hit = set(result["rules"])
        assert {
            "character_age",
            RULE_DEAD_CHARACTER_ACTIVE,
            RULE_TIMELINE_REGRESSION,
            RULE_DORMANT_FORESHADOW,
        } <= rules_hit
        assert result["ok"] is False, "high 级问题存在时 ok 必为 False"
        summary = result["summary"]
        assert summary["total"] == summary["high"] + summary["low"] + summary["info"]
        assert summary["high"] >= 2, "年龄矛盾 + 已死角色出场"
        assert summary["low"] >= 2, "时间线倒挂 + 沉睡伏笔"
        assert result["checked"] == {
            "characters": True,
            "timeline": True,
            "foreshadow": True,
            "rules": True,
            "settings": "未检查（settings.json 尚未结构化）",
        }
        ids = [(i["rule_id"], i["evidence"], i["character"]) for i in result["issues"]]
        assert len(ids) == len(set(ids)), "同一规则同证据同角色不得重复"

    def test_rule_issue_duplicating_sentence_issue_is_dropped(self, tmp_path, monkeypatch):
        """领域规则若与句式检查报出同一 (rule_id, evidence, character)，只保留一条。"""
        from app import consistency

        def duplicate_of_age(*_a, **_kw):
            return [
                {
                    "kind": "角色状态",
                    "character": "林风",
                    "claimed": "重复",
                    "recorded": "重复",
                    "evidence": "林风今年六十岁。",
                    "severity": "warning",
                    "chapter": 3,
                    "note": "",
                    "rule_id": "character_age",
                    "suggestion": "",
                }
            ]

        monkeypatch.setattr(consistency.rules, "check_timeline_regression", duplicate_of_age)
        _write_novel(tmp_path, characters={"林风": {"age": 20, "category": "主角"}}, events=[])

        result = consistency.check_all(tmp_path, 3, "林风今年六十岁。")

        age_issues = [i for i in result["issues"] if i["rule_id"] == "character_age"]
        assert len(age_issues) == 1, "同一规则同证据同角色只能出现一次"

    def test_include_rules_false_skips_engine(self, tmp_path):
        from app.consistency import check_all

        _write_novel(tmp_path, characters={"林风": {"age": 20}}, events=[])

        result = check_all(tmp_path, 2, "林风今年六十岁。", include_rules=False)

        assert result["rules"] == ["character_age"]
        assert result["checked"]["rules"] is False
        assert result["checked"]["foreshadow"] is True

    def test_empty_novel_is_clean(self, tmp_path):
        from app.consistency import check_all

        result = check_all(tmp_path, 1, "没有任何问题的一章。")

        assert result["ok"] is True
        assert result["issues"] == [] and result["rules"] == []
        assert result["summary"] == {
            "total": 0,
            "high": 0,
            "low": 0,
            "info": 0,
            "characters_checked": 0,
            "timeline_events": 0,
        }

    def test_existing_chapter_shape_unchanged(self, tmp_path):
        """`check_chapter` 的旧形状是外部契约（面板与旧测试都读它）。"""
        from app.consistency import check_chapter

        _write_novel(tmp_path, characters={"林风": {"age": 20}}, events=[])

        result = check_chapter(tmp_path, 4, "林风今年六十岁。")

        assert set(result) == {"ok", "chapter", "issues", "summary", "checked"}
        assert set(result["issues"][0]) == {
            "kind",
            "character",
            "claimed",
            "recorded",
            "evidence",
            "severity",
            "chapter",
            "note",
            "rule_id",
            "suggestion",
        }
        assert result["issues"][0]["rule_id"] == "character_age"
        assert result["summary"]["info"] == 0 and result["summary"]["total"] == 1


class TestDormantForeshadowIssue:
    def test_no_ledger_returns_empty(self, tmp_path):
        from app.consistency import check_dormant_foreshadow

        assert check_dormant_foreshadow(tmp_path, 10) == []
        assert check_dormant_foreshadow(None, 10) == []

    def test_dormant_items_reported_as_low(self, tmp_path):
        from app.application.foreshadow_ledger import ForeshadowLedger
        from app.consistency import check_dormant_foreshadow

        ledger = ForeshadowLedger.open(tmp_path)
        ledger.add("旧线索", 1)
        ledger.add("刚埋的", 9)

        issues = check_dormant_foreshadow(tmp_path, 10)

        assert len(issues) == 1
        issue = issues[0]
        assert issue.kind == "伏笔" and issue.severity == "low"
        assert issue.character == "" and issue.evidence == "旧线索"
        assert issue.rule_id == RULE_DORMANT_FORESHADOW
        assert "已沉睡 9 章" in issue.recorded and "阈值 3 章" in issue.recorded
        assert issue.as_dict()["suggestion"].startswith("在后续章节安排回收")

    def test_max_idle_override(self, tmp_path):
        from app.application.foreshadow_ledger import ForeshadowLedger
        from app.consistency import check_dormant_foreshadow

        ForeshadowLedger.open(tmp_path).add("旧线索", 1)

        assert check_dormant_foreshadow(tmp_path, 10, max_idle=20) == []


class TestFormatIssuesRendering:
    def test_icons_labels_and_suggestion(self):
        from app.consistency import ConsistencyIssue, format_issues

        issues = [
            ConsistencyIssue(
                kind="角色状态",
                character="林风",
                claimed="本章登场行动",
                recorded="第 3 章已死亡",
                evidence="林风推开门。",
                severity="high",
                chapter=5,
                note="档案说死了",
                rule_id=RULE_DEAD_CHARACTER_ACTIVE,
                suggestion="改成回忆句式",
            ),
            ConsistencyIssue(
                kind="伏笔",
                character="",
                claimed="第 1 章埋设",
                recorded="已沉睡 9 章",
                evidence="旧线索",
                severity="low",
                chapter=5,
            ),
        ]
        text = format_issues(
            {
                "chapter": 5,
                "summary": {"high": 1, "low": 1, "info": 1, "characters_checked": 2, "timeline_events": 3},
                "checked": {"settings": "未检查（settings.json 尚未结构化）"},
                "issues": [i.as_dict() for i in issues],
            }
        )

        assert "结果：1 条疑似冲突 / 1 条待核对" in text
        assert "提示：1 条（不阻断）" in text, "info 级数量要单独说明"
        assert "[🔴疑似冲突] 角色状态 · 林风：本章登场行动（档案：第 3 章已死亡）" in text
        assert "    说明：档案说死了" in text and "    建议：改成回忆句式" in text
        assert "[🟡请核对] 伏笔 · 第 1 章埋设（档案：已沉睡 9 章）" in text, "无角色的条目不应出现「：」"
        assert "原句：旧线索" in text

    def test_clean_result_message(self):
        from app.consistency import format_issues

        text = format_issues({"chapter": 2, "issues": [], "summary": {}, "checked": {}})

        assert "✅ 未发现可定位的前后矛盾" in text
        assert "提示：" not in text


class TestRuleIssueConversion:
    def test_severity_and_chapter_converted(self):
        from app.consistency import _issue_from_rule

        issue = _issue_from_rule(
            {"kind": "时间线", "claimed": "x", "severity": "critical", "chapter": 7, "rule_id": "timeline_regression"},
            3,
        )

        assert issue.severity == "high" and issue.chapter == 7
        assert _issue_from_rule({"severity": "info"}, 3).severity == "info"
        assert _issue_from_rule({}, 3).chapter == 3
        assert _issue_from_rule({"chapter": 0}, 3).chapter == 3
