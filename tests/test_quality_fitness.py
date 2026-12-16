"""综合分（W6）：`app.domain.quality.fitness` 与编排层的通过判定。

原流程只看评审模型给的一个 `overall_score`。这有两处盲区：
"88 分但只写了 40% 字数"和"88 分但体检抓到全知旁白"都会被判通过。
综合分把 评审维度分 / 字数贴近度 / 文风体检 / 重复度 合成 0–1 标量，
只在**工业模式**（`review_mode != "free"` 且设了阈值）参与判定；
默认的自由模式行为完全不变 —— 写作不该被单一标量绑架。

本文件钉住：
- `gaussian` / `length_score` / `lint_score` 的数值边界；
- 缺失分量**重新归一**（否则"没体检"会被算成"体检 0 分"）；
- 编排层的通过/不通过/待人工三分支，以及 `last_fitness`、`needs_human_review`；
- 文风体检 critical 只在 `prose_lint_block=True` 时阻断；
- 评审记录（`ReviewRecord`）对 `lint` 字段的保存与往返。
"""

from __future__ import annotations

import math
import threading

import pytest

from app.domain.quality import (
    DEFAULT_WEIGHTS,
    LINT_CRITICAL_PENALTY,
    LINT_WARNING_PENALTY,
    fitness,
    fitness_breakdown,
    gaussian,
    length_score,
    lint_score,
)

# ============================================================ 领域纯函数


class TestGaussian:
    def test_peak_at_target(self):
        assert gaussian(100, 100, 10) == pytest.approx(1.0)

    def test_symmetric_and_decaying(self):
        near = gaussian(110, 100, 10)
        far = gaussian(130, 100, 10)

        assert near == pytest.approx(math.exp(-0.5))
        assert gaussian(90, 100, 10) == pytest.approx(near)
        assert 0 < far < near < 1

    def test_zero_sigma_degrades_to_equality(self):
        assert gaussian(5, 5, 0) == 1.0
        assert gaussian(5, 6, 0) == 0.0
        assert gaussian(5, 5, -1) == 1.0

    def test_numeric_strings_accepted_and_junk_returns_zero(self):
        assert gaussian("100", "100", "10") == pytest.approx(1.0)
        assert gaussian("abc", 100, 10) == 0.0
        assert gaussian(None, 100, 10) == 0.0


class TestLengthScore:
    def test_target_missing_or_non_positive_returns_none(self):
        assert length_score(1000, None) is None
        assert length_score(1000, 0) is None
        assert length_score(1000, -5) is None
        assert length_score("坏", 1000) is None

    def test_exact_length_is_one(self):
        assert length_score(3000, 3000) == pytest.approx(1.0)

    def test_sigma_uses_ratio_with_floor(self):
        # 目标 3000 ⇒ sigma = 450
        assert length_score(3450, 3000) == pytest.approx(math.exp(-0.5), abs=1e-6)
        # 目标 100 ⇒ 15 小于下限 50 ⇒ sigma = 50
        assert length_score(150, 100) == pytest.approx(math.exp(-0.5), abs=1e-6)

    def test_zero_length_is_low_but_nonzero(self):
        score = length_score(0, 1000)

        assert 0 < score < 0.01


class TestLintScore:
    def test_none_means_no_report(self):
        assert lint_score(None) is None
        assert lint_score("不是报告") is None

    def test_clean_report_is_one(self):
        from app.domain.prose import LintReport

        assert lint_score(LintReport()) == 1.0
        assert lint_score({"issues": []}) == 1.0

    def test_penalties_for_critical_and_warning(self):
        from app.domain.prose import LintIssue, LintReport

        report = LintReport(
            issues=[
                LintIssue(code="omniscient_narration", severity="critical", message="x"),
                LintIssue(code="long_sentences", severity="warning", message="y"),
                LintIssue(code="paragraph_too_dense", severity="warning", message="z"),
            ]
        )

        assert lint_score(report) == pytest.approx(1.0 - LINT_CRITICAL_PENALTY - 2 * LINT_WARNING_PENALTY)

    def test_dict_form_uses_issues_or_blocking(self):
        assert lint_score({"issues": [{"severity": "critical", "message": "x"}]}) == pytest.approx(0.75)
        # `as_dict()` 一定带 issues 列表：有它就以它为准，不再重复看 blocking
        assert lint_score({"blocking": [{"severity": "critical"}], "issues": []}) == 1.0
        # 只给了 blocking 的手写形状（没有 issues 键）时退回 blocking
        assert lint_score({"blocking": [{"severity": "critical"}]}) == pytest.approx(0.75)
        assert lint_score({"blocking": [{"message": "没写严重度"}]}) == pytest.approx(1.0 - LINT_WARNING_PENALTY)
        assert lint_score({"blocking": "坏形状"}) == 1.0

    def test_penalty_clamped_at_zero(self):
        issues = [{"severity": "critical"}] * 8

        assert lint_score({"issues": issues}) == 0.0


class TestFitnessBreakdown:
    def test_full_components_weighted_sum(self):
        review = {"character_consistency": 80, "plot_logic": 80, "overall_score": 80}
        lint = {"issues": []}

        result = fitness_breakdown(
            review_scores=review,
            lint_report=lint,
            word_count=3000,
            target_words=3000,
            repetition=0.1,
        )

        assert result["components"]["review"] == 0.8
        assert result["components"]["length"] == 1.0
        assert result["components"]["lint"] == 1.0
        assert result["components"]["repetition"] == 0.9
        assert result["weights"] == {"review": 0.55, "length": 0.2, "lint": 0.15, "repetition": 0.1}
        assert result["total"] == pytest.approx(0.88)

    def test_missing_components_renormalise(self):
        """只有评审分与重复度时不能按 0 计其余三项 —— 那会把「没体检」算成「体检 0 分」。"""
        result = fitness_breakdown(review_scores=80, repetition=0.1)

        assert set(result["components"]) == {"review", "repetition"}
        assert result["weights"]["review"] == pytest.approx(0.55 / 0.65, abs=1e-4)
        assert result["weights"]["repetition"] == pytest.approx(0.10 / 0.65, abs=1e-4)
        assert result["total"] == pytest.approx((0.55 * 0.8 + 0.10 * 0.9) / 0.65, abs=1e-3)

    def test_no_components_yields_zero(self):
        result = fitness_breakdown(review_scores=None)

        assert result == {"total": 0.0, "components": {}, "weights": {}}

    def test_all_zero_weights_yields_zero(self):
        result = fitness_breakdown(
            review_scores=80,
            weights={"review": 0, "length": 0, "lint": 0, "repetition": 0},
        )

        assert result == {"total": 0.0, "components": {}, "weights": {}}

    def test_custom_weights_override_and_bad_values_ignored(self):
        result = fitness_breakdown(
            review_scores=80,
            lint_report={"issues": [{"severity": "critical"}]},
            weights={"review": 1.0, "lint": 0.0, "length": "坏", "unknown": 5},
        )

        assert result["weights"] == {"review": 1.0, "lint": 0.0}
        assert result["total"] == 0.8, "lint 权重为 0 时不应拖低综合分"

    def test_review_score_shapes(self):
        nested = fitness_breakdown(review_scores={"dimensions": {"a": 90, "b": 70}, "overall": 10})
        listed = fitness_breakdown(review_scores=[80, "坏", None, True, float("nan"), 100])
        overall_only = fitness_breakdown(review_scores={"overall_score": 88})

        assert nested["components"]["review"] == 0.8, "有 dimensions 时按维度均值，不看 overall"
        assert listed["components"]["review"] == 0.9, "非数值/bool/NaN 被忽略"
        assert overall_only["components"]["review"] == 0.88
        assert fitness_breakdown(review_scores={"a": True})["components"] == {}

    def test_review_scores_clamped(self):
        assert fitness_breakdown(review_scores=150)["components"]["review"] == 1.0
        assert fitness_breakdown(review_scores=-20)["components"]["review"] == 0.0

    def test_repetition_edges(self):
        base = fitness_breakdown(review_scores=80, repetition=None)
        bool_rep = fitness_breakdown(review_scores=80, repetition=True)
        bad_rep = fitness_breakdown(review_scores=80, repetition="坏")

        assert "repetition" not in base["components"]
        assert "repetition" not in bool_rep["components"]
        assert "repetition" not in bad_rep["components"]
        assert fitness_breakdown(review_scores=80, repetition=1.0)["components"]["repetition"] == 0.0
        assert fitness_breakdown(review_scores=80, repetition=-3)["components"]["repetition"] == 1.0

    def test_fitness_wrapper_matches_breakdown(self):
        kwargs = {"review_scores": 72, "word_count": 2800, "target_words": 3000, "repetition": 0.2}

        assert fitness(**kwargs) == fitness_breakdown(**kwargs)["total"]

    def test_default_weights_sum_to_one(self):
        assert sum(DEFAULT_WEIGHTS.values()) == pytest.approx(1.0)


# ============================================================ 评审记录字段


class TestReviewRecordLintField:
    def test_default_lint_is_empty_dict(self):
        from app.review_store import ReviewRecord

        record = ReviewRecord(chapter=1)

        assert record.lint == {} and record.as_dict()["lint"] == {}

    def test_normalize_review_keeps_lint_payload(self):
        from app.review_store import normalize_review

        lint = {"ok": False, "blocking": [{"code": "omniscient_narration"}], "blocking_codes": ["omniscient_narration"]}
        record = normalize_review({"overall_score": 80}, 2, model="m", lint=lint)

        assert record.lint["blocking_codes"] == ["omniscient_narration"]
        data = record.as_dict()
        assert data["lint"]["blocking_codes"] == ["omniscient_narration"]

    def test_normalize_review_ignores_bad_lint_argument(self):
        from app.review_store import normalize_review

        assert normalize_review({"overall_score": 80}, 2, lint="坏").lint == {}
        assert normalize_review("不是字典", 2, lint={"ok": True}).lint == {"ok": True}

    def test_round_trip_from_dict(self):
        from app.review_store import ReviewRecord

        record = ReviewRecord(chapter=3, overall=82.0, lint={"ok": True, "issues": []})
        restored = ReviewRecord.from_dict(record.as_dict())

        assert restored.lint == {"ok": True, "issues": []}
        assert ReviewRecord.from_dict({"chapter": 3, "lint": "坏"}).lint == {}
        assert ReviewRecord.from_dict({"chapter": 3}).lint == {}


# ============================================================ 编排层判定


def _collab_deps(**overrides):
    """构造编排依赖；`calls["review"]` / `calls["revise"]` 记录实际调用次数。"""
    from app.application.collaboration import CollaborationDeps

    logs: list[str] = []
    calls: dict[str, list[int]] = {"review": [], "revise": []}

    def default_reviewer(chapter_num, content, previous_feedback=""):
        return {"overall_score": 80, "issues": [], "suggestions": [], "dimensions": {"a": 80, "b": 80}}

    def default_revise(chapter_num, content, review, outline, context="", prev_ending=""):
        return content + "（修订）"

    reviewer_impl = overrides.pop("reviewer_evaluate", default_reviewer)
    revise_impl = overrides.pop("writer_revise", default_revise)

    def reviewer(*args, **kwargs):
        calls["review"].append(args[0] if args else 0)
        return reviewer_impl(*args, **kwargs)

    def revise(*args, **kwargs):
        calls["revise"].append(args[0] if args else 0)
        return revise_impl(*args, **kwargs)

    params = dict(
        log=logs.append,
        record_conversation=lambda *_a, **_kw: None,
        reset_conversation=lambda: None,
        analyze_plot=lambda *_a, **_kw: {"type": "writing"},
        build_context=lambda *_a, **_kw: "上下文",
        world_builder=lambda *_a, **_kw: "",
        writer_generate=lambda *_a, **_kw: "正文内容。" * 200,
        writer_revise=revise,
        reviewer_evaluate=reviewer,
        call_anti_slop_check=lambda *_a, **_kw: [],
        call_tool=lambda *_a, **_kw: None,
        emit_timing=lambda *_a, **_kw: None,
        log_lock=threading.RLock(),
        max_rounds=2,
    )
    params.update(overrides)
    return CollaborationDeps(**params), logs, calls


class TestCollaborationVerdict:
    def test_free_mode_ignores_fitness(self):
        from app.application.collaboration import GenerateWithCollaboration

        deps, logs, calls = _collab_deps(review_mode="free", fitness_threshold=0.99, max_rounds=3)
        engine = GenerateWithCollaboration(deps)

        result = engine.execute(1, "第一章", "大纲", word_count=1000)

        assert result.startswith("正文内容") and "（修订）" not in result
        assert engine.last_fitness is None, "自由模式不计算综合分"
        assert engine.needs_human_review is False
        assert calls["review"] == [1] and calls["revise"] == []
        assert any("通过" in line for line in logs)

    def test_industrial_mode_passes_when_fitness_above_threshold(self):
        from app.application.collaboration import GenerateWithCollaboration

        deps, _logs, calls = _collab_deps(review_mode="industrial", fitness_threshold=0.75, max_rounds=3)
        engine = GenerateWithCollaboration(deps)

        engine.execute(1, "第一章", "大纲", word_count=1000)

        # review 0.8 / length 1.0（1000 字 vs 1000 字目标）⇒ (0.55*0.8+0.2*1)/0.75 ≈ 0.853
        assert engine.last_fitness is not None and 0.8 < engine.last_fitness < 0.9
        assert engine.needs_human_review is False and calls["revise"] == []

    def test_industrial_mode_rejects_high_score_but_low_fitness(self):
        from app.application.collaboration import GenerateWithCollaboration

        def flat_review(*_a, **_kw):
            # 模型给 80 分，但各维度只有 20 分、字数也远不够
            return {"overall_score": 80, "issues": ["写得太短"], "dimensions": {"a": 20, "b": 20}}

        deps, logs, calls = _collab_deps(
            review_mode="industrial",
            fitness_threshold=0.7,
            max_rounds=2,
            reviewer_evaluate=flat_review,
            writer_generate=lambda *_a, **_kw: "短。",
        )
        engine = GenerateWithCollaboration(deps)

        engine.execute(2, "第二章", "大纲", word_count=3000)

        assert len(calls["review"]) == 2 and len(calls["revise"]) == 2, "综合分不达标应走满修订轮次"
        assert engine.needs_human_review is True
        assert engine.last_fitness is not None and engine.last_fitness < 0.7
        assert any("待人工确认" in line for line in logs)
        assert engine.last_quality == 80, "对外仍记录模型给的原分"

    def test_industrial_mode_without_threshold_behaves_like_free(self):
        from app.application.collaboration import GenerateWithCollaboration

        deps, _logs, calls = _collab_deps(review_mode="industrial", fitness_threshold=None, max_rounds=2)
        engine = GenerateWithCollaboration(deps)

        engine.execute(1, "第一章", "大纲", word_count=1000)

        assert engine.last_fitness is None and engine.needs_human_review is False and calls["revise"] == []

    def test_lint_critical_blocks_only_when_enabled(self):
        from app.application.collaboration import GenerateWithCollaboration

        def lint_review(*_a, **_kw):
            return {
                "overall_score": 92,
                "issues": [],
                "suggestions": [],
                "lint": {"blocking": [{"message": "出现全知视角出戏词：众所周知"}], "issues": []},
            }

        recorded: list[tuple[str, str, str]] = []
        blocked_deps, logs, blocked_calls = _collab_deps(
            reviewer_evaluate=lint_review,
            prose_lint_block=True,
            max_rounds=1,
            record_conversation=lambda *args: recorded.append(args),
        )
        blocking_engine = GenerateWithCollaboration(blocked_deps)
        blocking_engine.execute(1, "第一章", "大纲", word_count=1000)

        assert blocking_engine.needs_human_review is True
        assert len(blocked_calls["revise"]) == 1 and len(blocked_calls["review"]) == 1
        assert any("文风体检阻断通过" in line for line in logs)
        assert any("文风体检阻断" in str(item) for item in recorded), "阻断结论要进对话记录，方便面板回看"

        relaxed_deps, _logs2, relaxed_calls = _collab_deps(
            reviewer_evaluate=lint_review, prose_lint_block=False, max_rounds=2
        )
        relaxed_engine = GenerateWithCollaboration(relaxed_deps)
        relaxed_engine.execute(1, "第一章", "大纲", word_count=1000)

        assert relaxed_engine.needs_human_review is False and relaxed_calls["revise"] == []

    def test_review_failure_marks_human_review_without_revising(self):
        from app.application.collaboration import GenerateWithCollaboration

        deps, logs, calls = _collab_deps(
            reviewer_evaluate=lambda *_a, **_kw: {"overall_score": None, "issues": [], "suggestions": []},
            max_rounds=3,
        )
        engine = GenerateWithCollaboration(deps)

        engine.execute(1, "第一章", "大纲", word_count=1000)

        assert engine.needs_human_review is True
        assert calls["review"] == [1], "无分数应直接交给人工，不做无意义的修订循环"
        assert calls["revise"] == []
        assert any("评审未完成" in line for line in logs)
        assert engine.last_quality is None

    def test_low_score_exhausts_rounds(self):
        from app.application.collaboration import GenerateWithCollaboration

        deps, logs, calls = _collab_deps(
            reviewer_evaluate=lambda *_a, **_kw: {"overall_score": 40, "issues": ["太差"], "suggestions": ["重写"]},
            max_rounds=2,
        )
        engine = GenerateWithCollaboration(deps)

        result = engine.execute(1, "第一章", "大纲", word_count=1000)

        assert calls["review"] == [1, 1] and len(calls["revise"]) == 2
        assert engine.needs_human_review is True
        assert "（修订）" in result, "最终返回的是修订后的正文"
        assert engine.last_quality == 40
        assert any("待人工确认" in line for line in logs)

    def test_lint_payload_non_dict_is_tolerated(self):
        from app.application.collaboration import GenerateWithCollaboration

        deps, _logs, calls = _collab_deps(
            reviewer_evaluate=lambda *_a, **_kw: {"overall_score": 90, "lint": "坏形状", "issues": []},
            prose_lint_block=True,
            max_rounds=2,
        )
        engine = GenerateWithCollaboration(deps)

        engine.execute(1, "第一章", "大纲", word_count=1000)

        assert engine.needs_human_review is False and calls["revise"] == []

    def test_lint_block_with_non_list_issues_normalizes_review(self):
        """阻断时评审把 issues 写成非列表：归一化成列表再追加提示，不能崩在 extend。"""
        from app.application.collaboration import GenerateWithCollaboration

        def lint_review(*_a, **_kw):
            return {
                "overall_score": 40,
                "issues": "坏形状",
                "suggestions": [],
                "lint": {"blocking": [{"message": "出现全知视角出戏词：众所周知"}]},
            }

        deps, logs, calls = _collab_deps(reviewer_evaluate=lint_review, prose_lint_block=True, max_rounds=1)
        engine = GenerateWithCollaboration(deps)

        engine.execute(1, "第一章", "大纲", word_count=1000)

        assert any("文风体检阻断通过" in line for line in logs)
        assert len(calls["revise"]) == 1
        assert engine.needs_human_review is True

    def test_fitness_error_is_logged_and_does_not_block(self, monkeypatch):
        from app.application.collaboration import GenerateWithCollaboration
        from app.domain import quality

        def boom(**_kw):
            raise ValueError("算不出来")

        monkeypatch.setattr(quality, "fitness", boom)
        deps, logs, calls = _collab_deps(review_mode="industrial", fitness_threshold=0.9, max_rounds=2)
        engine = GenerateWithCollaboration(deps)

        engine.execute(1, "第一章", "大纲", word_count=1000)

        assert engine.last_fitness is None
        assert any("综合分计算失败" in line for line in logs)
        assert engine.needs_human_review is False and calls["revise"] == [], "算不出综合分时退回原判定，不误杀"

    def test_fitness_uses_overall_score_when_dimensions_missing(self):
        from app.application.collaboration import GenerateWithCollaboration

        deps, _logs, _calls = _collab_deps(
            review_mode="industrial",
            fitness_threshold=0.5,
            max_rounds=1,
            reviewer_evaluate=lambda *_a, **_kw: {"overall_score": 80, "issues": [], "suggestions": []},
        )
        engine = GenerateWithCollaboration(deps)

        engine.execute(1, "第一章", "大纲", word_count=1000)

        assert engine.last_fitness is not None and engine.last_fitness == pytest.approx(0.8533, abs=1e-3)
