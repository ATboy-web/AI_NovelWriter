# 功能调用与使用情况审计（2026-12-17）

> **范围**：`ai-novel-writer` 生产代码全量 —— `app/**/*.py`（156 个模块）+ `novel_app.py`，共 228 个类、2421 个函数/方法；对照 `tests/`（265 个测试文件）与 `scripts/`。
> **基线**：`d5b2124`（本轮只读审计，**未修改任何生产代码与测试**）。
> **目的**：逐一确认「功能是否在预期场景被正确使用、调用位置与触发条件是否明确、实际行为是否与预期一致」，并汇总未使用 / 重复调用 / 使用异常，全部标注 `文件:行号`。

---

## 0. 结论摘要

总体判断：**分层与主干链路（保存、打开/切换作品、面板体系、事件总线、审校报告、5Agent 编排、懒加载、工具治理）接线基本正确**，未发现"整块功能被绕过"的结构性错误；问题集中在 **"接了一半"** 的地方 —— 调用了但参数/返回值没用对、数据写进去了但没人结清、开关留着但没接逻辑、工具注册了但没给模型。

本次确认的**需要处理的异常（按优先级）**：

| # | 问题 | 位置 | 影响 |
|---|------|------|------|
| 1 | 协作生成里的一致性检查**只传前 500 字**，且**返回值被丢弃** | `app/application/collaboration.py:234-235` | 生成链的一致性检查形同虚设；与手动审校（传全文并展示）口径不一致 |
| 2 | 伏笔账本**只有入账**，`resolve()` / `abandon()` 生产零调用、无任何界面 | `app/application/foreshadow_ledger.py:309, 322`；`app/application/writing_stages.py:148` | 已回收的伏笔永远算"未回收"：上下文回灌旧线索、`check_dormant_foreshadow` 永久告警，且提示去一个不存在的入口改状态 |
| 3 | 设置页三个开关**实际不生效**：`smart_context` / `auto_summary` / `chapters_per_volume` | `app/lifecycle_ui.py:1564/1607`、`1569/1608`、`1547/1605` | 用户勾了/填了没有任何行为变化（"假开关"） |
| 4 | `get_outline` 工具**读错数据源**（`meta["outline"]` 从未被写入，大纲在 `outline.json`） | `app/novel_agent.py:432-439` | 一旦工具表交给模型就会恒返回 `"无"` |
| 5 | AI 生成 4 条路径**绕过 `SaveChapter` 且不发布 `chapter.saved`** | `app/generation_ui.py:462/468`、`1410`、`2010/2033`、`2298-2299` | `rework_panel` / `illustration_panel` 生成后不自刷新；`SaveChapterResult.event_payload()` 无人使用 |
| 6 | 退出未调用 `PanelHost.detach_all()`（模块文档与测试都要求） | `app/shell_ui.py:1255-1259` vs `app/ui/panels/host.py:26, 1071` | 今天用户可见后果有限（见 §3.7），但是被测试锁住的"不存在的调用路径" |
| 7 | Agent 工具系统：9 个工具仅 1 个有生产调用方，`available_tools()` 零引用（工具表未交给模型） | `app/novel_agent.py:396-487, 518-520` | "模型自主调工具"链路未接线；`max_tool_rounds=30` 预算永远触不到 |
| 8 | `detect_scenes` / `generate_summary` 两个工具**名不副实** | `app/novel_agent.py:398-407`、`416-423` | `detect_scenes` 只往时间线写一条事件、`generate_summary` 只读不生成 |
| 9 | `outline.json` 仍有**非原子裸写**并绕过 `NovelStore`；另有 3 处直写 `meta.json` | `app/timeline_ui.py:661`；`app/lifecycle_ui.py:545/979/1165` | 与 `NovelStore` 的"所有读写统一走这里"承诺不符；分支大纲写坏无备份、无 `outline.changed` |

**数量口径**：

- **零生产引用的函数/方法：140 项**（AST 级：定义行之外的名字/属性/字符串常量引用为 0，文档串不计）。其中 **139 项仍被 tests/scripts 引用**（绝大多数是"测试专门在测"的参数式 API），仅 1 项连测试都没有：`app/ui/panels/illustration_panel.py:375 _tree_widget`。
- 140 项归类：**A 疑似缺接线/无入口 67 项**、**B 遗留/被替代 35 项**、**C 测试/诊断专用 30 项**、**D 与生产路径重复 7 项**、**E 孤儿 1 项**（完整清单见附录 A）。
- **事件主题**：登记 10 个（`ALL_TOPICS`），另有 1 个未登记主题 `novel.meta_changed`；其中 **4 个已登记主题无生产订阅者**（`outline.changed` / `config.changed` / `foreshadow.changed` / `biography.generated`）。
- **面板**：21 个（12 个 `LegacyPanelAdapter` + 9 个原生 `BasePanel`），运行时 `load_panels()` = 21 个 / 0 失败；**5 个订阅总线**，16 个不订阅（legacy 靠 `on_show` 重建，native 的 4 个也在 `on_show` 里 reload，无陈旧数据）。
- **UI 回调**：13 条菜单命令全部可解析；`*_ui.py` 中 81 处 `command=` / `bind` / `lambda: self.xxx(` 回调里 77 处可解析，4 处为控件属性误报（`library_list` / `reader_text` / `outline_list` / `content_text`）。
- **MRO / 重名**：27 个 Mixin 之间无重名方法遮蔽；模块内/类内无重复 `def`。

---

## 1. 审计方法（可复现）

| 步骤 | 做法 | 产物 |
|------|------|------|
| ① 全量普查 | AST 收集每个 `app/**/*.py` + `novel_app.py` 的顶层函数与类方法（含 `cls`、`lineno`、`end_lineno`） | `_audit_usage.json`（仓库外父目录，2421 funcs / 228 classes） |
| ② AST 引用扫描 | `ast.Load` 的 `Name` / `Attribute` / 字符串常量（**排除 docstring**），只看"自身 def 行区间之外"的引用 | `_audit_ast_unused2.json`（140 项） |
| ③ 对照 tests/scripts | token 计数（快速判定"仅测试在用"还是"完全无人用"） | `_audit_classify.txt`（139 有测试引用 / 1 无） |
| ④ 运行时核对 | `registry.load_panels()` 看 21 个面板；`NovelWriterApp.__mro__` 核对 13 条菜单命令与 UI 回调；`render` 21 个面板的 `topics_of_interest` | 终端输出（见 §2） |
| ⑤ 事件两端对照 | 同时查 **常量** 与 **字面量** 两种写法，逐一列发布点/订阅点 | 终端输出（见 §2） |
| ⑥ 人工核查 | 逐文件通读：`collaboration` / `writing_stages` / `novel_agent` / `generation_ui` / `chapter_ui` / `shell_ui` / `toolkit_ui` / `host` / `base` / `bus` / `save_chapter` / `foreshadow_ledger` / `consistency` / `consistency_policy` / `timeline_store` / `memory_manager` / `novel_store` / `reading_manager` / `reader_ui` / `rework_panel` / `ai_settings_ui` | 本报告 §2–§5 |

脚本都在仓库外父目录（`_audit_*.py` / `_gen_appendix.py`），复现命令：

```bash
cd C:/Users/Administrator/WorkBuddy/2026-05-30-16-50-56
python _audit_usage.py        # ①
python _audit_astrefs2.py     # ②（会写 _audit_ast_unused2.json）
python _audit_classify.py     # ③
python _gen_appendix.py       # 附录 A
# ④ 需要带 httpx 的解释器：
_venv_probe/Scripts/python.exe -c "import sys; sys.path.insert(0,'ai-novel-writer'); from app.ui.panels import registry; print(len(registry.load_panels()))"
```

**已知盲区（结论是下界，不是全集）**：

1. 按**名字**匹配：同名方法会被别处的引用"掩护"。已人工补记：`ForeshadowLedger.resolve`（与 `Path.resolve` / `registry.resolve` 同名）、`ToolRegistry.list_tools`（与 MCP 客户端 `list_tools` 同名）实际也属零生效调用。
2. 动态调用（`command=self._xxx`、`getattr(self, name)`、`BasePanel.__getattr__` 代理、`LegacyPanelSpec.build` 动态绑定 `_build_*_tool`）无法靠 AST 判定 → 已人工核对：**面板层的 `_build_*_tool` 全部由 `legacy.LegacyPanelAdapter._render()` 通过 `keep_cls._legacy_build_func(self)` 调用（`app/ui/panels/legacy.py:189-205`），属正常**；`_audit_panels.py` 报的 12 个 `_build_*_tool` 均为此模式，非缺陷。
3. 有 3 处跨文件绑定（`_build_ai_settings_tab` → `lifecycle_ui.py:1278`、`_on_chapter_select` → `shell_ui.py:649`、`_show_char_detail` → `shell_ui.py:583`、`_on_text_change` → `shell_ui.py:705`、`_show_editor_context_menu` → `shell_ui.py:706`、`_open_fullscreen_writer` → `shell_ui.py:257` + `novel_app.py:262`）—— 全部已接线。
4. 本次**未**做 UI 点击级 E2E（无 Tk 环境），"界面措辞/布局级"的一致性问题不在范围内。

---

## 2. 关键功能链路核查表（入口 → 调用点 → 触发条件 → 实际行为）

图例：✅ 预期一致；⚠️ 使用异常（详见 §3）；ℹ️ 已接线但触发条件/去向需说明。

| 功能 | 入口 / 触发 | 实际调用链 | 判定 |
|------|-------------|-----------|------|
| 新建 / 打开小说 | 菜单 `navigation.py:22-23` → `lifecycle_ui._new_novel/_open_novel` → `_announce_novel_opened` (`lifecycle_ui.py:55`) 发 `novel.opened` | host `_on_novel_opened` (`host.py:175`)、illustration (`illustration_panel.py:57`)、import (`import_panel.py:258`) 订阅 | ✅ |
| 切换 / 关闭作品 | 打开新作品时旧目录非空 → 发 `novel.closed` (`lifecycle_ui.py:45`) | import / rework 订阅（字面量，`import_panel.py:258`、`rework_panel.py:74`） | ✅（注：import/rework 用字面量而非 `TOPIC_*` 常量） |
| 保存章节（Ctrl+S / 按钮） | `novel_app.py:259` / 菜单 → `chapter_ui._save_chapter` (`chapter_ui.py:56`) → `SaveChapter().execute` (`:69`) → 发 `chapter.saved` (`:74`) | illustration / timeline / rework 三个面板响应 | ✅（payload 未用 `SaveChapterResult.event_payload()`，是内联复制的同形 dict） |
| 自动保存（切上一章/下一章） | `chapter_ui._prev_chapter/_next_chapter` → `_save_chapter_silent` (`:123-124`) → 同上 | 每次切章都发一次 `chapter.saved` | ✅，但 `SaveChapter().execute(...)` 的返回值被丢弃（`ok=False` 无提示） |
| AI 生成章节（4 条路径） | 单章 `generation_ui.py:447`、重写当前章 `:1399`、批量 `:1976`、续写 `:2286` → `agent.generate_chapter` (`novel_agent.py:909`) → `generate_with_collaboration` (`:784`) | `atomic_write_text(chapter_XXXX.txt)` + `finalize_chapter`；**不发 `chapter.saved`**、不经过 `SaveChapter` | ⚠️ §3.4 |
| 5Agent 协作（PlotDesigner→WorldBuilder→Writer→Reviewer→Editor） | `generate_with_collaboration` → `GenerateWithCollaboration.execute` (`collaboration.py:139`) | 每轮审校后 `call_tool("check_consistency", content=content[:500], chapter=…)`，**返回值丢弃** | ⚠️ §3.1 |
| 手动审校 | `generation_ui._review_chapter` → `_review_context` (`:519`) | `check_consistency(novel_dir, ch, content 全文, config, genre)` + `format_trend`，有 high/low 才展示 | ✅（与协作入口口径不一致，见 §3.1） |
| 工具治理 W9 | `NovelAgent.call_tool` (`:499`) → `ToolCallGovernor.call` (`tool_governance.py:77`) | 生产唯一调用点 `collaboration.py:235` | ℹ️ 预算 30 次/章，实际每章最多 3 次（每轮 1 次×≤3 轮）→ 触发不到上限 |
| Agent 工具表 | `_register_tools` (`novel_agent.py:396-487`) 注册 9 个 | `available_tools()` (`:518-520`) 零生产引用；生产只用到 1 个工具 | ⚠️ §3.6 |
| 伏笔账本 W1 | `writing_stages._record_foreshadowing` (`:126-150`) → `add_many` (`:148`) | 只入账；`resolve`/`abandon` 无生产调用；无面板 | ⚠️ §3.2 |
| 事件总线 | `EventBus`（`events/bus.py`）；`self.events = event_bus.sink()`（`novel_app.py:243-249`） | 10 个登记主题 + 1 个未登记主题；4 个主题无订阅者 | ⚠️ §3.9 |
| 面板体系（21 个） | `toolkit_ui._init_panel_host` (`:25`) ← `shell_ui.py:992` | `registry.load_panels()` 21/21；5 个订阅总线，16 个靠 `on_show` 重建/重载 | ✅（除 `detach_all`，§3.7） |
| 面板 `pop_out` / `pop_in` | 面板页眉按钮 `host.py:473` → `pop_out` (`:582`)；独立窗口关闭 → `pop_in` (`:627`) | 已接线 | ✅（`toggle_pop_out`/`close_split`/`set_ratio` 仅有测试调用，见附录 A-A/C） |
| 退出应用 | `novel_app.py` 绑 `WM_DELETE_WINDOW`（`shell_ui.py:1293`）→ `_on_close` (`:1255-1259`) | 确认框 → `_flush_performance_report()` → `root.destroy()`；**未调 `detach_all()`** | ⚠️ §3.7 |
| 设置页（AI 配置） | `lifecycle_ui._show_settings` → `_build_ai_settings_tab`（`lifecycle_ui.py:1278`） | `probe_connection`（`:553`）、`query_balance`、`list_local_models`（`:266`）均已接线；`describe_capabilities` / `preview_url` 两个函数零调用（内联重写了） | ⚠️ §5 重复实现 |
| 设置页（其他 12 个键） | `lifecycle_ui.py:1588-1610` | 9 个键有读取点；`smart_context` / `auto_summary` / `chapters_per_volume` 无人读取 | ⚠️ §3.8 |
| 审校/连续性参数（W2/W6/W9） | 配置文件 `config_defaults.py:64-81` | `review_policy.py` / `consistency_policy.py` / `tool_policy.py` 用 `safe_get(config, "键")` 读取 | ℹ️ **无界面入口**，只能改配置文件；`review_mode` 默认 `free`（工业模式需手改配置） |
| 名场面检测 | `generation_ui.py:474` / `:2045`（`auto_detect_scene` 默认 True）→ `_detect_and_prompt_image`（`toolkit_ui.py:525`）→ `SceneDetector.detect`（`toolkit_ui.py:527`） | 正常 | ✅（`SceneDetector.detect_for_volume` 无入口；`detect_scenes` 工具是桩） |
| 云同步 | `toolkit_ui.py:645`（上传）/ `:658`（下载） | 只有上传/下载两个动作；`sync_novel` / `delete_file` / `get_file_info` 无入口 | ℹ️ 增量同步已实现未接线 |
| 阅读器 | `reader_ui._build_reader_ui`（懒加载 tab，`shell_ui.py:1010`） | `import_book` / `get_library_books` / `read_book` / `get_bookmarks` / `add_bookmark` / `search_in_book` 已接线 | ⚠️ 书签导出/导入是 `reader_ui.py:352-397` 内联实现，`ReadingManager.export_bookmarks/import_bookmarks` 重复且行为不同（内联版不去重） |
| 回炉重造 | `rework_panel.py:432` → `BulkRewriter` | `BulkRewriter.check_ready` 无调用（面板自行判空） | ✅ 主链可用；`ReworkStore.by_status` / `read_version` 无入口 |
| 旧书导入 | 面板 `import_panel` + `application.import_book` | `ReadingManager.read_book` 被 `import_book.py:146-154` 复用（`__new__` 绕构造） | ✅ |
| MCP（连外部） | `mcp_panel` + `mcp_system.MCPManager` | `MCPManager` 已被面板使用 | ✅ |
| MCP（自身作服务端） | `mcp_system.MCPServer`（`:679`） | 生产零实例化（仅测试） | ℹ️ 未启用 |
| 导出 TXT / 帮助 / 关于 | `navigation.py:29/60/61` | 13 条菜单命令全部在 `NovelWriterApp` MRO 上可解析 | ✅ |

**运行时核对结果（本轮实测）**

```
panels: 21   failures: []
订阅总线的面板（5）: illustration, timeline, biography, import, rework
不订阅的面板（16）: elements, bridges, descriptions, dialogue, style, adapt, websearch,
                    story_flow, chapters, memory_viz, summary_mgmt, batch_ops,
                    lineage, plugins, mcp, skills
导航命令: 13/13 可解析
UI 回调: 77 有效 + 4 处控件属性误报
```

---

## 3. 使用异常 / 预期不一致（建议修）

### 3.1 协作生成的一致性检查：传了截断正文 + 结果被丢弃（最高优先）

**位置**：`app/application/collaboration.py:234-235`

```python
# 工具调用: 一致性检查（传章号：工具按配置阈值跑完整检查，见 W1/W2 接线）
self.deps.call_tool("check_consistency", content=content[:500], chapter=chapter_num)
```

**现状**（两处独立缺陷）：

1. **只看前 500 字**。`check_all`（`app/consistency.py:582-641`）中的 `check_chapter(novel_dir, chapter, text)` 句式规则、`rules.check_dead_character_active(text, characters, chapter)` 都是正文相关判定；500 字以外的任何问题都检不出。`chapter_num` 传了，`content` 却截断 —— 传章号的注释写着"跑完整检查"，与实际相反。
2. **返回值没人用**。`ToolCallGovernor.call` 返回 `{"success": True, "result"?: ...}` / `{"success": False, …}` 结构，这一行是纯语句调用：结果不进 `review["issues"]`、不调用 `deps.log`、不进 `record_conversation`、不进任何 UI。可观测效果只剩：消耗 1 次预算 + 一次全量 `check_all` 的磁盘 I/O（读 characters / timeline / foreshadow 账本）。

**对照**：手动审校 `generation_ui.py:547-555` 传的是**全文** `content`，并用 `format_issues` 写进审校报告；`application/consistency_policy.py:7` 的文档还写着"审校输出与 `check_consistency` 工具共享同一条路径"—— 路径确实同一函数，但生成链的调用方式让这一路等于空转。

**影响**：5Agent 生成链里，模型评分是唯一的"一致性/连续性"信号；确定性规则（死亡角色再出场、时间线倒退、沉睡伏笔、句式）在生成阶段从未被采纳。

**建议（最小改动）**：

- `call_tool("check_consistency", content=content, chapter=chapter_num)`（传全文）；
- 取返回值中的 `issues`（`check_all` 的 `issues` 已序列化为 dict 列表，`application/consistency_policy.py:115` 透传），把 high/rule 级别并入 `review["issues"]`（或至少 `self.deps.log(...)` + `record_conversation`），使问题能被 Reviewer/Editor 与 UI 看到；
- 补一条测试：构造"问题只在第 501 字之后"的正文，断言协作链的审校结果/日志里出现对应 `rule_id`。

### 3.2 伏笔账本只写不结清（W1 的"回收/放弃"未接线、无界面）

**位置**：`app/application/foreshadow_ledger.py:309`（`resolve`）、`:322`（`abandon`）、`:335-355`（`context_block`）、`:357-362`（`status_counts`）；`app/application/writing_stages.py:126-150`；`app/consistency.py:515-544`

**现状**：

- 生产唯一写入口是 `writing_stages._record_foreshadowing` → `ledger.add_many(chapter_num, entries)`（`writing_stages.py:148`）。`resolve()` / `abandon()` 生产零调用（`abandon` 在 AST 零引用清单里；`resolve` 与 `Path.resolve` 同名被掩盖，人工 grep 确认生产无调用）；也没有任何面板/菜单调用它们 —— 21 个面板里没有"伏笔"面板。
- `context_block()` 只列 `open_at(chapter)`，未回收的会**每章**注入 Writer 上下文；`check_dormant_foreshadow` 按 `max_idle`（默认 3 章，`config_defaults.py:78`）判"沉睡"，其 suggestion 文案写着"若已放弃，请在伏笔账本里标记为 abandoned"（`consistency.py:540` 附近）—— **这个操作没有入口**。
- 写盘时 `foreshadow_notifier` 发布 `foreshadow.changed`（`foreshadow_ledger.py:95`），但全仓无生产订阅者（见 §3.9）。
- 读写方只有：`add_many`（写）、`context_block`（`build_context.py:366`）、`dormant`（`consistency.py:528`）。

**影响**：账本单调增长；已回收的伏笔持续以"未回收伏笔"进提示词，且每章都会出现在 `check_dormant_foreshadow` 的低危告警里 → 告警噪声（真·沉睡伏笔被淹没）。

**建议**：按产品意图二选一 ——
(a) **接线**：在情节分析/章节完成后识别"本章回收"的伏笔（分析 JSON 增 `resolved` 字段）→ `ledger.resolve(id, chapter)`；并提供面板/菜单做人工 `abandon`；
(b) **降级**：在文档与 `suggestion` 文案里去掉"请标记 abandoned"的指引（因为无入口），并在 `context_block` 注入上加"最多提示 N 章"的上限。
无论哪种，都应补测试覆盖"入账 → 回收 → `context_block` 不再包含 / `dormant` 不报"。

### 3.3 `get_outline` 工具的数据源错误

**位置**：`app/novel_agent.py:432-439`

```python
lambda chapter_num=0: self.memory.get_meta("outline", {}).get(str(chapter_num), "无")
```

- `MemoryManager.get_meta`（`app/memory_manager.py:1509-1521`）读的是 `<作品>/meta.json`。
- 生产大纲读写全部走 `outline.json`：`NovelStore.read_outline/write_outline`（`app/novel_store.py:134-153`），`generation_ui` / `outline_ui` 都通过 `_novel_store()`（`app/persistence_ui.py:18-29`）。
- 能写 `meta` 的 `MemoryManager.set_meta`（`app/memory_manager.py:1523-1536`）**生产零调用**（仅测试）→ `meta["outline"]` 从未被写入 → 该工具**恒返回 `"无"`**。
- 当前该工具无生产调用方（§3.6），所以暂无用户可见症状；一旦把工具表给模型，就会稳定给错答案。

**建议**：`NovelStore(self.memory.novel_dir).read_outline()` 后取第 `chapter_num` 章（`1` 起）；补一个"写了一章大纲 → 工具返回该章"的测试。若短期不接工具表，建议直接移除该工具注册。

### 3.4 生成链路绕过 `SaveChapter`、不发布 `chapter.saved`

**位置**：`app/generation_ui.py:462/468`（单章）、`:1410`（重写当前章）、`:2010/2033`（批量）、`:2298-2299`（续写）；对照 `app/chapter_ui.py:19-33/69-74/123-124`；`app/application/save_chapter.py:48-58`

**现状**：

- 4 条生成路径都是直接 `atomic_write_text(chapters_dir / f"chapter_{ch:04d}.txt", content)` + `self.agent.finalize_chapter(ch_num, content)`；`generation_ui.py` 全文无 `publish`/`event_bus`/`_publish_event`。
- `chapter.saved` 只有 `chapter_ui` 两个保存函数发（`chapter_ui.py:74/124`）。
- 后果：
  - `rework_panel`（订阅 `chapter.saved`，`rework_panel.py:74`）与 `illustration_panel`（`illustration_panel.py:57`）在"AI 生成完一章"后**不刷新**；
  - `timeline_panel` / `biography_panel` 仍会刷新 —— 因为 `finalize_chapter` 里 `memory.add_event(...)`（`novel_agent.py:1331`）会发 `timeline.changed`（`memory_manager.py:1047`）。也就是说刷新行为取决于"另一个事件恰好也发了"，而不是 `chapter.saved` 的契约。
- 另有两处相关重复：
  - `SaveChapterResult.event_payload()`（`app/application/save_chapter.py:48-58`）**零调用**；`chapter_ui._announce_chapter_saved`（`chapter_ui.py:26-33`）内联了同形字典 → 同一份事件载荷两处拼。
  - `CHAPTER_FILE_FMT = "chapter_{:04d}.txt"` 注释称"全仓唯一来源"（`save_chapter.py:34-35`），实际 `app/` 内仍有 **27 处**硬编码 `chapter_{:04d}.txt` / `chapter_%04d`（含 `generation_ui.py` 上述 4 处）。
- `_save_chapter_silent`（`chapter_ui.py:123`）丢弃 `SaveChapter().execute(...)` 的返回值：`ok=False`（空内容/非法章号）与异常都无提示（异常还会直接穿透到切章逻辑）。

**建议**：生成链路也走 `SaveChapter().execute(...)`；成功后用 `SaveChapterResult.event_payload` 发 `chapter.saved`。注意生成在后台线程（`threading.Thread`）→ 用 `self._publish_event(...)`（`shell_ui.py:1082-1095`，门面内部按线程选路）或 `event_bus.publish_threadsafe`。补测试：生成路径落盘后断言总线收到 `chapter.saved`。

### 3.5 `detect_scenes` / `generate_summary` 名不副实

**位置**：`app/novel_agent.py:398-407`、`:416-423`

- `detect_scenes` 的实现是 `self.memory.add_event(chapter_num, f"场景检测: {content[:50]}", "scene")`：它**不检测**，只是把正文前 50 字当成一条 `scene` 事件写进时间线（也因此会在时间线里制造垃圾事件，若被调用）。真正的检测器是 `SceneDetector.detect`（`app/scene_detector.py:176`），由 `toolkit_ui.py:527` / `editor_ui.py:77` 使用。
- `generate_summary` 的实现是 `self.memory.get_chapter_summary(chapter_num) or "无"`：只读已存摘要，不生成。
- 两者都无生产调用方（§3.6），但已注册到工具表，一旦工具表交给模型就会出现"名不副实"的工具。

**建议**：`detect_scenes` 改为调 `SceneDetector.detect(content)` 并返回结构化场景；`generate_summary` 要么调用摘要生成，要么改名为 `get_chapter_summary`。

### 3.6 Agent 工具系统：9 个工具只有 1 个被调用，工具表未提供给模型

**位置**：`app/novel_agent.py:396-487`（注册）、`:499-516`（`call_tool`）、`:518-520`（`available_tools`）、`:832`（注入 `call_tool`）；`app/application/tool_governance.py`；`app/application/tool_policy.py:41`；`app/mcp_system.py:679`（`MCPServer`）

**现状**：

- 9 个已注册工具：`detect_scenes`、`check_consistency`、`generate_summary`、`get_characters`、`get_outline`、`check_ai_slop`、`get_kg_context`、`list_mcp_tools`、`call_mcp_tool`。
- 生产 `call_tool` 调用点只有 1 处：`collaboration.py:235`（`check_consistency`）；`tools.call(` 生产零调用；其余 8 个工具无任何生产调用方。
- `available_tools()`（`:518-520`）生产零引用 → 工具表**从未**交给模型；也没有任何解析模型 tool-call 的代码路径 → "Agent 自主选工具"整条链未接线。
- 因此 `ToolCallGovernor` 的轮次预算（`max_tool_rounds` 默认 30，`config_defaults.py:73`）每章最多被消耗 3 次（`collaboration.py` 最多 3 轮 × 1 次），永远触不到上限；"超预算拒绝"分支生产不可达。
- `MCPServer`（`app/mcp_system.py:679`，把自身 `ToolRegistry` 暴露成 MCP 服务端）全仓 `MCPServer(` 零实例化（仅测试），其 `handle()` 里对 `registry.list_tools` 的调用也不生效。

**建议**：明确 W9 的交付边界 —— 若短期不打算让模型选工具，就把 9 个工具与 `available_tools` 标为"内部 API（供未来/测试）"并在文档更正；若要接，需要：把 `available_tools()` 注入提示词 + 解析 tool_calls + 循环调用 `call_tool`，同时修 §3.3/§3.5 的两个工具实现。

### 3.7 退出路径没有调用 `PanelHost.detach_all()`

**位置**：`app/shell_ui.py:1255-1259`（`_on_close`）、`:1293`（`WM_DELETE_WINDOW` 绑定）；`app/ui/panels/host.py:26`（模块文档）、`:1071-1091`（`detach_all`）；`app/ui/panels/base.py:144-150`（`detach`）

**现状**：`_on_close` 只做 `_flush_performance_report()` + `root.destroy()`。`detach_all()` 的全部调用者在 `tests/`（`tests/test_panel_host_lifecycle.py`、`test_panel_framework.py:637`、`test_p4b_panels.py:745`）。

**文档/测试的预期**：`host.py:26` 写"退出时 `detach_all()` 必须关掉这些窗口：独立顶层窗口不会随主窗口销毁，留着会把进程拖在后台"；`detach_all` docstring 写"（应用退出时调用）"。

**今天的实际后果（如实评估，避免夸大）**：

- 弹出窗口是 `tk.Toplevel(self.container)`（`host.py:617`），Tk 在 `root.destroy()` 时会随父窗口销毁子窗口 —— "进程被拖在后台"在当前实现下大概率不会发生；
- `detach_all` 的三件事里：退订总线（`_subscriptions`）在进程退出时无意义；关 `_popouts` 由 Tk 兜底；`panel.detach()` → `on_hide()` —— 当前**没有面板覆写 `on_hide`**（`base.py:135-136` 为空实现），因此也没有"停定时器"之类的收尾被漏掉；
- 所以这是一条 **"文档 + 测试要求的收尾不变量没接到真实退出路径"**（测试锁住的是生产不会走的分支），不是当前的可见 bug。但一旦将来有面板在 `on_hide` 里停定时器/释放资源，就会立刻变成真问题。

**建议**：在 `_on_close` 的 `root.destroy()` 之前调用 `host = getattr(self, "panel_host", None); host is not None and host.detach_all()`；补测试（app 替身 + `_on_close` 确认后断言 `detach_all` 被调用或面板被 detach）。

### 3.8 设置页三个开关不生效（假开关）

**位置**：`app/lifecycle_ui.py:1564/1607`（`smart_context`）、`:1569/1608`（`auto_summary`）、`:1547/1605`（`chapters_per_volume`）

| 开关 | 界面 | 实际读取点 | 结论 |
|------|------|-----------|------|
| "智能上下文" `smart_context` | `lifecycle_ui.py:1564`（初始化勾选）、`:1607`（保存） | **全仓无其它读取点**；它对接的 `MemoryManager.build_smart_context`（`memory_manager.py:1594`）本身是零调用旧 RAG（生产用 `application/build_context.py::BuildContext`） | 开关无效果 |
| "自动生成摘要" `auto_summary` | `lifecycle_ui.py:1569/1608` | **全仓无其它读取点**；`finalize_chapter` 无条件生成章节摘要与全局摘要（`novel_agent.py:1278-1300` 一带） | 关掉也会照常生成摘要 |
| "每卷章节数" `chapters_per_volume` | `lifecycle_ui.py:1547/1605` | **全仓无其它读取点**；卷大小硬编码 `MemoryManager.VOLUME_SIZE = 100`（`memory_manager.py:190`） | 改数字无效果 |

**建议**：接线 / 删除控件 / 在控件上标注"预留(未生效)"三选一。补测试：改配置后行为确有变化（或断言键被读取）。

### 3.9 事件主题的零星不一致

**位置**：`app/novel_store.py:113/129`；`app/events/bus.py:72-104, 158-179`；`app/ui/panels/host.py:173-175`

- **未登记主题**：`novel.meta_changed` 由 `NovelStore.write_meta/update_meta` 发布（`novel_store.py:113/129`），但不在 `TOPIC_*` / `ALL_TOPICS` 中，也无任何订阅者 → 只进总线不达任何人。`bus.py:88` 的注释说"宿主用它（`ALL_TOPICS`）一次性订阅"—— 实际宿主只订阅了 `novel.opened`（`host.py:175`），不存在"统一转发"。
- **登记了但无订阅者（4 个）**：`outline.changed`（发布：`novel_store.py:152/164/182`，**用字面量**，常量为 `TOPIC_OUTLINE_CHANGED` 且生产零引用，`bus.py:74`）、`config.changed`（`lifecycle_ui.py:1622`）、`foreshadow.changed`（`foreshadow_ledger.py:95`）、`biography.generated`（`biography_panel.py:566`）。
- `WILDCARD`（`*`）通配订阅在总线与 `BasePanel.attach_events` 都实现了（`base.py:290-298`），但**没有任何面板使用**。
- 有些面板（`import_panel.py:258`、`rework_panel.py:74`）订阅时用字符串字面量而非 `TOPIC_*` 常量 → 主题改名时不会报错，会静默失效。

**判断**：这 4 个"发了没人听"主题属"预留/无害"，但会误导读者以为有联动；`novel.meta_changed` 建议要么删发布，要么登记 + 接消费方。`WILDCARD` 与 `unsubscribe_all/subscriber_count/has_subscribers`（`bus.py:158-179`，零生产调用）属测试 API。

### 3.10 `outline.json` 仍有非原子裸写、meta 仍被直写（绕过 `NovelStore`）

**位置**：`app/timeline_ui.py:661`；`app/lifecycle_ui.py:545`、`:979`、`:1165`；对照 `app/novel_store.py:1-9, 134-183` 与 `app/persistence_ui.py:18-29`

- `timeline_ui.py:661`：分支创作时 `(branch_dir / "outline.json").write_text(json.dumps(outline, ...))` —— 裸写、非原子、无 `.bak`、无 `outline.changed`。与 `NovelStore` 模块头"outline.json 与 meta.json 各自被三个模块裸写……所有读写统一走这里"的承诺不一致。
- `lifecycle_ui.py:545/979/1165`：新建 / 续作 / 同人三处 `atomic_write_json(novel_dir / "meta.json", …)` —— 原子但没有 `NovelStore` 的锁、`.bak` 轮转与事件。
- `MemoryManager.get_meta/set_meta`（`memory_manager.py:1509-1536`）也直接读写 `meta.json`（`get_meta` 被多处读取：`genre`、`chapter_count` 等；`set_meta` 零调用）→ 同一份 `meta.json` 有三套读写实现。

**建议**：分支大纲改 `NovelStore(branch_dir, events=self.events).write_outline(outline)`；三处新建 meta 改 `NovelStore(...).update_meta(...)`；`MemoryManager.get_meta/set_meta` 至少改为委托 `NovelStore.read_meta/update_meta`（保留现有签名）。

### 3.11 `_review_context` 用了不存在的属性名 `self.novel_dir`

**位置**：`app/generation_ui.py:527-528`

```python
novel_dir = getattr(self, "novel_dir", None) or getattr(self.agent, "memory", None)
novel_dir = getattr(novel_dir, "novel_dir", novel_dir)
```

App 侧没有 `novel_dir` 属性（统一叫 `current_novel_dir`，如 `persistence_ui.py:18-29`）；第一段恒为 `None`，靠 fallback 到 `agent.memory.novel_dir` 才正确。当前恰好能跑（`agent` 与 `memory` 都在），但 `getattr(self, "novel_dir", None)` 是"幽灵属性 + 静默兜底"，一旦 `memory` 不存在会把 `MemoryManager` 对象/`None` 当目录传给 `format_trend/check_consistency`（内部 try 会吞掉）。

**建议**：改为 `novel_dir = getattr(self, "current_novel_dir", None)`，缺失时直接跳过一致性块。

### 3.12 文档/注释与代码脱节的几处（低危，建议顺手改）

| 位置 | 说法 | 实际 |
|------|------|------|
| `app/events/bus.py:71` | `chapter.saved` 由"chapter_ui 保存 / finalize_chapter"发布 | `finalize_chapter` 不发布（§3.4） |
| `app/events/bus.py:88` | 宿主用 `ALL_TOPICS` 一次性订阅 | 宿主只订阅 `novel.opened`（`host.py:175`） |
| `app/events/bus.py:74` | 大纲写盘主题 `TOPIC_OUTLINE_CHANGED` | 常量生产零引用，`NovelStore` 用字面量 `"outline.changed"` |
| `app/application/save_chapter.py:34` | `CHAPTER_FILE_FMT` "全仓唯一来源" | `app/` 内仍有 27 处硬编码同名格式 |
| `app/chapter_ui.py:22-24` | `chapter.saved` 驱动"时间线抽事件、用量面板更新 token、角色面板、记忆可视化" | 实际订阅者只有 illustration / timeline / rework；用量面板订阅 `ai.usage`，记忆可视化面板不订阅 |
| `app/toolkit_ui.py:152-153` | `_refresh_toolkit` "被 shell_ui 与若干面板当作刷新入口" | 生产零调用（已被 `PanelHost.refresh()` 取代） |
| `app/toolkit_ui.py:645/658` 附近 | 云同步提示文案 | 只有 `upload_novel/download_novel` 两个动作，无 `sync_novel` 入口 |

---

## 4. 未使用（零生产调用）

> 完整 140 项表见 **附录 A**（含 tests/scripts 引用数）。这里只列"值得决策"的组。

### 4.1 整块未接线的功能/模块（B 类 + 部分 A 类，建议决策保留或删除）

| 模块/能力 | 位置 | 说明 |
|-----------|------|------|
| `PromptManager` + `NOVEL_PROMPTS` | `app/ai_client.py:158-428` | 约 260 行提示词模板字典 + `get_prompt()`，**全仓无任何引用**（类外零引用；`get_prompt` 自身也零调用） |
| `AgentOrchestrator` 整套并行编排 | `app/agent_orchestrator.py:14-130` | `run_parallel`/`get_metrics`/`ContextOptimizer.optimize`/`PromptOptimizer.optimize_prompt` 零调用；`NovelAgent.__init__` 仍会 `AgentOrchestrator(...)`（`novel_agent.py:326`）创建一个 3 线程池但从不提交任务 |
| 流式输出链路 | `app/ai_client.py:1419 chat_stream`、`:1555 _parse_thinking_response`、`app/providers/base.py:256 ChatRequest.with_stream` | `chat_stream` docstring 称"全仓 53 个调用点"——实际 0 个生产调用；流式能力声明（`supports.streaming`）只被用来在设置页显示一行文案（`describe_capabilities`，本身也没被用） |
| `MCPServer`（自身向外提供 MCP） | `app/mcp_system.py:679+` | 零实例化；仅测试 |
| 旧上下文压缩包装 | `app/novel_agent.py:710-780, 1521` | `_compress_active_characters/_compress_settings/_compress_characters/_format_character_line/_compress_text/_compress_recent_chapters/_get_unresolved_plots/_looks_truncated` 全部只是委托到 `BuildContext` / `domain.prose`，生产走的是 `BuildContext`（`app/application/build_context.py:251-345`）→ **测试锁的是旧包装，不是生产路径** |
| 旧 RAG/检索 | `app/memory_manager.py:1574 search_by_keyword`、`:1594 build_smart_context`；`:472/484/549` 弧线摘要与区间摘要 | 生产上下文组装统一走 `BuildContext`；"智能上下文"开关指向的也是这个死方法（§3.8） |
| 图像模型列表 | `app/image_generator.py:323 list_models`（docstring 称"界面下拉框用"） | 界面无下拉框；`img_model` 是文本框（`lifecycle_ui.py:1590`） |
| 整卷名场面 | `app/scene_detector.py:293 detect_for_volume` | 无入口（单章检测已接线） |
| 事件标注 | `app/timeline_store.py:582 annotate` + `app/memory_manager.py:1058 annotate_event` + `app/ports/__init__.py:138 TimelineWriter.annotate` | 三个"给事件补地点/故事时间/弧线"的入口：端口协议 `TimelineWriter` 无实现方/使用方；`annotate` 与 `annotate_event` 仅互相调用，无 UI（docstring 提到"面板按钮"但不存在） |
| 云同步扩展 | `app/cloud_storage.py:1316 sync_novel`、`:303/310/469/607/721/818/948`（`delete_file`/`get_file_info` 及 5 provider 实现）、`:1128 get_provider` | UI 只有上传/下载 |
| 阅读器书签/进度 | `app/reading_manager.py:248 delete_bookmark`、`:262 update_reading_progress`、`:321/327 export/import_bookmarks` | 书签导出/导入被 `reader_ui.py:352-397` 内联重写（§5）；删书签/阅读进度无入口 |
| 角色属性/装备/战斗子功能 | `app/character_system.py:332/337/349/380/387/568/577/596/600/604/608/612/852/859/1062/1069/1078`（18 个） | `character_ui` 只用了核心 CRUD；装备、技能、成就、生死切换、阵营/分类查询、随机武器/技能、`simulate_battle` 全部只有单测 |
| 回炉归档细节 | `app/rework.py:348 by_status`、`:425 read_version`、`:292 archive_dir` | 面板只用 `list_versions`；归档旧版正文无入口 |
| 诊断/可观测扩展 | `app/diagnostic_logger.py:329 export_recent`、`:427 trace_api`；`app/performance_monitor.py:163 get_slow_requests`、`:230 monitor_performance`、`:292 create_prometheus_metrics`；`app/extension_registry.py:176 capability_rows`（docstring："供面板/Agent 展示"）；`app/novel_store.py:211 dump_debug`（docstring："供诊断面板使用"） | 均为"写好了展示/导出侧，但没有消费方" |

### 4.2 测试 / 诊断专用 API（C 类，**有意保留，非缺陷**）

`EventBus.unsubscribe_all` / `subscriber_count` / `has_subscribers`（`bus.py:158-179`）；`PanelHost.is_popped_out` / `popped_out_keys` / `toggle_pop_out` / `current_key` / `built_panels`（`host.py:574-1051`，其中 `toggle_pop_out` 的 docstring 写着"供菜单项/快捷键使用"但两者都没有）；`CharacterUIMixin._delete_character`（`character_ui.py:1299`，注释明写"刻意不接线"）；`reset_plugin_manager`（`plugin_system.py:868`，docstring 注明仅供测试）；`reset_logger`（`diagnostic_logger.py:413`，测试隔离）；`UsageTracker.reset_memory`（`usage_tracker.py:590`）；`LineageRecord.is_root/is_branch`（`domain/lineage.py:183/188`）；`AppConfig.get_float/get_int/get_bool`（`config.py:667-692`）；`BulkRewriter.check_ready`（`bulk_rewrite.py:283`，tests 6 + scripts 1）；`gate_factor_issues`（`writing_presets.py:795`，tests 9 + scripts 2）；`DiagnosticLogger` 的 `func_entry/func_exit/character_event/memory_event/generation_event`（`diagnostic_logger.py:280-325`）。

### 4.3 其他 A 类（有实现、无生产入口）的完整分布

- `app/character_system.py` 18 项；`app/cloud_storage.py` 8 项；`app/memory_manager.py` 4 项；`app/genres.py` 3 项（`add_tag/remove_tag/add_genre_batch`）；`app/format_converter.py:619/625/644`（`ImageManager` 图片路径/列表/插图标记 3 项）；`app/writing_skills.py:258/507/539`（`AntiSlopProcessor.fix_text`、`KnowledgeGraph.add_relation`、`get_relation_chain`）；`app/novel_store.py:155/167`（`append_outline`/`update_outline_chapter`）；`app/writing_presets.py:1399/1413`（`set_auto`/`explain`）；其余单点见附录 A。
- 其中 **优先级最高的 5 项**：`PanelHost.detach_all`（§3.7）、`ForeshadowLedger.abandon/status_counts`（§3.2）、`TimelineStore.annotate`（事件标注无入口）、`NovelAgent.available_tools`（§3.6）、`CloudStorageManager.sync_novel`（增量同步无入口）。

### 4.4 "A 类"里"文档声称有 UI/调用方、实际没有"的清单

| 位置 | docstring 的说法 | 实际 |
|------|-----------------|------|
| `app/ui/panels/host.py:684` | `toggle_pop_out` "供菜单项/快捷键使用" | 无菜单/快捷键（真实入口是页眉按钮 `pop_out`，`host.py:473`） |
| `app/ui/panels/host.py:793/797` | `close_split`"收起右栏"、`set_ratio`"设置主栏宽度占比" | 无任何绑定（仅测试） |
| `app/timeline_store.py:582` | `annotate` "面板按钮不应因数据问题崩掉" | 无面板按钮 |
| `app/image_generator.py:323` | `list_models` "界面下拉框用" | 无下拉框 |
| `app/extension_registry.py:176` | `capability_rows` "供面板/Agent 展示" | 无消费方 |
| `app/novel_store.py:211` | `dump_debug` "供诊断面板使用" | 无诊断面板 |
| `app/diagnostic_logger.py:329` | `export_recent` "用于导出给 AI 分析" | 无调用（`shell_ui._export_log` 导出的是 UI 日志文本） |
| `app/skill_library.py:333` | `rules_by_level` "供面板统计与预览" | 面板未调用 |
| `app/style_dna.py:484` | `format_drift` "质检报告的一段" | 无调用 |

---

## 5. 重复实现 / 重复路径（同一职责两套代码）

| 职责 | 生产在用 | 被绕开/重复的一份 | 备注 |
|------|---------|------------------|------|
| 请求 URL 预览 | `ai_settings_ui._ai_show_url`（`:536-541`，用表单值 `spec.resolved_url(base)`） | `AIClient.preview_url`（`ai_client.py:855-870`，用 `config` + `_resolve_endpoint` 校验） | 行为有差：UI 版不校验、不自动探测；`preview_url` 有 10 处测试 |
| 服务商能力文案 | `ai_settings_ui._ai_apply_capabilities`（`:489-508`） | `describe_capabilities`（`ai_settings_ui.py:62-72`） | 同一个字典拼两句不同的话 |
| 摘要/上下文压缩 | `application/build_context.py:251-345`（`BuildContext._compress_*`） | `novel_agent.py:710-780` 的 8 个委托包装 | 生产只用 BuildContext；测试锁旧包装 |
| `chapter.saved` 载荷 | `chapter_ui._announce_chapter_saved`（`chapter_ui.py:19-33`，内联 dict） | `SaveChapterResult.event_payload`（`application/save_chapter.py:48-58`） | 事件载荷两处拼 |
| 章节文件名 | 27 处硬编码 `chapter_{:04d}.txt`（`generation_ui` / `timeline_ui` / `rework` / `bulk_rewrite` …） | `SaveChapter` 的 `CHAPTER_FILE_FMT`（`save_chapter.py:35`） | 注释宣称"全仓唯一来源" |
| `meta.json` 读写 | `NovelStore.read_meta/update_meta`（`novel_store.py:97-130`，带锁/.bak/事件） | `MemoryManager.get_meta/set_meta`（`memory_manager.py:1509-1536`，裸 `open` + `atomic_write_json`）；`lifecycle_ui.py:545/979/1165` 直写 | 三套读写；`get_meta` 无 `.bak` 回退 |
| `meta.json` 整份写 | `NovelStore.update_meta`（`:116-130`） | `NovelStore.write_meta`（`:106-114`，零调用） | 同一文件内两份写法 |
| 书签导入/导出 | `reader_ui._import_bookmarks/_export_bookmarks`（`reader_ui.py:352-397`，内联，导入不去重） | `ReadingManager.import_bookmarks/export_bookmarks`（`reading_manager.py:321-341`，按 id 去重） | 两套行为不同 |
| 名场面检测 | `SceneDetector.detect`（`toolkit_ui.py:527` / `editor_ui.py:77`） | `NovelAgent` 工具 `detect_scenes` 的 lambda（`novel_agent.py:402-404`，只记一条事件） | 见 §3.5 |
| "刷新当前工具面板" | `PanelHost.refresh()`（`host.py:514` 附近） | `ToolkitUIMixin._refresh_toolkit`（`toolkit_ui.py:149-158`） | 旧入口已零调用 |
| 大纲存放 | `outline.json`（`NovelStore`） | `meta["outline"]`（`MemoryManager.get_meta("outline")`，`novel_agent.py:436`） | 见 §3.3 |
| 事件主题写法 | `TOPIC_*` 常量（多数） | 字符串字面量（`novel_store.py:152/164/182`、`import_panel.py:258`、`rework_panel.py:74`） | 改名无保护 |

---

## 6. 建议的修复顺序（已于 2026-12-18 全部修复，见 §8）

| 顺序 | 项 | 文件 | 预期测试 |
|------|----|------|----------|
| 1 | 一致性检查传全文 + 结果并入审校 | `application/collaboration.py:235` | 第 500 字后命中的规则能出现在审校 issues/日志 |
| 2 | 三个假开关：接线或移除 | `lifecycle_ui.py:1547/1564/1569` | 改配置→行为变化 |
| 3 | 生成链路发 `chapter.saved` 并复用 `SaveChapter`/`event_payload` | `generation_ui.py:462/1410/2010/2298`、`chapter_ui.py:19-33` | 生成后总线收到 `chapter.saved`；面板刷新 |
| 4 | 伏笔 `resolve` 接分析结果 / 或降级文案 | `writing_stages.py:126-150`、`consistency.py:540` | 回收后 `context_block` 不含、`dormant` 不报 |
| 5 | `get_outline` 读 `outline.json`；`detect_scenes` 真检测；`generate_summary` 改名或实现 | `novel_agent.py:398-439` | 工具返回预期内容 |
| 6 | `_on_close` 调 `panel_host.detach_all()` | `shell_ui.py:1255-1259` | 退出路径触发 detach（替身测试） |
| 7 | `timeline_ui.py:661` 改用 `NovelStore.write_outline` | `timeline_ui.py:661` | 分支大纲原子写 + 发 `outline.changed` |
| 8 | 文档漂移（§3.12）与主题常量统一 | 各 1 行 | — |

> 说明：第 4、5 项涉及产品意图（W1 是否要人工结清、工具表是否要给模型），建议先确认再做；其余为纯缺陷修复。

----

## 7. 已核实正常、无需处理的部分（避免误报）

- 21 个面板全部可加载（12 legacy + 9 native，`failures: []`），面板处理器（`_build_*_tool`、`_on_*`、`_show_*`）**全部有调用点**（含跨文件绑定与 legacy 动态绑定）。
- 27 个 Mixin 无重名方法遮蔽（MRO 扫描 0 重复）；模块内/类内无重复 `def`。
- 13 条菜单命令全部在 `NovelWriterApp` 上可解析；UI 回调 77 处有效（4 处误报为控件属性）。
- `SaveChapter` 的落盘规则（非法章号/空内容/空目录拒绝 + 原子写）与 `chapter_ui` 两个保存入口一致。
- `check_all` 去重、`consistency_policy` 阈值按题材覆盖、`review_policy` 的 free/industrial 判定在代码层自洽（只是无 UI 开关）。
- `usage_tracker → ai.usage → usage_ui` 闭环正常（`usage_tracker.py:260` 发布、`usage_ui.py:140` 订阅）；`novel.opened/closed`、`chapter.saved`（手动保存）、`timeline.changed`、`character.changed` 发布/订阅配对正常。
- `auto_detect_scene`（默认 True）→ `_detect_and_prompt_image` → `SceneDetector.detect` 链路正常。
- 懒加载阅读器、面板 `pop_out/pop_in`（页眉按钮 + 窗口关闭协议）链路正常。

---

## 8. 修复记录（2026-12-18，8 项已全部落地）

回归测试：`tests/test_feature_usage_fixes.py`（24 条）。

| 顺序 | 修复 | 落点 |
|------|------|------|
| 1 | 一致性检查改传**全文**；`call_tool` 返回值按报告头部计数解析（新增 `consistency_findings`），有发现时并入 `review["issues"]` + `record_conversation("Tool","consistency")`；工具失败记日志与 `record_conversation("Tool","error")`（不冒充审校问题） | `app/application/collaboration.py:91-121, 262-278` |
| 2 | 三个开关真实生效：`chapters_per_volume` → `MemoryManager(novel_dir, config=...)` 的 `volume_size`（10–500，非法回退 100，卷号/卷摘要/自动汇总统一用它）；`auto_summary=False` → `finalize_chapter` 跳过摘要/全局摘要模型调用、摘要回退 `content[:200]`；`smart_context=False` → `BuildContext(smart=False)` 跳过 `retrieve_relevant` 语义检索 | `memory_manager.py:190,261-270,328-347,450-470,546`；`novel_agent.py:714-731,1372-1392`；`build_context.py:33-57,140-151`；`lifecycle_ui.py:1549-1573,1590-1613` |
| 3 | 生成链 4 条路径统一经 `_save_generated_chapter` → `SaveChapter().execute`（原子写 + 空内容拒绝）+ `chapter.saved` 广播；`_announce_chapter_saved` 载荷复用 `SaveChapterResult.event_payload`；`_save_chapter_silent` 不再丢弃 `ok=False`（记日志并返回） | `generation_ui.py:422-450, 474-479, 1408-1411, 2012-2015, 2296-2300`；`chapter_ui.py:19-34, 123-133` |
| 4 | 情节分析提示词输出 `foreshadowing`（对象数组）+ `resolved`；`_record_foreshadowing` 在入账后调用 `_resolve_foreshadowing`，按 id 或文本匹配 `ForeshadowLedger.resolve()` 结清（埋设章 ≤ 本章、仅 open 条目）；`check_dormant_foreshadow` 的 suggestion 不再指引不存在的"abandoned 标记"入口 | `writing_stages.py:103-107, 126-214`；`consistency.py:540`；`domain/plot.py:39-50` |
| 5 | `_tool_get_outline` 读 `NovelStore(outline.json)`（章号 0 = 全书概览）；`_tool_detect_scenes` 调 `SceneDetector.detect` 返回结构化场景、不再写时间线；`_tool_generate_summary` 有正文时真的调模型生成并保存、无正文时读已存摘要 | `novel_agent.py:398-460, 634-750` |
| 6 | `_on_close` 在 `_flush_performance_report` / `root.destroy` 之前调用 `panel_host.detach_all()`（收尾异常只记 debug，不阻止退出） | `shell_ui.py:1255-1270` |
| 7 | 分支大纲改 `NovelStore(branch_dir, events=...).write_outline(outline)`；分支正文改 `SaveChapter().execute(branch_dir, ...)`（不再裸写，不广播当前作品的 `chapter.saved`）；三处新建元信息改 `NovelStore(...).write_meta(...)` | `timeline_ui.py:661-663, 703-706`；`lifecycle_ui.py:545,979,1165` |
| 8 | 主题常量统一：新增并登记 `TOPIC_NOVEL_META_CHANGED`（`ALL_TOPICS` 11 个），`NovelStore` 改用 `TOPIC_OUTLINE_CHANGED` / `TOPIC_NOVEL_META_CHANGED`；`import_panel` / `rework_panel` 订阅改常量；`bus.py` 注释改为与实际订阅一致；章节文件名统一为 `chapter_file_name()`（14 处硬编码清零，`CHAPTER_FILE_FMT` 成为真正单源）；`_review_context` 改用真实属性 `current_novel_dir`；`_refresh_toolkit` 注释与云同步文案改为"上传/下载" | `events/bus.py:57-101`；`events/__init__.py`；`novel_store.py:36-41,113,128,152,164,182`；`application/save_chapter.py:32-41`；`application/__init__.py`；`generation_ui.py:527-535`；`toolkit_ui.py:149-157,593-606`；`shell_ui.py:91` |

> 未改动的判断：`available_tools()` 仍未交给模型（§3.6 属产品边界，仅把 3 个名不副实的工具实现纠正、`get_outline` 数据源修好，接模型 tool-call 循环不在本轮）；`abandon` 仍无 UI（已把指向它的文案降级）。

---

## 9. 收口（2026-12-20）：工具自主调用 + 事件消费方 + 零引用处置

| 项 | 落地 | 位置 |
|---|---|---|
| Agent 自主选工具（§3.6） | 新增 `application/tool_loop.py`：`format_tools_section` 渲染当前已启用能力的工具表、`parse_tool_calls` 严格解析 `{"tool_calls":[...]}`（普通正文/其它 JSON 不拦截）、`execute_tool_calls` 经 `NovelAgent.call_tool` 受治理执行并截断回灌；`GenerateDraft` 把工具段追加到 Writer system（动态段之后，不破坏缓存前缀）、收到工具指令时执行并回灌结果重新请求（上限 3 轮 × 3 调用，另一次强制出正文；仍输出工具 JSON 则放弃草稿而不是写进正文）；`NovelAgent._stage_deps()` 传入 `available_tools` / `call_tool`。新增 `tests/test_agent_tool_loop.py`（20 条） | `app/application/tool_loop.py`；`app/application/writing_stages.py`（StageDeps + GenerateDraft）；`app/novel_agent.py` `_stage_deps` |
| 四个无订阅主题（§3.9） | 全部由 `PanelHost` 消费：`outline.changed` → 刷新主界面大纲列表（`_refresh_outline_list`）；`config.changed` → 刷新状态栏（`_update_status`）；`foreshadow.changed` → 回收/放弃时写一行运行日志（新增不刷屏）；`biography.generated` → 刷新角色卡片（`_update_char_display`）。应用缺钩子时静默跳过，`detach_all()` 统退订。新增 `tests/test_host_domain_consumers.py`（6 条） | `app/ui/panels/host.py` `_attach_host_events` 及 4 个 handlers |
| 140 项零生产引用处置 | **删除**唯一孤儿 E 类 `IllustrationPanel._tree_widget`（顺带去掉不再使用的 `ttk` 导入）；**保留**其余 139 项（均被测试锁住：C 类为测试/诊断专用 API，A 类为可选/待入口能力，B 类为兼容旧实现，删除会破坏既有契约测试与插件边界；不再新增同类死代码）。2026-12-20 追加：B 类中的 `PromptManager/NOVEL_PROMPTS` 已收编为集中提示词库的门面（见 `docs/PROMPT_ENGINEERING.md`），不再是零引用旧模板 | `app/ui/panels/illustration_panel.py`；`app/prompt_library.py` |
| 文档与产物清理 | README 测试徽章改为实测数量、补「Agent 按需调工具」特性说明；删除过期 `coverage.json`（未跟踪产物）；生成提示词基线更新（+409 字 = 工具表注入） | `README.md`；`tests/test_generation_baseline.py` |

---


## 附录 A：140 项零生产引用函数完整清单（按归类）

> 计数口径：`tests` / `scripts` 列为该标识符在 `tests/` 与 `scripts/` 中出现的 token 次数（同名 token 会重复计数，仅用于区分"只有测试在用"与"完全无人用"）。`附录` 中 A/B/C/D/E 的分类为人工判断（依据 docstring、调用点与产品语义）。
>
> **审计后修复注记**：原 B 类 #22 `PluginManager.all_ai_providers` 与 #23 `PluginManager.all_tools` 已补上生产调用点
> （原表标注 1/0、2/0 次，均来自测试）—— 分别由 `AIClient._build_runtime_registry()`（`app/ai_client.py`）
> 与 `NovelAgent._register_plugin_tools()`（`app/novel_agent.py`）消费，已从零引用清单移除。
> `PluginManager.all_exporters` 同时补上 `capability` 字段，由 `FormatConverter._plugin_exporters()` 消费。
> （故上述两行已从本表移除，B 类现存 33 行；原始审计快照的 140 项计数仍见 §0 与 §9。）

### A. 疑似缺接线 / 无生产入口（有实现，但生产路径触发不到）（67 项）

| # | 位置 | 符号 | tests | scripts |
|---|------|------|-------|---------|
| 1 | `app/ai_client.py:790` | `AIClient.pull_local_model` | 11 | 0 |
| 2 | `app/application/foreshadow_ledger.py:322` | `ForeshadowLedger.abandon` | 4 | 0 |
| 3 | `app/application/foreshadow_ledger.py:357` | `ForeshadowLedger.status_counts` | 1 | 0 |
| 4 | `app/character_system.py:332` | `CharacterProfile.equip_armor` | 2 | 0 |
| 5 | `app/character_system.py:337` | `CharacterProfile.equip_accessory` | 2 | 0 |
| 6 | `app/character_system.py:349` | `CharacterProfile.forget_skill` | 2 | 0 |
| 7 | `app/character_system.py:380` | `CharacterProfile.record_creation` | 2 | 0 |
| 8 | `app/character_system.py:387` | `CharacterProfile.unlock_achievement` | 5 | 0 |
| 9 | `app/character_system.py:568` | `CharacterSystem.mark_death` | 8 | 0 |
| 10 | `app/character_system.py:577` | `CharacterSystem.mark_revival` | 3 | 0 |
| 11 | `app/character_system.py:596` | `CharacterSystem.get_characters_by_category` | 3 | 0 |
| 12 | `app/character_system.py:600` | `CharacterSystem.get_alive_characters` | 4 | 0 |
| 13 | `app/character_system.py:604` | `CharacterSystem.get_dead_characters` | 4 | 0 |
| 14 | `app/character_system.py:608` | `CharacterSystem.get_characters_by_faction` | 2 | 0 |
| 15 | `app/character_system.py:612` | `CharacterSystem.random_promote_minor` | 6 | 0 |
| 16 | `app/character_system.py:852` | `CharacterSystem.delete_custom_weapon` | 2 | 0 |
| 17 | `app/character_system.py:859` | `CharacterSystem.delete_custom_skill` | 2 | 0 |
| 18 | `app/character_system.py:1062` | `CharacterSystem.random_weapon` | 3 | 0 |
| 19 | `app/character_system.py:1069` | `CharacterSystem.random_skill` | 2 | 0 |
| 20 | `app/character_system.py:1078` | `CharacterSystem.simulate_battle` | 14 | 0 |
| 21 | `app/cloud_storage.py:303` | `CloudProvider.delete_file` | 16 | 0 |
| 22 | `app/cloud_storage.py:310` | `CloudProvider.get_file_info` | 1 | 0 |
| 23 | `app/cloud_storage.py:469` | `WebDAVProvider.delete_file` | 16 | 0 |
| 24 | `app/cloud_storage.py:607` | `BaiduPanProvider.delete_file` | 16 | 0 |
| 25 | `app/cloud_storage.py:721` | `QuarkPanProvider.delete_file` | 16 | 0 |
| 26 | `app/cloud_storage.py:818` | `XunleiPanProvider.delete_file` | 16 | 0 |
| 27 | `app/cloud_storage.py:948` | `AliyunPanProvider.delete_file` | 16 | 0 |
| 28 | `app/cloud_storage.py:1316` | `CloudStorageManager.sync_novel` | 19 | 0 |
| 29 | `app/config.py:477` | `AppConfig.profile_snapshot` | 1 | 0 |
| 30 | `app/diagnostic_logger.py:329` | `DiagnosticLogger.export_recent` | 12 | 0 |
| 31 | `app/extension_registry.py:176` | `ExtensionRegistry.capability_rows` | 1 | 0 |
| 32 | `app/format_converter.py:619` | `ImageManager.get_image_path` | 2 | 0 |
| 33 | `app/format_converter.py:625` | `ImageManager.list_images` | 3 | 0 |
| 34 | `app/format_converter.py:644` | `ImageManager.insert_image_marker` | 3 | 0 |
| 35 | `app/genres.py:442` | `GenreRegistry.add_tag` | 16 | 0 |
| 36 | `app/genres.py:464` | `GenreRegistry.remove_tag` | 7 | 0 |
| 37 | `app/genres.py:482` | `GenreRegistry.add_genre_batch` | 3 | 0 |
| 38 | `app/image_generator.py:323` | `ImageGenerator.list_models` | 10 | 0 |
| 39 | `app/memory_manager.py:472` | `MemoryManager.save_arc_summary` | 5 | 0 |
| 40 | `app/memory_manager.py:484` | `MemoryManager.get_arc_summary` | 4 | 0 |
| 41 | `app/memory_manager.py:549` | `MemoryManager.get_chapter_range_summary` | 2 | 0 |
| 42 | `app/memory_manager.py:1574` | `MemoryManager.search_by_keyword` | 11 | 0 |
| 43 | `app/novel_agent.py:518` | `NovelAgent.available_tools` | 4 | 0 |
| 44 | `app/novel_store.py:155` | `NovelStore.append_outline` | 6 | 0 |
| 45 | `app/novel_store.py:167` | `NovelStore.update_outline_chapter` | 3 | 0 |
| 46 | `app/novel_store.py:211` | `NovelStore.dump_debug` | 2 | 0 |
| 47 | `app/novel_toolkit.py:1226` | `WebSearchAdaptEngine.delete_custom_meme` | 8 | 0 |
| 48 | `app/performance_monitor.py:163` | `PerformanceMonitor.get_slow_requests` | 1 | 0 |
| 49 | `app/ports/__init__.py:138` | `TimelineWriter.annotate` | 7 | 0 |
| 50 | `app/reading_manager.py:248` | `ReadingManager.delete_bookmark` | 2 | 0 |
| 51 | `app/reading_manager.py:262` | `ReadingManager.update_reading_progress` | 6 | 0 |
| 52 | `app/rework.py:348` | `ReworkStore.by_status` | 2 | 0 |
| 53 | `app/rework.py:425` | `ReworkStore.read_version` | 5 | 0 |
| 54 | `app/scene_detector.py:293` | `SceneDetector.detect_for_volume` | 6 | 0 |
| 55 | `app/secure_config.py:509` | `SecureConfig.ai_key_profiles` | 3 | 0 |
| 56 | `app/skill_library.py:333` | `Skill.rules_by_level` | 1 | 0 |
| 57 | `app/style_dna.py:484` | `format_drift` | 5 | 0 |
| 58 | `app/timeline_store.py:582` | `TimelineStore.annotate` | 7 | 0 |
| 59 | `app/timeline_store.py:609` | `TimelineStore.ordered_events` | 6 | 0 |
| 60 | `app/ui/panels/host.py:793` | `PanelHost.close_split` | 1 | 0 |
| 61 | `app/ui/panels/host.py:797` | `PanelHost.set_ratio` | 5 | 0 |
| 62 | `app/ui/panels/host.py:1071` | `PanelHost.detach_all` | 11 | 0 |
| 63 | `app/writing_presets.py:1399` | `PresetManager.set_auto` | 6 | 0 |
| 64 | `app/writing_presets.py:1413` | `PresetManager.explain` | 4 | 0 |
| 65 | `app/writing_skills.py:258` | `AntiSlopProcessor.fix_text` | 9 | 0 |
| 66 | `app/writing_skills.py:507` | `KnowledgeGraph.add_relation` | 32 | 0 |
| 67 | `app/writing_skills.py:539` | `KnowledgeGraph.get_relation_chain` | 13 | 0 |

### B. 遗留 / 已被替代（旧实现保留，现行路径不再经过）（原 35 项；已修复 2 项，现存 33 项）

| # | 位置 | 符号 | tests | scripts |
|---|------|------|-------|---------|
| 1 | `app/agent_orchestrator.py:35` | `AgentOrchestrator.run_parallel` | 8 | 0 |
| 2 | `app/agent_orchestrator.py:63` | `AgentOrchestrator.get_metrics` | 2 | 0 |
| 3 | `app/agent_orchestrator.py:82` | `ContextOptimizer.optimize` | 5 | 0 |
| 4 | `app/agent_orchestrator.py:117` | `PromptOptimizer.optimize_prompt` | 3 | 0 |
| 5 | `app/ai_client.py:101` | `_is_transient_error` | 17 | 0 |
| 6 | `app/ai_client.py:424` | `PromptManager.get_prompt` | 4 | 0 |
| 7 | `app/ai_client.py:720` | `AIClient.get_ollama_models` | 10 | 0 |
| 8 | `app/ai_client.py:1419` | `AIClient.chat_stream` | 7 | 0 |
| 9 | `app/ai_client.py:1555` | `AIClient._parse_thinking_response` | 10 | 0 |
| 10 | `app/async_runner.py:182` | `cancellable` | 4 | 0 |
| 11 | `app/async_runner.py:462` | `BackgroundRunner.messagebox_on_error` | 3 | 0 |
| 12 | `app/cloud_storage.py:1128` | `CloudStorageManager.get_provider` | 2 | 0 |
| 13 | `app/extension_registry.py:159` | `ExtensionRegistry.enabled_names` | 1 | 0 |
| 14 | `app/genres.py:358` | `GenreRegistry.all_genres` | 1 | 0 |
| 15 | `app/genres.py:364` | `GenreRegistry.is_custom_genre` | 2 | 0 |
| 16 | `app/memory_manager.py:577` | `MemoryManager.update_character_activity` | 17 | 0 |
| 17 | `app/memory_manager.py:1594` | `MemoryManager.build_smart_context` | 10 | 1 |
| 18 | `app/novel_toolkit.py:975` | `StyleTransferEngine.get_styles` | 1 | 0 |
| 19 | `app/performance_monitor.py:230` | `monitor_performance` | 4 | 0 |
| 20 | `app/performance_monitor.py:292` | `create_prometheus_metrics` | 2 | 0 |
| 21 | `app/plugin_system.py:538` | `PluginManager.all_plugins` | 2 | 0 |
| 22 | `app/providers/base.py:256` | `ChatRequest.with_stream` | 3 | 0 |
| 23 | `app/reading_manager.py:74` | `ReadingManager.get_supported_formats` | 3 | 0 |
| 24 | `app/rework.py:292` | `ReworkStore.archive_dir` | 1 | 0 |
| 25 | `app/secure_config.py:420` | `SecureConfig.get_api_key` | 5 | 0 |
| 26 | `app/secure_config.py:424` | `SecureConfig.set_api_key` | 4 | 0 |
| 27 | `app/secure_config.py:506` | `SecureConfig.has_ai_key` | 2 | 0 |
| 28 | `app/secure_config.py:526` | `get_secure_config` | 3 | 0 |
| 29 | `app/style_dna.py:528` | `_learn_paragraphs` | 10 | 0 |
| 30 | `app/timeline_store.py:348` | `TimelineStore.page_files` | 3 | 0 |
| 31 | `app/toolkit_ui.py:149` | `ToolkitUIMixin._refresh_toolkit` | 1 | 0 |
| 32 | `app/writing_skills.py:740` | `TimeAwareMemory.get_recent` | 1 | 0 |
| 33 | `novel_app.py:141` | `_UnavailableCloudStorage.sync_novel` | 19 | 0 |

### C. 测试 / 诊断专用 API（有意保留，非缺陷）（30 项）

| # | 位置 | 符号 | tests | scripts |
|---|------|------|-------|---------|
| 1 | `app/bulk_rewrite.py:283` | `BulkRewriter.check_ready` | 6 | 1 |
| 2 | `app/character_ui.py:1299` | `CharacterUIMixin._delete_character` | 10 | 0 |
| 3 | `app/config.py:667` | `AppConfig.get_float` | 3 | 0 |
| 4 | `app/config.py:673` | `AppConfig.get_int` | 2 | 0 |
| 5 | `app/config.py:679` | `AppConfig.get_bool` | 4 | 0 |
| 6 | `app/diagnostic_logger.py:280` | `DiagnosticLogger.func_entry` | 5 | 0 |
| 7 | `app/diagnostic_logger.py:293` | `DiagnosticLogger.func_exit` | 2 | 0 |
| 8 | `app/diagnostic_logger.py:310` | `DiagnosticLogger.character_event` | 1 | 0 |
| 9 | `app/diagnostic_logger.py:314` | `DiagnosticLogger.memory_event` | 1 | 0 |
| 10 | `app/diagnostic_logger.py:318` | `DiagnosticLogger.generation_event` | 1 | 0 |
| 11 | `app/diagnostic_logger.py:396` | `DiagnosticLogger.get_log_dir` | 12 | 0 |
| 12 | `app/diagnostic_logger.py:413` | `reset_logger` | 8 | 0 |
| 13 | `app/diagnostic_logger.py:427` | `trace_api` | 4 | 0 |
| 14 | `app/domain/lineage.py:183` | `LineageRecord.is_root` | 3 | 0 |
| 15 | `app/domain/lineage.py:188` | `LineageRecord.is_branch` | 5 | 0 |
| 16 | `app/events/bus.py:158` | `EventBus.unsubscribe_all` | 3 | 0 |
| 17 | `app/events/bus.py:169` | `EventBus.subscriber_count` | 3 | 0 |
| 18 | `app/events/bus.py:173` | `EventBus.has_subscribers` | 5 | 0 |
| 19 | `app/novel_agent.py:721` | `NovelAgent._compress_settings` | 10 | 0 |
| 20 | `app/novel_agent.py:737` | `NovelAgent._compress_characters` | 10 | 0 |
| 21 | `app/novel_agent.py:758` | `NovelAgent._compress_recent_chapters` | 15 | 0 |
| 22 | `app/novel_agent.py:1521` | `NovelAgent._looks_truncated` | 9 | 0 |
| 23 | `app/plugin_system.py:868` | `reset_plugin_manager` | 1 | 0 |
| 24 | `app/ui/panels/host.py:574` | `PanelHost.is_popped_out` | 12 | 0 |
| 25 | `app/ui/panels/host.py:578` | `PanelHost.popped_out_keys` | 6 | 0 |
| 26 | `app/ui/panels/host.py:684` | `PanelHost.toggle_pop_out` | 4 | 0 |
| 27 | `app/ui/panels/host.py:1042` | `PanelHost.current_key` | 4 | 0 |
| 28 | `app/ui/panels/host.py:1049` | `PanelHost.built_panels` | 3 | 0 |
| 29 | `app/usage_tracker.py:590` | `UsageTracker.reset_memory` | 4 | 0 |
| 30 | `app/writing_presets.py:795` | `gate_factor_issues` | 9 | 2 |

### D. 与生产路径重复的实现（生产走了另一份）（7 项）

| # | 位置 | 符号 | tests | scripts |
|---|------|------|-------|---------|
| 1 | `app/ai_client.py:855` | `AIClient.preview_url` | 10 | 0 |
| 2 | `app/ai_settings_ui.py:62` | `describe_capabilities` | 3 | 0 |
| 3 | `app/application/save_chapter.py:48` | `SaveChapterResult.event_payload` | 2 | 0 |
| 4 | `app/memory_manager.py:1523` | `MemoryManager.set_meta` | 10 | 0 |
| 5 | `app/novel_store.py:106` | `NovelStore.write_meta` | 27 | 0 |
| 6 | `app/reading_manager.py:321` | `ReadingManager.export_bookmarks` | 1 | 0 |
| 7 | `app/reading_manager.py:327` | `ReadingManager.import_bookmarks` | 2 | 0 |

### E. 完全无引用（孤儿）（1 项）

| # | 位置 | 符号 | tests | scripts |
|---|------|------|-------|---------|
| 1 | `app/ui/panels/illustration_panel.py:375` | `IllustrationPanel._tree_widget` | 0 | 0 |
