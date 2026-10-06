"""组卷网批次状态的 RPC 投影；可见性唯一事实源仍是 services.imports.batches。"""

from uuid import UUID

from python_capabilities.v1 import python_capabilities_pb2 as pb

from app.rpc.codec import batch_to_wire
from app.services.imports.batches import batch_view, visible_batch
from app.utils.errors import BusinessError, ErrorCode


def _batch_id(request):
    """解析 batch_id；不是合法 UUID 时按校验错误拒绝，与 GetImportJob 同口径。"""

    try:
        return UUID(request.batch_id)
    except ValueError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid batch_id") from exc


async def get_batch(db, *, identity, request):
    """按 batch_id 取单个组卷网批次；不可见与不存在同样按 404。"""

    batch = await visible_batch(db, _batch_id(request), identity=identity)
    return batch_to_wire(batch_view(batch))
