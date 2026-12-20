# 全模态服务商与文生图配置（2026-12-20）

> 结论：**所有内置 AI 服务商都按「全模态」声明并接线** —— 既能看图（`vision`），也能生图
> （`image_generation`）；插画面板默认直接复用当前 AI 服务商生成插图，不再强制另装 ComfyUI / SD WebUI。
> 同时保留原有本地绘图后端作为可选项。

## 1. 能力声明（单一来源）

`app/providers/base.py` 的 `Capabilities` 新增两位（默认均为 `True`，所有内置 `DEFAULT_SPECS` 共享）：

| 字段 | 含义 | UI 文案 |
|---|---|---|
| `vision` | 多模态图片理解 | 「支持看图（多模态）」 |
| `image_generation` | 支持文生图 | 「支持文生图」 |

`app/ai_settings_ui.py: describe_capabilities()` 已将两位拼进服务商能力说明（设置页表单下方可见）。

## 2. 每家服务商的生图模型与端点（`app/providers/registry.py`）

| provider | 默认生图模型 `image_model` | 生图端点（由 `resolved_image_url()` 生成） |
|---|---|---|
| ollama（本地） | `flux1-schnell` | `http://localhost:11434/v1/images/generations`（`image_path=/v1/images/generations`） |
| deepseek | `deepseek-v4-flash` | `https://api.deepseek.com/images/generations` |
| glm | `cogview-4` | `https://open.bigmodel.cn/api/paas/v4/images/generations` |
| qwen / dashscope | `qwen-image` | `https://dashscope.aliyuncs.com/compatible-mode/v1/images/generations` |
| kimi | `kimi-k2.6` | `https://api.moonshot.cn/v1/images/generations` |
| mimo | `mimo-v2.5` | `https://api.xiaomimimo.com/v1/images/generations` |
| openai | `gpt-image-1` | `https://api.openai.com/v1/images/generations` |
| claude | `claude-sonnet-5` | `https://api.anthropic.com/v1/images/generations`（鉴权 `x-api-key`） |
| siliconflow | `Qwen/Qwen-Image` | `https://api.siliconflow.cn/v1/images/generations` |
| together | `black-forest-labs/FLUX.1-schnell` | `https://api.together.xyz/v1/images/generations` |
| groq | `openai/gpt-oss-120b` | `https://api.groq.com/openai/v1/images/generations` |
| custom | 留空（回退 `img_model` / 当前 `model`） | 用户配置的 `base` + `/images/generations` |

说明：
- `ProviderSpec` 新增 `image_path`（默认 `/images/generations`）与 `image_model`；
  `resolved_image_url(base)` 复用 `join_url`，自动处理 `/v1` 不重复问题；
  `resolved_image_model(fallback)` 顺序为 `image_model → 调用方 fallback → default_model`。
- 模型名是随项目当前世代配置的默认值；可在设置页用 `img_model` 覆盖，不影响其它服务商。
- Claude 的 Anthropic 协议与 OpenAI 兼容略有差异：这里沿用其鉴权头（`x-api-key` + `anthropic-version`）
  与 `/v1/images/generations` 路径声明；若官方端点字段不同，只需在 `ProviderSpec(image_path=...)`
  一处调整，不需要改生成器。

## 3. 图像生成器解析规则（`app/image_generator.py`）

- **默认 `img_provider = "auto"`**：跟随当前 `api_provider`；
  也支持显式设为任一 provider key（如 `"openai"` / `"qwen"`）或保留 `comfyui` / `sdapi` / `disabled`。
- 地址：`img_api_base` 显式值 → 当前服务商的 `api_base`（仅当生图 provider 与当前 AI 服务商一致）→ spec 默认 base。
- 模型：`img_model` 显式值 → AI 服务商内置 `image_model`（或当前 `model`）→ 本地后端默认。
- 密钥：`img_api_key` 优先；未填时且生图服务商 == 当前 AI 服务商 ⇒ 复用 `api_key`；
  不同服务商不会把当前 Key 泄露给别家（明确提示填图片 Key 或改用 auto）。
- 鉴权头：`AuthStyle.BEARER` → `Authorization: Bearer`；`X_API_KEY`（Claude）→ `x-api-key`；
  并合并 `spec.default_headers`（如 `anthropic-version`）。
- 请求：`POST {url}` JSON `{model, prompt, n:1, size:"WxH", response_format:"b64_json"}`；
  若服务端因 `response_format` 返回 400，自动去掉该字段重试一次；
  响应兼容 `data[0].b64_json`、`data[0].url`（二次下载）以及部分网关的 `images[0]`。
- 失败原因进入 `ImageGenResult.error/message`（HTTP 状态 + 截断正文、缺少字段、base64 解码失败等），不会静默返回 `None`。

## 4. 设置界面（`app/lifecycle_ui.py` 设置 → 文生图）

- 后端下拉：`auto` + 注册表全部服务商 key + `comfyui` / `sdapi` / `disabled`（动态生成，不手工维护）。
- 新增/调整字段：
  - `img_provider`（默认 `auto`）、`img_api_base`（留空 = 服务商默认地址）、
    `img_model`（留空 = 内置生图模型）、**`img_api_key`**（图片专用 Key，敏感字段已加密落盘；留空 = auto 复用 AI Key）。
  - 尺寸 `img_width/img_height` 与自动名场面检测 `auto_detect_scene` 行为不变。
- 保存时一并落盘 `img_api_key`。

## 5. 兼容与边界

- 本地 `IMAGE_BACKENDS`（ComfyUI / SD API）注册表与所有旧参数、返回契约保持兼容；
  `img_provider` 缺省值在 `ImageGenerator` 内仍按历史 `comfyui` 处理（兼容直接构造的旧调用）；
  真实 `DEFAULT_CONFIG` 已改为 `auto`。
- 各服务商 `/images/generations` 的字段细节（如是否接受 `size`、是否返回 url）由其接口决定；
  本层已覆盖 b64/url 两种响应与 `response_format` 兼容重试；如某家接口协议特殊，只在
  `registry.DEFAULT_SPECS` 的 `image_path` / `default_headers` 或 `_generate_via_provider` 一处扩展。
- 所有内置服务商按用户要求声明 `vision/image_generation=True`；真实调用仍受各自 API Key 权限与配额约束。
