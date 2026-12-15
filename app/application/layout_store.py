"""用例：把面板布局原子写入磁盘。

## 为什么单独成模块

`app/ui/panels/layout.py::save` 原先自己 `from app.storage import atomic_write_json`
再 `mkdir`，是分层守卫里"面板/布局模块直连存储"的最后一处之一。布局模块本只负责
**纯数据**（`PanelLayout` 的字段、校验与序列化，不碰 Tk、不碰盘），
"文件怎么写、写失败怎么办"属于落盘编排，放在应用层：

- 面板/布局模块只调用 `save_layout(target, layout.to_dict())`；
- 原子写与目录创建的口径仍只有 `app.storage.atomic_write_json` 一处；
- **不抛异常**：布局是"锦上添花"，磁盘满/无权限只该返回 `False`，
  绝不能阻断用户的写作主流程（与 `PanelLayout` 的"损坏不阻断启动"同一纪律）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from app.storage import atomic_write_json

__all__ = ["save_layout"]


def save_layout(target: Any, payload: Mapping[str, Any]) -> bool:
    """把布局字典原子写入 `target`（必要时创建父目录），返回是否成功。

    任何异常（`OSError` / 序列化失败等）都收敛成 `False`；调用方不需要 try。
    """
    path = Path(target)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, dict(payload))
        return True
    except Exception:  # noqa: BLE001 - 布局保存失败不该影响主流程
        return False
