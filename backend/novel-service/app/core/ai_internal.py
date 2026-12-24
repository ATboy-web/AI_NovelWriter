"""novel-service → ai-service 内部调用的公共辅助。

背景：ai-service 默认 `ENABLE_AUTH=true`，内部调用不带 `X-API-Key` 会被 401；
同时默认地址此前硬编码 `http://localhost:8001`，容器内指向自身。
所有 manager 统一从这里取地址与请求头。
"""

from __future__ import annotations

import os
from typing import Dict

from .config import settings


def default_ai_service_url() -> str:
    """默认 AI 服务地址：优先读配置 AI_SERVICE_URL（容器内 http://ai-service:8001）。"""
    return settings.AI_SERVICE_URL or "http://localhost:8001"


def ai_service_headers() -> Dict[str, str]:
    """内部调用 ai-service 的认证头（取第一个 API Key，兼容 `key:level` 写法）。"""
    raw = getattr(settings, "API_KEYS", "") or os.getenv("API_KEYS", "")
    first_key = next((item.strip().split(":")[0].strip() for item in raw.split(",") if item.strip()), "")
    return {"X-API-Key": first_key} if first_key else {}
