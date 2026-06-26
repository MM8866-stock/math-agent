"""文件导入 API 的查询、详情和元数据修改服务。"""

import uuid
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.file import File as FileModel, LicenseType, ParseStatus
from app.models.import_batch import ImportBatch
from app.models.parsed_page import ParsedPage
from app.schemas.common import PaginatedResponse
from app.schemas.file import FileInfo, FilePagesResponse, FilePatchRequest, PageInfo
from app.services.files.constants import DEFAULT_TENANT_ID, DEFAULT_USER_ID
from app.services.files.serializers import build_file_info, build_import_batch_summary
from app.utils.errors import BusinessError, ErrorCode


async def list_files_page(
    db: AsyncSession,
    *,
    q: str | None,
    status: str | None,
    subject: str | None,
    batch_id: uuid.UUID | None,
    page: int,
    page_size: int,
) -> PaginatedResponse[FileInfo]:
    """分页查询已导入文件，供档案和审核视图使用。

    参数:
        db: 异步数据库会话。
        q: 文件名关键词。
        status: 逗号分隔的导入状态列表。
        subject: 学科筛选。
        batch_id: 导入批次筛选。
        page: 页码，从 1 开始。
        page_size: 每页数量。

    返回:
        带分页信息的文件摘要列表。
    """

    query = select(FileModel)
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.where(FileModel.filename.ilike(f"%{escaped}%", escape="\\"))
    if subject:
        query = query.where(FileModel.subject == subject)
    if batch_id:
        query = query.where(FileModel.import_batch_id == batch_id)
    if status:
        statuses = [item.strip() for item in status.split(",") if item.strip()]
        if statuses:
            valid_statuses = {status.value for status in ParseStatus}
            invalid = [item for item in statuses if item not in valid_statuses]
            if invalid:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Unsupported parse_status: {', '.join(invalid)}",
                )
            query = query.where(FileModel.parse_status.in_(statuses))

    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    query = query.order_by(FileModel.updated_at.desc(), FileModel.created_at.desc())
    query = query.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    items = [await build_file_info(db, file_rec) for file_rec in result.scalars().all()]
    return PaginatedResponse(total=total or 0, page=page, page_size=page_size, items=items)


async def list_import_batch_summaries(
    db: AsyncSession,
    *,
    page_size: int,
) -> list:
    """查询最近导入批次及各状态数量。

    参数:
        db: 异步数据库会话。
        page_size: 最多返回的批次数量。

    返回:
        批次名称、描述、更新时间和各类文件状态计数。
    """

    result = await db.execute(
        select(ImportBatch)
        .where(
            ImportBatch.tenant_id == DEFAULT_TENANT_ID,
            ImportBatch.user_id == DEFAULT_USER_ID,
        )
        .order_by(ImportBatch.updated_at.desc(), ImportBatch.created_at.desc())
        .limit(page_size)
    )
    return [await build_import_batch_summary(db, batch) for batch in result.scalars()]


async def get_import_batch_files_page(
    db: AsyncSession,
    *,
    batch_id: uuid.UUID,
    page: int,
    page_size: int,
) -> PaginatedResponse[FileInfo]:
    """分页查询某个导入批次下的文件。

    参数:
        db: 异步数据库会话。
        batch_id: 导入批次编号。
        page: 页码，从 1 开始。
        page_size: 每页数量。

    返回:
        带分页信息的批次文件列表。

    异常:
        BusinessError: 批次不存在。
    """

    batch = await db.get(ImportBatch, batch_id)
    if not batch:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"Import batch {batch_id} not found")

    query = select(FileModel).where(FileModel.import_batch_id == batch_id)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    result = await db.execute(
        query.order_by(FileModel.updated_at.desc(), FileModel.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    items = [await build_file_info(db, file_rec) for file_rec in result.scalars().all()]
    return PaginatedResponse(total=total or 0, page=page, page_size=page_size, items=items)


async def get_file_info_or_404(db: AsyncSession, file_id: uuid.UUID) -> FileInfo:
    """查询单个文件的导入状态。

    参数:
        db: 异步数据库会话。
        file_id: 文件编号。

    返回:
        文件摘要、质量提示和最新任务状态。

    异常:
        BusinessError: 文件不存在。
    """

    result = await db.execute(select(FileModel).where(FileModel.id == file_id))
    file_rec = result.scalar_one_or_none()
    if not file_rec:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"File {file_id} not found")
    return await build_file_info(db, file_rec)


async def patch_file_metadata(
    db: AsyncSession,
    *,
    file_id: uuid.UUID,
    body: FilePatchRequest,
) -> FileInfo:
    """人工修正文件元数据或导入状态。

    参数:
        db: 异步数据库会话。
        file_id: 文件编号。
        body: 文件元数据修正请求。

    返回:
        修正后的文件信息。

    异常:
        BusinessError: 文件不存在或枚举值不合法。
    """

    result = await db.execute(select(FileModel).where(FileModel.id == file_id))
    file_rec = result.scalar_one_or_none()
    if not file_rec:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"File {file_id} not found")

    if body.parse_status is not None:
        try:
            file_rec.parse_status = ParseStatus(body.parse_status)
        except ValueError:
            allowed = ", ".join(status.value for status in ParseStatus)
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                f"Unsupported parse_status: {body.parse_status}. Allowed: {allowed}",
            )

    if body.license_type is not None:
        if body.license_type == "":
            file_rec.license_type = None
        else:
            try:
                file_rec.license_type = LicenseType(body.license_type)
            except ValueError:
                allowed = ", ".join(item.value for item in LicenseType)
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Unsupported license_type: {body.license_type}. Allowed: {allowed}",
                )

    for field_name in (
        "subject",
        "stage",
        "grade",
        "source_name",
        "source_year",
        "source_region",
        "error_code",
        "error_message",
    ):
        value = getattr(body, field_name)
        if value is not None:
            setattr(file_rec, field_name, value)

    if body.parse_status is not None and file_rec.parse_status != ParseStatus.failed:
        file_rec.error_code = None
        file_rec.error_message = None
    elif file_rec.parse_status == ParseStatus.failed and file_rec.error_message:
        file_rec.error_code = file_rec.error_code or "MANUAL_STATUS"

    await db.commit()
    return await get_file_info_or_404(db, file_id)


async def archive_file_record(db: AsyncSession, file_id: uuid.UUID) -> dict[str, str]:
    """归档文件并从主列表隐藏。

    参数:
        db: 异步数据库会话。
        file_id: 文件编号。

    返回:
        文件编号和归档后的状态。

    异常:
        BusinessError: 文件不存在。
    """

    file_rec = await db.get(FileModel, file_id)
    if not file_rec:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "File not found")

    file_rec.parse_status = ParseStatus.archived
    await db.commit()
    return {"file_id": str(file_id), "parse_status": "archived"}


async def get_file_pages_response(
    db: AsyncSession,
    *,
    file_id: uuid.UUID,
    page_no: Optional[int],
) -> FilePagesResponse:
    """查询文件的解析页面列表。

    参数:
        db: 异步数据库会话。
        file_id: 文件编号。
        page_no: 可选的指定页码。

    返回:
        页面总数和每页的图片、Markdown、JSON 产物地址。
    """

    query = select(ParsedPage).where(ParsedPage.file_id == file_id)
    if page_no is not None:
        query = query.where(ParsedPage.page_no == page_no)
    query = query.order_by(ParsedPage.page_no)

    result = await db.execute(query)
    pages = result.scalars().all()

    return FilePagesResponse(
        file_id=file_id,
        total_pages=len(pages),
        pages=[
            PageInfo(
                page_no=p.page_no,
                page_image_url=p.page_image_path,
                markdown_url=p.markdown_path,
                json_url=p.json_path,
            )
            for p in pages
        ],
    )
