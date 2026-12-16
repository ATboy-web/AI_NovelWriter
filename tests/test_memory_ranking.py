"""W5 检索加权测试。

`MemoryManager._calculate_relevance` 从"四因子等权计数"换成五因子模型：

| 因子 | 口径 | 解决的老问题 |
|---|---|---|
| keyword | 按词长加权的查询覆盖率 | 4 字短语和它的 2 字切片等分 |
| chapter | `2 ** (-gap / 30)` 章节距离衰减 | 长篇里"几天前"不代表"几章前" |
| importance | `importance / 10`（钳到 0~1） | 脏字段（字符串/bool）直接 TypeError |
| freshness | 7 天半衰期（钳到 0~1） | 未来时间戳算出 > 1 的"新鲜度" |
| ref | `refs / (refs + 5)` 双曲饱和 | `min(refs/10, 1)` 第 10 次就封顶 |

本文件按"因子 → 契约 → 端到端排序"组织。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.memory_manager import MemoryManager, _as_number, _clamp_unit


@pytest.fixture
def mm(tmp_path):
    return MemoryManager(tmp_path)


def _chunk(content="雨夜断剑", **extra):
    """默认让三个"无关因子"取中性值，方便测单个因子的边际贡献。"""
    chunk = {"content": content, "importance": 5, "created_at": ""}
    chunk.update(extra)
    return chunk


class TestNumericHelpers:
    """`_as_number` / `_clamp_unit`：所有脏数据都在这里被挡掉。"""

    def test_number_accepts_int_and_float(self):
        assert _as_number(3) == 3.0
        assert _as_number(2.5) == 2.5

    def test_number_rejects_bool(self):
        assert _as_number(True) == 0.0
        assert _as_number(False, default=5.0) == 5.0

    def test_number_rejects_non_number(self):
        for bad in ("5", None, [], {}, object()):
            assert _as_number(bad, default=5.0) == 5.0

    def test_number_rejects_nan_and_infinity(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            assert _as_number(bad, default=5.0) == 5.0

    def test_clamp_unit_bounds(self):
        assert _clamp_unit(-1.0) == 0.0
        assert _clamp_unit(2.0) == 1.0
        assert _clamp_unit(0.25) == 0.25


class TestWeightsContract:
    def test_weights_sum_to_one(self):
        assert sum(MemoryManager.RELEVANCE_WEIGHTS.values()) == pytest.approx(1.0)

    def test_all_weights_positive(self):
        assert all(weight > 0 for weight in MemoryManager.RELEVANCE_WEIGHTS.values())

    def test_saturated_chunk_reaches_exactly_one_without_exceeding(self, mm):
        """每个因子都拉满时总分不超过 1（钳位 + 权重和为 1 共同保证）。"""
        mm._scores["chapter_00100"] = {"references": 10**9, "importance": 999}
        chunk = {
            "id": "chapter_00100",
            "content": "雨夜" * 50,
            "importance": 999,
            "created_at": (datetime.now() + timedelta(days=1)).isoformat(),
        }
        score = mm._calculate_relevance(chunk, {"雨夜"}, current_chapter=100)
        assert score == pytest.approx(1.0, abs=1e-3)
        assert 0.0 <= score <= 1.0

    def test_empty_chunk_never_negative(self, mm):
        assert mm._calculate_relevance({}, {"雨夜"}) >= 0.0


class TestQueryTermWeights:
    """关键词因子：覆盖率 × 词长权重（类名避开 `Test`+`K` 拼出的 `tK`，否则会被 CI 的 `-k "not Tk"` 剔除）。"""

    def test_long_keyword_worth_more_than_short(self):
        query = {"封印之剑", "雨夜"}
        long_hit = MemoryManager._keyword_overlap_score({"封印之剑"}, query)
        short_hit = MemoryManager._keyword_overlap_score({"雨夜"}, query)
        assert long_hit > short_hit
        assert long_hit == pytest.approx(4 / 6)
        assert short_hit == pytest.approx(2 / 6)

    def test_empty_query_scores_zero(self):
        assert MemoryManager._keyword_overlap_score(set(), set()) == 0.0
        assert MemoryManager._keyword_overlap_score(set(), {"雨夜"}) == 0.0

    def test_full_overlap_is_one(self):
        assert MemoryManager._keyword_overlap_score({"雨夜", "断剑"}, {"雨夜", "断剑"}) == 1.0

    def test_weight_capped_at_four_characters(self):
        query = {"一二三四五六", "一"}
        # 6 字词按 4 计，1 字词按 1 计 ⇒ 只命中后者得 1/(4+1)
        assert MemoryManager._keyword_overlap_score({"一"}, query) == pytest.approx(0.2)

    def test_single_char_keyword_weight_is_one(self):
        assert MemoryManager._keyword_overlap_score({"剑"}, {"剑"}) == 1.0

    def test_non_string_keywords_are_stringified(self):
        assert MemoryManager._keyword_overlap_score({123}, {123}) == 1.0

    def test_keyword_factor_contribution_matches_weight(self, mm):
        hit = mm._calculate_relevance(_chunk("雨夜"), {"雨夜"})
        miss = mm._calculate_relevance(_chunk("晴天"), {"雨夜"})
        assert hit - miss == pytest.approx(MemoryManager.RELEVANCE_WEIGHTS["keyword"], abs=1e-3)


class TestChapterProximity:
    """章节距离因子：越接近当前写作章越高，未知给 0.5 中性值。"""

    @pytest.mark.parametrize(
        "doc_id,expected",
        [
            ("chapter_00012", 12),
            ("chapter_12", 12),
            ("ch_7", 7),
            ("CH-9", 9),
            ("chapter_abc", 0),
            ("volume_001", 0),
            ("chunk_1", 0),
            ("", 0),
        ],
    )
    def test_chapter_number_parsing(self, doc_id, expected):
        assert MemoryManager._chapter_number_of(doc_id) == expected

    def test_same_chapter_is_one(self, mm):
        assert mm._chapter_proximity_score("chapter_00100", 100) == 1.0

    def test_half_life_at_thirty_chapters(self, mm):
        assert mm._chapter_proximity_score("chapter_00070", 100) == pytest.approx(0.5)

    def test_further_back_scores_lower(self, mm):
        near = mm._chapter_proximity_score("chapter_00090", 100)
        far = mm._chapter_proximity_score("chapter_00010", 100)
        assert near > far > 0.0

    def test_future_chapter_is_distant_too(self, mm):
        """章距是绝对距离：锚点之后的章同样按相隔章数衰减（重写早期章时不冤枉）。"""
        assert mm._chapter_proximity_score("chapter_00130", 100) == pytest.approx(0.5)
        assert mm._chapter_proximity_score("chapter_00101", 100) == mm._chapter_proximity_score("chapter_00099", 100)

    def test_non_chapter_doc_is_neutral(self, mm):
        assert mm._chapter_proximity_score("chunk_abc", 100) == 0.5
        assert mm._chapter_proximity_score("", 100) == 0.5

    def test_non_string_doc_id_is_neutral(self, mm):
        assert mm._chapter_proximity_score(None, 100) == 0.5
        assert mm._chapter_proximity_score(123, 100) == 0.5

    def test_unknown_anchor_is_neutral(self, mm):
        assert mm._chapter_proximity_score("chapter_00005", 0) == 0.5

    def test_latest_chapter_picks_max_numeric_key(self, mm):
        mm._scores = {
            "chapter_00001": {},
            "chapter_00012": {},
            "ch_3": {},
            "chunk_x": {},
            "volume_001": {},
        }
        assert mm._latest_chapter_number() == 12

    def test_latest_chapter_zero_when_no_scores(self, mm):
        assert mm._latest_chapter_number() == 0

    def test_resolve_anchor_prefers_explicit_chapter(self, mm):
        mm._scores = {"chapter_00099": {}}
        assert mm._resolve_anchor_chapter(5) == 5

    @pytest.mark.parametrize("bad", [0, -3, None, True, "7", 7.0])
    def test_resolve_anchor_falls_back_to_scores(self, mm, bad):
        mm._scores = {"chapter_00099": {}}
        assert mm._resolve_anchor_chapter(bad) == 99

    def test_resolve_anchor_zero_when_nothing_known(self, mm):
        assert mm._resolve_anchor_chapter(None) == 0

    def test_anchor_changes_ranking_in_relevance(self, mm):
        old = _chunk("晴天", id="chapter_00010")
        new = _chunk("晴天", id="chapter_00050")
        assert mm._calculate_relevance(new, {"雨夜"}, 50) > mm._calculate_relevance(old, {"雨夜"}, 50)
        # 锚点未知 ⇒ 两章章节因子同为中性值，分数打平
        assert mm._calculate_relevance(new, {"雨夜"}) == mm._calculate_relevance(old, {"雨夜"})

    def test_chapter_factor_contribution_matches_weight(self, mm):
        known = mm._calculate_relevance(_chunk("晴天", id="chapter_00030"), {"雨夜"}, 30)
        unknown = mm._calculate_relevance(_chunk("晴天", id="chunk_x"), {"雨夜"}, 30)
        expected = MemoryManager.RELEVANCE_WEIGHTS["chapter"] * 0.5
        assert known - unknown == pytest.approx(expected, abs=1e-3)


class TestReferenceSaturation:
    def test_half_saturation_at_five_refs(self, mm):
        mm._scores["doc_hot"] = {"references": 5}
        hot = mm._calculate_relevance({"id": "doc_hot", "content": "晴天", "importance": 5}, {"雨夜"})
        cold = mm._calculate_relevance({"id": "doc_cold", "content": "晴天", "importance": 5}, {"雨夜"})
        assert hot - cold == pytest.approx(MemoryManager.RELEVANCE_WEIGHTS["ref"] * 0.5, abs=1e-3)

    def test_refs_are_monotonic_and_never_saturate_at_ten(self, mm):
        scores = []
        for refs in (0, 5, 10, 100):
            mm._scores["doc"] = {"references": refs}
            scores.append(mm._calculate_relevance({"id": "doc", "content": "晴天", "importance": 5}, {"雨夜"}))
        assert scores == sorted(scores)
        assert len(set(scores)) == len(scores)
        assert scores[-1] > scores[2], "第 10 次引用之后应仍有区分度（旧实现 min(refs/10,1) 已封顶）"
        assert all(0.0 <= s <= 1.0 for s in scores)

    def test_non_mapping_score_entry_tolerated(self, mm):
        mm._scores["doc_bad"] = "坏数据"
        bad = mm._calculate_relevance({"id": "doc_bad", "content": "晴天", "importance": 5}, {"雨夜"})
        ok = mm._calculate_relevance({"id": "doc_ok", "content": "晴天", "importance": 5}, {"雨夜"})
        assert bad == ok

    def test_negative_refs_treated_as_zero(self, mm):
        mm._scores["doc_neg"] = {"references": -3}
        neg = mm._calculate_relevance({"id": "doc_neg", "content": "晴天", "importance": 5}, {"雨夜"})
        zero = mm._calculate_relevance({"id": "doc_zero", "content": "晴天", "importance": 5}, {"雨夜"})
        assert neg == zero


class TestImportanceAndFreshness:
    def test_importance_high_beats_low(self, mm):
        high = mm._calculate_relevance(_chunk("晴天", importance=10), {"雨夜"})
        low = mm._calculate_relevance(_chunk("晴天", importance=0), {"雨夜"})
        assert high - low == pytest.approx(MemoryManager.RELEVANCE_WEIGHTS["importance"], abs=1e-3)

    def test_invalid_importance_falls_back_to_default(self, mm):
        base = mm._calculate_relevance(_chunk("晴天"), {"雨夜"})
        for bad in ("极高", None, True, float("nan")):
            assert mm._calculate_relevance(_chunk("晴天", importance=bad), {"雨夜"}) == base

    def test_importance_above_ten_is_clamped(self, mm):
        assert mm._calculate_relevance(_chunk("晴天", importance=99), {"雨夜"}) == mm._calculate_relevance(
            _chunk("晴天", importance=10), {"雨夜"}
        )

    def test_future_timestamp_is_clamped_to_one(self, mm):
        future = (datetime.now() + timedelta(days=5)).isoformat()
        assert mm._calc_freshness(future) == 1.0

    def test_non_string_timestamp_returns_neutral(self, mm):
        assert mm._calc_freshness(123) == 0.5
        assert mm._calc_freshness(None) == 0.5

    def test_freshness_factor_contribution_matches_weight(self, mm):
        recent = mm._calculate_relevance(_chunk("晴天", created_at=datetime.now().isoformat()), {"雨夜"})
        old_at = (datetime.now() - timedelta(days=30)).isoformat()
        old = mm._calculate_relevance(_chunk("晴天", created_at=old_at), {"雨夜"})
        expected = MemoryManager.RELEVANCE_WEIGHTS["freshness"] * (1 - 2 ** (-30 / 7))
        assert recent - old == pytest.approx(expected, abs=1e-3)

    def test_non_string_content_tolerated(self, mm):
        bad = mm._calculate_relevance({"content": None, "importance": 5}, {"雨夜"})
        empty = mm._calculate_relevance({"content": "", "importance": 5}, {"雨夜"})
        assert bad == empty

    def test_non_string_doc_id_tolerated(self, mm):
        score = mm._calculate_relevance({"id": 123, "content": "晴天", "importance": 5}, {"雨夜"})
        plain = mm._calculate_relevance(_chunk("晴天"), {"雨夜"})
        assert score == plain


class TestRetrieveRelevantRanking:
    """端到端：真正走 `retrieve_relevant` / `_fallback_search` 的排序。"""

    def _seed(self, tmp_path):
        mm = MemoryManager(tmp_path)
        mm.save_chapter_summary(5, "林风在雨夜带着断剑离开故乡。")
        mm.save_chapter_summary(55, "林风在雨夜带着断剑回到故乡。")
        return mm

    def test_recent_chapter_outranks_old_chapter(self, tmp_path):
        mm = self._seed(tmp_path)
        results = mm.retrieve_relevant("断剑", top_k=2, current_chapter=60)
        assert [item["id"] for item in results] == ["chapter_00055", "chapter_00005"]
        assert all(0.0 < item["relevance"] <= 1.0 for item in results)

    def test_anchor_inferred_from_scores_when_not_given(self, tmp_path):
        mm = self._seed(tmp_path)
        assert mm._latest_chapter_number() == 55
        results = mm.retrieve_relevant("断剑", top_k=2)
        assert [item["id"] for item in results] == ["chapter_00055", "chapter_00005"]

    def test_explicit_current_chapter_overrides_inferred_anchor(self, tmp_path):
        mm = self._seed(tmp_path)
        results = mm.retrieve_relevant("断剑", top_k=2, current_chapter=5)
        assert [item["id"] for item in results] == ["chapter_00005", "chapter_00055"]

    def test_invalid_current_chapter_falls_back_to_inference(self, tmp_path):
        mm = self._seed(tmp_path)
        results = mm.retrieve_relevant("断剑", top_k=2, current_chapter=0)
        assert results[0]["id"] == "chapter_00055"

    def _seed_files(self, tmp_path):
        mm = MemoryManager(tmp_path)
        (mm.chapters_dir / "chapter_00001.txt").write_text("林风在雨夜带着断剑离开故乡。", encoding="utf-8")
        (mm.chapters_dir / "chapter_00020.txt").write_text("苏雪在雨夜带着断剑回到故乡。", encoding="utf-8")
        return mm

    def test_fallback_search_uses_anchor(self, tmp_path):
        mm = self._seed_files(tmp_path)
        results = mm._fallback_search({"断剑"}, top_k=5, current_chapter=20)
        assert [item["id"] for item in results] == ["chapter_00020", "chapter_00001"]
        assert results[0]["relevance"] > results[1]["relevance"]

    def test_fallback_without_anchor_treats_chapters_equally(self, tmp_path):
        mm = self._seed_files(tmp_path)
        results = mm._fallback_search({"断剑"}, top_k=5)
        assert len(results) == 2
        assert results[0]["relevance"] == results[1]["relevance"]

    def test_retrieve_relevant_degrades_to_fallback_with_anchor(self, tmp_path):
        mm = self._seed_files(tmp_path)
        results = mm.retrieve_relevant("断剑", top_k=2)
        assert len(results) == 2
        assert {item["id"] for item in results} == {"chapter_00001", "chapter_00020"}
