"""文件导入、文件库和批量操作相关的请求/响应结构。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


# --- 请求结构 ---

class FileUploadMeta(BaseModel):
    """文件上传时随表单提交的来源元数据。

    字段说明:
        subject/stage/grade: 学科、学段和年级。
        source_*: 题源名称、年份和地区。
        license_type: 题源授权类型。
    """
    # 上传时采集的来源信息会一路传到草稿和正式题，后续题库筛选会用到。
    subject: str | None = None
    stage: str | None = None
    grade: str | None = None
    source_name: str | None = None
    source_year: int | None = None
    source_region: str | None = None
    license_type: str | None = None  # 自有、改编或参考


class FileRetryRequest(BaseModel):
    """单文件断点重试请求。

    字段说明:
        retry_from: 从哪个阶段重新开始。
        target_step: 本次任务最多执行到哪个三阶段步骤。
        page_range: 预留的页级重试范围，当前版本暂未使用。
    """

    # retry_from/target_step 支持三阶段断点重跑，page_range 预留给后续页级重试。
    retry_from: str | None = None
    target_step: str | None = None
    page_range: list[int] | None = None  # 预留字段，当前版本暂未使用


class FileBulkActionRequest(BaseModel):
    """批量文件操作请求。

    字段说明:
        file_ids: 显式选择的一组文件。
        batch_id: 按导入批次执行时使用的批次 id。
        retry_from/target_step: 批量重试时的阶段控制参数。
    """

    # 批量动作既可按勾选文件执行，也可直接按导入批次执行。
    file_ids: list[UUID] | None = None
    batch_id: UUID | None = None
    retry_from: str | None = None
    target_step: str | None = None


class FilePatchRequest(BaseModel):
    """手动修正文件元数据或状态的请求。

    字段说明:
        subject/stage/grade/source_*: 可修正的题源信息。
        parse_status/error_*: 管理员或调试场景下修正文件状态和错误信息。
    """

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


# --- 响应结构 ---

class FileUploadResponse(BaseModel):
    """文件上传被接受后的响应。

    字段说明:
        file_id/task_id: 新建文件和解析任务 id。
        parse_status/polling_url: 初始解析状态和轮询地址。
        batch_id/batch_name: 文件所属导入批次。
    """

    file_id: UUID
    task_id: UUID
    parse_status: str
    polling_url: str
    batch_id: UUID | None = None
    batch_name: str | None = None


class FileTaskStageInfo(BaseModel):
    """文件最新任务中的单阶段进度。

    字段说明:
        step: 三阶段名称，如 mineru、split、classify。
        status: 阶段状态，如 queued、running、succeeded、failed。
        progress: 当前阶段内的 0-1 进度。
        error: 阶段失败或取消时的展示错误。
    """

    step: str
    status: str
    progress: float | None = None
    error: str | None = None


class FileLatestTaskInfo(BaseModel):
    """文件列表中嵌入的最新任务摘要。

    字段说明:
        task_id/status/current_step: 最新任务和当前阶段。
        steps: 三阶段进度数组。
        started_at/finished_at: 任务时间，用于文件库展示。
    """

    task_id: UUID
    status: str
    current_step: str | None = None
    steps: list[FileTaskStageInfo] = Field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class FileInfo(BaseModel):
    """文件详情或文件列表中的单个文件摘要。

    字段说明:
        file_id/filename/file_type: 文件标识和基础信息。
        parse_status/draft_count/low_confidence_count: 导入状态和草稿质量统计。
        latest_task: 最新异步任务摘要。
    """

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
    """单页解析产物摘要。

    字段说明:
        page_no: 文档页码。
        page_image_url/markdown_url/json_url: 审核页查看源图和解析文件的地址。
    """

    page_no: int
    page_image_url: str | None = None
    markdown_url: str | None = None
    json_url: str | None = None


class FilePagesResponse(BaseModel):
    """文件页级解析产物列表响应。

    字段说明:
        file_id: 文件 id。
        total_pages: 总页数。
        pages: 页级产物数组。
    """

    file_id: UUID
    total_pages: int
    pages: list[PageInfo]


class RetryResponse(BaseModel):
    """重试任务创建后的响应。

    字段说明:
        task_id: 新建重试任务 id。
        parse_status: 文件更新后的解析状态。
        polling_url: 前端轮询任务进度的地址。
    """

    task_id: UUID
    parse_status: str
    polling_url: str


class ImportBatchSummary(BaseModel):
    """导入批次统计摘要。

    字段说明:
        batch_id/name: 批次标识和展示名称。
        *_count: 各类文件状态统计，供导入中心看板和批量操作使用。
    """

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
    """批量文件操作的单文件结果。

    字段说明:
        file_id: 被操作的文件。
        ok: 本文件是否操作成功。
        task_id: 成功创建重试任务时返回的新任务 id。
        message: 失败原因或提示信息。
    """

    file_id: UUID
    ok: bool
    task_id: UUID | None = None
    message: str | None = None


class FileBulkActionResponse(BaseModel):
    """批量文件操作汇总响应。

    字段说明:
        total/success_count/failed_count: 批量操作统计。
        items: 每个文件的执行结果。
    """

    total: int
    success_count: int
    failed_count: int
    items: list[FileBulkActionItemResult] = Field(default_factory=list)
