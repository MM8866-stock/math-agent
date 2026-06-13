"""Business error codes and unified error response helpers."""

import enum
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse


class ErrorCode(str, enum.Enum):
    """22 business error codes mapped to HTTP status."""

    # 400
    VALIDATION_ERROR = "VALIDATION_ERROR"
    MISSING_FIELD = "MISSING_FIELD"

    # 401
    INVALID_TOKEN = "INVALID_TOKEN"

    # 403
    ACCESS_DENIED = "ACCESS_DENIED"

    # 404
    RESOURCE_NOT_FOUND = "RESOURCE_NOT_FOUND"

    # 409
    VERSION_CONFLICT = "VERSION_CONFLICT"
    DUPLICATE_PUBLISH = "DUPLICATE_PUBLISH"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"

    # 413
    FILE_TOO_LARGE = "FILE_TOO_LARGE"

    # 415
    UNSUPPORTED_FORMAT = "UNSUPPORTED_FORMAT"
    MIME_MISMATCH = "MIME_MISMATCH"

    # 422
    PAGE_LIMIT_EXCEEDED = "PAGE_LIMIT_EXCEEDED"
    BINDING_FAILED = "BINDING_FAILED"
    TASK_NOT_RETRYABLE = "TASK_NOT_RETRYABLE"
    DRAFT_NOT_PUBLISHABLE = "DRAFT_NOT_PUBLISHABLE"
    SPLIT_NOT_ALLOWED = "SPLIT_NOT_ALLOWED"

    # 429
    RATE_LIMITED = "RATE_LIMITED"

    # 500
    INTERNAL_ERROR = "INTERNAL_ERROR"
    LLM_SCHEMA_INVALID = "LLM_SCHEMA_INVALID"

    # 503
    LLM_SERVICE_UNAVAILABLE = "LLM_SERVICE_UNAVAILABLE"
    OCR_SERVICE_UNAVAILABLE = "OCR_SERVICE_UNAVAILABLE"

    # 504
    PARSE_TIMEOUT = "PARSE_TIMEOUT"


# Map error codes to default HTTP status codes
_ERROR_HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.VALIDATION_ERROR: 400,
    ErrorCode.MISSING_FIELD: 400,
    ErrorCode.INVALID_TOKEN: 401,
    ErrorCode.ACCESS_DENIED: 403,
    ErrorCode.RESOURCE_NOT_FOUND: 404,
    ErrorCode.VERSION_CONFLICT: 409,
    ErrorCode.DUPLICATE_PUBLISH: 409,
    ErrorCode.IDEMPOTENCY_CONFLICT: 409,
    ErrorCode.FILE_TOO_LARGE: 413,
    ErrorCode.UNSUPPORTED_FORMAT: 415,
    ErrorCode.MIME_MISMATCH: 415,
    ErrorCode.PAGE_LIMIT_EXCEEDED: 422,
    ErrorCode.BINDING_FAILED: 422,
    ErrorCode.TASK_NOT_RETRYABLE: 422,
    ErrorCode.DRAFT_NOT_PUBLISHABLE: 422,
    ErrorCode.SPLIT_NOT_ALLOWED: 422,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.INTERNAL_ERROR: 500,
    ErrorCode.LLM_SCHEMA_INVALID: 500,
    ErrorCode.LLM_SERVICE_UNAVAILABLE: 503,
    ErrorCode.OCR_SERVICE_UNAVAILABLE: 503,
    ErrorCode.PARSE_TIMEOUT: 504,
}


def http_status_for(code: ErrorCode) -> int:
    """Return the default HTTP status code for a given error code."""
    return _ERROR_HTTP_STATUS.get(code, 500)


class BusinessError(Exception):
    """Raised by service layer; caught by global exception handler."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        details: Any | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.details = details
        super().__init__(message)


def coerce_enum(enum_cls, value, field_name: str):
    """Convert a raw request string to an enum member, raising 400 not 500."""
    try:
        return enum_cls(value)
    except ValueError:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            f"Invalid {field_name}: {value!r}",
        )


def error_response(
    request: Request | None,
    code: ErrorCode,
    message: str,
    details: Any | None = None,
    status_code: int | None = None,
) -> JSONResponse:
    """Build a unified JSON error response."""
    request_id = getattr(request, "state", None) and getattr(
        request.state, "request_id", None
    )
    body = {
        "error": {
            "code": code.value if isinstance(code, ErrorCode) else code,
            "message": message,
            "request_id": request_id,
        }
    }
    if details is not None:
        body["error"]["details"] = details
    return JSONResponse(
        status_code=status_code or http_status_for(code),
        content=body,
    )
