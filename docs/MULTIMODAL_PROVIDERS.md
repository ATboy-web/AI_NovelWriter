# 全模态与文生图配置（2026-12-24 逐家复核版）

> **本文档已修正前一版"全部内置服务商都全模态"的错误结论。**
> 2026-12-24 按各家**官方 API 文档**逐条核对后的结论：
> **看图（vision）确实各家都有；但真正提供文生图接口的只有 6 家 + 2 个边缘入口。**
> 代码已按真实能力声明（`Capabilities.image_generation` 默认 `False`），
> 选了不支持的服务商时**在发请求前就给出可操作提示**，而不是让用户等一个 404。

## 1. 逐家核实结果

| provider | 图片理解 `vision` | 文生图 | 官方生图模型（本轮核实） | 尺寸字段 / 返回格式 |
|---|---|---|---|---|
| `openai` | 是 | ✅ `/v1/images/generations` | `gpt-image-2.5-flare`（**`gpt-image-1` 已于 2026-10-23 下线**） | `size: "WxH"`；**不支持** `response_format`（恒返回 b64） |
| `glm`（智谱） | 是 | ✅ `/api/paas/v4/images/generations` | `glm-image`（备选 `cogview-4-250304` / `cogview-4` / `cogview-3-flash`） | `size: "WxH"`；无 `response_format`，响应只给 `data[].url` |
| `qwen`（通义千问） | 是 | ✅ `/compatible-mode/v1/images/generations` | `qwen-image-3.0-pro`（`qwen-image-3.0` / `2.1-pro` / `2.1-turbo`） | `size: "WxH"`；`response_format: b64_json` |
| `dashscope`（百炼兼容） | 是 | ✅ 同上（同源入口） | `qwen-image-3.0-pro` | 同上 |
| `siliconflow`（硅基流动） | 是 | ✅ `/v1/images/generations` | `Qwen/Qwen-Image`（另有 Kolors / MOSS-Image） | **`image_size`**（不是 `size`）；响应是 **`{"images":[{"url":...}]}`**，无 `data[]` |
| `together` | 是 | ✅ `/v1/images/generations` | `black-forest-labs/FLUX.1-schnell`（FLUX.1 dev/pro、FLUX 2、Kontext） | **`width` / `height`**（整数）；`response_format: "base64"`（不是 `b64_json`） |
| `ollama`（本地） | 是（llava 等） | ⚠️ 仅实验特性 | `z-image`（需支持 images 的构建；旧写的 `flux1-schnell` 不是 ollama 内模型名） | `size`；`response_format: b64_json` |
| `custom` | 用户自定 | ✅ 可选（OpenAI 兼容） | 用户填 `img_model` | 默认 `size` |
| `deepseek` | 是（`input_modalities: text+image`） | ❌ **无** | — 官方 `output_modalities` 只有 `text`，无 `images/*` 端点 | — |
| `kimi`（月之暗面） | 是 | ❌ **无** | — 只有 chat / 视觉理解 / 文件 | — |
| `mimo`（小米） | 是（全模态理解） | ❌ **无** | — 平台只有文本 + ASR/TTS | — |
| `claude`（Anthropic） | 是 | ❌ **无** | — API 只接受图片输入，不产出图片 | — |
| `groq` | 是 | ❌ **无** | — 11 个模型全是文本/语音 | — |

> 说明：`ollama` 的生图是上游实验分支（`z-image` ~12GB 显存），**不是**所有安装都有，
> 因此代码里声明 `image_generation=True` 但 `note` 明确标注"实验特性"。生产环境建议用上面 6 家。
> `custom` 保留 `True`（用户自己填的兼容网关，可能就是生图服务）。

## 2. 能力声明（单一来源）

`app/providers/base.py`：

| 字段 | 默认 | 含义 | UI 文案（`ai_settings_ui.describe_capabilities`） |
|---|---|---|---|
| `vision` | `True` | 能读懂图片输入 | 「支持看图（多模态）」／「仅文本」 |
| `image_generation` | **`False`** | 有真实文生图接口 | 「支持文生图」／「不支持文生图」 |

`app/providers/registry.py` 的 `DEFAULT_SPECS` 里，只有上表 ✅ 的 6 家 + `ollama` / `custom`
显式传 `supports=_caps(..., image_generation=True)`；其余 5 家不传（取默认 `False`）。

## 3. 请求体按家拼装（`ImageGenerator._image_request_body`）

| 判据 | 产出字段 |
|---|---|
| `spec.image_size_key == "width"`（Together） | `width` / `height` / `response_format="base64"` |
| `spec.key in ("openai","glm","siliconflow")` | `{size 或 image_size}`，**不传** `response_format` |
| 其余（qwen / dashscope / ollama / custom） | `{size}` + `response_format="b64_json"` |

附加容错：
- 若服务端因 `response_format` 返回 400，自动去掉该字段重试一次（兼容新老网关）。
- 响应解析统一走 `parse_image_payload`，支持：
  - `{"data":[{"b64_json":...}]}`、`{"data":[{"url":...}]}`
  - `{"images":[{"url":...}]}`（硅基流动，**元素是对象而非字符串**）
  - `{"images":["<base64>"]}`（部分兼容网关）
  - 下载 `url` 时不带 `Authorization`（对象存储签名链接带鉴权头反而会被拒）。

## 4. 不支持时的行为（本轮新增）

`ImageGenerator.unsupported_message()` / `check_backend()` / `generate_result()`：

- `spec.supports.image_generation is False` ⇒ `check_backend()` 返回
  `ImageGenResult(ok=False, error="image_unsupported", message=...)`；
  `generate_result()` 在**发 HTTP 请求之前**直接失败并给出可操作提示
  （提示改选哪 6 家、或改用 ComfyUI/SD API、或设 `disabled`）。
- 因此 `img_provider="auto"` 在当前 AI 是 deepseek 时不会静默发一次注定 404 的请求。

## 5. 设置界面（`app/lifecycle_ui.py` 设置 → 文生图）

- 后端下拉：`auto` + 注册表全部服务商 key + `comfyui` / `sdapi` / `disabled`（动态生成）。
- 字段：`img_provider`（默认 `auto`）、`img_api_base`（留空 = 服务商默认地址）、
  `img_model`（留空 = 内置生图模型）、`img_api_key`（图片专用 Key，敏感加密落盘；留空 = auto 复用 AI Key）、
  `img_width` / `img_height`、`auto_detect_scene`。
- 文案已改为明示「真实支持文生图: openai / glm / qwen / dashscope / siliconflow / together」
  与「无生图接口: deepseek / kimi / mimo / claude / groq」。

## 6. 复现本次核实的最省办法

```bash
# 1) 看当前配置的服务商能不能列模型（key 无效会直接 401，说明本机验证不了真实生图）
# 2) 逐家看官方文档：/images/generations 是否存在、模型名、尺寸字段、响应形状
# 3) 有 key 时打一次最小请求（prompt 用一个词），看返回是 data[].b64 / data[].url / images[].url
```

本次本机探针（`_probe_image_caps.py`）结果：本机 `api_provider=deepseek` 的 key 返回
`401 Authentication Fails`（key 已失效），所以只能用官方文档 + 无鉴权探测交叉核实，结论如上表。
