"""
AI自动写小说系统 - 桌面应用程序
集成AI API、长上下文记忆、智能体机制

架构说明 (P2-1 巨石拆分):
    本文件原为 8394 行的单一巨型类。现已重建为「薄编排层」：
    应用的全部方法按功能域拆入 app/ 下的 12 个 Mixin 模块，
    由 NovelWriterApp 多重继承聚合；本文件仅保留导入、类声明与 __init__。

    功能域 Mixin 一览:
        app/shell_ui.py         应用外壳(主窗口构建/运行循环/日志/状态栏/帮助)
        app/lifecycle_ui.py     小说生命周期(新建/打开/载入/续写/续集/设置/导入分析)
        app/generation_ui.py    业务生成(设定/大纲/章节/审校/风格/EXP/批量创作/扩写)
        app/character_ui.py     角色(卡片/详情/传记/增删改/装备技能/同步)
        app/outline_ui.py       大纲(整体与故事大纲读写/条目管理/上下文注入)
        app/chapter_ui.py       章节(显示/保存/切换/导出/选择器)
        app/editor_ui.py        编辑器(正文编辑/右键菜单/全屏写作)
        app/reader_ui.py        阅读器(书库/书签/书内搜索)
        app/timeline_ui.py      时间线与分支(时间线可视化/分支小说)
        app/toolkit_ui.py       工具(格式转换/插图封面/云同步)
        app/persistence_ui.py   持久化(备份/检查点/断电恢复/原子写)
        app/note_ui.py          笔记(增删改查/便签)

    重构保证: 各 Mixin 内的方法体与原 NovelWriterApp 逐字节一致，行为不变。
"""

# ═══════════════════════════════════════════════════════════════════════
# 在任何其它 import 之前：保证 windowed 模式下标准流可用
# ═══════════════════════════════════════════════════════════════════════
#
# `console=False` 打包出的 EXE 里，`sys.stdout` / `sys.stderr` 是 `None`。
# loguru（本项目日志底座）、warnings 与部分第三方库会直接写它们，
# 拿到 `None` 时会抛 `AttributeError`。这不会让应用起不来（实测窗口正常），
# 但会在启动早期留下一批无意义的异常噪声，也可能让"日志去哪了"变得不可查。
#
# 所以这里提前把标准流接到有效句柄。⚠️ 这**不是**"EXE 点不开"的修复 ——
# 2026-11-25 真机验证时曾误判为根因，实际原因是测试脚本看错了进程
# （onefile 会先起一个 8MB 的解压父进程，真正的应用是它的子进程，约 80MB）。
import os as _os
import sys as _sys

if _sys.stdout is None or _sys.stderr is None:
    # 用文件而非 devnull：万一仍需排查，能留下痕迹；写入失败也不能反过来阻断启动
    try:
        _log_dir = _os.path.join(_os.path.expanduser("~"), ".ai_novel_writer")
        _os.makedirs(_log_dir, exist_ok=True)
        _null = open(_os.path.join(_log_dir, "stdout-fallback.log"), "a", encoding="utf-8")
    except OSError:
        _null = open(_os.devnull, "w", encoding="utf-8")
    if _sys.stdout is None:
        _sys.stdout = _null
    if _sys.stderr is None:
        _sys.stderr = _null
    del _null

# 标准库
import threading

# GUI
import tkinter as tk
from pathlib import Path

# 结构化日志
from loguru import logger

# 从 app 包导入核心类
from app import AIClient, AppConfig, ImageGenerator, NoteManager, ReadingManager, UIStyle, __version__
from app.ai_settings_ui import AISettingsMixin
from app.chapter_ui import ChapterUIMixin
from app.character_ui import CharacterUIMixin
from app.cloud_storage import CloudStorageManager
from app.editor_ui import EditorUIMixin

# 小说工具集
from app.events import EventBus
from app.generation_exp_ui import GenerationExpMixin
from app.generation_outline_ui import GenerationOutlineMixin
from app.generation_review_ui import GenerationReviewMixin
from app.generation_style_ui import GenerationStyleMixin
from app.generation_ui import GenerationMixin
from app.lifecycle_ui import NovelLifecycleMixin
from app.navigation import NavigationManager
from app.note_ui import NoteUIMixin
from app.novel_synopsis_ui import NovelSynopsisMixin
from app.novel_toolkit import BridgeLibrary, DescriptionLibrary, ElementLibrary
from app.outline_ui import OutlineUIMixin
from app.persistence_ui import PersistenceMixin
from app.reader_ui import ReaderUIMixin
from app.settings_dialog_ui import SettingsDialogMixin

# ==================== P2-1 拆分出的功能域 Mixin ====================
from app.shell_ui import ShellMixin
from app.timeline_ui import TimelineMixin
from app.toolkit_ui import ToolkitUIMixin
from app.ui.panels import (
    AdaptPanelMixin,
    BatchOpsPanelMixin,
    BridgesPanelMixin,
    ChapterAnalysisPanelMixin,
    DescriptionsPanelMixin,
    DialoguePanelMixin,
    ElementsPanelMixin,
    MemoryVizPanelMixin,
    StoryFlowPanelMixin,
    StylePanelMixin,
    SummaryMgmtPanelMixin,
    WebSearchPanelMixin,
)
from app.usage_tracker import usage_tracker
from app.usage_ui import UsagePanelMixin
from app.writing_skills_panel import WritingSkillsPanelMixin


class _UnavailableCloudStorage:
    """云存储不可用时的降级替身（M-3）。

    为什么需要它：云同步是**可选增强项**，但它在 `__init__` 里构造，
    一旦抛异常整个应用就起不来（实测：配置文件被截断 ⇒ 双击 EXE 无窗口直接退出）。
    本类只提供调用方实际用到的接口，全部返回"没有/失败"，
    让界面显示"未配置云存储"而不是崩溃。

    ❗ 刻意**不继承** `CloudStorageManager`：继承会把 `__init__` 再跑一遍，
    等于没有降级。
    """

    def __init__(self, reason: str = ""):
        self.reason = reason or "云存储不可用"
        self.config: dict = {}
        self.providers: dict = {}

    def get_available_providers(self) -> list:
        return []

    def configure_provider(self, provider_id, config) -> bool:  # noqa: ANN001
        logger.warning(f"[云存储] 不可用，忽略对 {provider_id} 的配置：{self.reason}")
        return False

    def connect_provider(self, provider_id) -> bool:  # noqa: ANN001
        return False

    def upload_novel(self, *args, **kwargs) -> bool:
        return False

    def download_novel(self, *args, **kwargs) -> bool:
        return False

    def sync_novel(self, *args, **kwargs) -> bool:
        return False

    def close(self) -> None:
        return None


class NovelWriterApp(
    ShellMixin,
    NovelLifecycleMixin,
    NovelSynopsisMixin,
    SettingsDialogMixin,
    AISettingsMixin,
    GenerationMixin,
    GenerationStyleMixin,
    GenerationOutlineMixin,
    GenerationExpMixin,
    GenerationReviewMixin,
    CharacterUIMixin,
    OutlineUIMixin,
    ChapterUIMixin,
    EditorUIMixin,
    ReaderUIMixin,
    TimelineMixin,
    ToolkitUIMixin,
    PersistenceMixin,
    NoteUIMixin,
    UsagePanelMixin,
    WritingSkillsPanelMixin,
    ElementsPanelMixin,
    BridgesPanelMixin,
    DescriptionsPanelMixin,
    DialoguePanelMixin,
    StoryFlowPanelMixin,
    StylePanelMixin,
    AdaptPanelMixin,
    WebSearchPanelMixin,
    MemoryVizPanelMixin,
    SummaryMgmtPanelMixin,
    BatchOpsPanelMixin,
    ChapterAnalysisPanelMixin,
):
    """AI自动写小说主应用（薄编排层，业务方法见各功能域 Mixin）"""

    def __init__(self):
        self.config = AppConfig()
        # v3: 首次启动把旧的扁平配置落盘为多 Profile 结构（含迁移前备份）。
        # 放在这里而不是 AppConfig.__init__ 里，是为了让「构造配置对象」保持只读
        # —— 单测会构造 AppConfig 指向真实用户目录，构造函数写盘会污染真实配置。
        try:
            if self.config.ensure_profiles_persisted():
                logger.info("配置已升级为多 Profile 结构（旧文件已留档 config.pre-v3-profiles-*.json）")
        except OSError as e:
            logger.warning(f"配置结构落盘失败（不影响本次运行）: {e}")
        self.ai_client = AIClient(self.config)
        self.image_gen = ImageGenerator(self.config)
        self.note_manager = NoteManager(config=self.config)
        self.reading_manager = ReadingManager(self.config)

        # 工具集
        self.element_lib = ElementLibrary()
        self.bridge_lib = BridgeLibrary()
        self.desc_lib = DescriptionLibrary()
        self.dialogue_engine = None
        self.story_flow_engine = None
        self.style_engine = None
        self.adapt_engine = None
        self.web_search_engine = None
        self.character_system = None
        self.format_converter = None
        self.image_manager = None
        # M-3：云存储是**可选的增强项**，构造失败（配置损坏、加密组件不可用、
        # 目录无权限）不得让整个应用起不来 —— 旧实现直接 `CloudStorageManager()`，
        # 异常一路冒到 `__main__`，表现为"双击 EXE 无窗口直接退出"。
        try:
            self.cloud_storage = CloudStorageManager()
        except Exception as exc:  # noqa: BLE001 - 降级为"云同步不可用"
            logger.error(f"[启动] 云存储初始化失败，云同步功能将不可用：{exc}")
            self.cloud_storage = _UnavailableCloudStorage(str(exc))

        self.current_novel_dir = None
        self.memory = None
        self.agent = None
        self.outline = []
        self.current_chapter = 0
        self.is_modified = False  # 文档是否已修改
        self._state_lock = threading.Lock()  # 保护共享状态的锁
        self._exp_awarded_chapters = set()  # 防止同一章节重复发放EXP

        # 创建GUI
        self.root = tk.Tk()
        self.root.title(f"AI小说创作工坊 v{__version__}")
        self.root.geometry("1400x900")
        self.root.minsize(1100, 700)

        # 设置图标
        try:
            icon_path = Path(__file__).parent / "icon.ico"
            if icon_path.exists():
                self.root.iconbitmap(str(icon_path))
        except Exception as e:
            logger.debug(f"图标加载失败（非致命）: {e}")

        # 应用主题（按配置选择四主题之一；遗留/非法值回落默认，与 config_defaults 对齐）
        UIStyle.apply_theme(self.root, theme=self.config.get("theme", "shadcn"))

        # v3 P4：领域事件总线 —— 面板 ↔ 主面板联动的唯一通道（见 app/events/bus.py）。
        # 必须在 _create_widgets() 之前建好：面板宿主在构建界面时就要订阅它。
        self.event_bus = EventBus(root=self.root)
        # 注入给非 UI 组件（NovelStore / MemoryManager）的事件门面：
        # 它们只要求对象有 `publish(topic, payload)`，门面内部按调用线程自动选路。
        self.events = self.event_bus.sink()
        # 用量记账器是模块级单例，这里接一次事件出口：每条记录落盘后广播 `ai.usage`，
        # 用量面板与状态栏即时更新，不必轮询。
        usage_tracker.set_event_sink(self.events)
        # 面板宿主由 ShellMixin 在构建「创作工具」页时建立（app/toolkit_ui._init_panel_host）
        self.panel_host = None

        self.nav_manager = NavigationManager(self)
        self.nav_manager.create_menu()
        self._create_widgets()
        self._update_status()

        # 绑定快捷键（主窗口级；面板内的 F5 / Ctrl+F 由 PanelHost 各自绑定）
        #   Ctrl+S 保存章节 · Ctrl+N 新建 · Ctrl+O 打开 · Ctrl+E 设置 · F11 全屏写作
        #   F1 使用说明 · F5 刷新当前面板（无面板宿主时只提示） · Ctrl+Q 退出
        self.root.bind("<Control-s>", lambda e: self._save_chapter())
        self.root.bind("<Control-n>", lambda e: self._new_novel())
        self.root.bind("<Control-o>", lambda e: self._open_novel())
        self.root.bind("<Control-e>", lambda e: self._show_settings())
        self.root.bind("<F11>", lambda e: self._open_fullscreen_writer())
        self.root.bind("<F1>", lambda e: self._show_help())
        self.root.bind("<Control-q>", lambda e: self._on_close())
        self.root.bind("<F5>", lambda e: self._refresh_active_panel())


# ==================== 入口 ====================

if __name__ == "__main__":
    # 打包态启动：回收上一次异常退出遗留的 `_MEI*` 解包目录（一次性解包可达几十 MB）。
    # 只在 `sys.frozen` 为真时执行 —— 源码运行时这段什么都不做。
    try:
        from app.runtime_cleanup import cleanup_for_frozen_start

        cleanup_for_frozen_start()
    except Exception as _cleanup_exc:  # noqa: BLE001 - 清理失败绝不影响启动
        logger.debug(f"运行时清理未执行：{_cleanup_exc}")

    # 崩溃报告必须在建窗口**之前**装好：Tk 主循环里抛出的异常不会再回到这里，
    # 只有提前接管 excepthook / threading.excepthook / faulthandler 才留得下现场。
    # 只装在脚本入口，不在 `NovelWriterApp.__init__` 里：那会让测试跑一次就
    # 在真实用户目录下建 faulthandler.log。
    try:
        from app.crash_reporter import install_crash_hooks

        install_crash_hooks()
    except Exception as _crash_hook_exc:  # noqa: BLE001 - 崩溃报告装不上也不该阻止启动
        logger.debug(f"崩溃报告未启用：{_crash_hook_exc}")

    app = NovelWriterApp()
    app.run()
