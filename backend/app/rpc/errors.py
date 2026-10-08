"""版本化业务详情与 transport 分层；绝不信任详情中的 HTTP 状态。"""
import math
import re

import grpc
from google.protobuf.message import DecodeError
from python_capabilities.v1 import python_capabilities_pb2 as pb

from app.rpc.codec import json_from_wire, json_to_wire
from app.utils.errors import BusinessError, ErrorCode, http_status_for

TRAILER = "mathagent-error-bin"
MAX_ERROR_BYTES = 8192
RPC_MESSAGES = {
    ErrorCode.RPC_UNAVAILABLE: "处理服务暂时不可用，尚未确认操作结果。",
    ErrorCode.RPC_TIMEOUT: "等待处理服务响应超时，尚未确认操作结果。",
    ErrorCode.RPC_CANCELLED: "与处理服务的请求连接已取消，尚未确认操作结果。",
    ErrorCode.RPC_PROTOCOL_ERROR: "处理服务响应异常，尚未确认操作结果。",
}
_HTTP_TRANSPORT = {
    400: grpc.StatusCode.INVALID_ARGUMENT, 401: grpc.StatusCode.UNAUTHENTICATED,
    403: grpc.StatusCode.PERMISSION_DENIED, 404: grpc.StatusCode.NOT_FOUND,
    409: grpc.StatusCode.FAILED_PRECONDITION, 413: grpc.StatusCode.RESOURCE_EXHAUSTED,
    415: grpc.StatusCode.INVALID_ARGUMENT, 422: grpc.StatusCode.FAILED_PRECONDITION,
    429: grpc.StatusCode.RESOURCE_EXHAUSTED, 500: grpc.StatusCode.INTERNAL,
    502: grpc.StatusCode.UNAVAILABLE, 503: grpc.StatusCode.UNAVAILABLE,
    504: grpc.StatusCode.DEADLINE_EXCEEDED,
}
_OVERRIDES = {
    ErrorCode.VERSION_CONFLICT: grpc.StatusCode.ABORTED,
    ErrorCode.PUBLICATION_SNAPSHOT_STALE: grpc.StatusCode.ABORTED,
    ErrorCode.DUPLICATE_PUBLISH: grpc.StatusCode.ALREADY_EXISTS,
    ErrorCode.SPLIT_BUDGET_EXHAUSTED: grpc.StatusCode.RESOURCE_EXHAUSTED,
    ErrorCode.SPLIT_RUNTIME_EXHAUSTED: grpc.StatusCode.RESOURCE_EXHAUSTED,
    ErrorCode.SPLIT_ATTEMPTS_EXHAUSTED: grpc.StatusCode.RESOURCE_EXHAUSTED,
    ErrorCode.PAGE_LIMIT_EXCEEDED: grpc.StatusCode.OUT_OF_RANGE,
    ErrorCode.UNSUPPORTED_SPLIT_STRATEGY: grpc.StatusCode.INVALID_ARGUMENT,
    ErrorCode.OUTPUT_TRUNCATED: grpc.StatusCode.DATA_LOSS,
    ErrorCode.RPC_CANCELLED: grpc.StatusCode.CANCELLED,
    ErrorCode.RPC_PROTOCOL_ERROR: grpc.StatusCode.DATA_LOSS,
}
# 已启用的方法可达的审定消息；其余 fail closed。
# 新方法带来的同步业务文案必须连同安全样本一起加进来，否则会被 fail closed 成通用文案。
SAFE_READ_MESSAGES = frozenset({
    "Import job not found", "Administrator permission required", "Permission denied",
    "Invalid token", "Token expired", "Invalid authentication metadata",
    "Exactly one authorization is required", "Missing or malformed bearer token",
    "Token missing user_id", "Invalid user_id in token", "Invalid role in token",
    "无权访问该导入任务的未发布材料", "Token has expired",
    "Invalid import query", "Invalid job_id", "Invalid batch_id",
    "Import batch not found", "Request could not be completed",
    "Invalid zjw batch request", "URL query contains forbidden credential fields",
    "Only the batch creator or an administrator may cancel discovery",
    "Only failed import jobs may be retried",
    "Only administrators may control reprocessing jobs",
    "Only the creator may control this import",
    "Import job is not terminal",
    "Only administrators may reprocess imports",
    "Paper not found",
    "Selected artifacts must belong to this paper",
    "Unsupported reprocess mode",
    "Validated MinerU artifacts are required",
    "Validated standard PDF is required",
    "Invalid reprocess request",
    "Running import cannot be deleted",
    "原页与当前标准 PDF 不一致",
    # 批次清单列表与执行控制（J3 保留批次）新增的同步文案。
    "Invalid import batch query", "Invalid item_id",
    "ZJW batch not found", "Batch item not found",
    "Only the owner or administrator may control this batch",
    "Manifest is not ready; discovery must complete first",
    "Use resume for paused batches; completed/cancelled batches cannot start",
    "Only paused batches can resume",
    "Completed batches cannot be cancelled",
    "Cancelled batches cannot retry",
    "Only failed items may be retried",
})
# 终态判定把当前状态拼进文案（`Discovery is already terminal: <status>`），无法整串白名单。
# 只放行这一个前缀且后缀必须是已知状态值，其余仍 fail closed。
_TERMINAL_PREFIX = "Discovery is already terminal: "
_TERMINAL_STATUSES = ("completed", "failed", "cancelled")
# Current read errors need no nonempty details. Retain only the numeric conflict
# schema for version/revision round trips; no arbitrary field/reason strings.
_CONFLICT_INTEGER_FIELDS = frozenset({"revision", "expected_revision", "current_version", "expected_version"})


def transport_for(code):
    """把业务错误码映射成 gRPC 状态码：优先用显式覆盖表，否则按对应 HTTP 状态推导。"""
    code = ErrorCode(code)
    return _OVERRIDES.get(code, _HTTP_TRANSPORT[http_status_for(code)])


def safe_request_id(value):
    """校验请求 id 的字符集与长度，非法即报错；None 原样返回。"""
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        raise ValueError("RPC_REQUEST_ID")
    return value


def _safe_details(value, code):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("RPC_ERROR_DETAILS")
    if not value:
        return {}
    if code is not ErrorCode.VERSION_CONFLICT or set(value) - _CONFLICT_INTEGER_FIELDS:
        raise ValueError("RPC_ERROR_DETAILS")
    normalized = {}
    for name, item in value.items():
        # Value.number_value decodes as float. Normalize only fields declared as
        # integers, only in the exact IEEE754 range; larger ints use canonical JSON.
        if type(item) is float and math.isfinite(item) and 0 <= item <= 2**53 - 1 and item.is_integer():
            item = int(item)
        if type(item) is not int or item < 0:
            raise ValueError("RPC_ERROR_DETAILS")
        normalized[name] = item
    return normalized


def _safe_message(code, message):
    if message in SAFE_READ_MESSAGES or message == RPC_MESSAGES.get(code):
        return True
    return (
        code is ErrorCode.IDEMPOTENCY_CONFLICT
        and message.startswith(_TERMINAL_PREFIX)
        and message[len(_TERMINAL_PREFIX):] in _TERMINAL_STATUSES
    )


def encode_error(error: BusinessError, request_id=None):
    """把 BusinessError 编码成 (gRPC 状态码, 详情字节)；未列入白名单的消息会被替换成固定文案。"""
    code = ErrorCode(error.code)
    # Fail closed on unreviewed/unsafe messages rather than leaking exception strings.
    if not _safe_message(code, error.message):
        # fail-closed 会把真实文案换成通用提示；不打出来就永远看不到 502 的原因。
        import sys as _sys
        print("RPC_MESSAGE_REJECTED code=%s message=%r" % (code.value, error.message),
              file=_sys.stderr)
        error = BusinessError(code, RPC_MESSAGES.get(code, "Request could not be completed"))
    request_id = safe_request_id(request_id)
    detail = pb.BusinessErrorDetail(version=1, code=code.value, message=error.message)
    if request_id is None:
        detail.request_id.null_value = 0
    else:
        detail.request_id.value = request_id
    if error.details is not None:
        detail.details.CopyFrom(json_to_wire(_safe_details(error.details, code)))
    raw = detail.SerializeToString(deterministic=True)
    if len(raw) > MAX_ERROR_BYTES:
        raise ValueError("RPC_ERROR_LIMIT")
    return transport_for(code), raw


def decode_error(raw: bytes, transport):
    """解析错误详情并做一致性对账（版本、未知字段、状态码、消息），通过后返回 (HTTP 状态, 错误体)。"""
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_ERROR_BYTES:
        raise ValueError("RPC_ERROR_LIMIT")
    try:
        detail = pb.BusinessErrorDetail.FromString(raw)
    except DecodeError as exc:
        raise ValueError("RPC_ERROR_INVALID") from exc
    clean = pb.BusinessErrorDetail()
    clean.CopyFrom(detail)
    clean.DiscardUnknownFields()
    if clean != detail or detail.version != 1:
        raise ValueError("RPC_ERROR_VERSION")
    code = ErrorCode(detail.code)
    if transport_for(code) != transport or not _safe_message(code, detail.message):
        raise ValueError("RPC_ERROR_MISMATCH")
    state = detail.request_id.WhichOneof("state")
    if state is None or (state == "null_value" and detail.request_id.null_value != 0):
        raise ValueError("RPC_REQUEST_ID")
    request_id = safe_request_id(detail.request_id.value if state == "value" else None)
    result = {"code": code.value, "message": detail.message, "request_id": request_id}
    if detail.HasField("details"):
        result["details"] = _safe_details(json_from_wire(detail.details), code)
    return http_status_for(code), {"error": result}


def map_transport_error(transport, raw=None, request_id=None):
    """客户端参考语义；S1-05 Java client 需独立验证同一矩阵。"""
    request_id = safe_request_id(request_id)
    if raw is not None:
        try:
            status, body = decode_error(raw, transport)
            body["error"]["request_id"] = request_id  # ingress owns correlation
            return status, body
        except (ValueError, TypeError, RecursionError):
            code = ErrorCode.RPC_PROTOCOL_ERROR
    else:
        code = {grpc.StatusCode.UNAVAILABLE: ErrorCode.RPC_UNAVAILABLE,
                grpc.StatusCode.DEADLINE_EXCEEDED: ErrorCode.RPC_TIMEOUT,
                grpc.StatusCode.CANCELLED: ErrorCode.RPC_CANCELLED}.get(transport, ErrorCode.RPC_PROTOCOL_ERROR)
    return http_status_for(code), {"error": {"code": code.value, "message": RPC_MESSAGES[code], "request_id": request_id}}
