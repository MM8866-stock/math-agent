"""巡检与页面会话共用的 Cookie 记录和 RFC 6265 范围检查。"""

from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC
from email.utils import parsedate_to_datetime
import json
import logging
import re
import threading
import time

from app.services.zjw.question_cookie import (
    ALLOWED_COOKIE_HOSTS,
    PAGE_HOST,
    ZjwCookieError,
    parse_cookie_text,
)

logger = logging.getLogger(__name__)
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
CHALLENGE_COOKIE_TTL_SECONDS = 120
MAX_COOKIE_HEADER_BYTES = 2048
MAX_COOKIE_COUNT = 32
_SHARED_NAMES = frozenset({"acw_sc__v2", "acw_tc"})
_PROTECTED_NAMES = frozenset({"user_token", "zujuan-core", "bankid"})
_shared_lock = threading.Lock()

_COOKIE_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
_COOKIE_VALUE = re.compile(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*")
_MAX_AGE = re.compile(r"-?[0-9]{1,19}")


@dataclass(frozen=True)
class SessionCookie:
    domain: str
    name: str
    value: str = field(repr=False)
    path: str = "/"
    secure: bool = False
    expires: float = -1

    @property
    def key(self) -> tuple[str, str, str]:
        return self.domain, self.path, self.name

    def is_live(self, now: float) -> bool:
        return self.expires == -1 or self.expires > now


@dataclass(frozen=True)
class ChallengeCookie:
    """离线浏览器交回的 Cookie。生产协议必须显式声明作用域和到期时间。"""

    name: str
    value: str = field(repr=False)
    domain: str = PAGE_HOST
    path: str = "/"
    expires: float = -1


@dataclass(frozen=True)
class JavaScriptChallengeResult:
    cookies: tuple[ChallengeCookie, ...]
    timed_out: bool = False


def checked_challenge_cookies(result: JavaScriptChallengeResult | None) -> tuple[SessionCookie, ...]:
    """离线进程输出及注入的 runner 均须满足相同的作用域与容量约束。"""
    if not isinstance(result, JavaScriptChallengeResult) or result.timed_out:
        return ()
    if not isinstance(result.cookies, tuple) or not 0 < len(result.cookies) <= MAX_COOKIE_COUNT:
        return ()
    checked = {}
    for item in result.cookies:
        if (
            not isinstance(item, ChallengeCookie)
            or not _valid_pair(item.name, item.value)
            or not isinstance(item.domain, str) or item.domain.lower().removeprefix(".") != PAGE_HOST
            or not _valid_path(item.path)
            or type(item.expires) not in (int, float)
            or not (item.expires == -1 or 0 <= item.expires <= 253402300799)
        ):
            return ()
        cookie = SessionCookie(PAGE_HOST, item.name, item.value, path=item.path, expires=item.expires, secure=True)
        if cookie.key in checked:
            return ()
        checked[cookie.key] = cookie
    return tuple(checked.values()) if _within_cookie_budget(checked.values()) else ()


def _within_cookie_budget(cookies: Iterable[SessionCookie]) -> bool:
    # 每对一个等号，分隔符 "; " 只出现在相邻键值对之间。键和值均已限制为 ASCII。
    return sum(len(c.name) + len(c.value) + 3 for c in cookies) - 2 <= MAX_COOKIE_HEADER_BYTES


_shared: dict[str, tuple[SessionCookie, float]] = {}


def clear_shared_challenge_cookies() -> None:
    """清除本进程的短期票据，不触碰登录凭据。"""
    with _shared_lock:
        if _shared:
            _shared.clear()
            logger.info("ZJW page challenge cache cleared")


class PageCookies:
    """只用于主站 HTTPS 请求。已验证登录字段只从任务输入读取。"""

    def __init__(self, header: str | None = None, *, share: bool = False, previous: "PageCookies | None" = None):
        self.share = share
        self._cookies: dict[tuple[str, str, str], SessionCookie] = {}
        if previous is not None:
            self._cookies.update(previous._cookies)
        self._cookies = self._with_authorization(header)
        # 每轮只发布本轮新取得的票据，读取已有会话不延长共享期限。
        self._updates: dict[tuple[str, str, str], SessionCookie] = {}
        if share:
            with _shared_lock:
                for name, (cookie, deadline) in list(_shared.items()):
                    if time.monotonic() >= deadline or not cookie.is_live(time.time()):
                        del _shared[name]
                        logger.debug("ZJW page challenge cache expired")
                    else:
                        self._cookies[cookie.key] = cookie
                        logger.debug("ZJW page challenge cache hit")

    def _with_authorization(self, header: str | None) -> dict[tuple[str, str, str], SessionCookie]:
        if not header:
            return self._cookies
        merged = self._cookies.copy()
        for item in header.split(";"):
            name, sep, value = item.strip().partition("=")
            if sep:
                cookie = SessionCookie(PAGE_HOST, name, value)
                if name.lower() in _PROTECTED_NAMES or cookie.key not in merged:
                    merged[cookie.key] = cookie
        return merged

    def accept(self, headers: Iterable[str], path: str) -> bool:
        now = time.time()
        return self._apply((_parse_set_cookie(header, path, now) for header in headers), path, now)

    def accept_script(self, result: JavaScriptChallengeResult | None, path: str) -> bool:
        """只将脚本结果用于浏览器声明的域、路径和有效期，不改写其它会话字段。"""
        existing = {cookie.name.lower() for cookie in self._cookies.values()}
        now = time.time()
        cookies = (
            cookie for cookie in checked_challenge_cookies(result)
            if cookie.value and cookie.is_live(now)
            and (cookie.name.lower().startswith("acw_") or cookie.name.lower() not in existing)
        )
        return self._apply(cookies, path, now)

    def _apply(self, cookies: Iterable[SessionCookie | None], path: str, now: float) -> bool:
        """同域响应与已校验脚本结果均不能改写登录字段或扩大路径范围。"""
        accepted = False
        for cookie in cookies:
            if cookie is None or cookie.name.lower() in _PROTECTED_NAMES:
                continue
            if not _matches_path(cookie.path, path):
                continue
            updates = {**self._updates, cookie.key: cookie}
            if len(updates) > MAX_COOKIE_COUNT or not _within_cookie_budget(updates.values()):
                logger.warning("ZJW page session cookie limit exceeded")
                continue
            self._updates = updates
            if cookie.value and cookie.is_live(now):
                self._cookies[cookie.key] = cookie
                accepted = True
            else:
                # 保留删除记录，防止下一次合并磁盘授权头时复活旧值。
                self._cookies[cookie.key] = replace(cookie, value="", expires=0)
        return accepted

    def header(self, path: str = "/", *, authorization: str | None = None) -> str:
        return probe_cookie_header(list(self._with_authorization(authorization).values()), path, time.time())

    def publish(self) -> None:
        """仅成功请求新取得的两种全站票据可复用，读取不会续期。"""
        if not self.share:
            return
        with _shared_lock:
            for cookie in self._updates.values():
                if cookie.name not in _SHARED_NAMES or cookie.path != "/":
                    continue
                if cookie.value and cookie.is_live(time.time()):
                    _shared[cookie.name] = cookie, time.monotonic() + CHALLENGE_COOKIE_TTL_SECONDS
                    logger.info("ZJW page challenge cache updated ttl=%ds", CHALLENGE_COOKIE_TTL_SECONDS)
                else:
                    _shared.pop(cookie.name, None)


def _valid_pair(name: object, value: object) -> bool:
    return (
        isinstance(name, str) and _COOKIE_NAME.fullmatch(name) is not None
        and isinstance(value, str) and _COOKIE_VALUE.fullmatch(value) is not None
    )


def _valid_path(path: object) -> bool:
    return (
        isinstance(path, str) and path.startswith("/")
        and not any(char == ";" or ord(char) < 32 or ord(char) == 127 for char in path)
    )


def parse_session_cookies(text: str) -> list[SessionCookie]:
    """接受浏览器 JSON、按主机分组的 JSON 和旧单行 Cookie 文件。"""
    headers = parse_cookie_text(text)
    stripped = text.strip()
    if stripped.startswith(("[", "{")):
        payload = json.loads(stripped)
        items = payload.get("cookies") if isinstance(payload, dict) else payload
        if isinstance(items, list):
            return [_browser_cookie(item) for item in items]
    return [
        SessionCookie(domain, name, value)
        for domain, header in headers.items()
        for name, value in (pair.split("=", 1) for pair in header.split("; "))
        if _valid_pair(name, value)
    ]


def _browser_cookie(item: dict) -> SessionCookie:
    domain = str(item.get("domain") or PAGE_HOST).lower().lstrip(".").rstrip(".")
    name, value = item.get("name"), item.get("value")
    path, secure, expires = item.get("path", "/"), item.get("secure", False), item.get("expires", -1)
    if (
        not _valid_pair(name, value)
        or domain not in ALLOWED_COOKIE_HOSTS
        or not _valid_path(path)
        or not isinstance(secure, bool)
        or type(expires) not in (int, float)
        or not -1 <= expires <= 253402300799
    ):
        raise ZjwCookieError("组卷网授权 Cookie 文件格式不正确")
    return SessionCookie(domain, name, value, path, secure, expires)


def _matches_path(cookie_path: str, path: str) -> bool:
    return path == cookie_path or path.startswith(cookie_path if cookie_path.endswith("/") else cookie_path + "/")


def probe_cookie_header(cookies: list[SessionCookie], path: str, now: float) -> str:
    """仅发送主站目标路径的未过期 Cookie，长路径优先。"""
    scoped = (
        cookie for cookie in cookies
        if cookie.domain == PAGE_HOST and cookie.is_live(now)
        and _matches_path(cookie.path, path)
    )
    return "; ".join(
        f"{cookie.name}={cookie.value}" for cookie in sorted(scoped, key=lambda item: -len(item.path))
    )


def merge_set_cookies(
    cookies: list[SessionCookie], headers: tuple[str, ...], request_path: str, now: float,
) -> list[SessionCookie]:
    """仅接受主站对自身的更新。空值、过期和删除遵循服务端属性。"""
    updated = {cookie.key: cookie for cookie in cookies}
    for header in headers:
        cookie = _parse_set_cookie(header, request_path, now)
        if cookie is None:
            continue
        if cookie.is_live(now):
            updated[cookie.key] = cookie
        else:
            updated.pop(cookie.key, None)
    return list(updated.values()) if updated != {cookie.key: cookie for cookie in cookies} else cookies


def _parse_set_cookie(header: str, request_path: str, now: float) -> SessionCookie | None:
    pair, *attributes = header.split(";")
    name, _, value = pair.strip().partition("=")
    if "=" not in pair or not _valid_pair(name, value):
        return None
    attrs = {
        key.strip().lower(): raw.strip()
        for key, _, raw in (item.partition("=") for item in attributes)
    }
    if attrs.get("domain", PAGE_HOST).lower().removeprefix(".") != PAGE_HOST:
        return None
    path = attrs.get("path", "")
    if not _valid_path(path):
        path = request_path.rpartition("/")[0] or "/"
    secure = "secure" in attrs
    if (name.startswith("__Secure-") and not secure) or (
        name.startswith("__Host-") and (not secure or path != "/" or "domain" in attrs)
    ):
        return None
    max_age = attrs.get("max-age", "")
    if _MAX_AGE.fullmatch(max_age):
        seconds = int(max_age)
        expires = 0 if seconds <= 0 else min(now + seconds, 253402300799)
    else:
        expires = _expires_at(attrs.get("expires"))
    return SessionCookie(PAGE_HOST, name, value, path, secure, expires)


def _expires_at(raw: str | None) -> float:
    if raw is not None:
        try:
            parsed = parsedate_to_datetime(raw)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return max(0, parsed.timestamp())
        except (OSError, OverflowError, ValueError):
            pass
    return -1


def serialize_session_cookies(cookies: list[SessionCookie]) -> bytes:
    return (json.dumps({"cookies": [asdict(cookie) for cookie in cookies]}, ensure_ascii=True) + "\n").encode()
