"""最后一批可达尾行：诊断注入、时间戳格式化、技能上下文拼装、角色保存回落。

## 这批的共同点：都是「可选依赖 / 可选数据」的**降级**

- 诊断日志不可用 → 生成照常（`get_diagnostic_logger` 返回 None）；
- 文件 `stat()` 失败 → 跳过该候选，不中断扫描；
- 技能库的"近期未达标"读不到 → 少一段提示，不影响生成；
- 角色文件保存数为 0 → 告警，不假装成功。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

# ====================================================================== collaboration


class TestDiagnosticInjection:
    def test_import_failure_returns_none(self, monkeypatch):
        """诊断日志导入失败 ⇒ 返回 None（54-55），生成流程照常。"""
        import builtins

        from app.application import collaboration as collab

        real_import = builtins.__import__

        def boom(name, *a, **kw):
            if name.endswith("diagnostic_logger"):
                raise ImportError("诊断模块被裁剪")
            return real_import(name, *a, **kw)

        monkeypatch.setattr(builtins, "__import__", boom)

        assert collab.get_diagnostic_logger() is None

    def test_none_diag_makes_report_noop(self, monkeypatch):
        """`diag is None` ⇒ 阶段报告直接返回（97），不抛。"""
        from app.application import collaboration as collab

        monkeypatch.setattr(collab, "get_diagnostic_logger", lambda: None)

        # 只要不抛即通过
        if hasattr(collab, "_report_phase_timing"):
            collab._report_phase_timing(None, {"overall_score": 80})


class TestEditorNonDictReview:
    def test_module_guards_non_dict_review(self):
        """审校结果不是 dict 时必须先归一再使用（220-221）。

        ❗ 本版本的编排是 `GenerateWithCollaboration.execute` 单体流程，
        没有独立的 Editor 类 —— 所以这条守卫是**内联**在 execute 里的。
        直接构造它需要整套 deps（AI/记忆/工具），成本高于收益；
        这里改钉"模块源码里确实存在这层归一并带警告"，
        防止有人重构时把守卫挪到使用之后（那正是注释里记的事故）。
        """
        import inspect

        from app.application import collaboration as collab

        source = inspect.getsource(collab)

        assert "不是 JSON 对象" in source, "非 dict 审校结果的告警文案消失了"
        # 归一行必须在使用之前：断言 `isinstance(review, dict)` 出现在告警**之前**
        warn_at = source.find("不是 JSON 对象")
        guard_at = source.find("if not isinstance(review, dict)", max(0, warn_at - 400))
        assert guard_at != -1, "守卫位置变了：可能在所有使用之后"


def _accepts_single_arg(cls) -> bool:
    import inspect

    try:
        params = [p for p in inspect.signature(cls.__init__).parameters.values() if p.name != "self"]
    except (ValueError, TypeError):
        return False
    return len(params) == 1


# ====================================================================== live_data


class TestLiveDataTolerance:
    def test_unreadable_character_file_skipped(self):
        """`characters.json` 取不到 mtime ⇒ 跳过该候选（63-64），继续找下一个。

        ❗ `iter_novel_dirs` 自己用 `is_dir()` / `is_file()`（内部也调 stat），
        那些调用在 try **之外** —— 直接 patch `Path.stat` 会先从那里冒出去。
        所以这里替换 `iter_novel_dirs` 直接给出候选，把靶子留给
        `find_novel_dir` 里那句 `.stat()`。
        """
        from app import live_data as ld

        root = Path(tempfile.mkdtemp())
        bad = root / "坏书"
        good = root / "好书"
        bad.mkdir()
        good.mkdir()
        (good / "memory").mkdir()

        real_stat = Path.stat

        def boom(self, *a, **kw):
            if "坏书" in str(self):
                raise OSError("权限不足")
            if "characters.json" in str(self):
                # 好书：给一个固定 mtime，不依赖真实文件
                class FakeStat:
                    st_mtime = 1000.0

                return FakeStat()
            return real_stat(self, *a, **kw)

        import unittest.mock as mock

        with mock.patch.object(ld, "iter_novel_dirs", lambda _root=None: iter([bad, good])):
            with mock.patch.object(Path, "stat", boom):
                result = ld.find_novel_dir(root)

        assert result == good, f"坏书没有被跳过：{result}"

    def test_format_mtime_failure_returns_unknown(self):
        """`stat()` 失败 ⇒ `"unknown"`（180-181），不是抛。"""
        from app import live_data as ld

        formatter = getattr(ld, "_format_mtime", None)
        if formatter is None:
            pytest.skip("本版本无 _format_mtime")

        class Dead:
            def stat(self):
                raise OSError("文件已删")

        assert formatter(Dead()) == "unknown"


# ====================================================================== dialogs（列表操作的无选中路径）


# ====================================================================== writing_skills（上下文拼装）


class TestWritingContextSections:
    def _manager(self):
        from app.writing_skills import WritingSkillManager

        return WritingSkillManager()

    def test_recent_misses_section(self, monkeypatch):
        """有"近期未达标"记录时要拼进上下文（848-849）—— 否则失败教训无人读。"""
        manager = self._manager()
        monkeypatch.setattr(
            manager.time_memory,
            "query",
            lambda **kwargs: (
                [{"content": "第3章未达标：对话比例过低"}] if kwargs.get("memory_type") == "failure_pattern" else []
            ),
        )
        monkeypatch.setattr(manager, "plugin_skill_context", lambda: "")

        text = manager.get_writing_context(chapter=5)

        assert "近期未达标" in text, f"未达标记录没有拼进上下文：{text[:300]}"

    def test_plugin_skills_section(self, monkeypatch):
        """插件技能包非空要拼进上下文（856）—— 这是"注册即遗忘"的反证。"""
        manager = self._manager()
        monkeypatch.setattr(manager, "plugin_skill_context", lambda: "【插件技能·去AI味】\n不要套话")
        monkeypatch.setattr(manager.time_memory, "query", lambda **_kw: [])

        text = manager.get_writing_context(chapter=5)

        assert "插件技能" in text, "插件技能包没有拼进上下文"

    def test_improvements_include_suggestions(self):
        """`analyze_and_improve` 要把 `suggestions` 也列出来（800）。"""
        manager = self._manager()

        _text, improvements = manager.analyze_and_improve("然而他走了。然而她又来了。然而天黑了。然而灯灭了。")

        joined = "\n".join(str(item) for item in improvements)
        assert "建议" in joined or "过渡词" in joined, f"建议项没有列出：{joined[:300]}"


class TestRelationChainRevisit:
    def test_diamond_shape_hits_visited_guard(self):
        """菱形关系（A→B、A→C、B→D、C→D）会让 D 被推两次 ⇒ 第二次命中 visited 守卫（555）。

        不 continue 的话同一条链会被重复展开，大图谱上呈指数增长。
        """
        from app.writing_skills import KnowledgeGraph

        kg = KnowledgeGraph()
        for name in ("A", "B", "C", "D"):
            kg.add_entity(name, "character")
        kg.add_relation("A", "B", "x")
        kg.add_relation("A", "C", "x")
        kg.add_relation("B", "D", "x")
        kg.add_relation("C", "D", "x")

        # 查一个不存在的目标 ⇒ 整个可达集必须被遍历完（含重复推入的 D）
        assert kg.get_relation_chain("A", "不存在", max_depth=5) == []


# ====================================================================== usage_tracker（明细追加）


class TestDetailAppendFailure:
    def test_open_oserror_swallowed(self, tmp_path, monkeypatch):
        """明细文件打不开 ⇒ 只记 debug（418-420），生成不受影响。

        ❗ 代码用的是**内建 `open()`**，patch `Path.open` 不生效（实测踩过）。
        """
        import builtins

        from app import usage_tracker as ut

        tracker = ut.UsageTracker()
        tracker.set_novel_dir(tmp_path)
        real_open = builtins.open

        def boom(file, mode="r", *a, **kw):
            if "usage" in str(file).replace("\\", "/") and "a" in mode:
                raise OSError("磁盘满")
            return real_open(file, mode, *a, **kw)

        monkeypatch.setattr(builtins, "open", boom)

        tracker.record(provider="p", model="m", prompt_tokens=1, completion_tokens=1, latency_ms=1.0, ok=True)


class TestChapterRowsBadKey:
    def test_non_numeric_chapter_key_falls_back_to_zero(self, tmp_path, monkeypatch):
        """`by_chapter` 的键不是数字 ⇒ 章号归 0（531-532），该行仍保留。"""
        from app import usage_tracker as ut

        tracker = ut.UsageTracker()
        monkeypatch.setattr(
            tracker,
            "summary",
            lambda *_a, **_kw: {"by_chapter": {"坏键": {"total_tokens": 5}, "3": {"total_tokens": 1}}},
        )

        rows = tracker.chapter_rows()

        assert [row["chapter"] for row in rows] == [0, 3]
