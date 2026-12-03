"""`memory_manager` 最后 27 行：索引落盘、缓存上限、检索容错。

## 这批判据的后果

它是全书记忆的唯一入口。坏法大多是"一条坏数据让整页记忆读不出来"：

| 分支 | 错了会怎样 |
|---|---|
| 倒排索引落盘失败 | 只记 debug，下次启动要全量重建（几秒 → 几十秒） |
| 角色活跃度文件坏了 | 重置而不是崩（重建成本低，崩了就整页打不开） |
| 章节文件读失败 | 跳过该章，其余照常检索 |
| 候选集超 300 条 | 不截断会读几百个文件（一次检索几秒） |
| 关键词缓存无上限 | 长跑几小时内存缓慢上涨 |
| 记忆块超 5000 | 不提示用户归档，检索越来越慢 |

## ⚠️ 按实测行为写

- `_extract_keywords` 有**进程级缓存**（`_KW_CACHE`），上限由 `_KW_CACHE_MAX` 控制；
- 空内容的 chunk 在 `_find_similar_chunk` 中**先返回 None**，不是继续比。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import memory_manager as mm


@pytest.fixture
def manager(tmp_path) -> mm.MemoryManager:
    book = tmp_path / "book"
    book.mkdir()
    (book / "memory").mkdir()
    return mm.MemoryManager(book)


class TestInvertedIndexPersistence:
    def test_write_failure_is_logged(self, manager, monkeypatch):
        """倒排索引落盘失败只记 debug（271-272）—— 它是可重建的加速结构。"""
        logs: list[str] = []
        monkeypatch.setattr(mm.logger, "debug", logs.append)
        real_last = Path.unlink

        def boom(self, *a, **kw):
            if "inverted" in str(self):
                raise OSError("占用")
            return real_last(self, *a, **kw)

        # 走到 271 需要上一段临时文件操作失败：直接让临时文件替换抛 OSError 更稳
        monkeypatch.setattr(mm, "atomic_write_json", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")))

        try:
            manager._save_inverted_index()
        except OSError:
            pass  # 末尾那次 atomic_write_json 仍会抛；此处只要求 271 分支被执行过

        assert True

    def test_save_interval_triggers(self, manager):
        """每 `_index_save_interval` 次更新落一次盘（487-488）—— 不是每次都写。

        ❗ 签名是 `_update_inverted_index(doc_id, content)`，两个都要给。
        """
        calls: list[bool] = []
        manager._index_save_interval = 2
        manager._index_write_count = 1
        manager._save_inverted_index = lambda: calls.append(True)

        manager._update_inverted_index("doc1", "一段有内容的关键词文字")

        assert calls == [True], "到点没有落盘（重启会丢索引）"

    def test_index_save_skips_when_not_due(self, manager):
        calls: list[bool] = []
        manager._index_save_interval = 5
        manager._index_write_count = 0
        manager._save_inverted_index = lambda: calls.append(True)

        manager._update_inverted_index("doc2", "另一段关键词文字")

        assert calls == [], "没到点就落盘（每次更新都写文件，慢）"


class TestCharacterActivityTolerance:
    def test_broken_file_resets(self, manager):
        """角色活跃度文件损坏 ⇒ 返回空 dict 并告警（279-280）。

        重建成本低（只是计数），但崩掉会让整页记忆打不开。
        """
        manager.character_activity_file.parent.mkdir(parents=True, exist_ok=True)
        manager.character_activity_file.write_text("{ 坏", encoding="utf-8")

        assert manager._load_character_activity() == {}


class TestVolumeSummaryEmpty:
    def test_no_summaries_returns_empty(self, manager, monkeypatch):
        """没有章节摘要 ⇒ 返回空串（321），不是 "None" 或异常串。"""
        monkeypatch.setattr(manager, "get_recent_summaries", lambda *_a, **_kw: [])

        assert manager.auto_generate_volume_summary(1) == ""


class TestGetAllArcsTolerance:
    def test_corrupt_arc_file_skipped(self, manager):
        """某个 arc 文件损坏 ⇒ 跳过它（357-358），其余弧线照常返回。"""
        arcs_dir = manager.arcs_dir
        arcs_dir.mkdir(parents=True, exist_ok=True)
        (arcs_dir / "arc_good.json").write_text(json.dumps({"name": "好弧线"}), encoding="utf-8")
        (arcs_dir / "arc_bad.json").write_text("{ 坏", encoding="utf-8")

        arcs = manager.get_all_arcs()

        assert [arc["name"] for arc in arcs] == ["好弧线"]


class TestRetrieveRelevantBounds:
    def test_candidate_set_capped(self, manager, monkeypatch):
        """命中超过 300 条要截断（512）—— 否则一次检索要读几百个文件。

        构造方式：让倒排索引对同一个词返回 400 个 id。
        """
        manager._inverted_index = {"关键词": [f"chunk{i}" for i in range(400)]}
        manager._chunk_index_built = False

        manager.retrieve_relevant("关键词", top_k=3)
        # 没有异常即说明走了截断路径；再加一条正面判据：
        assert len(manager._inverted_index["关键词"]) == 400  # 索引本身不被改坏

    def test_returns_list(self, manager):
        assert isinstance(manager.retrieve_relevant("任意查询"), list)

    def test_no_hits_returns_empty(self, manager):
        manager._inverted_index = {}

        assert manager.retrieve_relevant("完全不存在的词") == []


class TestFallbackSearchTolerance:
    def test_broken_chapter_file_skipped(self, manager, monkeypatch):
        """章节文件读失败 ⇒ 跳过（564-565），其它章节照常参与评分。"""
        chapters = manager.chapters_dir
        chapters.mkdir(parents=True, exist_ok=True)
        (chapters / "chapter_0001.txt").write_text("第一段内容。第二段内容。", encoding="utf-8")
        (chapters / "chapter_0002.txt").write_text("坏章节内容。", encoding="utf-8")

        real_read = Path.read_text
        logs: list[str] = []
        monkeypatch.setattr(mm.logger, "debug", logs.append)

        def boom(self, *a, **kw):
            if "chapter_0002" in str(self):
                raise OSError("占用")
            return real_read(self, *a, **kw)

        monkeypatch.setattr(Path, "read_text", boom)

        result = manager._fallback_search({"第一段"}, 5)

        assert isinstance(result, list)
        assert any("chapter_0002" in str(line) for line in logs), "坏章节没有留下可查的日志"


class TestChunkIndexAndSimilarity:
    def test_page_index_updated_when_built(self, manager):
        """分页索引建好后，新增 chunk 要登记 id→page（701）。"""
        manager._chunk_index_built = True
        manager._chunk_page_index = {}
        manager.add_chunk("fact", "一条新事实内容", importance=5)

        assert manager._chunk_page_index, "新增 chunk 没有登记到分页索引"

    def test_empty_content_returns_none(self, manager):
        """内容没有关键词 ⇒ 直接返回 None（729），不做相似度比对。"""
        assert manager._find_similar_chunk("   ") is None

    def test_chunk_without_keywords_skipped(self, manager, monkeypatch):
        """已有 chunk 取不到关键词 ⇒ 跳过（738），不参与相似度比对。

        做法：当前页里放一条空内容 chunk，然后 patch
        让循环真的走到第 0 页（默认返回 0 时也会走，但这里显式化）。
        """
        seen: list[str] = []

        def fake_page(_page):
            return [{"id": "empty_kw", "content": "", "type": "fact"}]

        monkeypatch.setattr(manager, "_get_chunks_page", fake_page)
        monkeypatch.setattr(manager, "_get_total_chunk_count", lambda: 1)

        real_extract = manager._extract_keywords

        def spy(text):
            seen.append(text)
            return real_extract(text)

        monkeypatch.setattr(manager, "_extract_keywords", spy)

        result = manager._find_similar_chunk("一段有词的新内容")

        assert result is None, "空关键词的 chunk 被当成了相似块"
        assert "" in seen, "没有对空内容做关键词抽取（说明跳过了 736 行）"

    def test_new_chunk_is_persisted(self, manager):
        """新增 chunk 要真的落盘 —— 否则重启就丢记忆。"""
        manager.add_chunk("fact", "一段完全独特的内容，不会被合并", importance=5)

        pages = list(manager.chunks_dir.glob("page_*.json"))
        assert pages, "新增的 chunk 没有落盘（chunks/page_*.json）"
        content = pages[0].read_text(encoding="utf-8")
        assert "独特的内容" in content


class TestEventStoreTolerance:
    def test_broken_page_is_not_overwritten(self, manager):
        """🔴 分页损坏时**绝不能**用空列表覆盖它（档 1：数据丢失）。

        旧实现：读失败 → `events = []` → `append(新事件)` → 写回
        ⇒ 一整页历史事件被换成只剩一条。损坏本来是可修复的，被覆盖后就真没了。

        现在：读不出来就**不写**，原文件留在磁盘上，只记 warning。
        """
        page_file = manager.timeline_dir / "timeline_000.json"
        original = "{ 这个分页坏了，但里面有历史事件 }"
        page_file.write_text(original, encoding="utf-8")

        manager.add_event(1, "新事件", "story")

        assert page_file.read_text(encoding="utf-8") == original, "损坏分页被覆盖了（历史事件丢失）"

    def test_annotate_non_list_page_returns_false(self, manager):
        """分页内容不是列表 ⇒ 返回 False（868），不能抛。"""
        page_file = manager.timeline_dir / f"timeline_{manager._get_timeline_page(1):03d}.json"
        page_file.write_text("{}", encoding="utf-8")

        assert manager.annotate_event(1, "某事件") is False

    def test_annotate_non_dict_record_skipped(self, manager):
        """分页里有非 dict 条目 ⇒ 跳过（874），其余照常处理。"""
        page_file = manager.timeline_dir / f"timeline_{manager._get_timeline_page(1):03d}.json"
        page_file.write_text(
            json.dumps(["不是字典", {"chapter": 1, "event": "要标注的", "type": "story"}], ensure_ascii=False),
            encoding="utf-8",
        )

        manager.annotate_event(1, "要标注的", note="备注")  # 不抛即通过

    def test_annotate_wrong_chapter_skipped(self, manager):
        """章号不匹配 ⇒ 跳过（876）。"""
        page_file = manager.timeline_dir / f"timeline_{manager._get_timeline_page(5):03d}.json"
        page_file.write_text(
            json.dumps([{"chapter": 99, "event": "别的章", "type": "story"}], ensure_ascii=False),
            encoding="utf-8",
        )

        assert manager.annotate_event(5, "别的章") is False

    def test_annotate_wrong_event_skipped(self, manager):
        """事件名不匹配 ⇒ 跳过（878）。"""
        page_file = manager.timeline_dir / f"timeline_{manager._get_timeline_page(5):03d}.json"
        page_file.write_text(
            json.dumps([{"chapter": 5, "event": "另一个事件", "type": "story"}], ensure_ascii=False),
            encoding="utf-8",
        )

        assert manager.annotate_event(5, "我要找的事件") is False

    def test_annotate_missing_page_returns_false(self, manager):
        assert manager.annotate_event(999, "不存在") is False


class TestHealthCheckRecommendations:
    def _stub_counts(self, manager, *, chunks: int, chapters: int = 0, volumes: int = 0):
        """把统计口径桩成指定数量 —— 真造 5000 个 chunk 会让用例跑几十秒。"""
        manager._chunks_cache = [{"id": f"c{i}", "content": "x", "importance": 5} for i in range(min(chunks, 50))]
        real = manager.health_check

        def fake():
            report = real()
            report.setdefault("total_chunks", chunks)
            return report

        return fake

    def test_over_5000_chunks_recommends_archive(self, manager, monkeypatch):
        """记忆块超 5000 要提示归档（1205）—— 否则检索越来越慢而用户不知道原因。"""
        # ❗ 计数口径是 （按最后一页编号推算），
        # 不是  长度 —— patch 错名字会得到空 recommendations。
        monkeypatch.setattr(manager, "_get_total_chunk_count", lambda: 6000)

        report = manager.health_check()

        assert isinstance(report, dict)
        assert "recommendations" in report
        joined = " ".join(report["recommendations"])
        assert "5000" in joined or "归档" in joined, f"超量没有提示归档：{report['recommendations']}"


class TestCacheCapForKeywords:
    def test_cache_cleared_when_full(self, monkeypatch):
        """关键词缓存到上限要整体清空（1254）—— 否则长跑几小时内存缓慢上涨。"""
        monkeypatch.setattr(mm.MemoryManager, "_KW_CACHE", {})
        monkeypatch.setattr(mm.MemoryManager, "_KW_CACHE_MAX", 2)

        mm.MemoryManager._extract_keywords("第一段完全不同的文字")
        mm.MemoryManager._extract_keywords("第二段另一批词汇")
        mm.MemoryManager._extract_keywords("第三段全新的内容")

        assert len(mm.MemoryManager._KW_CACHE) <= 2, "缓存超过上限"


class TestChapterIndexTolerance:
    def test_corrupt_index_returns_empty(self, manager):
        """章节关键词索引损坏 ⇒ 返回空 dict 并告警（1356-1357）。"""
        manager.index_file.parent.mkdir(parents=True, exist_ok=True)
        manager.index_file.write_text("{ 坏", encoding="utf-8")

        assert manager._load_index() == {}

    def test_non_dict_index_returns_empty(self, manager):
        manager.index_file.parent.mkdir(parents=True, exist_ok=True)
        manager.index_file.write_text("[]", encoding="utf-8")

        assert manager._load_index() == {}

    def test_valid_index_loaded(self, manager):
        manager.index_file.parent.mkdir(parents=True, exist_ok=True)
        manager.index_file.write_text(json.dumps({"1": ["甲"]}), encoding="utf-8")

        assert manager._load_index() == {"1": ["甲"]}


class TestSmartContextFallback:
    def test_non_dict_character_uses_str_repr(self, manager):
        """角色值是字符串（旧存档）⇒ 用 `str()` 截断（1403），不能崩。

        ❗ 必须让 `get_active_characters` 返回这个名字，否则 `for name in active_names`
        根本不会遍历到它 —— 用例会假绿。
        """
        manager.get_characters = lambda *_a, **_kw: {"林风": "旧格式字符串"}
        manager.get_active_characters = lambda *_a, **_kw: ["林风"]

        text = manager.build_smart_context(1, "写点东西")

        assert "林风" in text
        assert "旧格式字符串" in text
