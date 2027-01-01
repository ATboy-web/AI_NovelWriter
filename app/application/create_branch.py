"""用例：基于历史检查点创建世界线分支子项目（`timelines/branch_%03d/`）。

## 为什么从 `timeline_ui._create_branch_novel` 里搬出来

那段代码原先直接拼路径、`write_text` 写 `meta.json`、顺手 `shutil.copytree` 角色与设定：
"分支必须挂在父代已有章节的某个决策点上"这件事**只存在于调用者的意图里**，
没有任何一处校验——传进来一个章号 99 而父代只写到第 10 章，分支照样建出来，
起点上下文是空串，分支大纲却要求模型"从决策点续写"。

搬出来之后：
- `validate_checkpoint` 把"分支必须基于历史检查点"变成可测的**拒绝条件**
  （章号不在 `[1, 父代最后一章]` 内直接 `ValueError`，不建任何目录）；
- `next_branch_id` 用「最大编号 + 1」而不是「已有分支个数」：旧写法在
  "000 删掉、002 还在"时数出 1 → 新建 001（侥幸没撞），在"000 与 002 都在"时
  数出 2 → 新建 **002 覆盖现有分支**（真事故，见 `tests/test_create_branch.py`）；
- 元数据改用 `atomic_write_json`（原先 `write_text` 直接截断写，
  写一半断电就得到一个空的 `meta.json`，分支变成"不可打开"）；
- 用例不碰 Tk、不碰 AI：大纲/正文生成仍留在 `timeline_ui`。

## 分层

只依赖 `app.domain.lineage`（记录构造 / 最后一章判定）与 `app.storage`（原子写 + 读备份），
**不** import `app.lineage`（那是兼容层，它反过来 import 应用层，会成环）。

## 分支与父代的路径关系

分支目录是 `timelines/branch_XXX/`，即**父代作品的子目录**。写分支里任何文件
都必须过 `domain.lineage.guard_child_path`（由 `app.adapters.FileChildWriter` /
`lineage.copy_into_child` 在写时强制）；本模块只创建目录与初始元数据，
写前校验 `origin_chapter`，不复制父代历史文件（历史继承走 `inherit_into_child`）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from app.domain.lineage import (
    BRANCH_PARENT_REL,
    BRANCH_PREFIX,
    KIND_BRANCH,
    SCOPE_READONLY_PARENT,
    build_branch_record,
    last_chapter_number,
)
from app.storage import atomic_write_json, read_json_with_backup

from .save_chapter import chapter_file_name

__all__ = ["BranchPlan", "create_branch", "next_branch_id", "validate_checkpoint", "write_branch_meta"]

#: 分支起点上下文预览的最长字数（供大纲生成的提示词，原文截取上限）
CONTEXT_PREVIEW_LIMIT = 2000


@dataclass(frozen=True)
class BranchPlan:
    """一次分支创建的结果：目录、元数据、起点上下文。

    `meta` 是即将落盘的字典（含 `lineage`）；调用方完成写作后把
    `{**plan.meta, "status": "completed"}` 交给 `write_branch_meta` 存回即可。
    """

    branch_id: str
    branch_dir: Path
    title: str
    origin_chapter: int
    meta: dict
    context_text: str


def _parent_meta(parent: Path) -> dict:
    """读父代 `meta.json`（缺失/损坏都当空字典 —— 只是缺标题与代际，不影响建分支）。"""
    data, raw_status = read_json_with_backup(parent / "meta.json", default=None)
    if raw_status == "corrupt" or not isinstance(data, Mapping):
        return {}
    return dict(data)


def _parent_last_chapter(parent: Path) -> int:
    chapters = parent / "chapters"
    stems: list[str] = []
    if chapters.is_dir():
        stems = [path.stem for path in chapters.glob("*.txt")]
    return last_chapter_number(_parent_meta(parent), stems)


def validate_checkpoint(parent_dir: Any, origin_chapter: Any) -> int:
    """校验"分支基于历史检查点"。返回规范化的章号；不合法直接 `ValueError`。

    两条都不满足就无法叫"基于历史"：
    - 章号必须 ≥ 1（决策点来自 timeline 的 `branches[].chapter`）；
    - 父代必须已经有章节，且章号不超过父代最后一章 —— 否则分支的"起点"落在
      还没写的历史里，起点上下文只能是空串，后续生成会从虚空续写。
    """
    if not parent_dir:
        raise ValueError("缺少父代作品目录，无法创建分支")
    parent = Path(parent_dir)
    try:
        chapter = int(origin_chapter)
    except (TypeError, ValueError):
        raise ValueError(f"分支起点章号无效：{origin_chapter!r}") from None
    if chapter < 1:
        raise ValueError(f"分支必须基于一个历史检查点：章号必须 ≥ 1（收到 {chapter}）")
    last = _parent_last_chapter(parent)
    if last <= 0:
        raise ValueError("父代还没有任何章节，无法基于历史检查点创建分支")
    if chapter > last:
        raise ValueError(f"分支起点第 {chapter} 章超出父代已有历史（父代最后一章：第 {last} 章）")
    return chapter


def next_branch_id(parent_dir: Any) -> str:
    """下一个分支编号（`branch_%03d` 的数字部分）：现存最大编号 + 1。

    旧的「已有分支个数」写法会在编号不连续时撞车：`branch_000` 与 `branch_002`
    都在时个数=2 → 新目录也叫 `branch_002` → 覆盖掉已有分支的元数据与正文。
    编号**单调递增且不复用**后，"删除中间某个分支"也不会让新分支顶替旧编号。
    """
    timelines = Path(parent_dir) / BRANCH_PARENT_REL
    max_id = -1
    if timelines.is_dir():
        for entry in timelines.glob(f"{BRANCH_PREFIX}*"):
            suffix = entry.name[len(BRANCH_PREFIX) :]
            if suffix.isdigit():
                max_id = max(max_id, int(suffix))
    return f"{max_id + 1:03d}"


def write_branch_meta(branch_dir: Any, meta: Mapping[str, Any]) -> Path:
    """原子写分支的 `meta.json`（保留全部字段，重新缩进格式化）。"""
    target = Path(branch_dir) / "meta.json"
    atomic_write_json(target, dict(meta), indent=2)
    return target


def _copy_seed_data(parent: Path, branch_dir: Path) -> None:
    """把"起点素材"复制进分支：角色系统与世界观设定（缺失即跳过，不算失败）。"""
    import shutil

    src_chars_dir = parent / "characters"
    if src_chars_dir.exists():
        shutil.copytree(src_chars_dir, branch_dir / "characters", dirs_exist_ok=True)

    src_memory = parent / "memory"
    b_memory = branch_dir / "memory"
    b_memory.mkdir(exist_ok=True)
    for fname in ("settings.json", "global_summary.txt"):
        src_file = src_memory / fname
        if src_file.exists():
            shutil.copy2(src_file, b_memory / fname)


def create_branch(
    parent_dir: Any,
    decision_point: Mapping[str, Any],
    n_chapters: int,
    *,
    branch_id: str | None = None,
    fork_kind: str = "",
    fork_trigger: str = "",
) -> BranchPlan:
    """在 `parent_dir` 下创建分支子项目并写完初始元数据，返回 `BranchPlan`。

    只做"建目录 + 写 meta + 复制起点素材"；**不做**大纲/正文生成（那是 `timeline_ui`
    的 AI 流程）。`origin_chapter` 不合法时在建目录**之前**就抛 `ValueError`，
    因此失败不会留下半个分支目录。

    `fork_kind` / `fork_trigger`（W7）说明"哪种分叉 / 为什么分叉"，写进
    `meta.lineage`（受控词表与归一规则见 `domain.lineage`）；不传时与旧行为一致。
    """
    parent = Path(parent_dir)
    chapter = validate_checkpoint(parent, decision_point.get("chapter", 0))
    alternative = str(decision_point.get("alternative", "") or "")
    title = f"分支: {alternative[:30]}"
    bid = str(branch_id) if branch_id else next_branch_id(parent)

    branch_dir = parent / BRANCH_PARENT_REL / f"{BRANCH_PREFIX}{bid}"
    (branch_dir / "chapters").mkdir(parents=True, exist_ok=True)
    (branch_dir / "summaries").mkdir(exist_ok=True)

    record = build_branch_record(
        _parent_meta(parent), parent, bid, chapter, title, fork_kind=fork_kind, fork_trigger=fork_trigger
    )
    # 分支与父代**同一代**（另一条世界线），但对父代依然只读 —— 这两点由 record 决定，
    # 这里显式断言一次：若将来 `build_branch_record` 被改坏，建元数据时就炸而不是静默。
    assert record.kind == KIND_BRANCH and record.child_scope == SCOPE_READONLY_PARENT  # noqa: S101

    meta: dict[str, Any] = {
        "title": title,
        "name": title,
        "origin_chapter": chapter,
        "original_decision": str(decision_point.get("decision", "") or ""),
        "original_choice": str(decision_point.get("chosen", "") or ""),
        "branch_choice": alternative,
        "chapter_count": int(n_chapters),
        "created_at": datetime.now().isoformat(),
        "status": "pending",
        "lineage": record.as_dict(),
    }
    # 分支起点的状态快照（W4）：父代时间线里有结构化 `changes` 时才有内容；
    # 没有就**不写这个键**（保持老分支元数据的形状不变）。快照是起点事实，
    # 之后分支自己写的事件不再回写这里。
    try:
        from app.application.chapter_state import project_state

        snapshot = project_state(parent, chapter)["state"]
    except Exception:  # noqa: BLE001 - 快照只是附加信息，坏了不能影响建分支
        snapshot = {}
    if snapshot:
        meta["state_snapshot"] = snapshot

    write_branch_meta(branch_dir, meta)
    _copy_seed_data(parent, branch_dir)

    origin_file = parent / "chapters" / chapter_file_name(chapter)
    context_text = origin_file.read_text(encoding="utf-8")[:CONTEXT_PREVIEW_LIMIT] if origin_file.exists() else ""
    return BranchPlan(
        branch_id=bid,
        branch_dir=branch_dir,
        title=title,
        origin_chapter=chapter,
        meta=meta,
        context_text=context_text,
    )
