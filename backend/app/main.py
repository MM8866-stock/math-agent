"""FastAPI 应用入口和全局路由注册。"""

import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.config import settings
from app.utils.errors import BusinessError, ErrorCode, error_response

app = FastAPI(
    title=settings.APP_NAME,
    version="0.1.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)

# 跨域配置：允许本地前端开发服务访问后端接口。
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# 统一业务异常响应格式，避免各接口重复拼错误结构。
@app.exception_handler(BusinessError)
async def business_error_handler(request: Request, exc: BusinessError):
    """把业务异常转换为统一 JSON 响应。

    参数:
    request: 当前 FastAPI 请求对象。
    exc: 业务层抛出的异常，包含错误码、消息和详情。

    返回:
    前端统一处理的错误响应。
    """
    return error_response(
        request=request,
        code=exc.code,
        message=exc.message,
        details=exc.details,
    )


@app.get("/api/v1/health")
async def health_check():
    """提供服务健康检查接口。

    返回:
    表示后端已启动的简单状态对象。
    """
    return {"status": "ok"}


# 解析图片只开放 MinerU 产出的图片目录；不能把整个存储目录挂出去，避免泄露原始上传文件。
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


@app.get("/api/v1/storage/{file_id}/mineru_output/images/{image_name}")
async def get_parse_image(file_id: uuid.UUID, image_name: str):
    """读取 MinerU 提取出的题图资源。

    参数:
    file_id: 文件编号。
    image_name: MinerU images 目录下的图片文件名。

    返回:
    图片文件响应。

    异常:
    BusinessError: 图片路径越界、扩展名不支持或文件不存在。
    """
    images_dir = (settings.STORAGE_ROOT / str(file_id) / "mineru_output" / "images").resolve()
    target = (images_dir / image_name).resolve()
    if (
        target.parent != images_dir
        or target.suffix.lower() not in _IMAGE_SUFFIXES
        or not target.is_file()
    ):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Image not found")
    return FileResponse(target)


@app.get("/api/v1/storage/{file_id}/mineru_output/pages/{image_name}")
async def get_parse_page_image(file_id: uuid.UUID, image_name: str):
    """读取 MinerU 生成的整页截图。

    参数:
    file_id: 文件编号。
    image_name: MinerU pages 目录下的页面图片名。

    返回:
    页面图片文件响应。

    异常:
    BusinessError: 图片路径越界、扩展名不支持或文件不存在。
    """
    pages_dir = (settings.STORAGE_ROOT / str(file_id) / "mineru_output" / "pages").resolve()
    target = (pages_dir / image_name).resolve()
    if (
        target.parent != pages_dir
        or target.suffix.lower() not in _IMAGE_SUFFIXES
        or not target.is_file()
    ):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Page image not found")
    return FileResponse(target)


@app.on_event("startup")
def seed_default_taxonomy():
    """启动时确保默认数学知识点和难度规则已初始化。

    说明:
    这里使用同步数据库会话，复用分类服务的种子数据逻辑。
    """
    from app.database import SyncSessionLocal
    from app.services.classification_service import ensure_default_taxonomy

    with SyncSessionLocal() as session:
        ensure_default_taxonomy(session)


# 注册业务路由，统一挂到 /api/v1 前缀。
from app.api import drafts, files, questions, tasks, topics, zjw  # noqa: E402

app.include_router(files.router, prefix="/api/v1")
app.include_router(tasks.router, prefix="/api/v1")
app.include_router(drafts.router, prefix="/api/v1")
app.include_router(questions.router, prefix="/api/v1")
app.include_router(topics.router, prefix="/api/v1")
app.include_router(zjw.router, prefix="/api/v1")
