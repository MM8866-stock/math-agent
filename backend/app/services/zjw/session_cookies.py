"""巡检用 Cookie 记录与 RFC 6265 范围检查。"""

from dataclasses import asdict, dataclass, field
from datetime import UTC
from email.utils import parsedate_to_datetime
import json
import re

from app.services.zjw.question_cookie import (
    ALLOWED_COOKIE_HOSTS,
    PAGE_HOST,
    ZjwCookieError,
    parse_cookie_text,
)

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


def probe_cookie_header(cookies: list[SessionCookie], path: str, now: float) -> str:
    """仅发送主站目标路径的未过期 Cookie，长路径优先。"""
    scoped = (
        cookie for cookie in cookies
        if cookie.domain == PAGE_HOST and cookie.is_live(now)
        and (path == cookie.path or path.startswith(cookie.path if cookie.path.endswith("/") else cookie.path + "/"))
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
