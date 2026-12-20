"""旧书导入向导面板（第 21 个面板）。

## 它解决什么

`app/application/import_book.py` 能把旧书正文抽成「待审回执」并逐条批准入库，
但"本事例对象存在"不等于"作者用得上"。本面板就是那个入口：

| 只有用例对象时 | 有本面板之后 |
|---|---|
| 不知道支持哪些格式、文件放哪 | 「选择旧书文件」（文件类型从 `SUPPORTED_EXTENSIONS` 生成） |
| 抽取要等几十秒，界面像没反应 | 后台线程抽取 + 进度文案 + 完成后自动重读回执 |
| 不知道模型抽得对不对 | 左侧条目表 + 右侧详情（原文片段、抽取值、冲突的新旧两值） |
| 冲突条目该写哪个值 | 「采用新值写入」/「保留旧值写入」两个显式按钮，不替用户猜 |
| 不想入库只想丢掉 | 「拒绝」只改回执状态，绝不碰作品库 |

## 三个设计取舍

1. **抽取永远不直接写库**：结果只落到作品目录的 `pending_import.json`，
   面板的批准 / 拒绝才走 `ImportBook.approve/reject`。
2. **冲突用按钮而不是弹窗**：两条值并排放在详情里，按钮按条目状态动态启用 ——
   让"现在能做什么"一眼可见（与回炉面板同一套交互约定）。
3. **按钮置灰是体验、用例校验是契约**：`ImportBook.approve` 仍会再核对一次冲突，
   界面不能替它放行。

本模块不含任何业务判定：格式校验、schema 校验、冲突比较、写库全在
`app/application/import_book.py`；这里的纯函数只负责"把条目渲染成人读的表格行 / 文本"。
"""

from __future__ import annotations

import json
import tkinter as tk
from collections.abc import Mapping
from pathlib import Path
from tkinter import filedialog
from typing import Any, Optional

from loguru import logger

from app.application.import_book import (
    DECISION_NEW,
    DECISION_OLD,
    KIND_CHARACTER,
    KIND_LABELS,
    KIND_TIMELINE,
    PENDING_FILENAME,
    STATUS_APPROVED,
    STATUS_LABELS,
    STATUS_PENDING,
    SUPPORTED_EXTENSIONS,
    ImportBook,
    find_item,
    item_counts,
    load_receipt,
)
from app.async_runner import BackgroundRunner
from app.events import TOPIC_NOVEL_CLOSED, TOPIC_NOVEL_OPENED
from app.ui_style import UIStyle

from . import ui_kit
from .base import BasePanel

__all__ = [
    "CHOICE_LABELS",
    "ImportPanel",
    "choice_label",
    "conflict_label",
    "detail_text",
    "file_dialog_types",
    "format_value",
    "item_detail_lines",
    "receipt_rows",
    "status_label",
]

#: 冲突的两种选择 → 按钮/详情里显示的人话
CHOICE_LABELS: dict[str, str] = {
    DECISION_NEW: "采用新值（new）",
    DECISION_OLD: "保留旧值（old）",
}

#: 表格列（与 `receipt_rows` 的 values 一一对应）
COLUMNS = ["类型", "名称", "状态", "冲突"]
WIDTHS = [64, 168, 112, 118]


# ====================================================================== 纯函数（可脱离 Tk 单测）


def file_dialog_types() -> list[tuple[str, str]]:
    """文件选择框的 `filetypes`（从用例层的 `SUPPORTED_EXTENSIONS` 现算，不另写一份）。"""
    pattern = " ".join(f"*{extension}" for extension in SUPPORTED_EXTENSIONS)
    return [("旧书文件", pattern), ("所有文件", "*.*")]


def choice_label(choice: str) -> str:
    """决策码 → 人话；未知/空返回空串。"""
    return CHOICE_LABELS.get(str(choice or "").strip().lower(), "")


def conflict_label(item: Mapping[str, Any]) -> str:
    """条目在「冲突」列里显示什么。"""
    if not isinstance(item, Mapping):
        return "—"
    if item.get("conflict") is not None:
        return "冲突（需选新/旧）"
    if item.get("duplicate"):
        return "重复（不写入）"
    return "—"


def status_label(item: Mapping[str, Any]) -> str:
    """条目在「状态」列里显示什么（批准后区分"真的写入了"与"按选择保留旧值"）。"""
    if not isinstance(item, Mapping):
        return "—"
    status = str(item.get("status", STATUS_PENDING))
    text = STATUS_LABELS.get(status, status)
    if status == STATUS_APPROVED:
        return text + ("·已写入" if item.get("applied") else "·未写入")
    if status == STATUS_PENDING and item.get("duplicate"):
        return text + "·库中已有"
    return text


def receipt_rows(receipt: Any) -> list[tuple[str, tuple[str, ...]]]:
    """回执 → 表格行 `(iid, values)`。iid 用条目 id（重复 id 只留第一条，避免 Treeview 报错）。"""
    if not isinstance(receipt, Mapping):
        return []
    rows: list[tuple[str, tuple[str, ...]]] = []
    seen: set[str] = set()
    for item in receipt.get("items") or ():
        if not isinstance(item, Mapping):
            continue
        item_id = str(item.get("id", "") or "")
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        kind = str(item.get("kind", ""))
        rows.append(
            (
                item_id,
                (
                    KIND_LABELS.get(kind, kind or "—"),
                    str(item.get("name", "")),
                    status_label(item),
                    conflict_label(item),
                ),
            )
        )
    return rows


def _inline(value: Any) -> str:
    """单行渲染一个字段值（列表用顿号连接，对象压成一行 JSON）。"""
    if value is None:
        return "（空）"
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (list, tuple)):
        parts = [_inline(entry) for entry in value]
        joined = "、".join(part for part in parts if part and part != "（空）")
        return joined or "（空）"
    if isinstance(value, Mapping):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def _timeline_lines(value: Mapping[str, Any]) -> list[str]:
    """时间线条目的值 → 多行文本。"""
    chapter = value.get("chapter", 1)
    lines = [f"  章节：第 {chapter} 章"]
    cast = value.get("characters") or []
    if isinstance(cast, (list, tuple)):
        cast_text = "、".join(str(member) for member in cast if str(member).strip())
    else:
        cast_text = str(cast)
    lines.append(f"  人物：{cast_text or '（未标注）'}")
    for label, key in (("地点", "location"), ("故事内时间", "story_time"), ("弧线", "arc"), ("类型", "type")):
        text = str(value.get(key, "") or "").strip()
        if text:
            lines.append(f"  {label}：{text}")
    return lines


def format_value(kind: str, value: Any) -> str:
    """把条目的值渲染成人读的多行文本（角色逐字段、时间线逐项、其它走 JSON）。"""
    if value is None:
        return "（空）"
    if kind == KIND_CHARACTER and isinstance(value, Mapping):
        if not value:
            return "（空）"
        return "\n".join(f"  {field}：{_inline(field_value)}" for field, field_value in value.items())
    if kind == KIND_TIMELINE and isinstance(value, Mapping):
        return "\n".join(_timeline_lines(value))
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def item_detail_lines(item: Mapping[str, Any]) -> list[tuple[str, str]]:
    """条目详情 → `[(标题, 内容)]`；空条目返回空列表。"""
    if not isinstance(item, Mapping) or not item:
        return []
    kind = str(item.get("kind", ""))
    lines: list[tuple[str, str]] = [
        ("类型", KIND_LABELS.get(kind, kind or "（未知）")),
        ("名称", str(item.get("name", ""))),
        ("条目 ID", str(item.get("id", ""))),
        ("状态", status_label(item)),
    ]
    conflict = item.get("conflict")
    if isinstance(conflict, Mapping):
        lines.append(("冲突", "与现有数据不同 —— 批准时必须选择「采用新值」或「保留旧值」"))
    elif item.get("duplicate"):
        lines.append(("重复", "库中已有相同内容 —— 批准时不会重复写入"))
    if item.get("decision"):
        label = choice_label(str(item["decision"]))
        if label:
            lines.append(("已选", label))
    snippet = str(item.get("snippet", "") or "")
    lines.append(("原文片段", snippet or "（未提供）"))
    lines.append(("抽取值", format_value(kind, item.get("value"))))
    if isinstance(conflict, Mapping):
        lines.append(("现有值（旧）", format_value(kind, conflict.get("existing"))))
        lines.append(("抽取值（新）", format_value(kind, conflict.get("incoming"))))
    if item.get("applied") and item.get("applied_at"):
        lines.append(("写入时间", str(item["applied_at"])[:19].replace("T", " ")))
    return lines


def detail_text(item: Mapping[str, Any]) -> str:
    """条目详情渲染成整段文本（多行值另起一行，避免和标题挤在一起）。"""
    parts: list[str] = []
    for label, value in item_detail_lines(item):
        body = str(value)
        # 角色 / 时间线的值以两空格缩进开头（逐字段渲染），即使只有一行也要另起一段
        if "\n" in body or body.startswith("  "):
            parts.append(f"{label}：\n{body}")
        else:
            parts.append(f"{label}：{body}")
    return "\n".join(parts)


# ====================================================================== 面板


class ImportPanel(BasePanel):
    """旧书导入：选文件 → AI 抽取 → 待审回执 → 逐条批准 / 拒绝。"""

    key = "import"
    title = "旧书导入"
    category = "运维"
    order = 63
    description = "从旧书文件抽取角色 / 世界观 / 时间线，先落待审回执，逐条批准后才写入作品库"

    #: 切书要重读回执（回执保存在作品目录下，属于作品级状态）
    topics_of_interest = (TOPIC_NOVEL_OPENED, TOPIC_NOVEL_CLOSED)

    # ------------------------------------------------------------------ 宿主访问
    # ❗ 原生面板不能假设宿主已绑定（自动化测试用 app=None），一律走 getattr 兜底。

    def _log_safe(self, message: str) -> None:
        host_log = getattr(self.app, "_log", None) if self.app is not None else None
        if callable(host_log):
            host_log(message)
        else:
            logger.debug(f"[旧书导入] {message}")

    def _novel_dir(self) -> str:
        novel_dir = getattr(self.app, "current_novel_dir", None) if self.app is not None else None
        return str(novel_dir) if novel_dir else ""

    def _memory(self) -> Any:
        return getattr(self.app, "memory", None) if self.app is not None else None

    def _ai(self) -> Any:
        return getattr(self.app, "ai_client", None) if self.app is not None else None

    def _book(self) -> Optional[ImportBook]:
        """构造用例对象；没打开作品（没有记忆库）时返回 None。"""
        memory = self._memory()
        if memory is None:
            return None
        return ImportBook(self._ai(), memory, log=self._log_safe)

    # ------------------------------------------------------------------ 构建

    def build(self, parent: tk.Widget) -> tk.Widget:
        C = UIStyle.COLORS
        self._receipt: Optional[dict[str, Any]] = None
        self._source_path = ""
        self._busy = False
        self._runner = BackgroundRunner(ui=getattr(self.app, "root", None), log=self._log_safe)

        body = tk.Frame(parent, bg=C["bg_dark"])
        body.pack(fill=tk.BOTH, expand=True)

        # ---- 工具条（toolbar 不自行 pack；button / badge / hint 必须显式挂载）
        bar = ui_kit.toolbar(body)
        bar["bar"].pack(fill=tk.X)
        self._select_btn = ui_kit.button(bar["left"], "选择旧书文件", self._on_select_file, kind="primary")
        self._select_btn.pack(side=tk.LEFT)
        self._extract_btn = ui_kit.button(bar["left"], "开始抽取", self._on_extract, kind="primary")
        self._extract_btn.pack(side=tk.LEFT, padx=(ui_kit.SPACE["sm"], 0))
        ui_kit.button(bar["left"], "刷新", self._on_refresh, kind="ghost").pack(
            side=tk.LEFT, padx=(ui_kit.SPACE["sm"], 0)
        )
        self._count_badge = ui_kit.badge(bar["right"], "未加载", kind="info")
        self._count_badge.pack(side=tk.RIGHT)

        # ---- 已选文件行
        self._source_line = ui_kit.hint(body, "尚未选择旧书文件 —— 支持 .txt / .md / .docx / .epub / .pdf")
        self._source_line.pack(fill=tk.X, pady=(ui_kit.SPACE["xs"], 0))

        # ---- 左右分栏
        split = tk.Frame(body, bg=C["bg_dark"])
        split.pack(fill=tk.BOTH, expand=True, padx=2, pady=2)

        left = tk.Frame(split, bg=C["bg_dark"], width=460)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        left.pack_propagate(False)
        ui_kit.section_title(left, "待审条目").pack(anchor=tk.W, pady=(0, ui_kit.SPACE["xs"]))
        holder = ui_kit.pretty_tree(
            left,
            columns=COLUMNS,
            widths=WIDTHS,
            height=13,
            on_select=lambda _e: self._on_pick(),
        )
        holder["frame"].pack(fill=tk.BOTH, expand=True)
        self._tree = holder["tree"]
        self._hint_line = ui_kit.hint(left, "")
        self._hint_line.pack(fill=tk.X, pady=(ui_kit.SPACE["xs"], 0))

        right = tk.Frame(split, bg=C["bg_dark"])
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(6, 0))
        ui_kit.section_title(right, "条目详情").pack(anchor=tk.W, pady=(0, ui_kit.SPACE["xs"]))
        detail_box = ui_kit.scrollable(right)
        detail_box["frame"].pack(fill=tk.BOTH, expand=True)
        self._detail = tk.Text(
            detail_box["inner"],
            wrap=tk.WORD,
            font=UIStyle.font("body"),
            bg=C["bg_card"],
            fg=C["text_primary"],
            relief=tk.FLAT,
            padx=8,
            pady=6,
            height=13,
        )
        self._detail.pack(fill=tk.BOTH, expand=True)
        self._detail.config(state=tk.DISABLED)

        # ---- 操作按钮：普通 / 冲突两路显式分开，按选中条目状态动态启用
        actions = tk.Frame(right, bg=C["bg_dark"])
        actions.pack(fill=tk.X, pady=(6, 2))
        self._approve_btn = ui_kit.button(actions, "批准写入", self._on_approve, kind="primary")
        self._approve_btn.pack(side=tk.LEFT)
        self._approve_new_btn = ui_kit.button(actions, "采用新值写入", self._on_approve_new, kind="primary")
        self._approve_new_btn.pack(side=tk.LEFT, padx=(ui_kit.SPACE["sm"], 0))
        self._approve_old_btn = ui_kit.button(actions, "保留旧值写入", self._on_approve_old, kind="ghost")
        self._approve_old_btn.pack(side=tk.LEFT, padx=(ui_kit.SPACE["sm"], 0))
        self._reject_btn = ui_kit.button(actions, "拒绝", self._on_reject, kind="danger")
        self._reject_btn.pack(side=tk.LEFT, padx=(ui_kit.SPACE["sm"], 0))

        # ---- 底部：最近一次操作的结果
        self._effect_line = ui_kit.hint(body, "")
        self._effect_line.pack(fill=tk.X, pady=(4, 0))

        self._reload()
        self.mark_built(True)  # ❗ 不标记会被宿主反复重建
        return body

    # ------------------------------------------------------------------ 生命周期

    def on_show(self) -> None:
        self._reload()

    def on_event(self, topic: str, payload: Any = None) -> None:
        if topic in ("novel.opened", "novel.closed"):
            self._reload()

    # ------------------------------------------------------------------ 反馈

    def _set_effect(self, text: str, kind: str = "info") -> None:
        if not getattr(self, "_effect_line", None):
            return
        colors = {
            "info": UIStyle.COLORS["text_secondary"],
            "success": UIStyle.COLORS["success_text"],
            "error": UIStyle.COLORS["error_text"],
        }
        try:
            self._effect_line.config(text=text, fg=colors.get(kind, colors["info"]))
        except tk.TclError:  # pragma: no cover - 面板已销毁
            pass

    # ------------------------------------------------------------------ 读回执 / 渲染

    def _reload(self, keep: str = "") -> None:
        """重读作品目录下的待审回执并刷新表格；`keep` 指定刷新后仍选中的条目 id。"""
        if getattr(self, "_tree", None) is None:
            return
        novel_dir = self._novel_dir()
        receipt = load_receipt(novel_dir) if novel_dir else None
        self._receipt = receipt
        rows = receipt_rows(receipt)
        ui_kit.fill_tree(self._tree, rows)
        counts = item_counts(receipt)
        muted = UIStyle.COLORS.get("text_muted", "")

        if not novel_dir:
            self._count_badge.config(text="未打开作品")
            self._hint_line.config(text="", fg=muted)
            self._set_detail(
                "还没有打开作品。\n\n"
                "请先新建或打开一部小说 —— 导入回执会保存在作品目录下的 "
                f"{PENDING_FILENAME}，批准后写入该作品的角色档案 / 世界观设定 / 时间线。"
            )
            self._refresh_actions()
            return

        if receipt is None:
            self._count_badge.config(text="暂无待审回执")
            self._hint_line.config(
                text="作品目录下还没有待审回执 —— 选择旧书文件后点「开始抽取」。",
                fg=muted,
            )
            self._set_detail(
                "还没有待审的导入回执。\n\n"
                "1. 点「选择旧书文件」挑一个 .txt / .md / .docx / .epub / .pdf；\n"
                "2. 点「开始抽取」让 AI 抽取角色、世界观、时间线；\n"
                "3. 抽取结果先落 pending_import.json，本面板不会跳过你直接写入作品库；\n"
                "4. 在左侧选中条目，核对「原文片段」后再批准或拒绝。"
            )
            self._refresh_actions()
            return

        if counts["total"]:
            badge = f"共 {counts['total']} 条 · 待审 {counts['pending']}"
            if counts["conflict"]:
                badge += f" · 冲突 {counts['conflict']}"
            if counts["duplicate"]:
                badge += f" · 重复 {counts['duplicate']}"
        else:
            badge = "回执为空"
        self._count_badge.config(text=badge)

        source = receipt.get("source") if isinstance(receipt.get("source"), Mapping) else {}
        title = str(receipt.get("title") or "").strip() or "（未命名）"
        parts = [f"来源：{title}"]
        path_text = str(source.get("path", "") or "")
        if path_text:
            parts.append(f"文件：{Path(path_text).name}")
        if source.get("truncated"):
            parts.append("正文较长，只抽取了前一段")
        created = str(receipt.get("created_at", "") or "")
        if created:
            parts.append(f"抽取于 {created[:19].replace('T', ' ')}")
        self._hint_line.config(text=" · ".join(parts), fg=muted)

        if not rows:
            self._set_detail("回执里没有可审的条目（三个数组都是空的）。\n\n请重新选择文件并点「开始抽取」。")
            self._refresh_actions()
            return
        target = keep if any(iid == keep for iid, _ in rows) else rows[0][0]
        self._select(target)

    def _selected_id(self) -> str:
        tree = getattr(self, "_tree", None)
        if tree is None:
            return ""
        selection = tree.selection()
        return str(selection[0]) if selection else ""

    def _selected_item(self) -> Optional[dict[str, Any]]:
        item_id = self._selected_id()
        if not item_id:
            return None
        item = find_item(self._receipt, item_id)
        return item if isinstance(item, dict) else None

    def _select(self, item_id: str) -> None:
        if not item_id or not self._tree.exists(item_id):
            self._refresh_actions()
            return
        self._tree.selection_set(item_id)
        self._tree.see(item_id)
        self._on_pick()

    def _on_pick(self) -> None:
        item = self._selected_item()
        if item is None:
            self._set_detail("")
            self._refresh_actions()
            return
        self._set_detail(detail_text(item))
        self._refresh_actions()

    def _refresh_actions(self) -> None:
        """按选中条目的状态决定哪些按钮可用（置灰是体验，用例层仍会再校验）。"""
        if not getattr(self, "_approve_btn", None):
            return
        item = self._selected_item()
        pending = bool(item) and str(item.get("status", STATUS_PENDING)) == STATUS_PENDING
        conflict = bool(item) and item.get("conflict") is not None
        states = {
            self._approve_btn: pending and not conflict,
            self._approve_new_btn: pending and conflict,
            self._approve_old_btn: pending and conflict,
            self._reject_btn: pending,
        }
        for widget, enabled in states.items():
            try:
                widget.config(state=tk.NORMAL if enabled else tk.DISABLED)
            except tk.TclError:  # pragma: no cover - 面板已销毁
                pass

    # ------------------------------------------------------------------ 动作：选文件 / 抽取

    def _on_select_file(self) -> None:
        options: dict[str, Any] = {"title": "选择旧书文件", "filetypes": file_dialog_types()}
        parent = self._host_widget()
        if parent is not None:
            options["parent"] = parent
        source = filedialog.askopenfilename(**options) or ""
        if not source:
            return
        self._source_path = source
        self._source_line.config(text=f"已选文件：{source}")
        self._set_effect("已选择文件 —— 点「开始抽取」让 AI 抽取角色 / 世界观 / 时间线（不会直接写入作品库）", "info")

    def _on_refresh(self) -> None:
        self._reload(keep=self._selected_id())

    def _on_extract(self) -> None:
        if self._busy:
            self._set_effect("正在抽取上一个文件，请稍候…", "info")
            return
        if not self._novel_dir():
            self._set_effect("请先打开一部作品 —— 抽取结果会写成该作品目录下的待审回执", "info")
            return
        if self._memory() is None:
            self._set_effect("当前作品没有加载记忆库（memory），无法保存待审回执", "error")
            return
        if self._ai() is None:
            self._set_effect("没有可用的 AI 客户端 —— 请先在「AI 设置」里配置服务与密钥", "error")
            return
        if not self._source_path:
            self._set_effect("请先点「选择旧书文件」选定要导入的文件", "info")
            return
        path = self._source_path
        self._busy = True
        self._set_effect(f"正在读取并抽取：{Path(path).name}（AI 调用可能要几十秒）…", "info")
        # 读文件 + 调模型会阻塞，放后台线程；回主线程再碰控件（Tk 非线程安全）
        self._runner.submit(
            self._extract_work,
            path,
            on_success=self._after_extract,
            on_error=self._on_extract_error,
            on_finally=self._clear_busy,
        )

    def _extract_work(self, path: str) -> dict:
        """后台线程里真正跑抽取（只读宿主属性，不碰控件）。"""
        book = ImportBook(self._ai(), self._memory(), log=self._log_safe)
        return book.extract_file(path)

    def _clear_busy(self) -> None:
        self._busy = False

    def _after_extract(self, result: Any) -> None:
        if not isinstance(result, dict):
            self._set_effect("抽取返回了非预期结果", "error")
            return
        if not result.get("ok"):
            problems = [str(problem) for problem in (result.get("problems") or [])]
            message = f"抽取失败：{result.get('error', '未知错误')}"
            if problems:
                message += f"（校验问题：{'；'.join(problems[:2])}）"
            self._set_effect(message, "error")
            lines = [
                "这次抽取没有产出可用的回执 —— 作品库与待审回执都**没有被改动**。",
                "",
                f"原因：{result.get('error', '未知错误')}",
            ]
            if problems:
                lines.append("校验问题：")
                lines.extend(f"  · {problem}" for problem in problems)
            self._set_detail("\n".join(lines))
            return

        counts = result.get("counts") or {}
        attempts = result.get("attempts", 1)
        message = (
            f"抽取完成（第 {attempts} 次通过）：{counts.get('total', 0)} 条待审"
            f" · 冲突 {counts.get('conflict', 0)} · 重复 {counts.get('duplicate', 0)}"
        )
        if result.get("replaced"):
            message += " · 已覆盖上一份待审回执"
        self._set_effect(message + " —— 请逐条核对后批准 / 拒绝", "success")
        self._reload()

    def _on_extract_error(self, error: Any) -> None:
        self._set_effect(f"抽取失败：{type(error).__name__}: {error}", "error")

    # ------------------------------------------------------------------ 动作：批准 / 拒绝

    def _on_approve(self) -> None:
        self._approve("")

    def _on_approve_new(self) -> None:
        self._approve(DECISION_NEW)

    def _on_approve_old(self) -> None:
        self._approve(DECISION_OLD)

    def _approve(self, choice: str) -> None:
        item_id = self._selected_id()
        if not item_id:
            self._set_effect("请先在左侧选中一个条目", "info")
            return
        item = find_item(self._receipt, item_id)
        if not isinstance(item, dict):
            self._set_effect("回执里没有这个条目 —— 请点「刷新」重读回执", "error")
            return
        if item.get("conflict") is not None and choice not in (DECISION_NEW, DECISION_OLD):
            self._set_effect("该条目与现有数据冲突：请点「采用新值写入」或「保留旧值写入」", "info")
            return
        book = self._book()
        if book is None:
            self._set_effect("没有打开的作品（或记忆库未加载），无法写入作品库", "info")
            return
        try:
            result = book.approve(item_id, choice=choice)
        except Exception as exc:  # noqa: BLE001 - 面板不该因写入异常而崩
            self._set_effect(f"批准失败：{type(exc).__name__}: {exc}", "error")
            return
        if not result.get("ok"):
            self._set_effect(f"批准失败：{result.get('error', '未知错误')}", "error")
            self._reload(keep=item_id)
            return
        if result.get("already"):
            self._set_effect(f"该条目已处理过：{result.get('note', '')}", "info")
        else:
            note = str(result.get("note", "") or "")
            applied = bool(result.get("applied"))
            self._set_effect(
                f"已批准写入：{note}" if applied else f"已批准（未写入）：{note}", "success" if applied else "info"
            )
        self._reload(keep=item_id)

    def _on_reject(self) -> None:
        item_id = self._selected_id()
        if not item_id:
            self._set_effect("请先在左侧选中一个条目", "info")
            return
        item = find_item(self._receipt, item_id)
        if not isinstance(item, dict):
            self._set_effect("回执里没有这个条目 —— 请点「刷新」重读回执", "error")
            return
        if item.get("status") == STATUS_APPROVED:
            self._set_effect("该条目已批准写入，不能再拒绝", "info")
            return
        book = self._book()
        if book is None:
            self._set_effect("没有打开的作品（或记忆库未加载），无法拒绝条目", "info")
            return
        try:
            result = book.reject(item_id)
        except Exception as exc:  # noqa: BLE001 - 面板不该因回执异常而崩
            self._set_effect(f"拒绝失败：{type(exc).__name__}: {exc}", "error")
            return
        if not result.get("ok"):
            self._set_effect(f"拒绝失败：{result.get('error', '未知错误')}", "error")
            return
        self._set_effect(
            "该条目此前已拒绝，无需重复操作" if result.get("already") else "已拒绝该条目 —— 不会写入作品库",
            "info",
        )
        self._reload(keep=item_id)
