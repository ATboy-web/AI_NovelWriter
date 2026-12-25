"""生命周期·系统设置对话框：AI 模型 / 文生图 / 主题 / 保存

从 `app/lifecycle_ui.py` 平移而来（拆分批次 2）；方法体逐字节复制，行为保持不变。
"""

import tkinter as tk
from tkinter import ttk

from loguru import logger

from app import AIClient, ImageGenerator, NovelAgent, UIStyle, dialogs
from app.events import TOPIC_CONFIG_CHANGED


class SettingsDialogMixin:
    """生命周期·系统设置对话框（AI 模型 / 文生图 / 主题）"""

    def _show_settings(self):
        """显示设置对话框 - 带滚动支持"""
        dialog = tk.Toplevel(self.root)
        dialog.title("系统配置")
        dialog.geometry("600x520")
        dialog.transient(self.root)
        dialog.grab_set()

        # 创建Canvas和滚动条
        canvas = tk.Canvas(dialog, highlightthickness=0)
        h_scrollbar = ttk.Scrollbar(dialog, orient=tk.HORIZONTAL, command=canvas.xview)
        v_scrollbar = ttk.Scrollbar(dialog, orient=tk.VERTICAL, command=canvas.yview)

        canvas.configure(xscrollcommand=h_scrollbar.set, yscrollcommand=v_scrollbar.set)

        h_scrollbar.pack(side=tk.BOTTOM, fill=tk.X)
        v_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # 创建内容框架
        content_frame = tk.Frame(canvas)
        canvas_window = canvas.create_window((0, 0), window=content_frame, anchor=tk.NW)

        # 更新滚动区域
        def update_scrollregion(event=None):
            canvas.configure(scrollregion=canvas.bbox("all"))
            canvas.itemconfig(canvas_window, width=canvas.winfo_width())

        content_frame.bind("<Configure>", update_scrollregion)
        canvas.bind("<Configure>", update_scrollregion)

        # 鼠标滚轮支持
        def on_mousewheel(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        def on_shift_mousewheel(event):
            canvas.xview_scroll(int(-1 * (event.delta / 120)), "units")

        canvas.bind("<MouseWheel>", on_mousewheel)
        canvas.bind("<Shift-MouseWheel>", on_shift_mousewheel)

        notebook = ttk.Notebook(content_frame)
        notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=(10, 0))

        # ===== Tab 1: AI模型配置 =====
        # P2-5：整页交给 AISettingsMixin 构建（注册表驱动下拉 + 多 Profile +
        # 超时/重试/思考模式 + 测试连接/余额/URL 预览）。
        # 旧实现把服务商清单、模型预设、API 地址预设在这里维护了第二份，
        # 与注册表漂移（选不到 kimi/mimo）；并且有两个温度输入框绑同一变量。
        ai_frame = ttk.Frame(notebook)
        notebook.add(ai_frame, text="AI模型")
        ai_save = self._build_ai_settings_tab(ai_frame, dialog)

        # ===== Tab 2: 文生图配置 =====
        img_frame = ttk.Frame(notebook)
        notebook.add(img_frame, text="文生图")

        ttk.Label(img_frame, text="文生图后端:").pack(anchor=tk.W, padx=20, pady=(15, 3))
        # 全模态复核：auto（跟随当前 AI 服务商）+ 所有已内置服务商 + 本地 ComfyUI/SD API + disabled
        from app.image_generator import DISABLED_PROVIDER, IMAGE_BACKENDS
        from app.providers.registry import default_registry

        provider_keys = list(default_registry().keys())
        img_provider_values = ["auto", *provider_keys, *IMAGE_BACKENDS.keys(), DISABLED_PROVIDER]
        img_provider_var = tk.StringVar(value=self.config.get("img_provider", "auto"))
        ttk.Combobox(
            img_frame,
            textvariable=img_provider_var,
            values=img_provider_values,
            state="readonly",
            width=50,
        ).pack(padx=20, pady=3)

        ttk.Label(img_frame, text="API地址（留空 = 所选服务商默认地址）:").pack(anchor=tk.W, padx=20, pady=(10, 3))
        img_base_entry = ttk.Entry(img_frame, width=52)
        img_base_entry.insert(0, self.config.get("img_api_base", ""))
        img_base_entry.pack(padx=20, pady=3)

        ttk.Label(
            img_frame,
            text="auto 跟随「AI 服务商」的 base/key/model；本地后端端口：ComfyUI 8188、SD WebUI 7860",
        ).pack(anchor=tk.W, padx=20, pady=(3, 10))

        ttk.Label(img_frame, text="生图模型（留空 = 服务商默认生图模型）:").pack(anchor=tk.W, padx=20, pady=(5, 3))
        # 模型名可手填也可从后端拉取（`ImageGenerator.list_models` 此前零界面调用）。
        # 组合框保留可编辑：拉不到列表（本地后端没起、服务商不列模型）时照样能手填。
        img_model_row = tk.Frame(img_frame)
        img_model_row.pack(anchor=tk.W, padx=20, pady=3)
        img_model_var = tk.StringVar(value=self.config.get("img_model", ""))
        img_model_combo = ttk.Combobox(img_model_row, textvariable=img_model_var, width=44)
        img_model_combo.pack(side=tk.LEFT)

        # 探测反馈用标签而不是模态窗：设置页里弹模态会打断后续操作
        img_model_hint = ttk.Label(img_model_row, text="", foreground="gray")
        img_model_hint.pack(side=tk.LEFT, padx=(8, 0))

        def refresh_image_models() -> None:
            """探测后端可用模型并填进下拉框（失败静默：保留手填）。

            ⚠️ 探测必须用**界面当前**的后端/地址，而不是已落盘的旧值；
            但又不能把未保存的界面值写进 `self.config`（取消设置会留下脏配置）。
            做法：在内存里造一个只覆写了这两个键的只读配置代理，交给临时
            `ImageGenerator` 发探测请求。
            """

            class _ProbeConfig:
                """只覆写 `img_provider` / `img_api_base` 的只读配置视图。"""

                def __init__(self, base, overrides):
                    self._base = base
                    self._overrides = overrides

                def get(self, key, default=None):
                    if key in self._overrides:
                        return self._overrides[key]
                    return self._base.get(key, default)

            try:
                provider = img_provider_var.get().strip() or "auto"
                probe = _ProbeConfig(
                    self.config,
                    {
                        "img_provider": provider,
                        "img_api_base": img_base_entry.get().strip(),
                        # 探测时用当前输入框里的模型名做回退（未保存也不影响落盘）
                        "img_model": img_model_var.get().strip(),
                    },
                )
                gen = ImageGenerator(probe)
                models = gen.list_models() or []
            except Exception as exc:  # noqa: BLE001 - 探测失败不应打断设置页
                logger.debug(f"[文生图] 拉取模型列表失败：{exc}")
                models = []
            img_model_combo["values"] = models
            if models and not img_model_var.get().strip():
                img_model_var.set(models[0])
            if models:
                img_model_hint.config(text=f"已发现 {len(models)} 个模型")
            else:
                img_model_hint.config(text="未发现可选模型，可手动填写")

        ttk.Button(img_model_row, text="拉取模型列表", command=refresh_image_models).pack(side=tk.LEFT, padx=(8, 0))

        ttk.Label(img_frame, text="图片 API Key（留空 = auto/当前服务商复用 AI 配置的 Key）:").pack(
            anchor=tk.W, padx=20, pady=(10, 3)
        )
        img_api_key_entry = ttk.Entry(img_frame, width=52, show="*")
        img_api_key_entry.insert(0, self.config.get("img_api_key", ""))
        img_api_key_entry.pack(padx=20, pady=3)

        # 尺寸：审计发现 `img_width` / `img_height` 原先既**不可编辑**也**不被读取**
        # （`ImageGenerator.generate` 的默认值写死 1024）—— 属"声明了但完全无效"的配置项。
        # 这里补上输入框，并让 `generate()` 从配置取，两端才接通。
        size_row = tk.Frame(img_frame)
        size_row.pack(anchor=tk.W, padx=20, pady=(8, 3))
        tk.Label(size_row, text="图片宽:").pack(side=tk.LEFT)
        img_width_entry = ttk.Entry(size_row, width=8)
        img_width_entry.insert(0, str(self.config.get("img_width", 1024)))
        img_width_entry.pack(side=tk.LEFT, padx=(4, 16))
        tk.Label(size_row, text="高:").pack(side=tk.LEFT)
        img_height_entry = ttk.Entry(size_row, width=8)
        img_height_entry.insert(0, str(self.config.get("img_height", 1024)))
        img_height_entry.pack(side=tk.LEFT, padx=4)
        tk.Label(size_row, text="（像素，须为正整数且是 8 的倍数）").pack(side=tk.LEFT, padx=8)

        auto_detect_var = tk.BooleanVar(value=self.config.get("auto_detect_scene", True))
        ttk.Checkbutton(img_frame, text="生成章节后自动检测名场面并提醒生成插图", variable=auto_detect_var).pack(
            anchor=tk.W, padx=20, pady=15
        )

        ttk.Label(
            img_frame,
            text=(
                "支持的后端（已按各家官方文档核实，非全模态一概声明）:\n"
                "- auto（默认）: 跟随当前 AI 服务商；该服务商无生图接口时会明确提示并跳过\n"
                "- 真实支持文生图: openai / glm / qwen / dashscope / siliconflow / together（+ 实验性 ollama / 自定义）\n"
                "  · 无生图接口: deepseek / kimi / mimo / claude / groq（只有看图，不能画图）\n"
                "- ComfyUI / SD API: 本地部署的绘图后端（需启动 API 模式）\n"
                "- disabled: 不使用文生图"
            ),
            justify=tk.LEFT,
        ).pack(anchor=tk.W, padx=20, pady=10)

        # ===== Tab 3: 云端存储配置 =====
        cloud_frame = ttk.Frame(notebook)
        notebook.add(cloud_frame, text="云端存储")

        ttk.Label(cloud_frame, text="云端存储配置", font=UIStyle.font("default_bold")).pack(
            anchor=tk.W, padx=20, pady=(15, 10)
        )
        ttk.Label(cloud_frame, text="支持: WebDAV（坚果云）、百度网盘、夸克网盘、迅雷网盘、阿里云盘").pack(
            anchor=tk.W, padx=20, pady=(0, 10)
        )

        # 云存储提供商选择
        cloud_provider_var = tk.StringVar(value="webdav")
        providers = self.cloud_storage.get_available_providers()
        provider_names = [p["name"] for p in providers]
        provider_ids = [p["id"] for p in providers]

        ttk.Label(cloud_frame, text="选择云存储:").pack(anchor=tk.W, padx=20, pady=(5, 3))
        cloud_combo = ttk.Combobox(
            cloud_frame, textvariable=cloud_provider_var, values=provider_names, state="readonly", width=50
        )
        cloud_combo.pack(padx=20, pady=3)
        cloud_combo.set(provider_names[0] if provider_names else "")

        # 配置区域
        config_frame = ttk.LabelFrame(cloud_frame, text="配置信息", padding=10)
        config_frame.pack(fill=tk.X, padx=20, pady=10)

        # WebDAV配置
        webdav_frame = ttk.Frame(config_frame)
        ttk.Label(webdav_frame, text="WebDAV地址:").grid(row=0, column=0, sticky=tk.W, pady=2)
        webdav_url_entry = ttk.Entry(webdav_frame, width=40)
        webdav_url_entry.insert(
            0, self.cloud_storage.config.get("webdav", {}).get("url", "https://dav.jianguoyun.com/dav/")
        )
        webdav_url_entry.grid(row=0, column=1, padx=5, pady=2)

        ttk.Label(webdav_frame, text="用户名:").grid(row=1, column=0, sticky=tk.W, pady=2)
        webdav_user_entry = ttk.Entry(webdav_frame, width=40)
        webdav_user_entry.insert(0, self.cloud_storage.config.get("webdav", {}).get("username", ""))
        webdav_user_entry.grid(row=1, column=1, padx=5, pady=2)

        ttk.Label(webdav_frame, text="密码/应用密钥:").grid(row=2, column=0, sticky=tk.W, pady=2)
        webdav_pass_entry = ttk.Entry(webdav_frame, width=40, show="*")
        webdav_pass_entry.insert(0, self.cloud_storage.config.get("webdav", {}).get("password", ""))
        webdav_pass_entry.grid(row=2, column=1, padx=5, pady=2)
        webdav_frame.pack(fill=tk.X, padx=10, pady=5)

        # 百度网盘配置
        baidu_frame = ttk.Frame(config_frame)
        ttk.Label(baidu_frame, text="Access Token:").grid(row=0, column=0, sticky=tk.W, pady=2)
        baidu_token_entry = ttk.Entry(baidu_frame, width=40)
        baidu_token_entry.insert(0, self.cloud_storage.config.get("baidu", {}).get("access_token", ""))
        baidu_token_entry.grid(row=0, column=1, padx=5, pady=2)
        baidu_frame.pack(fill=tk.X, padx=10, pady=5)

        # 夸克网盘配置
        quark_frame = ttk.Frame(config_frame)
        ttk.Label(quark_frame, text="Cookie:").grid(row=0, column=0, sticky=tk.W, pady=2)
        quark_cookie_entry = ttk.Entry(quark_frame, width=40)
        quark_cookie_entry.insert(0, self.cloud_storage.config.get("quark", {}).get("cookie", ""))
        quark_cookie_entry.grid(row=0, column=1, padx=5, pady=2)
        quark_frame.pack(fill=tk.X, padx=10, pady=5)

        # 迅雷网盘配置
        xunlei_frame = ttk.Frame(config_frame)
        ttk.Label(xunlei_frame, text="Access Token:").grid(row=0, column=0, sticky=tk.W, pady=2)
        xunlei_token_entry = ttk.Entry(xunlei_frame, width=40)
        xunlei_token_entry.insert(0, self.cloud_storage.config.get("xunlei", {}).get("access_token", ""))
        xunlei_token_entry.grid(row=0, column=1, padx=5, pady=2)
        xunlei_frame.pack(fill=tk.X, padx=10, pady=5)

        # 阿里云盘配置
        aliyun_frame = ttk.Frame(config_frame)
        ttk.Label(aliyun_frame, text="Access Token:").grid(row=0, column=0, sticky=tk.W, pady=2)
        aliyun_token_entry = ttk.Entry(aliyun_frame, width=40)
        aliyun_token_entry.insert(0, self.cloud_storage.config.get("aliyun", {}).get("access_token", ""))
        aliyun_token_entry.grid(row=0, column=1, padx=5, pady=2)
        aliyun_frame.pack(fill=tk.X, padx=10, pady=5)

        # 测试连接按钮
        def test_cloud_connection():
            provider_name = cloud_combo.get()
            provider_id = (
                provider_ids[provider_names.index(provider_name)] if provider_name in provider_names else "webdav"
            )

            # 保存配置
            # ❗ `configure_provider` 返回"是否成功落盘"。加密组件不可用时它会
            # 拒绝写入（避免凭据明文落盘），此时必须告知用户 —— 否则用户以为
            # 已经保存，重启后凭据全没了却毫无线索。
            saved = True
            if provider_id == "webdav":
                saved = self.cloud_storage.configure_provider(
                    "webdav",
                    {
                        "url": webdav_url_entry.get(),
                        "username": webdav_user_entry.get(),
                        "password": webdav_pass_entry.get(),
                    },
                )
            elif provider_id == "baidu":
                saved = self.cloud_storage.configure_provider("baidu", {"access_token": baidu_token_entry.get()})
            elif provider_id == "quark":
                saved = self.cloud_storage.configure_provider("quark", {"cookie": quark_cookie_entry.get()})
            elif provider_id == "xunlei":
                saved = self.cloud_storage.configure_provider("xunlei", {"access_token": xunlei_token_entry.get()})
            elif provider_id == "aliyun":
                saved = self.cloud_storage.configure_provider("aliyun", {"access_token": aliyun_token_entry.get()})

            if not saved:
                dialogs.showwarning(
                    "凭据未保存",
                    "云盘凭据无法安全加密，因此本次**没有**写入磁盘（避免以明文保存）。\n\n"
                    "请检查 cryptography 与配置目录权限后重试。",
                )
                return

            # 测试连接
            if self.cloud_storage.connect_provider(provider_id):
                dialogs.showinfo("成功", f"{provider_name} 连接成功！")
            else:
                dialogs.showwarning("失败", f"{provider_name} 连接失败，请检查配置")

        ttk.Button(cloud_frame, text="测试连接", command=test_cloud_connection).pack(pady=10)

        # ===== Tab 5: 高级设置 =====
        advanced_frame = ttk.Frame(notebook)
        notebook.add(advanced_frame, text="高级")

        # 界面主题（v3.4+：四主题可切换，默认「极简中性 shadcn」；选择即预览，「保存配置」才落盘，
        # 取消/关窗回滚到打开对话框时的主题 —— 预览不产生副作用）
        from app import theme_system
        from app.theme_switch import switch_theme

        theme_frame = tk.LabelFrame(advanced_frame, text=" 界面主题 ", padx=10, pady=10)
        theme_frame.pack(fill=tk.X, padx=15, pady=10)

        theme_names = [theme_system.THEME_META[t]["name_cn"] for t in theme_system.THEME_IDS]
        theme_by_name = {theme_system.THEME_META[t]["name_cn"]: t for t in theme_system.THEME_IDS}
        saved_theme = theme_system.normalize_theme(self.config.get("theme", theme_system.DEFAULT_THEME))
        theme_var = tk.StringVar(value=theme_system.THEME_META[saved_theme]["name_cn"])
        theme_combo = ttk.Combobox(theme_frame, textvariable=theme_var, values=theme_names, state="readonly", width=14)
        theme_combo.pack(anchor=tk.W, pady=3)
        theme_desc_var = tk.StringVar(value=theme_system.THEME_META[saved_theme]["description"])
        tk.Label(theme_frame, textvariable=theme_desc_var, fg="gray", font=UIStyle.font("caption")).pack(anchor=tk.W)

        def on_theme_preview(_event=None):
            tid = theme_by_name.get(theme_var.get(), theme_system.DEFAULT_THEME)
            theme_desc_var.set(theme_system.THEME_META[tid]["description"])
            switch_theme(self.root, tid)  # 仅预览，不写配置

        theme_combo.bind("<<ComboboxSelected>>", on_theme_preview)

        def revert_theme():
            switch_theme(self.root, saved_theme)

        # 18+内容开关（隐藏按钮）
        adult_frame = tk.LabelFrame(advanced_frame, text=" 内容控制 ", padx=10, pady=10)
        adult_frame.pack(fill=tk.X, padx=15, pady=10)

        # 三角形隐藏按钮
        secret_frame = tk.Frame(adult_frame)
        secret_frame.pack(fill=tk.X, pady=5)

        self._adult_toggle_visible = False
        adult_var = tk.BooleanVar(value=self.config.get("adult_content", False))

        def toggle_adult_visibility():
            """点击三角形显示/隐藏18+开关"""
            self._adult_toggle_visible = not self._adult_toggle_visible
            if self._adult_toggle_visible:
                adult_controls.pack(fill=tk.X, pady=5)
                secret_btn.configure(text="▼ 18+内容设置")
            else:
                adult_controls.pack_forget()
                secret_btn.configure(text="▶ 点击展开更多设置")

        secret_btn = tk.Button(
            secret_frame,
            text="▶ 点击展开更多设置",
            command=toggle_adult_visibility,
            relief=tk.FLAT,
            fg="gray",
            font=UIStyle.font("caption"),
            anchor=tk.W,
        )
        secret_btn.pack(side=tk.LEFT)

        adult_controls = tk.Frame(adult_frame)

        tk.Label(adult_controls, text="⚠️ 以下功能仅供成年用户使用", fg="red", font=UIStyle.font("label_bold")).pack(
            anchor=tk.W, pady=(5, 10)
        )

        adult_check = tk.Checkbutton(
            adult_controls, text="启用18+内容生成", variable=adult_var, font=UIStyle.font("body")
        )
        adult_check.pack(anchor=tk.W, pady=3)

        edge_var = tk.BooleanVar(value=self.config.get("edge_content", False))
        edge_check = tk.Checkbutton(adult_controls, text="允许擦边内容", variable=edge_var, font=UIStyle.font("body"))
        edge_check.pack(anchor=tk.W, pady=3)

        tk.Label(
            adult_controls, text="启用后，AI在创作时会根据剧情需要加入相关描写", fg="gray", font=UIStyle.font("caption")
        ).pack(anchor=tk.W, pady=(5, 0))

        # 卷管理设置
        volume_frame = tk.LabelFrame(advanced_frame, text=" 卷管理 ", padx=10, pady=10)
        volume_frame.pack(fill=tk.X, padx=15, pady=10)

        tk.Label(volume_frame, text="每卷默认章节数:", font=UIStyle.font("body")).pack(anchor=tk.W, pady=3)
        vol_chapters_var = tk.StringVar(value=str(self.config.get("chapters_per_volume", 100)))
        ttk.Spinbox(volume_frame, from_=10, to=500, textvariable=vol_chapters_var, width=10).pack(anchor=tk.W, pady=3)

        tk.Label(volume_frame, text="角色传记默认字数:", font=UIStyle.font("body")).pack(anchor=tk.W, pady=(10, 3))
        bio_words_var = tk.StringVar(value=str(self.config.get("biography_word_count", 100000)))
        bio_combo = ttk.Combobox(
            volume_frame, textvariable=bio_words_var, values=["10000", "30000", "50000", "100000", "200000"], width=10
        )
        bio_combo.pack(anchor=tk.W, pady=3)
        tk.Label(volume_frame, text="生成角色个人传时的默认字数", fg="gray", font=UIStyle.font("caption")).pack(
            anchor=tk.W
        )

        # 智能体优化
        agent_frame = tk.LabelFrame(advanced_frame, text=" 智能体优化 ", padx=10, pady=10)
        agent_frame.pack(fill=tk.X, padx=15, pady=10)

        context_var = tk.BooleanVar(value=self.config.get("smart_context", True))
        tk.Checkbutton(
            agent_frame,
            text="智能上下文管理（关闭后跳过语义检索，长篇更流畅）",
            variable=context_var,
            font=UIStyle.font("body"),
        ).pack(anchor=tk.W, pady=3)

        summary_var = tk.BooleanVar(value=self.config.get("auto_summary", True))
        tk.Checkbutton(
            agent_frame,
            text="自动生成章节摘要（关闭后摘要改用正文截断）",
            variable=summary_var,
            font=UIStyle.font("body"),
        ).pack(anchor=tk.W, pady=3)

        # ===== 保存 =====
        def save():
            # AI 页签（含 provider / key / base / model / 采样 / 超时 / 多档案）
            # 由 AISettingsMixin 负责；它内部按字段逐个校验，非法值会弹窗并中止。
            ai_save()

            def _num(var, caster, label):
                """数值输入的统一校验：空串按未填写处理，非法值明确报错。"""
                raw = str(var.get()).strip()
                if not raw:
                    raise ValueError(f"{label}不能为空")
                return caster(raw)

            try:
                self.config.set("img_provider", img_provider_var.get())
                self.config.set("img_api_base", img_base_entry.get().strip())
                self.config.set("img_model", img_model_var.get().strip())
                self.config.set("img_api_key", img_api_key_entry.get().strip())
                # 尺寸：与 `ImageGenerator._dimension` 的读取端配套。
                # 8 的倍数是 SD 系后端的硬要求（不满足会生成失败或出怪图），
                # 所以在入口就拦住并明确报错，而不是让它到生成时才失败。
                for _entry, _key, _label in (
                    (img_width_entry, "img_width", "图片宽"),
                    (img_height_entry, "img_height", "图片高"),
                ):
                    _v = _num(_entry, int, _label)
                    if _v <= 0 or _v % 8:
                        raise ValueError(f"{_label}须为正整数且是 8 的倍数（当前 {_v}）")
                    self.config.set(_key, _v)
                self.config.set("auto_detect_scene", auto_detect_var.get())
                self.config.set("adult_content", adult_var.get())
                self.config.set("edge_content", edge_var.get())
                self.config.set("chapters_per_volume", _num(vol_chapters_var, int, "每卷章节数"))
                self.config.set("biography_word_count", _num(bio_words_var, int, "传记字数"))
                self.config.set("smart_context", context_var.get())
                self.config.set("auto_summary", summary_var.get())
                # 主题：预览阶段已即时生效，这里只把选择落盘
                self.config.set("theme", theme_by_name.get(theme_var.get(), theme_system.DEFAULT_THEME))
            except (ValueError, RuntimeError) as exc:
                dialogs.showerror("配置未保存", f"输入有误：{exc}", parent=dialog)
                return

            self.ai_client = AIClient(self.config)
            self.image_gen = ImageGenerator(self.config)
            if self.memory:
                self.agent = NovelAgent(self.ai_client, self.memory, log_callback=self._log, config=self.config)

            self._update_status()
            # v3 P4：配置已落盘 + 客户端已重建，广播出去（状态栏/面板据此刷新）
            self._publish_event(
                TOPIC_CONFIG_CHANGED,
                {
                    "active_profile": getattr(self.config, "active_profile", ""),
                },
            )
            dialog.destroy()
            self._log("配置已保存")

        # 底部按钮区
        btn_frame = tk.Frame(content_frame)
        btn_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=10, pady=5)

        def cancel_settings():
            # 主题预览回滚：取消/关窗不得留下"没保存却变了"的外观
            revert_theme()
            dialog.destroy()

        ttk.Button(btn_frame, text="保存配置", command=save).pack(side=tk.RIGHT, padx=5)
        ttk.Button(btn_frame, text="取消", command=cancel_settings).pack(side=tk.RIGHT, padx=5)
        dialog.protocol("WM_DELETE_WINDOW", cancel_settings)
