"""领域规则与文件适配器的**直接**测试。

这五个模块此前都靠"上层流程顺带跑到"：`domain.prose` 的断句判据只有 61% 被
直接覆盖，`adapters.child_writer` 62%，`adapters.path_probe` 干脆没有专属测试。
它们都是纯逻辑/纯文件操作，自足测完的成本很低 —— 不测的代价是"续集复制漏文件"
或"烂尾判定反了"这类静默错误。
"""

from __future__ import annotations

import json

import pytest

from app.adapters.child_writer import FileChildWriter
from app.adapters.file_lineage import FileLineageMetaReader
from app.adapters.path_probe import FilesystemProbe, NeverExistsProbe
from app.domain.lineage import KIND_BRANCH, LineageRecord, branches_dir
from app.domain.plot import CONTEXT_RATIOS, PLOT_TYPES, normalize_plot_analysis
from app.domain.prose import looks_truncated

# ------------------------------------------------------------------ domain.prose


class TestLooksTruncated:
    @pytest.mark.parametrize("text", ["", None, "   \n"])
    def test_empty_is_not_truncated(self, text):
        assert looks_truncated(text) is False

    @pytest.mark.parametrize("tail", ["。", "！", "？", "…", "—", ".", "!", "?", "」", '"'])
    def test_sentence_end_is_complete(self, tail):
        assert looks_truncated("他推开门" + tail) is False

    @pytest.mark.parametrize("tail", ["，", "、", "；", "：", ",", ";", ":"])
    def test_mid_sentence_punctuation_is_truncated(self, tail):
        """中文逗号/顿号/分号结尾 ⇒ 明确还在句中，必须续写。"""
        assert looks_truncated("他推开门" + tail) is True

    def test_plain_text_treated_as_complete(self):
        """无法判断时按"完整"处理 —— 误判完整只是结尾略突兀，误判截断会把好结尾改坏。"""
        assert looks_truncated("他推开门走了进去") is False

    def test_trailing_whitespace_ignored(self):
        assert looks_truncated("他推开门，   ") is True


# ------------------------------------------------------------------- domain.plot


class TestNormalizePlotAnalysis:
    def test_legal_type_kept(self):
        assert normalize_plot_analysis({"type": "action"})["type"] == "action"

    def test_type_derived_from_budget_table(self):
        """`PLOT_TYPES` 必须与 `CONTEXT_RATIOS` 同源，否则某一阶段预算会查不到。"""
        assert set(PLOT_TYPES) == set(CONTEXT_RATIOS)

    @pytest.mark.parametrize("bad", ["climax", "", None, 123, {"nested": 1}, ["a"]])
    def test_illegal_type_falls_back(self, bad):
        """模型返回不可哈希的 type（dict）时，不能让 `CONTEXT_RATIOS.get` 抛 TypeError。"""
        assert normalize_plot_analysis({"type": bad})["type"] == "writing"

    def test_other_fields_preserved(self):
        result = normalize_plot_analysis({"type": "action", "pace": "fast", "foreshadowing": ["刀"]})

        assert result["pace"] == "fast"
        assert result["foreshadowing"] == ["刀"]

    def test_does_not_mutate_input(self):
        raw = {"type": "climax"}

        normalize_plot_analysis(raw)

        assert raw == {"type": "climax"}


# ----------------------------------------------------------------- domain.lineage


class TestLineageRecordBranch:
    def test_is_branch_true(self):
        assert LineageRecord(kind=KIND_BRANCH, branch_id="003").is_branch is True

    def test_is_branch_false_for_plain_novel(self):
        assert LineageRecord().is_branch is False

    def test_branches_dir_without_parent(self):
        """父代为空 ⇒ None（调用方据此用 `NeverExistsProbe`）。"""
        assert branches_dir("") is None
        assert branches_dir(None) is None

    def test_branches_dir_joins_timelines(self):
        assert branches_dir("D:/novels/父代").name == "timelines"


# --------------------------------------------------------- adapters.child_writer


class TestChildWriter:
    def test_copy_directory_recursively(self, tmp_path):
        parent = tmp_path / "parent"
        child = tmp_path / "child"
        (parent / "characters").mkdir(parents=True)
        (parent / "characters" / "甲.json").write_text("{}", encoding="utf-8")
        child.mkdir()

        assert FileChildWriter().copy(str(parent), str(child), "characters") is True
        assert (child / "characters" / "甲.json").exists()

    def test_copy_directory_merges_existing(self, tmp_path):
        """子代已有 characters/（续集流程先建过）⇒ 合并而不是报错。"""
        parent = tmp_path / "parent"
        child = tmp_path / "child"
        (parent / "characters").mkdir(parents=True)
        (parent / "characters" / "甲.json").write_text("{}", encoding="utf-8")
        (child / "characters").mkdir(parents=True)
        (child / "characters" / "乙.json").write_text("{}", encoding="utf-8")

        assert FileChildWriter().copy(str(parent), str(child), "characters") is True
        assert (child / "characters" / "乙.json").exists(), "合并时把子代已有文件删了"

    def test_copy_single_file_creates_parent_dirs(self, tmp_path):
        parent = tmp_path / "parent"
        child = tmp_path / "child"
        parent.mkdir()
        (parent / "meta.json").write_text('{"a": 1}', encoding="utf-8")
        child.mkdir()

        assert FileChildWriter().copy(str(parent), str(child), "meta.json") is True
        assert json.loads((child / "meta.json").read_text(encoding="utf-8")) == {"a": 1}

    def test_copy_traversal_rejected(self, tmp_path):
        """越界路径必须抛 ValueError（由 resolve_child_target 把关）。

        ❗ 源文件必须**真的存在**，否则会在第 26 行先因"源不存在"返回 False，
        护栏那一步根本走不到 —— 那样测的是"文件缺失"，不是"越界拦截"。
        """
        parent = tmp_path / "parent"
        child = tmp_path / "child"
        parent.mkdir()
        child.mkdir()
        (tmp_path / "外面.txt").write_text("越界文件", encoding="utf-8")

        with pytest.raises(ValueError):
            FileChildWriter().copy(str(parent), str(child), "../外面.txt")

    def test_write_text(self, tmp_path):
        child = tmp_path / "child"
        child.mkdir()

        assert FileChildWriter().write_text(str(child), "notes/a.txt", "内容") is True
        assert (child / "notes" / "a.txt").read_text(encoding="utf-8") == "内容"


# --------------------------------------------------------- adapters.file_lineage


class TestFileLineageReader:
    def test_missing_dir(self, tmp_path):
        meta, status, exists = FileLineageMetaReader().read(str(tmp_path / "没有这个目录"))

        assert (meta, status, exists) == ({}, "missing", False)

    def test_corrupt_meta(self, tmp_path):
        (tmp_path / "meta.json").write_text("{ 坏", encoding="utf-8")

        meta, status, exists = FileLineageMetaReader().read(str(tmp_path))

        assert meta == {}
        assert status == "corrupt", "损坏必须显式报 corrupt，不能当成'没有代际信息'"
        assert exists is True

    def test_non_mapping_meta(self, tmp_path):
        """meta.json 是合法 JSON 但不是对象 ⇒ 返回空 dict + 原状态。"""
        (tmp_path / "meta.json").write_text("[1, 2]", encoding="utf-8")

        meta, _status, exists = FileLineageMetaReader().read(str(tmp_path))

        assert meta == {}
        assert exists is True

    def test_valid_meta(self, tmp_path):
        (tmp_path / "meta.json").write_text(json.dumps({"title": "书", "lineage": {"generation": 2}}), "utf-8")

        meta, _status, exists = FileLineageMetaReader().read(str(tmp_path))

        assert meta["title"] == "书"
        assert exists is True


# ------------------------------------------------------------- adapters.path_probe


class TestPathProbe:
    def test_filesystem_probe_found_and_missing(self, tmp_path):
        (tmp_path / "a.txt").write_text("x", encoding="utf-8")
        probe = FilesystemProbe(tmp_path)

        assert probe.exists("a.txt") is True
        assert probe.exists("b.txt") is False

    def test_filesystem_probe_without_root(self):
        """`root` 为空 ⇒ 一律"不存在"（配合 `NeverExistsProbe` 的语义）。"""
        assert FilesystemProbe(None).exists("a.txt") is False

    def test_filesystem_probe_swallows_oserror(self, tmp_path, monkeypatch):
        """权限/长路径等系统级问题按"不存在"处理 —— 继承计划不该整体失败。"""
        from pathlib import Path

        def boom(self, *a, **kw):
            raise OSError("权限不足")

        monkeypatch.setattr(Path, "exists", boom)

        assert FilesystemProbe(tmp_path).exists("a.txt") is False

    def test_never_exists_probe(self):
        assert NeverExistsProbe().exists("任何路径") is False
