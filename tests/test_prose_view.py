"""文风体检展示模型（`app/application/prose_view.py`）：指标条 / 违规列表 / 原文定位。

这些纯函数决定面板上显示什么：6 项指标条各自的值、阈值与状态（ok / warn / skip），
违规行的严重度排序与中文规则名，以及「点击违规定位原句」的字符区间与 Tk 索引。
把边界穷举在这里，Tk 面板只验证"这些行真的画到了控件上"。
"""

from __future__ import annotations

from app.application.prose_view import (
    ISSUE_LABELS,
    SEVERITY_LABELS,
    IssueRow,
    MetricRow,
    ProseView,
    build_prose_view,
    issue_label,
    locate_index,
    locate_indices,
    locate_span,
)
from app.domain.prose import LintIssue, LintReport

# 合格稿样本（>300 字、对白占比 ≥40%、无禁用词），用来看"全部 ok"的指标条
CLEAN_DIALOGUE = (
    "“把腰牌拿出来。”守门弟子伸手拦住他。\n"
    "“忘在房里了。”陆沉拍了拍衣襟，“通融一次，行不行？”\n"
    "“不行。”对方把枪杆横在门口，“门规写得清楚，无牌不进。”\n"
    "陆沉退后半步，抬头看了看天色。\n"
    "“那我在这里等。”他说，“等我师姐下山，自会替我作证。”\n"
    "“随你。”守门弟子收回长枪，“天黑之前别挡着路。”\n"
    "陆沉点点头，靠到石狮旁边站好。山风从石阶下面吹上来，他缩了缩脖子。\n"
    "“你师姐是哪一峰的？”守门弟子忽然问了一句。\n"
    "“青岚峰，苏雪。”陆沉答得很快，“她穿白衣服，剑穗是青色的。”\n"
    "“青岚峰离这儿还有多远？”守门弟子又问。\n"
    "“过了石桥往右走。”陆沉抬手指了指，“半个时辰差不多。”\n"
    "“那你快去吧。”守门弟子让开路，“别提我。”\n"
    "“不会提。”陆沉笑着拱了拱手，“多谢师兄。”\n"
)

# 纯叙述 + 全知旁白：critical 一条 + 对话占比/超长句提示
BAD_NARRATIVE = "众所周知，这座城已经建了三百年。\n" + "\n".join(
    ["这是一段没有任何对白的叙述文字，用来检验对话占比偏低的提示。"] * 10
)

DENSITY_TEXT = "然而他仿佛看见了什么。\n仿佛一切都慢了下来。"

# 英文合格稿（660 非空白字符、对白占比 66%，逐句 ≤30 词、段 ≤4 句、无禁词）
EN_CLEAN = "\n".join(
    [
        "“Are you waiting for the ferry?” the old man asked.",
        "“Yes,” she said. “Do you know when it arrives?”",
        "“Before dark,” he said. “It always comes before dark.”",
        "“Where are you going?” she asked.",
        "“Across,” the man said. “My brother lives on the other side.”",
        "“I have never been across,” she said. “Is it very different?”",
        "“Not very,” he said. “The houses are smaller. The wind is the same.”",
        "“My name is Mara,” she said. “What is your name?”",
        "“People call me the ferryman,” he said. “That is enough.”",
        "“Do you have a boat of your own?” she asked.",
        "“I did once,” he said. “Now I row for the village.”",
        "“Why did you sell it?” she asked.",
        "“I needed the money,” he said. “And the river is wide.”",
        "She looked at the water and pulled her coat tighter.",
        "“Will you come back?” he asked.",
        "“I think so,” she said. “My aunt is waiting for me.”",
    ]
)

# 英文坏稿：全知旁白 + 无对白 + 6 句墙段 + AI 副词/句首过渡词超密度（默认英文阈值）
EN_BAD = "\n".join(
    [
        "The reader may wonder why the old door was locked that night.",
        "However, nobody in the house answered the bell at all.",
        "However, the rain kept falling on the roof without stopping.",
        "However, the hall remained empty and cold for a long time.",
        "However, a lamp was burning on the table in the corner.",
        "However, she waited by the window and said nothing more.",
        "However, she did not answer him at all.",
        "However, the door stayed shut until dawn.",
        "Actually, the clock struck midnight and the house grew still.",
        "Actually, a floorboard creaked somewhere above the stairs.",
        "Actually, the wind pushed the shutter open and then closed it.",
        "Actually, nobody came down the hall to check on the noise.",
        "Actually, the fire had burned low and the room felt colder.",
        "Actually, she thought about leaving but stayed by the window.",
        "It was like a long dark corridor without doors and without windows, and it was like a story that had "
        "no ending because the writer kept adding more rooms and more shadows and more old pictures on the wall "
        "like a museum of forgotten things and nobody ever stopped him.",
        "She looked like a stranger in that room. The floor seemed like ice. The sky was like ink. "
        "The rain sounded like drums. The house stood like a tomb. The night felt like a dream.",
        "She said nothing and waited for the morning to come.",
    ]
)

# 英文超长句 + 比喻超密度（短文本，只触发这两条）
EN_LONG = (
    "It was like a dream and it was like a song and it was like a picture and it was like a story that "
    "never ended because the writer kept writing and writing without stopping for anyone at all in the "
    "whole wide world. It was like that."
)


def _row(view: ProseView, key: str) -> MetricRow:
    return next(row for row in view.metrics if row.key == key)


class TestIssueLabelsAndBadges:
    def test_known_and_unknown_rule_labels(self):
        assert issue_label("omniscient_narration") == "全知视角出戏词"
        assert issue_label("paragraph_too_dense") == "段落过密"
        assert issue_label("brand_new_rule") == "brand_new_rule"
        assert issue_label(None) == ""
        assert set(ISSUE_LABELS) == {
            "omniscient_narration",
            "dialog_ratio_low",
            "long_sentences",
            "paragraph_too_dense",
            "ai_adverb_density_high",
            "transition_overuse",
            "metaphor_overuse",
        }

    def test_issue_row_badge_and_properties(self):
        critical = IssueRow(index=0, severity="critical", icon="🔴", code="x", label="规则", message="m")
        warning = IssueRow(index=1, severity="warning", icon="🟡", code="x", label="规则", message="m")
        other = IssueRow(index=2, severity="info", icon="⚪", code="x", label="规则", message="m")

        assert critical.badge == "🔴 阻断"
        assert warning.badge == "🟡 提示"
        assert other.badge == "⚪ info", "未知严重度原样显示，不抛错"
        assert SEVERITY_LABELS == {"critical": "阻断", "warning": "提示"}

    def test_metric_row_flags(self):
        ok = MetricRow(
            key="k",
            label="l",
            value=1.0,
            display="1",
            limit=2.0,
            limit_display="上限 2",
            bar_ratio=0.4,
            limit_ratio=0.8,
            status="ok",
        )
        warn = MetricRow(
            key="k",
            label="l",
            value=3.0,
            display="3",
            limit=2.0,
            limit_display="上限 2",
            bar_ratio=1.0,
            limit_ratio=0.6,
            status="warn",
        )

        assert ok.ok is True and ok.warn is False
        assert warn.ok is False and warn.warn is True


class TestBuildViewStates:
    def test_disabled_switch_wins_over_content(self):
        view = build_prose_view("正文", config={"prose_lint_enabled": False})

        assert view.enabled is False
        assert view.has_content is True
        assert view.metrics == () and view.issues == ()
        assert view.report is None
        assert "已关闭" in view.summary

        blank = build_prose_view("", config={"prose_lint_enabled": False})
        assert blank.enabled is False and blank.has_content is False

    def test_blank_content_has_no_report(self):
        view = build_prose_view("   \n\t ")

        assert view.enabled is True
        assert view.has_content is False
        assert view.metrics == () and view.issues == ()
        assert view.report is None
        assert view.summary == "没有可体检的正文"

    def test_clean_dialogue_all_metrics_ok(self):
        view = build_prose_view(CLEAN_DIALOGUE)

        assert view.enabled is True and view.has_content is True
        assert view.language == "zh"
        assert view.report is not None
        assert view.issues == ()
        assert "未发现违规" in view.summary
        assert [row.key for row in view.metrics] == [
            "dialog_ratio",
            "max_sentence_len",
            "max_para_sentences",
            "ai_adverb_density",
            "transition_density",
            "metaphor_density",
        ]
        assert all(row.status == "ok" for row in view.metrics)
        assert _row(view, "dialog_ratio").display.endswith("%")
        assert _row(view, "dialog_ratio").limit_display.startswith("下限")
        assert _row(view, "max_sentence_len").limit_display == "上限 25 字"
        assert _row(view, "max_para_sentences").limit_display == "上限 3 句"
        assert _row(view, "ai_adverb_density").limit_display == "上限 8.0/千字"
        assert all(0.0 <= row.bar_ratio <= 1.0 for row in view.metrics)
        assert all(row.limit_ratio is not None and 0.0 <= row.limit_ratio <= 1.0 for row in view.metrics)

    def test_short_clean_text_marks_dialog_row_skipped(self):
        view = build_prose_view("“走吧。”她说。")

        dialog = _row(view, "dialog_ratio")
        assert dialog.status == "skip"
        assert "样本不足" in dialog.hint and "300" in dialog.hint
        assert _row(view, "max_sentence_len").status == "ok"
        assert view.issues == ()

    def test_bad_narrative_has_critical_first_and_warning_counts(self):
        view = build_prose_view(BAD_NARRATIVE)

        assert view.issues, "含全知旁白必须报违规"
        assert view.issues[0].severity == "critical"
        assert view.issues[0].badge == "🔴 阻断"
        assert view.issues[0].label == "全知视角出戏词"
        assert all(row.severity == "warning" for row in view.issues[1:])
        assert {row.code for row in view.issues} >= {"omniscient_narration", "dialog_ratio_low"}
        assert "项违规（阻断 1" in view.summary
        assert _row(view, "dialog_ratio").status == "warn"
        assert "对话占比偏低" in [row.label for row in view.issues]

    def test_density_rows_become_warning_under_overrides(self):
        config = {
            "prose_lint_genre_thresholds": {
                "测试": {
                    "sentence_max": 5,
                    "para_max": 1,
                    "ai_adverb_max_per_1000": 0.0,
                    "transition_max_per_1000": 0.0,
                    "metaphor_max_per_1000": 0.0,
                }
            }
        }
        view = build_prose_view(DENSITY_TEXT, config=config, genre="测试")

        assert _row(view, "max_sentence_len").status == "warn"
        assert _row(view, "ai_adverb_density").status == "warn"
        assert _row(view, "transition_density").status == "warn"
        assert _row(view, "metaphor_density").status == "warn"
        codes = {row.code for row in view.issues}
        assert {"long_sentences", "ai_adverb_density_high", "transition_overuse", "metaphor_overuse"} <= codes

    def test_genre_thresholds_reflected_in_limits(self):
        config = {"prose_lint_genre_thresholds": {"悬疑": {"dialog_ratio_min": 0.99}}}

        plain = build_prose_view(CLEAN_DIALOGUE)
        strict = build_prose_view(CLEAN_DIALOGUE, config=config, genre="悬疑")
        other = build_prose_view(CLEAN_DIALOGUE, config=config, genre="都市")

        assert _row(plain, "dialog_ratio").status == "ok"
        assert _row(strict, "dialog_ratio").status == "warn"
        assert _row(strict, "dialog_ratio").limit_display == "下限 99%"
        assert _row(other, "dialog_ratio").status == "ok", "未命中题材回落默认阈值"

    def test_english_clean_corpus_all_bars_ok_with_english_units(self):
        view = build_prose_view(EN_CLEAN)

        assert view.language == "en" and view.enabled and view.has_content
        assert view.issues == ()
        assert "660 字符" in view.summary and "英文" in view.summary and "未发现违规" in view.summary
        assert all(row.status == "ok" for row in view.metrics)
        assert _row(view, "dialog_ratio").display == "66%"
        assert _row(view, "dialog_ratio").limit_display == "下限 25%"
        assert _row(view, "max_sentence_len").display == "10 词"
        assert _row(view, "max_sentence_len").limit_display == "上限 30 词"
        assert _row(view, "max_para_sentences").limit_display == "上限 4 句"
        for key, limit in (
            ("ai_adverb_density", "上限 8.0/千字符"),
            ("transition_density", "上限 6.0/千字符"),
            ("metaphor_density", "上限 15.0/千字符"),
        ):
            assert _row(view, key).limit_display == limit
            assert _row(view, key).display.endswith("/千字符")

    def test_english_short_text_marks_dialog_skipped_in_char_units(self):
        view = build_prose_view("The wind blew hard through the valley.")

        dialog = _row(view, "dialog_ratio")
        assert view.language == "en"
        assert dialog.status == "skip"
        assert "600 字符" in dialog.hint and "样本不足（需 ≥600 字）" not in dialog.hint

    def test_english_bad_manuscript_bars_and_issue_rows(self):
        view = build_prose_view(EN_BAD)

        assert view.language == "en"
        assert "字符" in view.summary and "英文" in view.summary and "项违规" in view.summary
        assert view.issues[0].severity == "critical"
        assert view.issues[0].badge == "🔴 阻断" and view.issues[0].label == "全知视角出戏词"
        codes = [row.code for row in view.issues]
        assert codes[0] == "omniscient_narration"
        assert {"dialog_ratio_low", "paragraph_too_dense", "ai_adverb_density_high", "transition_overuse"} <= set(codes)
        assert all(row.severity == "warning" for row in view.issues[1:])

        assert _row(view, "dialog_ratio").status == "warn"
        assert _row(view, "dialog_ratio").limit_display == "下限 25%"
        assert _row(view, "max_para_sentences").status == "warn"
        assert _row(view, "max_para_sentences").limit_display == "上限 4 句"
        assert _row(view, "ai_adverb_density").status == "warn"
        assert _row(view, "ai_adverb_density").display.endswith("/千字符")
        assert _row(view, "transition_density").status == "warn"
        assert _row(view, "transition_density").limit_display == "上限 6.0/千字符"

        by_code = {row.code: row for row in view.issues}
        assert "/ 千字符" in by_code["ai_adverb_density_high"].message
        assert "/ 千字符" in by_code["transition_overuse"].message
        assert "However" in by_code["transition_overuse"].suggestion
        assert "the reader may" in by_code["omniscient_narration"].message

    def test_english_long_and_metaphor_rows_use_word_and_char_units(self):
        view = build_prose_view(EN_LONG)

        assert view.language == "en"
        codes = {row.code for row in view.issues}
        assert {"long_sentences", "metaphor_overuse"} <= codes
        long_row = next(row for row in view.issues if row.code == "long_sentences")
        metaphor_row = next(row for row in view.issues if row.code == "metaphor_overuse")
        assert "超过 30 词" in long_row.message and "字" not in long_row.message
        assert "/ 千字符" in metaphor_row.message
        assert _row(view, "max_sentence_len").status == "warn"
        assert _row(view, "max_sentence_len").limit_display == "上限 30 词"
        assert _row(view, "metaphor_density").status == "warn"
        assert _row(view, "metaphor_density").display.endswith("/千字符")

    def test_unknown_severity_normalized_to_warning_and_sorted_stable(self):
        """领域报告若混入未知严重度：行模型按 warning 显示；critical 排最前。"""
        from app.application.prose_view import _issue_rows

        report = LintReport(
            issues=[
                LintIssue(code="first_warning", severity="warning", message="先出现的提示"),
                LintIssue(code="second_critical", severity="critical", message="后出现的阻断"),
                LintIssue(code="third_odd", severity="bogus", message="未知级别"),
            ]
        )

        rows = _issue_rows(report)

        assert [row.code for row in rows] == ["second_critical", "first_warning", "third_odd"]
        assert rows[0].badge == "🔴 阻断"
        assert rows[1].badge == "🟡 提示"
        assert rows[2].severity == "warning", "非 critical 一律按提示处理"


class TestLocateEvidence:
    def test_exact_and_trimmed_match(self):
        body = "前文铺垫。\n众所周知，这座城很老。\n后文。"

        span = locate_span(body, "  众所周知，这座城很老。  ")

        assert span is not None
        start, end = span
        assert body[start:end] == "众所周知，这座城很老。"

    def test_line_fallback_for_truncated_evidence(self):
        body = "第一行开头。\n第二句完整原话在这里。\n第三行结尾。"

        span = locate_span(body, "被截断的开头不会命中\n第二句完整原话在这里。")

        assert span is not None
        assert body[span[0] : span[1]] == "第二句完整原话在这里。"

    def test_missing_empty_or_too_short_lines_return_none(self):
        assert locate_span("正文", "") is None
        assert locate_span("正文", None) is None
        assert locate_span("", "有内容") is None
        assert locate_span("正文", "不存在这句话") is None
        assert locate_span("正文里有短词", "缺失\n短词") is None, "不足 4 字的行不做匹配，避免误定位"

    def test_tk_text_indices(self):
        body = "第一行\n第二行abc\n第三行"

        assert locate_index(body, 0) == "1.0"
        assert locate_index(body, 4) == "2.0"
        assert locate_index(body, 5) == "2.1"
        assert locate_index(body, 999) == "3.3", "越界偏移钳到文本末尾"
        assert locate_index(body, -5) == "1.0"
        assert locate_index(body, "坏值") == "1.0"

    def test_locate_indices_round_trip(self):
        body = "第一行\n第二行目标句在这里\n第三行"

        pair = locate_indices(body, "目标句在这里")

        assert pair == ("2.3", "2.9")
        assert locate_indices(body, "找不到的句子") is None
        assert locate_indices(body, "") is None
