# 更新日志

> 版本号单一权威源为 `pyproject.toml`，`app.__version__` 与 README 均与之一致
> （由 `tests/test_version_consistency.py` 守护）。

## 未发布 (2026-12-24) · 除移动端外全面优化

**范围**：`mobile-app/` 不动，其余全线收口 —— ① 已实现却没入口的能力补入口；
② 产品层补完；③ 体验打磨；④ 工程质量与文档；⑤ 安全运维。

### 功能补入口（「实现得再完整，没有入口就等于不存在」）

- **伏笔账本**（第 22 个面板 `app/ui/panels/foreshadow_panel.py`，441 行）：
  `ForeshadowLedger.resolve / abandon` 此前**零生产调用**，现在三状态列表 +
  新增 / 回收 / 放弃三条路径全部可达；登记进 `registry.NATIVE_PANEL_MODULES`
  与 PyInstaller `hiddenimports`，面板数门禁 21 → 22。
- **回炉归档**（`rework_panel`）：历史版本查看、按状态筛选、打开归档目录。
- **MCP 自检**（`mcp_panel`）：一键跑「本应用 MCP 工具自检」。
- **阅读器**（`reader_ui`）：阅读进度保存/恢复、删书签、统一导入导出委托。
- **云同步增量**（`toolkit_ui`）：`CloudStorageManager.sync_novel` 接上按钮。
- **生图模型下拉**（`lifecycle_ui`）：`list_models` + 「拉取模型列表」按钮，
  探测走只读配置代理，不污染 `self.config`。
- **整卷名场面**（`navigation` + `scene_detector`）：菜单入口 + `detect_for_volume`
  支持整卷（`SCENE_TYPE_LABELS` / `build_scene_prompt_text` / `scene_prompt_filename`）。

### 产品层

- **Web 端四处真缺陷**（`frontend-react/`）：
  - `Editor.tsx`：续写/扩写/润色/改写**四个按钮共用同一个请求**（`action` 从未
    被使用）→ 按动作分别构造请求（续写走 `/v1/generate/chapter`，其余走
    `/v1/optimize/content` 且 `optimization_type` 各不相同）；续写结果为**追加**、
    其余为**替换**；
  - `Tools.tsx`：四个「快速操作」按钮**没有 onClick** → 全部接上真实接口
    （名场面/对话/大纲/风格）并渲染结果；
  - `Settings.tsx`：只写 localStorage，`setApiKey` **全仓零调用** —— 默认
    `ENABLE_AUTH=true` 下 Web 端必然 401 → 新增「后端访问凭据」卡片并真正落盘；
  - `App.tsx`：版本号硬编码 `v2.5.0`（实际 3.4.2）→ `define __APP_VERSION__`，
    Vite 从 `../pyproject.toml` 注入（Docker 构建上下文只有 `frontend-react/`，
    故回退 `package.json`，拒绝 `0.0.0`）。
  - 顺带：编辑器快捷键卡片写着未绑定的 Ctrl+S/F11 → 改为真实可用的
    Ctrl+Enter 与导出按钮；`wordCount` 由 state+effect 改为派生。
- **版本检查**（`app/version_check.py`）：查 GitHub Releases 判断有没有新版本。
  检查**失败 ≠ 已是最新**（`UpdateInfo.ok` 与 `has_update` 分开），网络异常
  一律转成 `error` 不抛；菜单「帮助 → 检查更新」+ 关于弹窗按钮，均走
  `BackgroundRunner` 后台线程。
- **新手引导**（`app/first_run.py`）：首次启动 5 步（先配 AI → 新建 → 大纲 →
  生成/回炉 → 22 面板），标记独立存 `~/.ai_novel_writer/first_run.json`，
  损坏/缺失按"没看过"处理，写不进去静默（返回 `False`）。
- **插件信任边界文档**（`docs/PLUGIN_SYSTEM.md`）：装 / 启 / 跑三层责任划分表
  + 给插件作者的约定（能力函数名经源码核对）。

### 体验与安全运维

- **`_MEI*` 残留清理**（`app/runtime_cleanup.py`）：打包态启动回收异常退出遗留的
  解包目录（只删陈旧 `_MEI*`，自身目录永不删，失败静默）。
- **8 条主窗口快捷键**（`novel_app.py`）：Ctrl+S/N/O/E、F11、F1、Ctrl+Q、F5，
  每条都有"目标处理函数存在"守卫。
- **生产 compose 密钥强制**：`JWT_SECRET / DB_PASSWORD / API_KEYS /
  REDIS_PASSWORD / GRAFANA_PASSWORD` 一律 `${VAR:?}`，不再 `:-` 静默回落空值。
- **nginx 死路由清理**：删掉 `location /api/novel/auth/login`（代理到后端
  **不存在**的 `/api/v1/auth/login`，S5 声明全仓无 /login）+ 孤立的 `zone=login`。

### 工程质量

- **CI**：新增 `build-frontend` 作业（npm ci + lint + build + 产物版本注入校验）；
  修掉 `status` 汇总**漏检 `release`** 的既有缺陷（needs 里有、循环里没有）。
- **后端限流真实缺陷**：`/api/v1/rate-limit/info` 此前**每请求新建空限流器 ⇒
  usage 恒 0**。新增 `process_rate_limit_store()` 让中间件与端点共用同一份；
  `DynamicRateLimiter.__init__` 新增 `store=` 参数（默认仍自建，保持测试隔离）。
- **后端测试**：新增 `backend/tests/test_rate_limiter_dispatch.py`（10 条），
  `rate_limiter.py` 75.6% → 96.3%，后端 TOTAL 83.7% → **87.8%**（165 passed）。
- **文档收口**：`README.md` 徽章与面板数（21→22）/用例数、`docs/PROJECT_CHARTER.md`
  （v1.1、15 处 `[待填写]` 清零、覆盖率 ≥97%）、`docs/RISK_REGISTER.md`
  （看板数字与登记表自洽，删掉无来源的 75%/月度增减）、
  `docs/MODULE_DEPENDENCY_MAP.md` 重算（165 模块 / 503 边 / 2 latent 环）。
- **新增回归守卫**：`tests/test_full_optimization_20261224.py`（52 条）、
  `tests/test_version_check.py`（49 条）、`tests/test_first_run.py`（22 条）、
  `tests/test_ci_status_summary.py`（4 条）。

## 未发布 (2026-12-16)

**本轮定位**：按《上司的意见》第六节的收敛顺序，把剩余三项（世界线分支创建端到端、
插件与 MCP 扩展注册表统一、面板包搬迁）全部收口，并把每条边界落成可执行的守卫。

**第二批（承《参考库评审》W1–W10）**：按 `docs/REFERENCE_LIBRARY_REVIEW_20261215.md`
的十个工作包，把外部仓库里可借的**思想**逐条落成分层实现 —— 领域纯函数放
`app/domain/`、编排放 `app/application/`、面板放 `app/ui/panels/`、预检脚本放
`scripts/`。AGPL / GPL / 专有参考一律「只借结构与思路、代码全部重写」，不引入第二运行时、
不引入重基础设施、不改事件存储模型。同时新增第 21 个面板「旧书导入」，把
「抽取 → 待审回执 → 逐条批准」做成人工闸门。

### 世界线：分支创建走应用层用例（`app/application/create_branch.py`）

- 面板 `timeline_ui._create_branch_novel` 不再自己拼 `meta.json`、自己算分支号、自己抄素材，
  改调 `create_branch(parent_dir, decision_point, n_chapters) -> BranchPlan`；
- **分支必须基于历史检查点**：`validate_checkpoint` 五条拒绝条件（缺父代、非整数、<1、
  父代无章节、超出最后一章）—— 非法检查点在**建目录之前**就抛 `ValueError`，
  不会再留下半个分支目录；
- `next_branch_id` 取 `timelines/branch_*` 的**最大后缀 + 1**（删掉中间分支不会复用旧编号）；
- 领域层 `app/domain/lineage.py` 补 `build_branch_record` / `last_chapter_number`（纯函数，
  只用标准库）：这两段逻辑此前长在 `app/lineage.py` 里，磁盘 IO 与领域规则混在一起；
- 新增 `tests/test_create_branch.py`（41 条）；`tests/test_branch_subproject.py` 改为同时断言
  "面板走应用层"与"面板里不再有自拼 meta 的写法"。

### 插件 / MCP：两套扩展注册表统一（`app/extension_registry.py`）

- 新模块提供 `ExtensionRegistry[T]`（登记/反登记/启停/名单）、`JsonStateFile`
  （容错读 + 原子写）、`sanitize_extension_name`（结构判据）与 `ExtensionItem` 协议；
- `plugin_system.PluginManager` 与 `mcp_system.MCPManager` 都改为**委托**同一套实现，
  同时保留各自对外的属性语义（`PluginManager.plugins` 与注册表**共享同一个 dict**）；
- 顺手修掉三处**真实漂移**：插件状态文件此前是裸 `open()` 写（断电即丢配置）→ 原子写；
  MCP 名字此前放行 `a..b`（路径穿越）→ 与插件同一套结构判据；
  两边各写一遍的"条目过滤 + 落盘" → 收敛到一处；
- 新增 `tests/test_extension_registry.py`（36 条），含"两个模块必须走共享注册表、且不许再有
  裸写/手写临时文件"的源码守卫；`tests/test_atomic_write_guard.py` 的登记项同步删掉 2 条。

### 目录：面板包搬迁 `app/panels → app/ui/panels`（先兼容层）

- 27 个模块整体 `git mv` 到 `app/ui/panels/`，新增 `app/ui/__init__.py` 交代 UI 层定位；
- 旧路径留一层**只做转发**的兼容层 `app/panels/__init__.py`：把 `sys.modules['app.panels']`
  指向 `app.ui.panels` 本体，并把全部子模块登记为别名 —— 旧 import 与新 import 拿到的是
  **同一个模块对象**（`is` 相等），因此 `isinstance` 不判假，注册表也不会因"同一个 key
  被两个类占用"抛错（`NATIVE_PANEL_MODULES` 是字符串动态导入，这类事故人眼看不出来）；
- 全仓 68 个文件里的 `app.panels` 字面量（`novel_app` / 面板 / 脚本 / 测试 /
  `installer/novel_app.spec` / 覆盖率 omit）改到新路径；
  分层守卫 `scripts/check_layering.py` 的规则**新旧两条路径都查**（防止实现搬回旧目录）；
- 新增 `tests/test_panel_package_move.py`（14 条）钉住：新目录是真实实现、旧目录只剩
  `__init__.py`、兼容层里没有类也没有相对再导出、全仓不再出现旧字面量、
  覆盖率 omit 的每条路径都真实存在。

### W1 伏笔账本：从「摘要关键词」升级为结构化账本（`domain/foreshadow.py` + `application/foreshadow_ledger.py`）

为什么：原先"未回收的伏笔"是从全局摘要里按关键词抓句子拼的 —— 同一句每章被重新抓出、
已回收的也混在其中、埋了多久无从度量。

- 新增 `app/domain/foreshadow.py`（纯函数，只依赖标准库）：`ForeshadowItem`
  （`id / text / planted_chapter / resolved_chapter / status(open|resolved|abandoned) /
  importance / tags / note`）与 `is_open_at` / `dormant_chapters` / `is_dormant` /
  `apply_resolve` / `apply_abandon` / `normalize_item` / `validate_item` / `make_item_id`；
  id 由「埋设章 + 文本 sha1 前 8 位」派生，同章同文本重复登记幂等；回收章早于埋设章、
  未知重要度等非法输入抛 `ValueError`；
- 新增 `app/application/foreshadow_ledger.py`：读写 `<作品>/memory/foreshadow.json`
  （`version: 1`，原子写；损坏/缺失/标量 JSON 退回空账本并记告警），提供
  `add / add_many / resolve / abandon / open_at / dormant / context_block / all`；
  不依赖 `MemoryManager`，拿到作品目录即可用；
- 三处接入：`build_context` 的「未回收伏笔」段优先读账本，无账本/账本无 open 条目时
  回退原摘要关键词；`writing_stages` 的 PlotDesigner 输出里 `foreshadowing` 自动入账
  （入账失败不影响主流程）；`consistency.check_all` 新增沉睡伏笔检查（默认 `max_idle=3`）；
- 变更事件发布（W1 要求「写后发布事件供面板刷新」）：`events/bus.py` 新增领域主题
  `TOPIC_FORESHADOW_CHANGED = "foreshadow.changed"`（进 `ALL_TOPICS` 与包导出）；
  `foreshadow_ledger.foreshadow_notifier(sink, novel_dir)` 把账本 `added / resolved /
  abandoned` 桥接成 `{event, item, novel_dir}` 事件（sink 缺失/无 `publish` 返回
  `None`；发布异常由 `_emit` 吞掉，不影响已落盘变更）；`AnalyzePlot._record_foreshadowing`
  自动把 `memory.event_sink` 接给账本，生产事件链路与 `EventSink` 打通；
- 新增 `tests/test_foreshadow_ledger.py`：纯函数穷举、损坏降级、幂等、`context_block`
  预算、上下文优先与回退、PlotDesigner 入账接线、事件桥（真实 `EventBus` 收到
  4 次状态变更、无 sink/发布异常隔离）；`tests/test_event_bus.py` 主题集合同步更新。

### W2 连续性规则引擎：稳定 rule_id + 严重级 + 证据 + 建议（`domain/continuity_rules.py`）

- 新增 `app/domain/continuity_rules.py`（纯函数）：已死角色在本章仍行动（critical，
  仅当句子含名字且无回忆/遗物/幻象等提示词）、重要角色长期未在时间线出场（warning，
  核心阈值 8 章 / 其他 12 章，可按参数覆盖）、时间线倒挂（事件章号晚于当前章）；
  `rule_id` 为稳定常量，与既有句式规则共用同一套 id 词表；
- `app/consistency.py`：`ConsistencyIssue` 增 `rule_id / severity / evidence / suggestion`
  （位置参数与旧字段保持兼容，`as_dict` 原字段不动）；新增聚合入口
  `check_all(novel_dir, chapter, text)` —— 句式检查 + 领域规则 + 沉睡伏笔一次汇总，
  按 `(rule_id, evidence, character)` 去重，`summary` 三档互斥且覆盖全部；
  `format_issues` 输出带图标与建议；旧 `check_chapter` 返回形状不破坏；
- 新增 `tests/test_consistency_rules.py`：每条规则正反例、阈值边界、规则 id 冻结、
  `check_all` 去重与汇总形状、旧输出回归。

### W3 确定性文风体检：零 token 的可复现硬指标（`domain/prose.py` + `application/prose_check.py`）

- 在既有 `app/domain/prose.py` 上补齐 `prose_metrics(text)`（字数、对话占比、句长、
  段行数、AI 副词密度、过渡词密度、比喻密度）与 `prose_lint(text, thresholds=None)` /
  `LintReport`：7 类规则（对话过少、超长句、段落过密、AI 副词密度、句首过渡词、
  比喻密度、全知出戏词），仅全知出戏词为 `critical`；中英文两套默认阈值
  （`DEFAULT_THRESHOLDS` / `DEFAULT_THRESHOLDS_EN`），可局部覆盖；
- 新增 `app/application/prose_check.py`：审校阶段先跑体检，把报告并入审校输入与评审记录
  （`ReviewRecord.lint` 往返保存）；`prose_lint_block` 默认关闭，开启时 `critical`
  阻断通过并写入审校问题清单（`issues` 非列表时归一化成列表再追加，不崩）；
- 新增 `app/application/config_read.py`：防御式读配置（兼容 `AppConfig` / dict / `None` /
  测试替身）；`app/config_defaults.py` 增添加载键（含按题材覆盖的阈值表）与说明；
- 新增 `tests/test_prose_lint.py`（指标口径、7 类结论、中英阈值、性能预算、配置接入、
  审校注入）、`tests/test_quality_fitness.py` 中的阻断分支、`tests/test_review_policy.py`。

### W4 章状态投影：事件 → 按章折叠的「当时状态」（`domain/chapter_state.py` + `application/chapter_state.py`）

- 新增 `app/domain/chapter_state.py`：`normalize_change` / `changes_of` / `fold_state` /
  `state_at` / `state_key` / `split_state_key`；时间线事件可选携带结构化 `changes`
  （`subject_id / subject_type / field / to`），按章号折叠、同章后写胜出、`to=None`
  删除字段、章号越界过滤；**无 `changes` 的描述性旧事件直接跳过** —— 不猜、不硬抽；
- 新增 `app/application/chapter_state.py`：从 `memory/timeline/*.json` 读 `changes` 投影，
  派生缓存写 `<作品>/memory/cache/chapter_state.json`（可删可重算，写失败只记告警），
  `state_block` 渲染成给 Writer 的状态段落；
- 三处接入：`build_context` 注入「当前状态」段（第 1 章跳过）；`consistency.check_all`
  用投影覆盖角色生死字段（不覆盖 `age` 等非生死字段）；`create_branch` 把起点状态快照
  写入分支元数据（见 W7）；
- 新增 `tests/test_chapter_state.py`（折叠语义、读盘容错与缓存、三处接线）。

### W5 记忆检索加权与索引三路合并（`app/memory_manager.py`）

- 检索排序加入六个可解释因子：类型/条目重要度、时近性、强化度（引用计数归一）、
  需求加权（query 命中人物/世界/情节/事实关键词表）、实体关注、章节距离；权重表集中为
  模块常量；「检索即强化」——`retrieve_relevant` 命中的条目累加计数，低频批量落盘，
  不进热路径；
- 索引写入不再直接覆盖：读回磁盘上的最新索引 → 三路合并（dict 递归；带 `id` 的 list
  按 id 合并且不丢删除项）→ 进程内锁 → `atomic_write_json`；
  跨进程文件锁不做（桌面单进程），限制写进注释与文档；
- 新增 `tests/test_memory_ranking.py`（五类查询 top 排序与权重覆盖）、
  `tests/test_memory_index_merge.py`（两写者改不同字段/不同条目/删除项、同字段后写胜出）。

### W6 评审综合分与审校轮次上限（`domain/quality.py` + `application/review_policy.py`）

- 新增 `app/domain/quality.py`：`gaussian` / `length_score` / `lint_score` /
  `fitness` / `fitness_breakdown` —— 把评审维度分、字数贴近度、文风体检、重复度合成
  0–1 标量，缺失分量**重新归一**（没体检不会被算成 0 分）；
- 新增 `app/application/review_policy.py`：`review_mode` / `review_fitness_threshold` /
  `review_max_rounds` 防御式解析（`AppConfig`/dict/`None`/Mock 都安全，非法值退回保守默认）；
- `app/application/collaboration.py`：默认**自由模式**行为完全不变（只看 `overall_score`
  与原阈值）；设置阈值进入工业模式后，低于阈值的章节进入修订直至 `max_rounds` 封顶，
  耗尽后 `needs_human_review=True` 交人工，不静默吞掉；`last_quality` 保留模型原分，
  `last_fitness` 记录综合分；
- `app/novel_agent.py`：每次调用从 `config` 现读（`__new__` 构造的测试替身缺 `config`
  时按未配置处理），对外暴露 `last_chapter_fitness`；
- 新增 `tests/test_quality_fitness.py`（数值边界、单调性、三分支、轮次上限）、
  `tests/test_review_policy.py`（解析与 `NovelAgent` 接线）；
- 新增 `app/domain/review_dimensions.py`（**17 维评审维度配置表**，落点补齐）：
  四组叙事轴共 17 维（情节结构 31 / 人物关系 26 / 文风表达 26 / 世界与连续性 17，
  整数权重合计 100）：`ReviewDimension(key/label/group/weight/prompt_field/source)`；
  当前 Reviewer 提示词真正输出的 5 项由 `prompt_field` 标记（`LEGACY_PROMPT_ORDER`），
  其余 12 项为扩展维度并标明判据来源（`prose_lint` 句式/AI腔/比喻、`continuity`
  设定/时间线、`foreshadow_ledger` 伏笔回收等）；`weights()` / `group_weights()` /
  `validate_catalog()` 自检；`review_store.DIMENSIONS` 改为由该表派生（单一来源，
  5 字段顺序与旧字面量一致）；新增 `tests/test_review_dimensions.py`（9 条，模块
  100% 覆盖）。

### W7 世界线元数据与双序语义（`domain/lineage.py` + `domain/timeline.py`）

- `app/domain/lineage.py`：`LineageRecord` 增加带默认值的 `fork_kind`
  （`branch | time_travel | if_line | dream` 之一或空串，非法值归一为空）与
  `fork_trigger`（自由文本原因）；`build_branch_record` / `from_meta` / `to_meta` 兼容
  旧记录（缺省空串）；`apply_age_progression` / `apply_death_status` 保留为跨代变换；
- `app/application/create_branch.py`：`create_branch(..., fork_kind="", fork_trigger="")`
  透传；`app/lineage.py` 读取旧分支默认空串；分支面板 `lineage_panel.py` 展示
  「回溯 · 第 12 章」一类标签；
- `app/domain/timeline.py` + `app/timeline_store.py`：事件增加可选 `narrative_order`
  （讲述序，缺省 = 章序）；时间线支持按「故事内安放顺序」或「讲述顺序」排序 ——
  只影响视图排序，不改存储结构；`timeline_panel.py` 增加排序切换；
- 新增 `tests/test_lineage_fork_meta.py`、`tests/test_timeline_ordering.py`，并扩展
  `tests/test_create_branch.py`。

### W8 技能库索引按需加载与自检（`app/skill_library.py` + `scripts/check_skills.py`）

- `app/skill_library.py`：技能根存在 `INDEX.md` 时解析为 `Skill.index`（分类 → 文件清单），
  `MatchResult` 增加「建议读取文件」列表 —— **只给清单、不预读正文**；解析告警进既有
  `warnings` 字段；
- `app/ui/panels/skill_library_panel.py` 展示按需读取建议与解析告警；
- 新增 `scripts/check_skills.py`：校验 frontmatter 必填（`name` / `description`）、
  `name` 唯一、`INDEX.md` 引用的文件真实存在、引用无死链、无控制字符、体积上限；
  有问题退出码非 0；接入 `scripts/preflight.py` 作为可选步骤 —— 只检查**存在**的技能目录，
  不存在则跳过（CI 没有用户技能目录，不会误红）；
- 新增 `tests/test_skill_library_index.py`、`tests/test_check_skills_script.py`。

### W9 能力注册表与工具治理（`application/tool_policy.py` + `application/tool_governance.py`）

- `app/extension_registry.py` / `plugin_system.py` / `mcp_system.py`：插件与 MCP 条目增加
  `capability` / `default_enabled` / `requires` 元数据（旧配置缺省字段自动兼容），
  `enabled_capabilities()` 汇总已启用能力；`loaded_plugin_manager()` /
  `loaded_mcp_manager()` 只读已存在实例、**不触发懒建**；
- 新增 `app/application/tool_policy.py`：`DEFAULT_MAX_TOOL_ROUNDS = 30`、封顶 200、
  `max_tool_rounds` 防御式解析、`validate_tool_payload`（必须能按 JSON 传输）、
  `accepts_retry_error`、`capability_allowed`；
- 新增 `app/application/tool_governance.py`：`ToolCallGovernor` —— 轮次预算（每章
  `reset()`，超限只记一次诊断）、能力放行（与工具表同一条判据）、返回值校验失败时带
  `_retry_error` 重试一次，仍失败则回报 `success=False` 而**不把坏值当结果**；
  拒绝 reason：`capability_disabled` / `round_limit` / `invalid_payload`；
- `app/novel_agent.py`：`Tool.capability`；`ToolRegistry.get` 与
  `list_tools(..., enabled_capabilities=...)`（声明了未启用能力的工具不出现）；
  `call_tool`（协作编排统一走受治理入口）/ `available_tools` / `enabled_capabilities`；
  `_collaboration_deps` 的 `call_tool` 指向受治理入口；面板 `plugin_panel.py` 详情增「能力名」行；
- 新增 `tests/test_tool_policy.py`、`tests/test_tool_governance.py`，扩展
  `tests/test_extension_registry.py`、`tests/test_plugin_system.py`、`tests/test_mcp_system.py`。

### W10 旧书导入：「抽取 → 待审回执 → 逐条批准」+ 第 21 个面板「旧书导入」

为什么：把已有书稿读进来时，模型抽出的角色/设定/事件**是猜的** —— 直接写库会污染之后
所有章节的上下文。所以抽取结果一律先落 `pending_import.json` 待审回执，人逐条批准才入库。

- 新增 `app/application/import_book.py`（纯函数 + `ImportBook` 用例）：
  - `read_source_text` 读 `.txt / .md / .markdown / .docx / .epub / .pdf`
    （文本直读，其余复用 `ReadingManager.read_book`），20 MB 上限、12000 字抽取上限
    （超长截断并在回执如实标注），编码按 `utf-8-sig` → `gb18030` 尝试；
  - AI 按约定 JSON 结构抽取 `characters / world / timeline`；`parse_extraction` 显式守卫
    顶层必须为对象（`is_list=False` 不拒数组，见 `test_parse_type_contract`），
    `validate_extraction` 一次性收齐所有 schema 问题，带错误重试**一次**，仍不过 ⇒
    失败且**不写盘**；
  - `extract_items` 归一成带 `id / kind / name / value / snippet（≤200 字）/ status /
    conflict / duplicate / decision / applied / applied_at` 的条目；
  - `probe_existing` 对比库中同名角色 / 世界观 / 时间线：同名不同值 → `conflict`
    （`existing` 旧值、`incoming` 新值与并列），完全相同 → `duplicate`（批准也不重复写）；
  - `approve(item_id, choice="")`：冲突条目必须显式选 `new` 或 `old`，否则拒绝写入并回报；
    已批准/已拒绝再点只回报状态（**幂等**，时间线不会多一条事件）；批准时重新核对现有库；
    写入分别走 `MemoryManager.mutate_characters` / `save_settings` / `add_event`；
    `reject(item_id)` 只改回执状态、绝不写库；
  - 回执写盘走 `storage.atomic_write_json`（覆盖前备份），读取走 `load_receipt` 容错；
- 新增 `app/ui/panels/import_panel.py`（第 21 个面板，`key="import"`，运维分组，`order=63`）：
  选择旧书文件 / 开始抽取（`BackgroundRunner` 后台调用 AI，不卡界面）/ 可排序表格四列
  （类型 · 名称 · 状态 · 冲突）/ 条目详情（状态、原文片段、抽取值、冲突的旧值/新值、
  写入时间）/ 批准写入 · 采用新值写入 · 保留旧值写入 · 拒绝 —— 冲突两路按钮与
  普通批准按条目状态启用/置灰，**面板自身不含业务判定**，只做编排与渲染；
  `novel.opened / novel.closed` 事件与「刷新」重载且保留选中；
- 接线：`app/ui/panels/registry.py` 的 `NATIVE_PANEL_MODULES` 追加
  `app.ui.panels.import_panel`（原生面板 8 → 9，总数 20 → 21）；
  `installer/novel_app.spec` 的 `hiddenimports` 追加面板与用例；
  `pyproject.toml` 覆盖率 omit 追加 `app/ui/panels/import_panel.py`；
  `tests/test_panel_package_move.py` 面板数断言 20 → 21；
  `tests/test_panel_controls_mounted.py` 的 `EXPECTED` 增 `import`（7 按钮 + 2 小标题全挂载）；
- 新增 `tests/test_import_book.py`（106 条：校验失败不落盘、拒绝即不写、批准写入且幂等、
  冲突 new/old、重复条目不写、回执损坏/读写失败、文件读取分支）、
  `tests/test_import_panel.py`（58 条：纯函数渲染、面板构建与挂载、选文件→抽取→回执、
  逐条批准/拒绝/冲突、异常路径、刷新保留选中）。

### 接线收口：一致性检查与文风体检进入生产界面（W1–W3）

- `app/generation_ui.py` 的 `_review_context` 从 `check_chapter`（只查句式与时间线
  sanity）改为带配置的 `check_consistency`：已死角色仍行动 / 角色长期缺席 /
  时间线倒挂 / 沉睡伏笔都进入审校报告，并带严重度图标与「建议：」；
- `NovelAgent` 的 `check_consistency` 工具不再是只回报「内容长度」的纯桩：改为
  调用同一入口对当前章内容真正跑完整检查；协作编排每轮审校后调用时传入
  `chapter`；工具失败只记日志并返回说明，不影响生成主流程；
- 阈值可配置（评审 §6.4）：`config_defaults` 新增 `consistency_max_idle` /
  `consistency_absent_core_gap` / `consistency_absent_other_gap` 与按题材覆盖的
  `consistency_genre_thresholds`（与文风体检的题材覆盖同口径）；`check_all`
  新增 `core_gap` / `other_gap` 参数透传领域规则；
- 新增 `app/application/consistency_policy.py`（阈值解析 + 带配置的检查入口）与
  `tests/test_consistency_policy.py`（17 条：默认值互校、全局键 / 题材覆盖 /
  非法值逐层回退、阈值到达规则、工具与 UI 接线守卫及异常兜底）；
- 文风体检面板完整落地（W3「指标条与违规列表」）：
  - 新增 `app/application/prose_view.py`（展示模型，纯函数）：`MetricRow` / `IssueRow` /
    `ProseView` + `build_prose_view` —— 6 项指标条（对话占比下限、最长句、段内最多句数、
    AI 腔副词密度、句首过渡词密度、比喻密度）带实测值/阈值/0–1 柱宽与阈值刻度/
    ok·warn·skip 状态（短稿明说「样本不足」）；违规行 critical 优先排序、中文规则名、
    🔴/🟡 徽标、原句与建议；`locate_span` / `locate_index` / `locate_indices` 把原句
    还原成字符区间与 Tk Text `行.列` 索引（精确匹配失败时按行退化，小于 4 字的行不
    参与匹配）；开关关闭 / 空文本 / 题材覆盖均有明确状态；
  - 改造 `app/ui/panels/chapter_analysis_panel.py`：新增文风体检区 —— 摘要行 + 6 根
    Canvas 指标条（按状态着色的填充条 + 阈值刻度线 + 实测/阈值文本）+ `ttk.Treeview`
    违规表（程度 · 规则 · 问题，critical/warning 语义文字色）+ 详情行；选中违规行
    展开原句/建议并高亮、滚动到编辑区（优先）或章节预览中的原句，找不到时详情明说；
    重新分析清理旧高亮；开关关闭清空指标条与违规表；`build_prose_view` 或渲染抛异常
    只记日志并在摘要行降级显示，不影响章节读取与工具推荐；题材从作品 meta 读取并套
    用 `prose_lint_genre_thresholds`；
  - **英文稿支持**：`report.language == "en"` 时自动取英文默认阈值（对话下限 25%、
    句长上限 30 词、段 4 句、密度上限 8 / 6 / 15 每千字符），指标条与摘要改用
    「字符 / 词 / 千字符」单位；违规表覆盖英文全部 7 类规则（全知旁白 / 对话占比 /
    超长句 / 段过密 / AI 副词 / 句首过渡词 / 比喻），密度与长句提示文案、
    `format_text` 标题行、过渡词建议均改用英文单位与示例；无原句证据的违规行
    （如对话占比偏低）点击不再误报「未找到原句」，并清掉上一次高亮；
  - 新增 `tests/test_prose_view.py`（20 条，展示模型 100% 覆盖，含英文合格/坏稿/
    超长句/短稿跳过场景）与 `tests/test_chapter_analysis_lint.py`（20 条真实 Tk：
    构建/渲染/阈值覆盖/开关关闭/点击定位编辑区与预览/原句失效提示/异常降级/
    真实旧面板适配器路径/英文稿指标条与违规表）；`tests/test_prose_lint.py`
    补 4 条英文单位与建议文案回归，基线成本值随审校文案更新为 3015 字符。

### 题材阈值默认分层（B6 / §6.4）

- 新增 `app/application/threshold_presets.py`：题材族（叙事驱动 / 悬疑 / 都市言情）
  的**只放宽不收紧**内置默认 —— 叙事驱动（玄幻/仙侠/奇幻/科幻/历史/军事/武侠/末日等）
  对话下限 40%→25%、句长 25→30 字、伏笔沉睡 3→5 章、角色缺席 8/12→10/15 章；
  悬疑 30% / 28 字、伏笔 4 章；都市言情等对话 35%；中文基准默认不变；
- 优先级统一为：域/语言默认 → 题材内置放宽 → 全局配置键 → 用户题材表显式覆盖。
  英文默认本身更宽（25% / 30 词），题材预设经 min/max 钳制不会收紧英文；
  用户显式配置（哪怕调严）始终原样生效；
- `prose_check.effective_prose_thresholds` / `prose_view._merged_thresholds` /
  `consistency_policy.consistency_thresholds` 全部接入同一条阈值分层，审校、面板
  与 `check_consistency` 工具效果一致；
- 新增 `tests/test_threshold_presets.py`（13 条）：题材族匹配、只放宽契约、用户覆盖
  优先、英文不收紧、`review_prose_lint` 与面板显示限度、伏笔沉睡端到端对比。

### 代码质量与健壮性优化（2026-12-17）

不改业务语义的局部重构，重点修掉两处会悄悄丢数据/漏判的边界问题：

- 章节导入（新增 `app/application/chapter_files.py`，`chapter_analysis_panel.py` 只做 Tk 展示）：
  - **修复缺口覆盖**：原「文件选择」「选文件夹」两条路径都用 `len(existing)+1` 算下一章号，
    目录为 `chapter_0001` + `chapter_0003` 时会生成 `0003` 覆盖旧章；抽出应用层
    `next_chapter_number()` 按「最大数字后缀 + 1」编号；
  - 合并两份重复导入逻辑为应用层 `import_chapter_paths()`：UTF-8 → GBK 回退读盘（`read_chapter_text`）、
    `atomic_write_text` 原子写盘（去掉裸写白名单条目）、单文件失败只回报日志不中断整批；
    面板不再直连 `app.storage`，符合分层守卫；
  - 预览/编辑器加载共用 `read_chapter_text()`，`_set_readonly_text()` 统一只读 Text 状态切换；
    文件名不符合 `chapter_<数字>.txt` 时不再 `int(...)` 崩溃，改为照常加载并记日志；
    刷新列表对列目录后消失的文件用 `file_size_kb()` 兜底；文件夹选择对话框改用主题
    令牌 + `ui_kit` 按钮，去掉硬编码 `#10b981` 与默认白底控件；
  - 对白统计改为同时识别 ASCII 直引号与中文弯/直角引号（原代码重复写了两遍 `content.count('"')`，
    中文引号全漏计）；去掉登场关键词里重复的「降临」；
- 章节工具推荐规则下沉领域层：新增 `app/domain/chapter_recommendations.py`，把原本内联在
  `_analyze_chapter_content` 里的战斗/情感/修炼/登场/对白/场景/外貌/追逐/篇幅/热点/兜底
  规则全部抽为模块常量（`*_KEYWORDS` / `*_MIN_HITS` / `*_RECOMMENDATIONS` /
  `SHORT_CHAPTER_THRESHOLD` / `LONG_CHAPTER_THRESHOLD` 等），并提供纯函数
  `recommend_chapter_tools(content)` 保持原顺序与文案逐字一致；面板方法只做委托；
  新增 `tests/test_chapter_recommendations.py`（100% 覆盖，逐条验证差一不触发/刚好触发、
  规则顺序、篇幅边界与中文引号口径）；
- 缺口目录抽查守卫：新增 `tests/test_chapter_files_gaps.py`，参数化 6 组缺口/连续/空目录
  校验 `next_chapter_number()`，并对 4 组目录执行真实导入后逐字节比对旧章内容未变；
  实测 A(1,3)→新 0004/0005、B(2,7)→0008/0009、C(1,4,9)→0010/0011、D(空)→0001/0002；
- 面板宿主（`app/ui/panels/host.py`）：抽出 `_chip_radio()` 统一样式（消除选择器/布局行两段
  重复参数）；说明过滤收敛为 `_visible_description()`，只隐藏迁移适配器自动生成的
  「v2 面板 … 迁移而来」开发信息，不再误伤手写说明里含「迁移而来」的面板；
- `app/application/prose_view.py`：抽出 `_is_english()` 统一英文单位判定；
- `app/shell_ui.py`：移除已不再创建的 `ai_status_label` 死分支；
- 测试：新增缺口编号 / GBK 回退 / 回调可选 / 目录扫描异常 / 写失败不中断 / 非标准文件名加载 /
  中文引号对白识别 / 说明过滤等用例；`tests/test_atomic_write_guard.py` 白名单同步移除。
- 兼容性说明：章节导入改为原子写后，写入目标同名文件时语义仍是覆盖，但不再有半截文件窗口；
  章号分配由「个数 + 1」变为「最大号 + 1」，对无缺口目录行为完全一致，对有缺口目录是
  刻意的防覆盖修复；中文弯引号对白现在会被计入推荐阈值，属于识别口径修正。

### 工作台视觉优化（2026-12-17）

设计方向：**冷静的写作工作台** —— 一个主色只给主动作、三级表面（画布 / 应用栏 / 卡片）、
细边框代替大色块，不改业务流程与三主题令牌体系。详见 `docs/UI_REDESIGN_20261217.md`。

- 应用栏（`app/shell_ui.py`）：顶栏改 `bg_medium` 细边应用栏，`AI` 徽标 + 标题 + 版本，
  操作分 primary / secondary / ghost 三级，状态改为胶囊并走 `*_text` 对比色；删除第二行
  重复产品名，改为「写作工作台」+ `✍ 续写新章`；左栏信息 / 创作模式 / 创作流程卡片化，
  10+ 个彩虹按钮收敛为中性表面（仅「自动创作」主高亮、「停止」危险填充），辅助工具
  改为 2×2 网格；主可视区滚动条切到 `Dark.Vertical.TScrollbar`；
- 工具导航（`app/ui/panels/host.py`）：21 个面板的圆点单选钮矩阵改为分段胶囊
  （`indicatoron=False`，仍用 `Radiobutton` + `StringVar` + `partial(self.select, key)`，
  注册表/命令契约不变）；布局行收为小 chip；面板外壳升级为页眉卡（分类眉题 · 面板名 ·
  可选说明 · 右侧独立窗口 / 刷新），保持「页眉 / 内容 / 状态栏」三段结构；
- 章节工作台（`app/ui/panels/chapter_analysis_panel.py`）：整页 `ui_kit.scrollable()` +
  `3:7` 双栏卡片（章节文件 / 内容预览 / 工具推荐 · 文风体检），900p 窗口下不再裁切；
  指标条改为「轨道 + 实测填充 + 阈值刻度」三层画法，状态图标 `● ▲ ○ ◇` 与提示分行；
  最长句仅在触发「超长句占比」规则时才算 `warn`，孤立单句超限降为 `info`，与摘要
  不再自相矛盾；空态改为「还没有打开作品」+ 下一步指引；
- 修复编辑器分析按钮被同名方法截胡：`_analyze_current_chapter` 在 `NovelWriterApp`
  MRO 中被 `WritingSkillsPanelMixin` 优先命中（生产点击报缺 `_analysis_text`），面板侧
  更名为 `_analyze_chapter_editor` 并加全仓唯一性/混合继承测试；
- 新增/更新守卫：`tests/test_chapter_analysis_lint.py` 增加卡片表面与滚动容器、
  方法唯一性、空态 3 条；`tests/test_prose_view.py` 等同步最长句语义；实拍见
  `docs/ui_review/20261217_after_workbench.png` 与 `20261217_after_chapters_lint.png`。

### 守卫与基线（W1–W10 配套）

- `tests/test_memory_ranking.py` 的类名 `TestKeywordWeighting` 含跨词边界 `tK`
  （`Tes`+`tK`），会被 CI 的 `-k "not Tk"` 静默剔除 —— 改名 `TestQueryTermWeights`；
- `tests/test_chapter_timing.py` / `tests/test_regression_1119.py` 的最小工具表替身补
  `get()`（工具治理器要求注册中心实现 `.get(name)` 与 `.call(name, **kw)`）；
- 新增 `tests/test_generation_baseline.py`（评审 §6.4 / §6.5 的「基线回归」）：固定样例
  （角色 / 设定 / 时间线 `changes` / 伏笔账本 / 前章摘要）+ 脚本化 AI 跑通五阶段，
  钉住默认自由模式的产物（正文 / 评分 88 / 综合分 `None`）、调用计划
  （`plot → write → review` 各 1 次）与提示词总字符数（3015，隔离全局技能库文本后
  的 token 消耗代理指标；不随用户技能库/同进程其它测试变化），
  并验证 W1 伏笔、W3 体检记录、W4 状态段确实接进主链；另附 10 篇中文 + 2 篇英文
  合格稿基线语料（默认阈值下体检零结论）与一条反例确认体检未失效；
- `docs/MODULE_DEPENDENCY_MAP.md` 由 `scripts/module_graph.py` 重算；
- 面板文档同步为 **21 面板 / 5 分组**（`app/ui/__init__.py`、`app/panels/__init__.py`、
  `docs/PACKAGING_AND_PANEL_PLAYBOOK.md`、`docs/SKILL_LIBRARY.md` 等），新增
  `docs/IMPORT_BOOK.md` 并登记进 `docs/README.md`；
- 全量测试稳定性（Windows）：`test_memory_index_merge.py::test_concurrent_saves_keep_every_key`
  的 8 线程并发 `json.dumps` 偶发原生崩溃（`0x80000003`，栈顶 `Garbage-collecting`
  → `json/encoder`）：此前 Tk 等用例留下的循环垃圾若延迟 GC 恰好落到工作线程，
  CPython 在工作线程析构主线程对象而出错；起线程前主线程 `gc.collect()`，并在
  `test_chapter_analysis_lint.py` 根窗口销毁后立即回收 Tcl 对象环。

## v3.4.2 (2026-12-04)

**本次发布的定位**：**测试基线封顶 + CI 长期红灯修复**。不改变业务流程与数据结构。

> 覆盖率（CI 口径，`-k "not Tk"`）：**99.38% → 100.00%**（16926 语句 / 0 未覆盖，Windows）；
> ubuntu 上实测 **97.47%**（Tk 用例整体 skip），门禁阈值按**最低平台**改为 **97.0**。
> CI 用例数 7622（不含 Tk）。

### 覆盖率到 100%

- 补齐最后 105 行；其中 12 行经论证**不可达**，改用 `# pragma: no cover` 并写明证明
  （策略冗余、判据重叠、语法上不成立），见 `docs/UNCOVERED_BRANCHES.md`；
- 模块级 `except ImportError` 兜底改用「换名重跑源码 + 屏蔽依赖」覆盖：
  代码对象文件名仍是真实路径（覆盖率正常记账），真实模块对象不被替换；
- 发现并修复 `-k "not Tk"` 的**子串误剔除**：`TestKnowledgeGraph…` 里的
  `Test`+`Knowledge` 拼出 `tK`，等于 `tk`，整个测试类被静默排除（仓库里原有 16 个类命中）；
- 新增「单模块自足」口径的补测：21 个模块在**只跑自己的测试**时也达到 100%。

### CI 恢复绿灯（自 2026-11-21 起连续失败）

- mypy 阻断步骤：`config.py` 显式类型收窄；`secure_config` 的 `_crypt32/_kernel32`
  在类体显式声明（mypy 按运行平台裁剪分支，Linux 上会报 has-type）；
  `[tool.mypy] platform = "linux"` 固定口径；`mypy` 与 `ruff` 一起 pin；
- 覆盖率阈值不再用 Windows 数字（98.6 在 Linux 上必然失败），按最低平台改为 97.0；
- 4 条 Linux 专有失败：`os.startfile` 为 Windows 专有 API（测试 patch 它必炸）、
  三条依赖「本机装过技能库」改为自带合成规则；
- 可诊断性：pytest 结果发布成**公开可读的 check run**（原始日志需 admin 权限），
  覆盖率可见性步骤改为 `if: always()`；
- 工作流：最小权限（`contents: read`）、并发控制、各作业超时、Status 补判
  `security`/`release`、Node 20 弃用的 action 升级。

### 产品修复

- `usage_ui`「打开用量目录」在 Linux/macOS 上**等于不可用**（裸调 `os.startfile`，
  被 `except` 吞成"无法自动打开"）⇒ 抽 `_system_open()` 做 win/darwin/else 分发；
- `biography.character_rows` 遇到损坏的角色条目会让**传记面板白屏** ⇒ 容错 + 排序兜底；
- `memory_manager._save_inverted_index` 在 `stat()` 失败时会用**空索引覆盖已有索引** ⇒ 拒绝写入。

### 发版流水线

- `release_notes.py` 支持预发布标签（`-rc1` 回落到基础版本并加横幅），补 16 条测试；
- Release 按标签自动标记 `prerelease` 且不占 Latest 指针。

## v3.4.1 (2026-11-20)

**本次发布的定位**：**遗留问题处置（R1–R7）+ 语义色对比度全面达标 + 测试补强**。
不改变任何业务流程与数据结构；桌面端与移动端令牌同步更新。

> 用例数 **4317 → 4352**（CI 口径 4268 执行 + 84 条 Tk 用例本地全绿；
> 覆盖率 85.21% → **86.11%**，门禁 84.5%–86.5% 双向达标）。
> 新增语义填充守卫 8 例、真实阅读格式与面板逻辑补测 30 例。
> `reading_manager` 覆盖率 74.5% → **100%**，`usage_ui` 41.7% → **79.6%**
> （余下为 CI 无显示环境不可覆盖的纯 Tk 构建行）。

### 修复：语义填充色与文字色分离（R2，WCAG AA 全面达标）

- v3.4 的 warning/error/info 填充兼任深底文字色，白字对比度仅 2.15/3.76/3.68。
  现填充加深为 `#a16207 / #dc2626 / #1e40af`（白字 4.92/4.83/8.72），
  **填充只配白字，深底文字一律走 `*_text` 变体**；success 填充不变（6.2）。
- `SEMANTIC_STATES` 状态梯补全 warning，并修正 success pressed 比 active 更亮
  的既有倒挂（pressed 加深为 `#05392c`）；全部状态白字 ≥4.5:1 且明度逐级加深。
- 8 处"填充色当深底文字色"反模式（timeline/lifecycle/shell/memory_viz）改用
  `*_text`；shell_ui 状态文字字面值 `#f59e0b` 改走令牌（随主题联动）。
- 角色头像四色与全屏写作器五个 AI 按钮色同步加深（白字全部 ≥4.5:1，色相不变）；
  rework_panel 陈旧颜色 fallback 移除（键集有守卫保证存在）。
- 新增 `TestSemanticFillContrast` 守卫类（白字达标/状态梯单调/调色板零撞值/
  移动端映射/单一来源），替换旧"warning 双色两用"守卫。

### 修复：移动端既有警告清零与长按删除接线（R6）

- 4 处图标改用 AutoMirrored 版本（MenuBook×2 / PlaylistAdd / List），RTL 语言正确镜像。
- ToolsScreen 内外层 `hasAPI` 遮蔽消除；WriteScreen OverviewTab 未用形参移除；
  MainActivity 未用 `innerPadding` 按惯例改名 `_`。
- **功能修复**：HomeScreen 长按删除回调从未接线（`onLongClick` 传而不用），
  现以 `combinedClickable` 接通，长按书籍卡片弹出既有删除确认对话框。
- 移动端 `Warning` 令牌映射改为 `warning_text`（其唯一用途是深底图标着色），
  `ThemeTokens.kt` 重新生成，跨端守卫全绿。

### 修复与补强：阅读管理同文件导入崩溃 + 真实格式测试（R3）

- `import_book` 源文件本就在书库内时触发 `SameFileError` 崩溃，现跳过自复制。
- 新增真实夹具测试：ebooklib 生成 EPUB、手工最小 PDF（含中文 Info 字典）、
  python-docx 生成 DOCX，覆盖元数据提取/正文读取/坏页跳过/坏编码回落；
  另覆盖 loguru/ebooklib/pypdf/docx 缺失时的导入回落分支。
- 用量面板补测：状态栏异常分支、事件订阅、刷新与提示、导出 CSV 四分支、
  打开目录、复制概览、余额查询异步接线（假 Runner 同步化，不碰真实网络）。

### 数据治理与记录更正（R4/R1，不改数据结构）

- 余额查询三个覆盖字段（URL/总额路径/币种路径）清空，回落内置 DeepSeek 探针
  （此前币种路径被填成说明文字，自定义探针必坏）；操作前已备份 config.json。
- 14 个 AI profile 字段顶层镜像逐一核验：**零漂移**。
- 更正：大书 `chapter_count=1200` 是"当前批次大纲章数"（outline.json 恰 1200 条，
  已写 1094 章），数据自洽，**非错误，未改动**。
- 更正：远端仓库实测 **16.2MB**（本地 .git 17.6MB），交接文档"约 401MB"系误记，
  无需 GitHub Support 垃圾回收工单。
- 令牌经 API 核实有效（2026-12-18 到期）；撤销须所有者网页操作，见处置报告。

### 文档

- `docs/THEME_SYSTEM.md` 增补 v3.4.1 决策：填充/文字分离、状态梯规则、
  全屏写作器遗留岛与稿纸模式对比度另题说明。

## v3.4.0 (2026-11-20)

**本次发布的定位**：**UI 改版 —— 统一的极简主义视觉体系，三套可切换主题**。
不改变任何业务流程与数据结构；桌面端与移动端共用同一套设计令牌。

> 用例数 **4277 → 4317**（CI 口径 4233 执行 + 84 条 Tk 用例本地全绿；
> 覆盖率 85.21%，门禁 84.5%）。新增主题守卫 39 例（数据/对比度/换肤行为/接线/跨端同步）。
> 本版**不新增面板与题材**，20 面板 / 5 分组不变；改动集中在视觉层与主题切换。

### 新增：三主题视觉体系（赛博朋克 / 废土末日 / 机械朋克）

- 新增 `app/theme_system.py` 作为主题取值的**唯一权威**：每套主题完整覆盖
  背景色阶、文字色阶、强调色族、语义色文字变体、边框、悬停与组件质感参数
  （内边距密度 / 边框粗细），**不是只换主色**。
- 三主题均为深色底极简风格：赛博朋克＝深蓝黑×霓虹青（细边框、紧凑），
  废土末日＝暖炭×锈橙（低饱和、宽松），机械朋克＝钢灰×工业琥珀（2px 粗边框、规整）。
- **语义填充色跨主题恒定**（危险=红、成功=绿不随主题漂移）；随背景变化的是
  逐主题调亮的 `*_text` 文字变体，全部通过 ≥4.5:1 对比度守卫。
- 间距刻度（4px 基准）与字体层级三主题统一，桌面 px / 移动 dp·sp 同一套角色序列。

### 新增：即时换肤（不重启、不重建控件）

- `app/theme_switch.py`：ttk 样式重配置 + 控件树遍历改色，覆盖 tk 经典控件、
  Text/Treeview 标签色、Canvas 图元、Toplevel 弹窗与悬停引用。
- 设置对话框「高级」页新增主题选择：**选择即预览，保存才落盘，取消/关窗自动回滚**。
- 配置键 `theme` 重新启用并真实接线（曾是死键）；遗留值（如 "light"）自动回落默认主题。
- `UIStyle.COLORS` 原地更新保持对象同一性，全仓 `C = UIStyle.COLORS` 别名即时生效；
  `DesignTokens` 派生快照同步刷新。

### 新增：移动端同套主题（Kotlin Compose）

- `ThemeTokens.kt` 由 `scripts/sync_theme_tokens.py` 从桌面权威生成（DO NOT EDIT），
  `tests/test_theme_system.py` 逐值比对两端一致。
- 令牌改为**状态驱动 getter**：全部屏幕零改动即时换肤；设置页新增「界面主题」卡片，
  选择即生效并经 DataStore 持久化。
- Material ColorScheme 每主题一套；字体层级按统一角色序列映射到 sp。

### 改进：ttk 基础样式全量主题化

未显式指定 style 的 ttk 控件此前退回 clam 默认浅色、靠事后润色补救；
现在基础样式（TFrame/TLabel/TButton/TEntry/TCombobox/Treeview/滚动条等）
默认即主题，并补齐禁用/按下/选中/焦点/校验错误（invalid）全状态映射，
新增 `Error.TEntry` 错误态样式。

### 守卫

新增 `tests/test_theme_system.py`（35 例）：键集/别名/语义恒定/对比度/
换肤行为/接线/跨端同步；`test_config.py` 死键守卫更新为"theme 是活键"。

## v3.3.3 (2026-11-20)

**本次发布的定位**：**首次把 3.3.x 系列的修复交付给最终用户**。
v3.3.0 / v3.3.1 / v3.3.2 三个版本此前只在本地开发、未单独发版，
本版汇总其后全部变更，并为 11 月 18–19 日的一轮问题排查收尾。

> 用例数 **4182 → 4277**（覆盖率 85.66%，门禁 84.5%）。
> 本版**不新增面板与题材**，产能与 3.3.2 一致；改动集中在"写了但没生效"这一类缺陷。

### 修复：思考模式默认开启，吃掉正文预算

DeepSeek 在省略 `thinking` 参数时**默认开启**推理，而推理与正文共用 `max_tokens`。
此前仅对部分调用显式关闭，全仓 57 处 AI 调用中仍有 **38 处**未传参 ——
表现为正文写不出来、世界线检测静默失败、评审无分。现在改为**默认不思考**：
不传参即关闭，显式 `thinking_enabled=True` 且总开关开启时才推理。

### 修复：世界线检测从不产出（且失败无声）

`_auto_detect_decisions` 的调用预算 1500 token 被推理耗尽，在 `if not response` 处静默返回，
项目里 `timelines/main.json` 从未生成。现已关闭该调用的思考，并把三处裸 `return`
改为带原因的日志。补跑后三章共记录 9 个决策点。

### 修复：角色人设空壳与上下文注入过薄

- 自动检测到的新角色只落名字，人设字段为空，而章节上下文注入读的正是这些字段。
  新增 `app/character_enrichment.py`，并在**自动检测后静默补全**；角色面板与
  「创作」菜单各提供一个手动入口（只补空壳，不覆盖已有内容）。
- 注入给正文的角色信息原先只有"性格前 30 字"。现在对主角/关键人物补充
  背景、目标与主角关系，超预算时自动降级为紧凑格式，保证不会因字多整条丢弃。

### 修复：重新创作章节漏注入内容模式

`_gen_chapter` 与 `_regen_current_chapter` 各有一份近乎相同的上下文构建逻辑，
`_regen` 那份**漏了 18+ / 擦边内容注入** —— 同一本书里正常生成与重新生成的章节风格不一致。
已提取为单一实现 `_build_chapter_context`，两个入口共用。

### 界面：两处"看得见却点不到"

- 左栏滚轮完全失效：Tk 的 `<MouseWheel>` 不冒泡，原绑定只挂在容器上，
  而左栏几乎全是按钮。改为递归绑定整棵子树（实测 59 个控件），并移到位图构建完成之后。
- 角色操作按钮被压成 8px：`pack(side=LEFT)` 在 223px 容器里排 5 个按钮不换行，
  最右的「详情」只剩 8 像素宽。改为 `grid` 两行三列 + 列权重等分。

### 性能

- 切换角色由"重扫全部角色文件"改为只重读目标角色（305 角色的作品实测 166ms → 134ms）。
- 角色下拉框仅在角色列表变化时重设。
- 阅读管理器页改为首次切换时构建。

### 安全

- 新增凭据脱敏守卫测试：`_safe_error` 的擦除行为、全仓日志不得直接插值 `api_key` / `authorization`。

### 测试

- 修复 10 处因刷新时机导致的测试失败；全量 **4277 通过 / 0 失败**，覆盖率 **85.66%**。

## v3.3.2 (2026-11-18)

**本次发布的定位**：一个**安全/可靠性**补丁。修正「加密密钥不可解 ⇒ 功能永久失效」
这条不可恢复的故障路径，并把测试侧 10 处各自静默跳过的 Tk 守卫收敛为单一入口。
**不新增功能**，`3.3.1` 的界面与能力完全一致。

> 用例数（collected）**4169 → 4182**；通过 **4164 → 4182**；**跳过 5 → 0**。
> 覆盖率 **85.76% → 85.75%**（新增判定分支，行数基数同步变大）。

### 修复

**🔴 加密密钥解不开时，云盘凭据功能**永久**不可用（P0）**
- 现象：`~/.ai_novel_writer/.config_key` 若由**另一个账户/机器**的 DPAPI 保护，
  `SecureConfig.__init__` 直接抛 `OSError: DPAPI CryptUnprotectData 失败`。
- 后果链：`SecureConfig` 构造失败 → `CloudStorageManager._secure_config = None`
  → **云盘凭据永远无法保存**，且每次启动都走同一条 raise 路径，
  用户看不到任何"删掉密钥文件就能恢复"的线索 —— **不可恢复**。
- 现在改为**密钥轮换**（`app/secure_config.py`），三个动作缺一不可：
  1. 旧密钥留档为 `.config_key.old-<时间戳>` —— 日后若账户可恢复，旧密文还有救；
  2. 置 `_load_failed = True` —— `save()` 据此拒绝"用默认值覆盖磁盘"，
     否则轮换后第一次保存就会把用户既有配置整体洗成默认值；
  3. 日志明确告知"此前保存的凭据需重新填写" —— 这是轮换的必然代价，含糊其辞等于欺骗。
- 附带修正：`_init_encryption` 的 `chmod 0600` 抽成 `_chmod_key()`，两条分支共用。

**测试隔离：加密回归长期等于没跑**
- `CloudStorageManager` 新增 `secure_config=` 注入点。原先它固定构造 `SecureConfig()`，
  读**真实用户目录**的密钥 ⇒ "加密是否可用"取决于机器状态 ⇒ 3 条用例只能
  `pytest.skip("本机加密后端不可用")`。
- 于是「凭据不得明文落盘」这条**安全断言在 CI 上从未真正执行**。
  现在用 `SecureConfig(config_dir=tmp_path/...)` 注入隔离密钥，
  `test_cloud_storage_providers.py` **98 passed / 0 skipped**。

**🟡 硬约束「不得删除角色名」在真实模块上一直是空转**
- `test_data_safety_baseline.py` 的 `V3_MODULES` 清单里写着 `app/panels/usage_panel.py` ——
  **该文件从未存在**（实际实现是 `app/usage_ui.py`）。
  `if not path.is_file(): pytest.skip()` 于是让这条**用户数据安全约束**在真实模块上永远跳过。
- 清单改为真实模块，并补入同类的 `app/ai_settings_ui.py`（实测两者均无违规调用面）。

**Tk 根窗口创建：10 处重复实现 → 单一入口**
- 原先 10 个测试文件各写一遍 `tk.Tk()` + `except: pytest.skip("无可用显示环境")`，
  同一故障有 10 种表现，判据也不一致（有的捕 `TclError`、有的捕 `Exception`）。
  其中 `test_panel_layout` 一旦跳过，**面板布局回归就失去守护**。
- 新增 `tests/_tk_harness.py`：
  - `create_root()`：3 次重试（0.15s/0.30s 递增），仍失败则落盘现场并抛 `TkUnavailable`；
  - `optional_root()`：无显示环境可跳过，但**必须 `warnings.warn`**（否则整类静默）；
  - `tk_available()`：加 `lru_cache`，全进程只探测一次 —— 每次探测本身也是一次
    "新建 Tcl 解释器"，原先每个模块/类各探测一次纯属额外风险；
  - **重试成功也留痕**（`anw_tk_retry.jsonl`）：静默恢复等于又一次掩盖。
- **判据收窄**：只有"确实建不出窗口"才允许跳过；面板自身写坏必须让测试**失败**。

**`test_image_and_local_model` 里自相矛盾的跳过**
- 原文 `pytest.skip("面板里没有 PIL 导入（**也符合预期**）")`：既然符合预期就该通过。
  skip 会让这条断言在被测代码变化后永久静默。改为真断言：
  「要么没有 PIL 导入，要么每个导入都被 `try/except ImportError` 包住」。

### 测试

| 项 | v3.3.1 | v3.3.2 |
|---|---:|---:|
| 用例数（collected） | 4169 | **4182** |
| 通过 | 4164 | **4182** |
| 跳过 | 5 | **0** |
| 覆盖率 | 85.76% | **85.75%** |

新增 13 条，逐项对得上：

| 来源 | 条数 |
|---|---:|
| 新增 `tests/test_tk_harness.py` | +11 |
| `test_secure_config.py`（1 条"损坏即抛"拆为"轮换成功"+"不得洗掉既有配置"） | +1 |
| `test_data_safety_baseline.py`（`V3_MODULES` 补入 `ai_settings_ui.py`） | +1 |

其余 5 条跳过项（3 条加密 + 1 条数据基线 + 1 条 Tk）**由跳过转为实际执行**，不改变条数。

- 新增 `tests/test_tk_harness.py`（11 条）：重试被吸收且留痕、持续失败抛
  `TkUnavailable` 且现场含 `init_tcl_read_ok`/句柄/内存/创建次数、探测缓存只 1 次。
- 加密轮换新增 2 条：旧密钥留档字节一致、**轮换后 save 不得洗掉既有配置**。
- 新增 4 道防回退守卫：禁裸 `tk.Tk()`（含反向断言）、禁自写 `_tk_available()`、
  禁 `except: skip("无可用显示环境")`、`tk_available()` 必须只探测 1 次。

> 关于 Tk 偶发失败：其成因是 Tcl 解释器初始化期**读 init.tcl 的瞬时失败**
> （错误签名 `couldn't read file ...: No error`，同一瞬间纯 Python 读同一文件成功），
> 位于 Tcl C 层，**无法从 Python 根治**。本次做的是"降暴露面 + 重试 + 留痕 + 失败即红"，
> 使连续两轮全量 0 跳过，且故障发生时留有可定因的现场。

## v3.3.1 (2026-11-18)

**本次发布的定位**：以「**不再静默失败**」为主线的一次加固与清理 ——
新增**回炉重造**与**整书重写**两个能真正修稿的能力，把**写评标准统一**到同一把尺，
并修掉三类会**把坏数据当好数据**的缺陷（正文混入推理、状态文件裸写、模态框卡死流程）。

> 面板 **18 → 20**（新增 技能库 · 回炉重造）；测试 **2985 → 4164**（另有 5 条按平台条件跳过）；覆盖率 **85.76%**。
> 本次不新增题材与 MCP 能力，重点是把已有链路做实。

### 新增

**技能库（第 19 面板）—— 外部 `SKILL.md` 解析与提示词注入**
- 解析外部技能包的 `SKILL.md`：**不依赖 PyYAML**（自写 frontmatter 解析），
  按标题切分规则并分级 A/B/C/F/H/X，抽取 `add_argument` 参数、场景/触发词、`❌/✅` 示例。
- ❗ **X/H 级永不注入提示词**（X 级还要反向点名「禁止改动」）；注入点只有 `novel_agent` 一处，
  按**规则边界**截断并说明「另有 N 条未注入」——避免半条规则被截断后语义反转。
- 🔴 **不执行技能自带脚本**：同等权限的 Python 无法沙箱化，执行等于把机器交给外部包；
  ZIP 解压复用 `plugin_system.safe_extract`，卸载前用 `is_relative_to(skills_dir)` 二次校验。
- 解析器**永不抛异常**：坏包只产生 `warnings` / `load_failures`，不能让一个坏技能拖垮启动。

**回炉重造（第 20 面板）—— 找坏章并真正重写它**
- 7 态状态机（待处理 → 重写中 → 待审核 → 通过/废弃…），**原文入炉前先归档**，
  归档是「可回滚」的唯一保证；原稿是断章时回滚等于没回滚，故归档走原子写。
- 触发扫描支持四类：`qc_blocker`（翻案腔等阻断项）/`low_score`（评审低分）/
  `bad_title`（占位标题）/`too_short`。**评审失败（`overall=None`）不算低分** ——
  否则未评章节会被全量打回。
- 审核与废弃留痕；`story` 字段留给「重写后发生了什么」的说明。

**整书重写引擎（`app/bulk_rewrite.py`）**
- 面板入口 + 进度 + 暂停/取消 + **断点续跑**：`rewrite_log.json` 是续跑的唯一依据，
  因此**必须原子写** —— 写坏了下次会重跑已完成的章，那是真金白银的重复模型调用。
- 章节输出同样原子写：**半章文件比没写更危险**，它看起来像完成了，用户可能直接拿去用。

**写作预设层（`app/writing_presets.py`）**
- 把技能规则按**阶段 / 体裁 / 长度**装配成 5 个预设，含质检闸门；
  「写」与「评」共用同一份判据，避免两把尺（`review_criteria()` 由技能库派生）。

**风格 DNA 与两段式生成**
- `style_dna` 自动学习既有章节的句式/用词/节奏特征，供续写与仿写使用；
  语义候选（`semantic_candidates`）为改写提供候选池。

**章节切分与摘要补全（`scripts/split_chapters.py` / `scripts/fill_empty_summaries.py`）**
- 按标题切分既有文稿并重建索引；空摘要（74 章级）走**抽取式补全**，不再留空。
  这样导入的旧稿也能立即进入 RAG 检索与上下文构建。
- 两个都是独立脚本（不进 EXE），随仓库分发，用于一次性整理存量稿件。

### 修复

**🔴 正文里混进了模型的工作笔记（最严重）**
- 成因是**三个缺陷叠加**：正文生成没关思考（`deepseek-flash` + `reasoning_effort=max`
  且分段只给 4096 token）→ 预算被推理吃光、`content` 为空 → `_finalize_text`
  **用 `reasoning_content` 兜底返回** → 「用户希望我继续写…让我想想…让我起草…」被当成正文落盘；
  而**字数闸门把独白也计入字数**（实测 8029/4000「达标」，真实正文只有 1909 字）⇒ 坏章顺利通过。
- 现在四道闸：
  1. 新增 `allow_reasoning_fallback`（默认 `True` 保住分析类调用的 v2 语义），
     **正文与评审传 `False`** —— 拿不到成品就报错，报错带 `reasoning_len`/`finish`/`max_tokens`；
  2. **7 个正文类函数统一关思考**：`_writer_generate` / `_generate_long_chapter`（分段+补全）/
     `_writer_revise` / `generate_chapter` / `generate_with_style` / `blend_styles` /
     `_reviewer_evaluate`。其中 `_writer_revise` 最危险 —— 它会**覆盖**已有正文；
  3. 新增 `_looks_like_planning()`：强特征词（`用户希望我`/`字数控制`…）命中即判，
     弱特征词（`让我想想` 可能是角色对白）需 **≥2 个**，≥3 行全角括号提纲也判；
  4. 字数闸门先跑规划检测 —— 独白再长也判不合格，长度不构成豁免。

**🔴 状态文件裸写导致截断（4 类）**
- 知识图谱 / 时间记忆 / 风格配置 / 全屏写作设置原为 `open("w")`：写入中途被杀会留下
  截断 JSON，下次读不回来 ⇒ 图谱整张丢失、用户调过的旋钮悄悄回默认。
- 改用 `atomic_write_json`；同时把风格配置的**字段手抄两遍**（save 六个键、load 再六个、
  默认值又散落）改为从 dataclass `asdict()`/`fields()` 派生 —— 加一个新旋钮不再要改三处。
- **新作品继承上一本书的风格**：`load_all` 在配置缺失时原先 `if exists:` 跳过，
  而 `writing_skill_manager` 是全局单例 ⇒ 新书看到的是旧书的旋钮，一保存就写进新书。
  现在**缺失即重置为默认值**。

**🔴 模态弹窗卡死自动流程**
- `show_text` / `ask_text` / `edit_items` 三个函数**完全不检查 `_silent` 标志**，
  直接建 Toplevel 后 `wait_window()` —— 任何在自动流程里调用它们的代码都会
  **卡住主线程直到用户手动关窗**（历史事故「卡 14 分钟」的形态：界面不动、日志无错）。
- 修在**公共入口 `_prepare`**（返回 `None`），三个调用方各给正确返回语义：
  `edit_items` 静默时必须返回 `None` 而**不是原列表** —— 否则调用方会以为「用户确认保存了」。

**🔴 主线程投递缺 `TclError` 兜底**
- `BackgroundRunner.dispatch` 的注释写着要抓 `TclError`，代码只抓了
  `RuntimeError`/`AttributeError`。后果有两层：后台线程抛穿顶层；更糟的是
  **投递点位于 `except` 内时，二次异常把原始错误吞掉**（`character_ui` 的 AI 建角色即此）。
- 新增 `safe_after(widget, fn, *args, delay=0) -> bool`：兜住「控件/解释器已消失」，
  **真 bug 照常抛出**；`app/` 下 **50 处** `.after(` 全部收敛到它，并加双向守卫防回退。
- 顺带修一个自己造的退化：`publish_threadsafe` 用 `safe_after` 时**没看返回值**，
  既谎报「已排队」又跳过降级派发 ⇒ **事件静默丢失**。

**大纲永不落盘 / 每章重建一次**
- `item["chapter"] - 1` 遇 AI 返回的字符串章号（`{"chapter": "1"}`）抛 `TypeError`，
  被外层 `except` 吞掉 ⇒ `write_outline` 从未执行 ⇒ `outline.json` 十章全是「待规划」
  ⇒ 下一章又判「大纲不足」重新生成。抽出纯函数 `coerce_chapter_no()`（吃 `"1"`/`"第7章"`/`12.`），
  并加 `applied` 计数：**只要有一条成功就落盘**。
- 日志措辞也改了：`"判为完整，跳过补全"` → `"无法判定是否断句，保持原样不补全"` ——
  原措辞会让人以为系统确认了完整性，实际是「判不出来所以不动」。

### 安全

- 云盘凭据不再明文落盘。
- ZIP 解压增加**压缩炸弹**防护（复用 `plugin_system.safe_extract`）。
- 技能库/回炉的路径操作全部经 `is_relative_to` 校验，防目录穿越。

### 清理与重构

- **导出收敛**：原先三套手写导出手写逻辑合并为一处（`chapter_ui` 的裸 `open("w")`
  + 只支持 TXT 的旧实现已移除）。
- **工具栏去重 / 菜单跳面板 / `_set_detail` 收敛到基类**：同一动作不再有两份入口。
- `writing_skills_panel` 经核查**确为在用**（主界面「写作技能」页签 + Mixin 组合），保留；
  顺手修掉它写死的滑块初值 —— 面板显示 5 而配置默认 7/6，一保存就把用户的设定改成 5。
- 新增守卫类测试：`test_atomic_write_guard`（裸写扫描，双向）、`test_safe_after`
  （裸 `.after` 扫描 + 模态函数静默扫描）、`test_prose_guards`（正文三道闸）、
  `test_ten_chapter_pipeline`（10 章端到端对齐）。

### 测试

| 项 | v3.2.0 | v3.3.1 |
|---|---:|---:|
| 用例数 | 2985 | **4164**（+5 条件跳过） |
| 覆盖率 | 84.5% | **85.76%** |
| 原生面板 | 18 | **20** |

- 新增 `tests/test_ten_chapter_pipeline.py`：用**真实** `MemoryManager` / `review_store` /
  `rework.scan`（只换 AI）跑 10 章，断言「摘要数 = 章数」「索引无缺章」
  「事件章号正确且无 0」「评审 10 条」等 —— 单章测试齐全会漏掉这类**跨模块错位**。
- 覆盖率阈值仍为 **84.5**（按最低平台定），未上调；本次增量集中在判定逻辑与守卫。

## v3.2.0 (2026-09-18)

**本次发布的定位**：题材从"写死在界面里"变为**可自定义的注册表**；
新增 **MCP**（双向）与**插件中心**两个能力；以"消除静默失败"为主线做稳定性加固。

> 面板 **15 → 18**（新增 插图工坊 · 插件中心 · MCP 服务器）；
> 题材 **15 类固定 → 135 条内置 + 用户任意自定义**；测试 **2295 → 2985**。

### 新增

**单章生成的段级耗时归因（可观测性打底）**
- `generate_with_collaboration` 现在给每个 Phase 打点，收尾发一条
  `CHAPTER/chNNNN/complete`，含 `total_ms` / `phases_ms`（各段毫秒）/
  `round_trips`（**只数真的出网的阶段**）/ `unaccounted_ms` / `revision_rounds`。
- 新增 `_PhaseTimer`（`app/novel_agent.py`）：同名阶段**累加**（审校跑 2 轮合成一段），
  `calls` 保留逐次明细。用 `time.perf_counter` 而非 `time.time`。
- **`round_trips` 不按 Agent 数量数**：`world_build` 与 `context` 都不出网
  （`_world_builder_build` 只读本地 settings 就返回）⇒ 单章实际 3–9 次往返。
  按"5 个 Agent"推断会直接误导优化方向，故把出网阶段提升为常量 `_NETWORK_PHASES`。
- 新增 `scripts/verify_chapter_timing.py`：用假 `AIClient` **注入已知延迟**，
  对账"日志记录值 vs 实际注入值"。实测四段偏差 ≤ 2 ms、未归因余量 0.12 ms。

**测试诊断日志与真实使用日志隔离**
- `DiagnosticLogger` 的目录此前**硬编码** `~/.ai_novel_writer/diagnostic_logs`，
  而 `ai_client`/`generation_ui`/`novel_agent` 都在**模块级**建单例
  ⇒ 测试与真实使用写进同一个文件。实测后果：连续 3 天 3126 条 `API_CALL`
  **全是同一份测试指纹**，而真实生成才会产生的 `CHAPTER` 事件 **0 条**。
- 新增 `resolve_log_dir()` 与环境变量 `AI_NOVEL_DIAGNOSTIC_DIR`；
  `tests/conftest.py` 在**模块级**（早于任何 `app.*` 导入）指向临时目录。
- `shell_ui`（性能报告）与 `toolkit_ui`（面板注册记录）两处**各自硬编码**的目录
  一并收口到 `resolve_log_dir()` —— 否则隔离只对 `.jsonl` 生效，这两处仍会漏回真实目录。
- 新增 `reset_logger()`：单例一旦建立就忽略后续 `log_dir`，切目录必须显式重置。

**面板布局可配置：分栏与停靠记忆**
- 选择器末行新增「布局」控件：**单栏 / 分栏**切换 + **右栏**面板选择。
  分栏后内容区左右各放一个面板，分隔条可拖动。
- **停靠记忆**：布局（模式、两个栏各放谁、分隔条比例、哪些面板已脱出为独立窗口）
  记忆到 `~/.ai_novel_writer/panel_layout.json`，下次启动自动恢复。
- 进入分栏时自动挑一个右栏面板，**优先同分组**（并排看的通常是同一类工作，
  如"世界线与时间线 + 角色传记"）。
- 三种形态共用同一份外壳代码：面板可以**在栏里、在独立窗口里、或单栏显示**，
  面包屑/状态栏/快捷键始终一致。

**自我学习的"信号"从假变真**
- 「自我学习」此前实测是 **L0（只写不读）**，三个断点各有明确位置：
  **信号假**（`finalize_chapter` 的 `success=True` 硬编码，而 `if success:` 包住全部学习逻辑
  ⇒ 形参等于没有，负样本永远进不来）、**内容贫**（只写 `success_pattern`、权重恒 0.6）、
  **读不到**（`get_writing_context` 完全忽略自己的 `chapter` 形参；`query()` 无时间维度）。
- `finalize_chapter` / `learn_from_chapter` 新增 `quality` 形参：评审得到的真实分数
  经实例属性 `last_chapter_quality` 传入并按 `QUALITY_THRESHOLD` 判定 `success`，
  **权重随评分浮动**（60 分→0.5，100 分→0.9）。
  未拿到评分时（编辑器 / 全屏写作两条定稿路径）行为与旧版一致，按成功处理。
- `success_pattern` 从"写完全仓无人读"变为**真的被回灌**：`get_writing_context`
  新增「近期成功模式」段，按章节窗口取最近的高分经验。
- `TimeAwareMemory.query` 新增 `chapter` / `chapter_window`：可按"距今章节数"过滤与排序
  （未标注章节的旧数据**不参与过滤**，避免静默清空）。

**待办与缺陷登记册与三项决策结案**
- 新增 `docs/BACKLOG_REGISTER.md`：把散在 33 份文档里的遗留项按
  **每条带可复核证据**（文件:行号）重新登记，分「已修复(文档仍标未处理)」
  「确认未修复」「需决策」三类，并记明与旧文档不一致之处
  （例：`FEATURE_VALUE_ASSESSMENT.md` 说 `diagnostic_logger`/`memory_manager`
  是重复测试重灾区，实测**两者都是 0**，真正的重复量在 `novel_agent` 66 条 + `reading_manager` 23 条）。
- 三项待决策**全部结案**（详见该文件 §4）：**M1** 六个历史标签保持原状只记录
  （它们发布过，按仓库纪律不满足重指条件；重指理由见 `RELEASE_HISTORY_NOTES.md §3.1`）；
  **M2** `mobile-app/webview-app` 保留并补归档 README（不删除）；
  **M3** `backend/` 冻结 —— 只接缺陷与安全补丁，附可执行的边界表与解冻条件。

### 变更

**弹窗调用统一收口到 `app/dialogs.py`**
- `app/` 下 **215 处** `messagebox.*` 调用（散落在 25 个文件、每个文件各自
  `from tkinter import messagebox`）全部改走 `app/dialogs.py`。
- 新增与 `messagebox` **同签名**的一层（`showinfo` / `showwarning` / `showerror` / `askyesno`），
  迁移因此是"只换前缀"的等值替换；另提供语义化的 `info` / `warn` / `error` / `confirm`。
- 新增**静默开关** `dialogs.set_silent(True)` / `dialogs.silent_modals()`：
  自动化脚本不必再 monkeypatch `tkinter.messagebox` 的内部属性
  （实测漏打一个 `askinteger` 就被模态弹窗卡住 14 分钟）。
- 门禁：`tests/test_dialogs.py` 断言业务代码**不得**再直接调用 `messagebox`
  （用 tokenize 判定，不误伤 docstring 里的政策说明）。

### 新增

**插图工坊面板 —— 让文生图真正可达**
- 背景：`ImageGenerator.generate()` **全仓零调用**（实例只用来拼状态栏文案），
  `scene_prompts/*.txt`（名场面提示词）也只落盘无人消费 ⇒ 整组 `img_*` 配置喂给一个
  没人调用的对象。本面板是缺失的调用入口：列出提示词 → 选中 → 生成 → 存进
  `<作品>/images/`，并支持后端检测与打开图片目录。
- **不要求 PIL**：打包 EXE 的 spec 有意排除 `PIL`，预览走 `except ImportError` 降级
  （与 `toolkit_ui` 的插图预览同一处理），拿不到 PIL 时仍能生成并给出文件路径。
- **不阻塞界面**：生成走 `BackgroundRunner` 回主线程（SD 一张图几十秒）。
- 面板总数 15 → **16**（5 分组不变），`app/__init__` / `registry` / `spec` 三处同步。

**文生图接口补全**
- 新增后端注册表 `IMAGE_BACKENDS`（`comfyui` / `sdapi`）：默认地址、健康探测路径、
  模型列表路径与解析方式集中一处 —— 新增后端只改一处，
  与 `providers/registry.py`、`providers/balance.py` 同一思路。
- 新增 `ImageGenResult`（仿 `BalanceResult` 的形状）：**失败终于有可读原因**，
  区分"未启用 / 连不上 / 模型名不对 / 超时"，不再只有一句"生成失败"。
- 新增 `check_backend()`（健康探测）、`list_models()`（后端可用模型，供下拉选择）、
  `generate_result()`（结构化结果）、`generate_to_novel()`（生成 + 落盘一步完成）。
- 🔴 **`img_api_key` 终于被读取**：它一直被声明为敏感字段（会加密落盘），
  却全仓零读取 ⇒ 套了反代的远端端点完全不可用。现在按需加 `Authorization: Bearer`，
  无 key 时不加头（保持本地直连的旧行为）。
- `generate()` 保持返回 `bytes | None` 的旧契约，并新增 `last_error` 供调用方读取。

**本地模型调用接口补全**
- 新增 `OLLAMA_PATHS`（chat/tags/version/pull/delete/show）作为**路径唯一来源**；
  `registry` 的 `chat_path` 改为从它派生，杜绝"同一路径写两处"。
- 新增 `LocalModel`（name/size/parameter_size/quantization/family + `size_gb` / `label()`）
  与纯解析函数 `parse_tags` / `parse_version` / `parse_pull_progress`。
- `AIClient` 新增 `list_local_models()` / `check_local_service()` / `pull_local_model()`
  （带进度回调）/ `can_list_local_models()`；
  **`get_ollama_models()` 改为委托前者**，保证名字列表与详细信息只有一处解析。
- 设置页「模型名称」下方新增「刷新本地模型」+「检测本地服务」，
  用**实际已安装**的模型填充下拉框（原先的候选来自注册表里的**静态建议表**，
  未必与这台机器真实装了哪些一致）。显隐由能力位 `local` 驱动
  （`can_list_local_models`），不是 `provider == "ollama"` ——
  以后接 llama.cpp / vLLM 只要声明 `local=True` 即可复用。

### 修复

**全项目一致性审计发现的 7 项问题**
- 完整报告 `docs/CONSISTENCY_AUDIT_20260917.md`，守卫 `tests/test_config_consistency.py`（25 条）。
- 🔴 **敏感字段清单重复定义**（安全类）：`config.py` 与 `secure_config.py` 各写了一份
  `("api_key","img_api_key","secret_key")`，而**两份注释都声称"共用同一定义"**——
  实际既没 import 也没测试锁定相等。任一处改动都会静默漂移，后果是"某密钥该加密却明文落盘"。
  已改为单一来源 + 别名，并加守卫禁止再次出现字面量副本。这是本项目第 5 次撞上
  「同一事实写两处必然漂移」。
- 🔴 **PDF 导出静默降级成 TXT**：`format_converter._to_pdf` 用 `fpdf`（包名 `fpdf2`），
  **既未声明也未安装**，而它的降级分支是 `except ImportError: return self._to_txt(...)`
  ⇒ 用户选"导出 PDF"得到一个 .txt 且不报错。已在 `pyproject.toml` 声明并安装。
- 🔴 **DeepSeek 余额地址在 `api_base` 带 `/v1` 时 404**：探针拼装是
  `url = base + path`，而 `base` 取用户配置的 `api_base`；填
  `https://api.deepseek.com/v1`（常见）就拼出 `/v1/user/balance`，而官方余额接口
  **不在 `/v1` 之下**。改为使用**绝对 URL** 常量 `DEEPSEEK_BALANCE_URL`，单一来源且不受影响。
- **余额查询现在会回退到 DeepSeek 官方接口**：当前服务商无内置探针且用户未自定义地址时
  （`BALANCE_FALLBACK_PROVIDER`），改用 DeepSeek 官方接口；`BalanceResult` 新增 `note`
  并在 `format_total()` 中展示，**明确说明"这是 DeepSeek 的余额"**——
  否则 GLM 用户会以为那是自己的余额。用户自定义 `balance_url` 仍优先。
- **4 个"声明了却完全无效"的配置项**：`img_width`/`img_height` **两端接通**
  （`generate()` 从配置取 + 设置页补输入框与校验）；`theme`（无主题控件，`theme_use("clam")`
  写死）与 `auto_save`（章节保存无条件执行）**移除**——留着只会让"改了没用"变成无声的失望。
- ❗ 附带修正：`ImageGenerator.generate()` 先判后端再读尺寸，并对坏配置值做防御性转换
  —— 否则一个无关的坏值会把这条件正常路径变成异常。

**运行时审计发现的 5 项数据缺陷（来自《快速统治》实跑）**
- 详见 `docs/RUNTIME_AUDIT_20260917.md`、登记 `docs/BACKLOG_REGISTER.md §5.7`。
  这些缺陷的共同特征：**全程无异常、日志还显示成功**，只有核对落盘内容才能发现。
- 🔴 **主角名被"整份覆盖"抹掉**（数据会持续恶化）：`_auto_generate` 在开头读一次 `meta`，
  中途用 `update_meta` 写入 `protagonist`，随后又用**那份不含 protagonist 的旧快照**
  `write_meta` 整份覆盖。铁证是 `meta.json.bak` 有 `protagonist:"陆昭"` 而 `meta.json` 没有。
  后果：整体大纲与故事大纲读不到主角，各自编出「苏妩」「沈夜/姜姒」——**三份大纲主角全不同**；
  且磁盘上再无该字段，第 2 章起章节大纲/写作/修订全部失去主角锁定。
  修法：改为 `update_meta`（锁内读-改-写合并，保住磁盘独有键）+ 把 protagonist
  **同步回内存副本**供两个大纲生成使用。
- 🔴 **摘要把模型思维链当了摘要**：摘要调用 `max_tokens=1000` 恰好等于
  `reasoning.THINKING_MIN_TOKENS`，而判据是**严格小于** ⇒ 思考模式没被禁用但预算不够输出
  ⇒ `content` 为空 ⇒ `ai_client._finalize_text` 的兜底返回 `reasoning_content`
  ⇒ 1782 字的推理原文被存成摘要，并作为记忆块回灌后续章节。
  修法三道防线：**显式关思考** + **预算提到阈值以上**（2000）+
  **`_looks_like_chain_of_thought()` 校验**（超长或命中思维链特征词即弃用，退回正文截断）。
  同一防线覆盖全局摘要与关键词提取——它们同样是"输出被原样落盘"的调用。
- **思维链污染记忆库**：记忆块类型原写作 `"plot"`，但内容其实是章节摘要（实测那条还是思维链）。
  已改为 `"summary"`（确认全仓无检索方依赖 `"plot"` 字符串）。
- **正文截断冒充摘要**：`chapter_ui._save_chapter_summary` 用 `content[:500]` 当摘要，
  且用 **4 位**补零，与 `memory_manager` 的 **5 位**摘要同名章号 ⇒ 同一章在 `summaries/`
  下有两份文件。而 4 位那份**只写不读**（唯一读取方读的是 5 位）。已删除该死写入。
- **世界线落盘提示词示例**：`timelines/main.json` 里记的是提示词中的 few-shot 示例
  （"当时的情况"/"主角选择了什么"/"可能的另一种选择"），日志却报"记录1个决策点"= **假成功**。
  修法：提示词示例加「示例·勿照抄」标记并显式禁止照抄 + 解析后按值比对丢弃回声
  （含旧示例措辞）+ 日志改为如实汇报"记录 N 条 / 跳过 M 条示例回声"。
- **附带发现**：`novel_dir = str(self.memory.novel_dir) if self.memory else None`
  在 `novel_dir` 为 None 时得到**真值字符串 `"None"`** ⇒ 在当前工作目录真的建出
  `None/writing_skills/`。判据改为落在值上（`if _nd` 而非 `if self.memory`）。

**验证方式**：新增 `tests/test_finalize_integrity.py`（45 条）。全部按"落盘/传入的内容"
断言，而非"有没有抛错"——因为这类缺陷不会抛错。已用**退回修复 ⇒ 测试变红**的方式
反证 D1/D2 两条守卫确有咬合力。

**JSON 解析器全面收敛（6 处手写实现 → 单一权威）**
- `app/parsing.py` 的 `parse_json_response` 本就是唯一实现，但另有 **6 处各自手写解析**：
  `character_system.ai_create_character`（**最弱**：`json.loads(切片)` 无 try/except、无尾逗号修复）、
  `character_ui._auto_detect_characters`（字符串数组）、
  `novel_agent._plot_designer_analyze`、`generation_ui._auto_detect_decisions`、
  `generation_ui._auto_generate`（列表）、`novel_agent._update_character_progression`。
  `novel_agent` + `generation_ui` 合计约 250 行重复的 JSON 修复机器。
- 收敛后**每处解析失败都少丢一次数据**：旧实现拿到带全角冒号（`{"a"：1}`）或
  尾逗号、markdown 围栏的响应会直接放弃（跳角色成长 / 跳大纲批量更新 / 跳新角色识别）。
- `generation_ui._auto_generate` 顺手修掉一个**潜在 `UnboundLocalError`**：
  旧写法在 `re.search` 未命中时不会给 `new_batch` 赋值，而紧接着就 `if new_batch:`。
- 两处**统一解析器覆盖不到**的策略有意保留：`"decisions"` 数组定点抽取、
  `"updates"` 逐字段抽取（针对"AI 返回大段思考文本 + 夹着不合法数组"的极端情况）。

**`parse_json_response` 的候选优先级缺陷（本轮由收敛暴露）**
- 旧实现把"修复版本"**整体追加到所有原文之后**，使优先级失效。实测回归：
  `{"type":"action",...,"foreshadowing":[],}`（尾逗号）期望 dict 时，候选顺序是
  `[{..,}(失败), [](成功!), 修复1, 修复2]` ⇒ **返回了内嵌的空数组**，
  而调用方按 dict 使用。现改为"每个原文紧跟自己的两个修复版本"。
- 同一修复顺带解决 markdown 围栏响应返回 `None` 的问题。

**"注册即遗忘"三处（功能建好却没人调用）**
- **D3**：`FullscreenWriter._toggle_ai` 一直存在且正确，`ai_assist_enabled`
  也有三处消费（决定是否给提示、状态栏、配置持久化），但**没有任何控件能改它**
  ⇒ 开关永远停在 `True`。工具栏按"打字机"同款补上「AI辅助」复选框，
  并在读回配置时同步复选框状态（否则界面显示与实际生效值不符）。
- **D4**：删除 `UIStyle.create_styled_button/entry/text/listbox` 四个工厂 ——
  `app/`、`tests/`、`scripts/`、`installer/`、`backend/` 五处共 **0 引用**，
  且它们是**第二套视觉来源**（项目已定 `panels/ui_kit.py` 为唯一来源）、
  还绕过字体令牌门禁（用 `(family, size)` 拼字面量）。随之移除不再使用的 `import tkinter`。
- **D5**：`PerformanceMonitor` 一直在 `ai_client` 里**记录**指标，
  但 `save_report()` 全仓零调用 ⇒ 数据只活在内存、进程一退就没。
  现退出时写 `~/.ai_novel_writer/diagnostic_logs/performance-<时间戳>.json`
  （与面板诊断日志同目录）；零请求时不写空文件；保存失败只记日志、不阻止退出。

- `PanedWindow` 的选项集与 `Frame` 不同（没有 `highlightthickness`），
  分栏容器按实际支持的选项构造。
- **比例应用不再用 `after_idle` 自重排**：窗口尚未映射时宽度恒为 1，
  自重排会变成永不结束的空闲循环，`update()` 直接卡死（实测挂住 7 分钟）。
  改为由 `<Configure>` 在拿到真实尺寸时应用**一次**（也避免与用户拖动打架）。
- `scripts/smoke_generators.py` 的仓库根解析：文件在 `scripts/` 下却按
  `Path(__file__).parent / "backend" / ...` 找模块（指向不存在的 `scripts/backend/`）
  ⇒ 自搬入 `scripts/` 起就 `ModuleNotFoundError`，从未跑通过。改为先定位仓库根，现 15/15 通过。

### 工程

**验证性测试的判据不能绑到「子进程退出码」（自检用例的假失败）**
- `test_diagnostic_isolation.py` 的自检用例（在子进程里用真实环境跑完整个文件、再对账
  真实日志字节数）**单独跑绿、跑全量套件红**。原因不是代码问题：本沙箱有个
  「批量删除守卫」（按**单次工具调用**计 50 个路径的预算），全量套件早已把预算耗尽，
  而子进程继承了同一调用标识 ⇒ 它在 pytest 收尾清理临时目录时被 `SystemExit(1)` 打断。
  现象很有辨识度：**子进程 stdout 停在 `[100%]` 而没有汇总行**。
- 修法：把断言从「退出码为 0」改为**只看能说明问题的证据** ——
  ① 真实目录字节未变（主断言，未削弱）；② 子进程确实跑完（防空转）；
  ③ stdout 无 `FAILED` 行才算失败。退出码非 0 但无 FAILED 时只**提示**不判失败。
- 补一条**元测试**钉住这条教训：断言该用例源码里不得再出现 `returncode == 0`。
- 通用教训：**"进程退出码"是环境与代码的混合信号**，把它当断言会让测试对无关机制敏感。
  判断"测试是否通过"要看测试框架自己的结论（`FAILED` 行 / 汇总行），不要看退出码。

**打包产物的依赖完整性校验（新增 `scripts/check_bundle.py`）**
- 背景是本仓库的一个已知陷阱：`app/__init__` 对导入失败**降级为 `_ImportStub`** 而非崩溃，
  于是**缺依赖的 EXE 不报错、只静默丢功能**（发布史上真发生过——release 作业只装
  `pyinstaller loguru`，EXE 里缺 httpx/Pillow/cryptography，程序照常启动）。
  **"构建成功"不等于"功能齐全"**，此前没有任何检查。
- 新脚本解析 `Analysis-00.toc` 核对实际打包内容。判据刻意分三类，因为三者来源不同：
  **直接 import**（从源码推导）/ **传递依赖**（`lxml` 由 python-docx 需要）/
  **声明但未用**（`markdown`、`bs4` 在 `pyproject` 声明但 `app/` 零 import）。
- ❗ 两个踩过的判据陷阱已写进脚本注释：**① 不能用字符串匹配** —— PyInstaller 的 TOC
  typecode 里有一个就叫 `PIL`，会把"有 PIL 这个**标签**"误当成"有 PIL 这个**包**"；
  **② 不能把 `pyproject` 声明当"代码用到"** —— 会把"声明了"报成假缺口。
- 新增 `tests/test_bundle_manifest.py`（13 条）**从源码重新推导清单并对账**，
  清单过期即变红。写它当场就抓出两处错误：`lxml` 被误分类成直接 import、
  `beautifulsoup4` 用发行名当键（会让断言空转）。已验证 `bs4` 是被 lxml 的
  **可选** `html.soupparser` 带进来的。

**「观测能力建了一半」：`duration_ms` 一直存在，但没人记章节分段**
- 排查"运行卡顿"时发现：`DiagnosticLogger.log()` / `api_call()` **都接受 `duration_ms`**，
  `ai_client` 的出口记录也**一直在传**。真正的缺口是 ① 生成主流程从不调用
  `chapter_event()`（全仓唯一调用者是 `generation_ui` 的 **EXP 降级分支**）
  ② 测试日志污染真实日志。**原先登记的缺陷描述是错的，已修正**（见 §5.6 R3）。
- 教训：登记缺陷必须带**可验证的判据**（"跑一次生成，能否查到分段耗时"），
  而不是给一个印象 —— 凭印象登记会造出一批不需要的改动，同时漏掉真正该改的地方。

**测试日志污染：修隔离要连"另外两处硬编码"一起改**
- `shell_ui._flush_performance_report` 与 `toolkit_ui._record_panel_registry`
  **各自**拼了一遍 `~/.ai_novel_writer/diagnostic_logs`。只改 `diagnostic_logger`
  的话，隔离对 `.jsonl` 生效而这两处仍写真实目录 —— 又一处"同一事实写两处必然漂移"。
  已收口到 `resolve_log_dir()`，并加 AST 门禁禁止 `app/` 下再次出现该字面量。
- 门禁初版用**关键字扫描**，把 docstring 里的路径说明误判成硬编码；
  已改为 AST 取"代码中"的字符串字面量，并补两条反证用例（能抓真硬编码、不误报注释）。

**`_emit_chapter_timing` 的异常处理里踩了自己的坑**
- 初版把诊断 logger 绑定到局部名 `logger`，然后异常分支里写 `logger.debug(...)`
  —— `DiagnosticLogger` **没有 `.debug`**，于是"日志失败"被升级成"整章生成失败"。
  这正是要防的那类故障，被自己的守卫测试抓住。已改回模块级 loguru `logger`。

**弹窗静默开关的嵌套语义缺陷**
- `dialogs.silent_modals()` 用 `_silent_depth` 计数，`__exit__` 在深度归零时**无条件**
  `set_silent(False)`。后果：外层已经 `set_silent(True)` 时，内层退出会把**外层也解开**
  —— 自动化脚本的"全局静默"会在第一个 `with` 块结束时失效，后面的模态弹窗真的会弹出来。
- 改为进入时**记住进入前的状态**、退出时**恢复该状态**（而非硬编码 `False`）。
  反证验证：退回旧实现，新加的守卫测试确实失败；恢复后通过。

**自我学习：失败样本整条链路缺失**
- `learn_from_chapter` 只有 `if success:` 分支 —— `success=False` 时**什么都不写**。
  而 `QUALITY_THRESHOLD = 75` 确实可达，等于"写砸的章节从不进入记忆"，
  下回开写时也就没有任何"这里容易翻车"的提示。
- 现补齐 `else` 分支写入 `memory_type="failure_pattern"`，权重随评分下降而上升
  （`max(0.5, min(0.9, 0.5 + (75 - quality) / 100))`，60 分 → 0.65，75 分 → 0.5）。
- `get_writing_context` 相应新增「近期未达标章节（应避开同类问题）」段，
  按章节窗口取最近 3 条回灌 —— 否则写了仍然没人读，等于回到"只写不读"。
- **空/纯空白章节文本**原先会写出 3 条垃圾记忆（实测 `0 → 3`），现在提前 return。
- 角色提及计数原本被包在 `if success:` 里，**失败章节提及的角色不计入** —— 已移出，
  因为"这章写了谁"与"这章写得好不好"无关。
- 注意：记忆条目里存分数的键是 `"type"` 而非 `"memory_type"`（自学习测试写错一次后修正）。

**解析器类型契约：守卫写在所有使用之后**
- 收敛后 `parse_json_response` 的语义是**单向**的：`is_list=True` 拒绝 dict，
  而 `is_list=False` 只**偏好** `{`、**不拒绝**顶层数组。当模型只回一个 JSON 数组时，
  期望 dict 的调用方会拿到 `list`。
- 实测三处受影响：`novel_agent._world_builder_build`（`save_settings(list)` → 崩）、
  `novel_agent.analyze_style`（按 dict 取键）、`_format_settings_md`
  （`settings.items()` → `AttributeError: 'list' object has no attribute 'items'`）。
- 最值得记的是 `novel_agent.generate_with_collaboration`：**守卫存在**，
  但位置在**所有使用点之后**（第 748 行，首次使用在第 695 行）—— 光看 grep 会以为没问题。
  现改为拿到 `review` 后立刻规范化。
- 新增 `tests/test_parse_type_contract.py`（31 条）钉住这些契约，含上述全域元守卫。

**重复测试合并（O4，净删 738 行）**
- 实测普查：`tests/` 里 **81 组函数体完全相同**的用例重复（`novel_agent` 57 组 +
  `reading_manager` 20 组 + `agent_orchestrator` 2 组 + `ai_client` 2 组），
  成因是历次"补覆盖率"时以复制粘贴增文件（`*_mock.py` → `*_deep.py` → `*_full.py` → `*_final.py`）。
- 合并后 **2420 → 2338** 条（删 82 条真重复 + 16 个随之空掉的测试类），12 个文件净删 738 行。
- **判据分三层，只删"删掉后不可能少测任何东西"的份数**：
  ① 同体 + **同类名** + 同函数名（17 组）自动删除；
  ② 同体 + **异类名**但 `setUp` 绑定同一被测目标（64 组）复核后删除；
  ③ **同体 + 异类名 + 绑定不同目标（1 组）⇒ 保留**。
- 第 ③ 类实例：`test_novel_toolkit.py` 里 `TestElementLibrary` / `TestBridgeLibrary` /
  `TestDescriptionLibrary` 三个类的 `test_get_categories` **一字不差**，
  但 `self.lib` 分别是三个不同的库 —— 同体纯属巧合，删了就真丢覆盖。
  已写入合并脚本的 `KNOWN_FALSE_POSITIVES` 白名单，重跑时会**主动跳过并打印**。
- 新增三个脚本：`scripts/dup_test_census.py`（普查）、
  `scripts/review_dup_candidates.py`（候选复核报告，对比各类 `setUp` 绑定的目标）、
  `scripts/dedup_tests.py`（执行合并，带语法自检与假重复白名单）。

- 新增测试：`tests/test_panel_layout.py`（43 条）、`tests/test_dialogs.py`（23 条）、
  `tests/test_parse_convergence_extended.py`（16 条）、`tests/test_self_learning_loop.py`（20 条）、
  `tests/test_parse_type_contract.py`（31 条）、`tests/test_wiring_guards.py`（12 条）。
- 新增的收敛/接线守卫沿用既有模式：**剔除注释与文档字符串后**做源码级断言，
  并**排除测试文件自身**（本文件列举了被删方法名，直接扫原文必然自报假阳性）。
- 总计 **2483 条测试**（桌面端 2355 + 后端 128）→ 合并前为 2548；差额即本轮删除的重复。

**六轮「测试 → 发现 → 修复 → 回归」迭代（R21）**
- 用四个探针脚本（`scripts/boundary_probe.py`、`iteration_probe2.py`、`iteration_probe3.py`、
  `scripts/dup_test_census.py`）反复打主要路径与边界，**每轮都真的抓到了缺陷**：
  | 轮次 | 抓到的缺陷 | 性质 |
  |---|---|---|
  | 1–3 | 重复合并脚本自身三处错误 | 工具缺陷（已回滚重做 + 加语法自检） |
  | 4 | `dialogs.silent_modals` 退出时**丢掉外层的静默状态** | 真缺陷（嵌套静默被内层解开） |
  | 5 | 自学习：**失败章节什么都不写**、空文本**写入垃圾记忆** | 真缺陷（学习回路断一半） |
  | 5 | 解析器**类型契约**：3 处调用方收到 `list` 会崩或静默丢数据 | 真缺陷（其中 1 处是"守卫写在所有使用之后"） |
  | 6 | 事件总线 / 布局往返 / 弹窗门禁 / 版本权威 / 根文档 / 字体门禁 | 全部通过，无新缺陷 |
- **每处真缺陷都用「反证」验证过**：临时把修复退回去，确认守卫测试**确实转红**，再恢复。
  否则无法排除"测试恒绿、其实什么都没测"。
- 新增 `tests/test_parse_type_contract.py` 的**全域元守卫**：它扫描 `parse_json_response`
  的**每一个**调用点，要求"要么旁边有 `isinstance` 守卫、要么是薄转发、要么立刻 return"。
  价值在于它会拦住**将来新加的**未守卫调用点 —— 这是一条测试，胜过 N 条逐点测试。
- 6 轮结束后全量回归：桌面端 **2348 通过 / 0 失败**，后端 **128 通过**，
  `ruff check` 与 `ruff format --check`（178 文件）全绿。

- 截图：`docs/ui_review/after_12_single_mode.png` → `after_15_back_to_single.png`
  （分栏前 → 分栏 → 调整比例与右栏 → 收回；**收回后的截图与分栏前字节完全相同**）。

**覆盖率阈值门禁（此前覆盖率可任意下降而无人拦截）**
- 缺口有两处，任一处都足以让"覆盖率"沦为没人看的报告：
  ① `[tool.coverage.report]` **没有 `fail_under`**；
  ② CI 的 codecov 步骤写了 `fail_ci_if_error: false` —— 连上传失败都不拦。
- 新增 `scripts/check_coverage.py` 承担判定。**阈值只在 `pyproject.toml` 定义一处**，
  脚本与 CI 都从那里读（不在 workflow 里再写一个数字 —— 否则就是"同一事实写两处"，本项目已踩三次）。
  门禁本身有一条守卫测试：CI 中**不得**出现 `--cov-fail-under`（它会绕过 pyproject 制造第二个真相源）。
- 阈值是**双向**的：低于 `fail_under` 失败（防下滑）；高于 `fail_under + 2` 也失败并提示收紧
  （防"真实覆盖率涨了但阈值不动"，那样门禁会慢慢退化成橡皮图章）。
  `--no-ratchet` 只关上限、不关下限；`--update` 可把当前实测值直接写回 `pyproject.toml`。
- **基线必须单进程测**：`pytest tests/ backend/tests/ --cov=app` 实测 **74.56%**
  （9384 语句 / 2387 未覆盖）。⚠️ 本项目常用的**分块跑**（沙箱删档守卫所迫）只测出 **40.7%**，
  是严重低估 —— 因为分块跑只能统计"被跑到的模块"。**阈值取 73**，留约 1.5 个百分点缓冲。
  （先取 72，随即被 ratchet 反向检查提示"涨了该收紧"，于是上调 —— 这条检查自证有效。）
- ❗ 过程中踩到 `coverage report` **没有 `-q` 选项**：误加会得到 `no such option: -q`
  且退出码为 1，**看起来像"门禁失败"实际是"命令没跑"**。这也是不用
  `--fail-under` 裸判定、而改为读 JSON 报告的原因之一（失败时还能打印差值与拖累文件）。
- 新增 `tests/test_coverage_gate.py`（12 条）：覆盖正反两向判定、`--no-ratchet` 语义、
  以及**三条异常路径必须明确报错而非静默放行**（报告缺失 / 阈值缺失 / 报告无 totals）。
  反证已做：阈值高于实测 ⇒ exit 1；阈值远低于实测 ⇒ exit 1；`--no-ratchet` ⇒ 放行上限但下限仍拦。

**`docs/BACKLOG_REGISTER.md` 文档漂移收口（登记册落后代码整整两轮）**
- **症状**：该文件 §2 标题是「确认未修复（带证据）」，表里列着 D3 / D4 / D5 / O4 / P-04 ——
  但这 5 条在第二十、二十一轮**就全部修完了**。于是出现最坏的情况：
  **读登记册的人会以为还有 5 个未修缺陷，而实际一个都没有**。
- **不采用"逐条加『已修复』标记"的修法**：那只是让漂移再延后一轮。改为**把该表直接改写成结案表**，
  每条给「当时判断 → 现在实测」两列并附 `文件:行号`，让差异落在哪一行代码上一眼可见。
  标题同步改为「已结案（第二十二轮复核：原『确认未修复』6 条全部落地）」。
- **逐条实测证据**（均可 grep 复核）：
  D3 → `fullscreen_writer.py:171` 有 `command=self._toggle_ai`；
  D4 → `ui_style.py:407` 注释记录四个工厂**已删除**（改"删除"而非"接线"）；
  D5 → `shell_ui.py:1205` 调用 `monitor.save_report(...)`；
  D7 → `mobile-app/webview-app/README.md` 首行即「已归档（不再维护）」；
  O4 → 实删 82 条 + 16 空壳类（2420 → 2338）；
  P-04 → `novel_agent.py:1716-1718` 用真实评分判 `success`（不再硬编码 `True`）。
- §5.1–5.4 补落地证据（六处解析器收敛逐处列出**保底策略是否保留**；
  §5.2 的守卫缺口已由 `tests/test_parse_convergence_extended.py` 补齐，含两条**反向**断言
  「保底策略必须仍在」—— 它拦的是"有人顺手把保底删了"这种不会让测试变红的静默退化）。
- §5.4 复核结论**推翻原判**：`CharacterSystem` **不是死代码**。
  当时只 grep 了方法名，没注意到 `character_ui.py` 有五处 `CharacterSystem(...)` 实例化、
  `timeline_ui.py:702` 的分支角色读取也走它。**教训：判死代码必须同时搜类名 / 属性名 / 方法名。**
- §5.5（`parse_exp_json` 内部发散）**维持观察项**：它带 `_normalize_exp_entries` /
  `_safe_exp_int` 专门语义，与 `parse_json_response` **职责不同**，不属"同一件事写六遍"，
  不收敛是正确的。
- §6「执行顺序」10 步全部标注为已执行并补「实际落地位置」；
  §7 增加覆盖率门禁与接线层两道验证命令；新增 **§8 覆盖率口径**，
  明确「分块跑 40.7% 是低估、单进程 74.56% 才是权威」，并列出当前最大缺口 Top 3。
- **新登记 2 条**（本轮唯一开着的项）：
  **C1** `app/cloud_storage.py` **零测试覆盖**（404 行未覆盖 / 17.4%，占全仓未覆盖行的 16.9%；
  全仓测试目录 grep 该模块名 **0 命中**）。定 P1 —— 其余低覆盖文件是**逻辑正确性**风险，
  而它含 `_require_secure_url`（拒绝非 loopback 的 `http://`）、`_safe_error`（脱敏密钥）、
  加密凭据存取，属**安全边界**风险：**一个从未被执行过的拒绝分支，与"没有这个分支"在可观测层面无法区分**。
  本轮**不实施**（需为五个网盘 provider 补一整套 mock，工作量与风险都远超"收口文档"）。
  **R1** 记忆淘汰按**自然日**（`_cleanup`）、检索按**章节距离**（`query`），两套时间尺度并存，
  长期不写作但章节推进快的项目里记忆可能先被按天数淘汰 ⇒ 章节窗口形同虚设；改动会变更数据行为，单独立项。

**硬件加速方案调研（`docs/HARDWARE_ACCELERATION_PLAN.md`，新增）**

- 起因：用户反馈「应用卡顿、优化较差」，考虑调用主机 GPU/CPU。调研结论是
  **先否定了"上 GPU"这个前提** —— 实测单章生成链只有 3 段出网且严格串行，
  本地计算占比极低，GPU 对主流程几乎无收益。
- **硬件实测**：i5-12490F（12 逻辑核）+ **RTX 3080（10240 MiB，驱动 610.47）**；
  Ollama 已装 3 个模型共 **27 GB**（`darkidol-8b` 16.07 / `qwen3.6-35b` 11.66 / `qwen3.6-35b-vision` 12.56）。
  ❗ **三个模型没有一个能装进 10 GB 显存** ⇒ 直接切 Ollama 会溢出到内存，**比云端更慢**。
- **AST 实测各段出网次数**（`novel_agent.py`）：`_plot_designer_analyze` 1 次、
  `_writer_generate` 1 次、`_reviewer_evaluate` 1 次（每轮必发）、`_writer_revise` 1 次（不达标才发）；
  而 **`_world_builder_build` 与 `_build_context` 均为 0 次**（不发网络请求）。
  ⇒ 单章实际 **3–9 次往返**（`MAX_REVISION_ROUNDS = 3` / `QUALITY_THRESHOLD = 75`），
  **不是"5 个 Agent 各一次"**。
- 🔴 **本方案推翻了自身的一个结论**：原以为 PlotDesigner 与 WorldBuilder 可并发省一次往返。
  AST 实测 `_world_builder_build`（`:790-799`）**根本不发请求**（只读本地 settings 就返回，
  且收着的 `plot_analysis` 形参从未被使用），出网 3 段严格串行 ⇒ **无可并行项，该方案作废**。
  教训：判"哪几段出网/能否并行"**不能看方法名或 Agent 数量**，必须用 AST 数调用点。
- **真正该先做的两件（都不需要 GPU）**：
  **R3** 给 `API_CALL` 事件补 `duration_ms` —— 当前诊断日志**完全没有耗时字段**，
  卡顿无法归因，不做这一步后续优化全是猜；
  **R2** 把已实现但**生产零调用**的 `chat_stream()`（`ai_client.py:1223`，含多厂商 SSE 适配）
  接到主流程 —— 33 个调用点全走阻塞 `chat()`，这是"卡顿"体感的最大来源。
  ⚠️ 诚实说明：流式**不减少总耗时**，改的是**感知延迟**（首字 秒级 → <1 s + 可中断），
  而对"卡顿"这类抱怨，感知延迟往往才是主因。
- **明确不建议**：装 torch（本项目无本地张量计算可加速）、用 GPU 加速 Tk 界面
  （Tk 走 CPU 绘制，界面卡顿根因是主线程被网络 I/O 阻塞）、多进程替代多线程
  （瓶颈是网络等待不是 CPU）。GPU 唯一合理位置是 **T5 混合路由** ——
  低价值高频辅助任务（摘要/角色名抽取/格式转换）走本地 7–8B Q4，正文创作仍用云端大模型。
- 登记 **R2 / R3 / R4** 到 `BACKLOG_REGISTER.md §5.6`。

### 新增（题材系统 / MCP / 插件 / 稳定性 —— 第二十三~二十四轮）

**题材与标签：从"内联在 UI 里"改为可扩展注册表 + 用户自定义**
- `MALE_GENRES`(78) / `FEMALE_GENRES`(57) / `MALE_TAGS`(100) / `FEMALE_TAGS`(104)
  原先**全部内联在 `lifecycle_ui.py` 的一个 UI 构建函数里**（约 370 行）
  ⇒ 用户想加题材必须改源码；数据藏在 GUI 函数内无法单测。
  现拆为三层：`app/genres_data.py`（纯数据）→ `app/genres.py`（`GenreRegistry`）→ UI 只读注册表。
  `lifecycle_ui.py` **净减 357 行**。
- 新增「管理题材…」界面：在**最终清单**上增删，按**差集**回写注册表 ——
  新增项存为自定义题材；删除内置题材只是**隐藏**（不动源码），再次添加同名即恢复。
- 配置唯一来源 `~/.ai_novel_writer/genres.json`（`custom_genres` / `custom_tags` / `removed_genres`）。
  **宽松读、严格写**：损坏配置一律降级为内置清单（绝不抛）；写入走原子替换。
- `with_novel_genre()` 保证**某本小说在用的题材即使已被删/隐藏也仍出现在选择器里** ——
  否则 `ttk.Combobox` 值不在候选内 ⇒ 界面空白 ⇒ 一保存就把作品题材静默改掉。
- 顺手修掉 2 个真缺陷：`add_genre` 判序错误致"恢复隐藏项"被拒；`_load` 用 `or {}` 兜底
  在字段为列表时抛异常（违反"绝不抛"契约）。

**MCP 支持（双向）**
- 本仓早有 MCP 形状的内部约定（`AgentMessage` / `Tool` / `ToolRegistry` 的注释就写着"参考MCP协议"），
  缺的是**传输层**。新增 `app/mcp_system.py`：`MCPClient`（stdio 起本地进程 / http）
  + `MCPServer`（把本应用 `ToolRegistry` 按规范暴露）+ `MCPManager`。
- `NovelAgent` 注册 `list_mcp_tools` / `call_mcp_tool`，与既有工具**同一个注册中心** ——
  对外是"本应用的工具"，对内是"可调用的 MCP 工具"，不是两条互不相通的通路。
- 新增「MCP 服务器」面板（第 18 个面板）；配置 `~/.ai_novel_writer/mcp_servers.json`。
- 修掉：`_call_stdio` 未兜 `Popen` 失败（命令不存在时 `FileNotFoundError` 冒到调用方）；
  stdio 调用加超时 + `kill`（挂死的 server 不得拖住调用方）。

**插件系统重新启用**
- 因"全仓零引用"被删的 `plugin_system.py` 重新建成**两端接通**的形态：
  写端 `PluginManager` + 4 个真实消费点 + 「插件中心」面板（第 17 个面板）+ 守卫测试。
- 改良：注册表驱动的类型表、结构化 `PluginResult`、**默认不启用**、
  启用前 `audit_plugin` 静态体检（列出 import 与 14 类高危符号）、Zip Slip 加固。
- 新增示例插件 `examples/plugins/demo_writing_skill/` —— 全新安装时 plugins 目录为空，
  它是**唯一可验证"插件功能真的生效"**的对象。
- 修掉：中文插件名里的间隔号 `·` 曾被判非法 ⇒ **合法插件装不上**。

**稳定性：协作式取消 + 原子写 + 静默吞异常登记**
- `app/async_runner.py` 新增 `CancelToken` / `CancelledError` / `submit_cancellable` /
  `current_token()` / 看门狗。原先点「停止」只在**两章之间**生效，
  已发出的那一章必须跑完 —— 用户感知就是"点了停止没反应"。
  取消走 `on_cancelled` 而**非** `on_error`（否则"停止"会弹成"生成失败"）；
  协作式而非强杀线程（强杀会留下半开文件与未释放的锁）。
- **重要数据原子写收口**：`meta.json`×3、`sequel/spinoff_concept.txt`×2、
  `scores.json`、`index.json`、分支摘要、章节×3 —— 共 10 处裸 `open(...,"w")` 改为原子写。
  中途被杀不会留下半截文件（对章节而言，那意味着原文不可恢复）。
- **静默吞异常登记制**：所有 `except: pass` 必须登记并写明理由，且登记项必须仍存在（双向断言）。
  修掉 6 处会造成实际损失的静默吞 —— 其中 `editor_ui` 的「主角锁定」注入失败
  会让 AI 中途换主角（审计里那本出现 4 个主角名，正是此类失败）。
- 结尾质量：尾段提示词改为要求"剧情推进 + 章节落点 + 禁止总结全章"；
  新增 `_count_words()`（剔空白与 Markdown 标记，原用 `len()` 使质量闸门永不触发）；
  新增 `_looks_truncated()` 保守判据（只在明确断句时补全，避免把**完整结尾**追加成断裂文字）。

### 工程（依赖梳理 / 打包 / 生成审计）

- 新增 `scripts/module_graph.py`：AST 分析 + Tarjan 求强连通分量，生成
  `docs/MODULE_DEPENDENCY_MAP.md`。**实测 89 模块 / 250 边 / 2 个环，hard=0**。
  环分级是关键：环上全是模块级 import ⇒ 导入期 `ImportError`（hard）；
  只要有一条延迟导入 ⇒ 当前安全（latent）。本仓 2 个环均为 latent，已由测试锁住
  "不得变成 hard"。
  工具自身修掉 2 个准确性缺陷：把 `if TYPE_CHECKING:` 的 import 当运行时依赖
  （**凭空造出一个不存在的环**）、扫描器判据过宽（命中合法读取）。
- 小说审计 `docs/NOVEL_AUDIT_1789640077.md`：核对 30 个文件，定位 6 类结构性错误
  （04d 死写摘要 / 6 处 CoT 污染 / 时间线占位符 / 4 个主角名 / 2 个世界名 / 幽灵角色），
  并判定结尾为**结构性烂尾**（尾段提示词层级错误，把"段落收束"当"故事收束"）。
- 清除 `app/novel_toolkit.py` 里写死的开发机绝对路径（换机即静默失效）。

## v3.1.0 (2026-09-17)

**本次发布的定位**：P5（样式与对话框收敛）收尾 + 面板可脱离为独立窗口。
产品行为**向后兼容**，故为 MINOR 版本。

### 新增

**面板脱离为独立窗口（P5 收尾）**
- 任何面板都可以离开宿主区、放进自己的窗口：面包屑右上角「独立窗口」按钮；
  宿主区改为显示说明与「收回面板」入口（`PanelHost.pop_out` / `pop_in` / `toggle_pop_out`）。
- 关闭那个窗口即自动收回面板；重复弹出复用既有窗口（不会开出两个）。
- 窗口里的面板**照常刷新**：`F5` / 刷新按钮在窗口内重建，不会被搬回主界面。
- 切换作品时，已脱离的面板**同步重建** —— 它们不走 `select()`，不单独处理会一直显示上一本书的数据。
- 退出应用时统一关闭这些窗口：独立顶层窗口不随主窗口销毁，漏关会把进程拖在后台。
- 形态说明：Tk 控件不能改父，因此"换容器"实现为**销毁 + 重建**（与 `refresh()` 同一套动作），
  由此保证同一面板**同时只活在一个容器**里，不会出现两份控件争同一份状态。

### 变更

**字体令牌化收尾（P5）**
- `app/` 下 **385 处硬编码字体元组、25 个文件全部迁移**到 `UIStyle.font(<角色>)`，
  `HARDCODED_FONT_BASELINE` 清空，棘轮收紧为「全仓不得再有字面量」。
  之所以能机械完成：385 处只对应 **21 种取值**，其中 15 种已有令牌（覆盖 375 处），
  补齐 6 个角色后剩余替换全部是**等值替换**（逐条断言令牌值 == 原字面量）。
- **零视觉变化已实证**：把迁移暂存/恢复、在同一显示状态下对两版代码截图，**逐像素 MAD = 0.000**。
- `ruff format --check` 的检查范围从 `app/ tests/` 扩到包含 `scripts/`。

### 修复

- **导入环**：`app/fullscreen_writer.py` 里的 `from app import UIStyle` 与 `app/__init__` 的
  早导入构成循环，而 `app/__init__` 对导入失败是**降级为导入桩而非崩溃** ⇒ 该类会静默失去
  字体角色能力。改为从 `app.ui_style` 直接导入。新增 `tests/test_import_health.py`（81 条）
  断言所有子模块可干净导入、且没有任何名字被降级成桩。
- 迁移脚本自身的第一版曾把 25 个文件全部写坏（`ast` 的 `col_offset` 是 **UTF-8 字节偏移**，
  按字符切片会在含中文的行上切错位），已回退重写。

### 文档与仓库

- `CHANGELOG.md` 补记 **v2.13.2 / v2.12.1 / v2.7.0** 三个版本的条目（此前有标签无条目），
  每条均标注为补记且只写标签提交可核实的内容。
- 新增 `docs/RELEASE_HISTORY_NOTES.md`：如实记录早年打标签的事故
  （多个标签指向同一提交等），说明为什么**不做**历史重写。
- `docs/NEXT_STEPS.md`：结清 `chapter_analysis` 面板「构建失败」的旧记录
  ——真相是该 key 不存在（面板登记为 `chapters`），面板本身正常，是截图脚本用错了 key。

## v3.0.0 (2026-09-17)

**本次发布的定位**：v3「面板化 · 多 API · 去重」主线的首个正式版本。
条目范围**仅覆盖 v3 主线新增内容**——巨石拆分、安全修复、CI 合并等已在 v2.16.0 条目内记录，
此处不重复（那些提交虽在 `v2.16.0..v3.0.0` 区间内，但 `v2.16.0` 标签创建于 2026-07-03，
条目后来补记了 9 月的工作）。

### 新增

**面板框架与事件总线（P4a / P4b）**
- 新增 `app/panels/`：`base`（面板契约）· `registry`（注册表）· `legacy`（v2 面板迁移适配器）·
  `host`（容器与生命周期）· `ui_kit`（统一视觉组件库）。
- 新增 `app/events/`：线程感知事件总线（9 个主题 + 通配订阅），事件**只在写盘成功后**广播。
- 12 个 v2 功能面板一次性迁移到新框架，**且新增面板从"改 12 处"缩减为"注册表加 1 行"**：
  `toolkit_ui` 的 12 路 `elif` 与 `shell_ui` 的 12 个单选钮已删除，改由注册表渲染。
- 新增三个一等面板：
  - **世界线与时间线**：章节轴 / 世界线·分支 / 人物轨迹 / 跨代编年史四视图；
  - **角色传记**：结构化传记（分段 / 故事线 / 来源 / 模型 / token 归因）+ 导出；
  - **世代传承**：代际树、继承计划、未解伏笔继承报告。

**多 API 底座（P2 / P3）**
- 新增 `app/providers/`：Provider 注册表 + 适配器（`openai_compat` / `anthropic` / `ollama`）+
  `pricing`（分档价目表）· `balance`（余额查询）· `reasoning`（推理模型适配）。
- 新增 `app/usage_tracker.py` · `app/token_estimator.py` · `app/async_runner.py` · `app/usage_ui.py`：
  token 归因与持久化、成本估算（汉字 ×1.6 + 非汉字 ÷4，带 `estimated` 标记）、用量面板。
- 新增多套 API Profile 配置（`app/ai_settings_ui.py`），支持按 provider 独立保存密钥与地址。

**数据与存储**
- 新增 `app/timeline_store.py`：时间线**统一存储**，读取按文件指纹缓存、`os.scandir` 枚举、
  `snapshot()` 一次取数返回四视图。实测（1094 章 / 300 角色）：刷新 48 → **14** 次读盘、68 → **22.6** ms。
- 新增 `app/lineage.py`：世代传承与**子代只读父代**护栏（`guard_child_path` 为唯一强制点）。
- 新增 `app/novel_store.py` · `app/storage.py` · `app/biography.py` · `app/character_system.py` ·
  `app/live_data.py` · `app/format_converter.py` · `app/dialogs.py`。

**分支子项目**
- `timelines/branch_%03d/` 此前"只写不读"：现在分支进**代际树**、可**双击作为作品打开**，
  并补齐 `meta.json` 的 `title` / `lineage`。分支与父代**属同一代**（另一条世界线），
  但 `child_scope=readonly_parent` 依然成立——写入分支内部允许、**逃逸到父代被拒**。

### 变更

**面板 UI/UX 系统化改造**
- 调色板：`text_muted` 对比度 2.68:1 → **4.54:1**；新增 `accent_text / success_text / info_text /
  error_text / warning_text` 文字变体（基色保留为填充色，避免白字按钮失效）。
- 宿主统一外壳：每个面板自动获得**面包屑 + 刷新按钮 + 状态栏 + F5 / Ctrl+F / Esc**。
- 表格统一 `Panel.Treeview`：28px 行高、斑马纹、表头点击排序、Enter 等效双击。
- 迁移面板统一 `polish_legacy` 换肤（只改外观、不动布局，有测试守 `pack_info` 不变）。
- 实测：最差文字对比度 2.68 → **4.51**；对比度违规 15/15 面板 → **0**；统一外壳 0 → **15/15**；
  表格统一样式 0/7 → **7/7**；F5 绑定 0 → **15/15**。

**样式与工程治理**
- 新增字体角色令牌 `UIStyle.FONT_ROLES` 与**棘轮测试**（`test_font_token_ratchet.py`），
  把 385 处硬编码字体的迁移从"大爆炸"改为"只减不增"。
- 全仓一次性 `ruff format`（151 文件达标），并把格式检查转为 CI **阻断项**。
- 新增数据护栏基线（`test_data_safety_baseline.py`）与面板 UI 质量门禁
  （`test_panel_ui_quality.py`，35 条）。

### 修复

- **面板重复渲染**：`refresh()` 重建外壳前未销毁旧子控件，导致打开/切换小说或按 F5 时
  面包屑与内容叠成两份 → 现先 `destroy` 再重建（顺带自愈半成品外壳）。
- **KPI 卡片永远显示占位符**：数值 Label 靠 `cget("font")` 比对定位，而它返回 Tcl 字体名，
  与元组永不相等 → 改为由 `kpi_row` 直接交出数值 Label。
- **迁移面板切走再切回"掉皮"**：v2 的 `on_show()` 会重建内容而润色只跑一次 →
  现于 `on_show` 后为迁移面板重跑 `polish_legacy`。
- **大片米色控件**：`tk.Listbox` / `tk.Scrollbar` 未配色、v2 的 ttk 控件未指定 style
  （退回 clam 默认浅色）→ 统一映射到深色风格；Combobox 弹出列表经 option 数据库着色。
- **面板模块导入失败静默**：windowed EXE 无控制台，失败此前完全不可见 →
  记入 `registry.LOAD_FAILURES` 并写入磁盘诊断日志，可事后核对。
- 修复 `ttk.Combobox` 被 `tk.Entry` 分支截胡（继承链 `Combobox → ttk.Entry → tk.Entry`）导致换肤不生效。
- 修复 `websearch_panel` / `story_flow_panel` 读取不存在的颜色键 `C['input_bg']`（点了没反应）。

### 安全

- 面板注册诊断**不得**从分发层读取原生面板清单（既有守卫拦截），失败清单由注册表自己维护。
- 角色数据三道防线：损坏拒绝覆盖（`force=True` 也先留档）、禁止空集覆盖、锁内读-改-写。
- 传记面板**无任何删除角色入口**（源码级测试守护）；`apply_age_progression` / `apply_death_status`
  绝不删除角色（死亡转 `status=deceased`）。

### 已知限制

- **P5 样式收敛未清零**：`app/` 下仍有 385 处硬编码字体元组待角色化替换（棘轮已就位，可增量推进）；
  `dialogs.py` 抽取与面板"独立窗口"尚未落地。
- `chapter_analysis` 面板在离屏自动化环境中构建失败，需在真实应用内验证。
- Android 版沿用 v4.0.1 构建，本次未重新打包。

### 工程

- 测试规模：**2250 收集**；本次发布前回归 456（面板/UI）+ 162（基础/约束）全绿，
  `ruff check` 全绿、`ruff format` 全部达标。
- 新增 `tests/test_version_consistency.py`：断言 `pyproject.toml` / `app.__version__` /
  `_FALLBACK_VERSION` / README 版本信息相互一致。
- 文档：README 重写为单一权威中文主文档，新增英文 `README_EN.md`，`docs/README.md` 索引更新。

## v2.16.0 (2026-07-03 首发；发布附件于 2026-09-15 重建)

### 架构重构
- **拆分 `novel_app.py` 巨石**：8394 行单类 → **130 行薄编排层** + 12 个功能域 Mixin
  （shell_ui / lifecycle_ui / generation_ui / character_ui / outline_ui / chapter_ui /
  editor_ui / reader_ui / timeline_ui / toolkit_ui / persistence_ui / note_ui）。
  方法体按 AST span 逐字节复制：139 个迁移方法中 137 个字节完全一致，
  类属性集合 186→186 不变。
- **抽取可测纯函数**：新增 `app/parsing.py`（`parse_json_response` / `parse_exp_json`）
  及其 18 个单元测试；`generation_ui` 改为薄委托调用。

### 修复
- 10 处错误弹窗静默失效：`except ... as e` 的 `e` 在 except 块结束即被删除（PEP 3110），
  而 `lambda` 由 `after()` 延迟执行 → NameError。改为默认参数绑定。
- 分支小说生成功能整体失效（嵌套函数遮蔽 `context_text` → UnboundLocalError）。
- 「关于」对话框版本号硬编码为 `v2.0`，与 `app.__version__` 不一致。
- 名场面选景：精心编写的 8 条选景标准（`system`，18 行）从未被使用，
  实际传入的是硬编码的一行简化版 → 已改为使用完整标准。
- 插图提示词文件被同名重复写入，后一次覆盖前一次并**丢失角色描述**。
- 12 个类型测试为恒真断言（`assert len(<测试内自造列表>) > 0`，与产品代码无关），
  且测试构造 `NovelAgent` 时第二参数误传 `Path`（应为 memory 对象）。
  已改写为参数化测试，验证类型字符串真正进入 `AIClient.chat` 的提示词。
- `ai_client` 流式解析的异常分支引用了未定义的 `logger`（该模块用 `_diag_logger`）。
- PDF 依赖错配：代码 `import PyPDF2`，而 `pyproject.toml` 声明的是 `pypdf`。

### 工程治理
- **Git 历史瘦身**：`.git` 830 MB → 12.2 MB（`filter-repo --strip-blobs-bigger-than 500K`），
  229 个提交 / 24 个标签全部保留。
- CI 合并为单一 `ci.yml`；删除与之重叠且必然失败的 `build.yml` / `ci-cd.yml`。
- 修复 `pip install -e ".[dev]"` 失败：`pyproject.toml` 缺 `[build-system]` 与包发现配置，
  flat-layout 下因「Multiple top-level packages discovered」拒绝构建，
  并被 CI 的 `2>/dev/null || <精简安装>` 静默掩盖。
- 清空 3485 项 lint 违规（含 13 处 F821 未定义名称、34 处 F841、94 处 F401）。
- 死代码清理：5 个被主类完全覆盖的 Mixin、`plugin_system` / `ai_drawing` / `collaboration`。
- 全量测试 **1138 passed**。

## v2.15.0 (2026-06-25)

### 新增
- **写作技能系统**：从已完成章节中提取写作模式，形成可复用的写作技能。
- **Token 统计**：按模型与调用维度统计 Token 消耗。

### 修复
- 角色成长 JSON 解析增加 Strategy 4 回退，并补充诊断日志。
- 手机版默认模型改为 `deepseek-v4-flash`。

## v2.14.3 (2026-06-22)

### 修复
- 代码审计问题全面修复。
- 手机版全面代码审查修复。

## v2.14.2 (2026-06-22)

### 修复
- **WorldBuilder输出丢弃修复**: WorldBuilder构建的场景描写现已正确注入Writer上下文
- **finalize_chapter崩溃修复**: AI返回None时kw.split()不再崩溃
- **_parse_json_response类型修复**: Strategy5在is_list=True时正确返回list而非dict

### 代码质量
- 全面代码审查，发现并修复10+逻辑缺陷、2处资源泄漏、5处死代码

## v2.14.1 (2026-06-22)

### 修复
- **角色空壳修复**: 当_parse_json_response返回部分角色(3/5)时，回退提取逻辑现在会触发补充缺失角色
- 新增正则模式匹配，从截断JSON中提取角色名创建基础角色模板

## v2.14.0 (2026-06-21)

### 修复
- **致命BUG: ContextOptimizer静默丢弃全部上下文**: _build_context传递{"内容":...}但optimize()遍历COMPRESSION_RATIOS键不匹配，导致所有上下文被返回为空字符串。Writer/Reviewer/所有Agent之前收到空上下文
- **max_tokens不足修复**: _generate_overall_outline 2000→4096，_generate_story_outlines 3000→4096
- **_generate_story_outlines降级方案动态化**: 使用concept+genre构造，不再硬编码"阴阳岛"

## v2.13.2 (2026-06-21)

> 本条目为**补记**（2026-09-17）：早年发布说明的正文因编码问题不可读，
> 此处仅依据标签提交（`0cf8c54`）与发布附件说明复原**可核实**的内容。

### 修复
- 对话框尺寸与字体优化：窗口加宽至 480px、字号缩至 9pt，长文字自动换行，避免按钮被遮挡。

### 变更
- 以 `--windowed` 模式重新构建（无终端窗口）。

## v2.13.0 (2026-06-21)

### 修复
- **上下文连贯性致命Bug**: glob模式只匹配1个文件而非最近3章 → 改为遍历全部章节文件取最近3章
- **故事大纲AI返回空**: 增加重试和更好的错误处理
- **角色生成增强**: Strategy 5回退从截断JSON提取角色名

### 改动
- EXE从console模式改为windowed模式（无终端窗口）
- PlotDesigner日志消息修正

## v2.12.3 (2026-06-21)

### 新增
- **API设置中心**: 独立设置页面，支持直连AI API / 桌面版后端两种模式
- API端点URL、密钥、模型名称配置
- 一键测试连接，设置自动保存
- 未配置API时智能引导

## v2.12.2 (2026-06-21)

### 修复
- **APK白屏 → 纯HTML重构**: Expo Web的React Native bundle在Android WebView中无法渲染，用纯HTML/CSS/JS重建移动端
- APK大小从7.64MB降至2.4MB

## v2.12.1 (2026-06-21)

> 本条目为**补记**（2026-09-17）：该版本为 **Android APK** 发布，发布说明正文因编码问题
> 仅部分可读；以下只保留能确认的部分（v2.12.2 随即改用纯 HTML 重构，见下条）。

### 修复
- **APK 资源丢失**：aapt 默认忽略以下划线开头的目录，`_expo` 目录连同其中的 JS bundle
  一起被排除在打包结果之外。

### 变更
- Web 资源改放到 `expo_assets`，并保留 `index.html` 入口。
- APK 体积约 7.64MB（其中 JS bundle 约 6.3MB）。

## v2.11.0 (2026-06-19)

### 新增功能
- **世界线/时间线分支系统**: 支持多分支世界线独立创作
  - 决策点每章自动检测，主线完结后生成分支
  - 分支线拥有完整系统（MemoryManager + CharacterSystem）
  - 分支世界线独立创作（独立大纲/角色/摘要）
  - 世界线面板直接浏览决策点
- **Hello-Agents架构升级 v3.0**: 5Agent协作流程
  - PlotDesigner → WorldBuilder → Writer → Reviewer → Editor
  - 智能上下文分配（根据写作阶段动态分配token）
  - 多轮迭代修订，质量阈值自动判定
- **AI封面生成器**: 自动生成封面提示词和HTML预览
- **故事连贯性重构**: 
  - 完结收束逻辑（最后N章自动提示收尾）
  - 续写功能（基于已有章节延续创作）
  - 上下文注入前3章完整内容
- **大纲系统完善**: 
  - 整体大纲和故事大纲注入所有生成流程（自动创作/全屏写作/手动生成/重新创作/续写）
  - 大纲待规划时动态生成后续章节大纲
- **GitHub CI/CD自动化**: 自动测试+构建流水线

### 修复
- 修复8处潜在None崩溃点
- 章节标题混乱+内容截断修复
- 角色从memory同步到characters目录
- 禁止Markdown格式+上章结尾注入上下文
- APK Android16兼容配置（3轮迭代）
- 新建小说面板放大+章节数显示修复
- 双标题显示修复
- 分段续写重复第一段内容修复
- 分支生成使用正确选中项

### 优化
- 代码健康检查通过
- APK Gradle缓存清理

---

## v2.10.0 (2026-06-18)

### 新增功能
- **首次生成章数选项**: 新建小说时可指定先生成N章体验
- **章节回顾(F12)**: 一键查看最近章节摘要
- **角色成长日志**: 面板显示每个角色的属性变化/物品得失/技能领悟
- **角色成长检测**: 每章自动检测所有角色（主角/配角/反派）的成长变化
- **关系变化追踪**: 盟友/敌人关系自动记录
- **技能领悟**: 配角也能学新技能

### 修复
- 修复倒计时递归导致程序崩溃
- 修复分段续写重复第一段内容
- 修复130章仅10个摘要文件
- 修复名场面检测垃圾场景过多
- 修复角色面板不更新
- 修复章节标题丢失
- 修复AI调用超时
- 修复角色文件更新后面板不刷新

---

## v2.9.2 (2026-06-13)

### 新增
- 新建小说支持用户输入想法
- 每章字数默认改为10000字
- 可选字数增加到20000字

### 修复
- 修复新建小说对话框排版问题
- 优化大量章节生成的稳定性

### 新增功能
- **小说模板系统**: 5种快速模板（穿越异世/重生归来/系统流/都市异能/修仙问道）
- **智能内容插入**: AI润色使上下文衔接更自然，不再生硬
- **文档导入分析**: 支持TXT/DOCX/MD导入，AI分析给出创作建议
- **风格优化**: 一键优化章节文学性和可读性
- **多类型大纲**: 整体大纲/章节大纲/故事大纲三种类型
- **角色故事线**: 为每个角色添加独立故事线
- **断点续写**: 自动跳过已完成章节，从未完成处继续
- **章节导航**: 上一章/下一章快速切换，自动保存
- **UI设计系统**: 全新深色主题，更舒适的创作环境

### Bug修复
- 修复重复点击自动创作按钮导致重复任务
- 修复'index_file'属性缺失错误
- 修复自动创作失败后停止不继续
- 修复角色只显示1个的问题
- 修复新建小说面板重复UI元素

### 优化
- 智能体流程重新分组（基础设置/章节创作/导入分析）
- 防重复点击保护
- 代码质量全面提升（30+处print转logger）

---

## v2.7.0 (2026-06-09)

> 本条目为**补记**（2026-09-17）：该版本早于 CHANGELOG 建档，原发布说明正文因编码问题
> 仅部分可读；此处只保留能从残留文本与提交 `788ab9c` 确认的内容。

### 新增
- **AI 工程化升级**：`AIClient v2.0`、`PromptManager`（提示词管理）、
  `AgentOrchestrator`（智能体编排）、`ContextOptimizer`（上下文优化）。

### 修复
- 多项缺陷修复（细节不可考，未作推测）。

## v2.5.0 (2026-06-03)

### 新增功能
- **小说类型扩展**: 从5种扩展到15种小说类型
  - 基础类型: 科幻、悬疑推理、言情、奇幻、都市
  - 新增类型: 历史、武侠、仙侠、恐怖、军事、游戏、体育、穿越、系统流、末日
- **通用生成器架构**: 创建 GenericNovelGenerator 基类，新增类型只需几行代码
- **插件系统完善**: 支持从URL/ZIP/本地目录安装插件，支持GitHub仓库直接安装
- **书签导入/导出**: 阅读管理器支持书签的导入和导出功能

### Bug修复
- 修复新建小说后笔记系统不工作的bug
- 修复打开小说后笔记系统不更新的bug
- 修复图片预览会清空编辑区内容的bug
- 清理未使用的代码导入

### 优化
- 后端服务添加Dockerfile (ai-service + novel-service)
- 优化代码结构，移除冗余导入
- 全面测试15种小说类型生成器，全部通过

### 技术改进
- 所有15种生成器支持独立的元数据、大纲、章节、人物、风格分析
- 工厂模式支持动态创建任意类型的生成器
- API路由同步更新支持所有新类型

---

## v2.4.0 (2026-05-30)

### 新增功能
- 云端存储同步功能 (WebDAV/百度网盘/夸克/迅雷/阿里云盘)
- 基于AutoGen的多智能体协作 (Writer/Reviewer/Editor)
- 基于Supermemory的RAG上下文记忆系统
- 全面优化创作工具 (22类160+元素、18类80+模板、18类150+关键词)

---

## v2.3.0 (2026-05-28)

### 新增功能
- 角色成长系统 (属性/等级/武器/技能/成就)
- 格式转换 (TXT/HTML/MD/EPUB/PDF/DOCX)
- 章节文件浏览 + 智能推荐

---

## v2.2.0 (2026-05-25)

### 新增功能
- 联网搜索热点改编功能
- 故事流推演 (正向/反向/插值/分支)
- 风格转换 (10种风格模板)
- 情景对话推演

---

## v2.1.0 (2026-05-22)

### 新增功能
- 全屏沉浸式写作模式
- Markdown编辑支持
- 笔记系统 (文档/项目/便笺)
- 创作工具集 (元素库/桥段库/描写库)

---

## v2.0.0 (2026-05-20)

### 重大更新
- 桌面版GUI重构 (tkinter)
- AI API集成 (Ollama/OpenAI/DeepSeek/Claude)
- 长上下文记忆系统
- 智能体机制
- 阅读管理器

---

## v1.0.0 (2026-05-15)

### 初始版本
- 基础小说生成功能
- Docker部署支持
- Web前端界面
