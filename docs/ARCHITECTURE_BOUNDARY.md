# 架构边界约定（P2-2）

本文件明确桌面端与后端的职责边界，冻结其中一端，避免「同一业务两套实现」的持续漂移。

## 结论：以桌面端为主线，后端为可选服务化实现（冻结后端业务扩展）

| 维度 | 桌面端（主线，Source of Truth） | 后端微服务（冻结，仅维护稳定） |
|------|-------------------------------|------------------------------|
| 入口 | `novel_app.py` + `app/` 包 | `backend/ai-service`、`backend/novel-service` |
| 定位 | 面向终端用户的完整产品 | 面向服务器/多用户的可选部署形态 |
| 业务逻辑 | 5-Agent 流水线、记忆系统、角色系统、写作工具 | `generators` / `consistency_checker` / `style_transfer` / `dialogue` / `story_flow` / `finalization` / `vector_store` |
| 迭代策略 | **持续演进**，新功能优先在此实现 | **冻结**：不再做与桌面端的功能对齐；仅接受缺陷修复与安全补丁 |
| 共享代码 | — | `backend/shared/`（两服务共享的 middleware，见 P2-3） |

## 约定细则

1. **新增业务能力只在桌面端实现**。后端不再追平桌面端的新特性，避免双份维护。
2. **后端仅在以下情况改动**：
   - 影响可用性的缺陷修复；
   - 安全漏洞（依赖 CVE、认证/限流/注入等）；
   - 部署与运维（Docker、CI、监控）。
3. **领域概念如需在两端一致**（如小说类型枚举），以后端 `generators` 中的 `NovelType`
   与桌面端 `app/` 中的定义为参照，改动时须同步并在 CHANGELOG 注明。
4. **共享层收敛于 `backend/shared/`**：两端服务共用的 middleware、后续公共配置等统一放此，
   服务侧仅保留薄转发层。

## 单向依赖与分层守卫（2026-12-05 建立，2026-12-15 存量清零）

`app/` 内按层单向依赖，由 `scripts/check_layering.py`（AST 扫描，`preflight` 与 CI 每次都跑）拦截：

| 层 | 不得依赖 |
|---|---|
| `app/domain`、`app/ports` | 面板、适配器、Provider、应用层、`tkinter` |
| `app/application` | 面板、`tkinter` |
| `app/ui/panels` | `ai_client` / `providers` / `storage` / `novel_store` / `memory_manager` / `character_system` 等实现层 |

- 面板只做**输入与展示**：需要读写领域数据时，调用 `app/application/` 下的用例
  （如 `timeline_events.append_extracted_events`、`lineage_meta.write_lineage_record`、
  `layout_store.save_layout`），或由宿主注入的对象（`self.memory` / `self.events`）；
- `scripts/layering_baseline.txt` 记录历史存量并**只减不增**；2026-12-15 已清空为 **0 条**，
  此后任何新的跨层依赖都会直接让 `preflight` 与 CI 变红（无豁免可用）；
- 2026-12-16 面板包整体搬到 `app/ui/panels/`（27 个模块）：旧路径 `app/panels/__init__.py`
  只留一层**同对象**转发（`sys.modules` 别名，不是再导出 —— 再导出会得到第二份模块对象，
  `isinstance` 判假、`registry.register()` 还会因"同一个 key 两个类"抛错）；
  分层规则的包列表**新旧两条路径都保留**，所以"把实现搬回旧目录"同样会被拦住
  （`tests/test_panel_package_move.py` 钉住这两条）；
- 传记的读写函数集中在 `app/biography.py`（`load_biography_json` / `save_biography` /
  `append_story_arcs` 等），面板不再直接 import `app.storage`。

**稳定边界**（被依赖次数最多，**不**做"抽接口再注入"的大改；新增功能只走它们的公开函数，
不要再下沉依赖其内部实现）：`app.storage`（原子写/读备份/文件名清洗）、`app.dialogs`、
`app.async_runner`、`app.ui_style`、`app.ui.panels.registry`（面板注册表）、`app.events`（事件总线）。

## 与之相关

- 优化清单 P2-2（前后端双实现）、P2-3（后端公共层抽取）。
- 若未来决定将后端作为主交付形态，本条约定需重新评审。
- 分层守卫与基线：`scripts/check_layering.py`、`scripts/layering_baseline.txt`、
  `tests/test_layering_guard.py`；对上司评审意见的逐条回应见 `docs/SUPERVISOR_REVIEW_RESPONSE.md`。
