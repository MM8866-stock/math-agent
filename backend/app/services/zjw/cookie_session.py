"""本机组卷网登录态巡检与安全投影。"""

import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import uuid
from typing import Literal
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
import httpx
from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from app.config import settings
from app.services.safe_http import (
    PinnedAsyncHTTPTransport,
    SystemPublicResolver,
    resolve_public_https_target,
)
from app.services.zjw.question_cookie import (
    MAX_COOKIE_FILE_BYTES,
    PAGE_HOST,
    ZjwCookieError,
    ZjwCookieFileMissing,
    configured_cookie_owner,
    decode_cookie_file,
    file_version,
    private_file_info,
    read_private_file,
)
from app.services.zjw.restrictions import RESTRICTED_STATUS_REASONS, restriction_reason_from_html
from app.services.zjw.session_cookies import (
    SessionCookie,
    merge_set_cookies,
    parse_session_cookies,
    probe_cookie_header,
    serialize_session_cookies,
)

LOGIN_COMMAND = "node scripts/zjw/login-cookie.mjs"
PROBE_PATH = "/zujuan-api/user"
PROBE_URL = f"https://{PAGE_HOST}{PROBE_PATH}"
PROBE_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_BODY_LIMIT = 128 * 1024
_TOTAL_TIMEOUT = 10
_VISITOR_SCRIPT = re.compile(r"\A\s*var\s+isvisitor\s*=\s*true\s*[,;]")
_USER_SCRIPT = re.compile(r"\A\s*var\s+isvisitor\s*=\s*false\s*,\s*userinfo\s*=\s*")
_LOGIN_PATH = re.compile(r"(?:^|[/_.-])(?:login|sign-?in|sso|passport)(?:$|[/_.-])", re.I)
_RESTRICTED_RETRY_COOLDOWN = timedelta(minutes=90)
_MAX_RESTRICTED_RETRIES = 3
_REQUIRED_AUTH_COOKIE = "user_token"
_TRACKED_AUTH_COOKIES = frozenset({"user_token", "zujuan-core"})

SessionStatus = Literal["unconfigured", "pending", "valid", "expired", "restricted"]
CheckedStatus = Literal["pending", "valid", "expired", "restricted"]
ProbeReason = Literal[
    "login_required", "captcha_required", "javascript_challenge", "access_restricted",
    "rate_limited", "unexpected_redirect", "unconfirmed", "request_failed",
]
_REASONS: dict[ProbeReason, str] = {
    "login_required": "组卷网登录态已失效，请在本机重新登录。",
    "captcha_required": "组卷网要求人工完成验证。",
    "javascript_challenge": "组卷网返回了浏览器校验页，请在本机处理。",
    "access_restricted": "组卷网限制了本次访问。",
    "rate_limited": "组卷网限制了访问频率。",
    "unexpected_redirect": "组卷网返回了意外的跳转，暂未确认登录态。",
    "unconfirmed": "组卷网返回的内容未能确认登录态。",
    "request_failed": "组卷网连接失败或响应超出巡检限制。",
}


class ZjwSessionResponse(BaseModel):
    """仅供设置接口返回的非敏感字段。"""

    configured: bool
    owner_matches: bool
    status: SessionStatus
    reason: str | None = None
    checked_at: datetime | None = None
    refreshed_at: datetime | None = None
    cookie_updated_at: datetime | None = None
    login_command: str = LOGIN_COMMAND


class _SessionState(BaseModel):
    status: CheckedStatus
    checked_at: AwareDatetime
    refreshed_at: AwareDatetime | None = None
    cookie_mtime: int
    reason: ProbeReason | None = None
    consecutive_failures: int = Field(ge=0)
    auth_expires_at: AwareDatetime | None = None


def _configuration(user_id: uuid.UUID | None) -> tuple[ZjwSessionResponse, Path | None]:
    owner = configured_cookie_owner()
    filename = str(settings.ZJW_COOKIE_FILE or "").strip()
    configured = bool(owner and filename)
    matches = owner is not None and user_id == owner
    view = ZjwSessionResponse(
        configured=configured, owner_matches=matches,
        status="pending" if configured else "unconfigured",
    )
    if not configured:
        view.reason = "请配置 ZJW_COOKIE_FILE 和有效的 ZJW_COOKIE_OWNER_ID。"
    elif not matches:
        view.reason = "当前管理员不是该登录态的归属用户。"
    else:
        return view, Path(filename)
    return view, None


def _state_name(name: str) -> str:
    return f"{name}.status.json"


def _load_state(name: str, directory: int) -> _SessionState | None:
    try:
        raw, _ = read_private_file(_state_name(name), dir_fd=directory)
    except ZjwCookieFileMissing:
        return None
    try:
        return _SessionState.model_validate_json(raw)
    except ValidationError:
        return None


def _should_skip_scheduled_check(
    state: _SessionState | None,
    *,
    same_file: bool,
    force: bool,
    now: datetime,
) -> bool:
    """判断是否跳过定时巡检：已失效或需人工验证直接暂停，瞬时受限在冷却后有限重试。"""
    if force or not same_file or state is None:
        return False
    if state.status == "expired":
        return True
    if state.status != "restricted":
        return False
    if state.reason == "captcha_required" or state.consecutive_failures >= _MAX_RESTRICTED_RETRIES:
        return True
    return (now - state.checked_at) < _RESTRICTED_RETRY_COOLDOWN


def _has_required_auth_cookies(
    before: list[SessionCookie],
    after: list[SessionCookie],
    now_ts: float,
) -> bool:
    """若原登录态带有 user_token，确认续期合并后它仍处于有效期内。"""
    had_required = any(
        cookie.domain == PAGE_HOST and cookie.path == "/" and cookie.name == _REQUIRED_AUTH_COOKIE
        for cookie in before
    )
    if not had_required:
        return True
    return any(
        cookie.domain == PAGE_HOST
        and cookie.path == "/"
        and cookie.name == _REQUIRED_AUTH_COOKIE
        and cookie.is_live(now_ts)
        for cookie in after
    )


def _auth_expires_at(cookies: list[SessionCookie]) -> datetime | None:
    """提取主站关键认证 Cookie 中最早的有限到期时间。"""
    expiries = [
        cookie.expires
        for cookie in cookies
        if cookie.domain == PAGE_HOST
        and cookie.path == "/"
        and cookie.name in _TRACKED_AUTH_COOKIES
        and cookie.expires > 0
    ]
    return datetime.fromtimestamp(min(expiries), UTC) if expiries else None


def _projection(
    view: ZjwSessionResponse, version: os.stat_result, state: _SessionState | None,
) -> ZjwSessionResponse:
    view.cookie_updated_at = datetime.fromtimestamp(version.st_mtime, UTC)
    if state is not None:
        view.checked_at = state.checked_at
        view.refreshed_at = state.refreshed_at
        if state.cookie_mtime == version.st_mtime_ns:
            if (
                state.status == "valid"
                and state.auth_expires_at is not None
                and datetime.now(UTC) >= state.auth_expires_at
            ):
                view.status = "pending"
                view.reason = "当前 Cookie 关键凭证已超过预计有效期，请等待自动巡检或点击「立即检测」。"
                return view
            view.status = state.status
            view.reason = _REASONS.get(state.reason) if state.reason else None
            return view
    view.reason = "当前 Cookie 文件等待巡检。"
    return view


def get_cookie_session(user_id: uuid.UUID | None) -> ZjwSessionResponse:
    """设置页只读查询，检查文件元数据和本地巡检记录。"""
    view, path = _configuration(user_id)
    if path is None:
        return view
    try:
        with _open_directory(path) as directory:
            version = private_file_info(path.name, dir_fd=directory)
            return _projection(view, version, _load_state(path.name, directory))
    except (ZjwCookieFileMissing, FileNotFoundError):
        view.reason = "组卷网授权 Cookie 文件不存在。"
    except (ZjwCookieError, OSError):
        view.reason = "组卷网本地登录态文件无法安全读取。"
    return view


@contextmanager
def _open_directory(path: Path):
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        yield directory
    finally:
        os.close(directory)


@contextmanager
def _session_lock(directory: int, name: str):
    lock_name = f"{name}.lock"
    fd = os.open(
        lock_name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
        0o600, dir_fd=directory,
    )
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise OSError
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if file_version(private_file_info(lock_name, dir_fd=directory)) != file_version(info):
            raise OSError
        yield
    finally:
        os.close(fd)


def _replace_private_file(
    directory: int, name: str, data: bytes, *, expected: os.stat_result | None = None,
) -> os.stat_result:
    if len(data) > MAX_COOKIE_FILE_BYTES:
        raise OSError
    temporary = f".zjw-{uuid.uuid4().hex}.tmp"
    fd = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory,
    )
    replaced = False
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            written = os.fstat(stream.fileno())
        try:
            current = private_file_info(name, dir_fd=directory)
        except ZjwCookieFileMissing:
            if expected is not None:
                raise
        else:
            if expected is not None and file_version(current) != file_version(expected):
                raise _CookieChanged
        os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        replaced = True
        return written
    finally:
        if not replaced:
            os.unlink(temporary, dir_fd=directory)


class _CookieChanged(Exception):
    pass


def _classify_response(
    status: int, location: str | None, body: str,
) -> tuple[CheckedStatus, ProbeReason | None]:
    if 300 <= status < 400:
        target = urlsplit(location or "")
        if _LOGIN_PATH.search(target.path) or (target.hostname or "").startswith(("sso.", "passport.", "login.")):
            return "expired", "login_required"
        return "restricted", "unexpected_redirect"
    restriction = RESTRICTED_STATUS_REASONS.get(status)
    if status == 200 and _VISITOR_SCRIPT.match(body):
        return "expired", "login_required"
    if status == 200 and (match := _USER_SCRIPT.match(body)):
        try:
            user, end = json.JSONDecoder().raw_decode(body, match.end())
        except (ValueError, RecursionError):
            return "pending", "unconfirmed"
        user_id = user.get("UserID") if isinstance(user, dict) else None
        if type(user_id) is int and user_id > 0 and body[end:].lstrip().startswith((",", ";")):
            return "valid", None
        return "pending", "unconfirmed"
    if not restriction:
        visible = BeautifulSoup(body, "html.parser").get_text(" ", strip=True) if body.lstrip().startswith("<") else body
        restriction = restriction_reason_from_html(visible, body)
    if restriction in _REASONS:
        return ("expired" if restriction == "login_required" else "restricted"), restriction
    if status != 200:
        return "pending", "request_failed"
    return "pending", "unconfirmed"


async def _read_body(response: httpx.Response) -> str:
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise ValueError
    if int(response.headers.get("content-length", "0")) > _BODY_LIMIT:
        raise ValueError
    body = bytearray()
    async for chunk in response.aiter_raw():
        if len(body) + len(chunk) > _BODY_LIMIT:
            raise ValueError
        body.extend(chunk)
    return body.decode("utf-8-sig")


async def _probe(cookie_header: str) -> tuple[CheckedStatus, ProbeReason | None, tuple[str, ...]]:
    try:
        async with asyncio.timeout(_TOTAL_TIMEOUT):
            target = await resolve_public_https_target(
                PROBE_URL, resolver=SystemPublicResolver(), approved_hosts={PAGE_HOST},
            )
            async with httpx.AsyncClient(
                transport=PinnedAsyncHTTPTransport(target), timeout=httpx.Timeout(5, connect=4),
                follow_redirects=False, trust_env=False,
            ) as client, client.stream(
                "GET", PROBE_URL,
                headers={
                    "Cookie": cookie_header,
                    "Accept": "*/*",
                    "Accept-Encoding": "identity",
                    "Accept-Language": "zh-CN,zh;q=0.9",
                    "Cache-Control": "no-cache",
                    "Referer": f"https://{PAGE_HOST}/",
                    "User-Agent": PROBE_USER_AGENT,
                },
            ) as response:
                code = response.status_code
                body = "" if 300 <= code < 400 or code in RESTRICTED_STATUS_REASONS else await _read_body(response)
                status, reason = _classify_response(code, response.headers.get("location"), body)
                headers = tuple(response.headers.get_list("set-cookie")) if status == "valid" else ()
                return status, reason, headers
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError):
        return "pending", "request_failed", ()


async def check_cookie_session(user_id: uuid.UUID | None, *, force: bool) -> ZjwSessionResponse:
    """手动与定时共用单飞锁，并在同一文件版本下发布检测结果。"""
    view, path = _configuration(user_id)
    if path is None:
        return view
    try:
        with _open_directory(path) as directory, _session_lock(directory, path.name):
            return await _check_locked(view, directory, path.name, force=force)
    except BlockingIOError:
        view = get_cookie_session(user_id)
        view.reason = "登录态正在巡检或保存，请稍后查看。"
    except _CookieChanged:
        view = get_cookie_session(user_id)
    except ZjwCookieError as exc:
        view.reason = exc.reason
    except OSError:
        view.reason = "组卷网本地登录态文件无法安全读写。"
    return view


async def _check_locked(
    view: ZjwSessionResponse, directory: int, name: str, *, force: bool,
) -> ZjwSessionResponse:
    version = private_file_info(name, dir_fd=directory)
    state = _load_state(name, directory)
    now = datetime.now(UTC)
    same_file = state is not None and state.cookie_mtime == version.st_mtime_ns
    if _should_skip_scheduled_check(state, same_file=same_file, force=force, now=now):
        return _projection(view, version, state)
    raw, version = read_private_file(name, dir_fd=directory)
    cookies = parse_session_cookies(decode_cookie_file(raw))
    header = probe_cookie_header(cookies, PROBE_PATH, now.timestamp())
    status, reason, set_cookies = (
        await _probe(header) if header else ("expired", "login_required", ())
    )
    now = datetime.now(UTC)
    if file_version(private_file_info(name, dir_fd=directory)) != file_version(version):
        raise _CookieChanged
    refreshed_at = state.refreshed_at if same_file and state is not None else None
    current_cookies = cookies
    if status == "valid":
        updated = merge_set_cookies(cookies, set_cookies, PROBE_PATH, now.timestamp()) if set_cookies else cookies
        if (
            not probe_cookie_header(updated, PROBE_PATH, now.timestamp())
            or not _has_required_auth_cookies(cookies, updated, now.timestamp())
        ):
            status, reason = "expired", "login_required"
        else:
            current_cookies = updated
            if set_cookies and updated is not cookies:
                version = _replace_private_file(
                    directory, name, serialize_session_cookies(updated), expected=version,
                )
                refreshed_at = now
    failures = state.consecutive_failures if same_file and state is not None else 0
    auth_expires_at = (
        _auth_expires_at(current_cookies)
        if status == "valid"
        else (state.auth_expires_at if same_file and state is not None else None)
    )
    state = _SessionState(
        status=status, checked_at=now, refreshed_at=refreshed_at,
        cookie_mtime=version.st_mtime_ns, reason=reason,
        consecutive_failures=0 if status == "valid" else failures + 1,
        auth_expires_at=auth_expires_at,
    )
    _replace_private_file(directory, _state_name(name), state.model_dump_json().encode())
    return _projection(view, version, state)
