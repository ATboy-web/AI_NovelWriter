"""四个写作阶段的用例实现（PlotDesigner / Writer / Reviewer / Editor）。

## 为什么从 `novel_agent.py` 搬出来

`novel_agent.py` 有 2800+ 行，其中"每个 Agent 怎么拼提示词、怎么校验返回"
是**可以直接被测试的纯编排逻辑**，却和历史悠久的 `NovelAgent` 混在一起：
想验"评审失败时分数必须是 None"，必须先造一个能动起来的 Agent。

搬出来之后，每个阶段是一个只有 `execute()` 的类，依赖通过 `StageDeps` 注入。

## 为什么依赖是 callable 而不是接口

`build_context`（动态上下文工程）与 `long_chapter`（分段续写）本身还有依赖
（memory 的 6 个读取方法、config 的上下文窗口）。把它们一起搬等于顺手重写
核心算法 —— 那是另一件事。这里只注入"能调用"的形态，等它们准备好了再搬。

## 契约由 `tests/test_novel_agent_five_stage_contract.py` 钉住（74 条）

那个文件在搬迁前后**一条都没改**，是这次结构改动的安全网：
- 评审失败 ⇒ `overall_score is None`（不许回落成 70 分）
- 评审抛异常 ⇒ 正文保留
- 修订稿不足原文一半 ⇒ 返回原文
- 正文/修订 `allow_reasoning_fallback=False`
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Dict

from app.domain.plot import normalize_plot_analysis
from app.parsing import parse_json_response

__all__ = [
    "AnalyzePlot",
    "BuildWorldScene",
    "EvaluateReview",
    "GenerateDraft",
    "ReviseDraft",
    "StageDeps",
]


@dataclass
class StageDeps:
    """阶段共享依赖。

    `log` 刻意是普通 callable（不是 logging 对象）—— 上层传进来的就是
    `NovelAgent.log`，它有自己的一套"往面板推一行"的语义。
    """

    ai: Any
    memory: Any
    log: Callable[[str], None]
    build_context: Callable[..., str]
    writing_style: Callable[[], str]
    long_chapter: Callable[..., str] | None = None
    #: 写进评审记录，用于"这条分数是哪个模型给的"
    model_name: str = ""
    #: 配置对象（读文风体检开关/题材阈值）；`None` 时按默认值（体检开启）
    config: Any = None
    #: 当前已启用的工具表（`NovelAgent.available_tools`）；`None` = 不向模型提供工具
    available_tools: Callable[[], list] | None = None
    #: 受治理的工具执行入口（`NovelAgent.call_tool`，预算 / 能力 / JSON 校验都在它里面）
    call_tool: Callable[..., dict] | None = None


class BuildWorldScene:
    def __init__(self, deps: StageDeps) -> None:
        self.deps = deps

    def execute(self, chapter_num: int, plot_analysis: Dict) -> str:
        """WorldBuilder：从作品设置里取出已知区域，拼成场景提示。"""
        settings = self.deps.memory.get_settings()
        if settings and isinstance(settings, dict):
            world = settings.get("world", {})
            if isinstance(world, dict):
                known = world.get("已知区域", [])
                # settings.json 是用户可编辑的，形状不可信：
                # - 写成字符串 ⇒ 当单个区域（否则 `join` 会把字逐字拆开）
                # - 写成 dict/数字 ⇒ 直接视为无（切片会抛 TypeError）
                if isinstance(known, str):
                    known = [known]
                if isinstance(known, (list, tuple)):
                    cleaned = [str(item).strip() for item in known[:3] if str(item).strip()]
                    if cleaned:
                        return f"世界观场景: {', '.join(cleaned)}"
        return ""


class AnalyzePlot:
    def __init__(self, deps: StageDeps) -> None:
        self.deps = deps

    def execute(self, chapter_num: int, title: str, outline: str) -> Dict:
        """PlotDesigner: 分析情节类型、节奏、伏笔"""
        if not outline or len(outline) < 10:
            if chapter_num <= 3:
                plot_type = "opening"
            elif chapter_num % 10 == 0:
                plot_type = "ending"
            else:
                plot_type = "writing"
            return {"type": plot_type, "pace": "medium", "foreshadowing": []}

        from app.prompt_library import TEMPLATES

        system = TEMPLATES["plot_designer"]
        prompt = f"第{chapter_num}章: {title}\n大纲: {outline[:500]}"
        try:
            response = self.deps.ai.chat(
                [{"role": "user", "content": prompt}], system=system, max_tokens=1000, thinking_enabled=False
            )
            # P2-7 收敛：此前这里是手写的「括号深度追踪 + 正则兜底」两段解析
            # （约 30 行，含 `import re`、两处 `re.sub` 尾逗号修复）。
            # 改为走全仓唯一实现 `parse_json_response`：其 Strategy 1（截取 `{…}`）/
            # Strategy 2（去 markdown 后截取）/ Strategy 3（字符串感知 + 朴素两种修复）
            # 是本处逻辑的**严格超集**，且额外覆盖单引号、弯引号、
            # 截断补全（Strategy 4）。原来的「括号深度追踪」在此场景没有额外收益：
            # 期望结果是 dict，`parse_json_response` 的 Strategy 1 已按
            # `text.find("{")` + `text.rfind("}")` 取同一区间。
            parsed = parse_json_response(response, None)
            if isinstance(parsed, dict):
                result = normalize_plot_analysis(parsed)
                self._record_foreshadowing(chapter_num, result)
                return result
        except Exception as e:
            self.deps.log(f"[PlotDesigner] 分析失败: {e}")
        return {"type": "writing", "pace": "medium", "foreshadowing": []}

    def _record_foreshadowing(self, chapter_num: int, analysis: Dict) -> None:
        """把情节分析给出的 `foreshadowing` 登记进账本、把 `resolved` 结清（幂等，尽力而为）。

        为什么在这里登记而不是等章节写完：大纲阶段给出的伏笔最接近作者意图，
        此时入账，后续每章的上下文都能提醒模型"这条线还没收"。

        W1 补口：`ForeshadowLedger.resolve()` 此前生产零调用 —— 账本只入账不结清，
        已回收的伏笔永远按"未回收"注入上下文，`check_dormant_foreshadow` 也永远告警。
        分析输出新增的 `resolved` 列表（本章回收/揭晓的既有伏笔）在这里按文本匹配结清。
        任何失败（没有作品目录 / 账本写不了 / 模型输出形状不对）都只记日志 ——
        入账是增强动作，不该让情节分析失败。
        """
        try:
            entries = analysis.get("foreshadowing") or []
            resolved = analysis.get("resolved") or []
            has_entries = isinstance(entries, (list, tuple)) and bool(entries)
            has_resolved = isinstance(resolved, (list, tuple)) and bool(resolved)
            if not has_entries and not has_resolved:
                return
            from app.application.foreshadow_ledger import ForeshadowLedger, foreshadow_notifier

            memory = self.deps.memory
            novel_dir = getattr(memory, "novel_dir", None)
            ledger = ForeshadowLedger.open(
                novel_dir,
                notify=foreshadow_notifier(getattr(memory, "event_sink", None), novel_dir),
            )
            if ledger is None:
                return
            if has_entries:
                ledger.add_many(chapter_num, entries)
            if has_resolved:
                self._resolve_foreshadowing(ledger, chapter_num, resolved)
        except Exception as exc:  # noqa: BLE001 - 入账失败不得影响分析结果
            self.deps.log(f"[PlotDesigner] 伏笔入账失败（忽略）: {exc}")

    def _resolve_foreshadowing(self, ledger: Any, chapter_num: int, resolved: Any) -> None:
        """把 `resolved` 里的条目按 id 或文本匹配结清（只动埋设章 ≤ 本章的未回收条目）。"""
        from app.domain.foreshadow import STATUS_OPEN, normalize_text

        open_items = [item for item in ledger.open_items() if item.planted_chapter <= chapter_num]
        settled: set[str] = set()
        for entry in resolved:
            item_id = ""
            if isinstance(entry, dict):
                item_id = str(entry.get("id") or "").strip()
                text = entry.get("text") or entry.get("quote") or ""
            else:
                text = entry
            if item_id:
                target = ledger.get(item_id)
                if target is not None and target.status == STATUS_OPEN and target.id not in settled:
                    try:
                        ledger.resolve(target.id, chapter_num)
                    except ValueError:
                        continue
                    settled.add(target.id)
                continue
            needle = normalize_text(text)
            if not needle:
                continue
            for item in open_items:
                if item.id in settled:
                    continue
                haystack = normalize_text(item.text)
                if not haystack:
                    continue
                if haystack == needle or needle in haystack or haystack in needle:
                    try:
                        ledger.resolve(item.id, chapter_num)
                    except ValueError:
                        break
                    settled.add(item.id)
                    break


def _meta_str(memory: Any, key: str) -> str:
    """读 meta 里的字符串字段；memory 没有 get_meta / 读失败都按空串（提示词增强项）。"""
    getter = getattr(memory, "get_meta", None)
    if not callable(getter):
        return ""
    try:
        return str(getter(key, "") or "")
    except Exception:  # noqa: BLE001 - 提示词增强不该让写作失败
        return ""


def _style_dna_block(memory: Any) -> str:
    """把作品风格 DNA 压成提示词段（只约束语气/节奏/人称，不提供事实）。

    依据 context-aware-humanizer：作者样例只提供表达习惯，**不提供事实**；
    与大纲/当前状态冲突时以大纲为准。没有 DNA 或读取失败返回空串。
    """
    novel_dir = getattr(memory, "novel_dir", None)
    if not novel_dir:
        return ""
    try:
        from app.style_dna import load_style_dna, style_prompt

        text = style_prompt(load_style_dna(novel_dir), budget=500)
    except Exception:  # noqa: BLE001 - 风格档案是加分项
        return ""
    if not text:
        return ""
    return text + "\n注：以上档案只提供语气、节奏与人称，不提供事实；与大纲或当前状态冲突时以大纲/当前状态为准。"


def _known_names(memory: Any) -> list[str]:
    """角色名（修订事实守恒的锚点）：取前 30 个，读不到返回空列表。"""
    getter = getattr(memory, "get_characters", None)
    if not callable(getter):
        return []
    try:
        chars = getter()
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(chars, dict):
        return []
    return [str(name) for name in list(chars)[:30] if str(name).strip()]


class GenerateDraft:
    def __init__(self, deps: StageDeps) -> None:
        self.deps = deps

    def execute(
        self,
        chapter_num: int,
        chapter_title: str,
        chapter_outline: str,
        word_count: int,
        context: str = None,
        prev_ending: str = "",
    ) -> str:
        """Writer智能体：生成章节内容"""
        if context is None:
            context = self.deps.build_context(chapter_num)

        # === 缓存优化策略 ===
        # 固定写作指南 + 题材特征 + 风格档案放在 system 前部（逐章字节一致，可命中前缀缓存）；
        # 每章动态上下文在后、工具表在最后。

        # 🔒 读取锁定的主角名
        protagonist = self.deps.memory.get_meta("protagonist", "")
        protagonist_hint = ""
        if protagonist:
            protagonist_hint = f'\n\n【重要·主角锁定】本小说主角名为「{protagonist}」。所有章节必须以「{protagonist}」为主视角，禁止更换主角名！如果大纲中写"主角"，实际就是「{protagonist}」。'

        # --- 缓存前缀部分（固定，所有章节共用）---
        from app.prompt_library import build_writer_system, genre_style_block

        memory = self.deps.memory
        cache_prefix = build_writer_system(
            style_prompt=self.deps.writing_style(),
            word_count=word_count,
            genre_block=genre_style_block(_meta_str(memory, "genre"), _meta_str(memory, "sub_genre")),
            style_sample_block=_style_dna_block(memory),
        )

        # --- 动态上下文部分（每章不同，放在缓存前缀后面）---
        dynamic_context = f"""{context}
{protagonist_hint}
请根据以上上下文信息创作小说章节。"""

        # 工具表注入（W9 补口：`available_tools()` 此前无消费方，模型不知道有哪些工具）。
        # 放在动态段之后而不是缓存前缀里：缓存前缀保持逐章字节一致，DeepSeek 前缀缓存不失效。
        tools_section = self._tools_section()
        system = cache_prefix + "\n\n" + dynamic_context
        if tools_section:
            system = system + "\n\n" + tools_section

        # 直接使用传入的前一章结尾（从generate_with_collaboration提取，未被压缩）
        if not prev_ending and "【前一章" in str(context):
            import re as _re

            m = _re.search(r"【前一章·第\d+章结尾.*?】\n(.+?)(?:\n【|\Z)", str(context), _re.DOTALL)
            if m:
                prev_ending = m.group(1).strip()[-800:]

        if prev_ending:
            prompt = f"【前一章结尾 — 你必须紧接以下内容继续创作】\n{prev_ending}\n\n---\n\n请创作第{chapter_num}章：{chapter_title}\n\n章节大纲：{chapter_outline}\n\n目标字数：{word_count}字\n\n请直接输出正文（必须紧接前文）："
        else:
            prompt = f"请创作第{chapter_num}章：{chapter_title}\n\n章节大纲：{chapter_outline}\n\n目标字数：{word_count}字\n\n请直接输出正文："

        if word_count > 3000 and self.deps.long_chapter is not None:
            return self.deps.long_chapter(chapter_num, chapter_title, chapter_outline, word_count, context, prev_ending)

        # 动态计算max_tokens：中文约2 tokens/字，预留足够空间
        max_tokens = max(word_count * 2, 8192)
        # 同分段生成：正文不要思考，也不要 reasoning 兜底
        messages = [{"role": "user", "content": prompt}]
        response = self.deps.ai.chat(
            messages,
            system=system,
            max_tokens=max_tokens,
            thinking_enabled=False,
            allow_reasoning_fallback=False,
        )
        if tools_section and callable(self.deps.call_tool):
            response = self._run_tool_loop(chapter_num, system, prompt, response, max_tokens)
        from app.domain.prose import strip_invisible_chars

        response = strip_invisible_chars(response or "")
        self.deps.log(f"[Writer] 第{chapter_num}章初稿完成，字数：{len(response)}")
        return response

    def _tools_section(self) -> str:
        """取当前可用工具并渲染成提示词段；没有工具源 / 读取失败都返回空串。"""
        getter = getattr(self.deps, "available_tools", None)
        if not callable(getter):
            return ""
        try:
            from app.application.tool_loop import format_tools_section

            return format_tools_section(getter() or [])
        except Exception as exc:  # noqa: BLE001 - 工具表只是增强，取不到照常写作
            self.deps.log(f"[Writer] 读取工具表失败（忽略）：{exc}")
            return ""

    def _run_tool_loop(self, chapter_num: int, system: str, prompt: str, response: str, max_tokens: int) -> str:
        """模型若只输出 `tool_calls` JSON：执行工具、回灌结果、再请求；直到输出正文或到轮次上限。

        ❗ 模型**非 JSON 输出**一律原样返回（`parse_tool_calls` 严格校验），所以不会吞正文；
        预算三层保护：单次生成 3 轮 × 每轮 3 个调用 + 治理器 `max_tool_rounds`。
        """
        from app.application.tool_loop import chat_with_tools

        return chat_with_tools(
            self.deps.ai,
            system,
            prompt,
            response,
            self.deps.call_tool,
            max_tokens=max_tokens,
            log=self.deps.log,
            label=f"第{chapter_num}章",
        )


#: 审校一次全量送进提示词的字数上限（<= 它不分块；超过按最多 5 块切，保证中段也被真正审到）
REVIEW_FULL_CHARS = 6000
REVIEW_MAX_CHUNKS = 5


def review_chunks(content: str) -> list[str]:
    """把正文切成审校块：短章单块全量；长章 <=5 块、按句读/换行找切点（尽量不切断句子）。"""
    text = content or ""
    if len(text) <= REVIEW_FULL_CHARS:
        return [text]
    chunk_size = max(REVIEW_FULL_CHARS, (len(text) + REVIEW_MAX_CHUNKS - 1) // REVIEW_MAX_CHUNKS)
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + chunk_size)
        if end < len(text):
            window = text[start:end]
            cut = max(window.rfind(mark) for mark in ("。", "！", "？", "\n"))
            if cut >= chunk_size // 2:
                end = start + cut + 1
        chunks.append(text[start:end])
        start = end
    return chunks or [""]


def _score_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= float(value) <= 100


def merge_review_raws(raws: list[dict]) -> dict:
    """合并分块审校的原始 JSON：分数取均值、问题/建议聚合（带段号前缀）。任一块失败则整体失败。"""
    from app.review_store import DIMENSIONS

    for idx, raw in enumerate(raws, start=1):
        if not isinstance(raw, dict):
            return {"error": f"分块审校第{idx}块返回结构异常（{type(raw).__name__}），需人工确认"}
        if raw.get("error"):
            return {"error": f"分块审校第{idx}块失败：{raw.get('error')}"}
        if not _score_number(raw.get("overall_score")):
            return {"error": f"分块审校第{idx}块未返回合法 overall_score，需人工确认"}

    merged: Dict[str, Any] = {"overall_score": round(sum(float(raw["overall_score"]) for raw in raws) / len(raws), 1)}
    for key in DIMENSIONS:
        values = [float(raw[key]) for raw in raws if _score_number(raw.get(key))]
        if values:
            merged[key] = round(sum(values) / len(values), 1)

    for field in ("strengths", "issues", "suggestions"):
        bucket: list[str] = []
        for idx, raw in enumerate(raws, start=1):
            values = raw.get(field)
            if isinstance(values, list):
                bucket.extend(f"[第{idx}段] {str(value)}" for value in values if str(value).strip())
        merged[field] = bucket

    flags = [raw.get("is_acceptable") for raw in raws]
    if all(isinstance(flag, bool) for flag in flags):
        merged["is_acceptable"] = all(flags)
    return merged


class EvaluateReview:
    def __init__(self, deps: StageDeps) -> None:
        self.deps = deps

    def execute(self, chapter_num: int, content: str, previous_feedback: str = "") -> dict:
        """Reviewer智能体：审校章节

        短章整章一次送审；长章按 `review_chunks` 分块全量审（每块都真正读，不再抽样漏中段），
        再合并分数与问题清单。任何一块失败 ⇒ 整体 `overall_score=None`（失败不伪装）。
        """
        context = self.deps.build_context(chapter_num)

        feedback_section = ""
        if previous_feedback:
            feedback_section = f"\n上次审校反馈（请重点关注）：\n{previous_feedback}"

        # 确定性文风体检：不调模型、结果可复现，作为审校的客观输入
        lint = self._prose_lint(content)
        lint_section = ""
        if lint is not None and lint.issues:
            lint_section = "\n【文风体检（确定性检测）】\n" + lint.format_text() + "\n"

        # 评审判据从技能库派生 —— 与写作预设同源，避免「写」和「评」用两把尺
        try:
            from app.writing_presets import review_criteria

            criteria = review_criteria()
        except Exception as exc:  # noqa: BLE001 - 判据取不到不该中断评审
            self.deps.log(f"[评审] 取技能库判据失败，使用最小判据: {exc}")
            criteria = ""

        from app.prompt_library import build_reviewer_system

        cache_prefix = build_reviewer_system(
            criteria=criteria
            or "按六维度（角色一致性 / 情节逻辑 / 文笔 / 情感冲击 / 节奏 / 综合）评分；问题要可定位，建议要可执行。"
        )
        context_block = f"{context}\n{feedback_section}{lint_section}请结合以上上下文与章节内容，严格按系统提示的 JSON 结构输出审校结果。"
        system = cache_prefix + "\n\n" + context_block

        chunks = review_chunks(content)
        raws: list[dict] = []
        for idx, chunk in enumerate(chunks):
            part_note = "" if len(chunks) == 1 else f"（分块 {idx + 1}/{len(chunks)}，本块约 {len(chunk)} 字）"
            prompt = f"请审校第{chapter_num}章内容{part_note}：\n\n{chunk}"
            # 评审要的是 JSON：先想几千字再输出 JSON，既慢又容易把预算耗在思考上。
            # 关掉思考，并要求"拿不到成品就报错"。
            response = self.deps.ai.chat(
                [{"role": "user", "content": prompt}],
                system=system,
                max_tokens=4000,
                thinking_enabled=False,
                allow_reasoning_fallback=False,
            )

            # 🔴 失败不伪装：解析不出来就给 None + error，**不再回落成 70 分**。
            try:
                raw = parse_json_response(response or "{}", {})
            except Exception as exc:  # noqa: BLE001 - 解析失败是预期分支
                raw = {"error": f"评审结果解析失败：{exc}"}
            # 解析器在"期望 dict 但 AI 返回顶层数组"时会给出 list。
            # `normalize_review` 内部也检查类型，但**调用点自证**才能被
            # `tests/test_parse_type_contract.py` 的静态守卫识别 —— 那道守卫专门
            # 用来防"新增调用点忘了判类型"，绕过去等于让它失效。
            if not isinstance(raw, dict):
                raw = {"error": f"评审结果类型异常（{type(raw).__name__}），需人工确认"}
            raws.append(raw)

        merged_raw = raws[0] if len(raws) == 1 else merge_review_raws(raws)

        from app.review_store import normalize_review, save_review

        record = normalize_review(
            merged_raw,
            chapter_num,
            model=self.deps.model_name,
            lint=lint.as_dict() if lint is not None else None,
        )
        save_review(getattr(self.deps.memory, "novel_dir", None), record)
        if not record.ok:
            self.deps.log(f"[Reviewer] ⚠️ 评审未完成（{record.error}），本章无可用分数")
        return record.as_dict()

    def _prose_lint(self, content: str) -> Any:
        """跑确定性文风体检（按配置开关/题材阈值）；关闭或异常返回 `None`。"""
        try:
            from app.application.prose_check import review_prose_lint

            genre = ""
            getter = getattr(self.deps.memory, "get_meta", None)
            if callable(getter):
                genre = str(getter("genre", "") or "")
            lint = review_prose_lint(
                content,
                config=getattr(self.deps, "config", None),
                genre=genre,
            )
            if lint is not None and lint.has_critical:
                codes = "、".join(issue.code for issue in lint.blocking)
                self.deps.log(f"[Reviewer] ⛔ 文风体检阻断级问题：{codes}")
            return lint
        except Exception as exc:  # noqa: BLE001 - 体检失败不得阻断评审
            self.deps.log(f"[Reviewer] 文风体检失败（忽略）：{exc}")
            return None


#: 修订时原文直接全文送进提示词的上限（<= 它不抽样；超过才用首/中/尾抽样）
REVISE_FULL_CHARS = 12000


class ReviseDraft:
    def __init__(self, deps: StageDeps) -> None:
        self.deps = deps

    def execute(
        self,
        chapter_num: int,
        original: str,
        review: dict,
        chapter_outline: str,
        context: str = None,
        prev_ending: str = "",
    ) -> str:
        """Writer智能体：根据审校意见修订章节

        支持两种输出：局部补丁 `{"edits":[{target,replacement}]}`（确定性替换、建议优先）
        或整章重写正文（旧路径兜底）。两条路径最终都要过**事实守恒闸门**
        （`detail_retention`：角色名/数字/短引语不得丢超过 20%），否则回退原文。
        """
        suggestions = review.get("suggestions", [])
        issues = review.get("issues", [])
        strengths = review.get("strengths", [])

        if context is None:
            context = self.deps.build_context(chapter_num)

        # 🔒 读取锁定的主角名
        protagonist = self.deps.memory.get_meta("protagonist", "")
        protagonist_hint = ""
        if protagonist:
            protagonist_hint = f"\n\n【重要·主角锁定】主角名为「{protagonist}」，修订时不得更换主角名！"

        # 前一章结尾提示
        ending_hint = ""
        if prev_ending:
            ending_hint = f"\n\n【前一章结尾 — 修订后仍需紧接此情节】\n{prev_ending[-600:]}"

        from app.prompt_library import build_reviser_system

        system = build_reviser_system(context=context, protagonist_hint=protagonist_hint, ending_hint=ending_hint)

        # 计算需要的token数（中文约2 tokens/字，需要输出完整章节；局部补丁实际用不了这么多）
        original_len = len(original)
        needed_tokens = max(8192, int(original_len * 2.5))

        # 原文不超过上限 ⇒ 全文给到模型；超长才用首/中/尾抽样并明确告知抽样
        if original_len > REVISE_FULL_CHARS:
            mid = original_len // 2
            original_sample = (
                original[:3000]
                + "\n...(中间省略，仅展示首/中/尾节选；未展示部分必须原样保留)...\n"
                + original[mid - 1000 : mid + 1000]
                + "\n...(省略)...\n"
                + original[-3000:]
            )
        else:
            original_sample = original

        prompt = f"""请修订第{chapter_num}章内容。

审校反馈：
优点（请保持）：{json.dumps(strengths, ensure_ascii=False)}
问题（需修改）：{json.dumps(issues, ensure_ascii=False)}
建议（参考）：{json.dumps(suggestions, ensure_ascii=False)}

原文（共{original_len}字）：
{original_sample}

修订要求：
1. 只改与问题/建议直接相关的句子，其余逐字保留；保留角色名、数字、引号内原话与既有设定事实。
2. 若只改局部：只输出 JSON {{"edits": [{{"target": "原文中逐字出现的句子或整段", "replacement": "替换后的文字"}}]}}。
3. 若需整章重写：直接输出完整修订正文（纯文本，不少于原文 90%），不要输出分析过程或解释。"""

        # 修订稿会**覆盖**正文：必须不思考、不兜底。
        # 否则「用户希望我…让我想想…」会被当成修订结果写进书里，
        # 而字数还能通过"不少于原文"的检查（推理往往比正文长），
        # 反而更容易骗过闸门。
        response = self.deps.ai.chat(
            [{"role": "user", "content": prompt}],
            system=system,
            max_tokens=needed_tokens,
            thinking_enabled=False,
            allow_reasoning_fallback=False,
        )

        from app.application.revision_patch import apply_revision_edits, parse_revision_edits
        from app.domain.prose import detail_retention, strip_invisible_chars

        candidate: str | None = None
        edits = parse_revision_edits(response)
        if edits is not None:
            patched, applied, missing = apply_revision_edits(original, edits)
            if applied <= 0:
                self.deps.log("[Writer] 局部修订 target 均未命中，保留原文")
                return original
            candidate = patched
            note = f"，{len(missing)} 处 target 未命中已跳过" if missing else ""
            self.deps.log(f"[Writer] 局部修订应用 {applied} 处{note}")
        else:
            response_text = response or ""
            # 如果修订后字数明显变短，可能是AI截断了，返回原文
            if response_text and len(response_text) < original_len * 0.5:
                self.deps.log(f"[Writer] 修订后字数({len(response_text)})过短，保留原文({original_len}字)")
                return original
            if not response_text:
                return original
            candidate = response_text

        candidate = strip_invisible_chars(candidate)
        ok, ratio, missing_tokens = detail_retention(original, candidate, names=_known_names(self.deps.memory))
        if not ok:
            self.deps.log(
                f"[Writer] 修订丢失关键细节（{len(missing_tokens)} 项，保留 {ratio:.0%}，如 {'/'.join(missing_tokens[:3])}），保留原文"
            )
            return original

        self.deps.log(f"[Writer] 修订完成，字数：{len(candidate)}")
        return candidate
