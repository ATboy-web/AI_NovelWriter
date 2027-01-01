"""连续性检查的配置策略与生产接线（W1/W2 收口）。

`check_all` 此前**没有任何生产调用点**：审校输出（`generation_ui`）还在调旧的
`check_chapter`，`NovelAgent` 的 `check_consistency` 工具是一个只回报"内容长度"的桩 ——
W1 伏笔账本与 W2 规则引擎做出来了却没进用户能看到/用到的路径。

本文件钉住三件事：
- 阈值解析：域默认值 → 全局配置键 → 题材覆盖（同文风体检口径），非法值逐层回退；
- `check_consistency` 把阈值真正传给 `check_all`（沉睡伏笔 / 角色缺席按配置触发）；
- 两个生产入口（审校输出、`check_consistency` 工具）都改走这条链路且失败不崩。
"""

from __future__ import annotations

import inspect
import json

import pytest

from app.application.consistency_policy import (
    DEFAULT_THRESHOLDS,
    check_consistency,
    consistency_thresholds,
)
from app.config import DEFAULT_CONFIG
from app.domain.continuity_rules import (
    ABSENT_CORE_GAP,
    ABSENT_OTHER_GAP,
    RULE_ABSENT_CHARACTER,
    RULE_DORMANT_FORESHADOW,
)
from app.domain.foreshadow import DEFAULT_MAX_IDLE
from app.novel_agent import NovelAgent


def _write_novel(tmp_path, *, characters=None, events=None, foreshadow=()):
    memory = tmp_path / "memory"
    (memory / "timeline").mkdir(parents=True, exist_ok=True)
    if characters is not None:
        (memory / "characters.json").write_text(json.dumps(characters, ensure_ascii=False), encoding="utf-8")
    if events is not None:
        (memory / "timeline" / "all.json").write_text(json.dumps(events, ensure_ascii=False), encoding="utf-8")
    if foreshadow:
        from app.application.foreshadow_ledger import ForeshadowLedger

        ledger = ForeshadowLedger.open(tmp_path)
        for text, chapter in foreshadow:
            ledger.add(text, chapter)


# ====================================================================== 阈值解析


class TestThresholdPolicy:
    def test_boundary_between_defaults_domain_and_config(self):
        assert DEFAULT_THRESHOLDS == {
            "max_idle": DEFAULT_MAX_IDLE,
            "absent_core_gap": ABSENT_CORE_GAP,
            "absent_other_gap": ABSENT_OTHER_GAP,
        }
        assert DEFAULT_CONFIG["consistency_max_idle"] == DEFAULT_MAX_IDLE
        assert DEFAULT_CONFIG["consistency_absent_core_gap"] == ABSENT_CORE_GAP
        assert DEFAULT_CONFIG["consistency_absent_other_gap"] == ABSENT_OTHER_GAP
        assert DEFAULT_CONFIG["consistency_genre_thresholds"] == {}

    @pytest.mark.parametrize("config", [None, {}, 123, "坏形状"])
    def test_missing_or_unusable_config_returns_domain_defaults(self, config):
        assert consistency_thresholds(config) == DEFAULT_THRESHOLDS

    def test_global_keys_are_parsed_with_validation(self):
        config = {
            "consistency_max_idle": "5",
            "consistency_absent_core_gap": 3,
            "consistency_absent_other_gap": 6.9,
        }
        assert consistency_thresholds(config) == {"max_idle": 5, "absent_core_gap": 3, "absent_other_gap": 6}

        assert consistency_thresholds({"consistency_max_idle": -1})["max_idle"] == DEFAULT_MAX_IDLE
        assert consistency_thresholds({"consistency_max_idle": "   "})["max_idle"] == DEFAULT_MAX_IDLE
        assert consistency_thresholds({"consistency_max_idle": True})["max_idle"] == DEFAULT_MAX_IDLE
        assert consistency_thresholds({"consistency_max_idle": "abc"})["max_idle"] == DEFAULT_MAX_IDLE
        assert consistency_thresholds({"consistency_max_idle": None})["max_idle"] == DEFAULT_MAX_IDLE
        assert consistency_thresholds({"consistency_absent_core_gap": 0})["absent_core_gap"] == ABSENT_CORE_GAP
        assert consistency_thresholds({"consistency_absent_other_gap": False})["absent_other_gap"] == ABSENT_OTHER_GAP

    def test_genre_table_overrides_global_and_default_fallback(self):
        config = {
            "consistency_max_idle": 4,
            "consistency_genre_thresholds": {
                "玄幻": {"max_idle": 8, "absent_core_gap": 10},
                "default": {"max_idle": 6, "absent_other_gap": 20},
            },
        }

        assert consistency_thresholds(config, "玄幻") == {
            "max_idle": 8,
            "absent_core_gap": 10,
            "absent_other_gap": 15,
        }, "题材表只覆盖它给出的键；其余保留玄幻内置放宽默认 15（不是裸默认 12）"
        assert consistency_thresholds(config, "都市")["max_idle"] == 6, "未命中题材走 default 表"
        assert consistency_thresholds(config, "")["absent_other_gap"] == 20, "题材为空也走 default 表"
        assert (
            consistency_thresholds({"consistency_genre_thresholds": {"玄幻": {"max_idle": 9}}}, "都市")["max_idle"]
            == DEFAULT_MAX_IDLE
        ), "既无该题材也无 default ⇒ 回落全局/默认"

    def test_bad_genre_table_shapes_are_ignored(self):
        assert consistency_thresholds({"consistency_genre_thresholds": "坏"}) == DEFAULT_THRESHOLDS
        assert consistency_thresholds({"consistency_genre_thresholds": {"default": "坏"}}) == DEFAULT_THRESHOLDS
        narrative = consistency_thresholds(None, "玄幻")
        assert narrative == {"max_idle": 5, "absent_core_gap": 10, "absent_other_gap": 15}
        assert consistency_thresholds({"consistency_genre_thresholds": {"玄幻": "坏"}}, "玄幻") == narrative
        # 覆盖表里的非法值不覆盖已有层（保留题材内置放宽默认）
        config = {"consistency_genre_thresholds": {"玄幻": {"max_idle": -3, "absent_core_gap": True}}}
        assert consistency_thresholds(config, "玄幻") == narrative


# ====================================================================== 进入 check_all


class TestCheckConsistencyAppliesThresholds:
    def test_dormant_foreshadow_threshold_from_config_and_genre(self, tmp_path):
        _write_novel(tmp_path, characters={"林风": {"age": 20}}, events=[], foreshadow=[("古井的钥匙", 1)])

        # 第 3 章：章差 2 <= 默认 3 ⇒ 不报
        assert RULE_DORMANT_FORESHADOW not in check_consistency(tmp_path, 3, "普通的一章。")["rules"]
        # 全局调严到 1 ⇒ 章差 2 > 1 ⇒ 报
        assert (
            RULE_DORMANT_FORESHADOW
            in check_consistency(tmp_path, 3, "普通的一章。", config={"consistency_max_idle": 1})["rules"]
        )
        # 题材覆盖优先于全局：玄幻放宽到 5 不报；悬疑收紧到 1 报
        config = {"consistency_genre_thresholds": {"玄幻": {"max_idle": 5}, "悬疑": {"max_idle": 1}}}
        assert (
            RULE_DORMANT_FORESHADOW
            not in check_consistency(tmp_path, 3, "普通的一章。", config=config, genre="玄幻")["rules"]
        )
        assert (
            RULE_DORMANT_FORESHADOW
            in check_consistency(tmp_path, 3, "普通的一章。", config=config, genre="悬疑")["rules"]
        )

    def test_absent_character_thresholds_reach_rules(self, tmp_path):
        _write_novel(
            tmp_path,
            characters={"林风": {"category": "主角"}, "苏雪": {"category": "配角"}},
            events=[{"chapter": 1, "characters": ["林风", "苏雪"]}],
        )

        # 第 5 章：两个角色都只落后 4 章 < 默认阈值 8/12 ⇒ 无缺席
        assert RULE_ABSENT_CHARACTER not in check_consistency(tmp_path, 5, "普通的一章。")["rules"]
        # 全局收紧 ⇒ 两人都报
        config = {"consistency_absent_core_gap": 2, "consistency_absent_other_gap": 3}
        issues = check_consistency(tmp_path, 5, "普通的一章。", config=config)["issues"]
        absent = {i["character"] for i in issues if i["rule_id"] == RULE_ABSENT_CHARACTER}
        assert absent == {"林风", "苏雪"}
        # 只改题材里的核心阈值：主角报、配角不报
        genre_config = {"consistency_genre_thresholds": {"玄幻": {"absent_core_gap": 2}}}
        issues = check_consistency(tmp_path, 5, "普通的一章。", config=genre_config, genre="玄幻")["issues"]
        assert {i["character"] for i in issues if i["rule_id"] == RULE_ABSENT_CHARACTER} == {"林风"}

    def test_check_all_direct_parameters_still_work(self, tmp_path):
        """不经过配置层直接调 `check_all` 时，显式阈值参数也要透传。"""
        from app.consistency import check_all

        _write_novel(
            tmp_path,
            characters={"林风": {"category": "主角"}, "苏雪": {"category": "配角"}},
            events=[{"chapter": 1, "characters": ["林风", "苏雪"]}],
        )

        def absent(result):
            return {i["character"] for i in result["issues"] if i["rule_id"] == RULE_ABSENT_CHARACTER}

        assert absent(check_all(tmp_path, 4, "普通的一章。")) == set()
        assert absent(check_all(tmp_path, 4, "普通的一章。", core_gap=2)) == {"林风"}
        assert absent(check_all(tmp_path, 4, "普通的一章。", other_gap=2)) == {"苏雪"}


# ====================================================================== 生产入口


class _Memory:
    def __init__(self, novel_dir, meta=None, *, bad_meta=False):
        self.novel_dir = novel_dir
        self._meta = meta or {}
        self._bad = bad_meta

    def get_meta(self, key, default=None):
        if self._bad:
            raise ValueError("meta 坏了")
        return self._meta.get(key, default)


def _agent(memory, config=None, logs=None):
    agent = NovelAgent.__new__(NovelAgent)
    agent.memory = memory
    agent.config = config
    agent.log = logs.append if logs is not None else (lambda _m: None)
    return agent


class TestAgentConsistencyTool:
    def test_tool_returns_real_report_with_suggestions(self, tmp_path):
        _write_novel(
            tmp_path,
            characters={"林风": {"age": 20, "category": "主角"}},
            events=[{"chapter": 1, "characters": ["林风"]}],
        )
        agent = _agent(_Memory(tmp_path, {"genre": "玄幻"}))

        text = agent._check_consistency("林风今年六十岁。", chapter=3)

        assert "一致性检查 · 第 3 章" in text
        assert "建议：" in text, "报告要带可操作建议（W2 的 format_issues 已有）"
        assert "年龄" in text or "岁" in text

    def test_tool_uses_configured_thresholds_through_genre(self, tmp_path):
        _write_novel(tmp_path, characters={"林风": {"age": 20}}, events=[], foreshadow=[("古井的钥匙", 1)])
        config = {"consistency_genre_thresholds": {"玄幻": {"max_idle": 1}}}
        agent = _agent(_Memory(tmp_path, {"genre": "玄幻"}), config=config)

        report = agent._check_consistency("普通的一章。", chapter=3)

        assert "伏笔" in report and "建议：" in report

    def test_chapter_and_genre_fall_back_to_meta(self, tmp_path):
        _write_novel(tmp_path, characters={}, events=[])
        agent = _agent(_Memory(tmp_path, {"chapter_count": "5", "genre": "都市"}))

        report = agent._check_consistency("正文", chapter="坏章号")

        assert "第 5 章" in report, "章号非法/缺省时用 metadata 里的 chapter_count"

    def test_broken_meta_and_missing_memory_are_tolerated(self, tmp_path):
        _write_novel(tmp_path, characters={}, events=[])
        broken = _agent(_Memory(tmp_path, bad_meta=True))
        no_meta = _agent(type("M", (), {"novel_dir": tmp_path})())
        no_dir = _agent(_Memory("", {}))

        assert "一致性检查 · 第 0 章" in broken._check_consistency("正文", chapter=0)
        assert "一致性检查 · 第 0 章" in no_meta._check_consistency("正文", chapter=0)
        assert "没有作品目录" in no_dir._check_consistency("正文", chapter=1)

    def test_internal_error_is_logged_not_raised(self, tmp_path, monkeypatch):
        import app.application.consistency_policy as policy

        def boom(*_a, **_kw):
            raise RuntimeError("检查器坏了")

        monkeypatch.setattr(policy, "check_consistency", boom)
        logs: list[str] = []
        agent = _agent(_Memory(tmp_path, {}), logs=logs)

        result = agent._check_consistency("正文", chapter=2)

        assert "一致性检查失败: 检查器坏了" in result
        assert any("失败（忽略）" in line for line in logs)

    def test_tool_registration_and_ui_wiring_are_real(self):
        import app.generation_review_ui as generation_review_ui
        import app.generation_ui as generation_ui

        register_src = inspect.getsource(NovelAgent._register_tools)
        assert "self._check_consistency(content, chapter)" in register_src
        assert "一致性检查完成, 内容长度" not in register_src, "纯桩已移除"

        # 拆分批次 4c：`_review_context` 已平移到 `app/generation_review_ui.py`。
        # 两处源码拼起来查，保证「审校输出不再停留在旧的句式入口」这条约束
        # 无论实现住在哪个文件都成立。
        ui_src = inspect.getsource(generation_ui) + inspect.getsource(generation_review_ui)
        assert "from app.application.consistency_policy import check_consistency" in ui_src
        assert "check_chapter" not in ui_src, "审校输出不再停留在旧的句式入口"
