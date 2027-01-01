"""修订补丁协议、事实守恒闸门与不可见字符清理（参考文献优化的确定性守卫）。"""

from __future__ import annotations

import json

from app.application.revision_patch import apply_revision_edits, parse_revision_edits
from app.application.writing_stages import GenerateDraft, ReviseDraft, StageDeps
from app.domain.prose import detail_retention, protected_details, strip_invisible_chars


class _AI:
    def __init__(self, reply=""):
        self.reply = reply
        self.calls: list[dict] = []

    def chat(self, messages, system="", **kwargs):
        self.calls.append({"messages": [dict(m) for m in messages], "system": system, "kwargs": kwargs})
        return self.reply


class _Mem:
    def __init__(self, names=None, meta=None):
        self.novel_dir = None
        self._meta = meta or {}
        self._chars = {name: {"name": name} for name in (names or [])}

    def get_meta(self, key, default=""):
        return self._meta.get(key, default)

    def get_characters(self):
        return dict(self._chars)


def _deps(ai, memory=None):
    return StageDeps(
        ai=ai,
        memory=memory or _Mem(),
        log=lambda _m: None,
        build_context=lambda *_a, **_k: "",
        writing_style=lambda: "",
    )


# ====================================================================== 补丁协议


class TestRevisionPatchParsing:
    def test_parses_valid_json_and_fenced_json(self):
        raw = json.dumps({"edits": [{"target": "旧句。", "replacement": "新句。"}]}, ensure_ascii=False)
        assert parse_revision_edits(raw) == [("旧句。", "新句。")]
        fenced = "```json\n" + raw + "\n```"
        assert parse_revision_edits(fenced) == [("旧句。", "新句。")]

    def test_plain_prose_is_not_a_patch(self):
        assert parse_revision_edits("这是正常的整章修订正文。") is None
        assert parse_revision_edits("") is None
        assert parse_revision_edits(None) is None

    def test_malformed_or_extra_keys_rejected(self):
        assert parse_revision_edits("{broken") is None
        assert parse_revision_edits('{"edits": [], "extra": 1}') is None
        assert parse_revision_edits('{"other": []}') is None

    def test_non_dict_payloads_rejected(self):
        """顶层不是对象（数组/数字）⇒ 非补丁协议，回退整章文本路径。"""
        assert parse_revision_edits("[1, 2, 3]") is None
        assert parse_revision_edits("42") is None

    def test_edits_not_a_list_rejected(self):
        assert parse_revision_edits('{"edits": "旧句"}') is None
        assert parse_revision_edits('{"edits": null}') is None

    def test_non_dict_items_are_dropped(self):
        raw = json.dumps({"edits": ["不是对象", {"target": "留着。", "replacement": "改了。"}]}, ensure_ascii=False)
        assert parse_revision_edits(raw) == [("留着。", "改了。")]

    def test_invalid_items_are_dropped_but_empty_result_is_list(self):
        raw = json.dumps(
            {
                "edits": [
                    {"target": "", "replacement": "x"},
                    {"target": "有效句。", "replacement": None},
                    {"target": "留着。", "replacement": "改了。"},
                ]
            },
            ensure_ascii=False,
        )
        assert parse_revision_edits(raw) == [("留着。", "改了。")]
        assert parse_revision_edits('{"edits": []}') == []

    def test_apply_sequential_and_reports_missing(self):
        text, applied, missing = apply_revision_edits("甲。乙。", [("甲。", "A。"), ("不存在。", "X"), ("乙。", "B。")])
        assert text == "A。B。"
        assert applied == 2
        assert missing == ["不存在。"]

    def test_apply_replaces_only_first_occurrence(self):
        text, applied, _ = apply_revision_edits("嗯。嗯。", [("嗯。", "好。")])
        assert text == "好。嗯。" and applied == 1


# ====================================================================== 事实守恒与清理


class TestDetailRetention:
    def test_numbers_names_and_short_quotes_are_protected(self):
        tokens = protected_details('林风在3号渡口喊："别开灯"', names=["林风"])
        assert "林风" in tokens and "3" in tokens and "别开灯" in tokens

    def test_retention_passes_when_details_kept(self):
        ok, ratio, missing = detail_retention("林风在3号渡口等她。", "林风在3号渡口等她，风很大。", names=["林风"])
        assert ok is True and ratio == 1.0 and missing == []

    def test_retention_fails_when_details_lost(self):
        ok, ratio, missing = detail_retention("林风在3号渡口等她。", "他在码头等人。", names=["林风"])
        assert ok is False and ratio == 0.0
        assert "林风" in missing and "3" in missing

    def test_no_protected_tokens_always_passes(self):
        assert detail_retention("普通句子。", "另一个句子。") == (True, 1.0, [])

    def test_strip_invisible_chars(self):
        dirty = "正\u200b文\u202e内容\ufeff结束\u2060。"
        assert strip_invisible_chars(dirty) == "正文内容结束。"
        assert strip_invisible_chars(None) == ""


# ====================================================================== 修订阶段行为


class TestReviseDraftGuards:
    def test_patch_only_changes_target_and_keeps_rest(self):
        original = "林风把青铜钥匙放进抽屉。\n\n他走了。\n\n雨还在下。"
        reply = json.dumps({"edits": [{"target": "他走了。", "replacement": "他转身走进雨里。"}]}, ensure_ascii=False)
        result = ReviseDraft(_deps(_AI(reply), _Mem(names=["林风"]))).execute(2, original, {}, "大纲")
        assert result == "林风把青铜钥匙放进抽屉。\n\n他转身走进雨里。\n\n雨还在下。"

    def test_patch_with_no_matching_target_keeps_original(self):
        original = "林风把钥匙放进抽屉。"
        reply = json.dumps({"edits": [{"target": "不存在的句子。", "replacement": "x"}]}, ensure_ascii=False)
        assert ReviseDraft(_deps(_AI(reply))).execute(2, original, {}, "大纲") == original

    def test_revision_losing_names_or_numbers_is_rejected(self):
        original = "林风在3号渡口等她，雨下了一整夜。" + "风很冷，灯很暗。" * 20
        rewritten = "他在码头等人，雨下了一整夜。" + "风很冷，灯很暗。" * 20
        logs: list[str] = []
        deps = _deps(_AI(rewritten), _Mem(names=["林风"]))
        deps.log = logs.append

        result = ReviseDraft(deps).execute(2, original, {}, "大纲")

        assert result == original, "丢失角色名/数字的修订稿不能覆盖原文"
        assert any("丢失关键细节" in line for line in logs)

    def test_full_rewrite_keeping_details_passes(self):
        original = "林风在3号渡口等她。" + "风很冷，灯很暗。" * 20
        revised = original + "远处传来钟声。"
        result = ReviseDraft(_deps(_AI(revised), _Mem(names=["林风"]))).execute(2, original, {}, "大纲")
        assert result == revised

    def test_revision_also_strips_invisible_chars(self):
        original = "林风把钥匙放进抽屉。" + "风很冷。" * 30
        revised = original + "远处传来钟声。\ue000\u200b"
        result = ReviseDraft(_deps(_AI(revised), _Mem(names=["林风"]))).execute(2, original, {}, "大纲")
        assert "\u200b" not in result


class TestGeneratedContentSanitized:
    def test_writer_strips_invisible_chars(self):
        ai = _AI("正文\u200b内容\ufeff。")
        result = GenerateDraft(_deps(ai)).execute(1, "标题", "大纲", 800)
        assert result == "正文内容。"
