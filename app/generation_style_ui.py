"""生成层·风格与审校面板：风格优化 / 风格模仿 / 章节回顾 / 决策编辑

从 `app/generation_ui.py` 平移而来（拆分批次 1a）；方法体逐字节复制，行为保持不变。
"""

import json
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, scrolledtext, ttk

from loguru import logger

from app import UIStyle, dialogs
from app.async_runner import safe_after
from app.storage import atomic_write_text


class GenerationStyleMixin:
    """生成层·风格与审校面板（风格优化 / 风格模仿 / 章节回顾 / 决策编辑）"""

    def _style_optimize(self):
        """风格优化当前章节"""
        if not self._check_ready():
            return

        content = self.content_text.get("1.0", tk.END).strip()
        if not content:
            dialogs.showwarning("提示", "没有可优化的内容")
            return

        def run():
            try:
                self._log("正在进行风格优化...")

                settings = self.memory.get_settings() if self.memory else {}
                meta = self._get_meta()

                system = f"""你是专业小说风格优化师。小说类型：{meta.get("genre", "未知")}
世界观：{json.dumps(settings, ensure_ascii=False)[:300] if settings else "未知"}

优化要求：
1. 保持原文情节和结构
2. 增强文学性和可读性
3. 优化句式和用词
4. 增加细节描写（适当）
5. 确保风格一致
6. 直接输出优化后的内容"""

                prompt = f"请优化以下章节内容：\n\n{content[:3000]}"

                result = self.ai_client.chat([{"role": "user", "content": prompt}], system=system, max_tokens=4000)

                safe_after(self.root, lambda: self._display_optimized(result))
                self._log("风格优化完成")

            except Exception as e:
                self._log(f"风格优化失败: {e}")

        threading.Thread(target=run, daemon=True).start()

    def _style_imitation(self):
        """仿写风格 - 从文件夹导入多个作者的作品进行风格模仿"""
        if not self._check_ready():
            return

        dialog = tk.Toplevel(self.root)
        dialog.title("仿写风格 - 模仿作者写作风格")
        dialog.geometry("750x650")
        dialog.configure(bg=UIStyle.COLORS["bg_dark"])
        C = UIStyle.COLORS

        tk.Label(dialog, text="仿写风格", font=UIStyle.font("heading"), bg=C["bg_dark"], fg=C["accent_light"]).pack(
            pady=(15, 10)
        )

        # 已导入的作者风格列表
        style_frame = tk.LabelFrame(
            dialog, text=" 已导入的作者风格 ", bg=C["bg_dark"], fg=C["accent_light"], font=UIStyle.font("body")
        )
        style_frame.pack(fill=tk.BOTH, expand=True, padx=15, pady=5)

        style_list = tk.Listbox(
            style_frame,
            bg=C["bg_card"],
            fg=C["text_primary"],
            font=UIStyle.font("body"),
            height=6,
            selectmode=tk.EXTENDED,
        )
        style_list.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # 存储风格数据
        self._imported_styles = getattr(self, "_imported_styles", [])
        for style in self._imported_styles:
            style_list.insert(tk.END, f"{style.get('author', '未知')} - {style.get('unique_features', '')[:30]}...")

        # 操作按钮
        btn_frame = tk.Frame(style_frame, bg=C["bg_dark"])
        btn_frame.pack(fill=tk.X, padx=5, pady=5)

        def import_author_folder():
            """导入作者作品文件夹"""
            folder = filedialog.askdirectory(title="选择包含作者作品的文件夹")
            if not folder:
                return

            folder = Path(folder)
            texts = []

            # 读取文件夹中的所有文本文件
            for f in folder.glob("*"):
                if f.suffix.lower() in [".txt", ".md"]:
                    try:
                        texts.append((f.stem, f.read_text(encoding="utf-8")))
                    except Exception as e:
                        logger.debug(f"读取文件失败 {f.name}: {e}")
                elif f.suffix.lower() == ".docx":
                    try:
                        from docx import Document

                        doc = Document(str(f))
                        text = "\n".join([p.text for p in doc.paragraphs if p.text.strip()])
                        texts.append((f.stem, text))
                    except ImportError:
                        dialogs.showwarning("提示", "需要安装 python-docx 才能读取 Word 文档")
                        return

            if not texts:
                dialogs.showwarning("提示", "文件夹中没有找到可读取的文本文件")
                return

            # 分析每个文件的风格
            def analyze_all():
                for name, text in texts:
                    if len(text) > 100:  # 至少100字才分析
                        style = self.agent.analyze_style(text[:3000], name)
                        self._imported_styles.append(style)
                        safe_after(
                            self.root,
                            lambda s=style: style_list.insert(
                                tk.END, f"{s.get('author', '未知')} - {s.get('unique_features', '')[:30]}..."
                            ),
                        )

                safe_after(self.root, lambda: dialogs.showinfo("完成", f"已导入 {len(texts)} 个作者的风格"))
                self._log(f"已导入 {len(texts)} 个作者的风格特征")

            self._log("正在分析作者风格...")
            threading.Thread(target=analyze_all, daemon=True).start()

        def import_single_file():
            """导入单个文件分析风格"""
            file_path = filedialog.askopenfilename(
                title="选择作者作品",
                filetypes=[("文本文件", "*.txt *.md"), ("Word文档", "*.docx"), ("所有文件", "*.*")],
            )
            if not file_path:
                return

            file_path = Path(file_path)
            text = ""

            try:
                if file_path.suffix.lower() in [".txt", ".md"]:
                    text = file_path.read_text(encoding="utf-8")
                elif file_path.suffix.lower() == ".docx":
                    from docx import Document

                    doc = Document(str(file_path))
                    text = "\n".join([p.text for p in doc.paragraphs if p.text.strip()])
            except Exception as e:
                dialogs.showerror("错误", f"读取文件失败: {e}")
                return

            if len(text) < 100:
                dialogs.showwarning("提示", "文本内容太少，无法准确分析风格")
                return

            author_name = tk.simpledialog.askstring("作者名称", "请输入作者名称:", initialvalue=file_path.stem)
            if not author_name:
                return

            def analyze():
                style = self.agent.analyze_style(text[:3000], author_name)
                self._imported_styles.append(style)
                safe_after(
                    self.root,
                    lambda: style_list.insert(
                        tk.END, f"{style.get('author', '未知')} - {style.get('unique_features', '')[:30]}..."
                    ),
                )
                safe_after(self.root, lambda: dialogs.showinfo("完成", f"已分析 {author_name} 的风格"))
                self._log(f"已分析 {author_name} 的写作风格")

            self._log(f"正在分析 {author_name} 的风格...")
            threading.Thread(target=analyze, daemon=True).start()

        def remove_selected():
            """移除选中的风格"""
            selected = style_list.curselection()
            for idx in reversed(selected):
                style_list.delete(idx)
                if idx < len(self._imported_styles):
                    self._imported_styles.pop(idx)

        tk.Button(
            btn_frame,
            text="导入文件夹",
            command=import_author_folder,
            bg=C["accent"],
            fg="white",
            font=UIStyle.font("label"),
            padx=10,
        ).pack(side=tk.LEFT, padx=3)
        tk.Button(
            btn_frame,
            text="导入单个文件",
            command=import_single_file,
            bg=C["bg_light"],
            fg=C["text_primary"],
            font=UIStyle.font("label"),
            padx=10,
        ).pack(side=tk.LEFT, padx=3)
        tk.Button(
            btn_frame,
            text="移除选中",
            command=remove_selected,
            bg=C["error"],
            fg="white",
            font=UIStyle.font("label"),
            padx=10,
        ).pack(side=tk.RIGHT, padx=3)

        # 创作设置
        write_frame = tk.LabelFrame(
            dialog, text=" 仿写创作 ", bg=C["bg_dark"], fg=C["accent_light"], font=UIStyle.font("body")
        )
        write_frame.pack(fill=tk.X, padx=15, pady=5)

        # 创作提示
        tk.Label(write_frame, text="创作提示:", bg=C["bg_dark"], fg=C["text_primary"]).pack(
            anchor=tk.W, padx=10, pady=(5, 3)
        )
        prompt_text = tk.Text(
            write_frame, wrap=tk.WORD, font=UIStyle.font("body"), bg=C["bg_card"], fg=C["text_primary"], height=3
        )
        prompt_text.pack(fill=tk.X, padx=10, pady=3)
        prompt_text.insert("1.0", "请用模仿的风格写一段关于...")

        # 字数设置
        params_frame = tk.Frame(write_frame, bg=C["bg_dark"])
        params_frame.pack(fill=tk.X, padx=10, pady=5)
        tk.Label(params_frame, text="字数:", bg=C["bg_dark"], fg=C["text_primary"]).pack(side=tk.LEFT)
        word_count_var = tk.StringVar(value="3000")
        ttk.Combobox(
            params_frame, textvariable=word_count_var, values=["500", "1000", "2000", "3000", "5000"], width=8
        ).pack(side=tk.LEFT, padx=5)

        # 模式选择
        mode_var = tk.StringVar(value="single")
        tk.Radiobutton(
            params_frame,
            text="单一风格",
            variable=mode_var,
            value="single",
            bg=C["bg_dark"],
            fg=C["text_primary"],
            selectcolor=C["bg_dark"],
        ).pack(side=tk.LEFT, padx=10)
        tk.Radiobutton(
            params_frame,
            text="融合风格",
            variable=mode_var,
            value="blend",
            bg=C["bg_dark"],
            fg=C["text_primary"],
            selectcolor=C["bg_dark"],
        ).pack(side=tk.LEFT, padx=10)

        def start_imitation():
            """开始仿写"""
            if not self._imported_styles:
                dialogs.showwarning("提示", "请先导入至少一个作者的风格")
                return

            prompt = prompt_text.get("1.0", tk.END).strip()
            if not prompt:
                dialogs.showwarning("提示", "请输入创作提示")
                return

            word_count = int(word_count_var.get())
            mode = mode_var.get()
            selected = style_list.curselection()

            if mode == "single":
                if not selected:
                    dialogs.showwarning("提示", "请选择一个作者风格")
                    return
                style = self._imported_styles[selected[0]]

                def generate():
                    try:
                        self._log(f"正在使用 {style.get('author', '')} 的风格创作...")
                        result = self.agent.generate_with_style(prompt, style, word_count)
                        safe_after(self.root, lambda: self._display_generated(result))
                        self._log("仿写完成")
                    except Exception as e:
                        self._log(f"仿写失败: {e}")

                threading.Thread(target=generate, daemon=True).start()
            else:
                # 融合模式
                if len(selected) < 2:
                    dialogs.showwarning("提示", "融合模式需要选择至少2个风格")
                    return
                styles = [self._imported_styles[i] for i in selected]

                def generate():
                    try:
                        self._log("正在融合多个风格创作...")
                        result = self.agent.blend_styles(styles, prompt, word_count)
                        safe_after(self.root, lambda: self._display_generated(result))
                        self._log("风格融合创作完成")
                    except Exception as e:
                        self._log(f"风格融合失败: {e}")

                threading.Thread(target=generate, daemon=True).start()

        def apply_to_chapter():
            """将仿写结果应用到当前章节"""
            if not self._imported_styles:
                dialogs.showwarning("提示", "请先导入风格")
                return

            selected = style_list.curselection()
            if not selected:
                dialogs.showwarning("提示", "请选择一个风格")
                return

            style = self._imported_styles[selected[0]]
            current_content = self.content_text.get("1.0", tk.END).strip()

            if not current_content:
                dialogs.showwarning("提示", "当前章节没有内容")
                return

            def rewrite():
                try:
                    self._log(f"正在用 {style.get('author', '')} 的风格重写当前章节...")
                    prompt = f"请用以下风格重写这段内容：\n\n{current_content[:2000]}"
                    result = self.agent.generate_with_style(prompt, style, len(current_content))
                    safe_after(self.root, lambda: self._display_generated(result))
                    self._log("风格重写完成")
                except Exception as e:
                    self._log(f"风格重写失败: {e}")

            threading.Thread(target=rewrite, daemon=True).start()

        action_frame = tk.Frame(write_frame, bg=C["bg_dark"])
        action_frame.pack(fill=tk.X, padx=10, pady=10)
        tk.Button(
            action_frame,
            text="开始仿写",
            command=start_imitation,
            bg=C["success"],
            fg="white",
            font=UIStyle.font("subtitle_bold"),
            padx=20,
            pady=5,
        ).pack(side=tk.LEFT, padx=5)
        tk.Button(
            action_frame,
            text="用选中风格重写当前章节",
            command=apply_to_chapter,
            bg=C["warning"],
            fg="white",
            font=UIStyle.font("body"),
            padx=15,
        ).pack(side=tk.LEFT, padx=5)

    def _edit_decision(self, dialog, all_branches, selected_idx, timelines, tl_name, main_file, refresh_callback):
        """编辑选中的决策点"""
        idx = selected_idx[0]
        if idx < 0 or idx >= len(all_branches):
            dialogs.showwarning("提示", "请先在左侧点击选择一个决策点")
            return

        br = all_branches[idx]

        edit_dlg = tk.Toplevel(dialog)
        edit_dlg.title("编辑决策点")
        edit_dlg.geometry("500x450")
        edit_dlg.configure(bg=UIStyle.COLORS["bg_dark"])
        C = UIStyle.COLORS

        tk.Label(
            edit_dlg, text="编辑决策点", font=UIStyle.font("subtitle_bold"), bg=C["bg_dark"], fg=C["accent_text"]
        ).pack(pady=8)

        fields = [
            ("决策情境 (decision)", "decision", 60),
            ("选择方案 (chosen)", "chosen", 40),
            ("另一可能 (alternative)", "alternative", 40),
            ("分支故事 (story)", "story", 200),
        ]

        entries = {}
        for label, key, height in fields:
            tk.Label(edit_dlg, text=label, font=UIStyle.font("label"), bg=C["bg_dark"], fg=C["text_primary"]).pack(
                anchor=tk.W, padx=15, pady=(8, 1)
            )

            if height > 80:
                entry = tk.Text(
                    edit_dlg,
                    height=5,
                    font=UIStyle.font("label"),
                    bg=C["bg_medium"],
                    fg=C["text_primary"],
                    relief=tk.FLAT,
                    padx=8,
                    pady=5,
                )
            else:
                entry = tk.Entry(
                    edit_dlg, font=UIStyle.font("label"), bg=C["bg_medium"], fg=C["text_primary"], relief=tk.FLAT
                )
            entry.pack(fill=tk.X, padx=15)
            entries[key] = entry

        # 填充当前值
        for key, entry in entries.items():
            val = br.get(key, "")
            if isinstance(entry, tk.Text):
                entry.insert("1.0", val)
            else:
                entry.insert(0, val)

        def save_edit():
            for key, entry in entries.items():
                val = entry.get("1.0", tk.END).strip() if isinstance(entry, tk.Text) else entry.get().strip()
                br[key] = val

            # 回写文件
            target = next((t for t in timelines if t.get("name") == tl_name), None)
            if target:
                target_file = self.current_novel_dir / "timelines" / target["_file"]
                # 原子写：世界线文件被截断后 `_load` 读不回来，用户编辑的决策点会整份丢失。
                atomic_write_text(target_file, json.dumps(target, indent=2, ensure_ascii=False))
                self._log("[世界线] 决策点已编辑保存")

            edit_dlg.destroy()
            refresh_callback()

        tk.Button(
            edit_dlg,
            text="💾 保存",
            font=UIStyle.font("body"),
            padx=20,
            bg=C["accent"],
            fg="white",
            relief=tk.FLAT,
            command=save_edit,
        ).pack(pady=10)

    def _chapter_review(self):
        """章节回顾 - AI生成最近章节摘要"""
        if not self.current_novel_dir:
            dialogs.showwarning("提示", "请先打开小说")
            return

        meta = self._get_meta()
        total = meta.get("total_chapters", meta.get("chapter_count", 0)) or len(self.outline)
        if total == 0:
            dialogs.showwarning("提示", "还没有章节")
            return

        dialog = tk.Toplevel(self.root)
        dialog.title("章节回顾")
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w, h = min(700, sw - 60), int(sh * 0.7)
        x, y = (sw - w) // 2, (sh - h) // 2
        dialog.geometry(f"{w}x{h}+{x}+{y}")
        dialog.configure(bg=UIStyle.COLORS["bg_dark"])
        C = UIStyle.COLORS

        tk.Label(
            dialog,
            text=f"📖《{meta.get('title', '小说')}》章节回顾",
            font=UIStyle.font("title"),
            bg=C["bg_dark"],
            fg=C["accent_text"],
        ).pack(pady=10)

        review_text = scrolledtext.ScrolledText(
            dialog,
            wrap=tk.WORD,
            font=UIStyle.font("body"),
            bg=C["bg_card"],
            fg=C["text_primary"],
            relief=tk.FLAT,
            padx=15,
            pady=15,
        )
        review_text.pack(fill=tk.BOTH, expand=True, padx=20, pady=5)

        # 读取最近5章摘要
        summaries = []
        for n in range(max(1, total - 4), total + 1):
            summary_file = self.current_novel_dir / "summaries" / f"chapter_{n:05d}_summary.txt"
            if summary_file.exists():
                summaries.append(summary_file.read_text(encoding="utf-8"))

        if summaries:
            review_text.insert("1.0", "\n\n---\n\n".join(summaries))
        else:
            review_text.insert("1.0", "暂无章节摘要，请先使用自动创作生成内容。")

        review_text.config(state=tk.DISABLED)

        tk.Button(
            dialog,
            text="关闭",
            font=UIStyle.font("body"),
            padx=20,
            bg=C["bg_light"],
            fg=C["text_primary"],
            command=dialog.destroy,
        ).pack(pady=10)
