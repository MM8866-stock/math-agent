"""Browser-session security boundary, independent of JWT/RPC authentication."""

import base64
import hashlib
import hmac
import ipaddress
import re
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from app.config import settings

COOKIE_NAME = "math_session"
FAMILY_COOKIE_NAME = "math_family"
INSTALLATION_HEADER = "x-browser-installation"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
COOKIE_PATH = "/api/v1"
COOKIE_MAX_AGE = 30 * 24 * 60 * 60
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def browser_origin() -> str | None:
    value = settings.BROWSER_AUTH_ORIGIN
    if not value:
        return None
    try:
        parsed = urlsplit(value)
        port = parsed.port
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path or parsed.query or parsed.fragment
                or value != f"{parsed.scheme}://{parsed.netloc}" or port == 0):
            return None
        if parsed.hostname != "localhost" and not ipaddress.ip_address(parsed.hostname).is_loopback:
            return None
        if parsed.scheme == "http" and (not settings.BROWSER_AUTH_ALLOW_LOCAL_HTTP or settings.ENV.strip().lower() == "production"):
            return None
        return value
    except ValueError:
        return None


def ensure_browser_config(request: Request) -> str:
    origin = browser_origin()
    if origin is None:
        raise HTTPException(503, "Browser authentication unavailable")
    try:
        if request.client is None or not ipaddress.ip_address(request.client.host).is_loopback:
            raise ValueError
        hosts = request.headers.getlist("host")
        if len(hosts) != 1:
            raise ValueError
        parsed = urlsplit("http://" + hosts[0])
        configured_host = urlsplit(origin).hostname
        if parsed.hostname != configured_host or parsed.username is not None or parsed.password is not None or parsed.path or parsed.query or parsed.fragment:
            raise ValueError
        if parsed.hostname != "localhost" and not ipaddress.ip_address(parsed.hostname or "").is_loopback:
            raise ValueError
    except ValueError:
        raise HTTPException(403, "Local access required") from None
    return origin


def require_csrf(request: Request) -> None:
    origin = ensure_browser_config(request)
    origins = request.headers.getlist("origin")
    csrf = request.headers.getlist("x-csrf-request")
    if origins != [origin] or csrf != ["1"]:
        raise HTTPException(403, "Request origin rejected")


def reject_authorization(request: Request) -> None:
    if request.headers.getlist("authorization"):
        raise HTTPException(401, "Authorization is not accepted")


def cookie_value(request: Request, cookie_name: str) -> str | None:
    # Ambiguous duplicate cookie names must not select an attacker-controlled value.
    values = []
    for header in request.headers.getlist("cookie"):
        for part in header.split(";"):
            name, sep, value = part.strip().partition("=")
            if sep and name == cookie_name:
                values.append(value)
    return values[0] if len(values) == 1 else None


def session_cookie(request: Request) -> str | None:
    return cookie_value(request, COOKIE_NAME)


def _decode_random(value: str) -> bytes | None:
    if not _TOKEN.fullmatch(value):
        return None
    try:
        decoded = base64.urlsafe_b64decode(value + "=")
        if len(decoded) != 32 or base64.urlsafe_b64encode(decoded).decode("ascii").rstrip("=") != value:
            return None
        return decoded
    except (ValueError, UnicodeError):
        return None


def family_key() -> bytes:
    key = _decode_random(settings.BROWSER_AUTH_FAMILY_KEY)
    if key is None:
        raise HTTPException(503, "Browser authentication unavailable")
    return key


def installation_family(request: Request) -> tuple[str, str]:
    """Return server-derived family id and deterministic cookie; neither is a session."""
    key = family_key()
    headers = request.headers.getlist(INSTALLATION_HEADER)
    installation = _decode_random(headers[0]) if len(headers) == 1 else None
    if installation is None:
        raise HTTPException(400, "Invalid installation")
    cookie_bytes = hmac.new(key, b"browser-family-cookie-v1\0" + installation, hashlib.sha256).digest()
    cookie = base64.urlsafe_b64encode(cookie_bytes).decode("ascii").rstrip("=")
    family_id = hmac.new(key, b"browser-family-id-v1\0" + cookie_bytes, hashlib.sha256).hexdigest()
    return family_id, cookie


def require_family(request: Request) -> str:
    family_id, expected = installation_family(request)
    actual = cookie_value(request, FAMILY_COOKIE_NAME)
    if actual is None or _decode_random(actual) is None or not hmac.compare_digest(actual, expected):
        raise HTTPException(401, "Invalid browser family")
    return family_id


def family_id_from_cookie(request: Request) -> str | None:
    """Business requests have only HttpOnly cookies, not the installation header.

    The family cookie is a separate control capability, not an identity.
    """
    key = family_key()
    cookie = cookie_value(request, FAMILY_COOKIE_NAME)
    decoded = _decode_random(cookie) if cookie is not None else None
    if decoded is None:
        return None
    return hmac.new(key, b"browser-family-id-v1\0" + decoded, hashlib.sha256).hexdigest()
