"""File-related request/response schemas."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


# --- Request ---

class FileUploadMeta(BaseModel):
    """Metadata sent alongside the file upload (form fields)."""
    # 上传时采集的来源信息会一路传到草稿和正式题，后续题库筛选会用到。
    subject: str | None = None
    stage: str | None = None
    grade: str | None = None
    source_name: str | None = None
    source_year: int | None = None
    source_region: str | None = None
    license_type: str | None = None  # self / adapted / reference


class FileRetryRequest(BaseModel):
    """POST /files/{file_id}/retry"""
    # retry_from/target_step 支持三阶段断点重跑，page_range 预留给后续页级重试。
    retry_from: str | None = None  # preprocessing / parsing / normalizing / ...
    target_step: str | None = None
    page_range: list[int] | None = None  # MVP: reserved, not used


class FileBulkActionRequest(BaseModel):
    """POST /files/bulk/*"""
    # 批量动作既可按勾选文件执行，也可直接按导入批次执行。
    file_ids: list[UUID] | None = None
    batch_id: UUID | None = None
    retry_from: str | None = None
    target_step: str | None = None


class FilePatchRequest(BaseModel):
    """PATCH /files/{file_id} for manual metadata/status correction."""
    subject: str | None = None
    stage: str | None = None
    grade: str | None = None
    parse_status: str | None = None
    source_name: str | None = None
    source_year: int | None = None
    source_region: str | None = None
    license_type: str | None = None
    error_code: str | None = None
    error_message: str | None = None


# --- Response ---

class FileUploadResponse(BaseModel):
    """202 Accepted after upload."""
    file_id: UUID
    task_id: UUID
    parse_status: str
    polling_url: str
    batch_id: UUID | None = None
    batch_name: str | None = None


class FileTaskStageInfo(BaseModel):
    step: str
    status: str
    progress: float | None = None
    error: str | None = None


class FileLatestTaskInfo(BaseModel):
    task_id: UUID
    status: str
    current_step: str | None = None
    steps: list[FileTaskStageInfo] = Field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class FileInfo(BaseModel):
    """GET /files/{file_id}"""
    # 文件库、导入阶段页和审核入口共用的文件摘要。
    file_id: UUID
    batch_id: UUID | None = None
    batch_name: str | None = None
    filename: str
    file_type: str
    subject: str | None = None
    stage: str | None = None
    grade: str | None = None
    total_pages: int | None = None
    parse_status: str
    draft_count: int = 0
    low_confidence_count: int = 0
    quality_warnings: list[str] = Field(default_factory=list)
    error: dict[str, Any] | None = None
    latest_task: FileLatestTaskInfo | None = None
    created_at: datetime
    updated_at: datetime


class PageInfo(BaseModel):
    """Single page summary."""
    page_no: int
    page_image_url: str | None = None
    markdown_url: str | None = None
    json_url: str | None = None


class FilePagesResponse(BaseModel):
    """GET /files/{file_id}/pages"""
    file_id: UUID
    total_pages: int
    pages: list[PageInfo]


class RetryResponse(BaseModel):
    """202 Accepted after retry request."""
    task_id: UUID
    parse_status: str
    polling_url: str


class ImportBatchSummary(BaseModel):
    # 批次统计给导入中心顶部看板和批量继续/暂停动作使用。
    batch_id: UUID
    name: str
    description: str | None = None
    total_count: int = 0
    uploaded_count: int = 0
    running_count: int = 0
    failed_count: int = 0
    paused_count: int = 0
    canceled_count: int = 0
    review_pending_count: int = 0
    published_count: int = 0
    archived_count: int = 0
    created_at: datetime
    updated_at: datetime


class FileBulkActionItemResult(BaseModel):
    file_id: UUID
    ok: bool
    task_id: UUID | None = None
    message: str | None = None


class FileBulkActionResponse(BaseModel):
    total: int
    success_count: int
    failed_count: int
    items: list[FileBulkActionItemResult] = Field(default_factory=list)
