# 超大文件拆分方案与回滚点

> 对象：`app/generation_ui.py`（2362 行）、`app/lifecycle_ui.py`（2054 行）、`app/novel_agent.py`（1755 行）
> 状态：**方案稿（尚未动一行生产代码）**　编制日期：2026-12-25
> 基线锚点：`ceca3a1`（`feat/full-optimization` 分支 tip，已推远端，与 `origin/feat/full-optimization` 一致）

---

## 0. 基线（所有行号 / 数量以此为准）

| 指标 | 基线值 |
|---|---|
| 锚点提交 | `ceca3a1c2a28b24696cd74e9ac894620ff6adeb5`（`main` 仍在 `aba9580`） |
| `app/generation_ui.py` | 2362 行；`GenerationMixin` L57-2362，23 个方法；模块级 `coerce_chapter_no` L30-54、`_diag = get_logger()` L27 |
| `app/lifecycle_ui.py` | 2054 行；`NovelLifecycleMixin` L25-2054，15 个方法；无模块级单例 |
| `app/novel_agent.py` | 1755 行；`NovelAgent` L335-1755（57 个方法）；`MessageRole` L172-179、`AgentMessage` L182-199、`Tool` L256-287、`ToolRegistry` L290-332；模块函数 `_diag_logger` L83-96、`_looks_like_chain_of_thought` L154-166、`_plugin_tool_identifier` L208-228、`_safe_tool_error` L231-253 |
| 用例 | `pytest tests backend/tests --collect-only` = **9517**；全量实测 **9514 passed / 3 skipped / 0 failed** |
| 覆盖率口径 | `pyproject.toml:173-174` 的 `omit` **含** `lifecycle_ui.py`、`generation_ui.py`；**不含** `novel_agent.py`（它在 97.0 门禁内） |
| 装配 | `novel_app.py:148-176` `NovelWriterApp` 共 27 个 Mixin（27 个 Mixin 之间**无同名方法**，已核：0 重名） |
| 依赖图 | `scripts/module_graph.py` → 165 模块 / 503 边 / 2 latent 环（`ui.panels.base↔legacy↔registry`、`design_tokens↔ui_style`，写在 `tests/test_module_graph.py:63-73`） |
| EXE | `AI_NovelWriter.exe` 29,802,944 B，sha256 `89d31363d825fe5c109f78656381f654fcd202d968c40992ad10ee535e3a921b`；`smoke_exe.py` 22 面板 / 5 分组 / 0 失败 |

### 0.1 三文件的硬耦合面（改动必须同时处理的地方）

| 耦合点 | 位置 | 说明 |
|---|---|---|
| Mixin 装配 | `novel_app.py:148-176` | 新 Mixin 要 import + 加进 MRO；方法体是 `self.xxx` 调用，**位置不影响行为**，按「紧挨原 Mixin 之后」放 |
| 覆盖率 omit | `pyproject.toml:125-174`（`lifecycle_ui.py`:173、`generation_ui.py`:174） | 新 UI 模块**不加入 omit** ⇒ 语句进分母 ⇒ 97.0 门禁大概率红；`tests/test_panel_package_move.py:153` 还断言 **omit 里每条路径必须真实存在**（删旧文件必须同步删条目） |
| PyInstaller | `installer/novel_app.spec` hiddenimports（`:26 'app.novel_agent'`、`:37 'app.lifecycle_ui'`、`:38 'app.generation_ui'`） | 新增/改名模块要同步（`tests/test_layer_packaging.py` 只保证分层包被模块级 import 静态引用；`tests/test_audit_fixes_regressions.py:621`、`tests/test_bundle_manifest.py:119` 等读 spec） |
| 依赖图文档 | `docs/MODULE_DEPENDENCY_MAP.md` + `scripts/module_graph.py` 重算 | pre-commit hook（`.git/hooks/pre-commit`）在提交含 `app/*.py` 时会自动重算并 `git add`；但**新增模块/边要人工确认没有新 hard 环**，`KNOWN_LATENT_CYCLES` 是写死的集合（新增/消失都要改，见 `tests/test_module_graph.py:100-120`） |
| 分层守卫 | `scripts/check_layering.py:63-94`（`app.novel_agent` 出现在 domain/ports 的 forbidden 列表） | 新文件若放到 `app/domain`、`app/ports` 下并 import `novel_agent` 会违规；**新文件统一放 `app/` 顶层**即不触发 |
| 诊断单例登记 | `tests/test_diagnostic_isolation.py:338-342` `_KNOWN = {"app/ai_client.py": "_diag_logger", "app/generation_ui.py": "_diag", "app/novel_agent.py": "_diag"}` | 把 `_diag = get_logger()` 所在文件搬走 ⇒ 清单要改成新路径（`test_chapter_timing`、`test_novel_agent_tail` 等还直接 monkeypatch `na._diag` / `na._diag_logger` / `na.get_logger`） |
| agent 层清单 | `tests/_source_scan.py:83-91` `AGENT_LAYER_FILES`（含 `"app/novel_agent.py"`） | `agent_layer_code()` 被 `test_ending_quality.py`（8 处）使用；novel_agent 拆出新文件时要把新文件加进该元组 |
| 源码扫描型守卫 | 见 §1 清单 | 全仓 `rglob("app/**/*.py")` 的守卫会自动覆盖新文件（`test_atomic_write_guard` / `test_no_silent_swallow` / `test_safe_after` / `test_dialogs` / `test_diagnostic_isolation` 等），但**行号敏感**的登记表（`JUSTIFIED` 等）会漂；按路径硬编码的断言要改路径 |
| 测试直读源码 | **18 个文件 / 40 个函数**（generation 4/8、lifecycle 6/19、novel_agent 8/13） | 按 §2 各批次清单逐条改；见 §1 完整列表 |

---

## 1. 现状盘点（为什么切在哪儿）

### 1.1 方法自调用的连通分量（聚类结果）

**`app/generation_ui.py`（23 个方法）**

| 分量 | 行数 / 方法数 | 成员 |
|---|---|---|
| 章节生成主链 | 1633 行 / 14 | `_auto_generate`(516)、`_award_chapter_exp`(205)、`_regen_all_chapters`(180)、`_extend_novel`(151)、`_auto_detect_decisions`(133)、`_generate_overall_outline`(96)、`_generate_story_outlines`(94)、`_gen_chapter`(58)、`_build_chapter_context`(57)、`_gen_outline`(56)、`_regen_current_chapter`(53)、`_save_generated_chapter`(20)、`_parse_json_response`(8)、`_parse_exp_json`(6) |
| 风格模仿 | 319 行 / 1 | `_style_imitation`（L627-945） |
| 决策编辑 | 84 行 / 1 | `_edit_decision`（L1097-1180） |
| 审校输出 | 82 行 / 2 | `_review_chapter`(34)、`_review_context`(48) |
| 章节评审 | 64 行 / 1 | `_chapter_review`（L2147-2210） |
| 风格优化 | 39 行 / 1 | `_style_optimize`（L587-625） |
| 单独小项 | 21+24+15 | `_gen_settings`、`_gen_characters`、`_stop_generate` |

**`app/lifecycle_ui.py`（15 个方法）**

| 分量 | 行数 / 方法数 | 成员 |
|---|---|---|
| 小说生命周期 | 1190 行 / 8 | `_announce_novel_opened`(27)、`_new_novel`(520)、`_open_genre_manager`(68)、`_open_novel`(7)、`_load_novel`(149)、`_continue_novel`(58)、`_create_sequel`(170)、`_create_spinoff`(191) |
| 设置对话框 | 499 行 / 1 | `_show_settings`（L1228-1726） |
| 导入 / 分析 | 230 行 / 4 | `_import_document`(48)、`_show_import_preview`(62)、`_ai_analyze_content`(56)、`_display_analysis_result`(64) |
| 简介 | 92 行 / 2 | `_generate_synopsis`(46)、`_show_synopsis`(46) |

**`app/novel_agent.py`（`NovelAgent` 57 个方法）**

| 分量 | 行数 / 方法数 | 成员 |
|---|---|---|
| 核心（上下文/五阶段/工具） | 809 行 / 35 | `__init__`、`_build_context`、`_register_tools`、`_register_plugin_tools`、`_tool_*`、`call_tool`、`available_tools`、`*_capabilities`、`generate_chapter`、`generate_with_collaboration`、`_stage_deps`、`_writer_*`、`_reviewer_*` 等 |
| 大纲 / 风格 | 228 行 / 7 | `generate_outline`、`generate_outline_continuation`、`_generate_outline_batch`、`_plan_story_arcs`、`generate_settings`、`analyze_style`、`_parse_json_response` |
| 收尾 / 成长 | 139 行 / 3 | `finalize_chapter`(123)、`_auto_summary_enabled`、`_update_character_progression` |
| 压缩 | 26 行 / 2 | `_compress_recent_chapters`、`_compress_text` |
| 风格续写 | 96 行 / 3 | `generate_with_style`(23)、`blend_styles`(29)（另 `analyze_style` 在上表） |

### 1.2 源码扫描型守卫（按路径直读三文件源码的测试）

| 目标文件 | 文件数 / 函数数 | 具体位置（`tests/` 下） |
|---|---|---|
| `app/generation_ui.py` | 4 / 8 | `test_async_runner.py:482,488,492`；`test_chapter_atomic_write.py:165`；`test_diagnostic_isolation.py:340`；`test_prose_guards.py:331,337` |
| `app/lifecycle_ui.py` | 6 / 19 | `test_ai_settings_ui.py:332,337`；`test_chapter_atomic_write.py:208,209,217,246`；`test_full_optimization_20261224.py:292`；`test_genres.py:410,425,440,447,478,485,509`；`test_panel_events.py:305,311,316,328,359`；`test_usage_panel.py:348` |
| `app/novel_agent.py` | 8 / 13 | `test_agent_tool_loop.py:278`；`test_mcp_system.py:890,904,911,919`；`test_plugin_system.py:620`；`test_skill_library.py:660,670`；`test_token_estimator.py:163`；`test_usage_tracker.py:168`；`test_diagnostic_isolation.py:341`；`test_import_fallbacks.py`（按文件名探测） |

另有一批测试**不写字面路径**但受搬迁影响的耦合，按批次列在 §2。

---

## 2. 分批拆分方案（顺序 = 风险从低到高）

> 总原则：**一次只搬一个分量**；一次提交 = 一个批次；每批绿灯后打 tag 再推。所有新文件都放 `app/` 顶层（不碰 `app/domain`、`app/ports`，避免触发 `check_layering` 的 forbidden 列表），新 Mixin 只含「方法体逐字节平移」，**不改逻辑**。

### 批次 1（零测试改写，先拿手感）

| 子批 | 新文件 / 新类 | 搬出方法（行数） | 源文件剩余（约） |
|---|---|---|---|
| 1a | `app/generation_style_ui.py` / `GenerationStyleMixin` | `_style_imitation`(319)、`_style_optimize`(39)、`_chapter_review`(64)、`_edit_decision`(84) = 506 行 | `generation_ui.py` 2362 → ~1856 |
| 1b | `app/novel_synopsis_ui.py` / `NovelSynopsisMixin` | `_generate_synopsis`(46)、`_show_synopsis`(46)、`_import_document`(48)、`_show_import_preview`(62)、`_ai_analyze_content`(56)、`_display_analysis_result`(64) = 322 行 | `lifecycle_ui.py` 2054 → ~1732 |

**为什么最安全**：这 10 个方法**零自调用**（不调用同类其他方法，只 `self._log` / `self._check_ready` / `self._get_meta` / `dialogs` / `safe_after` 等跨 Mixin 成员）；测试里**没有任何**对它们名字的源码断言（已 grep 确认）。

**必须同步**：
- `novel_app.py`：import 两个新 Mixin；MRO 里 `GenerationStyleMixin` 紧挨 `GenerationMixin` 之后、`NovelSynopsisMixin` 紧挨 `NovelLifecycleMixin` 之后。
- `pyproject.toml` omit 加 2 条新路径（`:173` 附近）。
- `installer/novel_app.spec` hiddenimports 加 `'app.generation_style_ui'`、`'app.novel_synopsis_ui'`（它们被 `novel_app.py` 模块级 import，实际上会被静态收集；为与既有 `'app.lifecycle_ui'` 风格一致仍显式列出）。
- `python scripts/module_graph.py` 重算（模块数 165 → 167）。
- **测试改写：0**。

### 批次 2（设置对话框搬出，1 个分量 5 个测试文件改路径）

| 新文件 / 新类 | 搬出方法 | 源文件剩余（约） |
|---|---|---|
| `app/settings_dialog_ui.py` / `SettingsDialogMixin` | `_show_settings`（499 行） | `lifecycle_ui.py` ~1732 → ~1233 |

**必须同步的测试（5 文件 / 8 处）**——都是「把 `"app/lifecycle_ui.py"` 改成 `"app/settings_dialog_ui.py"`」的机械替换：
- `tests/test_ai_settings_ui.py:332,337`（`no_second_provider_list_in_settings`、`settings_delegates_ai_tab`）
- `tests/test_config_consistency.py:128`（`img_width_entry` / `img_height_entry`）
- `tests/test_multimodal_image_providers.py:447`（`img_api_key_entry`）
- `tests/test_theme_system.py:317`（`theme_combo` / `switch_theme` / `revert_theme`）
- `tests/test_full_optimization_20261224.py:280,286,292`（`img_model_combo` / `_ProbeConfig`）
- `tests/test_panel_events.py:328`（`settings_save_broadcasts_config_changed` 数 `TOPIC_CONFIG_CHANGED` 发布 1 次）→ 改扫新文件
- `tests/test_usage_panel.py:348` 不受影响（`current_novel_dir` 赋值仍在 lifecycle）；`tests/test_genres.py` 不受影响（题材在 `_new_novel`）；`tests/test_chapter_atomic_write.py:217,246` 不受影响（`write_meta` 仍在 lifecycle）。

### 批次 3（可选：续集/同人/续写搬出，收益小、测试改写重）

| 新文件 / 新类 | 搬出方法 | 源文件剩余（约） |
|---|---|---|
| `app/novel_lineage_ui.py` / `NovelLineageMixin` | `_continue_novel`(58)、`_create_sequel`(170)、`_create_spinoff`(191) = 419 行 | `lifecycle_ui.py` ~1233 → ~814 |

**为什么标「可选」**：这 3 个方法与 `_announce_novel_opened` / `_bind_usage_novel` / `atomic_write_text(sequel_concept/spinoff_concept)` 强关联，搬走后**跨文件计数型断言**（不是改路径，是要改成「两文件合计」）：
- `tests/test_chapter_atomic_write.py:208,209,217`：`_SITES` 的两条路径改到新文件；`code.count(".write_meta(") == 3` 现在分布「`_new_novel` 在 lifecycle 1 处 + 续集/同人在 lineage 2 处」⇒ 断言要改成两个文件求和。
- `tests/test_panel_events.py:305-307,359-364`：`_announce_novel_opened` 4 次、`set_event_sink` 4 次、`current_novel_dir = novel_dir` 4 处 ⇒ 跨两文件求和。
- `tests/test_usage_panel.py:348-352`：`assignments == 4` / `binds == 4` ⇒ 跨两文件求和。
- `tests/test_genres.py` 无影响（`_new_novel` 留在 lifecycle）。
- **建议**：若批次 2 后 `lifecycle_ui.py` 已降到 ~1230 行可接受，则**跳过批次 3**，把预算留给批次 5。

### 批次 4（generation 生成链外围，3 个子批）

| 子批 | 新文件 / 新类 | 搬出方法（行数） | 源文件剩余（约） |
|---|---|---|---|
| 4a | `app/generation_outline_ui.py` / `GenerationOutlineMixin` | `_gen_settings`(21)、`_gen_characters`(24)、`_gen_outline`(56)、`_generate_overall_outline`(96)、`_generate_story_outlines`(94) = 291 | — |
| 4b | `app/generation_exp_ui.py` / `GenerationExpMixin` | `_auto_detect_decisions`(133)、`_award_chapter_exp`(205)、`_parse_exp_json`(6) = 344 | — |
| 4c | `app/generation_review_ui.py` / `GenerationReviewMixin` | `_review_chapter`(34)、`_review_context`(48) = 82 | — |
| 合计 | | | `generation_ui.py` ~1856 → ~1139（保留：`_auto_generate`(516)、`_regen_all_chapters`(180)、`_extend_novel`(151)、`_gen_chapter`(58)、`_build_chapter_context`(57)、`_regen_current_chapter`(53)、`_save_generated_chapter`(20)、`_stop_generate`(15)、`_parse_json_response`(8)、`coerce_chapter_no`(25)） |

**必须同步的测试**：
- 4a：无（`test_prose_guards.py:331,337` 查 `coerce_chapter_no(` 与 `applied = 0`，两者分别在 `generation_ui.py:30` 与 `_auto_generate:1947`，都留在原文件）。
- 4b：`tests/test_parse_convergence_extended.py:30,168,174`（`_code_only(generation_ui_module)` 找 `"decisions":`）→ 改扫 `app.generation_exp_ui`；`tests/test_finalize_integrity.py:485`（`inspect.getsource(generation_ui_module.GenerationMixin._auto_detect_decisions)`）→ 改从新模块取；`tests/test_diagnostic_isolation.py:340`：`_diag` 的全部调用点（`generation_ui.py:1205-1383`）都在 `_award_chapter_exp` 里，搬走后 `generation_ui` 不再需要 `_diag = get_logger()` ⇒ `_KNOWN` 把 `"app/generation_ui.py": "_diag"` 换成 `"app/generation_exp_ui.py": "_diag"`，并在新文件里保留同样 `try/except` 包裹的 `_diag`（`test_known_call_sites_still_call_get_logger` 要求 AST 上找得到 `模块级 _diag = get_logger(...)`）。
- 4c：`tests/test_consistency_policy.py:261-269`（`inspect.getsource(generation_ui)` 断言含 `from app.application.consistency_policy import check_consistency` 且不含 `check_chapter`；该 import 在 `_review_context` 内 L566）→ 改 `inspect.getsource(generation_review_ui)`（两个断言都保留，正好钉住审校输出策略没回退）。
- 4a/4b/4c 均需往 `[tool.coverage.run] omit` 加新文件、往 `hiddenimports` 加新模块、重跑 `module_graph`。

**不动 `_auto_generate` 内部**：它是 516 行的单方法，继续拆（拆出纯函数 / 子步骤方法）是批次 4d，收益最大但风险最高——**本轮不做，单列**（需先给它补行级特征测试，见 §4 未决项）。

### 批次 5（`novel_agent.py`，风险最高，放最后）

**5a（低风险，先做）**：把「领域类型 + 小工具函数」搬到 `app/agent_types.py`：
`MessageRole`、`AgentMessage`、`Tool`、`ToolRegistry`、`_plugin_tool_identifier`、`_safe_tool_error`（合计约 160 行）；
`novel_agent.py` 顶部改为 `from .agent_types import ...` **再导出**（`app/__init__.py:99`、`app/mcp_system.py` 注释、35 个测试文件 `from app.novel_agent import NovelAgent, Tool, ToolRegistry, AgentMessage, MessageRole` 全部无需改）。
保留在 `novel_agent.py` 里不许动的：`_diag`（L74-80 的 try/except）、`_diag_logger`（L83-96）、`_COT_MARKERS`、`_SUMMARY_MAX_CHARS`、`_looks_like_chain_of_thought`（L154-166）以及 `from .domain.plot import ...`、`from .application.phase_timer import ...` 等一批 **re-export**（`test_novel_agent_tail.py`、`test_finalize_integrity.py`、`test_novel_agent_five_stage_contract.py` 直接从 `app.novel_agent` 取这些名字）。
风险点：`test_import_fallbacks.py:104-162` 用 `_exec_probe` 在**独立模块名**下重跑 `app/novel_agent.py` 探测 `logger` 兜底与 `_diag is None` —— 只要 `novel_agent.py` 仍保留自己的 `logger` 与 `_diag = None` 分支，5a 不影响它（但 `app/agent_types.py` 不要抢走 `logger` 兜底的语义）。

**5b（高风险，建议再评估）**：把 `NovelAgent` 的 57 个方法按分量切成若干 Mixin（如 `AgentToolsMixin`、`AgentOutlineMixin`、`AgentFinalizeMixin`、`AgentStyleMixin`），`class NovelAgent(AgentToolsMixin, ...)` 留在 `novel_agent.py`。
**为什么高风险**：测试在**模块全局**上打补丁，方法搬走后补丁打在新模块上才生效：
- `tests/test_novel_agent_tail.py:98,100,104,107,222,233,245,383,627`：monkeypatch `na._diag`、`na._diag_logger`、`na.get_logger`、`na.time.sleep`；
- `tests/test_chapter_timing.py:289,299`：`na._diag_logger`；
- `tests/test_novel_agent_five_stage_contract.py:676`：`mod._diag_logger`（`generate_with_collaboration` → `_emit_chapter_timing` 里读 `_diag_logger`）；
- `tests/test_novel_agent_outline.py:252`：`na._diag = MagicMock()`；`:195` `patch("app.novel_agent.writing_skill_manager")`；
- `tests/test_prose_guards.py:126-145`、`tests/test_regression_1119.py:43-47`：`SOURCE_FILES` 只列 `novel_agent.py + application/*`，要补新文件，否则**守卫静默漏扫**；
- `tests/test_usage_tracker.py:168`（找 4 个 `@task_tracker("…")` 装饰器）、`tests/test_agent_tool_loop.py:278`（`available_tools=self.available_tools` / `call_tool=self.call_tool`）、`tests/test_mcp_system.py:911,919`（`self.tools.register(` 与 `"list_mcp_tools"`）、`tests/test_token_estimator.py:163`、`tests/test_parser_convergence.py:203,209`（`inspect.getsource(novel_agent_module)`）、`tests/test_writing_presets.py:307,315,613`（源码拼接）—— 都按「实现住在哪个文件」判定；
- `tests/_source_scan.py:83-91` `AGENT_LAYER_FILES` 要加新文件；
- `novel_agent` 在**覆盖率门禁内**（不在 omit）：新 Mixin 文件若无可测逻辑会被拉进分母、门禁（97.0）风险大 ⇒ 要么给新文件写测试，要么承认它是薄封装并加入 omit（会削弱 `novel_agent` 覆盖率数字，需先实测）；
- `pyproject.toml` 注释 `:259` 记录 `novel_agent` 曾从 2866 行拆到 1351 行（另 6 个模块进 `application/`），这次是第二轮。

**结论**：批次 5 只做 **5a**，5b 留待前四批全部稳定后再评估（可能反而不值得——`novel_agent.py` 1755 行可接受）。

---

## 3. 每批的验证关卡（全绿才允许提交 / 打 tag）

```text
1) ruff  check        app tests backend scripts
2) ruff  format --check app tests backend scripts
3) python scripts/preflight.py            # 硬环 / 分层 / 依赖图文档同步（会自动重算并 git add）
4) 定向 pytest：该批次 §2 列出的全部受影响测试文件 + 4 个全局守卫
      tests/test_atomic_write_guard.py tests/test_no_silent_swallow.py
      tests/test_safe_after.py           tests/test_dialogs.py
5) 全量 pytest tests backend/tests        # 期望 9514 passed / 3 skipped / 0 failed（用例总数会随被改测试不变）
6) python scripts/module_graph.py --check && python scripts/check_layering.py
7) 打包比对（批次 1~3 至少做一次；批次 4/5 每批必做）
      cd installer && pyinstaller novel_app.spec --noconfirm
      python scripts/check_bundle.py "installer/build/novel_app/Analysis-00.toc"
      python scripts/smoke_exe.py --exe "installer/dist/AI_NovelWriter.exe"   # 22 面板 / 5 分组 / 0 失败 / 退出码 0
   EXE 体积与 sha256 与基线对比（体积应基本持平，±几百 KB 内；若骤降 ⇒ 有模块没打进去）
```

**红色即停（硬信号，出现任一条该批不得提交，直接回滚工作区到上一 tag）**：
- 全量 pytest 非 0 failed；或通过数比基线（9514）少；
- `preflight` 报 hard 环 / 新 latent 环（`KNOWN_LATENT_CYCLES` 集合变化）/ `check_layering` 新增违规；
- `scripts/check_coverage.py` 报覆盖率低于 97.0（几乎可以肯定是**新 UI 文件忘了进 omit**，或 `novel_agent` 新文件拉低口径）；
- `smoke_exe` 面板数 ≠ 22 / 导入失败 > 0 / 非 0 退出 / 标题不是 `AI 小说创作工坊 v3.4.2`；
- `tests/test_panel_package_move.py` 报 omit 里有不存在的路径（删了旧文件忘删 omit 条目）。

---

## 4. 回滚点与回滚操作

### 4.1 回滚锚点（动手前先钉死）

| 回滚点 | 指向 | 建立方式 |
|---|---|---|
| `split-base-20261225`（**总锚点**） | `ceca3a1` | `git tag -a split-base-20261225 ceca3a1 -m "拆分前基线：9517 用例 / EXE sha 89d31363"` 并 `git push origin split-base-20261225` |
| 拆分分支 | `refactor/split-big-files` | `git switch -c refactor/split-big-files split-base-20261225`（**不直推 main、不走 PR**，按既定规则：建分支 → 提交 → `git push -u origin <分支>`） |
| `split-1a-ok` / `split-1b-ok` / `split-2-ok` / `split-4a-ok` / `split-4b-ok` / `split-4c-ok` / `split-5a-ok` | 各批提交 | 每批 7 条关卡全绿后：`git tag split-1a-ok`；紧接 `GIT_TERMINAL_PROMPT=0 "/c/Program Files/Git/cmd/git.exe" push -u origin refactor/split-big-files --tags`（或逐 tag push） |

> 注：每批**一个提交**，提交信息格式 `refactor(split-1a): 风格/审校/决策 4 方法搬到 GenerationStyleMixin（gen 2362→1856）`；建议提交后立即用系统 git 推远端，让回滚点两端都在。

### 4.2 回滚命令（按场景选一条）

```bash
# A. 撤销某一批（保留历史，最安全；工作区干净时用）
GIT_TERMINAL_PROMPT=0 "/c/Program Files/Git/cmd/git.exe" revert <批次提交>

# B. 本地直接退回上一批绿灯状态（顺手清掉未提交的脏改动）
GIT_TERMINAL_PROMPT=0 "/c/Program Files/Git/cmd/git.exe" reset --hard split-1a-ok

# C. 整个拆分回炉（回到总锚点，另开分支继续原有工作）
GIT_TERMINAL_PROMPT=0 "/c/Program Files/Git/cmd/git.exe" switch -c fix/rollback split-base-20261225
#   或把 refactor 分支重置：git switch refactor/split-big-files && git reset --hard split-base-20261225

# D. 只还原被改文件（不丢其它文件）
GIT_TERMINAL_PROMPT=0 "/c/Program Files/Git/cmd/git.exe" checkout split-base-20261225 -- \
  novel_app.py pyproject.toml installer/novel_app.spec docs/MODULE_DEPENDENCY_MAP.md \
  app/generation_ui.py app/lifecycle_ui.py app/novel_agent.py \
  tests/_source_scan.py tests/test_diagnostic_isolation.py
#   新文件需手工删除（git checkout 不会删未跟踪/已提交的新文件）
```

### 4.3 「必须成组回滚」的配套清单

回滚**不能只还原源码文件**——下面这些是同一次提交里一起改的，半新半旧必红：

| 文件 | 改了为什么必须一起退 |
|---|---|
| `novel_app.py` | MRO 里的新 Mixin 若还留着，被回滚掉的模块 `ImportError` ⇒ 整个 app 起不来、几乎全量测试报 `collection error` |
| `app/<新模块>.py`（新文件） | 回滚后要删掉；否则被全仓 `rglob("app/**/*.py")` 的守卫扫到，且 `module_graph` 文档与源码不一致（`test_module_graph.py::test_doc_matches_current_source`） |
| `pyproject.toml`（omit） | 旧文件删/新文件留会造成 `omit` 指向不存在路径（`test_coverage_omit_entries_all_exist` 红）；漏条会把 UI 拉进分母 |
| `installer/novel_app.spec`（hiddenimports） | 半新半旧 ⇒ `check_bundle` 缺模块或二次打包带不存在的模块（打包脚本对不存在模块不报错，静默少功能） |
| `docs/MODULE_DEPENDENCY_MAP.md` | 生成物；手改必错。回滚后跑 `python scripts/module_graph.py` 重算（pre-commit hook 也会自动重算并 `git add`，但 `git revert` 后**必须确认文档已被重算**——hook 只在 `git diff --cached` 含 `app|backend|scripts` 的 `*.py` 时触发） |
| `tests/_source_scan.py`、`tests/test_diagnostic_isolation.py`、§2 各批列出的测试 | 路径清单与 `_KNOWN` 必须与实现文件同进同退 |
| `tests/test_<被改>.py` | 回滚测试改动的范围要**只回滚该批**，不要连带其它批的测试改写（所以每批一个提交很重要） |

### 4.4 回滚后如何确认真的回到了绿灯

```text
1) git log --oneline -1            # 应为上一批 tag 指向的提交
2) git status -sb                  # 无未跟踪的新模块文件残留（新文件要用 Python os.remove 删，或 git clean -n 看清后再 -fd）
3) python scripts/preflight.py     # 依赖图文档应与源码一致（若不一致先跑 python scripts/module_graph.py）
4) pytest tests/test_module_graph.py tests/test_architecture_layers.py tests/test_panel_package_move.py tests/test_diagnostic_isolation.py -q
5) pytest tests -q -k "not Tk" 或全量（回滚场景建议跑一次全量确认基线 9514 passed）
```

---

## 5. 预期收益与工作量

| 批次 | 新文件 | 搬出行数 | 需改测试 | 预估提交数 | 风险 |
|---|---|---|---|---|---|
| 1a | `app/generation_style_ui.py` | 506 | 0 | 1 | ★ |
| 1b | `app/novel_synopsis_ui.py` | 322 | 0 | 1 | ★ |
| 2 | `app/settings_dialog_ui.py` | 499 | 5 文件 8 处改路径 + 1 处换文件 | 1 | ★★ |
| 3（可选） | `app/novel_lineage_ui.py` | 419 | 3 文件改「跨文件合计」 | 1 | ★★★ |
| 4a | `app/generation_outline_ui.py` | 291 | 0 | 1 | ★★ |
| 4b | `app/generation_exp_ui.py` | 344 | 2 文件 + `_KNOWN` 换路径 | 1 | ★★ |
| 4c | `app/generation_review_ui.py` | 82 | 1 文件（`test_consistency_policy`） | 1 | ★★ |
| 5a | `app/agent_types.py` | ~160 | 0（全走 re-export） | 1 | ★★ |
| 5b | 若干 `agent_*` Mixin | ~? | ≥10 文件改 monkeypatch 目标 + `AGENT_LAYER_FILES` + 覆盖率口径重估 | 3~4 | ★★★★★ |

拆分后行数（约）：`generation_ui.py` 2362 → ~1139；`lifecycle_ui.py` 2054 → ~1233（做批次 3 则 ~814）；`novel_agent.py` 1755 → ~1595（5a 后）。三个「超大文件」都不再 >1200 行后，剩余最大单方法是 `_auto_generate`（516 行），那是另一项独立议题（见 §6）。

---

## 6. 不做 / 未决项（写入方案但不本轮执行）

1. **`_auto_generate` 内部再切**（516 行）：先把内嵌的提示词拼装、大纲落盘、后处理分别做成纯函数/子方法再谈搬迁——需先补行为级测试，风险独立评估。
2. **批次 3（lineage）**：`lifecycle_ui.py` 降到 ~1233 行已达标；若后续还要压到 1000 行以内再启用，代价是 3 个测试文件改成跨文件计数。
3. **批次 5b（NovelAgent 方法级 Mixin）**：只有在前四批全部绿灯并观察若干轮后，再决定是否做；先决条件是把 §2 批次 5 列出的 10+ 处模块全局 monkeypatch 改造成可注入点（例如统一走 `app.agent_runtime.diag_logger()` 而非 `novel_agent._diag_logger` 模块变量）。
4. **非本次对象**：`app/character_ui.py`（1713）、`app/memory_manager.py`（1675）、`app/writing_presets.py`（1513）、`app/shell_ui.py`（1509，`_create_widgets` 单方法 1007 行）、`app/ai_client.py`（1501）等同批候选**不在本方案范围**，若后续要做另立方案。

---

## 7. 一页速查（开工前打勾）

- [ ] `git tag -a split-base-20261225 ceca3a1 && git push origin split-base-20261225`
- [ ] `git switch -c refactor/split-big-files split-base-20261225`
- [ ] 记下基线：`9514 passed / 3 skipped`、`165 模块 / 503 边 / 2 latent`、EXE 29,802,944 B / sha256 `89d31363…`
- [ ] 开第一批（1a）：新文件 → MRO → omit → spec → `module_graph` → 7 关卡 → 提交 → tag `split-1a-ok` → 推送
- [ ] 每批都按 §3 关卡走，§4.3 的配套清单同进同退
- [ ] 任何一条硬信号变红 ⇒ 立即按 §4.2 的 A 或 B 回滚，**不带病提交**
