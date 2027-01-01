# 模块依赖关系图（自动生成）

> ⚠️ **本文件由 `scripts/module_graph.py` 从源码现算生成，请勿手工编辑。**
> 手工维护的依赖图必然漂移（本仓「同一事实写两处」已踩过 5 次）。
> 重新生成：`python scripts/module_graph.py`

## 1. 总览

| 指标 | 值 |
|---|---|
| 内部模块数 | 172 |
| 依赖边数 | 530 |
| 其中函数内延迟导入 | 110 |
| 循环依赖环数 | 2（**会真炸的：0**） |
| 语法错误文件 | 0 |

> **口径说明**：`if TYPE_CHECKING:` 里的 import **不计入** —— 运行时根本不执行。
> 把类型标注当依赖会凭空造出循环（实测误报过 `writing_skills_panel <-> novel_app`）。

## 2. 循环依赖

环分两类，**处置优先级完全不同**：

| 类型 | 判据 | 含义 |
|---|---|---|
| 🔴 **hard** | 环上**每条边都是模块级 import** | 导入期就会互相等待 ⇒ 真的会 `ImportError` |
| 🟡 **latent** | 环上**至少有一条延迟导入** | 当前不会炸，但结构脆弱：有人把那条延迟导入提到模块级，立刻变 hard |

### 🟡 环 1 · latent（3 个模块）

- `ui.panels.base`
- `ui.panels.legacy`
- `ui.panels.registry`

| 边 | 种类 |
|---|---|
| `ui.panels.base` → `ui.panels.registry` | 🟡 延迟（函数内） |
| `ui.panels.legacy` → `ui.panels.base` | 🔴 模块级 |
| `ui.panels.legacy` → `ui.panels.registry` | 🔴 模块级 |
| `ui.panels.registry` → `ui.panels.base` | 🟡 延迟（函数内） |
| `ui.panels.registry` → `ui.panels.legacy` | 🟡 延迟（函数内） |

### 🟡 环 2 · latent（2 个模块）

- `design_tokens`
- `ui_style`

| 边 | 种类 |
|---|---|
| `design_tokens` → `ui_style` | 🔴 模块级 |
| `ui_style` → `design_tokens` | 🟡 延迟（函数内） |

## 3. 被依赖最多的模块（改动风险最高）

| 模块 | 被引用次数 |
|---|---|
| `storage` | 45 |
| `app` | 41 |
| `dialogs` | 35 |
| `async_runner` | 33 |
| `ui_style` | 22 |
| `events` | 18 |
| `ui.panels` | 18 |
| `ui.panels.ui_kit` | 15 |
| `ui.panels.base` | 13 |
| `parsing` | 12 |
| `application` | 9 |
| `diagnostic_logger` | 9 |
| `text_stats` | 8 |
| `config` | 7 |
| `domain.lineage` | 7 |
| `ai_client` | 6 |
| `domain.prose` | 6 |
| `memory_manager` | 6 |
| `novel_toolkit` | 6 |
| `plugin_system` | 6 |

> 这些模块被最多人依赖 ⇒ 改它们的破坏面最大，应当优先保证测试覆盖。

## 4. 孤儿模块（无生产代码引用）

> ❗ 本仓最高频失效模式「注册即遗忘」的第一道筛查。
> 但要人工确认：**面板、入口脚本、按字符串加载的模块会正常出现在这里**。

- `adapters.child_writer`
- `adapters.file_lineage`
- `adapters.path_probe`
- `application.generation_tree`
- `application.list_branches`
- `application.prompt_eval`
- `domain.branch`
- `events.bus`
- `fullscreen_writer`
- `live_data`
- `note_manager`
- `novel_agent`
- `panels`
- `ui`

## 5. 完整依赖表

| 模块 | 依赖（🔴=模块级 / ⚪=延迟） |
|---|---|
| `app` | — |
| `adapters` | — |
| `adapters.child_writer` | 🔴`domain.lineage`, 🔴`storage` |
| `adapters.file_lineage` | 🔴`storage` |
| `adapters.path_probe` | — |
| `agent_orchestrator` | 🔴`ai_client`, 🔴`token_estimator` |
| `agent_types` | 🔴`application.tool_policy`, ⚪`diagnostic_logger` |
| `ai_client` | 🔴`config`, ⚪`diagnostic_logger`, ⚪`performance_monitor`, ⚪`plugin_system`, 🔴`prompt_library`, 🔴`providers`, 🔴`token_estimator`, 🔴`usage_tracker` |
| `ai_settings_ui` | 🔴`app`, ⚪`ai_client`, ⚪`async_runner`, 🔴`config`, 🔴`dialogs`, 🔴`providers` |
| `application` | — |
| `application.build_context` | ⚪`application.chapter_state`, ⚪`application.foreshadow_ledger`, 🔴`domain.plot`, ⚪`skill_library`, 🔴`token_estimator`, ⚪`writing_presets`, ⚪`writing_skills` |
| `application.chapter_files` | 🔴`application.save_chapter`, 🔴`storage` |
| `application.chapter_state` | 🔴`domain.chapter_state`, 🔴`storage` |
| `application.character_progression` | ⚪`diagnostic_logger`, 🔴`parsing` |
| `application.collaboration` | 🔴`application.phase_timer`, ⚪`diagnostic_logger`, ⚪`domain.quality` |
| `application.config_read` | — |
| `application.consistency_policy` | 🔴`application.config_read`, 🔴`application.threshold_presets`, 🔴`consistency`, 🔴`domain.continuity_rules`, 🔴`domain.foreshadow` |
| `application.create_branch` | ⚪`application.chapter_state`, 🔴`application.save_chapter`, 🔴`domain.lineage`, 🔴`storage` |
| `application.foreshadow_ledger` | 🔴`domain.foreshadow`, 🔴`events`, 🔴`storage` |
| `application.generate_characters` | 🔴`memory_manager`, 🔴`parsing`, ⚪`prompt_library`, 🔴`storage` |
| `application.generation_tree` | 🔴`domain.lineage`, 🔴`ports` |
| `application.import_book` | 🔴`parsing`, ⚪`reading_manager`, 🔴`storage` |
| `application.layout_store` | 🔴`storage` |
| `application.lineage_meta` | 🔴`domain.lineage`, 🔴`novel_store`, 🔴`storage` |
| `application.list_branches` | 🔴`domain`, 🔴`ports` |
| `application.long_chapter` | ⚪`application.tool_loop`, 🔴`domain.prose`, ⚪`prompt_library` |
| `application.phase_timer` | — |
| `application.prompt_eval` | 🔴`domain.prose`, 🔴`writing_skills` |
| `application.prose_check` | 🔴`application.config_read`, 🔴`application.threshold_presets`, 🔴`domain.prose` |
| `application.prose_view` | 🔴`application.prose_check`, 🔴`domain.prose` |
| `application.review_policy` | 🔴`application.config_read` |
| `application.revision_patch` | — |
| `application.save_chapter` | 🔴`storage`, 🔴`text_stats` |
| `application.threshold_presets` | — |
| `application.timeline_events` | 🔴`memory_manager`, 🔴`storage` |
| `application.tool_governance` | 🔴`application.tool_policy` |
| `application.tool_loop` | — |
| `application.tool_policy` | 🔴`application.config_read` |
| `application.writing_stages` | ⚪`application.foreshadow_ledger`, ⚪`application.prose_check`, ⚪`application.revision_patch`, ⚪`application.tool_loop`, ⚪`domain.foreshadow`, 🔴`domain.plot`, ⚪`domain.prose`, 🔴`parsing`, ⚪`prompt_library`, ⚪`review_store`, ⚪`style_dna`, ⚪`writing_presets` |
| `async_runner` | ⚪`app`, ⚪`dialogs` |
| `biography` | 🔴`storage` |
| `bulk_rewrite` | ⚪`app`, ⚪`ai_client`, 🔴`application`, 🔴`async_runner`, 🔴`parsing`, 🔴`rework`, 🔴`storage`, 🔴`text_stats`, ⚪`writing_presets` |
| `chapter_ui` | 🔴`app`, 🔴`application`, 🔴`dialogs`, 🔴`events`, ⚪`format_converter`, 🔴`text_stats` |
| `character_enrichment` | — |
| `character_system` | 🔴`parsing`, 🔴`storage` |
| `character_ui` | 🔴`app`, 🔴`async_runner`, 🔴`biography`, 🔴`character_enrichment`, 🔴`character_system`, 🔴`dialogs`, 🔴`format_converter`, 🔴`memory_manager`, 🔴`parsing`, 🔴`storage`, 🔴`timeline_store` |
| `cloud_storage` | ⚪`secure_config`, 🔴`storage` |
| `config` | 🔴`config_defaults`, ⚪`secure_config`, 🔴`storage` |
| `config_defaults` | — |
| `consistency` | ⚪`application.chapter_state`, ⚪`application.foreshadow_ledger`, 🔴`domain`, ⚪`domain.chapter_state`, 🔴`domain.continuity_rules`, 🔴`domain.foreshadow` |
| `crash_reporter` | ⚪`app`, 🔴`diagnostic_logger`, 🔴`storage` |
| `design_tokens` | 🔴`ui_style` |
| `diagnostic_logger` | — |
| `dialogs` | 🔴`ui_style` |
| `domain` | — |
| `domain.branch` | 🔴`domain.lineage` |
| `domain.chapter_recommendations` | — |
| `domain.chapter_state` | — |
| `domain.continuity_rules` | — |
| `domain.foreshadow` | — |
| `domain.lineage` | — |
| `domain.plot` | — |
| `domain.prose` | — |
| `domain.quality` | — |
| `domain.review_dimensions` | — |
| `domain.rework` | — |
| `domain.skill` | — |
| `domain.style` | — |
| `domain.timeline` | — |
| `editor_ui` | 🔴`app`, 🔴`dialogs` |
| `events` | — |
| `events.bus` | 🔴`async_runner` |
| `extension_registry` | 🔴`storage` |
| `first_run` | ⚪`storage` |
| `format_converter` | ⚪`plugin_system` |
| `fullscreen_writer` | 🔴`ai_client`, 🔴`async_runner`, 🔴`config`, 🔴`storage`, 🔴`ui_style` |
| `generation_exp_ui` | 🔴`async_runner`, 🔴`diagnostic_logger`, 🔴`parsing`, 🔴`storage` |
| `generation_outline_ui` | 🔴`async_runner` |
| `generation_review_ui` | 🔴`app`, ⚪`application.consistency_policy`, 🔴`async_runner`, ⚪`consistency`, 🔴`dialogs`, ⚪`review_store` |
| `generation_style_ui` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs`, 🔴`storage` |
| `generation_ui` | 🔴`app`, 🔴`application`, 🔴`async_runner`, 🔴`dialogs`, 🔴`parsing`, 🔴`storage` |
| `genres` | 🔴`genres_data`, ⚪`storage` |
| `genres_data` | — |
| `image_generator` | 🔴`config`, 🔴`providers.base`, ⚪`providers.registry`, 🔴`storage` |
| `lifecycle_ui` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs`, 🔴`events`, 🔴`genres`, 🔴`novel_store`, 🔴`storage` |
| `lineage` | 🔴`adapters`, 🔴`application`, 🔴`domain.lineage`, 🔴`storage` |
| `live_data` | — |
| `mcp_system` | 🔴`extension_registry` |
| `memory_manager` | 🔴`events`, 🔴`storage` |
| `navigation` | — |
| `note_manager` | 🔴`config`, 🔴`storage` |
| `note_ui` | 🔴`app`, 🔴`dialogs` |
| `novel_agent` | 🔴`agent_orchestrator`, 🔴`agent_types`, 🔴`ai_client`, 🔴`application.build_context`, 🔴`application.character_progression`, 🔴`application.collaboration`, ⚪`application.consistency_policy`, 🔴`application.generate_characters`, 🔴`application.long_chapter`, 🔴`application.phase_timer`, 🔴`application.prose_check`, 🔴`application.review_policy`, 🔴`application.tool_governance`, 🔴`application.tool_policy`, 🔴`application.writing_stages`, 🔴`config`, ⚪`consistency`, ⚪`diagnostic_logger`, 🔴`domain.plot`, 🔴`domain.prose`, ⚪`mcp_system`, 🔴`memory_manager`, ⚪`novel_store`, 🔴`parsing`, ⚪`plugin_system`, ⚪`prompt_library`, ⚪`scene_detector`, 🔴`text_stats`, 🔴`usage_tracker`, ⚪`writing_skills` |
| `novel_store` | 🔴`events`, 🔴`storage` |
| `novel_synopsis_ui` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs` |
| `novel_toolkit` | 🔴`storage` |
| `outline_ui` | 🔴`app`, 🔴`application`, 🔴`dialogs`, 🔴`token_estimator` |
| `panels` | — |
| `parsing` | — |
| `performance_monitor` | — |
| `persistence_ui` | 🔴`novel_store`, 🔴`storage` |
| `plugin_system` | 🔴`extension_registry` |
| `ports` | — |
| `prompt_library` | — |
| `providers` | — |
| `providers.anthropic` | 🔴`providers.base` |
| `providers.balance` | — |
| `providers.base` | ⚪`providers.balance` |
| `providers.ollama` | 🔴`providers.base` |
| `providers.openai_compat` | 🔴`providers.base` |
| `providers.pricing` | — |
| `providers.reasoning` | 🔴`providers.base`, 🔴`providers.openai_compat` |
| `providers.registry` | 🔴`providers.anthropic`, 🔴`providers.base`, 🔴`providers.ollama`, 🔴`providers.openai_compat`, 🔴`providers.reasoning` |
| `reader_ui` | 🔴`app`, 🔴`dialogs` |
| `reading_manager` | 🔴`config`, 🔴`storage` |
| `review_store` | 🔴`domain.review_dimensions`, 🔴`storage`, ⚪`writing_presets` |
| `rework` | 🔴`application`, 🔴`domain.rework`, ⚪`parsing`, ⚪`review_store`, 🔴`storage`, 🔴`text_stats`, ⚪`writing_presets` |
| `runtime_cleanup` | — |
| `scene_detector` | — |
| `secure_config` | 🔴`config_defaults`, 🔴`storage` |
| `semantic_candidates` | ⚪`parsing`, ⚪`text_stats` |
| `settings_dialog_ui` | 🔴`app`, 🔴`dialogs`, 🔴`events`, ⚪`image_generator`, ⚪`providers.registry`, ⚪`theme_switch`, ⚪`theme_system` |
| `shell_ui` | 🔴`app`, ⚪`ai_client`, 🔴`async_runner`, ⚪`diagnostic_logger`, 🔴`dialogs`, ⚪`first_run`, ⚪`performance_monitor`, ⚪`ui.panels`, ⚪`ui.panels.ui_kit`, 🔴`ui_scroll`, ⚪`version_check` |
| `skill_library` | 🔴`domain.skill`, ⚪`plugin_system`, 🔴`storage`, 🔴`token_estimator` |
| `storage` | — |
| `style_dna` | 🔴`domain.style`, 🔴`storage`, ⚪`text_stats` |
| `text_stats` | — |
| `theme_switch` | 🔴`app`, 🔴`theme_system`, ⚪`ui.panels`, ⚪`ui.panels.ui_kit`, 🔴`ui_style` |
| `theme_system` | — |
| `timeline_store` | 🔴`domain.timeline`, ⚪`events`, ⚪`lineage`, ⚪`memory_manager`, 🔴`storage` |
| `timeline_ui` | 🔴`app`, 🔴`application`, 🔴`application.create_branch`, 🔴`async_runner`, ⚪`character_system`, 🔴`dialogs`, ⚪`memory_manager`, 🔴`novel_store`, 🔴`storage` |
| `token_estimator` | — |
| `toolkit_ui` | 🔴`app`, ⚪`application.save_chapter`, 🔴`async_runner`, ⚪`diagnostic_logger`, 🔴`dialogs`, 🔴`format_converter`, ⚪`scene_detector`, 🔴`ui.panels`, 🔴`ui.panels.layout`, 🔴`ui.panels.registry` |
| `ui` | — |
| `ui.panels` | — |
| `ui.panels.adapt_panel` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs`, 🔴`novel_toolkit` |
| `ui.panels.base` | ⚪`app`, ⚪`dialogs`, ⚪`events`, ⚪`ui.panels`, ⚪`ui.panels.registry`, ⚪`ui.panels.ui_kit` |
| `ui.panels.batch_ops_panel` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs`, 🔴`ui_style` |
| `ui.panels.biography_panel` | 🔴`async_runner`, 🔴`biography`, 🔴`events`, 🔴`timeline_store`, 🔴`ui.panels`, 🔴`ui.panels.base`, 🔴`ui.panels.ui_kit`, 🔴`ui_style` |
| `ui.panels.bridges_panel` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs` |
| `ui.panels.chapter_analysis_panel` | 🔴`app`, 🔴`application.chapter_files`, 🔴`application.prose_view`, 🔴`dialogs`, 🔴`domain.chapter_recommendations`, 🔴`ui.panels`, 🔴`ui.panels.ui_kit`, 🔴`ui_style` |
| `ui.panels.descriptions_panel` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs` |
| `ui.panels.dialogue_panel` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs`, 🔴`novel_toolkit` |
| `ui.panels.elements_panel` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs` |
| `ui.panels.foreshadow_panel` | 🔴`app`, 🔴`application.foreshadow_ledger`, 🔴`dialogs`, 🔴`domain.foreshadow`, 🔴`events`, 🔴`ui.panels`, 🔴`ui.panels.base`, 🔴`ui.panels.ui_kit`, 🔴`ui_style` |
| `ui.panels.host` | ⚪`app`, ⚪`events`, 🔴`ui.panels`, 🔴`ui.panels.base`, 🔴`ui.panels.layout`, 🔴`ui.panels.registry`, ⚪`ui.panels.ui_kit` |
| `ui.panels.illustration_panel` | 🔴`async_runner`, 🔴`events`, ⚪`image_generator`, 🔴`ui.panels`, 🔴`ui.panels.base`, 🔴`ui.panels.ui_kit`, 🔴`ui_style` |
| `ui.panels.import_panel` | 🔴`application.import_book`, 🔴`async_runner`, 🔴`events`, 🔴`ui.panels`, 🔴`ui.panels.base`, 🔴`ui.panels.ui_kit`, 🔴`ui_style` |
| `ui.panels.layout` | 🔴`application.layout_store` |
| `ui.panels.legacy` | 🔴`ui.panels.base`, 🔴`ui.panels.registry` |
| `ui.panels.lineage_panel` | 🔴`app`, 🔴`application.lineage_meta`, 🔴`lineage`, 🔴`ui.panels`, 🔴`ui.panels.base`, 🔴`ui.panels.ui_kit`, 🔴`ui_style` |
| `ui.panels.mcp_panel` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs`, 🔴`mcp_system`, 🔴`ui.panels`, 🔴`ui.panels.base`, 🔴`ui.panels.ui_kit`, 🔴`ui_style` |
| `ui.panels.memory_viz_panel` | 🔴`ui_style` |
| `ui.panels.plugin_panel` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs`, 🔴`plugin_system`, 🔴`ui.panels`, 🔴`ui.panels.base`, 🔴`ui.panels.ui_kit`, 🔴`ui_style` |
| `ui.panels.registry` | ⚪`ui.panels`, ⚪`ui.panels.base`, ⚪`ui.panels.legacy` |
| `ui.panels.rework_panel` | 🔴`async_runner`, 🔴`bulk_rewrite`, 🔴`dialogs`, 🔴`events`, 🔴`rework`, 🔴`ui.panels`, 🔴`ui.panels.base`, 🔴`ui.panels.ui_kit`, 🔴`ui_style` |
| `ui.panels.skill_library_panel` | 🔴`app`, 🔴`application`, 🔴`async_runner`, 🔴`dialogs`, 🔴`skill_library`, 🔴`style_dna`, 🔴`ui.panels`, 🔴`ui.panels.base`, 🔴`ui.panels.ui_kit`, 🔴`ui_style`, 🔴`writing_presets` |
| `ui.panels.story_flow_panel` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs`, 🔴`novel_toolkit`, 🔴`ui_style` |
| `ui.panels.style_panel` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs`, 🔴`novel_toolkit` |
| `ui.panels.summary_mgmt_panel` | 🔴`ui_style` |
| `ui.panels.timeline_panel` | 🔴`application`, 🔴`application.timeline_events`, 🔴`async_runner`, 🔴`domain.lineage`, 🔴`domain.timeline`, 🔴`events`, 🔴`timeline_store`, 🔴`ui.panels`, 🔴`ui.panels.base`, 🔴`ui.panels.ui_kit`, 🔴`ui_style` |
| `ui.panels.ui_kit` | 🔴`theme_system`, 🔴`ui_style` |
| `ui.panels.websearch_panel` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs`, 🔴`novel_toolkit`, 🔴`ui_style` |
| `ui_scroll` | — |
| `ui_style` | 🔴`app`, ⚪`design_tokens`, 🔴`theme_system` |
| `usage_tracker` | 🔴`events`, ⚪`providers.pricing`, 🔴`storage` |
| `usage_ui` | 🔴`app`, 🔴`async_runner`, 🔴`dialogs`, 🔴`events`, 🔴`providers`, 🔴`providers.balance`, 🔴`providers.pricing`, 🔴`token_estimator`, 🔴`usage_tracker` |
| `version_check` | — |
| `writing_presets` | ⚪`semantic_candidates`, ⚪`skill_library`, 🔴`storage`, ⚪`style_dna`, 🔴`text_stats` |
| `writing_skills` | ⚪`plugin_system`, 🔴`storage` |
| `writing_skills_panel` | 🔴`app`, 🔴`dialogs`, ⚪`ui_style`, ⚪`writing_skills` |
| `novel_app` | 🔴`app`, 🔴`ai_settings_ui`, 🔴`chapter_ui`, 🔴`character_ui`, 🔴`cloud_storage`, ⚪`crash_reporter`, 🔴`editor_ui`, 🔴`events`, 🔴`generation_exp_ui`, 🔴`generation_outline_ui`, 🔴`generation_review_ui`, 🔴`generation_style_ui`, 🔴`generation_ui`, 🔴`lifecycle_ui`, 🔴`navigation`, 🔴`note_ui`, 🔴`novel_synopsis_ui`, 🔴`novel_toolkit`, 🔴`outline_ui`, 🔴`persistence_ui`, 🔴`reader_ui`, ⚪`runtime_cleanup`, 🔴`settings_dialog_ui`, 🔴`shell_ui`, 🔴`timeline_ui`, 🔴`toolkit_ui`, 🔴`ui.panels`, 🔴`usage_tracker`, 🔴`usage_ui`, 🔴`writing_skills_panel` |

## 6. 动态加载说明

（由 registry/legacy 按字符串加载，静态图看不到这条边）

受影响的模块：

- `ui.panels.adapt_panel`
- `ui.panels.base`
- `ui.panels.batch_ops_panel`
- `ui.panels.biography_panel`
- `ui.panels.bridges_panel`
- `ui.panels.chapter_analysis_panel`
- `ui.panels.descriptions_panel`
- `ui.panels.dialogue_panel`
- `ui.panels.elements_panel`
- `ui.panels.foreshadow_panel`
- `ui.panels.host`
- `ui.panels.illustration_panel`
- `ui.panels.import_panel`
- `ui.panels.layout`
- `ui.panels.legacy`
- `ui.panels.lineage_panel`
- `ui.panels.mcp_panel`
- `ui.panels.memory_viz_panel`
- `ui.panels.plugin_panel`
- `ui.panels.registry`
- `ui.panels.rework_panel`
- `ui.panels.skill_library_panel`
- `ui.panels.story_flow_panel`
- `ui.panels.style_panel`
- `ui.panels.summary_mgmt_panel`
- `ui.panels.timeline_panel`
- `ui.panels.ui_kit`
- `ui.panels.websearch_panel`
