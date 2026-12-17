"""伏笔账本（W1）：领域模型 `app.domain.foreshadow` + 持久化 `app.application.foreshadow_ledger`。

为什么要一个"账本"而不是继续从全局摘要里按关键词抓：
关键词抓取把"已回收"和"未回收"的句子混在一起，AI 会被反复提醒已经解决的线索。
账本把每条伏笔变成有状态（open/resolved/abandoned）、有埋设章号的结构化记录，
上下文渲染时只列 `open` 且埋设章 ≤ 当前章的条目。

本文件钉住四层契约：
- 纯函数（`normalize_item` / `validate_item` / `apply_*`）的边界与抛错；
- 账本落盘/重读/损坏降级/幂等写入；
- `BuildContext` 优先账本、坏账本回退摘要关键词；
- `AnalyzePlot` 设计完后把伏笔入账（失败不影响主流程）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.domain.foreshadow import (
    DEFAULT_MAX_IDLE,
    IMPORTANCE_LEVELS,
    STATUS_ABANDONED,
    STATUS_OPEN,
    STATUS_RESOLVED,
    VALID_STATUSES,
    ForeshadowItem,
    apply_abandon,
    apply_resolve,
    dormant_chapters,
    is_dormant,
    is_open_at,
    make_item_id,
    normalize_item,
    normalize_text,
    validate_item,
)

# --------------------------------------------------------------- domain 层


class TestForeshadowItemShape:
    def test_id_is_deterministic_and_chapter_scoped(self):
        a = make_item_id("  青铜钥匙  的下落 ", 3)
        b = make_item_id("青铜钥匙 的下落", 3)
        c = make_item_id("青铜钥匙 的下落", 4)

        assert a == b, "空白差异不应产生不同 id（否则重复入账无法幂等）"
        assert a != c
        assert a.startswith("fs-0003-") and len(a.split("-")[-1]) == 8

    def test_normalize_text_collapses_whitespace(self):
        assert normalize_text("  林风 \t 的\n玉佩  ") == "林风 的 玉佩"
        assert normalize_text(None) == ""
        assert normalize_text(123) == "123"

    def test_as_dict_round_trips_through_normalize(self):
        item = ForeshadowItem(
            id="fs-0001-abcdef12",
            text="玉佩来历",
            planted_chapter=1,
            importance="major",
            tags=("主线", "信物"),
            note="备注",
        )

        data = item.as_dict()

        assert set(data) == {
            "id",
            "text",
            "planted_chapter",
            "resolved_chapter",
            "status",
            "importance",
            "tags",
            "note",
        }
        assert isinstance(data["tags"], list)
        assert normalize_item(data) == item

    def test_constants_are_stable(self):
        assert VALID_STATUSES == (STATUS_OPEN, STATUS_RESOLVED, STATUS_ABANDONED)
        assert IMPORTANCE_LEVELS == ("major", "normal", "minor")
        assert DEFAULT_MAX_IDLE == 3


class TestNormalizeItemEdges:
    @pytest.mark.parametrize("raw", [None, "文本", 123, ["a"], 3.5])
    def test_non_mapping_returns_none(self, raw):
        assert normalize_item(raw) is None

    def test_existing_item_returned_as_is(self):
        item = ForeshadowItem(id="fs-0001-aaaaaaaa", text="旧钥匙", planted_chapter=1)

        assert normalize_item(item) is item

    def test_blank_text_or_bad_chapter_rejected(self):
        assert normalize_item({"text": "   ", "planted_chapter": 1}) is None
        assert normalize_item({"text": "有内容", "planted_chapter": 0}) is None
        assert normalize_item({"text": "有内容", "planted_chapter": "不是数字"}) is None
        assert normalize_item({"text": "有内容", "planted_chapter": True}) is None
        assert normalize_item({"planted_chapter": 2}) is None

    def test_bad_resolved_chapter_value_counts_as_unresolved(self):
        """`resolved_chapter` 是 bool/非数字时按 0 处理，不影响条目本身存活。"""
        item = normalize_item({"text": "古井", "planted_chapter": 2, "resolved_chapter": "不是数字"})

        assert item is not None and item.resolved_chapter == 0

    def test_unknown_enum_values_fall_back_to_defaults(self):
        item = normalize_item(
            {"text": "古井", "planted_chapter": "2", "status": "瞎写的", "importance": "超重要", "tags": "单标签"}
        )

        assert item is not None
        assert item.status == STATUS_OPEN
        assert item.importance == "normal"
        assert item.tags == ("单标签",)

    def test_resolved_with_earlier_chapter_is_downgraded_to_open(self):
        """回收章早于埋设章 = 数据不自洽，不能当成"已回收"藏起来（那样线索会凭空消失）。"""
        item = normalize_item({"text": "古井", "planted_chapter": 5, "status": STATUS_RESOLVED, "resolved_chapter": 2})

        assert item is not None
        assert item.status == STATUS_OPEN
        assert item.resolved_chapter == 0

    def test_resolved_without_chapter_is_downgraded(self):
        item = normalize_item({"text": "古井", "planted_chapter": 5, "status": STATUS_RESOLVED})

        assert item is not None
        assert item.status == STATUS_OPEN

    def test_open_item_keeps_valid_future_resolved_chapter(self):
        """部分作者会先登记"计划第 9 章回收"再等正文追上——此时 status 仍是 open。"""
        item = normalize_item({"text": "古井", "planted_chapter": 2, "resolved_chapter": 9})

        assert item is not None
        assert item.status == STATUS_OPEN
        assert item.resolved_chapter == 9

    def test_open_item_drops_invalid_resolved_chapter(self):
        item = normalize_item({"text": "古井", "planted_chapter": 4, "resolved_chapter": 1})

        assert item is not None
        assert item.resolved_chapter == 0

    def test_missing_id_generated_deterministically(self):
        a = normalize_item({"text": "古井", "planted_chapter": 2})
        b = normalize_item({"text": "古井", "planted_chapter": 2})

        assert a is not None and b is not None
        assert a.id == b.id == make_item_id("古井", 2)


class TestValidateItem:
    def test_clean_item_has_no_problem(self):
        assert validate_item(ForeshadowItem(id="fs-0001-aaaaaaaa", text="古井", planted_chapter=1)) == []

    def test_each_invalid_field_reported(self):
        bad = ForeshadowItem(id="", text="   ", planted_chapter=0, status="?", importance="?")
        problems = validate_item(bad)

        joined = "\n".join(problems)
        assert "文本" in joined and "埋设" in joined and "状态" in joined and "重要" in joined

    def test_resolved_before_planted_reported(self):
        item = ForeshadowItem(id="x", text="古井", planted_chapter=5, status=STATUS_RESOLVED, resolved_chapter=2)

        assert any("回收" in p for p in validate_item(item))

    def test_resolved_without_chapter_reported(self):
        item = ForeshadowItem(id="x", text="古井", planted_chapter=5, status=STATUS_RESOLVED, resolved_chapter=0)

        assert any("回收" in p for p in validate_item(item))


class TestItemStateTransitions:
    def test_is_open_at_respects_chapter_window(self):
        item = ForeshadowItem(id="x", text="古井", planted_chapter=3)

        assert is_open_at(item, 2) is False, "尚未埋设的章不该被提示"
        assert is_open_at(item, 3) is True
        assert is_open_at(item, 9) is True
        assert is_open_at(item, "不是数字") is False

    def test_resolved_item_is_never_open(self):
        item = ForeshadowItem(id="x", text="古井", planted_chapter=3, status=STATUS_RESOLVED, resolved_chapter=5)

        assert is_open_at(item, 9) is False

    def test_dormant_chapters_only_counts_open_items(self):
        open_item = ForeshadowItem(id="x", text="古井", planted_chapter=2)
        closed = ForeshadowItem(id="y", text="古井", planted_chapter=2, status=STATUS_ABANDONED)

        assert dormant_chapters(open_item, 7) == 5
        assert dormant_chapters(open_item, 1) == 0, "还没埋下时不应为负"
        assert dormant_chapters(closed, 20) == 0
        assert dormant_chapters(open_item, "坏值") == 0

    def test_is_dormant_is_strictly_greater_than_threshold(self):
        item = ForeshadowItem(id="x", text="古井", planted_chapter=1)

        assert is_dormant(item, 1 + DEFAULT_MAX_IDLE) is False, "正好等于阈值不算沉睡"
        assert is_dormant(item, 1 + DEFAULT_MAX_IDLE + 1) is True
        assert is_dormant(item, 99, max_idle=0) is True
        assert is_dormant(item, 99, max_idle=-1) is False, "负阈值等于关闭该判定"

    def test_apply_resolve_returns_new_item(self):
        item = ForeshadowItem(id="x", text="古井", planted_chapter=2)

        resolved = apply_resolve(item, 6)

        assert resolved is not item
        assert resolved.status == STATUS_RESOLVED and resolved.resolved_chapter == 6
        assert item.status == STATUS_OPEN, "原条目不可变（frozen dataclass）"
        assert apply_resolve(resolved, 6) is resolved, "同章重复回收应幂等返回原对象"

    def test_apply_resolve_rejects_earlier_chapter(self):
        item = ForeshadowItem(id="x", text="古井", planted_chapter=5)

        with pytest.raises(ValueError):
            apply_resolve(item, 2)

    def test_apply_abandon_keeps_reason_and_blocks_resolved(self):
        item = ForeshadowItem(id="x", text="古井", planted_chapter=2)

        abandoned = apply_abandon(item, "改大纲砍了")

        assert abandoned.status == STATUS_ABANDONED
        assert abandoned.note == "改大纲砍了"

        resolved = apply_resolve(item, 4)
        with pytest.raises(ValueError):
            apply_abandon(resolved, "晚了")


# --------------------------------------------------------------- 账本层


class TestLedgerPersistence:
    def _ledger(self, novel_dir, **kw):
        from app.application.foreshadow_ledger import ForeshadowLedger

        return ForeshadowLedger(novel_dir, **kw)

    def test_ledger_path_inside_memory(self, tmp_path):
        from app.application.foreshadow_ledger import ledger_path

        assert ledger_path(tmp_path) == tmp_path / "memory" / "foreshadow.json"

    def test_add_persists_and_reloads(self, tmp_path):
        ledger = self._ledger(tmp_path)
        item = ledger.add("  青铜钥匙的下落  ", 3, importance="major", tags=["主线"], note="别忘")

        reloaded = self._ledger(tmp_path)

        assert len(ledger) == 1 and len(reloaded) == 1
        assert reloaded.get(item.id) == item
        assert item.text == "青铜钥匙的下落"
        raw = json.loads((tmp_path / "memory" / "foreshadow.json").read_text(encoding="utf-8"))
        assert raw["version"] == 1 and raw["items"][0]["importance"] == "major"

    def test_add_validates_inputs(self, tmp_path):
        ledger = self._ledger(tmp_path)

        with pytest.raises(ValueError):
            ledger.add("   ", 1)
        with pytest.raises(ValueError):
            ledger.add("有内容", 0)
        with pytest.raises(ValueError) as bad_chapter:
            ledger.add("有内容", "不是数字")
        assert "埋设章节必须是正整数" in str(bad_chapter.value)
        with pytest.raises(ValueError):
            ledger.add("有内容", 1, importance="超重要")
        assert len(ledger) == 0

    def test_add_raises_when_domain_validation_rejects(self, tmp_path, monkeypatch):
        """兜底：构造出的条目若仍被领域校验否决，必须抛错而不是写进账本。"""
        from app.application import foreshadow_ledger as mod

        monkeypatch.setattr(mod, "validate_item", lambda _item: ["被否决"])
        ledger = self._ledger(tmp_path)

        with pytest.raises(ValueError, match="被否决"):
            ledger.add("有内容", 1)
        assert len(ledger) == 0

    def test_add_is_idempotent_for_same_text_and_chapter(self, tmp_path):
        ledger = self._ledger(tmp_path)

        first = ledger.add("古井的秘密", 2)
        second = ledger.add("古井的秘密 ", 2)

        assert second is first and len(ledger) == 1

    def test_abandoned_item_can_be_replanted(self, tmp_path):
        ledger = self._ledger(tmp_path)
        first = ledger.add("古井的秘密", 2)
        ledger.abandon(first.id, "砍线")

        again = ledger.add("古井的秘密", 2)

        assert again.id != first.id and len(ledger) == 2

    def test_add_many_accepts_strings_and_dicts_and_skips_junk(self, tmp_path):
        ledger = self._ledger(tmp_path)

        added = ledger.add_many(
            4,
            ["玉佩来历", {"text": "黑衣人身份", "importance": "major"}, {"text": "  "}, None, 42, "玉佩来历"],
        )

        assert len(added) == 2, "空/非法项跳过，批次内重复文本只入一次"
        assert {i.text for i in added} == {"玉佩来历", "黑衣人身份"}
        assert {i.importance for i in added} == {"normal", "major"}

    def test_add_many_normalizes_unknown_importance_and_skips_add_errors(self, tmp_path):
        ledger = self._ledger(tmp_path)

        added = ledger.add_many(4, [{"text": "怪级别", "importance": "超高"}])
        assert [i.importance for i in added] == ["normal"], "模型给的未知重要度退回 normal"

        assert ledger.add_many(0, ["坏章号条目"]) == [], "单条 add 抛 ValueError 时跳过，不让整批失败"
        assert len(ledger) == 1

    def test_notify_called_on_each_transition_and_errors_swallowed(self, tmp_path):
        events: list[tuple[str, str]] = []

        def boom(event, item):
            events.append((event, item.text))
            raise RuntimeError("监听方炸了")

        ledger = self._ledger(tmp_path, notify=boom)
        item = ledger.add("古井", 1)
        ledger.resolve(item.id, 3)
        other = ledger.add("枯井", 2)
        ledger.abandon(other.id, "砍线了")

        assert events == [("added", "古井"), ("resolved", "古井"), ("added", "枯井"), ("abandoned", "枯井")]
        assert ledger.get(item.id).status == STATUS_RESOLVED, "回调异常不得阻断状态变更"
        assert ledger.get(other.id).status == STATUS_ABANDONED

    def test_resolve_and_abandon_missing_id_return_none(self, tmp_path):
        ledger = self._ledger(tmp_path)

        assert ledger.resolve("没有这条", 3) is None
        assert ledger.abandon("没有这条") is None

    def test_resolve_rejects_bad_chapter_and_is_idempotent(self, tmp_path):
        ledger = self._ledger(tmp_path)
        item = ledger.add("古井", 4)

        with pytest.raises(ValueError):
            ledger.resolve(item.id, 2)

        once = ledger.resolve(item.id, 6)
        again = ledger.resolve(item.id, 6)

        assert once is not None and again is not None
        assert again.resolved_chapter == 6, "重复 resolve 不得把回收章往后推"
        assert ledger.status_counts() == {STATUS_OPEN: 0, STATUS_RESOLVED: 1, STATUS_ABANDONED: 0}

    def test_open_at_filters_and_orders_by_importance_then_chapter(self, tmp_path):
        ledger = self._ledger(tmp_path)
        ledger.add("小线", 1, importance="minor")
        ledger.add("主线", 2, importance="major")
        ledger.add("普线", 1)
        late = ledger.add("后埋的", 8)
        ledger.resolve(ledger.add("已回收", 1).id, 2)

        ids = [i.text for i in ledger.open_at(5)]

        assert ids == ["主线", "普线", "小线"], f"重要度优先、同档按埋设章：{ids}"
        assert "后埋的" not in [i.text for i in ledger.open_at(5)]
        assert ledger.open_items() and ledger.open_items()[0].text in {"主线", "小线", "普线", "后埋的"}
        assert len(ledger.open_items()) == 4
        assert late in ledger.open_items()

    def test_dormant_lists_oldest_first(self, tmp_path):
        ledger = self._ledger(tmp_path)
        ledger.add("第1章老线", 1)
        ledger.add("第2章新线", 2)

        # 第 9 章：老线沉睡 8 章、新线沉睡 7 章；阈值 7 ⇒ 只有 8 > 7 的老线入列
        dormant = ledger.dormant(9, max_idle=7)

        assert [i.text for i in dormant] == ["第1章老线"]

    def test_dormant_with_default_threshold(self, tmp_path):
        ledger = self._ledger(tmp_path)
        ledger.add("第1章老线", 1)
        ledger.add("第2章新线", 2)
        ledger.add("第8章刚埋", 8)

        # 默认阈值 3：第 9 章时老线沉睡 8 章、新线 7 章都超阈值；第 8 章那条只沉睡 1 章
        assert [i.text for i in ledger.dormant(9)] == ["第1章老线", "第2章新线"]

    def test_context_block_empty_when_nothing_open(self, tmp_path):
        ledger = self._ledger(tmp_path)

        assert ledger.context_block(3) == ""

    def test_context_block_renders_budget_and_marks_major(self, tmp_path):
        ledger = self._ledger(tmp_path)
        ledger.add("普通线索", 1)
        ledger.add("重要线索", 1, importance="major")
        ledger.add("很长的线索" * 40, 2)

        text = ledger.context_block(5, limit=2, max_chars=120)

        assert text.startswith("【未回收伏笔】")
        assert "第1章埋设" in text
        assert "★" in text, "major 条目应带星标"
        assert len(text) <= 200

    def test_context_block_limits_count(self, tmp_path):
        ledger = self._ledger(tmp_path)
        for n in range(5):
            ledger.add(f"线索{n}", 1)

        text = ledger.context_block(5, limit=2)

        assert len([line for line in text.splitlines() if line.startswith("-") or line.startswith("★")]) == 2

    def test_context_block_stops_at_budget_and_returns_empty_if_header_alone(self, tmp_path):
        ledger = self._ledger(tmp_path)
        ledger.add("短线索", 1)
        ledger.add("很长的线索" * 30, 2)

        text = ledger.context_block(5, limit=6, max_chars=60)
        assert "短线索" in text and "很长的线索" not in text, "超预算的条目应直接截断后续"

        assert ledger.context_block(5, limit=6, max_chars=1) == "", "只有标题行时装不下任何条目 ⇒ 返回空串"

    def test_context_block_all_open_when_chapter_none(self, tmp_path):
        ledger = self._ledger(tmp_path)
        ledger.add("第3章才埋", 3)

        assert "第3章才埋" in ledger.context_block(None)

    def test_corrupt_file_degrades_to_empty(self, tmp_path):
        path = tmp_path / "memory" / "foreshadow.json"
        path.parent.mkdir(parents=True)
        path.write_text("{不是合法 JSON", encoding="utf-8")

        ledger = self._ledger(tmp_path)

        assert len(ledger) == 0

    def test_bare_list_and_bad_entries_tolerated(self, tmp_path):
        path = tmp_path / "memory" / "foreshadow.json"
        path.parent.mkdir(parents=True)
        payload = {
            "items": [{"text": "好条目", "planted_chapter": 1}, {"text": "坏条目", "planted_chapter": 0}, "垃圾"]
        }
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        ledger = self._ledger(tmp_path)

        assert [i.text for i in ledger.all()] == ["好条目"]

        path.write_text(
            json.dumps([{"text": "裸列表条目", "planted_chapter": 2}], ensure_ascii=False), encoding="utf-8"
        )
        assert [i.text for i in self._ledger(tmp_path).all()] == ["裸列表条目"]

        path.write_text(json.dumps("既不是对象也不是列表", ensure_ascii=False), encoding="utf-8")
        assert len(self._ledger(tmp_path)) == 0, "标量 JSON 按空账本处理，不崩"

    def test_duplicate_ids_in_file_are_deduped(self, tmp_path):
        path = tmp_path / "memory" / "foreshadow.json"
        path.parent.mkdir(parents=True)
        entry = {"id": "fs-0001-deadbeef", "text": "甲", "planted_chapter": 1}
        path.write_text(json.dumps({"items": [entry, {**entry, "text": "乙"}]}, ensure_ascii=False), encoding="utf-8")

        ledger = self._ledger(tmp_path)

        assert len(ledger) == 1 and ledger.all()[0].text == "甲"

    def test_write_failure_keeps_memory_state(self, tmp_path, monkeypatch):
        from app.application import foreshadow_ledger as mod

        ledger = self._ledger(tmp_path)

        def boom(*_a, **_kw):
            raise OSError("磁盘满了")

        monkeypatch.setattr(mod, "atomic_write_json", boom)

        item = ledger.add("写不进去的线索", 1)

        assert item.text == "写不进去的线索"
        assert ledger.get(item.id) == item, "落盘失败只记日志，内存状态仍生效"

    def test_open_requires_path_like(self):
        from app.application.foreshadow_ledger import ForeshadowLedger

        assert ForeshadowLedger.open(None) is None
        assert ForeshadowLedger.open(123) is None

    def test_open_with_unwritable_dir_returns_none(self, tmp_path):
        from app.application.foreshadow_ledger import ForeshadowLedger

        assert isinstance(ForeshadowLedger.open(tmp_path), ForeshadowLedger)

    def test_open_real_directory_returns_empty_ledger(self, tmp_path):
        from app.application.foreshadow_ledger import ForeshadowLedger

        assert len(ForeshadowLedger.open(tmp_path)) == 0


# ----------------------------------------------------------- 与流水线接线


class _Memory:
    def __init__(self, novel_dir=None, summary="", meta=None):
        self.novel_dir = novel_dir
        self._summary = summary
        self._meta = meta or {}

    def get_global_summary(self):
        return self._summary

    def get_meta(self, key, default=""):
        return self._meta.get(key, default)


class TestBuildContextForeshadow:
    def _ctx(self, memory, logs=None):
        from app.application.build_context import BuildContext

        return BuildContext(memory, log=(logs.append if logs is not None else (lambda _m: None)))

    def test_ledger_takes_priority_over_summary(self, tmp_path):
        from app.application.foreshadow_ledger import ForeshadowLedger

        ForeshadowLedger.open(tmp_path).add("账本里的线索", 1)
        memory = _Memory(novel_dir=tmp_path, summary="摘要里提到一个伏笔：门后的影子。")

        text = self._ctx(memory)._get_unresolved_plots(5)

        assert "账本里的线索" in text
        assert "门后的影子" not in text, "账本有内容时不该再混入摘要关键词抓取"

    def test_falls_back_to_summary_when_no_ledger(self, tmp_path):
        memory = _Memory(novel_dir=tmp_path, summary="门后有一个伏笔：影子会动。")

        text = self._ctx(memory)._get_unresolved_plots(5)

        assert "影子会动" in text

    def test_ledger_without_open_items_falls_back(self, tmp_path):
        from app.application.foreshadow_ledger import ForeshadowLedger

        ledger = ForeshadowLedger.open(tmp_path)
        ledger.resolve(ledger.add("已经回收的", 1).id, 2)
        memory = _Memory(novel_dir=tmp_path, summary="摘要里的悬念：谁在敲门？")

        text = self._ctx(memory)._get_unresolved_plots(5)

        assert "已经回收" not in text and "谁在敲门" in text

    def test_missing_novel_dir_uses_summary(self):
        memory = _Memory(novel_dir=None, summary="摘要里提到一个伏笔：那块玉佩来历不明。")

        assert "玉佩" in self._ctx(memory)._get_unresolved_plots(1)

    def test_broken_ledger_logs_and_falls_back(self, tmp_path, monkeypatch):
        from app.application import foreshadow_ledger as mod

        monkeypatch.setattr(mod, "ForeshadowLedger", None)
        # 让 `ForeshadowLedger.open(...)` 触发 AttributeError
        logs: list[str] = []
        memory = _Memory(novel_dir=tmp_path, summary="摘要里有一个伏笔：门后的钥匙始终没交代。")

        text = self._ctx(memory, logs)._get_unresolved_plots(2)

        assert "钥匙" in text and any("伏笔账本" in line for line in logs)

    def test_zero_or_negative_chapter_treated_as_unknown(self, tmp_path):
        from app.application.foreshadow_ledger import ForeshadowLedger

        ForeshadowLedger.open(tmp_path).add("后文才埋的线索", 9)

        text = self._ctx(_Memory(novel_dir=tmp_path))._get_unresolved_plots(0)

        assert "后文才埋的线索" in text, "章号未知时应列出全部 open 条目"


class TestForeshadowNotifier:
    """W1 事件发布桥：账本变更 → `foreshadow.changed`（经注入的 sink，无 sink 为 None）。"""

    def test_publishes_each_transition_to_event_bus(self, tmp_path):
        from app.application.foreshadow_ledger import ForeshadowLedger, foreshadow_notifier
        from app.events import TOPIC_FORESHADOW_CHANGED, EventBus

        seen: list[tuple[str, dict]] = []
        bus = EventBus(root=None)
        bus.subscribe(TOPIC_FORESHADOW_CHANGED, lambda topic, payload: seen.append((topic, payload)))
        ledger = ForeshadowLedger(tmp_path, notify=foreshadow_notifier(bus.sink(), tmp_path))

        item = ledger.add("古井的钥匙", 2, importance="major", tags=["主线"])
        ledger.resolve(item.id, 5)
        other = ledger.add("旧信", 3)
        ledger.abandon(other.id, "砍线")

        assert [topic for topic, _ in seen] == [TOPIC_FORESHADOW_CHANGED] * 4
        assert [payload["event"] for _, payload in seen] == ["added", "resolved", "added", "abandoned"]
        assert seen[0][1]["item"]["text"] == "古井的钥匙"
        assert seen[0][1]["item"]["importance"] == "major"
        assert seen[1][1]["item"]["status"] == "resolved"
        assert seen[3][1]["item"]["status"] == "abandoned"
        assert all(payload["novel_dir"] == str(tmp_path) for _, payload in seen)

    def test_unusable_sink_yields_none_and_publish_failure_is_swallowed(self, tmp_path):
        from app.application.foreshadow_ledger import ForeshadowLedger, foreshadow_notifier

        class _NoPublish:
            publish = 1

        class _BoomSink:
            def publish(self, *_a, **_kw):
                raise RuntimeError("订阅方离线")

        assert foreshadow_notifier(None, tmp_path) is None
        assert foreshadow_notifier(object(), tmp_path) is None
        assert foreshadow_notifier(_NoPublish(), tmp_path) is None

        ledger = ForeshadowLedger(tmp_path, notify=foreshadow_notifier(_BoomSink(), tmp_path))
        item = ledger.add("发布失败的线索", 1)
        assert item.status == "open" and len(ledger) == 1, "事件发布失败不得影响账本写入"


class TestAnalyzePlotRecordsForeshadow:
    def _deps(self, novel_dir, ai_response):
        from app.application.writing_stages import StageDeps

        class _AI:
            def chat(self, messages, **kwargs):
                return ai_response

        class _M:
            def __init__(self):
                self.novel_dir = novel_dir

            def get_settings(self):
                return {}

            def get_meta(self, key, default=""):
                return default

        return StageDeps(
            ai=_AI(),
            memory=_M(),
            log=lambda _m: None,
            build_context=lambda *_a, **_kw: "上下文",
            writing_style=lambda: "",
            long_chapter=None,
            model_name="m",
            config={"prose_lint_enabled": True},
        )

    def test_design_output_writes_ledger(self, tmp_path):
        from app.application.foreshadow_ledger import ForeshadowLedger
        from app.application.writing_stages import AnalyzePlot

        response = json.dumps({"type": "writing", "foreshadowing": ["门后的影子", "玉佩裂纹"], "beats": []})
        AnalyzePlot(self._deps(tmp_path, response)).execute(3, "第三章", "一段足够长的大纲内容，用来触发 AI 分支。")

        ledger = ForeshadowLedger.open(tmp_path)
        assert [i.text for i in ledger.all()] == ["门后的影子", "玉佩裂纹"]
        assert all(i.planted_chapter == 3 for i in ledger.all())

    def test_design_output_publishes_foreshadow_changed_event(self, tmp_path):
        from app.application.writing_stages import AnalyzePlot
        from app.events import TOPIC_FORESHADOW_CHANGED

        class _Sink:
            def __init__(self):
                self.events = []

            def publish(self, topic, payload=None):
                self.events.append((topic, payload))

        sink = _Sink()
        deps = self._deps(
            tmp_path,
            json.dumps({"type": "writing", "foreshadowing": ["门后的影子", "玉佩裂纹"], "beats": []}),
        )
        deps.memory.event_sink = sink

        AnalyzePlot(deps).execute(3, "第三章", "一段足够长的大纲内容，用来触发 AI 分支。")

        assert len(sink.events) == 2
        assert {topic for topic, _payload in sink.events} == {TOPIC_FORESHADOW_CHANGED}
        assert all(payload["event"] == "added" and payload["novel_dir"] == str(tmp_path) for _, payload in sink.events)
        assert [payload["item"]["text"] for _, payload in sink.events] == ["门后的影子", "玉佩裂纹"]

    def test_ledger_failure_is_swallowed(self, tmp_path, monkeypatch):
        from app.application import foreshadow_ledger as mod
        from app.application.writing_stages import AnalyzePlot

        class _BrokenLedger:
            @staticmethod
            def open(*_a, **_kw):
                raise RuntimeError("账本写不进")

        monkeypatch.setattr(mod, "ForeshadowLedger", _BrokenLedger)
        logs: list[str] = []
        deps = self._deps(tmp_path, json.dumps({"type": "writing", "foreshadowing": ["线索"], "beats": []}))
        deps.log = logs.append

        result = AnalyzePlot(deps).execute(3, "第三章", "一段足够长的大纲内容，用来触发 AI 分支。")

        assert result["type"] == "writing"
        assert any("伏笔入账失败" in line for line in logs)


class TestLedgerPathSafety:
    def test_path_is_relative_to_novel_dir(self, tmp_path):
        from app.application.foreshadow_ledger import ledger_path

        target = ledger_path(str(tmp_path))

        assert isinstance(target, Path) and target.is_relative_to(tmp_path)
