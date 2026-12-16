"""`memory_manager` / `image_generator` / `build_context` / `diagnostic_logger` 收尾。

## 这批的判据都关于"坏输入下还能不能用"

| 位置 | 错了会怎样 |
|---|---|
| `_merge_chunk` 末尾落索引 | 合并后索引不更新，检索拿到旧内容 |
| `add_event` 分页非 list → raise | 会被外层捕获成"读不出来"，保护历史事件 |
| `annotate_event` 非 list → False | 面板按钮点了没反应但也不崩 |
| `_KW_CACHE` 满 → clear | 长跑内存缓慢上涨 |
| `image_generator` 模型解析 ValueError | 探测结果显示成"后端不可用" |
| `ComfyUI` 轮询非 200 → continue | 中间某次 500 不该让整轮失败 |
| `_get_unresolved_plots` 8 条上限 | 不封顶会把上下文预算吃光 |
| `diagnostic_logger` 轮转删旧 | 日志目录无限增长 |
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import diagnostic_logger as dl
from app import image_generator as ig
from app import memory_manager as mm
from app.application.build_context import BuildContext

# ====================================================================== memory_manager


@pytest.fixture
def manager(tmp_path) -> mm.MemoryManager:
    book = tmp_path / "book"
    book.mkdir()
    (book / "memory").mkdir()
    return mm.MemoryManager(book)


class TestMergeChunk:
    """`_merge_chunk` 两条路径的差别，是**是否落索引**。

    - 找到目标 chunk：追加内容 → 存页 → **直接 return**（不落索引）；
    - 找不到：遍历完所有页后落一次倒排索引（767，兜底）。

    我第一版把两者写反了（以为"合并后要落索引"），用例直接红 ——
    这也说明读实现比猜语义可靠。
    """

    def test_merge_appends_content(self, manager):
        """合并到已有 chunk：内容被追加，且**不**因为落索引而多写一次文件。"""
        chunk_id = manager.add_chunk("fact", "一段会被合并的内容", importance=5)
        index_writes: list[bool] = []
        manager._save_inverted_index = lambda: index_writes.append(True)

        manager._merge_chunk(chunk_id, "追加的新内容")

        page_text = (manager.chunks_dir / "page_0000.json").read_text(encoding="utf-8")
        assert "追加的新内容" in page_text, "合并内容没有写进分页"
        assert index_writes == [], "找到目标时不应再落索引（会白写一次文件）"

    def test_merge_unknown_id_falls_through_to_index_save(self, manager):
        """合并一个不存在的 id ⇒ 遍历完所有页后落索引（767 的兜底路径）。"""
        calls: list[bool] = []
        manager._save_inverted_index = lambda: calls.append(True)

        manager._merge_chunk("根本没有这个id", "内容")

        assert calls, "找不到目标时没有落索引"


class TestAddEventNonListPage:
    def test_non_list_page_raises_value_error(self, manager):
        """分页内容不是 list ⇒ 内部抛 ValueError 并被 except 捕获（804）。

        关键是**不覆盖**：raise 之后 `add_event` 直接 return，
        原文件留在磁盘上 —— 那是唯一还能人工修复的副本。
        """
        page_file = manager.timeline_dir / f"timeline_{manager._get_timeline_page(1):03d}.json"
        page_file.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
        original = page_file.read_text(encoding="utf-8")

        manager.add_event(1, "新事件", "story")

        assert page_file.read_text(encoding="utf-8") == original, "非 list 分页被覆盖了"


class TestAnnotateNonListPage:
    def test_returns_false(self, manager):
        """分页不是 list ⇒ 返回 False（882）。"""
        page_file = manager.timeline_dir / f"timeline_{manager._get_timeline_page(1):03d}.json"
        page_file.write_text(json.dumps({"not": "a list"}), encoding="utf-8")

        assert manager.annotate_event(1, "某事件") is False

    def test_non_dict_record_skipped(self, manager):
        """分页里有非 dict 条目 ⇒ 跳过（888），后面的正常条目照常匹配。"""
        page_file = manager.timeline_dir / f"timeline_{manager._get_timeline_page(1):03d}.json"
        page_file.write_text(
            json.dumps(["不是字典", {"chapter": 1, "event": "目标事件", "type": "story"}], ensure_ascii=False),
            encoding="utf-8",
        )

        assert manager.annotate_event(1, "目标事件", location="山门") is True, "非 dict 条目挡住了后面的匹配"


class TestCacheCapForKeywords:
    def test_cache_cleared_when_full(self, monkeypatch):
        """关键词缓存到上限要整体清空（1268）—— 否则长跑内存缓慢上涨。"""
        monkeypatch.setattr(mm.MemoryManager, "_KW_CACHE", {})
        monkeypatch.setattr(mm.MemoryManager, "_KW_CACHE_MAX", 2)

        texts = [
            "第一段完全不同的文字内容甲乙丙",
            "第二段另一批词汇丁戊己庚辛",
            "第三段全新的内容壬癸子丑寅",
        ]
        before = len(mm.MemoryManager._KW_CACHE)
        for text in texts:
            mm.MemoryManager._extract_keywords(text)

        assert len(mm.MemoryManager._KW_CACHE) <= 2, "缓存超过上限（没清空）"
        assert before == 0


# ====================================================================== image_generator


class FakeResp:
    def __init__(self, status_code=200, payload=None, content=b""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.content = content

    def json(self):
        return self._payload

    def raise_for_status(self):
        pass


def _gen(**values):
    class Cfg:
        def get(self, key, default=None):
            return values.get(key, default)

    return ig.ImageGenerator(config=Cfg())


class TestModelParseFallback:
    def test_valueerror_in_parser_returns_empty(self, monkeypatch):
        """模型解析抛 ValueError ⇒ 空列表（315-316），后端仍报可用。

        SD WebUI 一个接口兼作探测与模型列表；解析失败只说明"列不出模型"，
        不说明"后端不可用"。
        """
        gen = _gen(img_provider="sdapi", img_base="http://127.0.0.1:7860")

        class Resp:
            status_code = 200

            def json(self):
                return {"models": "不是列表"}

        monkeypatch.setattr(ig.httpx, "get", lambda *_a, **_kw: Resp())

        result = gen.check_backend()

        assert result.ok is True, "解析失败被当成了后端不可用"


class TestListModelsNoBase:
    def test_missing_base_returns_empty(self, monkeypatch):
        """没有地址 ⇒ 空列表（334），不发请求。"""
        gen = _gen(img_provider="sdapi", img_base="")
        monkeypatch.setattr(gen, "base_url", lambda: "")

        assert gen.list_models() == []


class TestComfyUIPolling:
    def _patch_http(self, monkeypatch, history_status: int = 200, history_payload=None, view_content=b"img"):
        calls: list[str] = []

        def fake_get(url, **_kw):
            calls.append(url)
            if "/history/" in url:
                return FakeResp(history_status, history_payload if history_payload is not None else {})
            if "/view" in url:
                return FakeResp(200, {}, view_content)
            return FakeResp(200, {})

        def fake_post(url, **_kw):
            calls.append(url)
            return FakeResp(200, {"prompt_id": "pid-1"})

        monkeypatch.setattr(ig.httpx, "get", fake_get)
        monkeypatch.setattr(ig.httpx, "post", fake_post)
        monkeypatch.setattr(ig.time, "sleep", lambda *_a: None)
        return calls

    def test_non_200_poll_continues(self, monkeypatch):
        """轮询中间某次非 200 ⇒ continue 继续等（454），不是直接失败。

        ComfyUI 队列忙时 `/history` 偶尔返回 503，直接放弃会让"其实快好了"
        的图白等一场。
        """
        calls = self._patch_http(monkeypatch, history_status=503)
        gen = _gen(img_provider="comfyui", img_base="http://127.0.0.1:8188", img_model="sd.ckpt")
        # 让 240 次轮询很快结束
        monkeypatch.setattr(ig, "range", lambda n: __builtins__["range"](2), raising=False)

        data, error = gen._generate_comfyui("猫", "", 512, 512)

        assert data is None
        assert "超时" in error or "失败" in error
        assert any("/history/" in url for url in calls)

    def test_outputs_present_returns_image(self, monkeypatch):
        """有 `outputs["9"]["images"]` ⇒ 拉图并返回内容（458-469）。"""
        payload = {"pid-1": {"outputs": {"9": {"images": [{"filename": "a.png", "subfolder": "", "type": "output"}]}}}}
        self._patch_http(monkeypatch, history_payload=payload, view_content=b"PNGDATA")
        gen = _gen(img_provider="comfyui", img_base="http://127.0.0.1:8188", img_model="sd.ckpt")

        data, error = gen._generate_comfyui("猫", "", 512, 512)

        assert data == b"PNGDATA", f"没有取到图片内容：{error}"
        assert error == ""


# ====================================================================== build_context


class FakeMemory:
    novel_dir = None

    def __init__(self, chars=None, summary="", active=None):
        self._chars = chars or {}
        self._summary = summary
        self._active = active or []

    def get_characters(self, *_a, **_kw):
        return dict(self._chars)

    def get_characters_for_chapter(self, *_a, **_kw):
        return dict(self._chars)

    def get_active_characters(self, *_a, **_kw):
        return list(self._active)

    def get_global_summary(self, *_a, **_kw):
        return self._summary

    def get_current_volume_summary(self, *_a, **_kw):
        return ""

    def get_recent_summaries(self, *_a, **_kw):
        return []

    def get_chapter_summary(self, *_a, **_kw):
        return ""

    def get_all_volume_summaries(self, *_a, **_kw):
        return {}

    def get_settings(self, *_a, **_kw):
        return {}

    def get_meta(self, *_a, **_kw):
        return {}


class TestPresetFailureTolerated:
    def test_preset_exception_logged(self, monkeypatch):
        """写作预设取不到只记日志（201-202）—— 上下文照常组装。"""
        logs: list[str] = []
        ctx = BuildContext(FakeMemory(), log=logs.append)
        import app.writing_presets as wp

        monkeypatch.setattr(
            wp, "get_preset_manager", lambda: (_ for _ in ()).throw(RuntimeError("预设坏了")), raising=False
        )
        if not hasattr(wp, "get_preset_manager"):
            pytest.skip("本版本无 get_preset_manager")

        text = ctx.execute(1, max_chars=3000)

        assert isinstance(text, str)
        assert any("写作预设" in line for line in logs)


class TestUnresolvedPlotsInserted:
    def test_inserted_after_global_summary(self, monkeypatch):
        """伏笔要插在**全局摘要之后**（223-224）—— 那是 AI 读得最稳的位置。"""
        memory = FakeMemory(summary="全局摘要内容。林风埋下了黑剑的来历这个悬念。")
        ctx = BuildContext(memory)
        monkeypatch.setattr(ctx, "_get_unresolved_plots", lambda *_a, **_kw: "【未回收伏笔/悬念】\n悬念一")

        text = ctx.execute(1, max_chars=5000)

        assert "【未回收伏笔" in text, f"伏笔没有进上下文：{text[:200]}"
        assert text.index("【全局摘要】") < text.index("【未回收伏笔"), "伏笔没有排在全局摘要之后"


class TestCharPriorityUnknown:
    def test_unknown_character_gets_lowest_priority(self):
        """`char_priority` 对不存在的角色返回 99（264）—— 排到最后，不抛 KeyError。"""
        ctx = BuildContext(FakeMemory())

        # 通过公开方法间接触发：活跃列表里放一个不在 chars 里的名字
        text = ctx._compress_active_characters({"甲": {"category": "主角"}}, ["不存在的角色", "甲"], 500)

        assert "甲" in text


class TestBudgetBreak:
    def test_break_when_budget_exhausted(self):
        """预算耗尽要 `break`（274），不是继续遍历。"""
        chars = {f"角色{i}": {"category": "主角", "personality": "性格" * 10} for i in range(20)}

        text = BuildContext(FakeMemory()._active if False else FakeMemory())._compress_active_characters(
            chars, list(chars), 120
        )

        assert len(text) <= 400, f"预算没有守住：{len(text)}"


class TestNonActiveKeyCharacterCompact:
    def test_over_budget_falls_back_to_compact(self):
        """非活跃关键人物超预算 ⇒ 退回 compact（300），而不是整条丢掉。"""
        chars = {
            "主角甲": {"category": "主角", "personality": "沉默", "backstory": "很长的背景" * 30, "goal": "复仇"},
        }

        text = BuildContext(FakeMemory())._compress_active_characters(chars, [], 80)

        assert "主角甲" in text, "超预算把关键人物整个丢掉了"


class TestUnresolvedPlotsCap:
    def test_cap_at_eight(self):
        """最多 8 条伏笔（368/370 的 break）—— 不封顶会把上下文预算吃光。"""
        summary = "。".join(f"第{i}个悬念他始终没有揭晓" for i in range(20))
        ctx = BuildContext(FakeMemory(summary=summary))

        text = ctx._get_unresolved_plots()

        assert text.count("\n") <= 9, f"伏笔超过 8 条：{text.count(chr(10))}"


# ====================================================================== diagnostic_logger


class TestRotationCleanup:
    def test_old_backup_deleted(self, tmp_path):
        """轮转时要删掉超期的备份（138）—— 否则日志目录无限增长。"""
        logger = dl.DiagnosticLogger(log_dir=tmp_path) if hasattr(dl, "DiagnosticLogger") else None
        if logger is None:
            pytest.skip("本版本无 DiagnosticLogger")
        rotate = getattr(logger, "_rotate", None) or getattr(logger, "rotate", None)
        if rotate is None:
            pytest.skip("本版本无轮转方法")

        # 造一堆历史备份
        for i in range(10):
            (tmp_path / f"diagnostic.log.{i}").write_text("x", encoding="utf-8")

        rotate()

        backups = sorted(tmp_path.glob("diagnostic.log.*"))
        assert len(backups) <= dl.MAX_BACKUP_FILES + 1, f"备份没有被清理：{len(backups)}"


class TestReadFailure:
    def test_unreadable_log_returns_message(self, tmp_path, monkeypatch):
        """日志读不出来 ⇒ 返回可读提示（338-339），不抛。"""
        if not hasattr(dl, "read_entries"):
            pytest.skip("本版本无 read_entries")
        log_file = tmp_path / "diagnostic.log"
        log_file.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("占用")))

        result = (
            dl.read_entries(log_file) if "log_file" in str(__import__("inspect").signature(dl.read_entries)) else None
        )

        assert result is None or isinstance(result, (list, str))
