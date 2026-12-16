"""章状态投影（W4）：`app.domain.chapter_state` 折叠规则 + `app.application.chapter_state` 存取。

时间线事件记录"发生过什么"（描述性），写作时需要的是"现在是什么状态"。
做法：事件可选携带结构化 `changes`，投影按章号折叠出状态快照；
**没有 `changes` 的老事件直接跳过**——不猜、不硬抽。

本文件钉住：
- 折叠语义：按章号、同章后写胜出、`to=None` 删除字段、章号越界过滤；
- 读盘容错（损坏文件/非列表/坏条目跳过）与派生缓存落盘；
- 三处接线：`BuildContext` 注入状态段、`consistency.check_all` 用投影覆盖
  角色生死状态（但不覆盖 age 等字段）、`create_branch` 把起点快照写进分支元数据。
"""

from __future__ import annotations

import json

from app.domain.chapter_state import (
    CHANGE_KEYS,
    DEFAULT_SUBJECT_TYPE,
    changes_of,
    fold_state,
    normalize_change,
    split_state_key,
    state_at,
    state_key,
)

# ============================================================ 领域折叠规则


class TestNormalizeChange:
    def test_non_mapping_returns_none(self):
        assert normalize_change(None) is None
        assert normalize_change("x") is None
        assert normalize_change([1, 2]) is None

    def test_missing_subject_or_field_returns_none(self):
        assert normalize_change({"field": "realm", "to": "筑基"}) is None
        assert normalize_change({"subject_id": "林风", "to": "筑基"}) is None
        assert normalize_change({"subject_id": "  ", "field": "realm"}) is None

    def test_defaults_and_shape(self):
        change = normalize_change({"subject_id": "  林风 ", "field": " realm ", "from": "炼气", "to": "筑基"}, 7)

        assert set(change) == set(CHANGE_KEYS)
        assert change == {
            "chapter": 7,
            "subject_type": DEFAULT_SUBJECT_TYPE,
            "subject_id": "林风",
            "field": "realm",
            "from": "炼气",
            "to": "筑基",
            "reason": "",
        }

    def test_own_chapter_wins_and_bool_ignored(self):
        assert normalize_change({"subject_id": "甲", "field": "f", "chapter": 4}, 9)["chapter"] == 4
        assert normalize_change({"subject_id": "甲", "field": "f", "chapter": True}, 9)["chapter"] == 9
        assert normalize_change({"subject_id": "甲", "field": "f"})["chapter"] == 0

    def test_reason_collapsed(self):
        change = normalize_change({"subject_id": "甲", "field": "f", "reason": "  破境\n成功 "})

        assert change["reason"] == "破境 成功"


class TestChangesOf:
    def test_absent_or_bad_changes_returns_empty(self):
        assert changes_of({"event": "发生过"}) == []
        assert changes_of({"changes": "不是列表"}) == []
        assert changes_of({"changes": {}}) == []
        assert changes_of("不是字典") == []

    def test_changes_use_parent_chapter_and_skip_junk(self):
        event = {
            "chapter": 5,
            "changes": [
                {"subject_id": "林风", "field": "realm", "to": "筑基"},
                {"field": "缺主语"},
                None,
            ],
        }

        found = changes_of(event)

        assert len(found) == 1 and found[0]["chapter"] == 5

    def test_state_changes_alias(self):
        found = changes_of({"chapter": 2, "state_changes": [{"subject_id": "剑", "field": "持有者", "to": "林风"}]})

        assert len(found) == 1 and found[0]["field"] == "持有者"


class TestStateKeys:
    def test_round_trip(self):
        key = state_key("character", "林风")

        assert key == "character:林风"
        assert split_state_key(key) == ("character", "林风")

    def test_defaults(self):
        assert state_key("", "林风") == "character:林风"
        assert split_state_key("林风") == ("character", "林风")
        assert split_state_key("item:古剑") == ("item", "古剑")
        assert split_state_key("") == ("character", "")


class TestFoldState:
    def test_later_chapter_wins_regardless_of_file_order(self):
        events = [
            {"chapter": 9, "changes": [{"subject_id": "林风", "field": "status", "to": "死亡"}]},
            {"chapter": 2, "changes": [{"subject_id": "林风", "field": "status", "from": "正常", "to": "受伤"}]},
            {"chapter": 5, "changes": [{"subject_id": "林风", "field": "realm", "to": "筑基"}]},
        ]

        state = fold_state(events)

        assert state == {"character:林风": {"status": "死亡", "realm": "筑基"}}

    def test_same_chapter_later_entry_wins(self):
        events = [
            {
                "chapter": 3,
                "changes": [
                    {"subject_id": "林风", "field": "status", "to": "受伤"},
                    {"subject_id": "林风", "field": "status", "to": "昏迷"},
                ],
            }
        ]

        assert fold_state(events)["character:林风"]["status"] == "昏迷"

    def test_up_to_chapter_filters(self):
        events = [
            {"chapter": 2, "changes": [{"subject_id": "林风", "field": "status", "to": "受伤"}]},
            {"chapter": 6, "changes": [{"subject_id": "林风", "field": "status", "to": "死亡"}]},
        ]

        assert fold_state(events, up_to_chapter=5)["character:林风"]["status"] == "受伤"
        assert fold_state(events, up_to_chapter=6)["character:林风"]["status"] == "死亡"
        assert fold_state(events, up_to_chapter=0) == {}
        assert fold_state(events, up_to_chapter=-1) == {}

    def test_none_to_deletes_field(self):
        events = [
            {"chapter": 1, "changes": [{"subject_id": "古剑", "subject_type": "item", "field": "state", "to": "完好"}]},
            {"chapter": 4, "changes": [{"subject_id": "古剑", "subject_type": "item", "field": "state", "to": None}]},
        ]

        assert fold_state(events) == {}
        assert fold_state(events, up_to_chapter=3) == {"item:古剑": {"state": "完好"}}

    def test_delete_then_recreate(self):
        events = [
            {"chapter": 1, "changes": [{"subject_id": "甲", "field": "f", "to": 1}]},
            {"chapter": 2, "changes": [{"subject_id": "甲", "field": "f", "to": None}]},
            {"chapter": 3, "changes": [{"subject_id": "甲", "field": "f", "to": 2}]},
        ]

        assert fold_state(events)["character:甲"]["f"] == 2

    def test_invalid_chapters_and_non_mapping_entries_skipped(self):
        events = [
            None,
            "字符串",
            {"chapter": 0, "changes": [{"subject_id": "甲", "field": "f", "to": 1}]},
            {"chapter": "坏", "changes": [{"subject_id": "乙", "field": "f", "to": 1}]},
            {"chapter": 3, "event": "没有 changes 的描述性事件"},
        ]

        assert fold_state(events) == {}

    def test_accepts_flat_changes(self):
        changes = [
            {"chapter": 2, "subject_id": "林风", "field": "realm", "to": "炼气"},
            {"chapter": 5, "subject_id": "林风", "field": "realm", "to": "筑基"},
        ]

        assert fold_state(changes)["character:林风"]["realm"] == "筑基"

    def test_none_to_on_missing_field_is_noop(self):
        events = [{"chapter": 2, "changes": [{"subject_id": "甲", "field": "没有的", "to": None}]}]

        assert fold_state(events) == {}

    def test_falsey_but_present_values_kept(self):
        events = [
            {
                "chapter": 1,
                "changes": [
                    {"subject_id": "林风", "field": "alive", "to": False},
                    {"subject_id": "林风", "field": "count", "to": 0},
                    {"subject_id": "林风", "field": "note", "to": ""},
                ],
            }
        ]

        state = fold_state(events)["character:林风"]

        assert state["alive"] is False and state["count"] == 0 and state["note"] == ""

    def test_state_at(self):
        events = [{"chapter": 4, "changes": [{"subject_id": "甲", "field": "level", "to": 3}]}]

        assert state_at(events, 4) == {"character:甲": {"level": 3}}
        assert state_at(events, 3) == {}
        assert state_at(events, 0) == {}
        assert state_at(events, "坏") == {}
        assert state_at(events, None) == {}


# ============================================================ 存取层


def _write_timeline(novel_dir, name, data):
    base = novel_dir / "memory" / "timeline"
    base.mkdir(parents=True, exist_ok=True)
    (base / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class TestApplicationProjection:
    def test_load_changes_scans_all_pages_and_skips_bad_files(self, tmp_path):
        from app.application.chapter_state import load_state_changes

        _write_timeline(
            tmp_path,
            "timeline_001.json",
            [
                {"chapter": 1, "event": "旧描述", "changes": [{"subject_id": "林风", "field": "realm", "to": "炼气"}]},
                {"chapter": 2, "event": "没有变更"},
                "坏条目",
            ],
        )
        _write_timeline(
            tmp_path,
            "timeline_002.json",
            [{"chapter": 3, "changes": [{"subject_id": "林风", "field": "realm", "to": "筑基"}]}],
        )
        (tmp_path / "memory" / "timeline" / "corrupt.json").write_text("{坏", encoding="utf-8")
        (tmp_path / "memory" / "timeline" / "dict.json").write_text('{"not": "list"}', encoding="utf-8")

        changes = load_state_changes(tmp_path)

        assert [c["to"] for c in changes] == ["炼气", "筑基"]

    def test_load_changes_missing_dir_and_bad_novel_dir(self, tmp_path):
        from app.application.chapter_state import load_state_changes

        assert load_state_changes(tmp_path) == []
        assert load_state_changes(None) == []
        assert load_state_changes("") == []
        assert load_state_changes(123) == []

    def test_project_state_shape(self, tmp_path):
        from app.application.chapter_state import project_state

        _write_timeline(
            tmp_path,
            "timeline_001.json",
            [
                {"chapter": 1, "changes": [{"subject_id": "林风", "field": "status", "to": "受伤"}]},
                {"chapter": 4, "changes": [{"subject_id": "林风", "field": "status", "to": "死亡"}]},
            ],
        )

        result = project_state(tmp_path, 2)

        assert result["chapter"] == 2 and result["change_count"] == 2
        assert result["state"] == {"character:林风": {"status": "受伤"}}
        assert project_state(tmp_path, None)["state"] == {"character:林风": {"status": "死亡"}}

    def test_write_cache_writes_derived_file(self, tmp_path):
        from app.application.chapter_state import cache_path, write_cache

        _write_timeline(
            tmp_path,
            "timeline_001.json",
            [{"chapter": 2, "changes": [{"subject_id": "林风", "field": "realm", "to": "筑基"}]}],
        )

        target = write_cache(tmp_path, 5)

        assert target == cache_path(tmp_path)
        payload = json.loads(target.read_text(encoding="utf-8"))
        assert payload["version"] == 1 and payload["chapter"] == 5
        assert payload["state"] == {"character:林风": {"realm": "筑基"}}
        assert payload["change_count"] == 1

    def test_write_cache_ignores_bad_dir_and_write_errors(self, tmp_path, monkeypatch):
        from app.application import chapter_state as mod

        assert mod.write_cache(None) is None
        assert mod.write_cache(123) is None

        def boom(*_a, **_kw):
            raise OSError("磁盘满了")

        monkeypatch.setattr(mod, "atomic_write_json", boom)
        assert mod.write_cache(tmp_path) is None

    def test_render_value_fallback_for_none(self):
        """`_render_value(None)` 显示为「无」——投影不会产出 None，但渲染器要自保。"""
        from app.application.chapter_state import _render_value

        assert _render_value(None) == "无"
        assert _render_value(True) == "是"
        assert _render_value(3.25) == "3.25"

    def test_state_block_empty_without_state(self, tmp_path):
        from app.application.chapter_state import state_block

        assert state_block(tmp_path, 3) == ""
        assert state_block(None, 3) == ""
        assert state_block(123, 3) == ""
        _write_timeline(tmp_path, "timeline_001.json", [{"chapter": 1, "event": "纯描述"}])
        assert state_block(tmp_path, 3) == ""

    def test_state_block_renders_values_and_orders_subjects(self, tmp_path):
        from app.application.chapter_state import state_block

        _write_timeline(
            tmp_path,
            "timeline_001.json",
            [
                {
                    "chapter": 1,
                    "changes": [
                        {"subject_id": "林风", "field": "alive", "to": False},
                        {"subject_id": "林风", "field": "realm", "to": "筑基"},
                        {"subject_id": "林风", "field": "score", "to": 3.25},
                        {"subject_id": "古剑", "subject_type": "item", "field": "holder", "to": "林风"},
                    ],
                }
            ],
        )

        text = state_block(tmp_path, 3)

        assert text.startswith("【当前状态")
        lines = text.splitlines()
        # 按 state_key 字典序：character:林风 在 item:古剑 之前
        assert lines[1].startswith("- 林风（character）：")
        assert "alive=否" in lines[1] and "realm=筑基" in lines[1] and "score=3.25" in lines[1]
        assert lines[2].startswith("- 古剑（item）：holder=林风")

    def test_state_block_respects_limit_and_budget(self, tmp_path):
        from app.application.chapter_state import state_block

        _write_timeline(
            tmp_path,
            "timeline_001.json",
            [
                {
                    "chapter": 1,
                    "changes": [{"subject_id": f"角色{n}", "field": "note", "to": "很长" * 30} for n in range(5)],
                }
            ],
        )

        one = state_block(tmp_path, 3, limit=1)
        budgeted = state_block(tmp_path, 3, max_chars=40)

        assert len(one.splitlines()) == 2
        assert len(budgeted.splitlines()) == 2, "超出预算的主语不追加"

    def test_state_block_swallows_projection_error(self, tmp_path, monkeypatch):
        from app.application import chapter_state as mod

        def boom(*_a, **_kw):
            raise RuntimeError("坏了")

        monkeypatch.setattr(mod, "load_state_changes", boom)

        assert mod.state_block(tmp_path, 2) == ""
        assert mod.project_state(tmp_path, 2) == {"chapter": 2, "state": {}, "change_count": 0}

    def test_projection_facade(self, tmp_path):
        from app.application.chapter_state import StateProjection

        assert StateProjection.open(None) is None
        assert StateProjection.open("") is None
        projection = StateProjection.open(tmp_path)
        assert projection is not None

        _write_timeline(
            tmp_path,
            "timeline_001.json",
            [{"chapter": 1, "changes": [{"subject_id": "林风", "field": "status", "to": "受伤"}]}],
        )

        assert projection.at(2) == {"character:林风": {"status": "受伤"}}
        assert "林风" in projection.block(2)
        assert projection.refresh(2) is not None


# ============================================================ 三处接线


class _CtxMemory:
    def __init__(self, novel_dir):
        self.novel_dir = novel_dir

    def get_global_summary(self):
        return ""

    def get_current_volume_summary(self, chapter_num):
        return ""

    def get_recent_summaries(self, count=3):
        return []

    def get_active_characters(self, chapter_num, window=50):
        return []

    def get_characters(self):
        return {}

    def retrieve_relevant(self, query, top_k=3):
        return []


class TestBuildContextStateIntegration:
    def test_state_block_injected_for_later_chapter(self, tmp_path):
        from app.application.build_context import BuildContext

        _write_timeline(
            tmp_path,
            "timeline_001.json",
            [{"chapter": 2, "changes": [{"subject_id": "林风", "field": "realm", "to": "筑基"}]}],
        )

        text = BuildContext(_CtxMemory(tmp_path), log=lambda _m: None).execute(3, max_chars=20000)

        assert "【当前状态" in text and "realm=筑基" in text

    def test_state_block_skipped_for_first_chapter(self, tmp_path):
        from app.application.build_context import BuildContext

        _write_timeline(
            tmp_path,
            "timeline_001.json",
            [{"chapter": 1, "changes": [{"subject_id": "林风", "field": "realm", "to": "筑基"}]}],
        )

        text = BuildContext(_CtxMemory(tmp_path), log=lambda _m: None).execute(1, max_chars=20000)

        assert "【当前状态" not in text

    def test_projection_error_logged_and_skipped(self, tmp_path, monkeypatch):
        from app.application import chapter_state as mod
        from app.application.build_context import BuildContext

        monkeypatch.setattr(mod, "state_block", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("坏了")))
        logs: list[str] = []
        text = BuildContext(_CtxMemory(tmp_path), log=logs.append).execute(4, max_chars=20000)

        assert "【当前状态" not in text
        assert any("章节状态" in line for line in logs)


class TestConsistencyStateIntegration:
    def _novel(self, tmp_path):
        memory = tmp_path / "memory"
        memory.mkdir(parents=True, exist_ok=True)
        (memory / "characters.json").write_text(
            json.dumps({"林风": {"age": 20, "category": "主角"}}, ensure_ascii=False), encoding="utf-8"
        )
        _write_timeline(
            tmp_path,
            "timeline_001.json",
            [
                {
                    "chapter": 1,
                    "event": "林风战死",
                    "characters": ["林风"],
                    "changes": [{"subject_type": "character", "subject_id": "林风", "field": "status", "to": "死亡"}],
                }
            ],
        )

    def test_projected_death_triggers_dead_character_rule(self, tmp_path):
        from app.consistency import check_all

        self._novel(tmp_path)

        result = check_all(tmp_path, 4, "林风推开了门。")

        assert "dead_character_active" in result["rules"]
        assert result["ok"] is False
        dead = [i for i in result["issues"] if i["rule_id"] == "dead_character_active"]
        assert dead and dead[0]["severity"] == "high" and dead[0]["character"] == "林风"

    def test_state_before_chapter_does_not_apply(self, tmp_path):
        from app.consistency import check_all

        self._novel(tmp_path)

        result = check_all(tmp_path, 1, "林风推开了门。")

        assert "dead_character_active" not in result["rules"]

    def test_only_death_fields_overlaid(self):
        from app.consistency import _apply_state_to_characters

        characters = {"林风": {"age": 20, "category": "主角"}}
        state = {
            "character:林风": {"age": "很老", "status": "死亡", "realm": "筑基"},
            "item:古剑": {"status": "已毁"},
            "character:不存在": {"status": "死亡"},
        }
        from app.application import chapter_state as mod

        original = mod.project_state

        mod.project_state = lambda *_a, **_kw: {"state": state}
        try:
            merged = _apply_state_to_characters(characters, "/tmp/x", 5)
        finally:
            mod.project_state = original

        assert merged["林风"]["status"] == "死亡"
        assert merged["林风"]["age"] == 20, "非生死字段不得覆盖档案"
        assert "realm" not in merged["林风"]
        assert "古剑" not in merged and "不存在" not in merged
        assert "status" not in characters["林风"], "不能改到调用方的原字典"

    def test_projection_failure_falls_back_to_file_characters(self, monkeypatch):
        from app.application import chapter_state as mod
        from app.consistency import _apply_state_to_characters

        monkeypatch.setattr(mod, "project_state", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("坏了")))
        characters = {"林风": {"age": 20}}

        assert _apply_state_to_characters(characters, "/tmp/x", 3) is characters


class TestCreateBranchStateSnapshot:
    def _parent(self, tmp_path, with_changes=True):
        parent = tmp_path / "parent"
        (parent / "chapters").mkdir(parents=True)
        (parent / "chapters" / "chapter_0001.txt").write_text("第一章正文", encoding="utf-8")
        (parent / "meta.json").write_text(json.dumps({"title": "父代", "lineage": {"generation": 1}}), encoding="utf-8")
        event = {"chapter": 1, "event": "林风受伤"}
        if with_changes:
            event["changes"] = [{"subject_id": "林风", "field": "status", "to": "受伤"}]
        _write_timeline(parent, "timeline_001.json", [event])
        return parent

    def test_snapshot_written_when_changes_exist(self, tmp_path):
        from app.application.create_branch import create_branch

        plan = create_branch(self._parent(tmp_path), {"chapter": 1, "alternative": "留下"}, 3)

        assert plan.meta["state_snapshot"] == {"character:林风": {"status": "受伤"}}
        saved = json.loads((plan.branch_dir / "meta.json").read_text(encoding="utf-8"))
        assert saved["state_snapshot"] == plan.meta["state_snapshot"]

    def test_no_snapshot_key_without_changes(self, tmp_path):
        from app.application.create_branch import create_branch

        plan = create_branch(self._parent(tmp_path, with_changes=False), {"chapter": 1, "alternative": "离开"}, 2)

        assert "state_snapshot" not in plan.meta

    def test_projection_failure_does_not_block_branch(self, tmp_path, monkeypatch):
        from app.application import chapter_state as mod
        from app.application.create_branch import create_branch

        monkeypatch.setattr(mod, "project_state", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("坏了")))

        plan = create_branch(self._parent(tmp_path), {"chapter": 1, "alternative": "留下"}, 4)

        assert plan.branch_id
        assert "state_snapshot" not in plan.meta
        saved = json.loads((plan.branch_dir / "meta.json").read_text(encoding="utf-8"))
        assert "state_snapshot" not in saved
