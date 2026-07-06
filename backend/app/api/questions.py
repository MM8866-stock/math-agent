"""正式题库搜索、详情、编辑和软删除接口。"""

import uuid
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, or_, select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_identity
from app.database import get_async_session
from app.models.file import File, LicenseType
from app.models.question import Question, QualityStatus
from app.models.question_draft import (
    ClassificationStatus,
    ContentStatus,
    MetadataStatus,
    QuestionType,
)
from app.models.question_lineage import QuestionLineage, LineageAction
from app.models.zjw_question_draft_link import ZjwQuestionDraftLink
from app.models.zjw_source_paper import ZjwSourcePaper
from app.models.zjw_source_question import ZjwSourceQuestion
from app.models.zjw_split_run import ZjwSplitRun
from app.schemas.common import PaginatedResponse
from app.schemas.question import (
    QuestionDetail,
    QuestionPatchRequest,
    QuestionPatchResponse,
    QuestionSummary,
    QuestionZjwSourceHistoryItem,
    QuestionZjwSourceHistoryPaper,
    QuestionZjwSourceHistoryResponse,
)
from app.utils.errors import BusinessError, ErrorCode, coerce_enum as _coerce_enum

router = APIRouter(prefix="/questions", tags=["questions"])


@router.get("/search", response_model=PaginatedResponse[QuestionSummary])
async def search_questions(
    q: Optional[str] = Query(None, description="Search keyword"),
    subject: Optional[str] = Query(None),
    stage: Optional[str] = Query(None),
    grade: Optional[str] = Query(None),
    question_type: Optional[str] = Query(None),
    topic_id: Optional[uuid.UUID] = Query(None),
    difficulty: Optional[int] = Query(None),
    min_difficulty_score: Optional[int] = Query(None),
    max_difficulty_score: Optional[int] = Query(None),
    metadata_status: Optional[str] = Query(None),
    content_status: Optional[str] = Query(None),
    has_answer: Optional[bool] = Query(None),
    source_year: Optional[int] = Query(None),
    source_region: Optional[str] = Query(None),
    license_type: Optional[str] = Query(None),
    created_after: Optional[datetime] = Query(None),
    created_before: Optional[datetime] = Query(None),
    sort: str = Query("newest"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_async_session),
):
    """按关键词和元数据筛选正式题库。

    参数:
    q: 题干或答案关键词。
    subject: 学科筛选。
    stage: 学段筛选。
    grade: 年级筛选。
    question_type: 题型筛选。
    topic_id: 主知识点编号筛选。
    difficulty: 难度等级筛选。
    min_difficulty_score: 最低难度分筛选。
    max_difficulty_score: 最高难度分筛选。
    metadata_status: 元数据状态筛选。
    content_status: 内容状态筛选。
    has_answer: 是否有答案筛选。
    source_year: 来源年份筛选。
    source_region: 来源地区筛选。
    license_type: 授权类型筛选。
    created_after: 创建时间下界。
    created_before: 创建时间上界。
    sort: 排序方式。
    page: 页码，从 1 开始。
    page_size: 每页数量。
    db: 异步数据库会话。

    返回:
    带分页信息的正式题摘要列表。
    """
    # 正式题库只隐藏软删除题；其他内容/元数据状态都保留给筛选，让审核风险可追踪。
    query = select(Question).where(Question.quality_status != QualityStatus.deleted)

    if q:
        # PostgreSQL tsvector 用于正文检索，ilike 作为中文/符号场景的兜底模糊匹配。
        ts_query = func.plainto_tsquery("simple", q)
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like_query = f"%{escaped}%"
        query = query.where(
            or_(
                Question.stem_tsv.op("@@")(ts_query),
                Question.stem_text.ilike(like_query, escape="\\"),
                Question.answer_text.ilike(like_query, escape="\\"),
            )
        )

    # 各筛选项只在前端传入时生效，方便同一接口支撑题库检索和审核过滤。
    if subject:
        query = query.where(Question.subject == subject)
    if stage:
        query = query.where(Question.stage == stage)
    if grade:
        query = query.where(Question.grade == grade)
    if question_type:
        query = query.where(Question.question_type == question_type)
    if topic_id:
        query = query.where(Question.primary_topic_id == topic_id)
    if difficulty:
        query = query.where(Question.difficulty == difficulty)
    if min_difficulty_score is not None:
        query = query.where(Question.difficulty_score >= min_difficulty_score)
    if max_difficulty_score is not None:
        query = query.where(Question.difficulty_score <= max_difficulty_score)
    if metadata_status:
        if metadata_status == MetadataStatus.pending.value:
            query = query.where(
                or_(
                    Question.metadata_status == MetadataStatus.pending,
                    Question.metadata_status.is_(None),
                )
            )
        else:
            query = query.where(Question.metadata_status == metadata_status)
    if content_status:
        if content_status == ContentStatus.pending.value:
            query = query.where(
                or_(
                    Question.content_status == ContentStatus.pending,
                    Question.content_status.is_(None),
                )
            )
        else:
            query = query.where(Question.content_status == content_status)
    if has_answer is True:
        query = query.where(Question.answer_text.isnot(None), Question.answer_text != "")
    elif has_answer is False:
        query = query.where(or_(Question.answer_text.is_(None), Question.answer_text == ""))
    if source_year is not None or source_region:
        # 来源年份/地区存放在文件表，需要按需 join，避免普通搜索额外放大查询。
        query = query.join(File, Question.source_file_id == File.id)
    if source_year is not None:
        query = query.where(File.source_year == source_year)
    if source_region:
        query = query.where(File.source_region == source_region)
    if license_type:
        try:
            license_enum = LicenseType(license_type)
        except ValueError:
            query = query.where(False)
        else:
            query = query.where(Question.license_type == license_enum)
    if created_after:
        query = query.where(Question.created_at >= created_after)
    if created_before:
        query = query.where(Question.created_at <= created_before)

    # 先统计筛选后的总量，再应用排序和分页。
    count_q = select(func.count()).select_from(query.subquery())
    total = (await db.execute(count_q)).scalar() or 0

    # 排序必须先于分页，否则同一条件翻页会出现重复或漏项。
    if sort == "oldest":
        query = query.order_by(Question.created_at.asc(), Question.id.asc())
    elif sort == "answer_first":
        missing_answer_rank = case(
            (or_(Question.answer_text.is_(None), Question.answer_text == ""), 1),
            else_=0,
        )
        query = query.order_by(missing_answer_rank.asc(), Question.created_at.desc())
    else:
        query = query.order_by(Question.created_at.desc(), Question.id.desc())

    # 最后分页，保证每页边界和所选排序一致。
    query = query.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    questions = result.scalars().all()

    items = [
        QuestionSummary(
            question_id=q_.id,
            question_type=q_.question_type.value,
            stem_text=q_.stem_text,
            stem_highlight=None,  # 后续可在这里补关键词高亮片段。
            answer_text=q_.answer_text,
            options_json=q_.options_json,
            source_file_id=q_.source_file_id,
            subject=q_.subject,
            stage=q_.stage,
            grade=q_.grade,
            license_type=q_.license_type.value if q_.license_type else None,
            primary_topic_id=q_.primary_topic_id,
            knowledge_points=q_.knowledge_points,
            difficulty=q_.difficulty,
            difficulty_score=q_.difficulty_score,
            difficulty_label=q_.difficulty_label,
            metadata_status=q_.metadata_status.value if q_.metadata_status else None,
            content_status=q_.content_status.value if q_.content_status else None,
            version=q_.version,
            created_at=q_.created_at,
        )
        for q_ in questions
    ]

    return PaginatedResponse(total=total, page=page, page_size=page_size, items=items)


@router.get("/{question_id}", response_model=QuestionDetail)
async def get_question(
    question_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """查询正式题详情。

    参数:
    question_id: 正式题编号。
    db: 异步数据库会话。

    返回:
    供题库详情页展示和编辑的完整题目数据。

    异常:
    BusinessError: 题目不存在或已被软删除。
    """
    result = await db.execute(
        select(Question).where(Question.id == question_id)
    )
    q = result.scalar_one_or_none()
    if not q or q.quality_status == QualityStatus.deleted:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question not found")

    return QuestionDetail(
        question_id=q.id,
        question_type=q.question_type.value,
        stem_text=q.stem_text,
        answer_text=q.answer_text,
        source_file_id=q.source_file_id,
        subject=q.subject,
        stage=q.stage,
        grade=q.grade,
        license_type=q.license_type.value if q.license_type else None,
        created_at=q.created_at,
        options_json=q.options_json,
        solution_text=q.solution_text,
        source_draft_id=q.source_draft_id,
        source_pages=q.source_pages,
        source_bbox=q.source_bbox,
        figures=q.figures,
        formulas=q.formulas,
        primary_topic_id=q.primary_topic_id,
        knowledge_points=q.knowledge_points,
        difficulty=q.difficulty,
        difficulty_score=q.difficulty_score,
        difficulty_label=q.difficulty_label,
        difficulty_meta=q.difficulty_meta,
        difficulty_rubric_id=q.difficulty_rubric_id,
        classification_status=q.classification_status,
        classification_confidence=q.classification_confidence,
        metadata_status=q.metadata_status.value if q.metadata_status else None,
        content_status=q.content_status.value if q.content_status else None,
        quality_status=q.quality_status.value,
        created_by=q.created_by,
        approved_by=q.approved_by,
        approved_at=q.approved_at,
        version=q.version,
        updated_at=q.updated_at,
    )


@router.get("/{question_id}/zjw-source-history", response_model=QuestionZjwSourceHistoryResponse)
async def get_question_zjw_source_history(
    question_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """按正式题编号查询 ZJW 多版本来源历史。

    参数:
    question_id: 正式题编号。
    db: 异步数据库会话。

    返回:
    指向该正式题的全部 ZJW 来源 link、来源题版本、render/split/file/task 追溯。
    """
    q = (
        await db.execute(select(Question).where(Question.id == question_id))
    ).scalar_one_or_none()
    if not q or q.quality_status == QualityStatus.deleted:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question not found")

    rows = (
        await db.execute(
            select(
                ZjwQuestionDraftLink,
                ZjwSourceQuestion,
                ZjwSourcePaper,
                ZjwSplitRun,
            )
            .join(
                ZjwSourceQuestion,
                ZjwSourceQuestion.id == ZjwQuestionDraftLink.source_question_id,
            )
            .join(ZjwSourcePaper, ZjwSourcePaper.id == ZjwSourceQuestion.paper_id)
            .join(ZjwSplitRun, ZjwSplitRun.id == ZjwQuestionDraftLink.split_run_id)
            .where(
                ZjwQuestionDraftLink.tenant_id == q.tenant_id,
                ZjwQuestionDraftLink.question_id == q.id,
            )
            .order_by(
                ZjwSourceQuestion.source_version.asc(),
                ZjwSourceQuestion.source_order.asc(),
                ZjwQuestionDraftLink.created_at.asc(),
            )
        )
    ).all()

    items = []
    for link, source_question, paper, split_run in rows:
        is_current_source = (
            (q.source_draft_id is not None and link.draft_id == q.source_draft_id)
            or (
                q.source_draft_id is None
                and source_question.current_question_id == q.id
                and source_question.is_current
            )
        )
        items.append(
            QuestionZjwSourceHistoryItem(
                link_id=link.id,
                source_question_id=source_question.id,
                source_version=source_question.source_version,
                source_order=source_question.source_order,
                draft_id=link.draft_id,
                split_run_id=link.split_run_id,
                render_id=split_run.render_id,
                file_id=link.file_id,
                processing_task_id=link.processing_task_id,
                status=link.status,
                is_current_source=is_current_source,
                created_at=link.created_at,
                updated_at=link.updated_at,
                paper=QuestionZjwSourceHistoryPaper(
                    paper_id=paper.id,
                    title=paper.title,
                    url=paper.url,
                ),
                question_no=source_question.question_no,
                question_type_source=source_question.question_type_source,
                question_type_norm=source_question.question_type_norm,
                difficulty_hint=source_question.difficulty_hint,
                quality_flags=source_question.quality_flags_json or [],
                source_question_status=source_question.status,
                preview_png_url=f"/api/v1/zjw/assets/questions/{source_question.id}/preview.png"
                if source_question.preview_png_path
                else None,
            )
        )

    return QuestionZjwSourceHistoryResponse(
        question_id=q.id,
        version=q.version,
        source_draft_id=q.source_draft_id,
        items=items,
    )


@router.patch(
    "/{question_id}",
    response_model=QuestionPatchResponse,
    dependencies=[Depends(get_current_identity)],
)
async def patch_question(
    question_id: uuid.UUID,
    body: QuestionPatchRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """编辑正式题并写入血缘变更记录。

    参数:
    question_id: 正式题编号。
    body: 带版本号的正式题编辑请求。
    db: 异步数据库会话。

    返回:
    更新后的题目版本和更新时间。

    异常:
    BusinessError: 题目不存在、已删除或版本冲突。
    """
    result = await db.execute(
        select(Question).where(Question.id == question_id)
    )
    q = result.scalar_one_or_none()
    if not q or q.quality_status == QualityStatus.deleted:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question not found")

    if q.version != body.version:
        # 正式题编辑必须带 version，防止多人审核时后提交覆盖先提交。
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            f"Question version conflict, current version is {q.version}",
        )

    # 收集字段变化，最后写入 lineage 供审计和追溯。
    changes = {}
    editable = [
        "subject", "stage", "grade", "question_type",
        "stem_text", "options_json", "answer_text", "solution_text",
        "primary_topic_id", "knowledge_points", "difficulty",
        "difficulty_score", "difficulty_label", "difficulty_meta",
        "difficulty_rubric_id", "classification_status",
        "metadata_status", "content_status",
    ]
    # 允许显式清空的可选字段；必填字段和流程状态不能被 null 覆盖。
    clearable = {
        "stage", "grade", "options_json", "answer_text", "solution_text",
        "primary_topic_id", "knowledge_points", "difficulty",
        "difficulty_score", "difficulty_label", "difficulty_meta",
        "difficulty_rubric_id",
    }
    for field_name in editable:
        if field_name not in body.model_fields_set:
            continue
        new_val = getattr(body, field_name)
        if new_val is None and field_name not in clearable:
            continue
        if new_val is not None:
            if field_name == "question_type":
                new_val = _coerce_enum(QuestionType, new_val, "question_type")
            elif field_name == "metadata_status":
                new_val = _coerce_enum(MetadataStatus, new_val, "metadata_status")
            elif field_name == "content_status":
                new_val = _coerce_enum(ContentStatus, new_val, "content_status")
            elif field_name == "classification_status":
                # 正式题表里该字段按字符串存储，但仍用枚举校验入参。
                new_val = _coerce_enum(
                    ClassificationStatus, new_val, "classification_status"
                ).value
        old_val = getattr(q, field_name)
        if old_val != new_val:
            changes[field_name] = {"before": str(old_val), "after": str(new_val)}
            setattr(q, field_name, new_val)

    q.version += 1

    if changes:
        # 正式题每次变更都写 lineage，题库内容可审计、可追溯。
        lineage = QuestionLineage(
            question_id=q.id,
            action=LineageAction.edited,
            changes=changes,
        )
        db.add(lineage)

    await db.flush()
    await db.refresh(q)

    return QuestionPatchResponse(
        question_id=q.id,
        version=q.version,
        updated_at=q.updated_at,
    )


@router.delete(
    "/{question_id}",
    status_code=204,
    dependencies=[Depends(get_current_identity)],
)
async def delete_question(
    question_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """软删除正式题。

    参数:
    question_id: 正式题编号。
    db: 异步数据库会话。

    异常:
    BusinessError: 题目不存在或已被删除。
    """
    result = await db.execute(
        select(Question).where(Question.id == question_id)
    )
    q = result.scalar_one_or_none()
    if not q or q.quality_status == QualityStatus.deleted:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question not found")

    q.quality_status = QualityStatus.deleted

    # 题库删除采用软删除，保留题目和来源关系，方便后续审计或恢复。
    lineage = QuestionLineage(
        question_id=q.id,
        action=LineageAction.deleted,
    )
    db.add(lineage)
