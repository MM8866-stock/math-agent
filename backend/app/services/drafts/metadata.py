"""题目草稿元数据确认、跳过和建议处理服务。"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.question_draft import (
    ClassificationStatus,
    MetadataStatus,
    QuestionDraft,
)
from app.models.question_metadata_suggestion import (
    MetadataSuggestionStatus,
    QuestionMetadataSuggestion,
)
from app.schemas.draft import (
    BatchDraftStatusRequest,
    BatchDraftStatusResponse,
    MetadataStatusResponse,
)
from app.utils.errors import BusinessError, ErrorCode


async def confirm_metadata_status(
    db: AsyncSession,
    draft_id: uuid.UUID,
) -> MetadataStatusResponse:
    """人工确认草稿当前知识点和难度元数据。

    参数:
        db: 异步数据库会话。
        draft_id: 草稿编号。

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


async def skip_metadata_status(
    db: AsyncSession,
    draft_id: uuid.UUID,
) -> MetadataStatusResponse:
    """人工跳过草稿元数据补全。

    参数:
        db: 异步数据库会话。
        draft_id: 草稿编号。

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


async def accept_metadata_suggestion_status(
    db: AsyncSession,
    *,
    draft_id: uuid.UUID,
    suggestion_id: uuid.UUID,
) -> MetadataStatusResponse:
    """接受一条元数据建议并写回草稿。

    参数:
        db: 异步数据库会话。
        draft_id: 草稿编号。
        suggestion_id: 被接受的建议编号。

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


async def reject_metadata_suggestion_status(
    db: AsyncSession,
    *,
    draft_id: uuid.UUID,
    suggestion_id: uuid.UUID,
) -> MetadataStatusResponse:
    """拒绝一条草稿元数据建议。

    参数:
        db: 异步数据库会话。
        draft_id: 草稿编号。
        suggestion_id: 被拒绝的建议编号。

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


async def batch_skip_metadata_status(
    db: AsyncSession,
    body: BatchDraftStatusRequest,
) -> BatchDraftStatusResponse:
    """批量跳过多个草稿的元数据确认。

    参数:
        db: 异步数据库会话。
        body: 批量状态请求，包含草稿编号列表。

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
