"""生命周期·简介与导入分析面板：简介生成 / 简介展示 / 导入文档 / 导入预览 / AI 分析 / 结果展示

从 `app/lifecycle_ui.py` 平移而来（拆分批次 1b）；方法体逐字节复制，行为保持不变。
"""

import json
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog

from app import UIStyle, dialogs
from app.async_runner import safe_after


class NovelSynopsisMixin:
    """生命周期·简介与导入分析面板（简介 / 文档导入 / AI 分析）"""

    def _generate_synopsis(self):
        """AI生成书籍简介"""
        if not self._check_ready():
            return

        def run():
            try:
                self._log("正在生成书籍简介...")

                meta = self._get_meta()
                settings = self.memory.get_settings() if self.memory else {}
                outline = self.outline if self.outline else []

                system = """你是专业的书籍简介撰写专家。根据小说的世界观、大纲和设定，撰写一段吸引读者的书籍简介。

简介要求：
1. 150-300字
2. 突出故事亮点和卖点
3. 设置悬念，吸引读者
4. 不要剧透关键情节
5. 语言精炼有力"""

                prompt = f"""小说信息：
标题：{meta.get("title", "未命名")}
类型：{meta.get("genre", "未知")}
概念：{meta.get("concept", "无")}

世界观：{json.dumps(settings, ensure_ascii=False)[:500]}

大纲概要：{json.dumps(outline[:10], ensure_ascii=False)[:500]}

请生成书籍简介。"""

                result = self.ai_client.chat([{"role": "user", "content": prompt}], system=system, max_tokens=1000)

                # 保存简介
                synopsis_file = self.current_novel_dir / "synopsis.txt"
                self._atomic_write(synopsis_file, result)

                safe_after(self.root, lambda: self._show_synopsis(result))
                self._log("书籍简介生成完成")

            except Exception as e:
                self._log(f"简介生成失败: {e}")

        threading.Thread(target=run, daemon=True).start()

    def _show_synopsis(self, content: str):
        """显示书籍简介"""
        dialog = tk.Toplevel(self.root)
        dialog.title("书籍简介")
        dialog.geometry("500x400")
        dialog.configure(bg=UIStyle.COLORS["bg_dark"])
        C = UIStyle.COLORS

        tk.Label(dialog, text="书籍简介", font=UIStyle.font("heading"), bg=C["bg_dark"], fg=C["accent_light"]).pack(
            pady=(15, 10)
        )

        synopsis_text = tk.Text(
            dialog,
            wrap=tk.WORD,
            font=UIStyle.font("title_plain"),
            bg=C["bg_card"],
            fg=C["text_primary"],
            padx=20,
            pady=15,
        )
        synopsis_text.pack(fill=tk.BOTH, expand=True, padx=15, pady=5)
        synopsis_text.insert("1.0", content)

        btn_frame = tk.Frame(dialog, bg=C["bg_dark"])
        btn_frame.pack(fill=tk.X, padx=15, pady=10)

        def save():
            new_content = synopsis_text.get("1.0", tk.END).strip()
            synopsis_file = self.current_novel_dir / "synopsis.txt"
            self._atomic_write(synopsis_file, new_content)
            dialog.destroy()
            self._log("书籍简介已保存")

        tk.Button(
            btn_frame, text="保存", command=save, bg=C["success"], fg="white", font=UIStyle.font("body"), padx=20
        ).pack(side=tk.LEFT, padx=5)
        tk.Button(
            btn_frame,
            text="关闭",
            command=dialog.destroy,
            bg=C["bg_light"],
            fg=C["text_primary"],
            font=UIStyle.font("body"),
            padx=15,
        ).pack(side=tk.RIGHT, padx=5)

    def _import_document(self):
        """导入作者文档（txt/docx/md）"""
        file_path = filedialog.askopenfilename(
            title="选择要导入的文档",
            filetypes=[
                ("所有支持格式", "*.txt *.docx *.md"),
                ("TXT文件", "*.txt"),
                ("Word文档", "*.docx"),
                ("Markdown文件", "*.md"),
                ("所有文件", "*.*"),
            ],
        )

        if not file_path:
            return

        try:
            file_path = Path(file_path)
            content = ""

            if file_path.suffix.lower() == ".txt" or file_path.suffix.lower() == ".md":
                content = file_path.read_text(encoding="utf-8")
            elif file_path.suffix.lower() == ".docx":
                try:
                    from docx import Document

                    doc = Document(str(file_path))
                    content = "\n\n".join([para.text for para in doc.paragraphs if para.text.strip()])
                except ImportError:
                    dialogs.showerror(
                        "错误", "需要安装 python-docx 库才能导入 Word 文档\n请运行: pip install python-docx"
                    )
                    return
            else:
                dialogs.showerror("错误", f"不支持的文件格式: {file_path.suffix}")
                return

            if not content.strip():
                dialogs.showwarning("提示", "文档内容为空")
                return

            self._imported_content = content
            self._imported_file = file_path.name

            self._show_import_preview(content, file_path.name)

        except Exception as e:
            dialogs.showerror("错误", f"导入失败: {str(e)}")

    def _show_import_preview(self, content, filename):
        """显示导入内容预览"""
        dialog = tk.Toplevel(self.root)
        dialog.title(f"导入预览 - {filename}")
        dialog.geometry("600x500")
        dialog.configure(bg=UIStyle.COLORS["bg_dark"])
        C = UIStyle.COLORS

        tk.Label(
            dialog, text=f"已导入: {filename}", font=UIStyle.font("title"), bg=C["bg_dark"], fg=C["accent_light"]
        ).pack(pady=(15, 5))

        tk.Label(
            dialog, text=f"字数: {len(content)}", font=UIStyle.font("body"), bg=C["bg_dark"], fg=C["text_secondary"]
        ).pack(pady=(0, 10))

        preview_text = tk.Text(
            dialog, wrap=tk.WORD, font=UIStyle.font("body"), bg=C["bg_card"], fg=C["text_primary"], height=15
        )
        preview_text.pack(fill=tk.BOTH, expand=True, padx=15, pady=5)
        preview_text.insert("1.0", content[:2000] + ("..." if len(content) > 2000 else ""))
        preview_text.config(state=tk.DISABLED)

        btn_frame = tk.Frame(dialog, bg=C["bg_dark"])
        btn_frame.pack(fill=tk.X, padx=15, pady=10)

        def insert_direct():
            self.content_text.insert(tk.INSERT, content)
            dialog.destroy()
            self._log(f"已插入导入内容: {filename}")

        def ai_analyze():
            dialog.destroy()
            self._ai_analyze_content()

        tk.Button(
            btn_frame,
            text="直接插入",
            command=insert_direct,
            bg=C["accent"],
            fg="white",
            font=UIStyle.font("body"),
            padx=15,
        ).pack(side=tk.LEFT, padx=5)
        tk.Button(
            btn_frame,
            text="AI分析建议",
            command=ai_analyze,
            bg=C["success"],
            fg="white",
            font=UIStyle.font("body"),
            padx=15,
        ).pack(side=tk.LEFT, padx=5)
        tk.Button(
            btn_frame,
            text="取消",
            command=dialog.destroy,
            bg=C["bg_light"],
            fg=C["text_primary"],
            font=UIStyle.font("body"),
            padx=15,
        ).pack(side=tk.RIGHT, padx=5)

    def _ai_analyze_content(self):
        """AI分析导入的内容并给出建议"""
        if not hasattr(self, "_imported_content") or not self._imported_content:
            dialogs.showwarning("提示", "请先导入文档（创作流程 → 导入文档）")
            return

        if not self._check_ready():
            return

        content = self._imported_content
        filename = self._imported_file

        def run():
            try:
                self._log(f"正在AI分析导入内容: {filename}...")

                meta = self._get_meta()
                outline = self.outline if self.outline else []

                system = """你是专业小说顾问。分析导入的文档内容，给出详细的创作建议。

分析维度：
1. 内容摘要（200字以内）
2. 写作风格分析
3. 优点与亮点
4. 需要改进的地方
5. 与当前小说的关联建议
6. 下一步创作建议（具体可执行的3-5条建议）

输出格式要求：
- 使用清晰的标题和分段
- 建议要具体可执行
- 语言要专业但易懂"""

                context = f"当前小说：《{meta.get('title', '未命名')}》\n类型：{meta.get('genre', '未知')}\n"
                if outline:
                    context += f"大纲章节数：{len(outline)}\n"

                prompt = f"""{context}

导入的文档内容（文件名：{filename}）：
---
{content[:3000]}
---

请分析以上内容并给出创作建议。"""

                result = self.ai_client.chat([{"role": "user", "content": prompt}], system=system, max_tokens=3000)

                safe_after(self.root, lambda: self._display_analysis_result(result, filename))
                self._log("AI分析完成")

            except Exception as e:
                self._log(f"AI分析失败: {e}")

        threading.Thread(target=run, daemon=True).start()

    def _display_analysis_result(self, analysis, filename):
        """显示AI分析结果"""
        dialog = tk.Toplevel(self.root)
        dialog.title(f"AI分析报告 - {filename}")
        dialog.geometry("700x600")
        dialog.configure(bg=UIStyle.COLORS["bg_dark"])
        C = UIStyle.COLORS

        tk.Label(dialog, text="AI分析报告", font=UIStyle.font("heading"), bg=C["bg_dark"], fg=C["accent_light"]).pack(
            pady=(15, 10)
        )

        result_text = tk.Text(
            dialog, wrap=tk.WORD, font=UIStyle.font("subtitle"), bg=C["bg_card"], fg=C["text_primary"], padx=20, pady=15
        )
        result_text.pack(fill=tk.BOTH, expand=True, padx=15, pady=5)
        result_text.insert("1.0", analysis)

        scrollbar = tk.Scrollbar(result_text, command=result_text.yview)
        result_text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        btn_frame = tk.Frame(dialog, bg=C["bg_dark"])
        btn_frame.pack(fill=tk.X, padx=15, pady=10)

        def insert_content():
            if hasattr(self, "_imported_content"):
                self.content_text.insert(tk.INSERT, self._imported_content)
                dialog.destroy()
                self._log("已插入导入内容")

        def use_as_reference():
            if self.note_manager:
                self.note_manager.add_project_note("AI分析参考", analysis)
                self._log("分析结果已保存到笔记")
            dialog.destroy()

        tk.Button(
            btn_frame,
            text="插入原文",
            command=insert_content,
            bg=C["accent"],
            fg="white",
            font=UIStyle.font("body"),
            padx=15,
        ).pack(side=tk.LEFT, padx=5)
        tk.Button(
            btn_frame,
            text="保存为参考",
            command=use_as_reference,
            bg=C["success"],
            fg="white",
            font=UIStyle.font("body"),
            padx=15,
        ).pack(side=tk.LEFT, padx=5)
        tk.Button(
            btn_frame,
            text="关闭",
            command=dialog.destroy,
            bg=C["bg_light"],
            fg=C["text_primary"],
            font=UIStyle.font("body"),
            padx=15,
        ).pack(side=tk.RIGHT, padx=5)
