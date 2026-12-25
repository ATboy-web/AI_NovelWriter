"""首次启动引导（「第一次打开这个软件，我该先做什么」的唯一实现）。

## 为什么单独成模块

- **可测**：判断「是否已完成首次引导」与引导文案全是纯函数，无 Tk、无网络，
  CI 无显示环境也能覆盖；
- **保存状态有独立位置**：不塞进 `AppConfig`（那是"敏感字段加密 + 多 Profile
  迁移"的重逻辑），而是像 `panel_layout.json` 一样单独一个
  `~/.ai_novel_writer/first_run.json` —— 这个文件丢了最坏结果只是"再看一遍引导"。

## 两条纪律

1. **读不出来就当没完成**（缺失 / 损坏 / 无权限 ⇒ 显示引导）：
   引导失败无伤大雅，但"该显示时没显示"会让新用户面对空窗口不知道从哪开始；
2. **写不进去不许阻断启动**：标记写失败只是下次再看一遍，绝不能抛给调用方。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

__all__ = [
    "MARKER_VERSION",
    "WelcomeStep",
    "default_marker_path",
    "welcome_steps",
    "welcome_text",
    "is_completed",
    "mark_completed",
    "reset",
]

#: 引导内容的版本号。调大它 ⇒ 老用户也会再看一遍新版引导（升级后提示新功能）。
#: 0 ⇒ 没人做过引导。判断时是 `>= MARKER_VERSION` 才算完成。
MARKER_VERSION = 1


def default_marker_path() -> Path:
    """标记文件位置（与 `AppConfig` 同目录，但独立文件，见模块文档）。"""
    return Path.home() / ".ai_novel_writer" / "first_run.json"


@dataclass(frozen=True)
class WelcomeStep:
    """引导的一步。`action` 只描述"该打开什么"，不在这里触发任何界面动作。"""

    title: str
    detail: str
    #: 点击这一步时由界面层执行的动作名（见 `app/shell_ui._on_welcome_action`）
    action: str = ""


def welcome_steps() -> tuple[WelcomeStep, ...]:
    """新手引导的步骤清单（面向第一次打开软件的人）。

    顺序设计原则：**先配好能用的 AI，再谈写作** —— 没配服务商时点任何生成
    按钮都只会得到"未配置 AI 服务"的错误，那是新用户的第一道墙。
    """
    return (
        WelcomeStep(
            title="① 配置 AI 服务商",
            detail="填入 API Key 并选好模型后，生成/续写/润色才会可用。\n也可以先用本机的 Ollama 模型。",
            action="settings",
        ),
        WelcomeStep(
            title="② 新建小说",
            detail="菜单「文件 → 新建小说」，选择题材（内置 135 类）并写下书名与简介。",
            action="new_novel",
        ),
        WelcomeStep(
            title="③ 生成大纲",
            detail="在「大纲」区让 AI 给出分卷/分章大纲，可逐条修改后再生成正文。",
            action="panel:outline",
        ),
        WelcomeStep(
            title="④ 生成章节并精修",
            detail="写作工作台里可以续写、扩写、润色、改写；不满意就「回炉」重写，\n历史版本会保留在归档里。",
            action="panel:rework",
        ),
        WelcomeStep(
            title="⑤ 创作工具：22 个面板",
            detail="伏笔账本、记忆可视化、时间线、名场面、风格分析…… 都在「创作工具」页。\n按 F5 可刷新当前面板。",
            action="panel:foreshadow",
        ),
    )


def welcome_text() -> str:
    """把步骤拼成一段可读文本（兜底展示用：规则对话框放不下时）。"""
    lines = ["欢迎使用 AI 小说创作工坊！下面 5 步帮你快速开始：", ""]
    for step in welcome_steps():
        lines.append(f"{step.title}：{step.detail.replace(chr(10), ' ')}")
    lines.append("")
    lines.append("之后可以在「帮助 → 新手引导」重新打开这份清单。")
    return "\n".join(lines)


def _read_marker(path: Path) -> dict[str, Any]:
    """读标记文件；任何问题都返回 `{}`（调用方据此当作未完成）。"""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def is_completed(path: Path | str | None = None) -> bool:
    """是否已看过当前版本的引导。

    `MARKER_VERSION` 比文件里记录的大 ⇒ 认为没看过（升级后提示新内容）。
    """
    marker = _read_marker(Path(path) if path is not None else default_marker_path())
    try:
        done_version = int(marker.get("version", 0))
    except (TypeError, ValueError):
        return False
    return done_version >= MARKER_VERSION


def mark_completed(path: Path | str | None = None) -> bool:
    """写入「已看过引导」。返回是否写成功；**绝不抛异常**。

    写盘走 `storage.atomic_write_json`（临时文件 + `os.replace`）：
    这个标记是"读回来还要用"的状态文件，裸写被强退截断会留下坏 JSON
    （虽然 `is_completed` 容错，但会白白再弹一次引导）。
    """
    target = Path(path) if path is not None else default_marker_path()
    payload = {
        "version": MARKER_VERSION,
        "completed_at": datetime.now().isoformat(timespec="seconds"),
    }
    try:
        from app.storage import atomic_write_json

        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(target, payload, indent=2)
        return True
    except Exception:  # noqa: BLE001 - 标记写失败只是下次再看一遍，绝不阻断启动
        return False


def reset(path: Path | str | None = None) -> None:
    """清掉标记（让引导下次再出现）。供界面「再看一遍引导」与测试使用。"""
    target = Path(path) if path is not None else default_marker_path()
    try:
        target.unlink()
    except OSError:
        pass
