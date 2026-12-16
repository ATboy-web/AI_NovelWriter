"""`app/application/create_branch.py`（世界线分支创建用例）的测试。

## 这组用例锁住什么

「分支创建必须基于历史检查点」这条领域规则，原先只存在于 `timeline_ui`
的调用意图里：传进来一个章号 99 而父代只写到第 10 章，分支照样建出来 ——
起点上下文是空串，分支大纲却要求模型"从决策点续写"。

现在它是 `create_branch` 的**拒绝条件**，而且拒绝发生在建目录之前：
失败不会在 `timelines/` 里留下半个 `branch_XXX/`。同时锁住另外两件旧实现做错的事：

- **编号分配**：旧写法用「已有分支个数」，`branch_000` 与 `branch_002` 都在时数出 2
  → 新目录也叫 `branch_002` → **覆盖已有分支**；
- **元数据写入**：旧写法 `write_text` 直写 `meta.json`（截断写），现走 `atomic_write_json`。

端到端一条：建出来的分支必须能被 `app.lineage` 发现、可打开、进代际树。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import lineage as lin
from app.application.create_branch import (
    CONTEXT_PREVIEW_LIMIT,
    BranchPlan,
    create_branch,
    next_branch_id,
    validate_checkpoint,
    write_branch_meta,
)
from app.domain.lineage import build_branch_record, last_chapter_number

# ============================================================ 夹具


def _parent(
    tmp_path: Path,
    *,
    chapters: int = 3,
    meta: object = None,
    name: str = "父代作品",
    chapter_len: int = 10,
) -> Path:
    """造一本父代作品：`chapters/chapter_NNNN.txt` + 可选 `meta.json`。"""
    parent = tmp_path / name
    (parent / "chapters").mkdir(parents=True, exist_ok=True)
    for number in range(1, chapters + 1):
        body = f"第{number}章正文" + "字" * max(0, chapter_len - 5)
        (parent / "chapters" / f"chapter_{number:04d}.txt").write_text(body, encoding="utf-8")
    if meta is not None:
        text = meta if isinstance(meta, str) else json.dumps(meta, ensure_ascii=False)
        (parent / "meta.json").write_text(text, encoding="utf-8")
    return parent


def _decision(chapter: int = 2, alternative: str = "她选择留下") -> dict:
    return {"chapter": chapter, "decision": "要不要离开", "chosen": "离开", "alternative": alternative}


# ============================================================ 检查点校验


class TestCheckpointGuard:
    def test_accepts_a_chapter_inside_parent_history(self, tmp_path):
        parent = _parent(tmp_path, chapters=3)
        assert validate_checkpoint(parent, 2) == 2
        assert validate_checkpoint(parent, "3") == 3, "字符串章号（timeline JSON 里常见）也该被接受"

    def test_rejects_missing_parent(self, tmp_path):
        for bad in (None, "", 0):
            with pytest.raises(ValueError, match="缺少父代作品目录"):
                validate_checkpoint(bad, 1)

    @pytest.mark.parametrize("bad", ["第二章", None, "", "3.5"])
    def test_rejects_non_integer_chapter(self, tmp_path, bad):
        parent = _parent(tmp_path, chapters=3)
        with pytest.raises(ValueError, match="分支起点章号无效"):
            validate_checkpoint(parent, bad)

    @pytest.mark.parametrize("bad", [0, -1, "-4"])
    def test_rejects_non_positive_chapter(self, tmp_path, bad):
        parent = _parent(tmp_path, chapters=3)
        with pytest.raises(ValueError, match="必须基于一个历史检查点"):
            validate_checkpoint(parent, bad)

    def test_rejects_parent_without_any_chapter(self, tmp_path):
        parent = _parent(tmp_path, chapters=0)

        with pytest.raises(ValueError, match="父代还没有任何章节"):
            validate_checkpoint(parent, 1)

    def test_rejects_chapter_beyond_parent_history(self, tmp_path):
        parent = _parent(tmp_path, chapters=3)

        with pytest.raises(ValueError) as exc:
            validate_checkpoint(parent, 99)

        message = str(exc.value)
        assert "第 99 章超出父代已有历史" in message
        assert "第 3 章" in message

    def test_meta_chapter_count_wins_over_file_count(self, tmp_path):
        """作者只写了 3 章但设定 10 章：按**设定**判定历史（与 `parent_last_chapter` 同口径）。"""
        parent = _parent(tmp_path, chapters=3, meta={"chapter_count": 10})
        assert validate_checkpoint(parent, 9) == 9
        with pytest.raises(ValueError, match="超出父代已有历史"):
            validate_checkpoint(parent, 11)

    def test_corrupt_or_non_mapping_meta_falls_back_to_files(self, tmp_path):
        corrupt = _parent(tmp_path, chapters=3, meta="{坏", name="损坏")
        listed = _parent(tmp_path, chapters=2, meta=[1, 2], name="列表")

        assert validate_checkpoint(corrupt, 3) == 3
        assert validate_checkpoint(listed, 2) == 2
        with pytest.raises(ValueError, match="超出父代已有历史"):
            validate_checkpoint(listed, 3)

    def test_parent_without_chapters_dir_is_rejected(self, tmp_path):
        parent = tmp_path / "空壳"
        parent.mkdir()

        with pytest.raises(ValueError, match="父代还没有任何章节"):
            validate_checkpoint(parent, 1)


# ============================================================ 编号分配


class TestBranchIdAllocation:
    def test_starts_at_zero(self, tmp_path):
        parent = _parent(tmp_path, chapters=1)
        assert next_branch_id(parent) == "000"

    def test_increments_from_max_not_from_count(self, tmp_path):
        """回归：`000` 与 `002` 都在时旧写法（个数=2）会新建 `002` 覆盖现有分支。"""
        parent = _parent(tmp_path, chapters=1)
        (parent / "timelines" / "branch_000").mkdir(parents=True)
        (parent / "timelines" / "branch_002").mkdir(parents=True)

        assert next_branch_id(parent) == "003"

    def test_deleting_a_middle_branch_does_not_reuse_its_id(self, tmp_path):
        parent = _parent(tmp_path, chapters=1)
        (parent / "timelines" / "branch_001").mkdir(parents=True)
        (parent / "timelines" / "branch_000").mkdir(parents=True)
        (parent / "timelines" / "branch_000").rmdir()

        assert next_branch_id(parent) == "002"

    def test_ignores_entries_without_numeric_suffix(self, tmp_path):
        parent = _parent(tmp_path, chapters=1)
        timelines = parent / "timelines"
        timelines.mkdir()
        (timelines / "branch_abc").mkdir()
        (timelines / "branch_").mkdir()
        (timelines / "branch_007").mkdir()

        assert next_branch_id(parent) == "008"


# ============================================================ 元数据写入


class TestBranchMetaWrite:
    def test_writes_pretty_json_and_returns_path(self, tmp_path):
        branch = tmp_path / "branch_000"
        branch.mkdir()

        target = write_branch_meta(branch, {"title": "分支: 她选择留下", "chapter_count": 2})

        assert target == branch / "meta.json"
        text = target.read_text(encoding="utf-8")
        assert "分支: 她选择留下" in text, "必须保留中文原文（不能 ensure_ascii 转义）"
        assert json.loads(text) == {"title": "分支: 她选择留下", "chapter_count": 2}
        assert not (branch / "meta.json.bak").exists(), "首次写入不该凭空生成备份"


# ============================================================ 创建分支


class TestBranchCreation:
    def test_creates_subproject_with_title_and_lineage(self, tmp_path):
        parent = _parent(tmp_path, chapters=3, meta={"title": "父代作品"})

        plan = create_branch(parent, _decision(2), 4)

        assert isinstance(plan, BranchPlan)
        assert plan.branch_id == "000"
        assert plan.branch_dir == parent / "timelines" / "branch_000"
        assert plan.title == "分支: 她选择留下"
        assert plan.origin_chapter == 2
        for sub in ("chapters", "summaries", "memory"):
            assert (plan.branch_dir / sub).is_dir(), f"缺目录 {sub}/"

        meta = json.loads((plan.branch_dir / "meta.json").read_text(encoding="utf-8"))
        assert meta == plan.meta
        assert meta["title"] == "分支: 她选择留下"
        assert meta["name"] == meta["title"], "name 是旧字段，打开分支时仍按它做兜底"
        assert meta["origin_chapter"] == 2
        assert meta["original_decision"] == "要不要离开"
        assert meta["original_choice"] == "离开"
        assert meta["branch_choice"] == "她选择留下"
        assert meta["chapter_count"] == 4
        assert meta["status"] == "pending"
        assert meta["created_at"], "必须留创建时间（排序/展示都要用）"

        lineage = meta["lineage"]
        assert lineage["kind"] == lin.KIND_BRANCH
        assert lineage["branch_id"] == "000"
        assert lineage["origin_chapter"] == 2
        assert lineage["generation"] == 1, "分支与父代同代"
        assert lineage["child_scope"] == lin.SCOPE_READONLY_PARENT, "分支也不能改父代数据"
        assert lineage["parent_novel"] == str(parent)
        assert lineage["parent_title"] == "父代作品"

    def test_branch_of_generation_two_work_stays_generation_two(self, tmp_path):
        parent = _parent(
            tmp_path,
            chapters=2,
            meta={"title": "第二代", "lineage": {"generation": 2, "parent_novel": "/第一代"}},
        )

        plan = create_branch(parent, _decision(1), 2)

        assert plan.meta["lineage"]["generation"] == 2

    def test_parent_title_falls_back_to_directory_name(self, tmp_path):
        parent = _parent(tmp_path, chapters=1, name="无名父代")

        plan = create_branch(parent, _decision(1), 1)

        assert plan.meta["lineage"]["parent_title"] == "无名父代"

    def test_long_alternative_title_is_truncated(self, tmp_path):
        parent = _parent(tmp_path, chapters=1)
        alternative = "甲" * 50

        plan = create_branch(parent, _decision(1, alternative), 1)

        assert plan.title == "分支: " + "甲" * 30
        assert len(plan.title) == len("分支: ") + 30

    def test_decision_point_without_optional_keys(self, tmp_path):
        """timeline 里的决策点可能只有 `chapter`：缺字段按空串处理，不抛 KeyError。"""
        parent = _parent(tmp_path, chapters=2)

        plan = create_branch(parent, {"chapter": 1}, 1)

        assert plan.title == "分支: "
        assert plan.meta["original_decision"] == ""
        assert plan.meta["original_choice"] == ""
        assert plan.meta["branch_choice"] == ""

    def test_explicit_branch_id_is_respected(self, tmp_path):
        parent = _parent(tmp_path, chapters=1)

        plan = create_branch(parent, _decision(1), 1, branch_id="007")

        assert plan.branch_id == "007"
        assert plan.branch_dir.name == "branch_007"
        assert plan.meta["lineage"]["branch_id"] == "007"

    def test_invalid_checkpoint_leaves_no_directory(self, tmp_path):
        parent = _parent(tmp_path, chapters=2)

        with pytest.raises(ValueError, match="超出父代已有历史"):
            create_branch(parent, _decision(99), 3)

        assert not (parent / "timelines").exists(), "校验在建目录之前 ⇒ 失败不留半个分支"

    def test_context_text_is_capped_at_preview_limit(self, tmp_path):
        parent = _parent(tmp_path, chapters=2, chapter_len=3000)
        expected = (parent / "chapters" / "chapter_0002.txt").read_text(encoding="utf-8")[:CONTEXT_PREVIEW_LIMIT]

        plan = create_branch(parent, _decision(2), 2)

        assert len(plan.context_text) == CONTEXT_PREVIEW_LIMIT
        assert plan.context_text == expected

    def test_missing_origin_chapter_file_gives_empty_context(self, tmp_path):
        """只在 meta 里"预告"了第 5 章、文件还没写：允许建分支，但上下文是空串。"""
        parent = _parent(tmp_path, chapters=1, meta={"chapter_count": 5})

        plan = create_branch(parent, _decision(5), 1)

        assert plan.context_text == ""

    def test_seed_data_is_copied_when_present(self, tmp_path):
        parent = _parent(tmp_path, chapters=1, meta={"title": "父代作品"})
        (parent / "characters").mkdir()
        (parent / "characters" / "roles.json").write_text("{}", encoding="utf-8")
        (parent / "memory").mkdir()
        (parent / "memory" / "settings.json").write_text('{"world": "蒸汽"', encoding="utf-8")
        (parent / "memory" / "global_summary.txt").write_text("前情提要", encoding="utf-8")
        (parent / "memory" / "timeline.json").write_text("{}", encoding="utf-8")

        plan = create_branch(parent, _decision(1), 1)

        assert (plan.branch_dir / "characters" / "roles.json").exists()
        assert (plan.branch_dir / "memory" / "settings.json").exists()
        assert (plan.branch_dir / "memory" / "global_summary.txt").exists()
        assert not (plan.branch_dir / "memory" / "timeline.json").exists(), "只带起点素材，不全盘复制"

    def test_seed_data_absence_is_not_a_failure(self, tmp_path):
        parent = _parent(tmp_path, chapters=1)

        plan = create_branch(parent, _decision(1), 1)

        assert not (plan.branch_dir / "characters").exists()
        assert (plan.branch_dir / "memory").is_dir(), "memory/ 即使空也要建（后续写入要落这）"
        assert plan.meta["title"].startswith("分支: ")


# ============================================================ 分叉元数据（W7）


class TestForkMetadata:
    """`fork_kind` / `fork_trigger`：哪种分叉、为什么分叉 —— 写进 `meta.lineage`。"""

    def test_default_fork_fields_are_empty(self, tmp_path):
        parent = _parent(tmp_path, chapters=2, meta={"title": "父代作品"})

        plan = create_branch(parent, _decision(1), 1)

        lineage = plan.meta["lineage"]
        assert lineage["fork_kind"] == ""
        assert lineage["fork_trigger"] == ""
        record = lin.read_lineage(plan.branch_dir)
        assert record is not None and record.fork_kind == "" and record.fork_trigger == ""

    def test_fork_kind_and_trigger_round_trip_through_meta(self, tmp_path):
        parent = _parent(tmp_path, chapters=3, meta={"title": "父代作品"})

        plan = create_branch(
            parent, _decision(2, "回到那年雨夜"), 2, fork_kind="time_travel", fork_trigger="那场雨没停"
        )

        lineage = plan.meta["lineage"]
        assert lineage["fork_kind"] == "time_travel"
        assert lineage["fork_trigger"] == "那场雨没停"
        record = lin.read_lineage(plan.branch_dir)
        assert record is not None
        assert record.kind == lin.KIND_BRANCH
        assert record.fork_kind == "time_travel"
        assert record.fork_trigger == "那场雨没停"

        found = lin.discover_branches(parent)
        assert found[0]["fork_kind"] == "time_travel"
        assert found[0]["fork_trigger"] == "那场雨没停"
        assert found[0]["origin_chapter"] == 2, "新字段不挤掉旧键"

    def test_unknown_fork_kind_is_normalized_to_empty(self, tmp_path):
        parent = _parent(tmp_path, chapters=1)

        plan = create_branch(parent, _decision(1), 1, fork_kind="multiverse", fork_trigger="随便写的")

        assert plan.meta["lineage"]["fork_kind"] == ""
        assert plan.meta["lineage"]["fork_trigger"] == "随便写的"

    def test_fork_kind_tolerates_case_and_whitespace(self, tmp_path):
        parent = _parent(tmp_path, chapters=1)

        plan = create_branch(parent, _decision(1), 1, fork_kind="  TIME_TRAVEL ")

        assert plan.meta["lineage"]["fork_kind"] == "time_travel"

    def test_old_branch_meta_without_fork_keys_reads_as_empty(self, tmp_path):
        """旧分支（W7 之前建的）没有这两个键：读出来是空串，不抛错。"""
        parent = _parent(tmp_path, chapters=1)
        plan = create_branch(parent, _decision(1), 1)
        meta = json.loads((plan.branch_dir / "meta.json").read_text(encoding="utf-8"))
        meta["lineage"].pop("fork_kind")
        meta["lineage"].pop("fork_trigger")
        (plan.branch_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

        record = lin.read_lineage(plan.branch_dir)
        assert record is not None
        assert record.fork_kind == "" and record.fork_trigger == ""
        found = lin.discover_branches(parent)
        assert found[0]["fork_kind"] == "" and found[0]["fork_trigger"] == ""

    def test_branch_lineage_record_accepts_fork_kwargs(self, tmp_path):
        parent = _parent(tmp_path, chapters=1, meta={"title": "父代作品"})

        record = lin.branch_lineage_record(parent, "002", 1, "分支: 如果", fork_kind="if_line", fork_trigger="假如")

        assert record.fork_kind == "if_line"
        assert record.fork_trigger == "假如"
        assert record.branch_id == "002"


# ============================================================ 端到端


class TestBranchEndToEnd:
    def test_created_branch_is_discoverable_and_in_the_lineage_tree(self, tmp_path):
        parent = _parent(tmp_path, chapters=3, meta={"title": "父代作品"})

        plan = create_branch(parent, _decision(2, "她选择留下"), 3)

        found = lin.discover_branches(parent)
        assert len(found) == 1
        assert found[0]["branch_id"] == "000"
        assert found[0]["title"] == plan.title
        assert found[0]["origin_chapter"] == 2
        assert found[0]["chapter_count"] == 3
        assert found[0]["kind"] == lin.KIND_BRANCH
        assert found[0]["openable"] is True

        record = lin.read_lineage(plan.branch_dir)
        assert record is not None
        assert record.is_branch is True
        assert record.origin_chapter == 2

        tree = lin.generation_tree(parent)
        assert [row["branches"][0]["branch_id"] for row in tree] == ["000"]
        assert tree[0]["branches"][0]["is_current"] is False

    def test_completed_status_can_be_written_back_without_losing_lineage(self, tmp_path):
        parent = _parent(tmp_path, chapters=2, meta={"title": "父代作品"})
        plan = create_branch(parent, _decision(1), 2)

        write_branch_meta(plan.branch_dir, {**plan.meta, "status": "completed"})

        meta = json.loads((plan.branch_dir / "meta.json").read_text(encoding="utf-8"))
        assert meta["status"] == "completed"
        assert meta["lineage"] == plan.meta["lineage"], "写回完成态不能丢代际记录"
        assert lin.read_lineage(plan.branch_dir).origin_chapter == 1

    def test_second_branch_gets_a_fresh_id_and_leaves_the_first_alone(self, tmp_path):
        parent = _parent(tmp_path, chapters=2, meta={"title": "父代作品"})
        first = create_branch(parent, _decision(1, "第一条岔路"), 1)

        second = create_branch(parent, _decision(2, "第二条岔路"), 1)

        assert first.branch_id == "000"
        assert second.branch_id == "001"
        assert first.branch_dir != second.branch_dir
        assert json.loads((first.branch_dir / "meta.json").read_text(encoding="utf-8"))["branch_choice"] == "第一条岔路"
        assert len(lin.discover_branches(parent)) == 2


# ============================================================ 领域纯函数


class TestDomainBranchRecord:
    def test_tolerates_missing_parent_meta_and_dir(self):
        record = build_branch_record(None, None, "000")

        assert record.parent_novel == ""
        assert record.parent_title == ""
        assert record.generation == 1
        assert record.origin_chapter == 0
        assert record.kind == lin.KIND_BRANCH

    def test_non_mapping_parent_meta_is_treated_as_empty(self):
        record = build_branch_record(["不是映射"], "/父代", "003", 4, "分支")

        assert record.parent_title == "父代", "父代没标题时退回目录名"
        assert record.parent_novel == str(Path("/父代"))
        assert record.origin_chapter == 4

    def test_origin_chapter_none_becomes_zero(self):
        record = build_branch_record({}, "/父代", "000", None)  # type: ignore[arg-type]

        assert record.origin_chapter == 0

    def test_generation_follows_parent_record(self):
        record = build_branch_record({"lineage": {"generation": 3}}, "/父代", "000", 1)

        assert record.generation == 3


class TestDomainLastChapterNumber:
    def test_meta_count_wins(self):
        assert last_chapter_number({"chapter_count": 12}, ["chapter_0003"]) == 12
        assert last_chapter_number({"chapter_count": "8 章"}, []) == 8
        assert last_chapter_number({"total_chapters": 5}, []) == 5

    def test_zero_or_bool_counts_fall_through_to_stems(self):
        assert last_chapter_number({"chapter_count": 0, "total_chapters": True}, ["chapter_0002"]) == 2

    def test_falls_back_to_largest_chapter_number(self):
        assert last_chapter_number(None, ["chapter_0003", "chapter_0010", "chapter_0007"]) == 10

    def test_stems_without_digits_are_ignored(self):
        assert last_chapter_number({}, ["draft", "chapter_", "chapter_0004"]) == 4
        assert last_chapter_number({}, ["draft"]) == 0
        assert last_chapter_number({}, []) == 0
