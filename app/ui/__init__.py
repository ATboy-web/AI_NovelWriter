"""UI 层：界面部件与面板（`app.ui.panels`）。

## 为什么把面板收进 `app/ui/`

在此之前，UI 代码散在 `app/` 顶层（`shell_ui.py`、`toolkit_ui.py`、`chapter_ui.py` …）
与 `app/panels/` 两处，目录结构上看不出"这是界面层"。分层守卫
（`scripts/check_layering.py`）已经写死了方向 `ui → application → domain`，
目录也跟着对齐：界面层的东西归到 `app/ui/` 下，`app/` 顶层只留跨层的公共模块。

## 现在有什么

- `app.ui.panels`：面板框架（`base` / `registry` / `legacy` / `host` / `layout` / `ui_kit`）
  与 21 个面板（12 个 v2 Mixin + 9 个 v3 原生面板）。

旧路径 `app.panels` 留了一层兼容转发（见 `app/panels/__init__.py`），
指向同一批模块对象 —— 仍在用旧 import 的地方不必当天改完。

## 不在这一层的

- `app/domain` / `app/ports` / `app/application` / `app/adapters`：与界面无关的业务与数据层；
- `app/shell_ui.py` 等顶层 `*_ui.py`：拆分周期的遗留文件，后续按同样方式收入 `app/ui/`。
"""

from __future__ import annotations

#: 子包清单（只用于文档与工具扫描；不在导入期加载，避免 `import app.ui` 就拖起 Tk）
SUBPACKAGES: tuple[str, ...] = ("panels",)
