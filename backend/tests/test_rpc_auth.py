"""RPC metadata authentication, no socket/server/database fixture."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

import jwt
import pytest

from app.api.dependencies import Identity as HttpIdentity, UserRole as HttpRole
from app.auth.identity import Identity, UserRole, decode_identity
from app.config import settings
from app.rpc.auth import identity_from_metadata
from app.utils.errors import BusinessError, ErrorCode

SECRET = "rpc-test-only-secret-at-least-64-bytes-long-not-used-in-production-1234"
USER = UUID("00000000-0000-0000-0000-000000000002")


@pytest.fixture(autouse=True)
def secret(monkeypatch):
    """自动生效的夹具：把测试用 JWT 密钥写入配置并开启认证旁路。"""
    monkeypatch.setattr(settings, "JWT_SECRET", SECRET)
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "1")


def token(**claims):
    """按测试密钥签发带默认用户与过期时间的 JWT，可覆盖任意声明。"""
    return jwt.encode(
        {
            "user_id": str(USER),
            "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            **claims,
        },
        SECRET,
        algorithm=settings.JWT_ALGORITHM,
    )


@pytest.mark.parametrize("role", ["user", "admin"])
def test_shared_identity_and_metadata(role):
    """验证 HTTP 与 RPC 复用同一身份类型，且 metadata 令牌与本地解码结果一致。"""
    value = token(role=role)
    assert HttpIdentity is Identity and HttpRole is UserRole
    assert decode_identity(value) == Identity(USER, UserRole(role))
    assert identity_from_metadata(
        [("authorization", "Bearer " + value)]
    ) == decode_identity(value)


def test_missing_role_defaults_to_user():
    """验证令牌缺少角色声明时默认为普通用户。"""
    assert decode_identity(token()).role is UserRole.user


@pytest.mark.parametrize(
    "metadata",
    [
        [],
        [("authorization", "")],
        [("authorization", "Bearer ")],
        [("authorization", "Basic x")],
        [("authorization", b"Bearer x")],
        [("authorization", "Bearer x"), ("authorization", "Bearer y")],
        [("authorization", "Bearer x"), ("Authorization", "Bearer y")],
        [("role", "admin")],
        [("user_id", str(USER))],
        [("x-role", "admin")],
        [("authorization", "Bearer " + "x" * 16384)],
    ],
)
def test_rejects_missing_duplicate_spoofed_or_unbounded_metadata(metadata):
    """验证缺失、重复、伪造或超长鉴权 metadata 一律判为无效令牌。"""
    with pytest.raises(BusinessError) as error:
        identity_from_metadata(metadata)
    assert error.value.code is ErrorCode.INVALID_TOKEN


@pytest.mark.parametrize(
    "claims",
    [
        {"exp": datetime.now(timezone.utc) - timedelta(seconds=1)},
        {"role": "owner"},
        {"user_id": "not-a-uuid"},
        {"user_id": None},
    ],
)
def test_rejects_invalid_claims(claims):
    """验证过期、未知角色或非法用户 ID 等声明被拒绝为无效令牌。"""
    with pytest.raises(BusinessError) as error:
        identity_from_metadata([("authorization", "Bearer " + token(**claims))])
    assert error.value.code is ErrorCode.INVALID_TOKEN


@pytest.mark.parametrize("kind", ["unsigned", "wrong-signature", "missing-exp"])
def test_crypto_verification_is_never_bypassed(kind):
    """验证未签名、错误签名或缺少过期时间的令牌都无法绕过验签。"""
    payload = {
        "user_id": str(USER),
        "exp": datetime.now(timezone.utc) + timedelta(hours=1),
    }
    if kind == "missing-exp":
        payload.pop("exp")
    value = jwt.encode(
        payload,
        ""
        if kind == "unsigned"
        else ("wrong-secret-" * 8 if kind == "wrong-signature" else SECRET),
        algorithm="none" if kind == "unsigned" else settings.JWT_ALGORITHM,
    )
    with pytest.raises(BusinessError) as error:
        identity_from_metadata([("authorization", "Bearer " + value)])
    assert error.value.code is ErrorCode.INVALID_TOKEN


class Aborted(Exception):
    """模拟 gRPC 中止的异常，用于断言上下文已按状态码终止调用。"""
    pass


class FakeContext:
    """最小 gRPC 服务上下文替身：提供 metadata、剩余时间与取消状态，并记录中止信息。"""
    def __init__(self, metadata, remaining=None, cancelled=False):
        self.metadata, self.remaining, self.is_cancelled = (
            metadata,
            remaining,
            cancelled,
        )
        self.status, self.trailers = None, ()

    def invocation_metadata(self):
        """返回构造时传入的 metadata 列表。"""
        return self.metadata

    def time_remaining(self):
        """返回构造时传入的剩余时间，未设置则返回空。"""
        return self.remaining

    def cancelled(self):
        """返回构造时传入的取消状态。"""
        return self.is_cancelled

    async def abort(self, code, details, trailing_metadata=()):
        """记录状态码与 trailers 后抛出 Aborted，模拟 gRPC 中止调用。"""
        self.status, self.trailers = code, trailing_metadata
        raise Aborted(details)


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["missing", "expired", "spoofed", "duplicate"])
async def test_fake_context_auth_failure_opens_no_session_or_query(variant):
    """验证认证失败时按未认证中止，且完全不打开数据库会话或执行查询。"""
    from unittest.mock import Mock
    import grpc
    from python_capabilities.v1 import python_capabilities_pb2 as pb
    from app.rpc.errors import decode_error
    from app.rpc.server import PythonCapabilitiesService

    metadata = []
    if variant == "expired":
        metadata = [
            (
                "authorization",
                "Bearer "
                + token(exp=datetime.now(timezone.utc) - timedelta(seconds=1)),
            )
        ]
    if variant == "spoofed":
        metadata = [("authorization", "Bearer " + token()), ("role", "admin")]
    if variant == "duplicate":
        metadata = [("authorization", "Bearer " + token())] * 2
    session = Mock(side_effect=AssertionError("must not open a DB session"))
    context = FakeContext(metadata)
    with pytest.raises(Aborted):
        await PythonCapabilitiesService(session).GetImportJob(
            pb.JobKey(job_id=str(USER)), context
        )
    session.assert_not_called()
    assert context.status is grpc.StatusCode.UNAUTHENTICATED
    assert (
        decode_error(context.trailers[0][1], context.status)[1]["error"]["code"]
        == "INVALID_TOKEN"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["deadline", "cancelled", "success", "failure"])
async def test_handler_deadline_cancellation_and_session_cleanup(monkeypatch, variant):
    """验证超时、取消、成功与异常四条路径都会关闭会话，且错误不泄露地址与密钥。"""
    import asyncio
    from contextlib import asynccontextmanager
    from python_capabilities.v1 import python_capabilities_pb2 as pb
    import grpc
    from app.rpc import server

    events = []

    @asynccontextmanager
    async def session():
        events.append("open")
        try:
            yield object()
        finally:
            events.append("closed")

    async def handler(db, *, identity, request):
        assert identity == Identity(USER, UserRole.user)
        events.append("query")
        if variant in ("deadline", "cancelled"):
            try:
                if variant == "cancelled":
                    raise asyncio.CancelledError
                await asyncio.Event().wait()
            finally:
                events.append("query-finally")
        if variant == "failure":
            raise RuntimeError("http://127.0.0.1 fake-secret")
        return pb.ImportJobView(cancel_requested=False)

    monkeypatch.setattr(server, "get_job", handler)
    context = FakeContext([("authorization", "Bearer " + token())], remaining=0.01)
    service = server.PythonCapabilitiesService(session)
    if variant == "success":
        result = await service.GetImportJob(pb.JobKey(job_id=str(USER)), context)
        assert result.HasField("cancel_requested") and result.cancel_requested is False
    elif variant == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await service.GetImportJob(pb.JobKey(job_id=str(USER)), context)
    else:
        with pytest.raises(Aborted) as error:
            await service.GetImportJob(pb.JobKey(job_id=str(USER)), context)
        assert context.status == (
            grpc.StatusCode.DEADLINE_EXCEEDED
            if variant == "deadline"
            else grpc.StatusCode.INTERNAL
        )
        assert "fake-secret" not in str(error.value) and "127.0.0.1" not in str(
            error.value
        )
    assert events[0:2] == ["open", "query"] and events[-1] == "closed"


@pytest.mark.asyncio
async def test_registration_and_graceful_shutdown_without_socket(monkeypatch):
    """验证服务注册顺序正确，并在停止事件触发后优雅关闭且不真正开端口。"""
    import asyncio
    from app.rpc import server

    events = []

    class FakeServer:
        def add_generic_rpc_handlers(self, handlers):
            events.append("generic")

        def add_registered_method_handlers(self, service, handlers):
            assert service == "mathagent.python_capabilities.v1.PythonCapabilitiesV1"
            assert set(handlers) == {
                "ListImportJobs",
                "GetImportJob",
                "GetImportBatch",
                "ListImportBatches",
                "SubmitZjwBatch",
                "CancelImportDiscovery",
                "StartImportBatch",
                "ResumeImportBatch",
                "CancelImportBatchExecution",
                "RetryImportBatchItem",
                "CancelImportJob",
                "RetryImportJob",
                "GetRecognitionOptions",
                "ReprocessImportJob",
                "DeleteImportJob",
                "GetImportPagePreview",
            }
            events.append("registered")

        def add_insecure_port(self, bind):
            assert bind == "127.0.0.1:18002"
            return 18002

        async def start(self):
            events.append("start")

        async def stop(self, grace):
            assert grace == 5.0
            events.append("stop")

    monkeypatch.setattr(server.grpc.aio, "server", lambda **kwargs: FakeServer())
    stop = asyncio.Event()
    stop.set()
    await server.serve("127.0.0.1:18002", stop_event=stop)
    assert events == ["generic", "registered", "start", "stop"]
