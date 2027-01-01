"""思考模式适配器：glm / qwen / kimi / deepseek 的特殊 thinking 参数（v3 §3.2）。

这些 provider 在**协议上**都是 OpenAI 兼容（chat_path、鉴权、响应结构都一样），
唯一差异是"如何开启思考模式"以及"开启后是否允许 temperature"。
把这部分抽成 `THINKING_STYLES` 里的一串构造函数，就避免为每家写一份 adapter：

| 风格 | provider | 请求体差异 |
|---|---|---|
| `deepseek` | DeepSeek | `thinking={"type":"enabled"}` + `reasoning_effort`；思考时**移除** `temperature` |
| `glm` | 智谱 GLM | `thinking={"type":"enabled"}`；`reasoning_effort` 仅 5.2/5.1 支持；思考时 `temperature` **强制 1.0** |
| `qwen` | 通义千问 | `enable_thinking=True` + `thinking_budget`（默认取 max_tokens 的一半） |
| `kimi` | Kimi | `thinking={"type":"enabled","keep":"all"}`；思考时移除 `temperature`；`k2.7` **不接受** thinking 参数 |
| `qiniu` | 七牛云 AI | 按模型族分流：`qwen*` 用 `enable_thinking` + `thinking_budget`；其余（`deepseek/…`、`qiniu/conatus-free` 等）用 `thinking={"type": …}`（实测七牛默认开启思考，必须显式 disabled） |
| `""` | openai 等 | 无思考模式（即使 UI 打开也不发送未定义字段） |

⚠️ 关键约定：**小于 1000 max_tokens 时一律关闭思考** —— 否则思考过程会把
本就不多的 token 预算耗尽，`content` 为空（旧实现已有的保护，必须保留）。

🔴 **「关闭」必须是显式的**（2026-11-19 修正，踩过一次）：
DeepSeek 文档写明「省略 `thinking` 或传 `null` 时，模式由 `reasoning_effort` 决定；
两者都未提供 ⇒ **默认开启思考**」。所以"不发送开启参数"**不等于**关闭 ——
必须发送 `thinking={"type":"disabled"}`（qwen 为 `enable_thinking=false`）。
上一版只做了"不发送 enabled"，结果正文分段与评审仍被思考吃光预算
（实测 `reasoning_len=5948/6086`，`finish=length`，`content` 为空）。
"""

from __future__ import annotations

from .base import ChatRequest
from .openai_compat import OpenAICompatAdapter

__all__ = [
    "ReasoningAdapter",
    "THINKING_DISABLERS",
    "THINKING_STYLES",
    "apply_thinking_disable",
    "apply_thinking_style",
]

#: 低于该 max_tokens 时禁用思考模式
THINKING_MIN_TOKENS = 1000


def _style_deepseek(body: dict, req: ChatRequest) -> None:
    body["thinking"] = {"type": "enabled"}
    body["reasoning_effort"] = req.reasoning_effort
    # 思考模式下不支持 temperature
    body.pop("temperature", None)


def _glm_supports_reasoning_effort(model: str) -> bool:
    """GLM-5.1 及以上（5.2 / 5.3 …）支持 `reasoning_effort`。

    #12：旧实现用 `"5.2" / "5.1" in model_lower` 做**子串**匹配 ——
    既会漏掉 `glm-5.3`（当前默认模型），又会被 `glm-5.10` 这类版本号误伤。
    这里按真正的版本号比较：取 `glm-` 之后的 `主.次` 数字段，与 `(5, 1)` 比。
    """
    lower = (model or "").lower()
    if "glm" not in lower:
        return False
    tail = lower.split("glm", 1)[1]
    i = 0
    while i < len(tail) and not tail[i].isdigit():
        i += 1
    digits = ""
    seen_dot = False
    for ch in tail[i:]:
        if ch.isdigit():
            digits += ch
        elif ch == "." and not seen_dot:
            seen_dot = True
            digits += "."
        else:
            break
    if not digits or digits.startswith(".") or digits.endswith("."):
        return False
    parts = digits.split(".")
    try:
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 else 0
    except ValueError:
        return False
    return (major, minor) >= (5, 1)


def _style_glm(body: dict, req: ChatRequest) -> None:
    body["thinking"] = {"type": "enabled"}
    # 仅 GLM-5.1 及以上支持 reasoning_effort
    if _glm_supports_reasoning_effort(req.model):
        body["reasoning_effort"] = req.reasoning_effort
    # GLM 思考模式下 temperature 必须为 1.0
    body["temperature"] = 1.0


def _style_qwen(body: dict, req: ChatRequest) -> None:
    body["enable_thinking"] = True
    # 思考 token 预算默认取 max_tokens 的一半
    body["thinking_budget"] = req.max_tokens // 2


def _disable_deepseek(body: dict, req: ChatRequest) -> None:
    # 显式关闭：省略该字段会被服务端当作"默认开启"
    body["thinking"] = {"type": "disabled"}
    # reasoning_effort 在 disabled 下会被忽略，但仍移除以免个别网关按它判定
    body.pop("reasoning_effort", None)


def _disable_glm(body: dict, req: ChatRequest) -> None:
    body["thinking"] = {"type": "disabled"}
    body.pop("reasoning_effort", None)


def _disable_qwen(body: dict, req: ChatRequest) -> None:
    # 通义的开关是布尔字段，没有 type 子结构
    body["enable_thinking"] = False
    body.pop("thinking_budget", None)


def _style_kimi(body: dict, req: ChatRequest) -> None:
    # kimi-k2.7-code 始终思考，不接受 thinking 参数
    if "k2.7" in (req.model or "").lower():
        return
    body["thinking"] = {"type": "enabled", "keep": "all"}
    body.pop("temperature", None)


def _disable_kimi(body: dict, req: ChatRequest) -> None:
    """关闭 kimi 思考。

    #12：`k2.7` 不接受 `thinking` 参数（开了会 400），关闭路径也不能照搬 glm
    的 `thinking={"type":"disabled"}` —— 否则"关闭思考"反而变成一条非法字段。
    对这类模型直接不写字段即可（它本来就是常开思考，由模型自身决定）。
    """
    if "k2.7" in (req.model or "").lower():
        return
    body["thinking"] = {"type": "disabled"}
    body.pop("reasoning_effort", None)


# ---------------------------------------------------------------- 七牛云（聚合平台）

#: 2027-01 实测（api.qnaigc.com）：
#: - `qiniu/conatus-free` 与 `deepseek/deepseek-v4.1-flash-1214` **省略 thinking 字段时默认开启思考**，
#:   16 token 预算全被 `reasoning_content` 吃光、`content` 为空；只有显式
#:   `thinking={"type":"disabled"}` 才会直接出正文；
#: - `qwen/qwen3.7-max` 不认 `thinking` 字段（传 disabled 仍在思考），只认
#:   `enable_thinking=false`（`reasoning_len=0`）。
#: 因此七牛不能照搬 deepseek 或 qwen 的单一样板，必须按模型族分支。


def _qiniu_is_qwen(model: str) -> bool:
    return "qwen" in (model or "").lower()


def _style_qiniu(body: dict, req: ChatRequest) -> None:
    if _qiniu_is_qwen(req.model):
        body["enable_thinking"] = True
        body["thinking_budget"] = req.max_tokens // 2
    else:
        # 不附带 reasoning_effort：七牛文档只声明 thinking 开关（各模型对 effort 支持不一）
        body["thinking"] = {"type": "enabled"}


def _disable_qiniu(body: dict, req: ChatRequest) -> None:
    if _qiniu_is_qwen(req.model):
        body["enable_thinking"] = False
        body.pop("thinking_budget", None)
    else:
        body["thinking"] = {"type": "disabled"}
        body.pop("reasoning_effort", None)


THINKING_STYLES = {
    "deepseek": _style_deepseek,
    "glm": _style_glm,
    "qwen": _style_qwen,
    "kimi": _style_kimi,
    "qiniu": _style_qiniu,
}


#: 关闭思考的写法。**凡 `THINKING_STYLES` 里有的风格都必须在这里出现**，
#: 否则该家的"关闭"仍然是空操作（向服务端默认值投降）。
THINKING_DISABLERS = {
    "deepseek": _disable_deepseek,
    "glm": _disable_glm,
    "qwen": _disable_qwen,
    "kimi": _disable_kimi,
    "qiniu": _disable_qiniu,
}


def apply_thinking_disable(style: str, body: dict, req: ChatRequest) -> dict:
    """就地写入"关闭思考"参数，返回同一个 dict。"""
    disable = THINKING_DISABLERS.get(style)
    if disable is not None:
        disable(body, req)
    return body


def apply_thinking_style(style: str, body: dict, req: ChatRequest) -> dict:
    """按风格名就地修改请求体，返回同一个 dict（便于链式使用）。"""
    builder = THINKING_STYLES.get(style)
    if builder is None:
        return body
    builder(body, req)
    return body


class ReasoningAdapter(OpenAICompatAdapter):
    """在 OpenAI 兼容请求体上叠加思考模式参数。"""

    def build_request(self, req: ChatRequest):
        # 小请求禁用思考（避免思考过程耗尽 token 导致 content 为空）
        thinking = req.thinking_enabled
        if thinking and req.max_tokens < THINKING_MIN_TOKENS:
            thinking = False

        request = req if thinking == req.thinking_enabled else _clone_with_thinking(req, thinking)
        prepared = super().build_request(request)
        style = self.spec.thinking_style
        if thinking:
            apply_thinking_style(style, prepared.json_body, request)
        else:
            # 🔴 必须显式禁用：省略 thinking 字段会被服务端按 reasoning_effort
            # 或"默认开启"处理（DeepSeek 文档明文如此）。这里覆盖两种情况：
            #   - 调用方本来就要求关闭；
            #   - max_tokens 太小被上面强制关闭。
            apply_thinking_disable(style, prepared.json_body, request)
        return prepared


def _clone_with_thinking(req: ChatRequest, thinking: bool) -> ChatRequest:
    return ChatRequest(
        req.model,
        req.messages,
        req.system,
        req.max_tokens,
        req.temperature,
        thinking,
        req.reasoning_effort,
        req.stream,
        req.extra,
    )
