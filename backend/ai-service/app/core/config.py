"""
AI模型服务配置文件
"""

import os
import secrets
from typing import Annotated, List, Optional

from loguru import logger
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode


def _parse_cors_origins(value: object) -> list[str]:
    """把 CORS_ORIGINS 统一成列表。

    pydantic-settings 对 `List[str]` 环境变量默认只接受 JSON 数组，
    而运维更习惯写逗号分隔（`http://a,http://b`），后者会让 Settings 初始化
    直接抛 SettingsError、整个服务起不来。这里两种写法都接受。
    """
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        if raw.startswith("["):
            import json

            try:
                parsed = json.loads(raw)
            except (ValueError, TypeError):
                parsed = None
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed if str(item).strip()]
        return [item.strip() for item in raw.split(",") if item.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


class Settings(BaseSettings):
    """应用配置"""

    # 基础配置
    APP_NAME: str = "AI模型服务"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = Field(default=False, env="DEBUG")
    ENV: str = Field(default="development", env="APP_ENV")
    HOST: str = "0.0.0.0"
    PORT: int = 8001
    WORKERS: int = 1

    @property
    def is_production(self) -> bool:
        # 兼容 APP_ENV / ENV / NODE_ENV 三种约定（compose 注入 NODE_ENV=production）
        return self.ENV == "production" or os.getenv("NODE_ENV", "").lower() == "production"

    # CORS配置 - 生产环境应限制来源
    # NoDecode：阻止 pydantic-settings 把环境变量按 JSON 解码，交给下面的
    # validator 统一处理（兼容 JSON 数组与逗号分隔两种写法）
    CORS_ORIGINS: Annotated[List[str], NoDecode] = Field(
        default=["http://localhost:3000", "http://localhost:80"], env="CORS_ORIGINS"
    )

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _normalize_cors_origins(cls, v):
        return _parse_cors_origins(v)

    # 数据库配置
    DATABASE_URL: str = Field(default="", env="DATABASE_URL")
    REDIS_URL: str = Field(default="redis://localhost:6379/0", env="REDIS_URL")

    # 本地模型配置
    LOCAL_MODEL_PATH: str = "./models/local"
    LOCAL_MODEL_NAME: str = "qwen3.6"
    LOCAL_MODEL_CONTEXT_SIZE: int = 4096
    LOCAL_MODEL_GPU_LAYERS: int = 0  # 0表示使用CPU

    # OpenAI配置
    OPENAI_API_KEY: Optional[str] = None
    OPENAI_API_BASE: str = "https://api.openai.com/v1"
    OPENAI_DEFAULT_MODEL: str = "gpt-4"
    OPENAI_MAX_TOKENS: int = 4096

    # Claude配置
    CLAUDE_API_KEY: Optional[str] = None
    CLAUDE_API_BASE: str = "https://api.anthropic.com"
    CLAUDE_DEFAULT_MODEL: str = "claude-3-sonnet-20240229"
    CLAUDE_MAX_TOKENS: int = 4096

    # 生成配置
    DEFAULT_TEMPERATURE: float = 0.7
    DEFAULT_TOP_P: float = 0.9
    DEFAULT_MAX_TOKENS: int = 1000

    # 缓存配置
    CACHE_TTL: int = 3600  # 1小时
    CACHE_MAX_SIZE: int = 1000

    # 日志配置
    LOG_LEVEL: str = "INFO"
    LOG_FILE: str = "./logs/ai-service.log"

    # 安全配置
    SECRET_KEY: str = Field(default="", env="SECRET_KEY")
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 30

    # 认证配置 - 默认启用认证中间件
    ENABLE_AUTH: bool = Field(default=True, env="ENABLE_AUTH")
    # 合法 API Key（逗号分隔，可选 `key:level` 格式），从环境变量读取
    API_KEYS: str = Field(default="", env="API_KEYS")

    @field_validator("SECRET_KEY")
    @classmethod
    def validate_secret_key(cls, v: str) -> str:
        # 变量名兼容：.env.example / docker-compose.prod.yml / deploy.sh 均使用
        # JWT_SECRET，此处作为 SECRET_KEY 的别名回退，避免按文档配置的密钥被忽略。
        v = v or os.getenv("JWT_SECRET", "")
        if not v:
            # 开发环境自动生成临时密钥，生产环境必须配置
            if os.getenv("APP_ENV", "").lower() == "production" or os.getenv("NODE_ENV", "").lower() == "production":
                raise ValueError("生产环境必须配置SECRET_KEY环境变量")
            logger.warning("SECRET_KEY未配置，使用临时密钥（仅限开发环境）")
            return secrets.token_urlsafe(32)
        return v

    # 性能配置
    MAX_CONCURRENT_REQUESTS: int = 10
    REQUEST_TIMEOUT: int = 30  # 秒

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = True


# 创建全局设置实例
settings = Settings()

# 确保日志目录存在
os.makedirs(os.path.dirname(settings.LOG_FILE), exist_ok=True)


# 验证必要配置
def validate_settings():
    """验证配置有效性"""
    errors = []

    # 检查本地模型路径
    if not os.path.exists(settings.LOCAL_MODEL_PATH):
        os.makedirs(settings.LOCAL_MODEL_PATH, exist_ok=True)

    # 检查数据库配置
    if not settings.DATABASE_URL:
        errors.append("DATABASE_URL未配置，请在.env文件中设置")

    # 检查API密钥
    if not settings.OPENAI_API_KEY and not settings.CLAUDE_API_KEY:
        logger.warning("未配置云端API密钥，只能使用本地模型")

    # 生产环境安全检查
    if settings.is_production:
        if settings.CORS_ORIGINS == ["*"]:
            errors.append("生产环境CORS_ORIGINS不能为['*']，请配置具体域名")
        # S4: 生产环境缺少数据库连接同样是致命配置错误
        if not settings.DATABASE_URL:
            errors.append("生产环境DATABASE_URL未配置")

    if errors:
        for error in errors:
            logger.error(f"配置错误: {error}")
        # S4: 此前只打日志就返回 —— 生产环境带着错误配置照常启动，
        # "校验"形同虚设。与 novel-service 的行为对齐：生产环境直接拒绝启动。
        if settings.is_production:
            raise ValueError("配置验证失败，拒绝在生产环境启动: " + "; ".join(errors))

    return errors


# 在模块加载时验证配置
validation_errors = validate_settings()
