"""服务器本地组卷网 Cookie。只在归属用户的任务里读取，不进入任务记录。"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import stat
import time
import uuid

from app.config import settings
from app.services.zjw.script_runtime import REPO_ROOT


PAGE_HOST = "zujuan.xkw.com"
ANSWER_IMAGE_HOST = "imzujuan.xkw.com"
ALLOWED_COOKIE_HOSTS = frozenset({PAGE_HOST, ANSWER_IMAGE_HOST})
MAX_COOKIE_FILE_BYTES = 64 * 1024


@dataclass(frozen=True)
class CookieAvailability:
    """Cookie 可用性检查结果：是否可用与不可用原因。"""
    available: bool
    reason: str | None


@dataclass(frozen=True)
class ZjwCookieJar:
    """按主机拆开的 Cookie 头。文本格式只有试卷站 host-only。"""

    headers: dict[str, str] = field(repr=False)

    def header_for(self, host: str) -> str | None:
        """返回指定主机的 Cookie 头，缺失时返回 None。"""
        value = self.headers.get(host.lower().rstrip("."))
        return value or None


class ZjwCookieError(RuntimeError):
    """组卷网 Cookie 加载失败异常，携带原因码。"""
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ZjwCookieFileMissing(ZjwCookieError):
    """文件缺失时提供可区分且脱敏的错误。"""

    def __init__(self) -> None:
        super().__init__("组卷网授权 Cookie 文件不存在")


def cookie_availability(user_id: uuid.UUID | None) -> CookieAvailability:
    """尝试加载用户 Cookie，返回可用性与失败原因。"""
    try:
        load_cookie_jar(user_id)
    except ZjwCookieError as exc:
        return CookieAvailability(False, exc.reason)
    return CookieAvailability(True, None)


def resolve_backend_path(raw: str) -> Path:
    """将配置路径规范化为绝对路径；相对路径统一以 backend/ 为基准。"""

    candidate = Path(raw.strip())
    if candidate.is_absolute():
        return Path(os.path.normpath(candidate))
    return Path(os.path.normpath(REPO_ROOT / "backend" / candidate))


def load_cookie_jar(user_id: uuid.UUID | None) -> ZjwCookieJar:
    """读取 0600 Cookie 文件。失败原因不含路径、内容或归属标识。"""

    if not _owner_matches(user_id):
        raise ZjwCookieError("当前账号与组卷网授权 Cookie 的归属不一致")
    raw_path = str(settings.ZJW_COOKIE_FILE or "").strip()
    if not raw_path:
        raise ZjwCookieFileMissing()
    resolved_path = str(resolve_backend_path(raw_path))
    raw, _ = read_private_file(resolved_path)
    return ZjwCookieJar(headers=parse_cookie_text(decode_cookie_file(raw), hostwide_only=True))


def private_file_info(path: str, *, dir_fd: int | None = None) -> os.stat_result:
    """校验私有文件本身，兼容相对于已打开目录的文件名。"""

    try:
        info = os.lstat(path, dir_fd=dir_fd)
    except FileNotFoundError:
        raise ZjwCookieFileMissing() from None
    except PermissionError:
        raise ZjwCookieError("组卷网授权 Cookie 文件权限不正确") from None
    except OSError:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
        raise ZjwCookieError("组卷网授权 Cookie 文件权限不正确")
    if info.st_size > MAX_COOKIE_FILE_BYTES:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取")
    return info


def file_version(info: os.stat_result) -> tuple[int, int, int, int]:
    """比较原子替换及原地写入前后的文件版本。

    不含 ctime：macOS 会在写入后补加 com.apple.macl 等扩展属性，只改 ctime 不改内容，
    计入后每次写入都会被误判为新版本。原子替换会换 inode，原地写入会改 mtime 或大小。
    """
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)


def read_private_file(path: str, *, dir_fd: int | None = None) -> tuple[bytes, os.stat_result]:
    """仅打开和读取安全检查时看到的 0600 普通文件。"""
    info = private_file_info(path, dir_fd=dir_fd)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags, dir_fd=dir_fd)
    except FileNotFoundError:
        raise ZjwCookieFileMissing() from None
    except PermissionError:
        raise ZjwCookieError("组卷网授权 Cookie 文件权限不正确") from None
    except OSError:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取") from None
    try:
        opened = os.fstat(fd)
        if file_version(opened) != file_version(info) or not stat.S_ISREG(opened.st_mode) or stat.S_IMODE(opened.st_mode) != 0o600:
            raise ZjwCookieError("组卷网授权 Cookie 文件权限不正确")
        chunks: list[bytes] = []
        remaining = MAX_COOKIE_FILE_BYTES + 1
        while remaining > 0:
            block = os.read(fd, min(8192, remaining))
            if not block:
                break
            chunks.append(block)
            remaining -= len(block)
        raw = b"".join(chunks)
        if file_version(os.fstat(fd)) != file_version(opened):
            raise ZjwCookieError("组卷网授权 Cookie 文件已变更，请重试")
    except OSError:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取") from None
    finally:
        os.close(fd)
    if len(raw) > MAX_COOKIE_FILE_BYTES:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取")
    return raw, opened


def decode_cookie_file(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeError:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取") from None


def _owner_matches(user_id: uuid.UUID | None) -> bool:
    return user_id is not None and configured_cookie_owner() == user_id


def configured_cookie_owner() -> uuid.UUID | None:
    """读取合法的本机 Cookie 归属配置。"""
    configured = str(settings.ZJW_COOKIE_OWNER_ID or "").strip()
    if not configured:
        return None
    try:
        return uuid.UUID(configured)
    except (TypeError, ValueError):
        return None


def parse_cookie_text(text: str, *, hostwide_only: bool = False) -> dict[str, str]:
    stripped = text.strip()
    if not stripped:
        raise ZjwCookieError("组卷网授权 Cookie 文件无法读取")
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            payload = json.loads(stripped)
        except (ValueError, RecursionError):
            raise ZjwCookieError("组卷网授权 Cookie 文件无法读取") from None
        return _parse_cookie_json(payload, hostwide_only=hostwide_only)
    header = _normalize_cookie_header(stripped)
    return {PAGE_HOST: header}


def _parse_cookie_json(payload: object, *, hostwide_only: bool) -> dict[str, str]:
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
    now = time.time()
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
        if hostwide_only:
            # 导入抓取器的 Cookie 头按主机复用，只能携带全站有效的记录。
            expires = item.get("expires", -1)
            if item.get("path", "/") != "/" or (
                type(expires) in (int, float) and expires != -1 and expires <= now
            ):
                continue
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
