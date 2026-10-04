"""专用 HS256 验收令牌与不可绕过的安全投影、落盘出口；只使用标准库。

所有 CLI 输出和落盘都必须经过本模块；返回的 Issue 若含 SECRET_EXPOSURE，
调用方必须判失败，泄露不能当成可忽略项或可批准基线。
"""

import base64
import hashlib
import hmac
import math
import os
import re
import tempfile
from dataclasses import fields, is_dataclass
from decimal import Decimal
from pathlib import Path, PurePath
from urllib.parse import unquote, unquote_plus

from tools.migration_parity.format import MAX_JSON_DEPTH, canonical_bytes
from tools.migration_parity.model import Issue, ToolError

MASK = "***"
TOKEN_TTL_SECONDS = 300
MIN_SECRET_BYTES = 32
JWT_HEADER = {"alg": "HS256", "typ": "JWT"}
IDENTITY_CLAIMS = {
    "admin": ("admin", "00000000-0000-0000-0000-000000000001"),
    "user": ("user", "00000000-0000-0000-0000-000000000002"),
}
SENSITIVE_WORDS = frozenset({"authorization", "token", "secret", "password", "apikey"})
_WORDS = re.compile(r"[a-z0-9]+")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_TEMP_PREFIX = ".migration-parity-"
_TEMP_SUFFIX = ".tmp"


def b64url(value: bytes) -> str:
    """无填充 base64url；JWT 三个段共用同一编码。"""
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def sign_hs256(header_bytes: bytes, payload_bytes: bytes, secret: bytes) -> str:
    """以 HS256 组装令牌；算法不可协商，调用方不得再传其他 alg。"""
    signing_input = (b64url(header_bytes) + "." + b64url(payload_bytes)).encode("ascii")
    signature = hmac.new(secret, signing_input, hashlib.sha256).digest()
    return signing_input.decode("ascii") + "." + b64url(signature)


def issue_token(identity: str, secret: bytes, now: int) -> str | None:
    """按用例身份签发专用验收令牌。

    身份取值与用例一致：none 不产出 Authorization；admin/user 使用固定验收用户；
    expired 是 admin 载荷但 exp=now-1；invalid 是 admin 载荷但签名最后一位已篡改；
    其他身份一律拒绝。密钥必须显式传入且至少 32 字节，不足即失败。
    """
    if type(secret) is not bytes:
        raise ToolError("INVALID_JWT_SECRET")
    if len(secret) < MIN_SECRET_BYTES:
        raise ToolError("JWT_SECRET_TOO_SHORT")
    if type(now) is not int:
        raise ToolError("INVALID_JWT_TIME")
    if identity == "none":
        return None
    claims = IDENTITY_CLAIMS.get(identity)
    if claims is not None:
        role, user_id = claims
        expires_at = now + TOKEN_TTL_SECONDS
    elif identity == "expired":
        role, user_id = IDENTITY_CLAIMS["admin"]
        expires_at = now - 1
    elif identity == "invalid":
        role, user_id = IDENTITY_CLAIMS["admin"]
        expires_at = now + TOKEN_TTL_SECONDS
    else:
        raise ToolError("UNKNOWN_IDENTITY")
    payload = {"user_id": user_id, "role": role, "exp": expires_at}
    header_bytes = canonical_bytes(JWT_HEADER)
    payload_bytes = canonical_bytes(payload)
    if identity == "invalid":
        signing_input = (b64url(header_bytes) + "." + b64url(payload_bytes)).encode("ascii")
        signature = hmac.new(secret, signing_input, hashlib.sha256).digest()
        tampered = signature[:-1] + bytes([signature[-1] ^ 0x01])
        return signing_input.decode("ascii") + "." + b64url(tampered)
    return sign_hs256(header_bytes, payload_bytes, secret)


class _Guards:
    """登记秘密的文本与字节两种形态，长秘密优先遮罩。"""

    __slots__ = ("raws", "texts")

    def __init__(self, secrets: object) -> None:
        texts: list[str] = []
        raws: list[bytes] = []
        try:
            entries = list(secrets)
        except TypeError:
            raise ToolError("INVALID_SECRET_SET") from None
        for entry in entries:
            if type(entry) is str:
                if entry:
                    texts.append(entry)
                    raws.append(entry.encode("utf-8"))
            elif type(entry) in (bytes, bytearray, memoryview):
                raw = bytes(entry)
                if not raw:
                    continue
                raws.append(raw)
                try:
                    texts.append(raw.decode("utf-8"))
                except UnicodeDecodeError:
                    pass
        texts.sort(key=len, reverse=True)
        raws.sort(key=len, reverse=True)
        self.texts = tuple(texts)
        self.raws = tuple(raws)


def safe_projection(value: object, secrets: set[str]) -> tuple[object, list[Issue]]:
    """把 dataclass/二进制投影为普通 JSON 结构，再递归遮罩登记秘密。

    返回安全结构和泄露记录；投影不修改输入，循环、超深和不支持对象明确失败。
    """
    guards = _Guards(secrets)
    issues: list[Issue] = []
    projected = _project(value, "$", 0, guards, issues, set())
    return projected, issues


def safe_write_json(
    path: Path,
    value: object,
    secrets: set[str],
    *,
    exclusive: bool,
) -> list[Issue]:
    """投影、遮罩、编码全部完成后才原子发布到同目录 0600 临时文件。

    exclusive 用硬链接发布，任何已存在目标（含符号链接）都失败；非 exclusive
    同样拒绝符号链接目标，只替换普通文件。OSError 只转稳定代码，不回显路径。
    """
    projected, issues = safe_projection(value, secrets)
    payload = canonical_bytes(projected)
    target = Path(path)
    try:
        descriptor, temporary = tempfile.mkstemp(
            prefix=_TEMP_PREFIX, suffix=_TEMP_SUFFIX, dir=target.parent
        )
    except OSError:
        raise ToolError("OUTPUT_WRITE_FAILED") from None
    try:
        try:
            with os.fdopen(descriptor, "wb") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError:
            raise ToolError("OUTPUT_WRITE_FAILED") from None
        if exclusive:
            os.link(temporary, target)
        else:
            if os.path.islink(target):
                raise ToolError("OUTPUT_SYMLINK_REFUSED")
            os.replace(temporary, target)
    except FileExistsError:
        raise ToolError("OUTPUT_EXISTS") from None
    except OSError:
        raise ToolError("OUTPUT_WRITE_FAILED") from None
    finally:
        # exclusive 用硬链接发布后临时名仍然存在；成功与失败都必须清理。
        _discard(temporary)
    return issues


def _discard(temporary: str) -> None:
    """尽力清理临时文件；清理失败不能覆盖原始错误。"""
    try:
        os.unlink(temporary)
    except OSError:
        pass


def _leak(path: str) -> Issue:
    """泄露记录只描述形状，绝不带原文键、路径或值。"""
    return Issue("SECRET_EXPOSURE", path, MASK, MASK)


def _project(
    item: object,
    path: str,
    depth: int,
    guards: _Guards,
    issues: list[Issue],
    active: set[int],
) -> object:
    kind = type(item)
    if item is None or kind is bool:
        return item
    if kind is int:
        return item
    if kind is float:
        if not math.isfinite(item):
            raise ToolError("NONFINITE_JSON_NUMBER")
        return item
    if kind is Decimal:
        if not item.is_finite():
            raise ToolError("NONFINITE_JSON_NUMBER")
        return item
    if kind is str:
        return _project_text(item, path, guards, issues)
    if kind in (bytes, bytearray, memoryview):
        return _project_bytes(bytes(item), path, guards, issues)
    if isinstance(item, BaseException):
        return _project_text(_exception_text(item), path, guards, issues)
    if isinstance(item, PurePath):
        return _project_text(str(item), path, guards, issues)
    if is_dataclass(item) and not isinstance(item, type):
        return _project_container(
            {field.name: getattr(item, field.name) for field in fields(item)},
            True,
            path,
            depth,
            guards,
            issues,
            active,
        )
    if kind is dict:
        return _project_container(item, True, path, depth, guards, issues, active)
    if kind in (list, tuple):
        return _project_container(item, False, path, depth, guards, issues, active)
    raise ToolError("UNSUPPORTED_PROJECTION_VALUE")


def _project_container(
    item: object,
    mapping: bool,
    path: str,
    depth: int,
    guards: _Guards,
    issues: list[Issue],
    active: set[int],
) -> object:
    if depth >= MAX_JSON_DEPTH:
        raise ToolError("JSON_DEPTH_LIMIT")
    marker = id(item)
    if marker in active:
        raise ToolError("PROJECTION_CYCLE")
    active.add(marker)
    try:
        if not mapping:
            return [
                _project(child, f"{path}[{index}]", depth + 1, guards, issues, active)
                for index, child in enumerate(item)
            ]
        result: dict = {}
        for key, child in item.items():
            if type(key) is not str:
                raise ToolError("INVALID_JSON_KEY")
            safe_key, key_hit = _mask_text(key, guards)
            safe_key, query_hit = _mask_query(safe_key)
            child_path = f"{path}.{safe_key}"
            if key_hit or query_hit:
                issues.append(_leak(child_path))
            if _sensitive_key(key) and not _is_blank(child):
                result[_unique_key(result, safe_key)] = MASK
                issues.append(_leak(child_path))
                continue
            value = _project(child, child_path, depth + 1, guards, issues, active)
            result[_unique_key(result, safe_key)] = value
        return result
    finally:
        active.discard(marker)


def _project_text(text: str, path: str, guards: _Guards, issues: list[Issue]) -> str:
    masked, hit = _mask_text(text, guards)
    masked, query_hit = _mask_query(masked)
    if hit or query_hit:
        issues.append(_leak(path))
    return masked


def _project_bytes(raw: bytes, path: str, guards: _Guards, issues: list[Issue]) -> dict:
    """二进制和未知编码只保留长度与 SHA256，命中登记秘密仍然失败。"""
    if any(secret in raw for secret in guards.raws):
        issues.append(_leak(path))
    return {"bytes_length": len(raw), "bytes_sha256": hashlib.sha256(raw).hexdigest()}


def _exception_text(error: BaseException) -> str:
    """异常只保留经扫描的消息与类型名，绝不输出 repr。"""
    try:
        message = str(error)
    except Exception:
        raise ToolError("UNSUPPORTED_PROJECTION_VALUE") from None
    name = type(error).__name__
    return f"{name}: {message}" if message else name


def _mask_text(text: str, guards: _Guards) -> tuple[str, bool]:
    """遮罩文本里登记的文本秘密，以及只能按字节命中的登记值。"""
    hit = False
    for secret in guards.texts:
        if secret in text:
            text = text.replace(secret, MASK)
            hit = True
    if guards.raws:
        encoded = text.encode("utf-8", "surrogatepass")
        for raw in guards.raws:
            if raw not in encoded:
                continue
            hit = True
            try:
                text = text.replace(raw.decode("utf-8"), MASK)
            except UnicodeDecodeError:
                return MASK, True
    if _encoded_secret_hit(text, guards):
        return MASK, True
    return text, hit


def _encoded_secret_hit(text: str, guards: _Guards) -> bool:
    """仅检查标准 URL 编码；最多三轮，超出可检查层数时关闭输出。"""
    if not guards.raws:
        return False
    variants = [text]
    marker = re.search(r"[?#]", text)
    if marker and "+" in text[marker.end():]:
        # query/fragment 的原始 + 表示空格；路径 + 和 %2B 不作此转换。
        variants.append(text[:marker.end()] + text[marker.end():].replace("+", " "))
    for candidate in variants:
        for _ in range(3):
            decoded = unquote(candidate)
            if any(secret in decoded for secret in guards.texts):
                return True
            if any(raw in decoded.encode("utf-8", "surrogatepass") for raw in guards.raws):
                return True
            if decoded == candidate:
                break
            candidate = decoded
        else:
            if unquote(candidate) != candidate:
                raise ToolError("URL_ENCODING_LIMIT")
    return False


def _mask_query(text: str) -> tuple[str, bool]:
    """URL/相对路径 query 与 fragment 里的敏感键即使值未登记也必须遮罩。"""
    head, question, rest = text.partition("?")
    if question:
        query, hash_marker, fragment = rest.partition("#")
        query, query_hit = _mask_params(query)
    else:
        head, hash_marker, fragment = head.partition("#")
        if not hash_marker:
            return text, False
        query, query_hit = "", False
    fragment, fragment_hit = _mask_params(fragment)
    if not (query_hit or fragment_hit):
        return text, False
    if not question:
        return f"{head}#{fragment}", True
    return f"{head}?{query}{hash_marker}{fragment}", True


def _mask_params(chunk: str) -> tuple[str, bool]:
    """只替换 k=v 片段里敏感键的值，其余字节保持不变。"""
    segments: list[str] = []
    hit = False
    for segment in chunk.split("&"):
        name, equals, value = segment.partition("=")
        if equals and value and not _is_mask(value) and _sensitive_key(unquote_plus(name)):
            segment = f"{name}={MASK}"
            hit = True
        segments.append(segment)
    return "&".join(segments), hit


def _unique_key(container: dict, key: str) -> str:
    """遮罩后的键不能静默覆盖已有键。"""
    if key not in container:
        return key
    index = 2
    while f"{key}#{index}" in container:
        index += 1
    return f"{key}#{index}"


def _sensitive_key(key: str) -> bool:
    """Authorization/token/api_key/secret/password 及大小写、分隔符变体。

    只按完整词片段判断，max_tokens、total_tokens 等业务计数字段不受影响。
    """
    pieces = _WORDS.findall(_CAMEL_BOUNDARY.sub("_", key).lower())
    if any(piece in SENSITIVE_WORDS for piece in pieces):
        return True
    return any(pair == ("api", "key") for pair in zip(pieces, pieces[1:]))


def _is_mask(text: str) -> bool:
    return bool(text) and set(text) == {"*"}


def _is_blank(value: object) -> bool:
    """空值、null、空容器和纯掩码维持可断言形状，不产生泄露记录。"""
    if type(value) is str:
        return value == "" or _is_mask(value)
    if type(value) in (list, tuple, dict):
        return not value
    if type(value) in (bytes, bytearray, memoryview):
        return len(value) == 0
    return value is None
