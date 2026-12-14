"""Cookie-only browser authentication with family-scoped operation ordering."""
import asyncio
import ipaddress
import json
import re
import uuid
from contextlib import suppress

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from app.auth.browser_security import (
    COOKIE_MAX_AGE, COOKIE_NAME, COOKIE_PATH, FAMILY_COOKIE_NAME,
    cookie_value, ensure_browser_config, installation_family, reject_authorization,
    require_csrf, require_family, session_cookie,
)
from app.auth.local_development import local_development_user
from app.auth.login_limits import LoginLimiterUnavailable, login_retry_after, write_retry_after
from app.auth.passwords import MAX_PASSWORD_BYTES, MAX_USERNAME_BYTES, normalize_username
from app.auth.store import (
    FamilyConflict, authenticate_and_create_session, bootstrap_family,
    family_generation, get_session_user, logout_family, renew_session_if_needed,
)
from app.database import AsyncSessionLocal

router = APIRouter(prefix="/auth", tags=["browser auth"])
_MAX_BODY = 4096
_MAX_GENERATION = 9223372036854775806
_login_slots = asyncio.Semaphore(4)
_body_slots = asyncio.Semaphore(16)


def _release_after_task(task: asyncio.Task) -> None:
    try:
        # 读取已完成任务的异常；任务本身取消是正常的清理路径。
        with suppress(asyncio.CancelledError):
            task.exception()
    finally:
        _login_slots.release()


async def _authenticate(username: str, password: str, family_id: str, generation: int, abandoned: asyncio.Event):
    async with AsyncSessionLocal() as session:
        try:
            issued = await authenticate_and_create_session(session, username, password, family_id, generation)
            if issued is None or abandoned.is_set():
                await session.rollback()
                return None
            await session.commit()
            return issued
        except BaseException:
            await session.rollback()
            raise


def _user_payload(user_id, display_name, role, expires_at):
    return {"id": str(user_id), "display_name": display_name, "role": role,
            "expires_at": expires_at.isoformat()}


def _set_auth_cookie(response: Response, name: str, value: str, *, secure: bool) -> None:
    response.set_cookie(
        name, value, max_age=COOKIE_MAX_AGE, httponly=True,
        secure=secure, samesite="lax", path=COOKIE_PATH,
    )


def _client_ip(request: Request) -> str:
    try:
        if request.client is None:
            raise ValueError
        return str(ipaddress.ip_address(request.client.host))
    except ValueError:
        raise HTTPException(503, "Client address unavailable") from None


async def _write_limit(request: Request) -> None:
    try:
        retry = await write_retry_after(_client_ip(request))
    except LoginLimiterUnavailable:
        raise HTTPException(503, "Authentication temporarily unavailable") from None
    if retry:
        raise HTTPException(429, "Too many requests", headers={"Retry-After": str(retry)})


async def _read_body(request: Request, *, json_required: bool) -> bytes:
    if json_required:
        content_types = request.headers.getlist("content-type")
        if len(content_types) != 1 or content_types[0].split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPException(415, "JSON required")
    lengths = request.headers.getlist("content-length")
    if len(lengths) > 1:
        raise HTTPException(400, "Invalid request")
    if lengths:
        try:
            if not lengths[0].isascii() or not lengths[0].isdigit():
                raise ValueError
            if int(lengths[0]) > _MAX_BODY:
                raise HTTPException(413, "Request too large")
        except ValueError:
            raise HTTPException(400, "Invalid request") from None
    if _body_slots.locked():
        raise HTTPException(503, "Authentication temporarily unavailable")
    async with _body_slots:
        body = bytearray()
        try:
            async with asyncio.timeout(10):
                async for chunk in request.stream():
                    if len(body) + len(chunk) > _MAX_BODY:
                        raise HTTPException(413, "Request too large")
                    body.extend(chunk)
        except TimeoutError:
            raise HTTPException(408, "Request timed out") from None
    return bytes(body)


async def _json_body(request: Request, keys: set[str]) -> dict:
    raw = await _read_body(request, json_required=True)
    try:
        # Reject duplicate properties instead of depending on parser selection order.
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError
                result[key] = value
            return result
        data = json.loads(raw, object_pairs_hook=unique_object)
        if not isinstance(data, dict) or set(data) != keys:
            raise ValueError
        return data
    except (ValueError, RecursionError):
        raise HTTPException(400, "Invalid request") from None


def _generation(value) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"0|[1-9][0-9]{0,18}", value):
        raise HTTPException(400, "Invalid generation")
    result = int(value)
    if result > _MAX_GENERATION:
        raise HTTPException(400, "Invalid generation")
    return result


@router.post("/bootstrap", status_code=204)
async def bootstrap(request: Request):
    reject_authorization(request)
    origin = ensure_browser_config(request)
    require_csrf(request)
    family_id, family_cookie = installation_family(request)
    await _write_limit(request)
    if await _read_body(request, json_required=False):
        raise HTTPException(400, "Invalid request")
    async with AsyncSessionLocal() as session:
        try:
            await bootstrap_family(session, family_id)
            await session.commit()
        except Exception:
            await session.rollback()
            raise HTTPException(503, "Authentication temporarily unavailable") from None
    response = Response(status_code=204)
    _set_auth_cookie(response, FAMILY_COOKIE_NAME, family_cookie, secure=origin.startswith("https://"))
    return response


@router.get("/context")
async def context(request: Request):
    reject_authorization(request)
    ensure_browser_config(request)
    family_id = require_family(request)
    try:
        async with AsyncSessionLocal() as session:
            generation = await family_generation(session, family_id)
    except Exception:
        raise HTTPException(503, "Authentication temporarily unavailable") from None
    if generation is None:
        raise HTTPException(401, "Invalid browser family")
    return {"generation": str(generation)}


@router.post("/login")
async def login(request: Request):
    reject_authorization(request)
    require_csrf(request)
    family_id = require_family(request)
    await _write_limit(request)
    data = await _json_body(request, {"username", "password", "generation"})
    username, password = data["username"], data["password"]
    generation = _generation(data["generation"])
    try:
        if not isinstance(username, str) or not isinstance(password, str):
            raise ValueError
        if len(username.encode("utf-8")) > MAX_USERNAME_BYTES or len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
            raise ValueError
    except ValueError:
        raise HTTPException(400, "Invalid request") from None
    try:
        normalized = normalize_username(username)
    except ValueError:
        normalized = ""
    if _login_slots.locked():
        raise HTTPException(503, "Login temporarily unavailable")
    await _login_slots.acquire()
    try:
        retry = await login_retry_after(_client_ip(request), normalized)
        if retry:
            raise HTTPException(429, "Too many login attempts", headers={"Retry-After": str(retry)})
    except BaseException as exc:
        _login_slots.release()
        if isinstance(exc, LoginLimiterUnavailable):
            raise HTTPException(503, "Login temporarily unavailable") from None
        raise
    abandoned = asyncio.Event()
    task = asyncio.create_task(_authenticate(username, password, family_id, generation, abandoned))
    task.add_done_callback(_release_after_task)
    try:
        # 取消后由完成回调读取异常并释放槽位，避免事件循环记录异常正文。
        await asyncio.wait({task})
        issued = task.result()
    except asyncio.CancelledError:
        abandoned.set()
        raise
    except FamilyConflict:
        raise HTTPException(409, "Login intent expired") from None
    except Exception:
        raise HTTPException(503, "Login temporarily unavailable") from None
    if issued is None:
        raise HTTPException(401, "Invalid credentials")
    response = JSONResponse(_user_payload(issued.user_id, issued.display_name, issued.role, issued.expires_at))
    secure = ensure_browser_config(request).startswith("https://")
    _set_auth_cookie(response, COOKIE_NAME, issued.token, secure=secure)
    family_cookie = cookie_value(request, FAMILY_COOKIE_NAME)
    if family_cookie is not None:
        _set_auth_cookie(response, FAMILY_COOKIE_NAME, family_cookie, secure=secure)
    return response


@router.get("/me")
async def me(request: Request, response: Response):
    reject_authorization(request)
    origin = ensure_browser_config(request)
    if (user := await local_development_user(request)) is not None:
        response.headers["Cache-Control"] = "no-store"
        return {
            "id": str(user.id), "display_name": user.display_name, "role": user.role,
            "expires_at": None, "local_development": True,
        }
    family_id = require_family(request)
    token = session_cookie(request)
    if token is None:
        raise HTTPException(401, "Invalid session")
    try:
        async with AsyncSessionLocal() as session:
            try:
                result = await get_session_user(session, token, family_id)
                if result is None:
                    raise HTTPException(401, "Invalid session")
                user, browser_session = result
                expires_at = browser_session.expires_at
                renewed = await renew_session_if_needed(session, browser_session)
                if renewed is not None:
                    await session.commit()
                    expires_at = renewed
                    secure = origin.startswith("https://")
                    _set_auth_cookie(response, COOKIE_NAME, token, secure=secure)
                    family_cookie = cookie_value(request, FAMILY_COOKIE_NAME)
                    if family_cookie is not None:
                        _set_auth_cookie(response, FAMILY_COOKIE_NAME, family_cookie, secure=secure)
                return _user_payload(user.id, user.display_name, user.role, expires_at)
            except HTTPException:
                raise
            except Exception:
                await session.rollback()
                raise
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "Session temporarily unavailable") from None


@router.post("/logout", status_code=204)
async def logout(request: Request):
    reject_authorization(request)
    require_csrf(request)
    family_id = require_family(request)
    await _write_limit(request)
    data = await _json_body(request, {"request_id"})
    try:
        value = data["request_id"]
        if not isinstance(value, str):
            raise ValueError
        request_id = uuid.UUID(value)
        if request_id.version != 4 or str(request_id) != value:
            raise ValueError
    except (ValueError, AttributeError):
        raise HTTPException(400, "Invalid request") from None
    async with AsyncSessionLocal() as session:
        try:
            if not await logout_family(session, family_id, request_id):
                await session.rollback()
                raise HTTPException(401, "Invalid browser family")
            await session.commit()
        except HTTPException:
            raise
        except Exception:
            await session.rollback()
            raise HTTPException(503, "Logout temporarily unavailable") from None
    return Response(status_code=204)
