# 提示词工程（2026-12-20 重构）

> 单一事实来源：`app/prompt_library.py`（`PROMPT_LIBRARY_VERSION = "2026-12-20.1"`）。
> 改模板必须同步更新版本、指纹（`tests/test_prompt_library_optimization.py`）与生成基线字符数
> （`tests/test_generation_baseline.py`）—— CI 会拦。

## 1. 参考来源与已落地的做法

| 来源 | 借鉴的核心思想 | 本项目落点 |
|---|---|---|
| [supermemory](https://github.com/supermemoryai/supermemory) | 记忆分"稳定档案（static）+ 近期动态（dynamic）"；冲突时以更新的事实为准，旧摘要只是参考 | 上下文仍按固定/动态分层（缓存前缀 → 动态段 → 工具表）；Writer 风格档案只约束语气/人称，**与大纲/当前状态冲突时以大纲与当前状态为准**；上下文块本身区分全局摘要 / 当前卷 / 当前剧情线角色 / 近期章节 / 状态 |
| [ZeroSlop](https://github.com/manavmishra/ZeroSlop) | 用可执行的"事实守恒检查"守住原文细节；把 AI 腔写成清单（二元对照/套话开头结尾/无依据引述/空泛升华/形容词堆砌）；同模型前后对比评测 | Writer/Reviewer 提示词内置 AI 腔自查（只查真正命中的）；`domain.prose.detail_retention()` 作为修订后的**硬闸门**：角色名/数字/短引语丢失超过 20% 直接回退原文；`application/prompt_eval.py` 提供可复现评分卡 |
| [context-aware-humanizer](https://github.com/quqxui/context-aware-humanizer) | 场景决定语域；作者样例只提供表达习惯、**不提供事实**；保留作者原有短句/口吻，别改成模板文 | `genre_style_block()` 按题材注入写法特征；`_style_dna_block()` 只注入"语气/节奏/人称"并附"不提供事实"声明；Writer/Reviser 明确"不要把有特点的短句、口语、比喻改成公文腔" |
| [writing-loop](https://github.com/faruheaisha/writing-loop) | 创作轨（放手锻造）与人稿守卫轨（最小改动）分治；句长要有长短交替与短句落锤，不要通篇同一种节奏 | Writer 允许陌生化比喻与短句；Reviser 只改问题相关句子；Writer 要求"每 300–500 字至少留一句 8–16 字短句"；`prose_metrics` 新增 `short_sentence_ratio` / `sentence_len_cv` 并进入审校体检与评估卡 |
| [deai-writing](https://github.com/Escap1ng/deai-writing) | 三道门禁：词表级（命中即改法）、结构级（指标阈值）、字符级（不可见字符清零）；规则数据化 | 词表：沿用 `writing_skills.ANTI_SLOP_RULES` 分级 hard/soft；结构：`prose_lint` 的指标/阈值；字符：`domain.prose.strip_invisible_chars()` 清掉零宽/bidi/变体选择符，写入与修订出口统一清理 |

## 2. 结构

```
app/prompt_library.py          # 唯一模板源：TEMPLATES + 题材特征 + build_* 组装函数 + 指纹
app/ai_client.py               # PromptManager 薄门面（NOVEL_PROMPTS 直接映射到模板库）
app/application/writing_stages.py
   AnalyzePlot                 # TEMPLATES["plot_designer"]
   GenerateDraft               # build_writer_system + 工具表 + 不可见字符清理
   EvaluateReview              # build_reviewer_system + 分块全量审校 + 合并
   ReviseDraft                 # build_reviser_system + edits 补丁协议 + 事实守恒
app/application/long_chapter.py# build_long_chapter_system（首段完整上下文 / 后续核心摘要）+ 工具循环
app/application/tool_loop.py   # 工具表渲染 / tool_calls 解析 / 受治理执行 / chat_with_tools
app/application/revision_patch.py  # edits JSON 严格解析与确定性替换
app/domain/prose.py            # strip_invisible_chars / protected_details / detail_retention / 节奏指标
app/application/prompt_eval.py # 离线评分卡
scripts/eval_prompts.py        # 批量评估 CLI（不调模型）
```

模板占位符语法：`[[name]]`（`render()` 纯字符串替换）。**不要用 `.format()`**：提示词自带 JSON 示例，花括号会炸。

## 3. 本次的关键行为变化

1. **Writer**：从 27 条"禁止"清单改为「3-6 条正向要求 + 写法对照（正反 micro-example）+ AI 腔自查 + 题材特征 + 作者风格档案」；
   首条锁定"紧接前文 + 推进新事件"；增加短句落锤与对白口语化要求。
2. **Reviewer**：要求"可定位、给依据"；AI 腔检查改为"只列真正命中、不凑数"；不再惩罚有实测依据的转折词；
   长章（>6000 字）不再首/中/尾抽样，而是**分块全量审校**（最多 5 块，按句读/换行切），分数取均值、问题带 `[第N段]` 前缀；
   任一块失败整体 `overall_score=None`（不伪装）。
3. **Reviser**：原文 ≤12000 字全文给到模型（旧为 5000 字即抽样）；新增局部补丁协议
   `{"edits":[{"target":"原文逐字片段","replacement":"新文字"}]}`，由代码确定性替换（找不到 target 跳过并记录）；
   修订稿统一过 `detail_retention` 事实守恒闸门（阈值 80%）与不可见字符清理。
4. **长章**：首段注入完整上下文（不再截 1500 字）；后续段注入核心上下文片段（前 3000 字）避免每段重复塞满预算；
   长章分段同样接入了 `available_tools()` + 受治理 `call_tool` 工具循环。
5. **`PromptManager` 收编**：删除 `ai_client.py` 中约 260 行从未被生产引用的旧模板，
   改为薄门面映射到 `prompt_library.TEMPLATES`（`get_prompt` 兼容旧签名）。
6. **角色/设定/大纲/情节分析/长章提示词** 全部迁入 `prompt_library.py`。

## 4. 离线评估

```bash
# 评估目录下所有文本（可选同名 `<名>.reference.txt` 提供事实守恒对照）
python scripts/eval_prompts.py tests/fixtures/prompt_eval
python scripts/eval_prompts.py draft.txt --json
```

评分卡字段：`lint_issue_count / critical_issue_count / slop_hard / slop_soft /
avg_sentence_len / short_sentence_ratio / sentence_len_cv / dialog_ratio /
duplicate_paragraph_ratio`，带 `reference` 时附 `detail_ok / detail_ratio / detail_missing`。
建议改提示词前后各跑一次固定样例集，对比数值再合并。

## 5. 已知边界

- 题材写法提示目前覆盖 玄幻 / 仙侠 / 都市 / 现实 / 悬疑 / 科幻 / 历史 / 言情 / 游戏 / 武侠，
  其余题材回落通用提示；新增题材只需在 `GENRE_STYLE_HINTS` 加一条并更新指纹测试。
- 风格样例来自作品目录的风格 DNA（`风格DNA.json` 等）；没有 DNA 时不注入，不编造示例。
- 分块审校的分数取均值属于启发式；阈值/阻断规则仍由上层 `collaboration` 与 `prose_lint` 决定。
- 局部补丁协议依赖模型严格引用原文 `target`；不遵守时自动回退"整章正文"旧路径，不会丢稿。
