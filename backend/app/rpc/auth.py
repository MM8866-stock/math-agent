"""只接受有界 metadata；身份只能来自验证后的 JWT。"""
from collections.abc import Iterable

from app.auth.identity import Identity, decode_identity
from app.utils.errors import BusinessError, ErrorCode

MAX_METADATA_BYTES = 16384
FORBIDDEN_IDENTITY_KEYS = frozenset({"role", "user_id", "user-id", "x-role", "x-user-id", "identity"})


def identity_from_metadata(metadata: Iterable[tuple[str, str | bytes]]) -> Identity:
    """从 gRPC metadata 中取出唯一的 Bearer 头并解出身份；条数、体积或出现身份类保留键都拒绝。"""
    authorization = []
    size = 0
    for index, (name, value) in enumerate(metadata):
        if index >= 64 or not isinstance(name, str) or not isinstance(value, (str, bytes)):
            raise BusinessError(ErrorCode.INVALID_TOKEN, "Invalid authentication metadata")
        size += len(name.encode()) + len(value.encode() if isinstance(value, str) else value)
        if size > MAX_METADATA_BYTES or name.lower() in FORBIDDEN_IDENTITY_KEYS:
            raise BusinessError(ErrorCode.INVALID_TOKEN, "Invalid authentication metadata")
        if name.lower() == "authorization":
            authorization.append(value)
    if len(authorization) != 1:
        raise BusinessError(ErrorCode.INVALID_TOKEN, "Exactly one authorization is required")
    header = authorization[0]
    if not isinstance(header, str) or not header.startswith("Bearer ") or not header[7:].strip():
        raise BusinessError(ErrorCode.INVALID_TOKEN, "Missing or malformed bearer token")
    return decode_identity(header[7:].strip())
