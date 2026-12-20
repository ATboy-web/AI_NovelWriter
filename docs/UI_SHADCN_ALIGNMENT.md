# shadcn/ui 设计令牌对齐说明（2026-12-20）

参考：[shadcn-ui/ui](https://github.com/shadcn-ui/ui) 与官方 Theming 文档（语义令牌、双色成对、radius 刻度、
深浅主题同令牌覆盖）。本项目是 Tkinter 桌面端，无法直接复用 React 组件，因此采用**设计令牌 + 组件密度参数**
的方式全面对齐其设计语言，并作为默认主题接入既有三主题换肤体系与移动端令牌同步。

## 1. 令牌映射（`app/theme_system.py` → `UIStyle.COLORS`）

| shadcn token（dark neutral） | 本项主题键 | 取值（hex 化） | 说明 |
|---|---|---|---|
| `background` / `foreground` | `bg_dark` / `text_primary` | `#09090b` / `#fafafa` | zinc 最深底 + 近白正文 |
| `card` / `card-foreground` | `bg_card` / `text_primary` | `#18181b` | 卡片表面 |
| `secondary` / `muted` | `bg_hover`、`border`、`bg_medium` | `#27272a` / `#2a2a30` / `#101012` | 二级表面、默认边框、中层底 |
| `muted-foreground` | `text_muted` / `text_secondary` | `#a1a1aa` / `#d4d4d8` | 占位/辅助与次级文本 |
| `primary` / `primary-foreground` | `accent` / 按钮白字 | `#1d4ed8` | 蓝 700 填充，白字 6.7:1、金字 4.78:1（满足既有可读性守卫） |
| `accent`（hover/active 表面） | `accent_hover` / `accent_bg` | `#2563eb` / `#172554` | 主按钮悬停、主色浅背景 |
| `ring` | `accent_light`＝`border_focus` | `#bfdbfe` | 焦点环；与既有三主题一样保持同值以支持无歧义换肤映射 |
| `destructive` | `error`（填充） / `error_text`（文字） | `#dc2626` / `#f87171` | 语义填充跨主题恒定，文字变体按对比度调亮 |
| `border` / `input` | `border` / `border_light` | `#2a2a30` / `#3f3f46` | 细边框（1px） |
| `chart-1..5` | `accent/success/warning/error/info` 族 | — | Tk 端无图表令牌位，沿用语义色族 |

组件密度（`STYLE_PARAMS["shadcn"]`）：`primary_pad (16, 8)`、`secondary_pad (12, 6)`、`ghost_pad (10, 5)`、
`tab_pad (16, 8)`、`entry_pad (8, 6)`、`borderwidth 1`、`tree_row_height 28` —— 对齐 shadcn 的紧凑水平节奏
与"细边框 + 明确 hover 面"。

## 2. 已落地接线

- `app/theme_system.py`：新增 `shadcn` 主题（第 4 套），设为 `DEFAULT_THEME`，补齐 `THEME_META`、`STYLE_PARAMS`；
  同步更新文档字符串中的主题表。
- `app/config_defaults.py`：新配置默认 `theme = "shadcn"`；旧配置文件里显式写的 `cyberpunk/wasteland/mechapunk` 保持原样生效。
- `app/ui_style.py`：`COLORS` 初值改为派生自 `theme_system.THEMES[DEFAULT_THEME]`（去掉重复字面量），
  `apply_theme()` / `theme_switch` 自动按新旧调色板映射换肤（含语义文字变体、悬停引用、Text tag、Canvas 图元）。
- `app/lifecycle_ui.py`：设置页主题下拉由 `THEME_IDS` 动态生成，自动出现「极简中性」并即时预览；
  "保存配置"才落盘、取消回滚的既有机制不变。
- 移动端：`scripts/sync_theme_tokens.py` 重新生成 `ThemeTokens.kt`（含 `shadcn` 调色板与默认主题），
  跨端逐值一致守卫（`tests/test_theme_system.py::TestCrossPlatformSync`）继续钉住。
- 可读性：`text_*` 与 `*_text` 在全部背景键上 ≥4.5:1；白字/金字在主色填充上 ≥4.5:1；
  语义填充值跨主题恒定；等值别名结构与既有三主题一致（支持任意两主题无歧义换肤）。
- `app/ui_style.py` 中的 `heading` / `Ghost` / hover 等既有组件样式不改代码，自动跟随新令牌生效。

## 3. 有意不做 / 边界

- **不引入浅色主题**：项目对比度守卫与既有视觉基线以深色为不变量（与 shadcn "dark neutral" 对齐），
  若要亮色需同时改守卫口径与移动端令牌，不在本次范围。
- **不改成卡片圆角控件自绘**：Tk 经典/ttk 控件不能像 Web 组件那样做 CSS 圆角/阴影；圆角与间距沿用
  `UIStyle.RADIUS/SPACING` 与 `ui_kit` 胶囊导航已有实现（半径与间距刻度已按 4px 栅格）。
- **不切到 React/Tauri**：shadcn/ui 的组件交互模型属于 Web 技术栈，本项目只复用其**设计语言与令牌体系**。
