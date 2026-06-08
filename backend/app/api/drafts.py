"""Draft CRUD, publish, split, merge endpoints."""

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_async_session
from app.models.question_draft import (
    ClassificationStatus,
    ContentStatus,
    MetadataStatus,
    QuestionDraft,
    ReviewStatus,
)
from app.models.question import Question
from app.models.question_lineage import QuestionLineage, LineageAction
from app.models.file import File
from app.models.question_metadata_suggestion import (
    MetadataSuggestionStatus,
    QuestionMetadataSuggestion,
)
from app.schemas.common import PaginatedResponse
from app.schemas.draft import (
    BatchPublishRequest,
    BatchPublishResponse,
    DraftClassifyResponse,
    DraftDetail,
    DraftPatchRequest,
    DraftPatchResponse,
    DraftSummary,
    MetadataStatusResponse,
    MetadataSuggestionResponse,
    PublishRequest,
    PublishResponse,
)
from app.utils.errors import BusinessError, ErrorCode
from app.database import SyncSessionLocal
from app.services.classification_service import (
    apply_classification_to_draft,
)

router = APIRouter(prefix="/question-drafts", tags=["drafts"])


def _metadata_status_from_classification(status: ClassificationStatus) -> MetadataStatus:
    return MetadataStatus(status.value)


def _validate_publishable(draft: QuestionDraft, *, subject: str, mode: str) -> None:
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


def _build_question_from_draft(
    draft: QuestionDraft,
    body: PublishRequest | BatchPublishRequest,
    source_file: File | None,
) -> Question:
    return Question(
        tenant_id=draft.tenant_id,
        subject=body.subject,
        stage=body.stage,
        grade=body.grade,
        question_type=draft.question_type,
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


@router.get("", response_model=PaginatedResponse[DraftSummary])
async def list_drafts(
    file_id: uuid.UUID = Query(...),
    review_status: Optional[str] = Query(None),
    min_confidence: Optional[float] = Query(None),
    need_llm_correction: Optional[bool] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_async_session),
):
    """List question drafts with filtering."""
    query = select(QuestionDraft).where(QuestionDraft.file_id == file_id)

    if review_status:
        query = query.where(QuestionDraft.review_status == review_status)
    if min_confidence is not None:
        query = query.where(QuestionDraft.confidence >= min_confidence)
    if need_llm_correction is not None:
        query = query.where(QuestionDraft.need_llm_correction == need_llm_correction)

    # Count total
    count_q = select(func.count()).select_from(query.subquery())
    total = (await db.execute(count_q)).scalar() or 0

    # Paginate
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
    """Get full draft detail."""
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


@router.patch("/{draft_id}", response_model=DraftPatchResponse)
async def patch_draft(
    draft_id: uuid.UUID,
    body: DraftPatchRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """Update draft fields with optimistic locking."""
    from datetime import datetime, timezone

    result = await db.execute(
        select(QuestionDraft).where(QuestionDraft.id == draft_id)
    )
    draft = result.scalar_one_or_none()
    if not draft:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")

    # Optimistic lock
    if draft.version != body.version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            f"Draft version conflict, current version is {draft.version}",
        )

    # Track which fields are being edited
    edited = list(draft.human_edited_fields or [])
    editable_fields = [
        "stem_text", "options_json", "answer_text",
        "solution_text", "question_type", "review_comment",
        "primary_topic_id", "knowledge_points", "difficulty",
        "difficulty_score", "difficulty_label", "difficulty_meta",
        "difficulty_rubric_id", "classification_status",
        "classification_confidence", "content_status", "metadata_status",
    ]
    for field_name in editable_fields:
        value = getattr(body, field_name, None)
        if value is not None:
            if field_name == "classification_status":
                value = ClassificationStatus(value)
                draft.metadata_status = _metadata_status_from_classification(value)
            elif field_name == "content_status":
                value = ContentStatus(value)
            elif field_name == "metadata_status":
                value = MetadataStatus(value)
                draft.classification_status = ClassificationStatus(value.value)
            setattr(draft, field_name, value)
            if field_name not in edited and field_name != "review_comment":
                edited.append(field_name)

    draft.human_edited_fields = edited
    draft.last_human_edited_at = datetime.now(timezone.utc)
    draft.version += 1

    # Auto-transition to corrected if was pending
    if draft.review_status == ReviewStatus.pending:
        draft.review_status = ReviewStatus.corrected
    if any(
        field in edited
        for field in ("stem_text", "options_json", "answer_text", "solution_text", "question_type")
    ) and draft.content_status == ContentStatus.pending:
        draft.content_status = ContentStatus.needs_review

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
    """Manually rerun topic and difficulty classification for one draft."""
    with SyncSessionLocal() as sync_session:
        draft = sync_session.get(QuestionDraft, draft_id)
        if not draft:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")
        apply_classification_to_draft(
            sync_session,
            draft,
            file_id=draft.file_id,
            task_id=None,
            force_llm=False,
        )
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


@router.get("/{draft_id}/metadata-suggestions", response_model=list[MetadataSuggestionResponse])
async def list_metadata_suggestions(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """List metadata suggestion history for one draft."""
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


@router.post("/{draft_id}/metadata/confirm", response_model=MetadataStatusResponse)
async def confirm_metadata(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """Confirm current topic/difficulty metadata for a draft."""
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
    """Skip metadata enrichment after human decision."""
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


@router.post("/{draft_id}/publish", response_model=PublishResponse, status_code=201)
async def publish_draft(
    draft_id: uuid.UUID,
    body: PublishRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """Publish a draft to formal questions (single transaction)."""

    result = await db.execute(
        select(QuestionDraft).where(QuestionDraft.id == draft_id)
    )
    draft = result.scalar_one_or_none()
    if not draft:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")

    _validate_publishable(draft, subject=body.subject, mode=body.mode)

    # Get source file for license_type
    file_result = await db.execute(select(File).where(File.id == draft.file_id))
    source_file = file_result.scalar_one_or_none()

    question = _build_question_from_draft(draft, body, source_file)
    db.add(question)
    await db.flush()

    # Update draft status
    draft.review_status = ReviewStatus.published
    draft.content_status = ContentStatus.published

    # Write lineage
    lineage = QuestionLineage(
        question_id=question.id,
        draft_id=draft.id,
        action=LineageAction.created,
        changes={"source": "publish", "draft_version": draft.version},
    )
    db.add(lineage)
    await db.flush()

    return PublishResponse(
        question_id=question.id,
        draft_id=draft.id,
        quality_status="published",
    )


@router.post("/batch-publish", response_model=BatchPublishResponse)
async def batch_publish(
    body: BatchPublishRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """Batch publish multiple drafts (HTTP 200, not 207)."""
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
                _validate_publishable(draft, subject=body.subject, mode=body.mode)
            except BusinessError as exc:
                failed.append({
                    "draft_id": str(draft_id),
                    "error_code": exc.code.value if hasattr(exc.code, "value") else str(exc.code),
                    "message": exc.message,
                })
                continue
            file_result = await db.execute(select(File).where(File.id == draft.file_id))
            source_file = file_result.scalar_one_or_none()

            question = _build_question_from_draft(draft, body, source_file)
            db.add(question)
            await db.flush()

            draft.review_status = ReviewStatus.published
            draft.content_status = ContentStatus.published

            lineage = QuestionLineage(
                question_id=question.id,
                draft_id=draft.id,
                action=LineageAction.created,
                changes={"source": "batch_publish"},
            )
            db.add(lineage)

            succeeded.append({
                "draft_id": str(draft_id),
                "question_id": str(question.id),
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


@router.delete("/{draft_id}", status_code=204)
async def delete_draft(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """Soft-delete a draft."""
    result = await db.execute(
        select(QuestionDraft).where(QuestionDraft.id == draft_id)
    )
    draft = result.scalar_one_or_none()
    if not draft:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")
    draft.review_status = ReviewStatus.deleted
