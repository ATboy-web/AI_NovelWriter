# 《W创作项目参考库》逐项调研与采纳报告

> 调研日期：2026-12-15
> 调研对象：桌面文件《W创作项目参考库.xlsx》（Sheet1，共 14 个外部仓库）
> 核验方式：GitHub REST API 实时抓取元数据、README、完整文件树，并下载关键源码 / ADR / 规格文档阅读（证据见附录 B）
> 对照项目：`ai-novel-writer` v3.4.2（Python 3.11 / Tkinter 桌面 + FastAPI 后端 + Android；5 Agent 创作流水线、20 面板、世界线分支与世代传承、插件 / MCP / SKILL.md 扩展）
> 使用方式：第 1 节看结论，第 2 节按仓库查细节，第 3–5 节直接作为后续排期依据，第 6 节是动手前必须遵守的红线

---

## 0. 一页结论

### 0.1 总体判断

1. **在世界线分支与世代传承这件事上，14 个仓库里没有人比我们做得更完整。** 最接近的是 neuro-book 的「世界线＝每条线一份线性视图」（ADR 0042）和 knowrite 的「时序真相数据库」，但前者是 AGPL 且是 392 MB 的 TS monorepo，后者是 AGPL 的 Node 后端，都不适合也没必要照搬；它们值得借的是**建模思想**，落地方式应是我们自己的 Python 纯函数 + 派生投影。
2. **真正的差距不在「生成」，而在「状态化、可审计、可量化」三件事上。**
   - 状态化：knowrite 把角色/世界/伏笔/资源记成 append-only 事件并按章物化状态；我们只有时间线事件列表 + 当前角色档案，**没有「第 N 章时角色是什么状态」的查询**，也没有结构化伏笔账本（伏笔目前只存在于提示词和全局摘要的关键词里）。
   - 可审计：NovelClaw 的「检索即强化 + 三路合并写索引」、Notter 的「抽取 → 校验 → 回执 → 人工批准」、ElyHa 的「op log + 快照回滚」都在解决「AI 写了什么、凭什么改、怎么退回去」。
   - 可量化：tomato-novel-studio 的 `ss-check.py` 把网文硬指标做成 9 组正则扫描器，knowrite 把审校分数/重复度/读者反馈压成 0–1 Fitness；我们的 `app/consistency.py` 仍只查角色年龄/性别/阵营与时间线合理性。
3. **我们已有的技能 / 扩展体系方向是对的，不必羡慕别人。** silver-novel-skills、novel-craft、storycraft-skills 都是「SKILL.md + 子角色 md + 模板」同构产品，差别在我们有运行时的 `app/skill_library.py`（frontmatter / triggers / params 匹配）与已统一的 `app/extension_registry.py`；可借的是**按需加载（INDEX 中介）**与**技能文档自检脚本**两个工程手段。
4. **表内有两处关键事实需要在决策前修正**：**Storyloom 已废弃停更**（README 首页声明，原因是 Tauri + Node sidecar 架构无法修复，与我们的技术栈无关，不要参考其架构）；**WriterOS 不是开源软件**（README 明确「仅作品展示，禁止使用 / fork / 派生 / 运行」），只能停留在概念层面，且不应保留任何可识别代码或结构。

### 0.2 14 项判定总表

| # | 仓库 | 核验事实（2026-12-15） | 判定 | 借什么 | 红线 / 底线 | 对应改动 |
|---|---|---|---|---|---|---|
| 1 | iLearn-Lab/NovelClaw | Python · MIT · 379★ · 2026-10-12 | **源码可借鉴**（第一优先） | 记忆检索打分因子、索引三路合并、检索即强化、capability 开关 | MIT，引用需署名 | W5、W9 |
| 2 | knoai/knowrite | TS · **AGPL-3.0** · 17★ · 2026-05-09 | **只借思想** | 时序真相（事件→物化→按章查询）、伏笔/资源账本、Fitness、三层上下文、审校轮次上限 | AGPL，不复制任何代码 | W1、W4、W6 |
| 3 | notnotype/neuro-book | TS · **AGPL-3.0** · 853★ · 2026-12-15 | **只借 ADR 思想** | 世界线线性视图 / 分叉携带值、「安放 vs 讲述」双序、「整段替换不做文本 diff」 | AGPL + 体量巨大，不复制不改内核 | W7 |
| 4 | niyongsheng/mythpen | TS · **GPL-3.0** · 119★ · 2026-12-11 | **只借数据模型与流程** | 章节状态机、六叙事维度、爽点排期、阶段推进、工具循环上限 | GPL，不复制代码；不引入 Tauri/Node | W6、W10 |
| 5 | a-omukai/Writingway | Python · MIT · 210★ · 2026-07-25 | **可借交互与校验模式** | 用户勾选式上下文面板、模板变量强校验、事件总线弱引用监听 | MIT；PyQt5 / langchain 依赖老化 | W8（间接） |
| 6 | luokexiaoguo/tomato-novel-studio | Python(脚本)+md · MIT · 8★ · 2026-10-11 | **可借鉴规则清单**（P0 直接可用） | 9 组文本体检扫描器与阈值、story-state 字段、连续性三检查 | 阈值是网文经验值，必须可配 + 基线回归 | W1、W2、W3 |
| 7 | jialanhu0915/silver-novel-skills | md 为主 · MIT · 17★ · 2026-12-04 | **借工程方法** | INDEX 按需读取协议、「写前不读评测目录」隔离原则、文档一致性自检脚本 | 不整包搬技能文本 | W8 |
| 8 | YJLZSL/Storyloom | TS · MIT · 4★ · 2026-06-22 · **已废弃** | **剔除（仅作反面教材）** | 多视图时间线 / 伏笔链路的信息架构可看一眼 | 不要学 Tauri + Node sidecar；已停更 | — |
| 9 | potatob26/PTB-Writing | Vue · MIT · 1★ · 2026-08-03 | **只看数据模型** | 剧情节点 4 类型 + 伏笔 plant/reveal 挂节点 | 完成度无法验证，不借实现 | W7（参考） |
| 10 | dongyanyuxuana/novel-craft | md 技能包 · MIT · 6★ · 2026-12-14 | **借分类与分工** | 记忆官六类共享记忆、审查官只审不写、17 维审稿表 | 纯提示词，不整包搬 | W6（维度来源） |
| 11 | angel1411337-del/WriterOS | Python · **专有（禁止使用）** · 3★ · 2025-11-30 | **仅概念，且建议移出参考库** | 「canon/drift」「按意图选检索模式」两个词 | 禁止使用 / fork / 派生 / 运行 | — |
| 12 | Unique-newbie/Notter | TS/Next.js · MIT · 2★ · 2026-08-27 | **可借鉴流程模式**（P0 可用） | Canon 规则报告结构（severity/context/suggestion）、Merge Engine 冲突标记、Review Receipt 人工批准 | 不引入 IndexedDB/Next.js | W2、W10 |
| 13 | ShadowLoveElysia/ElyHa | Python+React · **AGPL-3.0** · 28★ · 2026-04-02 | **只借模型思想** | 节点/边模型、op log + 快照回滚、ghost-node 由人采纳 | AGPL，不复制 | W7（审计日志） |
| 14 | leapwithluvi/storycraft-skills | md+JS 脚本 · MIT · 4★ · 2026-12-14 | **借技能拆分与路由** | 23 技能职责清单、`using-storycraft` 路由入口、validate-skills 思路 | 纯提示词，质量不可验证 | W8 |

### 0.3 推荐落地顺序（先做确定性、可测、收益大的）

- **P0（下一轮直接做，不引新依赖、不碰架构）**：W2 连续性规则引擎升级 → W3 确定性文风体检 → W1 结构化伏笔账本
- **P1（需要基线样本与回归）**：W6 质量综合分 + 审校轮次上限 → W4 章状态投影 → W5 记忆检索加权与索引三路合并
- **P2（体验 / 治理 / 导入）**：W7 世界线元数据 → W8 技能索引与校验 → W9 能力注册表与工具治理 → W10 旧书导入

---

## 1. 调研方法与口径

- 元数据：GitHub REST API `/repos/{owner}/{repo}`，抓取时间 2026-12-15 UTC。**星数、推送时间相对表格已有变化**（见附录 A），本文一律以实抓值为准。
- 代码证据：每个仓库拉取默认分支完整 `git/trees?recursive=1`，再按路径下载关键实现与文档，**所有「核心实现」描述都对应实际读过的文件**（附录 B 列文件名）。README 里的宣称仅作线索，不作结论。
- 表格「核验状态」列大多为「待源码核验」，本次已完成 14 项源码 / 文档级核验；建议回填为「已核验（2026-12-15）」。
- 我方现状对照依据：`app/domain/{lineage,plot,prose,timeline}.py`、`app/application/{create_branch,build_context,writing_stages}.py`、`app/memory_manager.py`、`app/timeline_store.py`、`app/consistency.py`、`app/rework.py`、`app/skill_library.py`、`app/extension_registry.py`、`app/novel_agent.py` 的公开接口。

---

## 2. 逐项分析

### 2.1 iLearn-Lab/NovelClaw（高）—— 记忆优先的长篇协作写作框架

- **定位**：以「动态记忆」为核心的长篇写作工作台（FastAPI）+ 多 Agent 流水线。仓库分 `apps/novelclaw`（章节控制、可查运行、稿件审阅工作区）与 `apps/multiagent`（Writer/Plot/World/Character/Evaluator/Judge/Retrieval/IdeaCopilot 等 Agent + RAG）。
- **主要内容**：120 个 Python 文件；`rag/`（`memory_system.py` 60 KB、`consistency_checker.py`、`turning_point_tracker.py`、`vector_store.py`、`retriever.py`）、`workflow/`（`executor.py` 85 KB）、`utils/memory_store.py`、`local_web_portal`（auth / provider_registry / job_runner / worker_process）、11 个测试文件；`docs/AGENT_API.md` 暴露 token 鉴权 REST（`/api/v1/stories`、`/export` 等），`docs/IMPROVEMENTS.zh-CN.md` 列出一轮工程加固清单。
- **核心实现**：
  - **加权记忆检索**（`MemorySystem`）：6 个桶（texts / outlines / characters / world_settings / plot_points / fact_cards），类型基权（outline 0.88 … generated_text 0.58）+ 来源 / 优先级 / 情节位置加成；检索打分 = `(语义×w + 重要度×w + 时近×w + 强化×w + 锚点加成) × 章节距离因子 × 需求加成 × 实体关注度`；`NEED_KEYWORDS` 五类（人物 / 世界 / 承接 / 情节 / 事实）按 query 命中提权；检索命中即 `_touch_memories(event="retrieved")` 提升强化分。
  - **索引三路合并**（`utils/memory_store.py`）：`MemoryIndex` 保存读取时的 `base` 快照，写回时加 `FileLock`、读回当前磁盘值，做 `_merge(base, edited, current)`（dict 递归合并；带 `id` 的 list 按 id 合并），再原子写出 —— 不同字段 / 不同条目的并发修改不会互相覆盖。
  - **LLM 一致性检查与转折点抽取**：`ConsistencyChecker` 返回 `{consistent, confidence, issues, suggestions}`；`TurningPointTracker` 抽取伏笔 / 人物变化 / 情节转折 / 关键事件四类。
  - **能力注册表**（`capability_registry.py`）：`CapabilitySpec` + 环境变量默认开关，按 slug 启用。
  - **工程细节**：任务同一时间只被一个执行器领取；取消 / 超时清理子进程；稿件与记忆原子写；取消态不被完成态覆盖；ZIP 下载用独立临时文件。
- **优点**：14 项里**记忆检索打分最细**，可直接当公式字典；并发写与原子写有真实工程处理；MIT 许可，引用友好。
- **缺点**：检索依赖可选向量库 / LLM 通道，主流程仍以 prompt 驱动；仓库 2026-10 后未更新，中英文档混排；`vector_store` / `retriever` 等引入了额外基础设施假设。
- **可复用部分**：排序因子集合与权重表（重写为我们的纯函数）、索引三路合并 + 锁 + 原子写、capability 默认开关、「检索即强化」事件。
- **与我们方案的差异**：我们是 Tkinter 单机 + 按小说目录的文件存储，无数据库 / 向量库；`app/memory_manager.py` 是倒排索引 + 关键词相关度 + freshness + 相似 chunk 合并，没有「章节距离 × 需求关键词 × 实体关注」的复合排序，也没有跨写者的索引合并。
- **判定**：**优先读代码但只移植算法思想**；不引入 Chroma / FastAPI 服务化结构。

### 2.2 knoai/knowrite（高）—— 时序真相数据库 + 多 Agent 质量流水线

- **定位**：Node.js / Express 后端小说引擎（配套独立 `knowrite-ui`），把写作拆成「作者 → 编辑评审（≤3 轮改稿）→ 去 AI 化 → 校编 → 读者 → 摘要存档」生产线。
- **主要内容**：88 个 TS 文件；`services/` 含 `temporal-truth.ts`（27 KB）、`truth-manager.ts`、`character-memory.ts`、`fitness-evaluator.ts`、`memory-system.ts` / `memory-index.ts`、`prompt-evolver.ts`、`input-governance.ts` / `output-governance.ts`、`novel/{chapter-planner,chapter-writer,chapter-processor,context-builder,edit-reviewer,outline-generator}.ts`、`outline-deviation.ts`、`world-extractor.ts`、`voice-fingerprint.ts`、`author-fingerprint.ts`；`routes/` 十余条；`prompts/` 39 份；`__tests__/` 24 个；`docs/` 9 篇（ADVANTAGES、ROADMAP、system-review-6-perspectives 等）。
- **核心实现**：
  - **Temporal Truth**：`TruthEvent`（workId / chapterNumber / eventSequence / eventType / subjectType / subjectId / payload `{from,to,reason}` / sourceChapter / extractedBy）唯一写入口 `appendEvent`；`appendEventsFromDelta` 把摘要器输出的 delta 批量转事件（`char_*_change`、`world_*_change`、`char_mood_change`、resolvedHooks、resourceChanges）；`materializeState` 物化 `TruthState`；`queryStateAt` 时间旅行；`traceChanges` / `analyzeTrends` / `detectAnomalies`；`TruthHook`（status / resolvedChapter）、`TruthResource`（owner / transferHistory / consumedChapter / lostChapter）；`selectFragmentsForChapter` 按意图为章节选真相片段；`regenerateProjections` 重建 `state/hooks/resources` 投影文件。
  - **Fitness 综合分**（`fitness-evaluator.ts`）：`gaussianScore(actual, target, sigma)` 把字数等指标拉向目标；`averageReviewScore` 把多维审校分归一到 0–1；取最后一轮 `round_*.json` 与读者反馈 / 重复检测合成单章得分。
  - **角色经历记忆**（`character-memory.ts`）：每角色 episodic memory，类型 `event / dialogue / relationship_change / emotional_turn / goal_progress / knowledge_gain`，带 importance / tags / sourceText。
  - **流水线与模式**：各角色独立温度；工业风（8–33 条硬规则、编辑 ≤3 轮、重去 AI + 校编）与自由风（2 条底线、1 轮轻检、跳过校编）双模式；三层上下文（前 1–4 章全文 / 近 5 章摘要 / 更早压缩提要）；Prompt 模板 `{{include:core-rules}}` 复用 + `prompt-evolver`。
- **优点**：领域概念最完整——同时覆盖时间真相、伏笔账本、资源账本、角色记忆、质量分、双模式；`docs/system-review-6-perspectives.md` 有自评视角；测试齐全。
- **缺点**：**AGPL-3.0** 传染性极强，代码不可复用；Sequelize / SQLite / Express 栈与桌面 Python 不合；大量文件头部 `// @ts-nocheck` 类型约束弱；2026-05 后未再更新。
- **可复用部分（只借思想）**：append-only 事件 → 物化状态 → 按章查询 / 追踪的模型；伏笔 / 资源的「状态 + 章号」账本形状；Fitness 公式；三层上下文分层；审校轮次上限。
- **与我们方案的差异**：我们的时间线事件是「按章分页 JSON + 手动世界线」，人物只有当前档案，**不能回答「第 12 章时某人是什么状态」**；伏笔无结构化账本；评审有阈值但没有跨信号 0–1 综合分、没有修订轮次上限。
- **判定**：**只借思想，用 Python 重写**；不引入 ORM 与 Node。

### 2.3 notnotype/neuro-book（高）—— 「事件溯源世界引擎 + 世界线视图」的思想富矿

- **定位**：长篇小说创意写作 IDE，口号「一切皆插件」。TS monorepo（`packages/` 下 `neuro-book`、`nb-canon`、`nb-story`、`nb-plugin-format`、`nb-memory`、`nb-workflow`、`nb-runtime`、`nb-ui` 等），72 条 ADR。
- **主要内容**：26,025 个树条目（`packages/` 12,834、`.agents/` 9,609、docs 4600 篇 md），仓库约 392 MB，canary 0.19.x。
- **核心实现（全部来自 ADR 原文）**：
  - **修订日志是唯一真相**（ADR 0037/0039）：`.nbook/world/log/` 下只追加的 JSONL，一行一次修订；单段超过 256 KiB 开新段；当前值不落盘，打开作品时在内存重放；按章保留折叠中间结果；单写者进程 + 跨进程锁 + 断尾修复；**随剧情变化的文字整段替换，不做文本 diff 与三方合并**（明确否决了 diff 合并方案）。
  - **条目 / 变更模型**（ADR 0037）：条目 = 主 MDX + 随剧情变化的 Component 状态；某个位置的状态 = 初值 + 此前已生效变更按位置打补丁；每次写入都是一次带版本、可还原的修订；记账默认生效、整章可撤销，核对点不符 / 与设定冲突的进待处理。
  - **世界线 = 每条线一份线性视图**（ADR 0042）：世界线是有 id 的对象，根线是主线；分叉是一种剧情变更（父线 / 切口 / 触发 / 往回多久 / 种类 / 带过去的地址 / 结束方式）；一条线看到的世界 = 祖先线在切口前安放的变更 + 带过去的值 + 本线变更；子线写入不得早于切口；哪些线要更新按值比对决定；当前线常驻。
  - **「安放」与「讲述」双序**（ADR 0043）：故事事实按作者排定的**安放**折叠；读者看到的（揭示、伏笔节点）按**讲述**算；时间是可选说法，用时间约束网络算范围，**不决定折叠**；读者知情不从角色知情推。
  - **内核只放通用机制**（ADR 0041）：引用声明、发生点、标注贡献点、诊断贡献点；剧情语义（知情 / 伏笔 / 目标 / 决策）放剧情插件。
- **优点**：思想密度与论证质量最高，每个决策附实测数据（百万字日志约 6.3 MB、重放 25–40 ms、Git 不放段 274 MB 而分段后 13 MB 等）；插件信任 / 分层 ADR 完整。
- **缺点**：**AGPL-3.0**；体量极大、文档海量（`.agents` 9,609 个文件）；canary 接口仍变；TS 栈完全不同，**模仿成本远高于收益**。
- **可复用部分**：世界线「分叉携带值 + 切口」概念 → 映射到我们的分支元数据；「安放 vs 讲述」→ 我们时间线「故事内时间」与「章节叙述顺序」的区分；「整段替换不做文本 diff」的取舍；「内核通用机制 + 插件语义」的分界（呼应我们刚统一的 `extension_registry`）。
- **与我们方案的差异**：我们的分支是**物理复制的独立目录** + `lineage` 元数据 + 继承计划（`app/application/create_branch.py`、`app/domain/lineage.py` 的 `apply_age_progression` / `apply_death_status`），不是日志折叠；时间线是事件列表，无「安放 / 讲述」双序。
- **判定**：**只吸收模型术语与取舍结论（ADR 可读，代码不碰）**；不把存储改成事件溯源内核。

### 2.4 niyongsheng/mythpen（中）—— 数据模型与创作流程最完整的桌面产品

- **定位**：本地优先 AI 小说桌面软件（Tauri 2 + React 19 + Express 5 + SQLite `sql.js` + Tailwind 4），覆盖角色 / 关系 / 章节 / 伏笔 / 时间线 / 爽点排期 / 大纲 / 世界观 / 11 语言 / 审稿 / 定稿 / 导出。
- **主要内容**：`src/`（107 文件）、`server/`（32）、`src-tauri/`（18）、`docs/SPEC_1.0.md`（52 KB 技术规格）、`CLAUDE.md`（AI 功能约定）。
- **核心实现**：
  - **每项目一个 SQLite 库**；创作实体主键 UUID v4，树形表用自增；`project_meta` 键值（mode / language / `workflow_phase` / word_count / author_notes …）。
  - **章节状态机**：`pending → writing → review → accepted`；每章固定 **6 个叙事维度字段**（`cognitive_frame`、`emotional_anchor`、`world_texture`、`concrete_mystery`、`interpersonal_tension`、`genre_beat`）。
  - **爽点排期**：power-fantasy 项目的 `payoff_points` 看板（铺垫章 → 释放章、强度、状态），`list/create/update/delete_payoff` 工具。
  - **AI 工具循环**：50+ 工具以 OpenAI function-calling 定义，多轮循环上限 **120 轮**；`buildProjectContext()` 把项目 / 角色 / 章节概览 / 活跃伏笔 / 爽点排期拼成上下文；写作模式六步、共创模式四步；旧书导入 pipeline（结构识别 → 元数据 → 章节档案 → 全书归档，SSE，失败不留半成品）。
  - **工程**：`author_notes`（≤2000 字）注入所有提示词；构建期分档统计（minimal…full）。
- **优点**：数据模型与 UX 流程几乎覆盖了创作全周期，规格文档详尽；维护活跃。
- **缺点**：**GPL-3.0** 不可复制代码；`sql.js` 内存库 + 每项目一库，跨项目分析弱；120 轮工具循环成本高；全靠 prompt 约束，无确定性校验。
- **可复用部分**：章节状态机；六叙事维度字段；爽点排期账本；`workflow_phase` 七阶段推进；上下文构建字段清单；导入流程的「审核后入库」。
- **与我们方案的差异**：我们以「章」为粒度跑 5 Agent 流水线，没有显式章状态机字段与六维叙事字段；无爽点账本；导入侧只有阅读器的 `reading_manager.import_book`（进书库阅读），缺写作向的「旧书 → 世界书」抽取。
- **判定**：**只借字段与流程设计**；不引入 Tauri / Node。

### 2.5 a-omukai/Writingway（中）—— PyQt 桌面端的「资料库 + 勾选式上下文」

- **定位**：Python + PyQt5 桌面 AI 创作伙伴：聊天工作坊、可定制提示词、项目结构树、动态资料库（Compendium）。
- **主要内容**：`project_window/`（20）、`workshop/`（16）、`settings/`（13）、`compendium/`（7）、`exporter/`（6）、`muse/`（5）、`util/analyzers/`（23）、`assets/` 大量 svg；MIT。
- **核心实现**：
  - `compendium_manager.py`：资料库 JSON（分类 / 条目 + uuid），`CompendiumEventBus` 单例事件总线 + 弱引用清理死监听，更新后通知所有面板。
  - `context_panel.py`：QTreeWidget 双树（项目 / 资料库），三态勾选，`get_selected_context_text()` 把选中场景与条目拼成额外上下文，选择持久化。
  - `muse/prompt_handler.py`：langchain `PromptTemplate` 变量模板（`system_prompt / context / story_so_far / user_input` + 附加变量），**缺变量直接抛错**而不是静默空串。
  - `project_model.py`：act / chapter / scene 树节点（uuid）、自动保存、摘要文件读写、旧结构迁移。
- **优点**：用户「勾选哪些资料进入 prompt」的可控性设计好；结构清晰易读；MIT。
- **缺点**：PyQt5 + langchain 依赖老化，更新止于 2026-07；无一致性 / 质量校验；全英文界面；资产占仓库大头。
- **可复用部分**：「显式勾选上下文」的交互抽象；模板变量强校验；事件总线弱引用监听。
- **与我们方案的差异**：我们 `app/application/build_context.py` 按情节类型自动按比例分配上下文（`CONTEXT_RATIOS`），更自动但**缺用户显式指定资料**的能力；我们的提示词预设没有「缺变量即报错」的通用校验层。
- **判定**：**借交互与校验模式**，不借 PyQt / langchain。

### 2.6 luokexiaoguo/tomato-novel-studio（中）—— 可执行的中文网文硬指标体检表

- **定位**：面向番茄小说平台的「7 层 9 角色」Agent 编排协议 + 知识库 + 3 个校验脚本（不是软件）。
- **主要内容**：`SKILL.md`（编排章程：操盘手只调度不写稿，每章 5 关）、`references/` 9 份角色定义 + 145 条写作铁律、`knowledge/` 平台知识、`skills/` 5 个可独立复用子技能、`scripts/`：`ss-check.py`（59 KB）、`continuity-check.py`（3.4 KB）、`story-state.py`（6.6 KB）。
- **核心实现**：
  - `ss-check.py`：**9 组正则扫描器**。常量：`CHAPTER_SIZE_MIN=1000`、黄金区间 2000–3000、`MAX_PLAIN_CHAPTERS=3`、`DIALOG_RATIO_MIN=0.40`、`SENTENCE_MAX=25`、`PARA_MAX=3`；`AI_PATTERNS`、`AI_ADVERBS`（突然 / 猛然 / 骤然 / 不禁 / 下意识…）、`NARRATIVE_METAPHOR`（像…一样 / 仿佛 / 宛如）、`OMNISCIENT_LEAKS`、时间转场黑名单（与此同时 / 第二天一早 / 半小时后…）、钩子类型表 `HOOK_TYPES`、爽点弱中强标记表、虐点 / 恋爱脑 / 情绪转折信号、重复模式等。
  - `story-state.py`：中央 `state.json`（project / chapters / characters / plot_threads / foreshadowing / timeline / world_rules / quality_scores），用正则从正文抽取并更新。
  - `continuity-check.py`：三条检查 —— 沉睡伏笔（闲置 > 3 章，warning）、角色缺席（主角 / 反派 > 8 章、其他 > 12 章，warning / info）、死角色活跃（critical）。
- **优点**：把「写完再改」变成「不达标就地打回」；规则清单可直接当验收表；MIT。
- **缺点**：强绑定网文平台套路；纯正则易误报；示例里有硬编码人名残留；脚本 README 标注仅 linux/macos。
- **可复用部分**：全部阈值与扫描器分类（重写为我们的可配置纯函数）；`state.json` 字段形状（伏笔 `planted_chapter/status/resolved`、角色 `status/last_appearance/role`）；连续性三判定。
- **与我们方案的差异**：`app/consistency.py` 只有 `check_character_properties`（年龄 / 性别 / 阵营）与 `check_timeline_sanity`，**没有沉睡伏笔 / 角色缺席 / 死角色活跃**；正文没有字数 / 对话比 / 句长 / AI 词等硬指标检查；没有中央状态快照。
- **判定**：**P0 直接借鉴规则清单并重写**；数值必须可配并有基线样本回归。

### 2.7 jialanhu0915/silver-novel-skills（中）—— 把「技能文档本身」纳入 CI 的自检范式

- **定位**：男频 / 女频双体系 AI 网文写作技能库 + 多维度评测 Agent 定义 + 文档自检脚本。
- **主要内容**：`SKILL.md`、`male/` 34 文件、`female/` 30、`shared/` 36（模板 / 数据库规格 / INDEX）、`check_consistency.py`（34 KB）、`AGENTS.md` / `CLAUDE.md`；89 篇 md，MIT。
- **核心实现**：
  - **按需加载协议**：先读分类 `INDEX.md` 再选文件；「最短路径」表规定一次任务总读取量 10–14 份；「写作阶段明确不要读评测 Agent —— 作者读它反而被阈值带跑」。
  - **评测 Agent 矩阵**：通用 13 个（LogicChecker、ForeshadowHunter、PaceCritic、PovChecker、PlotStructureAgent…）+ 女频 4 个 + 男频 2 个专项。
  - **仓库自检**（`check_consistency.py`）：frontmatter、INDEX 覆盖、引用可达、代码围栏、schema 可执行、表格列数、枚举一致性、字数声称与实测一致、CRLF / 控制字符、孤儿片段等 20+ 项。
  - **README 诚实自评**：明说只测过 2 个题材、小样本非盲评、同质化仍在、与上一发行版在可测指标上「无差异」。
- **优点**：自评态度稀有；「文档也是代码要过 CI」的思路很有价值。
- **缺点**：内容量巨大且是网文套路文本，自评也承认当前版本价值在减法；无运行时。
- **可复用部分**：INDEX 按需读取协议；文档一致性检查项清单；职责隔离原则。
- **与我们方案的差异**：`app/skill_library.py` 已解析 frontmatter / triggers / params 并做匹配与提示词装配，但没有 INDEX 中介与「按需文件建议」，也没有技能目录自检脚本。
- **判定**：**借工程方法**；不搬技能文本。

### 2.8 YJLZSL/Storyloom（中，表格原列）—— 已废弃，反面教材

- **定位（历史）**：本地桌面创作工作台（Tauri 2 + React + Fastify + SQLite + Node sidecar），7 种时间线视图、角色关系图、伏笔链路、三栏写作、Zen、地图、导出 WebGAL。
- **README 首页声明**：「该项目已废弃停止更新」，原因：生产中 Node sidecar 无法正确加载原生模块 `better-sqlite3`，导致工作区创建失败；图标不一致；首次启动 sidecar 超时；自动更新签名失败；结论是「问题源于底层架构选择（Tauri + Node.js sidecar），修复成本过高」。
- **优点（历史）**：功能面值得扫一眼 —— 7 视图时间轴、伏笔标记→回收链路、AI 对话持久化 + 工作区上下文注入、三段式消息做 KV 缓存优化、一键续写 / 伏笔回收 / 一致性检查。
- **缺点**：**已停更且存在无法修复的启动级缺陷**；`docs/_archive/` 58 份历史文档、`reports/` 14 份，工程管理负担重。
- **可复用部分**：仅「多视图时间线 / 伏笔链路 / 上下文注入清单」的信息架构。
- **与我们方案的差异**：我们 Python 单进程 + PyInstaller 恰好避开了它的死因；我们只有单一时间线视图 + 分支树；导出不支持 VN 引擎。
- **判定**：**从参考库剔除（或标注「仅历史参考」）**；把「不引入第二运行时 / sidecar」写进风险条款。

### 2.9 potatob26/PTB-Writing（中）—— 分支剧情节点模型简单直接

- **定位**：Vue 3 + TS + Express + better-sqlite3 + Electron 的本地写作 / 分支剧情工作台（小说 + 剧情双模式），MIT，仅 1★。
- **主要内容**：`server/routes/` 8 个路由、`client/src/`（30）、`electron/`（含 better-sqlite3 预编译产物）。
- **核心实现**：
  - `story_nodes` 表：`id / chapter_id / type(narration | line | choice | event) / parent_id / title / speaker / content / appearance / background / action / foreshadow(JSON) / choice_label / sort_order`；按 `parent_id` 成树即分支；删除节点时 BFS 收集所有后代级联删除。
  - `foreshadow` 挂在节点上：`{id, type: plant | reveal, text}`；导入 TXT/DOCX/PDF、导出 MD/TXT/Word/PDF/EPUB/JSON；Electron 打包自带原生模块预编译。
- **优点**：节点 + 伏笔的数据模型非常省事；MIT。
- **缺点**：1★、README 仅简介、无测试可见、维护弱；Electron 体积大。
- **可复用部分**：4 类节点 + 伏笔 plant/reveal 挂节点的信息架构，可对照我们分支内「情节节点 / 伏笔」的可视化。
- **与我们方案的差异**：我们是章节正文 + 时间线事件，没有「剧本 / 节点」编辑模式；世界线分支是整本小说维度而非章内节点树，定位互补。
- **判定**：**只看数据模型**，不借实现。

### 2.10 dongyanyuxuana/novel-craft（中）—— 最「产品化」的纯方法论技能包

- **定位**：通用小说创作 Skill（5 层：访谈 → 资料拆分 → 规格技法 → 写作循环 → 修订发布），主控 + 7 个子代理，MIT，61 篇 md。
- **主要内容**：`agents/` 7 个（interview-architect / setup-architect / novel-writer / scene-specialist / paragraph-reviewer / release-officer / memory-keeper）、`references/` 31 份规格（POV / 人物 / 描写 / 节奏 / 风格 / 反 AI / 世界观 / 爽点 / 修订 / 市场 / 平台…）、`references/11-writers/` 34 位作家技法库（世界 12 + 中国 12 + 网文 10）、8 大类型风格、避坑清单 13 类。
- **核心实现**（方法论层）：完稿审查官逐段 17 维度过筛、只审不写；记忆官维护六类共享记忆（bible / timeline / foreshadowing / payoff / canon / issues）；检查脚本校验禁词 / 转述词 / 字数；敏感场景按受众路由（全年龄 / 成人向）。
- **优点**：流程完整、角色分工清楚、技能内容成体系；MIT。
- **缺点**：纯 prompt / md，无运行时与测试；质量完全依赖模型；文件多，加载需要自律。
- **可复用部分**：「记忆官」六类共享记忆的划分；「审查官只审不写」的职责隔离；17 维审稿表可作为 Reviewer 维度配置来源；五层流程与我们的阶段对照。
- **与我们方案的差异**：我们 5 Agent 是 PlotDesigner / WorldBuilder / Writer / Reviewer / Editor，没有独立「记忆官」「资料架构师」；记忆由程序自动写入，不是角色维护；我们有 `writing_skills.py` 但无 17 维审稿权重表。
- **判定**：**借分类与维度**；不搬文本。

### 2.11 angel1411337-del/WriterOS（低）—— 专有代码，仅可概念参考

- **定位**：商业「连续性强校验」写作助手（面向 10 万字+ 长篇），Python 3.11 + SQLModel + PostgreSQL 16 + pgvector + LangChain + Docker，Obsidian 插件。
- **许可证事实**：README 写 **Proprietary - Source Available for Portfolio Viewing Only**，明确列举 **禁止使用 / 禁止 fork 或派生 / 禁止运行 / 禁止做竞品**；GitHub 识别为 `NOASSERTION`。仓库 2025-11-30 后无推送。
- **核心概念（仅记录）**：6 Agent（Producer / Profiler / Psychologist / Dramatist / Architect / Orchestrator）；`entities / relationships / sources / anchors` 模型与 `canon`（canon ↔ drift）分层；**5 模式查询路由**（Local / Global / Drift / SQL / Traversal）；角色心理状态与弧光跟踪。
- **优点**：概念名词有启发（canon/drift、按意图选检索模式）。
- **缺点**：宣传性 README，展示用仓库；`TEST_STATUS.md`、`TESTS_WORKING.md`、`FINAL_TEST_RESULTS.txt` 等多份测试状态互相矛盾，不可验证；许可证最严。
- **可复用部分**：**零代码复用**；概念层面可借鉴「canon / drift」与「按意图选检索模式」，但必须用我们自己的语言独立设计并验证。
- **与我们方案的差异**：我们文件存储、无向量库、无查询路由；一致性是轻量规则。
- **判定**：**仅概念参考；建议移入「禁止复用清单」**。

### 2.12 Unique-newbie/Notter（低）—— 「AI 只抽取、人批准才入库」的流程范本

- **定位**：离线优先的 Story Bible + 手稿管理（Next.js 16 + TS + 浏览器 IndexedDB），明确「不替用户写正文，只做抽取 / 审计 / 合并」，MIT，2★。
- **主要内容**：`src/components/` 31、`src/app/` 26、`src/lib/` 22、`src/services/` 3、`docs/` 5 篇（CANON_ENGINE / MERGE_ENGINE / AI_EXTRACTION / ARCHITECTURE / STORAGE）。
- **核心实现（据 docs）**：
  - **Canon Engine**：`/api/check-consistency`，先按当前场景参与者与地点构建局部上下文，再对 Story Bible 规则求值（硬启发式 + AI 补足），返回 `{severity: warning | error, context, suggestion}`；规则可扩展（实现 `ICanonRule` 并注册）。
  - **Merge Engine**：重复检测（UUID 精确 / 名称与别名 Levenshtein 模糊 / 属性启发置信度）；生成差异；不冲突的新字段自动合并；冲突标记，由用户选「Ours / Theirs / 手动编辑」。
  - **AI Extraction**：BYOK 浏览器直连；模板占位 `{{TEXT}} / {{CONTEXT}} / {{SCHEMA}}`；**Zod schema 校验**，失败把校验错误附回重试；**Review Receipt**：抽取结果必须用户审阅批准，才经 Merge Engine 或 Repository 写入。
- **优点**：小而清晰，是「人工可控」的典范；文档把引擎边界讲得很清楚。
- **缺点**：星少、Next.js / IndexedDB 不适用我们；文档详尽而实现量小，部分描述可能超前于代码。
- **可复用部分**：Canon 报告结构（severity / context / suggestion）→ 直接映射到 `app/consistency.py` 升级；Merge 的「非破坏自动合并 + 冲突标记」→ 未来导入合并 / 角色重名；「校验 → 重试 → 回执 → 批准」→ 伏笔抽取与旧书导入。
- **与我们方案的差异**：我们的 issue 没有 severity / suggestion 字段；生成结果直接写回，没有「抽取结果待批准」闸门。
- **判定**：**借流程模式（P0 可借）**；不引入 Next.js / IndexedDB。

### 2.13 ShadowLoveElysia/ElyHa（低）—— 图模型 + 操作日志 + 幽灵节点提案

- **定位**：图优先叙事创作（节点 / 边）+ LangGraph 多 Agent（Planner → Writer → Reviewer → Synthesizer）+ 人机协作，Python（FastAPI）+ React（ReactFlow）+ Rich TUI，AGPL-3.0，28★，2026-04 后未更新。
- **主要内容**：`elyha_core/models/`（node / edge / operation / project / snapshot / task）、`elyha_core/services/` 31 个、`LLMRequester/` 18 个多供应商适配器、`elyha_api`、`elyha_web`、`elyha_tui`、`docs/architecture.md`。
- **核心实现**：
  - `Node`（type: chapter / group / branch / merge / parallel / checkpoint；status: draft / generated / reviewed / approved；storyline_id；坐标）与 `Edge`（source / target / narrative_order）；`GraphService` 做 CRUD、重复边检测、禁环；`ValidationService` 校验 merge 入边约束与孤立节点。
  - `SnapshotService`：`operation_logs` append-only + `active_revision` 自增 + 快照文件，回滚 = 快照 + 重放后续操作。
  - `ContextService`：token 预算内组装当前节点 / 祖先 / 近期节点；`AIService` 提供单链路与多 Agent 编排。
  - 交互：**ghost-node**（AI 提案、人工采纳，不强制覆盖）。
- **优点**：节点模型 + 操作日志 / 快照回滚 + 「AI 提案不强制覆盖」三点扎实。
- **缺点**：**AGPL**；Web/TUI 双入口维护面大；2026-04 后停更；体量小但依赖 LangGraph / uv。
- **可复用部分**：node / edge 领域建模；append-only 操作日志 + 快照回滚；ghost-node 由人采纳。
- **与我们方案的差异**：我们的时间线 / 分支是目录 + 事件文件，不是节点图；`events` 总线不持久，没有统一的审计日志与回滚。
- **判定**：**只借「op log + 快照回滚」「提案不落盘」两种模式**；不复制代码。

### 2.14 leapwithluvi/storycraft-skills（低）—— 23 个细粒度技能 + 多平台清单

- **定位**：面向多 AI 编程助手的 23 个小说工艺技能（纯 Markdown + 平台 plugin manifest），零运行时依赖，MIT，2026-12-14 仍在更新。
- **主要内容**：`skills/novel-*/SKILL.md` 23 个（brainstorming、chapter-outline、chapter-drafter、continuity-checker、deep-pov、dialogue-subtext、lore-bible、master-reviewer、mega-serial-architect、pacing-doctor、plot-architect、premise-hook、prose-stylist、scene-beater、sensory-immersion、session-memory、structural-editor、twist-architect、worldbuilder、using-storycraft…）；`hooks/` 会话启动钩子；`templates/`（story-state / story-bible / chapter）；`scripts/validate-skills.mjs`；十余个平台 manifest（Claude / Cursor / Codex / Kimi / Gemini / Hermes / Muse / OpenCode / Devin / Pi / Antigravity）。
- **优点**：技能拆分粒度细、`using-storycraft` 的「先路由再加载子技能」入口清楚；跨平台分发清单是现成参考；有验证脚本。
- **缺点**：纯提示词，效果不可验证；23 个技能如果不通过入口路由很难被发现；部分内容与其他技能包同质。
- **可复用部分**：技能职责清单（对照我们技能库分类）；路由入口模式；`validate-skills` 思路；`story-state.template.md` 字段形状。
- **与我们方案的差异**：我们已有 `skill_library` 与 SKILL.md 格式；差在技能内容组织与路由入口。
- **判定**：**借结构与校验**；不搬文本。

---

## 3. 建议采纳与规避

### 3.1 采纳清单（按来源标注「借思想 / 借结构 / 借算法」）

| 编号 | 采纳内容 | 来源 | 采纳形态 | 落点 |
|---|---|---|---|---|
| A1 | 伏笔 / 资源的「状态 + 章号」账本（planted / resolved / status / importance） | knowrite、PTB、tomato、novel-craft | 借结构 | W1 |
| A2 | 一致性检查规则化：`rule_id + severity + evidence + suggestion`；新增死角色活跃 / 角色缺席 / 沉睡伏笔 / 时间线倒挂 | Notter、tomato | 借结构 + 重写规则 | W2 |
| A3 | 确定性文本体检：对话比、句长、段长、AI 副词 / 比喻、全知泄漏、转场黑名单 | tomato（+ knowrite 综合分） | 借规则清单，重写为纯函数 | W3 |
| A4 | 章状态投影：append-only 事件 → 按章折叠状态 → 查询「第 N 章时某人 / 某物是什么状态」 | knowrite、neuro-book、ElyHa | 借思想，轻量实现 | W4 |
| A5 | 记忆检索加权（重要度 / 时近 / 强化 / 需求 / 实体关注 / 章节距离）+ 索引三路合并 + 检索即强化 | NovelClaw | 借算法 + 工程模式 | W5 |
| A6 | 评审 0–1 综合分 + 修订轮次上限 + 工业 / 自由双模式 | knowrite、mythpen、novel-craft（17 维） | 借公式与流程 | W6 |
| A7 | 世界线 / 分支元数据补 `fork_trigger / fork_kind`；区分「故事内安放顺序」与「章节讲述顺序」 | neuro-book ADR 0042/0043、ElyHa | 借概念与字段 | W7 |
| A8 | 技能 INDEX 按需加载 + 技能目录自检脚本 | silver、storycraft | 借工程方法 | W8 |
| A9 | 能力注册表（capability 开关）+ 工具循环上限 + JSON 校验失败重试一次 | NovelClaw、mythpen、Notter | 借模式 | W9 |
| A10 | 旧书导入：抽取 → schema 校验 → 待审核回执 → 人工批准 → 入库（含合并冲突标记） | Notter、mythpen | 借流程 | W10 |

### 3.2 规避清单

| 编号 | 规避点 | 原因 |
|---|---|---|
| B1 | **不复制 AGPL / GPL / 专有仓库代码**：knowrite、neuro-book、ElyHa（AGPL-3.0）；mythpen（GPL-3.0）；WriterOS（专有，禁止使用 / 派生 / 运行） | 传染性与法律风险；MIT 仓库（NovelClaw / Writingway / tomato / silver / novel-craft / Notter / storycraft / PTB）可借鉴算法与结构，但应署名并避免整文件复制 |
| B2 | **不引入第二运行时与重依赖**：不学 Storyloom 的 Tauri + Node sidecar；不引入 PostgreSQL / pgvector / Chroma / Redis / Next.js | Storyloom 已因 sidecar 无法修复而废弃；我们保持单进程桌面 + 零新增运行期依赖 |
| B3 | **不把内核改造成事件溯源 / 「世界线＝视图」**：不照 neuro-book ADR 0039/0042 重写存储 | AGPL + 体量与回归成本；用派生投影与缓存即可拿到 80% 收益 |
| B4 | **不做正文级 diff / 三方合并** | neuro-book ADR 0037 明确否决；我们的分支是独立目录天然隔离；三路合并只用于结构化 JSON 索引 |
| B5 | **不整包搬提示词 / 技能文本** | 质量不可验证、同质化、体积；silver 自评已承认同质化问题 |
| B6 | **不把网文经验阈值当普适真理** | 对话比 40%、句长 25、段 3 行是对特定平台的经验值；必须可配置 + 按题材给默认 + 基线样本回归，避免把好稿判坏 |
| B7 | **不以 star 数、README 或表格「初步建议」当核验结论** | 本次已修正两处（Storyloom 已废弃、WriterOS 非开源） |

---

## 4. 具体修改方向（Work Packages）

> 通用约定：领域纯函数放 `app/domain/`（不得 import `app.*` / `tkinter`）；跨模块编排放 `app/application/`；写盘统一走 `app/storage.py` 的 `atomic_write_text` / `atomic_write_json`；面板代码位于 `app/ui/panels/`（不要出现 `app.panels` 字面量）；新模块单测目标 100% 覆盖。

### W1 结构化伏笔账本（P0）

- **目标**：伏笔从「提示词关键词」升级为「有状态、有章号、可查询、可判定沉睡」的账本。
- **落点**：
  - 新增 `app/domain/foreshadow.py`：`ForeshadowItem`（`id / text / planted_chapter / resolved_chapter / status(open|resolved|abandoned) / importance / tags`）与纯函数：`is_open_at(item, chapter)`、`dormant_chapters(item, at_chapter)`、`apply_resolve(item, chapter)`、`validate_item(item)`（`resolved_chapter >= planted_chapter` 等）。
  - 新增 `app/application/foreshadow_ledger.py`：`ForeshadowLedger(novel_dir)`；读写 `memory/foreshadow.json`（`atomic_write_json`，写后发布事件供面板刷新）；接口 `add / resolve / abandon / open_at(chapter) / dormant(at_chapter, max_idle=3) / all()`。
  - 修改 `app/application/build_context.py` 的「未回收伏笔」段：优先读账本，账本为空时回退现有「摘要关键词」逻辑（保持向后兼容）。
  - 修改 `app/application/writing_stages.py`：PlotDesigner 输出中的 `foreshadowing` 条目自动登记为 `open`（按当前章为 `planted_chapter`）。
  - 修改 `app/consistency.py`：新增沉睡伏笔检查（依赖 W2 结构，默认 `max_idle=3`）。
  - 测试：`tests/test_foreshadow_ledger.py`（纯函数穷举 + 原子写/损坏恢复 + 上下文注入 + 兼容旧数据）。

### W2 连续性检查规则引擎升级（P0）

- **目标**：`app/consistency.py` 从「若干检查函数」升级为「带规则 id、严重级、证据、建议」的可扩展检查器。
- **落点**：
  - 修改 `app/consistency.py`：`ConsistencyIssue` 增加带默认值的字段 `rule_id: str = ""`、`severity: str = "warning"`（`critical | warning | info`）、`evidence: str = ""`、`suggestion: str = ""`（位置参数保持兼容）；新增聚合入口 `check_all(novel_dir, chapter, text) -> dict`，`format_issues` 输出带图标与建议（保持旧字段）。
  - 新增 `app/domain/continuity_rules.py`（纯函数）：`dead_character_active(characters, chapter_activity, chapter)`（critical）、`absent_character(characters, last_seen, chapter, thresholds={protagonist: 8, antagonist: 8, other: 12})`、`timeline_regression(events)`（事件章序倒挂 / 同章时间锚点冲突）、阈值常量集中定义。
  - 规则清单（`rule_id` 稳定不随文案变）：`character_age`、`character_gender`、`character_faction`、`timeline_sanity`、`dead_character_active`、`absent_character`、`dormant_foreshadow`、`timeline_regression`。
  - 面板：`app/ui/panels/` 现有质检 / 一致性输出面板展示 severity 图标与「建议」列（不新增面板，改渲染即可）。
  - 测试：`tests/test_consistency_rules.py`（每条规则正反例 + 旧断言不回归 + `format_issues` 快照）。

### W3 确定性文风体检（P0）

- **目标**：在 Reviewer 之前用零 token 的规则算出硬指标，违规项作为审校输入与面板提示。
- **落点**：
  - 扩展 `app/domain/prose.py`：`prose_metrics(text) -> dict`（字数、对话占比、平均/最长句长、超长句比例、段行数分布、AI 副词密度、比喻密度）；`prose_lint(text, thresholds=None) -> LintReport`；`DEFAULT_THRESHOLDS` 集中在 domain（`dialog_ratio_min=0.40`、`sentence_max=25`、`para_max=3`、`ai_adverb_max_per_1000`、`omniscient_terms`、`transition_blacklist`）；仅对中文文本启用，英文按词数走另一组默认值。
  - `app/application/writing_stages.py` 的 `EvaluateReview`：先跑 `prose_lint`，把 `LintReport` 的指标与违规项并入审校输入（不改审校 prompt 的既有字段语义），并将指标写入评审记录（`app/review_store.py` 已有存储则加字段）。
  - 面板：`app/ui/panels/` 的章节分析 / 风格面板展示指标条与违规列表（点击定位到句）。
  - **防误判**：首版只把 `critical` 级（如全知泄漏、段落超长）作为「硬打回」，其余只提示；提供 `config_defaults.py` 开关，可按题材覆盖阈值。
  - 测试：`tests/test_prose_lint.py`（好 / 坏 / 边界样本、中英混合、性能 < 20 ms 每万字、阈值覆盖）。

### W4 章状态投影（P1）

- **目标**：在不改存储模型的前提下，得到「第 N 章时角色 / 物品 / 关系」的派生状态，供上下文、一致性与分支继承复用。
- **落点**：
  - 新增 `app/domain/chapter_state.py`：纯函数 `fold_state(initial, events) -> dict`、`state_at(initial, events, chapter)`；事件形状 `{chapter, subject_type, subject_id, field, from, to, reason}`；同字段「后写胜出」；无 `changes` 字段的描述性旧事件跳过（不影响现有时间线）。
  - 新增 `app/application/chapter_state.py`：从 `timeline_store` 读事件 + 角色初始表生成投影（派生缓存文件放 `memory/cache/`，可删可重算；写入仍走原子写；缓存以事件文件 mtime/大小为失效指纹）。
  - 接入：
    - `app/application/build_context.py`：写作上下文增加「截至上一章的状态摘要」（与现有「活跃角色」段互补，去重）。
    - `app/application/create_branch.py` + `app/domain/lineage.py`：继承计划里的初始状态改为来源线在 `origin_chapter` 的 `state_at` 快照（现为整目录复制后按代施改）；保留现有 `apply_age_progression` / `apply_death_status` 作为「跨代变换」。
    - `app/consistency.py`：`character_age` 等规则可对照 `state_at(chapter)` 而非只看当前档案。
  - 测试：`tests/test_chapter_state.py`（任意章查询 == 逐步折叠、分支切口一致性、缓存失效、坏事件跳过并记诊断）。

### W5 记忆检索加权与索引三路合并（P1）

- **目标**：`app/memory_manager.py` 的检索质量与并发写安全性对齐 NovelClaw。
- **落点**：
  - 修改 `app/memory_manager.py`：
    - `_calculate_relevance` 组合因子：`类型/条目重要度`（`importance` 字段 + 类型基权表）、`时近性`（保留现有 `_calc_freshness`）、`强化度`（`_increment_reference` 计数归一）、`需求加权`（query 命中人物 / 世界 / 情节 / 事实关键词表）、`章节距离`（用于章摘要 / 时间线条目）；权重表集中为模块常量（可配）。
    - 「检索即强化」：`retrieve_relevant` 返回的条目累加 `retrieval_count`（低频批量落盘，不进热路径）。
    - 索引保存：读入时保留 `base` 快照，写回时读回磁盘 + 三路合并（dict 递归；带 `id` 的 list 按 id 合并）+ 进程内锁 + `atomic_write_json`；跨进程锁先不做（桌面单进程为主），在代码注释与 `docs/` 注明限制。
  - 测试：`tests/test_memory_ranking.py`（5 类查询 top1 断言 + 权重覆盖）、`tests/test_memory_index_merge.py`（两写者改不同字段 / 不同条目 / 删除条目不丢；同字段后写胜出）。

### W6 评审综合分与审校轮次上限（P1）

- **目标**：把「审校分数 + 文风体检 + 字数偏差 + 重复度」压成 0–1 综合分，并给修订循环明确上限与退出条件。
- **落点**：
  - 新增 `app/domain/quality.py`：`gaussian(actual, target, sigma)`、`fitness(*, review_scores, lint_report, word_count, target_words, repetition=None, weights=None) -> float`；默认权重常量与公式注释（借鉴 knowrite Fitness，数值按我们基线重标）。
  - `app/config_defaults.py`：新增键（`review.max_rounds=3`、`review.fitness_threshold`、`review.mode=industrial|free`）。
  - `app/application/writing_stages.py` / `collaboration.py`：修订循环按 `max_rounds` 封顶；达阈值提前退出；未达阈值记录「待人工」状态，不静默吞掉。
  - 审稿维度：可参考 novel-craft 17 维与 mythpen 六叙事维度整理为 Reviewer 维度配置（首版只做配置表，不改提示词结构太多）。
  - 测试：`tests/test_quality_fitness.py`（单调性、边界、轮次上限、提前退出、达到阈值）。

### W7 世界线元数据与双序语义（P2）

- **目标**：让分支记录能表达「为什么分叉、哪种分叉、切口在哪」，并在时间线上区分「故事内顺序」与「讲述顺序」。
- **落点**：
  - `app/domain/lineage.py`：`LineageRecord` 增加带默认值的 `fork_kind: str = ""`（`branch | time_travel | if_line | dream` 之一或空）与 `fork_trigger: str = ""`（自由文本 / 简短原因）；`from_meta / to_meta` 兼容旧记录（缺省空串）。
  - `app/application/create_branch.py`：`create_branch(..., fork_kind="", fork_trigger="")` 透传；`app/application/list_branches.py` 输出新字段；`app/ui/panels/lineage_panel.py` 与 `timeline_panel.py` 分支树展示标签（如「回溯 · 第 12 章」）。
  - `app/domain/timeline.py`：为事件增加可选 `narrative_order`（讲述序，默认 = 章序），`branch_tree` / `timeline_ui` 可按安放序或讲述序排序（只做视图排序，不改存储）。
  - 测试：扩展 `tests/test_create_branch.py` 与时间线排序测试；旧分支数据读取兼容。

### W8 技能库索引按需加载与自检（P2）

- **目标**：技能库支持「先读 INDEX 再按需取文件」，并提供可纳入预检的校验脚本。
- **落点**：
  - `app/skill_library.py`：若技能根存在 `INDEX.md`，解析为 `Skill.index`（分类 → 文件清单）；`MatchResult` 增加「建议读取文件」列表（不预读正文）；`default_skills_dir()` 不动（`~/.ai_novel_writer/skills`）。
  - 新增 `scripts/check_skills.py`：扫描指定技能目录（默认 `~/.ai_novel_writer/skills`，可传参）：frontmatter 必填（name / description）、name 唯一、`INDEX.md` 引用的文件存在、引用无死链、无控制字符、体积上限；退出码非 0 表示有问题；纳入 `scripts/preflight.py` 的可选步骤（默认只对存在的用户目录执行，不存在则跳过）。
  - 面板：`app/ui/panels/skill_library_panel.py` 展示「按需读取建议」与解析告警（已有 warnings 字段）。
  - 测试：`tests/test_skill_library_index.py`、`tests/test_check_skills_script.py`（好 / 坏技能夹具）。

### W9 能力注册表与工具治理（P2）

- **目标**：把扩展能力做成可开关的 capability；Agent 工具循环有上限、有校验重试。
- **落点**：
  - `app/extension_registry.py`：为条目增加 `capability` / `default_enabled` / `requires` 元数据（兼容现有插件 / MCP 条目），提供 `enabled_capabilities()`。
  - `app/novel_agent.py`：`max_tool_rounds`（配置键，默认 30，封顶可配），超限终止并记一条诊断；工具返回 JSON 校验失败时附错误重试一次（借鉴 Notter Zod 重试），仍失败则不写入并回报。
  - 测试：超轮次终止、禁用能力不进工具表、坏 JSON 重试一次后放弃。

### W10 旧书导入「抽取 → 回执 → 批准」流程（P2）

- **目标**：把已有书稿读入后生成待审的角色 / 世界观 / 时间线条目，用户批准才落盘。
- **落点**：
  - 新增 `app/application/import_book.py`：输入文件（复用 `app/reading_manager.py` / 格式转换能力）→ 调用 AI 抽取（JSON schema 约定）→ 校验（schema 失败重试一次）→ 写成 `pending_import.json`（含原始片段引用，便于核对）→ 用户逐条批准后走 `novel_store` / `memory_manager` 写入；冲突条目带「新 / 旧」两个值，由用户选择（Notter Merge 思路，首版不做模糊匹配自动合并，只做同名冲突标记）。
  - 面板：新增导入向导页（或在现有导入面板加步骤）。
  - 测试：`tests/test_import_book.py`（校验失败不落盘、拒绝即不写、批准后写入且幂等）。

---

## 5. 优先级排序

| 级别 | 工作包 | 价值 | 成本 | 风险 | 依赖 |
|---|---|---|---|---|---|
| **P0** | W2 连续性规则引擎升级 | 高：直接把 `consistency` 变成可展示、可执行的质检报告 | 低（改 1 个模块 + 新增 1 个纯函数模块） | 低：规则阈值可配、旧输出兼容 | — |
| **P0** | W3 确定性文风体检 | 高：零 token 硬指标，补上「文风可量化」短板 | 低（扩 `domain/prose.py` + 评审前挂钩） | 中：阈值误判需基线样本回归 | — |
| **P0** | W1 结构化伏笔账本 | 高：伏笔从关键词变账本，支撑 W2 的沉睡伏笔 | 低-中（新增 2 模块 + 3 处接入） | 低 | 与 W2 协同（W2 的 dormant 规则依赖 W1） |
| **P1** | W6 评审综合分 + 轮次上限 | 中高：评审结果可比较、循环可控 | 中（新 domain 模块 + 配置 + 流程改动） | 中：权重需按基线调，避免为分数优化 | W3（lint 指标） |
| **P1** | W4 章状态投影 | 中高：为上下文 / 一致性 / 分支继承提供统一「当时状态」 | 中（新模块 + 事件约定 + 缓存） | 中：事件数据质量决定投影质量 | W1（可选） |
| **P1** | W5 记忆检索加权 + 三路合并 | 中：记忆召回更准，并发写更稳 | 中（改 `memory_manager.py` 核心路径） | 中：权重影响生成表现，需要基线回归 | — |
| **P2** | W7 世界线元数据与双序 | 中：分支语义更清楚，时间线视图增强 | 低（字段 + 透传 + 展示） | 低：旧数据兼容 | — |
| **P2** | W8 技能索引与自检 | 中低：技能库工程化 | 低-中 | 低 | — |
| **P2** | W9 能力注册表与工具治理 | 中低：扩展治理与成本保护 | 中 | 低 | — |
| **P2** | W10 旧书导入流程 | 中：新增获客能力 | 高（UI + 流程 + 抽取） | 中：抽取质量不稳定，需人工闸门 | 依赖 W1/W4 的字段形状 |

**排期建议**：先在一个迭代内串行完成 W1 → W2 → W3（均为确定性逻辑、可测、不触碰现有生成主链路的行为语义），随后做一轮全量回归与基线样本校准（W6 依赖的阈值与权重也在此校准），再推进 W4/W5。

---

## 6. 风险与注意事项

### 6.1 许可证红线（先看）

- **AGPL-3.0**：knowrite、neuro-book、ElyHa —— 不复制任何代码片段、不派生文件、不搬运数据结构实现；只读其 ADR / 文档并用自己的语言重写。
- **GPL-3.0**：mythpen —— 同上。
- **专有（WriterOS）**：README 明确「仅作品展示，禁止使用 / fork / 派生 / 运行」；不保留可识别代码 / 结构，仅可作概念参考。
- **MIT**：NovelClaw、Writingway、tomato-novel-studio、silver-novel-skills、novel-craft、PTB-Writing、Notter、storycraft-skills、Storyloom（已废弃）—— 可借鉴算法与结构，引用需保留原版权与许可声明；仍建议「重写成我们的实现 + 测试」而非整文件拷贝。
- 表格中「初步建议」多数写了「复用前评估义务」，落地时以本报告 B1 为准：**能借的是思想，代码一律重写**。

### 6.2 架构与依赖风险

- **不引入第二运行时**：Storyloom 的 Tauri + Node sidecar 已因原生模块 / 启动失败宣布废弃，证明打包链路越复杂越易碎；我们保持单进程 Python + PyInstaller。
- **不引入重基础设施**：PostgreSQL / pgvector / Chroma / Redis / Next.js 均不引入；如未来要做向量检索，只做**可选适配器**（默认关闭、缺失即可退化为关键词检索）。
- **不改内核**：neuro-book 的 ADR 0039 给出实测代价（日志增长与 Git 体积、重放耗时），且其方案为 AGPL；我们用派生投影（W4）而不是事件溯源内核。
- **不做正文 diff 合并**：neuro-book ADR 0037 已否决；分支以独立目录隔离，不共享正文文件。

### 6.3 数据安全与兼容

- 新增的派生缓存（章状态投影、检索强化计数）必须**可删可重建**，删除后计算出的结果与不删除时逐字一致（与 neuro-book「淘汰只丢派生缓存」的原则一致）。
- 所有写盘走 `app/storage.py` 的 `atomic_write_text` / `atomic_write_json`；结构化索引的三路合并只用于 JSON 索引，**不用于正文**；合并冲突明确记录（后写胜出）而不是静默吞掉。
- 旧数据向后兼容：`LineageRecord` 新字段、`ConsistencyIssue` 新字段、时间线事件 `changes` 字段都必须有默认值；旧文件可读、旧测试不改断言即可过。
- 伏笔 / 状态投影的事件约定一旦发布，字段名与语义稳定（变更须走迁移 + 文档 + 测试）。

### 6.4 产品与质量风险

- **阈值不是真理**：`对话比 40% / 句长 25 / 段 3 行 / 沉睡伏笔 3 章 / 主角缺席 8 章` 都是特定平台经验值，必须：可配置、有题材默认、有「基线样本」（至少 10 篇已知好稿）验证不误杀；先做提示，`critical` 才打回。
- **分数只做相对比较**：W6 的综合分不可跨模型 / 跨版本直接比大小；仅用于「迭代是否变好」与阈值判定。
- **不要用规则替代审校**：确定性规则只覆盖表层特征，与 LLM 评审互补；`prose_lint` 的违规项是审校输入，不是最终判决。
- **人工闸门**：旧书导入与 AI 抽取不得自动写入 `novel_dir`（Notter Review Receipt 原则），必须「先回执、后批准」。

### 6.5 与本仓工程约束的兼容（执行时必查）

- 分层守卫 `scripts/check_layering.py`：`app/domain` 不得 import `app.application` / `app.adapters` / `app.providers` / `app.ui.panels` / `tkinter` 等；新规则纯函数必须放 domain 且只依赖标准库与 domain 内模块。
- 面板包已搬迁到 `app/ui/panels/`，旧路径 `app/panels/` 仅剩兼容层：**新增 / 修改 UI 代码不得出现 `app.panels` 字面量**，否则 `tests/test_panel_package_move.py` 会失败。
- CI 门禁：`ruff check` / `ruff format --check`（`app/ tests/ backend/ scripts/`）；`scripts/mypy_blocking_modules.txt` 内的模块须过 mypy；`pytest` 覆盖率门槛 97%，新模块目标 100%。
- CI 的测试选择器守卫：`tests/test_ci_selection_guard.py` 会防 `-k "not Tk"` 的子串误剔除，新增测试类名 / 用例名不要出现跨词边界的 `tK`。
- `scripts/preflight.py --no-fix` 与 `scripts/check_layering.py` 在提交前必须通过；文档变更后如涉及 `docs/MODULE_DEPENDENCY_MAP.md`，须运行 `scripts/module_graph.py` 重算。
- 改动生成主链路（`writing_stages.py` / `build_context.py` / `memory_manager.py`）时，需补「基线回归」：用固定样例跑 5 Agent 流程，对比字数 / 评分 / token 消耗变化，确认不是回退。

---

## 附录 A：14 仓库元数据核验快照（2026-12-15 抓取）

| 仓库 | 语言 | 许可证 | 星数（实抓） | 表内星数 | 最后推送 | 体积(KB) | 本次判定 |
|---|---|---|---|---|---|---|---|
| iLearn-Lab/NovelClaw | Python | MIT | 379 | 375 | 2026-10-12 | 62,513 | 源码可借鉴 |
| knoai/knowrite | TypeScript | AGPL-3.0 | 17 | 17 | 2026-05-09 | 1,164 | 只借思想 |
| notnotype/neuro-book | TypeScript | AGPL-3.0 | 853 | 797 | 2026-12-15 | 392,368 | 只借 ADR 思想 |
| niyongsheng/mythpen | TypeScript | GPL-3.0 | 119 | 110 | 2026-12-11 | 3,088 | 只借数据模型与流程 |
| a-omukai/Writingway | Python | MIT | 210 | 206 | 2026-07-25 | 26,945 | 借交互与校验模式 |
| luokexiaoguo/tomato-novel-studio | Python(脚本) | MIT | 8 | 7 | 2026-10-11 | 189 | 借规则清单（P0） |
| jialanhu0915/silver-novel-skills | Markdown | MIT | 17 | 17 | 2026-12-04 | 842 | 借工程方法 |
| YJLZSL/Storyloom | TypeScript | MIT | 4 | 4 | 2026-06-22 | 29,942 | **已废弃，剔除** |
| potatob26/PTB-Writing | Vue | MIT | 1 | 1 | 2026-08-03 | 3,489 | 只看数据模型 |
| dongyanyuxuana/novel-craft | Markdown | MIT | 6 | 5 | 2026-12-14 | 1,143 | 借分类与分工 |
| angel1411337-del/WriterOS | Python | 专有(NOASSERTION) | 3 | 3 | 2025-11-30 | 67,764 | 仅概念；建议移出 |
| Unique-newbie/Notter | TypeScript | MIT | 2 | 2 | 2026-08-27 | 689 | 借流程模式（P0） |
| ShadowLoveElysia/ElyHa | Python | AGPL-3.0 | 28 | 28 | 2026-04-02 | 1,429 | 只借模型思想 |
| leapwithluvi/storycraft-skills | JS(脚本) | MIT | 4 | 4 | 2026-12-14 | 728 | 借技能拆分与路由 |

> 说明：星数、推送时间、体积随仓库变化；本表为 2026-12-15 UTC 的 API 实抓值，与表格「检索时星数」的差异属正常漂移。

## 附录 B：本次实际读取的证据文件

- **NovelClaw**：`apps/novelclaw/capability_registry.py`；`apps/multiagent/rag/{memory_system,consistency_checker,turning_point_tracker}.py`；`apps/multiagent/utils/memory_store.py`；`apps/multiagent/workflow/executor.py`；`apps/multiagent/agents/{judge_agent,writer_agent}.py`；`docs/{AGENT_API,IMPROVEMENTS.zh-CN}.md`；完整文件树。
- **knowrite**：`src/services/{temporal-truth,truth-manager,fitness-evaluator,character-memory}.ts`；`src/services/novel/chapter-planner.ts`；`docs/{ADVANTAGES,system-review-6-perspectives}.md`；完整文件树。
- **neuro-book**：`docs/adr/{0022,0030,0037,0038,0039,0041,0042,0043}-*.md`；完整文件树。
- **mythpen**：`docs/SPEC_1.0.md`；`CLAUDE.md`；完整文件树。
- **Writingway**：`compendium/{compendium_manager,context_panel}.py`；`muse/prompt_handler.py`；`project_window/project_model.py`；完整文件树。
- **tomato-novel-studio**：`SKILL.md`；`scripts/{ss-check,continuity-check,story-state}.py`；完整文件树。
- **silver-novel-skills**：`SKILL.md`；`check_consistency.py`；`shared/templates/character_relationship_network.md`；完整文件树。
- **Storyloom**：README（含废弃声明）；完整文件树。
- **PTB-Writing**：`server/routes/nodes.js`；`client/src/types.ts`；完整文件树。
- **novel-craft**：`SKILL.md`；完整文件树。
- **WriterOS**：README；`docs/{architecture,schema}.md`；完整文件树。
- **Notter**：`docs/{CANON_ENGINE,MERGE_ENGINE,AI_EXTRACTION,ARCHITECTURE}.md`；完整文件树。
- **ElyHa**：`elyha_core/models/{node,edge,snapshot}.py`；`docs/architecture.md`；完整文件树。
- **storycraft-skills**：`docs/ARCHITECTURE.md`；完整文件树（23 个 `skills/*/SKILL.md` 路径）。
