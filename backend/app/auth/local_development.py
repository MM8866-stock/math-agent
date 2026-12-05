"""Explicit password-free access for the local native development app."""

import os
from pathlib import Path
from stat import S_IMODE, S_ISREG
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError

from app._isolated_settings import current as isolated_settings
from app.auth.browser_security import browser_origin, ensure_browser_config, require_csrf
from app.auth.identity import UserRole
from app.config import settings
from app.database import AsyncSessionLocal
from app.models.browser_auth import User


ACCESS_FILE = Path(__file__).resolve().parents[3] / ".runtime" / "local-development-access"


def _access_user_id() -> UUID | None:
    """Read the operator-owned marker on each request so removal revokes access."""
    try:
        fd = os.open(ACCESS_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as grant:
            info = os.fstat(grant.fileno())
            if (
                not S_ISREG(info.st_mode)
                or S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.geteuid()
                or info.st_size not in (36, 37)
            ):
                return None
            value = grant.read(38).decode("ascii").removesuffix("\n")
        user_id = UUID(value)
        return user_id if str(user_id) == value else None
    except (OSError, ValueError):
        return None


def _from_frontend(request: Request, origin: str) -> bool:
    origins = request.headers.getlist("origin")
    if origins:
        return origins == [origin]

    # Next rewrites Host to the API address. For browser reads without Origin,
    # Referer identifies the frontend rather than an API page on another port.
    referers = request.headers.getlist("referer")
    if len(referers) != 1:
        return False
    try:
        referer = urlsplit(referers[0])
    except ValueError:
        return False
    return f"{referer.scheme}://{referer.netloc}" == origin


async def local_development_user(request: Request) -> User | None:
    """Resolve only an enabled standard account on the configured IPv4 loopback origin."""
    if (
        settings.ENV.strip().lower() != "development"
        or isolated_settings() is not None
        or os.environ.get("AUTH_BYPASS_FOR_TEST", settings.AUTH_BYPASS_FOR_TEST) == "1"
    ):
        return None

    user_id = _access_user_id()
    if (
        user_id is None
        or request.client is None
        or request.client.host != "127.0.0.1"
        or request.headers.getlist("sec-fetch-site") != ["same-origin"]
    ):
        return None

    origin = browser_origin()
    if origin is None or not origin.startswith("http://127.0.0.1:") or not _from_frontend(request, origin):
        return None
    ensure_browser_config(request)
    if request.method.upper() not in {"GET", "HEAD", "OPTIONS"}:
        require_csrf(request)

    try:
        async with AsyncSessionLocal() as session:
            user = await session.get(User, user_id)
            if user is not None and user.enabled and user.role == UserRole.user.value:
                return user
    except SQLAlchemyError:
        raise HTTPException(503, "Authentication temporarily unavailable") from None
    return None
