"""`app/application/lineage_meta.py`（世代传承元数据用例）的测试。

## 这组用例锁住什么

从 `panels/lineage_panel.py` 搬出来的两件事：
- **父代候选**：扫 novels 目录的 `meta.json`，排除自己与自己的后代（方向最容易写反：
  `is_within(exclude, entry)` 才是"entry 是 exclude 的后代"）；
- **代际记录写回**：统一走 `NovelStore.update_meta`（保留 meta.json 里其他键，原子写，
  写后广播 `novel.meta_changed`）。旧面板还有一条"读-改-写 meta.json"的兜底分支，
  实测永远走不到，已删除 —— 双写路径只会让"损坏时谁负责"的判定分叉。
"""

from __future__ import annotations

import json
from pathlib import Path

from app.application import lineage_meta as lm
from app.domain.lineage import LineageRecord


def _novel(root: Path, name: str, meta: object | None = None) -> Path:
    novel = root / name
    novel.mkdir(parents=True)
    if meta is not None:
        text = meta if isinstance(meta, str) else json.dumps(meta, ensure_ascii=False)
        (novel / "meta.json").write_text(text, encoding="utf-8")
    return novel


class TestParentCandidates:
    def test_missing_root_returns_empty(self, tmp_path):
        assert lm.parent_candidates(None) == []
        assert lm.parent_candidates(tmp_path / "不存在") == []

    def test_lists_novels_with_meta(self, tmp_path):
        _novel(tmp_path, "甲", {"title": "甲书"})
        _novel(tmp_path, "乙", {"title": "乙书", "lineage": {"generation": 3, "parent_novel": "/x"}})

        rows = lm.parent_candidates(tmp_path)

        by_dir = {Path(row["dir"]).name: row for row in rows}
        assert set(by_dir) == {"甲", "乙"}
        assert by_dir["甲"] == {
            "dir": str(tmp_path / "甲"),
            "title": "甲书",
            "generation": 1,
            "has_lineage": False,
        }
        assert by_dir["乙"]["title"] == "乙书"
        assert by_dir["乙"]["generation"] == 3
        assert by_dir["乙"]["has_lineage"] is True

    def test_title_falls_back_to_directory_name(self, tmp_path):
        _novel(tmp_path, "无名书", {})

        rows = lm.parent_candidates(tmp_path)

        assert len(rows) == 1
        assert rows[0]["title"] == "无名书"

    def test_skips_non_directories_and_dirs_without_meta(self, tmp_path):
        (tmp_path / "散文件.txt").write_text("不是作品", encoding="utf-8")
        _novel(tmp_path, "没有元数据")
        _novel(tmp_path, "甲", {"title": "甲书"})

        rows = lm.parent_candidates(tmp_path)

        assert [Path(row["dir"]).name for row in rows] == ["甲"]

    def test_skips_corrupt_or_non_mapping_meta(self, tmp_path):
        _novel(tmp_path, "坏 JSON", "{坏")
        _novel(tmp_path, "列表", ["甲"])
        _novel(tmp_path, "正常", {"title": "正常书"})

        rows = lm.parent_candidates(tmp_path)

        assert [Path(row["dir"]).name for row in rows] == ["正常"]

    def test_excludes_self_and_descendants(self, tmp_path):
        """排除的是**自己 + 自己的后代**；祖先与旁系仍可当父代。"""
        parent = _novel(tmp_path, "父代", {"title": "父代"})
        child = _novel(parent, "后代", {"title": "后代"})
        _novel(tmp_path, "旁系", {"title": "旁系"})

        from_child = {Path(row["dir"]).name for row in lm.parent_candidates(tmp_path, exclude_dir=child)}
        from_parent = {Path(row["dir"]).name for row in lm.parent_candidates(tmp_path, exclude_dir=parent)}

        assert "后代" not in from_child
        assert from_child == {"父代", "旁系"}, "祖先（父代）是合法候选，不能被子代排除"
        assert "父代" not in from_parent
        assert "后代" not in from_parent, "后代也不能当父代（会成环）"
        assert from_parent == {"旁系"}

    def test_exclude_ancestor_excludes_everything_below_it(self, tmp_path):
        """`exclude` 是根目录（或其祖先）时，其下每本作品都是"后代" ⇒ 全排除。"""
        _novel(tmp_path, "甲", {"title": "甲书"})

        assert lm.parent_candidates(tmp_path, exclude_dir=tmp_path) == []


class TestWriteLineageRecord:
    def test_merges_into_existing_meta_and_publishes(self, tmp_path):
        novel = _novel(tmp_path, "续作", {"title": "续作", "extra": {"keep": True}})
        published: list[tuple[str, dict]] = []

        class _Bus:
            def publish(self, topic, payload):
                published.append((topic, payload))

        record = LineageRecord(
            generation=2,
            parent_novel=str(tmp_path / "父代"),
            parent_title="父代",
            era_gap_years=4,
            inherited={"characters": True, "outline": False},
        )

        lm.write_lineage_record(novel, record, events=_Bus())

        meta = json.loads((novel / "meta.json").read_text(encoding="utf-8"))
        assert meta["title"] == "续作", "update_meta 必须保留已有键，不能整份覆盖"
        assert meta["extra"] == {"keep": True}
        assert meta["lineage"]["generation"] == 2
        assert meta["lineage"]["parent_novel"] == str(tmp_path / "父代")
        assert meta["lineage"]["era_gap_years"] == 4
        assert meta["lineage"]["inherited"]["outline"] is False
        assert published and published[0][0] == "novel.meta_changed"

    def test_works_without_event_bus(self, tmp_path):
        novel = _novel(tmp_path, "续作")
        record = LineageRecord(generation=2, parent_novel="/父代")

        lm.write_lineage_record(novel, record)

        meta = json.loads((novel / "meta.json").read_text(encoding="utf-8"))
        assert meta["lineage"]["generation"] == 2
