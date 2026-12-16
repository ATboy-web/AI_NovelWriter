"""`app/application/import_book.py`（旧书导入：抽取 → 回执 → 批准）的测试。

## 这组用例锁住什么

| 要求 | 用例 |
|---|---|
| 校验失败**不落盘** | `TestExtract.test_invalid_twice_writes_nothing` |
| 拒绝**即不写** | `TestApprove.test_reject_never_touches_store` |
| 批准后写入**且幂等** | `TestApprove.test_approve_twice_is_idempotent` / `test_timeline_not_duplicated` |
| 重试**只一次** | `TestExtract.test_retry_once_with_error_feedback` / `test_invalid_twice_writes_nothing` |
| 冲突带「旧 / 新」两值由人选 | `TestProbeExisting.*` / `TestApprove.test_conflict_requires_choice` |
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from app.application import import_book as ib
from app.memory_manager import MemoryManager

sys.path.insert(0, str(Path(__file__).parent))

# ====================================================================== 夹具 / 辅助


class _FakeAI:
    """按队列吐回复的假 AI：记录每次请求，可塞异常模拟服务故障。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    def chat(self, messages, system="", **kwargs):
        self.calls.append({"messages": messages, "system": system, "kwargs": kwargs})
        if not self.replies:
            raise AssertionError("测试假 AI 的回复队列空了 —— 调用次数超出预期")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def _good_payload() -> dict:
    return {
        "characters": [
            {
                "name": "张三",
                "value": {"gender": "男", "age": 25, "personality": "寡言", "background": "渔村少年"},
                "snippet": "张三蹲在船头补网，一句话也不说。",
            }
        ],
        "world": [
            {"name": "修炼体系", "value": {"概述": "炼气、筑基、金丹三境"}, "snippet": "修行分三境：炼气、筑基、金丹。"}
        ],
        "timeline": [
            {
                "name": "张三离乡",
                "value": {"chapter": 2, "characters": ["张三"], "location": "青石渡", "story_time": "初春"},
                "snippet": "初春那天，张三背起行囊离开了青石渡。",
            }
        ],
    }


def _good_reply(**overrides) -> str:
    payload = _good_payload()
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


def _make_book(tmp_path, replies=(), *, with_memory=True):
    memory = MemoryManager(tmp_path) if with_memory else None
    ai = _FakeAI(replies)
    logs: list[str] = []
    book = ib.ImportBook(ai, memory, log=logs.append)
    return book, ai, memory, logs


# ====================================================================== 读文件


class TestReadSourceText:
    def test_reads_text_and_normalizes_newlines(self, tmp_path):
        path = tmp_path / "旧书.txt"
        path.write_bytes("第一段\r\n第二段\r第三段\n".encode("utf-8"))  # 精确控制换行字节

        result = ib.read_source_text(path)

        assert result["ok"] is True
        assert result["text"] == "第一段\n第二段\n第三段"
        assert result["title"] == "旧书"
        assert result["chars"] == result["source_chars"] == len("第一段\n第二段\n第三段")
        assert result["truncated"] is False
        assert result["error"] == ""

    def test_reads_markdown_as_plain_text(self, tmp_path):
        path = tmp_path / "设定.md"
        path.write_text("# 标题\n正文", encoding="utf-8")
        result = ib.read_source_text(path)
        assert result["ok"] is True
        assert "# 标题" in result["text"]

    def test_falls_back_to_gb18030(self, tmp_path):
        """大量旧稿是 GBK 存的 —— 按 utf-8 读会炸，必须能回落。"""
        path = tmp_path / "gbk.txt"
        path.write_bytes("老张说：走。".encode("gb18030"))

        result = ib.read_source_text(path)

        assert result["ok"] is True
        assert result["text"] == "老张说：走。"

    def test_undecodable_bytes_do_not_crash(self, tmp_path):
        path = tmp_path / "乱码.txt"
        path.write_bytes(b"\xff\xff\xfe\x00")

        result = ib.read_source_text(path)

        assert result["ok"] is True
        assert result["text"] != ""

    def test_truncates_to_max_chars(self, tmp_path):
        path = tmp_path / "长书.txt"
        path.write_text("字" * 50, encoding="utf-8")

        result = ib.read_source_text(path, max_chars=10)

        assert result["ok"] is True
        assert result["chars"] == 10
        assert result["source_chars"] == 50
        assert result["truncated"] is True
        assert len(result["text"]) == 10

    def test_non_positive_max_chars_means_no_limit(self, tmp_path):
        path = tmp_path / "长书.txt"
        path.write_text("字" * 50, encoding="utf-8")

        result = ib.read_source_text(path, max_chars=0)

        assert result["chars"] == 50
        assert result["truncated"] is False

    def test_exact_length_is_not_truncated(self, tmp_path):
        path = tmp_path / "刚好.txt"
        path.write_text("字" * 10, encoding="utf-8")
        assert ib.read_source_text(path, max_chars=10)["truncated"] is False

    def test_missing_file(self, tmp_path):
        result = ib.read_source_text(tmp_path / "不存在.txt")
        assert result["ok"] is False
        assert "找不到文件" in result["error"]

    def test_directory_is_not_a_file(self, tmp_path):
        folder = tmp_path / "文件夹.txt"
        folder.mkdir()
        result = ib.read_source_text(folder)
        assert result["ok"] is False
        assert "不是文件" in result["error"]

    def test_unsupported_suffix(self, tmp_path):
        path = tmp_path / "表格.xlsx"
        path.write_text("x", encoding="utf-8")
        result = ib.read_source_text(path)
        assert result["ok"] is False
        assert "不支持的文件类型" in result["error"]

    def test_no_suffix_is_reported_clearly(self, tmp_path):
        path = tmp_path / "没有后缀"
        path.write_text("x", encoding="utf-8")
        result = ib.read_source_text(path)
        assert "（无后缀）" in result["error"]

    def test_empty_file(self, tmp_path):
        path = tmp_path / "空.txt"
        path.write_text("", encoding="utf-8")
        result = ib.read_source_text(path)
        assert result["ok"] is False
        assert "文件内容为空" in result["error"]

    def test_blank_content_after_strip(self, tmp_path):
        path = tmp_path / "只有空白.txt"
        path.write_text("   \n\t\n", encoding="utf-8")
        result = ib.read_source_text(path)
        assert result["ok"] is False
        assert "读不到正文" in result["error"]

    def test_too_large_file_refused(self, tmp_path, monkeypatch):
        path = tmp_path / "大书.txt"
        path.write_text("字" * 10, encoding="utf-8")
        monkeypatch.setattr(ib, "MAX_SOURCE_BYTES", 4)
        result = ib.read_source_text(path)
        assert result["ok"] is False
        assert "文件过大" in result["error"]

    def test_stat_oserror_is_reported(self, tmp_path, monkeypatch):
        path = tmp_path / "不可读.txt"
        path.write_text("字", encoding="utf-8")

        def boom(self, *a, **kw):
            raise PermissionError("拒绝访问")

        monkeypatch.setattr(Path, "stat", boom)
        result = ib.read_source_text(path)
        assert result["ok"] is False
        assert "读取文件信息失败" in result["error"]

    def test_read_oserror_is_reported(self, tmp_path, monkeypatch):
        path = tmp_path / "读不了.txt"
        path.write_text("字", encoding="utf-8")

        def boom(self, *a, **kw):
            raise OSError("磁盘错误")

        monkeypatch.setattr(Path, "read_bytes", boom)
        result = ib.read_source_text(path)
        assert result["ok"] is False
        assert "读取文件失败" in result["error"]

    def test_bad_path_argument(self):
        class _BadPath:
            def __str__(self):
                raise ValueError("坏的路径对象")

        result = ib.read_source_text(_BadPath())
        assert result["ok"] is False
        assert "无效" in result["error"]

    def test_binary_format_delegates_to_reading_manager(self, tmp_path, monkeypatch):
        path = tmp_path / "电子书.docx"
        path.write_bytes(b"not really docx")
        monkeypatch.setattr(ib, "_read_via_reading_manager", lambda p: "Word 里的正文")

        result = ib.read_source_text(path)

        assert result["ok"] is True
        assert result["text"] == "Word 里的正文"
        assert result["title"] == "电子书"

    def test_binary_format_without_text_reports_error(self, tmp_path, monkeypatch):
        path = tmp_path / "电子书.epub"
        path.write_bytes(b"x")
        monkeypatch.setattr(ib, "_read_via_reading_manager", lambda p: "")
        result = ib.read_source_text(path)
        assert result["ok"] is False
        assert "读不到正文" in result["error"]

    def test_binary_reader_unwraps_reading_manager(self, tmp_path):
        """真实的 `_read_via_reading_manager`：绕开 `__init__`（不 mkdir 用户书库）。"""
        path = tmp_path / "占位.docx"
        path.write_bytes(b"not a docx")  # 缺可选依赖 / 损坏文件都只能是空串，不抛
        assert ib._read_via_reading_manager(path) == ""


# ====================================================================== 提示词 & schema


class TestPrompt:
    def test_messages_carry_title_names_and_text(self):
        messages = ib.build_extraction_messages("正文内容", title="旧书", existing_names=["老张", " ", "李四"])
        assert len(messages) == 1 and messages[0]["role"] == "user"
        content = messages[0]["content"]
        assert "书名：旧书" in content
        assert "老张、李四" in content
        assert "共 4 字" in content
        assert "<<<\n正文内容\n>>>" in content

    def test_title_default_and_name_cap(self):
        messages = ib.build_extraction_messages("字", existing_names=[f"名{i}" for i in range(100)])
        content = messages[0]["content"]
        assert "书名：（未命名）" in content
        assert "名79" in content and "名80" not in content

    def test_system_prompt_declares_the_schema(self):
        for key in ("characters", "world", "timeline", "snippet", "value"):
            assert key in ib.EXTRACTION_SYSTEM


class TestRetryMessages:
    def test_appends_reply_and_error_feedback(self):
        original = [{"role": "user", "content": "题目"}]
        retry = ib.retry_messages(original, "坏输出", ["a 必须是数组", "b 缺失"])
        assert [m["role"] for m in retry] == ["user", "assistant", "user"]
        assert retry[1]["content"] == "坏输出"
        assert "a 必须是数组；b 缺失" in retry[2]["content"]
        assert retry[0] == original[0]
        assert retry[0] is not original[0], "应当是拷贝，不该把原消息列表改坏"

    def test_empty_problems_fall_back_to_generic_hint(self):
        retry = ib.retry_messages([], None, [])
        assert "格式不符合约定" in retry[-1]["content"]


class TestValidateExtraction:
    def test_good_payload_has_no_problems(self):
        assert ib.validate_extraction(_good_payload()) == []

    def test_top_level_must_be_object(self):
        assert "顶层必须是 JSON 对象" in ib.validate_extraction(["数组"])[0]
        assert "顶层必须是 JSON 对象" in ib.validate_extraction("字符串")[0]

    def test_missing_all_groups(self):
        assert ib.validate_extraction({"notes": []}) == ["缺少 characters / world / timeline 任一键"]

    def test_all_groups_empty_is_rejected(self):
        assert ib.validate_extraction({"characters": [], "world": [], "timeline": []}) == [
            "未抽取到任何条目（三个数组都是空的）"
        ]

    def test_group_must_be_list(self):
        problems = ib.validate_extraction({"characters": {"张三": {}}})
        assert problems == ["characters 必须是数组"]

    def test_entry_must_be_object_with_name(self):
        problems = ib.validate_extraction({"world": ["文本条目", {"name": " "}, {"name": 3}]})
        assert problems == [
            "world[0] 必须是对象",
            "world[1].name 必须是非空字符串",
            "world[2].name 必须是非空字符串",
        ]

    def test_snippet_must_be_string(self):
        problems = ib.validate_extraction({"characters": [{"name": "甲", "value": {"a": 1}, "snippet": 5}]})
        assert problems == ["characters[0].snippet 必须是字符串"]

    def test_character_value_must_be_non_empty_object(self):
        assert ib.validate_extraction({"characters": [{"name": "甲"}]}) == ["characters[0].value 必须是非空对象"]
        assert ib.validate_extraction({"characters": [{"name": "甲", "value": {}}]}) == [
            "characters[0].value 必须是非空对象"
        ]
        assert ib.validate_extraction({"characters": [{"name": "甲", "value": ["x"]}]}) == [
            "characters[0].value 必须是非空对象"
        ]

    def test_world_value_shapes(self):
        for value in (None, "", {}, []):
            problems = ib.validate_extraction({"world": [{"name": "甲", "value": value}]})
            assert problems == ["world[0].value 不能为空"], value
        problems = ib.validate_extraction({"world": [{"name": "甲", "value": 42}]})
        assert problems == ["world[0].value 必须是对象 / 字符串 / 数组"]
        for value in ("文本", {"概述": "x"}, ["a"]):
            assert ib.validate_extraction({"world": [{"name": "甲", "value": value}]}) == [], value

    def test_timeline_value_and_chapter(self):
        assert ib.validate_extraction({"timeline": [{"name": "事", "value": "不是对象"}]}) == [
            "timeline[0].value 必须是对象"
        ]
        assert ib.validate_extraction({"timeline": [{"name": "事", "value": {}}]}) == [], "chapter 缺省按 1 处理"
        for bad in (0, -1, "abc", True, 1.5, None):
            problems = ib.validate_extraction({"timeline": [{"name": "事", "value": {"chapter": bad}}]})
            assert problems == ["timeline[0].value.chapter 必须是正整数"], bad
        assert ib.validate_extraction({"timeline": [{"name": "事", "value": {"chapter": "12"}}]}) == []

    def test_timeline_characters_must_be_string_list(self):
        assert ib.validate_extraction({"timeline": [{"name": "事", "value": {"characters": "张三"}}]}) == [
            "timeline[0].value.characters 必须是字符串数组"
        ]
        assert ib.validate_extraction({"timeline": [{"name": "事", "value": {"characters": ["张三", 1]}}]}) == [
            "timeline[0].value.characters 必须是字符串数组"
        ]
        assert ib.validate_extraction({"timeline": [{"name": "事", "value": {"characters": ["张三"]}}]}) == []

    def test_collects_all_problems_at_once(self):
        problems = ib.validate_extraction(
            {"characters": [{"name": ""}], "world": "不是数组", "timeline": [{"name": "事", "value": {"chapter": 0}}]}
        )
        assert len(problems) == 3

    def test_unknown_top_level_keys_are_ignored(self):
        payload = _good_payload()
        payload["notes"] = "模型多写的键不该算错"
        assert ib.validate_extraction(payload) == []


class TestParseExtraction:
    def test_blank_or_non_string(self):
        assert ib.parse_extraction(None) == (None, ["AI 没有返回内容"])
        assert ib.parse_extraction("   ") == (None, ["AI 没有返回内容"])
        assert ib.parse_extraction(123) == (None, ["AI 没有返回内容"])

    def test_junk_text(self):
        data, problems = ib.parse_extraction("这是一段完全不是 JSON 的话")
        assert data is None
        assert problems == ["AI 返回的内容无法解析为 JSON"]

    def test_valid_json_with_fence(self):
        raw = "```json\n" + _good_reply() + "\n```"
        data, problems = ib.parse_extraction(raw)
        assert problems == []
        assert data["characters"][0]["name"] == "张三"

    def test_parsed_but_invalid_shape(self):
        data, problems = ib.parse_extraction('{"characters": "坏"}')
        assert isinstance(data, dict)
        assert problems == ["characters 必须是数组"]

    def test_top_level_array_is_rejected_before_validation(self):
        """`parse_json_response` 不拒顶层数组（解析契约），调用点必须自己守卫。"""
        data, problems = ib.parse_extraction('["a", "b"]')
        assert data is None
        assert problems == ["顶层必须是 JSON 对象，实际是 list"]


# ====================================================================== 条目归一


class TestExtractItems:
    def test_normalizes_all_three_kinds(self):
        items = ib.extract_items(_good_payload())

        assert [item["id"] for item in items] == [
            "character:张三",
            "world:修炼体系",
            "timeline:2:张三离乡",
        ]
        assert all(item["status"] == ib.STATUS_PENDING for item in items)
        assert all(item["conflict"] is None and item["duplicate"] is False for item in items)
        assert items[0]["value"] == {"gender": "男", "age": 25, "personality": "寡言", "background": "渔村少年"}
        assert items[1]["value"] == {"概述": "炼气、筑基、金丹三境"}
        assert items[2]["value"] == {
            "chapter": 2,
            "characters": ["张三"],
            "location": "青石渡",
            "story_time": "初春",
            "arc": "",
            "type": "story",
        }

    def test_world_value_is_detached_from_input(self):
        payload = _good_payload()
        items = ib.extract_items(payload)
        items[1]["value"]["概述"] = "改过"
        assert payload["world"][0]["value"]["概述"] == "炼气、筑基、金丹三境"

    def test_skips_malformed_entries(self):
        items = ib.extract_items(
            {
                "characters": ["文本", {"name": ""}, {"name": "甲", "value": {"a": 1}}],
                "world": "不是数组",
                "timeline": [{"name": "事", "value": "不是对象"}],
            }
        )
        assert [item["id"] for item in items] == ["character:甲", "timeline:1:事"]
        assert items[1]["value"]["chapter"] == 1

    def test_non_mapping_payload_returns_empty(self):
        assert ib.extract_items(None) == []
        assert ib.extract_items("x") == []

    def test_timeline_chapter_and_cast_are_normalized(self):
        items = ib.extract_items(
            {
                "timeline": [
                    {"name": "早期", "value": {"chapter": "3", "characters": [" 甲 ", "", 5], "type": " "}},
                    {"name": "坏章", "value": {"chapter": "abc"}},
                    {"name": "布尔章", "value": {"chapter": True}},
                    {"name": "负章", "value": {"chapter": -5}},
                    {"name": "零章", "value": {"chapter": 0}},
                ]
            }
        )
        by_name = {item["name"]: item for item in items}
        assert by_name["早期"]["value"] == {
            "chapter": 3,
            "characters": ["甲", "5"],
            "location": "",
            "story_time": "",
            "arc": "",
            "type": "story",
        }
        for name in ("坏章", "布尔章", "负章", "零章"):
            assert by_name[name]["value"]["chapter"] == 1, name
            assert by_name[name]["value"]["characters"] == []

    def test_timeline_non_dict_characters_ignored(self):
        items = ib.extract_items({"timeline": [{"name": "事", "value": {"characters": "张三"}}]})
        assert items[0]["value"]["characters"] == []

    def test_snippet_is_trimmed_and_ellipsized(self):
        long_text = "字" * 260
        items = ib.extract_items({"characters": [{"name": "甲", "value": {"a": 1}, "snippet": f"  {long_text}  "}]})
        assert items[0]["snippet"].endswith("…")
        assert len(items[0]["snippet"]) == ib._SNIPPET_LIMIT + 1

    def test_same_name_in_one_batch_is_merged(self):
        items = ib.extract_items(
            {
                "characters": [
                    {"name": "甲", "value": {"gender": "男", "age": 20}, "snippet": ""},
                    {"name": "甲", "value": {"age": 99, "weapon": "刀"}, "snippet": "持刀而立"},
                ],
                "world": [{"name": "设定", "value": "旧"}, {"name": "设定", "value": "新"}],
                "timeline": [
                    {"name": "事", "value": {"chapter": 1}},
                    {"name": "事", "value": {"chapter": 1, "location": "别处"}},
                ],
            }
        )
        assert len(items) == 3
        char = items[0]
        assert char["value"] == {"gender": "男", "age": 20, "weapon": "刀"}, "先到的字段为准，后到的补缺"
        assert char["snippet"] == "持刀而立", "第一条没片段就取后面的"
        assert items[1]["value"] == "旧", "世界观同键保留第一条"
        assert items[2]["value"]["location"] == "", "时间线同 (章, 事件) 保留第一条"


# ====================================================================== 冲突探针 / 回执


class TestProbeExisting:
    def test_new_items_have_no_conflict(self):
        items = ib.extract_items(_good_payload())
        assert ib.probe_existing(items, characters={}, settings={}, timeline_events=[]) is not None
        assert all(item["conflict"] is None and item["duplicate"] is False for item in items)

    def test_identical_existing_marks_duplicate_not_conflict(self):
        items = ib.extract_items(_good_payload())
        payload = _good_payload()
        ib.probe_existing(
            items,
            characters={"张三": dict(payload["characters"][0]["value"])},
            settings={"修炼体系": {"概述": "炼气、筑基、金丹三境"}},
            timeline_events=[{"chapter": 2, "event": " 张三离乡 "}],
        )
        assert all(item["conflict"] is None for item in items)
        assert [item["duplicate"] for item in items] == [True, True, True]

    def test_different_existing_marks_conflict_with_both_values(self):
        items = ib.extract_items(_good_payload())
        ib.probe_existing(
            items,
            characters={"张三": {"gender": "女", "age": 18}},
            settings={"修炼体系": "另一种说法"},
            timeline_events=[{"chapter": 9, "event": "别的事"}],
        )
        char, world, timeline = items
        assert char["conflict"] == {
            "existing": {"gender": "女", "age": 18},
            "incoming": {"gender": "男", "age": 25, "personality": "寡言", "background": "渔村少年"},
        }
        assert char["duplicate"] is False
        assert world["conflict"]["existing"] == "另一种说法"
        assert timeline["conflict"] is None and timeline["duplicate"] is False

    def test_tolerates_messy_existing_timeline(self):
        items = ib.extract_items(_good_payload())
        ib.probe_existing(
            items,
            timeline_events=["不是字典", {"chapter": "x", "event": "事"}, {"chapter": "2", "event": "张三离乡"}],
        )
        assert items[2]["duplicate"] is True, "chapter 是字符串也要能比"

    def test_timeline_probe_handles_bad_value_and_defaults(self):
        """手工构造的回执（value 不是对象 / 缺 chapter）也要能核对，不崩。"""
        items = [
            {"id": "timeline:1:甲", "kind": "timeline", "name": "甲", "value": "坏掉的值"},
            {"id": "timeline:1:乙", "kind": "timeline", "name": "乙", "value": {"chapter": "坏"}},
        ]
        ib.probe_existing(items, timeline_events=[{"chapter": 1, "event": "乙"}])
        assert items[0]["duplicate"] is False
        assert items[1]["duplicate"] is True

    def test_none_inputs_treated_as_empty_store(self):
        items = ib.extract_items(_good_payload())
        ib.probe_existing(items)
        assert all(item["conflict"] is None and not item["duplicate"] for item in items)


class TestReceipt:
    def test_build_receipt_shape(self):
        receipt = ib.build_receipt(
            _good_payload(),
            title="旧书",
            source={"path": "x.txt", "chars": 10},
            created_at="2026-12-15T10:00:00",
        )
        assert receipt["version"] == ib.RECEIPT_VERSION
        assert receipt["title"] == "旧书"
        assert receipt["source"] == {"path": "x.txt", "chars": 10}
        assert receipt["created_at"] == "2026-12-15T10:00:00"
        assert len(receipt["items"]) == 3

    def test_build_receipt_defaults(self):
        receipt = ib.build_receipt(_good_payload())
        assert receipt["title"] == ""
        assert receipt["source"] == {}
        assert receipt["created_at"], "没给时间就自己盖一个"

    def test_item_counts(self):
        receipt = {
            "items": [
                {"status": "pending"},
                {"status": "pending", "conflict": {"existing": 1, "incoming": 2}},
                {"status": "approved", "applied": True},
                {"status": "rejected", "duplicate": True},
                {"status": "奇怪状态"},
                "不是字典",
            ]
        }
        assert ib.item_counts(receipt) == {
            "total": 5,
            "pending": 2,
            "approved": 1,
            "rejected": 1,
            "conflict": 1,
            "duplicate": 1,
            "applied": 1,
        }

    def test_item_counts_handles_missing(self):
        assert ib.item_counts(None)["total"] == 0
        assert ib.item_counts({})["total"] == 0

    def test_find_item_and_pending_path(self, tmp_path):
        receipt = {"items": [{"id": "a"}, {"id": "b"}, "噪声"]}
        assert ib.find_item(receipt, "b") == {"id": "b"}
        assert ib.find_item(receipt, "c") is None
        assert ib.find_item(None, "a") is None
        assert ib.pending_path(tmp_path) == tmp_path / ib.PENDING_FILENAME


# ====================================================================== 抽取（AI + 重试 + 落盘）


class TestExtract:
    def test_empty_text_refused(self, tmp_path):
        book, ai, _memory, _logs = _make_book(tmp_path, [_good_reply()])
        result = book.extract("   ")
        assert result == {"ok": False, "error": "没有可抽取的正文", "attempts": 0}
        assert ai.calls == []

    def test_missing_ai_client(self, tmp_path):
        book = ib.ImportBook(None, MemoryManager(tmp_path))
        result = book.extract("正文")
        assert result["ok"] is False
        assert "AI 客户端" in result["error"]

    def test_valid_reply_writes_receipt(self, tmp_path):
        book, ai, memory, logs = _make_book(tmp_path, [_good_reply()])

        result = book.extract("张三蹲在船头补网。", title="旧书", source={"path": "旧书.txt"})

        assert result["ok"] is True
        assert result["attempts"] == 1
        assert result["replaced"] is False
        assert result["counts"]["total"] == 3 and result["counts"]["pending"] == 3
        assert Path(result["path"]) == tmp_path / "pending_import.json"
        on_disk = json.loads((tmp_path / "pending_import.json").read_text(encoding="utf-8"))
        assert on_disk["title"] == "旧书"
        assert on_disk["source"] == {"path": "旧书.txt"}
        assert [item["id"] for item in on_disk["items"]] == [
            "character:张三",
            "world:修炼体系",
            "timeline:2:张三离乡",
        ]
        # 抽取本身不改任何库数据
        assert memory.get_characters() == {}
        assert memory.get_settings() == {}
        assert memory.get_timeline() == []
        # 发给模型的是系统提示词 + 用户消息，带正文
        call = ai.calls[0]
        assert call["system"] == ib.EXTRACTION_SYSTEM
        assert call["kwargs"]["max_tokens"] == ib.MAX_EXTRACT_TOKENS
        assert "张三蹲在船头补网。" in call["messages"][0]["content"]
        assert any("抽取完成" in message for message in logs)

    def test_existing_names_go_into_the_prompt(self, tmp_path):
        book, ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        memory.update_character("老张", {"gender": "男"})

        assert book.extract("正文")["ok"] is True

        assert "老张" in ai.calls[0]["messages"][0]["content"]

    def test_existing_store_marks_conflicts_in_receipt(self, tmp_path):
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        memory.update_character("张三", {"gender": "女"})
        memory.save_settings({"修炼体系": "另一种说法"})

        result = book.extract("正文")

        items = result["receipt"]["items"]
        assert items[0]["conflict"]["existing"] == {"gender": "女"}
        assert items[1]["conflict"]["existing"] == "另一种说法"
        assert result["counts"]["conflict"] == 2

    def test_second_extract_replaces_previous_receipt(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path, [_good_reply(), _good_reply()])
        assert book.extract("第一次")["replaced"] is False
        second = book.extract("第二次")
        assert second["replaced"] is True
        assert len(book.load_receipt()["items"]) == 3

    def test_retry_once_with_error_feedback(self, tmp_path):
        book, ai, _memory, logs = _make_book(tmp_path, ['{"characters": "应该是数组"}', _good_reply()])

        result = book.extract("正文")

        assert result["ok"] is True
        assert result["attempts"] == 2
        assert len(ai.calls) == 2
        retry_messages = ai.calls[1]["messages"]
        assert [m["role"] for m in retry_messages] == ["user", "assistant", "user"]
        assert retry_messages[1]["content"] == '{"characters": "应该是数组"}'
        assert "characters 必须是数组" in retry_messages[2]["content"]
        assert any("重试" in message for message in logs)
        assert (tmp_path / "pending_import.json").exists()

    def test_invalid_twice_writes_nothing(self, tmp_path):
        book, ai, _memory, logs = _make_book(tmp_path, ["完全不是 JSON", '{"world": "坏"}'])

        result = book.extract("正文")

        assert result["ok"] is False
        assert result["attempts"] == 2
        assert "未通过校验" in result["error"]
        assert result["problems"] == ["world 必须是数组"]
        assert len(ai.calls) == 2
        assert not (tmp_path / "pending_import.json").exists(), "校验失败绝不能落盘"
        assert any("校验未通过" in message for message in logs)

    def test_ai_exception_is_reported_not_raised(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path, [RuntimeError("401 未授权")])

        result = book.extract("正文")

        assert result["ok"] is False
        assert "调用 AI 失败" in result["error"] and "401" in result["error"]
        assert not (tmp_path / "pending_import.json").exists()

    def test_ai_returns_none(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path, [None])
        result = book.extract("正文")
        assert result == {"ok": False, "error": "AI 没有返回内容", "attempts": 1}

    def test_retry_ai_failure_reports_error(self, tmp_path):
        book, ai, _memory, _logs = _make_book(tmp_path, ['{"characters": "坏"}', RuntimeError("连接被重置")])
        result = book.extract("正文")
        assert result["ok"] is False
        assert result["attempts"] == 2
        assert result["problems"] == ["characters 必须是数组"]
        assert "调用 AI 失败" in result["error"]
        assert len(ai.calls) == 2

    def test_valid_json_but_not_object_treated_as_problem(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path, ["[1, 2, 3]", "[1, 2, 3]"])
        result = book.extract("正文")
        assert result["ok"] is False
        assert result["attempts"] == 2
        assert "顶层必须是 JSON 对象" in result["error"]


class TestExtractFile:
    def test_reads_file_then_extracts(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path, [_good_reply()])
        src = tmp_path / "旧稿.txt"
        src.write_text("张三蹲在船头补网，一句话也不说。", encoding="utf-8")

        result = book.extract_file(src)

        assert result["ok"] is True
        assert result["receipt"]["title"] == "旧稿"
        assert result["receipt"]["source"]["path"] == str(src)
        assert result["receipt"]["source"]["chars"] == len("张三蹲在船头补网，一句话也不说。")
        assert result["receipt"]["source"]["truncated"] is False

    def test_title_override_and_truncation_flag(self, tmp_path):
        book, ai, _memory, _logs = _make_book(tmp_path, [_good_reply()])
        src = tmp_path / "旧稿.txt"
        src.write_text("字" * 100, encoding="utf-8")

        result = book.extract_file(src, title="自定义书名", max_chars=10)

        assert result["ok"] is True
        assert result["receipt"]["title"] == "自定义书名"
        assert result["receipt"]["source"]["truncated"] is True
        assert result["receipt"]["source"]["chars"] == 10
        assert result["receipt"]["source"]["source_chars"] == 100
        assert "字" * 100 not in ai.calls[0]["messages"][0]["content"]

    def test_unreadable_file_fails_without_calling_ai(self, tmp_path):
        book, ai, _memory, _logs = _make_book(tmp_path, [_good_reply()])

        result = book.extract_file(tmp_path / "不存在.txt")

        assert result["ok"] is False
        assert "找不到文件" in result["error"]
        assert result["attempts"] == 0
        assert ai.calls == []


class TestReceiptStorage:
    def test_load_missing_returns_none(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path)
        assert book.receipt_path == tmp_path / "pending_import.json"
        assert book.load_receipt() is None

    def test_load_corrupt_returns_none(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path)
        (tmp_path / "pending_import.json").write_text("{ 坏掉", encoding="utf-8")
        assert book.load_receipt() is None

    def test_load_wrong_shape_returns_none(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path)
        (tmp_path / "pending_import.json").write_text('{"items": "不是数组"}', encoding="utf-8")
        assert book.load_receipt() is None

    def test_load_null_returns_none(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path)
        (tmp_path / "pending_import.json").write_text("null", encoding="utf-8")
        assert book.load_receipt() is None

    def test_snapshot_survives_broken_store(self, tmp_path):
        """现有库读崩了也只按空库处理（少标冲突），不能把抽取整个弄挂。"""
        book, ai, memory, _logs = _make_book(tmp_path, [_good_reply(), _good_reply()])

        def boom(*_a, **_kw):
            raise RuntimeError("坏了")

        memory.get_characters = boom
        memory.get_settings = boom
        memory.get_timeline = boom

        assert book.extract("正文")["ok"] is True
        assert book._existing_names() == []
        # 再抽一次走 `_existing_snapshot` 的三条兜底
        assert book.extract("正文")["ok"] is True
        assert len(ai.calls) == 2


# ====================================================================== 批准 / 拒绝


class TestReject:
    def test_reject_never_touches_store(self, tmp_path):
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")

        result = book.reject("character:张三")

        assert result["ok"] is True and result["already"] is False
        assert result["item"]["status"] == ib.STATUS_REJECTED
        assert memory.get_characters() == {}, "拒绝绝不能写角色"
        assert memory.get_settings() == {}
        assert memory.get_timeline() == []
        saved = book.load_receipt()
        assert ib.find_item(saved, "character:张三")["status"] == "rejected"
        assert ib.find_item(saved, "world:修炼体系")["status"] == "pending", "只动被拒的那条"

    def test_reject_twice_is_idempotent(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")
        book.reject("world:修炼体系")
        again = book.reject("world:修炼体系")
        assert again == {"ok": True, "already": True, "item": again["item"]}

    def test_reject_missing_receipt(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path)
        assert book.reject("character:张三") == {"ok": False, "error": "没有待审的导入回执"}

    def test_reject_unknown_item_and_approved_item(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")

        missing = book.reject("character:查无此人")
        assert missing["ok"] is False and "没有条目" in missing["error"]

        assert book.approve("character:张三")["ok"] is True
        refused = book.reject("character:张三")
        assert refused["ok"] is False and "已批准" in refused["error"]


class TestApprove:
    def test_approve_writes_character_and_marks_receipt(self, tmp_path):
        book, _ai, memory, logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")

        result = book.approve("character:张三")

        assert result["ok"] is True and result["applied"] is True
        assert result["already"] is False
        assert result["note"] == "已写入角色档案"
        assert memory.get_characters() == {
            "张三": {"gender": "男", "age": 25, "personality": "寡言", "background": "渔村少年"}
        }
        saved = ib.find_item(book.load_receipt(), "character:张三")
        assert saved["status"] == ib.STATUS_APPROVED
        assert saved["applied"] is True
        assert saved["decision"] == ""
        assert saved["applied_at"] and saved["updated_at"]
        assert any("已批准" in message for message in logs)

    def test_approve_twice_is_idempotent(self, tmp_path):
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")
        first = book.approve("character:张三")

        # 换一个实例重新读盘 —— 模拟"下一次打开面板再点一次"
        again = ib.ImportBook(None, memory).approve("character:张三")

        assert first["applied"] is True
        assert again["ok"] is True and again["already"] is True and again["applied"] is True
        assert "未重复写入" in again["note"]
        assert list(memory.get_characters()) == ["张三"]

    def test_approve_world_writes_settings(self, tmp_path):
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")

        result = book.approve("world:修炼体系")

        assert result["ok"] is True and result["applied"] is True
        assert memory.get_settings() == {"修炼体系": {"概述": "炼气、筑基、金丹三境"}}

    def test_approve_world_from_corrupt_settings(self, tmp_path, monkeypatch):
        """`settings.json` 里是脏数据（不是对象）时按空底座写入，不能崩。"""
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")
        saved: list[dict] = []
        monkeypatch.setattr(memory, "get_settings", lambda: ["脏数据"])
        monkeypatch.setattr(memory, "save_settings", saved.append)

        result = book.approve("world:修炼体系")

        assert result["ok"] is True and result["applied"] is True
        assert saved == [{"修炼体系": {"概述": "炼气、筑基、金丹三境"}}]

    def test_approve_timeline_writes_event(self, tmp_path):
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")

        result = book.approve("timeline:2:张三离乡")

        assert result["ok"] is True and result["applied"] is True
        events = memory.get_timeline()
        assert len(events) == 1
        event = events[0]
        assert event["chapter"] == 2
        assert event["event"] == "张三离乡"
        assert event["characters"] == ["张三"]
        assert event["location"] == "青石渡"
        assert event["story_time"] == "初春"
        assert event["source"] == "import"
        assert event["confidence"] == "low"
        assert event["type"] == "story"

    def test_timeline_not_duplicated_after_approval(self, tmp_path):
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")
        book.approve("timeline:2:张三离乡")

        again = ib.ImportBook(None, memory).approve("timeline:2:张三离乡")
        # 再抽一遍同样的书：条目应被标成 duplicate，批准也不会重复写事件
        second_ai = _FakeAI([_good_reply()])
        book2 = ib.ImportBook(second_ai, memory)
        second = book2.extract("正文")
        timeline_item = ib.find_item(second["receipt"], "timeline:2:张三离乡")
        assert timeline_item["duplicate"] is True
        after = book2.approve("timeline:2:张三离乡")

        assert again["already"] is True
        assert after["ok"] is True and after["applied"] is False
        assert "已有相同内容" in after["note"]
        assert len(memory.get_timeline()) == 1, "时间线不能因重复批准多出事件"

    def test_duplicate_character_not_rewritten(self, tmp_path):
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        memory.update_character("张三", {"gender": "男", "age": 25, "personality": "寡言", "background": "渔村少年"})
        book.extract("正文")

        item = ib.find_item(book.load_receipt(), "character:张三")
        assert item["duplicate"] is True

        result = book.approve("character:张三")
        assert result["ok"] is True and result["applied"] is False
        assert "已有相同内容" in result["note"]
        assert memory.get_characters()["张三"]["gender"] == "男"

    def test_conflict_requires_choice(self, tmp_path):
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        memory.update_character("张三", {"gender": "女", "age": 18})
        book.extract("正文")

        blocked = book.approve("character:张三")

        assert blocked["ok"] is False
        assert "冲突" in blocked["error"]
        assert blocked["conflict"]["existing"] == {"gender": "女", "age": 18}
        assert blocked["item"]["status"] == ib.STATUS_PENDING
        assert memory.get_characters()["张三"] == {"gender": "女", "age": 18}, "没选就不能动旧值"
        assert ib.find_item(book.load_receipt(), "character:张三")["status"] == "pending"

    def test_conflict_keep_old(self, tmp_path):
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        memory.update_character("张三", {"gender": "女", "age": 18})
        book.extract("正文")

        result = book.approve("character:张三", choice="old")

        assert result["ok"] is True and result["applied"] is False
        assert result["note"] == "按你的选择保留旧值"
        assert memory.get_characters()["张三"] == {"gender": "女", "age": 18}
        saved = ib.find_item(book.load_receipt(), "character:张三")
        assert saved["status"] == "approved" and saved["decision"] == "old" and saved["applied"] is False

    def test_conflict_use_new(self, tmp_path):
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        memory.update_character("张三", {"gender": "女", "age": 18})
        book.extract("正文")

        result = book.approve("character:张三", choice="new")

        assert result["ok"] is True and result["applied"] is True
        assert memory.get_characters()["张三"] == {
            "gender": "男",
            "age": 25,
            "personality": "寡言",
            "background": "渔村少年",
        }
        saved = ib.find_item(book.load_receipt(), "character:张三")
        assert saved["decision"] == "new" and saved["applied"] is True

    def test_conflict_world_use_new(self, tmp_path):
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        memory.save_settings({"修炼体系": "旧说法"})
        book.extract("正文")

        assert book.approve("world:修炼体系")["ok"] is False
        result = book.approve("world:修炼体系", choice="new")
        assert result["ok"] is True and result["applied"] is True
        assert memory.get_settings()["修炼体系"] == {"概述": "炼气、筑基、金丹三境"}

    def test_conflict_detected_at_approval_time(self, tmp_path):
        """回执生成后库变了 —— 批准那一刻要重新核对，不能拿过期回执硬写。"""
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")
        assert ib.find_item(book.load_receipt(), "character:张三")["conflict"] is None
        memory.update_character("张三", {"gender": "女"})

        blocked = book.approve("character:张三")

        assert blocked["ok"] is False and "冲突" in blocked["error"]
        assert blocked["conflict"]["existing"] == {"gender": "女"}
        assert ib.find_item(book.load_receipt(), "character:张三")["conflict"] is not None
        assert memory.get_characters()["张三"] == {"gender": "女"}

    def test_unknown_choice_rejected(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")
        result = book.approve("character:张三", choice="随便")
        assert result["ok"] is False
        assert "未知选择" in result["error"]

    def test_choice_ignored_when_no_conflict(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")
        result = book.approve("character:张三", choice="new")
        assert result["ok"] is True and result["applied"] is True

    def test_approve_missing_receipt_or_item(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path)
        assert book.approve("character:张三") == {"ok": False, "error": "没有待审的导入回执"}

        other = tmp_path / "b"
        other.mkdir()
        book2, _ai2, _m2, _l2 = _make_book(other, [_good_reply()])
        book2.extract("正文")
        assert book2.approve("character:查无此人") == {"ok": False, "error": "回执里没有条目：character:查无此人"}

    def test_approve_rejected_item_refused(self, tmp_path):
        book, _ai, _memory, _logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")
        book.reject("character:张三")
        result = book.approve("character:张三")
        assert result["ok"] is False and "已被拒绝" in result["error"]

    def test_write_failure_keeps_item_pending(self, tmp_path, monkeypatch):
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")

        def boom(_mutator):
            raise RuntimeError("角色档案损坏，拒绝写入")

        monkeypatch.setattr(memory, "mutate_characters", boom)

        result = book.approve("character:张三")

        assert result["ok"] is False
        assert "写入失败" in result["error"] and "角色档案损坏" in result["error"]
        saved = ib.find_item(book.load_receipt(), "character:张三")
        assert saved["status"] == "pending" and saved["applied"] is False

    def test_unknown_kind_is_reported_not_written(self, tmp_path):
        book, _ai, memory, _logs = _make_book(tmp_path)
        receipt = {
            "version": 1,
            "items": [
                {
                    "id": "alien:1",
                    "kind": "alien",
                    "name": "外星条目",
                    "value": {},
                    "snippet": "",
                    "status": "pending",
                    "conflict": None,
                    "duplicate": False,
                    "decision": "",
                    "applied": False,
                    "applied_at": "",
                    "updated_at": "",
                }
            ],
        }
        (tmp_path / "pending_import.json").write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")

        result = book.approve("alien:1")

        assert result["ok"] is True and result["applied"] is False
        assert "未知条目类型" in result["note"]
        assert memory.get_characters() == {}

    def test_approve_all_three_kinds_in_one_session(self, tmp_path):
        """一条条批准完整走一遍：角色 / 世界观 / 时间线都能落到位。"""
        book, _ai, memory, _logs = _make_book(tmp_path, [_good_reply()])
        book.extract("正文")
        for item_id in ("character:张三", "world:修炼体系", "timeline:2:张三离乡"):
            assert book.approve(item_id)["applied"] is True
        counts = ib.item_counts(book.load_receipt())
        assert counts["approved"] == 3 and counts["pending"] == 0 and counts["applied"] == 3
        assert "张三" in memory.get_characters()
        assert "修炼体系" in memory.get_settings()
        assert len(memory.get_timeline()) == 1


class TestDefaultLog:
    def test_book_without_log_callback_still_works(self, tmp_path):
        """不传 `log` 时默认回调是空函数 —— 默认路径也得能走完批准流程。"""
        memory = MemoryManager(tmp_path)
        book = ib.ImportBook(_FakeAI([_good_reply()]), memory)
        assert book.extract("正文")["ok"] is True
        assert book.approve("character:张三")["ok"] is True
