"""伏笔账本面板 —— 让"埋下的伏笔"可见、可回收、可放弃。

## 它解决什么

`app/application/foreshadow_ledger.py` 与 `app/domain/foreshadow.py` 早已实现
账本读写与状态机（`add` / `resolve` / `abandon` / `open_at` / `dormant`），
但审计（2026-12-17 §3.2）发现：

| 能力 | 入口 |
|---|---|
| 埋设登记 | `writing_stages._record_foreshadowing`（生成阶段自动） |
| `resolve()` 回收 | **无任何生产调用** |
| `abandon()` 放弃 | **无任何生产调用** |
| 查看未回收/沉睡伏笔 | **没有界面** |

后果：已回收的伏笔永远算「未回收」，上下文回灌旧线索、沉睡告警永不消停，
作者想补一条伏笔也没有任何位置 —— 只能手改 `foreshadow.json`。

本面板把账本变成一张可操作的清单：左侧列全部条目（按状态/章号），
右侧看详情，底部按钮按当前状态启用 —— 「回收」「放弃」「新增」三条路都可达。

## 设计约定

- **复用领域状态机，不在界面重写规则**：能否回收/放弃由 `ForeshadowLedger`
  与 `domain.foreshadow` 抛 `ValueError` 决定；界面只负责把它翻译成状态栏提示。
- **回收章必须 ≥ 埋设章**：用 `ask_text` 收集章号（默认当前章），
  非法输入在输入框内就拦下，不关窗、不静默丢弃。
- **失败不炸面板**：所有账本操作包 `try/except ValueError`，错误写到状态栏。
- **未打开作品时给出明确空态**：不弹窗、不报错。
"""

from __future__ import annotations

import tkinter as tk
from typing import Any, Optional

from app import dialogs
from app.application.foreshadow_ledger import ForeshadowLedger
from app.domain.foreshadow import STATUS_ABANDONED, STATUS_OPEN, STATUS_RESOLVED
from app.events import TOPIC_FORESHADOW_CHANGED, TOPIC_NOVEL_CLOSED, TOPIC_NOVEL_OPENED
from app.ui_style import UIStyle

from . import ui_kit
from .base import BasePanel

__all__ = [
    "ForeshadowPanel",
    "IMPORTANCE_LABELS",
    "STATUS_LABELS",
    "STATUS_ORDER",
    "entry_detail_lines",
    "entry_rows",
]

#: 状态 → 中文标签（与领域层 `status` 取值一一对应）
STATUS_LABELS: dict[str, str] = {
    STATUS_OPEN: "未回收",
    STATUS_RESOLVED: "已回收",
    STATUS_ABANDONED: "已放弃",
}

#: 列表排序与状态筛选的顺序
STATUS_ORDER: tuple[str, ...] = (STATUS_OPEN, STATUS_RESOLVED, STATUS_ABANDONED)

#: 重要度 → 中文标签
IMPORTANCE_LABELS: dict[str, str] = {"major": "重要", "normal": "普通", "minor": "次要"}

COLUMNS = ["状态", "埋设章", "回收章", "重要度", "伏笔"]
WIDTHS = [72, 64, 64, 64, 340]


def entry_rows(items: list[Any]) -> list[tuple[str, tuple[str, ...]]]:
    """账本条目 → 表格行（iid = 条目 id，保证唯一）。"""
    rows: list[tuple[str, tuple[str, ...]]] = []
    for item in items:
        rows.append(
            (
                item.id,
                (
                    STATUS_LABELS.get(item.status, item.status),
                    f"第{item.planted_chapter}章",
                    f"第{item.resolved_chapter}章" if item.resolved_chapter else "—",
                    IMPORTANCE_LABELS.get(item.importance, item.importance),
                    item.text[:80],
                ),
            )
        )
    return rows


def entry_detail_lines(item: Any, *, at_chapter: Optional[int] = None, dormant: bool = False) -> list[str]:
    """单条伏笔的详情文本（纯函数，便于单测）。"""
    if item is None:
        return ["在左侧选择一条伏笔查看详情。"]
    lines = [
        f"状态：{STATUS_LABELS.get(item.status, item.status)}",
        f"埋设：第 {item.planted_chapter} 章",
        f"回收：第 {item.resolved_chapter} 章" if item.resolved_chapter else "回收：尚未回收",
        f"重要度：{IMPORTANCE_LABELS.get(item.importance, item.importance)}",
        "",
        f"伏笔：{item.text}",
    ]
    if item.tags:
        lines.append(f"标签：{'、'.join(item.tags)}")
    if item.note:
        lines.append(f"备注：{item.note}")
    if at_chapter is not None and item.status == STATUS_OPEN:
        gap = max(0, at_chapter - item.planted_chapter)
        lines.append(f"距当前第 {at_chapter} 章：已悬置 {gap} 章")
        if dormant:
            lines.append("⚠ 已超过沉睡阈值，建议在本卷内回收或放弃")
    lines.append("")
    lines.append("可用操作：")
    if item.status == STATUS_OPEN:
        lines.append("  · 回收：补上回收章号，标记该伏笔已兑现")
        lines.append("  · 放弃：不再使用这条伏笔（保留记录，不再回灌上下文）")
    else:
        lines.append("  · 该条已结案，不可再回收或放弃")
    return lines


class ForeshadowPanel(BasePanel):
    """伏笔账本：查看未回收伏笔，回收 / 放弃 / 新增。"""

    key = "foreshadow"
    title = "伏笔账本"
    category = "记忆与摘要"
    order = 55
    description = "查看已登记的伏笔，标记回收/放弃——已回收的伏笔不再回灌上下文"

    #: 打开/关闭作品与账本变更都会改变清单
    topics_of_interest: tuple[str, ...] = (
        TOPIC_NOVEL_OPENED,
        TOPIC_NOVEL_CLOSED,
        TOPIC_FORESHADOW_CHANGED,
    )

    # ------------------------------------------------------------------ 构建

    def build(self, parent: tk.Widget) -> tk.Widget:
        C = UIStyle.COLORS
        self._items: list[Any] = []

        body = tk.Frame(parent, bg=C["bg_dark"])
        body.pack(fill=tk.BOTH, expand=True)

        # ---- 工具条
        bar = ui_kit.toolbar(body)
        bar["bar"].pack(fill=tk.X)
        ui_kit.button(bar["left"], "新增伏笔", self._on_add, kind="primary").pack(side=tk.LEFT)
        ui_kit.button(bar["left"], "刷新", self._on_refresh, kind="ghost").pack(
            side=tk.LEFT, padx=(ui_kit.SPACE["sm"], 0)
        )
        self._count_badge = ui_kit.badge(bar["right"], "未加载", kind="info")
        self._count_badge.pack(side=tk.RIGHT)

        # ---- 左右分栏
        split = tk.Frame(body, bg=C["bg_dark"])
        split.pack(fill=tk.BOTH, expand=True, padx=2, pady=2)

        left = tk.Frame(split, bg=C["bg_dark"], width=600)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        left.pack_propagate(False)
        ui_kit.section_title(left, "伏笔清单").pack(anchor=tk.W, pady=(0, ui_kit.SPACE["xs"]))
        holder = ui_kit.pretty_tree(
            left,
            columns=COLUMNS,
            widths=WIDTHS,
            height=18,
            on_select=lambda _e: self._on_pick(),
        )
        holder["frame"].pack(fill=tk.BOTH, expand=True)
        self._tree = holder["tree"]

        right = tk.Frame(split, bg=C["bg_dark"])
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(6, 0))
        ui_kit.section_title(right, "详情").pack(anchor=tk.W, pady=(0, ui_kit.SPACE["xs"]))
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
            height=18,
        )
        self._detail.pack(fill=tk.BOTH, expand=True)
        self._detail.config(state=tk.DISABLED)

        actions = tk.Frame(right, bg=C["bg_dark"])
        actions.pack(fill=tk.X, pady=(6, 2))
        self._resolve_btn = ui_kit.button(actions, "回收…", self._on_resolve, kind="primary")
        self._resolve_btn.pack(side=tk.LEFT)
        self._abandon_btn = ui_kit.button(actions, "放弃…", self._on_abandon, kind="danger")
        self._abandon_btn.pack(side=tk.LEFT, padx=(ui_kit.SPACE["sm"], 0))

        self._effect_line = ui_kit.hint(body, "")
        self._effect_line.pack(fill=tk.X, pady=(4, 0))

        self._on_refresh()
        self.mark_built(True)
        return body

    # ------------------------------------------------------------------ 生命周期

    def on_show(self) -> None:
        if self.is_built:
            self._on_refresh()

    def on_event(self, topic: str, payload: Any = None) -> None:
        """作品切换 / 账本变更 → 重读清单（不做重建）。"""
        if self.is_built:
            self._on_refresh()

    # ------------------------------------------------------------------ 内部

    def _novel_dir(self) -> Optional[Any]:
        d = getattr(self, "current_novel_dir", None) if self.app is not None else None
        return d if d else None

    def _ledger(self) -> Optional[ForeshadowLedger]:
        novel = self._novel_dir()
        if not novel:
            return None
        ledger = ForeshadowLedger.open(novel)
        if ledger is None:
            self._set_effect("无法打开伏笔账本（作品目录不可读）", "error")
        return ledger

    def _set_effect(self, text: str, kind: str = "info") -> None:
        line = self.__dict__.get("_effect_line")
        if line is None:
            return
        colors = {
            "info": UIStyle.COLORS["text_secondary"],
            "success": UIStyle.COLORS["success_text"],
            "error": UIStyle.COLORS["error_text"],
        }
        try:
            line.config(text=text, fg=colors.get(kind, colors["info"]))
        except tk.TclError:
            pass

    def _current_chapter(self) -> int:
        """当前章节号（拿不到时按 1 处理 —— 埋设章必须是正整数）。"""
        try:
            value = int(getattr(self, "current_chapter", 0) or 0)
        except (TypeError, ValueError):
            value = 0
        return max(1, value)

    def _selected_id(self) -> str:
        tree = self.__dict__.get("_tree")
        if tree is None:
            return ""
        selection = tree.selection()
        if not selection:
            return ""
        return str(selection[0])

    def _on_refresh(self) -> None:
        novel = self._novel_dir()
        if not novel:
            self._items = []
            ui_kit.fill_tree(self._tree, [])
            self._count_badge.config(text="未打开作品")
            self._set_detail("请先新建或打开一本小说。")
            self._update_actions()
            return

        ledger = self._ledger()
        items = ledger.all() if ledger is not None else []
        counts = ledger.status_counts() if ledger is not None else {}
        self._items = items
        ui_kit.fill_tree(self._tree, entry_rows(items))
        open_count = counts.get(STATUS_OPEN, 0)
        resolved_count = counts.get(STATUS_RESOLVED, 0)
        abandoned_count = counts.get(STATUS_ABANDONED, 0)
        self._count_badge.config(
            text=f"共 {len(items)} 条 · 未回收 {open_count} · 已回收 {resolved_count} · 已放弃 {abandoned_count}"
        )
        if not items:
            self._set_detail("账本为空。生成章节时剧情分析会自动登记伏笔，也可以点「新增伏笔」手动补一条。")
        self._render_detail()
        self._update_actions()

    def _on_pick(self) -> None:
        self._render_detail()
        self._update_actions()

    def _item_of(self, item_id: str) -> Optional[Any]:
        ledger = self._ledger()
        if ledger is None or not item_id:
            return None
        return ledger.get(item_id)

    def _render_detail(self) -> None:
        item = self._item_of(self._selected_id())
        if item is None:
            if not self._items:
                return  # 空清单时 _on_refresh 已给出空态提示
            self._set_detail("在左侧选择一条伏笔查看详情。")
            return
        ledger = self._ledger()
        chapter = self._current_chapter()
        dormant = False
        if ledger is not None and item.status == STATUS_OPEN:
            try:
                dormant = any(d.id == item.id for d in ledger.dormant(chapter))
            except Exception:  # noqa: BLE001 - 沉睡判定失败不影响看详情
                dormant = False
        self._set_detail("\n".join(entry_detail_lines(item, at_chapter=chapter, dormant=dormant)))

    def _update_actions(self) -> None:
        item = self._item_of(self._selected_id())
        is_open = item is not None and item.status == STATUS_OPEN
        for button in (getattr(self, "_resolve_btn", None), getattr(self, "_abandon_btn", None)):
            if button is not None:
                button.config(state=tk.NORMAL if is_open else tk.DISABLED)

    # ------------------------------------------------------------------ 动作

    def _on_add(self) -> None:
        ledger = self._ledger()
        if ledger is None:
            self._set_effect("请先打开作品", "info")
            return
        default_ch = self._current_chapter()
        chapter_text = dialogs.ask_text(
            self._host_widget(),
            "新增伏笔",
            f"埋设章节（默认当前第 {default_ch} 章）：",
            initial=str(default_ch),
            validate=self._validate_chapter,
        )
        if chapter_text is None:
            return
        text = dialogs.ask_text(
            self._host_widget(),
            "新增伏笔",
            "伏笔内容（会注入后续章节的写作上下文）：",
            height=3,
        )
        if text is None or not text.strip():
            self._set_effect("未填写伏笔内容，已取消", "info")
            return
        try:
            item = ledger.add(text.strip(), int(chapter_text or default_ch))
        except ValueError as exc:
            self._set_effect(f"新增失败：{exc}", "error")
            return
        self._on_refresh()
        self._set_effect(f"已登记伏笔：{item.text[:30]}", "success")

    def _on_resolve(self) -> None:
        ledger = self._ledger()
        item_id = self._selected_id()
        item = self._item_of(item_id)
        if ledger is None or item is None:
            self._set_effect("先在左侧选中一条伏笔", "info")
            return
        if item.status != STATUS_OPEN:
            self._set_effect("该伏笔已结案，不能再次回收", "info")
            return
        default_ch = max(item.planted_chapter, self._current_chapter())
        chapter_text = dialogs.ask_text(
            self._host_widget(),
            "回收伏笔",
            f"在第几章回收？（必须在第 {item.planted_chapter} 章及之后，默认第 {default_ch} 章）",
            initial=str(default_ch),
            validate=lambda raw: self._validate_resolve_chapter(raw, item.planted_chapter),
        )
        if chapter_text is None:
            return
        try:
            updated = ledger.resolve(item_id, int(chapter_text))
        except ValueError as exc:
            self._set_effect(f"回收失败：{exc}", "error")
            return
        if updated is None:
            self._set_effect("回收失败：条目不存在（可能已被删除）", "error")
            return
        self._on_refresh()
        self._set_effect(f"已回收第 {updated.resolved_chapter} 章伏笔：{updated.text[:30]}", "success")

    def _on_abandon(self) -> None:
        ledger = self._ledger()
        item_id = self._selected_id()
        item = self._item_of(item_id)
        if ledger is None or item is None:
            self._set_effect("先在左侧选中一条伏笔", "info")
            return
        if item.status != STATUS_OPEN:
            self._set_effect("该伏笔已结案，不能再放弃", "info")
            return
        reason = dialogs.ask_text(
            self._host_widget(),
            "放弃伏笔",
            "放弃原因（可留空）：",
            initial="",
        )
        if reason is None:
            return
        try:
            updated = ledger.abandon(item_id, reason.strip())
        except ValueError as exc:
            self._set_effect(f"放弃失败：{exc}", "error")
            return
        if updated is None:
            self._set_effect("放弃失败：条目不存在", "error")
            return
        self._on_refresh()
        self._set_effect(f"已放弃伏笔：{updated.text[:30]}", "success")

    # ------------------------------------------------------------------ 校验

    @staticmethod
    def _validate_chapter(raw: str) -> Optional[str]:
        text = (raw or "").strip()
        if not text:
            return "章节号不能为空"
        try:
            value = int(text)
        except ValueError:
            return "章节号必须是正整数"
        if value < 1:
            return "章节号必须 ≥ 1"
        return None

    @staticmethod
    def _validate_resolve_chapter(raw: str, planted: int) -> Optional[str]:
        err = ForeshadowPanel._validate_chapter(raw)
        if err:
            return err
        if int((raw or "").strip()) < int(planted):
            return f"回收章不能早于埋设章（第 {planted} 章）"
        return None
