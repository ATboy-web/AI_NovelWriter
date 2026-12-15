"""兼容层：面板包已搬迁到 :mod:`app.ui.panels`（2026-12-16 收尾轮）。

## 这层做什么

**只做转发**，一行实现都不留：`app.panels` 下的全部模块都已 `git mv` 到
`app/ui/panels/`，真正的代码在那里。旧 import（`from app.panels.base import BasePanel`、
`import app.panels.registry`、`from app.panels import layout`）继续可用，是因为
这里把 `app.ui.panels` 的**同一个模块对象**挂到了旧名字上。

## 为什么不是 `from app.ui.panels import *`

那样会得到**两份**模块对象 —— `app.panels.base.BasePanel` 与
`app.ui.panels.base.BasePanel` 将变成两个不同的类：`isinstance` 判假，
`registry.register()` 还会因"同一个 key 被两个不同类占用"直接抛错。
所以这里做的是 `sys.modules` 别名（`is` 相等），不是再导出一遍。

## 什么时候能删

删掉本文件后，全仓不得再出现 `app.panels` 字面量（`tests/test_panel_package_move.py`
就是这条守卫）。留着它是为了外部插件与脚本不必跟着改 import。

## 注意

子模块别名靠 `pkgutil.iter_modules` 枚举真实目录 —— 源码树与 `pip install` 后可用；
打成 PyInstaller EXE 后目录枚举返回空，此时只有 `app.ui.panels` 本身可用，
（EXE 内的入口本来就走新路径，不受影响）。
"""

from __future__ import annotations

import importlib
import pkgutil
import sys

_NEW_PACKAGE = "app.ui.panels"
_OLD_PACKAGE = "app.panels"


def _alias_submodules() -> None:
    """把 `app.panels.<名>` 登记成 `app.ui.panels.<名>` 的别名（同一 module 对象）。"""
    for info in pkgutil.iter_modules(sys.modules[_NEW_PACKAGE].__path__):
        module = importlib.import_module(f"{_NEW_PACKAGE}.{info.name}")
        sys.modules.setdefault(f"{_OLD_PACKAGE}.{info.name}", module)


# 先让目标包跑完（它会导入 20 个面板），再登记子模块别名
importlib.import_module(_NEW_PACKAGE)  # noqa: E402
_alias_submodules()

# 关键一行：旧包名指向**同一个**模块对象 —— `app.panels is app.ui.panels`
sys.modules[__name__] = sys.modules[_NEW_PACKAGE]
