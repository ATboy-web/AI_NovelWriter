"""
AI客户端模块 v3.0 - 生产级AI服务接口

特性：
- 自动重试与指数退避
- 模型降级/故障转移
- 请求限流
- 性能监控
- 流式输出支持
- 专业创作框架
- Token消耗统计
- 多模型深度思考模式 (DeepSeek/GLM/Qwen/Kimi)
"""

import hashlib
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional
from urllib.parse import urlparse

import httpx

from .config import AppConfig
from .prompt_library import TEMPLATES as _PROMPT_TEMPLATES
from .providers import (
    BALANCE_FALLBACK_PROVIDER,
    OLLAMA_PATHS,
    AuthStyle,
    BalanceCache,
    Capabilities,
    ChatRequest,
    LocalModel,
    OpenAICompatAdapter,
    ProviderAdapter,
    ProviderRegistry,
    ProviderSpec,
    UsageData,
    default_registry,
    has_builtin_probe,
    is_transient_error,
    parse_pull_progress,
    parse_tags,
    parse_version,
)
from .request_throttle import get_request_throttle
from .token_estimator import estimate_messages_tokens, estimate_tokens
from .usage_tracker import usage_tracker

#: `_parse_thinking_response` 用的解析器缓存（模块级：该方法会被
#: `AIClient.__new__(AIClient)` 方式的单测调用，实例属性此时并不存在）
_LABEL_ADAPTERS: Dict[str, OpenAICompatAdapter] = {}

#: 插件声明的 AI 服务在注册表里的 key 前缀（与内置 provider 不冲突）。
_PLUGIN_PROVIDER_PREFIX = "plugin:"


def _plugin_provider_key(plugin_name: str, provider_name: str, index: int) -> str:
    """把插件声明的 AI 服务名规范化为稳定、可配置的 provider key。

    配置里的 `api_provider` 是纯文本，能存任意字符串；但 key 必须**确定**
    （同一插件/同一服务每次加载得到同一个 key，用户保存的配置才仍然对得上），
    且不能与内置 provider（`deepseek` / `openai` ...）撞名。
    """

    def _slug(text: str, limit: int) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9]+", "_", str(text or "")).strip("_").lower()
        return cleaned[:limit]

    plugin_part = _slug(plugin_name, 16) or "p"
    provider_part = _slug(provider_name, 20) or "prov"
    digest = hashlib.sha1(f"{plugin_name}:{provider_name}:{index}".encode("utf-8")).hexdigest()[:6]
    return f"{_PLUGIN_PROVIDER_PREFIX}{plugin_part}_{provider_part}_{digest}"


# AI诊断日志
try:
    from .diagnostic_logger import get_logger

    _diag_logger = get_logger()
except Exception:
    _diag_logger = None


@dataclass
class TokenStats:
    """Token消耗统计"""

    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_tokens: int = 0
    request_count: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record(self, prompt_tokens: int, completion_tokens: int):
        with self._lock:
            self.total_prompt_tokens += prompt_tokens
            self.total_completion_tokens += completion_tokens
            self.total_tokens += prompt_tokens + completion_tokens
            self.request_count += 1

    def get_summary(self) -> Dict:
        with self._lock:
            return {
                "total_tokens": self.total_tokens,
                "prompt_tokens": self.total_prompt_tokens,
                "completion_tokens": self.total_completion_tokens,
                "request_count": self.request_count,
            }

    def get_display(self) -> str:
        """返回用户友好的显示文本"""
        with self._lock:
            if self.total_tokens >= 1000000:
                return f"{self.total_tokens / 1000000:.1f}M tokens ({self.request_count}次调用)"
            elif self.total_tokens >= 1000:
                return f"{self.total_tokens / 1000:.1f}K tokens ({self.request_count}次调用)"
            else:
                return f"{self.total_tokens} tokens ({self.request_count}次调用)"


# 全局Token统计实例
token_stats = TokenStats()


def _is_transient_error(exc: BaseException) -> bool:
    """判断异常是否属于「重试有意义」的瞬时故障。

    M1: 原 `retry_with_backoff` 装饰器**无差别重试一切异常**（包括 401 鉴权
    失败、400 参数错误），既放大配额消耗又拖长用户等待；且全仓生产代码零调用
    （仅单测引用），属于会误导后来者的死代码，故整体删除。

    P3（v3）：这个判据**本身也曾是死代码** —— 真实重试逻辑只看 `status == 429`，
    5xx 与网络错误从未重试过，与这里写好的判据直接矛盾。现在判据的唯一实现是
    `app/providers/base.is_transient_error`，并被 `AIClient._invoke_adapter`
    真正调用；本函数保留为转发，既消灭重复实现，也不破坏既有引用面。
    """
    return is_transient_error(exc)


class AIMetrics:
    """AI服务性能监控 - 聚焦延迟、成本、错误率。
    Token统计由全局 TokenStats 统一管理，避免数据重复。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self.total_requests = 0
        self.total_cost = 0.0
        self.errors = 0
        self.avg_latency = 0
        self._latency_samples = []

    def record(self, latency: float, cost: float = 0, error: bool = False):
        """记录请求指标（token由TokenStats统一管理）"""
        with self._lock:
            self.total_requests += 1
            self.total_cost += cost
            if error:
                self.errors += 1
            self._latency_samples.append(latency)
            if len(self._latency_samples) > 100:
                self._latency_samples = self._latency_samples[-100:]
            self.avg_latency = sum(self._latency_samples) / len(self._latency_samples)

    def get_summary(self) -> dict:
        with self._lock:
            # 合并 TokenStats 的 token 数据
            token_summary = token_stats.get_summary()
            return {
                "requests": self.total_requests,
                "tokens_total": token_summary["total_tokens"],
                "tokens_prompt": token_summary["prompt_tokens"],
                "tokens_completion": token_summary["completion_tokens"],
                "tokens_requests": token_summary["request_count"],
                "cost_usd": round(self.total_cost, 4),
                "errors": self.errors,
                "error_rate": round(self.errors / max(self.total_requests, 1), 4),
                "avg_latency": round(self.avg_latency, 2),
            }


class PromptManager:
    """提示词管理器（薄门面）：模板集中在 `app.prompt_library`。

    此前这里内联了约 260 行"前沿网文"模板却**全仓零生产引用**（功能审计 B 类），
    与真正生效的提示词长期漂移。现在 `NOVEL_PROMPTS` 直接映射集中库模板，
    `get_prompt()` 保留旧签名（支持 `[[name]]` 占位符替换）。
    """

    NOVEL_PROMPTS = {
        "writer": {"system": _PROMPT_TEMPLATES["writer"], "default_rules": "直接输出小说正文，不需要任何解释。"},
        "reviewer": {"system": _PROMPT_TEMPLATES["reviewer"]},
        "reviser": {"system": _PROMPT_TEMPLATES["reviser"]},
        "plot_designer": {"system": _PROMPT_TEMPLATES["plot_designer"]},
        "long_chapter": {"system": _PROMPT_TEMPLATES["long_chapter"]},
        "characters": {"system": _PROMPT_TEMPLATES["characters"]},
        "outline": {"system": _PROMPT_TEMPLATES["outline"]},
        "outline_continuation": {"system": _PROMPT_TEMPLATES["outline_continuation"]},
        "settings": {"system": _PROMPT_TEMPLATES["settings"]},
    }

    @classmethod
    def get_prompt(cls, name: str, **kwargs) -> str:
        """获取提示词（返回原模板或按 `[[name]]` 占位符渲染后的文本）；未知名字返回空串。"""
        template = cls.NOVEL_PROMPTS.get(name, {})
        system = template.get("system", "")
        if not system or not kwargs:
            return system
        from .prompt_library import render

        return render(system, **kwargs)


class AIClient:
    """统一AI客户端 v3.0 - 生产级接口（Provider 注册表 + 适配器）

    **对外契约不变**：`chat()` / `chat_stream()` 的签名、返回类型与异常语义与 v2
    完全一致 —— 全仓 53 个调用点无需改动，这是硬约束。

    变化全在内部（v3 §3.2 / §4）：

    | v2 | v3 |
    |---|---|
    | `_dispatch_chat` 的 8 路 elif | 查注册表 → 取该 provider 的 adapter |
    | 7 个 `_chat_*` 各自拼请求体 | `adapter.build_request()` |
    | 2 套 `_stream_*` 各自解析 SSE | `adapter.parse_stream_chunk()` |
    | 只有 2 条路径解析 usage | 每个 adapter 各自解析（含 ollama / claude / 流式） |
    | 重试只认 429 | `adapter.is_transient()` 真正生效（含 5xx 与网络错误） |

    **新增一家 OpenAI 兼容 API**：只改 `app/providers/registry.py` 一处。
    v2 时代要同时改 elif 链、`_chat_*`、UI 下拉、`API_PRESETS` 四个地方。
    """

    #: 旧版引用面：provider → 显示信息。**由注册表派生**，不再手工维护第二份。
    PROVIDERS = dict(default_registry().as_providers_dict())

    #: 模型降级链。v3 刷新（§9.10）：移除已退役世代，补上当前在售模型；
    #: 旧世代名**保留映射**，让老配置仍能降级到在售模型而不是直接失败。
    FALLBACK_CHAIN = {
        # --- OpenAI
        "gpt-4o": "gpt-4o-mini",
        "gpt-4-turbo": "gpt-4o-mini",
        "gpt-4.1": "gpt-4o-mini",
        "o4-mini": "gpt-4o-mini",
        # --- Anthropic（当前在售）
        "claude-opus-5": "claude-sonnet-5",
        "claude-sonnet-5": "claude-haiku-4-5",
        "claude-sonnet-4-6": "claude-haiku-4-5",
        "claude-haiku-4-5": None,
        # 已退役世代 → 给出迁移去向，而不是让它彻底失效
        "claude-sonnet-4-20250514": "claude-sonnet-5",
        "claude-3-5-sonnet-20241022": "claude-sonnet-5",
        "claude-3-5-haiku-20241022": "claude-haiku-4-5",
        # --- DeepSeek
        "deepseek-v4-pro": "deepseek-v4-flash",
        "deepseek-chat": "deepseek-v4-flash",  # 2026-07-24 已弃用
        "deepseek-reasoner": "deepseek-v4-pro",
        # --- 智谱 GLM
        "glm-5.3": "glm-5.3-flash",
        "glm-5.2": "glm-5.3-flash",
        "glm-5.1": "glm-5.3-flash",
        "glm-4.7": "glm-4.7-flash",
        "glm-4-plus": "glm-4-flash",
        "glm-4": "glm-4-flash",
        "glm-4-air": "glm-4-flash",
        # --- 通义千问
        "qwen3.7-max": "qwen3-max",
        "qwen3.6-max-preview": "qwen3-max",
        "qwen3-max": "qwen-plus",
        "qwq-plus": "qwen-plus",
        "qwen-plus": "qwen-turbo",
        "qwen-max": "qwen-plus",
        # --- Kimi
        "kimi-k3": "kimi-k2.6",
        "kimi-k2.7-code": "kimi-k2.6",
        "kimi-k2.6": "kimi-k2.5",
        # --- 小米 MiMo
        "mimo-v2.5-pro": "mimo-v2.5",
        "mimo-v2.5": None,
        # --- 七牛云：免费池全活动共享限流（free_campaign_global_limit）随时可能关门，
        # 失败时自动落到同平台的低价付费模型兜底，避免整条自动创作被一条 429 打断
        "qiniu/conatus-free": "deepseek/deepseek-v4.1-flash-1214",
    }

    #: 七牛免费模型全局限流（`free_campaign_global_limit`）专用的长退避序列（秒）。
    #: 全活动共享闸门通常要等数十秒才重开，通用 2/4/8s 基本是白等。
    FREE_LIMIT_BACKOFF = (15.0, 30.0, 60.0)

    #: 全局限流后主模型的冷却时长（秒）：降级成功后的这段时间里，
    #: 后续调用直接走备用模型，不再每次都先白等一轮 15/30/60s 退避。
    MODEL_COOLDOWN_SECONDS = 300.0

    def __init__(self, config: AppConfig):
        self.config = config
        #: 本次实例的注册表：内置 provider 的隔离克隆 + 已启用插件声明的 AI 服务
        self.registry: ProviderRegistry = self._build_runtime_registry()
        self.client = None
        self.metrics = AIMetrics()
        #: 余额结果缓存（60s），避免频繁请求触发限流
        self._balance_cache = BalanceCache()
        #: 模型级全局限流冷却表：{模型名: 冷却截止的 monotonic 时间}。
        #: 免费模型触发 `free_campaign_global_limit` 并成功切到备用模型后写入，
        #: 冷却期内后续调用直接走备用模型，不再每次都先白等 105s 退避。
        self._model_cooldown: Dict[str, float] = {}
        self._init_client()

    @staticmethod
    def _build_runtime_registry() -> ProviderRegistry:
        """构造本实例用的 provider 注册表。

        为什么不往 `default_registry()` 里直接注册插件服务：那是进程级共享单例，
        设置页 / 多模态能力测试都对它做精确集合断言（`== expected`）——
        把「出厂能力」与「用户装的插件」混成一份事实，会让那些断言随用户
        装了什么插件而飘。这里从内置 spec 克隆一份独立实例再追加：
        插件能力在 `_init_client` / 能力查询 / 聊天请求上真实可用，
        同时 `AIClient.PROVIDERS` 与默认注册表保持"纯出厂"口径。

        只读 `loaded_plugin_manager()`（不触发懒建、不 mkdir 用户目录）。
        """
        base = default_registry()
        registry = ProviderRegistry(base.specs())
        try:
            from .plugin_system import loaded_plugin_manager

            manager = loaded_plugin_manager()
            if manager is None:
                return registry
            declared = manager.all_ai_providers()
        except Exception as exc:  # noqa: BLE001 - 插件不可用不该影响 AI 客户端构造
            logging.getLogger(__name__).debug(f"[ai_client] 读取插件 AI 服务失败：{exc}")
            return registry

        for index, item in enumerate(declared):
            if not isinstance(item, dict):
                continue
            try:
                base_url = str(item.get("base_url") or "").strip()
                name = str(item.get("name") or "").strip()
                if not base_url or not name:
                    continue
                models = item.get("models") or []
                if isinstance(models, str):
                    models = [models]
                model_list = tuple(str(m).strip() for m in models if str(m).strip())
                plugin_name = str(item.get("plugin") or "plugin")
                registry.register(
                    ProviderSpec(
                        key=_plugin_provider_key(plugin_name, name, index),
                        name=name,
                        base_url=base_url,
                        default_model=model_list[0] if model_list else "",
                        models=model_list,
                        auth=AuthStyle.BEARER,
                        base_url_includes_v1=base_url.rstrip("/").endswith("/v1"),
                        # 保守声明能力：只承诺 OpenAI 兼容的文本对话 + JSON 模式，
                        # 不替插件宣称看图/生图/本地模型（未经验证的能力位会被 UI 当成事实）。
                        supports=Capabilities(
                            thinking=False,
                            image_generation=False,
                            local=False,
                            balance=False,
                            json_mode=True,
                            vision=False,
                        ),
                        canonical_order=500 + index,
                        note=f"来自插件 {plugin_name}",
                    )
                )
            except Exception as exc:  # noqa: BLE001 - 单个坏条目跳过即可
                logging.getLogger(__name__).debug(f"[ai_client] 跳过插件 AI 服务条目：{exc}")
        return registry

    # ============================================================ 日志

    def _log(self, msg: str):
        """日志记录（静默模式，不影响主流程）"""
        try:
            from loguru import logger as _logger

            _logger.info(f"[AI] {msg}")
        except Exception as _silent_e:
            # ❗ 这里**不能**再引用 `logger`：函数内的 `from loguru import logger`
            # 会把它变成**局部名**，导入失败时 except 里用它必然抛
            # `UnboundLocalError` —— 把"日志写不出去"升级成"主流程异常"，
            # 而本方法的整个契约就是"不影响主流程"。（2026-11-28 补测时实测复现）
            logging.getLogger(__name__).debug(f"[ai_client] 捕获异常: {_silent_e}")

    # ============================================================ 配置读取

    # 说明：`self.config` 既可能是 AppConfig，也可能是普通 dict，单测里还可能是
    # MagicMock（对任何 key 都返回 ""）。因此所有非字符串配置一律经下面三个
    # 容错读取器，避免把 "" 塞进 float()/int() 而在构造阶段炸掉。

    @staticmethod
    def _as_bool(value, default: bool = False) -> bool:
        if isinstance(value, bool):
            return value
        if value is None or value == "":
            return bool(default)
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)

    def _cfg_float(self, key: str, default: float) -> float:
        try:
            value = self.config.get(key, default)
        except Exception:  # noqa: BLE001
            return float(default)
        if value is None or value == "":
            return float(default)
        try:
            return float(value)
        except (TypeError, ValueError):
            return float(default)

    def _cfg_int(self, key: str, default: int) -> int:
        return int(self._cfg_float(key, default))

    def _request_limits(self) -> tuple:
        """读取并发控制配置：`(最大并发数, 最小请求间隔秒)`。

        - `max_concurrency`：同时允许在飞的请求数；`0` = 不限制（默认 1 = 串行）
        - `request_interval`：相邻请求的最小间隔（秒）；`0` = 不间隔

        每次请求前现场读取，用户在设置里改完保存即生效（`AIClient` 重建前后都有效）。
        非法/缺失值回落到默认值，绝不因为配置脏了而让请求失败。
        """
        max_concurrency = max(0, self._cfg_int("max_concurrency", 1))
        min_interval = max(0.0, self._cfg_float("request_interval", 0.0))
        return max_concurrency, min_interval

    # ============================================================ S7 端点校验

    # S7: 允许使用明文 http 的本机地址（本地模型服务 ollama/llama.cpp 等）
    _LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0", "[::1]"})

    @classmethod
    def _validate_api_base(cls, url: str) -> str:
        """校验 AI 端点协议：除本机地址外必须使用 https。

        S7: `api_base` 完全来自用户配置且此前不做任何校验，若被写成
        `http://api.example.com`（手误 / 共享配置被篡改 / 第三方预设），
        API Key 会以明文 HTTP 发出。这里直接拒绝而不是静默降级，
        因为静默降级会让"密钥已泄露"这件事变得不可见。
        """
        if not url:
            return url
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"AI 端点协议非法: {url!r}（仅支持 http/https），请在设置中修正 api_base")
        host = (parsed.hostname or "").lower()
        if parsed.scheme == "http" and host not in cls._LOCAL_HOSTS:
            raise ValueError(
                f"拒绝向非本机地址 {host!r} 使用明文 HTTP 发送 API Key（{url!r}）；"
                "请改用 https://，或把 api_base 指向 localhost/127.0.0.1 上的本地模型服务"
            )
        return url

    # ============================================================ 端点解析

    def _adapter_for(self, spec: ProviderSpec) -> ProviderAdapter:
        """取 spec 对应的 adapter（注册表内已缓存实例）。"""
        return self.registry.adapter(spec.key)

    def _resolve_endpoint(self, configured: str, model: str, api_base: str):
        """决定「这次请求实际发给谁、发到哪个地址」。

        返回 `(detected_provider, spec, adapter, base_url)`。

        **修 P4**：`_detect_provider` 会按模型名把请求判给 glm/qwen/kimi 等，
        v2 里这些是「伪 provider」—— 有专属参数却没有默认 base_url，
        于是 `enable_thinking` 之类的参数被发到了**别家地址**。
        现在检测到哪家就用哪家的 base_url。

        规则：检测结果与用户配置一致时**尊重用户的 api_base**（代理/中转照常可用）；
        不一致时改用被检测 provider 的默认地址，并留下日志说明原因。
        """
        detected = self._detect_provider(configured, model)
        spec = self.registry.resolve(detected)
        adapter = self._adapter_for(spec)

        if detected == configured:
            base = api_base or spec.base_url
        else:
            base = spec.base_url
            self._log(
                f"模型 {model!r} 判定属于 provider={detected!r}（配置为 {configured!r}），"
                f"本次请求改发该 provider 的默认地址 {base!r}"
                "（避免把该家的专属参数发到别家）"
            )

        # S7: 端点必须校验 —— 校验的是**真正要用的地址**
        base = self._validate_api_base(base)
        return detected, spec, adapter, base

    @staticmethod
    def _merged_headers(adapter: ProviderAdapter, spec: ProviderSpec, api_key: str, prepared=None) -> dict:
        """请求头 = spec 默认头 + adapter 产出头 + 鉴权头。"""
        headers = dict(getattr(spec, "default_headers", {}) or {})
        if prepared is not None:
            headers.update(prepared.headers or {})
        headers.update(adapter.auth_headers(api_key))
        return headers

    # ============================================================ HTTP 客户端

    def _init_client(self):
        provider = self.config.get("api_provider", "ollama")
        api_key = self.config.get("api_key", "") or ""
        api_base = self.config.get("api_base", "") or ""

        spec = self.registry.resolve(provider)
        adapter = self._adapter_for(spec)

        base_url = api_base or spec.base_url

        # S7: 端点必须校验 —— 此前 api_base 完全取自配置、不校验 scheme，
        # 一旦被写成 http://（手误、共享配置被改、第三方预设），
        # `Authorization: Bearer <key>` 会以明文 HTTP 发出。
        base_url = self._validate_api_base(base_url)

        # 能力驱动：是否需要密钥由 spec.auth 声明（修 P4 里"按 provider 名硬编码"的做法）
        no_auth_needed = spec.auth == AuthStyle.NONE
        configured = bool(no_auth_needed or api_key)

        # #低：重建 client 前先关掉旧的 —— 旧实现直接覆盖 `self.client`，
        # 旧连接池既不归还也不关闭，配置多次变更（如切换密钥/地址）会持续泄漏 fd。
        old_client = getattr(self, "client", None)
        if old_client is not None and hasattr(old_client, "close"):
            try:
                old_client.close()
            except Exception as exc:  # noqa: BLE001 - 清理失败不影响重建
                self._log(f"[HTTP] 关闭旧客户端失败（忽略）：{exc}")

        if not configured:
            self.client = None
        else:
            headers = self._merged_headers(adapter, spec, api_key)
            headers.setdefault("Content-Type", "application/json")
            self.client = httpx.Client(
                base_url=base_url,
                headers=headers,
                timeout=self._httpx_timeout(spec),
            )

        # M9: 记录本次构建依据的配置指纹，供 refresh_if_needed 检测变更。
        # 注：单测断言 `client.client.headers` 里的 Authorization 必须随 api_key
        # 变化 —— 所以客户端级鉴权头必须保留（不能只走 per-request header）。
        self._client_fingerprint = (
            provider,
            api_key,
            api_base,
            self.config.get("model", ""),
            self._timeout_pair(spec),
        )

    def _timeout_for(self, spec: ProviderSpec) -> float:
        """读超时：用户配置优先，否则用 spec 声明值（修 P9）。

        v2 把 600.0 / 300.0 硬编码在 `_init_client` 里，用户无法调整；
        现在 timeout / connect_timeout 都是配置项。
        """
        return self._cfg_float("timeout", spec.timeout)

    def _connect_timeout_for(self, spec: ProviderSpec) -> float:
        """连接超时（修 P10）：与读超时分设。

        此前 connect 阶段也吃 600s 的读超时：目标域名解析不了或端口没人监听时，
        界面要卡到十分钟才报错。连接阶段单独用一个短超时才是对的。
        """
        return self._cfg_float("connect_timeout", spec.connect_timeout)

    def _timeout_pair(self, spec: ProviderSpec) -> tuple:
        return (self._timeout_for(spec), self._connect_timeout_for(spec))

    def _httpx_timeout(self, spec: ProviderSpec):
        """组装 httpx 的分阶段超时对象。"""
        read, connect = self._timeout_pair(spec)
        try:
            return httpx.Timeout(read, connect=connect)
        except (TypeError, ValueError):
            return read

    def refresh_if_needed(self) -> None:
        """M9: 运行中改完 API Key / 端点后立即生效，无需重启应用。

        此前 `_init_client` 只在 `__init__` 里调用一次，用户在设置里换了 Key
        之后 `self.client` 的默认请求头仍是旧 Key，表现为"改了没生效"。
        """
        provider = self.config.get("api_provider", "ollama")
        spec = self.registry.resolve(provider)
        fingerprint = (
            provider,
            self.config.get("api_key", "") or "",
            self.config.get("api_base", "") or "",
            self.config.get("model", ""),
            self._timeout_pair(spec),
        )
        if fingerprint != getattr(self, "_client_fingerprint", None):
            self._init_client()
            self._log("检测到 AI 配置变更，已重建 HTTP 客户端")

    def is_configured(self) -> bool:
        return self.client is not None

    def get_ollama_models(self) -> List[str]:
        """兼容旧接口：只返回模型名列表。

        实现委托给 `list_local_models()`（单一来源），这样名字列表与详细信息
        不会各解析一遍而漂移。
        """
        return [m.name for m in self.list_local_models()]

    # ------------------------------------------------------------ 本地模型（Ollama）

    def local_base_url(self, base_url: str = "") -> str:
        """本地模型服务的地址：显式入参 > 配置的 `api_base` > 服务商默认。"""
        if base_url:
            return base_url.rstrip("/")
        configured = str(self.config.get("api_base", "") or "").strip()
        if configured:
            return configured.rstrip("/")
        spec = self.registry.resolve("ollama")
        return (getattr(spec, "base_url", "") or "").rstrip("/")

    def list_local_models(self, base_url: str = "") -> List[LocalModel]:
        """列出本地已安装的模型（`GET /api/tags`）。

        界面用它填下拉框 —— 这样用户不必手打模型名（旧实现只有本方法的
        名字列表版本，而且**全仓零界面调用**）。
        连不上服务时返回空列表，由 `check_local_service()` 负责给出原因。
        """
        url = f"{self.local_base_url(base_url)}{OLLAMA_PATHS['tags']}"
        try:
            resp = self._http_get(url, {}, self._local_model_timeout())
        except Exception as exc:  # noqa: BLE001 - 探测失败要安静降级为空列表
            self._log(f"[本地模型] 拉取模型列表失败：{type(exc).__name__}: {exc}")
            return []
        if getattr(resp, "status_code", 0) != 200:
            return []
        try:
            return parse_tags(resp.json())
        except Exception as exc:  # noqa: BLE001
            self._log(f"[本地模型] 解析模型列表失败：{exc}")
            return []

    @staticmethod
    def _local_model_timeout() -> float:
        # 本地服务应当秒回；给 5s 是为了"服务没启动"时不要卡住界面
        return 5.0

    def check_local_service(self, base_url: str = "") -> tuple[bool, str]:
        """探测本地模型服务是否可用（`GET /api/version`）。

        返回 `(ok, message)`；`message` 直接可展示 ——
        设计原则同余额：**"连不上"与"没有这个功能"要能分辨**，
        否则用户无法判断是服务没启动还是功能坏了。
        """
        base = self.local_base_url(base_url)
        if not base:
            return False, "未配置本地服务地址"
        url = f"{base}{OLLAMA_PATHS['version']}"
        try:
            resp = self._http_get(url, {}, self._local_model_timeout())
        except Exception as exc:  # noqa: BLE001
            return False, f"连不上本地服务（{base}）：{type(exc).__name__}"
        if getattr(resp, "status_code", 0) != 200:
            return False, f"本地服务返回 HTTP {getattr(resp, 'status_code', 0)}"
        try:
            ver = parse_version(resp.json())
        except Exception:  # noqa: BLE001
            ver = ""
        count = len(self.list_local_models(base))
        return True, f"本地服务可用（Ollama {ver or '未知版本'}，已装 {count} 个模型）"

    def pull_local_model(
        self,
        name: str,
        base_url: str = "",
        on_progress: Callable[[dict], None] = None,
    ) -> tuple[bool, str]:
        """拉取（下载）一个本地模型（`POST /api/pull`，流式返回进度）。

        `on_progress` 每收到一行进度回调一次（形如
        `{"status": "downloading", "percent": 42.0, ...}`）。
        为什么要它：本地模型动辄数 GB，没有进度反馈时界面只能干等，
        用户会以为卡死 —— 与"流式输出"解决的是同一类体感问题。
        """
        base = self.local_base_url(base_url)
        if not base:
            return False, "未配置本地服务地址"
        if not name or not name.strip():
            return False, "未指定模型名"

        url = f"{base}{OLLAMA_PATHS['pull']}"
        last_status = ""
        try:
            with httpx.stream(
                "POST",
                url,
                json={"name": name.strip(), "stream": True},
                timeout=None,  # 拉取可能很久，不设总超时（由用户中断）
            ) as resp:
                if resp.status_code != 200:
                    return False, f"拉取失败：HTTP {resp.status_code}"
                for line in resp.iter_lines():
                    info = parse_pull_progress(line)
                    if not info:
                        continue
                    last_status = info.get("status", "") or last_status
                    if info.get("error"):
                        return False, f"拉取失败：{info['error']}"
                    if on_progress:
                        try:
                            on_progress(info)
                        except Exception as exc:  # noqa: BLE001 - 回调异常不该中断下载
                            self._log(f"[本地模型] 进度回调异常（忽略）：{exc}")
                    if info.get("done"):
                        return True, f"{name} 拉取完成"
        except Exception as exc:  # noqa: BLE001
            return False, f"拉取异常：{type(exc).__name__}: {exc}"
        return False, f"拉取未正常结束（最后状态：{last_status or '未知'}）"

    def capabilities(self, provider: str = "") -> dict:
        """当前（或指定）provider 的能力，供 UI 显隐控件。"""
        key = provider or self.config.get("api_provider", "ollama")
        return self.registry.resolve(key).supports.as_dict()

    def can_list_local_models(self, provider: str = "") -> bool:
        """当前服务商是否支持"列出本地已装模型"。

        判据用能力位 `local` 而不是 `provider == "ollama"` ——
        与 `Capabilities` 的文档一致："UI 据此显隐控件，不靠 if provider == ..."。
        以后接入 llama.cpp / vLLM 等本地服务，只要声明 `local=True` 就自动拿到这个按钮。
        """
        try:
            return bool(self.capabilities(provider).get("local"))
        except ValueError:
            return False

    def preview_url(self, provider: str = "", model: str = "") -> str:
        """预览本次请求实际会发到的 URL（设置页「请求 URL 预览」按钮）。

        这个功能存在的唯一目的就是消除 P2 那类「路径到底怎么拼」的困惑 ——
        与其写文档解释 `/v1` 要不要补，不如把最终结果直接显示出来。
        """
        provider = provider or self.config.get("api_provider", "ollama")
        model = model or self.config.get("model", "")
        api_base = self.config.get("api_base", "") or ""
        try:
            _detected, spec, _adapter, base = self._resolve_endpoint(provider, model, api_base)
        except ValueError as exc:
            return f"配置有误：{exc}"
        if not base:
            return "（未配置 API 地址）"
        return spec.resolved_url(base)

    def query_balance(self, provider: str = "", use_cache: bool = True):
        """查询余额（设置页「查询余额」按钮）。

        **诚实设计**：没有余额接口的 provider 返回 `supported=False` 的明确结果，
        由 UI 显示「该服务未提供余额接口」，而不是抛异常或显示空白 ——
        后者会让用户误以为功能坏了。
        """
        provider = provider or self.config.get("api_provider", "ollama")
        spec = self.registry.resolve(provider)
        api_key = self.config.get("api_key", "") or ""
        api_base = self.config.get("api_base", "") or ""
        base = api_base or spec.base_url
        override_url = self.config.get("balance_url", "") or ""

        # 回退：当前服务商**没有内置余额接口**且用户也没自定义地址时，
        # 改用 DeepSeek 官方接口（`DEEPSEEK_BALANCE_URL`）。
        #
        # 为什么这么设计：全仓只有 DeepSeek 有**已核实的公开**余额接口，
        # 其余（GLM/Qwen/OpenAI…）都没有 ⇒ 不回退的话，"查询余额"这个按钮
        # 在默认配置（ollama）和大多数服务商下都只会显示"未提供余额接口"，
        # 功能形同不存在。
        #
        # ⚠️ 两处必须讲清楚，否则会误导用户：
        #   1. 回退后查的是**DeepSeek 的账户余额**，不是当前服务商的 ⇒ 结果里带 note 说明；
        #   2. 凭据仍是当前 Profile 的 API Key。密钥在本仓是**按 Profile 存**的
        #      （不是按服务商），所以无法在这里判断"有没有 DeepSeek Key"；
        #      若不是 DeepSeek 的 Key，接口会返回 401，note 里已提前说明需要 DeepSeek Key。
        fallback_from = ""
        if not override_url and not has_builtin_probe(provider):
            fallback_spec = self.registry.resolve(BALANCE_FALLBACK_PROVIDER)
            if fallback_spec is not None and has_builtin_probe(BALANCE_FALLBACK_PROVIDER):
                fallback_from = provider
                provider = BALANCE_FALLBACK_PROVIDER
                spec = fallback_spec
                # 回退时必须用 DeepSeek 的地址，不能沿用当前服务商的 api_base
                base = fallback_spec.base_url

        adapter = self._adapter_for(spec)
        result = adapter.query_balance(
            self._http_get,
            api_key=api_key,
            base_url=base,
            override_url=override_url,
            override_paths={
                "total": self.config.get("balance_total_path", "") or "",
                "currency": self.config.get("balance_currency_path", "") or "",
            },
            cache=self._balance_cache if use_cache else None,
        )
        if fallback_from:
            result.note = (
                f"当前服务商（{fallback_from}）无内置余额接口，已回退查询 DeepSeek 官方接口；需 DeepSeek API Key"
            )
        return result

    @staticmethod
    def _http_get(url: str, headers: dict, timeout: float):
        """注入给余额适配器的 HTTP GET（独立出来便于单测替换）。"""
        return httpx.get(url, headers=headers, timeout=timeout)

    def probe_connection(
        self,
        provider: str = "",
        api_base: str = "",
        api_key: str | None = None,
        model: str = "",
        timeout: float = 30.0,
    ) -> dict:
        """用一次**最小请求**验证「端点 + 鉴权 + 模型名」是否真的可用。

        设置页「测试连接」按钮用它。设计要点：

        - 只发 1 个 token 的 ping，成本可忽略；
        - 参数全部可由调用方传入 —— 界面上刚改完还没保存的值也必须能被测试，
          否则用户只能"先保存再试，错了再改"，体验极差；
        - **返回结构化结果而不是抛异常**：失败原因（未填密钥 / DNS 失败 /
          401 / 404 / 响应格式不对）要能显示在同一行文字里，界面不该弹栈。

        `api_key` 的三种取值（#11：旧实现默认值是 `""`，而回退条件却是 `is None`，
        导致"不传密钥"时不回退已保存配置，一律报"未填写 API Key"）：

        - `None`（默认，未传）⇒ 用配置里已保存的密钥；
        - `""`（显式传空，如设置页清空输入框后点测试）⇒ 视作"未填写"，
          **不回退**已保存密钥（否则用户以为测的是新值，实际测的是旧值）；
        - 非空串 ⇒ 用传入的密钥。
        """
        provider = provider or self.config.get("api_provider", "ollama")
        model = model or self.config.get("model", "")
        api_key = (self.config.get("api_key", "") or "") if api_key is None else api_key

        spec = self.registry.resolve(provider)
        adapter = self._adapter_for(spec)

        try:
            base = self._validate_api_base(api_base or spec.base_url)
        except ValueError as exc:
            return {"ok": False, "url": api_base or spec.base_url, "reason": str(exc)}

        url = spec.resolved_url(base)
        if spec.auth != AuthStyle.NONE and not api_key:
            return {"ok": False, "url": url, "reason": "未填写 API Key"}

        request = ChatRequest(
            model=model or spec.default_model,
            messages=[{"role": "user", "content": "ping"}],
            system="",
            max_tokens=1,
            temperature=0.0,
            stream=False,
        )
        try:
            prepared = adapter.build_request(request)
            headers = self._merged_headers(adapter, spec, api_key, prepared)
        except Exception as exc:  # noqa: BLE001 - 需原样回报
            return {"ok": False, "url": url, "reason": f"请求构造失败：{exc}"}

        try:
            response = httpx.post(url, json=prepared.json_body, headers=headers, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - 需原样回报
            return {
                "ok": False,
                "url": url,
                "reason": f"无法连接：{type(exc).__name__}: {exc}",
            }

        if response.status_code >= 400:
            # 只截前 200 字符：错误体里可能回显请求内容，不宜整段展示或落盘
            detail = (response.text or "")[:200]
            return {
                "ok": False,
                "url": url,
                "status": response.status_code,
                "reason": self._explain_status(response.status_code, detail),
            }

        try:
            result = adapter.parse_response(response.json())
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "url": url,
                "status": response.status_code,
                "reason": f"响应格式无法解析（{type(exc).__name__}）：{exc}",
            }

        return {
            "ok": True,
            "url": url,
            "status": response.status_code,
            "model": request.model,
            "label": adapter.label,
            "sample": result.text.strip()[:60],
        }

    @staticmethod
    def _explain_status(status: int, detail: str) -> str:
        """把 HTTP 状态码翻译成用户能照做的说明。"""
        hints = {
            400: "请求被拒绝（400）：模型名可能不存在，或该模型不支持当前参数",
            401: "鉴权失败（401）：API Key 无效或已过期",
            403: "无权限（403）：该 Key 没有访问此模型的权限",
            404: "地址或路径不存在（404）：检查 API 地址是否需要 /v1，或模型名拼写",
            429: "请求过于频繁（429）：稍后重试，或检查配额",
        }
        hint = hints.get(status) or (f"服务端错误（{status}）" if status >= 500 else f"HTTP {status}")
        if status == 429 and "free_campaign_global_limit" in (detail or ""):
            # 七牛 Conatus 免费模型：整个活动池的全局闸门，不是本账号配额问题
            hint = (
                "七牛云 Conatus 免费模型全局限流（free_campaign_global_limit）："
                "免费活动池已满，请改用付费模型或稍后再试"
            )
        return f"{hint}；响应：{detail}" if detail else hint

    @staticmethod
    def _response_error_code(exc: BaseException) -> str:
        """从 HTTP 错误响应体里取 `error.code`（七牛等网关用它区分限流类型）。

        只读不抛：响应体可能是 HTML/空/已被消费，取不到一律返回空串。
        """
        response = getattr(exc, "response", None)
        if response is None:
            return ""
        try:
            data = response.json()
        except Exception:  # noqa: BLE001 - 非 JSON 响应体
            return ""
        if not isinstance(data, dict):
            return ""
        error = data.get("error")
        if isinstance(error, dict):
            code = error.get("code")
            if isinstance(code, str):
                return code
        return ""

    # ============================================================ 主入口: chat

    def chat(self, messages: List[Dict], system: str = "", **kwargs) -> str:
        """发送聊天请求 - 带模型降级"""
        # M9: 配置在运行中被改动时重建客户端（否则仍用旧 API Key）
        self.refresh_if_needed()
        if not self.is_configured():
            raise Exception("AI API未配置")

        provider = self.config.get("api_provider", "ollama")
        model = self.config.get("model", "qwen2.5:14b")

        # 全局限流冷却：主模型刚被免费池闸门（free_campaign_global_limit）挡住、
        # 且备用模型已经兜底成功时，冷却期内直接走备用模型 ——
        # 否则每次调用都要先白等一轮 15/30/60s 退避才切过去，自动创作会被拖垮。
        configured_model = model
        cooldown_until = self._model_cooldown.get(model)
        if cooldown_until is not None:
            remaining = cooldown_until - time.monotonic()
            if remaining > 0:
                fallback_model = self.FALLBACK_CHAIN.get(model)
                if fallback_model:
                    self._log(
                        f"[限流冷却] {model} 冷却中（剩余 {remaining:.0f}s），本次直接改用备用模型 {fallback_model}"
                    )
                    model = fallback_model
            else:
                self._model_cooldown.pop(model, None)

        # 修 P9 同类缺陷：这两项设置页一直在写、配置里也一直有，但 v2 的两个入口
        # 都把它们硬编码成 4096 / 0.8 —— 用户"改了温度和输出上限却毫无变化"。
        max_tokens = kwargs.get("max_tokens", self._cfg_int("max_tokens", 4096))
        temperature = kwargs.get("temperature", self._cfg_float("temperature", 0.8))

        # 思考模式参数。
        #
        # 🔴 **默认不思考**（2026-11-19 改为不再继承全局配置的 True）。
        #
        # 原实现是 `kwargs.get("thinking_enabled", 配置里的 thinking_enabled)`，
        # 而配置出厂默认 `True`（设置页的"深度思考模式"）——于是**全仓 57 处调用里
        # 38 处**都在思考，包括正文分段、评审、角色成长、世界线检测、场景识别…
        #
        # 后果不是"想得更深"，而是"根本写不出来"：思考与正文共用同一个 max_tokens，
        # 预算被推理吃光后 content 为空（实测 reasoning_len=5948/6086）。
        # 这个应用没有任何"需要长链推理"的场景，思考在这里只有成本没有收益。
        #
        # 新语义：
        #   - 不传 ⇒ 不思考（绝大多数生成类调用属此列）；
        #   - 显式传 True ⇒ 思考，但仍受配置里的总开关约束（用户可以在设置里一票否决）；
        #   - 显式传 False ⇒ 一定不思考。
        thinking_enabled = resolve_thinking_enabled(
            kwargs.get("thinking_enabled", None),
            self._as_bool(self.config.get("thinking_enabled", True), True),
        )
        reasoning_effort = kwargs.get("reasoning_effort", self.config.get("reasoning_effort", "high"))

        # 正文/评审类调用传 False：拿不到 content 就报错，**不要**拿 reasoning 顶替。
        # 默认 True 以保住 v2 的"分析类调用不白跑"语义。
        allow_reasoning_fallback = bool(kwargs.get("allow_reasoning_fallback", True))

        # 自动检测模型类型，选择正确的provider
        detected_provider = self._detect_provider(provider, model)

        # 前置检查：API Key有效性
        api_key = self.config.get("api_key", "") or ""
        spec = self.registry.resolve(detected_provider)
        if spec.auth != AuthStyle.NONE and (not api_key or len(api_key.strip()) < 8):
            msg = (
                f"API Key未配置或无效 (provider={detected_provider}, "
                f"key_len={len(api_key)}). 请在设置中填写有效的API Key。"
            )
            self._log(f"[错误] {msg}")
            raise Exception(msg)

        start = time.time()

        # 🔍 AI诊断日志: 记录API调用（不传入消息全文，仅记录元数据，避免泄露创作内容）
        if _diag_logger:
            _diag_logger.api_call(
                provider=detected_provider,
                endpoint=f"chat/{model}",
                request_data={
                    "model": model,
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                    "thinking_enabled": thinking_enabled,
                    "messages_count": len(messages),
                },
            )

        try:
            result = self._invoke_chat(
                provider,
                messages,
                system,
                model,
                max_tokens,
                temperature,
                thinking_enabled,
                reasoning_effort,
                api_key=api_key,
                api_base=self.config.get("api_base", "") or "",
                allow_reasoning_fallback=allow_reasoning_fallback,
            )

            latency = time.time() - start
            self.metrics.record(latency)

            # 🔍 成功日志
            # M8: 不再记录 `content_preview` —— 与上方「不记录创作内容」的注释直接矛盾，
            # 会把 AI 正文（含用户设定）落到诊断日志文件里。
            if _diag_logger:
                _diag_logger.api_call(
                    provider=detected_provider,
                    endpoint=f"chat/{model}",
                    request_data={"model": model, "messages_count": len(messages)},
                    response_data={"status": "success", "result_len": len(result)},
                    duration_ms=latency * 1000,
                )

            # 记录空响应（帮助调试）
            if not result or len(result.strip()) == 0:
                self._log(f"[提示] AI服务返回空响应 (model={model}, latency={latency:.1f}s)")
                raise Exception(f"AI服务返回空响应 (model={model})")

            return result

        except Exception as e:
            latency = time.time() - start
            self.metrics.record(latency, error=True)

            # 检查是否为认证错误（不可重试）
            is_auth_error = False
            rate_limit_message = ""
            if hasattr(e, "response") and hasattr(e.response, "status_code"):
                status = e.response.status_code
                if status == 401:
                    is_auth_error = True
                    self._log(
                        f"[错误] API认证失败 (401) - 请检查API Key是否有效、是否过期。"
                        f" provider={provider}, model={model}"
                    )
                elif status == 403:
                    is_auth_error = True
                    self._log(
                        f"[错误] API权限不足 (403) - 请检查API Key是否有访问该模型的权限。"
                        f" provider={provider}, model={model}"
                    )
                elif status == 429:
                    if self._response_error_code(e) == "free_campaign_global_limit":
                        # 七牛 Conatus 免费模型：整个活动免费池的全局闸门打满，
                        # 与用户账号的 RPM/TPM/额度都无关；重试/等一会都可能无效
                        rate_limit_message = (
                            "七牛云 Conatus 免费模型当前全局限流（free_campaign_global_limit）："
                            "免费活动池已满，请改用付费模型（如 deepseek/deepseek-v4.1-flash-1214）或稍后再试。"
                        )
                        self._log(f"[错误] API请求过于频繁 (429) - {rate_limit_message}")
                    else:
                        self._log("[错误] API请求过于频繁 (429) - 请稍后重试。")

            # 🔍 失败日志
            if _diag_logger:
                _diag_logger.api_call(
                    provider=provider,
                    endpoint=f"chat/{model}",
                    request_data={"model": model, "messages_count": len(messages)},
                    error=e,
                    duration_ms=latency * 1000,
                )

            # 认证错误不重试、不降级
            if is_auth_error:
                raise

            fallback_model = self.FALLBACK_CHAIN.get(model)
            if fallback_model:
                self._log(f"模型降级: {model} -> {fallback_model}")
                # 不修改持久化配置，只在本次请求中使用降级模型
                failed_model = model
                model = fallback_model
                # 降级只做一次，不递归。provider 仍传用户配置值，
                # 由 _resolve_endpoint 按降级后的模型名重新判定归属。
                try:
                    result = self._invoke_chat(
                        provider,
                        messages,
                        system,
                        model,
                        max_tokens,
                        temperature,
                        thinking_enabled,
                        reasoning_effort,
                        api_key=api_key,
                        api_base=self.config.get("api_base", "") or "",
                        allow_reasoning_fallback=allow_reasoning_fallback,
                    )
                    latency = time.time() - start
                    self.metrics.record(latency)
                    # 主模型确实是被全局限流挡住、且备用模型兜底成功 ⇒
                    # 让主模型进入冷却期，后续调用直接走备用，不再反复白等退避。
                    if rate_limit_message and failed_model == configured_model:
                        self._model_cooldown[failed_model] = time.monotonic() + self.MODEL_COOLDOWN_SECONDS
                        self._log(
                            f"[限流冷却] {failed_model} 冷却 {self.MODEL_COOLDOWN_SECONDS:.0f}s，"
                            f"期间直接使用备用模型 {model}"
                        )
                    return result
                except Exception as fallback_error:
                    # 降级模型也失败，记录并抛出原始错误（保留完整错误链）
                    self._log(f"降级模型 {model} 也失败: {fallback_error}")
                    self.metrics.record(time.time() - start, error=True)
                    if rate_limit_message:
                        # 主模型全局限流 + 备用模型也挂了：给出可照做的中文提示，
                        # 而不是一段只有 'Client error 429' 的原始 httpx 文案
                        raise Exception(f"{rate_limit_message}（备用模型 {model} 也失败：{fallback_error}）") from e
                    raise e from fallback_error  # 保留完整错误链

            if rate_limit_message:
                # 给界面一个能照做的报错（原始 httpx 文案只有 'Client error 429 ...'）
                raise Exception(rate_limit_message) from e
            raise

    def _invoke_chat(
        self,
        configured: str,
        messages,
        system,
        model,
        max_tokens,
        temperature,
        thinking_enabled,
        reasoning_effort,
        api_key: str,
        api_base: str,
        allow_reasoning_fallback: bool = True,
    ) -> str:
        """统一执行层：构造请求 → 发送（含重试）→ 解析 → 收尾。

        这是 v2 里 `_dispatch_chat` + 7 个 `_chat_*` + `_dispatch_with_retry`
        三者合并后的唯一入口。

        `configured` 是**用户配置的** provider（不是检测结果）——
        由 `_resolve_endpoint` 结合模型名做最终判定。
        """
        _detected, spec, adapter, base = self._resolve_endpoint(configured, model, api_base)
        if not base:
            raise Exception(f"provider={configured!r} 未配置 API 地址（api_base 为空）。请在设置中填写。")

        request = ChatRequest(
            model=model,
            messages=messages,
            system=system or "",
            max_tokens=max_tokens,
            temperature=temperature,
            thinking_enabled=thinking_enabled,
            reasoning_effort=reasoning_effort,
            stream=False,
        )

        started = time.time()
        try:
            result = self._send(adapter, spec, base, request, api_key)
        except Exception:
            self._observe_call(spec.key, model, (time.time() - started) * 1000.0, ok=False)
            raise
        latency_ms = (time.time() - started) * 1000.0
        self._record_usage(
            result.usage,
            spec.key,
            model,
            messages=messages,
            system=system or "",
            output_text=result.text,
            latency_ms=latency_ms,
        )
        if result.reasoning:
            self._log_thinking(result.reasoning)
        return self._finalize_text(result, adapter.label, model, allow_reasoning_fallback=allow_reasoning_fallback)

    def _send(self, adapter: ProviderAdapter, spec: ProviderSpec, base: str, request: ChatRequest, api_key: str):
        """发送请求并对**瞬时故障**做指数退避重试（修 P3）。

        v2 的重试只判 `status == 429`，与 `_is_transient_error` 里写好的判据
        直接矛盾 —— 5xx 与网络错误从未重试过。现在"哪些错误值得重试"由
        adapter 决定（默认即全局判据），并且真正生效。
        """
        url = spec.resolved_url(base)
        max_retries = max(0, self._cfg_int("max_retries", 3))
        delay = 2.0
        max_concurrency, min_interval = self._request_limits()

        for attempt in range(max_retries + 1):
            try:
                prepared = adapter.build_request(request)
                headers = self._merged_headers(adapter, spec, api_key, prepared)
                # 并发/间隔闸门只包住「这一次 HTTP 调用」：重试的 sleep 在闸门外，
                # 退避等待期间不占名额，避免把所有其他任务饿死。
                with get_request_throttle().slot(max_concurrency, min_interval):
                    response = self.client.post(
                        url,
                        json=prepared.json_body,
                        headers=headers,
                        timeout=self._httpx_timeout(spec),
                    )
                response.raise_for_status()
                return adapter.parse_response(response.json())
            except Exception as exc:  # noqa: BLE001 - 需按类型分流
                status = getattr(getattr(exc, "response", None), "status_code", None)
                # 七牛免费池全活动共享闸门：429 且错误码为 free_campaign_global_limit。
                # 这类限流要等数十秒才可能重开，不能按通用的 2/4/8s 退避（基本白等）。
                free_limit = status == 429 and self._response_error_code(exc) == "free_campaign_global_limit"
                if attempt < max_retries and (free_limit or adapter.is_transient(exc)):
                    if free_limit:
                        steps = self.FREE_LIMIT_BACKOFF
                        wait = steps[min(attempt, len(steps) - 1)] if steps else delay
                        self._log(
                            f"[重试] 免费模型全局限流（free_campaign_global_limit），"
                            f"{wait:.0f}s 后重试 ({attempt + 1}/{max_retries})"
                        )
                    else:
                        wait = delay
                        detail = f", HTTP {status}" if status else ""
                        self._log(
                            f"[重试] 瞬时故障（{type(exc).__name__}{detail}），"
                            f"{wait:.0f}s 后重试 ({attempt + 1}/{max_retries})"
                        )
                        delay = min(delay * 2, 30.0)
                    time.sleep(wait)
                    continue
                raise

    def _finalize_text(self, result, label: str, model: str, *, allow_reasoning_fallback: bool = True) -> str:
        """从 ChatResult 取最终文本。

        两条兜底语义：

        1. `allow_reasoning_fallback=True`（默认，分析类调用）：
           思考把预算耗尽时 `content` 为空而 `reasoning_content` 里有完整分析 ——
           返回 reasoning 比报错有用（v2 行为，保留）。
           ⚠️ **正文生成不能用它**：reasoning 是规划文字，落盘会把章节写成
           工作笔记（本次事故即此）。
        2. `allow_reasoning_fallback=False`（正文/评审）：content 为空就**明确报错**，
           让上层重试或降级，绝不把 reasoning 当成品交出去。
           报错信息带上 reasoning 长度与 finish_reason —— 这两个数字能直接
           告诉用户"是预算不够还是模型抽风"。
        """
        if result.text and result.text.strip():
            return result.text
        if result.finish_reason == "length" and len(result.reasoning.strip()) > 10:
            if allow_reasoning_fallback:
                self._log(
                    f"[提示] {label}思考模式耗尽token (reasoning_len={len(result.reasoning)})，"
                    "使用 reasoning_content 作为结果"
                )
                return result.reasoning
            raise Exception(
                f"{label}思考模式耗尽 token，未产出正文 "
                f"(reasoning_len={len(result.reasoning)}, finish={result.finish_reason})。"
                "请关闭思考模式或提高 max_tokens 后重试。"
            )
        raise Exception(f"{label}返回空内容 (reasoning_len={len(result.reasoning)}, finish={result.finish_reason})")

    def _record_usage(
        self,
        usage: Optional[UsageData],
        provider: str,
        model: str,
        *,
        messages=None,
        system: str = "",
        output_text: str = "",
        latency_ms: float = 0.0,
        ok: bool = True,
    ) -> None:
        """把 token 用量计入全局统计并持久化（v3 §3.5，修 P6 的完整版）。

        v2 只有 openai 与 `_parse_thinking_response` 两条路径记录，
        ollama / claude / 全部流式路径**从不记录**；现在每个 adapter 都会解析
        usage，这里统一入账。

        v3 再补三件 v2 缺失的事：

        1. **估算兜底**：provider 没返回 usage 时（本地模型、部分聚合平台、
           异常中断的流式响应）用 `token_estimator` 估算并打 `estimated=True`，
           而不是"干脆不记账" —— 后者会让用量面板出现莫名其妙的空洞。
           实在连估算材料都没有（无 prompt 也无输出）才真的不记，
           避免把"没数据"记成"用了 0 个 token"并虚增调用次数。
        2. **归因 + 持久化**：写进 `novels/<名>/usage/usage.jsonl`（重启不丢）。
        3. **耗时维度**：接进 `performance_monitor`（v2 里该模块零调用）。
        """
        usage = self._finalized_usage(usage, messages, system, output_text)
        if usage is None:
            self._observe_call(provider, model, latency_ms, ok=ok)
            return

        cache_note = f", 缓存命中:{usage.cached_tokens}" if usage.cached_tokens else ""
        est_note = ", 估算" if usage.estimated else ""
        token_stats.record(usage.prompt_tokens, usage.completion_tokens)
        self._log(
            f"[Token] provider={provider} model={model} "
            f"本次: {usage.total_tokens} "
            f"(输入:{usage.prompt_tokens} 输出:{usage.completion_tokens}"
            f"{cache_note}{est_note}) | 累计: {token_stats.total_tokens}"
        )
        self._persist_usage(usage, provider, model, latency_ms, ok)
        self._observe_call(provider, model, latency_ms, ok=ok)

    def _finalized_usage(self, usage, messages, system: str, output_text: str) -> Optional[UsageData]:
        """拿到可入账的用量：实测优先，估算兜底；两者皆无则返回 `None`。"""
        if usage is not None and usage.total_tokens > 0:
            return usage
        prompt_tokens = estimate_messages_tokens(messages, system) if messages else estimate_tokens(system)
        completion_tokens = estimate_tokens(output_text)
        if prompt_tokens <= 0 and completion_tokens <= 0:
            return None
        return UsageData(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            estimated=True,
        )

    def _persist_usage(self, usage: UsageData, provider: str, model: str, latency_ms: float, ok: bool) -> None:
        """落一条明细（含归因与成本）。记账失败**绝不影响**主流程。"""
        try:
            usage_tracker.record(
                provider=provider,
                model=model,
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                cached_tokens=usage.cached_tokens,
                estimated=usage.estimated,
                latency_ms=latency_ms,
                ok=ok,
            )
        except Exception as exc:  # noqa: BLE001 - 记账是增值项
            self._log(f"[用量] 记账失败（不影响主流程）: {type(exc).__name__}: {exc}")

    def _observe_call(self, provider: str, model: str, latency_ms: float, ok: bool) -> None:
        """把耗时/成败喂给 `performance_monitor`（v3 §3.5(6)：让零调用模块接线）。"""
        try:
            from .performance_monitor import get_performance_monitor

            get_performance_monitor().record_request(
                path=f"ai:{provider or 'unknown'}/{model or '-'}",
                method="POST",
                status_code=200 if ok else 500,
                duration_ms=float(latency_ms or 0.0),
            )
        except Exception as exc:  # noqa: BLE001 - 监控是增值项
            self._log(f"[监控] 记录失败（不影响主流程）: {type(exc).__name__}: {exc}")

    # ============================================================ 主入口: 流式

    def chat_stream(
        self, messages: List[Dict], system: str = "", callback: Optional[Callable[[str], None]] = None, **kwargs
    ) -> str:
        """流式聊天 - 实时输出（签名与 v2 一致）。"""
        self.refresh_if_needed()
        if not self.is_configured():
            raise Exception("AI API未配置")

        provider = self.config.get("api_provider", "ollama")
        model = self.config.get("model", "qwen2.5:14b")
        api_key = self.config.get("api_key", "") or ""
        api_base = self.config.get("api_base", "") or ""

        _detected, spec, adapter, base = self._resolve_endpoint(provider, model, api_base)
        if not base:
            raise Exception(f"provider={provider!r} 未配置 API 地址（api_base 为空）。请在设置中填写。")

        request = ChatRequest(
            model=model,
            messages=messages,
            system=system or "",
            max_tokens=kwargs.get("max_tokens", self._cfg_int("max_tokens", 4096)),
            temperature=kwargs.get("temperature", self._cfg_float("temperature", 0.8)),
            # ❗ 与 `chat()` 必须走同一判据 `resolve_thinking_enabled`（不传 ⇒ 不思考）。
            # 旧写法 `self._as_bool(kwargs.get("thinking_enabled", self.config.get("thinking_enabled", True)), True)`
            # 在"不传参数"时会继承配置里的默认 True ⇒ 默认就开思考，
            # 思考与正文共用 max_tokens 预算，会把流式正文吃成空串（与 `chat()` 的
            # "默认不思考"硬约束直接矛盾；见 `resolve_thinking_enabled` 文档）。
            thinking_enabled=resolve_thinking_enabled(
                kwargs.get("thinking_enabled", None),
                self._as_bool(self.config.get("thinking_enabled", True), True),
            ),
            reasoning_effort=kwargs.get("reasoning_effort", self.config.get("reasoning_effort", "high")),
            stream=True,
        )
        return self._stream(adapter, spec, base, request, api_key, callback)

    def _stream(
        self,
        adapter: ProviderAdapter,
        spec: ProviderSpec,
        base: str,
        request: ChatRequest,
        api_key: str,
        callback: Optional[Callable[[str], None]],
    ) -> str:
        """流式执行层：分片循环统一，**分片格式由 adapter 解析**（需求 4 的落点）。

        v2 的两套 `_stream_*` 各自硬编码：ollama 读裸 JSON 行、openai 读 `data: `
        前缀。现在 `adapter.parse_stream_chunk()` 负责这个差异，
        Anthropic 的 `event:` / `content_block_delta` 格式也因此能直接接入。
        """
        url = spec.resolved_url(base)
        prepared = adapter.build_request(request)
        headers = self._merged_headers(adapter, spec, api_key, prepared)

        pieces: list = []
        usage: Optional[UsageData] = None
        started = time.time()
        max_concurrency, min_interval = self._request_limits()

        try:
            # 与 `_send` 共用同一把进程级闸门：流式请求在整个流读完前占一个名额
            with get_request_throttle().slot(max_concurrency, min_interval):
                with self.client.stream(
                    prepared.method,
                    url,
                    json=prepared.json_body,
                    headers=headers,
                    timeout=self._httpx_timeout(spec),
                ) as response:
                    response.raise_for_status()
                    for line in response.iter_lines():
                        if not line:
                            continue
                        try:
                            delta = adapter.parse_stream_chunk(line)
                        except Exception as exc:  # noqa: BLE001
                            if _diag_logger:
                                _diag_logger.log("API_CALL", "stream_chunk_parse_error", error=exc)
                            continue
                        if delta is None:
                            continue
                        if delta.text:
                            pieces.append(delta.text)
                            if callback:
                                callback(delta.text)
                        if delta.usage is not None and delta.usage.total_tokens > 0:
                            # #12：按字段合并，而不是后一条整条覆盖前一条。
                            # Anthropic 的 input_tokens 在 message_start、output_tokens
                            # 在 message_delta —— 整条替换会把 prompt_tokens 清零。
                            usage = delta.usage if usage is None else usage.merged_with(delta.usage)
                        if delta.done:
                            break
        except Exception:
            self._observe_call(spec.key, request.model, (time.time() - started) * 1000.0, ok=False)
            raise

        text = "".join(pieces)
        # v3：流式路径此前**从不记账**。现在无论 provider 是否回传 usage 都入账
        # （没有 usage 就走估算兜底并标记 `estimated`）。
        self._record_usage(
            usage,
            spec.key,
            request.model,
            messages=request.messages,
            system=request.system,
            output_text=text,
            latency_ms=(time.time() - started) * 1000.0,
        )
        return text

    # ============================================================ 模型自动检测

    def _detect_provider(self, provider: str, model: str) -> str:
        """根据模型名称自动检测provider，避免用户手动配置错误"""
        # 插件注册的 provider 必须尊重用户配置，不能因为模型名里带 qwen/deepseek
        # 等字样就被改发到内置厂商的默认地址（那会把请求和 Key 送到错误的服务商）。
        if str(provider or "").startswith(_PLUGIN_PROVIDER_PREFIX):
            return provider
        model_lower = model.lower()

        # 聚合平台：模型 id 带厂商前缀（如七牛 `deepseek/deepseek-v4.1-flash-1214`、
        # `qiniu/conatus-free`）。这是平台命名空间，不能按子串改判给原厂 ——
        # 否则会把七牛的 Key 发到 api.deepseek.com。带 `/` 的模型名一律尊重配置的 provider。
        if "/" in model:
            return provider
        # 七牛同时代理各家的无前缀模型名（如 `deepseek-v3`、`qwen3-max`），同样不能改判
        if provider == "qiniu":
            return provider

        # GLM系列（智谱）
        if model_lower.startswith("glm"):
            return "glm"

        # Qwen系列（通义千问）- 包含qwen、qwq
        if "qwen" in model_lower or "qwq" in model_lower:
            return "qwen"

        # Kimi系列（月之暗面）
        if "kimi" in model_lower:
            return "kimi"

        # DeepSeek系列
        if "deepseek" in model_lower:
            return "deepseek"

        # Claude系列
        if "claude" in model_lower or "anthropic" in model_lower:
            return "claude"

        # 回退到用户配置的provider
        return provider

    def _log_thinking(self, reasoning: str):
        """记录思考过程"""
        if _diag_logger:
            _diag_logger.log("THINKING", "reasoning_content", {"preview": reasoning[:500], "length": len(reasoning)})

    # ============================================================ 兼容层

    def _parse_thinking_response(self, result: dict, provider_name: str) -> str:
        """统一解析支持思考模式的API响应。

        **保留原因**：该方法被 8 个单测直接调用，属既有引用面。
        v3 把它的实现改为「走 OpenAI 兼容 adapter」—— 不再与各 `_chat_*`
        各自维护一份重复的解析+兜底逻辑（那正是 P1 要消灭的重复），
        同时保住它原有三条可观测行为：无 choices 报错、usage 记账、
        空 content 但 reasoning 可用时降级返回 reasoning。
        """
        adapter = _label_adapter(provider_name)
        chat_result = adapter.parse_response(result)
        self._record_usage(chat_result.usage, provider_name, "")
        if chat_result.reasoning:
            self._log_thinking(chat_result.reasoning)
        return self._finalize_text(chat_result, provider_name, "")


def resolve_thinking_enabled(explicit, master_switch: bool) -> bool:
    """决定本次调用是否启用思考。**默认不思考。**

    三条规则（顺序即优先级）：

    | explicit（调用方传的） | master_switch（设置里的总开关） | 结果 |
    |---|---|---|
    | 不传（None） | 任意 | **False** |
    | False | 任意 | False |
    | True | True | True |
    | True | False | False |

    为什么不传是 False 而不是跟随配置：配置出厂默认 True（设置页的"深度思考"），
    全仓 57 处调用里 38 处不传参 ⇒ 它们全都在思考。而思考与正文共用同一个
     预算，把预算吃光后  为空（实测 reasoning_len=5948/6086），
    表现就是"正文写不出来 / JSON 解析失败"。这个应用没有需要长链推理的场景，
    思考在这里只有成本没有收益。

    保留  是为了让用户仍能在设置里**一票否决**（显式 True 也压不过它）。
    """
    if explicit is None:
        return False
    return bool(explicit) and bool(master_switch)


def _label_adapter(label: str) -> OpenAICompatAdapter:
    """构造一个仅用于解析响应的 OpenAI 兼容 adapter（按 label 缓存）。

    缓存放在**模块级**：`_parse_thinking_response` 会被单测以
    `AIClient.__new__(AIClient)`（跳过 `__init__`）的方式调用，
    若缓存挂在实例上就会 AttributeError。
    """
    adapter = _LABEL_ADAPTERS.get(label)
    if adapter is None:
        spec = ProviderSpec(
            key=f"__parse__:{label}",
            name=label,
            base_url="",
            chat_path="/chat/completions",
        )
        adapter = OpenAICompatAdapter(spec)
        adapter.label = label
        _LABEL_ADAPTERS[label] = adapter
    return adapter
