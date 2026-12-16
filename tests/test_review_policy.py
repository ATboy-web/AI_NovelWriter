"""W6 配置接线测试：`review_mode` / `review_fitness_threshold` / `review_max_rounds`
与 `NovelAgent` 的接线（含 `prose_lint_block` 与 `StageDeps.config`）。

配置解析规则要"偏向保守"：写错值不能悄悄把用户升级成更严格的门禁。
"""

from __future__ import annotations

import pytest

from app import novel_agent as na
from app.application.config_read import safe_get, safe_unit_float
from app.application.review_policy import (
    DEFAULT_FITNESS_THRESHOLD,
    MAX_REVIEW_ROUNDS_CEILING,
    review_fitness_threshold,
    review_max_rounds,
    review_mode,
)
from app.novel_agent import NovelAgent


class _FakeAI:
    """`NovelAgent.__init__` 会建 `AgentOrchestrator`，后者读 `ai.metrics`。"""

    def __init__(self):
        self.metrics = self

    def chat(self, *_a, **_kw):
        return "默认正文"

    def record(self, *_a, **_kw):
        pass


class _FakeMemory:
    def __init__(self, novel_dir):
        self.novel_dir = novel_dir

    def get_characters(self, *_a, **_kw):
        return {}


@pytest.fixture
def make_agent(tmp_path):
    def _make(config=None):
        return NovelAgent(_FakeAI(), _FakeMemory(tmp_path), log_callback=lambda _m: None, config=config)

    return _make


class TestSafeGet:
    def test_none_config_returns_default(self):
        assert safe_get(None, "any", "默认") == "默认"

    def test_dict_reads_value(self):
        assert safe_get({"k": 1}, "k", 0) == 1

    def test_missing_key_returns_default(self):
        assert safe_get({}, "k", 9) == 9

    def test_object_without_get_returns_default(self):
        assert safe_get(object(), "k", 9) == 9
        assert safe_get("不是配置", "k", 9) == 9

    def test_get_raising_returns_default(self):
        class _Boom:
            def get(self, *_a, **_kw):
                raise RuntimeError("配置还没加载好")

        assert safe_get(_Boom(), "k", 9) == 9

    def test_explicit_none_value_falls_back_to_default(self):
        assert safe_get({"k": None}, "k", 9) == 9


class TestSafeUnitFloat:
    @pytest.mark.parametrize("raw,expected", [(0.8, 0.8), ("0.8", 0.8), (1, 1.0), (0.72, 0.72)])
    def test_accepts_values_in_unit_interval(self, raw, expected):
        assert safe_unit_float(raw) == expected

    @pytest.mark.parametrize(
        "bad",
        [0, 0.0, -0.1, 1.01, 2, True, False, "abc", None, float("nan"), float("inf"), float("-inf")],
    )
    def test_rejects_out_of_range_and_non_numbers(self, bad):
        assert safe_unit_float(bad) is None


class TestReviewMode:
    def test_default_is_free(self):
        assert review_mode(None) == "free"
        assert review_mode({}) == "free"

    def test_industrial_is_parsed_with_case_and_spaces(self):
        assert review_mode({"review_mode": "industrial"}) == "industrial"
        assert review_mode({"review_mode": "  INDUSTRIAL "}) == "industrial"

    def test_free_is_kept(self):
        assert review_mode({"review_mode": "free"}) == "free"

    def test_unknown_mode_falls_back_to_free(self):
        for bad in ("strict", 1, None, "", "industriall"):
            assert review_mode({"review_mode": bad}) == "free"


class TestFitnessThreshold:
    def test_default_is_used_when_missing(self):
        assert review_fitness_threshold(None) == DEFAULT_FITNESS_THRESHOLD
        assert review_fitness_threshold({}) == DEFAULT_FITNESS_THRESHOLD

    def test_valid_values_pass_through(self):
        assert review_fitness_threshold({"review_fitness_threshold": 0.85}) == 0.85
        assert review_fitness_threshold({"review_fitness_threshold": "0.6"}) == 0.6
        assert review_fitness_threshold({"review_fitness_threshold": 1}) == 1.0

    def test_invalid_values_fall_back_to_default(self):
        for bad in (0, -1, 1.5, "abc", True, None):
            assert review_fitness_threshold({"review_fitness_threshold": bad}) == DEFAULT_FITNESS_THRESHOLD


class TestReviewMaxRounds:
    def test_missing_returns_none(self):
        assert review_max_rounds(None) is None
        assert review_max_rounds({}) is None

    def test_valid_int_and_numeric_string(self):
        assert review_max_rounds({"review_max_rounds": 4}) == 4
        assert review_max_rounds({"review_max_rounds": "5"}) == 5
        assert review_max_rounds({"review_max_rounds": 2.9}) == 2

    def test_ceiling_caps_runaway_values(self):
        assert review_max_rounds({"review_max_rounds": 999}) == MAX_REVIEW_ROUNDS_CEILING

    def test_non_positive_and_junk_return_none(self):
        for bad in (0, -2, "abc", None, True, False, [], {}):
            assert review_max_rounds({"review_max_rounds": bad}) is None


class TestNovelAgentWiring:
    def test_defaults_when_config_is_none(self, make_agent):
        agent = make_agent(None)
        deps = agent._collaboration_deps()

        assert deps.review_mode == "free"
        assert deps.fitness_threshold == DEFAULT_FITNESS_THRESHOLD
        assert deps.max_rounds == agent.MAX_REVISION_ROUNDS
        assert deps.prose_lint_block is False
        assert agent._stage_deps().config is None

    def test_config_values_flow_into_collaboration_deps(self, make_agent):
        config = {
            "review_mode": "industrial",
            "review_fitness_threshold": 0.85,
            "review_max_rounds": 5,
            "prose_lint_block": True,
            "prose_lint_enabled": True,
        }
        agent = make_agent(config)
        deps = agent._collaboration_deps()

        assert deps.review_mode == "industrial"
        assert deps.fitness_threshold == 0.85
        assert deps.max_rounds == 5
        assert deps.prose_lint_block is True
        assert agent._stage_deps().config is config, "阶段依赖必须拿到配置，否则文风体检阈值恒为默认"

    def test_invalid_rounds_fall_back_to_class_constant(self, make_agent):
        agent = make_agent({"review_max_rounds": 0})
        agent.MAX_REVISION_ROUNDS = 2

        assert agent._collaboration_deps().max_rounds == 2

    def test_class_constant_still_wins_without_config(self, make_agent):
        agent = make_agent(None)
        agent.MAX_REVISION_ROUNDS = 2

        assert agent._collaboration_deps().max_rounds == 2

    def test_generate_surfaces_runner_state(self, monkeypatch, make_agent):
        """`generate_with_collaboration` 把综合分/待人工确认标记回收给 Agent。"""
        agent = make_agent(None)
        assert agent.last_chapter_fitness is None
        assert agent.needs_human_review is False

        runner_box = {}

        class _StubRunner:
            last_quality = 88
            last_fitness = 0.91
            needs_human_review = True

            def __init__(self, deps):
                self.deps = deps
                self.executed = None

            def execute(self, *args):
                self.executed = args
                return "成稿正文"

        def _fake_cls(deps):
            runner_box["runner"] = _StubRunner(deps)
            return runner_box["runner"]

        monkeypatch.setattr(na, "GenerateWithCollaboration", _fake_cls)

        content = agent.generate_with_collaboration(3, "标题", "大纲", 1500, "前文")

        assert content == "成稿正文"
        assert agent.last_chapter_quality == 88
        assert agent.last_chapter_fitness == 0.91
        assert agent.needs_human_review is True
        assert runner_box["runner"].executed == (3, "标题", "大纲", 1500, "前文")
        assert runner_box["runner"].deps.review_mode == "free"

    def test_appconfig_shaped_object_is_supported(self, make_agent):
        class _Cfg:
            def __init__(self, data):
                self._data = data

            def get(self, key, default=None):
                return self._data.get(key, default)

        agent = make_agent(_Cfg({"review_mode": "industrial", "review_fitness_threshold": 0.9, "review_max_rounds": 1}))
        deps = agent._collaboration_deps()

        assert deps.review_mode == "industrial"
        assert deps.fitness_threshold == 0.9
        assert deps.max_rounds == 1
