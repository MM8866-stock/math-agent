"""共享题库题目资源接口。"""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity, require_admin
from app.database import get_async_session
from app.models import Question, QuestionQuality, QuestionType
from app.models.question import EnglishWrittenKind
from app.services.questions.english_passage import ReadingPassage, question_passage_fields
from app.schemas.question import QuestionPatch
from app.schemas.textbook import TextbookDecision, TextbookModelResult, TextbookScope, TextbookState, TextbookView
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.services.papers.pilot import attach_question_pilot_solution
from app.services.question_processing import jobs as processing_jobs
from app.services.question_processing.pipeline import decide_preview
from app.tasks.question_processing_tasks import try_dispatch
from app.utils.errors import BusinessError, ErrorCode
from app.services.questions.editing import assert_version, update_question
from app.services.questions.deletion import delete_question
from app.services.questions.publication import lock_question_embedding_purpose
from app.services.questions.queries import (
    MetadataState,
    TextPresence,
    duplicate_candidates,
    list_questions,
    question_audit_events,
    question_detail,
    paper_original,
    question_or_404,
    question_papers,
    serialize_question,
    similar_questions,
)
from app.services.questions.figure_references import question_figure_values
from app.services.questions.solution_sources import list_solution_sources, read_solution_source
from app.tasks.question_embedding_tasks import (
    dispatch_question_embedding_refresh,
    try_dispatch_embedding_refresh,
)
from app.utils.tracing import normalize_trace_id, trace_context
from app.services.textbooks.decisions import apply_decision
from app.services.textbooks.model_results import apply_model_result
from app.services.textbooks.queries import textbook_views, unlinked

router = APIRouter(prefix="/questions", tags=["questions"])


def _dispatch_vector_refresh(question: Question) -> bool:
    with trace_context(normalize_trace_id(question.embedding_trace_id) or question.id.hex):
        return try_dispatch_embedding_refresh(
            question.id,
            dispatcher=dispatch_question_embedding_refresh.delay,
        )


@router.get("")
async def question_list(
    q: str | None = None,
    subject: str | None = None,
    question_type: QuestionType | None = None,
    english_question_kind: EnglishWrittenKind | None = None,
    english_reading_passage: ReadingPassage | None = None,
    grade: str | None = None,
    semester: str | None = None,
    exam_year: int | None = None,
    exam_year_max: int | None = None,
    region: str | None = None,
    school: str | None = Query(None, max_length=128),
    exam_type: str | None = None,
    source_title: str | None = Query(None, max_length=120),
    answer_text_status: TextPresence | None = None,
    solution_text_status: TextPresence | None = None,
    knowledge_state: MetadataState | None = None,
    difficulty_state: MetadataState | None = None,
    quality_status: QuestionQuality | None = None,
    processing_status: Literal["pending", "queued", "running", "ready", "needs_review", "failed", "stale"] | None = None,
    textbook_node: list[str] = Query(default_factory=list, max_length=134),
    textbook_scope: TextbookScope = "primary",
    textbook_state: TextbookState | None = None,
    include_textbook_counts: bool = False,
    search_mode: Literal["keyword", "semantic"] = "keyword",
    sort_by: Literal["name", "created_at"] = "created_at",
    sort_order: Literal["asc", "desc"] = "desc",
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """按元数据筛选，按题干或创建时间排序分页返回题目及来源列表。"""
    del identity
    result = await list_questions(
        db,
        q=q,
        subject=subject,
        question_type=question_type,
        english_question_kind=english_question_kind,
        english_reading_passage=english_reading_passage,
        grade=grade,
        semester=semester,
        exam_year=exam_year,
        exam_year_max=exam_year_max,
        region=region,
        school=school,
        exam_type=exam_type,
        source_title=source_title,
        answer_text_status=answer_text_status,
        solution_text_status=solution_text_status,
        knowledge_state=knowledge_state,
        difficulty_state=difficulty_state,
        quality_status=quality_status,
        processing_status=processing_status,
        textbook_node=textbook_node,
        textbook_scope=textbook_scope,
        textbook_state=textbook_state,
        include_textbook_counts=include_textbook_counts,
        search_mode=search_mode,
        sort_by=sort_by,
        sort_order=sort_order,
        page=page,
        page_size=page_size,
    )
    return {**result, "page": page, "page_size": page_size}


@router.get("/{question_id}")
async def get_question(
    question_id: uuid.UUID,
    request: Request,
    response: Response,
    paper_id: uuid.UUID | None = None,
    source_order: int | None = Query(None, gt=0),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """返回单道题目详情。"""
    if source_order is not None and paper_id is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "source_order 仅可随 paper_id 指定")
    result = await question_detail(db, question_id, paper_id=paper_id)
    if paper_id is not None and source_order is not None:
        original = await paper_original(db, result["id"], paper_id, source_order)
        if original is not None:
            result["paper_original"] = original
    response.headers["Cache-Control"] = "private, no-store"
    await attach_question_pilot_solution(
        db,
        result["id"],
        result,
        identity,
        request.client.host if request.client else None,
        paper_id=paper_id,
        source_order=source_order,
    )
    return result


@router.put("/{question_id}/textbook", response_model=TextbookView)
async def put_question_textbook(
    question_id: uuid.UUID,
    body: TextbookDecision,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    view = await apply_decision(db, question_id, body, identity)
    await db.commit()
    return view


@router.post("/{question_id}/textbook/model-result")
async def post_question_textbook_model_result(
    question_id: uuid.UUID,
    body: TextbookModelResult,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    result = await apply_model_result(db, question_id, body)
    await db.commit()
    return result


@router.get("/{question_id}/solution-sources")
async def get_solution_sources(
    question_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """与共享题库详情同权，只列出正式题的已发布原解析来源。"""
    return await list_solution_sources(db, await question_or_404(db, question_id, follow_merge=True))


@router.get("/{question_id}/solution-sources/{source_id}/image", response_class=Response)
async def get_solution_source_image(
    question_id: uuid.UUID,
    source_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """只允许通过当前正式题和来源的联合归属读取经核验的 PNG。"""
    question = await question_or_404(db, question_id, follow_merge=True)
    content = await db.run_sync(read_solution_source, question.id, source_id)
    return Response(
        content=content, media_type="image/png",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.patch("/{question_id}")
async def patch_question(
    question_id: uuid.UUID,
    body: QuestionPatch,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """先锁住题目向量用途，再按乐观锁 version 更新题目；正文变化时投递向量刷新任务。"""
    await db.run_sync(lock_question_embedding_purpose)
    question = await question_or_404(db, question_id, for_update=True)
    assert_version(question, body.version)
    question, vector_content_changed = await update_question(
        db,
        question=question,
        values=body.model_dump(exclude={"version"}, exclude_unset=True),
        identity=identity,
    )
    paper_count = len((await question_papers(db, question.id))["items"])
    figures = await question_figure_values(db, question.id)
    passage = await question_passage_fields(db, question)
    textbook = (await textbook_views(db, [question.id])).get(question.id) or unlinked()
    await db.commit()
    if vector_content_changed:
        _dispatch_vector_refresh(question)
    return {**serialize_question(question, paper_count=paper_count, figures=figures), **passage, "textbook": textbook}


class ProcessingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["full", "solution"] = "full"
    preview: bool = Field(default=False, strict=True)
    solution_thinking_level: Literal["medium"] | None = None
    version: int = Field(ge=1, strict=True)
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9:_-]+$")

    @model_validator(mode="after")
    def check_solution_override(self):
        if self.preview and self.mode != "solution":
            raise ValueError("仅解答模式可预览")
        if self.mode != "solution" and self.solution_thinking_level is not None:
            raise ValueError("仅解答模式可指定本次思考强度")
        return self


@router.get("/{question_id}/processing")
async def get_processing(question_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    question = await question_or_404(db, question_id, follow_merge=True)
    return await processing_jobs.detail(db, question, requested_by=identity.user_id)


@router.post("/{question_id}/processing", status_code=202)
async def post_processing(question_id: uuid.UUID, body: ProcessingRequest,
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    question = await question_or_404(db, question_id, for_update=True)
    assert_version(question, body.version)
    state = await processing_jobs.detail(db, question)
    if state["input_hash"] != body.input_hash:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "题目内容已变化，请刷新后重试")
    run = await db.run_sync(lambda sync: processing_jobs.enqueue_sync(sync, question,
        mode=body.mode, solution_thinking_level=body.solution_thinking_level, preview=body.preview,
        idempotency_key=body.idempotency_key, requested_by=identity.user_id))
    await db.commit()
    queued = try_dispatch(run.id, run.trace_id) if run.status == "queued" else False
    return {**await processing_jobs.detail(db, question, run=run, requested_by=identity.user_id),
            "dispatch_pending": run.status == "queued" and not queued}


class PreviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["save", "discard"]
    version: int = Field(ge=1, strict=True)
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/{question_id}/processing/{run_id}/decision")
async def decide_solution_preview(question_id: uuid.UUID, run_id: uuid.UUID, body: PreviewDecision,
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    question = await question_or_404(db, question_id, for_update=True)
    await decide_preview(db, question, run_id=run_id, requested_by=identity.user_id,
                         action=body.action, version=body.version, input_hash=body.input_hash)
    result = await processing_jobs.detail(db, question, requested_by=identity.user_id)
    await db.commit()
    return result


@router.get("/{question_id}/papers")
async def get_question_papers(
    question_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """返回包含该题目的试卷列表。"""
    del identity
    return await question_papers(db, question_id)


@router.post("/{question_id}/embedding/refresh", status_code=status.HTTP_202_ACCEPTED)
async def refresh_question_vector(
    question_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """确认题目存在后异步投递向量刷新任务，返回是否已入队。"""
    del identity
    question = await question_or_404(db, question_id)
    queued = _dispatch_vector_refresh(question)
    return {
        "question_id": question_id,
        "queued": queued,
        "dispatch_pending": not queued,
    }


@router.get("/{question_id}/duplicate-candidates")
async def get_duplicate_candidates(
    question_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """返回该题目的重复候选列表。"""
    del identity
    return await duplicate_candidates(db, question_id)


@router.get("/{question_id}/similar")
async def get_similar_questions(
    question_id: uuid.UUID,
    limit: int = Query(10, ge=1, le=50),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """按向量相似度返回相似题目，limit 上限 50。"""
    del identity
    return await similar_questions(db, question_id, limit=limit)


@router.get("/{question_id}/audit-events")
async def get_question_audit_events(
    question_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """返回该题目的审计事件列表。"""
    del identity
    return await question_audit_events(db, question_id)


@router.delete("/{question_id}")
async def remove_question(
    question_id: uuid.UUID,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    """管理员删除题目，返回删除结果。"""
    return await delete_question(db, question_id, actor=identity)
