"""学生端独立进程，供隧道对公网暴露。

只挂学生路由与静态页面，不包含任何教师端接口。教师后台和 Next 前端仍只监听本机，
不能经由此进程访问。运行：uvicorn app.student_portal.main:app --host 127.0.0.1 --port 8100
"""

import logging
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Path as PathParam, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.auth.browser_security import cookie_value
from app.database import get_async_session
from app.models.learning import LearningStudent
from app.schemas.learning_insights import Mistake, Summary
from app.schemas.learning_portal import (
    DraftInput, Login, Me, PortalCheatSheet, PortalTask, WorkDetail, WorkSummary,
)
from app.services import learning_insights, learning_portal
from app.services.learning_vision_pages import MAX_PAGES
from app.utils.errors import BusinessError, ErrorCode, error_response
from app.utils.tracing_middleware import TraceMiddleware

logger = logging.getLogger(__name__)
_STATIC = Path(__file__).resolve().parent / "static"
_KATEX = Path(__file__).resolve().parents[3] / "frontend" / "node_modules" / "katex" / "dist"
_API = "/api/v1/student"
_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; "
        "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
        "form-action 'none'")


class _SecurityHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        api = scope["path"].startswith(_API)

        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                headers += [(b"content-security-policy", _CSP.encode()), (b"x-content-type-options", b"nosniff"),
                            (b"referrer-policy", b"no-referrer"),
                            (b"cache-control", b"private, no-store" if api else b"no-cache")]
            await send(message)

        await self.app(scope, receive, wrapped)


class _PortalApp(FastAPI):
    def build_middleware_stack(self) -> ASGIApp:
        return TraceMiddleware(_SecurityHeaders(super().build_middleware_stack()))


app = _PortalApp(title="学生端", docs_url=None, redoc_url=None, openapi_url=None)
Db = Annotated[AsyncSession, Depends(get_async_session, scope="function")]


def _require_same_origin_write(request: Request) -> None:
    # 自定义请求头会触发跨站预检，本进程不开放 CORS，因此跨站页面无法发出写请求。
    if request.method != "GET" and request.headers.getlist("x-student-portal") != ["1"]:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "请求来源无效，请刷新页面后重试")


async def _student(request: Request, db: Db) -> LearningStudent:
    return await learning_portal.current_student(db, cookie_value(request, learning_portal.SESSION_COOKIE))


Student = Annotated[LearningStudent, Depends(_student)]
router = APIRouter(prefix=_API, dependencies=[Depends(_require_same_origin_write)])


def _set_session(response: Response, token: str | None) -> None:
    options = dict(httponly=True, secure=True, samesite="strict", path=_API)
    if token is None:
        response.delete_cookie(learning_portal.SESSION_COOKIE, **options)
    else:
        response.set_cookie(learning_portal.SESSION_COOKIE, token, max_age=learning_portal.SESSION_MAX_AGE, **options)


@router.post("/session")
async def sign_in(body: Login, response: Response, db: Db) -> Me:
    student, token = await learning_portal.login(db, body.code)
    _set_session(response, token)
    return Me(name=student.name)


@router.delete("/session", status_code=204)
async def sign_out(response: Response) -> None:
    _set_session(response, None)


@router.get("/me")
async def me(student: Student) -> Me:
    return Me(name=student.name)


@router.get("/works")
async def works(student: Student, db: Db) -> list[WorkSummary]:
    return await learning_portal.list_works(db, student)


@router.get("/works/{work_id}")
async def work(work_id: UUID, student: Student, db: Db) -> WorkDetail:
    return await learning_portal.get_work(db, student, work_id)


Page = Annotated[int, PathParam(ge=1, le=MAX_PAGES)]


async def _read_body(request: Request, limit: int) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > limit:
            raise BusinessError(ErrorCode.FILE_TOO_LARGE, "单张照片不能超过 4 MiB，请刷新页面后重试")
        data.extend(chunk)
    return bytes(data)


@router.post("/works", status_code=201)
async def create_work(body: DraftInput, student: Student, db: Db) -> WorkSummary:
    return await learning_portal.create_draft(db, student, body)


@router.put("/works/{work_id}/pages/{page}", status_code=204)
async def put_page(work_id: UUID, page: Page, request: Request, student: Student, db: Db) -> None:
    # 会话已在依赖中校验；读正文、解码和写盘期间不占用数据库连接。
    await db.commit()
    data = await _read_body(request, learning_portal.MAX_PAGE_BYTES)
    await learning_portal.put_page(db, student, work_id, page, data)


@router.post("/works/{work_id}/submit")
async def submit_work(work_id: UUID, student: Student, db: Db) -> WorkSummary:
    return await learning_portal.submit(db, student, work_id)


@router.delete("/works/{work_id}", status_code=204)
async def delete_work(work_id: UUID, student: Student, db: Db, background: BackgroundTasks) -> None:
    await learning_portal.delete_work(db, student, work_id, background)


@router.get("/works/{work_id}/pages/{page}")
async def get_page(work_id: UUID, page: Page, student: Student, db: Db) -> Response:
    data = await learning_portal.read_page(db, student, work_id, page)
    return Response(data, media_type="image/jpeg")


@router.get("/mistakes")
async def mistakes(student: Student, db: Db) -> list[Mistake]:
    return await learning_insights.mistakes(db, student.id)


Index = Annotated[int, PathParam(ge=0, le=1000)]


@router.put("/mistakes/{work_id}/{index}", status_code=204)
async def mark_corrected(work_id: UUID, index: Index, student: Student, db: Db) -> None:
    await learning_insights.mark(db, student.id, work_id, index, corrected=True)


@router.delete("/mistakes/{work_id}/{index}", status_code=204)
async def unmark_corrected(work_id: UUID, index: Index, student: Student, db: Db) -> None:
    await learning_insights.mark(db, student.id, work_id, index, corrected=False)


@router.get("/summary")
async def summary(student: Student, db: Db, period: learning_insights.Range = Query("30d", alias="range")) -> Summary:
    return await learning_insights.summary(db, student.id, period)


@router.get("/tasks")
async def tasks(student: Student, db: Db) -> list[PortalTask]:
    return await learning_portal.list_tasks(db, student)


@router.get("/cheat-sheet")
async def cheat_sheet(
    student: Student, db: Db, period: learning_insights.Range = Query("90d", alias="range"),
) -> PortalCheatSheet:
    return await learning_insights.portal_cheat_sheet(db, student, period)


app.include_router(router)


@app.get("/healthz")
async def health() -> dict:
    return {"status": "ok"}


@app.exception_handler(BusinessError)
async def _business_error(request: Request, exc: BusinessError):
    return error_response(request, exc.code, exc.message)


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError):
    # 不回显学生输入内容。
    return error_response(request, ErrorCode.VALIDATION_ERROR, "请求内容不完整，请检查后重试", status_code=422)


@app.exception_handler(HTTPException)
async def _http_error(request: Request, exc: HTTPException):
    code = ErrorCode.RESOURCE_NOT_FOUND if exc.status_code == 404 else ErrorCode.VALIDATION_ERROR
    return error_response(request, code, "请求的页面不存在" if exc.status_code == 404 else "请求无法处理",
                          status_code=exc.status_code)


@app.exception_handler(Exception)
async def _internal_error(request: Request, exc: Exception):
    return error_response(request, ErrorCode.INTERNAL_ERROR, "服务暂时不可用，请稍后重试")


if not _KATEX.is_dir():
    # 缺少时公式以 LaTeX 原文显示，页面其他功能不受影响。
    logger.warning("KaTeX assets missing at %s; formulas will render as plain text", _KATEX)
app.mount("/katex", StaticFiles(directory=_KATEX, check_dir=False), name="katex")
app.mount("/", StaticFiles(directory=_STATIC, html=True), name="static")
