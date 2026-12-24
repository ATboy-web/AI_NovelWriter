"""用例：把一章正文落盘。

## 为什么单独有个用例

这段逻辑原先只存在于 `chapter_ui._save_chapter`（Tk 面板方法）里：
拼 `chapters/chapter_%04d.txt`、建目录、原子写、广播 `chapter.saved`。

后果是**它无法被端到端测试覆盖** —— 想验证"Agent 生成的正文能正确落进作品目录"，
必须先造一个 Tk 面板。而"生成 → 落盘 → 重启后读得到"正是本项目最该被钉住的链路
（面板里其他按钮都可以重写，这条链路断了作品就丢了）。

抽出来之后：
- 面板只负责"取文本框内容 + 调用例 + 弹窗"
- 测试可以直接跑"生成 → 保存 → 重开验证"，不需要 Tk

## 职责边界（刻意不做的事）

- **不发事件**：只返回该广播的载荷。事件总线属于上层装配，用例不该知道它存在。
- **不写摘要**：`summaries/` 的唯一权威是 `MemoryManager.save_chapter_summary`
  （见 `chapter_ui.py` 顶部注释里记录的教训：曾有两个写入方，同一章出现两份摘要）。
- **不改大纲/元数据**：本章写完不代表章节数变了。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.storage import atomic_write_text
from app.text_stats import count_words

__all__ = ["SaveChapter", "SaveChapterResult", "CHAPTER_FILE_FMT", "chapter_file_name"]

#: 章节文件命名（全仓唯一来源：写用 `SaveChapter`，读用 `chapter_file_name`）
CHAPTER_FILE_FMT = "chapter_{:04d}.txt"


def chapter_file_name(chapter_num: int) -> str:
    """第 `chapter_num` 章的正文文件名（读写共用，别再各处拼 `chapter_{n:04d}.txt`）。"""
    return CHAPTER_FILE_FMT.format(int(chapter_num))


@dataclass
class SaveChapterResult:
    """保存结果。`ok=False` 时 `reason` 可直接展示给用户。"""

    ok: bool
    chapter: int
    path: Path | None = None
    words: int = 0
    reason: str = ""

    def event_payload(self, novel_dir: str) -> dict[str, Any]:
        """`chapter.saved` 的事件载荷。

        这一个事件同时驱动四件事：时间线抽事件、用量面板更新 token、
        角色面板刷新"出现章"、记忆可视化刷新。
        """
        return {
            "novel_dir": str(novel_dir or ""),
            "chapter": int(self.chapter),
            "words": int(self.words),
        }


class SaveChapter:
    """把正文写到 `<作品>/chapters/chapter_%04d.txt`（原子写）。"""

    def execute(self, novel_dir: Any, chapter_num: int, content: str) -> SaveChapterResult:
        chapter = int(chapter_num)
        if chapter < 1:
            return SaveChapterResult(ok=False, chapter=chapter, reason=f"章节号非法：{chapter_num}")
        if not novel_dir:
            return SaveChapterResult(ok=False, chapter=chapter, reason="请先创建或打开小说")

        text = (content or "").strip()
        if not text:
            # 空内容绝不落盘：写一个空文件等于把这章的正文删了（重启后无法区分
            # "还没写" 与 "被清空"），而用户在面板上点"保存"显然不是这个意思。
            return SaveChapterResult(ok=False, chapter=chapter, reason="没有可保存的内容")

        target = Path(novel_dir) / "chapters" / chapter_file_name(chapter)
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(target, text)

        return SaveChapterResult(
            ok=True,
            chapter=chapter,
            path=target,
            # 字数统一走 `text_stats.count_words`（非空白、非 Markdown 标记）。
            # 旧实现用 `len(text)`：会把换行与 `#`/`*` 等标记算进去，与
            # `NovelAgent._count_words` 的质量门禁口径不一致 —— 同一章在事件载荷
            # 与门禁判定里是两个数。事件订阅方（时间线/回炉/插图工坊）读到的
            # `words` 必须与"是否达标"用的是同一个数。
            words=count_words(text),
        )
