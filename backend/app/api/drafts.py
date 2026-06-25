"""题目草稿查询、人工修订、元数据确认和发布接口。"""

import asyncio
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_async_session
from app.models.question_draft import (
    ClassificationStatus,
    ContentStatus,
    MetadataStatus,
    QuestionDraft,
    QuestionType,
    ReviewStatus,
)
from app.models.question import Question
from app.models.question_lineage import QuestionLineage, LineageAction
from app.models.file import File, ParseStatus
from app.models.ocr_block import OcrBlock
from app.models.parsed_page import ParsedPage
from app.models.question_metadata_suggestion import (
    MetadataSuggestionStatus,
    QuestionMetadataSuggestion,
)
from app.models.question_ingestion_issue import QuestionIngestionIssue
from app.schemas.common import PaginatedResponse
from app.schemas.draft import (
    BatchDraftStatusRequest,
    BatchDraftStatusResponse,
    BatchPublishRequest,
    BatchPublishResponse,
    DraftClassifyResponse,
    DraftDetail,
    DraftPatchRequest,
    DraftPatchResponse,
    DraftSourceBlock,
    DraftSourcePage,
    DraftSourceResponse,
    DraftSummary,
    IngestionIssueResponse,
    MetadataStatusResponse,
    MetadataSuggestionResponse,
    PublishRequest,
    PublishResponse,
)
from app.utils.errors import BusinessError, ErrorCode, coerce_enum as _coerce_enum
from app.database import SyncSessionLocal
from app.services.classification_service import (
    ClassificationError,
    apply_classification_to_draft,
)
from app.services.content_hash import question_content_hash, question_stem_hash
from app.services.ingestion_quality import apply_content_quality

router = APIRouter(prefix="/question-drafts", tags=["drafts"])
BATCH_PUBLISH_METADATA_CONFIDENCE_THRESHOLD = 0.7


def _metadata_status_from_classification(status: ClassificationStatus) -> MetadataStatus:
    """按分类状态推导草稿元数据状态。

    参数:
    status: 当前分类状态枚举。

    返回:
    与分类状态同名的元数据状态枚举。
    """
    return MetadataStatus(status.value)


def _validate_publishable(draft: QuestionDraft, *, subject: str, mode: str) -> None:
    """校验单个草稿是否允许发布到正式题库。

    参数:
    draft: 待发布的题目草稿。
    subject: 发布目标学科，用于判断是否必须确认数学元数据。
    mode: 发布模式，strict 会执行更严格的内容和元数据门槛。

    异常:
    BusinessError: 草稿内容、题型、审核状态或元数据状态不满足发布条件。
    """
    # 单题发布的最低门槛：内容必须像一道题，且不能是已明确拒绝的草稿。
    # strict 模式用于高质量入库，普通/快速模式允许带 warning 发布。
    if not draft.stem_text or not draft.stem_text.strip():
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "stem_text is empty")
    if not draft.question_type or draft.question_type.value == "unknown":
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "question_type not determined")
    if draft.review_status not in (
        ReviewStatus.pending,
        ReviewStatus.corrected,
        ReviewStatus.rejected,
    ):
        raise BusinessError(
            ErrorCode.DRAFT_NOT_PUBLISHABLE,
            f"review_status is {draft.review_status.value}",
        )
    if draft.content_status == ContentStatus.rejected:
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "content_status is rejected")
    if mode == "strict":
        if draft.content_status != ContentStatus.ready:
            raise BusinessError(
                ErrorCode.DRAFT_NOT_PUBLISHABLE,
                f"strict mode requires content_status=ready, current is {draft.content_status.value}",
            )
        if subject == "math" and draft.metadata_status != MetadataStatus.confirmed:
            raise BusinessError(
                ErrorCode.DRAFT_NOT_PUBLISHABLE,
                f"strict mode requires metadata_status=confirmed, current is {draft.metadata_status.value}",
            )


def _validate_batch_publishable(draft: QuestionDraft, *, subject: str, mode: str) -> None:
    """校验草稿是否允许参与批量发布。

    参数:
    draft: 待批量发布的题目草稿。
    subject: 发布目标学科。
    mode: 发布模式，normal 数学批量发布会额外检查分类置信度。

    异常:
    BusinessError: 草稿未达到单题发布或批量发布门槛。
    """
    _validate_publishable(draft, subject=subject, mode=mode)
    if mode != "normal" or subject != "math":
        return
    # 批量发布比单题普通发布更保守：没有人工确认/跳过元数据时，
    # 只有分类置信度足够高的数学题才允许批量入库。
    if draft.metadata_status in (MetadataStatus.confirmed, MetadataStatus.skipped):
        return
    confidence = draft.classification_confidence or 0
    if confidence < BATCH_PUBLISH_METADATA_CONFIDENCE_THRESHOLD:
        raise BusinessError(
            ErrorCode.DRAFT_NOT_PUBLISHABLE,
            (
                "batch publish requires metadata_status=confirmed/skipped "
                f"or classification_confidence>={BATCH_PUBLISH_METADATA_CONFIDENCE_THRESHOLD:.1f}, "
                f"current metadata_status={draft.metadata_status.value}, "
                f"classification_confidence={confidence:.2f}"
            ),
        )


def _publish_warnings(draft: QuestionDraft, *, subject: str, mode: str) -> list[str]:
    """生成发布后需要前端提示的风险说明。

    参数:
    draft: 已通过发布硬校验的题目草稿。
    subject: 发布目标学科。
    mode: 发布模式，用于标记快速发布风险。

    返回:
    不阻断发布、但需要人工知晓的风险文本列表。
    """
    # warnings 不阻止入库，而是把“可发布但后续要复核”的风险带回前端。
    warnings: list[str] = []
    if draft.content_status == ContentStatus.needs_review:
        warnings.append("content_status=needs_review")
    if subject == "math" and draft.metadata_status not in (
        MetadataStatus.confirmed,
        MetadataStatus.skipped,
    ):
        warnings.append(f"metadata_status={draft.metadata_status.value}")
    if subject == "math" and draft.difficulty_score is None:
        warnings.append("difficulty_score is null")
    if draft.classification_error:
        warnings.append(f"classification_error: {draft.classification_error}")
    if mode == "quick":
        warnings.append("published in quick mode")
    return warnings


def _list_json_dicts(value: object) -> list[dict]:
    """从任意 JSON 值中提取字典列表。

    参数:
    value: 可能来自 JSON 字段的任意对象。

    返回:
    仅保留字典元素后的列表；非列表输入返回空列表。
    """
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _source_block_ids(value: object) -> list[str]:
    """从草稿溯源字段中提取 OCR 块编号。

    参数:
    value: 可能来自 source_block_ids 的 JSON 值。

    返回:
    转为字符串后的非空块编号列表。
    """
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if item]


def _public_mineru_asset_url(file_id: uuid.UUID, raw_path: str | None) -> str | None:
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


async def _raise_if_exact_duplicate_question(db: AsyncSession, draft: QuestionDraft) -> None:
    """发布前检查正式题库中是否已有完全相同题目。

    参数:
    db: 异步数据库会话。
    draft: 准备发布的题目草稿。

    异常:
    BusinessError: 同租户内已存在内容哈希完全一致的已发布题目。
    """
    # content_hash 覆盖题干、选项、答案和题型；完全重复必须硬拦截，避免正式题库污染。
    content_hash = draft.content_hash
    if not content_hash:
        return
    duplicate = await db.scalar(
        select(Question.id).where(
            Question.tenant_id == draft.tenant_id,
            Question.content_hash == content_hash,
            Question.quality_status == "published",
            Question.source_draft_id != draft.id,
        ).limit(1)
    )
    if duplicate:
        raise BusinessError(
            ErrorCode.DUPLICATE_PUBLISH,
            f"题干、选项、答案和题型完全一致的题目已存在：{duplicate}",
        )


def _build_question_from_draft(
    draft: QuestionDraft,
    body: PublishRequest | BatchPublishRequest,
    source_file: File | None,
) -> Question:
    """用草稿内容构造正式题目对象。

    参数:
    draft: 已通过发布校验的题目草稿。
    body: 单题或批量发布请求，提供学科、学段、年级和发布模式。
    source_file: 草稿来源文件，用于继承授权类型等来源信息。

    返回:
    尚未写入数据库的正式题目 ORM 对象。
    """
    return Question(
        tenant_id=draft.tenant_id,
        subject=body.subject,
        stage=body.stage,
        grade=body.grade,
        question_type=draft.question_type,
        stem_hash=draft.stem_hash or question_stem_hash(draft.stem_text),
        content_hash=draft.content_hash or question_content_hash(
            stem_text=draft.stem_text,
            options_json=draft.options_json,
            answer_text=draft.answer_text,
            question_type=draft.question_type.value if draft.question_type else None,
        ),
        stem_text=draft.stem_text,
        options_json=draft.options_json,
        answer_text=draft.answer_text,
        solution_text=draft.solution_text,
        source_file_id=draft.file_id,
        source_draft_id=draft.id,
        source_pages=draft.source_pages,
        source_bbox=draft.source_bbox,
        figures=draft.figures,
        formulas=draft.formulas,
        primary_topic_id=draft.primary_topic_id,
        knowledge_points=draft.knowledge_points,
        difficulty=draft.difficulty,
        difficulty_score=draft.difficulty_score,
        difficulty_label=draft.difficulty_label,
        difficulty_meta=draft.difficulty_meta,
        difficulty_rubric_id=draft.difficulty_rubric_id,
        classification_status=draft.classification_status.value if draft.classification_status else None,
        classification_confidence=draft.classification_confidence,
        metadata_status=draft.metadata_status,
        content_status=ContentStatus.published,
        license_type=source_file.license_type if source_file else None,
    )


async def _link_metadata_suggestions(
    db: AsyncSession,
    *,
    draft_id: uuid.UUID,
    question_id: uuid.UUID,
) -> None:
    """把草稿的元数据建议关联到新发布的正式题。

    参数:
    db: 异步数据库会话。
    draft_id: 草稿编号。
    question_id: 新生成的正式题目编号。
    """
    result = await db.execute(
        select(QuestionMetadataSuggestion).where(
            QuestionMetadataSuggestion.draft_id == draft_id,
        )
    )
    for suggestion in result.scalars().all():
        suggestion.question_id = question_id


async def _refresh_source_file_status(db: AsyncSession, file_id: uuid.UUID) -> None:
    """当文件下所有草稿已发布时刷新来源文件状态。

    参数:
    db: 异步数据库会话。
    file_id: 来源文件编号。
    """
    result = await db.execute(
        select(QuestionDraft.id).where(
            QuestionDraft.file_id == file_id,
            QuestionDraft.content_status != ContentStatus.published,
        )
    )
    if result.first() is not None:
        return

    file_result = await db.execute(select(File).where(File.id == file_id))
    source_file = file_result.scalar_one_or_none()
    if source_file and source_file.parse_status not in (ParseStatus.published, ParseStatus.archived):
        source_file.parse_status = ParseStatus.published


@router.get("", response_model=PaginatedResponse[DraftSummary])
async def list_drafts(
    file_id: uuid.UUID = Query(...),
    review_status: Optional[str] = Query(None),
    min_confidence: Optional[float] = Query(None),
    need_llm_correction: Optional[bool] = Query(None),
    content_status: Optional[str] = Query(None),
    metadata_status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_async_session),
):
    """按文件和审核条件分页查询题目草稿。

    参数:
    file_id: 来源文件编号。
    review_status: 可选的人工审核状态筛选。
    min_confidence: 可选的最低切题置信度。
    need_llm_correction: 是否只看需要大模型纠错的草稿。
    content_status: 可选的内容质检状态筛选。
    metadata_status: 可选的元数据确认状态筛选。
    page: 页码，从 1 开始。
    page_size: 每页数量。
    db: 异步数据库会话。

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


@router.get("/{draft_id}", response_model=DraftDetail)
async def get_draft(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """查询单个草稿的完整详情。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话。

    返回:
    供审核页展示和编辑的草稿详情。

    异常:
    BusinessError: 草稿不存在。
    """
    result = await db.execute(
        select(QuestionDraft).where(QuestionDraft.id == draft_id)
    )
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


@router.get("/{draft_id}/source", response_model=DraftSourceResponse)
async def get_draft_source(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """查询草稿对应的原文件、页面和 OCR 块溯源信息。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话。

    返回:
    审核页用于定位原文的文件、页面、图片和 OCR 块数据。

    异常:
    BusinessError: 草稿或来源文件不存在。
    """
    result = await db.execute(
        select(QuestionDraft).where(QuestionDraft.id == draft_id)
    )
    draft = result.scalar_one_or_none()
    if not draft:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")

    source_file = await db.get(File, draft.file_id)
    if not source_file:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Source file not found")

    source_pages = _list_json_dicts(draft.source_pages)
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

    linked_block_ids = _source_block_ids(draft.source_block_ids)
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
                asset_url=_public_mineru_asset_url(draft.file_id, block.asset_path),
                linked=str(block.id) in linked_id_set,
            )
        )

    source_pages_payload = [
        DraftSourcePage(
            page_no=page_no,
            bbox=page_bbox.get(page_no),
            page_image_url=_public_mineru_asset_url(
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


@router.patch("/{draft_id}", response_model=DraftPatchResponse)
async def patch_draft(
    draft_id: uuid.UUID,
    body: DraftPatchRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """用乐观锁更新草稿的人工修订字段。

    参数:
    draft_id: 草稿编号。
    body: 带版本号的草稿修订请求。
    db: 异步数据库会话。

    返回:
    更新后的草稿版本和审核状态。

    异常:
    BusinessError: 草稿不存在或版本号冲突。
    """
    from datetime import datetime, timezone

    result = await db.execute(
        select(QuestionDraft).where(QuestionDraft.id == draft_id)
    )
    draft = result.scalar_one_or_none()
    if not draft:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")

    # 乐观锁保护人工审核页，避免两个浏览器窗口互相覆盖修改。
    if draft.version != body.version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            f"Draft version conflict, current version is {draft.version}",
        )

    # 记录本次实际改动字段，后续 LLM 纠错不能再覆盖人工已改字段。
    edited = list(draft.human_edited_fields or [])
    current_edited_fields: list[str] = []
    editable_fields = [
        "stem_text", "options_json", "answer_text",
        "solution_text", "question_type", "review_comment",
        "primary_topic_id", "knowledge_points", "difficulty",
        "difficulty_score", "difficulty_label", "difficulty_meta",
        "difficulty_rubric_id", "classification_status",
        "classification_confidence", "content_status", "metadata_status",
    ]
    # 允许显式清空的内容字段；流程状态和题干仍保持不可清空。
    clearable_fields = {
        "options_json", "answer_text", "solution_text", "review_comment",
        "primary_topic_id", "knowledge_points", "difficulty",
        "difficulty_score", "difficulty_label", "difficulty_meta",
        "difficulty_rubric_id", "classification_confidence",
    }
    for field_name in editable_fields:
        # 只处理请求中显式出现的字段；未传字段保持原值，配合 version 做乐观锁。
        if field_name not in body.model_fields_set:
            continue
        value = getattr(body, field_name)
        if value is None and field_name not in clearable_fields:
            continue
        if value is not None:
            if field_name == "question_type":
                value = _coerce_enum(QuestionType, value, "question_type")
            elif field_name == "classification_status":
                value = _coerce_enum(ClassificationStatus, value, "classification_status")
                draft.metadata_status = _metadata_status_from_classification(value)
            elif field_name == "content_status":
                value = _coerce_enum(ContentStatus, value, "content_status")
            elif field_name == "metadata_status":
                value = _coerce_enum(MetadataStatus, value, "metadata_status")
                draft.classification_status = ClassificationStatus(value.value)
        setattr(draft, field_name, value)
        current_edited_fields.append(field_name)
        if field_name not in edited and field_name != "review_comment":
            edited.append(field_name)

    draft.human_edited_fields = edited
    draft.last_human_edited_at = datetime.now(timezone.utc)
    draft.version += 1

    # 草稿一旦被人工修改，就从待处理自动进入已修订状态。
    if draft.review_status == ReviewStatus.pending:
        draft.review_status = ReviewStatus.corrected
    content_was_edited = any(
        field in current_edited_fields
        for field in ("stem_text", "options_json", "answer_text", "solution_text", "question_type")
    )
    if content_was_edited and draft.content_status not in (
        ContentStatus.rejected,
        ContentStatus.published,
    ):
        # 内容被人工改动后，所有后续去重/发布判断都要基于新 hash 和新质检结果。
        draft.stem_hash = question_stem_hash(draft.stem_text)
        draft.content_hash = question_content_hash(
            stem_text=draft.stem_text,
            options_json=draft.options_json,
            answer_text=draft.answer_text,
            question_type=draft.question_type.value if draft.question_type else None,
        )
        apply_content_quality(draft)

    await db.flush()
    await db.refresh(draft)

    return DraftPatchResponse(
        draft_id=draft.id,
        version=draft.version,
        review_status=draft.review_status.value,
        updated_at=draft.updated_at,
    )


@router.post("/{draft_id}/classify", response_model=DraftClassifyResponse)
async def classify_draft(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """手动重跑单个草稿的知识点和难度分类。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话，仅用于依赖注入保持接口一致。

    返回:
    最新分类状态、知识点、难度和错误信息。
    """

    def _classify_sync() -> DraftClassifyResponse:
        """在线程中执行同步分类服务。

        返回:
        分类后的草稿元数据响应。

        异常:
        BusinessError: 草稿不存在或分类服务失败。
        """
        # 同步数据库会话和同步 LLM 客户端带重试退避，必须放到线程里，避免阻塞异步接口事件循环。
        with SyncSessionLocal() as sync_session:
            draft = sync_session.get(QuestionDraft, draft_id)
            if not draft:
                raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")
            try:
                apply_classification_to_draft(
                    sync_session,
                    draft,
                    file_id=draft.file_id,
                    task_id=None,
                    force_llm=False,
                )
            except ClassificationError as exc:
                sync_session.commit()
                raise BusinessError(
                    ErrorCode.LLM_SERVICE_UNAVAILABLE,
                    f"LLM classification failed: {str(exc) or type(exc).__name__}",
                ) from exc
            sync_session.commit()
            return DraftClassifyResponse(
                draft_id=draft.id,
                classification_status=draft.classification_status.value,
                metadata_status=draft.metadata_status.value,
                primary_topic_id=draft.primary_topic_id,
                knowledge_points=draft.knowledge_points,
                difficulty=draft.difficulty,
                difficulty_score=draft.difficulty_score,
                difficulty_label=draft.difficulty_label,
                difficulty_meta=draft.difficulty_meta,
                classification_error=draft.classification_error,
            )

    return await asyncio.to_thread(_classify_sync)


@router.get("/{draft_id}/metadata-suggestions", response_model=list[MetadataSuggestionResponse])
async def list_metadata_suggestions(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """查询某个草稿的元数据建议历史。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话。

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


@router.get("/{draft_id}/ingestion-issues", response_model=list[IngestionIssueResponse])
async def list_ingestion_issues(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """查询某个草稿在导入过程中发现的质量问题。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话。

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


@router.post("/{draft_id}/metadata/confirm", response_model=MetadataStatusResponse)
async def confirm_metadata(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """人工确认草稿当前知识点和难度元数据。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话。

    返回:
    更新后的元数据状态和版本号。

    异常:
    BusinessError: 草稿不存在。
    """
    result = await db.execute(select(QuestionDraft).where(QuestionDraft.id == draft_id))
    draft = result.scalar_one_or_none()
    if not draft:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")

    active_result = await db.execute(
        select(QuestionMetadataSuggestion)
        .where(
            QuestionMetadataSuggestion.draft_id == draft.id,
            QuestionMetadataSuggestion.status == MetadataSuggestionStatus.active,
        )
        .order_by(QuestionMetadataSuggestion.created_at.desc())
        .limit(1)
    )
    active = active_result.scalar_one_or_none()
    if active:
        active.status = MetadataSuggestionStatus.accepted
    draft.metadata_status = MetadataStatus.confirmed
    draft.classification_status = ClassificationStatus.confirmed
    draft.classification_error = None
    draft.version += 1
    await db.flush()
    await db.refresh(draft)
    return MetadataStatusResponse(
        draft_id=draft.id,
        metadata_status=draft.metadata_status.value,
        classification_status=draft.classification_status.value,
        version=draft.version,
    )


@router.post("/{draft_id}/metadata/skip", response_model=MetadataStatusResponse)
async def skip_metadata(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """人工跳过草稿元数据补全。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话。

    返回:
    更新后的元数据状态和版本号。

    异常:
    BusinessError: 草稿不存在。
    """
    result = await db.execute(select(QuestionDraft).where(QuestionDraft.id == draft_id))
    draft = result.scalar_one_or_none()
    if not draft:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")

    active_result = await db.execute(
        select(QuestionMetadataSuggestion).where(
            QuestionMetadataSuggestion.draft_id == draft.id,
            QuestionMetadataSuggestion.status == MetadataSuggestionStatus.active,
        )
    )
    for suggestion in active_result.scalars().all():
        suggestion.status = MetadataSuggestionStatus.rejected
    draft.metadata_status = MetadataStatus.skipped
    draft.classification_status = ClassificationStatus.skipped
    draft.classification_error = None
    draft.version += 1
    await db.flush()
    await db.refresh(draft)
    return MetadataStatusResponse(
        draft_id=draft.id,
        metadata_status=draft.metadata_status.value,
        classification_status=draft.classification_status.value,
        version=draft.version,
    )


@router.post(
    "/{draft_id}/metadata-suggestions/{suggestion_id}/accept",
    response_model=MetadataStatusResponse,
)
async def accept_metadata_suggestion(
    draft_id: uuid.UUID,
    suggestion_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """接受一条元数据建议并写回草稿。

    参数:
    draft_id: 草稿编号。
    suggestion_id: 被接受的建议编号。
    db: 异步数据库会话。

    返回:
    更新后的元数据状态和版本号。

    异常:
    BusinessError: 草稿或建议不存在。
    """
    result = await db.execute(select(QuestionDraft).where(QuestionDraft.id == draft_id))
    draft = result.scalar_one_or_none()
    if not draft:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")

    suggestion_result = await db.execute(
        select(QuestionMetadataSuggestion).where(
            QuestionMetadataSuggestion.id == suggestion_id,
            QuestionMetadataSuggestion.draft_id == draft_id,
        )
    )
    suggestion = suggestion_result.scalar_one_or_none()
    if not suggestion:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Metadata suggestion not found")

    active_result = await db.execute(
        select(QuestionMetadataSuggestion).where(
            QuestionMetadataSuggestion.draft_id == draft_id,
            QuestionMetadataSuggestion.status == MetadataSuggestionStatus.active,
            QuestionMetadataSuggestion.id != suggestion_id,
        )
    )
    for active in active_result.scalars().all():
        # 同一草稿只保留一个被接受的建议，其余 active 建议全部失效，避免审核页状态歧义。
        active.status = MetadataSuggestionStatus.superseded

    draft.primary_topic_id = suggestion.primary_topic_id
    draft.knowledge_points = suggestion.knowledge_points
    draft.difficulty = suggestion.difficulty
    draft.difficulty_score = suggestion.difficulty_score
    draft.difficulty_label = suggestion.difficulty_label
    draft.difficulty_meta = suggestion.difficulty_meta
    draft.difficulty_rubric_id = suggestion.difficulty_rubric_id
    draft.classification_confidence = suggestion.confidence
    draft.metadata_status = MetadataStatus.confirmed
    draft.classification_status = ClassificationStatus.confirmed
    draft.classification_error = None
    draft.version += 1
    suggestion.status = MetadataSuggestionStatus.accepted

    await db.flush()
    await db.refresh(draft)
    return MetadataStatusResponse(
        draft_id=draft.id,
        metadata_status=draft.metadata_status.value,
        classification_status=draft.classification_status.value,
        version=draft.version,
    )


@router.post(
    "/{draft_id}/metadata-suggestions/{suggestion_id}/reject",
    response_model=MetadataStatusResponse,
)
async def reject_metadata_suggestion(
    draft_id: uuid.UUID,
    suggestion_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """拒绝一条草稿元数据建议。

    参数:
    draft_id: 草稿编号。
    suggestion_id: 被拒绝的建议编号。
    db: 异步数据库会话。

    返回:
    更新后的元数据状态和版本号。

    异常:
    BusinessError: 草稿或建议不存在。
    """
    result = await db.execute(select(QuestionDraft).where(QuestionDraft.id == draft_id))
    draft = result.scalar_one_or_none()
    if not draft:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")

    suggestion_result = await db.execute(
        select(QuestionMetadataSuggestion).where(
            QuestionMetadataSuggestion.id == suggestion_id,
            QuestionMetadataSuggestion.draft_id == draft_id,
        )
    )
    suggestion = suggestion_result.scalar_one_or_none()
    if not suggestion:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Metadata suggestion not found")

    was_active = suggestion.status == MetadataSuggestionStatus.active
    suggestion.status = MetadataSuggestionStatus.rejected
    if was_active and draft.metadata_status == MetadataStatus.suggested:
        draft.metadata_status = MetadataStatus.pending
        draft.classification_status = ClassificationStatus.pending
    draft.version += 1
    await db.flush()
    await db.refresh(draft)
    return MetadataStatusResponse(
        draft_id=draft.id,
        metadata_status=draft.metadata_status.value,
        classification_status=draft.classification_status.value,
        version=draft.version,
    )


@router.post("/{draft_id}/publish", response_model=PublishResponse, status_code=201)
async def publish_draft(
    draft_id: uuid.UUID,
    body: PublishRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """把单个草稿发布为正式题目。

    参数:
    draft_id: 草稿编号。
    body: 发布请求，包含学科、学段、年级和发布模式。
    db: 异步数据库会话。

    返回:
    新正式题编号、草稿编号和发布风险提示。

    异常:
    BusinessError: 草稿不存在、不可发布或重复发布。
    """

    result = await db.execute(
        select(QuestionDraft).where(QuestionDraft.id == draft_id)
    )
    draft = result.scalar_one_or_none()
    if not draft:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")

    _validate_publishable(draft, subject=body.subject, mode=body.mode)
    await _raise_if_exact_duplicate_question(db, draft)

    # 来源文件提供授权类型，正式题需要继承这部分来源信息。
    file_result = await db.execute(select(File).where(File.id == draft.file_id))
    source_file = file_result.scalar_one_or_none()

    question = _build_question_from_draft(draft, body, source_file)
    db.add(question)
    try:
        await db.flush()
    except IntegrityError:
        # source_draft_id 上有局部唯一索引，可拦住并发发布或重复发布同一草稿。
        raise BusinessError(ErrorCode.DUPLICATE_PUBLISH, "Draft already published")
    await _link_metadata_suggestions(db, draft_id=draft.id, question_id=question.id)
    warnings = _publish_warnings(draft, subject=body.subject, mode=body.mode)

    # 发布是草稿的终态：正式题继承内容，草稿只保留审核/溯源用途。
    draft.review_status = ReviewStatus.published
    draft.content_status = ContentStatus.published

    # 写入血缘记录，后续可以追溯正式题来自哪个草稿版本。
    lineage = QuestionLineage(
        question_id=question.id,
        draft_id=draft.id,
        action=LineageAction.created,
        changes={"source": "publish", "draft_version": draft.version},
    )
    db.add(lineage)
    await db.flush()
    await _refresh_source_file_status(db, draft.file_id)

    return PublishResponse(
        question_id=question.id,
        draft_id=draft.id,
        quality_status="published",
        warnings=warnings,
    )


@router.post("/batch-publish", response_model=BatchPublishResponse)
async def batch_publish(
    body: BatchPublishRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """批量发布多个草稿并逐题返回成功/失败结果。

    参数:
    body: 批量发布请求，包含草稿编号列表和发布上下文。
    db: 异步数据库会话。

    返回:
    成功项、失败项和汇总数量；接口始终用普通成功响应承载逐题结果。
    """
    succeeded = []
    failed = []

    for draft_id in body.draft_ids:
        try:
            result = await db.execute(
                select(QuestionDraft).where(QuestionDraft.id == draft_id)
            )
            draft = result.scalar_one_or_none()
            if not draft:
                failed.append({
                    "draft_id": str(draft_id),
                    "error_code": "RESOURCE_NOT_FOUND",
                    "message": "Draft not found",
                })
                continue
            try:
                _validate_batch_publishable(draft, subject=body.subject, mode=body.mode)
                await _raise_if_exact_duplicate_question(db, draft)
            except BusinessError as exc:
                failed.append({
                    "draft_id": str(draft_id),
                    "error_code": exc.code.value if hasattr(exc.code, "value") else str(exc.code),
                    "message": exc.message,
                })
                continue
            # 批量发布按题隔离事务：某一题重复或脏数据失败，不影响其他题入库。
            async with db.begin_nested():
                file_result = await db.execute(select(File).where(File.id == draft.file_id))
                source_file = file_result.scalar_one_or_none()

                question = _build_question_from_draft(draft, body, source_file)
                db.add(question)
                await db.flush()
                await _link_metadata_suggestions(db, draft_id=draft.id, question_id=question.id)
                warnings = _publish_warnings(draft, subject=body.subject, mode=body.mode)

                draft.review_status = ReviewStatus.published
                draft.content_status = ContentStatus.published

                lineage = QuestionLineage(
                    question_id=question.id,
                    draft_id=draft.id,
                    action=LineageAction.created,
                    changes={"source": "batch_publish"},
                )
                db.add(lineage)
                await _refresh_source_file_status(db, draft.file_id)

            succeeded.append({
                "draft_id": str(draft_id),
                "question_id": str(question.id),
                "warnings": warnings,
            })

        except IntegrityError:
            failed.append({
                "draft_id": str(draft_id),
                "error_code": ErrorCode.DUPLICATE_PUBLISH.value,
                "message": "Draft already published",
            })
        except Exception as exc:
            failed.append({
                "draft_id": str(draft_id),
                "error_code": "INTERNAL_ERROR",
                "message": str(exc),
            })

    return BatchPublishResponse(
        data={"succeeded": succeeded, "failed": failed},
        summary={
            "total": len(body.draft_ids),
            "success_count": len(succeeded),
            "failed_count": len(failed),
        },
    )


@router.post("/batch-metadata/skip", response_model=BatchDraftStatusResponse)
async def batch_skip_metadata(
    body: BatchDraftStatusRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """批量跳过多个草稿的元数据确认。

    参数:
    body: 批量状态请求，包含草稿编号列表。
    db: 异步数据库会话。

    返回:
    每个草稿的处理结果和汇总数量。
    """
    succeeded = []
    failed = []
    for draft_id in body.draft_ids:
        result = await db.execute(select(QuestionDraft).where(QuestionDraft.id == draft_id))
        draft = result.scalar_one_or_none()
        if not draft:
            failed.append({"draft_id": str(draft_id), "message": "Draft not found"})
            continue
        active_result = await db.execute(
            select(QuestionMetadataSuggestion).where(
                QuestionMetadataSuggestion.draft_id == draft.id,
                QuestionMetadataSuggestion.status == MetadataSuggestionStatus.active,
            )
        )
        for suggestion in active_result.scalars().all():
            suggestion.status = MetadataSuggestionStatus.rejected
        draft.metadata_status = MetadataStatus.skipped
        draft.classification_status = ClassificationStatus.skipped
        draft.classification_error = None
        draft.version += 1
        succeeded.append({"draft_id": str(draft_id)})

    return BatchDraftStatusResponse(
        data={"succeeded": succeeded, "failed": failed},
        summary={
            "total": len(body.draft_ids),
            "success_count": len(succeeded),
            "failed_count": len(failed),
        },
    )


@router.post("/batch-content/ready", response_model=BatchDraftStatusResponse)
async def batch_mark_content_ready(
    body: BatchDraftStatusRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """批量把人工审核后的草稿内容标记为可入库。

    参数:
    body: 批量状态请求，包含草稿编号列表。
    db: 异步数据库会话。

    返回:
    每个草稿的处理结果和汇总数量。
    """
    succeeded = []
    failed = []
    for draft_id in body.draft_ids:
        result = await db.execute(select(QuestionDraft).where(QuestionDraft.id == draft_id))
        draft = result.scalar_one_or_none()
        if not draft:
            failed.append({"draft_id": str(draft_id), "message": "Draft not found"})
            continue
        if draft.content_status in (ContentStatus.published, ContentStatus.rejected):
            failed.append(
                {
                    "draft_id": str(draft_id),
                    "message": f"content_status is {draft.content_status.value}",
                }
            )
            continue
        draft.content_status = ContentStatus.ready
        draft.version += 1
        succeeded.append({"draft_id": str(draft_id)})

    return BatchDraftStatusResponse(
        data={"succeeded": succeeded, "failed": failed},
        summary={
            "total": len(body.draft_ids),
            "success_count": len(succeeded),
            "failed_count": len(failed),
        },
    )


@router.delete("/{draft_id}", status_code=204)
async def delete_draft(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """软删除一个题目草稿。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话。

    异常:
    BusinessError: 草稿不存在。
    """
    result = await db.execute(
        select(QuestionDraft).where(QuestionDraft.id == draft_id)
    )
    draft = result.scalar_one_or_none()
    if not draft:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")
    draft.review_status = ReviewStatus.deleted
