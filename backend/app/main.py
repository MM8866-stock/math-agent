"""FastAPI application entrypoint during the shared-bank cutover."""

import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.api import imports as imports_api
from app.api import papers as papers_api
from app.api import question_metadata as question_metadata_api
from app.api import question_figures as question_figures_api
from app.api import questions as questions_api
from app.api import reviews as reviews_api
from app.api import settings as settings_api
from app.config import settings
from app.utils.errors import BusinessError, error_response

# httpx 在 INFO 级别会原样记录预签名上传 URL 的查询参数。
logging.getLogger("httpx").setLevel(logging.WARNING)

app = FastAPI(
    title=settings.APP_NAME,
    version="0.1.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(settings_api.router, prefix="/api/v1")
app.include_router(imports_api.router, prefix="/api/v1")
app.include_router(imports_api.result_router, prefix="/api/v1")
app.include_router(papers_api.router, prefix="/api/v1")
app.include_router(question_figures_api.router, prefix="/api/v1")
app.include_router(questions_api.router, prefix="/api/v1")
app.include_router(reviews_api.router, prefix="/api/v1")
app.include_router(question_metadata_api.router, prefix="/api/v1")


@app.exception_handler(BusinessError)
async def business_error_handler(request: Request, exc: BusinessError):
    """把 BusinessError 统一转成标准错误响应体。"""
    return error_response(
        request=request,
        code=exc.code,
        message=exc.message,
        details=exc.details,
    )


@app.get("/api/v1/health")
async def health_check():
    """健康检查端点，固定返回 {"status": "ok"}。"""
    return {"status": "ok"}
