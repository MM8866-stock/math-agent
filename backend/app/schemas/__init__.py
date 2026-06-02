"""Pydantic schemas — re-export for convenience."""

from app.schemas.common import PaginatedResponse, PaginationParams
from app.schemas.file import (
    FileInfo,
    FilePagesResponse,
    FileRetryRequest,
    FileUploadMeta,
    FileUploadResponse,
    PageInfo,
    RetryResponse,
)
from app.schemas.task import TaskStatusResponse
from app.schemas.draft import (
    BatchPublishRequest,
    BatchPublishResponse,
    DraftDetail,
    DraftListQuery,
    DraftMergeRequest,
    DraftMergeResponse,
    DraftPatchRequest,
    DraftPatchResponse,
    DraftSplitRequest,
    DraftSplitResponse,
    DraftSummary,
    LlmCorrectResponse,
    PublishRequest,
    PublishResponse,
)
from app.schemas.question import (
    QuestionDetail,
    QuestionPatchRequest,
    QuestionPatchResponse,
    QuestionSearchQuery,
    QuestionSummary,
)

__all__ = [
    "PaginatedResponse",
    "PaginationParams",
    "FileInfo",
    "FilePagesResponse",
    "FileRetryRequest",
    "FileUploadMeta",
    "FileUploadResponse",
    "PageInfo",
    "RetryResponse",
    "TaskStatusResponse",
    "BatchPublishRequest",
    "BatchPublishResponse",
    "DraftDetail",
    "DraftListQuery",
    "DraftMergeRequest",
    "DraftMergeResponse",
    "DraftPatchRequest",
    "DraftPatchResponse",
    "DraftSplitRequest",
    "DraftSplitResponse",
    "DraftSummary",
    "LlmCorrectResponse",
    "PublishRequest",
    "PublishResponse",
    "QuestionDetail",
    "QuestionPatchRequest",
    "QuestionPatchResponse",
    "QuestionSearchQuery",
    "QuestionSummary",
]
