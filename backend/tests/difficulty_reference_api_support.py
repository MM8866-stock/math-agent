"""Task 5 私有参考批次 HTTP 契约的测试支架：真实路由、真实 JWT 与独立请求会话。

只放夹具与种子辅助，不在模块导入期导入路由；路由未注册时请求真实返回 404，
而不是收集期 ImportError。数据库沿用 ``tests/conftest.py`` 的 questionbank_test。

每个请求使用独立 ``TestSessionLocal`` 连接，并在第一条 SQL 前设置 REPEATABLE READ，
退出时回滚残余事务；身份默认覆盖为已提交的 USER_ID/user，401 与真实 JWT 用例通过
``real_reference_jwt`` 取消覆盖并签专用测试令牌。真实凭据一律不读。
"""

from __future__ import annotations

from pathlib import Path
from typing import AsyncIterator, Iterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient, Response

from app.auth.identity import Identity, UserRole
from app.config import settings
from app.database import get_async_session
from app.services.difficulty_calibration.session import get_reference_session
from tests.conftest import TestSessionLocal, USER_ID
from tests.paper_composer_api_support import (  # noqa: F401
    ADMIN_USER_ID,
    OTHER_USER_ID,
    TEST_JWT_SECRET,
    auth_headers,
    token_for,
)

REFERENCE_PREFIX = "/api/v1/difficulty-calibration"
JSON_HEADERS = {"Cache-Control": "private, no-store"}


@pytest_asyncio.fixture
async def reference_client(
    clean_business_tables: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AsyncClient]:
    """真实 app + 每请求独立 RR 会话 + tmp storage，覆盖可完整恢复。"""

    from app.api.dependencies import get_current_identity
    from app.main import app

    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(settings, "STORAGE_ROOT", root)
    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")

    saved_overrides = dict(app.dependency_overrides)

    async def override_session():
        async with TestSessionLocal(autoflush=False) as db:
            await db.connection(
                execution_options={"isolation_level": "REPEATABLE READ"}
            )
            try:
                yield db
            finally:
                if db.in_transaction():
                    await db.rollback()

    def override_identity() -> Identity:
        return Identity(user_id=USER_ID, role=UserRole.user)

    app.dependency_overrides[get_reference_session] = override_session
    app.dependency_overrides[get_async_session] = override_session
    app.dependency_overrides[get_current_identity] = override_identity

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved_overrides)


@pytest.fixture
def real_reference_jwt(
    reference_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """取消身份覆盖，让请求真正经过 get_current_identity 验签。"""

    from app.api.dependencies import get_current_identity
    from app.main import app

    previous = app.dependency_overrides.pop(get_current_identity, None)
    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.setattr(settings, "JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    try:
        yield
    finally:
        if previous is not None:
            app.dependency_overrides[get_current_identity] = previous


def error_code(response: Response) -> str | None:
    body = response.json()
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    return error.get("code") if isinstance(error, dict) else None


def create_body(request_key, course_scope: str = "hs_required") -> dict[str, str]:
    return {"request_key": str(request_key), "course_scope": course_scope}


def label_body(
    request_key,
    entry_id,
    content_hash: str,
    *,
    expected_version: int = 0,
    grade: str = "medium",
    reason: str = "",
    contaminated: bool = False,
    content_error: bool = False,
    solution_conflict: bool = False,
) -> dict[str, object]:
    return {
        "request_key": str(request_key),
        "entry_id": str(entry_id),
        "content_hash": content_hash,
        "expected_version": expected_version,
        "grade": grade,
        "reason": reason,
        "contaminated": contaminated,
        "content_error": content_error,
        "solution_conflict": solution_conflict,
    }
