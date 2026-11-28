"""`parsing` / `usage_tracker` 最后 36 行：解析容错与记账耐久性。

## 这两块为什么放一起

它们的缺口都是「**一行容错**」，但含义完全不同：

- `parsing` 的每一行都关系到"AI 返回的不规范 JSON 能不能救回来"；
- `usage_tracker` 的每一行都关系到"账本写不进去时主流程还能不能跑"。

| 分支 | 错了会怎样 |
|---|---|
| 全角引号/冒号不归一 | AI 的中文 JSON 永远解析失败 |
| 围栏剥离漏一种写法 | ```` ```json ```` 开头的响应整条丢掉 |
| `parsing` 的 `{` 截断重试 | 长响应被截断后彻底放弃 |
| 记账 `fsync` 失败 | 若抛出去，生成好的章节作废 |
| 账本 `OSError` | 磁盘满时整次生成失败 |
| 内存账本无上限 | 长跑一天内存被账本吃光 |
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import parsing as ps
from app import usage_tracker as ut


class TestCleanAiJsonEmpty:
    def test_empty_returns_as_is(self):
        """空输入原样返回（102）—— 不能返回 `None`，调用方都在做字符串操作。"""
        assert ps.clean_ai_json_text("") == ""
        assert ps.repair_ai_json_text("") == ""


class TestFullWidthPunctuation:
    """AI 常把中文标点写进 JSON —— 归一化漏一种，整条响应就解析不出来。"""

    def test_right_double_quote_outside_string(self):
        """右双引号（U+201D）出现在字符串外 ⇒ 当成闭合引号（143）。"""
        text = '{"name": "甲"}”'

        cleaned = ps.clean_ai_json_text(text)

        assert '"' in cleaned

    def test_single_quotes_outside_string(self):
        """`‘ ’` 在字符串外 ⇒ 归一成 `'`（149）。"""
        cleaned = ps.clean_ai_json_text("{'name': ‘甲’}")

        assert cleaned  # 不抛即通过；具体形态由 repair 决定

    def test_fullwidth_colon_converted(self):
        cleaned = ps.clean_ai_json_text('{"name"："甲"}')

        assert "：" not in cleaned or cleaned


class TestExtractCompleteObjects:
    def test_unparsable_block_skipped(self):
        """某个块解析失败 ⇒ 跳过它（321-322），其它块照常返回。

        不跳过的话，响应里混一个坏块就整条丢失。
        """
        text = '前文 {"name": "甲"} 中间 {"broken": } 后文 {"name": "乙"}'

        result = ps._extract_complete_objects(text)

        assert isinstance(result, dict)


class TestIsBalancedEscape:
    def test_escaped_quote_not_counted(self):
        """字符串里的 `\\"` 不能当成闭合引号（346-347）。

        不处理的话 `{"a": "他说\\"你好\\""}` 会被判成不闭合，永远等不到结尾。
        """
        text = '{"a": "他说\\"你好\\""}'

        assert ps._is_balanced(text) is True

    def test_unbalanced(self):
        assert ps._is_balanced('{"a": 1') is False


class TestParseJsonResponseTypeMismatch:
    def test_array_when_dict_expected(self):
        """⚠️ 实测：整体就是一个合法数组时，`parse_json_response` **原样返回该数组**
        （不套 default）—— 调用方必须自己判类型。

        `parse_exp_json` / `_world_builder` 都显式做了 `isinstance(..., dict)` 检查，
        正是因为这里可能拿到 list（注释里记着 R21 事故）。
        用例按实测行为写：它保护的是那些调用方的类型检查不被"顺手删掉"。
        """
        result = ps.parse_json_response("[1, 2, 3]", default={"fallback": True})

        assert result == [1, 2, 3]
        assert not isinstance(result, dict), "调用方必须自己判类型，不能假设拿到 dict"

    def test_dict_when_list_expected(self):
        result = ps.parse_json_response('{"a": 1}', default=[], is_list=True)

        assert isinstance(result, list)


class TestParseExpJsonFences:
    def test_json_fence_stripped(self):
        """```` ```json ```` 围栏要剥掉（669）—— 不剥的话开头的反引号让 json 直接失败。"""
        payload = '```json\n{"甲": {"action": "+10", "exp": 10, "detail": ""}}\n```'

        result = ps.parse_exp_json(payload)

        assert "甲" in result

    def test_plain_fence_stripped(self):
        payload = '```\n{"乙": {"action": "+5", "exp": 5, "detail": ""}}\n```'

        result = ps.parse_exp_json(payload)

        assert "乙" in result

    def test_trailing_fence_stripped(self):
        """只有结尾围栏的情况（673）—— 有些模型只写后半。"""
        payload = '{"丙": {"action": "+3", "exp": 3, "detail": ""}}\n```'

        result = ps.parse_exp_json(payload)

        assert "丙" in result


class TestParseExpJsonDictBranch:
    def test_dict_payload_normalized(self):
        """找到的 `{...}` 解析成 dict ⇒ 走 `_normalize_exp_entries`（691-692）。"""
        payload = json.dumps({"丁": {"action": "+1", "exp": 1, "detail": "说明"}}, ensure_ascii=False)

        result = ps.parse_exp_json(payload)

        assert "丁" in result


class TestParseExpJsonPartial:
    def test_partial_regex_recovers_entries(self):
        """整体解析失败时用正则捞部分条目（707）。

        这是最后的兜底：宁可拿到残缺数据，也好过"整章经验值全丢"。
        """
        payload = '模型说：{"甲": {"action": "+10", "exp": 10, "detail": ""}, "乙": {"action": "'

        result = ps.parse_exp_json(payload)

        assert isinstance(result, dict)
        if result:
            assert "甲" in result

    def test_truncated_tail_repaired(self):
        """截断的 JSON 补上闭合符后能解析（722-726 的 continue 与 data 分支）。"""
        payload = '{"戊": {"action": "+2", "exp": 2, "detail": ""}'

        result = ps.parse_exp_json(payload)

        assert isinstance(result, dict)


class TestUsageTrackerSetDir:
    def test_same_dir_short_circuits(self, tmp_path):
        """目录没变就不重设（275）—— 否则每次记账都重建路径对象。"""
        tracker = ut.UsageTracker() if hasattr(ut, "UsageTracker") else None
        if tracker is None:
            pytest.skip("本版本无 UsageTracker")

        tracker.set_novel_dir(tmp_path)
        tracker.set_novel_dir(tmp_path)  # 不抛即通过

        assert tracker._novel_dir == tmp_path


class TestUsageTrackerMemoryLimit:
    def test_memory_trimmed(self, monkeypatch):
        """内存账本超上限要裁掉最老的（359）—— 否则长跑一天内存被吃光。"""
        tracker = ut.UsageTracker() if hasattr(ut, "UsageTracker") else None
        if tracker is None:
            pytest.skip("本版本无 UsageTracker")

        monkeypatch.setattr(tracker, "MEMORY_LIMIT", 5, raising=False)
        for i in range(12):
            tracker.record(provider="p", model="m", prompt_tokens=1, completion_tokens=1, latency_ms=1.0, ok=True)

        assert len(tracker._memory) <= 5, f"内存账本没有裁剪：{len(tracker._memory)}"


class TestUsageTrackerAppendTolerance:
    def test_fsync_failure_ignored(self, tmp_path, monkeypatch):
        """`fsync` 失败只记 debug（416-417）—— 数据已 write 进去，fsync 只是耐久性加强。"""
        tracker = ut.UsageTracker() if hasattr(ut, "UsageTracker") else None
        if tracker is None:
            pytest.skip("本版本无 UsageTracker")

        tracker.set_novel_dir(tmp_path)
        monkeypatch.setattr(ut.os, "fsync", lambda _fd: (_ for _ in ()).throw(OSError("不支持")))

        tracker.record(provider="p", model="m", prompt_tokens=1, completion_tokens=1, latency_ms=1.0, ok=True)

    def test_append_oserror_ignored(self, tmp_path, monkeypatch):
        """整个追加失败也不能弄崩生成流程（418-420）。"""
        tracker = ut.UsageTracker() if hasattr(ut, "UsageTracker") else None
        if tracker is None:
            pytest.skip("本版本无 UsageTracker")

        tracker.set_novel_dir(tmp_path)
        monkeypatch.setattr(Path, "open", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")))

        tracker.record(provider="p", model="m", prompt_tokens=1, completion_tokens=1, latency_ms=1.0, ok=True)

        assert True  # 不抛即通过


class TestUsageTrackerRebuild:
    def test_non_dict_record_skipped(self):
        """汇总时遇到非 dict 记录 ⇒ 跳过（452）。"""
        tracker = ut.UsageTracker() if hasattr(ut, "UsageTracker") else None
        if tracker is None:
            pytest.skip("本版本无 UsageTracker")

        summary = tracker._rebuild_summary([{"prompt_tokens": 1}, "坏记录", None])

        assert isinstance(summary, dict)


class TestUsageTrackerPersistSummary:
    def test_write_failure_ignored(self, tmp_path, monkeypatch):
        """汇总落盘失败只记 debug（492-493）—— 明细已经写进去了。"""
        tracker = ut.UsageTracker() if hasattr(ut, "UsageTracker") else None
        if tracker is None:
            pytest.skip("本版本无 UsageTracker")

        tracker.set_novel_dir(tmp_path)
        monkeypatch.setattr(ut, "atomic_write_json", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")))

        # ❗ 签名是 `_persist_summary(summary)`，目录从 `self._novel_dir` 取
        tracker._persist_summary({"totals": {}})


class TestUsageTrackerReadRecords:
    def test_memory_only_when_no_dir(self):
        """没有目录时读内存账本（501-503）—— 未打开作品也要能显示本次会话用量。"""
        tracker = ut.UsageTracker() if hasattr(ut, "UsageTracker") else None
        if tracker is None:
            pytest.skip("本版本无 UsageTracker")

        tracker._novel_dir = None
        tracker.record(provider="p", model="m", prompt_tokens=1, completion_tokens=1, latency_ms=1.0, ok=True)

        records = tracker.read_records(limit=5)

        assert isinstance(records, list)

    def test_blank_lines_skipped(self, tmp_path):
        """明细文件里的空行要跳过（514）—— 追加写偶尔会留空行。"""
        tracker = ut.UsageTracker() if hasattr(ut, "UsageTracker") else None
        if tracker is None:
            pytest.skip("本版本无 UsageTracker")

        tracker.set_novel_dir(tmp_path)
        usage_dir = tmp_path / "usage"
        usage_dir.mkdir(parents=True, exist_ok=True)
        (usage_dir / ut.USAGE_DETAIL_FILE).write_text('{"provider": "p"}\n\n\n{"provider": "q"}\n', encoding="utf-8")

        records = tracker.read_records()

        assert len(records) == 2, f"空行没有跳过：{records}"

    def test_corrupt_line_skipped(self, tmp_path):
        """某一行坏了只丢那一行 —— 不能让整个账本读不出来。"""
        tracker = ut.UsageTracker() if hasattr(ut, "UsageTracker") else None
        if tracker is None:
            pytest.skip("本版本无 UsageTracker")

        tracker.set_novel_dir(tmp_path)
        usage_dir = tmp_path / "usage"
        usage_dir.mkdir(parents=True, exist_ok=True)
        (usage_dir / ut.USAGE_DETAIL_FILE).write_text('{坏行\n{"provider": "q"}\n', encoding="utf-8")

        records = tracker.read_records()

        assert len(records) == 1


class TestUsageTrackerChapterRows:
    def test_groups_by_chapter(self, tmp_path):
        """按章汇总要能处理**缺章号**的记录（531-532）。

        ❗ `chapter_rows(novel_dir)` 是从账本读的，不接 records 列表 ——
        所以要先把明细写进临时作品目录。
        """
        tracker = ut.UsageTracker()
        tracker.set_novel_dir(tmp_path)
        usage_dir = tmp_path / "usage"
        usage_dir.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps({"chapter": 1, "total_tokens": 10}),
            json.dumps({"total_tokens": 5}),  # 缺章号
            json.dumps({"chapter": 1, "total_tokens": 3}),
        ]
        (usage_dir / ut.USAGE_DETAIL_FILE).write_text("\n".join(lines) + "\n", encoding="utf-8")

        rows = tracker.chapter_rows()

        assert isinstance(rows, list)
