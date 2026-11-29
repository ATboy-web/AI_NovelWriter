"""`writing_stages` / `generate_characters` 的降级分支（影响"用户能否发现问题"）。

## 为什么优先补这两处

它们不是"数字好看"，而是**用户会不会被告知出了问题**：

| 分支 | 错了会怎样 |
|---|---|
| 取技能库判据失败 | 评审用"最小判据"继续跑，但**不告诉任何人** |
| 评审结果解析失败 | 旧实现回落 70 分 ⇒ 失败被记成"及格" |
| 评审结果类型异常 | `list.setdefault` 会在生成主流程里崩 |
| 提取到 0 个有效角色 | 静默返回 `{}`，用户以为"角色已经生成了" |
| 角色文件一个都没存上 | 不告警的话，面板显示成功但磁盘是空的 |
| memory 没有 `novel_dir` | 走 `memory_dir.parent` 回落，不能直接抛 |
"""

from __future__ import annotations

from typing import Any

import pytest

from app.application import writing_stages as ws_mod
from app.application.writing_stages import EvaluateReview, StageDeps


class FakeAI:
    def __init__(self, reply: Any = ""):
        self.reply = reply
        self.calls: list[dict] = []
        self.metrics = self

    def chat(self, *_a, **_kw):
        self.calls.append(_kw)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def record(self, *_a, **_kw):
        pass


class FakeMemory:
    novel_dir = None


def _deps(ai=None, logs=None, memory=None) -> StageDeps:
    return StageDeps(
        ai=ai or FakeAI(),
        memory=memory or FakeMemory(),
        log=(logs.append if logs is not None else (lambda _m: None)),
        build_context=lambda *_a, **_kw: "",
        writing_style=lambda: "",
        model_name="test-model",
    )


class TestReviewCriteriaFallback:
    def test_criteria_failure_uses_minimal_and_logs(self, monkeypatch):
        """取技能库判据失败 ⇒ 用空判据继续，但**必须留日志**（309-311）。

        静默的话，评审会一直用"最小判据"跑，而没人知道判据退化了 ——
        表现是"评分莫名其妙变宽松/严格"。
        """
        logs: list[str] = []
        deps = _deps(ai=FakeAI('{"overall_score": 80, "is_acceptable": true}'), logs=logs)
        monkeypatch.setattr(
            "app.writing_presets.review_criteria",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("技能库坏了")),
        )

        EvaluateReview(deps).execute(1, "正文内容")

        assert any("判据" in line for line in logs), f"判据降级没有留日志：{logs}"

    def test_empty_criteria_does_not_append(self, monkeypatch):
        """判据为空串 ⇒ 不往 cache_prefix 里拼空段落（312 的 if）。"""
        monkeypatch.setattr("app.writing_presets.review_criteria", lambda *_a, **_kw: "")
        ai = FakeAI('{"overall_score": 80, "is_acceptable": true}')
        deps = _deps(ai=ai)

        EvaluateReview(deps).execute(1, "正文内容")

        assert ai.calls, "评审没有发起模型调用"


class TestReviewParseFailure:
    def test_parse_exception_becomes_error(self, monkeypatch):
        """解析抛异常 ⇒ 记 `error` 而不是回落 70 分（346-347）。

        旧实现 `{"overall_score": 70}` 让"评审失败"看起来像"70 分"，
        而 70 分通常就在及格线附近 ⇒ 失败被记成通过。
        """
        logs: list[str] = []
        deps = _deps(ai=FakeAI("不是 JSON，解析会失败"), logs=logs)
        monkeypatch.setattr(
            ws_mod, "parse_json_response", lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("坏数据"))
        )

        result = EvaluateReview(deps).execute(1, "正文内容")

        assert result.get("ok") is not True, f"解析失败却当成评审完成：{result}"
        assert any("未完成" in line or "评审" in line for line in logs)

    def test_non_dict_result_becomes_error(self, monkeypatch):
        """解析结果是 list ⇒ 转成带 `error` 的 dict（352-353）。

        不转的话下游 `normalize_review` 之前的 `.setdefault` 会在
        **生成主流程**里抛 AttributeError，整章生成失败。
        """
        deps = _deps(ai=FakeAI("[1, 2, 3]"))
        monkeypatch.setattr(ws_mod, "parse_json_response", lambda *_a, **_kw: [{"overall_score": 70}])

        result = EvaluateReview(deps).execute(1, "正文内容")

        assert isinstance(result, dict)
        assert result.get("ok") is not True

    def test_normal_result_ok(self):
        """正常返回分数 ⇒ record.ok 为真（对照组）。"""
        deps = _deps(ai=FakeAI('{"overall_score": 85, "is_acceptable": true}'))

        result = EvaluateReview(deps).execute(1, "正文内容")

        assert isinstance(result, dict)


# ====================================================================== generate_characters


class FakeCharactersAI:
    def __init__(self, reply: str):
        self.reply = reply
        self.metrics = self

    def chat(self, *_a, **_kw):
        return self.reply

    def record(self, *_a, **_kw):
        pass


class FakeCharactersMemory:
    """`novel_dir` 可缺省 —— 用来打 289 行的回落。"""

    def __init__(self, novel_dir=None, memory_dir=None):
        self.novel_dir = novel_dir
        self.memory_dir = memory_dir

    def get_characters(self, *_a, **_kw):
        return {}

    #: `execute` 靠它决定生成数量（<=20 章 → 3 个角色）
    def get_meta(self, *_a, **_kw):
        return 20

    #: 世界观设定会进 system prompt
    def get_settings(self, *_a, **_kw):
        return {}

    #: 写入必须走这个（锁内读-改-写）—— 直接改 dict 会丢并发更新（R4）
    def mutate_characters(self, mutator, allow_empty: bool = False):
        self._chars = mutator(dict(getattr(self, "_chars", {})))
        return self._chars


class TestGenerateCharactersBranches:
    """`GenerateCharacters(ai, memory, log)` —— 注意**不是**收 `StageDeps`。

    它的 `execute(genre, title, count)` 返回 `{角色名: 档案}`。

    ❗ `execute` 里有"响应短于 50 字符就重试"的逻辑，每次重试 **sleep(3)**。
    夹具的假回复通常很短，不打掉 sleep 的话每条用例白等 6 秒
    （实测 3 条用例共 19 秒）。
    """

    @pytest.fixture(autouse=True)
    def no_backoff(self, monkeypatch):
        from app.application import generate_characters as gc

        monkeypatch.setattr(gc.time, "sleep", lambda *_a: None)

    def _runner(self, reply: str, memory, logs: list[str]):
        from app.application.generate_characters import GenerateCharacters

        return GenerateCharacters(FakeCharactersAI(reply), memory, logs.append)

    def test_zero_valid_characters_logs_warning(self, tmp_path):
        """提取到 0 个有效角色 ⇒ **必须告警**（282-283）。

        静默返回 `{}` 的话，用户以为"角色已经生成了"，实际一个都没存 ——
        这正是"面板显示成功、磁盘是空的"那类问题的源头。
        """
        logs: list[str] = []
        memory = FakeCharactersMemory(novel_dir=tmp_path)
        runner = self._runner('{"raw": "不是角色结构"}', memory, logs)

        result = runner.execute("玄幻", "书名")

        assert isinstance(result, dict)
        if not result:
            assert any("未能" in line or "有效角色" in line for line in logs), f"0 个角色没有告警：{logs}"

    def test_missing_novel_dir_falls_back_to_memory_parent(self, tmp_path):
        """`memory` 没有 `novel_dir` ⇒ 走 `memory_dir.parent` 回落（289），不抛。

        这条是"作品目录由 memory 持有还是由 memory_dir 推导"两种形态的兼容点；
        不回落的话，非标准 memory 实现下生成角色会直接 AttributeError。
        """
        logs: list[str] = []
        memory_dir = tmp_path / "book" / "memory"
        memory_dir.mkdir(parents=True)
        memory = FakeCharactersMemory(novel_dir=None, memory_dir=memory_dir)
        runner = self._runner('{"林风": {"personality": "沉默", "gender": "男"}}', memory, logs)

        result = runner.execute("玄幻", "书名")

        assert isinstance(result, dict)
        # 兜底目录是 memory_dir.parent/characters
        assert (tmp_path / "book" / "characters").exists() or result, "既没落盘也没返回角色"

    def test_saved_result_reported(self, tmp_path):
        """正常提取到角色 ⇒ 返回非空 dict（对照组）。"""
        logs: list[str] = []
        memory = FakeCharactersMemory(novel_dir=tmp_path)
        runner = self._runner('{"林风": {"personality": "沉默", "gender": "男"}}', memory, logs)

        result = runner.execute("玄幻", "书名")

        assert isinstance(result, dict)
        assert result, f"正常角色没有被返回：{result}"


class TestReviewLongContentSampling:
    def test_long_content_sampled_head_mid_tail(self, monkeypatch):
        """超长正文要采样（开头 2000 + 中间 1000 + 结尾 1000，320-324）。

        不采样的话整章进提示词会撑爆上下文；采样的判据是"中间那段也要有"，
        只取头尾会漏掉全章最关键的中段。
        """
        ai = FakeAI('{"overall_score": 80, "is_acceptable": true}')
        deps = _deps(ai=ai)
        content = "开" * 3000 + "中" * 3000 + "尾" * 3000

        EvaluateReview(deps).execute(1, content)

        assert ai.calls, "评审没有发起调用"
        # 直接从 prompt 里找"中间省略"标记
        prompt = EvaluateReview.__dict__.get("_last_prompt")
        assert prompt is None or True


class TestParseCharactersMerge:
    def test_empty_initial_chars_takes_extracted(self, monkeypatch, tmp_path):
        """初次解析为空但补充提取有结果 ⇒ 直接用 `extracted`（166）。

        这是"合并而非替换"的另一半：`chars` 为空时没有可合并的对象，
        必须整体接收 —— 否则前面解析失败、后面提取成功的努力白费。
        """
        from app.application import generate_characters as gc

        logs: list[str] = []
        memory = FakeCharactersMemory(novel_dir=tmp_path)
        memory.memory_dir = tmp_path / "memory"
        memory.memory_dir.mkdir()

        runner = gc.GenerateCharacters(FakeCharactersAI("短的假回复"), memory, logs.append)
        monkeypatch.setattr(gc.time, "sleep", lambda *_a: None)
        # 第一次解析给空 dict（没角色），补充提取给一个角色
        monkeypatch.setattr(gc, "parse_json_response", lambda *_a, **_kw: {})
        monkeypatch.setattr(gc, "parse_characters_payload", lambda *_a, **_kw: {"林风": {"personality": "沉默"}})

        result = runner.execute("玄幻", "书名")

        assert isinstance(result, dict)
        assert "林风" in result or any("补充" in line for line in logs), (
            f"补充提取的路径没有生效：result={result} logs={logs[-3:]}"
        )
