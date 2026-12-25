"""
小说生成服务 - 核心应用
负责小说生成的核心业务逻辑
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from shared.api_errors import internal_error as _internal_error

from .api.routes import router as api_router

# 导入自定义模块
from .core.config import settings
from .generators.novel_generator import NovelGeneratorFactory, NovelType

# 导入中间件
from .middleware import (
    AuthMiddleware,
    DynamicRateLimiter,
    JWTConfig,
    RateLimitConfig,
    RequestLogger,
    RequestLoggerConfig,
)

# 延迟导入新功能路由（避免PyInstaller打包问题）
try:
    from .api.new_features_routes import router as new_features_router

    HAS_NEW_FEATURES = True
except ImportError:
    HAS_NEW_FEATURES = False
    new_features_router = None


def _default_ai_service_url() -> str:
    """默认 AI 服务地址：优先读配置 AI_SERVICE_URL（容器内为 http://ai-service:8001）。"""
    return settings.AI_SERVICE_URL or "http://localhost:8001"


# 创建FastAPI应用
app = FastAPI(
    title="小说生成服务",
    description="负责小说生成的核心业务逻辑",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

# 配置CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 添加请求日志中间件
app.add_middleware(RequestLogger, config=RequestLoggerConfig())

# 添加动态限流中间件
#
# ⚠️ 显式传入 `store=process_rate_limit_store()`：中间件与 `/rate-limit/info`
# 端点必须看**同一份**计数，否则端点会把 usage 报成 0（2026-12-24 修复的缺陷）。
# 不传时 DynamicRateLimiter 会自建一份私有 store（测试靠这个隔离）。
from shared.middleware.rate_limiter import process_rate_limit_store  # noqa: E402

app.add_middleware(DynamicRateLimiter, config=RateLimitConfig(), store=process_rate_limit_store())

# 添加认证中间件（可选，通过环境变量控制）
if settings.ENABLE_AUTH:
    # 传入 Settings.SECRET_KEY：由配置层统一解析 SECRET_KEY / JWT_SECRET 别名，
    # 并执行生产环境「必须配置密钥」校验，避免中间件直接读环境变量而绕过校验。
    app.add_middleware(AuthMiddleware, config=JWTConfig(secret_key=settings.SECRET_KEY))

# 包含API路由
app.include_router(api_router, prefix="/api/v1")
if HAS_NEW_FEATURES and new_features_router:
    app.include_router(new_features_router, prefix="/api/v1")


class NovelRequest(BaseModel):
    """小说生成请求"""

    title: str = Field(..., description="小说标题", max_length=200)
    synopsis: str = Field(..., description="小说简介", max_length=20000)
    novel_type: NovelType = Field(NovelType.SCIFI, description="小说类型")
    chapter_count: int = Field(10, description="章节数量", ge=1, le=500)
    ai_service_url: str = Field(default_factory=_default_ai_service_url, description="AI服务地址", max_length=200)


class NovelResponse(BaseModel):
    """小说生成响应"""

    success: bool
    title: str
    novel_type: str
    chapters: List[Dict[str, Any]]
    characters: List[Dict[str, Any]]
    statistics: Dict[str, Any]
    generation_time: float


class ChapterRequest(BaseModel):
    """章节生成请求"""

    novel_type: NovelType = Field(NovelType.SCIFI, description="小说类型")
    chapter_title: str = Field(..., description="章节标题", max_length=200)
    chapter_outline: str = Field(..., description="章节大纲", max_length=50000)
    previous_content: Optional[str] = Field(None, description="前文内容", max_length=200000)
    ai_service_url: str = Field(default_factory=_default_ai_service_url, description="AI服务地址", max_length=200)


class ChapterResponse(BaseModel):
    """章节生成响应"""

    success: bool
    content: str
    chapter_title: str
    novel_type: str
    word_count: int
    generation_time: float


class CharacterRequest(BaseModel):
    """人物生成请求"""

    novel_type: NovelType = Field(NovelType.SCIFI, description="小说类型")
    character_name: str = Field(..., description="人物姓名", max_length=100)
    character_role: str = Field(..., description="人物角色", max_length=100)
    character_traits: List[str] = Field(..., description="人物特征")
    ai_service_url: str = Field(default_factory=_default_ai_service_url, description="AI服务地址", max_length=200)


class CharacterResponse(BaseModel):
    """人物生成响应"""

    success: bool
    character_name: str
    character_profile: Dict[str, Any]
    generation_time: float


class OutlineRequest(BaseModel):
    """大纲生成请求"""

    novel_type: NovelType = Field(NovelType.SCIFI, description="小说类型")
    title: str = Field(..., description="小说标题", max_length=200)
    synopsis: str = Field(..., description="小说简介", max_length=20000)
    chapter_count: int = Field(10, description="章节数量", ge=1, le=500)
    ai_service_url: str = Field(default_factory=_default_ai_service_url, description="AI服务地址", max_length=200)


class OutlineResponse(BaseModel):
    """大纲生成响应"""

    success: bool
    title: str
    novel_type: str
    chapters: List[Dict[str, Any]]
    characters: List[Dict[str, Any]]
    generation_time: float


@app.get("/", tags=["根路径"])
async def root():
    """根路径信息"""
    return {"message": "小说生成服务运行中", "version": "1.0.0", "docs": "/docs"}


@app.get("/health", tags=["健康检查"])
async def health_check():
    """健康检查端点"""
    return {"status": "healthy", "timestamp": datetime.now(), "version": "1.0.0"}


@app.post("/generate/novel", response_model=NovelResponse, tags=["小说生成"])
async def generate_novel(request: NovelRequest):
    """生成完整小说"""
    try:
        start_time = datetime.now()

        # 创建小说生成器
        generator = NovelGeneratorFactory.create_generator(
            novel_type=request.novel_type, ai_service_url=request.ai_service_url
        )

        # 生成完整小说
        result = await generator.generate_full_novel(
            title=request.title, synopsis=request.synopsis, chapter_count=request.chapter_count
        )

        generation_time = (datetime.now() - start_time).total_seconds()

        if result.get("success"):
            return NovelResponse(
                success=True,
                title=result["title"],
                novel_type=result["novel_type"],
                chapters=result["chapters"],
                characters=result["characters"],
                statistics=result["statistics"],
                generation_time=generation_time,
            )
        else:
            raise HTTPException(status_code=500, detail=result.get("error", "小说生成失败"))

    except Exception as e:
        raise _internal_error(e) from e


@app.post("/generate/chapter", response_model=ChapterResponse, tags=["章节生成"])
async def generate_chapter(request: ChapterRequest):
    """生成单个章节"""
    try:
        start_time = datetime.now()

        # 创建小说生成器
        generator = NovelGeneratorFactory.create_generator(
            novel_type=request.novel_type, ai_service_url=request.ai_service_url
        )

        # 生成章节内容
        content = await generator.generate_chapter(
            chapter_index=0, chapter_outline=request.chapter_outline, previous_content=request.previous_content or ""
        )

        generation_time = (datetime.now() - start_time).total_seconds()
        word_count = len(content)

        return ChapterResponse(
            success=True,
            content=content,
            chapter_title=request.chapter_title,
            novel_type=request.novel_type.value,
            word_count=word_count,
            generation_time=generation_time,
        )

    except Exception as e:
        raise _internal_error(e) from e


@app.post("/generate/character", response_model=CharacterResponse, tags=["人物生成"])
async def generate_character(request: CharacterRequest):
    """生成人物设定"""
    try:
        start_time = datetime.now()

        # 创建小说生成器
        generator = NovelGeneratorFactory.create_generator(
            novel_type=request.novel_type, ai_service_url=request.ai_service_url
        )

        # 生成人物设定
        character_profile = await generator.generate_character(
            character_name=request.character_name,
            character_role=request.character_role,
            character_traits=request.character_traits,
        )

        generation_time = (datetime.now() - start_time).total_seconds()

        return CharacterResponse(
            success=True,
            character_name=request.character_name,
            character_profile=character_profile,
            generation_time=generation_time,
        )

    except Exception as e:
        raise _internal_error(e) from e


@app.post("/generate/outline", response_model=OutlineResponse, tags=["大纲生成"])
async def generate_outline(request: OutlineRequest):
    """生成小说大纲"""
    try:
        start_time = datetime.now()

        # 创建小说生成器
        generator = NovelGeneratorFactory.create_generator(
            novel_type=request.novel_type, ai_service_url=request.ai_service_url
        )

        # 生成大纲
        outline_result = await generator.generate_outline(
            title=request.title, synopsis=request.synopsis, chapter_count=request.chapter_count
        )

        generation_time = (datetime.now() - start_time).total_seconds()

        return OutlineResponse(
            success=True,
            title=request.title,
            novel_type=request.novel_type.value,
            chapters=outline_result.get("chapters", []),
            characters=outline_result.get("characters", []),
            generation_time=generation_time,
        )

    except Exception as e:
        raise _internal_error(e) from e


@app.get("/novel-types", tags=["小说类型"])
async def get_novel_types():
    """获取支持的小说类型"""
    return {"success": True, "novel_types": NovelGeneratorFactory.get_supported_types()}


@app.get("/statistics", tags=["统计信息"])
async def get_statistics():
    """获取服务统计信息"""
    return {
        "success": True,
        "statistics": {
            "service": "小说生成服务",
            "version": "1.0.0",
            "supported_types": len(NovelGeneratorFactory.get_supported_types()),
            "status": "running",
        },
    }


@app.get("/metrics", tags=["监控"])
async def get_metrics():
    """获取性能指标"""
    from .middleware.logging import performance_monitor

    return performance_monitor.get_metrics()


@app.get("/api/v1/rate-limit/info", tags=["限流"])
async def get_rate_limit_info(request: Request):
    """获取限流信息

    ⚠️ 计数必须来自**正在服务的那份 store**（`process_rate_limit_store()`）。
    2026-12-24 修复：此前每次请求都 `DynamicRateLimiter(app, RateLimitConfig())`
    新建一个实例，它自带一份空 store ⇒ `usage` 恒为 0。
    一个永远报 0 的"限流信息"接口比不提供更糟 —— 它会让排障的人误判限流未生效。
    """
    from shared.middleware.rate_limiter import (
        DynamicRateLimiter as _Limiter,
    )
    from shared.middleware.rate_limiter import (
        RateLimitConfig,
        RateLimitInfo,
        process_rate_limit_store,
    )

    # 只为了拿 store + _get_dynamic_limits；**传入进程级 store 才是关键**
    limiter = _Limiter(app, RateLimitConfig(), store=process_rate_limit_store())
    rate_info = RateLimitInfo(limiter)

    # 获取客户端ID（仅信任 socket 层真实地址，不信任 X-Forwarded-For）
    client_ip = request.client.host if request.client else "unknown"

    client_id = f"ip:{client_ip}"

    # 获取各类别的使用情况
    usage = {}
    for category in ["health", "default", "generate", "generate_long", "model_manage"]:
        usage[category] = await rate_info.get_usage(client_id, category)

    return {
        "client_id": client_id,
        "usage": usage,
        "limits": {
            "generate": {
                "short_chapter": {"max_requests": 10, "window": 60},
                "long_chapter": {"max_requests": 5, "window": 60},
                "very_long_chapter": {"max_requests": 3, "window": 60},
            }
        },
    }


@app.on_event("startup")
async def startup_event():
    """应用启动事件"""
    print("小说生成服务启动中...")
    print("小说生成服务启动完成")


@app.on_event("shutdown")
async def shutdown_event():
    """应用关闭事件"""
    print("小说生成服务关闭中...")
    print("小说生成服务已关闭")


if __name__ == "__main__":
    uvicorn.run("app.main:app", host=settings.HOST, port=settings.PORT, reload=settings.DEBUG, workers=settings.WORKERS)
