# AI_NovelWriter v3 改造方案：面板化 · 多 API 适配 · 模块整合

> 版本基线：`62bb854`（v2.16.0）｜测试基线：**1391 passed / 0 failed**｜ruff 全绿
> 角色数据基线：286 个角色，`memory/characters.json` sha256 `fdd2d44d…2db056`（49,086 B，286 个角色文件 / 1094 章）
> 线上数据根目录（**不在仓库内**）：`%USERPROFILE%\.ai_novel_writer\novels\<书名>_<id>\`
> —— 复核数据时必须用此路径，仓库里的 `memory/` 不是线上数据。
> 本文所有事实均带 `文件:行号` 证据，来自对 `app/` 全部 50 个模块的实测勘察。

---

## 0. 先说三条会改变方案方向的勘察结论

**① 需求 4「为每种 API 设计各自的调用方法」——功能上已经存在，缺的是规范化。**
`ai_client.py` 里已有 7 个独立适配方法：

| provider | 方法 | 行号 | 请求路径 | 请求体特征 |
|---|---|---|---|---|
| 默认（openai 系） | `_chat_openai` | 722 | `/chat/completions` | 标准 OpenAI 体 |
| ollama | `_chat_ollama` | 763 | `/api/chat` | `options:{temperature,num_predict}` |
| claude | `_chat_claude` | 778 | `/v1/messages` | `system` 顶层字段、`max_tokens` 必填 |
| deepseek | `_chat_deepseek` | 801 | `/chat/completions` | `thinking:{type:enabled}` |
| glm | `_chat_glm` | 943 | `/chat/completions` | `thinking`，强制 `temperature=1.0` |
| qwen | `_chat_qwen` | 983 | `/chat/completions` | `enable_thinking:true` |
| kimi | `_chat_kimi` | 1019 | `/chat/completions` | `thinking:{type,keep}` |

所以本项**不是从零设计，而是把 7 个分支升级为「注册表 + 适配器接口」**。收益见 §4。

**② 「世界线/时间线」也已存在，且可达。**
`timeline_ui._open_timeline`（`timeline_ui.py:20`）弹窗标题就是「世界线 / 时间线」，
入口在 `shell_ui.py:213-217` 按钮，数据在 `novels/<名>/timelines/main.json`，已支持多世界线、分支、分支小说独立创作。
本项是**改造升级**（Toplevel → 面板、双存储打通、补地点/故事内时间），不是新建。

**③ 「合并模块」要克制——已有分层是清晰的，过度合并会破坏它。**
勘察确认 `toolkit_ui.py`（路由）→ `app/ui/panels/*`（UI）→ `novel_toolkit.py`（引擎）是三层正确分层，
`grep "def _build_.*_tool"` 无重复定义。**这三层不应合并。** 真正的重复在别处（§1 有实证清单）。

---

## 1. 支柱一：模块整合与去重（有证据的清单）

### 1.1 真实重复项（建议合并/删除）

| # | 重复项 | 证据 | 处置 | 风险 |
|---|---|---|---|---|
| A1 | **AI JSON 解析双实现** | `parsing.py:396 parse_json_response` vs `novel_agent.py:1919-2036 _parse_json_response`（Strategy 1~5 结构雷同）；后者 `:2015` 还保留 parsing 已修掉的「剔除键含 raw」旧缺陷 | 删 novel_agent 版，6 处调用点（`860,1065,1150,1393,1434,1786`）改调 parsing | 中（核心链路） |
| A2 | **角色原始文本解析双实现** | `parsing.py:332 extract_characters_payload` vs `novel_agent.py:1836-1917 _extract_characters_from_raw`，后者被 `character_ui.py:66` 调用 | 同上收敛 | 中 |
| A3 | **设计令牌两套** | `design_tokens.py:12 DesignTokens.COLORS` 与 `ui_style.py:18 UIStyle.COLORS` 同值异名；`DesignTokens` 在 `app/` 内**零调用**，但在 `tests/` 有 **20 个用例**引用 | ⚠️ **不可删除**（删则 `tests/test_design_tokens.py` 整体 ImportError）。改为**单向派生**：`DesignTokens` 的取值从 `UIStyle` 取，保证单一源，同时保住模块与其公开 API | 低 |
| A4 | **UI 样式绕过令牌** | `font=('微软雅黑'` 硬编码 **372 处 / 23 个文件**（`lifecycle_ui.py:69`、`shell_ui.py:68`、`character_ui.py:54`…）；走令牌的仅 `ui_style.py:4` 处 | 新增 `UIStyle.font(size_key)` + 脚本批量替换，分文件推进 | 低（量大） |
| A5 | **`create_styled_*` 零调用** | `ui_style.py:326/353/369/391` 四个工厂方法全仓仅定义处命中 | **接线**（作为 A4 的落地载体），不删 | 低 |
| A6 | **线程执行器缺失** | 手工 `threading.Thread(` **40 处 / 17 文件**；`agent_orchestrator.py:5,18` 另用 `ThreadPoolExecutor` | 新增 `app/async_runner.py` 统一 | 中高（见 §5 风险） |
| A7 | **原子写被绕过** | 单入口 `storage.py` 已建成，但约 20 文件仍裸写。最危险的是**同一文件被三处各自裸写**：`outline.json` / `meta.json` ← `outline_ui.py:75/93/229/309/354`、`generation_ui.py:99/1404/1429/1611/1848/1859`、`timeline_ui.py:45/402/477/651` | 新增 `NovelStore` 领域级读写层，全部走 storage 原子写 | 中（数据一致性） |
| A8 | **同构对话框 36 处** | `Toplevel(` 36 处，归纳为三类同构：输入框+确定取消 / 列表+编辑 / 只读文本展示 | 抽 `app/dialogs.py` 三个helper | 低 |

### 1.2 死代码审计结论（已 6 类来源逐一实证 · 2026-09-16）

审计覆盖 6 类调用来源：`app/` 内部、`tests/`、`scripts/`、`installer/`、`backend/`、**动态引用**
（`getattr`/`hasattr`/`command=`/反射），并核对 `pyproject.toml:50 testpaths` 的测试收集范围。

#### ✅ 已确认无效并删除（3 项，本轮已执行）

| 已删项 | 原位置 | 判据 |
|---|---|---|
| `CharacterProfile.add_item` | `character_system.py:311` | `inventory` 字段全仓 5 处命中（`143/181/204/312/316`）**全在本类内部**，无任何 UI 或逻辑读取 ⇒ 该方法**零可观察效果** |
| `CharacterSystem.save_all` | `character_system.py:635` | 唯一实现是循环调用**已接线**的 `save_character`（`character_ui.py:847/1016/1109`、`generation_ui.py:1058`）⇒ 纯便捷包装，删除不损任何能力 |
| `CharacterSystem.get_character_summary` | `character_system.py:953` | 方法体 `return self.character.get_summary()`，而 `character_ui.py:764` **已直接调用**同一方法 ⇒ 纯重复包装 |

**删除判据（本轮确立的口径）**：只删「**零可观察面**」的项 —— 即删除后不损失任何**可达**能力。
三者皆满足：无 UI 展示面、无逻辑读取、无测试覆盖、无动态调用可能。

#### ⛔ 经实证**不可删除**（会直接弄坏测试）

| 项 | 证据 | 结论 |
|---|---|---|
| `app/performance_monitor.py` **整模块** | `tests/test_performance_monitor.py:13-17` 直接 import，**16 个用例**（`test_initial_state:28` … `test_create_prometheus_metrics:234`） | 删除 ⇒ 该测试文件 ImportError 全挂 |
| `app/design_tokens.py` **整模块** | `tests/test_design_tokens.py:12` import + 22 处属性访问，**20 个用例** | 同上；且 `pyproject.toml:93` 已列入 coverage omit |

> ❗ 这两条推翻了我先前的直觉判断（「零调用的模块可删」）。**测试也是调用方** ——
> 审计前若不查 `tests/`，会一次性弄坏 36 个用例。这也直接修正了 §1.1 的 A3 处置。

#### ⏸ 零调用但**应保留**（本轮不删，待接线）

这 21 项一律**零调用**，但都具备**可见但无法填写的界面槽位**，删除会让已展示的字段永久为空：

| 分组 | 项 | 保留理由 |
|---|---|---|
| 死亡↔复活（成对） | `mark_death:511`、`mark_revival:520` | `status` 被 `character_ui.py:463` 读取；互相构成唯一语义闭环，只能整对处置 |
| 集合查询族（4 元） | `get_characters_by_category:539`、`get_alive_characters:543`、`get_dead_characters:547`、`get_characters_by_faction:551` | 同族 `get_character_names:481` 已接线；单删破坏族对称。⚠️ 附带发现 `writing_skills_panel.py:188` 调用了**不存在**的 `get_all_characters()` —— 该族本就缺一环 |
| 装备三元组 | `equip_armor:287`、`equip_accessory:292` | `character_ui.py:777-778` **已展示** `armor`/`accessory`，删则永久「无」 |
| 技能对 | `forget_skill:304` | `learn_skill` 已接线、技能列表已展示（`:780`），删则技能只增不减 |
| HP 组 | `heal:324` | 与已接线的 `rest:329`（`character_ui.py:846`）同族 |
| 战斗死簇（链式，不可单删） | `simulate_battle:909` → `take_damage:318`/`record_battle:333`；`random_weapon:893` → `get_all_weapons:864`；`random_skill:900` → `get_all_skills:886`；`random_promote_minor:555` → `promote_character:529` | 其写出的 stats 被**已接线**的 `get_stats_display:956` 展示（`character_ui.py:795`）；删上游会让下游转零调用，删下游必先删上游 ⇒ 只能整簇处理 |
| 其它 | `record_creation:342`、`unlock_achievement:349` | 同上，输出均被 `get_stats_display:967/969` 展示 |

**与项目既定口径一致**：`_delete_character` 是**刻意不接线**的能力，`character_ui.py:807` 有注释说明，
且 `tests/test_character_data_integrity.py:320-322` 断言该注释存在。
⇒ 项目对「未接线能力」的既定态度是**保留并留下断言**，而非删除。

#### 💭 仍需决策（3 项）

| 项 | 说明 |
|---|---|
| `fullscreen_writer._toggle_ai:383` | 三份文档一致记为零调用（`FEATURE_VALUE_ASSESSMENT.md:149` 写「若保留则在工具栏接线，否则删除」，`:235` 标「⏸ 未处理」）。**建议接线**（与 `_toggle_typewriter:107`、`_toggle_preview:159` 同族，后两者均已绑定） |
| `ui_style.create_styled_button:326` / `create_styled_entry:353` / `create_styled_text:369` / `create_styled_listbox:391` | 四个工厂零调用，但构成**完整控件族**，且是 §1.1 A4（372 处硬编码字体）的**落地载体** ⇒ **建议接线，不删** |
| `performance_monitor.PerformanceMiddleware:274` | 模块内零调用（测试未覆盖），是该模块唯一 WSGI 集成点。因模块必须保留，建议保留或改为接入 AI 调用链（§3.5） |

#### 已确认早已删除（无需处理）

`_atomic_json_write`（仅 `tests/test_storage.py:196` 断言其不存在）、`_show_image_prompt_dialog`（全仓零命中）、
`_run_async`（从未实现，仅 `docs/TEAM_IMPROVEMENT_PLAN.md:185` 草案）。

### 1.3 「看似重复实则不同」——不要合并

| 组合 | 判定 |
|---|---|
| `reader_ui.py` ↔ `fullscreen_writer.py` | 只读阅读 vs 可编辑写作，职责不同 |
| `note_ui.py` ↔ `memory_manager.py` | 用户便签 vs AI 摘要/世界观，数据源不同 |
| `panels/summary_mgmt_panel.py` ↔ `memory_manager.py` | 面板是 memory 的视图层，非重复实现 |
| `toolkit_ui.py` ↔ `panels/*` ↔ `novel_toolkit.py` | 路由/UI/引擎三层，**分层的正确形态** |

**唯一确认的「同一职责两实现」**：`editor_ui.py` ↔ `fullscreen_writer.py` 的正文编辑逻辑
（各自一套 Text 编辑 + 字数统计 + 保存 + 右键菜单）→ 抽 `app/text_editor.py` 共用组件。

---

## 2. 支柱二：面板框架 + 主面板联动

### 2.1 现状（决定了改造必须渐进）

- 12 个面板是**无基类的 Mixin**，唯一约定是方法名 `_build_<key>_tool(self)`（`elements_panel.py:7-10` 等）
- 无 `BasePanel`、无 `build()/render()`、**无生命周期钩子**、**无事件总线**（全仓零 `event_generate` / `subscribe` / `_listeners`）
- 分发靠 `toolkit_ui.py:26-49` 的 **12 路 `elif` 链**；UI 靠 `shell_ui.py:577-586` 的 12 个 Radiobutton
- 通信完全靠 MRO 共享同一个 `self`；跨面板联动只有两种土办法：
  `toolkit_ui.py:53-107 _insert_to_chapter(text_widget)` 回写主编辑器、`toolkit_ui.py:118 notebook.select(2)` 跳 tab
- **新增一个面板要改 5 处**：新建文件 + `panels/__init__.py` + `novel_app.py`（import + 继承列表）+ `shell_ui.py:577` + `toolkit_ui.py:26`

### 2.2 目标框架

```
app/ui/panels/base.py          BasePanel 抽象基类 + @register_panel 装饰器
app/ui/panels/registry.py      PANEL_REGISTRY: dict[str, type[BasePanel]]
app/ui/panels/legacy.py        LegacyPanelAdapter —— 把既有 _build_<key>_tool 包装成 BasePanel
app/events/bus.py           EventBus（主题订阅/发布，主线程派发）
```

```python
class BasePanel:
    key: str            # "timeline"
    title: str          # "世界线与时间线"
    category: str       # 分组：创作素材 / 结构分析 / 记忆与摘要 / 世界与世代 / 运维
    order: int = 100

    def __init__(self, app): self.app = app

    # 关键技巧：让既有 12 个面板「一行不改」即可迁移
    def __getattr__(self, name):          # 仅在实例属性找不到时触发
        return getattr(self.app, name)

    def build(self, parent: tk.Widget) -> tk.Widget: ...   # 首次构建
    def on_show(self) -> None: ...                          # 每次显示（替代手工 refresh 调用）
    def on_hide(self) -> None: ...
    def on_event(self, topic: str, payload) -> None: ...     # 联动入口
    def detach(self) -> None: ...                            # 脱离为独立 Toplevel
```

**`__getattr__` 代理是迁移的关键**：既有面板大量直接用 `self.memory` / `self.ai_client` / `self.current_novel_dir`
（如 `memory_viz_panel.py:27`、`bridges_panel.py:51`、`memory_viz_panel.py:18`）。
有了代理，`LegacyPanelAdapter` 可以把它们包成 `BasePanel` 而**完全不改面板内的代码**，
`toolkit_ui.py:26-49` 的 12 路 `elif` 链即可删除，改为查注册表。

**实施状态：✅ 已完成（P4a）** —— 新增文件与本节草案一一对应，另加 `host.py`：

| 文件 | 作用 |
|---|---|
| `app/ui/panels/base.py` | `BasePanel`：`key/title/category/order/description/topics_of_interest` + 生命周期钩子 + `attach_events`；`__init_subclass__` 自动登记 |
| `app/ui/panels/registry.py` | `NATIVE_PANEL_MODULES`（**唯一**原生清单）+ `PanelSpec` + `grouped()` 分组渲染 |
| `app/ui/panels/legacy.py` | `LEGACY_PANEL_SPECS`（12 项）+ `LegacyPanelAdapter`，老面板**一行未改** |
| `app/ui/panels/host.py` | `PanelHost`：容器 / 分组选择器 / 懒建 / `on_show`-`on_hide` 调度 / 暂停 `novel.opened` 刷新 |

`toolkit_ui.py` 的 12 路 `elif` 与 `shell_ui.py:577-586` 的 12 个 Radiobutton **已全部删除**，
改为 `_init_panel_host()` + `registry.grouped()` 渲染 —— 至此「新增面板只需 1 处改动」
（只在 `NATIVE_PANEL_MODULES` 加一行）真正成立，由 `test_no_module_keeps_a_second_panel_module_list` 守着。

**❗对草案的关键补强：代理必须同时代理「写」。**
草案只给了读代理 `__getattr__`。实测 v2 老面板不仅**读**宿主属性，还把控件挂到 `self.X`
（`elements_panel.py:43 self.elem_result = ScrolledText(...)`）并在回调里从 `self.X` 读回（`:66`），
甚至**写**真实应用状态（`chapter_analysis_panel.py:378 self.current_chapter = n`）。
只代理读会让这些控件写进适配器实例、下一轮重建即丢失，且 `self.current_chapter` 不再影响主面板 ——
与 v2 行为不等价。故 `LegacyPanelAdapter` 打开 `proxy_writes=True`，未声明属性一律转发宿主；
只有 `LOCAL_ATTRS = {"app", "tool_content_frame"}` 留在面板自身（每个面板各有一份容器）。

**另一处实测发现（顺手修掉的真 bug）**：`websearch_panel.py` 与 `story_flow_panel.py`
读 `C['input_bg']`，而 `UIStyle.COLORS` **从不定义**该键 ⇒ 构建即 `KeyError`。
v2 里这个异常被 Tk 回调吞掉，表现为「点了没反应 / 面板只画了一半」。
已改为 `C['bg_medium']`，并加 `TestPanelColorTokensExist` 把全部 `C['xxx']` 键锁死。

**测试**：`tests/test_panel_framework.py`（47）+ `tests/test_event_bus.py`（25）+ `tests/test_panel_events.py`（27），
含「注册表覆盖每个 `*_panel.py`」「源码层无第二份面板清单」「颜色令牌存在性」「分发层去硬编码」等回归断言。

### 2.3 事件总线（联动的技术底座）

现有机制无法支撑「面板 ↔ 主面板联动」，必须新建。设计要点：

```python
class EventBus:
    def subscribe(self, topic: str, handler) -> Callable[[], None]: ...   # 返回取消订阅
    def publish(self, topic: str, payload=None) -> None: ...              # 要求在主线程
    def publish_threadsafe(self, topic, payload=None) -> None: ...         # 内部走 root.after(0, ...)
```

**主题用领域事件命名（而非 UI 事件）**：

| 主题 | 触发点 | 联动效果 |
|---|---|---|
| `novel.opened` / `novel.closed` | `lifecycle_ui` 打开/关闭 | 全部面板刷新到新小说 |
| `chapter.saved` | `chapter_ui` 保存、`finalize_chapter` | 时间线抽事件、用量面板更新该章 token、角色面板刷新出现章、记忆可视化刷新 |
| `outline.changed` | `NovelStore.write_outline` | 大纲类面板刷新 |
| `character.changed` | `memory_manager.save_characters` 成功后 | 角色/传记/时间线面板刷新 |
| `timeline.changed` | `memory_manager.add_event` 后 | 时间线面板增量追加 |
| `biography.generated` | 传记生成完成 | 角色卡片显示「已生成传记」徽标 |
| `ai.usage` | adapter 解析到 usage | 用量面板 + 状态栏 |
| `config.changed` | 设置保存 | `ai_client` 重建客户端 |

⚠️ **`publish` 必须在主线程**：Tk 非线程安全，而本仓 40 处 `threading.Thread` 都在子线程里干活。
故提供 `publish_threadsafe`，内部统一 `self.root.after(0, ...)`——与既有做法（`bridges_panel.py:74`）一致。

**实施状态：✅ 已完成（P4a）** —— 9 个主题全部落地且**都有真实发射点**（无「定义了没人发」的空头主题）：

| 文件 | 作用 |
|---|---|
| `app/events/bus.py` | `EventBus` + `EventSink` + `publish_threadaware` + 9 个 `TOPIC_*` + `WILDCARD` |
| `app/events/__init__.py` | 统一转出 |

三处**有意偏离/补强**草案：

**补强一：`EventSink` 门面（草案里没有）。**
草案让调用方直接用 `EventBus.publish`，但那样 40 处后台线程每次发布都会走「改道 + 告警」分支
（`publish` 检测到非主线程 → 转 `publish_threadsafe` → 返回 `-1` 并记日志），日志会被噪声淹没。
`EventSink` 只暴露 `publish(topic, payload)`，内部按**调用线程**选路，于是
`NovelStore(events=…)`（P1 A7 已存在的注入点）与 `MemoryManager.set_event_sink` 拿到的
都是一个安静的鸭子类型出口，与它们的约定（只要求有 `publish`）完全吻合。

**补强二：面板不订阅则不进总线。**
草案设想「面板都订阅通配」。若真这么做，12 个迁移来的老面板会退化为 **12 个永不干活的通配处理器**。
改为显式声明 `topics_of_interest`：迁移面板留空（它们没有 `on_event`，靠 `on_show` 重建），
只有真正需要联动的面板才订阅。**宿主自身**订阅 `novel.opened` 并重建当前可见面板 ——
「换书后旧数据全部失效、当前可见的是谁」这两件事只有宿主知道。

**补强三：`novel.closed` 的载荷显式带旧目录。**
`_announce_novel_opened` 在入口把 `current_novel_dir` 改到新书**之后**才被调用（4 条入口都是这个顺序），
所以订阅方在 `novel.closed` 里读 `app.current_novel_dir` 只会拿到**新**目录。
故载荷里直接带上旧目录，并在 `novel.opened` **之前**发出；
首次打开不凭空冒 `novel.closed`。两条都由测试与端到端冒烟双向锁住。

**线程模型**：主线程 `publish` 同步派发（Tk 回调里立刻看见结果）；非主线程自动改道到 `root.after(0, …)`
并在返回值里报告 `-1`；每个处理器**单独** try/except 并计入 `error_count`，
保证「一个订阅方炸掉」不会让同一事件的其他订阅方收不到。

**测试**：`tests/test_event_bus.py`（25：投递语义 / 异常隔离 / `FakeRoot` 线程模型 / 门面 / 主题常量完整性）+
`tests/test_panel_events.py`（27：写盘后才广播 / 广播异常不影响写盘 / 最小闭环 / 全部接线点的源码级断言）。

### 2.4 三个新面板的具体设计

#### ① 世界线与时间线面板（改造 `timeline_ui`）

**现状**：`timeline_ui.py:20 _open_timeline` Toplevel 弹窗；数据 `timelines/main.json`
`{"name":"主线","events":[],"chapters":[],"branches":[]}`（`:44`）；
分支项 `{chapter,decision,chosen,alternative,story}`（`generation_ui.py:813-819`）；
成章后由 `generation_ui._auto_detect_decisions:708` 自动写入。

**❗ 关键缺陷：两套时间线存储互不关联**
- `novels/<名>/timelines/main.json`（世界线/分支，`timeline_ui.py:39`）
- `novels/<名>/memory/timeline/timeline_%03d.json`（事件流，`memory_manager.py:116,689`）

**改造方案**：
1. 新增 `app/timeline_store.py` 作为**唯一权威**：以 `memory/timeline/` 为事件源，
   合并重建 `timelines/main.json` 的 `events`；`add_event` 后 publish `timeline.changed` 触发增量同步
2. 事件补字段：`location`（地点）、`story_time`（故事内时间）、`arc`、`source`（auto/manual）、`confidence`
   —— 现在 `add_event`（`memory_manager.py:676`）只有 `chapter + timestamp + characters`，**无地点与故事内时间**
3. 从正文抽取事件：复用 `scene_detector.py:191 detect(content)` 的分句能力 + 新增抽取 prompt
   （注意 `scene_detector` 现为配图服务，输出 `text,keyword,type,prompt,...`，需另加事件抽取函数，不要污染它）
4. 四视图：章节轴 / 世界线分支图 / **人物轨迹泳道**（复用 `memory/character_activity.json`）/ 跨代编年史
5. 联动：点击事件 → 主编辑器跳到该章并高亮；点击人物 → 打开传记面板；
   分支节点 → 打开 `timelines/branch_%03d/` 分支项目（`:461-477`）

#### ② 角色传记面板

**现状**：`character_ui.py:219 _generate_character_biography`
→ 字数对话框（`:257-267`）→ 组装 system（角色 1000 字 + 世界观 500 字，`:300-322`）
→ prompt 仅带 `outline[:5]`（`:324`）→ `ai_client.chat`（`:328`）
→ 写 `biographies/<名>_传记.txt`（`:338-341`）
→ `memory.mutate_characters` 回写 `biography`（**截断 500 字**）+ `biography_file`（`:350-357`）

**三处可提升**：
1. **输入太薄**：只用 `char_info` + `outline[:5]`，**完全没用已写的章节正文**。
   改为接入 `memory.retrieve_relevant(角色名)`（`memory_manager.py:392`，倒排索引 RAG）
   + `memory/character_activity.json` 的出现章列表 + 时间线事件
2. **无结构**：只有 txt + 截断 500 字的字段。新增 `biographies/<名>.json`：
   `{name, version, generated_at, provider, model, tokens, sections:[{id,title,content}], arcs:[], sources:{chapters:[], timeline_events:[]}}`
   → 文本文件保留用于导出，JSON 作为结构化源
3. **与 `character_stories/<名>.json` 脱节**（`:862-866` 手工故事线，无 AI）
   → 面板内并列展示「AI 传记」与「手工故事线」，支持把 AI 生成的分段一键转成 story_arcs

**面板形态**：左列角色树（**286 个角色必须支持搜索/筛选**，复用 `category`/`faction`/`importance` 字段）+ 右区传记正文可编辑 + 素材侧栏显示「引用了几章 / 几个事件」
**联动**：订阅 `character.changed` / `timeline.changed`；生成完 publish `biography.generated`

#### ③ 世代传承面板（"小说续写第二代"）

**现状**：`lifecycle_ui.py:674 _create_sequel` 建第二部目录，**只复制 `memory/settings.json` + `characters/`**（`:775-794`）；
meta 记 `is_sequel / original_novel / original_title`（`:758-771`）；另有 `_create_spinoff:815` 同人分支。

**缺失（勘察确认）**：不继承 `arcs/`、`volumes/`、`outline.json`、`timelines/`、`chunks/`；续集起点只有 `sequel_concept.txt`；`original_novel` 仅记录不参与上下文；**无「代」的层级模型**。

**改造方案**：
1. meta 增 `lineage`：
   ```json
   {"generation": 2, "parent_novel": "<dir>", "parent_title": "…",
    "era_gap_years": 20, "inherited": {"characters":true,"settings":true,
    "outline":true,"timeline":true,"memory":true,"plots":true},
    "child_scope": "readonly_parent"}
   ```
2. **继承策略（可勾选，默认全继承）**：
   | 维度 | 现状 | 方案 |
   |---|---|---|
   | 角色 | 复制 | 复制 + 年龄推进（`age += era_gap_years`）；**死亡角色转「已故/传说」状态而非删除** |
   | 世界观 | 复制 | 保持 |
   | 大纲 | ❌ 不继承 | 以父代 `outline.json` 末尾若干章 + `overall.json` 生成续集起点 |
   | 时间线 | ❌ 不继承 | 父代 `timelines/main.json` 作为「前代史」导入，标 `generation: N-1`、**只读** |
   | 记忆 | 仅 settings | 增 `global_summary.txt` + 最后 N 章摘要 + `arcs/` |
   | 伏笔 | 关键词抽取（`novel_agent.py:463-491`） | 结构化继承未回收伏笔清单，作为续集必处理项 |
3. **代际树视图**：第1代 → 第2代 → 同人分支，点击切换当前小说
4. **联动**：切换代 → publish `novel.opened` → 全部面板刷新；时间线面板显示跨代编年史（父代事件灰显）

> 🚨 **硬护栏**：子代**只读**父代目录。`child_scope: readonly_parent` 配合路径白名单，
> 并写测试断言「子代任何写操作不落在父代目录」。这是本次改造中数据风险最高的一处。

**实施状态：✅ 已完成（P4b）** —— 三个面板 + 两个纯逻辑模块落地：

| 文件 | 作用 |
|---|---|
| `app/timeline_store.py` | 时间线统一存储：`memory/timeline/` 为唯一事件源，重建 `timelines/*.json` 的 `events`；四视图数据 + 抽取提示词/解析（纯函数） |
| `app/lineage.py` | 世代传承数据层：代际链、继承计划、年龄推进/死亡转状态、伏笔抽取；**护栏 `guard_child_path`** |
| `app/ui/panels/timeline_panel.py` | 四视图（章节轴 / 世界线分支 / 人物轨迹 / 跨代编年史）+ 同步 + 从正文抽取 |
| `app/ui/panels/biography_panel.py` | 角色树（搜索/筛选）+ 可编辑传记 + 素材侧栏 + RAG 生成 + 结构化 JSON |
| `app/ui/panels/lineage_panel.py` | 代际树 + 继承范围勾选 + 「补齐继承」+ 只读范围标注 |

**登记方式**：只在 `registry.NATIVE_PANEL_MODULES` 加了 3 行 —— 分发层零改动，
这正是 P4a 兑现的「新增面板只需 1 处改动」，由 `test_new_panels_are_reachable_without_dispatch_changes` 守着。

**三处有意偏离草案**：

1. **事件增强字段走 `MemoryManager.add_event` 的**可选参数**，而不是另存一份元数据表。
   草案列了 `location/story_time/arc/source/confidence` 但没说存哪；另存会造成"第三套时间线存储"。
   5 个参数**全部带默认值** ⇒ 既有调用点零改动、老数据零迁移（有专门的兼容测试）。
   人工补字段另给了 `MemoryManager.annotate_event`（走同一把锁与原子写，面板不裸写分页文件）。
2. **世代面板不做"一键创建续集"**，只做"对已存在的子代**补齐继承**"。
   `_create_sequel` 的交互流程成熟且被用户熟悉，另起一套创建逻辑必然分叉
   （典型后果：从菜单建的和从面板建的结果不一样）。
3. **`timeline_ui` 原样保留**。它有"生成分支小说"等重逻辑，破坏性重写收益低于风险；
   本面板是新增视图 + 同步入口，与原弹窗共享同一份数据。

**勘察中发现的既有缺陷（本次一并暴露，未擅自改行为）**：

- ⚠️ **`timelines/branch_%03d/` 是"只写不读"**：`timeline_ui` 会建出带 `chapters/meta.json/...`
  的完整分支子项目（`:460-497`），但**全仓没有任何读取方**。
  → **2026-09-16 已接线**（S6 / `127cbf1`）：分支的 `meta.json` 补 `title` + `lineage`
  （分支与父代**同一代**、仍 `child_scope=readonly_parent`），`app/lineage.discover_branches()`
  成为唯一读取器；时间线面板「世界线 / 分支」视图与世代面板的代际树都能看到它，
  **双击即把它作为作品打开**（走 `BasePanel.open_novel_dir` → 宿主 `_load_novel`）。
  护栏复核：写入分支内部允许、逃逸到父代被拒（分支目录就在父代**内部**，是最容易破的一处）。
- ⚠️ **`update_character_activity` 没有生产调用方**（只有测试调用）⇒ 真实小说里
  `memory/character_activity.json` 基本是空的，"人物轨迹泳道"本来会是一条空视图。
  因此 `character_tracks()` 用**事件源的 `characters` 字段兜底**反推出现章。
  **根因（应当在后续接线）**：成章流程从未调用它，泳道数据等于从未被采集过。
- 🐛 **`_generate_character_biography` 的提示词只用 `outline[:5]`，完全没用已写正文** ——
  本面板的 RAG 版本已替它补上；但**原方法仍在 `character_ui` 里且入口可达**，
  两套生成逻辑并存（后续应收敛为一处，见审计建议）。

**验证**：`tests/test_timeline_store.py`（60）+ `tests/test_lineage.py`（63）+ `tests/test_p4b_panels.py`（55），
含「继承前后父代目录**逐字节快照不变**」与「传记面板**无删除角色入口**」两条硬断言。

> 后续优化见 [`OPTIMIZATION_P4.md`](OPTIMIZATION_P4.md)：面板刷新磁盘读取 48→14 次、耗时 68→22.6 ms，
> 每选一个角色 23→0 次读取（一次取数 + 指纹缓存 + `os.scandir`）。
> 复核发现与既有缺陷见 [`CODE_REVIEW_P4.md`](CODE_REVIEW_P4.md)。

---

## 3. 支柱三：多 API 适配 · 配置完善 · 余额查询 · Token 统计

### 3.1 现状与真实缺陷（必须在重构中一并修掉）

| # | 缺陷 | 证据 | 影响 |
|---|---|---|---|
| P1 | **claude 分支忽略配置的 `api_base`** | `ai_client.py:489-497` 硬编码 `https://api.anthropic.com` | 用户**无法**用中转/代理地址 |
| P2 | **路径拼接隐式且不一致** | deepseek base=`https://api.deepseek.com` → 拼出 `/chat/completions`（无 `/v1`）；openai/mimo/kimi 的 base 自带 `/v1` | 极易配错，且报错难懂 |
| P3 | **`_is_transient_error` 是死代码** | `ai_client.py:74-86`（判据含 `TransportError` 与 `status >= 500`）；真实重试在 `_dispatch_with_retry:918-939`，`:933` 判据**内联**为 `status == 429` | 5xx 与网络错误**不重试**，仅交给既有模型降级链（`FALLBACK_CHAIN:417-432`）；该函数写好的判据从未生效 |
| P4 | **伪 provider 无默认 base_url** | `_detect_provider:864-889` 造出 `glm/qwen/kimi`，但它们**不在** `PROVIDERS`(407-415) 里 | 用户填 qwen 模型名 → 特殊参数发到**别家地址** |
| P5 | **UI 下拉与 PROVIDERS 不一致** | `lifecycle_ui.py:1015` 列表含 `siliconflow/together/groq/dashscope`（无 PROVIDERS 条目，靠 `API_PRESETS:1032-1042` 补），却缺 `mimo/kimi` | 两处手工维护，必然漂移 |
| P6 | **usage 只在 2 条路径解析** | 有：`_chat_openai:740-746`、`_parse_thinking_response:1071-1077`；**无**：`_chat_ollama:763-776`、`_chat_claude:778-799`、全部 `_stream_*` | token 统计缺失 |
| P7 | **无 402/余额/配额概念** | 全仓无 `402`/`balance`/`quota` 分支 | 余额不足时只报一个通用 HTTP 错 |
| P8 | **成本恒为 0** | `AIMetrics:89-128` 有 cost 字段，`chat` 里 `metrics.record(latency)` **未传 cost** | 成本统计形同虚设 |
| P9 | **配置层缺 6 个关键项** | `config.py:9-27` 仅 17 项，**无** `timeout`（超时硬编码 `600.0`/`300.0` 于 `ai_client.py:496,499,504`）/`max_retries`/`thinking_enabled`/`reasoning_effort`；`max_tokens` **UI 不可编辑** | 超时/重试/思考模式全部硬编码 |
| P10 | **`api_key/base/model` 是全局单份** | `DEFAULT_CONFIG` 只有一组 | 切 provider 必须重填密钥，无法并存 |
| P11 | 温度控件重复定义 | `lifecycle_ui.py:1075-1077` 与 `1079-1081`，后者覆盖前者 | 前者永远无效 |

### 3.2 目标架构：Provider 注册表 + 适配器（同时解决需求 3 与 4）

```
app/providers/
├── __init__.py         ProviderRegistry: register / get / list_all / specs()
├── base.py             ProviderSpec(dataclass) + ProviderAdapter(ABC) + Capabilities
├── openai_compat.py    OpenAI 兼容通用适配器（覆盖 openai / deepseek / mimo / kimi /
│                       siliconflow / together / groq / dashscope / custom）
├── anthropic.py        claude（/v1/messages + x-api-key）
├── ollama.py           ollama（/api/chat + prompt_eval_count）
├── reasoning.py        glm / qwen / kimi-thinking 等特殊 thinking 参数
├── balance.py          余额查询适配（按 provider）
└── pricing.py          价目表（可配置，用于成本估算）
```

```python
class AuthStyle(Enum):
    BEARER = "bearer"; X_API_KEY = "x-api-key"; NONE = "none"; CUSTOM = "custom"

@dataclass(frozen=True)
class ProviderSpec:
    key: str; name: str
    base_url: str; default_model: str; models: tuple[str, ...]
    auth: AuthStyle
    chat_path: str                      # "/chat/completions" | "/v1/messages" | "/api/chat"
    base_url_includes_v1: bool          # 显式声明，修掉 P2 的隐式拼接
    supports: Capabilities              # streaming / thinking / usage / balance / json_mode
    default_headers: Mapping[str, str]
    extra_body: Mapping[str, Any]

class ProviderAdapter(ABC):
    spec: ProviderSpec
    def build_request(self, req: ChatRequest) -> PreparedRequest: ...   # 需求 4 的核心
    def parse_response(self, data: dict) -> ChatResult: ...             # text/reasoning/usage
    def parse_stream_chunk(self, line: str) -> StreamDelta | None: ...
    def is_transient(self, exc: Exception) -> bool: ...                 # 修 P3
    def query_balance(self, client) -> BalanceResult: ...               # 默认 NotSupported
```

**收敛工作量**：`_dispatch_chat` 的 elif 链（`900-916`）+ 7 个 `_chat_*`（`722/763/778/801/943/983/1019`）
+ 2 套 `_stream_*`（`678/699`）→ 「查注册表 → 调 adapter」。
`chat()`（`:541`）与 `chat_stream()`（`:664`）**对外签名不变**，53 个调用点无需改动。

**新增一家 API 的成本**：现在要改 4 处（`elif` + `_chat_*` + UI 下拉 + `API_PRESETS`）
→ 之后只需**新建一个 adapter 文件**。

### 3.3 配置项完善（分层 + 多 Profile）

**实施状态：✅ 已完成（P2-4 / P2-5）** —— 下面是最终落地的结构，与本节最初的
草案有两处**有意偏离**，原因写在结构后面。

```jsonc
{
  // 顶层扁平键 = 活跃 Profile 的镜像，v2 的 50+ 处 config.get("model") 零改动
  "api_provider": "deepseek", "model": "deepseek-v4-flash", "temperature": 0.8,
  "timeout": 600.0, "connect_timeout": 10.0, "max_retries": 3,
  "thinking_enabled": true, "reasoning_effort": "high",
  "theme": "light",                       // 与 AI 无关的键照旧扁平存放

  "ai": {
    "schema_version": 2,
    "active_profile": "default",
    "profiles": {
      "default": {                        // ← 迁移时由旧扁平键填充
        "api_provider": "deepseek", "api_base": "https://api.deepseek.com",
        "model": "deepseek-v4-flash", "max_tokens": 4096, "temperature": 0.8,
        "context_window": 32000, "timeout": 600.0, "connect_timeout": 10.0,
        "max_retries": 3, "thinking_enabled": true, "reasoning_effort": "high",
        "balance_url": "", "balance_total_path": "", "balance_currency_path": ""
      },
      "work": { "api_provider": "openai", "api_base": "https://api.openai.com/v1" }
    }
  },

  "ai_keys": { "work": "<Fernet 密文>" }  // 非默认 Profile 的密钥容器（默认档复用顶层 api_key）
}
```

**偏离一：Profile 里不放 `api_key`，密钥另存 `ai_keys.<profile>`。**
草案要求给 `secure_config` 的加密白名单加 `ai.profiles.*.api_key` 通配。落地时发现
有更省事也更安全的分法：Profile 只存**连接参数**，于是整个 `ai.profiles` 段落可以
安心明文落盘（用户能手改、能 diff、能贴给别人排查），而密钥走两条既有路径 ——

- 默认 Profile 复用旧的顶层 `api_key` 字段 → **老用户密钥零迁移**，不存在"迁移把 key 弄丢"的风险；
- 其余 Profile 存于加密容器 `ai_keys.<profile>`（逐项 Fernet 加密）。

好处是不再需要通配白名单（少一类"匹配写错就漏加密"的风险），并能加一条更强的断言：
**`ai.profiles` 下任何一层都不允许出现 `api_key` 字段**（见 `tests/test_config_profiles.py`）。

**偏离二：Profile 用「用户命名」而不是「provider 名」。**
以 provider 命名时，同一个 DeepSeek 的两套账号（个人 / 公司）无法并存 —— 而这恰恰是
多 Profile 最常见的用途。现在 Profile 名由用户起（`default` / `work` / `备用-中转`），
provider 只是 Profile 里的一个字段。

**实施要点**

- **修 P9/P10**：`timeout / connect_timeout / max_retries / thinking_enabled /
  reasoning_effort` 全部落地为配置项并有范围校验；`max_tokens` / `temperature`
  此前"设置页能改、ai_client 硬编码 4096/0.8 从不读"，现已接通（两个入口都读配置）。
  读超时与连接超时**分设**：连接阶段不再吃 600s，域名解析失败不会让界面假死十分钟。
- **修 P5**：设置页 provider 下拉 / 默认地址 / 模型候选**全部由注册表生成**，
  并新增 `ai_settings_ui.py` 承载整页；表单按 `spec.supports` 显隐（ollama 提示无需密钥、
  不支持思考模式的 provider 直接禁用相关控件）。
- 新增三个按钮：**测试连接**（`AIClient.probe_connection`，1 token 的 ping，
  按**表单里刚填的值**测试而不是已保存的值）/ **查询余额** / **请求 URL 预览**
  （由 `ProviderSpec.resolved_url` 直接计算，消除 P2 那类"到底要不要补 /v1"的困惑）。
- 顺手修 P11（删掉重复的温度控件）。
- **迁移幂等 + 先备份**：首次落盘前把旧文件另存为 `config.pre-v3-profiles-<时间戳>.json`；
  顶层扁平键**保留不删**，换回旧版本程序照样能跑。构造 `AppConfig` 本身**不写盘**
  （否则单测会污染开发机上的真实配置），落盘由 `ensure_profiles_persisted()` 在启动时触发。
- **共写一个文件的相互覆盖**（顺手修的隐患）：`AppConfig` 与 `SecureConfig` 同写
  `config.json`，旧实现各自整份回写内存快照 —— 于是"先改主题、再改 API Key"这个
  极常见的操作序列，第二步会把主题连同别的新键一起退回旧值。现在两边都改成
  **先读盘、只覆盖自己负责的键**（`SecureConfig` 只认敏感字段与 `ai_keys`，
  `AppConfig` 只认扁平键与 `ai` 段，`ai_keys` 以磁盘为准透传）。

### 3.4 余额查询（需求 3）—— 必须诚实：**不是每家都有余额接口**

| provider | 余额能力 | 说明 |
|---|---|---|
| **DeepSeek** | ✅ `GET /user/balance` | 返回现金/赠金余额与币种 |
| **Moonshot / Kimi** | ✅ 有余额接口 | 以上线时官方文档为准 |
| **OpenAI** | ❌ 无可用余额 API | 原 `/v1/dashboard/billing/*` 需 session key，不可用于 PAT/API Key。退化为「本会话消耗统计」 |
| **智谱 GLM** | ❌ 无公开余额 API | 显示「该服务未提供余额接口」 |
| **Anthropic** | ❌ 无公开余额 API | 同上 |
| **Ollama** | N/A | 显示「本地模型，无计费」 |
| **siliconflow / together / groq / dashscope** | ⚠️ 多数无 | 逐家核实 |

**设计**：`BalanceResult = {supported, currency, total, granted, topped_up, fetched_at, raw, error}`
- 不支持时 UI **明确显示「该服务未提供余额接口」**，而不是报错或空白（避免用户误以为功能坏了）
- **把余额 URL 与 JSON 取值路径做成可配置项**（`balance_url` + `balance_json_path`）：
  这样即使某家改了接口，用户也能自己填，不必等我们发版 —— 这是本功能长期可用性的关键
- 加 60s 缓存，避免频繁请求触发限流

### 3.5 每章 Token 消耗统计（需求 3）

**实施状态：✅ 已完成（P3）** —— 落地形态与本节草案一致，新增/改动的文件：

| 文件 | 作用 |
|---|---|
| `app/token_estimator.py` | 估算单一来源；另收口「token 窗口 → 字符预算」换算 |
| `app/usage_tracker.py` | `contextvars` 归因 + `usage.jsonl` 追加 + `summary.json` 聚合 + CSV 导出 |
| `app/async_runner.py` | 统一线程执行器（A6）；**在父线程 `copy_context()`** 交给子线程 |
| `app/usage_ui.py` | 「用量统计」面板：按章/按服务/按任务/按模型/价目表 五个子页 + 余额查询 |

两处**有意偏离**草案，都是被实测逼出来的：

**偏离一：`contextvars` 的快照必须在父线程取。**
草案写 `ctx = copy_context(); Thread(target=ctx.run, args=(fn,))`，方向是对的；
实现时先写成「在线程体里调 `copy_context()`」，测试立刻证明那是**无效**的 ——
子线程里拷贝到的是子线程自己那份空上下文，`chapter=N` 全丢（
`tests/test_async_runner.py::TestContextHelpers::test_runner_constructed_inside_child_would_lose_context`
把这条反向固化了）。现在由 `async_runner.context_runner()` 在**调用方线程**完成拷贝。

**偏离二：`usage_tracker.record()` 里"先载入聚合、再追加明细"的顺序是硬要求。**
最初写成「追加明细 → 更新聚合」，结果**每次冷启动的第一条记录都被算两遍**：
聚合为 `None` 时会从 `usage.jsonl` 重建，而重建时明细里已经有本条了，
随后 `_accumulate` 又加一次。修法是把顺序反过来（载入 → 追加 → 累加），
测试从 2× 全绿变为正确（见 `test_writes_jsonl_and_summary` 等 7 个用例）。

**另外补了一处与本需求相邻的真实 bug**：`writing_skills_panel.py:188` 调用
`character_system.get_all_characters()`，而该方法**从未存在** ⇒「更新知识图谱」
必然 `AttributeError`。按 §1.2 的判断（集合查询族缺一环）补齐了该方法，
而不是改调用方；见 `tests/test_character_accessors.py`。

**现状**：`TokenStats`（`ai_client.py:34-71`，含锁 + `get_summary` + `get_display`）是**全局内存累计**；
只在 2 条路径记录（P6）；`shell_ui.py:655-658` 在状态栏显示。
**缺**：按章归因、持久化（重启即失）、估算兜底、成本、耗时关联。

**方案**：

**(1) 归因机制** —— 用 `contextvars.ContextVar`，避免侵入 53 个调用点：
```python
_ctx = ContextVar("anw_usage_ctx", default=None)   # {novel_dir, chapter, task, generation}
```
由 `novel_agent.generate_chapter` 设置 `chapter=N`，UI 面板设置 `task="biography"` 等；
adapter 解析到 usage 时读取该上下文完成归因。

> ⚠️ **必须注意的真实坑**：`contextvars` 在 `threading.Thread` 里**不会继承**父上下文
> （与 asyncio 不同）。本仓有 **40 处手工线程** → 必须写成
> `ctx = contextvars.copy_context(); Thread(target=ctx.run, args=(fn,))`。
> **这正好与 §1.1 A6 的 `async_runner` 合并解决**——统一执行器内做好 `copy_context`，
> 40 处调用点自动获得正确的归因上下文。一次改造同时完成「减少重复」与「统计可用」。

**(2) 持久化**：
```
novels/<名>/usage/usage.jsonl     # 追加式明细，每行一条调用记录
novels/<名>/usage/summary.json    # 聚合（走 storage 原子写）
```
记录字段：`{ts, provider, model, chapter, generation, task, prompt_tokens, completion_tokens,
total_tokens, estimated, latency_ms, cost, cost_currency}`

**(3) 估算兜底**（P6 的 provider 不返回 usage 时）：
新增 `app/token_estimator.py`。现状只有 `len(context)//2`（`agent_orchestrator.py:122`）+ `context_window//3`（`novel_agent.py:293`），
过于粗糙（中文场景 `len//2` 会明显低估）。
改进：**汉字数 × 1.6 + 非汉字字符数 ÷ 4**（中英混排更准），并**统一**上述三处散落估算。
**不建议引入 tiktoken**：只覆盖 OpenAI 系、会增大打包体积（当前 EXE 19MB，spec 里已 `excludes` numpy 等）。
用估算 + `estimated: true` 标记，UI 上区分「实测/估算」，成本计算对估算值降权提示。

**(4) 成本（修 P8）**：`app/providers/pricing.py` 价目表（**用户可编辑**，UI 标注「默认价目可能过期」），
`cost = prompt_tokens × in_price + completion_tokens × out_price`，接回 `AIMetrics`。

**(5) 展示**：新增「用量统计」面板
- 按章表格：章号 / 实测·估算 / prompt·completion / 模型 / 耗时 / 成本
- 按 provider、按任务类型（大纲 / 正文 / 审校 / 传记 / 摘要）分布
- 章节列表每章旁显示 token 徽标
- 导出 CSV

**(6) 复用 `performance_monitor`**：把零调用的 `performance_monitor.py` 接入 AI 调用链补「耗时/百分位」维度（见 §1.2）。

---

## 4. 支柱四：每种 API 各自的调用方法（落地形态）

**核心结论：不做"每家有各自一套代码"的散装实现，而是「统一接口 + 独立实现」——接口统一才可维护，实现独立才够灵活。**

| 层面 | 统一（所有 provider 共用） | 独立（每个 adapter 自己实现） |
|---|---|---|
| 入口 | `AIClient.chat()` / `chat_stream()` 签名不变 | — |
| 请求 | 重试/退避/超时/日志/用量归因框架 | `build_request()`：URL 路径、鉴权头、请求体字段、参数改名 |
| 响应 | 归因、持久化、统计、UI 展示 | `parse_response()`：取文本、取 reasoning、取 usage |
| 流式 | 分片循环、缓冲、错误处理 | `parse_stream_chunk()`：SSE 格式差异 |
| 错误 | 统一异常类型与用户提示 | `is_transient()`：哪类错误值得重试 |
| 能力 | 能力查询 API | `spec.supports`：声明式声明 |

**7 家迁移对照（现有 → 目标）**：

| provider | 现有实现 | 目标 adapter | 迁移中要修的 |
|---|---|---|---|
| openai 系 | `_chat_openai:722` | `OpenAICompatAdapter` | 路径显式化（P2） |
| deepseek | `_chat_deepseek:801` | `OpenAICompatAdapter` + `extra_body` | 补 `/v1` 语义（P2） |
| mimo / kimi | 无专属方法（走默认） | `OpenAICompatAdapter` | 纳入注册表（P4） |
| siliconflow / together / groq / dashscope | 仅 `API_PRESETS:1032` | `OpenAICompatAdapter` | 从 UI 常量升为注册表条目（P5） |
| claude | `_chat_claude:778` | `AnthropicAdapter` | **尊重 `api_base`（P1）** + 解析 usage（P6） |
| ollama | `_chat_ollama:763` | `OllamaAdapter` | 解析 `prompt_eval_count`/`eval_count`（P6） |
| glm | `_chat_glm:943` | `ReasoningAdapter(glm)` | 纳入注册表（P4） |
| qwen | `_chat_qwen:983` | `ReasoningAdapter(qwen)` | 纳入注册表（P4） |
| kimi-thinking | `_chat_kimi:1019` | `ReasoningAdapter(kimi)` | 与 `kimi` 统一为一家多模式 |

---

## 5. 实施路线图（5 期，每期独立可交付、可回滚）

| 期 | 内容 | 交付物 | 验收标准 | 风险 |
|---|---|---|---|---|
| **P0** 护栏先行 | 固化基线；新增数据安全测试 | 基线脚本 + 角色 sha256 断言 + 跨代只读断言 | 基线可一键复跑 | 无（不改代码） |
| **P1** 去重 | A1 A2 A3 A7(最小集) A8 | 删除双解析、统一 outline/meta 写盘、令牌单一源 | 1391 全绿 + ruff + 角色 sha256 **不变** | 中 |
| **P2** 多 API 底座 | §3.2 注册表 + 7 家迁移 + §3.3 配置分层 | `app/providers/` + 配置迁移器 + 设置页重构 | 每个 adapter 有单测；打包成功；**修掉 P1–P5、P9–P11** | 中高 |
| **P3** 用量与余额 | §3.4 + §3.5 + `async_runner`(A6) | usage.jsonl + 估算器 + 价格表 + 用量面板 + 余额适配 + 接入 performance_monitor | 真实跑一次生成 → `usage.jsonl` 有该章记录；实测/估算标记正确 | 中 |
| **P4a** 面板框架与事件总线 | §2.2 + §2.3 + 12 老面板迁移 | `app/ui/panels/` + `app/events/` | ✅ **已完成**：新增面板只剩 1 处改动（`NATIVE_PANEL_MODULES`）；全量 1971 测试通过 + ruff 全绿 + Tk 端到端冒烟通过 | 中高 |
| **P4b** 三个新面板 | §2.4 ①②③ | `timeline_store.py`+`timeline_panel.py` / `biography_panel.py` / `lineage_panel.py` | ✅ **已完成**：四视图 + 结构化传记 + 代际继承；跨代只读护栏有「父代逐字节不变」断言 | 中高 |
| **P5** 样式与对话框收敛 | A4 A5 A7(余下) + 面板 detach | 字体令牌化、`create_styled_*` 接线、dialogs.py、独立窗口 | 无字面 `font=` 断言；UI 冒烟通过 | 低 |

**建议顺序理由**：P1 先做——它降低后续所有改动的心智负担且风险低；P2/P3 同属 AI 层，一起做可避免两次改动 `ai_client.py`；P4 最后做，因为它依赖 P3 产出的用量数据来展示联动效果。

---

## 6. 风险与护栏

### 🚨 数据安全（最高优先级）

| 风险 | 护栏 |
|---|---|
| **角色名被删除**（项目硬约束） | 所有新面板**不提供删除角色名的入口**；跨代继承中死亡角色转 `status=deceased` 而非删除；一切角色写操作走 `mutate_characters`（`memory_manager.py:845`，锁内读-改-写）；新增 sha256 回归测试 |
| **子代污染父代** | `child_scope: readonly_parent` + 路径白名单 + 测试断言「子代写操作不落在父代目录」 |
| **角色闸门被绕过** | 三道闸门（`memory_manager.py:756-791`）与 V4 抛错（`novel_agent.py:1283-1287`）不动；新功能若走 `save_characters` 必须理解闸门语义 |
| **配置迁移丢密钥** | 迁移前备份 `.config`；幂等；旧键保留读取可回滚；加「落盘无明文」断言 |
| **大纲/元数据并发覆盖** | A7 统一到 `NovelStore` 原子写 + 版本号 |

### ⚠️ 技术风险

1. **40 处线程改造**（A6）：4 类行为差异（`generation_ui.py:392/416/1924` 弹窗 / `toolkit_ui.py:105` 仅日志 / 静默 / 进度回调形态各异）
   → **先在 3 个低风险文件试点**，再批量。
   ❗ `fullscreen_writer.py:338/529` **在子线程内直接操作 Tk 组件**才 `after` —— 这是真实的线程安全 bug，
   改造中应修正，但**会改变行为**，需单独评估与回归。
2. **`contextvars` 不跨线程**：必须 `copy_context()`（§3.5），否则 40 处线程内的用量全部归因失败。
3. **打包**：新增 `app/providers/`、`app/events/`、`app/dialogs.py` 需同步更新
   `installer/novel_app.spec` 的 `hiddenimports`；`build.bat` 已可自动探测解释器（`62bb854`）；
   不引入 tiktoken 等重依赖以免 EXE 膨胀。
4. **1391 个测试**是本次改造最重要的安全网 —— 每期结束必须全绿，且 `ruff` 无新增告警。
5. **UI 回归**：面板框架改造涉及 `shell_ui.py:577` / `toolkit_ui.py:26` 两个高频路径，
   需人工冒烟（12 个老面板逐个点开）。

---

## 7. 测试策略

| 层次 | 内容 |
|---|---|
| **Adapter 单测** | 每个 provider：请求 URL 与鉴权头正确、请求体字段符合该家规范、响应解析（文本/reasoning/usage）、流式分片、`is_transient` 判据、余额能力声明 |
| **行为等价性** | A1/A2 解析器迁移用「同一批真实 AI 返回样本 → 新老实现输出逐字节相同」验证（延续项目既有的 AST/逐字节比对思路） |
| **数据安全** | 角色 sha256 不变、跨代只读、配置迁移幂等、密钥不明文、子代不写父代 |
| **事件总线** | 订阅/取消订阅、主线程派发、`publish_threadsafe` 在子线程调用后 UI 正确更新 |
| **用量统计** | 归因到正确章/任务、估算标记、usage.jsonl 追加与聚合一致性、重启后不丢失 |
| **端到端** | 一次「生成章节 → 保存 → 联动更新（时间线/用量/角色/记忆面板）」完整链路 |

---

## 8. 已确认的决策（2026-09-16 用户确认）

| # | 决策点 | 确认结果 | 对方案的影响 |
|---|---|---|---|
| 1 | 面板容器形态 | **保持左侧分组列表**（不升级二级 Notebook） | §2.2 保留 `tool_content_frame` 单区容器；`BasePanel.category` 用于**分组小标题**，不改容器结构 |
| 2 | 续写第二代继承范围 | **用户可自选，默认全继承** | §2.4③ 的继承勾选面板成为必需项；`meta.lineage.inherited` 默认全 `true` |
| 3 | `max_tokens` 编辑 | **放开编辑 + 建议区间提示** | §3.3 表单新增 `max_tokens` 输入 + 区间校验与提示文案（见下） |
| 4 | 价目表来源 | **内置数据 + 界面标注价格可编辑**，且须联网查证后填入 | §9 给出已查证价目表；`pricing.py` 内置该表，UI 明示可编辑 |
| 5 | 死代码处置 | **全面排查、逐项确认、仅删确认无效者** | §1.2 已完成审计：**删 3 项、保留 21 项、2 个模块不可删**；余 3 项待接线 |

### 决策 3 的落地细节：`max_tokens` 建议区间

| 场景 | 建议值 | 说明 |
|---|---|---|
| 中文小说单章正文 | 4096 ~ 8192 | 常见 2000~4000 字一章；中文约 1.6 token/汉字 ⇒ 8000 字约 12800 token |
| 大纲 / 摘要 / 审校 | 2048 ~ 4096 | 输出结构化，通常不需要大额度 |
| 角色传记（长文） | 8192 ~ 16384 | 与现有 `MAX_BIO_TOKENS=16000`（`character_ui.py:29`）对齐 |
| 危险阈值 | **> 32768** | 多数 provider 单次输出上限远低于此；且部分模型按输出计费，费用会显著上升 |

UI 文案建议：「超过 32768 可能超出所配模型的输出上限而请求失败；该值直接决定单次调用可生成的长度，
并按输出 token 计费，请按需设置。」

---

## 9. 内置价目表（2026-09-16 联网查证）

> 全部价格为**每百万 tokens**。`官方` = 厂商定价页；`聚合` = 第三方汇总站（置信度较低）。
> 该表将作为 `app/providers/pricing.py` 的内置数据，**并在 UI 上明示「内置默认值，可能变动，可编辑」**。

### 9.1 DeepSeek（官方 · CNY）
来源：`api-docs.deepseek.com/zh-cn/quick_start/pricing`

| 模型 | 输入(缓存命中) | 输入(未命中) | 输出 |
|---|---|---|---|
| `deepseek-v4-flash` | 0.02 | **1** | **2** |
| `deepseek-v4-pro` | 0.025 | **3** | **6** |

> ⚠️ `deepseek-chat` 与 `deepseek-reasoner` 已于 **2026-07-24** 弃用（分别对应 v4-flash 的非思考/思考模式）。

### 9.2 OpenAI（聚合 · USD）
来源：`help.openai.com` 费率表 + 多个聚合站（2026-05 ~ 08 快照）

| 模型 | 输入 | 输出 |
|---|---|---|
| `gpt-4o` | 2.50 | 10.00 |
| `gpt-4o-mini` | 0.15 | 0.60 |
| `gpt-4.1` | 2.00 | 8.00 |
| `o4-mini` | 1.10 | 4.40 |

### 9.3 Anthropic Claude（官方 · USD）
来源：`platform.claude.com/docs/en/about-claude/pricing`

| 模型 | 输入 | 输出 | 缓存命中 |
|---|---|---|---|
| `claude-sonnet-5` | **2** | **10** | 0.20 |
| `claude-opus-5` | 5 | 25 | 0.50 |
| `claude-sonnet-4-6` | 3 | 15 | 0.30 |
| `claude-haiku-4-5` | 1 | 5 | 0.10 |
| `claude-fable-5` / `claude-mythos-5` | 10 | 50 | 1.00 |

> Sonnet 5 的 `$2/$10` 原为限时价，官方已确认**转为标准价**，原定 9/1 的涨价取消。

### 9.4 Moonshot Kimi（官方+聚合 · USD · 国际站）
来源：`api.moonshot.ai` 定价页 + 聚合站

| 模型 | 输入 | 输出 | 缓存命中 |
|---|---|---|---|
| `kimi-k3` | **3** | **15** | 0.30 |
| `kimi-k2.6` | 0.95 | 4 | — |
| `kimi-k2.5` | 0.60 | 3 | — |

> ⚠️ **存在来源冲突**：有聚合站报 K2.6 为 `$0.60/$2.50`，与主流来源的 `$0.95/$4.00` 不一致。
> 且**国内站以 CNY 计价、与国际站价格不同**。落地前需以官方站复核，并标 `confidence: aggregate`。

### 9.5 智谱 GLM（官方 · CNY）
来源：`docs.bigmodel.cn/cn/guide/start/pricing`

| 模型 | 输入 | 缓存命中 | 输出 |
|---|---|---|---|
| `glm-5.3` | 8 | 2 | 28 |
| `glm-5.3-flash` | 0.8 | 0.23 | 2.8 |
| `glm-5.2` | 8 | 2 | 28 |
| `glm-4.7-flash` | **免费** | 免费 | **免费** |

> 💡 智谱官方明确写出「**Token 与汉字换算比例约为 1:1.6**」——
> 这正好为 §3.5 的估算系数「汉字 × 1.6」提供了官方依据（原方案该系数是我基于经验取的，现已有出处）。

### 9.6 阿里云百炼 Qwen（官方 · CNY · **阶梯计费**）
来源：`help.aliyun.com/zh/model-studio/model-pricing`

| 模型 | 输入区间 | 输入 | 输出 |
|---|---|---|---|
| `qwen3.7-max` | 0 < Token ≤ 1M | 12 | 36 |
| `qwen3-max` | ≤ 32K / 32–128K / 128–256K | 2.5 / 4 / 7 | 10 / 16 / 28 |
| `qwen3.7-plus` | ≤ 256K | 2 | 8 |
| `qwen-plus` | ≤ 128K | 0.8 | 2 |

> ⚠️ **阶梯计费**：单价取决于**单次请求的输入 token 总量**，且该请求的全部 token 按对应档位结算。
> 一个扁平的 `(输入价, 输出价)` 二元组**无法表达** Qwen 的定价 —— 这是价目表数据模型的硬约束（见 §9.9）。

### 9.7 小米 MiMo（官方 · CNY/USD 双币种）
来源：`platform.xiaomimimo.com/docs/zh-CN/price/pay-as-you-go`（更新 2026-08-06）

| 模型 | 国内 输入(未命中) | 国内 输出 | 海外 输入 | 海外 输出 |
|---|---|---|---|---|
| `mimo-v2.5-pro` | ¥3.00 | ¥6.00 | $0.435 | $0.87 |
| `mimo-v2.5` | ¥1.00 | ¥2.00 | $0.14 | $0.28 |

### 9.8 聚合/托管平台

| 平台 | 模型 | 输入 | 缓存 | 输出 | 来源 |
|---|---|---|---|---|---|
| SiliconFlow | `deepseek-ai/DeepSeek-V4-Flash` | $0.13 | $0.028 | $0.28 | 官方 blog |
| SiliconFlow | `zai-org/GLM-5.3` | $1.40 | $0.26 | $4.40 | 官方 blog |
| Groq | `openai/gpt-oss-120b` | $0.15 | — | $0.60 | `console.groq.com/docs/models` |
| Groq | `openai/gpt-oss-20b` | $0.075 | $0.0375 | $0.30 | 同上 |
| Groq | `qwen/qwen3.6-27b` | $0.60 | — | $3.00 | 同上 |
| Groq | `llama-3.3-70b-versatile` | $0.59 | — | $0.79 | 同上 |
| Together | `Qwen3.6-Plus` | $0.50 | — | $3.00 | **聚合，置信度低** |
| Ollama | 本地模型 | — | — | — | 无计费，UI 显示「本地模型」 |

### 9.9 ⚠️ 由查证得出的四条数据模型结论（重要）

单纯的两列表格（输入价 / 输出价）**不足以表达真实定价**，`pricing.py` 必须支持：

1. **缓存价独立**：DeepSeek / Anthropic / GLM / MiMo / SiliconFlow 都区分 cache-hit 与 cache-miss，价差可达 **50 倍**（DeepSeek 0.02 vs 1 元）
2. **阶梯计费**：Qwen 按单次请求输入长度分档（§9.6），需 `tiers` 结构
3. **币种**：CNY（DeepSeek/GLM/Qwen/MiMo 国内）与 USD（OpenAI/Anthropic/Kimi 国际/SiliconFlow/Groq）混用
4. **部署区域**：**同一模型不同区域价格不同** —— Kimi 国内/国际、MiMo 国内/海外、Qwen 中国内地/全球/国际/欧盟

```python
@dataclass(frozen=True)
class PriceTier:
    max_input_tokens: int | None      # None = 最后一档
    input: float
    output: float

@dataclass(frozen=True)
class ModelPrice:
    provider: str
    model: str
    currency: str                     # "CNY" | "USD"
    input: float
    output: float
    cached_input: float | None = None
    tiers: tuple[PriceTier, ...] = ()          # 阶梯（Qwen 类）
    region: str = "default"                    # cn / global / international / eu
    source_url: str = ""
    verified_at: str = ""                      # "2026-09-16"
    confidence: str = "official"               # official | aggregate | unverified
    editable: bool = True                      # UI 必须可编辑
```

**UI 必须呈现的三件事**：① 标注「内置默认价，可能变动」② 提供编辑入口 ③ 显示 `verified_at` 与来源链接，
让用户自行判断是否已过期。成本计算对 `confidence != "official"` 或估算的用量值加提示标记。

### 9.10 附带发现：内置模型名已有过时项

查证时发现 `ai_client.py:407-415 PROVIDERS` 里的内置模型名有 3 处已过时，建议 **P2 一并更新**：

| provider | 内置模型名 | 现状 |
|---|---|---|
| claude | `claude-sonnet-4-20250514`、`claude-3-5-sonnet-20241022` | 均属**已退役世代**（官方定价页已不列，Sonnet 4 仅 Bedrock/GCP 可用） |
| deepseek | `deepseek-chat` | **2026-07-24 已弃用** |
| kimi | `moonshot-v1-128k` | V1 世代，官方标注 being retired |

⇒ 注册表化（§3.2）时应同时刷新内置模型清单，并在 UI 提示「该模型名可能已停用」。

---

## 附：一页速览

```
需求①整合去重 ──→ §1：8 项真实重复（含 outline/meta 三处裸写、40 处手工线程、双 JSON 解析）
                  + 明确「哪些看似重复实则不同、不要合并」

需求②面板联动 ──→ §2：BasePanel + 注册表 + __getattr__ 代理（老面板零改动迁移）
                  + EventBus 领域事件（现完全不存在，是联动的必要前提）
                  + 3 个新面板：世界线时间线（改造 timeline_ui，打通两套存储）
                                角色传记（接入 RAG 与时间线，结构化 JSON）
                                世代传承（补齐大纲/时间线/记忆/伏笔继承 + 只读父代护栏）

需求③适配/配置/余额/用量 ──→ §3：注册表替代 elif 链；配置分层多 Profile；
                  余额能力矩阵（诚实标注哪些家没有接口）+ URL 可配置；
                  token 归因（contextvars + copy_context）+ usage.jsonl + 估算 + 成本

需求④各 API 独立调用方法 ──→ §4：已存在 7 个 _chat_*，本项是「统一接口 + 独立实现」的规范化，
                  新增一家 API 从改 4 处 → 新建 1 个文件
```
