"""应用外壳层：主窗口构建 / 运行循环 / 日志 / 状态栏 / 帮助关于

从 novel_app.py (P2-1 巨石拆分) 自动产生；方法体逐字节复制自原 NovelWriterApp，行为保持不变。
"""

import json
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import scrolledtext, ttk

from loguru import logger

from app import UIStyle, __version__, dialogs
from app.async_runner import safe_after
from app.ui_scroll import bind_wheel_to_tree


class ShellMixin:
    """应用外壳层：主窗口构建 / 运行循环 / 日志 / 状态栏 / 帮助关于"""

    def _create_widgets(self):
        """创建主界面 - 深色主题美化版"""
        C = UIStyle.COLORS

        from app.ui.panels import ui_kit

        # ===== 顶部应用栏（v3.5 视觉重排）=====
        # 由"整条高饱和大色块 + 重复标题"改为低噪应用栏：品牌徽标 + 主操作（新建/打开）
        # + 次级工具动作 + 右侧状态胶囊。主色只留给真正的主动作。
        header = tk.Frame(
            self.root,
            bg=C["bg_medium"],
            height=56,
            highlightbackground=C["border"],
            highlightthickness=1,
        )
        header.pack(fill=tk.X)
        header.pack_propagate(False)

        title_frame = tk.Frame(header, bg=C["bg_medium"])
        title_frame.pack(side=tk.LEFT, fill=tk.Y, padx=18)

        tk.Label(
            title_frame,
            text="AI",
            font=UIStyle.font("mono_small_bold"),
            bg=C["accent"],
            fg=C["text_inverse"],
            padx=8,
            pady=4,
        ).pack(side=tk.LEFT, pady=16)
        tk.Label(
            title_frame,
            text="小说创作工坊",
            font=UIStyle.font("heading"),
            bg=C["bg_medium"],
            fg=C["text_primary"],
        ).pack(side=tk.LEFT, padx=(10, 0))
        tk.Label(
            title_frame,
            text=f"v{__version__}",
            font=UIStyle.font("caption"),
            bg=C["bg_medium"],
            fg=C["text_muted"],
        ).pack(side=tk.LEFT, padx=(6, 0), pady=(18, 0))

        header_right = tk.Frame(header, bg=C["bg_medium"])
        header_right.pack(side=tk.RIGHT, fill=tk.Y, padx=16)

        self.status_indicator = tk.Label(
            header_right,
            text="● 未配置",
            font=UIStyle.font("caption_bold"),
            bg=C["bg_light"],
            fg=C["warning_text"],
            padx=10,
            pady=4,
        )
        self.status_indicator.pack(side=tk.RIGHT, pady=16, padx=(10, 0))

        nav_frame = tk.Frame(header_right, bg=C["bg_medium"])
        nav_frame.pack(side=tk.RIGHT)
        for text, cmd, kind in (
            ("新建", self._new_novel, "primary"),
            ("打开", self._open_novel, "secondary"),
            ("导出", self._export_txt, "ghost"),
            ("格式转换", self._show_format_converter, "ghost"),
            ("插入图片", self._insert_image, "ghost"),
            ("云端上传/下载", self._cloud_sync, "ghost"),
            ("设置", self._show_settings, "secondary"),
        ):
            button = ui_kit.button(nav_frame, text, cmd, kind=kind, padx=10, pady=5)
            button.pack(side=tk.LEFT, padx=2, pady=15)

        # ===== 主内容区 - 三栏布局 =====
        main_container = tk.Frame(self.root, bg=C["bg_dark"])
        main_container.pack(fill=tk.BOTH, expand=True)

        # 工作台快捷条：去掉与顶部重复的产品名，只保留"当前在做什么"+ 唯一高频动作
        toolbar = tk.Frame(main_container, bg=C["bg_dark"], height=44)
        toolbar.pack(fill=tk.X, padx=0, pady=0)
        toolbar.pack_propagate(False)

        tk.Label(
            toolbar,
            text="写作工作台",
            font=UIStyle.font("subtitle_bold"),
            bg=C["bg_dark"],
            fg=C["text_primary"],
        ).pack(side=tk.LEFT, padx=(18, 8))
        tk.Label(
            toolbar,
            text="章节、设定、审校与工具，一处完成",
            font=UIStyle.font("caption"),
            bg=C["bg_dark"],
            fg=C["text_muted"],
        ).pack(side=tk.LEFT)

        self._continue_toolbar_btn = ui_kit.button(
            toolbar,
            "✍ 续写新章",
            lambda: self._continue_novel(),
            kind="primary",
            padx=12,
            pady=4,
        )
        self._continue_toolbar_btn.pack(side=tk.RIGHT, padx=18, pady=8)

        # 左侧面板 - 可滚动 (280px)
        left_container = tk.Frame(main_container, bg=C["bg_dark"], width=280)
        left_container.pack(side=tk.LEFT, fill=tk.BOTH, padx=0, pady=0)
        left_container.pack_propagate(False)

        # 左侧滚动画布
        left_canvas = tk.Canvas(left_container, bg=C["bg_medium"], highlightthickness=0, bd=0, width=280)
        left_scrollbar = ttk.Scrollbar(
            left_container, orient=tk.VERTICAL, command=left_canvas.yview, style="Dark.Vertical.TScrollbar"
        )
        left_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        left_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        left_canvas.configure(yscrollcommand=left_scrollbar.set)

        left_panel = tk.Frame(left_canvas, bg=C["bg_medium"])
        left_canvas.create_window((0, 0), window=left_panel, anchor=tk.NW)

        def on_left_canvas_configure(event):
            left_canvas.itemconfig(1, width=event.width)

        left_canvas.bind("<Configure>", on_left_canvas_configure)

        # 鼠标滚轮绑定
        def on_left_scroll(event):
            left_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        # 容器自身先绑上；**内容**的递归绑定留到 `_create_widgets` 末尾
        # （左栏的按钮/标签在第 500 行之后才创建，此刻递归等于绑了个空壳）。
        left_canvas.bind("<MouseWheel>", on_left_scroll)
        left_scrollbar.bind("<MouseWheel>", on_left_scroll)

        # 左侧 - 小说信息卡片（眉题 + 标题 + 三行元信息；细边框卡片代替裸块）
        info_card = tk.Frame(
            left_panel,
            bg=C["bg_card"],
            highlightbackground=C["border"],
            highlightthickness=1,
            bd=0,
        )
        info_card.pack(fill=tk.X, padx=10, pady=(10, 8))
        info_body = tk.Frame(info_card, bg=C["bg_card"])
        info_body.pack(fill=tk.X, padx=14, pady=12)

        tk.Label(
            info_body,
            text="当前作品",
            font=UIStyle.font("caption_bold"),
            bg=C["bg_card"],
            fg=C["accent_text"],
        ).pack(anchor=tk.W)

        self.title_var = tk.StringVar(value="未创建小说")
        tk.Label(
            info_body,
            textvariable=self.title_var,
            font=UIStyle.font("title"),
            bg=C["bg_card"],
            fg=C["text_primary"],
            anchor=tk.W,
            justify=tk.LEFT,
            wraplength=220,
        ).pack(anchor=tk.W, pady=(4, 0))

        info_grid = tk.Frame(info_body, bg=C["bg_card"])
        info_grid.pack(fill=tk.X, pady=(8, 0))
        info_grid.grid_columnconfigure(1, weight=1)

        self.genre_var = tk.StringVar(value="-")
        self.chapter_var = tk.StringVar(value="0/0")
        self.word_count_var = tk.StringVar(value="0")

        for i, (label, var) in enumerate(
            [("类型", self.genre_var), ("进度", self.chapter_var), ("字数", self.word_count_var)]
        ):
            tk.Label(
                info_grid,
                text=label,
                font=UIStyle.font("caption"),
                bg=C["bg_card"],
                fg=C["text_muted"],
                width=4,
                anchor=tk.W,
            ).grid(row=i, column=0, sticky=tk.W, pady=2)
            tk.Label(
                info_grid,
                textvariable=var,
                font=UIStyle.font("label"),
                bg=C["bg_card"],
                fg=C["text_secondary"],
                anchor=tk.W,
            ).grid(row=i, column=1, sticky=tk.W, padx=(6, 0), pady=2)

        # 左侧 - 创作模式（主动作唯一高亮；其余工具按钮收为中性表面，消除彩虹堆叠）
        mode_frame = tk.Frame(
            left_panel,
            bg=C["bg_medium"],
            highlightbackground=C["border"],
            highlightthickness=1,
            bd=0,
        )
        mode_frame.pack(fill=tk.X, padx=10, pady=(0, 8))
        mode_body = tk.Frame(mode_frame, bg=C["bg_medium"])
        mode_body.pack(fill=tk.X, padx=12, pady=10)

        tk.Label(
            mode_body,
            text="创作模式",
            font=UIStyle.font("caption_bold"),
            bg=C["bg_medium"],
            fg=C["accent_text"],
        ).pack(anchor=tk.W, pady=(0, 6))

        # 自动创作 + 停止 同一行
        btn_row = tk.Frame(mode_body, bg=C["bg_medium"])
        btn_row.pack(fill=tk.X, pady=2)

        self.auto_btn = ui_kit.button(btn_row, "自动创作", self._auto_generate, kind="primary", padx=10, pady=6)
        self.auto_btn.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))

        self.stop_btn = ui_kit.button(btn_row, "停止", self._stop_generate, kind="danger", padx=10, pady=6)
        self.stop_btn.pack(side=tk.RIGHT)

        # AI辅助写作按钮
        self.assist_btn = ui_kit.button(
            mode_body,
            "✦ AI辅助写作 (F11)",
            self._open_fullscreen_writer,
            kind="secondary",
            padx=10,
            pady=6,
        )
        self.assist_btn.pack(fill=tk.X, pady=(6, 2))

        # 续写按钮（次级强调：accent_bg 深底 + accent_light 文字，不抢主动作）
        self.continue_btn = tk.Button(
            mode_body,
            text="✍ 续写新章",
            font=UIStyle.font("body_bold"),
            bg=C["accent_bg"],
            fg=C["accent_light"],
            relief=tk.FLAT,
            bd=0,
            padx=10,
            pady=6,
            cursor="hand2",
            activebackground=C["hover"],
            activeforeground=C["accent_light"],
            highlightthickness=0,
            command=self._continue_novel,
        )
        self.continue_btn.pack(fill=tk.X, pady=2)

        # 重新创作按钮（中性表面 + 语义文字色，避免红黄大色块）
        regen_row = tk.Frame(mode_body, bg=C["bg_medium"])
        regen_row.pack(fill=tk.X, pady=2)

        self.regen_chapter_btn = tk.Button(
            regen_row,
            text="重新创作本章",
            font=UIStyle.font("caption"),
            bg=C["bg_light"],
            fg=C["text_secondary"],
            relief=tk.FLAT,
            bd=0,
            padx=6,
            pady=4,
            cursor="hand2",
            highlightthickness=0,
            activebackground=C["hover"],
            activeforeground=C["text_primary"],
            command=self._regen_current_chapter,
        )
        self.regen_chapter_btn.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))

        self.regen_all_btn = tk.Button(
            regen_row,
            text="全部重写",
            font=UIStyle.font("caption"),
            bg=C["bg_light"],
            fg=C["error_text"],
            relief=tk.FLAT,
            bd=0,
            padx=6,
            pady=4,
            cursor="hand2",
            highlightthickness=0,
            activebackground=C["hover"],
            activeforeground=C["error_text"],
            command=self._regen_all_chapters,
        )
        self.regen_all_btn.pack(side=tk.RIGHT)

        # 辅助工具（2×2 等宽网格，降低纵向占用）
        tool_grid = tk.Frame(mode_body, bg=C["bg_medium"])
        tool_grid.pack(fill=tk.X, pady=(6, 0))
        for col in range(2):
            tool_grid.grid_columnconfigure(col, weight=1)

        self.review_btn = ui_kit.button(
            tool_grid, "◎ 章节回顾 (F12)", self._chapter_review, kind="secondary", padx=6, pady=4
        )
        self.review_btn.grid(row=0, column=0, sticky="ew", padx=(0, 2), pady=2)

        self.cover_btn = ui_kit.button(tool_grid, "▣ 生成封面", self._generate_cover, kind="secondary", padx=6, pady=4)
        self.cover_btn.grid(row=0, column=1, sticky="ew", padx=(2, 0), pady=2)

        self.timeline_btn = ui_kit.button(
            tool_grid, "⌁ 世界线/时间线", self._open_timeline, kind="secondary", padx=6, pady=4
        )
        self.timeline_btn.grid(row=1, column=0, sticky="ew", padx=(0, 2), pady=2)

        self.extend_btn = ui_kit.button(tool_grid, "＋ 续写小说", self._extend_novel, kind="secondary", padx=6, pady=4)
        self.extend_btn.grid(row=1, column=1, sticky="ew", padx=(2, 0), pady=2)

        # 左侧 - 创作流程（卡片化 + 分节标题）
        agent_frame = tk.Frame(
            left_panel,
            bg=C["bg_medium"],
            highlightbackground=C["border"],
            highlightthickness=1,
            bd=0,
        )
        agent_frame.pack(fill=tk.X, padx=10, pady=(0, 8))
        agent_body = tk.Frame(agent_frame, bg=C["bg_medium"])
        agent_body.pack(fill=tk.X, padx=12, pady=10)

        tk.Label(
            agent_body,
            text="创作流程",
            font=UIStyle.font("caption_bold"),
            bg=C["bg_medium"],
            fg=C["accent_text"],
        ).pack(anchor=tk.W, pady=(0, 4))

        # 基础步骤
        basic_label = tk.Label(
            agent_body, text="基础设置", font=UIStyle.font("caption"), bg=C["bg_medium"], fg=C["text_muted"]
        )
        basic_label.pack(anchor=tk.W, pady=(2, 2))

        basic_steps = [
            ("1. 世界观设定", self._gen_settings),
            ("2. 角色创建", self._gen_characters),
            ("3. 故事大纲", self._gen_outline),
        ]

        for text, cmd in basic_steps:
            btn = tk.Button(
                agent_body,
                text=text,
                font=UIStyle.font("label"),
                bg=C["bg_medium"],
                fg=C["text_secondary"],
                relief=tk.FLAT,
                bd=0,
                padx=6,
                pady=4,
                cursor="hand2",
                anchor=tk.W,
                activebackground=C["hover"],
                activeforeground=C["text_primary"],
                highlightthickness=0,
                command=cmd,
            )
            btn.pack(fill=tk.X, pady=1)

        # 创作步骤
        write_label = tk.Label(
            agent_body, text="章节创作", font=UIStyle.font("caption"), bg=C["bg_medium"], fg=C["text_muted"]
        )
        write_label.pack(anchor=tk.W, pady=(8, 2))

        write_steps = [
            ("4. 生成初稿", self._gen_chapter),
            ("5. AI审校", self._review_chapter),
            ("6. 风格优化", self._style_optimize),
            ("7. 保存章节", self._save_chapter),
        ]

        for text, cmd in write_steps:
            btn = tk.Button(
                agent_body,
                text=text,
                font=UIStyle.font("label"),
                bg=C["bg_medium"],
                fg=C["text_secondary"],
                relief=tk.FLAT,
                bd=0,
                padx=6,
                pady=4,
                cursor="hand2",
                anchor=tk.W,
                activebackground=C["hover"],
                activeforeground=C["text_primary"],
                highlightthickness=0,
                command=cmd,
            )
            btn.pack(fill=tk.X, pady=1)

        # 导入与分析
        import_label = tk.Label(
            agent_body, text="导入分析", font=UIStyle.font("caption"), bg=C["bg_medium"], fg=C["text_muted"]
        )
        import_label.pack(anchor=tk.W, pady=(8, 2))

        import_steps = [
            ("导入文档", self._import_document),
            ("AI分析建议", self._ai_analyze_content),
        ]

        for text, cmd in import_steps:
            btn = tk.Button(
                agent_body,
                text=text,
                font=UIStyle.font("label"),
                bg=C["accent_bg"],
                fg=C["accent_light"],
                relief=tk.FLAT,
                bd=0,
                padx=6,
                pady=4,
                cursor="hand2",
                anchor=tk.W,
                activebackground=C["hover"],
                activeforeground=C["accent_light"],
                highlightthickness=0,
                command=cmd,
            )
            btn.pack(fill=tk.X, pady=1)

        # 左侧 - 大纲列表
        outline_frame = tk.Frame(left_panel, bg=C["bg_medium"], padx=10, pady=5)
        outline_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(10, 10))

        # 大纲类型选择
        outline_header = tk.Frame(outline_frame, bg=C["bg_medium"])
        outline_header.pack(fill=tk.X, pady=(0, 5))

        tk.Label(
            outline_header, text="大纲", font=UIStyle.font("body_bold"), bg=C["bg_medium"], fg=C["accent_light"]
        ).pack(side=tk.LEFT)

        # 大纲类型下拉框
        self.outline_type_var = tk.StringVar(value="章节大纲")
        outline_type_combo = ttk.Combobox(
            outline_header,
            textvariable=self.outline_type_var,
            values=["整体大纲", "章节大纲", "故事大纲"],
            state="readonly",
            width=10,
            font=UIStyle.font("caption"),
        )
        outline_type_combo.pack(side=tk.RIGHT)
        outline_type_combo.bind("<<ComboboxSelected>>", self._on_outline_type_change)

        # 大纲操作按钮
        outline_btn_frame = tk.Frame(outline_frame, bg=C["bg_medium"])
        outline_btn_frame.pack(fill=tk.X, pady=2)

        tk.Button(
            outline_btn_frame,
            text="生成",
            font=UIStyle.font("caption"),
            bg=C["accent"],
            fg="white",
            relief=tk.FLAT,
            padx=4,
            command=self._gen_outline,
        ).pack(side=tk.LEFT, padx=1)
        tk.Button(
            outline_btn_frame,
            text="添加",
            font=UIStyle.font("caption"),
            bg=C["bg_light"],
            fg=C["text_primary"],
            relief=tk.FLAT,
            padx=4,
            command=self._add_outline_item,
        ).pack(side=tk.LEFT, padx=1)
        tk.Button(
            outline_btn_frame,
            text="编辑",
            font=UIStyle.font("caption"),
            bg=C["bg_light"],
            fg=C["text_primary"],
            relief=tk.FLAT,
            padx=4,
            command=self._edit_outline_item,
        ).pack(side=tk.LEFT, padx=1)
        tk.Button(
            outline_btn_frame,
            text="删除",
            font=UIStyle.font("caption"),
            bg=C["error"],
            fg="white",
            relief=tk.FLAT,
            padx=4,
            command=self._delete_outline_item,
        ).pack(side=tk.RIGHT, padx=1)

        # 大纲列表框
        list_frame = tk.Frame(outline_frame, bg=C["bg_dark"])
        list_frame.pack(fill=tk.BOTH, expand=True)

        self.outline_list = tk.Listbox(
            list_frame,
            bg=C["bg_dark"],
            fg=C["text_secondary"],
            font=UIStyle.font("label"),
            selectbackground=C["accent"],
            selectforeground="white",
            relief=tk.FLAT,
            highlightthickness=0,
            borderwidth=0,
        )
        scrollbar = ttk.Scrollbar(list_frame, command=self.outline_list.yview, style="Dark.Vertical.TScrollbar")
        self.outline_list.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.outline_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.outline_list.bind("<<ListboxSelect>>", self._on_outline_select)

        # 左侧 - 角色卡片 (新增)
        char_cards_frame = tk.Frame(left_panel, bg=C["bg_medium"], padx=10, pady=5)
        char_cards_frame.pack(fill=tk.X, padx=10, pady=(0, 10))

        tk.Label(
            char_cards_frame, text="角色", font=UIStyle.font("body_bold"), bg=C["bg_medium"], fg=C["accent_light"]
        ).pack(anchor=tk.W, pady=(0, 5))

        # 角色卡片容器
        self.char_cards_container = tk.Frame(char_cards_frame, bg=C["bg_medium"])
        self.char_cards_container.pack(fill=tk.X)

        # 角色操作按钮
        #
        # 🔴 两行三列 `grid`，不用 `pack(side=LEFT)` 平铺 5 个：
        # 容器只有 223px，pack 空间不足时**不换行**，只会把最后那个压成 8px
        # —— 实测「详情」按钮 w=8 / req=43，文字完全不可见、几乎点不中。
        # grid + 列权重让每个按钮等分宽度，容器再窄也只是整体缩小，不会"消失"。
        char_btn_frame = tk.Frame(char_cards_frame, bg=C["bg_medium"])
        char_btn_frame.pack(fill=tk.X, pady=5)
        _char_buttons = (
            ("新建", C["accent"], "white", self._create_character_dialog),
            ("AI生成", C["success"], "white", self._ai_create_character),
            ("传记", C["bg_light"], C["text_primary"], self._gen_char_biography),
            # 「补全人设」：自动创建的角色只写名字不写人设（`_auto_detect_characters`
            # 只落 category/faction/first_appearance），而后续章节的上下文注入读的正是
            # 人设字段 —— 空着等于让模型自由发挥。自动流程会静默补全，
            # 这个按钮用于补救历史数据与自动补全失败的兜底。
            ("补全人设", C["info"], "white", self._enrich_all_empty_characters),
            # 「详情」入口：此前 `_show_char_detail`（含重命名 / 休息恢复 / 故事线）
            # 是全仓零调用的孤儿对话框，这 3 项能力用户根本点不到。
            ("详情", C["accent_light"], C["text_primary"], self._show_char_detail),
        )
        for _index, (_text, _bg, _fg, _cmd) in enumerate(_char_buttons):
            _row, _col = divmod(_index, 3)
            tk.Button(
                char_btn_frame,
                text=_text,
                font=UIStyle.font("caption"),
                bg=_bg,
                fg=_fg,
                relief=tk.FLAT,
                padx=4,
                pady=2,
                command=_cmd,
            ).grid(row=_row, column=_col, sticky="ew", padx=1, pady=1)
        for _col in range(3):
            char_btn_frame.columnconfigure(_col, weight=1)

        # ===== 右侧主内容区 =====
        right_panel = tk.Frame(main_container, bg=C["bg_dark"])
        right_panel.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # 右侧 - 标签页
        self.notebook = ttk.Notebook(right_panel, style="Dark.TNotebook")
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        # === 章节内容页 ===
        chapter_frame = tk.Frame(self.notebook, bg=C["bg_dark"])
        self.notebook.add(chapter_frame, text=" 章节内容 ")

        # 章节标题和导航
        title_bar = tk.Frame(chapter_frame, bg=C["bg_dark"])
        title_bar.pack(fill=tk.X, padx=15, pady=(10, 5))

        self.chapter_title_var = tk.StringVar(value="选择或生成章节")
        tk.Label(
            title_bar,
            textvariable=self.chapter_title_var,
            font=UIStyle.font("heading_small"),
            bg=C["bg_dark"],
            fg=C["text_primary"],
        ).pack(side=tk.LEFT)

        # 章节导航按钮
        nav_frame = tk.Frame(title_bar, bg=C["bg_dark"])
        nav_frame.pack(side=tk.RIGHT)

        self.prev_chapter_btn = tk.Button(
            nav_frame,
            text="◀ 上一章",
            font=UIStyle.font("label"),
            bg=C["bg_light"],
            fg=C["text_primary"],
            relief=tk.FLAT,
            padx=8,
            pady=2,
            cursor="hand2",
            command=self._prev_chapter,
        )
        self.prev_chapter_btn.pack(side=tk.LEFT, padx=2)

        self.chapter_select_var = tk.StringVar(value="")
        self.chapter_select = ttk.Combobox(
            nav_frame, textvariable=self.chapter_select_var, state="readonly", width=12, font=UIStyle.font("label")
        )
        self.chapter_select.pack(side=tk.LEFT, padx=2)
        self.chapter_select.bind("<<ComboboxSelected>>", self._on_chapter_select)

        self.next_chapter_btn = tk.Button(
            nav_frame,
            text="下一章 ▶",
            font=UIStyle.font("label"),
            bg=C["bg_light"],
            fg=C["text_primary"],
            relief=tk.FLAT,
            padx=8,
            pady=2,
            cursor="hand2",
            command=self._next_chapter,
        )
        self.next_chapter_btn.pack(side=tk.LEFT, padx=2)

        self.save_chapter_btn = tk.Button(
            nav_frame,
            text="💾 保存",
            font=UIStyle.font("label"),
            bg=C["accent"],
            fg="white",
            relief=tk.FLAT,
            padx=8,
            pady=2,
            cursor="hand2",
            command=self._save_chapter,
        )
        self.save_chapter_btn.pack(side=tk.LEFT, padx=2)

        # 写作区域
        text_frame = tk.Frame(chapter_frame, bg=C["bg_dark"])
        text_frame.pack(fill=tk.BOTH, expand=True, padx=15, pady=(0, 10))

        self.content_text = tk.Text(
            text_frame,
            wrap=tk.WORD,
            font=UIStyle.font("subtitle"),
            bg=C["bg_card"],
            fg=C["text_primary"],
            insertbackground=C["accent_light"],
            selectbackground=C["accent"],
            relief=tk.FLAT,
            padx=15,
            pady=15,
            spacing1=3,
            spacing3=3,
            undo=True,
        )

        content_scrollbar = ttk.Scrollbar(text_frame, command=self.content_text.yview, style="Dark.Vertical.TScrollbar")
        self.content_text.configure(yscrollcommand=content_scrollbar.set)
        content_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.content_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # 绑定文本变化事件
        self.content_text.bind("<KeyRelease>", self._on_text_change)
        self.content_text.bind("<Button-3>", self._show_editor_context_menu)

        # === 日志页 ===
        log_frame = tk.Frame(self.notebook, bg=C["bg_dark"])
        self.notebook.add(log_frame, text=" 运行日志 & 角色 ")

        # 左侧 - 角色面板（在日志左边）
        char_frame = tk.Frame(log_frame, bg=C["bg_medium"], width=240)
        char_frame.pack(side=tk.LEFT, fill=tk.BOTH, padx=(10, 5), pady=10)
        char_frame.pack_propagate(False)

        tk.Label(
            char_frame, text="角色面板", font=UIStyle.font("body_bold"), bg=C["bg_medium"], fg=C["accent_light"]
        ).pack(anchor=tk.W, pady=(5, 5), padx=5)

        # 角色选择下拉框
        char_select_frame = tk.Frame(char_frame, bg=C["bg_medium"])
        char_select_frame.pack(fill=tk.X, padx=5, pady=2)
        self.char_select_var = tk.StringVar(value="无角色")
        self.char_select_combo = ttk.Combobox(
            char_select_frame, textvariable=self.char_select_var, state="readonly", width=16
        )
        self.char_select_combo.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.char_select_combo.bind("<<ComboboxSelected>>", self._on_char_select)

        # 传记按钮
        tk.Button(
            char_select_frame,
            text="传",
            font=UIStyle.font("caption"),
            bg=C["success"],
            fg="white",
            relief=tk.FLAT,
            padx=5,
            command=self._gen_char_biography,
        ).pack(side=tk.RIGHT, padx=2)

        # 「补全空壳角色人设」：自动创建的角色只有名字，没有背景/性格/目标，
        # 而后续章节的上下文注入读的正是这些字段 —— 空着等于让模型自由发挥。
        # 独立占一行（fill=X）而不是塞进下面的 240px 按钮条：那里加必然被挤出可视区。
        tk.Button(
            char_frame,
            text="补全角色人设（空壳角色）",
            font=UIStyle.font("caption"),
            bg=C["info"],
            fg="white",
            relief=tk.FLAT,
            pady=3,
            command=self._enrich_all_empty_characters,
        ).pack(fill=tk.X, padx=5, pady=(2, 4))

        # 角色信息滚动显示
        char_canvas = tk.Canvas(char_frame, bg=C["bg_medium"], highlightthickness=0, bd=0)
        char_scrollbar = ttk.Scrollbar(
            char_frame, orient=tk.VERTICAL, command=char_canvas.yview, style="Dark.Vertical.TScrollbar"
        )
        char_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        char_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        char_canvas.configure(yscrollcommand=char_scrollbar.set)

        self.char_detail_frame = tk.Frame(char_canvas, bg=C["bg_medium"])
        char_canvas.create_window((0, 0), window=self.char_detail_frame, anchor=tk.NW)

        def on_char_canvas_configure(event):
            char_canvas.itemconfig(1, width=event.width)

        char_canvas.bind("<Configure>", on_char_canvas_configure)
        for w in [char_canvas, self.char_detail_frame, char_scrollbar]:
            w.bind("<MouseWheel>", lambda e: char_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"))

        # 角色操作按钮
        char_btn_frame = tk.Frame(char_frame, bg=C["bg_medium"])
        char_btn_frame.pack(fill=tk.X, padx=5, pady=5)
        tk.Button(
            char_btn_frame,
            text="新建",
            font=UIStyle.font("caption"),
            bg=C["accent"],
            fg="white",
            relief=tk.FLAT,
            padx=5,
            command=self._create_character_dialog,
        ).pack(side=tk.LEFT, padx=1)
        tk.Button(
            char_btn_frame,
            text="AI",
            font=UIStyle.font("caption"),
            bg=C["success"],
            fg="white",
            relief=tk.FLAT,
            padx=5,
            command=self._ai_create_character,
        ).pack(side=tk.LEFT, padx=1)
        tk.Button(
            char_btn_frame,
            text="武器",
            font=UIStyle.font("caption"),
            bg=C["bg_light"],
            fg=C["text_primary"],
            relief=tk.FLAT,
            padx=5,
            command=self._equip_weapon,
        ).pack(side=tk.LEFT, padx=1)
        tk.Button(
            char_btn_frame,
            text="技能",
            font=UIStyle.font("caption"),
            bg=C["bg_light"],
            fg=C["text_primary"],
            relief=tk.FLAT,
            padx=5,
            command=self._learn_skill,
        ).pack(side=tk.LEFT, padx=1)

        # 右侧 - 日志
        log_toolbar = tk.Frame(log_frame, bg=C["bg_dark"])
        log_toolbar.pack(side=tk.TOP, fill=tk.X, padx=(0, 10), pady=(10, 0))
        tk.Label(
            log_toolbar, text="运行日志", font=UIStyle.font("label_bold"), bg=C["bg_dark"], fg=C["text_secondary"]
        ).pack(side=tk.LEFT, padx=5)
        tk.Button(
            log_toolbar,
            text="导出日志",
            font=UIStyle.font("caption"),
            bg=C["accent"],
            fg="white",
            relief=tk.FLAT,
            padx=10,
            pady=2,
            command=self._export_log,
        ).pack(side=tk.RIGHT, padx=2)
        tk.Button(
            log_toolbar,
            text="清空",
            font=UIStyle.font("caption"),
            bg=C["bg_light"],
            fg=C["text_primary"],
            relief=tk.FLAT,
            padx=8,
            pady=2,
            command=self._clear_log,
        ).pack(side=tk.RIGHT, padx=2)

        self.log_text = tk.Text(
            log_frame,
            wrap=tk.WORD,
            font=UIStyle.font("mono"),
            bg=C["bg_card"],
            fg=C["text_muted"],
            relief=tk.FLAT,
            padx=15,
            pady=15,
            state=tk.DISABLED,
        )
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 10), pady=(0, 10))

        # === 审校结果页 ===
        review_frame = tk.Frame(self.notebook, bg=C["bg_dark"])
        self.notebook.add(review_frame, text=" 审校结果 ")

        self.review_text = tk.Text(
            review_frame,
            wrap=tk.WORD,
            font=UIStyle.font("subtitle"),
            bg=C["bg_card"],
            fg=C["text_primary"],
            relief=tk.FLAT,
            padx=15,
            pady=15,
        )
        self.review_text.pack(fill=tk.BOTH, expand=True, padx=15, pady=15)

        # === 笔记页 ===
        notes_frame = tk.Frame(self.notebook, bg=C["bg_dark"])
        self.notebook.add(notes_frame, text=" 笔记 ")

        # 笔记类型选择
        note_type_frame = tk.Frame(notes_frame, bg=C["bg_dark"])
        note_type_frame.pack(fill=tk.X, padx=15, pady=(15, 5))

        self.note_type_var = tk.StringVar(value="project")
        for val, label in [("project", "工程笔记"), ("doc", "文档笔记"), ("sticky", "便笺本")]:
            tk.Radiobutton(
                note_type_frame,
                text=label,
                variable=self.note_type_var,
                value=val,
                font=UIStyle.font("label"),
                bg=C["bg_dark"],
                fg=C["text_secondary"],
                selectcolor=C["accent"],
                activebackground=C["bg_dark"],
                command=self._refresh_notes,
            ).pack(side=tk.LEFT, padx=10)

        tk.Button(
            note_type_frame,
            text="+ 新建",
            font=UIStyle.font("label"),
            bg=C["accent"],
            fg="white",
            relief=tk.FLAT,
            padx=10,
            command=self._add_note,
        ).pack(side=tk.RIGHT)

        # 笔记列表和内容
        note_content_frame = tk.Frame(notes_frame, bg=C["bg_dark"])
        note_content_frame.pack(fill=tk.BOTH, expand=True, padx=15, pady=(0, 15))

        self.notes_list = tk.Listbox(
            note_content_frame,
            bg=C["bg_card"],
            fg=C["text_secondary"],
            font=UIStyle.font("label"),
            selectbackground=C["accent"],
            relief=tk.FLAT,
            highlightthickness=0,
            width=30,
        )
        self.notes_list.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 10))
        self.notes_list.bind("<<ListboxSelect>>", self._on_note_select)

        self.note_content = tk.Text(
            note_content_frame,
            wrap=tk.WORD,
            font=UIStyle.font("subtitle"),
            bg=C["bg_card"],
            fg=C["text_primary"],
            relief=tk.FLAT,
            padx=15,
            pady=15,
        )
        self.note_content.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # 笔记操作按钮
        note_btn_frame = tk.Frame(notes_frame, bg=C["bg_dark"])
        note_btn_frame.pack(fill=tk.X, padx=15, pady=(0, 15))

        tk.Button(
            note_btn_frame,
            text="保存笔记",
            font=UIStyle.font("label"),
            bg=C["success"],
            fg="white",
            relief=tk.FLAT,
            padx=10,
            command=self._save_note,
        ).pack(side=tk.LEFT, padx=5)
        tk.Button(
            note_btn_frame,
            text="删除笔记",
            font=UIStyle.font("label"),
            bg=C["error"],
            fg="white",
            relief=tk.FLAT,
            padx=10,
            command=self._delete_note,
        ).pack(side=tk.LEFT, padx=5)
        tk.Button(
            note_btn_frame,
            text="发送到工程",
            font=UIStyle.font("label"),
            bg=C["bg_light"],
            fg=C["text_primary"],
            relief=tk.FLAT,
            padx=10,
            command=self._send_sticky_to_project,
        ).pack(side=tk.RIGHT, padx=5)

        # === 创作工具页 ===
        toolkit_frame = tk.Frame(self.notebook, bg=C["bg_dark"])
        self.notebook.add(toolkit_frame, text=" 创作工具 ")

        # 工具选择（v3 P4：注册表驱动 —— 分组小标题 + 面板按钮，由 PanelHost 渲染）
        # v2 在这里硬编码了 12 个 Radiobutton，与 toolkit_ui 的 12 路 elif 重复登记。
        tool_select_frame = tk.Frame(toolkit_frame, bg=C["bg_dark"])
        tool_select_frame.pack(fill=tk.X, padx=15, pady=(15, 5))

        self.tool_type_var = tk.StringVar(value="")

        # 工具内容区（保持单区容器；每个面板在其中各有一个自己的 Frame）
        self.tool_content_frame = tk.Frame(toolkit_frame, bg=C["bg_dark"])
        self.tool_content_frame.pack(fill=tk.BOTH, expand=True, padx=15, pady=(0, 15))

        # 加载面板注册表、渲染选择器并激活默认面板
        self._init_panel_host(tool_select_frame)

        # 更新左侧面板滚动区域
        left_panel.update_idletasks()
        left_canvas.configure(scrollregion=left_canvas.bbox("all"))

        # === 阅读管理器页（懒加载）===
        #
        # 实测 `_build_reader_ui` 本身约 **43ms**（不是早先误测的 310ms ——
        # 那个数字把 `notebook.add` 触发的布局开销也算进去了）。
        # 43ms 不算瓶颈，但这一页不在首屏：延后到首次切换再建，
        # 可以少建 40 余个控件、缩短冷启动，也让"用不到的页不占资源"成为默认行为。
        #
        # 安全性：`self.reader_*` 全部只在 `reader_ui` 内部被使用，启动路径
        # （shell_ui / lifecycle_ui）不引用它们（已 grep 确认），因此延后构建不会让
        # 其他模块访问到不存在的属性。
        reader_frame = tk.Frame(self.notebook, bg=C["bg_dark"])
        self.notebook.add(reader_frame, text=" 阅读管理器 ")
        self._lazy_tabs = {"reader": [reader_frame, self._build_reader_ui, False]}
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed_lazy, add="+")

        # === 写作技能页 ===
        writing_skills_frame = tk.Frame(self.notebook, bg=C["bg_dark"])
        self.notebook.add(writing_skills_frame, text=" 写作技能 ")
        self._create_writing_skills_panel(writing_skills_frame)

        # === 用量统计页（v3 §3.5：token 统计 / 价目表 / 余额）===
        usage_frame = tk.Frame(self.notebook, bg=C["bg_dark"])
        self.notebook.add(usage_frame, text=" 用量统计 ")
        self._build_usage_tab(usage_frame)

        # 🔴 左栏滚轮：必须绑**整棵子树**，且必须在左栏内容全部建完之后。
        # Tk 的 <MouseWheel> 不冒泡 —— 只绑 canvas 时，鼠标停在任意按钮/标签上
        # 滚轮完全无效（实测 0.000 → 0.000）。而左栏占 1.67 屏高、处处是按钮，
        # 用户几乎不可能把鼠标停在空白处 ⇒ 表现为"滚轮功能不存在"，
        # 只能去拖那条 8px 宽的滚动条（这也是"功能入口加了却找不到"的成因之一）。
        bound = bind_wheel_to_tree(left_panel, on_left_scroll)
        logger.debug(f"[ui] 左栏滚轮绑定控件数: {bound}")

    def _on_tab_changed_lazy(self, event=None):
        """页签懒加载：首次切到某页时才构建它的内容。

        只对注册在 `self._lazy_tabs` 里的页签生效（目前是"阅读管理器"）。
        构建成功后置位，重复切换不会重建。

        **失败也置位**：避免用户每次切页都撞同一个异常；失败原因写日志，
        页签留空但不影响其他功能（比"整窗启动失败"好）。
        """
        lazy = getattr(self, "_lazy_tabs", None)
        if not lazy:
            return
        try:
            current = str(self.notebook.select())
        except Exception:  # noqa: BLE001 - 页签层异常不该影响主循环
            return

        for key, entry in list(lazy.items()):
            frame, builder, built = entry
            if built:
                continue
            try:
                if str(frame) != current:
                    continue
            except Exception:  # noqa: BLE001
                continue
            try:
                builder(frame)
            except Exception as e:  # noqa: BLE001 - 单页构建失败不该拖垮整个界面
                logger.warning(f"[ui] 懒加载页签「{key}」构建失败: {type(e).__name__}: {e}")
            finally:
                lazy[key] = [frame, builder, True]

    def _log(self, message: str):
        """添加日志（线程安全）"""
        # 使用loguru记录日志
        logger.info(message)

        # 同时更新UI日志区域
        def _do_log():
            self.log_text.config(state=tk.NORMAL)
            timestamp = time.strftime("%H:%M:%S")
            self.log_text.insert(tk.END, f"[{timestamp}] {message}\n")
            self.log_text.see(tk.END)
            self.log_text.config(state=tk.DISABLED)

        try:
            safe_after(self.root, _do_log)
        except RuntimeError as exc:
            logger.debug(f"[shell_ui] 已忽略异常（RuntimeError）：{exc}")

    def _publish_event(self, topic: str, payload=None):
        """发布领域事件（v3 §2.3）—— 全应用统一的出口。

        `self.events` 是总线的瘦门面，内部按调用线程自动选路：主线程同步派发
        （面板立即更新），后台线程排队（内部 `root.after(0, ...)`）——
        因为 **Tk 只能在主线程碰**，而本仓 40 处 `threading.Thread` 都在子线程里干活。

        线程判断收在门面里，调用方（章节保存 / 时间线 / 角色 / 用量 / 配置）
        不必各自操心。
        """
        events = getattr(self, "events", None)
        if events is None:
            return
        events.publish(topic, payload)

    def _export_log(self):
        """导出运行日志到桌面"""
        desktop = Path.home() / "Desktop"
        filename = f"AI_NovelWriter_日志_{time.strftime('%Y%m%d_%H%M%S')}.log"
        filepath = desktop / filename
        try:
            content = self.log_text.get("1.0", tk.END).strip()
            if not content:
                dialogs.showwarning("提示", "日志为空，无需导出")
                return
            filepath.write_text(content, encoding="utf-8")
            self._log(f"日志已导出: {filepath}")
            dialogs.showinfo("导出成功", f"日志已保存到桌面:\n{filepath}")
        except Exception as e:
            dialogs.showerror("导出失败", f"无法导出日志:\n{e}")

    def _clear_log(self):
        """清空运行日志"""
        self.log_text.config(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.config(state=tk.DISABLED)
        self._log("日志已清空")

    def _update_status(self):
        """更新状态栏"""
        if self.ai_client.is_configured():
            provider = self.config.get("api_provider", "ollama")
            model = self.config.get("model", "")
            img_status = " + 文生图" if self.image_gen.is_configured() else ""

            # Token消耗统计
            from app.ai_client import token_stats

            token_display = token_stats.get_display()

            # 用量统计（v3 §3.5）：按章归因 / 成本 / 估算占比
            text = f"{provider}/{model}{img_status} | {token_display}"
            usage_text = self._usage_status_text()
            if usage_text:
                text = f"{text} | {usage_text}"
            self.status_indicator.config(text=f"● {text}", fg=UIStyle.COLORS["success_text"])
        else:
            self.status_indicator.config(text="● 未配置 AI", fg=UIStyle.COLORS["warning_text"])

    def _check_ready(self, silent=False) -> bool:
        """检查是否就绪"""
        if not self.ai_client.is_configured():
            if not silent:
                dialogs.showwarning("提示", "请先配置AI API（设置 → AI配置）")
            return False
        if not self.current_novel_dir:
            if not silent:
                dialogs.showwarning("提示", "请先创建或打开小说")
            return False
        return True

    def _get_meta(self) -> dict:
        """获取小说元数据"""
        with open(self.current_novel_dir / "meta.json", "r", encoding="utf-8") as f:
            return json.load(f)

    def _show_help(self):
        """显示帮助"""
        help_text = """AI自动写小说系统 v2.0 使用说明

═══ 1. 配置AI模型 ═══
菜单 → 设置 → AI模型

支持的AI后端：
- Ollama（本地免费）: 默认 http://localhost:11434
- OpenAI: 需要API密钥
- DeepSeek: 需要API密钥
- Claude: 需要API密钥
- 自定义API: 兼容OpenAI格式

点击"检测Ollama"可自动发现本地模型。

═══ 2. 配置文生图（可选）═══
菜单 → 设置 → 文生图

支持的后端：
- ComfyUI: 默认端口 8188
- SD WebUI API: 默认端口 7860
- Disabled: 不使用文生图

勾选"自动检测名场面"后，每章生成完毕会自动
检测适合插图的场景并提醒生成图片。

═══ 3. 新建小说 ═══
点击"新建小说"，填写：
- 标题、类型、核心概念
- 目标章节数

═══ 4. 创作流程 ═══
分步模式：
  1. 生成世界观 → 创建世界设定
  2. 生成角色 → 创建角色档案
  3. 生成大纲 → 规划故事结构
  4. 生成下一章 → 逐章创作
  5. 审校当前章 → 检查质量

自动模式：
  点击"自动创作"一键完成全流程

═══ 5. 长上下文记忆 ═══
系统自动维护：
- 世界观设定
- 角色档案
- 全局故事摘要
- 最近5章摘要
- 关键词索引

确保长篇小说的连贯性。

═══ 6. 导出 ═══
点击"导出全文"生成TXT文件
"""
        dialog = tk.Toplevel(self.root)
        dialog.title("使用说明")
        dialog.geometry("500x600")
        text = scrolledtext.ScrolledText(dialog, wrap=tk.WORD, font=UIStyle.font("subtitle"))
        text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        text.insert("1.0", help_text)
        text.config(state=tk.DISABLED)

    def _show_about(self):
        """显示关于（含「检查更新」入口）。

        检查更新的逻辑全部在 `app/version_check.py`（可无 Tk 测试），这里只负责
        把结果摆到界面上。网络请求走 `BackgroundRunner`，**绝不在 Tk 事件回调里
        同步发请求** —— 无网络环境下会卡死整个窗口。
        """
        from app import version_check

        dialog = tk.Toplevel(self.root)
        dialog.title("关于")
        dialog.geometry("460x380")
        dialog.resizable(False, False)

        frame = tk.Frame(dialog, padx=20, pady=15)
        frame.pack(fill=tk.BOTH, expand=True)

        tk.Label(frame, text=f"AI自动写小说系统 v{__version__}", font=UIStyle.font("heading")).pack(anchor=tk.W)
        tk.Label(
            frame,
            text="功能：AI API / 长上下文记忆 / 智能体创作 / 文生图 / 名场面检测",
            font=UIStyle.font("body"),
            fg="#666",
            wraplength=420,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(5, 10))

        tk.Label(frame, text="开源地址：", font=UIStyle.font("body")).pack(anchor=tk.W)
        link = tk.Label(
            frame,
            text=version_check.REPO,
            font=UIStyle.font("body"),
            fg="#2563eb",
            cursor="hand2",
        )
        link.pack(anchor=tk.W)
        repo_url = f"https://github.com/{version_check.REPO}"
        link.bind("<Button-1>", lambda e: webbrowser.open(repo_url))

        # ---- 检查更新（手动触发；未点之前不联网）----
        update_row = tk.Frame(frame)
        update_row.pack(fill=tk.X, pady=(14, 4))

        status_var = tk.StringVar(value=f"当前版本 v{__version__}")
        status_label = tk.Label(
            update_row,
            textvariable=status_var,
            font=UIStyle.font("body"),
            fg="#666",
            wraplength=270,
            justify=tk.LEFT,
        )
        status_label.pack(side=tk.LEFT, anchor=tk.W)

        open_btn = tk.Button(
            frame,
            text="打开下载页",
            width=12,
            command=lambda: webbrowser.open(version_check.RELEASES_PAGE),
        )
        open_btn.pack(anchor=tk.W, pady=(6, 0))

        def _apply(result):
            """在主线程渲染结果。`result` 恒为 `UpdateInfo`（永不抛异常）。"""
            if not dialog.winfo_exists():
                return
            status_var.set(result.summary())
            if result.has_update:
                status_label.config(fg="#b45309")
                check_btn.config(text="有新版本")
                open_btn.config(command=lambda: webbrowser.open(result.url))
            elif not result.ok:
                status_label.config(fg="#dc2626")
                check_btn.config(text="检查更新")
            else:
                status_label.config(fg="#15803d")
                check_btn.config(text="检查更新")

        def _on_click():
            status_var.set("正在检查更新…")
            status_label.config(fg="#666")
            check_btn.config(state=tk.DISABLED)

            from app.async_runner import BackgroundRunner

            runner = BackgroundRunner(ui=dialog, log=lambda m: logger.debug(m))

            def work():
                return version_check.check_for_update(__version__)

            def done(result):
                check_btn.config(state=tk.NORMAL)
                _apply(result)

            def failed(exc):  # 理论上不会走到（check_for_update 不抛），兜底防"点了没反应"
                check_btn.config(state=tk.NORMAL)
                status_var.set(f"检查更新失败：{type(exc).__name__}（可手动到下载页查看）")
                status_label.config(fg="#dc2626")

            runner.submit(work, on_success=done, on_error=failed, name="anw-update-check")

        check_btn = tk.Button(frame, text="检查更新", width=12, command=_on_click)
        check_btn.pack(anchor=tk.W, pady=(4, 12))

        tk.Button(frame, text="关闭", command=dialog.destroy, width=10).pack()

    def _check_update(self):
        """菜单「检查更新」：后台查 GitHub Releases，结果用弹窗告知。

        与「关于」里的按钮走同一个 `version_check.check_for_update`，
        区别只是这里不驻留窗口。检查失败**不静默** —— 会明确说"没查成"，
        而不是让用户以为"已经是最新"。
        """
        from app import version_check
        from app.async_runner import BackgroundRunner

        runner = BackgroundRunner(ui=self.root, log=lambda m: logger.debug(m))

        def work():
            return version_check.check_for_update(__version__)

        def done(result):
            if result.has_update and result.latest:
                if dialogs.askyesno(
                    "发现新版本",
                    f"当前 v{result.current}，最新 v{result.latest}。\n\n{result.summary()}\n\n是否打开下载页？",
                ):
                    webbrowser.open(result.url)
            else:
                dialogs.showinfo("检查更新", result.summary())

        def failed(exc):  # 理论上不会走到（check_for_update 不抛），兜底防"点了没反应"
            dialogs.showwarning("检查更新", f"检查更新失败：{type(exc).__name__}: {exc}")

        runner.submit(work, on_success=done, on_error=failed, name="anw-update-check")

    def _on_close(self):
        """关闭应用"""
        if dialogs.askyesno("确认", "确定要退出吗？"):
            # 面板宿主收尾：取消总线订阅、关掉独立窗口、让面板 detach（`on_hide`）。
            # 独立顶层窗口不随主窗口销毁，漏掉这步会把进程拖在后台；将来面板在
            # `on_hide` 里停定时器/释放资源时，这步更是必须。收尾失败不阻止退出。
            host = getattr(self, "panel_host", None)
            if host is not None:
                try:
                    host.detach_all()
                except Exception as e:  # noqa: BLE001 - 退出流程不得因收尾异常卡住
                    logger.debug(f"[退出] 面板收尾失败（忽略）: {type(e).__name__}: {e}")
            self._flush_performance_report()
            self.root.destroy()

    def _flush_performance_report(self):
        """D5 修复：退出前把性能报告落盘。

        此前 `PerformanceMonitor` 一直在 `ai_client._record_performance`
        里**记录**指标，但 `save_report()` **全仓零调用** ⇒ 数据只活在内存里，
        进程一退就没了，等于"可观测"能力建了一半。
        现在退出时写 `~/.ai_novel_writer/diagnostic_logs/performance-<时间戳>.json`
        （与面板诊断日志同目录，便于一起排查）。
        目录不再在此硬编码，而是问 `diagnostic_logger.resolve_log_dir()` —— 否则
        测试隔离（`AI_NOVEL_DIAGNOSTIC_DIR`）只对 `.jsonl` 生效，性能报告仍会漏进真实目录。
        容错：任何异常都只记日志、不阻止退出。
        """
        try:
            from datetime import datetime

            from .diagnostic_logger import resolve_log_dir
            from .performance_monitor import get_performance_monitor

            monitor = get_performance_monitor()
            report = monitor.export_metrics()
            summary = report.get("summary", {}) if isinstance(report, dict) else {}
            # 没有任何请求记录时不落盘，避免留下一堆空报告
            if not summary.get("total_requests"):
                return
            out_dir = resolve_log_dir()
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            monitor.save_report(str(out_dir / f"performance-{stamp}.json"))
        except Exception as e:
            logger.debug(f"[性能报告] 退出时保存失败: {e}")

    def run(self):
        """运行应用"""
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        # 首次启动引导：在 mainloop 之前排进事件队列 —— 此时窗口已建好（能弹模态），
        # 又不阻塞主循环第一帧。走 `safe_after`（守卫要求：直接 .after( 会让
        # 控件已销毁时的 TclError 从回调里抛穿线程顶层）。
        try:
            if not self._first_run_done():
                safe_after(self.root, self._maybe_show_welcome)
        except Exception as exc:  # noqa: BLE001 - 引导判断失败不得阻断启动
            logger.debug(f"[新手引导] 判断失败（跳过）: {exc}")
        self.root.mainloop()

    # ------------------------------------------------------------ 新手引导

    def _first_run_done(self) -> bool:
        """是否已看过当前版本的引导（读不到标记 ⇒ 当作没看过）。"""
        from app import first_run

        return first_run.is_completed()

    def _maybe_show_welcome(self) -> None:
        """首次启动时弹出引导；已看过则什么都不做。"""
        try:
            if self._first_run_done():
                return
            self._show_welcome()
        except Exception as exc:  # noqa: BLE001 - 引导失败不得影响使用
            logger.debug(f"[新手引导] 显示失败（忽略）: {exc}")

    def _show_welcome(self, *, manual: bool = False) -> None:
        """显示新手引导（5 步，每步可点按钮跳到对应界面）。

        `manual=True` 时（菜单「帮助 → 新手引导」）不写标记：用户主动再看一遍
        不代表"首次完成"，也不该把标记状态改坏。
        """
        from app import first_run

        dialog = tk.Toplevel(self.root)
        dialog.title("新手引导")
        dialog.geometry("560x520")
        dialog.transient(self.root)

        body = tk.Frame(dialog, padx=20, pady=16)
        body.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            body,
            text=f"欢迎使用 AI 小说创作工坊 v{__version__}",
            font=UIStyle.font("heading"),
        ).pack(anchor=tk.W)
        tk.Label(
            body,
            text="花 2 分钟看完这 5 步，就知道从哪里开始了。",
            font=UIStyle.font("body"),
            fg="#666",
        ).pack(anchor=tk.W, pady=(4, 12))

        def _close() -> None:
            if not manual:
                # 点「知道了」= 确认已看过；写失败（如无权限）不提示不阻断
                from app import first_run as _fr

                _fr.mark_completed()
            dialog.destroy()

        def _make_action(action: str):
            def _go() -> None:
                _close()
                self._on_welcome_action(action)

            return _go

        for step in first_run.welcome_steps():
            row = tk.Frame(body)
            row.pack(fill=tk.X, pady=(0, 10))
            tk.Label(row, text=step.title, font=UIStyle.font("subtitle_bold"), anchor="w").pack(fill=tk.X)
            tk.Label(
                row,
                text=step.detail,
                font=UIStyle.font("body"),
                fg="#666",
                justify=tk.LEFT,
                anchor="w",
                wraplength=430,
            ).pack(fill=tk.X)
            if step.action:
                tk.Button(row, text="去这一步", width=10, command=_make_action(step.action)).pack(
                    anchor="e", pady=(4, 0)
                )

        tk.Button(body, text="知道了，开始写作", command=_close, width=18).pack(anchor="e", pady=(6, 0))

    def _on_welcome_action(self, action: str) -> None:
        """执行引导步骤里的「去这一步」。动作名由 `first_run.welcome_steps()` 定义。"""
        try:
            if action == "settings":
                self._show_settings()
            elif action == "new_novel":
                self._new_novel()
            elif action.startswith("panel:"):
                if not self._open_panel(action.split(":", 1)[1]):
                    self._log("面板尚未就绪，请创建小说后再打开")
            else:
                logger.debug(f"[新手引导] 未知动作: {action}")
        except Exception as exc:  # noqa: BLE001 - 引导里的动作失败不该带崩主窗口
            logger.debug(f"[新手引导] 执行动作 {action} 失败: {exc}")
