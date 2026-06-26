"""题目草稿人工编辑、批量内容状态和删除服务。"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.question_draft import (
    ClassificationStatus,
    ContentStatus,
    MetadataStatus,
    QuestionDraft,
    QuestionType,
    ReviewStatus,
)
from app.schemas.draft import (
    BatchDraftStatusRequest,
    BatchDraftStatusResponse,
    DraftPatchRequest,
    DraftPatchResponse,
)
from app.services.content_hash import question_content_hash, question_stem_hash
from app.services.ingestion_quality import apply_content_quality
from app.utils.errors import BusinessError, ErrorCode, coerce_enum


def metadata_status_from_classification(status: ClassificationStatus) -> MetadataStatus:
    """按分类状态推导草稿元数据状态。

    参数:
        status: 当前分类状态枚举。

    返回:
        与分类状态同名的元数据状态枚举。
    """

    return MetadataStatus(status.value)


async def patch_draft_fields(
    db: AsyncSession,
    *,
    draft_id: uuid.UUID,
    body: DraftPatchRequest,
) -> DraftPatchResponse:
    """用乐观锁更新草稿的人工修订字段。

    参数:
        db: 异步数据库会话。
        draft_id: 草稿编号。
        body: 带版本号的草稿修订请求。

    返回:
        更新后的草稿版本和审核状态。

    异常:
        BusinessError: 草稿不存在或版本号冲突。
    """

    result = await db.execute(select(QuestionDraft).where(QuestionDraft.id == draft_id))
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
                value = coerce_enum(QuestionType, value, "question_type")
            elif field_name == "classification_status":
                value = coerce_enum(ClassificationStatus, value, "classification_status")
                draft.metadata_status = metadata_status_from_classification(value)
            elif field_name == "content_status":
                value = coerce_enum(ContentStatus, value, "content_status")
            elif field_name == "metadata_status":
                value = coerce_enum(MetadataStatus, value, "metadata_status")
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


async def batch_mark_content_ready_status(
    db: AsyncSession,
    body: BatchDraftStatusRequest,
) -> BatchDraftStatusResponse:
    """批量把人工审核后的草稿内容标记为可入库。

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


async def delete_draft_record(db: AsyncSession, draft_id: uuid.UUID) -> None:
    """软删除一个题目草稿。

    参数:
        db: 异步数据库会话。
        draft_id: 草稿编号。

    异常:
        BusinessError: 草稿不存在。
    """

    result = await db.execute(select(QuestionDraft).where(QuestionDraft.id == draft_id))
    draft = result.scalar_one_or_none()
    if not draft:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")
    draft.review_status = ReviewStatus.deleted
