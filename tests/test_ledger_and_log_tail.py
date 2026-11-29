"""剩余尾部分支：日志轮转、元素库加载、账本容错、诊断报告渲染。

## 这批的判据

| 位置 | 错了会怎样 |
|---|---|
| 日志轮转时 `new.unlink()` | 旧备份不删则 `rename` 在 Windows 上直接抛（目标已存在） |
| `func_entry` 的非标量参数记类型名 | 记 `str(v)` 会把大对象字符串化（可能是几 MB） |
| `export_recent` 读不到文件 | 面板点"导出诊断"要能看到提示，不是空 |
| 报告里非法 JSON 行 | 一行坏数据不该让整份报告为空 |
| 元素库候选全部不存在 | 返回 `None` 走硬编码兜底（不能抛） |
| 自定义热点文件损坏 | 跳过（不覆盖），内置热点仍在 |
| 账本 `OSError` | 磁盘满时不该让正文生成失败 |
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from app import usage_tracker as ut

# ====================================================================== 诊断日志


@pytest.fixture
def logger(tmp_path):
    from app.diagnostic_logger import DiagnosticLogger

    return DiagnosticLogger(log_dir=tmp_path)


class TestRotationCollision:
    def test_existing_backup_replaced(self, logger, tmp_path):
        """轮转时目标备份已存在 ⇒ 先删再改名（138）。

        Windows 上 `rename` 到已存在的目标会抛 `FileExistsError` ——
        不先删的话**日志轮转在 Windows 上直接失败**，文件无限增长。
        """
        today = datetime.now().strftime("%Y-%m-%d")
        base = tmp_path / f"diagnostic-{today}.jsonl"
        # 超过上限，触发轮转
        base.write_text("x" * (logger.MAX_FILE_SIZE + 10), encoding="utf-8")
        # 造出"源与目标都存在"的碰撞：.1 与 .2 都要有
        (tmp_path / f"diagnostic-{today}.1.jsonl").write_text("旧1", encoding="utf-8")
        (tmp_path / f"diagnostic-{today}.2.jsonl").write_text("旧2", encoding="utf-8")

        result = logger._get_log_file()

        assert result == base, "轮转返回值不对"
        assert (tmp_path / f"diagnostic-{today}.2.jsonl").exists(), "碰撞时没有完成改名"
        # 旧的 .1 内容应被移到 .2（覆盖掉原 .2）
        assert (tmp_path / f"diagnostic-{today}.2.jsonl").read_text(encoding="utf-8") == "旧1"


class TestFuncEntryNonScalar:
    def test_object_param_recorded_as_type_name(self, logger, tmp_path):
        """非标量参数只记**类型名**（290）—— 记 `str(v)` 可能把几 MB 对象写进日志。"""

        class BigThing:
            def __str__(self):
                return "x" * 100000

        logger.func_entry("某函数", {"payload": BigThing()})

        text = logger._current_file.read_text(encoding="utf-8")
        assert "BigThing" in text, "非标量参数没有记类型名"
        assert "x" * 1000 not in text, "把大对象的字符串化结果写进了日志"

    def test_sensitive_keys_redacted(self, logger, tmp_path):
        """`content` / `prompt` 这类字段只记长度 —— 诊断日志不该落正文。"""
        logger.func_entry("某函数", {"content": "很长的正文" * 100})

        text = logger._current_file.read_text(encoding="utf-8")
        assert "chars]" in text, "敏感字段没有替换成长度标记"


class TestExportRecentFailures:
    def test_unreadable_file_returns_message(self, logger, monkeypatch):
        """读不到日志 ⇒ 返回可读提示（338-339），不抛。

        ❗ `export_recent` 用的是**内建 `open()`**，patch `Path.open` 不生效。
        """
        import builtins

        real_open = builtins.open

        def boom(file, mode="r", *a, **kw):
            if "diagnostic-" in str(file):
                raise OSError("占用")
            return real_open(file, mode, *a, **kw)

        monkeypatch.setattr(builtins, "open", boom)

        text = logger.export_recent()

        assert "无法读取" in text

    def test_bad_json_line_skipped(self, logger, tmp_path):
        """某行不是合法 JSON ⇒ 跳过（355-356），其余照常出报告。"""
        log_file = logger._current_file
        with log_file.open("a", encoding="utf-8") as handle:
            handle.write("{ 坏行\n")
            handle.write(
                json.dumps({"ts": "12:00:00", "category": "SYSTEM", "event": "startup", "data": {}}, ensure_ascii=False)
                + "\n"
            )

        text = logger.export_recent()

        assert "统计" in text, "坏行把整份报告搞空了"

    def test_api_event_with_response_renders_usage(self, logger, tmp_path):
        """API 事件带 response ⇒ 报告里显示用量与回复预览（381-382）。"""
        log_file = logger._current_file
        entry = {
            "ts": "12:00:00",
            "category": "API_CALL",
            "event": f"chat/{'m'}",
            "data": {
                "request": {"model": "m", "messages_count": 3},
                "response": {"usage": {"total_tokens": 42}, "content_preview": "回复预览"},
            },
            "duration_ms": 12.0,
        }
        with log_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

        text = logger.export_recent()

        assert "用量" in text, f"没有渲染用量：{text[:300]}"
        assert "回复预览" in text

    def test_entry_with_error_goes_to_error_branch(self, logger, tmp_path):
        """带 `error` 的条目一律走 **ERROR 分支**，不是 API 分支。

        ⚠️ 这解释了 384 行为什么**不可达**：上方的判据是
        `if cat == "ERROR" or entry.get("error")` —— 只要 `error` 非空就先命中，
        于是同一条 entry 永远进不了 `elif cat == "API_CALL"` 里那句
        `if entry.get("error")`。两条判据重叠，后者是死分支。

        用例按真实行为写（错误信息带 `错误:` 前缀），把这个重叠钉住。
        """
        log_file = logger._current_file
        entry = {
            "ts": "12:00:00",
            "category": "API_CALL",
            "event": "chat/m",
            "data": {"request": {"model": "m"}},
            "error": {"message": "连接被拒绝"},
        }
        with log_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

        text = logger.export_recent()

        assert "错误: 连接被拒绝" in text, f"没有走 ERROR 分支：{text[:400]}"
        assert "1个错误" in text


# ====================================================================== 元素库加载


class TestLoadCategoriesFromJson:
    """`WebSearchAdaptEngine` 之外，元素库的候选路径循环独立可测。

    它是"随包数据 → 仓库根 → cwd → 用户数据目录"四级回落。
    """

    def _engine(self):
        from app.novel_toolkit import ElementLibrary

        return ElementLibrary()

    def test_corrupt_candidate_skipped(self, tmp_path, monkeypatch):
        """某个候选文件损坏 ⇒ 跳过（66-67），继续找下一个。"""
        bad = tmp_path / "novel_data" / "elements.json"
        bad.parent.mkdir(parents=True)
        bad.write_text("{ 坏", encoding="utf-8")
        monkeypatch.chdir(tmp_path)

        # 不抛即通过（返回 None 或其它候选的数据）
        result = self._engine()._load_categories_from_json()

        assert result is None or isinstance(result, dict)

    def test_all_candidates_missing_returns_none(self, tmp_path, monkeypatch):
        """所有候选都不存在 ⇒ `None`（69），由调用方走硬编码兜底。

        ⚠️ 仓库里**自带** `app/novel_data/elements.json`，所以第一个候选总是命中 ——
        69 在真实环境走不到。测法是让 `Path.exists()` 对所有 elements.json 返回 False，
        模拟"随包数据被裁掉"的安装形态（这是打包时真实可能发生的）。
        """
        real_exists = Path.exists

        def fake_exists(self, *a, **kw):
            if self.name == "elements.json":
                return False
            return real_exists(self, *a, **kw)

        monkeypatch.setattr(Path, "exists", fake_exists)

        result = self._engine()._load_categories_from_json()

        assert result is None, "所有候选缺失时应返回 None"


class TestCustomMemeMerge:
    def _engine(self, tmp_path):
        from app.novel_toolkit import WebSearchAdaptEngine

        book = tmp_path / "book"
        book.mkdir(parents=True, exist_ok=True)
        engine = WebSearchAdaptEngine(ai_client=None, novel_dir=book)
        if engine.custom_dir is not None:
            engine.custom_dir.mkdir(parents=True, exist_ok=True)
        return engine

    def test_existing_category_extended(self, tmp_path):
        """自定义文件里的分类**已存在于** `HOT_MEMES` ⇒ `extend` 而不是覆盖（1195）。

        覆盖的话内置热点会整组消失 —— 用户会看到"我加了一条，内置的全没了"。
        """
        engine = self._engine(tmp_path)
        category = next(iter(engine.HOT_MEMES))
        builtin_count = len(engine.HOT_MEMES[category])
        engine._custom_file().write_text(
            json.dumps({category: [{"name": "自定义条", "desc": "", "adapt": ""}]}, ensure_ascii=False),
            encoding="utf-8",
        )

        engine._load_custom_memes()

        assert len(engine.HOT_MEMES[category]) == builtin_count + 1, "内置热点被覆盖了"

    def test_new_category_added(self, tmp_path):
        engine = self._engine(tmp_path)
        engine._custom_file().write_text(
            json.dumps({"全新分类": [{"name": "条", "desc": "", "adapt": ""}]}, ensure_ascii=False), encoding="utf-8"
        )

        engine._load_custom_memes()

        assert engine.HOT_MEMES["全新分类"][0]["name"] == "条"

    def test_add_meme_with_corrupt_file(self, tmp_path):
        """新增时文件已损坏 ⇒ 跳过旧数据继续写（1215-1216），不覆盖成空。"""
        engine = self._engine(tmp_path)
        engine._custom_file().write_text("{ 坏", encoding="utf-8")

        item = engine.add_custom_meme("分类", "新梗", "描述", "模板")

        assert item["name"] == "新梗"
        data = json.loads(engine._custom_file().read_text(encoding="utf-8"))
        assert data["分类"][0]["name"] == "新梗"

    def test_save_custom_with_corrupt_file(self, tmp_path):
        """保存时文件损坏 ⇒ 跳过旧的（1239-1240），按当前内存写。"""
        engine = self._engine(tmp_path)
        engine._custom_file().write_text("{ 坏", encoding="utf-8")

        engine._save_custom("分类", [{"name": "甲", "custom": True}])

        data = json.loads(engine._custom_file().read_text(encoding="utf-8"))
        assert data["分类"][0]["name"] == "甲"


# ====================================================================== usage_tracker


class TestLedgerTolerance:
    def _tracker(self, tmp_path):
        tracker = ut.UsageTracker()
        tracker.set_novel_dir(tmp_path)
        return tracker

    def test_append_oserror_ignored(self, tmp_path, monkeypatch):
        """明细写不进去只记 debug（418-420）—— 磁盘满不该让生成失败。"""
        tracker = self._tracker(tmp_path)
        monkeypatch.setattr(Path, "open", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")))

        tracker.record(provider="p", model="m", prompt_tokens=1, completion_tokens=1, latency_ms=1.0, ok=True)

    def test_read_records_open_oserror(self, tmp_path, monkeypatch):
        """读明细打不开 ⇒ 返回空列表（520-521），不抛。"""
        tracker = self._tracker(tmp_path)
        usage_dir = tmp_path / "usage"
        usage_dir.mkdir(parents=True, exist_ok=True)
        (usage_dir / ut.USAGE_DETAIL_FILE).write_text("{}\n", encoding="utf-8")
        import builtins

        real_open = builtins.open

        def boom(file, mode="r", *a, **kw):
            if "usage" in str(file).replace("\\", "/"):
                raise OSError("占用")
            return real_open(file, mode, *a, **kw)

        monkeypatch.setattr(builtins, "open", boom)

        assert tracker.read_records() == []

    def test_chapter_rows_skips_bad_chapter_field(self, tmp_path):
        """章号不是数字 ⇒ 跳过那行（531-532），其余照常汇总。"""
        tracker = self._tracker(tmp_path)
        usage_dir = tmp_path / "usage"
        usage_dir.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps({"chapter": "坏章号", "total_tokens": 5}),
            json.dumps({"chapter": 1, "total_tokens": 10}),
        ]
        (usage_dir / ut.USAGE_DETAIL_FILE).write_text("\n".join(lines) + "\n", encoding="utf-8")

        rows = tracker.chapter_rows()

        assert isinstance(rows, list)


# ====================================================================== providers/ollama


class TestOllamaParsers:
    """`parse_tags` / `parse_pull_progress` 都是**边界丰富但纯函数**的解析器。

    它们面对的是外部进程输出（可能被截断、字段错类型），
    所以每条 try/except 都是"坏一个字段不毁整批"。
    """

    def test_bad_size_falls_back_to_zero(self):
        """`size` 不是数字 ⇒ 0（124-125），不丢这个模型。"""
        from app.providers.ollama import parse_tags

        models = parse_tags({"models": [{"name": "qwen:7b", "size": "不是数字"}]})

        assert [m.name for m in models] == ["qwen:7b"]
        assert models[0].size == 0

    def test_nameless_entry_skipped(self):
        from app.providers.ollama import parse_tags

        models = parse_tags({"models": [{"size": 100}, {"name": "ok"}]})

        assert [m.name for m in models] == ["ok"]

    def test_non_dict_payload(self):
        from app.providers.ollama import parse_tags

        assert parse_tags("不是字典") == []

    def test_progress_bad_numbers_give_none_percent(self):
        """`completed` / `total` 类型不对 ⇒ percent 为 None（170-171），不抛。"""
        from app.providers.ollama import parse_pull_progress

        progress = parse_pull_progress('{"status": "pulling", "completed": "坏", "total": "也坏"}')

        assert progress is not None
        assert progress["percent"] is None

    def test_progress_zero_total(self):
        """`total` 为 0 ⇒ ZeroDivisionError 被吞，percent 为 None（170）。"""
        from app.providers.ollama import parse_pull_progress

        progress = parse_pull_progress('{"status": "pulling", "completed": 1, "total": 0}')

        assert progress["percent"] is None

    def test_progress_normal(self):
        from app.providers.ollama import parse_pull_progress

        progress = parse_pull_progress('{"status": "pulling", "completed": 50, "total": 100}')

        assert progress["percent"] == 50.0

    def test_progress_non_json(self):
        from app.providers.ollama import parse_pull_progress

        assert parse_pull_progress("不是 JSON") is None


class TestOllamaAdapter:
    def _adapter(self):
        from app.providers.base import ProviderSpec
        from app.providers.ollama import OllamaAdapter

        return OllamaAdapter(ProviderSpec(key="ollama", name="Ollama", base_url="http://127.0.0.1:11434"))

    def test_extra_body_merged(self):
        """`req.extra` 要合并进请求体（199）—— 它承载用户自定义参数（如 num_ctx）。"""
        from app.providers.base import ChatRequest

        adapter = self._adapter()
        request = ChatRequest(model="qwen", messages=[{"role": "user", "content": "x"}], extra={"num_ctx": 8192})

        prepared = adapter.build_request(request)

        assert prepared.json_body.get("num_ctx") == 8192, "extra 没有合并进请求体"

    def test_non_dict_message_falls_back_to_empty(self):
        """`message` 不是 dict ⇒ 空 dict（209），结果是空文本而不是 AttributeError。"""
        adapter = self._adapter()

        result = adapter.parse_response({"message": "不是字典", "done_reason": "stop"})

        assert result.text == ""
        assert result.finish_reason == "stop"

    def test_normal_message_parsed(self):
        adapter = self._adapter()

        result = adapter.parse_response({"message": {"content": "正文", "thinking": "思考"}})

        assert result.text == "正文"
        assert result.reasoning == "思考"


# ====================================================================== parsing 尾部


class TestParseExpJsonStrategies:
    """`parse_exp_json` 的五段策略，按"先严后宽"依次尝试。

    多数人只测"正常 JSON"，于是**降级链从没被验证过** —— 而 AI 返回的
    恰恰经常不规整（截断、缺 detail、围栏）。这里逐段打。
    """

    def test_syntax_error_in_strategy1_falls_through(self):
        """Strategy 1 的 `json.loads` 失败 ⇒ 记 debug 后继续（321-322）。

        构造：括号配平但 JSON 非法（`{"a" 1}`，缺冒号）。
        Strategy 1 找不到可解析的整体 ⇒ 落到后面的策略。
        """
        from app.parsing import parse_exp_json

        result = parse_exp_json('{"a" 1}')

        assert isinstance(result, dict)

    def test_strategy4_partial_without_detail(self):
        """缺 `detail` 字段 ⇒ Strategy 3 不命中，Strategy 4 的部分提取补上（707）。

        AI 被截断时常见形态：`{"甲": {"action": "...", "exp": 10` —— 后续字段没了。
        这条兜底让"经验值"不至于整章丢失。
        """
        from app.parsing import parse_exp_json

        result = parse_exp_json('{"甲": {"action": "+10", "exp": 10')

        assert result.get("甲", {}).get("exp") == 10, f"部分提取没有生效：{result}"

    def test_strategy5_skips_unbalanced_candidate(self):
        """Strategy 5 补全后仍不平衡 ⇒ 跳过（722）。

        构造：截断在字符串内部。第一个候选（不补引号）不平衡 ⇒ continue；
        第二个候选（补引号）能解析但值不是含 exp 的 dict ⇒ 结束。
        """
        from app.parsing import parse_exp_json

        result = parse_exp_json('{"甲": "未闭合的字符串')

        assert isinstance(result, dict)

    def test_strategy5_skips_invalid_json(self):
        """Strategy 5 补全后平衡但 JSON 非法 ⇒ 跳过（725-726）。

        构造：`{"甲": 1,` 补 `}` 得到尾逗号 —— 平衡但非法。
        """
        from app.parsing import parse_exp_json

        result = parse_exp_json('{"甲": 1,')

        assert isinstance(result, dict)
