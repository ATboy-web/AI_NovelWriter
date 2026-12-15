"""用例：世代传承的元数据读写（父代候选 / 代际记录写回）。

## 为什么从面板里搬出来

`panels/lineage_panel.novel_candidates` 以前直接 `from app.storage import
read_json_with_backup` 去扫每本小说的 `meta.json`；`_write_lineage` 则有一整段
"优先 `NovelStore.update_meta`，失败就自己读-改-写 `meta.json`" 的兜底 ——
后者的读-改-写分支实测**永远走不到**（`novel_store` 一定存在），却让面板同时
知道了两条写盘路径和 `meta.json` 的字段布局。

搬出来之后，"谁能当父代"与"代际记录怎么落盘"只有一处定义：
- 面板只做选择/展示，写入调用 `write_lineage_record`；
- 写盘统一走 `NovelStore.update_meta`（原子写 + 唯一入口），不再维护第二条路径；
- `parent_candidates` 保留原名 `novel_candidates` 由面板再导出，旧调用点不用改。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from app.domain.lineage import LINEAGE_KEY, LineageRecord, is_within
from app.novel_store import NovelStore
from app.storage import read_json_with_backup

__all__ = ["parent_candidates", "write_lineage_record"]


def parent_candidates(novels_dir: Any, exclude_dir: Any = None) -> list[dict]:
    """列出可作为"父代"的小说（有 `meta.json` 的目录）。

    `exclude_dir` 用来排掉**自己**（不能把自己设为自己的父代 —— 那会造出环），
    以及**自己的后代**（把子代设成父代同样会成环）。

    ⚠️ 方向很容易写反：`is_within(root, target)` 的含义是「target 在 root 之内」。
    要"排除后代"必须写 `is_within(exclude, entry)`（entry 在 exclude 之内），
    而**不是** `is_within(entry, exclude)`（那排除的是祖先 —— 而祖先恰恰是
    最合法的父代候选）。
    """
    root = Path(novels_dir) if novels_dir else None
    if root is None or not root.exists():
        return []
    exclude = Path(exclude_dir).resolve() if exclude_dir else None
    out: list[dict] = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir():
            continue
        meta_path = entry / "meta.json"
        if not meta_path.exists():
            continue
        if exclude is not None:
            if entry.resolve() == exclude:
                continue
            if is_within(exclude, entry):  # entry 是 exclude 的后代 → 不能当父代
                continue
        meta, status = read_json_with_backup(meta_path, default=None)
        if status == "corrupt" or not isinstance(meta, Mapping):
            continue
        record = LineageRecord.from_meta(meta)
        out.append(
            {
                "dir": str(entry),
                "title": str(meta.get("title") or entry.name),
                "generation": record.generation if record else 1,
                "has_lineage": record is not None,
            }
        )
    return out


def write_lineage_record(novel_dir: Any, record: Any, events: Any = None) -> None:
    """把代际记录写进 `meta.json` 的 `lineage` 字段。

    统一走 `NovelStore.update_meta`（原子写 + 唯一入口，写后按 `events` 广播）。
    不保留"读-改-写 `meta.json`"的兜底：`novel_store` 是本仓自己的模块，
    一定可导入；双写路径只会让"损坏时谁负责"的判定分叉。
    """
    NovelStore(novel_dir, events=events).update_meta({LINEAGE_KEY: record.as_dict()})
