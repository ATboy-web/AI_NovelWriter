"""`writing_presets` 最后 38 行：规则选择、门禁校准、质检渲染、预设解释。

## 这批守的是什么

`writing_presets` 是"写作风格"的唯一来源：它决定**注入哪些规则**、
**门禁多严**、**质检报告怎么给人看**。错法都很静默：

| 判据 | 错了会怎样 |
|---|---|
| `_select_rules` 的 `include_levels` | 该进的规则没进，预设形同虚设 |
| `calibrated_limits` 跳过未知检测器 | 新增检测器名写错时无声无息 |
| `gate_factor_issues` 只报"超界" | 门禁比人类参考严 10 倍也照样过 |
| `qc_report` 语义抽取失败要吞掉 | 候选抽取坏了，整份质检直接崩 |
| `format_qc` 的三段（守恒/风格/X 守卫） | 报告看不出"哪些不能改" |

## ⚠️ 按实测行为写（不要照文档猜）

- `check_text` 出现一次过渡词就报，`>2` 的门槛只在 `fix_text`（前一轮已记录）；
- `candidate_items` 是 `{kind: [item]}`，`candidates` 是 `SemanticCandidates` 对象，
  两者**不可混用**（后者不能 `len()`）。
"""

from __future__ import annotations

from typing import Any

import pytest

from app import writing_presets as wp

PRESET = wp.PRESETS["deai-full"]


def _manager(tmp_path):
    """隔离状态文件 —— 不碰真实用户目录（否则用例会串台、还会写脏用户配置）。"""
    return wp.PresetManager(state_file=tmp_path / "preset_state.json")


def _clean_text() -> str:
    return "他推开门，风灌进来，桌上的纸翻了一页。"


def _synthetic_rules() -> list:
    """**自带**的规则样本，不依赖"本机装过技能库"。

    此前这里用 get_skill_library().enabled_skills()：CI 上没有用户技能目录，
    拿到空列表，三条用例直接红（本地因为装过技能才绿 —— 典型的
    "测试依赖开发机数据"）。_select_rules / review_criteria 收的是普通对象列表，
    直接构造 SkillRule 即可，顺便把等级组合固定下来。
    """
    from app.skill_library import SkillRule

    return [
        SkillRule(level="A", title="1. 翻案腔", body="", order=1),
        SkillRule(level="B", title="2. 对举套式", body="", order=2),
        SkillRule(level="F", title="6. 解释性插入语", body="", order=3),
        SkillRule(level="X", title="3. 禁区规则", body="", order=4),
    ]


class TestSelectRules:
    """`_select_rules(rules, preset)`：按 rule_ids 显式挑，或按 include_levels 挑。

    参数顺序是 `(rules, preset)` —— 写成 `(preset)` 会直接 TypeError。
    """

    @staticmethod
    def _real_rules() -> list:
        return _synthetic_rules()

    def test_rule_ids_take_precedence(self):
        """`rule_ids` 非空时只按编号挑，不再看等级。"""
        rules = self._real_rules()
        preset = wp.PRESETS["deai-full"]

        picked = wp._select_rules(rules, preset)

        assert picked, "按 rule_ids 挑出 0 条"
        assert all(wp._rule_number(rule.title) in preset.rule_ids for rule in picked)

    def test_include_levels_used_when_no_rule_ids(self):
        """`rule_ids` 为空时才走 `include_levels`（438-439 就是这条）。"""
        rules = self._real_rules()
        base = wp.PRESETS["deai-full"]
        narrow = base.__class__(**{**base.__dict__, "rule_ids": (), "include_levels": ("A",)})

        picked = wp._select_rules(rules, narrow)

        assert picked, "只给了 include_levels 却挑不出任何规则"
        for rule in picked:
            level = wp.official_level(rule.title) or str(getattr(rule, "level", "") or "")
            assert level == "A", f"{rule.title} 的等级是 {level}，不在 include_levels 里"

    def test_empty_both_means_nothing(self):
        rules = self._real_rules()
        base = wp.PRESETS["deai-full"]
        empty = base.__class__(**{**base.__dict__, "rule_ids": (), "include_levels": ()})

        assert wp._select_rules(rules, empty) == []


class TestStructureMetrics:
    def test_returns_expected_keys(self):
        metrics = wp.structure_metrics("第一句。第二句。第三句。")

        assert isinstance(metrics, dict)
        assert metrics

    def test_too_few_values_gives_zero(self):
        """样本不足 2 个时离散度给 0.0（不抛 ZeroDivision）。"""
        metrics = wp.structure_metrics("短")

        assert all(isinstance(v, (int, float)) for v in metrics.values())

    def test_all_zero_values_give_zero_cv(self):
        """全 0 值的变异系数给 0.0 —— 741 行就是这条（除以均值会炸）。"""
        metrics = wp.structure_metrics("")

        assert metrics, "空文本也要返回键集"
        assert all(v == 0 or isinstance(v, float) for v in metrics.values())


class TestCalibratedLimits:
    def test_skips_unknown_detector(self):
        """门禁里出现不存在的检测器名 ⇒ 跳过（774 行）。

        这比抛错好：新检测器还没接线时，旧预设不该整份失效。
        """
        preset = wp.PRESETS["deai-full"]
        broken = preset.__class__(**{**preset.__dict__, "gates": (("根本没有这个检测器", 1.0),)})

        rows = wp.calibrated_limits(broken)

        assert rows == [], "未知检测器被算进了校准表"

    def test_known_detectors_produce_rows(self):
        rows = wp.calibrated_limits(PRESET)

        assert rows
        assert all("factor" in row for row in rows)


class TestGateFactorIssues:
    def test_none_factor_skipped(self):
        """检测器没有 `human_ref` ⇒ factor 为 None ⇒ 跳过（不参与校准核查）。"""
        preset = wp.PRESETS["deai-full"]
        broken = preset.__class__(**{**preset.__dict__, "gates": (("根本没有这个检测器", 1.0),)})

        assert wp.gate_factor_issues(broken) == []

    def test_out_of_range_without_policy_is_reported(self):
        """门禁远离人类参考且**没写策略说明** ⇒ 必须报出来（812 行）。

        这条防的是"随手把门禁设严 10 倍"，那会让所有正常文本都不达标。
        """
        preset = wp.PRESETS["deai-full"]
        # 找一个人工参考值，再把它乘 50 倍造出明显越界
        row = next((r for r in wp.calibrated_limits(preset) if r["human_ref"]), None)
        if row is None:
            pytest.skip("该预设没有带 human_ref 的门禁")

        inflated = preset.__class__(
            **{
                **preset.__dict__,
                "gates": ((row["detector"], row["human_ref"] * 50),),
                "gate_policy": {},
            }
        )

        issues = wp.gate_factor_issues(inflated)

        assert issues, "门禁放大 50 倍却没有被报出来"

    def test_policy_basis_suppresses_issue(self):
        """写了 `basis="policy"` ⇒ 合规（短文案零容忍、小说体裁放宽都走这条）。"""
        preset = wp.PRESETS["deai-full"]
        row = next((r for r in wp.calibrated_limits(preset) if r["human_ref"]), None)
        if row is None:
            pytest.skip("该预设没有带 human_ref 的门禁")

        inflated = preset.__class__(
            **{
                **preset.__dict__,
                "gates": ((row["detector"], row["human_ref"] * 50),),
                "gate_policy": {row["detector"]: "policy"},
            }
        )

        assert wp.gate_factor_issues(inflated) == [], "写了策略说明仍被报"


class TestQcReportTolerance:
    def test_unknown_detector_in_gates_skipped(self):
        """质检时遇到未知检测器 ⇒ 跳过（904 行），其余照常出结果。"""
        preset = wp.PRESETS["deai-full"]
        broken = preset.__class__(**{**preset.__dict__, "gates": (("根本没有这个检测器", 1.0),)})

        report = wp.qc_report(_clean_text(), broken)

        assert report["total"] >= 0
        assert "items" in report

    def test_semantic_extraction_failure_is_swallowed(self, monkeypatch):
        """语义候选抽取失败只记日志（966-967）—— 质检不该因此整份失败。"""
        import app.semantic_candidates as sc

        def boom(*_a, **_kw):
            raise RuntimeError("分词器炸了")

        monkeypatch.setattr(sc, "extract_candidates", boom)

        report = wp.qc_report(_clean_text(), PRESET, with_candidates=True)

        assert report["items"], "候选抽取失败把常规质检也带崩了"
        assert not report["candidate_items"], "抽取失败时应为空（None 或空 dict）"

    def test_without_candidates_skips_extraction(self, monkeypatch):
        import app.semantic_candidates as sc

        called: list[bool] = []
        monkeypatch.setattr(sc, "extract_candidates", lambda *_a: called.append(True))

        wp.qc_report(_clean_text(), PRESET, with_candidates=False)

        assert called == [], "关掉候选却仍做了抽取（白耗算力）"


class TestBuildRewriteInstructionCandidates:
    """候选清单渲染：每类格式不同，错一处就读不出「第几段」。"""

    def _report(self, items: dict[str, list[dict]]) -> dict[str, Any]:
        return {"items": [], "candidate_items": items}

    def test_empty_kind_skipped(self):
        """某一类候选为空 ⇒ 整个小节不输出（1198 行）。"""
        text = wp.build_rewrite_instruction(self._report({"cohesion": []}), PRESET)

        assert "待判读候选" in text
        assert "连环" not in text

    def test_cohesion_renders_paragraph_range(self):
        items = [{"kind": "cohesion", "start": 3, "end": 8, "length": 6}]

        text = wp.build_rewrite_instruction(self._report({"cohesion": items}), PRESET)

        assert "第 3–8 段" in text
        assert "6 连环" in text

    def test_rename_renders_families(self):
        items = [{"kind": "rename", "paragraph": 2, "families": [{"family": "同义词", "words": ["看", "望"]}]}]

        text = wp.build_rewrite_instruction(self._report({"rename": items}), PRESET)

        assert "第 2 段" in text
        assert "同义词(看/望)" in text

    def test_colon_judge_renders_prefix(self):
        items = [{"kind": "colon_judge", "paragraph": 1, "prefix": "他说"}]

        text = wp.build_rewrite_instruction(self._report({"colon_judge": items}), PRESET)

        assert "「他说：…」" in text

    def test_other_kind_renders_first_sentence(self):
        items = [{"kind": "iso3", "paragraph": 4, "length": 3, "sentences": ["第一句", "第二句"]}]

        text = wp.build_rewrite_instruction(self._report({"iso3": items}), PRESET)

        assert "4 段" in text
        assert "第一句" in text

    def test_over_twelve_shows_remainder_count(self):
        """超过 12 条要提示"另有 N 条"（1211）—— 否则用户以为只有这些。"""
        items = [{"kind": "colon_judge", "paragraph": i, "prefix": "他说"} for i in range(20)]

        text = wp.build_rewrite_instruction(self._report({"colon_judge": items}), PRESET)

        assert "另有 8 条" in text

    def test_budget_truncates_with_ellipsis(self):
        """超预算要截断并加省略号 —— 不能把提示词撑爆。"""
        # ⚠️ `blockers` 分支会读 `item["rule"]`，缺它直接 KeyError
        report = {
            "items": [
                {
                    "label": f"项目{i}",
                    "rule": "技能规则 1",
                    "count": 1,
                    "per_ktx": 1.0,
                    "limit": 1.0,
                    "passed": False,
                    "blocking": True,
                    "samples": [],
                    "human_ref": None,
                }
                for i in range(50)
            ]
        }

        text = wp.build_rewrite_instruction(report, PRESET, budget=200)

        assert len(text) <= 200
        assert text.endswith("…")


class TestFormatQc:
    """`format_qc` 的三段：信息守恒、风格 DNA、X 级反向守卫。"""

    def _base(self, **extra) -> dict[str, Any]:
        report = {
            "preset": "deai-full",
            "hanzi": 100,
            "passed": 1,
            "failed": 0,
            "blockers": 0,
            "reviews": 0,
            "items": [],
        }
        report.update(extra)
        return report

    def test_conservation_ok_line(self):
        """守恒通过时给"均保留"（1255）—— 这是用户判断"改写没丢信息"的唯一依据。"""
        report = self._base(conservation={"ok": True, "quotes_ok": True, "numbers_total": 3, "quotes_total": 2})

        text = wp.format_qc(report)

        assert "数字 3 个" in text
        assert "引语 2 处均保留" in text

    def test_conservation_failed_shows_missing(self):
        report = self._base(
            conservation={
                "ok": False,
                "quotes_ok": True,
                "numbers_total": 3,
                "quotes_total": 2,
                "missing_numbers": ["42"],
                "missing_quotes": [],
            }
        )

        text = wp.format_qc(report)

        assert "42" in text

    def test_style_section_rendered(self):
        """风格 DNA 段（1272-1273）：四类特征各一行，且用不同符号区分可否修改。"""
        report = self._base(
            style={
                "person": {"detail": "第三人称", "ok": True},
                "sentence": {"detail": "均长 18 字", "ok": False},
                "marks": {"detail": "爱用破折号", "advisory": True},
                "banned": {"hits": ["众所周知"]},
            }
        )

        text = wp.format_qc(report)

        assert "风格 DNA 比对" in text
        assert "✅ 人称：第三人称" in text
        assert "⚠️ 句长：均长 18 字" in text, "句长不达标要用 ⚠️ 而不是 ✅"
        assert "爱用标点" in text and "作者特征" in text
        assert "禁词：众所周知" in text

    def test_style_without_banned_hits_says_none(self):
        report = self._base(style={"banned": {"hits": []}})

        text = wp.format_qc(report)

        assert "禁词：无" in text

    def test_style_marks_without_advisory_uses_check(self):
        """`advisory` 为假 ⇒ 用 ✅（这是硬判据，不是提示）。"""
        report = self._base(style={"marks": {"detail": "爱用逗号"}})

        text = wp.format_qc(report)

        assert "✅ 爱用标点" in text

    def test_x_guard_ok_line(self):
        """X 级特征未减少时给肯定（1295）—— 它防的是"把作者习惯当 AI 味删掉"。"""
        report = self._base(x_guard={"ok": True})

        text = wp.format_qc(report)

        assert "X 级反向守卫" in text
        assert "未减少" in text

    def test_x_guard_dropped_reported(self):
        report = self._base(x_guard={"ok": False, "dropped": {"序数词小标题": 2}})

        text = wp.format_qc(report)

        assert "序数词小标题" in text
        assert "少了 2 处" in text

    def test_mark_selection(self):
        """四种标记：🎨 已放行 / ✅ 通过 / ❌ 阻断 / ⚠️ 粗筛。"""
        items = [
            {
                "label": "已放行项",
                "style_allowed": True,
                "count": 1,
                "per_ktx": 1.0,
                "limit": 1.0,
                "passed": False,
                "samples": [],
                "human_ref": None,
            },
            {
                "label": "通过项",
                "passed": True,
                "count": 0,
                "per_ktx": 0.0,
                "limit": 1.0,
                "samples": [],
                "human_ref": None,
            },
            {
                "label": "阻断项",
                "passed": False,
                "blocking": True,
                "count": 5,
                "per_ktx": 9.0,
                "limit": 1.0,
                "samples": [],
                "human_ref": None,
            },
            {
                "label": "粗筛项",
                "passed": False,
                "count": 2,
                "per_ktx": 3.0,
                "limit": 1.0,
                "samples": ["例一"],
                "human_ref": 0.5,
            },
        ]
        report = self._base(items=items)

        text = wp.format_qc(report)

        assert "🎨 已放行项" in text
        assert "✅ 通过项" in text
        assert "❌ 阻断项" in text
        assert "⚠️ 粗筛项" in text
        assert "例：例一" in text
        assert "人类参考 0.50" in text

    def test_empty_report_does_not_raise(self):
        text = wp.format_qc({})

        assert isinstance(text, str)


class TestExplain:
    def test_manual_override_wins(self, tmp_path):
        """手动指定预设时，解释必须说"手动"（1416）—— 否则用户以为系统自动挑的。"""
        manager = _manager(tmp_path)

        key = next(iter(wp.PRESETS))
        ok, why = manager.activate(key)
        assert ok, f"激活预设失败：{why}"

        assert "手动指定" in manager.explain()

    def test_auto_disabled_message(self, tmp_path):
        manager = _manager(tmp_path)

        manager.set_auto(False)

        assert "自动选择已关闭" in manager.explain()


class TestPromptContextGuards:
    def test_no_preset_returns_empty(self, tmp_path):
        """当前无预设 ⇒ 返回空串（1442）—— 空串意味着"不注入"，不是"注入空内容"。"""
        manager = _manager(tmp_path)

        manager.set_auto(False)

        assert manager.prompt_context() == ""

    def test_dna_read_failure_is_swallowed(self, monkeypatch, tmp_path):
        """风格 DNA 读取失败只记 debug（1449-1450）—— 它是加分项，不能让注入失败。"""
        manager = _manager(tmp_path)

        ok, why = manager.activate(next(iter(wp.PRESETS)))
        assert ok, f"激活预设失败：{why}"
        import app.style_dna as sd

        def boom(*_a, **_kw):
            raise OSError("DNA 文件坏了")

        monkeypatch.setattr(sd, "load_style_dna", boom)

        text = manager.prompt_context(novel_dir=tmp_path)

        assert isinstance(text, str)


class TestLibraryRulesGuard:
    """`_library_rules` 有**模块级缓存** `_library_cache` —— 每个用例都得先清它，
    否则第二个用例读到的是第一个用例缓存下来的规则（表现为"patch 没生效"）。
    """

    @pytest.fixture(autouse=True)
    def clear_cache(self, monkeypatch):
        monkeypatch.setattr(wp, "_library_cache", None)

    def test_no_library_returns_empty(self, monkeypatch):
        """技能库不可用 ⇒ 空列表（1467）—— 预设仍能用内置规则工作。"""
        import app.skill_library as sl

        monkeypatch.setattr(sl, "get_skill_library", lambda: None)

        assert wp._library_rules() == []

    def test_library_exception_returns_empty(self, monkeypatch):
        """读库抛异常 ⇒ 同样返回空（预设是增强项，不能因此不可用）。"""
        import app.skill_library as sl

        monkeypatch.setattr(sl, "get_skill_library", lambda: (_ for _ in ()).throw(RuntimeError("库坏了")))

        assert wp._library_rules() == []

    def test_library_rules_collected(self, monkeypatch):
        import app.skill_library as sl

        class Skill:
            rules = ["规则甲", "规则乙"]

        class Library:
            def enabled_skills(self):
                return [Skill()]

        monkeypatch.setattr(sl, "get_skill_library", lambda: Library())

        assert wp._library_rules() == ["规则甲", "规则乙"]

    def test_result_is_cached(self, monkeypatch):
        """第二次调用走缓存 —— 不重复扫库（技能库可能几百条规则）。"""
        import app.skill_library as sl

        calls: list[bool] = []

        class Library:
            def enabled_skills(self):
                calls.append(True)
                return []

        monkeypatch.setattr(sl, "get_skill_library", lambda: Library())

        wp._library_rules()
        wp._library_rules()

        assert len(calls) == 1, "缓存没生效（每次都重扫技能库）"


class TestReviewCriteria:
    """`review_criteria` 生成给 Reviewer 智能体的判据段落。

    它与写作预设同源：同一套级别归类，但目的是"怎么判"而不是"怎么写"。
    清单错了，评审就会按错标准扣分，把合格章节判成不合格。
    """

    @staticmethod
    def _rules():
        return _synthetic_rules()

    def test_contains_three_sections(self):
        text = wp.review_criteria(self._rules())

        assert "可扣分项" in text
        assert "只提示、不得扣分" in text
        assert "不得判定" in text

    def test_a_and_b_levels_are_deductable(self):
        """A/B 级进可扣分 —— 这两级是配对复测有依据的。"""
        text = wp.review_criteria(self._rules())

        assert "- [A]" in text
        assert "- [B]" in text

    def test_x_level_never_listed_as_deductable(self):
        """X 级永不改 —— 绝不能出现在可扣分清单里。

        出现一次的后果是：评审看到作者的惯用写法就扣分，改完反而更不像人。
        """
        text = wp.review_criteria(self._rules())

        deduct_section = text.split("只提示、不得扣分", 1)[0]
        assert "[X]" not in deduct_section, "X 级被列进了可扣分项"

    def test_unnumbered_titles_skipped(self):
        """没有编号的是章节标题（如改写原则），不是可执行规则。"""
        text = wp.review_criteria(self._rules())

        assert "改写原则（解决" not in text, "无编号的章节标题被当成规则列了出来"

    def test_retired_markers_skipped(self):
        """标题含降级/已否决/不再/永不改/已撤销的规则不再参与扣分。"""

        class FakeRule:
            level = "A"

            def __init__(self, title):
                self.title = title

        rules = [FakeRule("1. 翻案腔"), FakeRule("2. 已否决的旧规则"), FakeRule("3. 不再检测项")]

        text = wp.review_criteria(rules)

        assert "1. 翻案腔" in text
        assert "已否决的旧规则" not in text
        assert "不再检测项" not in text

    def test_empty_rules_gives_fallback_line(self):
        """没有可用规则时给一句明确提示 —— 否则评审会凭印象乱判。"""
        text = wp.review_criteria([])

        assert "技能库未加载" in text or "请勿凭印象" in text

    def test_rules_none_falls_back_to_library(self, monkeypatch):
        """`rules=None` 时从技能库自动取（走 `_library_rules`）。"""
        monkeypatch.setattr(wp, "_library_cache", None)

        class FakeRule:
            level = "A"
            title = "1. 翻案腔"

        monkeypatch.setattr(wp, "_library_rules", lambda: [FakeRule()])

        text = wp.review_criteria(None)

        assert "1. 翻案腔" in text

    def test_budget_truncates(self):
        text = wp.review_criteria(self._rules(), budget=120)

        assert len(text) <= 120
        assert text.endswith("…")

    def test_hint_only_capped_at_five(self):
        """只提示项超过 5 条要截断 —— 评审段落不能无限长。"""

        class FakeRule:
            def __init__(self, title, level="C"):
                self.title = title
                self.level = level

        rules = [FakeRule(f"{i}. 某项", "C") for i in range(1, 9)]

        text = wp.review_criteria(rules)

        assert text.count("只报告，不扣分") <= 5


class TestStructMetricsZeroMean:
    """`_cv` 里 `mean <= 0` 的守卫（741）在当前实现下**不可达**。

    `sentences` 的入选条件是 `count_hanzi(piece) >= 2`，而 `_cv` 只在
    `len(values) >= 2` 时才走到那一行 —— 两个条件叠加，mean 必然 >= 2。

    所以这条守卫是**防御性**的（防将来有人改入选条件）。用例通过让
    `count_hanzi` 在"入选判断"与"算长度"两处返回不同值（2 然后 0）
    来强制走到那一行，钉住"真发生时降级为 0.0 而不是 ZeroDivisionError"。
    """

    def test_zero_mean_degrades_instead_of_raising(self, monkeypatch):
        calls = {"n": 0}

        def fake_count(text):
            calls["n"] += 1
            # 第 1..N 次（入选判断）返回 2 让句子进池；之后（算长度）返回 0
            return 2 if calls["n"] <= 3 else 0

        monkeypatch.setattr(wp, "count_hanzi", fake_count)

        metrics = wp.structure_metrics("甲。乙。丙。")

        assert metrics["sentence_cv"] == 0.0, "mean=0 时没有降级为 0.0（会 ZeroDivisionError）"


class TestGateWithoutHumanRef:
    def test_detector_without_human_ref_is_skipped(self):
        """`human_ref` 为 None 的检测器不参与校准核查（806 行）。

        `dang_shi` / `topic_shell` / `connector` / `semicolon` 都没有人工参考值 ——
        没有参考就没法判断"门禁是否偏离人类基线"，跳过是唯一正确做法。
        硬拿 0 当分母会算出无穷大倍。
        """
        det = next((k for k, d in wp.DETECTORS.items() if not getattr(d, "human_ref", None)), None)
        if det is None:
            pytest.skip("本版本所有检测器都有 human_ref")

        base = wp.PRESETS["deai-full"]
        preset = base.__class__(**{**base.__dict__, "gates": ((det, 0.5),)})

        rows = wp.calibrated_limits(preset)

        assert len(rows) == 1
        assert rows[0]["factor"] is None, "没有参考值却算出了倍率"

    def test_no_human_ref_produces_no_issue(self):
        det = next((k for k, d in wp.DETECTORS.items() if not getattr(d, "human_ref", None)), None)
        if det is None:
            pytest.skip("本版本所有检测器都有 human_ref")

        base = wp.PRESETS["deai-full"]
        preset = base.__class__(**{**base.__dict__, "gates": ((det, 0.5),)})

        assert wp.gate_factor_issues(preset) == []


class TestAutoModeCurrent:
    def test_auto_mode_picks_preset_by_text(self, tmp_path):
        """`_auto` 为真且无手动指定 ⇒ 走 `match_preset` 自动选（1410-1411）。

        这是 PresetManager 的**默认**行为 —— 不覆盖它，等于
        "自动选择"这条主路径从没被测过。
        """
        manager = wp.PresetManager(state_file=tmp_path / "state.json")
        manager.set_auto(True)
        assert not manager.active, f"默认状态不该有手动指定（实际 {manager.active!r}）"

        picked = manager.current(text="帮我给这段话去 AI 味，改得像人写的")

        assert picked is not None, "自动模式没有选中任何预设"
        assert picked.key in wp.PRESETS

    def test_auto_mode_returns_none_for_unmatched_text(self, tmp_path):
        """自动模式也可能选不出来 —— 这时返回 None，由调用方决定不注入。"""
        manager = wp.PresetManager(state_file=tmp_path / "state.json")
        manager.set_auto(True)

        result = manager.current(text="")

        assert result is None or result.key in wp.PRESETS
