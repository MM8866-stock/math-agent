"""导入查询与控制的 RPC 投影适配；查询/可见性唯一事实源仍是 services.imports.queries。"""
from uuid import UUID

from python_capabilities.v1 import python_capabilities_pb2 as pb


from app.rpc.codec import MAX_BINARY_BYTES, MAX_RESPONSE_BYTES, job_to_wire
from app.services.imports import queries
from app.services.imports.control import cancel_job, retry_job
from app.services.imports.deletion import delete_import
from app.services.imports.region_review import page_preview
from app.services.imports.reprocessing import create_reprocess_job
from app.tasks.parse_tasks import dispatch_import_job, try_dispatch_import_job
from app.utils.errors import BusinessError, ErrorCode


def list_parameters(request):
    """把可选字段的查询条件解析成 dict，缺省分页为 1/20，越界按校验错误拒绝。"""
    page = request.page if request.HasField("page") else 1
    page_size = request.page_size if request.HasField("page_size") else 20
    if page < 1 or not 1 <= page_size <= 100:
        # HTTP native 422 remains owned by Java/HTTP validation, not BusinessError 400.
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid import query")
    return {"page": page, "page_size": page_size, **{
        name: getattr(request, name) if request.HasField(name) else None
        for name in ("status", "source", "title")
    }}


async def list_jobs(db, *, identity, request):
    """按查询条件分页取导入任务并转成 protobuf；响应超过字节上限时报错。"""
    parameters = list_parameters(request)
    result = await queries.list_import_jobs(db, identity=identity, **parameters)
    response = pb.ListImportJobsResponse(total=result["total"], page=parameters["page"], page_size=parameters["page_size"])
    response.items.SetInParent()
    for item in result["items"]:
        response.items.values.add().CopyFrom(job_to_wire(item))
        if response.ByteSize() > MAX_RESPONSE_BYTES:
            raise ValueError("RPC_RESPONSE_LIMIT")
    return response


async def get_job(db, *, identity, request):
    """按 job_id 取单个导入任务；id 不是合法 UUID 时按校验错误拒绝。"""
    try:
        job_id = UUID(request.job_id)
    except ValueError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid job_id") from exc
    return job_to_wire(await queries.get_import_job(db, job_id, identity=identity))


async def _job_id(request):
    """解析 job_id；不是合法 UUID 时按校验错误拒绝，与 get_job 同口径。"""

    try:
        return UUID(request.job_id)
    except ValueError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid job_id") from exc


async def cancel_import_job(db, *, identity, request):
    """请求取消导入任务并回投影后的任务详情。

    与 HTTP 入口同一实现：权限与状态判定都在 `services.imports.control`，
    RPC 只负责解析与投影。取消是**写**操作，走写会话。
    """

    job = await cancel_job(db, job_id=await _job_id(request), identity=identity)
    return job_to_wire(await queries.get_import_job(db, job.id, identity=identity))


async def retry_import_job(db, *, identity, request):
    """重试失败的导入任务并投递执行，回投影后的任务详情。

    派发失败不回滚：任务已经回到排队状态，由数据库状态对账恢复 —— 与 HTTP 入口同一处理。
    """

    job = await retry_job(db, job_id=await _job_id(request), identity=identity)
    try_dispatch_import_job(job.id, dispatcher=dispatch_import_job.delay)
    return job_to_wire(await queries.get_import_job(db, job.id, identity=identity))


def _optional_uuid(request, name):
    """解析可选的 UUID 字段；给了但不是合法 UUID 即按校验错误拒绝。"""

    if not request.HasField(name):
        return None
    raw = getattr(request, name)
    try:
        return UUID(raw)
    except ValueError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid reprocess request") from exc


async def reprocess_import_job(db, *, identity, request):
    """按指定模式新建重处理子任务并派发；**非幂等**，响应丢失不得自动重放。

    管理员限制、父任务状态与来源产物校验都在 `services.imports.reprocessing`，
    RPC 只负责解析与投影。派发失败不回滚：子任务已经落库，由对账恢复。
    """

    job = await create_reprocess_job(
        db,
        job_id=await _job_id(request),
        mode=request.mode,
        identity=identity,
        source_job_id=_optional_uuid(request, "source_job_id"),
        markdown_artifact_id=_optional_uuid(request, "markdown_artifact_id"),
        pipeline_version=request.pipeline_version if request.HasField("pipeline_version") else None,
        configuration_mode=request.configuration_mode if request.HasField("configuration_mode") else "inherit",
    )
    try_dispatch_import_job(job.id, dispatcher=dispatch_import_job.delay)
    return job_to_wire(await queries.get_import_job(db, job.id, identity=identity))


async def delete_import_job(db, *, identity, request):
    """管理员删除整条导入记录并回删除统计。

    管理员限制、运行中拒删与级联删除全部在 `services.imports.deletion`，
    RPC 只负责解析与投影。走写会话。
    """

    summary = await delete_import(db, await _job_id(request), actor=identity)
    return pb.DeletionSummary(**summary.to_dict())


async def get_import_page_preview(db, *, identity, request):
    """按页号渲染原页预览，返回 PNG 字节。

    渲染是同步的 PyMuPDF 调用，因此经 `run_sync` 借用同步 Session ——
    与 HTTP 入口同一实现（`services.imports.region_review.page_preview`）。
    `source_sha256` 给了就必须是 64 位十六进制，且与当前标准 PDF 一致。
    """

    if request.HasField("source_sha256"):
        digest = request.source_sha256
        if len(digest) != 64:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid source_sha256")
        source_sha256 = digest
    else:
        source_sha256 = None
    try:
        job_id = UUID(request.job_id)
    except ValueError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid job_id") from exc
    content = await db.run_sync(
        lambda sync: page_preview(
            sync, job_id, request.page_no, identity, source_sha256=source_sha256
        )
    )
    if len(content) > MAX_BINARY_BYTES:
        raise ValueError("RPC_RESPONSE_LIMIT")
    return pb.PagePreview(content=content, media_type="image/png")
