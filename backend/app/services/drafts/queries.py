"""题目草稿查询、详情、溯源和导入问题查询服务。"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.file import File
from app.models.ocr_block import OcrBlock
from app.models.parsed_page import ParsedPage
from app.models.question_draft import QuestionDraft
from app.models.question_ingestion_issue import QuestionIngestionIssue
from app.models.question_metadata_suggestion import QuestionMetadataSuggestion
from app.schemas.common import PaginatedResponse
from app.schemas.draft import (
    DraftDetail,
    DraftSourceBlock,
    DraftSourcePage,
    DraftSourceResponse,
    DraftSummary,
    IngestionIssueResponse,
    MetadataSuggestionResponse,
)
from app.utils.errors import BusinessError, ErrorCode


def list_json_dicts(value: object) -> list[dict]:
    """从任意 JSON 值中提取字典列表。

    参数:
        value: 可能来自 JSON 字段的任意对象。

    返回:
        仅保留字典元素后的列表；非列表输入返回空列表。
    """

    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def source_block_ids(value: object) -> list[str]:
    """从草稿溯源字段中提取 OCR 块编号。

    参数:
        value: 可能来自 source_block_ids 的 JSON 值。

    返回:
        转为字符串后的非空块编号列表。
    """

    if not isinstance(value, list):
        return []
    return [str(item) for item in value if item]


def public_mineru_asset_url(file_id: uuid.UUID, raw_path: str | None) -> str | None:
    """把 MinerU 产物路径转换成可公开访问的接口路径。

    参数:
        file_id: 产物所属文件编号。
        raw_path: 数据库中记录的图片或页面原始路径。

    返回:
        前端可访问的存储接口路径；路径不合法时返回 None。
    """

    if not raw_path:
        return None
    normalized = raw_path.replace("\\", "/")
    marker = "/mineru_output/"
    relative = normalized.split(marker, 1)[1] if marker in normalized else normalized
    relative = relative.lstrip("/")
    if relative.startswith("mineru_output/"):
        relative = relative[len("mineru_output/"):]
    parts = relative.split("/")
    if len(parts) != 2 or parts[0] not in {"images", "pages"}:
        return None
    return f"/api/v1/storage/{file_id}/mineru_output/{parts[0]}/{parts[1]}"


async def list_drafts_page(
    db: AsyncSession,
    *,
    file_id: uuid.UUID,
    review_status: str | None,
    min_confidence: float | None,
    need_llm_correction: bool | None,
    content_status: str | None,
    metadata_status: str | None,
    page: int,
    page_size: int,
) -> PaginatedResponse[DraftSummary]:
    """按文件和审核条件分页查询题目草稿。

    参数:
        db: 异步数据库会话。
        file_id: 来源文件编号。
        review_status: 可选的人工审核状态筛选。
        min_confidence: 可选的最低切题置信度。
        need_llm_correction: 是否只看需要大模型纠错的草稿。
        content_status: 可选的内容质检状态筛选。
        metadata_status: 可选的元数据确认状态筛选。
        page: 页码，从 1 开始。
        page_size: 每页数量。

    返回:
        带总数和分页信息的草稿摘要列表。
    """

    query = select(QuestionDraft).where(QuestionDraft.file_id == file_id)

    if review_status:
        query = query.where(QuestionDraft.review_status == review_status)
    if min_confidence is not None:
        query = query.where(QuestionDraft.confidence >= min_confidence)
    if need_llm_correction is not None:
        query = query.where(QuestionDraft.need_llm_correction == need_llm_correction)
    if content_status:
        query = query.where(QuestionDraft.content_status == content_status)
    if metadata_status:
        query = query.where(QuestionDraft.metadata_status == metadata_status)

    # 先按完整筛选条件统计总数，保证分页条和列表条件一致。
    count_q = select(func.count()).select_from(query.subquery())
    total = (await db.execute(count_q)).scalar() or 0

    # 低置信度草稿排在前面，方便审核时优先处理风险题。
    query = query.order_by(QuestionDraft.confidence.asc(), QuestionDraft.created_at)
    query = query.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    drafts = result.scalars().all()

    items = [
        DraftSummary(
            draft_id=d.id,
            file_id=d.file_id,
            question_no=d.question_no,
            stem_text=d.stem_text,
            question_type=d.question_type.value if d.question_type else None,
            confidence=d.confidence,
            binding_status=d.binding_status.value if d.binding_status else None,
            need_llm_correction=d.need_llm_correction,
            llm_status=d.llm_status.value if d.llm_status else "pending",
            review_status=d.review_status.value,
            primary_topic_id=d.primary_topic_id,
            knowledge_points=d.knowledge_points,
            difficulty=d.difficulty,
            difficulty_score=d.difficulty_score,
            difficulty_label=d.difficulty_label,
            classification_status=d.classification_status.value if d.classification_status else "pending",
            classification_confidence=d.classification_confidence,
            content_status=d.content_status.value if d.content_status else "pending",
            metadata_status=d.metadata_status.value if d.metadata_status else "pending",
            version=d.version,
            created_at=d.created_at,
            updated_at=d.updated_at,
        )
        for d in drafts
    ]

    return PaginatedResponse(total=total, page=page, page_size=page_size, items=items)


async def get_draft_detail(db: AsyncSession, draft_id: uuid.UUID) -> DraftDetail:
    """查询单个草稿的完整详情。

    参数:
        db: 异步数据库会话。
        draft_id: 草稿编号。

    返回:
        供审核页展示和编辑的草稿详情。

    异常:
        BusinessError: 草稿不存在。
    """

    result = await db.execute(select(QuestionDraft).where(QuestionDraft.id == draft_id))
    d = result.scalar_one_or_none()
    if not d:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")

    return DraftDetail(
        draft_id=d.id,
        file_id=d.file_id,
        question_no=d.question_no,
        stem_text=d.stem_text,
        question_type=d.question_type.value if d.question_type else None,
        confidence=d.confidence,
        binding_status=d.binding_status.value if d.binding_status else None,
        need_llm_correction=d.need_llm_correction,
        llm_status=d.llm_status.value if d.llm_status else "pending",
        review_status=d.review_status.value,
        version=d.version,
        created_at=d.created_at,
        updated_at=d.updated_at,
        raw_markdown=d.raw_markdown,
        options_json=d.options_json,
        answer_text=d.answer_text,
        solution_text=d.solution_text,
        source_pages=d.source_pages,
        source_bbox=d.source_bbox,
        figures=d.figures,
        formulas=d.formulas,
        binding_score=d.binding_score,
        binding_detail=d.binding_detail,
        llm_suggestions=d.llm_suggestions,
        human_edited_fields=d.human_edited_fields,
        review_comment=d.review_comment,
        primary_topic_id=d.primary_topic_id,
        knowledge_points=d.knowledge_points,
        difficulty=d.difficulty,
        difficulty_score=d.difficulty_score,
        difficulty_label=d.difficulty_label,
        difficulty_meta=d.difficulty_meta,
        difficulty_rubric_id=d.difficulty_rubric_id,
        classification_status=d.classification_status.value if d.classification_status else "pending",
        classification_confidence=d.classification_confidence,
        classification_error=d.classification_error,
        content_status=d.content_status.value if d.content_status else "pending",
        metadata_status=d.metadata_status.value if d.metadata_status else "pending",
    )


async def get_draft_source_response(
    db: AsyncSession,
    draft_id: uuid.UUID,
) -> DraftSourceResponse:
    """查询草稿对应的原文件、页面和 OCR 块溯源信息。

    参数:
        db: 异步数据库会话。
        draft_id: 草稿编号。

    返回:
        审核页用于定位原文的文件、页面、图片和 OCR 块数据。

    异常:
        BusinessError: 草稿或来源文件不存在。
    """

    result = await db.execute(select(QuestionDraft).where(QuestionDraft.id == draft_id))
    draft = result.scalar_one_or_none()
    if not draft:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")

    source_file = await db.get(File, draft.file_id)
    if not source_file:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Source file not found")

    source_pages = list_json_dicts(draft.source_pages)
    source_page_numbers: set[int] = set()
    page_bbox: dict[int, dict] = {}
    for item in source_pages:
        try:
            page_no = int(item.get("page_no"))
        except (TypeError, ValueError):
            continue
        source_page_numbers.add(page_no)
        if isinstance(item.get("bbox"), dict) and page_no not in page_bbox:
            page_bbox[page_no] = item["bbox"]

    linked_block_ids = source_block_ids(draft.source_block_ids)
    linked_uuid_ids: list[uuid.UUID] = []
    for block_id in linked_block_ids:
        try:
            linked_uuid_ids.append(uuid.UUID(block_id))
        except ValueError:
            continue

    linked_blocks: list[OcrBlock] = []
    if linked_uuid_ids:
        linked_result = await db.execute(
            select(OcrBlock).where(
                OcrBlock.file_id == draft.file_id,
                OcrBlock.id.in_(linked_uuid_ids),
            )
        )
        linked_blocks = list(linked_result.scalars().all())
        source_page_numbers.update(block.page_no for block in linked_blocks)

    page_blocks: list[OcrBlock] = []
    if source_page_numbers:
        blocks_result = await db.execute(
            select(OcrBlock)
            .where(
                OcrBlock.file_id == draft.file_id,
                OcrBlock.page_no.in_(source_page_numbers),
            )
            .order_by(OcrBlock.page_no, OcrBlock.reading_order)
        )
        page_blocks = list(blocks_result.scalars().all())
    elif linked_blocks:
        page_blocks = linked_blocks

    pages_result = await db.execute(
        select(ParsedPage).where(
            ParsedPage.file_id == draft.file_id,
            ParsedPage.page_no.in_(source_page_numbers),
        )
    ) if source_page_numbers else None
    parsed_pages = {
        page.page_no: page
        for page in (pages_result.scalars().all() if pages_result is not None else [])
    }

    linked_id_set = {str(block_id) for block_id in linked_uuid_ids}
    blocks_by_page: dict[int, list[DraftSourceBlock]] = {}
    for block in page_blocks:
        blocks_by_page.setdefault(block.page_no, []).append(
            DraftSourceBlock(
                block_id=block.id,
                source_block_id=block.source_block_id,
                page_no=block.page_no,
                reading_order=block.reading_order,
                block_type=block.block_type.value,
                text=block.text,
                markdown_text=block.markdown_text,
                bbox=block.bbox,
                asset_url=public_mineru_asset_url(draft.file_id, block.asset_path),
                linked=str(block.id) in linked_id_set,
            )
        )

    source_pages_payload = [
        DraftSourcePage(
            page_no=page_no,
            bbox=page_bbox.get(page_no),
            page_image_url=public_mineru_asset_url(
                draft.file_id,
                parsed_pages.get(page_no).page_image_path if page_no in parsed_pages else None,
            ),
            blocks=blocks_by_page.get(page_no, []),
        )
        for page_no in sorted(source_page_numbers)
    ]

    return DraftSourceResponse(
        draft_id=draft.id,
        file_id=draft.file_id,
        filename=source_file.filename,
        source_pages=source_pages,
        source_bbox=draft.source_bbox,
        source_block_ids=linked_block_ids,
        pages=source_pages_payload,
    )


async def list_metadata_suggestion_responses(
    db: AsyncSession,
    draft_id: uuid.UUID,
) -> list[MetadataSuggestionResponse]:
    """查询某个草稿的元数据建议历史。

    参数:
        db: 异步数据库会话。
        draft_id: 草稿编号。

    返回:
        按创建时间倒序排列的知识点和难度建议列表。
    """

    result = await db.execute(
        select(QuestionMetadataSuggestion)
        .where(QuestionMetadataSuggestion.draft_id == draft_id)
        .order_by(QuestionMetadataSuggestion.created_at.desc())
    )
    return [
        MetadataSuggestionResponse(
            suggestion_id=item.id,
            draft_id=item.draft_id,
            question_id=item.question_id,
            source=item.source,
            model=item.model,
            prompt_version=item.prompt_version,
            primary_topic_id=item.primary_topic_id,
            knowledge_points=item.knowledge_points,
            difficulty=item.difficulty,
            difficulty_score=item.difficulty_score,
            difficulty_label=item.difficulty_label,
            difficulty_meta=item.difficulty_meta,
            difficulty_rubric_id=item.difficulty_rubric_id,
            confidence=item.confidence,
            evidence=item.evidence,
            raw_output=item.raw_output,
            error_message=item.error_message,
            status=item.status.value,
            created_at=item.created_at,
        )
        for item in result.scalars().all()
    ]


async def list_ingestion_issue_responses(
    db: AsyncSession,
    draft_id: uuid.UUID,
) -> list[IngestionIssueResponse]:
    """查询某个草稿在导入过程中发现的质量问题。

    参数:
        db: 异步数据库会话。
        draft_id: 草稿编号。

    返回:
        按创建时间倒序排列的问题列表。
    """

    result = await db.execute(
        select(QuestionIngestionIssue)
        .where(QuestionIngestionIssue.draft_id == draft_id)
        .order_by(QuestionIngestionIssue.created_at.desc())
    )
    return [
        IngestionIssueResponse(
            issue_id=item.id,
            file_id=item.file_id,
            draft_id=item.draft_id,
            stage=item.stage,
            issue_type=item.issue_type,
            severity=item.severity.value,
            message=item.message,
            details=item.details,
            status=item.status.value,
            created_at=item.created_at,
        )
        for item in result.scalars().all()
    ]
