"""W7：世界线分叉元数据（`fork_kind` / `fork_trigger`）的领域与用例测试。

## 锁住什么

- `fork_kind` 是**受控词表**（`branch | time_travel | if_line | dream`）：
  大小写 / 空白容忍，未知值归一为空串（不保留自由发挥的字符串）；
- `fork_trigger` 是自由文本（原因），不做词表校验；
- 两个字段**都有默认值**：旧分支 meta 没有这两个键 → 读出来是空串，
  `LineageRecord.as_dict()` 往返相等（旧数据零迁移）；
- 分叉信息写在 `meta.lineage` 里；`describe_branch` 同时认 `lineage` 内与顶层
  （作者手写的旧 meta 可能放顶层），且 `lineage` 里出现过该键时以它为准。
"""

from __future__ import annotations

import pytest

from app.application import ListBranches
from app.domain import describe_branch
from app.domain.lineage import (
    FORK_KIND_LABELS,
    FORK_KINDS,
    LineageRecord,
    build_branch_record,
    describe_fork,
    fork_label,
    normalize_fork_kind,
)


class TestNormalizeForkKind:
    @pytest.mark.parametrize("kind", FORK_KINDS)
    def test_every_controlled_kind_is_accepted(self, kind):
        assert normalize_fork_kind(kind) == kind

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("TIME_TRAVEL", "time_travel"),
            ("  If_Line  ", "if_line"),
            ("\tdream\n", "dream"),
            ("Branch", "branch"),
        ],
    )
    def test_case_and_whitespace_are_tolerated(self, raw, expected):
        assert normalize_fork_kind(raw) == expected

    @pytest.mark.parametrize(
        "bad",
        ["multiverse", "time travel", "回溯", "", "   ", None, 3, ["time_travel"], {"kind": "dream"}],
    )
    def test_unknown_or_non_string_becomes_empty(self, bad):
        assert normalize_fork_kind(bad) == ""

    def test_label_table_covers_every_kind(self):
        assert set(FORK_KIND_LABELS) == set(FORK_KINDS)
        assert all(FORK_KIND_LABELS[k] for k in FORK_KINDS)


class TestForkLabelAndDescription:
    def test_label_of_known_kind(self):
        assert fork_label("time_travel") == "回溯"
        assert fork_label(" IF_LINE ") == "如果线"

    @pytest.mark.parametrize("bad", ["", "unknown", None, 5])
    def test_label_of_unknown_kind_is_empty(self, bad):
        assert fork_label(bad) == ""

    def test_describe_joins_label_and_trigger(self):
        assert describe_fork("time_travel", "那场雨没停") == "回溯 · 那场雨没停"

    def test_describe_label_only(self):
        assert describe_fork("dream", "") == "梦境"
        assert describe_fork("dream", "   ") == "梦境"

    def test_describe_trigger_only_when_kind_unknown(self):
        assert describe_fork("", "作者临时起意") == "作者临时起意"
        assert describe_fork("nonsense", "作者临时起意") == "作者临时起意"

    def test_describe_is_empty_when_nothing_set(self):
        assert describe_fork("", "") == ""
        assert describe_fork(None, None) == ""


class TestLineageRecordForkFields:
    def test_defaults_are_empty(self):
        record = LineageRecord()
        assert record.fork_kind == ""
        assert record.fork_trigger == ""

    def test_as_dict_includes_fork_fields(self):
        record = LineageRecord(
            kind="branch", branch_id="003", origin_chapter=5, fork_kind="time_travel", fork_trigger="那场雨"
        )
        data = record.as_dict()
        assert data["fork_kind"] == "time_travel"
        assert data["fork_trigger"] == "那场雨"

    def test_as_dict_normalizes_fork_kind(self):
        record = LineageRecord(kind="branch", fork_kind=" TIME_TRAVEL ")
        assert record.as_dict()["fork_kind"] == "time_travel"

    def test_round_trip_keeps_fork_fields(self):
        record = LineageRecord(
            generation=2, parent_novel="p", kind="branch", branch_id="001", origin_chapter=4, fork_kind="dream"
        )
        parsed = LineageRecord.from_meta({"lineage": record.as_dict()})
        assert parsed == record
        assert parsed.fork_kind == "dream"

    def test_from_meta_tolerates_old_record_without_fork_keys(self):
        record = LineageRecord.from_meta({"lineage": {"kind": "branch", "branch_id": "000"}})
        assert record.fork_kind == ""
        assert record.fork_trigger == ""

    def test_from_meta_normalizes_unknown_fork_kind(self):
        record = LineageRecord.from_meta({"lineage": {"kind": "branch", "fork_kind": "wild", "fork_trigger": "原因"}})
        assert record.fork_kind == ""
        assert record.fork_trigger == "原因"

    def test_from_meta_does_not_strip_trigger(self):
        record = LineageRecord.from_meta({"lineage": {"kind": "branch", "fork_trigger": " 保留空格 "}})
        assert record.fork_trigger == " 保留空格 "


class TestBuildBranchRecordFork:
    def test_defaults_leave_fork_empty(self):
        record = build_branch_record({}, "/父代", "000", 3)
        assert record.fork_kind == ""
        assert record.fork_trigger == ""

    def test_fork_fields_are_passed_and_normalized(self):
        record = build_branch_record({}, "/父代", "000", 3, fork_kind=" IF_LINE ", fork_trigger="如果没走那条路")
        assert record.kind == "branch"
        assert record.fork_kind == "if_line"
        assert record.fork_trigger == "如果没走那条路"

    def test_unknown_fork_kind_is_dropped_but_trigger_kept(self):
        record = build_branch_record({}, "/父代", "000", 3, fork_kind="whatever", fork_trigger="随手写的")
        assert record.fork_kind == ""
        assert record.fork_trigger == "随手写的"


class TestDescribeBranchForkFields:
    def test_reads_fork_fields_from_lineage_mapping(self):
        info = describe_branch(
            "001",
            {"title": "分支", "lineage": {"fork_kind": "time_travel", "fork_trigger": "回到雨夜"}},
        )
        assert info.fork_kind == "time_travel"
        assert info.fork_trigger == "回到雨夜"

    def test_reads_fork_fields_from_top_level_when_lineage_absent(self):
        info = describe_branch("001", {"title": "手写分支", "fork_kind": "if_line", "fork_trigger": "假如"})
        assert info.fork_kind == "if_line"
        assert info.fork_trigger == "假如"

    def test_lineage_map_wins_over_top_level(self):
        info = describe_branch(
            "001",
            {
                "title": "分支",
                "fork_kind": "dream",
                "fork_trigger": "顶层原因",
                "lineage": {"fork_kind": "time_travel", "fork_trigger": "lineage 原因"},
            },
        )
        assert info.fork_kind == "time_travel"
        assert info.fork_trigger == "lineage 原因"

    def test_top_level_fallback_when_lineage_lacks_the_keys(self):
        info = describe_branch(
            "001",
            {"title": "分支", "fork_kind": " DREAM ", "fork_trigger": "顶层原因", "lineage": {"kind": "branch"}},
        )
        assert info.fork_kind == "dream"
        assert info.fork_trigger == "顶层原因"

    def test_non_mapping_lineage_does_not_crash(self):
        info = describe_branch("001", {"title": "分支", "lineage": ["坏"], "fork_kind": "if_line"})
        assert info.fork_kind == "if_line"
        assert info.fork_trigger == ""

    def test_unknown_kind_normalized_to_empty(self):
        info = describe_branch("001", {"title": "分支", "lineage": {"fork_kind": "warp", "fork_trigger": "x"}})
        assert info.fork_kind == ""
        assert info.fork_trigger == "x"

    def test_old_meta_without_fork_gets_empty_strings(self):
        info = describe_branch("001", {"title": "旧分支", "origin_chapter": 5})
        assert info.fork_kind == ""
        assert info.fork_trigger == ""


class _FakeReader:
    def __init__(self, rows):
        self._rows = rows

    def list_branch_metas(self, parent_dir):
        return self._rows


class TestListBranchesForkFields:
    def test_use_case_row_carries_fork_fields(self):
        reader = _FakeReader(
            [
                (
                    "branch_000",
                    {
                        "title": "回溯线",
                        "origin_chapter": 12,
                        "lineage": {"fork_kind": "time_travel", "fork_trigger": "雨夜"},
                    },
                )
            ]
        )

        rows = ListBranches(reader=reader).execute("/父代")

        assert len(rows) == 1
        assert rows[0].info.fork_kind == "time_travel"
        assert rows[0].info.fork_trigger == "雨夜"
        assert rows[0].dir_name == "branch_000"
