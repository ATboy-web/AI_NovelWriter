"""2026-12-24 全面代码检查：本轮修复项的回归守卫。

每条用例都对应一个**真实缺陷**（业务逻辑 / 边界条件 / 异常处理），
不是风格偏好。修复说明见各用例 docstring 与对应源码注释。

| # | 位置 | 缺陷 |
|---|---|---|
| 1 | `image_generator.list_models` | 文本模型被当成生图模型返回（与"能力以真实为准"矛盾） |
| 2 | `image_generator.save_image` | 文件名未清洗：`../` 可写出 `images/` 之外 |
| 3 | `image_generator.check_backend` | custom 没填模型却报"已就绪"（生成时才失败） |
| 4 | `image_generator._generate_comfyui` | 图片下载不查状态码，404 错误页被当 PNG 落盘且判成功 |
| 5 | `image_generator._generate_comfyui` | 轮询中一次非 JSON 响应就误判整次生成失败 |
| 10 | `ai_client.chat_stream` | 不传 `thinking_enabled` 时默认**开**思考（与 `chat()` 相反） |
| 6 | `novel_store._lock_for` | 文件创建前后两次拿到不同的锁（并发读-改-写窗口重现） |
| 7 | `note_manager` | 笔记 JSON 损坏直接抛异常 → 面板打不开；写盘非原子 |
| 8 | `reading_manager` | 书签/历史损坏抛异常；导入缺 id 的条目 KeyError；写盘非原子 |
| 9 | `domain.prose.prose_lint` | 阈值配置被改成非数字时整份体检抛 ValueError |
| 11 | `application.save_chapter` | `words` 用 `len()` 与质量门禁字数口径不一致 |
"""

from __future__ import annotations

import json

from app import image_generator as ig
from app.ai_client import AIClient
from app.application.save_chapter import SaveChapter
from app.domain.prose import prose_lint
from app.note_manager import NoteManager
from app.novel_agent import NovelAgent
from app.novel_store import _lock_for
from app.reading_manager import ReadingManager
from app.text_stats import count_words


class _Cfg:
    """最小配置替身：只需要 get()（与 image_generator / ai_client 的读取方式一致）。"""

    def __init__(self, values=None):
        self._values = dict(values or {})

    def get(self, key, default=None):
        return self._values.get(key, default)


class _Resp:
    def __init__(self, status_code=200, payload=None, content=b"", json_error=False):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.content = content
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError("not json")
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class TestImageGeneratorAuditFixes:
    def test_list_models_hides_text_only_provider(self):
        """#1 deepseek 没有生图接口，不能把它的文本模型当成"可选生图模型"。"""
        gen = ig.ImageGenerator(
            _Cfg({"img_provider": "auto", "api_provider": "deepseek", "api_key": "sk-x", "model": "deepseek-v4-flash"})
        )
        assert gen.list_models() == []

        glm = ig.ImageGenerator(_Cfg({"img_provider": "auto", "api_provider": "glm", "api_key": "sk-glm-123456"}))
        assert glm.list_models() == ["glm-image"]

    def test_save_image_sanitizes_name(self, tmp_path):
        """#2 `name` 来自提示词文件名/调用方，必须被清洗，不能逃出 images/。"""
        gen = ig.ImageGenerator(_Cfg({"img_provider": "disabled"}))
        path = gen.save_image(b"png-bytes", tmp_path, "../../逃逸/名字")

        assert path.parent == tmp_path / "images"
        assert path.suffix == ".png"
        assert "/" not in path.name and "\\" not in path.name and ".." not in path.name
        assert path.read_bytes() == b"png-bytes"

    def test_check_backend_custom_without_model_is_not_ready(self):
        """#3 custom 服务商没填 img_model 时，检测不应报"已就绪"。"""
        gen = ig.ImageGenerator(
            _Cfg(
                {
                    "img_provider": "custom",
                    "img_api_base": "https://example.com/v1",
                    "img_api_key": "sk-12345678",
                    "api_provider": "deepseek",
                    "api_key": "sk-deepseek-123",
                    "model": "deepseek-v4-flash",
                }
            )
        )
        result = gen.check_backend()
        assert result.ok is False
        assert result.error == "missing_model"
        assert "模型" in result.message

    def test_comfyui_download_non_200_is_error_not_success(self, monkeypatch):
        """#4 `/view` 返回 404 时 body 是错误文本 —— 不能当 PNG 返回 `("content", "")`。"""
        calls = {"hist": 0}

        def fake_post(url, **kwargs):
            return _Resp(200, {"prompt_id": "p1"})

        def fake_get(url, **kwargs):
            if "/history/" in url:
                calls["hist"] += 1
                return _Resp(
                    200,
                    {"p1": {"outputs": {"9": {"images": [{"filename": "a.png", "subfolder": "", "type": "output"}]}}}},
                )
            return _Resp(404, content=b'{"error": "not found"}')

        monkeypatch.setattr(ig.time, "sleep", lambda *_a: None)
        monkeypatch.setattr(ig.httpx, "post", fake_post)
        monkeypatch.setattr(ig.httpx, "get", fake_get)

        gen = ig.ImageGenerator(
            _Cfg({"img_provider": "comfyui", "img_api_base": "http://127.0.0.1:8188", "img_model": "m"})
        )
        data, error = gen._generate_comfyui("猫", "", 512, 512)
        assert data is None
        assert "HTTP 404" in error

    def test_comfyui_polling_tolerates_one_non_json_history_response(self, monkeypatch):
        """#5 轮询中一次非 JSON（后端忙/重启）不能直接判整次失败，应继续下一轮。"""
        calls = {"hist": 0}

        def fake_post(url, **kwargs):
            return _Resp(200, {"prompt_id": "p1"})

        def fake_get(url, **kwargs):
            if "/history/" in url:
                calls["hist"] += 1
                if calls["hist"] == 1:
                    return _Resp(200, json_error=True)
                return _Resp(
                    200,
                    {"p1": {"outputs": {"9": {"images": [{"filename": "a.png", "subfolder": "", "type": "output"}]}}}},
                )
            return _Resp(200, content=b"PNGDATA")

        monkeypatch.setattr(ig.time, "sleep", lambda *_a: None)
        monkeypatch.setattr(ig.httpx, "post", fake_post)
        monkeypatch.setattr(ig.httpx, "get", fake_get)

        gen = ig.ImageGenerator(
            _Cfg({"img_provider": "comfyui", "img_api_base": "http://127.0.0.1:8188", "img_model": "m"})
        )
        data, error = gen._generate_comfyui("猫", "", 512, 512)
        assert data == b"PNGDATA" and error == ""
        assert calls["hist"] == 2


class TestChatStreamThinkingDefault:
    def _client(self, **extra):
        values = {
            "api_provider": "ollama",
            "api_key": "",
            "api_base": "http://localhost:11434",
            "model": "qwen2.5:14b",
        }
        values.update(extra)
        client = AIClient(_Cfg(values))
        captured = {}

        def fake_stream(adapter, spec, base, request, api_key, callback):
            captured["request"] = request
            return "ok"

        client._stream = fake_stream
        return client, captured

    def test_stream_default_thinking_is_off(self):
        """#10 chat() 已明确"不传 ⇒ 不思考"；chat_stream 必须同一口径。"""
        client, captured = self._client(thinking_enabled=True)
        client.chat_stream([{"role": "user", "content": "hi"}])
        assert captured["request"].thinking_enabled is False

    def test_stream_explicit_true_honours_master_switch(self):
        client, captured = self._client(thinking_enabled=True)
        client.chat_stream([{"role": "user", "content": "hi"}], thinking_enabled=True)
        assert captured["request"].thinking_enabled is True

        client2, captured2 = self._client(thinking_enabled=False)
        client2.chat_stream([{"role": "user", "content": "hi"}], thinking_enabled=True)
        assert captured2["request"].thinking_enabled is False


class TestNovelStoreLockStability:
    def test_lock_key_is_identical_before_and_after_file_created(self, tmp_path):
        """#6 同一文件在「未创建」与「已创建」时必须命中同一把锁。"""
        real = tmp_path / "meta.json"
        alias = tmp_path / "sub" / ".." / "meta.json"  # 未创建时 absolute() 不会消去 `..`

        lock_before = _lock_for(real)
        assert _lock_for(alias) is lock_before

        real.write_text("{}", encoding="utf-8")
        assert _lock_for(alias) is lock_before


class TestNoteManagerCorruption:
    def _nm(self, tmp_path):
        return NoteManager(config=type("Cfg", (), {"config_dir": tmp_path})())

    def test_corrupt_json_is_treated_as_empty_and_still_writable(self, tmp_path):
        """#7 损坏文件不能抛异常；用户仍能新增笔记（先读后写路径不能死）。"""
        nm = self._nm(tmp_path)
        nm.sticky_file.write_text("{broken json", encoding="utf-8")

        assert nm.get_sticky_notes() == []
        note = nm.add_sticky_note("新便笺")
        assert note["content"] == "新便笺"
        assert [n["content"] for n in self._nm(tmp_path).get_sticky_notes()] == ["新便笺"]

    def test_non_list_root_is_treated_as_empty(self, tmp_path):
        nm = self._nm(tmp_path)
        nm.sticky_file.write_text('{"not": "a list"}', encoding="utf-8")
        assert nm.get_sticky_notes() == []

    def test_project_note_written_atomically(self, tmp_path):
        """#7 写盘走原子写（不会在目录里留下临时文件；内容可被完整读回）。"""
        from app.novel_store import NovelStore  # noqa: F401  (导入无副作用，确认共享 storage)

        novel_dir = tmp_path / "novel"
        novel_dir.mkdir()
        nm = NoteManager(novel_dir=novel_dir, config=type("Cfg", (), {"config_dir": tmp_path})())
        nm.add_project_note("标题", "内容")
        leftovers = [p.name for p in nm.notes_dir.iterdir() if p.name.endswith(".tmp")]
        assert leftovers == []
        assert nm.get_project_notes()[0]["title"] == "标题"


class TestReadingManagerRobustness:
    def _rm(self, tmp_path):
        return ReadingManager(type("Cfg", (), {"config_dir": tmp_path})())

    def test_corrupt_bookmarks_and_history_are_tolerated(self, tmp_path):
        """#8 损坏的 bookmarks/history 按空处理，不能抛到 Tk 回调。"""
        rm = self._rm(tmp_path)
        rm.bookmarks_file.write_text("{bad", encoding="utf-8")
        rm.reading_history_file.write_text("[]extra", encoding="utf-8")

        assert rm.get_bookmarks() == []
        assert rm.get_reading_history() == []

        rm.add_bookmark("a.txt", 3)
        rm.update_reading_progress("a.txt", 5, 0.5)
        assert len(rm.get_bookmarks()) == 1
        assert rm.get_reading_history()[0]["position"] == 5

    def test_import_bookmarks_skips_bad_entries_and_dedupes_by_id(self, tmp_path):
        """#8 导入文件里缺 id / 非对象的条目不能把整批导入打断；同 id 要跳过。"""
        rm = self._rm(tmp_path)
        rm.bookmarks_file.write_text(json.dumps([{"id": 1, "file_path": "existing.txt"}]), encoding="utf-8")
        incoming = tmp_path / "incoming.json"
        incoming.write_text(
            json.dumps([{"file_path": "no_id.txt", "position": 2}, "not-a-dict", {"id": 1, "file_path": "dup.txt"}]),
            encoding="utf-8",
        )
        rm.import_bookmarks(str(incoming))

        paths = sorted(b.get("file_path") for b in rm.get_bookmarks() if isinstance(b, dict))
        assert paths == ["existing.txt", "no_id.txt"]
        assert all(isinstance(b.get("id"), int) for b in rm.get_bookmarks())

    def test_import_bookmarks_with_corrupt_file_is_noop(self, tmp_path):
        rm = self._rm(tmp_path)
        rm.add_bookmark("keep.txt", 1, "保留")
        bad = tmp_path / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        rm.import_bookmarks(str(bad))
        assert len(rm.get_bookmarks()) == 1


class TestProseLintThresholdCoercion:
    def test_invalid_user_threshold_falls_back_instead_of_raising(self):
        """#9 用户阈值被改成 "40%" / "abc" 时，退回语言默认值而不是让体检整条挂掉。"""
        text = "这" * 40 + "。"  # 一句 40 字，超默认 sentence_max=25
        report = prose_lint(
            text,
            {"sentence_max": "不是数字", "long_sentence_ratio_max": "20%", "para_max": None},
        )
        codes = [i.code for i in report.issues]
        assert "long_sentences" in codes

    def test_valid_string_number_thresholds_are_honoured(self):
        text = "这" * 40 + "。"
        # sentence_max 给 100 ⇒ 40 字不算超长句
        report = prose_lint(text, {"sentence_max": "100"})
        assert "long_sentences" not in [i.code for i in report.issues]


class TestWordCountUnification:
    def test_count_words_definition(self):
        """#11 字数口径：非空白、非 Markdown 标记字符。"""
        assert count_words("# 标题\n\n正文内容") == 6
        assert NovelAgent._count_words("# 标题\n\n正文内容") == 6
        assert count_words("") == 0 and count_words(None) == 0

    def test_save_chapter_result_words_matches_shared_definition(self, tmp_path):
        body = "# 第一章 开端\n\n林风推开门。\n"
        result = SaveChapter().execute(tmp_path, 1, body)
        assert result.ok is True
        assert result.words == count_words(body.strip())
        assert result.words != len(body.strip())  # 旧实现 len() 会把 # 与换行算进去
