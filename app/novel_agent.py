"""
小说创作智能体模块 - 参考AutoGen多智能体协作架构 v3.0

改进 (Hello-Agents 参考):
- 多Agent专业化协作 (PlotDesigner/WorldBuilder/Writer/Reviewer/Editor)
- 标准化工具系统 (ToolRegistry + Tool协议)
- 动态上下文工程 (根据写作阶段智能分配)
- 标准化通信协议 (AgentMessage)
"""

try:
    from loguru import logger
except ImportError:
    import logging

    logger = logging.getLogger(__name__)

import hashlib
import json
import re
import threading
import time
from datetime import datetime
from enum import Enum
from functools import partial
from typing import Any, Callable, Dict, Iterable, List, Optional

from .agent_orchestrator import AgentOrchestrator
from .ai_client import AIClient
from .application.build_context import BuildContext
from .application.character_progression import UpdateCharacterProgression

# ⚠️ 这几个是**重导出**（既有调用方与测试从 `app.novel_agent` 取它们）：
# `PLOT_TYPES` / `normalize_plot_analysis` 本模块内部可能用不到，但删掉会破坏接口。
from .application.collaboration import CollaborationDeps, GenerateWithCollaboration, emit_chapter_timing
from .application.generate_characters import GenerateCharacters
from .application.long_chapter import GenerateLongChapter

# 段级耗时归因已下沉到 `application.phase_timer`（2026-11-26）。
# re-export：`tests/test_chapter_timing.py` 与 `generation_ui` 都从本模块取这些名字。
from .application.phase_timer import (  # noqa: E402,F401
    _NETWORK_PHASES,
    NETWORK_PHASES,
    PHASE_CONTEXT,
    PHASE_PLOT,
    PHASE_REVIEW,
    PHASE_REVISE,
    PHASE_WORLD,
    PHASE_WRITE,
    PhaseTimer,
    _PhaseTimer,
)
from .application.prose_check import lint_block_enabled
from .application.review_policy import review_fitness_threshold, review_max_rounds, review_mode
from .application.tool_governance import ToolCallGovernor
from .application.tool_policy import DEFAULT_MAX_TOOL_ROUNDS, capability_allowed, max_tool_rounds
from .application.writing_stages import (  # noqa: F401
    AnalyzePlot,
    BuildWorldScene,
    EvaluateReview,
    GenerateDraft,
    ReviseDraft,
    StageDeps,
)
from .config import AppConfig
from .domain.plot import CONTEXT_RATIOS, PLOT_TYPES, normalize_plot_analysis  # noqa: F401
from .domain.prose import looks_truncated
from .memory_manager import MemoryManager
from .parsing import parse_characters_payload, parse_json_response
from .text_stats import WORD_COUNT_SKIP_CHARS
from .text_stats import count_words as _count_words_unique
from .usage_tracker import task_tracker

# 诊断日志
try:
    from .diagnostic_logger import get_logger

    _diag = get_logger()
except Exception:
    _diag = None


def _diag_logger():
    """取当前诊断日志实例。

    **不要**在别处缓存 `_diag` 的返回值来记新增的日志：模块级 `_diag` 是导入那一刻
    的单例快照，而 `reset_logger()`（测试隔离、目录切换）会把全局单例换掉，
    快照就会指向**旧目录** —— 现象是"日志明明该写却没写"，且只在跑测试时才出现。
    `_diag` 保留是为了兼容既有调用点；新增的段级归因走这个函数。
    """
    if _diag is None:
        return None
    try:
        return get_logger()
    except Exception:
        return _diag


#: 交付给下游消费者的关键阶段名（顺序即执行顺序，也是"最慢在哪"的阅读顺序）。
#: 之所以单独列出来，是因为 `novel_agent` 与 `generation_ui` 要对同一组名字达成一致 ——
#: 名字写两处必然漂移，所以由这里导出。


# ===== 定稿辅助调用的输出校验 =====
# 为什么需要：`ai_client._finalize_text` 有一条**刻意的**兜底 —— 思考模式把 token
# 预算耗尽时（`finish_reason == "length"` 且 `content` 为空），它**返回
# `reasoning_content`** 而不是报错。对"生成正文"这是对的（有分析总比崩了好），
# 但对**结果会被原样落盘**的调用（摘要、关键词、全局摘要）就是污染源。
#
# 实测事故（2026-09-17《快速统治》第 1 章）：
#   摘要调用用 `max_tokens=1000`，而 `providers/reasoning.py` 的
#   `THINKING_MIN_TOKENS` 恰好也是 **1000**，且判据是 `max_tokens < THINKING_MIN_TOKENS`
#   （**严格小于**）⇒ `1000 < 1000` 为假 ⇒ 思考模式**没被禁用**，但预算只够思考、
#   不够输出 ⇒ `content` 为空 ⇒ 兜底返回 reasoning ⇒ 摘要文件里存进了
#   **1782 字的推理原文**（含 "Let's count…" 这类自我计字），并被当作 `plot` 类型
#   灌进记忆库。日志全程显示"已保存第1章摘要"，**没有任何异常**。
#
# 所以三道防线一起上：显式关思考 → 给足预算 → 再校验返回内容。

#: 摘要类返回的长度上限。提示词要求 100–200 字，给足余量后仍超出即视为异常。
_SUMMARY_MAX_CHARS = 600

#: 思维链特征词。命中**开头 300 字**内任意一个，就认为返回的是推理过程而非成品。
#: 只扫开头是因为成品摘要不会以"我们需要回答用户"这类话起头，
#: 而推理过程几乎必然以它起头；扫全文反而会误伤正当引用。
#: 「创作规划」特征词 —— 用于识别**正文位置**上的内心独白/提纲。
#:
#: 与 `_COT_MARKERS` 不同：那组用于"短摘要"，命中一个就判；
#: 这组用于**章节正文**，正文里 `让我想想` 完全可能是角色对白，
#: 所以分两级：
#:   - `_PLANNING_STRONG`：正常叙事**不可能**出现的（"用户希望我""字数控制"…），命中即判
#:   - `_PLANNING_WEAK`：单独出现合法，**同时命中 ≥2 个**才判
# 规划检测已下沉到 `domain.prose`（2026-11-26）：`application.long_chapter` 也要用它，
# 留在本模块会让两者成环。这里 re-export，既有导入（含 tests）无需改动。
from .domain.prose import looks_like_planning as _looks_like_planning  # noqa: E402

_COT_MARKERS = (
    "我们需要回答",
    "用户要求",
    "用户之前给",
    "用户给了一个任务",
    "Let's ",
    "Let me ",
    "Count:",
    "应提取关键剧情",
    "通常字数",
    "要计数",
    "Need ensure",
    "首先，我需要",
    "让我先",
)


def _looks_like_chain_of_thought(text: str) -> bool:
    """判断返回文本是否像模型的**推理过程**而不是成品。

    用于"结果会被原样落盘"的调用：命中即弃用，退回安全的降级值。
    判据取"超长 OR 命中特征词"，两者都宁松勿严 —— 因为一旦把推理过程落盘，
    它会继续污染记忆库并回灌到后续章节，代价远大于偶尔弃用一段合格摘要。
    """
    t = (text or "").strip()
    if not t:
        return False
    if len(t) > _SUMMARY_MAX_CHARS:
        return True
    return any(marker in t[:300] for marker in _COT_MARKERS)


# ===== 标准化通信协议 (参考 MCP/A2A) =====


class MessageRole(Enum):
    SYSTEM = "system"
    PLOT = "plot_designer"
    WORLD = "world_builder"
    WRITER = "writer"
    REVIEWER = "reviewer"
    EDITOR = "editor"
    TOOL = "tool"


class AgentMessage:
    """标准化Agent消息 - 参考MCP协议"""

    def __init__(self, role: MessageRole, action: str, content: str, metadata: Dict = None):
        self.role = role
        self.action = action
        self.content = content
        self.metadata = metadata or {}
        self.timestamp = datetime.now().isoformat()

    def to_dict(self) -> Dict:
        return {
            "role": self.role.value,
            "action": self.action,
            "content": self.content[:300],
            "metadata": self.metadata,
            "timestamp": self.timestamp,
        }


# ===== 标准化工具系统 (参考 MCP Tool协议) =====

#: 工具异常回灌给模型/界面的最大长度（超长只留前缀，完整堆栈在诊断日志里）。
_TOOL_ERROR_MAX_CHARS = 300


def _plugin_tool_identifier(plugin_name: str, raw_name: str, index: int) -> str:
    """把插件声明的工具名规范化为 `tool_loop` 可识别的 ASCII 标识符。

    `app.application.tool_loop._TOOL_NAME_RE` 只接受 `^[A-Za-z_][A-Za-z0-9_]*$`。
    插件文档示例里的「我的工具」这类中文名若原样注册，会出现在 `list_tools()`
    里却被提示词格式化与调用解析静默丢弃（"看得见、调不动"）。这里统一生成：

        plugin_<插件名ASCII片段>_<原工具名ASCII片段>_<hash>

    片段为空时用 `p` / `t` 占位；hash 取 `插件名/原名/序号`，保证不同插件的
    同名工具不互相覆盖，且每次加载得到同一个名字（模型可以稳定记住）。
    """

    def _slug(text: str, limit: int) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9]+", "_", str(text or "")).strip("_").lower()
        return cleaned[:limit]

    plugin_part = _slug(plugin_name, 16) or "p"
    tool_part = _slug(raw_name, 20) or "t"
    digest = hashlib.sha1(f"{plugin_name}:{raw_name}:{index}".encode("utf-8")).hexdigest()[:6]
    return f"plugin_{plugin_part}_{tool_part}_{digest}"


def _safe_tool_error(exc: Exception) -> str:
    """把工具异常转成「类型: 脱敏截断摘要」，可直接回灌给模型或界面。

    工具失败信息会进模型上下文与界面日志，原始 `str(e)` 可能带出本机路径、
    请求 URL 或凭据碎片；这里只保留异常类型与脱敏后的前 300 字。
    """
    try:
        from .diagnostic_logger import redact_text

        detail = redact_text(str(exc))
    except Exception:
        detail = str(exc)
    try:
        import os

        home = os.path.expanduser("~")
        if home and len(home) > 3:
            detail = detail.replace(home, "~").replace(home.replace("\\", "/"), "~")
    except Exception as home_exc:  # noqa: BLE001 - 路径脱敏是锦上添花，失败时保留原始摘要
        logger.debug(f"[工具] 本机路径脱敏失败（保留原始摘要）: {type(home_exc).__name__}")
    if len(detail) > _TOOL_ERROR_MAX_CHARS:
        detail = detail[:_TOOL_ERROR_MAX_CHARS] + "…"
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


class Tool:
    """标准化工具定义"""

    def __init__(
        self,
        name: str,
        description: str,
        func: Callable,
        input_schema: Dict = None,
        category: str = "general",
        capability: str = "",
    ):
        self.name = name
        self.description = description
        self.func = func
        self.input_schema = input_schema or {}
        self.category = category
        # W9：能力名。空串 = 内置核心工具（不受能力开关影响）；
        # 非空时只有「该能力已启用」才会出现在过滤后的工具表里、也才调得动。
        # 约定 `<kind>` 或 `<kind>:<name>`（如 `mcp`、`mcp:filesystem`、`plugin:去油文风`）；
        # 声明 `<kind>`（分组）表示「该 kind 下任一能力启用即可用」——
        # 判据唯一实现在 `application.tool_policy.capability_allowed`。
        self.capability = str(capability or "").strip()

    def execute(self, **kwargs) -> Dict:
        try:
            result = self.func(**kwargs)
            return {"success": True, "result": result, "tool": self.name}
        except Exception as e:
            # 失败信息会原样回灌给模型/界面：只回「异常类型 + 脱敏截断后的摘要」，
            # 避免把内部绝对路径、请求 URL 或凭据碎片带进上下文（诊断日志里另有完整堆栈）。
            return {"success": False, "error": _safe_tool_error(e), "tool": self.name}


class ToolRegistry:
    """工具注册中心 - 参考MCP工具列表"""

    def __init__(self):
        self._tools: Dict[str, Tool] = {}

    def register(self, tool: Tool):
        self._tools[tool.name] = tool
        return self

    def get(self, tool_name: str) -> Optional[Tool]:
        """按名字取工具定义（找不到返回 `None`）—— 工具治理要看它的 `capability` / `func`。"""
        return self._tools.get(tool_name)

    def list_tools(self, agent_type: str = None, enabled_capabilities: Optional[Iterable[str]] = None) -> List[Dict]:
        """列出工具元数据。

        `enabled_capabilities=None`（默认）**不做能力过滤** —— 保持旧行为，
        也是「对外全量暴露」（MCP 服务端 `tools/list`）的口径；
        传入能力名集合时，声明了 capability 而该能力未启用的工具会被剔除。
        """
        tools = []
        for name, tool in self._tools.items():
            if agent_type and tool.category != agent_type and tool.category != "general":
                continue
            if enabled_capabilities is not None and not capability_allowed(tool.capability, enabled_capabilities):
                continue
            entry = {
                "name": tool.name,
                "description": tool.description,
                "category": tool.category,
                "input_schema": tool.input_schema,
            }
            # 只对声明了能力的工具多写一个键：老工具的输出形状保持不变。
            if tool.capability:
                entry["capability"] = tool.capability
            tools.append(entry)
        return tools

    def call(self, tool_name: str, **kwargs) -> Dict:
        if tool_name not in self._tools:
            return {"success": False, "error": f"Tool '{tool_name}' not found"}
        return self._tools[tool_name].execute(**kwargs)


class NovelAgent:
    """小说创作智能体 - 参考Hello-Agents多智能体架构

    智能体角色（扩展版）：
    - PlotDesigner (情节设计): 负责大纲分解、伏笔管理、节奏控制
    - WorldBuilder (世界构建): 负责世界观一致性、场景描写
    - Writer (作家): 负责创作小说内容
    - Reviewer (审校): 负责检查质量和一致性
    - Editor (编辑/质量门): 负责最终裁定是否通过

    工具系统：标准化注册/调用，Agent自主选择工具

    协作流程（参考AutoGen的GroupChat模式）：
    1. PlotDesigner分析大纲 → 2. WorldBuilder构建场景
    3. Writer生成内容 → 4. Reviewer审校 → 5. Editor判定
       → 不过关 → Writer修订 → Reviewer再审校 → ...
       → 过关 → 保存定稿
    """

    # 质量阈值
    QUALITY_THRESHOLD = 75  # 评分低于此值自动触发修订
    MAX_REVISION_ROUNDS = 3  # 最多修订轮次

    def __init__(self, ai_client: AIClient, memory: MemoryManager, log_callback=None, config: AppConfig = None):
        self.ai = ai_client
        self.memory = memory
        self.log = log_callback or print
        self.config = config

        # 智能体会话历史（参考AutoGen的对话记录）
        self._conversation_log: List[AgentMessage] = []

        # 修订记忆（记录每次修订的原因）
        self._revision_memory: List[Dict] = []

        # P-04：最近一次生成章节的真实质量评分（None = 未知/非生成流程）。
        # `generate_chapter_v3` 写、`finalize_chapter` 读，作为自我学习的真信号。
        self.last_chapter_quality: int | None = None

        # W6：最近一次协作生成的综合分（fitness）与「待人工确认」标记。
        # 工业模式下 fitness 未过阈值 / 评审失败 / 轮次用尽都会置位后者；
        # UI 与定稿流程据此提示用户复核，而不是假装已经通过。
        self.last_chapter_fitness: float | None = None
        self.needs_human_review: bool = False

        # 线程锁保护共享列表
        self._log_lock = threading.Lock()

        # 启用优化器模块
        self.orchestrator = AgentOrchestrator(ai_client, log_callback)

        # 加载写作技能数据（如果存在）
        try:
            from .writing_skills import writing_skill_manager

            if memory and hasattr(memory, "novel_dir"):
                skills_dir = str(memory.novel_dir / "writing_skills")
                writing_skill_manager.load_all(skills_dir)
                self.log("[写作技能] 已加载历史数据")
        except Exception as e:
            self.log(f"[写作技能] 加载失败: {e}")

        # 工具注册中心（参考MCP协议）
        self.tools = ToolRegistry()
        self._register_tools()

        # W9：工具治理 —— 轮次预算（`max_tool_rounds`，默认 30、封顶 200）。
        # 治理器实例按需补建（见 `_tool_guard`）：既有测试用 `NovelAgent.__new__`
        # 造替身、跳过 `__init__`，不能让它们因为没有这个字段就崩。
        self.max_tool_rounds: int = max_tool_rounds(self.config)

        self.log("[智能体] Hello-Agents架构 v3.0: 5Agent+工具系统+动态上下文+标准协议")

    def _get_writing_style_prompt(self) -> str:
        """获取写作风格提示词（基于写作技能模块的配置）"""
        try:
            from .writing_skills import writing_skill_manager

            config = writing_skill_manager.style_config

            style_parts = []

            # 描写细腻度
            if config.descriptiveness >= 8:
                style_parts.append("描写要华丽细腻，注重细节和感官描写")
            elif config.descriptiveness <= 3:
                style_parts.append("描写要简洁有力，避免过多修饰")

            # 对话比例
            if config.dialogue_ratio >= 8:
                style_parts.append("以对话驱动情节，对话占比要高")
            elif config.dialogue_ratio <= 3:
                style_parts.append("以叙述为主，减少对话比例")

            # 节奏
            if config.pacing >= 8:
                style_parts.append("节奏要快，情节紧凑，减少铺垫")
            elif config.pacing <= 3:
                style_parts.append("节奏要慢，注重氛围营造和心理描写")

            # 情感深度
            if config.emotional_depth >= 8:
                style_parts.append("深入描写角色内心世界和情感变化")
            elif config.emotional_depth <= 3:
                style_parts.append("情感描写要克制，点到为止")

            # 动作强度
            if config.action_intensity >= 8:
                style_parts.append("战斗场面要激烈热血，动作描写要有冲击力")
            elif config.action_intensity <= 3:
                style_parts.append("战斗场面要简洁，避免过度暴力描写")

            if style_parts:
                return "、".join(style_parts) + "。"
            return ""
        except Exception as e:
            self.log(f"[写作风格] 获取失败: {e}")
            return ""

    def _register_tools(self):
        """注册标准化工具"""
        self.tools.register(
            Tool(
                "detect_scenes",
                "检测名场面",
                lambda content="", chapter_num=0: self._tool_detect_scenes(content, chapter_num),
                category="writer",
            )
        )
        self.tools.register(
            Tool(
                "check_consistency",
                "检查一致性",
                lambda content="", chapter=0: self._check_consistency(content, chapter),
                category="reviewer",
            )
        )
        self.tools.register(
            Tool(
                "generate_summary",
                "生成摘要",
                lambda chapter_num=0, content="": self._tool_generate_summary(chapter_num, content),
                category="editor",
            )
        )
        self.tools.register(
            Tool(
                "get_characters",
                "获取角色列表",
                lambda: list(self.memory.get_characters().keys())[:10],
                category="general",
            )
        )
        self.tools.register(
            Tool(
                "get_outline",
                "获取章节大纲",
                lambda chapter_num=0: self._tool_get_outline(chapter_num),
                category="general",
            )
        )
        # 写作技能工具
        self.tools.register(
            Tool(
                "check_ai_slop",
                "检查AI写作痕迹",
                lambda content="": self._call_anti_slop_check(content),
                category="reviewer",
            )
        )
        self.tools.register(
            Tool(
                "get_kg_context",
                "获取知识图谱上下文",
                lambda character=None: self._get_knowledge_graph_context(character),
                category="writer",
            )
        )
        # MCP（v3.2）：把外部 MCP 服务器的工具挂进**同一个**注册中心。
        # 这样 "本应用的工具" 与 "MCP 服务器提供的工具" 对 Agent 是同一件事 ——
        # 而不是两条互不相通的通路（那正是"注册即遗忘"的另一种写法）。
        self.tools.register(
            Tool(
                "list_mcp_tools",
                "列出所有已启用 MCP 服务器的工具",
                lambda: self.list_mcp_tools(),
                input_schema={"type": "object", "properties": {}},
                category="general",
                capability="mcp",
            )
        )
        self.tools.register(
            Tool(
                "call_mcp_tool",
                "调用一个 MCP 服务器上的工具",
                lambda server="", tool="", arguments=None: self.call_mcp_tool(server, tool, arguments),
                input_schema={
                    "type": "object",
                    "properties": {
                        "server": {"type": "string", "description": "MCP 服务器名"},
                        "tool": {"type": "string", "description": "工具名"},
                        "arguments": {"type": "object", "description": "工具参数"},
                    },
                    "required": ["server", "tool"],
                },
                category="general",
                capability="mcp",
            )
        )
        # 插件工具：与 MCP 工具同构 —— 来自已启用插件 `get_tools()` 声明的工具，
        # 带插件声明的 capability（默认 `plugin:<插件名>`），停用/加载失败的插件
        # 其能力不进 `enabled_capabilities()`，于是工具表与调用入口会一起拒绝。
        self._register_plugin_tools()

    def _register_plugin_tools(self):
        """把已启用插件声明的工具注册进 `self.tools`。

        只读 `loaded_plugin_manager()`（不触发懒建、不 mkdir 用户目录）：
        Agent 构造发生在生成主流程里，插件系统不可用时按"没有插件工具"处理。
        """
        try:
            from .plugin_system import loaded_plugin_manager

            manager = loaded_plugin_manager()
        except Exception as exc:  # noqa: BLE001 - 插件不可用不该影响 Agent 构造
            logger.debug(f"[插件工具] 读取插件管理器失败: {exc}")
            return
        if manager is None:
            return
        try:
            declared = manager.all_tools()
        except Exception as exc:  # noqa: BLE001 - 单个坏插件已在 all_tools 内吞掉
            self.log(f"[插件工具] 汇总失败: {exc}")
            return

        registered = 0
        for index, item in enumerate(declared):
            if not isinstance(item, dict):
                continue
            handler = item.get("handler") or item.get("func")
            if not callable(handler):
                self.log(f"[插件工具] 跳过 {item.get('name')!r}：缺少可调用的 handler")
                continue
            plugin_name = str(item.get("plugin") or "plugin")
            raw_name = str(item.get("name") or f"tool_{index}")
            description = str(item.get("desc") or item.get("description") or raw_name)
            capability = str(item.get("capability") or "").strip() or f"plugin:{plugin_name}"
            tool_name = _plugin_tool_identifier(plugin_name, raw_name, index)
            schema = item.get("input_schema")
            self.tools.register(
                Tool(
                    tool_name,
                    description,
                    partial(handler),
                    input_schema=schema if isinstance(schema, dict) else {},
                    category="general",
                    capability=capability,
                )
            )
            registered += 1
        if registered:
            self.log(f"[插件工具] 已注册 {registered} 个插件工具")

    # ===== 工具治理（W9）=====

    def _tool_guard(self) -> ToolCallGovernor:
        """取本实例的治理器；没有就补建（`NovelAgent.__new__` 出来的替身跳过 `__init__`）。"""
        governor = getattr(self, "_tool_governor", None)
        if governor is None:
            governor = ToolCallGovernor(log=self.log, diag=lambda: _diag_logger())
            self._tool_governor = governor
        return governor

    def call_tool(self, tool_name: str, **kwargs) -> dict:
        """受治理的工具调用入口（协作编排走这里，见 `_collaboration_deps`）。

        与 `self.tools.call` 的三点区别（都实现在 `application.ToolCallGovernor`）：

        1. **轮次预算**：超过 `max_tool_rounds` 直接拒绝并记一条诊断（只记一次）；
        2. **能力放行**：工具声明的能力未启用则拒绝（与工具表同一条判据，
           避免"表里藏起来、按名字却调得动"）；
        3. **返回值校验**：不能按 JSON 传输的结果会带错误重试一次，仍失败则
           回报 `success=False`，**不把坏值当结果**。
        """
        return self._tool_guard().call(
            self.tools,
            tool_name,
            kwargs,
            limit=getattr(self, "max_tool_rounds", DEFAULT_MAX_TOOL_ROUNDS),
            capabilities=self.enabled_capabilities(),
        )

    def available_tools(self, agent_type: str = None) -> list[dict]:
        """按当前已启用能力过滤后的工具表 —— 声明了未启用能力的工具不出现。"""
        return self.tools.list_tools(agent_type, enabled_capabilities=self.enabled_capabilities())

    def enabled_capabilities(self) -> list[str]:
        """当前已启用的扩展能力名（插件 + MCP，去重保序）。"""
        caps: list[str] = []
        for collect in (self._plugin_capabilities, self._mcp_capabilities):
            for cap in collect():
                if cap and cap not in caps:
                    caps.append(cap)
        return caps

    @staticmethod
    def _plugin_capabilities() -> list[str]:
        """已存在插件管理器声明的能力（**不触发懒建**，理由见 `loaded_plugin_manager`）。"""
        try:
            from .plugin_system import loaded_plugin_manager

            manager = loaded_plugin_manager()
            return list(manager.enabled_capabilities()) if manager is not None else []
        except Exception as e:  # noqa: BLE001 - 能力来源坏掉不该阻断工具表
            logger.debug(f"[工具治理] 读取插件能力失败: {e}")
            return []

    @staticmethod
    def _mcp_capabilities() -> list[str]:
        """已存在 MCP 管理器声明的能力（同样不触发懒建）。"""
        try:
            from .mcp_system import loaded_mcp_manager

            manager = loaded_mcp_manager()
            return list(manager.enabled_capabilities()) if manager is not None else []
        except Exception as e:  # noqa: BLE001 - 同上
            logger.debug(f"[工具治理] 读取 MCP 能力失败: {e}")
            return []

    # ===== MCP（v3.2）=====

    def list_mcp_tools(self) -> dict:
        """列出所有已启用 MCP 服务器的工具（生产调用点，勿删）。

        返回结构化字典而非字符串：`ToolRegistry.execute` 会把返回值放进
        `{"success": True, "result": ...}`，调用方（与 MCP 服务端）需要能再拆开。
        """
        try:
            from .mcp_system import get_mcp_manager

            manager = get_mcp_manager()
            if manager is None:
                return {"ok": False, "message": "MCP 管理器不可用", "tools": []}
            res = manager.list_all_tools()
            return {
                "ok": res.ok,
                "message": res.message,
                "tools": [t.as_dict() for t in (res.detail.get("tools") or [])],
                "failures": res.detail.get("failures") or [],
            }
        except Exception as e:  # noqa: BLE001 - MCP 不该让 Agent 崩
            self.log(f"[MCP] 列出工具失败: {e}")
            return {"ok": False, "message": f"列出 MCP 工具失败: {e}", "tools": []}

    def call_mcp_tool(self, server: str, tool: str, arguments: dict = None) -> dict:
        """调用一个 MCP 服务器上的工具（生产调用点，勿删）。"""
        try:
            from .mcp_system import get_mcp_manager

            manager = get_mcp_manager()
            if manager is None:
                return {"ok": False, "message": "MCP 管理器不可用"}
            res = manager.call_tool(server, tool, arguments)
            return {"ok": res.ok, "message": res.message, "detail": res.detail}
        except Exception as e:  # noqa: BLE001 - 同上
            self.log(f"[MCP] 调用工具失败: {e}")
            return {"ok": False, "message": f"调用 MCP 工具失败: {e}"}

    def _check_consistency(self, content: str = "", chapter: Any = 0) -> str:
        """工具入口：对本章内容跑**真实**连续性检查（句式 + W1/W2 规则 + 伏笔），返回人读报告。

        统一走 `app.application.consistency_policy.check_consistency`：阈值从配置
        （含题材覆盖）读取，与审校输出用的是同一套判据。任何失败都只记日志并
        返回说明 —— 它是每轮审校后的自动检查，不能把生成主流程带崩。
        """
        try:
            from app.application.consistency_policy import check_consistency
            from app.consistency import format_issues

            memory = self.memory
            novel_dir = getattr(memory, "novel_dir", None)
            if not novel_dir:
                return "一致性检查跳过：没有作品目录"
            try:
                chapter_num = int(chapter or 0)
            except (TypeError, ValueError):
                chapter_num = 0
            try:
                genre_getter = getattr(memory, "get_meta", None)
                if chapter_num <= 0 and callable(genre_getter):
                    chapter_num = int(genre_getter("chapter_count", 0) or 0)
                genre = str(genre_getter("genre", "") or "") if callable(genre_getter) else ""
            except (TypeError, ValueError):
                genre = ""
            result = check_consistency(
                novel_dir,
                chapter_num,
                str(content or ""),
                config=getattr(self, "config", None),
                genre=genre,
            )
            return format_issues(result)
        except Exception as ex:  # noqa: BLE001 - 自动检查失败不得影响生成
            self.log(f"[一致性检查] 失败（忽略）：{ex}")
            return f"一致性检查失败: {ex}"

    def _tool_get_outline(self, chapter_num: Any = 0) -> str:
        """工具入口：获取章节大纲（数据源 `<作品>/outline.json`，与大纲面板同一份）。

        旧实现读 `memory.get_meta("outline")` —— 那个键从未被写入（大纲写盘走
        `NovelStore.write_outline` → `outline.json`），所以该工具恒返回「无」。
        """
        try:
            from app.novel_store import NovelStore

            memory = self.memory
            novel_dir = getattr(memory, "novel_dir", None)
            if not novel_dir:
                return "无"
            outline = NovelStore(novel_dir).read_outline()
            if not outline:
                return "无"
            try:
                wanted = int(chapter_num or 0)
            except (TypeError, ValueError):
                wanted = 0
            rows: List[str] = []
            for index, entry in enumerate(outline):
                if not isinstance(entry, dict):
                    continue
                raw_number = entry.get("chapter", index + 1)
                try:
                    number = int(raw_number)
                except (TypeError, ValueError):
                    number = index + 1
                title = str(entry.get("title", "") or "").strip()
                summary = str(entry.get("summary", "") or "").strip()
                if wanted <= 0:
                    rows.append(f"第{number}章 {title}：{summary}".strip())
                elif number == wanted:
                    return "\n".join(part for part in (title, summary) if part) or "无"
            return "\n".join(rows) or "无"
        except Exception as e:  # noqa: BLE001 - 工具失败不得把主流程带崩
            self.log(f"[工具] 获取大纲失败: {e}")
            return "无"

    def _tool_detect_scenes(self, content: str = "", chapter_num: int = 0) -> List[Dict]:
        """工具入口：名场面检测（复用 `SceneDetector.detect`，只读、不写时间线）。

        旧实现只是把正文前 50 字当成一条 `scene` 事件写进时间线 —— 既不检测，
        又往时间线里制造垃圾事件。真正的检测器是 `SceneDetector.detect`（与
        插画面板的自动检测同一实现）。
        """
        text = str(content or "")
        if not text.strip():
            return []
        try:
            from .scene_detector import SceneDetector

            results: List[Dict] = []
            for scene in SceneDetector.detect(text):
                results.append(
                    {
                        "chapter": chapter_num,
                        "type": scene.get("type", ""),
                        "keyword": scene.get("keyword", ""),
                        "text": scene.get("text", ""),
                    }
                )
            return results
        except Exception as e:  # noqa: BLE001 - 检测失败按未检出处理
            self.log(f"[名场面检测] 失败: {e}")
            return []

    def _tool_generate_summary(self, chapter_num: Any = 0, content: str = "") -> str:
        """工具入口：生成章节摘要（有正文时真的调模型生成并保存；无正文时读已存摘要）。

        旧实现只读 `get_chapter_summary` —— 名"生成"实"读取"。现在：
        - 给了 `content`：按定稿同一口径生成摘要（失败退回正文截断），章号 > 0 时保存；
        - 没给 `content`：返回已保存的摘要（没有则「无」），兼容只读用法。
        """
        text = str(content or "").strip()
        try:
            number = int(chapter_num or 0)
        except (TypeError, ValueError):
            number = 0
        if not text:
            try:
                return self.memory.get_chapter_summary(number) or "无"
            except Exception as e:  # noqa: BLE001
                self.log(f"[工具] 读取摘要失败: {e}")
                return "无"
        summary = text[:200]
        try:
            result = self.ai.chat(
                [{"role": "user", "content": f"请生成摘要（100-200字）：\n{text[:2000]}"}],
                system="你是故事摘要助手。只输出摘要正文，不要输出思考过程、不要解释、不要自我校对。",
                max_tokens=2000,
                thinking_enabled=False,
            )
            if result and not _looks_like_chain_of_thought(result):
                summary = result
            else:
                self.log("[工具] 摘要返回异常，改用正文截断")
        except Exception as e:  # noqa: BLE001
            self.log(f"[工具] 生成摘要失败（改用正文截断）: {e}")
        if number > 0:
            try:
                self.memory.save_chapter_summary(number, summary)
            except Exception as e:  # noqa: BLE001
                self.log(f"[工具] 保存摘要失败: {e}")
        return summary

    def _call_anti_slop_check(self, content: str) -> list:
        """去AI味检查：**只返回可扣分的命中**（soft 项只记日志）。

        🔴 修复（2026-11-18）：原来把所有命中都返回，调用方按"每条扣 2 分"处理。
        而 `ANTI_SLOP_RULES["forbidden_transitions"]` 含 "但是/不过/然而" ——
        一篇 3000 字小说出现十几次完全正常，每类最多取 3 条 ⇒ 最多扣 24 分，
        足够把 82 分的合格章节压到不达标，从而触发无休止的修订循环。

        依据技能库实测：句首连接词只在「**相邻段落连续**这样开头」时才算问题，
        不是"出现即问题"。所以这里按 `classify_slop_issue()` 分级：
        soft（常见转折词）不参与扣分，hard（套话开头/结尾、总结类套话、
        形容词堆砌、插件禁用词）照旧扣分。
        """
        try:
            from .writing_skills import writing_skill_manager

            issues = writing_skill_manager.anti_slop.check_text(content)

            collected = []
            for issue_type, issue_list in issues.items():
                if issue_list and issue_type != "suggestions":
                    collected.extend(issue_list[:3])  # 每类最多3个

            from .writing_skills import split_slop_issues

            hard, soft = split_slop_issues(collected)
            if soft:
                self.log(f"[写作技能] {len(soft)} 处常见转折词仅提示，不扣分（与技能库口径一致）")
            return hard
        except Exception as e:
            self.log(f"[写作技能] 去AI味检查失败: {e}")
            return []

    def _get_knowledge_graph_context(self, character: str = None) -> str:
        """从知识图谱获取上下文"""
        try:
            from .writing_skills import writing_skill_manager

            return writing_skill_manager.knowledge_graph.to_context_string(character)
        except Exception as e:
            self.log(f"[知识图谱] 获取上下文失败: {e}")
            return ""

    def _reset_conversation(self) -> None:
        """清空对话日志（每章协作开始时调用）。"""
        with self._log_lock:
            self._conversation_log = []

    def _record_conversation(self, agent: str, action: str, content: str):
        """记录智能体对话 - 使用标准AgentMessage协议"""
        # BUG-2修复: 角色名到枚举的正确映射
        _ROLE_MAP = {
            "PlotDesigner": "PLOT",
            "WorldBuilder": "WORLD",
            "Writer": "WRITER",
            "Reviewer": "REVIEWER",
            "Editor": "EDITOR",
        }
        role_name = _ROLE_MAP.get(agent, "SYSTEM")
        role = MessageRole[role_name]
        msg = AgentMessage(role, action, content)
        with self._log_lock:
            self._conversation_log.append(msg)

    def _build_context(
        self, chapter_num: int, extra_context: str = "", max_chars: int = None, writing_phase: str = "writing"
    ) -> str:
        """动态上下文工程 —— 实现见 `application.BuildContext`。

        上下文窗口取 `config.context_window`（默认 32000）；配置缺失时按 30000 算
        （保守值：窗口里还要装提示词与输出预算）。
        """
        config = getattr(self, "config", None)
        window = config.get("context_window", 32000) if config else 30000
        smart = True
        if config is not None:
            try:
                smart = bool(config.get("smart_context", True))
            except Exception:  # noqa: BLE001 - 配置形状异常按默认（开启）
                smart = True
        return BuildContext(self.memory, log=self.log, context_window=window, smart=smart).execute(
            chapter_num, extra_context, max_chars, writing_phase
        )

    @staticmethod
    def _compress_active_characters(chars: dict, active_names: list, budget: int) -> str:
        """角色摘要压缩 —— 实现见 `application.BuildContext`。"""
        return BuildContext._compress_active_characters(chars, active_names, budget)

    def _get_unresolved_plots(self) -> str:
        """未回收伏笔 —— 实现见 `application.BuildContext._get_unresolved_plots`。"""
        return BuildContext(self.memory, log=self.log)._get_unresolved_plots()

    # ===== 压缩方法 =====

    def _compress_settings(self, settings: dict, budget: int) -> str:
        priority_keys = ["world", "rules", "factions", "technology", "history", "geography", "culture"]
        result = []
        used = 0
        for key in priority_keys:
            if key in settings and used < budget:
                val = str(settings[key])[: budget - used - len(key) - 3]
                result.append(f"{key}: {val}")
                used += len(val) + len(key) + 2
        return "\n".join(result)

    @staticmethod
    def _format_character_line(name: str, info: dict, category: str, *, compact: bool) -> str:
        """渲染一行角色摘要 —— 实现见 `application.BuildContext`。"""
        return BuildContext._format_character_line(name, info, category, compact=compact)

    def _compress_characters(self, chars: dict, budget: int) -> str:
        core = ["name", "personality", "motivation"]
        result = []
        used = 0
        for name, info in list(chars.items())[:8]:
            if used >= budget:
                break
            if isinstance(info, dict):
                extra = "; ".join(f"{f}:{str(info.get(f, ''))[:50]}" for f in core if f in info)
                line = f"- {name}: {extra}"[: budget - used]
            else:
                line = f"- {name}: {str(info)[:100]}"[: budget - used]
            result.append(line)
            used += len(line) + 1
        return "\n".join(result)

    @staticmethod
    def _compress_text(text: str, budget: int, keep_tail: bool = True) -> str:
        """压缩到预算内 —— 实现见 `application.BuildContext._compress_text`。"""
        return BuildContext._compress_text(text, budget, keep_tail)

    def _compress_recent_chapters(self, recent_text: str, budget: int, chapter_num: int) -> str:
        chapters = recent_text.split("\n\n")
        if len(chapters) <= 1:
            return self._compress_text(recent_text, budget, True)
        result = []
        used = 0
        latest = chapters[-1] if chapters else ""
        lb = min(int(budget * 0.4), len(latest))
        if latest:
            result.append(latest[:lb])
            used += lb
        for ch in reversed(chapters[:-1]):
            # 数学上不可达：`used` 的初值是 `0.4 * budget`，之后每轮只加上
            # `0.3 * (budget - used)`，即 `used_n = budget - 0.7^n * (budget - used_0)`，
            # 对任何正的 budget 都严格小于 budget（只收敛、不超过）。
            # 保留是为了预算口径将来变化时仍有一道硬闸。
            if used >= budget:  # pragma: no cover - 0.7^n 收敛，永不达上界
                break
            cb = min(int((budget - used) * 0.3), len(ch))
            if cb > 50:
                result.insert(0, self._compress_text(ch, cb, True))
                used += cb
        return "\n\n".join(result)

    # ===== 多智能体协作核心 =====

    def generate_with_collaboration(
        self, chapter_num: int, chapter_title: str, chapter_outline: str, word_count: int = 3000, prev_context: str = ""
    ) -> str:
        """5Agent 协作生成章节 —— 编排实现见 `application.GenerateWithCollaboration`。

        这里只负责把**当前实例的协作者**打包进去、并收回本轮评分
        （`last_chapter_quality` 供 `finalize_chapter` 当学习信号）。
        W6：同时收回综合分与「待人工确认」标记，供 UI/定稿侧感知门禁结果。
        W9：新的一章 = 新的工具轮次预算，先把治理器的计数归零。
        """
        self._tool_guard().reset()
        runner = GenerateWithCollaboration(self._collaboration_deps())
        content = runner.execute(chapter_num, chapter_title, chapter_outline, word_count, prev_context)
        self.last_chapter_quality = runner.last_quality
        self.last_chapter_fitness = runner.last_fitness
        self.needs_human_review = runner.needs_human_review
        return content

    def _emit_chapter_timing(self, chapter_num: int, timer: "PhaseTimer", review: Any, content: str) -> None:
        """段级耗时落盘 —— 实现见 `application.collaboration.emit_chapter_timing`。"""
        emit_chapter_timing(chapter_num, timer, review, content, self.QUALITY_THRESHOLD)

    def _collaboration_deps(self) -> CollaborationDeps:
        """把当前实例的协作者打包给编排用例。

        ❗ **每次调用时现取**（与 `_stage_deps` 同理）：测试会替换
        `agent.ai` / `agent.memory` / 各阶段方法，缓存会让替换静默失效。

        W6：`review_mode` / `review_fitness_threshold` / `review_max_rounds` /
        `prose_lint_block` 全部从配置现读（`config=None` 时走类默认值，测试改
        `agent.MAX_REVISION_ROUNDS` 仍然生效）。
        """
        # `__new__` 构造的测试实例没有 config 属性（正常构造必设），按"未配置"处理
        config = getattr(self, "config", None)
        configured_rounds = review_max_rounds(config)
        max_rounds = configured_rounds if configured_rounds is not None else self.MAX_REVISION_ROUNDS
        return CollaborationDeps(
            log=self.log,
            record_conversation=self._record_conversation,
            reset_conversation=self._reset_conversation,
            analyze_plot=self._plot_designer_analyze,
            build_context=self._build_context,
            world_builder=self._world_builder_build,
            writer_generate=self._writer_generate,
            writer_revise=self._writer_revise,
            reviewer_evaluate=self._reviewer_evaluate,
            call_anti_slop_check=self._call_anti_slop_check,
            # W9：协作编排的工具调用走受治理入口（轮次预算 + 能力放行 + JSON 校验重试）
            call_tool=self.call_tool,
            emit_timing=self._emit_chapter_timing,
            revision_memory=self._revision_memory,
            log_lock=self._log_lock,
            quality_threshold=self.QUALITY_THRESHOLD,
            max_rounds=max_rounds,
            review_mode=review_mode(config),
            fitness_threshold=review_fitness_threshold(config),
            prose_lint_block=lint_block_enabled(config),
        )

    def _stage_deps(self) -> StageDeps:
        """把当前实例的依赖打包给阶段用例。

        ❗ **每次调用时现取**，不在 `__init__` 里缓存：测试会替换 `agent.ai` /
        `agent.memory` / `agent._build_context`，缓存会让那些替换静默失效。
        W3：`config` 一并交给阶段用例 —— 文风体检的开关/题材阈值在审校阶段读它。
        """
        config = getattr(self, "config", None)
        model_name = ""
        if config is not None:
            raw = getattr(config, "model", "")
            model_name = raw if isinstance(raw, str) else ""
        return StageDeps(
            ai=self.ai,
            memory=self.memory,
            log=self.log,
            build_context=self._build_context,
            writing_style=self._get_writing_style_prompt,
            long_chapter=self._generate_long_chapter,
            model_name=model_name,
            config=config,
            # W9 补口：把工具表与受治理调用入口交给 Writer 阶段（`available_tools()` 的消费方）
            available_tools=self.available_tools,
            call_tool=self.call_tool,
        )

    def _plot_designer_analyze(self, chapter_num: int, title: str, outline: str) -> Dict:
        """PlotDesigner: 分析情节类型、节奏、伏笔 —— 实现见 `application.AnalyzePlot`。"""
        return AnalyzePlot(self._stage_deps()).execute(chapter_num, title, outline)

    def _world_builder_build(self, chapter_num: int, plot_analysis: Dict) -> str:
        """WorldBuilder: 构建场景和世界观上下文 —— 实现见 `application.BuildWorldScene`。"""
        return BuildWorldScene(self._stage_deps()).execute(chapter_num, plot_analysis)

    def _writer_generate(
        self,
        chapter_num: int,
        chapter_title: str,
        chapter_outline: str,
        word_count: int,
        context: str = None,
        prev_ending: str = "",
    ) -> str:
        """Writer智能体：生成章节内容 —— 实现见 `application.GenerateDraft`。"""
        return GenerateDraft(self._stage_deps()).execute(
            chapter_num, chapter_title, chapter_outline, word_count, context, prev_ending
        )

    def _reviewer_evaluate(self, chapter_num: int, content: str, previous_feedback: str = "") -> dict:
        """Reviewer智能体：审校章节 —— 实现见 `application.EvaluateReview`。"""
        return EvaluateReview(self._stage_deps()).execute(chapter_num, content, previous_feedback)

    def _writer_revise(
        self,
        chapter_num: int,
        original: str,
        review: dict,
        chapter_outline: str,
        context: str = None,
        prev_ending: str = "",
    ) -> str:
        """Writer智能体：根据审校意见修订 —— 实现见 `application.ReviseDraft`。"""
        return ReviseDraft(self._stage_deps()).execute(
            chapter_num, original, review, chapter_outline, context, prev_ending
        )

    # ===== 传统方法（兼容旧接口）=====

    @task_tracker("chapter", chapter_param="chapter_num")
    def generate_chapter(
        self, chapter_num: int, chapter_title: str, chapter_outline: str, word_count: int = 3000, prev_context: str = ""
    ) -> str:
        """生成章节 - 带重复检测与修复"""
        max_retries = 3
        content = self.generate_with_collaboration(
            chapter_num, chapter_title, chapter_outline, word_count, prev_context
        )

        if not content:
            self.log(f"第{chapter_num}章生成失败，返回空内容")
            return f"# 第{chapter_num}章 {chapter_title}\n\n（内容生成失败，请重试）"

        for retry in range(max_retries):
            has_rep, actual_words = self._has_excessive_repetition(content, word_count)
            if not has_rep:
                self.log(f"第{chapter_num}章质量检测通过 ({actual_words}字)")
                return content

            self.log(
                f"[重试{retry + 1}/{max_retries}] 第{chapter_num}章重复问题: 当前{actual_words}字→目标{word_count}字"
            )

            # 重试前等待，避免API过载
            if retry > 0:
                time.sleep(retry * 3)  # 3s, 6s

            strict_system = f"""你是专业小说作家。请根据大纲创作第{chapter_num}章。
【核心要求】
1. 目标字数{word_count}字，必须达标
2. 绝不允许重复内容。每500字推进一次剧情
3. 用{max(word_count // 2000, 1)}个不同的场景段落来写
4. 每个场景换地点、换人物、换冲突
5. 禁止Markdown格式（禁止**加粗**、*斜体*等标记），纯文本输出

第{chapter_num}章大纲: {chapter_outline}

直接输出小说正文，不要解释。"""

            # 限制max_tokens避免超时(中文字约1.5token/字)
            retry_tokens = min(word_count * 2, 16384)
            try:
                new_content = self.ai.chat(
                    [{"role": "user", "content": f"创作第{chapter_num}章：{chapter_title}，{word_count}字"}],
                    system=strict_system,
                    max_tokens=retry_tokens,
                    # 正文：不思考、不兜底 —— 这份稿会**覆盖**已有内容，
                    # 一旦写进工作笔记，等于把好稿毁掉
                    thinking_enabled=False,
                    allow_reasoning_fallback=False,
                )
            except Exception as e:
                self.log(f"第{chapter_num}章重试{retry + 1}失败: {e}")
                new_content = None
                # 如果是最后一次重试失败，保留原内容
                if retry == max_retries - 1:
                    self.log(f"第{chapter_num}章重试耗尽，保留原内容")
                    break
            if new_content:
                content = new_content

        self.log(f"第{chapter_num}章生成完成 ({len(content) if content else 0}字)")
        return content or f"# 第{chapter_num}章 {chapter_title}\n\n（内容生成失败，请重试）"

    #: 统计字数时需要剔除的 Markdown 标记字符（它们不是"字"）。
    #: 与 `text_stats.count_words` 共用同一份集合（单一来源，避免两处漂移）。
    _WORD_COUNT_SKIP_CHARS = WORD_COUNT_SKIP_CHARS

    @classmethod
    def _count_words(cls, content: str) -> int:
        """统计正文的"字数"（D17 修复）。

        ❗ 原来这里用的是 `len(content)` —— 而 `content` 含 Markdown 标题、
        换行、空白。后果有两层，都很隐蔽：

        1. **字数被高估** ⇒ "字数严重不达标"的判据（`< target * 0.3`）**永不触发**
           ⇒ 生成质量闸门实际上是失效的；
        2. 更糟的是**上层的字数报告**也用同一个数 ⇒ 用户看到"本章 6000 字"，
           实际正文可能只有 4000 多。生成审计里 `字数: 10654` 那种数字就是这么来的。

        现在只统计**非空白、非 Markdown 标记**的字符 ——
        这与"中文字数"的直觉一致，也让闸门与界面报告用同一个可信数字。

        2026-12 收敛：实现已下沉到 `app.text_stats.count_words`（全仓唯一口径），
        本方法只保留类方法签名以兼容既有调用点/测试（`cls._count_words(...)`）。
        """
        return _count_words_unique(content)

    def _has_excessive_repetition(self, content: str, target_words: int) -> tuple:
        """检测是否存在过度重复，返回 (has_repetition, actual_word_count)"""
        paragraphs = [p.strip() for p in content.split("\n\n") if p.strip()]
        actual_words = self._count_words(content)

        # 🔴 规划文字直接判不合格。
        # 本次事故里，字数闸门把 4760 字「用户希望我…让我想想…」算进了字数，
        # 于是 8029/4000 "达标"、章节顺利通过 —— 闸门本身成了帮凶。
        # 字数统计没有任何办法分辨"这是正文还是内心独白"，只能在这里拦。
        if _looks_like_planning(content):
            self.log("[质量检测] ❌ 正文中检出创作规划文字（内心独白/提纲），判为不合格")
            return (True, actual_words)

        # 字数严重不达标
        if actual_words < target_words * 0.3:
            return (True, actual_words)

        if len(paragraphs) < 3:
            return (actual_words < target_words * 0.6, actual_words)

        # 检测相似段落 — BUG-3修复: 使用字符级4-gram匹配（中文无空格分词）
        def _char_ngrams(text, n=4):
            """提取字符级n-gram集合"""
            return set(text[i : i + n] for i in range(max(0, len(text) - n + 1)))

        similar_count = 0
        for i in range(len(paragraphs)):
            for j in range(i + 1, min(i + 5, len(paragraphs))):
                if len(paragraphs[i]) > 40 and len(paragraphs[j]) > 40:
                    ngrams_i = _char_ngrams(paragraphs[i][:100])
                    ngrams_j = _char_ngrams(paragraphs[j][:100])
                    if ngrams_i and ngrams_j:
                        overlap = len(ngrams_i & ngrams_j) / min(len(ngrams_i), len(ngrams_j))
                        if overlap > 0.5:
                            similar_count += 1

        # 短段落占比检查 - 中文网文短段落是正常的，阈值放高
        short_paras = sum(1 for p in paragraphs if len(p) < 30)
        short_ratio = short_paras / len(paragraphs)

        self.log(
            f"[质量检测] 相似段落对:{similar_count}, 短段落比:{short_ratio:.2f}, 字数:{actual_words}/{target_words}"
        )

        # 只有同时满足多个条件才判定为重复
        has_rep = (
            similar_count > 10
            or (actual_words < target_words * 0.4 and short_ratio > 0.5)
            or (similar_count > 3 and short_ratio > 0.7)
        )
        return (has_rep, actual_words)

    @task_tracker("review", chapter_param="chapter_num")
    def review_chapter(self, chapter_num: int, content: str) -> dict:
        """审校章节"""
        return self._reviewer_evaluate(chapter_num, content)

    def generate_settings(self, genre: str, title: str, concept: str) -> dict:
        """生成世界观 - 留有扩展空间"""
        self.log("[智能体] 正在生成世界观...")
        from .prompt_library import TEMPLATES

        system = TEMPLATES["settings"]
        prompt = f"小说类型：{genre}\n标题：{title}\n概念：{concept}\n\n请生成一个灵活、可扩展的世界观。"
        response = self.ai.chat(
            [{"role": "user", "content": prompt}], system=system, max_tokens=3000, thinking_enabled=False
        )
        settings = self._parse_json_response(response, {"raw": response})
        # ERR-2修复: 验证settings不为空或None
        # R21 修复：`parse_json_response` 在 **期望 dict 但 AI 返回顶层数组** 时会
        # 返回 list（它只在 `is_list=True` 时拒收 dict，反向不拒）。而下游
        # `memory.save_settings` → `_format_settings_md` 会执行 `settings.items()`
        # ⇒ `AttributeError: 'list' object has no attribute 'items'`（已实测复现）。
        # 这里显式要求 dict，非 dict 一律走降级分支，与"解析失败"同等处理。
        if not isinstance(settings, dict):
            self.log("[警告] 世界观返回的不是 JSON 对象，忽略")
            settings = {"raw": response, "world": {}, "rules": {}, "factions": {}}
        elif not settings:
            self.log("[警告] 世界观生成失败，使用空设定")
            settings = {"raw": response, "world": {}, "rules": {}, "factions": {}}
        self.memory.save_settings(settings)
        return settings

    @task_tracker("characters")
    def generate_characters(self, genre: str, title: str, count: int = None) -> dict:
        """生成角色 —— 实现见 `application.GenerateCharacters`（含三层回退与并集写回）。"""
        return GenerateCharacters(self.ai, self.memory, self.log).execute(genre, title, count)

    @task_tracker("outline")
    def generate_outline(
        self, genre: str, title: str, chapter_count: int, concept: str = "", total_chapters: int = None
    ) -> list:
        """生成大纲 - 智能分批+故事弧线

        策略:
        - 小量(<20章): 一次生成
        - 中量(20-100章): 按故事弧线分批(开端/发展/高潮/结局)
        - 大量(100+章): 生成全局弧线+分批详细大纲

        total_chapters: 小说真实总章数，用于计算故事阶段。默认=chapter_count
        """
        if total_chapters is None:
            total_chapters = chapter_count

        if chapter_count <= 20:
            return self._generate_outline_batch(genre, title, chapter_count, 1, concept)

        # 分批策略: 每批15章
        batch_size = 15
        all_outline = []
        total_batches = (chapter_count + batch_size - 1) // batch_size

        # 先规划故事弧线 (基于真实总章数)
        if total_chapters > 50:
            arc_plan = self._plan_story_arcs(genre, title, total_chapters, concept)
        else:
            arc_plan = ""

        for batch_idx in range(total_batches):
            start_ch = batch_idx * batch_size + 1
            batch_count = min(batch_size, chapter_count - start_ch + 1)

            # 构建上下文
            ctx = concept[:200] if concept else ""
            if all_outline:
                recent = all_outline[-3:]
                ctx = "前文概要:\n" + "\n".join(
                    f"第{r.get('chapter', '?')}章 {r.get('title', '?')}: {str(r.get('summary', ''))[:40]}"
                    for r in recent
                )

            # 弧线位置提示 — 基于真实总章数 total_chapters
            progress_pct = (start_ch - 1) / total_chapters * 100
            if total_chapters > 100 and start_ch <= total_chapters * 0.05:
                phase = f"【故事开端】建立世界观，引入主角和核心矛盾 (全书共{total_chapters}章，当前仅为开头)"
            elif progress_pct < 15:
                phase = "【故事开端】建立世界观，引入主角和核心矛盾"
            elif progress_pct < 40:
                phase = "【发展阶段】展开情节，深化冲突，发展角色关系"
            elif progress_pct < 70:
                phase = "【高潮推进】关键冲突升级，重大转折，角色成长"
            elif progress_pct < 90:
                phase = "【高潮巅峰】最终决战或最大冲突"
            else:
                phase = "【结局收束】收尾主线，交代结局，主题升华"

            if arc_plan:
                phase += f"\n全局弧线规划: {arc_plan[:200]}"

            self.log(
                f"[大纲] 第{start_ch}-{start_ch + batch_count - 1}章 ({batch_idx + 1}/{total_batches}) {phase[:20]}"
            )

            batch_outline = self._generate_outline_batch(
                genre,
                title,
                batch_count,
                start_ch,
                f"{ctx}\n创作阶段: {phase}\n剩余{chapter_count - start_ch + 1 - batch_count}章",
            )
            all_outline.extend(batch_outline)

        return all_outline

    def _plan_story_arcs(self, genre: str, title: str, chapter_count: int, concept: str) -> str:
        """为长篇规划故事弧线"""
        system = f"你是专业故事架构师。为{chapter_count}章长篇规划故事弧线。输出简洁文本。"
        prompt = f"类型:{genre} 标题:{title} 概念:{concept[:200]}\n为{chapter_count}章规划: 1.开端(前15%) 2.发展(15-70%) 3.高潮(70-90%) 4.结局(90-100%)。每段50字。"
        try:
            response = self.ai.chat(
                [{"role": "user", "content": prompt}], system=system, max_tokens=1500, thinking_enabled=False
            )
            return response or ""
        except Exception as e:
            self.log(f"[故事弧线规划] 失败: {e}")
            return ""

    def _generate_outline_batch(self, genre: str, title: str, count: int, start_num: int, concept: str = "") -> list:
        """生成一批大纲 - 确保每章都有实质性内容"""
        # 🔒 读取锁定的主角名
        protagonist = self.memory.get_meta("protagonist", "")
        protagonist_hint = ""
        if protagonist:
            protagonist_hint = f"\n【重要】本小说主角名为「{protagonist}」，所有章节大纲必须围绕「{protagonist}」展开！"

        from .prompt_library import build_outline_system

        system = build_outline_system(count=count, protagonist_hint=protagonist_hint)

        prompt = f"类型:{genre} 标题:{title} 从第{start_num}章起{count}章。{concept}"

        # 增加max_tokens: 每章约60 tokens，加上buffer
        response = self.ai.chat(
            [{"role": "user", "content": prompt}],
            system=system,
            max_tokens=max(count * 150, 4000),
            thinking_enabled=False,
        )
        outline = self._parse_json_response(response, [], is_list=True)

        if not outline or len(outline) < count:
            # 填充缺失的章节 — 使用"待规划"标记，让生成器动态填充
            existing = {o["chapter"] for o in outline if "chapter" in o} if outline else set()
            for i in range(count):
                ch_num = start_num + i
                if ch_num not in existing:
                    outline.append({"chapter": ch_num, "title": f"第{ch_num}章", "summary": "待规划"})

        # 确保有序
        outline.sort(key=lambda x: x.get("chapter", 0))
        return outline

    @task_tracker("outline")
    def generate_outline_continuation(
        self, genre: str, title: str, add_count: int, global_context: str, current_count: int
    ) -> list:
        """续写大纲 - 在已有章节基础上生成新章"""
        self.log(f"[智能体] 基于已有{current_count}章，续写{add_count}章大纲...")

        # 🔒 读取锁定的主角名
        protagonist = self.memory.get_meta("protagonist", "")
        protagonist_hint = ""
        if protagonist:
            protagonist_hint = f"\n【重要】本小说主角名为「{protagonist}」，所有章节必须围绕「{protagonist}」展开！"

        context = global_context[:1000] if global_context else ""
        from .prompt_library import build_outline_continuation_system

        system = build_outline_continuation_system(
            current_count=current_count,
            add_count=add_count,
            context=context,
            protagonist_hint=protagonist_hint,
        )
        prompt = f"小说类型：{genre}\n标题：{title}\n续写{add_count}章，从第{current_count + 1}章开始"
        response = self.ai.chat(
            [{"role": "user", "content": prompt}], system=system, max_tokens=4000, thinking_enabled=False
        )
        outline = self._parse_json_response(response, [], is_list=True)
        if not outline:
            outline = [
                {"chapter": current_count + i + 1, "title": f"第{current_count + i + 1}章", "summary": "待规划"}
                for i in range(add_count)
            ]
        return outline

    def _auto_summary_enabled(self) -> bool:
        """设置页「自动生成摘要」开关（`auto_summary`，默认开）。

        关闭时定稿跳过摘要/全局摘要的模型调用，按 `content[:200]` 的正文截断作为
        章节摘要落盘 —— 记忆链（chunk / 事件 / 关键词）不断，只是不再花调用生成。
        """
        config = getattr(self, "config", None)
        if config is None:
            return True
        try:
            return bool(config.get("auto_summary", True))
        except Exception:  # noqa: BLE001 - 配置形状异常按默认（开启）
            return True

    def finalize_chapter(self, chapter_num: int, content: str, quality: int | None = None):
        """定稿章节 + 更新记忆 + 角色属性变化"""
        summary = content[:200]  # 默认摘要

        if not self._auto_summary_enabled():
            self.log("[定稿] 自动摘要已关闭（auto_summary=False），摘要使用正文截断")
            self.memory.save_chapter_summary(chapter_num, summary)
        else:
            # 章节摘要（带异常保护）
            try:
                result = self.ai.chat(
                    [{"role": "user", "content": f"请生成摘要（100-200字）：\n{content[:2000]}"}],
                    system="你是故事摘要助手。只输出摘要正文，不要输出思考过程、不要解释、不要自我校对。",
                    # `max_tokens` 必须**显著高于** `reasoning.THINKING_MIN_TOKENS`(1000)：
                    # 原本写成 1000 恰好等于该阈值，而阈值判据是严格小于 ⇒ 思考没被禁用
                    # 但预算不够输出 ⇒ 兜底把推理原文当摘要返回（见 `_looks_like_chain_of_thought`
                    # 上方的实测事故记录）。
                    max_tokens=2000,
                    # 摘要不需要推理，显式关闭思考，从源头避免"预算被思考吃光"。
                    thinking_enabled=False,
                )
                if result and not _looks_like_chain_of_thought(result):
                    summary = result
                else:
                    # 返回疑似推理过程（或为空）⇒ 弃用，退回正文截断。
                    # 宁可摘要糙一点，也不能把推理过程落盘 —— 它会经 add_chunk
                    # 进入记忆库并回灌到后续章节。
                    self.log(f"[定稿] 摘要返回异常(len={len(result) if result else 0})，改用正文截断")
                self.memory.save_chapter_summary(chapter_num, summary)
            except Exception as e:
                self.log(f"[定稿] 摘要生成失败: {e}")
                self.memory.save_chapter_summary(chapter_num, summary)

            # 全局摘要（带异常保护）
            try:
                old = self.memory.get_global_summary()
                new = self.ai.chat(
                    [{"role": "user", "content": f"更新全局摘要：\n旧：{old}\n新章节：{summary}"}],
                    system="你是故事摘要助手。只输出摘要正文，不要输出思考过程。",
                    # 同章节摘要：给足预算 + 关思考 + 校验返回
                    max_tokens=2000,
                    thinking_enabled=False,
                )
                if new and not _looks_like_chain_of_thought(new):
                    self.memory.save_global_summary(new)
                elif new:
                    # 保留旧摘要比写入推理过程安全 —— 全局摘要会被注入每一章的上下文
                    self.log(f"[定稿] 全局摘要返回疑似推理(len={len(new)})，保留旧值")
            except Exception as e:
                self.log(f"[定稿] 全局摘要更新失败: {e}")

        # 关键词索引（带异常保护）
        try:
            kw = self.ai.chat(
                [{"role": "user", "content": f"提取10个关键词，逗号分隔：\n{content[:1000]}"}],
                system="提取关键词。只输出关键词本身，用逗号分隔。",
                # 关键词同样会被原样落盘进索引，同享三道防线
                max_tokens=2000,
                thinking_enabled=False,
            )
            if kw and _looks_like_chain_of_thought(kw):
                self.log("[定稿] 关键词返回疑似推理，跳过索引更新")
                keywords = []
            else:
                keywords = [k.strip() for k in (kw or "").split(",") if k.strip()]
                self.memory.update_index(chapter_num, keywords)
        except Exception as e:
            self.log(f"[定稿] 关键词提取失败: {e}")
            keywords = []

        # 添加记忆块
        try:
            # 类型标为 `summary`：这里存的**就是章节摘要**。旧代码写 `"plot"`（情节），
            # 与内容不符 —— 实测日志里出现过 `type:"plot"` 但 content 是摘要（且当时
            # 还是思维链原文）的条目，类型错标会让后续按类型检索时语义失真。
            # 全仓对 `"plot"` 的引用仅此一处，无检索方依赖该字符串，改名安全。
            self.memory.add_chunk("summary", summary, importance=8, tags=keywords[:5] if keywords else [])
            self.memory.add_event(chapter_num, summary, "story")
        except Exception as e:
            self.log(f"[定稿] 记忆块添加失败: {e}")

        # 角色属性变化检测
        try:
            self._update_character_progression(chapter_num, content, summary)
        except Exception as e:
            self.log(f"[定稿] 角色变化检测失败: {e}")

        # 写作技能学习（从成功章节中学习）
        try:
            from .writing_skills import writing_skill_manager

            # 提取角色名
            chars = list(self.memory.get_characters().keys())[:10]
            # ❗ 不能写成 `str(self.memory.novel_dir) if self.memory else None`：
            # `novel_dir` 为 None 时 `str(None)` 得到**真值字符串 `"None"`**，
            # 而 `writing_skills` 的判据是 `if novel_dir:` ⇒ 会在**当前工作目录**下
            # 真的建出 `None/writing_skills/` 两个文件（实测已复现）。
            # 判据必须落在"值"上，而不是"对象是否存在"。
            _nd = getattr(self.memory, "novel_dir", None)
            novel_dir = str(_nd) if _nd else None
            # P-04 修复：`success` 不再硬编码 True。
            # 评分来源优先级：显式入参 → `self.last_chapter_quality`（生成流程写入）
            # → None（未知）。None 时按成功处理，**保持旧行为不变**；
            # 只有拿到真实评分时才按 QUALITY_THRESHOLD 判定，
            # 让"质量不达标的章节"不再污染学习库。
            # 详情见 docs/AGENT_OPTIMIZATION_PLAN.md 的 P-04。
            effective_quality = quality if quality is not None else self.last_chapter_quality
            success = True if effective_quality is None else (effective_quality >= self.QUALITY_THRESHOLD)
            writing_skill_manager.learn_from_chapter(
                content, chapter_num, chars, success=success, novel_dir=novel_dir, quality=effective_quality
            )
            # 更新知识图谱
            for char_name in chars:
                if char_name not in writing_skill_manager.knowledge_graph.entities:
                    writing_skill_manager.knowledge_graph.add_entity(char_name, "character")
            score_note = (
                "" if effective_quality is None else f"（评分{effective_quality}{'' if success else '·未达标'}）"
            )
            self.log(f"[写作技能] 已学习第{chapter_num}章模式{score_note}")
        except Exception as e:
            self.log(f"[写作技能] 学习失败: {e}")

        self.log(f"[智能体] 第{chapter_num}章定稿完成")

    def _update_character_progression(self, chapter_num: int, content: str, summary: str):
        """检测角色成长并写回 —— 实现见 `application.UpdateCharacterProgression`。"""
        return UpdateCharacterProgression(self.ai, self.memory, self.log).execute(chapter_num, content, summary)

    # ===== 风格模仿 =====

    def analyze_style(self, text: str, author_name: str = "未知作者") -> dict:
        """分析一段文字的写作风格"""
        self.log(f"[智能体] 正在分析 {author_name} 的写作风格...")

        system = """你是专业的文学风格分析师。分析给定文本的写作风格，输出JSON格式。
分析维度：
1. 句式特点（长短句比例、句式结构）
2. 用词习惯（词汇偏好、用语特点）
3. 叙事视角（第一/第三人称、视角切换）
4. 描写手法（环境描写、人物描写、心理描写的特点）
5. 对话风格（对话比例、对话方式）
6. 节奏感（快慢节奏、紧张舒缓）
7. 情感基调（整体情感氛围）
8. 独特特征（该作者最具辨识度的写作特点）
9. 模仿要点（模仿该风格需要注意的关键点）

输出格式：
{
  "author": "作者名",
  "sentence_style": "句式特点",
  "word_choice": "用词习惯",
  "narrative_perspective": "叙事视角",
  "description_technique": "描写手法",
  "dialogue_style": "对话风格",
  "rhythm": "节奏感",
  "emotional_tone": "情感基调",
  "unique_features": "独特特征",
  "imitation_tips": "模仿要点"
}"""

        prompt = f"请分析以下文本的写作风格（作者：{author_name}）：\n\n{text[:3000]}"

        result = self.ai.chat(
            [{"role": "user", "content": prompt}], system=system, max_tokens=2000, thinking_enabled=False
        )
        style = self._parse_json_response(result, {"author": author_name, "raw": result})
        # R21 修复：同 `_world_builder` —— 期望 dict 但拿到 list 时必须降级，
        # 否则这个 list 会被当成"风格配置"返回并参与后续拼装（下游多处按 dict 取值）。
        if not isinstance(style, dict):
            self.log("[警告] 风格分析返回的不是 JSON 对象，改用降级结果")
            style = {"author": author_name, "raw": result}

        self.log(f"[智能体] {author_name} 风格分析完成")
        return style

    def generate_with_style(self, prompt: str, style: dict, word_count: int = 3000) -> str:
        """使用指定风格生成文本"""
        style_desc = json.dumps(style, ensure_ascii=False, indent=2) if isinstance(style, dict) else str(style)

        system = f"""你是专业小说作家。请严格按照以下写作风格创作：

风格特征：
{style_desc}

创作要求：
1. 严格遵循上述风格特征
2. 保持句式、用词、叙事方式与原风格一致
3. 内容要自然流畅，不要刻意模仿痕迹
4. 直接输出创作内容，不要添加解释"""

        response = self.ai.chat(
            [{"role": "user", "content": prompt}],
            system=system,
            max_tokens=word_count * 2,
            thinking_enabled=False,
            allow_reasoning_fallback=False,
        )
        return response or ""

    def blend_styles(self, styles: List[dict], prompt: str, word_count: int = 3000) -> str:
        """融合多个作者的风格生成文本"""
        styles_desc = ""
        for i, style in enumerate(styles):
            author = style.get("author", f"风格{i + 1}")
            styles_desc += f"\n--- {author} ---\n"
            styles_desc += f"句式: {style.get('sentence_style', '')}\n"
            styles_desc += f"用词: {style.get('word_choice', '')}\n"
            styles_desc += f"描写: {style.get('description_technique', '')}\n"
            styles_desc += f"独特特征: {style.get('unique_features', '')}\n"

        system = f"""你是专业小说作家。请融合以下多位作者的写作风格进行创作：

{styles_desc}

融合要求：
1. 吸收每位作者的独特优点
2. 创造出自然融合的新风格
3. 不要生硬拼凑，要有机融合
4. 直接输出创作内容，不要添加解释"""

        response = self.ai.chat(
            [{"role": "user", "content": prompt}],
            system=system,
            max_tokens=word_count * 2,
            thinking_enabled=False,
            allow_reasoning_fallback=False,
        )
        return response or ""

    # ===== 工具方法 =====
    #
    # v3 A1/A2（去重）：这两个方法原先各自带一份**独立实现**
    # （`_extract_characters_from_raw` 约 80 行手写扫描、`_parse_json_response`
    #  约 60 行 Strategy 1~5），与 `app/parsing.py` 的同名纯函数重复且已**漂移**：
    # 本地版本会把键名为 `raw` 的**真角色**静默丢弃，而 parsing 版早已修掉该缺陷。
    #
    # 现在实现单一来源于 `app/parsing.py`，这里只保留薄委托。为什么保留方法名：
    # 库内 6 处调用点 + 6 个测试文件都按此名调用 —— **测试也是调用方**，
    # 直接删除会让 tests/test_novel_agent_*.py 整体失败。

    @staticmethod
    def _extract_characters_from_raw(raw_text: str) -> dict:
        """从 AI 原始响应中提取角色字典。

        委托 `parsing.parse_characters_payload`（含字符串感知清洗、结构性修复、
        以及"外层被截断但内部角色对象完整"的逐个提取兜底）。
        """
        return parse_characters_payload(raw_text)

    @staticmethod
    def _parse_json_response(response: str, default: Any, is_list: bool = False) -> Any:
        """解析 AI 返回的 JSON（多层回退）。

        委托 `parsing.parse_json_response`；`is_list=True` 时只接受 list 结果，
        与旧实现的类型语义一致（调用方随后按序列遍历）。
        """
        return parse_json_response(response, default, is_list=is_list)

    def _generate_long_chapter(
        self, chapter_num, chapter_title, chapter_outline, word_count, context, prev_ending=""
    ) -> str:
        """分段生成长章节 —— 实现见 `application.GenerateLongChapter`。"""
        return GenerateLongChapter(
            self.ai,
            self.memory,
            self.log,
            available_tools=self.available_tools,
            call_tool=self.call_tool,
        ).execute(chapter_num, chapter_title, chapter_outline, word_count, context, prev_ending)

    @staticmethod
    def _looks_truncated(text: str) -> bool:
        """文本是否明显断在半句 —— 实现见 `domain.prose.looks_truncated`（纯规则）。"""
        return looks_truncated(text)
