"""文生图模块 — 支持 ComfyUI / Stable Diffusion WebUI，以及各家 AI 服务商的生图接口。

## 设计（与 `app/providers/` 保持同一风格）

- **后端注册表** `IMAGE_BACKENDS`：新增一个后端只改这里一处，
  与 `app/providers/registry.py` 的 `DEFAULT_SPECS`、`app/providers/balance.py` 的
  `BALANCE_PROBES` 是同一个思路 —— 避免"能力清单散落在多处"。
- **纯解析函数**（`parse_comfyui_models` / `parse_sdapi_models` / `parse_health`）：
  不碰网络，便于单测；HTTP 留给 `ImageGenerator` 自己（本模块一直是自持 httpx 的）。
- **结构化结果** `ImageGenResult`：仿 `BalanceResult` 的形状
  （`ok` / `message` / `as_dict()`），让界面既能显示成功也能显示**失败原因**。
- **能力以真实为准**：只有 `spec.supports.image_generation` 为真的服务商才会被派发请求；
  其余（deepseek / kimi / mimo / claude / groq）直接给出"官方没有生图接口"的可操作提示，
  不会白发一次请求再让用户看 404。逐家核实结论见 `registry.py` 的复核表与
  `docs/MULTIMODAL_PROVIDERS.md`。

## 为什么补这些（2026-09-17 审计）

原实现只有 `generate()` 一个出口，而且：
1. **全仓零调用** —— 实例建了、`is_configured()` 只用来拼状态栏文案，
   没有任何界面路径能真的生成一张图 ⇒ 整组配置（`img_provider` / `img_api_base` /
   `img_model` / `img_width` / `img_height`）喂给了一个没人调用的对象；
2. **失败不可见** —— 出错只 `logger.error` 后返回 `None`，界面拿不到原因；
3. **`img_api_key` 被声明为敏感字段却从未被读取** ⇒ 需要鉴权的远端/自建端点无法使用；
4. **没有健康探测与模型列表** —— 用户只能手打模型文件名，填错了要到生成时才失败。
"""

from __future__ import annotations

import base64
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

try:
    from loguru import logger
except ImportError:
    import logging

    logger = logging.getLogger(__name__)

import httpx

from .config import AppConfig
from .providers.base import AuthStyle, ProviderSpec
from .storage import safe_filename

__all__ = [
    "AUTO_PROVIDER",
    "IMAGE_BACKENDS",
    "ImageBackend",
    "ImageGenResult",
    "ImageGenerator",
    "parse_comfyui_models",
    "parse_image_payload",
    "parse_sdapi_models",
]

#: 未配置/明确关闭时使用的占位值。单独提出是因为它在"读配置"与"写配置"两端都要用。
DISABLED_PROVIDER = "disabled"

#: 「跟随当前 AI 服务商」：默认直接复用当前 AI 服务商；是否真能生图由
#: `ProviderSpec.supports.image_generation` 决定（deepseek/kimi 等没有生图接口，会被拦下并给提示）。
AUTO_PROVIDER = "auto"

#: 这些服务商的生图接口**不接受** `response_format`（传了要么 400，要么被静默忽略）：
#: - openai：GPT Image 系官方标注 Unsupported，恒返回 b64
#: - glm：文档未定义该字段，响应只给 `data[].url`
#: - siliconflow：文档未定义，响应是 `images[].url`
_NO_RESPONSE_FORMAT = frozenset({"openai", "glm", "siliconflow"})

#: 本机地址：这些主机允许明文 http（本地 ComfyUI / SD WebUI / Ollama），
#: 其余主机必须 https —— 与 AIClient._validate_api_base 同一口径，
#: 防止生图密钥或复用主 api_key 以明文 HTTP 发出。
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0", "[::1]"})

#: 下载生成图片（URL 形式返回）时的体积上限，防止超大响应拖垮内存。
_MAX_IMAGE_DOWNLOAD_BYTES = 32 * 1024 * 1024


def _validate_image_base(url: str) -> str:
    """校验生图后端地址：非本机地址强制 https。非法时抛 ValueError。"""
    if not url:
        return url
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"生图端点协议非法: {url!r}（仅支持 http/https）")
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and host not in _LOCAL_HOSTS:
        raise ValueError(
            f"拒绝向非本机地址 {host!r} 使用明文 HTTP 发送生图 API Key（{url!r}）；请改用 https://，"
            "或把生图地址指向 localhost/127.0.0.1 上的本地服务"
        )
    return url


def _download_image(url: str, timeout: float = 120.0) -> bytes:
    """流式下载生成好的图片，带体积上限。

    用 `httpx.stream` 而非 `httpx.get().content`：后者会把整个响应体读进内存，
    一个超大响应（或恶意 URL）就能把进程内存打满。这里同 cloud_storage 的
    `_stream_to_file` 一样边读边计数，超过上限立即中止。
    """
    with httpx.stream("GET", url, timeout=timeout, follow_redirects=True) as resp:
        if resp.status_code >= 400:
            raise ValueError(f"HTTP {resp.status_code}")
        declared = resp.headers.get("Content-Length")
        if declared and declared.isdigit() and int(declared) > _MAX_IMAGE_DOWNLOAD_BYTES:
            raise ValueError(f"图片过大（{int(declared) / 1048576:.1f} MB），已拒绝下载")
        chunks: List[bytes] = []
        total = 0
        for chunk in resp.iter_bytes():
            total += len(chunk)
            if total > _MAX_IMAGE_DOWNLOAD_BYTES:
                raise ValueError(f"图片下载超过上限 {_MAX_IMAGE_DOWNLOAD_BYTES // 1048576} MB，已中止")
            chunks.append(chunk)
    return b"".join(chunks)


def parse_image_payload(data: Any) -> tuple[str, str, str]:
    """解析文生图响应，返回 `(kind, value, error)`：kind 为 `b64` 或 `url`。

    兼容 OpenAI 风格 `{"data": [{"b64_json": ...} | {"url": ...}]}`、
    SiliconFlow 的 `{"images": [{"url": ...} | "<base64>"]}`（**元素是对象而非字符串**），
    以及部分兼容网关的 `{"images": ["<base64>", ...]}`；形状不符时给出可读错误而不是
    KeyError/TypeError。
    """
    if not isinstance(data, dict):
        return "", "", f"响应不是 JSON 对象（{type(data).__name__}）"
    entries = data.get("data")
    if isinstance(entries, list) and entries:
        first = entries[0]
        if not isinstance(first, dict):
            return "", "", "data[0] 不是对象"
        b64 = first.get("b64_json")
        if isinstance(b64, str) and b64.strip():
            return "b64", b64.strip(), ""
        url = first.get("url")
        if isinstance(url, str) and url.strip():
            return "url", url.strip(), ""
        return "", "", "data[0] 缺少 b64_json / url"
    images = data.get("images")
    if isinstance(images, list) and images:
        first = images[0]
        if isinstance(first, dict):  # SiliconFlow：{"images":[{"url": "..."}]}
            b64 = first.get("b64_json")
            if isinstance(b64, str) and b64.strip():
                return "b64", b64.strip(), ""
            url = first.get("url")
            if isinstance(url, str) and url.strip():
                return "url", url.strip(), ""
            return "", "", "images[0] 缺少 url / b64_json"
        if isinstance(first, str) and first.strip():
            return "b64", first.strip(), ""
        return "", "", "images[0] 既不是对象也不是 base64 字符串"
    err = data.get("error")
    if isinstance(err, dict):
        return "", "", str(err.get("message") or err.get("detail") or err)
    if isinstance(err, str) and err:
        return "", "", err
    return "", "", "响应缺少 data / images 字段"


# ============================================================ 解析（纯函数，可单测）


def parse_comfyui_models(data: Any) -> List[str]:
    """从 ComfyUI `GET /object_info/CheckpointLoaderSimple` 的响应里取 checkpoint 名列表。

    该接口的形状是 `{"CheckpointLoaderSimple": {"input": {"required":
    {"ckpt_name": [["a.safetensors", "b.safetensors"], {...}]}}}}` ——
    即"字段名 → [候选值列表, 附加选项]"。层级较深，所以逐层 `isinstance` 校验，
    任何一层形状不符就返回空列表，**不抛异常**（这是给界面下拉框用的，
    探测失败应当安静地退化成"空列表"，而不是把设置页弄崩）。
    """
    try:
        node = data.get("CheckpointLoaderSimple")
        required = node.get("input", {}).get("required", {})
        ckpt = required.get("ckpt_name", [])
        candidates = ckpt[0] if isinstance(ckpt, list) and ckpt else []
        return [str(x) for x in candidates if isinstance(x, str)]
    except (AttributeError, TypeError, IndexError):
        return []


def parse_sdapi_models(data: Any) -> List[str]:
    """从 SD WebUI `GET /sdapi/v1/sd-models` 的响应里取模型标题。

    响应是 `[{"title": "sd_xl_base_1.0 [hash]", "model_name": "sd_xl_base_1.0", ...}, ...]`。
    **优先用 `model_name`**（可读、也是 txt2img 实际接受的形式），没有才退回 `title`。
    """
    if not isinstance(data, list):
        return []
    out: List[str] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = item.get("model_name") or item.get("title") or ""
        if name:
            out.append(str(name))
    return out


# ============================================================ 后端注册表


@dataclass(frozen=True)
class ImageBackend:
    """一个文生图后端的静态定义。

    把"默认地址 / 健康探测路径 / 模型列表路径与解析方式"集中在一处，
    新增后端（例如远程 SD 服务、其它 WebUI 分支）只需在 `IMAGE_BACKENDS` 加一条。
    """

    key: str
    label: str
    default_base: str
    #: 健康探测路径（相对 base）
    health_path: str
    #: 模型列表路径（相对 base）；为空表示该后端不提供列表接口
    models_path: str = ""
    #: 模型列表解析函数
    models_parser: Optional[Callable[[Any], List[str]]] = None
    #: 该后端是否支持用 API Key 鉴权（自建反代/云托管常见）
    supports_api_key: bool = True
    #: 生成超时（秒）。ComfyUI 是"提交 + 轮询"，超时由轮询上限控制，这里给单次请求用
    request_timeout: float = 120.0


IMAGE_BACKENDS: Dict[str, ImageBackend] = {
    "comfyui": ImageBackend(
        key="comfyui",
        label="ComfyUI",
        default_base="http://127.0.0.1:8188",
        health_path="/system_stats",
        models_path="/object_info/CheckpointLoaderSimple",
        models_parser=parse_comfyui_models,
    ),
    "sdapi": ImageBackend(
        key="sdapi",
        label="Stable Diffusion WebUI",
        default_base="http://127.0.0.1:7860",
        # SD WebUI 没有轻量 ping（`/internal/ping` 版本不一），
        # 用 sd-models 同时充当"健康探测"和"模型列表"——一次请求两用，也少一个会变的接口。
        health_path="/sdapi/v1/sd-models",
        models_path="/sdapi/v1/sd-models",
        models_parser=parse_sdapi_models,
    ),
}


# ============================================================ 结果对象


class ImageGenResult:
    """一次文生图的结果。仿 `BalanceResult`：`ok` 判成败、`message` 给人看。

    为什么需要它：旧实现出错只写 logger 后返回 `None`，
    界面无法区分"未启用 / 后端连不上 / 模型名不对 / 生成超时"，
    只能显示一句无信息量的"生成失败"。
    """

    __slots__ = ("ok", "provider", "data", "path", "width", "height", "elapsed_ms", "error", "message")

    def __init__(
        self,
        ok: bool = False,
        provider: str = "",
        data: Optional[bytes] = None,
        path: Optional[Path] = None,
        width: int = 0,
        height: int = 0,
        elapsed_ms: float = 0.0,
        error: str = "",
        message: str = "",
    ):
        self.ok = ok
        self.provider = provider
        self.data = data
        self.path = path
        self.width = width
        self.height = height
        self.elapsed_ms = elapsed_ms
        self.error = error
        self.message = message

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "provider": self.provider,
            "width": self.width,
            "height": self.height,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "error": self.error,
            "message": self.message,
            "path": str(self.path) if self.path else "",
            "bytes": len(self.data) if self.data else 0,
        }

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"ImageGenResult(ok={self.ok}, provider={self.provider!r}, error={self.error!r})"


# ============================================================ 生成器


class ImageGenerator:
    """文生图。对外分两层：

    - `generate()`          —— 兼容旧签名，成功返回 `bytes`、失败返回 `None`
    - `generate_result()`   —— 结构化结果，**界面应当用这个**（能拿到失败原因）
    """

    def __init__(self, config: AppConfig):
        self.config = config
        #: 最近一次失败的说明（供界面显示；`generate()` 调用方也能读）
        self.last_error: str = ""

    # ------------------------------------------------------------ 配置读取

    def provider(self) -> str:
        """当前生效的图片后端/服务商。

        `auto`（新默认）= 跟随「AI 服务商」配置：只有**真实提供生图接口**的服务商才会被采纳，
        否则退回"未启用"并给明确提示（见 `check_backend` / `generate_result`）。
        为兼容既有调用方：键缺失时仍按 `comfyui` 处理，空串/`disabled` 视为未启用。
        """
        raw = str(self.config.get("img_provider", "comfyui") or DISABLED_PROVIDER).strip()
        if raw == AUTO_PROVIDER:
            current = str(self.config.get("api_provider", "ollama") or "ollama").strip()
            return current or "ollama"
        return raw

    def is_configured(self) -> bool:
        """是否启用了文生图（不是 `disabled` 即认为"配置过"）。

        它只反映配置意愿，不代表后端真的可用 —— 判断请用 `check_backend()`。
        """
        return self.provider() != DISABLED_PROVIDER

    def backend(self) -> Optional[ImageBackend]:
        """本地的 ComfyUI / SD API 后端；AI 服务商（由 `provider_spec()` 处理）返回 None。"""
        return IMAGE_BACKENDS.get(self.provider())

    def provider_spec(self) -> Optional[ProviderSpec]:
        """当 `img_provider` 指向某个 AI 服务商时返回其 ProviderSpec（未知返回 None）。"""
        key = self.provider()
        try:
            from .providers.registry import default_registry

            reg = default_registry()
            return reg.get(key) if key in reg else None
        except Exception:  # noqa: BLE001 - 能力读取失败按"不是 AI 服务商"处理
            return None

    def _image_provider_spec(self) -> Optional[ProviderSpec]:
        """仅当未命中本地图像后端时，才把 provider 解释为 AI 服务商。"""
        if self.backend() is not None:
            return None
        return self.provider_spec()

    def base_url(self) -> str:
        """生效的后端地址：显式配置优先，否则本地后端默认 / AI 服务商 base。"""
        configured = str(self.config.get("img_api_base", "") or "").strip()
        if configured:
            return configured.rstrip("/")
        spec = self._image_provider_spec()
        if spec is not None:
            current = str(self.config.get("api_provider", "") or "").strip()
            if current == spec.key:
                api_base = str(self.config.get("api_base", "") or "").strip()
                if api_base:
                    return api_base.rstrip("/")
            return spec.base_url
        backend = self.backend()
        return backend.default_base if backend else ""

    def model_name(self) -> str:
        """生图模型：显式 `img_model` 优先；AI 服务商回退到其内置 image_model / 当前模型。"""
        spec = self._image_provider_spec()
        configured = str(self.config.get("img_model", "") or "").strip()
        if spec is not None:
            if configured:
                return configured
            fallback = ""
            if str(self.config.get("api_provider", "") or "").strip() == spec.key:
                fallback = str(self.config.get("model", "") or "").strip()
            return spec.resolved_image_model(fallback)
        if configured:
            return configured
        backend = self.backend()
        return "sd_xl_base_1.0.safetensors" if backend and backend.key == "comfyui" else ""

    def _headers(self) -> Dict[str, str]:
        """本地图像后端的鉴权头（`img_api_key`，可选 Bearer）。"""
        key = str(self.config.get("img_api_key", "") or "").strip()
        return {"Authorization": f"Bearer {key}"} if key else {}

    def _api_key(self, spec: ProviderSpec) -> str:
        """AI 服务商生图的 API Key：`img_api_key` 优先；否则复用当前 AI 服务商的 `api_key`。"""
        key = str(self.config.get("img_api_key", "") or "").strip()
        if key:
            return key
        if str(self.config.get("api_provider", "") or "").strip() == spec.key:
            return str(self.config.get("api_key", "") or "").strip()
        return ""

    def _provider_headers(self, spec: ProviderSpec) -> Dict[str, str]:
        """按服务商 `auth` 样式组装生图请求头（bearer / x-api-key / 默认头）。"""
        headers = {str(k): str(v) for k, v in spec.default_headers.items()}
        key = self._api_key(spec)
        if key:
            if spec.auth == AuthStyle.X_API_KEY:
                headers["x-api-key"] = key
            elif spec.auth == AuthStyle.BEARER:
                headers["Authorization"] = f"Bearer {key}"
        headers.setdefault("Content-Type", "application/json")
        return headers

    def _dimension(self, explicit: int | None, key: str, default: int = 1024) -> int:
        """取尺寸：显式入参优先，否则读配置，读不到/读坏了退回默认。

        ❗ 必须做防御性转换：配置里的值可能来自 Entry 控件（**字符串**）、
        可能是 `None`、也可能被手工改成了任意文本。直接 `int()` 会抛 ValueError，
        而这是在生成图片的主路径上 —— 宁可退回默认尺寸，也不要让一张图都生不出来。
        """
        if explicit is not None:
            try:
                value = int(explicit)
            except (TypeError, ValueError):
                return default
            return value if value > 0 else default
        raw = self.config.get(key, default)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return default
        return value if value > 0 else default

    # ------------------------------------------------------------ 探测

    def unsupported_message(self) -> str:
        """当前 provider 不支持文生图时的可操作提示（空串 = 支持或未知）。"""
        provider = self.provider()
        if provider == DISABLED_PROVIDER:
            return ""
        if self.backend() is not None:
            return ""
        spec = self.provider_spec()
        if spec is None:
            return ""
        if spec.supports.image_generation:
            return ""
        hint = (
            f"{spec.name} 官方没有文生图接口，无法用于插图生成。"
            "请在「设置 → 文生图」改选支持的服务商"
            "（openai / glm / qwen / dashscope / siliconflow / together），"
            "或用本地 ComfyUI / SD API，或设为 disabled 关闭插图。"
        )
        if provider == str(self.config.get("api_provider", "") or "").strip():
            hint = f"当前 AI 服务商（auto）不支持文生图：{hint}"
        return hint

    def check_backend(self, timeout: float = 5.0) -> ImageGenResult:
        """探测后端是否可用（界面「检测后端」按钮）。

        四种结果要能分辨：未启用 / 服务商无生图接口 / 连不上（附原因）/ 可用（附模型名）。
        """
        if not self.is_configured():
            return ImageGenResult(ok=False, provider=self.provider(), message="文生图未启用")

        backend = self.backend()
        spec = self._image_provider_spec()
        if backend is None and spec is None:
            return ImageGenResult(ok=False, provider=self.provider(), message=f"未知后端：{self.provider()}")

        if spec is not None:
            if not spec.supports.image_generation:
                return ImageGenResult(
                    ok=False,
                    provider=spec.key,
                    error="image_unsupported",
                    message=self.unsupported_message(),
                )
            base = self.base_url()
            if not base:
                return ImageGenResult(ok=False, provider=spec.key, message="未配置后端地址")
            try:
                _validate_image_base(base)
            except ValueError as exc:
                return ImageGenResult(ok=False, provider=spec.key, error="insecure_base", message=str(exc))
            if spec.auth != AuthStyle.NONE and not self._api_key(spec):
                return ImageGenResult(
                    ok=False,
                    provider=spec.key,
                    error="missing_api_key",
                    message=(
                        f"{spec.name} 文生图需要 API Key：请在「设置 → 文生图」填写图片 API Key，"
                        "或将图片后端设为 auto 跟随当前 AI 服务商"
                    ),
                )
            model = self.model_name()
            if not model:
                # 「没有模型」不等于「已就绪」：custom 服务商没填 img_model 时，
                # generate_result 会在请求前报错，这里若返回 ok=True 就会让用户
                # 以为一切正常、点「生成插图」才看到失败。提前把同一件事说清楚。
                return ImageGenResult(
                    ok=False,
                    provider=spec.key,
                    error="missing_model",
                    message=f"{spec.name} 未指定生图模型：请在「设置 → 文生图」填写图片模型（img_model）",
                )
            return ImageGenResult(ok=True, provider=spec.key, message=f"{spec.name} 文生图已就绪（模型 {model}）")

        base = self.base_url()
        if not base:
            return ImageGenResult(ok=False, provider=backend.key, message="未配置后端地址")
        try:
            _validate_image_base(base)
        except ValueError as exc:
            return ImageGenResult(ok=False, provider=backend.key, error="insecure_base", message=str(exc))

        try:
            resp = httpx.get(f"{base}{backend.health_path}", headers=self._headers(), timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - 探测失败要转成可展示文本
            return ImageGenResult(
                ok=False,
                provider=backend.key,
                error=f"{type(exc).__name__}: {exc}",
                message=f"连不上 {backend.label}（{base}）—— 请确认服务已启动、端口与地址正确",
            )

        if resp.status_code != 200:
            return ImageGenResult(
                ok=False,
                provider=backend.key,
                error=f"HTTP {resp.status_code}",
                message=f"{backend.label} 返回 HTTP {resp.status_code}"
                + ("（若后端启用了鉴权，请在设置中填写图片 API Key）" if resp.status_code in (401, 403) else ""),
            )

        models: List[str] = []
        if backend.models_path == backend.health_path and backend.models_parser is not None:
            # SD WebUI：一个接口同时充当健康探测与模型列表，直接用刚拿到的响应，省一次请求
            try:
                models = backend.models_parser(resp.json())
            except ValueError:
                models = []
        return ImageGenResult(
            ok=True,
            provider=backend.key,
            message=f"{backend.label} 可用（探测到 {len(models)} 个模型）" if models else f"{backend.label} 可用",
        )

    def list_models(self, timeout: float = 10.0) -> List[str]:
        """拉取后端可用的模型名列表（界面下拉框用）。

        失败时返回**空列表**而不是抛异常 —— 探测不到就让用户继续手填，
        不该因为"列不出来"就把设置页卡住。
        """
        spec = self._image_provider_spec()
        if spec is not None:
            if not spec.supports.image_generation:
                # 「能力以真实为准」：deepseek/kimi 等官方没有生图接口，
                # 若照样返回 [model_name()]，它会回退到 default_model，把文本模型名
                # （如 deepseek-v4-flash）当成"可选生图模型"展示 ⇒ 与能力声明矛盾。
                return []
            # AI 服务商不另发探测请求：直接给出内置的默认生图模型建议
            model = self.model_name()
            return [model] if model else []
        backend = self.backend()
        if backend is None or not backend.models_path or backend.models_parser is None:
            return []
        base = self.base_url()
        if not base:
            return []
        try:
            resp = httpx.get(f"{base}{backend.models_path}", headers=self._headers(), timeout=timeout)
            if resp.status_code != 200:
                return []
            return backend.models_parser(resp.json())
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[文生图] 拉取模型列表失败：{type(exc).__name__}: {exc}")
            return []

    # ------------------------------------------------------------ 生成

    def generate(
        self, prompt: str, negative_prompt: str = "", width: int | None = None, height: int | None = None
    ) -> Optional[bytes]:
        """生成图片，返回图片字节数据（兼容旧签名）。

        `width` / `height` 为 `None` 时**从配置取**（`img_width` / `img_height`）。
        需要失败原因时改用 `generate_result()` —— 本方法只保留 `last_error`。
        """
        result = self.generate_result(prompt, negative_prompt, width, height)
        return result.data if result.ok else None

    def generate_result(
        self, prompt: str, negative_prompt: str = "", width: int | None = None, height: int | None = None
    ) -> ImageGenResult:
        """生成图片并返回**结构化结果**（含失败原因）。界面用这个。"""
        started = time.perf_counter()
        provider = self.provider()

        def _fail(msg: str, err: str = "") -> ImageGenResult:
            self.last_error = err or msg
            return ImageGenResult(
                ok=False,
                provider=provider,
                elapsed_ms=(time.perf_counter() - started) * 1000,
                error=err,
                message=msg,
            )

        if not prompt or not prompt.strip():
            return _fail("提示词为空，无法生成")

        backend = self.backend()
        spec = self._image_provider_spec()
        if backend is None and spec is None:
            # 未启用/未知后端：**明确说明**，不要静默返回 None
            if provider == DISABLED_PROVIDER:
                return _fail("文生图未启用（当前设为 disabled），请在设置 → 文生图中选择后端")
            return _fail(f"未知的图片后端：{provider}")

        # 与 check_backend 同一口径：非本机地址必须 https，避免 API Key 明文外发。
        # 这里再校验一次是因为生成入口可能被脚本/接口直接调用，不经过 check_backend。
        base = self.base_url()
        if base:
            try:
                _validate_image_base(base)
            except ValueError as exc:
                return _fail(str(exc), "insecure_base")

        width = self._dimension(width, "img_width")
        height = self._dimension(height, "img_height")

        if spec is not None:
            if not spec.supports.image_generation:
                return _fail(self.unsupported_message(), "image_unsupported")
            data, error = self._generate_via_provider(spec, prompt, width, height)
            label = spec.name
            provider_key = spec.key
        else:
            if backend.key == "comfyui":
                data, error = self._generate_comfyui(prompt, negative_prompt, width, height)
            else:
                data, error = self._generate_sdapi(prompt, negative_prompt, width, height)
            label = backend.label
            provider_key = backend.key

        if not data:
            return _fail(f"{label} 生成失败：{error or '未返回图片数据'}", error)
        self.last_error = ""
        return ImageGenResult(
            ok=True,
            provider=provider_key,
            data=data,
            width=width,
            height=height,
            elapsed_ms=(time.perf_counter() - started) * 1000,
            message=f"{label} 生成成功（{width}×{height}）",
        )

    def _image_request_body(
        self, spec: ProviderSpec, model: str, prompt: str, width: int, height: int
    ) -> Dict[str, Any]:
        """按服务商的真实协议拼请求体（各家"尺寸 / 返回格式"字段名不同）。

        2026-12-24 逐家核对官方文档后的差异：

        | provider | 尺寸字段 | response_format | 备注 |
        |---|---|---|---|
        | openai | `size: "WxH"` | **不支持**（GPT Image 恒返回 b64） | 传了会 400 |
        | glm | `size: "WxH"` | 未定义 ⇒ 不传（响应只给 url） | |
        | qwen/dashscope | `size: "WxH"` | `b64_json` / `url` | 默认 url |
        | siliconflow | **`image_size`** | 未定义 ⇒ 不传（响应 `images[].url`） | |
        | together | **`width` / `height`** | 取值 **`base64`**（不是 `b64_json`） | |
        | ollama(实验) | `size` | `b64_json` | |

        判据来自 `spec.image_size_key` 与 `spec.key`，不是靠猜响应体。
        """
        size_key = getattr(spec, "image_size_key", "size") or "size"
        body: Dict[str, Any] = {"model": model, "prompt": prompt, "n": 1}
        if size_key == "width":
            body["width"] = int(width)
            body["height"] = int(height)
            body["response_format"] = "base64"
            return body
        body[size_key] = f"{width}x{height}"
        if spec.key in _NO_RESPONSE_FORMAT:
            # 这些家要么明确不支持该参数（OpenAI GPT Image 恒返回 b64，传了会 400），
            # 要么文档里根本没有这个字段（智谱只给 url、硅基流动只给 images[].url）
            return body
        body["response_format"] = "b64_json"
        return body

    def _generate_via_provider(self, spec: ProviderSpec, prompt: str, width: int, height: int):
        """通过 AI 服务商的文生图端点生成图片（各家 OpenAI 兼容 `images/generations`）。

        返回 `(data, error)`：
        - 请求体按 `_image_request_body` 逐家拼（尺寸字段与返回格式不同）；
        - 若服务端因 `response_format` 400（部分新型模型不接受），自动去掉它重试一次；
        - 响应既可返回 `b64_json`，也可返回 `url`（会再下载一次图片字节）；
          SiliconFlow 的 `{"images": [{"url": ...}]}` 形状由 `parse_image_payload` 统一处理。
        """
        base = self.base_url()
        if not base:
            return None, "未配置后端地址"
        model = self.model_name()
        if not model:
            return None, "未配置图片模型（img_model 或服务商内置生图模型）"
        if spec.auth != AuthStyle.NONE and not self._api_key(spec):
            return None, "未配置 API Key（请填写图片 API Key，或将图片后端设为 auto 跟随当前 AI 服务商）"
        url = spec.resolved_image_url(base)
        headers = self._provider_headers(spec)
        payload = self._image_request_body(spec, model, prompt, width, height)
        timeout = max(120.0, float(getattr(spec, "timeout", 180.0) or 180.0))
        try:
            resp = httpx.post(url, json=payload, headers=headers, timeout=timeout)
            if resp.status_code == 400 and "response_format" in str(getattr(resp, "text", "") or "").lower():
                retry_payload = dict(payload)
                retry_payload.pop("response_format", None)
                resp = httpx.post(url, json=retry_payload, headers=headers, timeout=timeout)
            if resp.status_code >= 400:
                detail = str(getattr(resp, "text", "") or "")[:200].strip()
                return None, f"HTTP {resp.status_code}" + (f"：{detail}" if detail else "")
            try:
                body = resp.json()
            except ValueError as exc:
                return None, f"文生图响应不是 JSON：{exc}"
        except Exception as exc:  # noqa: BLE001 - 主路径必须给出可展示原因
            logger.error(f"{spec.name} 生图失败: {exc}")
            return None, f"{type(exc).__name__}: {exc}"

        kind, value, error = parse_image_payload(body)
        if error:
            return None, error
        if kind == "b64":
            try:
                return base64.b64decode(value), ""
            except Exception as exc:  # noqa: BLE001
                return None, f"图片 base64 解码失败：{type(exc).__name__}: {exc}"
        try:
            # 图片 URL 一般是对象存储的签名链接，带上 Authorization 反而会被拒，故不传鉴权头
            content = _download_image(value)
            return content, ""
        except ValueError as exc:
            return None, f"下载生成图片失败：{exc}"
        except Exception as exc:  # noqa: BLE001
            return None, f"下载生成图片失败：{type(exc).__name__}: {exc}"

    def _generate_comfyui(self, prompt, negative_prompt, width, height):
        """通过 ComfyUI 生成图片。

        返回 `(data, error)` —— 出错时 err 是可展示的说明，而不是一个裸 `None`。
        """
        api_base = self.base_url()
        model = self.model_name()
        if not api_base:
            return None, "未配置后端地址"
        if not model:
            return None, "未选择模型（Checkpoint 文件名）"

        try:
            workflow = {
                "3": {
                    "class_type": "KSampler",
                    "inputs": {
                        "seed": int(time.time()) % (2**32),
                        "steps": 25,
                        "cfg": 7.0,
                        "sampler_name": "euler",
                        "scheduler": "normal",
                        "denoise": 1.0,
                        "model": ["4", 0],
                        "positive": ["6", 0],
                        "negative": ["7", 0],
                        "latent_image": ["5", 0],
                    },
                },
                "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": model}},
                "5": {"class_type": "EmptyLatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
                "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["4", 1]}},
                "7": {
                    "class_type": "CLIPTextEncode",
                    "inputs": {"text": negative_prompt or "low quality, blurry, deformed", "clip": ["4", 1]},
                },
                "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
                "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "novel_img", "images": ["8", 0]}},
            }

            resp = httpx.post(f"{api_base}/prompt", json={"prompt": workflow}, headers=self._headers(), timeout=10)
            resp.raise_for_status()
            prompt_id = resp.json()["prompt_id"]

            # 轮询等待完成（ComfyUI 是异步队列，没有同步返回的接口）
            for _ in range(240):  # 最多等 4 分钟
                time.sleep(1)
                hist_resp = httpx.get(f"{api_base}/history/{prompt_id}", headers=self._headers(), timeout=5)
                if hist_resp.status_code != 200:
                    continue
                try:
                    history = hist_resp.json()
                except ValueError:
                    # 轮询期间后端可能正忙/重启，返回了非 JSON 的半成品响应：
                    # 这是瞬时状态，继续下一轮；若直接抛出会被外层当成"生成失败"
                    # 提前终止，把本来能成功的任务判死。
                    continue
                if not isinstance(history, dict):
                    continue
                outputs = (history.get(prompt_id) or {}).get("outputs", {})
                if "9" in outputs:
                    img_info = outputs["9"]["images"][0]
                    img_resp = httpx.get(
                        f"{api_base}/view",
                        params={
                            "filename": img_info["filename"],
                            "subfolder": img_info.get("subfolder", ""),
                            "type": img_info["type"],
                        },
                        headers=self._headers(),
                        timeout=10,
                    )
                    # 必须检查状态码：/view 返回 404/500 时 body 是一段 JSON/HTML 错误文本，
                    # 旧实现直接 `return img_resp.content, ""`，于是错误页被当成 PNG
                    # 落盘（result.ok=True，文件打不开），把失败伪装成成功。
                    if img_resp.status_code != 200:
                        return None, f"下载 ComfyUI 生成图失败：HTTP {img_resp.status_code}"
                    if not img_resp.content:
                        return None, "下载 ComfyUI 生成图失败：响应为空"
                    return img_resp.content, ""
            return None, "等待生成结果超时（4 分钟）—— 后端可能排队过长或模型加载失败"
        except KeyError as exc:
            return None, f"ComfyUI 响应缺少字段 {exc}（可能是工作流节点不兼容）"
        except Exception as exc:  # noqa: BLE001 - 主路径必须给出可展示原因
            logger.error(f"ComfyUI生成失败: {exc}")
            return None, f"{type(exc).__name__}: {exc}"

    def _generate_sdapi(self, prompt, negative_prompt, width, height):
        """通过 SD WebUI API 生成图片。返回 `(data, error)`。"""
        api_base = self.base_url()
        if not api_base:
            return None, "未配置后端地址"
        try:
            resp = httpx.post(
                f"{api_base}/sdapi/v1/txt2img",
                json={
                    "prompt": prompt,
                    "negative_prompt": negative_prompt or "low quality, blurry",
                    "width": width,
                    "height": height,
                    "steps": 25,
                    "cfg_scale": 7.0,
                    "sampler_name": "Euler a",
                },
                headers=self._headers(),
                timeout=180,
            )
            resp.raise_for_status()

            images = resp.json().get("images", [])
            if images:
                return base64.b64decode(images[0]), ""
            return None, "接口未返回 images 字段"
        except Exception as exc:  # noqa: BLE001
            logger.error(f"SD API生成失败: {exc}")
            return None, f"{type(exc).__name__}: {exc}"

    # ------------------------------------------------------------ 落盘

    def save_image(self, img_data: bytes, save_dir: Path, name: str) -> Path:
        """保存图片到 `<save_dir>/images/<name>.png`。

        `name` 一律经 `storage.safe_filename` 清洗后再拼路径：它常来自提示词文件名
        （`scene_prompts/ch0001_xxx.txt` 的 stem），也可能是调用方传入的任意名字。
        不清洗时含 `/`、`\\`、`..` 或 Windows 保留名（CON 等）会写到 `images/` 之外
        或直接抛 `OSError` —— 图片是用户要的产物，路径安全不该靠调用方自觉。

        Returns:
            实际落盘路径（文件名可能因清洗而与入参不同）。
        """
        img_dir = Path(save_dir) / "images"
        img_dir.mkdir(parents=True, exist_ok=True)
        filepath = img_dir / f"{safe_filename(name)}.png"
        with open(filepath, "wb") as f:
            f.write(img_data)
        return filepath

    def generate_to_novel(
        self,
        prompt: str,
        novel_dir: Path,
        name: str,
        negative_prompt: str = "",
        width: int | None = None,
        height: int | None = None,
    ) -> ImageGenResult:
        """生成并直接存进作品目录（界面按钮的调用逻辑）。

        "生成 + 落盘"合成一个动作，是因为界面要的就是"给我一张能看的图"；
        拆成两步会让调用方各自重复一遍路径拼接与错误处理。
        """
        result = self.generate_result(prompt, negative_prompt, width, height)
        if not result.ok or not result.data:
            return result
        try:
            result.path = self.save_image(result.data, Path(novel_dir), name)
            result.message += f"，已保存到 {result.path.name}"
        except OSError as exc:
            result.ok = False
            result.error = f"{type(exc).__name__}: {exc}"
            result.message = f"图片已生成但保存失败：{exc}"
        return result
