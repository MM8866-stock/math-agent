"""显式启动的回环 gRPC 服务；不接入日常四进程、不派发后台任务。"""
import asyncio
from contextlib import asynccontextmanager
import os
import re
import signal

import grpc
from python_capabilities.v1 import python_capabilities_pb2_grpc as rpc
from sqlalchemy import text

from app.rpc import faults
from app.rpc.auth import identity_from_metadata
from app.rpc.codec import MAX_BINARY_BYTES
from app.rpc.errors import TRAILER, encode_error, safe_request_id
from app.rpc.batches import (
    cancel_discovery,
    cancel_execution,
    get_batch,
    list_batch_views,
    resume_execution,
    retry_item,
    start_execution,
    submit_batch,
)
from app.rpc.recognition import get_recognition_options
from app.rpc.imports import (
    cancel_import_job,
    get_job,
    list_jobs,
    delete_import_job,
    get_import_page_preview,
    reprocess_import_job,
    retry_import_job,
)
from app.utils.errors import BusinessError, ErrorCode

MAX_DEADLINE_SECONDS = 5.0


@asynccontextmanager
async def read_session():
    """只读事务会话：显式设为 READ ONLY，退出即回滚，不提交、不写库、不派发任务。"""
    from app.database import AsyncSessionLocal
    async with AsyncSessionLocal() as session:
        await session.execute(text("SET TRANSACTION READ ONLY"))
        # Closing always rolls back; no commit, flush, DML or task dispatch.
        yield session


@asynccontextmanager
async def write_session():
    """写会话：与 HTTP 入口同语义 —— handler 显式 commit，异常即回滚。

    这里**不设** READ ONLY，因此只给写入方法使用；读方法继续走 `read_session`。
    提交由 handler 决定时机：组卷网批次要先落库再派发，中间不能有未提交窗口。
    异常时回滚但不吞掉异常，让 `_call` 按原样编码业务错误或返回 INTERNAL。
    """
    from app.database import AsyncSessionLocal
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except BaseException:
            await session.rollback()
            raise


class PythonCapabilitiesService(rpc.PythonCapabilitiesV1Servicer):
    """两条只读导入查询的 gRPC 实现，统一套用鉴权、超时预算、故障注入与错误编码。"""
    def __init__(self, session_factory=read_session, write_factory=write_session):
        self.session_factory = session_factory
        self.write_factory = write_factory

    async def _call(self, handler, request, context, session_factory=None):
        request_id = None
        # grpc.aio 的 abort() 必然抛异常；已 abort 过就绝不再 abort 一次，
        # 否则第二次 abort 会覆盖业务 status 并丢掉 trailing metadata。
        aborted = False
        try:
            metadata = list(context.invocation_metadata())
            identity = identity_from_metadata(metadata)
            ids = [value for name, value in metadata if name == "x-request-id"]
            if len(ids) > 1:
                raise ValueError("RPC_REQUEST_ID")
            request_id = safe_request_id(ids[0] if ids else None)
            remaining = context.time_remaining()
            budget = MAX_DEADLINE_SECONDS if remaining is None else min(remaining, MAX_DEADLINE_SECONDS)
            if budget <= 0:
                raise TimeoutError
            if context.cancelled():
                raise asyncio.CancelledError
            faults.note("call")
            await faults.gate("after_auth")
            if faults.pending_abort():
                aborted = True
                await faults.abort_fault(context)
            async with asyncio.timeout(budget):
                async with (session_factory or self.session_factory)() as db:
                    faults.note("session_open")
                    try:
                        await faults.gate("before_query")
                        result = await handler(db, identity=identity, request=request)
                    finally:
                        faults.note("session_closed")
                    await faults.gate("before_encode")
                    return result
        except asyncio.CancelledError:
            # gRPC cancels the coroutine; context-manager cleanup runs before propagation.
            # This is not a CancelImportJob request and never cancels a pipeline task.
            raise
        except TimeoutError:
            aborted = True
            await context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "RPC deadline exceeded")
        except BusinessError as error:
            try:
                status, detail = encode_error(error, request_id)
            except (ValueError, TypeError):
                status, detail = encode_error(BusinessError(ErrorCode.INTERNAL_ERROR, "Request could not be completed"), request_id)
            aborted = True
            await context.abort(status, "Business request rejected", trailing_metadata=((TRAILER, detail),))
        except Exception:
            # No original exception/SQL/address/JWT is logged or sent over the wire.
            if not aborted:
                aborted = True
                await context.abort(grpc.StatusCode.INTERNAL, "Request could not be completed")

    async def ListImportJobs(self, request, context):
        """只读分页列出导入任务的 RPC 入口。"""
        faults.note("method:ListImportJobs")
        return await self._call(list_jobs, request, context)

    async def GetImportJob(self, request, context):
        """只读查询单个导入任务的 RPC 入口。"""
        faults.note("method:GetImportJob")
        return await self._call(get_job, request, context)

    async def GetImportBatch(self, request, context):
        """只读查询单个组卷网发现批次的 RPC 入口。"""
        faults.note("method:GetImportBatch")
        return await self._call(get_batch, request, context)

    async def ListImportBatches(self, request, context):
        """只读分页列出可见组卷网批次的 RPC 入口。"""
        faults.note("method:ListImportBatches")
        return await self._call(list_batch_views, request, context)

    async def StartImportBatch(self, request, context):
        """开始批次执行；写会话，先落库再由 try_advance 推进。"""
        faults.note("method:StartImportBatch")
        return await self._call(
            start_execution, request, context, session_factory=self.write_factory
        )

    async def ResumeImportBatch(self, request, context):
        """继续暂停中的批次执行；写会话。"""
        faults.note("method:ResumeImportBatch")
        return await self._call(
            resume_execution, request, context, session_factory=self.write_factory
        )

    async def CancelImportBatchExecution(self, request, context):
        """取消批次执行（非取消发现）；写会话。"""
        faults.note("method:CancelImportBatchExecution")
        return await self._call(
            cancel_execution, request, context, session_factory=self.write_factory
        )

    async def RetryImportBatchItem(self, request, context):
        """重试失败批次项；写会话，非 failed 项给 422。"""
        faults.note("method:RetryImportBatchItem")
        return await self._call(
            retry_item, request, context, session_factory=self.write_factory
        )

    async def SubmitZjwBatch(self, request, context):
        """提交组卷网发现批次；非幂等，走写会话。"""
        faults.note("method:SubmitZjwBatch")
        return await self._call(submit_batch, request, context, session_factory=self.write_factory)

    async def GetRecognitionOptions(self, request, context):
        """查询逐题识别选项的 RPC 入口。

        这条方法**看似只读、实际要写会话**：`describe_recognition_options` 会调
        `freeze_embedding_binding_snapshot`，它对 `model_bindings` 做 `SELECT ... FOR UPDATE`，
        而只读事务里 PostgreSQL 会直接报 `cannot execute SELECT FOR UPDATE in a read-only
        transaction`。用 read_session 会让整条调用变成 INTERNAL → Java 502，且日志里
        只有一句 SQL 错误，很容易误判成「方法没注册」。
        """
        faults.note("method:GetRecognitionOptions")
        return await self._call(
            get_recognition_options, request, context, session_factory=self.write_factory
        )

    async def GetImportPagePreview(self, request, context):
        """按页号渲染原页预览的 RPC 入口；只读，走 read_session。"""
        faults.note("method:GetImportPagePreview")
        return await self._call(get_import_page_preview, request, context)

    async def DeleteImportJob(self, request, context):
        """管理员删除整条导入记录；走写会话。"""
        faults.note("method:DeleteImportJob")
        return await self._call(
            delete_import_job, request, context, session_factory=self.write_factory
        )

    async def ReprocessImportJob(self, request, context):
        """按指定模式新建重处理子任务并派发；走写会话，非幂等。"""
        faults.note("method:ReprocessImportJob")
        return await self._call(
            reprocess_import_job, request, context, session_factory=self.write_factory
        )

    async def CancelImportJob(self, request, context):
        """请求取消导入任务；走写会话。"""
        faults.note("method:CancelImportJob")
        return await self._call(
            cancel_import_job, request, context, session_factory=self.write_factory
        )

    async def RetryImportJob(self, request, context):
        """重试失败的导入任务并派发；走写会话，非幂等。"""
        faults.note("method:RetryImportJob")
        return await self._call(
            retry_import_job, request, context, session_factory=self.write_factory
        )

    async def CancelImportDiscovery(self, request, context):
        """请求取消批次发现；走写会话。"""
        faults.note("method:CancelImportDiscovery")
        return await self._call(
            cancel_discovery, request, context, session_factory=self.write_factory
        )


def validate_bind(bind):
    """只接受 127.0.0.1 或 [::1] 加 1-65535 端口的回环绑定地址，否则报错。"""
    if not isinstance(bind, str) or not re.fullmatch(r"(?:127\.0\.0\.1|\[::1\]):[0-9]{1,5}", bind):
        raise ValueError("RPC_LOOPBACK_BIND_REQUIRED")
    if not 1 <= int(bind.rsplit(":", 1)[1]) <= 65535:
        raise ValueError("RPC_BIND_PORT")
    return bind


async def serve(bind=None, *, stop_event=None):
    """按校验过的回环地址启动 gRPC 服务，收到 SIGTERM/SIGINT 或 stop_event 后优雅停机。"""
    bind = validate_bind(bind or os.environ.get("PYTHON_RPC_BIND", "127.0.0.1:18002"))
    stop_event = stop_event or asyncio.Event()
    server = grpc.aio.server(options=[("grpc.max_receive_message_length", 16384),
                                      ("grpc.max_send_message_length", MAX_BINARY_BYTES),
                                      ("grpc.max_metadata_size", 16384)], maximum_concurrent_rpcs=64)
    rpc.add_PythonCapabilitiesV1Servicer_to_server(PythonCapabilitiesService(), server)
    if server.add_insecure_port(bind) == 0:
        raise RuntimeError("RPC_BIND_FAILED")
    loop = asyncio.get_running_loop()
    installed = []
    try:
        for signum in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(signum, stop_event.set)
            installed.append(signum)
        await server.start()
        await stop_event.wait()
    finally:
        await server.stop(grace=5.0)
        for signum in installed:
            loop.remove_signal_handler(signum)


if __name__ == "__main__":
    asyncio.run(serve())
