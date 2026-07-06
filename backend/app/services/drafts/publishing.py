"""题目草稿发布为正式题库题目的业务逻辑。"""

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.file import File, ParseStatus
from app.models.question import QualityStatus, Question
from app.models.question_draft import (
    ContentStatus,
    MetadataStatus,
    QuestionDraft,
    ReviewStatus,
)
from app.models.question_lineage import LineageAction, QuestionLineage
from app.models.question_metadata_suggestion import QuestionMetadataSuggestion
from app.models.zjw_question_draft_link import ZjwQuestionDraftLink
from app.models.zjw_source_question import ZjwSourceQuestion
from app.schemas.draft import (
    BatchPublishRequest,
    BatchPublishResponse,
    PublishToQuestionRequest,
    PublishRequest,
    PublishResponse,
)
from app.services.content_hash import question_content_hash, question_stem_hash
from app.utils.errors import BusinessError, ErrorCode

BATCH_PUBLISH_METADATA_CONFIDENCE_THRESHOLD = 0.7


def validate_publishable(draft: QuestionDraft, *, subject: str, mode: str) -> None:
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


def validate_batch_publishable(draft: QuestionDraft, *, subject: str, mode: str) -> None:
    """校验草稿是否允许参与批量发布。

    参数:
        draft: 待批量发布的题目草稿。
        subject: 发布目标学科。
        mode: 发布模式，normal 数学批量发布会额外检查分类置信度。

    异常:
        BusinessError: 草稿未达到单题发布或批量发布门槛。
    """

    validate_publishable(draft, subject=subject, mode=mode)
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


def publish_warnings(draft: QuestionDraft, *, subject: str, mode: str) -> list[str]:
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


async def raise_if_exact_duplicate_question(
    db: AsyncSession,
    draft: QuestionDraft,
    *,
    exclude_question_id: uuid.UUID | None = None,
) -> None:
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
    conditions = [
        Question.tenant_id == draft.tenant_id,
        Question.content_hash == content_hash,
        Question.quality_status == "published",
        Question.source_draft_id != draft.id,
    ]
    if exclude_question_id is not None:
        conditions.append(Question.id != exclude_question_id)
    duplicate = await db.scalar(select(Question.id).where(*conditions).limit(1))
    if duplicate:
        raise BusinessError(
            ErrorCode.DUPLICATE_PUBLISH,
            f"题干、选项、答案和题型完全一致的题目已存在：{duplicate}",
        )


def build_question_from_draft(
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


def draft_question_values(
    draft: QuestionDraft,
    *,
    subject: str,
    stage: str | None,
    grade: str | None,
    source_file: File | None,
) -> dict:
    """返回正式题可从草稿继承的字段值。"""

    return {
        "subject": subject,
        "stage": stage,
        "grade": grade,
        "question_type": draft.question_type,
        "stem_hash": draft.stem_hash or question_stem_hash(draft.stem_text),
        "content_hash": draft.content_hash or question_content_hash(
            stem_text=draft.stem_text,
            options_json=draft.options_json,
            answer_text=draft.answer_text,
            question_type=draft.question_type.value if draft.question_type else None,
        ),
        "stem_text": draft.stem_text,
        "options_json": draft.options_json,
        "answer_text": draft.answer_text,
        "solution_text": draft.solution_text,
        "source_file_id": draft.file_id,
        "source_draft_id": draft.id,
        "source_pages": draft.source_pages,
        "source_bbox": draft.source_bbox,
        "figures": draft.figures,
        "formulas": draft.formulas,
        "primary_topic_id": draft.primary_topic_id,
        "knowledge_points": draft.knowledge_points,
        "difficulty": draft.difficulty,
        "difficulty_score": draft.difficulty_score,
        "difficulty_label": draft.difficulty_label,
        "difficulty_meta": draft.difficulty_meta,
        "difficulty_rubric_id": draft.difficulty_rubric_id,
        "classification_status": draft.classification_status.value if draft.classification_status else None,
        "classification_confidence": draft.classification_confidence,
        "metadata_status": draft.metadata_status,
        "content_status": ContentStatus.published,
        "license_type": source_file.license_type if source_file else None,
    }


def diff_question_values(question: Question, values: dict) -> dict:
    """生成正式题字段变更摘要。"""

    changes = {}
    for field_name, new_val in values.items():
        old_val = getattr(question, field_name)
        if old_val != new_val:
            changes[field_name] = {"before": str(old_val), "after": str(new_val)}
    return changes


async def link_metadata_suggestions(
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


async def link_zjw_source_to_question(
    db: AsyncSession,
    *,
    draft_id: uuid.UUID,
    question_id: uuid.UUID,
) -> None:
    """把 ZJW 来源 link 关联到新发布的正式题。

    参数:
        db: 异步数据库会话。
        draft_id: 草稿编号。
        question_id: 新生成的正式题目编号。
    """

    result = await db.execute(
        select(ZjwQuestionDraftLink).where(
            ZjwQuestionDraftLink.draft_id == draft_id,
            ZjwQuestionDraftLink.status.in_(("active", "published")),
        )
    )
    for link in result.scalars().all():
        link.question_id = question_id
        link.status = "published"
        source_question = await db.get(ZjwSourceQuestion, link.source_question_id)
        if source_question is not None:
            source_question.current_question_id = question_id
            source_question.status = "published"


async def refresh_source_file_status(db: AsyncSession, file_id: uuid.UUID) -> None:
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


async def publish_draft_to_question(
    db: AsyncSession,
    *,
    draft_id: uuid.UUID,
    body: PublishRequest,
) -> PublishResponse:
    """把单个草稿发布为正式题目。

    参数:
        db: 异步数据库会话。
        draft_id: 草稿编号。
        body: 发布请求，包含学科、学段、年级和发布模式。

    返回:
        新正式题编号、草稿编号和发布风险提示。

    异常:
        BusinessError: 草稿不存在、不可发布或重复发布。
    """

    result = await db.execute(select(QuestionDraft).where(QuestionDraft.id == draft_id))
    draft = result.scalar_one_or_none()
    if not draft:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")

    validate_publishable(draft, subject=body.subject, mode=body.mode)
    await raise_if_exact_duplicate_question(db, draft)

    # 来源文件提供授权类型，正式题需要继承这部分来源信息。
    file_result = await db.execute(select(File).where(File.id == draft.file_id))
    source_file = file_result.scalar_one_or_none()

    question = build_question_from_draft(draft, body, source_file)
    db.add(question)
    try:
        await db.flush()
    except IntegrityError:
        # source_draft_id 上有局部唯一索引，可拦住并发发布或重复发布同一草稿。
        raise BusinessError(ErrorCode.DUPLICATE_PUBLISH, "Draft already published")
    await link_metadata_suggestions(db, draft_id=draft.id, question_id=question.id)
    await link_zjw_source_to_question(db, draft_id=draft.id, question_id=question.id)
    warnings = publish_warnings(draft, subject=body.subject, mode=body.mode)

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
    await refresh_source_file_status(db, draft.file_id)

    return PublishResponse(
        question_id=question.id,
        draft_id=draft.id,
        quality_status="published",
        warnings=warnings,
    )


async def publish_draft_to_existing_question(
    db: AsyncSession,
    *,
    draft_id: uuid.UUID,
    body: PublishToQuestionRequest,
) -> PublishResponse:
    """用一个已审核草稿更新既有正式题，并保留来源追溯。"""

    draft = await db.get(QuestionDraft, draft_id)
    if draft is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Draft not found")

    question = await db.get(Question, body.question_id)
    if question is None or question.quality_status == QualityStatus.deleted:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question not found")
    if question.tenant_id != draft.tenant_id:
        raise BusinessError(ErrorCode.ACCESS_DENIED, "Question belongs to another tenant")
    if question.version != body.version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            f"Question version conflict, current version is {question.version}",
        )

    validate_publishable(draft, subject=question.subject, mode=body.mode)
    await raise_if_exact_duplicate_question(db, draft, exclude_question_id=question.id)

    source_file = await db.get(File, draft.file_id)
    values = draft_question_values(
        draft,
        subject=question.subject,
        stage=question.stage,
        grade=question.grade,
        source_file=source_file,
    )
    changes = diff_question_values(question, values)
    for field_name, value in values.items():
        setattr(question, field_name, value)
    question.version += 1

    await link_metadata_suggestions(db, draft_id=draft.id, question_id=question.id)
    await link_zjw_source_to_question(db, draft_id=draft.id, question_id=question.id)
    warnings = publish_warnings(draft, subject=question.subject, mode=body.mode)

    draft.review_status = ReviewStatus.published
    draft.content_status = ContentStatus.published

    db.add(
        QuestionLineage(
            question_id=question.id,
            draft_id=draft.id,
            action=LineageAction.edited,
            changes={
                "source": "publish_to_existing_question",
                "draft_version": draft.version,
                "fields": changes,
            },
        )
    )
    await db.flush()
    await refresh_source_file_status(db, draft.file_id)

    return PublishResponse(
        question_id=question.id,
        draft_id=draft.id,
        quality_status="published",
        warnings=warnings,
    )


async def batch_publish_drafts(
    db: AsyncSession,
    body: BatchPublishRequest,
) -> BatchPublishResponse:
    """批量发布多个草稿并逐题返回成功/失败结果。

    参数:
        db: 异步数据库会话。
        body: 批量发布请求，包含草稿编号列表和发布上下文。

    返回:
        成功项、失败项和汇总数量；接口始终用普通成功响应承载逐题结果。
    """

    succeeded = []
    failed = []

    for draft_id in body.draft_ids:
        try:
            result = await db.execute(select(QuestionDraft).where(QuestionDraft.id == draft_id))
            draft = result.scalar_one_or_none()
            if not draft:
                failed.append({
                    "draft_id": str(draft_id),
                    "error_code": "RESOURCE_NOT_FOUND",
                    "message": "Draft not found",
                })
                continue
            try:
                validate_batch_publishable(draft, subject=body.subject, mode=body.mode)
                await raise_if_exact_duplicate_question(db, draft)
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

                question = build_question_from_draft(draft, body, source_file)
                db.add(question)
                await db.flush()
                await link_metadata_suggestions(db, draft_id=draft.id, question_id=question.id)
                await link_zjw_source_to_question(db, draft_id=draft.id, question_id=question.id)
                warnings = publish_warnings(draft, subject=body.subject, mode=body.mode)

                draft.review_status = ReviewStatus.published
                draft.content_status = ContentStatus.published

                lineage = QuestionLineage(
                    question_id=question.id,
                    draft_id=draft.id,
                    action=LineageAction.created,
                    changes={"source": "batch_publish"},
                )
                db.add(lineage)
                await refresh_source_file_status(db, draft.file_id)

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
