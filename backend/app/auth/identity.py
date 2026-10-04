"""HTTP/RPC 共用的不可变身份；只验证原 JWT，不包含测试旁路。"""
import enum
import uuid
from dataclasses import dataclass

from app.utils.errors import BusinessError, ErrorCode
from app.utils.security import decode_jwt_token


class UserRole(str, enum.Enum):
    """用户角色枚举，只有 admin 与 user 两种取值。"""
    admin = "admin"
    user = "user"


@dataclass(frozen=True)
class Identity:
    """不可变身份，仅携带已验签 token 里的 user_id 与 role。"""
    user_id: uuid.UUID
    role: UserRole


def _coerce_uuid(value: object, field_name: str) -> uuid.UUID:
    if not isinstance(value, str):
        raise BusinessError(ErrorCode.INVALID_TOKEN, f"Token missing {field_name}")
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise BusinessError(ErrorCode.INVALID_TOKEN, f"Invalid {field_name} in token") from exc


def _coerce_role(value: object) -> UserRole:
    try:
        return UserRole(value)
    except (TypeError, ValueError) as exc:
        raise BusinessError(ErrorCode.INVALID_TOKEN, "Invalid role in token") from exc


def decode_identity(token: str) -> Identity:
    """保留旧 HTTP UUID、角色缺省、签名、算法白名单和 exp 规则。"""
    payload = decode_jwt_token(token)
    return Identity(
        user_id=_coerce_uuid(payload.get("user_id"), "user_id"),
        role=_coerce_role(payload.get("role", UserRole.user.value)),
    )
