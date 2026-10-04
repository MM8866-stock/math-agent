"""两条只读 RPC 的投影适配；查询/可见性唯一事实源仍是 services.imports.queries。"""
from uuid import UUID

from python_capabilities.v1 import python_capabilities_pb2 as pb

from app.rpc.codec import MAX_RESPONSE_BYTES, job_to_wire
from app.services.imports import queries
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
