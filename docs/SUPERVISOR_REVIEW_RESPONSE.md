# 对上位评审意见的逐条回应（2026-12-05 初版，2026-12-15 更新，2026-12-16 收尾）

> 针对《上司的意见.txt》的 8 条判断、5 项最小验证、5 条约定、1 项结构风险，
> 逐条给出**当前事实 + 证据 + 本轮动作 + 遗留**。
> 每条都能用文末的命令复现，不接受"我们觉得没问题"这种答复。

## 一句话结论

意见里**最要紧的两条**（CI 长期失败、打包后功能静默缺失）已经修掉并有自动化守住；
**测试体系**比意见估计的强（覆盖率 CI 口径 100%，240+ 测试文件）；**架构收敛的"守门"**
已补上分层守卫，并且 **2026-12-15 把面板侧历史直连 7 处全部清零**（基线文件 0 条）——
此后任何新的跨层依赖都会让 `preflight` 与 CI 直接变红。第六节列的收敛项
**2026-12-16 已全部做完**：分支创建收进应用层用例并强制"必须基于历史检查点"
（`app/application/create_branch.py` + `tests/test_create_branch.py`）、插件与 MCP 共用
一套扩展注册表（`app/extension_registry.py`）、面板包搬迁到 `app/ui/panels` 且保留
**同一模块对象**的兼容层（`app/panels/__init__.py`）。下表与第六节均按实际落点更新。

---

## 一、8 条判断的逐条核实

| # | 意见 | 核实结果 | 证据 | 本轮动作 |
|---|---|---|---|---|
| 1 | 功能复杂度远高于工程护栏，易多模块回归 | **成立**，但已有护栏 | 131 个内部模块 / 384 条依赖边 / **hard 循环 0**（latent 2）；`preflight` 每次提交跑 ruff + 依赖环 + 分层 + 文档同步 | 新增**分层守卫**（见下） |
| 2 | 测试体系与质量门禁可能不足 | **不成立**（且此前确实红过） | 239 个测试文件 + 后端 8 个；`16926` 语句 / **0 未覆盖**（CI 口径）；门禁阈值 97.0 阻断 | CI 自 11-21 起连红 13 天已修复；**打包冒烟进 CI** |
| 3 | 桌面端兼容性风险（PyInstaller/Tk/打包/权限） | **成立** | `_ImportStub` 降级会让缺依赖**不报错只丢功能** | 新增 `build-exe` 作业：真实打包 + 清单核对 + 启动冒烟，纳入 CI Status |
| 4 | 多 AI 服务适配是持续维护重点 | **成立，已按适配器隔离** | 13 家 provider；每家一个 spec + 纯解析函数；`tests/test_providers_direct.py` 等直接测适配器 | 本轮无改动（已有专测） |
| 5 | 功能数量与稳定性未形成清晰边界 | **部分成立** | 20 面板 / 5 分组；`docs/BACKLOG_REGISTER.md` 按"错了会怎样"排序 | 在本文第六节给出收敛优先级 |
| 6 | 社区反馈与维护基础弱（0 Issue / 0 Discussion） | **成立** | `.github/ISSUE_TEMPLATE/` 原有模板**不索取日志** | 重写 `bug_report.md`：要版本/环境/诊断日志/崩溃报告，并给出取用路径 |
| 7 | 最优先：补一套最小自动化验证 | **5 项中 4 项早已存在，1 项缺** | 见下表 | 补上缺的那 1 项（打包冒烟进 CI） |
| 8 | 依赖图里 storage/dialogs/async_runner 被大量依赖 | **成立** | `storage` 34 次、`dialogs` 30 次、`async_runner` 27 次、`ui_style` 20 次 | 见第五节：把它们当稳定边界，不在此轮重构 |

### 第七条的 5 项，逐项对照

| 要求 | 现状 | 证据 |
|---|---|---|
| 小说主流程端到端：创建→大纲→写作→保存→重启恢复 | **已有** | `tests/test_e2e_novel_lifecycle.py::TestFullLifecycle::test_create_outline_write_save_restart`，另含 6 条失败模式（空正文、缺目录、非法章号、生成失败不破坏已有章节） |
| Agent 与世界线状态一致性 | **已有** | `tests/test_domain_lineage_rules.py`、`test_lineage_guards.py`、`test_agent_orchestrator_full.py`、`scripts/check_data_consistency.py` + `test_data_consistency_checker.py` |
| FastAPI 接口与数据库迁移 | **接口有；迁移不适用** | `tests/test_service_apps.py`（两个服务的入口/中间件/健康检查）；`backend/` **无数据库**（无 sqlalchemy/sqlite/alembic），状态在文件与内存 ⇒ 迁移风险落在桌面端的配置 schema（`app/config.py` 的 `_normalize_profiles` + `PROFILES_SCHEMA_VERSION`，已有迁移测试） |
| Windows PyInstaller 打包后的启动与基本操作 | **此前只有本地脚本，未进 CI** | `scripts/smoke_exe.py`（10 项：标题/双进程/20 面板/5 分组/0 导入失败/退出码 0）→ **本轮加 `build-exe` 作业，每次 PR 与 main 都跑** |
| 结构化日志与崩溃报告 | **已有** | `app/diagnostic_logger.py`（12 类事件 + 章节耗时归因）、`app/crash_reporter.py`（`crashes/*.json`）、界面「导出日志」 |

---

## 二、本轮实际新增的四件事

### 1. 分层守卫（把"单向依赖"从文档变成检查）

`scripts/check_layering.py` + `scripts/layering_baseline.txt` + `tests/test_layering_guard.py`（15 条）+ `preflight` 一步。

| 规则 | 现状 |
|---|---|
| `domain` / `ports` 不得依赖 面板·适配器·Provider·应用层·tkinter | **0 违规** |
| `application` 不得依赖 面板·tkinter | **0 违规** |
| `panels`（现 `app/ui/panels`，兼容层 `app/panels` 同查）不得直连 AI / 存储 / 领域实现 | **0 违规**（2026-12-05 存量 8 处 → 12-15 全部清零） |

为什么要基线而不是一次清零：意见也主张"渐进式迁移"。2026-12-05 先建基线再按
"错了会怎样"逐条清，2026-12-15 **全部清空**：

| 日期 | 原违规 | 现在去哪了 |
|---|---|---|
| 12-05 | `rework_panel.py::app.ai_client` | 面板只接受宿主注入的 AI 客户端，不再自己 `AIClient(AppConfig())` |
| 12-15 | `timeline_panel.py::app.memory_manager` / `app.storage` | `app/application/timeline_events.py`：`append_extracted_events` / `known_characters` |
| 12-15 | `lineage_panel.py::app.novel_store` / `app.storage` | `app/application/lineage_meta.py`：`write_lineage_record` / `parent_candidates`（统一走 `NovelStore.update_meta`，删掉走不到的读-改-写兜底） |
| 12-15 | `layout.py::app.storage` | `app/application/layout_store.py::save_layout`（建目录 + 原子写 + 失败收敛成 `False`） |
| 12-15 | `biography_panel.py::app.storage` | `app/biography.py`：`biography_paths` / `save_biography` / `save_biography_text` / `append_story_arcs` / `load_character_profiles`（与既有 `load_biography_json` 同一处） |

基线**不含行号**，代码移动不会误报；现在 `scripts/layering_baseline.txt` 只剩历史注释
（当前存量 **0 条**，`tests/test_layering_guard.py` 用一条用例钉住"基线必须保持为空"）——
任何**新的**跨层依赖都会直接让 `check_layering.py` / `preflight` / CI 变红。
6 个被依赖最多的模块（`storage` / `dialogs` / `async_runner` / `ui_style` /
`panels.registry` / `events`）已在 `docs/ARCHITECTURE_BOUNDARY.md` 标成**稳定边界**
（新增功能只走公开函数，不在此轮做接口注入式重构）。

### 2. 打包冒烟进 CI（`build-exe` 作业）

`windows-latest` 上真实执行：装全依赖 → `pyinstaller novel_app.spec` →
`check_bundle.py` 核对 `Analysis-00.toc` → `smoke_exe.py` 启动数面板 → 失败时上传日志。
已纳入 `CI Status` 判定（**打包坏了 CI 就红**，而不是像以前只在 tag 上才发现）。

### 3. 反馈模板能收到可复现信息

`bug_report.md` 新增「诊断信息」段：应用内「导出日志」入口、
`%USERPROFILE%\.ai_novel_writer\diagnostic_logs\`、崩溃报告 `crashes\crash-*.json`，
并提示"别把 API Key 贴进 Issue"。这直接回应第 6 条。

### 4. 本文（逐条回应 + 复现命令）

---

## 三、与建议目录结构的偏差（有意的）

建议：

```text
app/{application,domain,ports,adapters,ui/panels,events,compatibility}
```

现状：

```text
app/{application,domain,ports,adapters,ui/panels,events,providers}  + 67 个顶层模块
```

| 偏差 | 现状 | 理由 |
|---|---|---|
| ~~无 `app/ui/panels`~~ | **2026-12-16 已补**：面板在 `app/ui/panels/`，旧路径 `app/panels/` 只剩一层兼容转发 | 此前记的理由是"改名影响 20 面板 + 30 多个测试引用，收益只是命名更准"；本轮**先做兼容层再搬**，改名成本被压成"机械替换 + 一条守卫测试"。**意见本身也说"旧模块暂时通过兼容入口调用"** ⇒ 兼容层正是那个兼容入口，新旧路径拿到的是**同一个模块对象** |
| 无 `app/compatibility` | 兼容靠"模块内再导出"（如 `panels/biography_panel` 转出 `app.biography` 的符号） | 现在只有零星几处，做一个空目录反而像"预留垃圾场"；等真正需要双路径时再建 |
| `providers/` 独立于 `adapters/` | 13 家模型适配在 `app/providers/` | `providers` 是**协议适配**（把统一 `ChatRequest` 翻译成各家请求体），与"存储/文件适配器"职责不同；拆开更清楚，也已用注册表收敛（新增一家只改注册表一处） |
| `backend/` 保持可选服务 | 未与桌面端共享业务实现 | 与意见一致：`backend/` 只做 HTTP 包装，不复刻领域规则 |

---

## 四、诚实说明：哪些说法我无法证实

- 意见提到"104 个内部模块 / 337 条依赖边 / 3 个延迟循环"，当前实测是
  **131 / 384 / 2（hard=0）** —— 说明那次统计来自更早的快照。数字不是我改的，
  是模块增加后的自然结果。
- "17 Star / 1 Fork / 0 Issue" 属实，但这属于**受众规模**问题，不是工程质量问题；
  能改的是"让外部反馈进来更省事"（第 6 条，已做）。

---

## 五、结构性风险的处理方式（第 8 条）

被依赖最多的 6 个模块：`storage(34)`、`dialogs(30)`、`async_runner(27)`、
`ui_style(20)`、`ui.panels`（原 `panels`，14）、`events(12)`。

**不做**：把它们抽成接口再注入一遍 —— 这会让 30+ 处调用点同时改动，风险高于收益。

**做**：
- 在 `docs/ARCHITECTURE_BOUNDARY.md` 里把这 6 个标成**稳定边界**，
  新增业务**不得**再直接依赖它们的内部实现（只能走已有公开函数）；
- 分层守卫已经在拦"新增跨层依赖"，这是可执行的那一半。

---

## 六、建议的收敛顺序（按"错了会怎样"排）

1. **继续守住已绿的 CI**：`build-exe` 第一次跑通后观察 2-3 次，确认不是偶发；
2. ~~清分层基线~~ ✅ **2026-12-15 全部清空（8 → 0）**：
   - 12-05 清 `rework_panel → ai_client`；
   - 12-15 清 `timeline_panel → memory_manager / storage`（→ `application/timeline_events`）、
     `lineage_panel → novel_store / storage`（→ `application/lineage_meta`）、
     `layout → storage`（→ `application/layout_store`）、
     `biography_panel → storage`（→ `app/biography` 读写函数）；
   - 基线文件当前 0 条，守卫反转成"只要出现任何跨层依赖就失败"；
3. ~~**世界线领域模型**~~ ✅ **2026-12-16 完成**：
   `domain/lineage.py` 已独立，但"分支创建必须基于历史检查点"原先靠 `guard_child_path`
   一处强制、且创建逻辑长在面板里（自拼 `meta.json` / 自己数分支号 / 自己抄素材）。
   现在：
   - 整体收进 `app/application/create_branch.py`：`create_branch(parent_dir, decision_point,
     n_chapters) -> BranchPlan` 负责**校验检查点 → 分配分支号 → 建目录 → 写 meta → 拷素材**；
     面板 `timeline_ui._create_branch_novel` 只剩"调用例 + 起线程生成大纲"；
   - 校验变成**五条可测的拒绝条件**（缺父代 / 章号非整数 / <1 / 父代无章节 / 超出最后一章），
     且**在建目录之前**就抛 `ValueError`，不留半成品目录；
   - 分支号取 `timelines/branch_*` 的**最大后缀 + 1**（删掉中间分支不复用编号）；
   - 领域层补 `build_branch_record` / `last_chapter_number` 纯函数（只用标准库，
     由 `tests/test_architecture_layers.py` 的分层规则守着）；
   - `tests/test_create_branch.py` 41 条：检查点守卫、分支号分配、meta 原子写、
     端到端可发现性（放进 `timelines/` 后能被 `ListBranches` 与 `BuildGenerationTree` 看到）。
4. ~~**插件与 MCP 的扩展接口**~~ ✅ **2026-12-16 统一**：
   - 新增 `app/extension_registry.py`：`ExtensionRegistry[T]`（登记/反登记/启停/名单）、
     `JsonStateFile`（容错读 + 原子写）、`sanitize_extension_name`（结构判据）、
     `ExtensionItem` 协议；
   - `PluginManager` / `MCPManager` 都改为**委托**同一套实现，各自公开属性语义不变
     （`PluginManager.plugins` 与注册表**共享同一个 dict**，老测试仍能直接改它）；
   - 顺手修掉 3 处**真实漂移**：插件状态此前是裸 `open()` 写（断电丢配置）→ 原子写；
     MCP 名字此前放行 `a..b`（路径穿越）→ 与插件同一套结构判据；
     两边各写一遍的"条目过滤 + 落盘" → 收敛到一处；
   - `tests/test_extension_registry.py` 36 条，含"必须用共享注册表、不许再手写 `.tmp` +
     `json.dump`"的源码守卫。
5. ~~目录搬迁（`app/panels → app/ui/panels`）~~ ✅ **2026-12-16 完成，且先做了兼容层**：
   - 27 个模块整体 `git mv` 到 `app/ui/panels/`；`app/panels/__init__.py` 只做转发 ——
     把 `sys.modules['app.panels']` 指向 `app.ui.panels` 本体、并把全部子模块登记为别名，
     于是新旧路径拿到**同一个模块对象**（`isinstance` 不判假，注册表也不会因"同一个 key
     两个类"抛错）；
   - 全仓 68 个文件的字面量改到新路径（`novel_app` / 面板 / 脚本 / 测试 / spec /
     覆盖率 omit）；分层规则**新旧两条路径都查**，防止实现搬回旧目录；
   - `tests/test_panel_package_move.py` 14 条钉住"新目录是真实实现、旧目录只剩 `__init__.py`、
     兼容层里没有类也没有相对再导出、全仓不再有旧字面量"。

---

## 七、如何复现本文的每一条

```bash
# 依赖图统计（131 模块 / 384 边 / 0 hard 循环）
python scripts/module_graph.py

# 分层守卫（无参数 = 用基线）
python scripts/check_layering.py

# 全量预检（ruff + 格式 + 依赖环 + 分层 + 文档同步）
python scripts/preflight.py

# CI 口径全量测试 + 覆盖率
pytest tests/ backend/tests/ -k "not Tk" --cov=app --cov-report=term-missing

# 端到端主流程
pytest tests/test_e2e_novel_lifecycle.py -q

# 打包 + 冒烟（与 CI 的 build-exe 作业同一条命令）
cd installer && pyinstaller novel_app.spec --noconfirm && cd ..
python scripts/check_bundle.py "installer/build/novel_app/Analysis-00.toc"
python scripts/smoke_exe.py --exe "installer/dist/AI_NovelWriter.exe"
```
