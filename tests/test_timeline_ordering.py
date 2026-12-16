"""W7：时间线「双序」（安放序 / 讲述序）与视图排序测试。

## 两个概念

- **安放序**（`story`）：事件放在第几章就按第几章排 —— 历史行为，也是默认；
- **讲述序**（`narrative`）：事件**被讲述**的次序，来自可选的 `narrative_order`；
  没设就回退章序（因此旧数据在两种排序下结果一致）。

排序**只作用于视图**（`ordered_events` / `chapter_axis` / `branch_tree` / `snapshot`），
不改任何存储字段；`as_dict()` 只在显式设了 `narrative_order` 时才写这个键，
旧事件写出的 JSON 与改动前逐字一致。
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.domain.timeline import (
    SORT_MODE_LABELS,
    SORT_MODES,
    SORT_NARRATIVE,
    SORT_STORY,
    event_chapter_of,
    narrative_order_of,
    normalize_narrative_order,
    normalize_sort_mode,
    sort_events,
)
from app.timeline_store import DEFAULT_WORLD_LINE, TimelineEvent, TimelineStore

# ============================================================ 夹具


def _write_page(novel_dir: Path, records: list[dict], page: int = 0) -> Path:
    timeline_dir = novel_dir / "memory" / "timeline"
    timeline_dir.mkdir(parents=True, exist_ok=True)
    path = timeline_dir / f"timeline_{page:03d}.json"
    path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    return path


def _write_world(novel_dir: Path, branches: list) -> None:
    timelines = novel_dir / "timelines"
    timelines.mkdir(parents=True, exist_ok=True)
    payload = {"name": "主线", "events": [], "chapters": [], "branches": branches}
    (timelines / DEFAULT_WORLD_LINE).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _seed_store(tmp_path: Path) -> TimelineStore:
    """四个事件：第 1 章两条（讲述序 4 与 2）、第 2 章一条（未设）、第 3 章一条（讲述序 1）。"""
    _write_page(
        tmp_path,
        [
            {"chapter": 1, "event": "甲", "timestamp": "2026-01-01T00:00:01", "narrative_order": 4},
            {"chapter": 1, "event": "乙", "timestamp": "2026-01-01T00:00:02", "narrative_order": 2},
            {"chapter": 2, "event": "丙", "timestamp": "2026-01-01T00:00:03"},
            {"chapter": 3, "event": "丁", "timestamp": "2026-01-01T00:00:04", "narrative_order": 1},
        ],
    )
    return TimelineStore(tmp_path)


# ============================================================ 讲述序归一


class TestNormalizeNarrativeOrder:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [(12, 12), ("12", 12), (" 12 ", 12), (12.0, 12), ("007", 7), ("+3", 3)],
    )
    def test_accepts_positive_whole_numbers(self, raw, expected):
        assert normalize_narrative_order(raw) == expected

    @pytest.mark.parametrize(
        "bad",
        [None, 0, -1, True, False, 12.5, 0.0, -2.0, "", "  ", "12.5", "abc", "0", "-3", [], {}, [12]],
    )
    def test_everything_else_is_treated_as_unspecified(self, bad):
        assert normalize_narrative_order(bad) is None


class TestNormalizeSortMode:
    def test_modes_and_labels_cover_each_other(self):
        assert set(SORT_MODES) == {SORT_STORY, SORT_NARRATIVE}
        assert set(SORT_MODE_LABELS) == set(SORT_MODES)
        assert all(SORT_MODE_LABELS[mode] for mode in SORT_MODES)

    @pytest.mark.parametrize(
        "raw", ["narrative", "NARRATIVE", "  Narr ", "讲述序", " 讲述序 ", "讲述", "narrative_order", "narr"]
    )
    def test_narrative_aliases(self, raw):
        assert normalize_sort_mode(raw) == SORT_NARRATIVE

    @pytest.mark.parametrize("raw", ["story", "STORY", "安放序", "", "  ", None, 3, ["narrative"], "乱写"])
    def test_fallback_is_story(self, raw):
        assert normalize_sort_mode(raw) == SORT_STORY


# ============================================================ 事件字段读取


class TestEventFieldAccess:
    def test_chapter_from_mapping_and_object(self):
        assert event_chapter_of({"chapter": 7}) == 7
        assert event_chapter_of({"chapter": "7"}) == 7
        assert event_chapter_of(TimelineEvent(chapter=9, event="x")) == 9

    @pytest.mark.parametrize(
        "bad",
        [{}, {"chapter": None}, {"chapter": True}, {"chapter": "第三章"}, {"chapter": []}, {"chapter": {}}],
    )
    def test_bad_chapter_becomes_zero(self, bad):
        assert event_chapter_of(bad) == 0

    def test_narrative_order_explicit_wins(self):
        assert narrative_order_of({"chapter": 9, "narrative_order": 2}) == 2
        assert narrative_order_of(TimelineEvent(chapter=9, event="x", narrative_order=2)) == 2
        assert narrative_order_of(SimpleNamespace(chapter=9, narrative_order="3")) == 3

    def test_narrative_order_falls_back_to_chapter(self):
        assert narrative_order_of({"chapter": 9}) == 9
        assert narrative_order_of({"chapter": 9, "narrative_order": 0}) == 9
        assert narrative_order_of(SimpleNamespace(chapter=4, narrative_order="bad")) == 4

    def test_missing_both_fields_gives_zero(self):
        assert narrative_order_of({}) == 0
        assert narrative_order_of(SimpleNamespace()) == 0


# ============================================================ 排序函数


class TestSortEvents:
    def test_story_order_sorts_by_chapter(self):
        events = [{"chapter": 3, "event": "c"}, {"chapter": 1, "event": "a"}, {"chapter": 2, "event": "b"}]
        assert [e["event"] for e in sort_events(events)] == ["a", "b", "c"]

    def test_story_order_is_stable_within_a_chapter(self):
        events = [{"chapter": 1, "event": "先"}, {"chapter": 1, "event": "后"}, {"chapter": 1, "event": "末"}]
        assert [e["event"] for e in sort_events(events, by=SORT_STORY)] == ["先", "后", "末"]

    def test_narrative_order_overrides_chapter(self):
        events = [
            {"chapter": 10, "event": "回忆", "narrative_order": 2},
            {"chapter": 2, "event": "现在", "narrative_order": 3},
            {"chapter": 1, "event": "开场"},
        ]
        expected = ["开场", "回忆", "现在"]
        assert [e["event"] for e in sort_events(events, by=SORT_NARRATIVE)] == expected
        assert [e["event"] for e in sort_events(events, by="讲述序")] == expected

    def test_narrative_order_ties_break_by_chapter(self):
        events = [
            {"chapter": 4, "event": "甲", "narrative_order": 1},
            {"chapter": 2, "event": "乙", "narrative_order": 1},
        ]
        assert [e["event"] for e in sort_events(events, by=SORT_NARRATIVE)] == ["乙", "甲"]

    def test_narrative_order_matches_story_when_unset(self):
        events = [{"chapter": 3, "event": "c"}, {"chapter": 1, "event": "a"}, {"chapter": 2, "event": "b"}]
        assert [e["event"] for e in sort_events(events, by=SORT_NARRATIVE)] == ["a", "b", "c"]

    def test_returns_new_list_and_does_not_mutate_input(self):
        events = [{"chapter": 2}, {"chapter": 1}]
        result = sort_events(events)
        assert result is not events
        assert [e["chapter"] for e in events] == [2, 1]
        assert [e["chapter"] for e in result] == [1, 2]

    def test_unknown_mode_falls_back_to_story(self):
        events = [{"chapter": 2}, {"chapter": 1}]
        assert [e["chapter"] for e in sort_events(events, by="whatever")] == [1, 2]

    def test_accepts_any_iterable(self):
        result = sort_events({"chapter": n} for n in (3, 1, 2))
        assert [e["chapter"] for e in result] == [1, 2, 3]

    def test_sorts_timeline_event_objects(self):
        events = [
            TimelineEvent(chapter=5, event="后", narrative_order=1),
            TimelineEvent(chapter=2, event="先"),
        ]
        assert [e.event for e in sort_events(events, by=SORT_NARRATIVE)] == ["后", "先"]
        assert [e.event for e in sort_events(events, by=SORT_STORY)] == ["先", "后"]


# ============================================================ 事件对象的讲述序字段


class TestTimelineEventNarrativeOrder:
    def test_default_is_none(self):
        assert TimelineEvent(chapter=1, event="x").narrative_order is None

    def test_from_record_reads_valid_value(self):
        event = TimelineEvent.from_record({"chapter": 3, "event": "x", "narrative_order": "7"})
        assert event.narrative_order == 7

    @pytest.mark.parametrize("bad", [None, 0, -2, "abc", True, 1.5])
    def test_from_record_ignores_bad_value(self, bad):
        event = TimelineEvent.from_record({"chapter": 3, "event": "x", "narrative_order": bad})
        assert event.narrative_order is None

    def test_as_dict_omits_key_when_unset(self):
        data = TimelineEvent(chapter=3, event="x").as_dict()
        assert "narrative_order" not in data, "未设讲述序时不落这个键（旧 JSON 形状不变）"

    def test_as_dict_includes_key_when_set(self):
        data = TimelineEvent(chapter=3, event="x", narrative_order=2).as_dict()
        assert data["narrative_order"] == 2

    def test_dict_round_trip_keeps_narrative_order(self):
        event = TimelineEvent(chapter=3, event="x", narrative_order=2)
        assert TimelineEvent.from_record(event.as_dict()) == event


# ============================================================ 存储视图排序


class TestStoreOrdering:
    def test_ordered_events_story_vs_narrative(self, tmp_path):
        store = _seed_store(tmp_path)
        assert [e.event for e in store.ordered_events()] == ["甲", "乙", "丙", "丁"]
        assert [e.event for e in store.ordered_events(by=SORT_NARRATIVE)] == ["丁", "乙", "丙", "甲"]
        assert [e.event for e in store.ordered_events(by="讲述序")] == ["丁", "乙", "丙", "甲"]

    def test_ordered_events_returns_new_list_each_call(self, tmp_path):
        store = _seed_store(tmp_path)
        first = store.ordered_events()
        second = store.ordered_events()
        assert first == second
        assert first is not second

    def test_chapter_axis_reorders_events_within_chapter_only(self, tmp_path):
        store = _seed_store(tmp_path)
        story_rows = store.chapter_axis()
        assert [row["chapter"] for row in story_rows] == [1, 2, 3], "章节轴恒按章号聚合"
        assert [e.event for e in story_rows[0]["events"]] == ["甲", "乙"]

        narrative_rows = store.chapter_axis(by=SORT_NARRATIVE)
        assert [row["chapter"] for row in narrative_rows] == [1, 2, 3]
        assert [e.event for e in narrative_rows[0]["events"]] == ["乙", "甲"]
        assert narrative_rows[0]["summary"] == "乙；甲", "摘要跟着章内排序走"

    def test_snapshot_forwards_sort_mode(self, tmp_path):
        store = _seed_store(tmp_path)
        story = store.snapshot()
        narrative = store.snapshot(by=SORT_NARRATIVE)

        assert [e.event for e in story.events] == ["甲", "乙", "丙", "丁"]
        assert [e.event for e in narrative.events] == ["丁", "乙", "丙", "甲"]
        assert [e.event for e in story.axis[0]["events"]] == ["甲", "乙"]
        assert story.stats == narrative.stats, "排序不影响统计"
        assert story.chronicle == narrative.chronicle


class TestBranchTreeOrdering:
    def test_story_order_is_by_chapter(self, tmp_path):
        _write_world(
            tmp_path,
            [
                {"chapter": 9, "decision": "九", "narrative_order": 1},
                {"chapter": 3, "decision": "三"},
            ],
        )
        tree = TimelineStore(tmp_path).branch_tree()
        assert [b["decision"] for b in tree[0]["branches"]] == ["三", "九"]

    def test_narrative_order_reorders_branches(self, tmp_path):
        _write_world(
            tmp_path,
            [
                {"chapter": 9, "decision": "九", "narrative_order": 1},
                {"chapter": 3, "decision": "三"},
            ],
        )
        tree = TimelineStore(tmp_path).branch_tree(by=SORT_NARRATIVE)
        assert [b["decision"] for b in tree[0]["branches"]] == ["九", "三"]

    def test_narrative_order_passed_through_only_when_valid(self, tmp_path):
        _write_world(
            tmp_path,
            [
                {"chapter": 3, "decision": "三", "narrative_order": "4"},
                {"chapter": 4, "decision": "四", "narrative_order": 0},
                {"chapter": 5, "decision": "五"},
            ],
        )
        branches = TimelineStore(tmp_path).branch_tree()[0]["branches"]
        by_decision = {b["decision"]: b for b in branches}
        assert by_decision["三"]["narrative_order"] == 4
        assert "narrative_order" not in by_decision["四"]
        assert "narrative_order" not in by_decision["五"]

    def test_non_dict_branch_entries_are_skipped(self, tmp_path):
        _write_world(tmp_path, ["坏", {"chapter": 2, "decision": "二"}])
        branches = TimelineStore(tmp_path).branch_tree(by=SORT_NARRATIVE)[0]["branches"]
        assert [b["decision"] for b in branches] == ["二"]

    def test_snapshot_branches_follow_sort_mode(self, tmp_path):
        _write_world(
            tmp_path,
            [
                {"chapter": 9, "decision": "九", "narrative_order": 1},
                {"chapter": 3, "decision": "三"},
            ],
        )
        snapshot = TimelineStore(tmp_path).snapshot(by=SORT_NARRATIVE)
        assert [b["decision"] for b in snapshot.branches[0]["branches"]] == ["九", "三"]


class TestBranchDirsForkFields:
    @staticmethod
    def _branch(parent: Path, branch_id: str, meta: dict) -> Path:
        branch = parent / "timelines" / f"branch_{branch_id}"
        (branch / "chapters").mkdir(parents=True, exist_ok=True)
        (branch / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        return branch

    def test_branch_dirs_maps_fork_fields(self, tmp_path):
        self._branch(
            tmp_path,
            "000",
            {
                "title": "回溯线",
                "origin_chapter": 3,
                "lineage": {
                    "kind": "branch",
                    "branch_id": "000",
                    "fork_kind": "time_travel",
                    "fork_trigger": "雨夜",
                },
            },
        )

        dirs = TimelineStore(tmp_path).branch_dirs()

        assert dirs[0]["fork_kind"] == "time_travel"
        assert dirs[0]["fork_trigger"] == "雨夜"
        assert dirs[0]["origin_chapter"] == 3

    def test_old_branch_without_fork_gives_empty_strings(self, tmp_path):
        self._branch(tmp_path, "001", {"title": "旧分支", "origin_chapter": 2})

        dirs = TimelineStore(tmp_path).branch_dirs()

        assert dirs[0]["fork_kind"] == ""
        assert dirs[0]["fork_trigger"] == ""


class TestSyncKeepsNarrativeOrder:
    def test_sync_writes_narrative_order_only_when_set(self, tmp_path):
        store = _seed_store(tmp_path)

        result = store.sync()

        assert result.written is True
        saved = json.loads((tmp_path / "timelines" / DEFAULT_WORLD_LINE).read_text(encoding="utf-8"))
        rows = {row["event"]: row for row in saved["events"]}
        assert rows["甲"]["narrative_order"] == 4
        assert rows["丁"]["narrative_order"] == 1
        assert "narrative_order" not in rows["丙"], "未设讲述序的事件不落这个键（旧形状）"
        # 读回来仍然是同一批事件（双序信息随记录往返）
        reread = {e.event: e for e in TimelineStore(tmp_path).read_memory_events()}
        assert reread["甲"].narrative_order == 4
        assert reread["丙"].narrative_order is None


# ============================================================ 面板行（分叉标签）


class TestPanelForkLabels:
    def test_timeline_branch_rows_shows_fork_kind(self):
        from app.ui.panels.timeline_panel import branch_rows

        rows = branch_rows(
            [],
            [
                {
                    "dir": "d",
                    "title": "回溯线",
                    "origin_chapter": 12,
                    "status": "pending",
                    "chapter_count": 2,
                    "openable": True,
                    "fork_kind": "time_travel",
                    "fork_trigger": "",
                }
            ],
        )

        assert rows[0][1][1] == "回溯 · 第12章分叉"

    def test_timeline_branch_rows_shows_trigger_too(self):
        from app.ui.panels.timeline_panel import branch_rows

        rows = branch_rows(
            [],
            [
                {
                    "dir": "d",
                    "title": "如果线",
                    "origin_chapter": 0,
                    "status": "",
                    "openable": True,
                    "fork_kind": "if_line",
                    "fork_trigger": "没签合同",
                }
            ],
        )

        assert rows[0][1][1] == "如果线 · 没签合同 · 分叉点未知"

    def test_timeline_branch_rows_keeps_old_text_without_fork(self):
        from app.ui.panels.timeline_panel import branch_rows

        rows = branch_rows([], [{"dir": "d", "title": "旧分支", "origin_chapter": 5, "status": "", "openable": True}])

        assert rows[0][1][1] == "第5章分叉"

    def test_lineage_rows_shows_fork_label(self):
        from app.ui.panels.lineage_panel import lineage_rows

        tree = [
            {
                "generation": 1,
                "title": "父代",
                "novel_dir": "/p",
                "branches": [
                    {
                        "branch_id": "000",
                        "title": "分支: 如果",
                        "origin_chapter": 8,
                        "openable": True,
                        "dir": "/p/timelines/branch_000",
                        "fork_kind": "if_line",
                        "fork_trigger": "假如没签那份合同",
                    }
                ],
            }
        ]

        detail = lineage_rows(tree)[1][1][2]

        assert detail == "如果线 · 假如没签那份合同 · 第8章分叉"

    def test_lineage_rows_keeps_old_text_without_fork(self):
        from app.ui.panels.lineage_panel import lineage_rows

        tree = [
            {
                "generation": 1,
                "title": "父代",
                "novel_dir": "/p",
                "branches": [{"branch_id": "000", "title": "分支", "origin_chapter": 2, "openable": True, "dir": "/d"}],
            }
        ]

        assert lineage_rows(tree)[1][1][2] == "第2章分叉"
