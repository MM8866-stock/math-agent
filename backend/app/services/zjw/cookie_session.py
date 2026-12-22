"""本机组卷网登录态巡检、半自动续登与安全投影。"""

import asyncio
import atexit
from collections.abc import Callable
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
import time
from typing import Any, Literal
from urllib.parse import urlsplit
import uuid

import httpx
from pydantic import AwareDatetime, BaseModel, Field, PrivateAttr, ValidationError

from app.config import settings
from app.services.zjw import source_gate
from app.services.safe_http import (
    PinnedAsyncHTTPTransport,
    SystemPublicResolver,
    resolve_public_https_target,
)
from app.services.zjw.cookie_renew import (
    STREAM_VIEWPORT_HEIGHT,
    STREAM_VIEWPORT_WIDTH,
    InteractiveLoginResult,
    _backend_relative_path,
    credentials_status,
    delete_zjw_credentials,
    ensure_private_directory,
    resolve_browser_profile_dir,
    run_zjw_cookie_renewal,
    save_zjw_credentials,
    send_zjw_interactive_login_command,
    start_zjw_interactive_login_process,
    terminate_zjw_interactive_login_process,
    wait_zjw_interactive_login_process,
)
from app.services.zjw import maintenance as upkeep
from app.services.zjw.maintenance import (
    LOGIN_REASONS as _INTERACTIVE_LOGIN_REASONS,
    PROBE_REASONS as _REASONS,
    ProbeReason,
)
from app.utils.errors import BusinessError, ErrorCode
from app.services.zjw.question_cookie import (
    MAX_COOKIE_FILE_BYTES,
    PAGE_HOST,
    ZjwCookieError,
    ZjwCookieJar,
    parse_cookie_text,
    ZjwCookieFileMissing,
    configured_cookie_owner,
    decode_cookie_file,
    file_version,
    private_file_info,
    read_private_file,
)
from app.services.zjw.restrictions import RESTRICTED_STATUS_REASONS, challenge_reason
from app.services.zjw.session_cookies import (
    BROWSER_USER_AGENT,
    SessionCookie,
    merge_set_cookies,
    parse_session_cookies,
    probe_cookie_header,
    serialize_session_cookies,
)

LOGIN_COMMAND = "node scripts/zjw/login-cookie.mjs"
PROBE_PATH = "/zujuan-api/user"
PROBE_URL = f"https://{PAGE_HOST}{PROBE_PATH}"
PROBE_USER_AGENT = BROWSER_USER_AGENT
_BODY_LIMIT = 128 * 1024
_TOTAL_TIMEOUT = 10
_VISITOR_SCRIPT = re.compile(r"\A\s*var\s+isvisitor\s*=\s*true\s*[,;]")
_USER_SCRIPT = re.compile(r"\A\s*var\s+isvisitor\s*=\s*false\s*,\s*userinfo\s*=\s*")
_LOGIN_PATH = re.compile(r"(?:^|[/_.-])(?:login|sign-?in|sso|passport)(?:$|[/_.-])", re.I)
_RESTRICTED_RETRY_COOLDOWN = timedelta(minutes=90)
_MAX_RESTRICTED_RETRIES = 3
# 会话型 Cookie 没有明确到期时间，只复用最近三个巡检周期内的有效结果。
_UNSTAMPED_COOKIE_TTL = timedelta(hours=3 * upkeep.CHECK_INTERVAL_HOURS)
_RENEW_RETRY_COOLDOWN = timedelta(hours=6)
_MAX_RENEW_RETRIES = 2
_REQUIRED_AUTH_COOKIE = "user_token"
_TRACKED_AUTH_COOKIES = frozenset({"user_token", "zujuan-core"})

SessionStatus = Literal["unconfigured", "pending", "valid", "expired", "restricted"]
CheckedStatus = Literal["pending", "valid", "expired", "restricted"]
InteractiveLoginStatus = Literal[
    "idle",
    "running",
    "succeeded",
    "cancelled",
    "timeout",
    "failed",
]
_RENEW_MISSING_COOKIE_REASONS = frozenset({
    "captcha_required",
    "credentials_invalid",
    "credentials_unconfigured",
    "renew_failed",
    "untrusted_login_origin",
})


class ZjwSessionResponse(BaseModel):
    """仅供设置接口返回的非敏感字段。"""

    # 本次巡检被来源暂停挡住时，历史投影不能用于确认或触发续登。
    _probe_blocked: bool = PrivateAttr(default=False)

    configured: bool
    owner_matches: bool
    status: SessionStatus
    reason: str | None = None
    checked_at: datetime | None = None
    refreshed_at: datetime | None = None
    cookie_updated_at: datetime | None = None
    auth_expires_at: AwareDatetime | None = None
    maintenance: upkeep.MaintenanceView | None = None
    login_command: str = LOGIN_COMMAND
    auto_check_enabled: bool = False
    auto_renew_enabled: bool = False
    credentials_configured: bool = False
    renew_attempted_at: datetime | None = None
    interactive_login_status: InteractiveLoginStatus = "idle"
    interactive_login_reason: str | None = None
    interactive_login_started_at: datetime | None = None
    interactive_login_finished_at: datetime | None = None


class _SessionState(BaseModel):
    status: CheckedStatus
    checked_at: AwareDatetime
    authenticated_at: AwareDatetime | None = None
    refreshed_at: AwareDatetime | None = None
    cookie_mtime: int
    cookie_version: tuple[int, int, int, int, int] | None = None
    reason: ProbeReason | None = None
    consecutive_failures: int = Field(ge=0)
    auth_expires_at: AwareDatetime | None = None
    renew_attempted_at: AwareDatetime | None = None
    renew_consecutive_failures: int = Field(default=0, ge=0)
    credentials_mtime: int | None = None


class _InteractiveLoginState(BaseModel):
    status: InteractiveLoginStatus
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None
    reason: str | None = None
    run_id: str | None = None


@dataclass(frozen=True)
class LoginFrameResult:
    """组卷网网页交互登录的最新单帧视图。"""

    seq: int
    width: int
    height: int
    jpeg_bytes: bytes | None
    active: bool


class _LoginFrameBuffer:
    """跨线程保留最新单帧 JPEG 并按序唤醒前端长轮询协程。"""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._lock = threading.Lock()
        self._waiters: set[asyncio.Future[None]] = set()
        self._seq = 0
        self._width = STREAM_VIEWPORT_WIDTH
        self._height = STREAM_VIEWPORT_HEIGHT
        self._jpeg_bytes: bytes | None = None
        self._closed = False

    def _notify_waiters_on_loop(self) -> None:
        with self._lock:
            waiters = list(self._waiters)
            self._waiters.clear()
        for future in waiters:
            if not future.done():
                future.set_result(None)

    def _schedule_notify(self) -> None:
        with suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self._notify_waiters_on_loop)

    def push_frame(self, jpeg_bytes: bytes, width: int, height: int) -> None:
        with self._lock:
            if self._closed:
                return
            self._seq += 1
            self._width = width
            self._height = height
            self._jpeg_bytes = jpeg_bytes
        self._schedule_notify()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._jpeg_bytes = None
        self._schedule_notify()

    def snapshot(self, *, since: int) -> tuple[LoginFrameResult, bool]:
        with self._lock:
            if self._closed:
                return LoginFrameResult(self._seq, self._width, self._height, None, False), True
            if self._jpeg_bytes is not None and self._seq > since:
                return LoginFrameResult(self._seq, self._width, self._height, self._jpeg_bytes, True), True
            return LoginFrameResult(self._seq, self._width, self._height, None, True), False

    async def wait_frame(self, *, since: int, timeout_seconds: float) -> LoginFrameResult:
        running_loop = asyncio.get_running_loop()
        deadline = running_loop.time() + max(0.0, timeout_seconds)
        while True:
            result, ready = self.snapshot(since=since)
            if ready:
                return result
            remaining = deadline - running_loop.time()
            if remaining <= 0:
                return result
            fut: asyncio.Future[None] = running_loop.create_future()
            with self._lock:
                if self._closed or (self._jpeg_bytes is not None and self._seq > since):
                    continue
                self._waiters.add(fut)
            try:
                await asyncio.wait_for(asyncio.shield(fut), timeout=min(remaining, 2.5))
            except TimeoutError:
                return self.snapshot(since=since)[0]
            finally:
                with self._lock:
                    self._waiters.discard(fut)


@dataclass
class _ActiveInteractiveLogin:
    task: asyncio.Task[None]
    proc: subprocess.Popen[str]
    lock_fd: int
    login_lock_fd: int
    profile_dir: Path
    run_id: str
    frame_buffer: _LoginFrameBuffer
    stdin_lock: threading.Lock = field(default_factory=threading.Lock)
    locks_closed: bool = False

    def close_locks(self) -> None:
        if self.locks_closed:
            return
        self.locks_closed = True
        for fd in (self.login_lock_fd, self.lock_fd):
            if fd >= 0:
                with suppress(OSError):
                    os.close(fd)


_ACTIVE_LOGINS: dict[Path, _ActiveInteractiveLogin] = {}


def _cleanup_active_logins_sync() -> None:
    for entry in list(_ACTIVE_LOGINS.values()):
        entry.frame_buffer.close()
        with suppress(Exception):
            terminate_zjw_interactive_login_process(entry.proc, profile_dir=entry.profile_dir)
        entry.close_locks()
    _ACTIVE_LOGINS.clear()


atexit.register(_cleanup_active_logins_sync)


async def shutdown_interactive_logins() -> None:
    """服务关闭或重启前终止仍在进行中的交互登录浏览器进程并清空帧缓冲。"""

    entries = list(_ACTIVE_LOGINS.items())
    for _, entry in entries:
        entry.frame_buffer.close()
        with suppress(Exception):
            terminate_zjw_interactive_login_process(entry.proc, profile_dir=entry.profile_dir)
        if not entry.task.done():
            entry.task.cancel()
    for _, entry in entries:
        if not entry.task.done():
            with suppress(asyncio.CancelledError, Exception):
                await entry.task
        entry.close_locks()
    _ACTIVE_LOGINS.clear()


def _configuration(user_id: uuid.UUID | None) -> tuple[ZjwSessionResponse, Path | None]:
    owner = configured_cookie_owner()
    filename = str(settings.ZJW_COOKIE_FILE or "").strip()
    configured = bool(owner and filename)
    matches = owner is not None and user_id == owner
    view = ZjwSessionResponse(
        configured=configured,
        owner_matches=matches,
        status="pending" if configured else "unconfigured",
        auto_check_enabled=settings.ZJW_COOKIE_AUTO_CHECK_ENABLED,
        auto_renew_enabled=settings.ZJW_COOKIE_AUTO_RENEW_ENABLED,
    )
    if not configured:
        view.reason = "请配置 ZJW_COOKIE_FILE 和有效的 ZJW_COOKIE_OWNER_ID。"
    elif not matches:
        view.reason = "当前管理员不是该登录态的归属用户。"
    else:
        cred_ok, _, _ = credentials_status()
        view.credentials_configured = cred_ok
        path = _backend_relative_path(filename)
        view.maintenance = _maintenance_view(path, owner)
        return view, path
    return view, None


def _state_name(name: str) -> str:
    return f"{name}.status.json"


def _login_state_name(name: str) -> str:
    return f"{name}.login.json"


def _load_state(name: str, directory: int) -> _SessionState | None:
    try:
        raw, _ = read_private_file(_state_name(name), dir_fd=directory)
    except ZjwCookieFileMissing:
        return None
    try:
        return _SessionState.model_validate_json(raw)
    except ValidationError:
        return None


def _load_login_state(name: str, directory: int) -> _InteractiveLoginState | None:
    try:
        raw, _ = read_private_file(_login_state_name(name), dir_fd=directory)
    except (ZjwCookieFileMissing, ZjwCookieError):
        return None
    try:
        return _InteractiveLoginState.model_validate_json(raw)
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


def _credentials_updated_after_failure(
    state: _SessionState,
    *,
    current_cred_ok: bool,
    current_cred_mtime: int | None,
) -> bool:
    if not current_cred_ok:
        return False
    return state.credentials_mtime is None or state.credentials_mtime != current_cred_mtime


def _should_skip_scheduled_renew(
    state: _SessionState | None,
    *,
    same_record: bool,
    force: bool,
    now: datetime,
    current_cred_ok: bool,
    current_cred_mtime: int | None,
) -> bool:
    """判断是否跳过定时自动续登，避免遇到验证码或错密时循环触发。"""
    if force or not same_record or state is None:
        return False
    if state.reason == "captcha_required":
        return True
    if state.reason == "credentials_unconfigured":
        return not current_cred_ok
    creds_updated = _credentials_updated_after_failure(
        state,
        current_cred_ok=current_cred_ok,
        current_cred_mtime=current_cred_mtime,
    )
    if state.reason == "credentials_invalid":
        return not creds_updated
    if creds_updated:
        return False
    if state.renew_consecutive_failures >= _MAX_RENEW_RETRIES:
        return True
    if state.renew_attempted_at is not None and (now - state.renew_attempted_at) < _RENEW_RETRY_COOLDOWN:
        return True
    return False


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


def _matches_cookie(state: _SessionState | None, version: os.stat_result | None) -> bool:
    if state is None:
        return False
    if version is None:
        return state.cookie_version is None and state.cookie_mtime == 0
    if state.cookie_version is not None:
        return state.cookie_version == file_version(version)
    # 旧记录仅凭 mtime 不能授权，但仍沿用同时间戳上的失效、验证码和失败保护。
    return state.status != "valid" and state.cookie_mtime == version.st_mtime_ns


def _projection(
    view: ZjwSessionResponse, version: os.stat_result, state: _SessionState | None,
) -> ZjwSessionResponse:
    view.cookie_updated_at = datetime.fromtimestamp(version.st_mtime, UTC)
    if state is not None:
        view.checked_at = state.checked_at
        view.refreshed_at = state.refreshed_at
        view.renew_attempted_at = state.renew_attempted_at
        if _matches_cookie(state, version):
            view.auth_expires_at = state.auth_expires_at
            now = datetime.now(UTC)
            if state.status == "valid" and state.auth_expires_at is not None and now >= state.auth_expires_at:
                view.status = "pending"
                view.reason = (
                    "当前 Cookie 关键凭证已超过预计有效期，请等待自动巡检或点击「立即检测」。"
                    if settings.ZJW_COOKIE_AUTO_CHECK_ENABLED
                    else "当前 Cookie 关键凭证已超过预计有效期，请点击「立即检测」或重新登录。"
                )
                return view
            if state.status == "valid" and (
                state.checked_at > now
                or (state.auth_expires_at is None and now - state.checked_at >= _UNSTAMPED_COOKIE_TTL)
            ):
                view.status = "pending"
                view.reason = "当前登录态缺少近期有效的巡检结果，请点击「立即检测」。"
                return view
            view.status = state.status
            if not view.credentials_configured and state.reason == "credentials_invalid":
                view.reason = _REASONS["credentials_unconfigured"]
            else:
                view.reason = _REASONS.get(state.reason) if state.reason else None
            return view
    view.status = "pending"
    gate = source_gate.status() if source_gate.restricted() else None
    captcha = state is not None and state.reason == "captcha_required"
    if gate is not None and gate.reason == "restricted":
        action = "请通过网页登录人工完成验证。" if captcha else "可点击「立即检测」核验登录态。"
        wait = "请等组卷网要求的等待期结束后再操作。" if gate.retry_after_seconds else ""
        mode = "自动补检暂缓" if view.auto_check_enabled else "自动检测已关闭"
        view.reason = f"组卷网访问受限，{mode}。{wait}{action}检测登录态不会恢复采集。"
    elif captcha:
        view.reason = "组卷网要求人工完成验证，请使用网页登录。"
    elif view.auto_check_enabled:
        view.reason = "当前登录态尚未核验。系统将自动核验，导入前也会检查。"
    else:
        view.reason = "当前登录态尚未核验。自动检测已关闭，请点击「立即检测」。"
    return view


def _projection_missing_cookie(
    view: ZjwSessionResponse, state: _SessionState | None,
) -> ZjwSessionResponse:
    if (
        state is not None
        and _matches_cookie(state, None)
        and state.reason in _RENEW_MISSING_COOKIE_REASONS
    ):
        view.status = state.status
        if not view.credentials_configured and state.reason == "credentials_invalid":
            view.reason = _REASONS["credentials_unconfigured"]
        else:
            view.reason = _REASONS[state.reason]
        view.checked_at = state.checked_at
        view.renew_attempted_at = state.renew_attempted_at
        return view
    view.reason = "组卷网授权 Cookie 文件不存在。"
    return view


def _is_interactive_login_active(path: Path) -> bool:
    key = Path(os.path.normpath(path))
    entry = _ACTIVE_LOGINS.get(key)
    if entry is None:
        return False
    if entry.task.done():
        _ACTIVE_LOGINS.pop(key, None)
        return False
    return True


def _login_lock_name(name: str) -> str:
    return f"{name}.login.lock"


def _repair_stale_running_login_state(
    cookie_path: Path,
    directory: int,
    stale_state: _InteractiveLoginState,
    view: ZjwSessionResponse,
) -> datetime | None:
    lock_name = _login_lock_name(cookie_path.name)
    lock_fd: int | None = None
    try:
        lock_fd = _try_acquire_named_lock(directory, lock_name)
    except (BlockingIOError, ZjwCookieError, OSError):
        return None
    try:
        latest = _load_login_state(cookie_path.name, directory)
        if (
            latest is None
            or latest.status != "running"
            or latest.run_id != stale_state.run_id
        ):
            return latest.finished_at if latest is not None else None
        repaired_at = datetime.now(UTC)
        repaired = _InteractiveLoginState(
            status="failed",
            started_at=latest.started_at,
            finished_at=repaired_at,
            reason="interrupted",
            run_id=latest.run_id,
        )
        _replace_private_file(
            directory,
            _login_state_name(cookie_path.name),
            repaired.model_dump_json().encode(),
        )
        _record_event(
            cookie_path, "login", "manual", "failed", _INTERACTIVE_LOGIN_REASONS["interrupted"], view=view,
        )
        return repaired_at
    except (ZjwCookieError, OSError):
        return None
    finally:
        if lock_fd is not None:
            with suppress(OSError):
                os.close(lock_fd)


def _apply_login_projection(
    view: ZjwSessionResponse,
    *,
    cookie_path: Path,
    directory: int,
    session_state: _SessionState | None,
) -> ZjwSessionResponse:
    login_state = _load_login_state(cookie_path.name, directory)
    if login_state is None:
        return view
    if login_state.status == "running":
        is_alive = _is_interactive_login_active(cookie_path) or _is_named_lock_held(
            directory, _login_lock_name(cookie_path.name),
        )
        view.interactive_login_started_at = login_state.started_at
        if is_alive:
            view.interactive_login_status = "running"
            view.interactive_login_reason = _INTERACTIVE_LOGIN_REASONS["running"]
            view.interactive_login_finished_at = None
        else:
            repaired_at = _repair_stale_running_login_state(cookie_path, directory, login_state, view)
            view.interactive_login_status = "failed"
            view.interactive_login_reason = _INTERACTIVE_LOGIN_REASONS["interrupted"]
            view.interactive_login_finished_at = repaired_at or login_state.finished_at
        return view

    if (
        session_state is not None
        and login_state.finished_at is not None
        and session_state.checked_at > login_state.finished_at
    ):
        return view

    view.interactive_login_status = login_state.status
    view.interactive_login_reason = (
        _INTERACTIVE_LOGIN_REASONS.get(login_state.reason)
        if login_state.reason
        else None
    )
    view.interactive_login_started_at = login_state.started_at
    view.interactive_login_finished_at = login_state.finished_at
    return view


class ZjwCookiePending(ZjwCookieError):
    """排队期间出现可补检的新版本，调用者需先释放采集槽。"""


def required_student_cookie_jar(user_id: uuid.UUID | None) -> ZjwCookieJar | None:
    """未配置或非归属任务按公开页面处理，归属任务禁止悄悄丢弃登录凭据。"""
    view, path = _configuration(user_id)
    if path is None:
        return None
    try:
        with _open_directory(path) as directory:
            # 巡检持锁跨越网络请求。只读方复用已发布的快照，轮换期间最多重读一次。
            for attempt in range(2):
                try:
                    state = _load_state(path.name, directory)
                    raw, version = read_private_file(path.name, dir_fd=directory)
                    if attempt == 0 and not _matches_cookie(state, version):
                        continue
                    if state != _load_state(path.name, directory):
                        continue
                    if file_version(version) == file_version(private_file_info(path.name, dir_fd=directory)):
                        break
                except ZjwCookieError:
                    # 原子替换也可能发生在 read_private_file 的检查与打开之间。
                    if attempt == 1:
                        raise
            else:
                raise ZjwCookieError("组卷网登录态正在更新，请稍后重试。")
            _projection(view, version, state)
            if settings.ZJW_COOKIE_AUTO_CHECK_ENABLED and _needs_update_check(version, state):
                raise ZjwCookiePending(view.reason or "组卷网登录态尚未核验。")
            if view.status != "valid" or view.reason is not None:
                raise ZjwCookieError(view.reason or "组卷网登录态尚未确认。")
            jar = ZjwCookieJar(headers=parse_cookie_text(decode_cookie_file(raw), hostwide_only=True))
            header = jar.header_for(PAGE_HOST) or ""
            if not any(part.strip().partition("=")[0] in _TRACKED_AUTH_COOKIES for part in header.split(";")):
                raise ZjwCookieError("未找到适用于组卷网原卷页面的登录凭据。")
            return jar
    except ZjwCookiePending:
        raise
    except ZjwCookieError as exc:
        if view.reason is not None:
            raise
        raise ZjwCookieError(f"{exc.reason} 请先在设置中检测组卷网登录态。") from None
    except OSError:
        raise ZjwCookieError("组卷网登录态文件无法安全读取，请先在设置中检测登录态。") from None


def student_cookie_jar(user_id: uuid.UUID | None) -> ZjwCookieJar | None:
    """可选的登录态可用性查询；实际采集使用严格读取。"""
    try:
        return required_student_cookie_jar(user_id)
    except ZjwCookieError:
        return None


def get_cookie_session(user_id: uuid.UUID | None) -> ZjwSessionResponse:
    """设置页只读查询，检查文件元数据和本地巡检记录。"""
    view, path = _configuration(user_id)
    if path is None:
        return view
    try:
        with _open_directory(path) as directory:
            state = _load_state(path.name, directory)
            try:
                version = private_file_info(path.name, dir_fd=directory)
            except ZjwCookieFileMissing:
                projected = _projection_missing_cookie(view, state)
            else:
                projected = _projection(view, version, state)
            return _apply_login_projection(
                projected, cookie_path=path, directory=directory, session_state=state,
            )
    except FileNotFoundError:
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


def _try_acquire_named_lock(directory: int, lock_name: str) -> int:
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
        return fd
    except Exception:
        os.close(fd)
        raise


def _is_named_lock_held(directory: int, lock_name: str) -> bool:
    try:
        info = private_file_info(lock_name, dir_fd=directory)
        fd = os.open(lock_name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except (ZjwCookieError, OSError):
        return False
    try:
        opened = os.fstat(fd)
        if file_version(opened) != file_version(info):
            return False
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


@contextmanager
def _named_lock(directory: int, lock_name: str, *, wait_seconds: float = 0):
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            fd = _try_acquire_named_lock(directory, lock_name)
            break
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.005)
    try:
        yield
    finally:
        os.close(fd)


def _session_lock(directory: int, name: str):
    return _named_lock(directory, f"{name}.lock")


def _renew_lock(directory: int, name: str):
    return _named_lock(directory, f"{name}.renew.lock")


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
        if expected is not None:
            # rename 可能更新 ctime。只为刚发布的同一文件和内容签发核验结果。
            published, final = read_private_file(name, dir_fd=directory)
            if not os.path.samestat(written, final) or published != data:
                raise _CookieChanged
            return final
        return written
    finally:
        if not replaced:
            os.unlink(temporary, dir_fd=directory)


class _CookieChanged(Exception):
    pass


def _read_journal(directory: int, name: str, owner: uuid.UUID) -> upkeep.Journal:
    try:
        data, _ = read_private_file(f"{name}.maintenance.json", dir_fd=directory)
    except ZjwCookieFileMissing:
        return upkeep.Journal(owner=owner)
    journal = upkeep.Journal.model_validate_json(data)
    return journal if journal.owner == owner else upkeep.Journal(owner=owner)


def _maintenance_view(path: Path, owner: uuid.UUID) -> upkeep.MaintenanceView:
    enabled = settings.ZJW_COOKIE_AUTO_CHECK_ENABLED
    now = datetime.now(UTC)
    try:
        with _open_directory(path) as directory:
            return _read_journal(directory, path.name, owner).project(enabled, now)
    except FileNotFoundError:
        return upkeep.Journal(owner=owner).project(enabled, now)
    except (OSError, ZjwCookieError, ValidationError):
        return upkeep.Journal(owner=owner).project(enabled, now, unreadable=True)


def _record_event(
    path: Path, action: upkeep.Action, source: upkeep.Source, outcome: upkeep.Outcome,
    reason: str | None = None, *, view: ZjwSessionResponse | None = None,
) -> None:
    """独立短锁串行合并历史，写入异常不改变原操作的结果。"""
    owner = configured_cookie_owner()
    if owner is None:
        return
    name = f"{path.name}.maintenance.json"
    enabled = settings.ZJW_COOKIE_AUTO_CHECK_ENABLED
    try:
        with _open_directory(path) as directory, _named_lock(directory, f"{name}.lock", wait_seconds=0.5):
            try:
                journal = _read_journal(directory, path.name, owner)
            except ValidationError:
                # 损坏的历史在下一次真实操作后重建，不保留任何原始内容。
                journal = upkeep.Journal(owner=owner, background_error=True)
            now = datetime.now(UTC)
            journal.append(upkeep.Event(
                at=now, action=action, source=source, outcome=outcome, reason=reason,
            ))
            _replace_private_file(directory, name, journal.model_dump_json().encode())
            if view is not None:
                view.maintenance = journal.project(enabled, now)
    except (OSError, ZjwCookieError, ValidationError):
        logging.getLogger(__name__).warning("组卷网维护记录未能保存。")
        if view is not None:
            view.maintenance = upkeep.Journal(owner=owner).project(enabled, datetime.now(UTC), unreadable=True)


def _needs_update_check(version: os.stat_result, state: _SessionState | None) -> bool:
    # 失败也是该版本的核验结果。验证码交给交互登录，不能通过更换文件反复探测。
    return not _matches_cookie(state, version) and (state is None or state.reason != "captcha_required")


def pending_cookie_update() -> tuple[int, ...] | None:
    """Worker 心跳只看文件版本和已发布的状态，不读凭据、不写入维护日志。"""
    filename = str(settings.ZJW_COOKIE_FILE or "").strip()
    if not settings.ZJW_COOKIE_AUTO_CHECK_ENABLED or not filename or configured_cookie_owner() is None:
        return None
    path = _backend_relative_path(filename)
    try:
        with _open_directory(path) as directory:
            version = private_file_info(path.name, dir_fd=directory)
            if not _needs_update_check(version, _load_state(path.name, directory)):
                return None
            if (source_gate.restricted() or _is_named_lock_held(directory, f"{path.name}.renew.lock")
                    or _is_named_lock_held(directory, _login_lock_name(path.name))):
                return None
            return file_version(version)
    except (OSError, ZjwCookieError):
        return None


async def ensure_current_cookie_checked(user_id: uuid.UUID | None) -> None:
    """采集准入前只补检新版本。结果由调用方按原权限和有效期重新严格读取。"""
    if not settings.ZJW_COOKIE_AUTO_CHECK_ENABLED:
        return
    view, path = _configuration(user_id)
    if path is None:
        return
    try:
        with _open_directory(path) as directory:
            deadline = time.monotonic() + _TOTAL_TIMEOUT + 1
            while True:
                version = private_file_info(path.name, dir_fd=directory)
                if not _needs_update_check(version, _load_state(path.name, directory)) or source_gate.restricted():
                    return
                try:
                    # 同定时任务串行；登录/续登先持 renew 锁，写文件时才短暂获取会话锁。
                    with (
                        _named_lock(directory, f"{path.name}.background.lock"),
                        _renew_lock(directory, path.name),
                        _session_lock(directory, path.name),
                    ):
                        if _is_named_lock_held(directory, _login_lock_name(path.name)):
                            return
                        await _check_locked(view, directory, path, force=False, source="update")
                        return
                except (BlockingIOError, _CookieChanged):
                    if time.monotonic() >= deadline:
                        return
                    await asyncio.sleep(0.1)
    except (OSError, ZjwCookieError):
        # 无法安全读取的本地文件由严格读取路径反馈，不能改为匿名访问。
        return


async def run_background_check(owner: uuid.UUID, *, source: upkeep.BackgroundSource) -> None:
    """仅后台任务记执行时间。跨进程合并相邻的启动、唤醒和定时触发。"""
    if not settings.ZJW_COOKIE_AUTO_CHECK_ENABLED or owner != configured_cookie_owner():
        return
    if source == "update":
        await ensure_current_cookie_checked(owner)
        return
    _, path = _configuration(owner)
    if path is None:
        return
    scheduled = source == "scheduled" and settings.ZJW_COOKIE_AUTO_RENEW_ENABLED
    try:
        with _open_directory(path) as directory:
            # 定时任务有独立职责，需要等执行中的补检结束，再判断是否重复。
            deadline = time.monotonic() + _TOTAL_TIMEOUT + 1
            while True:
                try:
                    fd = _try_acquire_named_lock(directory, f"{path.name}.background.lock")
                    break
                except BlockingIOError:
                    if not scheduled or time.monotonic() >= deadline:
                        return
                    await asyncio.sleep(0.1)
            try:
                if (_is_named_lock_held(directory, _login_lock_name(path.name))
                        or _is_named_lock_held(directory, f"{path.name}.renew.lock")):
                    return
                maintenance = _maintenance_view(path, owner)
                last = maintenance.last_background_at
                if scheduled:
                    last = next((item.at for item in maintenance.history
                                 if item.action == "check" and item.source == "scheduled"), None)
                if last and timedelta() <= datetime.now(UTC) - last < upkeep.DUPLICATE_WINDOW:
                    version = _optional_cookie_info(path.name, directory=directory)
                    if version is None or not _needs_update_check(version, _load_state(path.name, directory)):
                        return
                if source == "scheduled":
                    await check_and_maybe_renew_cookie_session(owner, force=False, source=source)
                else:
                    await check_cookie_session(owner, force=False, source=source)
            finally:
                os.close(fd)
    except (OSError, ZjwCookieError):
        _record_event(path, "check", source, "failed", upkeep.UNAVAILABLE)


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
        restriction = challenge_reason(body) if body.lstrip().startswith("<") else None
    if restriction in _REASONS:
        return ("expired" if restriction == "login_required" else "restricted"), restriction
    if status != 200:
        return "pending", "request_failed"
    if body.lstrip().startswith("<"):
        return _classify_probe_html(body)
    return "pending", "unconfirmed"


def _classify_probe_html(body: str) -> tuple[CheckedStatus, ProbeReason | None]:
    """仅处理 /zujuan-api/user 的独立提示或挑战页，HTML 永远不能证明已登录。"""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(body, "html.parser")
    content = soup.body or soup
    text = content.get_text(" ", strip=True).casefold().rstrip("。！!")
    if text in {"请先登录", "登录已失效", "login required", "session expired"}:
        return "expired", "login_required"
    if text in {"请输入验证码", "人机验证", "captcha"}:
        return "restricted", "captcha_required"
    for hidden in content.select("textarea[hidden]"):
        if hidden.get_text(strip=True) in {"acw_sc__v2", "acw_sc__v3"}:
            return "restricted", "access_restricted"
    if not text:
        for script in soup.find_all("script"):
            code = script.string or ""
            if re.search(r"\bfunction\s+check\s*\(\s*\)", code) and re.search(r"\bdocument\.cookie\s*=", code):
                return "restricted", "javascript_challenge"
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


async def _probe(
    cookie_header: str, *, check_version: Callable[[], None], probe_revision: str | None = None,
) -> tuple[CheckedStatus, ProbeReason | None, tuple[str, ...]]:
    try:
        async with source_gate.page_timeout(_TOTAL_TIMEOUT):
            target = await resolve_public_https_target(
                PROBE_URL, resolver=SystemPublicResolver(), approved_hosts={PAGE_HOST},
            )
            async with httpx.AsyncClient(
                transport=PinnedAsyncHTTPTransport(target), timeout=httpx.Timeout(5, connect=4),
                follow_redirects=False, trust_env=False,
            ) as client, source_gate.request_slot("probe", probe_revision=probe_revision):
                # DNS 和准入排队期间，外部工具可能已原子替换登录文件。
                check_version()
                async with client.stream(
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
                    if status == "restricted":
                        source_gate.pause(response.headers.get("retry-after"))
                    headers = tuple(response.headers.get_list("set-cookie")) if status == "valid" else ()
                    return status, reason, headers
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError):
        return "pending", "request_failed", ()


async def check_cookie_session(
    user_id: uuid.UUID | None, *, force: bool, source: upkeep.Source = "manual",
) -> ZjwSessionResponse:
    """手动与定时共用单飞锁，并在同一文件版本下发布检测结果。"""
    view, path = _configuration(user_id)
    if path is None:
        return view
    try:
        with _open_directory(path) as directory, _session_lock(directory, path.name):
            return await _check_locked(view, directory, path, force=force, source=source)
    except BlockingIOError:
        view = get_cookie_session(user_id)
        view.reason = "登录态正在巡检或保存，请稍后查看。"
        _record_event(path, "check", source, "skipped", upkeep.BUSY, view=view)
    except _CookieChanged:
        view = get_cookie_session(user_id)
        _record_event(path, "check", source, "skipped", upkeep.BUSY, view=view)
    except ZjwCookieFileMissing as exc:
        view.reason = exc.reason
        _record_event(path, "check", source, "pending", upkeep.MISSING, view=view)
    except ZjwCookieError as exc:
        view.reason = exc.reason
        _record_event(path, "check", source, "failed", upkeep.UNAVAILABLE, view=view)
    except OSError:
        view.reason = "组卷网本地登录态文件无法安全读写。"
        _record_event(path, "check", source, "failed", upkeep.UNAVAILABLE, view=view)
    return view


async def _check_locked(
    view: ZjwSessionResponse, directory: int, path: Path, *, force: bool,
    source: upkeep.Source,
) -> ZjwSessionResponse:
    name = path.name
    version = private_file_info(name, dir_fd=directory)
    state = _load_state(name, directory)
    now = datetime.now(UTC)
    same_file = _matches_cookie(state, version)
    if source == "update" and (
        not settings.ZJW_COOKIE_AUTO_CHECK_ENABLED or not _needs_update_check(version, state)
        or source_gate.restricted()
    ):
        return _projection(view, version, state)
    if (
        source == "scheduled" and not force and same_file and state is not None
        and settings.ZJW_COOKIE_AUTO_RENEW_ENABLED
        and view.maintenance is not None and view.maintenance.last_background_at is not None
        and timedelta() <= now - view.maintenance.last_background_at < upkeep.DUPLICATE_WINDOW
        and timedelta() <= now - state.checked_at < upkeep.DUPLICATE_WINDOW
    ):
        # 定时任务仍需判断临期续登，但同版本刚完成的核验无需重复发请求。
        return _apply_login_projection(
            _projection(view, version, state), cookie_path=path, directory=directory, session_state=state,
        )

    def skipped(reason: str = upkeep.SKIPPED) -> ZjwSessionResponse:
        _record_event(path, "check", source, "skipped", reason, view=view)
        _projection(view, version, state)
        if reason != upkeep.SKIPPED:
            view._probe_blocked = True
            if view.status not in {"expired", "restricted"}:
                view.status = "pending"
                view.reason = reason
        return _apply_login_projection(view, cookie_path=path, directory=directory, session_state=state)

    # 单独确认登录态，不改采集暂停标记。新文件定时只检查一次，失败后同样写入本版本结果。
    probe_revision = None
    gate = source_gate.status()
    if gate.reason == "restricted":
        if gate.retry_after_seconds:
            return skipped(upkeep.SOURCE_COOLDOWN)
        manual = force and source in {"manual", "login", "renew"}
        if not manual and not (source == "scheduled" and not same_file):
            return skipped(upkeep.SOURCE_BLOCKED)
        if state is not None and state.status == "restricted":
            if state.reason == "captcha_required" and (same_file or not manual):
                return skipped(upkeep.SOURCE_BLOCKED)
            if (same_file or state.reason == "rate_limited") and now - state.checked_at < _RESTRICTED_RETRY_COOLDOWN:
                return skipped(upkeep.SOURCE_COOLDOWN)
        probe_revision = gate.revision
    if _should_skip_scheduled_check(state, same_file=same_file, force=force, now=now):
        return skipped()
    raw, opened = read_private_file(name, dir_fd=directory)
    if file_version(opened) != file_version(version):
        raise _CookieChanged
    cookies = parse_session_cookies(decode_cookie_file(raw))
    header = probe_cookie_header(cookies, PROBE_PATH, now.timestamp())

    def check_version() -> None:
        if file_version(private_file_info(name, dir_fd=directory)) != file_version(version):
            raise _CookieChanged

    try:
        async with asyncio.timeout(_TOTAL_TIMEOUT if source == "update" else None):
            status, reason, set_cookies = (
                await _probe(header, check_version=check_version, probe_revision=probe_revision)
                if header else ("expired", "login_required", ())
            )
    except TimeoutError:
        status, reason, set_cookies = "pending", "request_failed", ()
    except source_gate.SourcePaused:
        return skipped(upkeep.SOURCE_BLOCKED)
    now = datetime.now(UTC)
    check_version()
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
    authenticated_at = state.authenticated_at if same_file and state is not None else None
    if status == "valid" and source in {"login", "renew"}:
        authenticated_at = now
    state = _SessionState(
        status=status,
        authenticated_at=authenticated_at,
        checked_at=now,
        refreshed_at=refreshed_at,
        cookie_mtime=version.st_mtime_ns,
        cookie_version=file_version(version),
        reason=reason,
        consecutive_failures=0 if status == "valid" else failures + 1,
        auth_expires_at=auth_expires_at,
        renew_attempted_at=state.renew_attempted_at if state is not None else None,
        renew_consecutive_failures=(
            state.renew_consecutive_failures if same_file and state is not None else 0
        ),
        credentials_mtime=state.credentials_mtime if same_file and state is not None else None,
    )
    _replace_private_file(directory, _state_name(name), state.model_dump_json().encode())
    _record_event(path, "check", source, status, _REASONS.get(reason), view=view)
    return _apply_login_projection(
        _projection(view, version, state),
        cookie_path=path,
        directory=directory,
        session_state=state,
    )


def _optional_cookie_info(name: str, *, directory: int) -> os.stat_result | None:
    try:
        return private_file_info(name, dir_fd=directory)
    except ZjwCookieFileMissing:
        return None


def _cookie_file_changed_during_renew(
    before: os.stat_result | None,
    after: os.stat_result | None,
) -> bool:
    if before is None and after is None:
        return False
    if before is None or after is None:
        return True
    return file_version(before) != file_version(after)


def _renewal_blocker(
    state: _SessionState | None, *, same_record: bool, force: bool, now: datetime,
) -> str | None:
    """启动浏览器前再次检查，不让自动续登或手动重试绕过站点等待要求。"""
    gate = source_gate.status()
    if gate.retry_after_seconds:
        return upkeep.SOURCE_COOLDOWN
    # 密码续登也可能单独遇到验证码，此时采集未必暂停。只能由用户交互完成验证。
    if state is not None and state.reason == "captcha_required" and (same_record or gate.reason == "restricted"):
        return _REASONS["captcha_required"]
    if gate.reason != "restricted":
        return None
    if not force:
        return upkeep.SOURCE_BLOCKED
    if state is not None and state.status == "restricted":
        if now - state.checked_at < _RESTRICTED_RETRY_COOLDOWN:
            return upkeep.SOURCE_COOLDOWN
    return None


async def renew_cookie_session(
    user_id: uuid.UUID | None, *, force: bool, source: upkeep.Source = "manual",
) -> ZjwSessionResponse:
    """使用持久化浏览器档案与本地 0600 凭据执行单飞半自动续登。"""
    view, path = _configuration(user_id)
    if path is None:
        return view
    try:
        with _open_directory(path) as directory, _renew_lock(directory, path.name):
            initial_version = _optional_cookie_info(path.name, directory=directory)
            state = _load_state(path.name, directory)
            cred_ok, cred_mtime, cred_path = credentials_status()
            same_record = _matches_cookie(state, initial_version)
            now = datetime.now(UTC)
            if blocker := _renewal_blocker(state, same_record=same_record, force=force, now=now):
                view = get_cookie_session(user_id)
                view.reason = blocker
                view._probe_blocked = True
                if view.status == "valid":
                    view.status = "pending"
                _record_event(path, "renew", source, "skipped", blocker, view=view)
                return view
            if _should_skip_scheduled_renew(
                state,
                same_record=same_record,
                force=force,
                now=now,
                current_cred_ok=cred_ok,
                current_cred_mtime=cred_mtime,
            ):
                projected = (
                    _projection(view, initial_version, state)
                    if initial_version is not None
                    else _projection_missing_cookie(view, state)
                )
                return _apply_login_projection(
                    projected, cookie_path=path, directory=directory, session_state=state,
                )

            # 续登子进程写 Cookie 时会获取 <cookie>.lock，调用前不能持有 _session_lock。
            result = await asyncio.to_thread(
                run_zjw_cookie_renewal,
                cookie_path=path,
                credentials_path=cred_path if cred_ok else None,
                profile_dir=resolve_browser_profile_dir(),
            )
            # 续登写入与复核之间不能让导入或心跳先抢到新版本。
            checked = None
            if result.outcome in ("renewed_from_profile", "renewed_by_password"):
                checked = await check_cookie_session(user_id, force=True, source="renew")

        if checked is not None:
            if checked._probe_blocked:
                return checked
            finished_at = datetime.now(UTC)
            confirmed = checked.status == "valid" and checked.reason is None
            _record_event(
                path, "renew", source, "valid" if confirmed else "failed",
                None if confirmed else _INTERACTIVE_LOGIN_REASONS["session_probe_failed"], view=checked,
            )
            view.maintenance = checked.maintenance
            with _open_directory(path) as directory, _session_lock(directory, path.name):
                version = _optional_cookie_info(path.name, directory=directory)
                latest_state = _load_state(path.name, directory)
                if version is not None and latest_state is not None and _matches_cookie(latest_state, version):
                    creds_changed = _credentials_updated_after_failure(
                        state, current_cred_ok=cred_ok, current_cred_mtime=cred_mtime,
                    ) if state is not None else False
                    prev_renew_failures = (
                        state.renew_consecutive_failures
                        if state is not None and same_record and not creds_changed
                        else 0
                    )
                    if latest_state.status == "valid":
                        updated_state = latest_state.model_copy(
                            update={
                                "refreshed_at": latest_state.refreshed_at or finished_at,
                                "renew_attempted_at": finished_at,
                                "renew_consecutive_failures": 0,
                                "credentials_mtime": cred_mtime,
                            }
                        )
                    else:
                        updated_state = latest_state.model_copy(
                            update={
                                "renew_attempted_at": finished_at,
                                "renew_consecutive_failures": prev_renew_failures + 1,
                                "credentials_mtime": cred_mtime,
                            }
                        )
                    _replace_private_file(
                        directory, _state_name(path.name), updated_state.model_dump_json().encode(),
                    )
                    latest_cred_ok, _, _ = credentials_status()
                    view.credentials_configured = latest_cred_ok
                    return _apply_login_projection(
                        _projection(view, version, updated_state),
                        cookie_path=path,
                        directory=directory,
                        session_state=updated_state,
                    )
            return checked

        finished_at = datetime.now(UTC)
        next_status: CheckedStatus = "restricted" if result.outcome == "manual_required" else "expired"
        next_reason: ProbeReason = (
            "captcha_required"
            if result.outcome == "manual_required"
            else (result.reason if result.reason in _REASONS else "renew_failed")
        )
        # 记录实际操作的结果，即便随后写回状态时发生争用。
        _record_event(
            path, "renew", source, "restricted" if next_status == "restricted" else "failed",
            _REASONS[next_reason], view=view,
        )
        with _open_directory(path) as directory, _session_lock(directory, path.name):
            current_version = _optional_cookie_info(path.name, directory=directory)
            if _cookie_file_changed_during_renew(initial_version, current_version):
                return get_cookie_session(user_id)
            prev_state = state if same_record else None
            latest_cred_ok, latest_cred_mtime, _ = credentials_status()
            creds_changed_before = (
                _credentials_updated_after_failure(
                    prev_state, current_cred_ok=cred_ok, current_cred_mtime=cred_mtime,
                )
                if prev_state is not None
                else False
            )
            creds_changed_during = (
                latest_cred_ok != cred_ok or latest_cred_mtime != cred_mtime
            )
            prev_renew_failures = (
                prev_state.renew_consecutive_failures
                if prev_state is not None and not creds_changed_before
                else 0
            )
            recorded_cred_mtime = cred_mtime
            recorded_failures = prev_renew_failures + 1
            if creds_changed_during and next_reason == "credentials_invalid":
                if not latest_cred_ok:
                    next_reason = "credentials_unconfigured"
                    recorded_cred_mtime = None
                # 若续登期间刚修改凭据，保留失败当时测过的 cred_mtime，保证下轮自动续登能重新校验新凭据。
            view.credentials_configured = latest_cred_ok
            next_state = _SessionState(
                status=next_status,
                checked_at=finished_at,
                refreshed_at=prev_state.refreshed_at if prev_state is not None else None,
                cookie_mtime=current_version.st_mtime_ns if current_version is not None else 0,
                cookie_version=file_version(current_version) if current_version is not None else None,
                reason=next_reason,
                consecutive_failures=(prev_state.consecutive_failures if prev_state is not None else 0) + 1,
                auth_expires_at=prev_state.auth_expires_at if prev_state is not None else None,
                renew_attempted_at=finished_at,
                renew_consecutive_failures=recorded_failures,
                credentials_mtime=recorded_cred_mtime,
            )
            _replace_private_file(
                directory, _state_name(path.name), next_state.model_dump_json().encode(),
            )
            projected = (
                _projection(view, current_version, next_state)
                if current_version is not None
                else _projection_missing_cookie(view, next_state)
            )
            return _apply_login_projection(
                projected, cookie_path=path, directory=directory, session_state=next_state,
            )
    except BlockingIOError:
        view = get_cookie_session(user_id)
        if view.interactive_login_status == "running":
            view.reason = "正在通过网页登录组卷网，请先完成或关闭登录窗口。"
        else:
            view.reason = "登录态正在自动续登，请稍后查看。"
    except ZjwCookieError as exc:
        view.reason = exc.reason
    except OSError:
        view.reason = "组卷网本地登录态文件无法安全读写。"
    return view


def _write_login_state(
    cookie_path: Path,
    login_state: _InteractiveLoginState,
    *,
    expected_run_id: str | None = None,
) -> None:
    with _open_directory(cookie_path) as directory:
        if expected_run_id is not None:
            current = _load_login_state(cookie_path.name, directory)
            if current is not None and current.run_id not in (None, expected_run_id):
                return
        _replace_private_file(
            directory,
            _login_state_name(cookie_path.name),
            login_state.model_dump_json().encode(),
        )
        if login_state.status in ("succeeded", "cancelled", "timeout", "failed"):
            _record_event(
                cookie_path, "login", "manual",
                "valid" if login_state.status == "succeeded" else login_state.status,
                _INTERACTIVE_LOGIN_REASONS.get(login_state.reason),
            )


async def _watch_interactive_login(
    *,
    key: Path,
    cookie_path: Path,
    profile_dir: Path,
    user_id: uuid.UUID | None,
    entry: _ActiveInteractiveLogin,
    started_at: datetime,
) -> None:
    proc = entry.proc
    run_id = entry.run_id
    try:
        try:
            result = await asyncio.to_thread(
                wait_zjw_interactive_login_process,
                proc,
                profile_dir=profile_dir,
                on_frame=entry.frame_buffer.push_frame,
            )
        except asyncio.CancelledError:
            entry.frame_buffer.close()
            terminate_zjw_interactive_login_process(proc, profile_dir=profile_dir)
            with suppress(ZjwCookieError, OSError):
                _write_login_state(
                    cookie_path,
                    _InteractiveLoginState(
                        status="cancelled",
                        started_at=started_at,
                        finished_at=datetime.now(UTC),
                        reason="interrupted",
                        run_id=run_id,
                    ),
                    expected_run_id=run_id,
                )
            raise
        except Exception:
            entry.frame_buffer.close()
            terminate_zjw_interactive_login_process(proc, profile_dir=profile_dir)
            result = InteractiveLoginResult(outcome="failed", reason="login_failed")
        finally:
            entry.frame_buffer.close()

        # 维持 .renew.lock 与 .login.lock 直至完成巡检写回与 .login.json 终态写入，防止并发续登或重试窗口抢占中间态。
        if result.outcome == "authenticated":
            checked = await check_cookie_session(user_id, force=True, source="login")
            finished_at = datetime.now(UTC)
            if checked.checked_at is not None and finished_at <= checked.checked_at:
                finished_at = checked.checked_at + timedelta(microseconds=1)
            if checked.status == "valid" and not checked._probe_blocked:
                final_state = _InteractiveLoginState(
                    status="succeeded",
                    started_at=started_at,
                    finished_at=finished_at,
                    reason=None,
                    run_id=run_id,
                )
            else:
                final_state = _InteractiveLoginState(
                    status="failed",
                    started_at=started_at,
                    finished_at=finished_at,
                    reason="session_probe_failed",
                    run_id=run_id,
                )
        else:
            final_state = _InteractiveLoginState(
                status=result.outcome,
                started_at=started_at,
                finished_at=datetime.now(UTC),
                reason=result.reason or "login_failed",
                run_id=run_id,
            )
        with suppress(ZjwCookieError, OSError):
            _write_login_state(cookie_path, final_state, expected_run_id=run_id)
    finally:
        current = _ACTIVE_LOGINS.get(key)
        if current is entry:
            _ACTIVE_LOGINS.pop(key, None)
        entry.close_locks()


async def start_interactive_login(user_id: uuid.UUID | None) -> ZjwSessionResponse:
    """异步拉起有界面持久化浏览器完成组卷网人工登录并自动收敛本地登录态。"""

    view, path = _configuration(user_id)
    if path is None:
        if not view.configured:
            raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, view.reason or "组卷网登录态尚未配置。")
        raise BusinessError(ErrorCode.PERMISSION_DENIED, view.reason or "当前管理员不是该登录态的归属用户。")

    key = Path(os.path.normpath(path))
    if _is_interactive_login_active(key):
        return get_cookie_session(user_id)

    try:
        ensure_private_directory(path.parent)
    except ZjwCookieError as exc:
        raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, exc.reason) from None

    now = datetime.now(UTC)
    run_id = uuid.uuid4().hex
    lock_fd: int | None = None
    login_lock_fd: int | None = None
    try:
        with _open_directory(path) as directory:
            try:
                lock_fd = _try_acquire_named_lock(directory, f"{path.name}.renew.lock")
            except BlockingIOError:
                if _is_named_lock_held(directory, _login_lock_name(path.name)):
                    return get_cookie_session(user_id)
                raise BusinessError(
                    ErrorCode.RESOURCE_IN_USE,
                    "组卷网登录态正在自动续登，请稍后再试。",
                    details={"reason": "zjw_renew_in_progress"},
                ) from None

            try:
                login_lock_fd = _try_acquire_named_lock(directory, _login_lock_name(path.name))
            except BlockingIOError:
                with suppress(OSError):
                    os.close(lock_fd)
                lock_fd = None
                return get_cookie_session(user_id)

            if source_gate.status().retry_after_seconds:
                raise BusinessError(ErrorCode.RESOURCE_IN_USE, upkeep.SOURCE_COOLDOWN)
            _replace_private_file(
                directory,
                _login_state_name(path.name),
                _InteractiveLoginState(status="running", started_at=now, run_id=run_id).model_dump_json().encode(),
            )
    except BusinessError:
        for fd in (login_lock_fd, lock_fd):
            if fd is not None:
                with suppress(OSError):
                    os.close(fd)
        raise
    except (ZjwCookieError, OSError):
        for fd in (login_lock_fd, lock_fd):
            if fd is not None:
                with suppress(OSError):
                    os.close(fd)
        raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, "组卷网本地登录态目录或锁文件不可安全操作。") from None

    assert lock_fd is not None and login_lock_fd is not None
    profile_dir = resolve_browser_profile_dir()
    try:
        proc = start_zjw_interactive_login_process(
            cookie_path=path,
            profile_dir=profile_dir,
        )
    except (OSError, ZjwCookieError):
        with suppress(ZjwCookieError, OSError):
            _write_login_state(
                path,
                _InteractiveLoginState(
                    status="failed",
                    started_at=now,
                    finished_at=datetime.now(UTC),
                    reason="browser_launch_failed",
                    run_id=run_id,
                ),
                expected_run_id=run_id,
            )
        for fd in (login_lock_fd, lock_fd):
            with suppress(OSError):
                os.close(fd)
        return get_cookie_session(user_id)

    entry = _ActiveInteractiveLogin(
        task=None,  # type: ignore[arg-type]
        proc=proc,
        lock_fd=lock_fd,
        login_lock_fd=login_lock_fd,
        profile_dir=profile_dir,
        run_id=run_id,
        frame_buffer=_LoginFrameBuffer(asyncio.get_running_loop()),
    )
    task = asyncio.create_task(
        _watch_interactive_login(
            key=key,
            cookie_path=path,
            profile_dir=profile_dir,
            user_id=user_id,
            entry=entry,
            started_at=now,
        )
    )
    entry.task = task
    _ACTIVE_LOGINS[key] = entry
    return get_cookie_session(user_id)


def _active_entry_for_user(user_id: uuid.UUID | None) -> tuple[Path, _ActiveInteractiveLogin | None]:
    view, path = _configuration(user_id)
    if path is None:
        if not view.configured:
            raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, view.reason or "组卷网登录态尚未配置。")
        raise BusinessError(ErrorCode.PERMISSION_DENIED, view.reason or "当前管理员不是该登录态的归属用户。")
    key = Path(os.path.normpath(path))
    entry = _ACTIVE_LOGINS.get(key)
    if entry is None or entry.task.done():
        return path, None
    return path, entry


async def wait_interactive_login_frame(
    user_id: uuid.UUID | None,
    *,
    since: int = 0,
    timeout_seconds: float = 2.5,
) -> LoginFrameResult:
    """长轮询获取组卷网网页交互登录的最新 JPEG 帧（不落盘、不写日志）。"""

    _, entry = _active_entry_for_user(user_id)
    if entry is None:
        return LoginFrameResult(
            seq=max(0, since),
            width=STREAM_VIEWPORT_WIDTH,
            height=STREAM_VIEWPORT_HEIGHT,
            jpeg_bytes=None,
            active=False,
        )
    return await entry.frame_buffer.wait_frame(since=max(0, since), timeout_seconds=timeout_seconds)


def send_interactive_login_inputs(
    user_id: uuid.UUID | None,
    events: list[dict[str, Any]],
) -> bool:
    """将网页画布中的指针/键盘/文本指令转发至受控无头浏览器。"""

    _, entry = _active_entry_for_user(user_id)
    if entry is None or not events:
        return False
    accepted = False
    with entry.stdin_lock:
        for event in events:
            if not send_zjw_interactive_login_command(entry.proc, event):
                break
            accepted = True
    return accepted


async def cancel_interactive_login(user_id: uuid.UUID | None) -> ZjwSessionResponse:
    """主动取消当前运行中的组卷网交互登录并等待收敛。"""

    _, entry = _active_entry_for_user(user_id)
    if entry is not None:
        entry.frame_buffer.close()
        with entry.stdin_lock:
            sent_cancel = send_zjw_interactive_login_command(entry.proc, {"type": "cancel"})
        if sent_cancel:
            try:
                await asyncio.wait_for(asyncio.shield(entry.task), timeout=2.0)
            except TimeoutError:
                terminate_zjw_interactive_login_process(entry.proc, profile_dir=entry.profile_dir)
                if not entry.task.done():
                    entry.task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await entry.task
        else:
            terminate_zjw_interactive_login_process(entry.proc, profile_dir=entry.profile_dir)
            if not entry.task.done():
                entry.task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await entry.task
    return get_cookie_session(user_id)


def upsert_zjw_credentials(
    user_id: uuid.UUID | None, *, username: str, password: str,
) -> ZjwSessionResponse:
    """校验归属与配置后以 0600 原子写入本机组卷网凭据文件。"""

    view, path = _configuration(user_id)
    if path is None:
        if not view.configured:
            raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, view.reason or "组卷网登录态尚未配置。")
        raise BusinessError(ErrorCode.PERMISSION_DENIED, view.reason or "当前管理员不是该登录态的归属用户。")
    try:
        save_zjw_credentials(username, password)
    except ZjwCookieError as exc:
        raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, exc.reason) from None
    return get_cookie_session(user_id)


def clear_zjw_credentials(user_id: uuid.UUID | None) -> ZjwSessionResponse:
    """安全删除本机组卷网凭据文件，并同步刷新错误原因与跳过状态。"""

    view, path = _configuration(user_id)
    if path is None:
        if not view.configured:
            raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, view.reason or "组卷网登录态尚未配置。")
        raise BusinessError(ErrorCode.PERMISSION_DENIED, view.reason or "当前管理员不是该登录态的归属用户。")
    try:
        delete_zjw_credentials()
    except ZjwCookieError as exc:
        raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, exc.reason) from None

    for attempt in range(10):
        try:
            with _open_directory(path) as directory, _session_lock(directory, path.name):
                state = _load_state(path.name, directory)
                if state is not None and state.reason == "credentials_invalid":
                    updated_state = state.model_copy(
                        update={
                            "reason": "credentials_unconfigured",
                            "credentials_mtime": None,
                        }
                    )
                    _replace_private_file(
                        directory,
                        _state_name(path.name),
                        updated_state.model_dump_json().encode(),
                    )
                break
        except BlockingIOError:
            if attempt == 9:
                break
            time.sleep(0.1)
        except (ZjwCookieError, OSError):
            break
    return get_cookie_session(user_id)


async def check_and_maybe_renew_cookie_session(
    user_id: uuid.UUID | None, *, force: bool = False,
    source: upkeep.Source = "manual",
) -> ZjwSessionResponse:
    """先巡检登录态；仅在开启自动续登且已失效或临期（非受限）时触发一次续登。"""
    checked = await check_cookie_session(user_id, force=force, source=source)
    if (
        not settings.ZJW_COOKIE_AUTO_RENEW_ENABLED
        or not checked.configured
        or not checked.owner_matches
        or checked._probe_blocked
        or source_gate.restricted()
        or checked.status == "restricted"
        or checked.interactive_login_status == "running"
    ):
        return checked

    should_renew = checked.status == "expired" or (
        checked.status == "pending"
        and checked.cookie_updated_at is None
        and checked.credentials_configured
    )
    if not should_renew and checked.status == "valid":
        _, path = _configuration(user_id)
        if path is not None:
            try:
                with _open_directory(path) as directory:
                    state = _load_state(path.name, directory)
                    if not _matches_cookie(state, private_file_info(path.name, dir_fd=directory)):
                        return checked
            except (ZjwCookieError, OSError):
                state = None
            lead = timedelta(minutes=settings.ZJW_COOKIE_RENEW_LEAD_MINUTES)
            if (
                state is not None
                and state.auth_expires_at is not None
                and (state.auth_expires_at - datetime.now(UTC)) <= lead
            ):
                should_renew = True
    if not should_renew:
        return checked
    return await renew_cookie_session(user_id, force=False, source=source)
