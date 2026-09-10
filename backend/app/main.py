"""FastAPI application entrypoint during the shared-bank cutover."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.api import imports as imports_api
from app.api import papers as papers_api
from app.api import question_figures as question_figures_api
from app.api import questions as questions_api
from app.api import reviews as reviews_api
from app.api import settings as settings_api
from app.config import settings
from app.services.settings.runtime_selection import runtime_selection_cache
from app.utils.errors import BusinessError, error_response

# 出站 SDK 的 INFO/DEBUG 可能记录 URL、请求正文或响应摘要；模型调用仅保留脱敏元数据。
for _outbound_logger in ("httpx", "httpcore", "openai", "openai._base_client"):
    logging.getLogger(_outbound_logger).setLevel(logging.WARNING)

@asynccontextmanager
async def _lifespan(_: FastAPI):
    # Redis Pub/Sub only accelerates cache invalidation. Its listener is started
    # explicitly here (rather than during import) and cache TTL still covers loss.
    runtime_selection_cache.start()
    try:
        yield
    finally:
        runtime_selection_cache.close()


app = FastAPI(
    title=settings.APP_NAME,
    version="0.1.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    lifespan=_lifespan,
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


@app.exception_handler(BusinessError)
async def business_error_handler(request: Request, exc: BusinessError):
    return error_response(
        request=request,
        code=exc.code,
        message=exc.message,
        details=exc.details,
    )


@app.get("/api/v1/health")
async def health_check():
    return {"status": "ok"}
