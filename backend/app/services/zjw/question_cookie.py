"""服务器本地组卷网 Cookie。只在归属用户的任务里读取，不进入任务记录。"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import stat
import uuid

from app.config import settings


PAGE_HOST = "zujuan.xkw.com"
ANSWER_IMAGE_HOST = "imzujuan.xkw.com"
ALLOWED_COOKIE_HOSTS = frozenset({PAGE_HOST, ANSWER_IMAGE_HOST})
_MAX_COOKIE_BYTES = 64 * 1024


@dataclass(frozen=True)
class CookieAvailability:
    """Cookie 可用性检查结果：是否可用与不可用原因。"""
    available: bool
    reason: str | None


@dataclass(frozen=True)
class ZjwCookieJar:
    """按主机拆开的 Cookie 头。文本格式只有试卷站 host-only。"""

    headers: dict[str, str]

    def header_for(self, host: str) -> str | None:
        """返回指定主机的 Cookie 头，缺失时返回 None。"""
        value = self.headers.get(host.lower().rstrip("."))
        return value or None


class ZjwCookieError(RuntimeError):
    """组卷网 Cookie 加载失败异常，携带原因码。"""
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def cookie_availability(user_id: uuid.UUID | None) -> CookieAvailability:
    """尝试加载用户 Cookie，返回可用性与失败原因。"""
    try:
        load_cookie_jar(user_id)
    except ZjwCookieError as exc:
        return CookieAvailability(False, exc.reason)
    return CookieAvailability(True, None)


def load_cookie_jar(user_id: uuid.UUID | None) -> ZjwCookieJar:
    """读取 0600 Cookie 文件。失败原因不含路径、内容或归属标识。"""

    if not _owner_matches(user_id):
        raise ZjwCookieError("当前账号与组卷网授权 Cookie 的归属不一致")
    path = str(settings.ZJW_COOKIE_FILE or "").strip()
    if not path:
        raise ZjwCookieError("组卷网授权 Cookie 文件不存在")
    try:
        info = os.lstat(path)
    except FileNotFoundError as exc:
        raise ZjwCookieError("组卷网授权 Cookie 文件不存在") from exc
    except PermissionError as exc:
        raise ZjwCookieError("组卷网授权 Cookie 文件权限不正确") from exc
    except OSError as exc:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
        raise ZjwCookieError("组卷网授权 Cookie 文件权限不正确")
    if info.st_size > _MAX_COOKIE_BYTES:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except PermissionError as exc:
        raise ZjwCookieError("组卷网授权 Cookie 文件权限不正确") from exc
    except OSError as exc:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取") from exc
    try:
        opened = os.fstat(fd)
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino) or not stat.S_ISREG(opened.st_mode) or stat.S_IMODE(opened.st_mode) != 0o600:
            raise ZjwCookieError("组卷网授权 Cookie 文件权限不正确")
        chunks: list[bytes] = []
        remaining = _MAX_COOKIE_BYTES + 1
        while remaining > 0:
            block = os.read(fd, min(8192, remaining))
            if not block:
                break
            chunks.append(block)
            remaining -= len(block)
        raw = b"".join(chunks)
    finally:
        os.close(fd)
    if len(raw) > _MAX_COOKIE_BYTES:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取")
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取") from exc
    return ZjwCookieJar(headers=_parse_cookie_text(text))


def _owner_matches(user_id: uuid.UUID | None) -> bool:
    configured = str(settings.ZJW_COOKIE_OWNER_ID or "").strip()
    if user_id is None or not configured:
        return False
    try:
        return uuid.UUID(configured) == user_id
    except (TypeError, ValueError):
        return False


def _parse_cookie_text(text: str) -> dict[str, str]:
    stripped = text.strip()
    if not stripped:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取")
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ZjwCookieError("组卷网授权 Cookie 文件无法读取") from exc
        return _parse_cookie_json(payload)
    header = _normalize_cookie_header(stripped)
    return {PAGE_HOST: header}


def _parse_cookie_json(payload: object) -> dict[str, str]:
    grouped: dict[str, list[str]] = {}
    if isinstance(payload, dict) and isinstance(payload.get("cookies"), list):
        items = payload["cookies"]
    elif isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        for host, value in payload.items():
            normalized = str(host).lower().rstrip(".")
            if normalized not in ALLOWED_COOKIE_HOSTS or not isinstance(value, str):
                raise ZjwCookieError("组卷网授权 Cookie 文件无法读取")
            grouped[normalized] = [_normalize_cookie_header(value)]
        return {host: parts[0] for host, parts in grouped.items()}
    else:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取")
    for item in items:
        if not isinstance(item, dict):
            raise ZjwCookieError("组卷网授权 Cookie 文件无法读取")
        name = item.get("name")
        value = item.get("value")
        domain = str(item.get("domain") or PAGE_HOST).lower().lstrip(".").rstrip(".")
        if (
            not isinstance(name, str)
            or not isinstance(value, str)
            or not name
            or any(char in name + value for char in "\r\n;")
            or domain not in ALLOWED_COOKIE_HOSTS
        ):
            raise ZjwCookieError("组卷网授权 Cookie 文件无法读取")
        grouped.setdefault(domain, []).append(f"{name}={value}")
    if not grouped:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取")
    return {host: _normalize_cookie_header("; ".join(parts)) for host, parts in grouped.items()}


def _normalize_cookie_header(value: str) -> str:
    parts = []
    for piece in value.split(";"):
        item = piece.strip()
        if not item or "=" not in item:
            raise ZjwCookieError("组卷网授权 Cookie 文件无法读取")
        name, raw_value = item.split("=", 1)
        name = name.strip()
        raw_value = raw_value.strip()
        if not name or any(char in name + raw_value for char in "\r\n;"):
            raise ZjwCookieError("组卷网授权 Cookie 文件无法读取")
        parts.append(f"{name}={raw_value}")
    if not parts:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取")
    return "; ".join(parts)
