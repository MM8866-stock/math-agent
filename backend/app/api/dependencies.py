"""API 层鉴权依赖：从请求解析登录态并暴露给路由。"""

import enum
import os
import uuid
from dataclasses import dataclass

from fastapi import Depends, Request

from app.config import settings
from app.utils.errors import BusinessError, ErrorCode
from app.utils.security import decode_jwt_token

_BEARER_PREFIX = "Bearer "

# 鉴权旁路专用开关，与 pipeline 的 E2E_TEST mock 开关解耦，避免一个变量同时
# 捅穿鉴权旁路和弱密钥豁免两道防线。只有严格取值 "1" 才视为开启。
_AUTH_BYPASS_ENV = "AUTH_BYPASS_FOR_TEST"
_AUTH_BYPASS_USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


def _auth_bypass_enabled() -> bool:
    """判断是否开启测试用鉴权旁路。

    返回:
        仅当 AUTH_BYPASS_FOR_TEST 严格等于 "1" 时为真。
    """

    # 用严格值比对，避免 "0" / "false" 这类假值被 Python 真值判断误判为开启。
    configured_value = os.environ.get(
        _AUTH_BYPASS_ENV,
        settings.AUTH_BYPASS_FOR_TEST,
    )
    return (
        configured_value == "1"
        and settings.ENV.strip().lower() != "production"
    )


class UserRole(str, enum.Enum):
    """认证令牌声明的用户角色。"""

    admin = "admin"
    user = "user"


@dataclass(frozen=True)
class Identity:
    """当前请求的轻量登录态。

    字段说明:
        user_id: 当前用户 id。
        role: 当前用户角色。
    """

    user_id: uuid.UUID
    role: UserRole


def _coerce_uuid(value: object, field_name: str) -> uuid.UUID:
    """把令牌载荷中的标识字段转换为 UUID。

    参数:
        value: 令牌载荷里的原始值。
        field_name: 字段名，用于错误提示。

    返回:
        转换后的 UUID。

    异常:
        BusinessError: 字段缺失或不是合法 UUID。
    """

    # 令牌被篡改或旧版本签发时可能缺字段/格式错误，统一按无效令牌处理。
    if not isinstance(value, str):
        raise BusinessError(ErrorCode.INVALID_TOKEN, f"Token missing {field_name}")
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise BusinessError(
            ErrorCode.INVALID_TOKEN,
            f"Invalid {field_name} in token",
        ) from exc


def _coerce_role(value: object) -> UserRole:
    """把令牌角色转换为受支持的用户角色。"""

    try:
        return UserRole(value)
    except (TypeError, ValueError) as exc:
        raise BusinessError(
            ErrorCode.INVALID_TOKEN,
            "Invalid role in token",
        ) from exc


async def get_current_identity(request: Request) -> Identity:
    """从请求解析当前登录态。

    参数:
        request: 当前 FastAPI 请求对象。

    返回:
        含 user_id、role 的登录态。

    异常:
        BusinessError: 缺少令牌、令牌格式错误或解析失败（INVALID_TOKEN → 401）。
    """

    auth_header = request.headers.get("Authorization")

    # 测试环境没有真实登录态时，用固定管理员身份旁路鉴权。显式提供令牌的
    # 请求仍必须经过正常解析，避免测试旁路掩盖角色/权限契约。
    if _auth_bypass_enabled() and not auth_header:
        return Identity(user_id=_AUTH_BYPASS_USER_ID, role=UserRole.admin)

    if not auth_header or not auth_header.startswith(_BEARER_PREFIX):
        raise BusinessError(
            ErrorCode.INVALID_TOKEN,
            "Missing or malformed Authorization header",
        )

    token = auth_header[len(_BEARER_PREFIX):].strip()
    if not token:
        raise BusinessError(ErrorCode.INVALID_TOKEN, "Missing bearer token")

    # decode_jwt_token 对过期/非法令牌抛 INVALID_TOKEN，交给 main.py 的处理器映射为 401。
    payload = decode_jwt_token(token)
    return Identity(
        user_id=_coerce_uuid(payload.get("user_id"), "user_id"),
        role=_coerce_role(payload.get("role", UserRole.user.value)),
    )


def require_admin(
    identity: Identity = Depends(get_current_identity),
) -> Identity:
    """要求当前身份具备管理员角色。"""

    if identity.role is not UserRole.admin:
        raise BusinessError(
            ErrorCode.PERMISSION_DENIED,
            "Administrator permission required",
        )
    return identity
