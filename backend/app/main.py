"""FastAPI application entrypoint during the shared-bank cutover."""

from contextlib import asynccontextmanager
import json
import logging

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp

from app.api import browser_auth as browser_auth_api
from app.api import difficulty_calibration as difficulty_calibration_api
from app.api import imports as imports_api
from app.api import learning as learning_api
from app.api import papers as papers_api
from app.api import paper_composer as paper_composer_api
from app.api import question_metadata as question_metadata_api
from app.api import question_figures as question_figures_api
from app.api import english_vocabulary as english_vocabulary_api
from app.api import questions as questions_api
from app.api import reviews as reviews_api
from app.api import settings as settings_api
from app.api import textbooks as textbooks_api
from app.config import settings
from app.services.zjw.cookie_session import shutdown_interactive_logins
from app.utils.errors import BusinessError, ErrorCode, error_response
from app.utils.tracing_logging import install_trace_logging
from app.utils.tracing_middleware import TraceMiddleware

# API 模块日志沿用现有文本风格；Uvicorn 的独立 handler 会单独包装。
logging.basicConfig(level=logging.INFO)
install_trace_logging()


class TracedFastAPI(FastAPI):
    def build_middleware_stack(self) -> ASGIApp:
        # Starlette 的 ServerErrorMiddleware 位于普通 user middleware 外层。
        # trace 必须再包一层，才能为其生成的 500 响应可靠追加 header。
        return TraceMiddleware(CORSMiddleware(
            super().build_middleware_stack(),
            # Credentialed CORS must never reflect arbitrary origins.
            allow_origins=[origin for origin in settings.CORS_ORIGINS if origin != "*"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["X-Trace-ID", "X-Request-ID"],
        ))


@asynccontextmanager
async def _app_lifespan(_app: FastAPI):
    try:
        yield
    finally:
        await shutdown_interactive_logins()


app = TracedFastAPI(
    title=settings.APP_NAME,
    version="0.1.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    lifespan=_app_lifespan,
)

app.include_router(browser_auth_api.router, prefix="/api/v1")
app.include_router(settings_api.router, prefix="/api/v1")
app.include_router(imports_api.router, prefix="/api/v1")
app.include_router(imports_api.result_router, prefix="/api/v1")
app.include_router(learning_api.router, prefix="/api/v1")
app.include_router(papers_api.router, prefix="/api/v1")
app.include_router(paper_composer_api.router, prefix="/api/v1")
app.include_router(difficulty_calibration_api.router, prefix="/api/v1")
app.include_router(question_figures_api.router, prefix="/api/v1")
app.include_router(english_vocabulary_api.router, prefix="/api/v1")
app.include_router(questions_api.router, prefix="/api/v1")
app.include_router(reviews_api.router, prefix="/api/v1")
app.include_router(question_metadata_api.router, prefix="/api/v1")
app.include_router(textbooks_api.router, prefix="/api/v1")


def _attach_zjw_no_store(request: Request, response: JSONResponse) -> JSONResponse:
    if request.url.path.startswith("/api/v1/settings/zjw-session"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(BusinessError)
async def business_error_handler(request: Request, exc: BusinessError):
    """把 BusinessError 统一转成标准错误响应体。"""
    response = error_response(
        request=request,
        code=exc.code,
        message=exc.message,
        details=exc.details,
    )
    return _attach_zjw_no_store(request, response)


def _numbered_error_response(request: Request, response: JSONResponse) -> JSONResponse:
    """保留 FastAPI 的 detail/status/headers，只补齐兼容编号。"""
    body = json.loads(response.body)
    trace_id = request.state.trace_id
    body.update(trace_id=trace_id, request_id=trace_id)
    numbered = JSONResponse(
        body, status_code=response.status_code,
        headers={key: value for key, value in response.headers.items() if key.lower() != "content-length"},
    )
    return _attach_zjw_no_store(request, numbered)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    if request.url.path.startswith("/api/v1/learning/"):
        # FastAPI 原始校验错误会带上学生姓名、分数等输入内容。
        return error_response(
            request, ErrorCode.VALIDATION_ERROR,
            "请检查必填项、日期、分数、名次和复查题数", status_code=422,
        )
    if (
        request.url.path.startswith("/api/v1/auth/")
        or request.url.path == "/api/v1/settings/zjw-session/credentials"
        or request.url.path == "/api/v1/settings/zjw-session/login/input"
    ):
        response = error_response(
            request,
            ErrorCode.VALIDATION_ERROR,
            "Invalid authentication request",
            status_code=422,
        )
        return _attach_zjw_no_store(request, response)
    response = await request_validation_exception_handler(request, exc)
    return _numbered_error_response(request, response)


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException):
    response = await http_exception_handler(request, exc)
    if isinstance(response, JSONResponse):
        return _numbered_error_response(request, response)
    return response


@app.exception_handler(Exception)
async def internal_error_handler(request: Request, exc: Exception):
    # ServerErrorMiddleware 仍重新抛出供服务端处理；安全日志由外层 trace 边界统一记录。
    response = error_response(request, ErrorCode.INTERNAL_ERROR, "Request could not be completed")
    return _attach_zjw_no_store(request, response)


@app.get("/api/v1/health")
async def health_check():
    """健康检查端点，固定返回 {"status": "ok"}。"""
    return {"status": "ok"}
