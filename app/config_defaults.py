"""配置默认值与字段名单（**纯常量**，不依赖任何其它 app 模块）。

## 为什么单独成一个模块

`config` 与 `secure_config` 原本互相 import：`secure_config` 在模块级取这 4 个常量，
`config` 又在函数内延迟导入 `SecureConfig` —— 形成 latent 环（当前不炸，
但只要有人把那条延迟导入提到模块级，立刻变 `ImportError`）。

把"纯数据"下移到本模块后，依赖变成单向：

    config ──▶ config_defaults ◀── secure_config
       └──────────────▶ secure_config（延迟，方向不变）

`config` 仍**原样 re-export** 这些名字，`from app.config import DEFAULT_CONFIG`
等既有写法全部保持可用。

## 改动这里要连带检查

- `config.py` 的 re-export 列表
- `secure_config` 的字段名单（`SENSITIVE_CONFIG_FIELDS` 决定哪些键加密落盘）
"""

from __future__ import annotations

#: 默认配置（单一定义，避免重复）
DEFAULT_CONFIG = {
    # ---- AI 连接参数（会进 Profile）----
    "api_provider": "ollama",
    "api_key": "",
    "api_base": "http://localhost:11434",
    "model": "qwen2.5:14b",
    "max_tokens": 4096,
    "temperature": 0.8,
    "context_window": 32000,
    "thinking_enabled": True,
    "reasoning_effort": "high",
    "timeout": 600.0,
    "connect_timeout": 10.0,
    "max_retries": 3,
    # 并发控制（2027-01，适配七牛等限流平台）：
    # `max_concurrency` 同时允许在飞的请求数（0=不限制；默认 1=串行，最稳）
    # `request_interval` 相邻请求的最小间隔秒数（0=不间隔），用于压低 RPM/TPM
    "max_concurrency": 1,
    "request_interval": 0.0,
    "balance_url": "",
    "balance_total_path": "",
    "balance_currency_path": "",
    # ---- 非 AI 参数（扁平存放）----
    # ❗ 历史审计曾移除两个**声明了却完全没有对应功能**的键：
    #   - `auto_save`：章节保存是无条件执行的（`chapter_ui` 里没有读这个键做分支），
    #     所以它既不能开也不能关。**保持移除**。
    #   - `theme`：v3.4（2026-11-20 UI 改版）起**重新启用且真实接线** ——
    #     设置对话框「高级」页有主题选择控件，`theme_switch.switch_theme`
    #     据此换肤并持久化；取值见 `app/theme_system.py`（shadcn/cyberpunk/wasteland/mechapunk；2026-12-20 起默认为 shadcn）。
    #     旧文件里的遗留值（如 "light"）由 normalize_theme 回落默认，不会报错。
    # 配置读取用 `.get(key, default)`，旧配置文件里多出来的键会被忽略。
    "theme": "shadcn",
    "adult_content": False,
    "edge_content": False,
    # 文生图：默认 auto = 跟随当前 AI 服务商；但**只有真实提供生图接口的服务商**才会被采纳
    # （openai/glm/qwen/dashscope/siliconflow/together + 实验性 ollama/custom；deepseek/kimi/mimo/claude/groq
    # 官方无生图接口，会得到 image_unsupported 提示，见 docs/MULTIMODAL_PROVIDERS.md）。
    # 也仍可显式设为 comfyui / sdapi / 任一服务商 key / disabled。base/model 留空时按所选服务商默认值取。
    "img_provider": "auto",
    "img_api_base": "",
    "img_model": "",
    "img_width": 1024,
    "img_height": 1024,
    "auto_detect_scene": True,
    # ---- 质量门与文风体检（2026-12，W3/W6/W9）----
    # 文风体检（确定性检测，不调模型）：开关 / 是否让 critical 级阻断生成 /
    # 按题材覆盖阈值（{"都市": {"dialog_ratio_min": 0.5}, ...}，空 = 用语言默认值）
    "prose_lint_enabled": True,
    "prose_lint_block": False,
    "prose_lint_genre_thresholds": {},
    # 审校模式：`free` = 只看模型分（默认，保持创作自由）；
    # `industrial` = 模型分与综合分（fitness）都要过，并由 `review_max_rounds` 封顶
    "review_mode": "free",
    "review_fitness_threshold": 0.72,
    "review_max_rounds": 3,
    # 智能体工具调用轮次上限（防失控循环；超过后终止本轮并记诊断）
    "max_tool_rounds": 30,
    # 连续性检查阈值（W1/W2，可由 `consistency_genre_thresholds` 按题材覆盖）：
    # `max_idle` = 伏笔沉睡超几章提示；`absent_core_gap` / `absent_other_gap` =
    # 核心 / 其他角色连续几章未在时间线出场提示。数值与 `app.domain` 常量同源
    # （`test_consistency_policy.py` 断言两处不漂移）。
    "consistency_max_idle": 3,
    "consistency_absent_core_gap": 8,
    "consistency_absent_other_gap": 12,
    "consistency_genre_thresholds": {},
}

#: 需要加密落盘的字段（单一来源：SecureConfig 与 config 共用，避免两处定义漂移）
SENSITIVE_CONFIG_FIELDS = ("api_key", "img_api_key", "secret_key")

#: 加密密钥在配置文件中的存放键（多 Profile 结构）
AI_KEYS_FIELD = "ai_keys"

#: 未指定档案时使用的默认档案名
DEFAULT_PROFILE_NAME = "default"

__all__ = [
    "AI_KEYS_FIELD",
    "DEFAULT_CONFIG",
    "DEFAULT_PROFILE_NAME",
    "SENSITIVE_CONFIG_FIELDS",
]
