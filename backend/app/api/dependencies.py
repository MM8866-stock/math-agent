"""API 层鉴权依赖：从请求解析登录态并暴露给路由。"""

import os
import uuid

from fastapi import Depends, Request
from app.auth.identity import Identity as Identity, UserRole as UserRole, decode_identity

from app.config import settings
from app.utils.errors import BusinessError, ErrorCode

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

    return decode_identity(token)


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
