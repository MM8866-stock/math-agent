"""业务错误码和统一错误响应辅助函数。"""

import enum
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from app.utils.tracing import get_trace_id, normalize_trace_id


class ErrorCode(str, enum.Enum):
    """业务错误码枚举。

    用途:
        作为前后端稳定错误契约，再统一映射到 HTTP 状态码。
    """
    # ErrorCode 是前后端稳定业务契约；HTTP 状态只表达大类，具体处理看 code。

    # 400
    VALIDATION_ERROR = "VALIDATION_ERROR"
    MISSING_FIELD = "MISSING_FIELD"

    # 401
    INVALID_TOKEN = "INVALID_TOKEN"

    # 403
    ACCESS_DENIED = "ACCESS_DENIED"
    ZJW_SOURCE_RESTRICTED = "ZJW_SOURCE_RESTRICTED"
    PERMISSION_DENIED = "PERMISSION_DENIED"

    # 404
    RESOURCE_NOT_FOUND = "RESOURCE_NOT_FOUND"

    # 409
    VERSION_CONFLICT = "VERSION_CONFLICT"
    BATCH_ITEM_ORPHANED = "BATCH_ITEM_ORPHANED"
    DUPLICATE_PUBLISH = "DUPLICATE_PUBLISH"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    RESULT_IS_CURRENT = "RESULT_IS_CURRENT"
    RESOURCE_IN_USE = "RESOURCE_IN_USE"
    RESOURCE_ALREADY_EXISTS = "RESOURCE_ALREADY_EXISTS"
    CONFIG_DISABLED = "CONFIG_DISABLED"
    SNAPSHOT_EXPIRED = "SNAPSHOT_EXPIRED"
    PUBLICATION_SNAPSHOT_STALE = "PUBLICATION_SNAPSHOT_STALE"
    LLM_SPLIT_UNAVAILABLE = "LLM_SPLIT_UNAVAILABLE"
    SPLIT_BUDGET_EXHAUSTED = "SPLIT_BUDGET_EXHAUSTED"
    SPLIT_RUNTIME_EXHAUSTED = "SPLIT_RUNTIME_EXHAUSTED"
    SPLIT_ATTEMPTS_EXHAUSTED = "SPLIT_ATTEMPTS_EXHAUSTED"

    # 413
    FILE_TOO_LARGE = "FILE_TOO_LARGE"

    # 415
    UNSUPPORTED_FORMAT = "UNSUPPORTED_FORMAT"
    MIME_MISMATCH = "MIME_MISMATCH"
    INVALID_FILE = "INVALID_FILE"

    # 422
    TEXTBOOK_ASSOCIATION_INVALID = "TEXTBOOK_ASSOCIATION_INVALID"
    PAGE_LIMIT_EXCEEDED = "PAGE_LIMIT_EXCEEDED"
    PDF_ADMISSION_REJECTED = "PDF_ADMISSION_REJECTED"
    BINDING_FAILED = "BINDING_FAILED"
    PURPOSE_READ_ONLY = "PURPOSE_READ_ONLY"
    PROCESS_POLICY_INVALID = "PROCESS_POLICY_INVALID"
    MODEL_NOT_CONFIGURED = "MODEL_NOT_CONFIGURED"
    RECOGNITION_MODEL_UNAVAILABLE = "RECOGNITION_MODEL_UNAVAILABLE"
    SPLIT_MODEL_UNAVAILABLE = "SPLIT_MODEL_UNAVAILABLE"
    EMBEDDING_NAMESPACE_QUARANTINED = "EMBEDDING_NAMESPACE_QUARANTINED"
    AI_REVIEW_FAILED = "AI_REVIEW_FAILED"
    TASK_NOT_RETRYABLE = "TASK_NOT_RETRYABLE"
    DRAFT_NOT_PUBLISHABLE = "DRAFT_NOT_PUBLISHABLE"
    SPLIT_NOT_ALLOWED = "SPLIT_NOT_ALLOWED"
    UNSUPPORTED_SPLIT_STRATEGY = "UNSUPPORTED_SPLIT_STRATEGY"
    ZJW_CONTEXT_AMBIGUOUS = "ZJW_CONTEXT_AMBIGUOUS"
    ZJW_SPLIT_LOW_CONFIDENCE = "ZJW_SPLIT_LOW_CONFIDENCE"

    # 元数据分析（知识点与难度）
    METADATA_CONFIG_DISABLED = "METADATA_CONFIG_DISABLED"
    METADATA_CATALOG_UNAVAILABLE = "METADATA_CATALOG_UNAVAILABLE"
    METADATA_CATALOG_INVALID = "METADATA_CATALOG_INVALID"
    METADATA_SCOPE_UNSUPPORTED = "METADATA_SCOPE_UNSUPPORTED"
    METADATA_MODEL_UNAVAILABLE = "METADATA_MODEL_UNAVAILABLE"
    METADATA_RUN_NOT_CANCELLABLE = "METADATA_RUN_NOT_CANCELLABLE"
    METADATA_RESULT_STALE = "METADATA_RESULT_STALE"
    METADATA_LEGACY_WRITE_REJECTED = "METADATA_LEGACY_WRITE_REJECTED"

    # 429
    RATE_LIMITED = "RATE_LIMITED"

    # 502
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    OUTPUT_TRUNCATED = "OUTPUT_TRUNCATED"

    # 500
    INTERNAL_ERROR = "INTERNAL_ERROR"
    STORAGE_CLEANUP_FAILED = "STORAGE_CLEANUP_FAILED"
    LLM_SCHEMA_INVALID = "LLM_SCHEMA_INVALID"
    ZJW_COLLECT_FAILED = "ZJW_COLLECT_FAILED"
    ZJW_PARSE_FAILED = "ZJW_PARSE_FAILED"
    ZJW_ASSET_FAILED = "ZJW_ASSET_FAILED"
    ZJW_RENDER_FAILED = "ZJW_RENDER_FAILED"
    ZJW_SPLIT_FAILED = "ZJW_SPLIT_FAILED"
    ZJW_DRAFT_FAILED = "ZJW_DRAFT_FAILED"

    # 503
    LLM_SERVICE_UNAVAILABLE = "LLM_SERVICE_UNAVAILABLE"
    MODEL_UPSTREAM_UNAVAILABLE = "MODEL_UPSTREAM_UNAVAILABLE"
    OCR_SERVICE_UNAVAILABLE = "OCR_SERVICE_UNAVAILABLE"
    ZJW_MINERU_FAILED = "ZJW_MINERU_FAILED"
    CONFIG_UNAVAILABLE = "CONFIG_UNAVAILABLE"
    QUESTION_RETRIEVAL_MODEL_UNAVAILABLE = "QUESTION_RETRIEVAL_MODEL_UNAVAILABLE"
    QUESTION_RETRIEVAL_INDEX_UNAVAILABLE = "QUESTION_RETRIEVAL_INDEX_UNAVAILABLE"
    QUESTION_RETRIEVAL_QUERY_FAILED = "QUESTION_RETRIEVAL_QUERY_FAILED"
    DIAGNOSTIC_DEPENDENCY_UNAVAILABLE = "DIAGNOSTIC_DEPENDENCY_UNAVAILABLE"
    CALL_TELEMETRY_UNAVAILABLE = "CALL_TELEMETRY_UNAVAILABLE"
    SPLIT_DEPENDENCY_UNAVAILABLE = "SPLIT_DEPENDENCY_UNAVAILABLE"

    # 504
    PARSE_TIMEOUT = "PARSE_TIMEOUT"
    UPSTREAM_TIMEOUT = "UPSTREAM_TIMEOUT"

    # RPC transport failures: operation outcome is not implied.
    RPC_UNAVAILABLE = "RPC_UNAVAILABLE"
    RPC_TIMEOUT = "RPC_TIMEOUT"
    RPC_CANCELLED = "RPC_CANCELLED"
    RPC_PROTOCOL_ERROR = "RPC_PROTOCOL_ERROR"


# 统一映射让 service 层只抛业务 code，API 层保持一致的 HTTP 语义。
_ERROR_HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.VALIDATION_ERROR: 400,
    ErrorCode.MISSING_FIELD: 400,
    ErrorCode.INVALID_TOKEN: 401,
    ErrorCode.ACCESS_DENIED: 403,
    ErrorCode.ZJW_SOURCE_RESTRICTED: 403,
    ErrorCode.PERMISSION_DENIED: 403,
    ErrorCode.RESOURCE_NOT_FOUND: 404,
    ErrorCode.VERSION_CONFLICT: 409,
    ErrorCode.BATCH_ITEM_ORPHANED: 409,
    ErrorCode.DUPLICATE_PUBLISH: 409,
    ErrorCode.IDEMPOTENCY_CONFLICT: 409,
    ErrorCode.RESULT_IS_CURRENT: 409,
    ErrorCode.RESOURCE_IN_USE: 409,
    ErrorCode.RESOURCE_ALREADY_EXISTS: 409,
    ErrorCode.CONFIG_DISABLED: 409,
    ErrorCode.SNAPSHOT_EXPIRED: 409,
    ErrorCode.PUBLICATION_SNAPSHOT_STALE: 409,
    ErrorCode.LLM_SPLIT_UNAVAILABLE: 409,
    ErrorCode.SPLIT_BUDGET_EXHAUSTED: 409,
    ErrorCode.SPLIT_RUNTIME_EXHAUSTED: 409,
    ErrorCode.SPLIT_ATTEMPTS_EXHAUSTED: 409,
    ErrorCode.SPLIT_DEPENDENCY_UNAVAILABLE: 503,
    ErrorCode.FILE_TOO_LARGE: 413,
    ErrorCode.UNSUPPORTED_FORMAT: 415,
    ErrorCode.MIME_MISMATCH: 415,
    ErrorCode.INVALID_FILE: 415,
    ErrorCode.PAGE_LIMIT_EXCEEDED: 422,
    ErrorCode.PDF_ADMISSION_REJECTED: 422,
    ErrorCode.BINDING_FAILED: 422,
    ErrorCode.PURPOSE_READ_ONLY: 422,
    ErrorCode.PROCESS_POLICY_INVALID: 422,
    ErrorCode.MODEL_NOT_CONFIGURED: 422,
    ErrorCode.RECOGNITION_MODEL_UNAVAILABLE: 422,
    ErrorCode.SPLIT_MODEL_UNAVAILABLE: 422,
    ErrorCode.EMBEDDING_NAMESPACE_QUARANTINED: 503,
    ErrorCode.AI_REVIEW_FAILED: 502,
    ErrorCode.TASK_NOT_RETRYABLE: 422,
    ErrorCode.DRAFT_NOT_PUBLISHABLE: 422,
    ErrorCode.SPLIT_NOT_ALLOWED: 422,
    ErrorCode.METADATA_CONFIG_DISABLED: 409,
    ErrorCode.METADATA_RUN_NOT_CANCELLABLE: 409,
    ErrorCode.METADATA_RESULT_STALE: 409,
    ErrorCode.METADATA_LEGACY_WRITE_REJECTED: 409,
    ErrorCode.METADATA_CATALOG_INVALID: 422,
    ErrorCode.TEXTBOOK_ASSOCIATION_INVALID: 422,
    ErrorCode.METADATA_SCOPE_UNSUPPORTED: 422,
    ErrorCode.METADATA_CATALOG_UNAVAILABLE: 503,
    ErrorCode.METADATA_MODEL_UNAVAILABLE: 503,
    ErrorCode.UNSUPPORTED_SPLIT_STRATEGY: 422,
    ErrorCode.ZJW_CONTEXT_AMBIGUOUS: 422,
    ErrorCode.ZJW_SPLIT_LOW_CONFIDENCE: 422,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.UPSTREAM_ERROR: 502,
    ErrorCode.OUTPUT_TRUNCATED: 502,
    ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE: 503,
    ErrorCode.CALL_TELEMETRY_UNAVAILABLE: 503,
    ErrorCode.INTERNAL_ERROR: 500,
    ErrorCode.STORAGE_CLEANUP_FAILED: 500,
    ErrorCode.LLM_SCHEMA_INVALID: 500,
    ErrorCode.ZJW_COLLECT_FAILED: 500,
    ErrorCode.ZJW_PARSE_FAILED: 500,
    ErrorCode.ZJW_ASSET_FAILED: 500,
    ErrorCode.ZJW_RENDER_FAILED: 500,
    ErrorCode.ZJW_SPLIT_FAILED: 500,
    ErrorCode.ZJW_DRAFT_FAILED: 500,
    ErrorCode.LLM_SERVICE_UNAVAILABLE: 503,
    ErrorCode.MODEL_UPSTREAM_UNAVAILABLE: 503,
    ErrorCode.OCR_SERVICE_UNAVAILABLE: 503,
    ErrorCode.CONFIG_UNAVAILABLE: 503,
    ErrorCode.QUESTION_RETRIEVAL_MODEL_UNAVAILABLE: 503,
    ErrorCode.QUESTION_RETRIEVAL_INDEX_UNAVAILABLE: 503,
    ErrorCode.QUESTION_RETRIEVAL_QUERY_FAILED: 503,
    ErrorCode.ZJW_MINERU_FAILED: 503,
    ErrorCode.PARSE_TIMEOUT: 504,
    ErrorCode.UPSTREAM_TIMEOUT: 504,
    ErrorCode.RPC_UNAVAILABLE: 503,
    ErrorCode.RPC_TIMEOUT: 504,
    ErrorCode.RPC_CANCELLED: 503,
    ErrorCode.RPC_PROTOCOL_ERROR: 502,
}


def http_status_for(code: ErrorCode) -> int:
    """返回业务错误码对应的默认 HTTP 状态码。

    参数:
        code: 业务错误码。

    返回:
        对应 HTTP 状态码；未登记时兜底 500。
    """
    # 新增业务错误忘记登记时兜底 500，避免响应构造失败。
    return _ERROR_HTTP_STATUS.get(code, 500)


class BusinessError(Exception):
    """业务层主动抛出的异常。

    字段说明:
        code: 稳定业务错误码。
        message: 面向前端展示或日志排查的错误说明。
        details: 可选结构化详情。
    """

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        details: Any | None = None,
    ) -> None:
        """创建业务异常。

        参数:
            code: 业务错误码。
            message: 错误说明。
            details: 可选结构化详情。
        """

        self.code = code
        self.message = message
        self.details = details
        super().__init__(message)


def coerce_enum(enum_cls, value, field_name: str):
    """把请求中的字符串转换为枚举值。

    参数:
        enum_cls: 目标枚举类型。
        value: 请求传入的原始值。
        field_name: 字段名，用于错误提示。

    返回:
        转换后的枚举成员。

    异常:
        BusinessError: 原始值不是合法枚举值。
    """
    # 请求枚举值错误属于用户输入问题，转成 VALIDATION_ERROR 给前端展示。
    try:
        return enum_cls(value)
    except ValueError as exc:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            f"Invalid {field_name}: {value!r}",
        ) from exc


def error_response(
    request: Request | None,
    code: ErrorCode,
    message: str,
    details: Any | None = None,
    status_code: int | None = None,
) -> JSONResponse:
    """构造统一 JSON 错误响应。

    参数:
        request: 当前请求对象，用于读取 request_id。
        code: 业务错误码。
        message: 错误说明。
        details: 可选结构化详情。
        status_code: 覆盖默认 HTTP 状态码。

    返回:
        FastAPI 可直接返回的 JSONResponse。
    """
    # HTTP state 是响应编号的权威；脱离 HTTP 的调用兼容当前任务上下文。
    trace_id = None
    if request is not None:
        state = request.state
        trace_id = normalize_trace_id(getattr(state, "trace_id", None))
        trace_id = trace_id or normalize_trace_id(getattr(state, "request_id", None))
    trace_id = trace_id or get_trace_id()
    body = {
        "error": {
            "code": code.value if isinstance(code, ErrorCode) else code,
            "message": message,
            "request_id": trace_id,
            "trace_id": trace_id,
        }
    }
    if details is not None:
        body["error"]["details"] = details
    return JSONResponse(
        status_code=status_code or http_status_for(code),
        content=body,
    )
