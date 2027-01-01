"""生成层·章节审校面板：审校当前章节 / 审校上下文（全书趋势 + 一致性）

从 `app/generation_ui.py` 平移而来（拆分批次 4c）；方法体逐字节复制，行为保持不变。
"""

import json
import threading
import tkinter as tk

from app import dialogs
from app.async_runner import safe_after


class GenerationReviewMixin:
    """生成层·章节审校面板（审校 / 趋势与一致性）"""

    def _review_chapter(self):
        """审校当前章节"""
        if not self._check_ready():
            return

        content = self.content_text.get("1.0", tk.END).strip()
        if not content:
            dialogs.showwarning("提示", "没有可审校的内容")
            return

        with self._state_lock:
            ch_num = self.current_chapter

        def run():
            try:
                review = self.agent.review_chapter(ch_num, content)
                score = review.get("overall_score")
                review_json = json.dumps(review, indent=2, ensure_ascii=False)

                # 审校结果已由 `review_chapter` 落盘（memory/reviews/），
                # 这里补两条"单章之外"的信息：全书趋势 + 本章一致性。
                extra = self._review_context(ch_num, content, score)
                payload = review_json + (chr(10) * 2 + extra if extra else "")

                safe_after(self.root, lambda: self._display_review(payload))
                if score is None:
                    self._log("审校未完成：AI 未返回可用评分，请人工确认")
                else:
                    self._log(f"审校完成，评分：{score}")
            except Exception as e:
                self._log(f"审校失败: {e}")
                safe_after(self.root, lambda _exc=e: dialogs.showerror("错误", str(_exc)))

        threading.Thread(target=run, daemon=True).start()

    def _review_context(self, chapter_num: int, content: str, score) -> str:
        """拼出「单章之外」的两段信息：全书趋势 + 本章一致性。

        为什么要拼在审校结果后面：评分本身只说明"这一章怎么样"，
        作者真正需要的是"整本在往哪走"与"有没有和前文对不上"。
        这两件事的数据都已经在 memory/ 里，不展示就等于白存。
        """
        parts: list[str] = []
        # 统一取真实属性 `current_novel_dir`（App 上没有 `novel_dir` 这个"幽灵属性"；
        # 旧写法 `getattr(self, "novel_dir", None)` 恒为 None，靠回退到 agent.memory
        # 才碰巧正确 —— 一旦回退链断了会把错误对象当目录传下去）。
        novel_dir = getattr(self, "current_novel_dir", None)
        if not novel_dir:
            agent_obj = getattr(self, "agent", None)
            novel_dir = getattr(getattr(agent_obj, "memory", None), "novel_dir", None)
        if not novel_dir:
            return ""

        try:
            from app.review_store import format_trend

            trend = format_trend(novel_dir)
            if trend:
                parts.append("──────── 全书评审趋势 ────────" + chr(10) + trend)
        except Exception as exc:  # noqa: BLE001 - 趋势是附加信息
            self._log(f"读取评审趋势失败: {exc}")

        try:
            from app.application.consistency_policy import check_consistency
            from app.consistency import format_issues

            agent = getattr(self, "agent", None)
            memory = getattr(agent, "memory", None)
            genre_getter = getattr(memory, "get_meta", None)
            genre = str(genre_getter("genre", "") or "") if callable(genre_getter) else ""
            result = check_consistency(
                novel_dir,
                chapter_num,
                content,
                config=getattr(agent, "config", None),
                genre=genre,
            )
            if result["summary"]["high"] or result["summary"]["low"]:
                parts.append("──────── 一致性检查 ────────" + chr(10) + format_issues(result))
        except Exception as exc:  # noqa: BLE001 - 一致性是附加信息
            self._log(f"一致性检查失败: {exc}")

        return (chr(10) * 2).join(parts)
