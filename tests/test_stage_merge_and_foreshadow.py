"""`writing_stages` 纯逻辑缺口补测：分块审校合并、伏笔结清、私有兜底分支。

## 为什么补这几处

`pyproject.toml` 的覆盖率门禁是 97.0%，Linux CI（无显示环境，Tk 用例被跳过）实测
96.89% —— 差约 24 条语句。这几块是**纯逻辑、不依赖 Tk 与文件系统**的最低成本缺口：

| 函数 | 缺口 | 错了会怎样 |
|---|---|---|
| `merge_review_raws` | 非 dict 块 / 带 error 块 / 维度均值 | 分块审校失败被当成"平均分还行" |
| `_resolve_foreshadowing` | 按 id、按文本、空文本、已结清、回收章非法 | 已回收伏笔一直按"未回收"注入上下文 |
| `_meta_str` / `_known_names` | memory 缺方法 / 抛异常 | 提示词增强或修订锚点把主流程带崩 |
| `GenerateDraft._tools_section` | 工具表读取失败 | 工具增强失败会中断写作 |

全部用 stub 对象直接调用，不依赖文件系统与 Tk。
"""

from __future__ import annotations

from app.application.writing_stages import (
    AnalyzePlot,
    GenerateDraft,
    StageDeps,
    _known_names,
    _meta_str,
    merge_review_raws,
)


def _deps(**kwargs) -> StageDeps:
    params = dict(
        ai=object(),
        memory=object(),
        log=lambda _m: None,
        build_context=lambda *_a, **_k: "",
        writing_style=lambda: "",
    )
    params.update(kwargs)
    return StageDeps(**params)


# ---------------------------------------------------------------- 分块审校合并


class TestMergeReviewRaws:
    def test_non_dict_chunk_fails_whole_merge(self):
        out = merge_review_raws([{"overall_score": 80}, "不是字典"])

        assert "第2块返回结构异常" in out["error"]

    def test_chunk_error_fails_whole_merge(self):
        out = merge_review_raws([{"overall_score": 80}, {"error": "第2块超时"}])

        assert out["error"] == "分块审校第2块失败：第2块超时"

    def test_invalid_overall_score_fails_whole_merge(self):
        out = merge_review_raws([{"overall_score": 80}, {"overall_score": 120}])
        assert "第2块未返回合法 overall_score" in out["error"]

        # bool 不能当分数（True 会被 float() 成 1.0，把失败伪装成"分数低但合法"）
        out_bool = merge_review_raws([{"overall_score": True}])
        assert "未返回合法 overall_score" in out_bool["error"]

    def test_scores_are_averaged_and_lists_are_tagged(self):
        out = merge_review_raws(
            [
                {
                    "overall_score": 80,
                    "character_consistency": 90,
                    "strengths": ["人物鲜活"],
                    "issues": ["节奏偏慢"],
                    "is_acceptable": True,
                },
                {
                    "overall_score": 70,
                    "character_consistency": 70,
                    "suggestions": ["加一场冲突"],
                    "is_acceptable": False,
                },
            ]
        )

        assert out["overall_score"] == 75.0
        assert out["character_consistency"] == 80.0
        assert out["strengths"] == ["[第1段] 人物鲜活"]
        assert out["issues"] == ["[第1段] 节奏偏慢"]
        assert out["suggestions"] == ["[第2段] 加一场冲突"]
        assert out["is_acceptable"] is False

    def test_dimension_missing_everywhere_is_omitted(self):
        out = merge_review_raws([{"overall_score": 80}])

        assert "pacing" not in out


# ---------------------------------------------------------------- 伏笔结清


class _Item:
    """伏笔条目桩：只暴露 `_resolve_foreshadowing` 会读的字段。"""

    def __init__(self, item_id, text, planted_chapter=1, status="open"):
        self.id = item_id
        self.text = text
        self.planted_chapter = planted_chapter
        self.status = status


class _Ledger:
    """账本桩：`resolve` 可对指定 id 抛 ValueError（模拟回收章早于埋设章）。"""

    def __init__(self, items, resolve_error_ids=()):
        self._items = {item.id: item for item in items}
        self.resolve_error_ids = set(resolve_error_ids)
        self.resolved: list[tuple[str, int]] = []

    def open_items(self):
        return [item for item in self._items.values() if item.status == "open"]

    def get(self, item_id):
        return self._items.get(item_id)

    def resolve(self, item_id, chapter):
        if item_id in self.resolve_error_ids:
            raise ValueError("回收章早于埋设章")
        self.resolved.append((item_id, chapter))
        self._items[item_id].status = "resolved"
        return self._items[item_id]


class TestResolveForeshadowing:
    def _run(self, ledger, resolved, chapter=10):
        AnalyzePlot(_deps())._resolve_foreshadowing(ledger, chapter, resolved)
        return ledger

    def test_dict_id_settles_open_item(self):
        ledger = _Ledger([_Item("a", "古井下的秘密")])

        self._run(ledger, [{"id": "a", "text": "随便写的"}])

        assert ledger.resolved == [("a", 10)]

    def test_unknown_or_closed_id_is_skipped(self):
        ledger = _Ledger([_Item("a", "古井"), _Item("b", "旧锁", status="resolved")])

        self._run(ledger, [{"id": "missing"}, {"id": "b"}])

        assert ledger.resolved == []

    def test_id_resolve_value_error_is_skipped(self):
        ledger = _Ledger([_Item("a", "古井")], resolve_error_ids={"a"})

        self._run(ledger, [{"id": "a"}])

        assert ledger.resolved == []

    def test_text_entry_settles_matching_item(self):
        ledger = _Ledger([_Item("a", "古井下的秘密")])

        self._run(ledger, [{"text": "古井"}])

        assert ledger.resolved == [("a", 10)]

    def test_quote_entry_and_plain_string_both_work(self):
        ledger = _Ledger([_Item("a", "门后的影子"), _Item("b", "旧钥匙")])

        self._run(ledger, [{"quote": "影子"}, "钥匙"])

        assert ledger.resolved == [("a", 10), ("b", 10)]

    def test_blank_text_is_ignored(self):
        ledger = _Ledger([_Item("a", "古井")])

        self._run(ledger, ["   ", {"id": "  "}])

        assert ledger.resolved == []

    def test_items_with_blank_text_or_already_settled_are_skipped(self):
        ledger = _Ledger([_Item("blank", "   "), _Item("a", "古井下的秘密")])

        self._run(ledger, [{"id": "a"}, "古井"])

        assert ledger.resolved == [("a", 10)]

    def test_text_resolve_value_error_breaks_loop(self):
        ledger = _Ledger([_Item("a", "古井")], resolve_error_ids={"a"})

        self._run(ledger, ["古井"])

        assert ledger.resolved == []


# ---------------------------------------------------------------- 私有兜底分支


class _NoMeta:
    """没有 `get_meta` 的 memory（提示词增强项必须照常写作）。"""


class _BrokenMeta:
    def get_meta(self, *_a, **_k):
        raise RuntimeError("meta 坏了")

    def get_characters(self):
        raise RuntimeError("角色读不出来")


class TestPrivateHelpers:
    def test_meta_str_without_get_meta_returns_empty(self):
        assert _meta_str(_NoMeta(), "genre") == ""

    def test_meta_str_swallows_reader_error(self):
        assert _meta_str(_BrokenMeta(), "genre") == ""

    def test_known_names_swallows_reader_error(self):
        assert _known_names(_BrokenMeta()) == []

    def test_tools_section_failure_returns_empty_and_logs(self):
        logs: list[str] = []

        def boom():
            raise RuntimeError("工具表坏了")

        deps = _deps(available_tools=boom, log=logs.append)

        assert GenerateDraft(deps)._tools_section() == ""
        assert any("读取工具表失败" in line for line in logs)
