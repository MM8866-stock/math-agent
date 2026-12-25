"""候选题审核接口。"""

import uuid

from typing import Literal
from fastapi import APIRouter, Depends, Query, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, UserRole, get_current_identity
from app.database import (get_async_session, get_source_material_session, finish_source_material_read, source_material_context)
from app.models import (
    CandidateStatus,
    ImportBatch,
    ImportJob,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionQuality,
    QuestionType,
)
from app.schemas.candidates import (
    CandidateAiReviewRetryRequest,
    CandidatePatch,
    DuplicateLink,
    FigureSupplement,
    PaperApproval,
    RegenerateCandidate,
    RejectCandidate,
    RejectionPatch,
    ReparseCandidate,
    ReviewAction,
    ReviewBatch,
    SolutionFigureSelection,
)
from app.services.imports.files import StoredUpload, remove_stored_upload
from app.services.questions.content_provenance import (
    candidate_content_provenance,
    question_content_provenance,
    serialize_ai_review,
)
from app.services.questions.paper_review import approve_paper, finalize_paper_partial, list_papers, paper_candidates
from app.services.questions.regeneration import (
    queue_regeneration, regeneration_fields, saved_advice, store_rejection_advice,
)
from app.tasks.question_regeneration_tasks import dispatch_regeneration
from app.services.questions.english_group import with_english_group
from app.services.questions.english_passage import READING, candidate_reading_passage
from app.services.questions.figure_roles import figures_with_source_roles
from app.services.questions.reprint_repair import ReprintRepair, apply_reprint_repair
from app.services.questions.review import (
    append_review_audit,
    approve_candidate,
    assert_version,
    candidate_for_mutation,
    candidate_for_read,
    candidate_or_404,
    authorize_review_candidate,
    link_duplicate,
    linked_question,
    reject_candidate,
    update_candidate,
)
from app.services.imports.review_evidence import read_candidate_figure
from app.services.questions.solution_figures import replace_solution_figures
from app.services.questions.source_review import (
    build_source_comparison,
    is_mineru_region_candidate,
    is_zjw_manual_candidate,
    manual_content_missing,
    load_current_bundle,
    read_source_material,
    reviewable_job_clause,
    mineru_review_visibility,
    supplement_candidate_figure,
)
from app.services.questions.review_text import present_review_content
from app.tasks.question_embedding_tasks import (
    dispatch_candidate_embedding_refresh,
    dispatch_question_embedding_refresh,
    try_dispatch_embedding_refresh,
)
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import normalize_trace_id, trace_context

router = APIRouter(tags=["reviews"])


async def _dispatch_question_refreshes(db: AsyncSession, question_ids: list[uuid.UUID]) -> None:
    """批量发布后逐题恢复持久 trace，不继承整个审核请求的上下文。"""
    if not question_ids:
        return
    rows = await db.execute(
        select(Question.id, Question.embedding_trace_id).where(Question.id.in_(question_ids))
    )
    traces = dict(rows.all())
    for question_id in question_ids:
        with trace_context(normalize_trace_id(traces.get(question_id)) or question_id.hex):
            try_dispatch_embedding_refresh(
                question_id,
                dispatcher=dispatch_question_embedding_refresh.delay,
            )


@router.get("/reviews/papers")
async def review_papers(
    status: Literal["actionable", "all", "completed"] = "actionable",
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session),
):
    return await list_papers(db, identity, status, page, page_size)


@router.get("/reviews/papers/{paper_id}/candidates")
async def review_paper_candidates(
    paper_id: uuid.UUID,
    status: Literal["all", "pending", "approved", "manual_approved", "rejected", "regenerating", "failed", "history"] = "all",
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session),
):
    return await paper_candidates(db, identity, paper_id, status, page, page_size, _review_item)


@router.post("/reviews/papers/{paper_id}/approve")
async def approve_review_paper(
    paper_id: uuid.UUID, body: PaperApproval,
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session),
):
    result, queued, refresh = await approve_paper(db, identity, paper_id, body)
    await db.commit()
    for candidate_id, generation_id in queued:
        dispatch_regeneration(candidate_id, generation_id)
    await _dispatch_question_refreshes(db, refresh)
    return result


@router.post("/reviews/papers/{paper_id}/finalize-partial")
async def finalize_review_paper_partial(
    paper_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session),
):
    """先登记已通过的题，其余待审题之后通过时自动补入；仅组卷网试卷，不改变整卷审核口径。"""
    result = await finalize_paper_partial(db, identity, paper_id)
    await db.commit()
    return result


@router.patch("/question-candidates/{candidate_id}/rejection")
async def patch_rejection(
    candidate_id: uuid.UUID, body: RejectionPatch,
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session),
):
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    assert_version(candidate, body.version)
    store_rejection_advice(candidate, body.reason)
    await append_review_audit(db, candidate=candidate, identity=identity,
                              action="review.rejection_updated", reason=body.reason)
    job = await db.get(ImportJob, candidate.import_job_id)
    await db.flush()
    payload = await _candidate_detail(db, candidate, job=job)
    await db.commit()
    return payload


@router.post("/question-candidates/{candidate_id}/regenerate")
async def regenerate_candidate(
    candidate_id: uuid.UUID, body: RegenerateCandidate,
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session),
):
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    assert_version(candidate, body.version)
    queued = await queue_regeneration(db, candidate, identity, bundle_hash=body.bundle_hash,
                                      content_hash=body.content_hash, reason=body.reason)
    job = await db.get(ImportJob, candidate.import_job_id)
    await db.flush()
    payload = await _candidate_detail(db, candidate, job=job)
    await db.commit()
    if queued:
        dispatch_regeneration(candidate.id, candidate.split_evidence["regeneration"]["id"])
    return payload


@router.get("/question-candidates/{candidate_id}/reparse-preview")
async def reparse_preview(
    candidate_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session),
):
    from app.services.questions.visual_reparse import preview_configuration
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    job = await db.get(ImportJob, candidate.import_job_id)
    return await preview_configuration(db, candidate, job)


@router.post("/question-candidates/{candidate_id}/reparse")
async def reparse_candidate(
    candidate_id: uuid.UUID, body: ReparseCandidate,
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session),
):
    # Authorize a registered delivery retry even if its source has since become
    # historical. Do not re-read current model settings or stale review tokens.
    candidate = await candidate_or_404(db, candidate_id)
    await authorize_review_candidate(db, candidate, identity)
    if str(body.operation_id) in ((candidate.split_evidence or {}).get("reparse_operations") or []):
        job = await db.get(ImportJob, candidate.import_job_id)
        return await _candidate_detail(db, candidate, job=job)
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    repeated = str(body.operation_id) in ((candidate.split_evidence or {}).get("reparse_operations") or [])
    if not repeated:
        assert_version(candidate, body.version)
    queued = await queue_regeneration(db, candidate, identity, bundle_hash=body.bundle_hash,
        content_hash=body.content_hash, reason=body.reason, reparse_operation=body.operation_id,
        configuration_hash=body.configuration_hash)
    await db.commit()
    if queued:
        dispatch_regeneration(candidate.id, candidate.split_evidence["regeneration"]["id"])
    job = await db.get(ImportJob, candidate.import_job_id)
    return await _candidate_detail(db, candidate, job=job)


@router.post(
    "/question-candidates/{candidate_id}/ai-review/retry",
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_candidate_ai_review_endpoint(
    candidate_id: uuid.UUID,
    body: CandidateAiReviewRetryRequest,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """仅对当前未人工触碰的 AI 审核技术故障单题发起持久重审，不重跑同卷其他题目。"""
    from app.api.imports import _dispatch_job
    from app.services.imports.ai_review_recovery import retry_candidate_ai_review

    job, should_dispatch = await retry_candidate_ai_review(
        db, candidate_id=candidate_id, operation_id=body.operation_id, identity=identity,
    )
    if should_dispatch:
        _dispatch_job(job.id, getattr(job, "trace_id", None))
    return {
        "candidate_id": candidate_id,
        "import_job_id": job.id,
        "operation_id": body.operation_id,
        "queued": should_dispatch,
        "status": job.status.value,
    }


@router.get("/reviews")
async def list_reviews(
    route: str | None = None,
    paper_id: uuid.UUID | None = None,
    question_type: QuestionType | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """按路由（待审核/暂定/全部）、试卷与题型分页返回候选审核列表。"""
    statement = _review_rows_statement(route, paper_id, question_type, identity)
    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = (
        await db.execute(
            statement.order_by(QuestionCandidate.created_at, QuestionCandidate.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return {
        "items": [
            _review_item(candidate, paper, relation, question)
            for candidate, paper, relation, question in rows
        ],
        "total": total or 0,
        "page": page,
        "page_size": page_size,
    }


@router.post("/reviews/batch")
async def batch_reviews(
    body: ReviewBatch,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """批量审核候选题：先按 id 排序锁行并校验版本，再逐条执行通过/拒绝/删除，任一条失败整批回滚。"""
    if len({item.id for item in body.items}) != len(body.items):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Duplicate candidate IDs")
    if body.action == "delete" and identity.role is not UserRole.admin:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Administrator permission required")
    # 拒绝建议由请求模型强制非空；通过与删除不编造理由。
    reason = (body.reason or "").strip()

    # Lock every selected row before mutating any of them. A stale selection rolls
    # back the whole batch, so the UI never reports a partial success.
    candidates = []
    for item in sorted(body.items, key=lambda value: str(value.id)):
        candidate = await candidate_for_mutation(db, item.id, identity)
        assert_version(candidate, item.version)
        question = await linked_question(db, item.id, for_update=True)
        required = candidate.status is CandidateStatus.review_required and question is None
        provisional = (
            candidate.status is CandidateStatus.approved
            and question is not None
            and question.quality_status is QuestionQuality.provisional
        )
        if not (required or provisional):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Candidate is no longer awaiting review")
        if provisional and item.question_version != question.version:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Formal question version conflict")
        if body.action == "delete" and not required:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "Only unpublished candidates can be deleted")
        candidates.append((candidate, item))

    refresh_ids = []
    for candidate, item in candidates:
        if body.action == "approve":
            if batch_repairs_unchecked_content(candidate):
                presented = _presentation(candidate)
                if not presented["stem_text"].strip():
                    raise BusinessError(ErrorCode.VALIDATION_ERROR, "Candidate stem is empty")
                repaired_values = {
                    "question_type": presented["question_type"],
                    "stem_text": presented["stem_text"],
                    "options_json": presented["options"] or None,
                }
                if (
                    candidate.question_type.value != repaired_values["question_type"]
                    or candidate.stem_text != repaired_values["stem_text"]
                    or candidate.options_json != repaired_values["options_json"]
                ):
                    await update_candidate(
                        db,
                        candidate=candidate,
                        values=repaired_values,
                        identity=identity,
                    )
            question, needs_refresh = await approve_candidate(
                db,
                candidate=candidate,
                identity=identity,
                question_version=item.question_version,
                bundle_hash=item.bundle_hash,
                content_hash=item.content_hash,
            )
            if needs_refresh and question is not None:
                refresh_ids.append(question.id)
        elif body.action == "reject":
            await reject_candidate(
                db,
                candidate=candidate,
                reason=reason,
                identity=identity,
                bundle_hash=item.bundle_hash,
                content_hash=item.content_hash,
            )
        else:
            await append_review_audit(
                db,
                candidate=candidate,
                identity=identity,
                action="review.deleted",
                evidence={"route": "required"},
            )
            await db.delete(candidate)

    await db.commit()
    await _dispatch_question_refreshes(db, refresh_ids)
    return {"action": body.action, "processed": len(candidates)}


@router.get("/question-candidates/{candidate_id}/review-context")
async def review_context(
    candidate_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """返回候选题的审核上下文：候选、试卷、正式题、来源证据与展示字段。"""
    row = (
        await db.execute(
            _candidate_context_statement().where(
                QuestionCandidate.id == candidate_id,
                reviewable_job_clause(),
                mineru_review_visibility(identity),
            )
        )
    ).one_or_none()
    if row is None:
        await candidate_for_mutation(db, candidate_id, identity)
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Candidate review context not found")
    candidate, paper, relation, question = row
    job = await db.get(ImportJob, candidate.import_job_id)
    from app.services.imports.ai_review_recovery import can_retry_candidate_ai_review

    can_retry_ai = await can_retry_candidate_ai_review(
        db, candidate, job, identity=identity, paper=paper, linked=relation is not None,
    )
    data = await _candidate_detail(db, candidate, job=job, can_retry_ai_review=can_retry_ai)
    data["rejection_reason"] = await saved_advice(db, candidate)
    return {
        "candidate": data,
        "paper": {
            "id": paper.id,
            "paper_title": paper.paper_title,
            "subject": paper.subject,
            "standard_file_id": paper.standard_file_id,
            "source_url": paper.source_url,
        },
        "formal_question": _question(question) if question is not None else None,
        "source": {
            "page_range": candidate.page_range,
            "markdown_span": candidate.markdown_span,
            "block_ids": candidate.block_ids,
        },
        "presentation": _presentation(candidate),
        "relation_id": relation.id if relation is not None else None,
    }


@router.post("/question-candidates/{candidate_id}/reprint-repairs")
async def repair_reprints(
    candidate_id: uuid.UUID,
    body: ReprintRepair,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """逐图确认或按审计记录还原历史 PDF 配图，不批准题目。"""
    result = await apply_reprint_repair(db, candidate_id, body, identity)
    await db.commit()
    return result


@router.patch("/question-candidates/{candidate_id}")
async def patch_candidate(
    candidate_id: uuid.UUID,
    body: CandidatePatch,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """按乐观锁 version 更新候选题内容；正文变化时投递候选向量刷新。"""
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    assert_version(candidate, body.version)
    values = body.model_dump(
        exclude={"version", "bundle_hash", "content_hash"}, exclude_unset=True
    )
    candidate, vector_content_changed = await update_candidate(
        db,
        candidate=candidate,
        values=values,
        identity=identity,
        bundle_hash=body.bundle_hash,
        content_hash=body.content_hash,
    )
    job = await db.get(ImportJob, candidate.import_job_id)
    await db.flush()
    payload = await _candidate_detail(db, candidate, job=job)
    await db.commit()
    if vector_content_changed:
        with trace_context(normalize_trace_id(getattr(candidate, "embedding_trace_id", None)) or candidate.id.hex):
            try_dispatch_embedding_refresh(
                candidate.id,
                dispatcher=dispatch_candidate_embedding_refresh.delay,
            )
    return payload


@router.post("/question-candidates/{candidate_id}/approve")
async def approve(
    candidate_id: uuid.UUID,
    body: ReviewAction,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """通过单条候选题；新管线只记录审核结论，正式题在整卷定稿时统一生成。"""
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    assert_version(candidate, body.version)
    question, needs_embedding_refresh = await approve_candidate(
        db,
        candidate=candidate,
        identity=identity,
        question_version=body.question_version,
        bundle_hash=body.bundle_hash,
        content_hash=body.content_hash,
    )
    await db.commit()
    if question is None:
        return {"candidate_id": str(candidate.id), "status": candidate.status.value, "formal_question": None}
    if needs_embedding_refresh:
        with trace_context(normalize_trace_id(getattr(question, "embedding_trace_id", None)) or question.id.hex):
            try_dispatch_embedding_refresh(
                question.id,
                dispatcher=dispatch_question_embedding_refresh.delay,
            )
    return _question(question)


@router.post(
    "/question-candidates/{candidate_id}/embedding/refresh",
    status_code=status.HTTP_202_ACCEPTED,
)
async def refresh_candidate_vector(
    candidate_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """确认候选可修改后异步投递候选向量刷新，返回是否已入队。"""
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    with trace_context(normalize_trace_id(getattr(candidate, "embedding_trace_id", None)) or candidate_id.hex):
        queued = try_dispatch_embedding_refresh(
            candidate_id,
            dispatcher=dispatch_candidate_embedding_refresh.delay,
        )
    return {
        "candidate_id": candidate_id,
        "queued": queued,
        "dispatch_pending": not queued,
    }


@router.post("/question-candidates/{candidate_id}/link-duplicate")
async def duplicate(
    candidate_id: uuid.UUID,
    body: DuplicateLink,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """把候选题标记为与指定正式题重复。"""
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    assert_version(candidate, body.version)
    await link_duplicate(
        db,
        candidate=candidate,
        question_id=body.question_id,
        identity=identity,
        bundle_hash=body.bundle_hash,
        content_hash=body.content_hash,
    )
    job = await db.get(ImportJob, candidate.import_job_id)
    await db.flush()
    payload = await _candidate_detail(db, candidate, job=job)
    await db.commit()
    return payload


@router.post("/question-candidates/{candidate_id}/reject")
async def reject(
    candidate_id: uuid.UUID,
    body: RejectCandidate,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """拒绝候选题并记录理由。"""
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    assert_version(candidate, body.version)
    await reject_candidate(
        db,
        candidate=candidate,
        reason=body.reason,
        identity=identity,
        bundle_hash=body.bundle_hash,
        content_hash=body.content_hash,
    )
    job = await db.get(ImportJob, candidate.import_job_id)
    await db.flush()
    payload = await _candidate_detail(db, candidate, job=job)
    await db.commit()
    return payload


@router.get("/question-candidates/{candidate_id}/source-comparison")
async def source_comparison(
    candidate_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_source_material_session),
):
    """返回候选题的原文对照：当前拆分证据与来源包的比对结果。"""
    candidate = await candidate_for_read(db, candidate_id, identity)
    job_id = candidate.import_job_id
    del candidate

    def _compare(sync):
        current = sync.get(QuestionCandidate, candidate_id)
        job = sync.get(ImportJob, job_id) if current is not None else None
        if current is None or job is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Candidate source evidence not found")
        evidence = current.split_evidence if isinstance(current.split_evidence, dict) else {}
        bundle = load_current_bundle(sync, job, current, expected_hash=evidence.get("bundle_hash"), context=source_material_context(db))
        return build_source_comparison(current, job.id, bundle)

    # 在快照释放前编码实际 body/headers，不让序列化阶段再读取 ORM/可变证据。
    response = JSONResponse(content=jsonable_encoder(await db.run_sync(_compare)))
    del _compare
    await finish_source_material_read(db, candidate_id=candidate_id, identity=identity)
    return response


@router.get("/question-candidates/{candidate_id}/recognition-review")
async def recognition_review_detail(
    candidate_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """受候选所有者及当前结果权限控制的双路原文证据，不返回存储路径或模型凭证。"""
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    def read(sync):
        from copy import deepcopy
        from app.services.imports.recognition_execution import current_material, read_asset
        import json
        job = sync.get(ImportJob, candidate.import_job_id)
        key = (candidate.split_evidence or {}).get('question_key')
        if not job or 'recognition_review' not in (job.stage_inputs or {}):
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Recognition evidence not found")
        try:
            material = current_material(sync, job, key)
            if material['bundle_hash'] != (candidate.split_evidence or {}).get('bundle_hash'):
                raise ValueError('source mismatch')
            entry = job.stage_outputs['recognition_review']['questions'][key]
            result = {'question_key': key, 'candidate_version': candidate.version,
                      'comparison': deepcopy(entry.get('comparison')), 'recheck': deepcopy(entry.get('recheck')),
                      'source': build_source_comparison(candidate, job.id, material)}
            for name in ('a','b'):
                side = entry.get(name) or {}
                result[name] = {k: deepcopy(side.get(k)) for k in ('status','seconds','error','result')}
                result[name]['assets'] = [
                    {'artifact_id': ref['artifact_id'], 'sha256': ref['sha256'],
                     'path': f"/api/v1/question-candidates/{candidate.id}/recognition-review/assets/{ref['artifact_id']}"}
                    for ref in side.get('assets') or []
                ]
                if side.get('evidence'):
                    result[name]['original'] = json.loads(read_asset(sync, job, side['evidence']))
            for name in ('comparison', 'recheck'):
                if isinstance(result[name], dict) and result[name].get('evidence'):
                    result[name]['original'] = json.loads(read_asset(sync, job, result[name]['evidence']))
            if isinstance(result['recheck'], dict):
                result['recheck'].pop('claim_token', None)
                result['recheck'].pop('attempt_token', None)
            return result
        except (KeyError, TypeError, ValueError):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Recognition evidence verification failed") from None
    return await db.run_sync(read)


@router.get("/question-candidates/{candidate_id}/recognition-review/assets/{artifact_id}")
async def recognition_review_asset(
    candidate_id: uuid.UUID,
    artifact_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """只读取这道候选证据清单内的产物，不能凭同 job 的任意 artifact id 越权。"""
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    def read(sync):
        from app.services.imports.recognition_execution import current_material, read_asset
        job = sync.get(ImportJob, candidate.import_job_id)
        key = (candidate.split_evidence or {}).get('question_key')
        if not job or 'recognition_review' not in (job.stage_inputs or {}):
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, 'Recognition asset not found')
        try:
            material = current_material(sync, job, key)
            if material['bundle_hash'] != (candidate.split_evidence or {}).get('bundle_hash'):
                raise ValueError('source changed')
            entry = job.stage_outputs['recognition_review']['questions'][key]
            refs = [ref for name in ('a', 'b') for ref in (entry.get(name) or {}).get('assets', [])]
            ref = next((ref for ref in refs if ref.get('artifact_id') == str(artifact_id)), None)
            if ref is None:
                raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, 'Recognition asset not found')
            return read_asset(sync, job, ref)
        except (KeyError, TypeError, ValueError):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, 'Recognition evidence verification failed') from None
    content = await db.run_sync(read)
    return Response(content=content, media_type='image/png', headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})


@router.get("/question-candidates/{candidate_id}/source-materials/pdf")
async def source_pdf(
    candidate_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_source_material_session),
):
    """返回候选来源材料中的原始 PDF。"""
    return await _source_material_response(db, candidate_id, identity, kind="pdf")



@router.get("/question-candidates/{candidate_id}/source-materials/parts/{part_id}")
async def source_part(
    candidate_id: uuid.UUID,
    part_id: str,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_source_material_session),
):
    """返回候选来源材料中的某个分块文件。"""
    return await _source_material_response(db, candidate_id, identity, kind="part", part_id=part_id)


@router.get("/question-candidates/{candidate_id}/source-materials/figures/{figure_id}")
async def source_figure(
    candidate_id: uuid.UUID,
    figure_id: str,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_source_material_session),
):
    """返回候选来源材料中的某张配图。"""
    return await _source_material_response(db, candidate_id, identity, kind="figure", part_id=figure_id)



@router.get("/question-candidates/{candidate_id}/figures/{artifact_id}")
async def candidate_figure(
    candidate_id: uuid.UUID,
    artifact_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_source_material_session),
):
    """返回候选题目已保存的配图，媒体类型由读取层给出。"""
    content, mime = await read_candidate_figure(db, candidate_id, artifact_id, identity=identity)
    response = Response(content=bytes(content), media_type=mime)
    del content
    await finish_source_material_read(db, candidate_id=candidate_id, identity=identity, figure_artifact_id=artifact_id)
    return response


@router.post("/question-candidates/{candidate_id}/figures")
async def add_candidate_figure(
    candidate_id: uuid.UUID,
    body: FigureSupplement,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """按版本与包哈希校验后补充一张裁剪配图，返回新增的图片引用。"""
    candidate = await candidate_for_mutation(db, candidate_id, identity)

    assert_version(candidate, body.version)

    def _add(sync):
        current = sync.get(QuestionCandidate, candidate.id)
        if current is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question candidate not found")
        return supplement_candidate_figure(
            sync,
            current,
            source_part_id=body.source_part_id,
            rect=list(body.rect),
            reason=body.reason,
            bundle_hash=body.bundle_hash,
            identity=identity,
        )

    result = await db.run_sync(_add)
    await db.commit()
    return result


@router.put("/question-candidates/{candidate_id}/solution-figures")
async def update_solution_figures(
    candidate_id: uuid.UUID,
    body: SolutionFigureSelection,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """保存当前题解析原图的有序选框，并撤销旧的内容审核结论。"""
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    assert_version(candidate, body.version)
    if await linked_question(db, candidate_id) is not None:
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "已发布题目不能从候选审核修改解析配图")
    job = await db.get(ImportJob, candidate.import_job_id)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    created: list[StoredUpload] = []
    try:
        changed = await db.run_sync(
            lambda sync: replace_solution_figures(sync, job, candidate, body, created_uploads=created)
        )
        if changed:
            await append_review_audit(
                db, candidate=candidate, identity=identity, action="review.solution_figures_updated",
                reason=body.reason, paper_id=job.paper_id,
                evidence={"bundle_hash": body.bundle_hash, "source_part_id": body.source_part_id,
                          "source_sha256": body.image_sha256, "rects": body.rects,
                          "candidate_version": body.version, "result_version": candidate.version},
            )
            await db.flush()
        payload = await _candidate_detail(db, candidate, job=job)
    except Exception:
        await db.rollback()
        for upload in created:
            await remove_stored_upload(upload)
        raise
    # COMMIT 的返回可能中断而数据库已提交，保留该情形下的不可变文件。
    await db.commit()
    return payload


async def _source_material_response(db, candidate_id, identity, *, kind, part_id=None):
    candidate = await candidate_for_read(db, candidate_id, identity)
    job_id = candidate.import_job_id
    del candidate

    def _read(sync):
        current = sync.get(QuestionCandidate, candidate_id)
        job = sync.get(ImportJob, job_id) if current is not None else None
        if current is None or job is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Candidate source evidence not found")
        return read_source_material(sync, job, current, kind=kind, part_id=part_id, context=source_material_context(db))

    content, mime = await db.run_sync(_read)
    response = Response(content=bytes(content), media_type=mime)
    del content, _read
    await finish_source_material_read(db, candidate_id=candidate_id, identity=identity)
    return response


def batch_repairs_unchecked_content(candidate: QuestionCandidate) -> bool:
    """判断该候选在批量通过前是否需要先修补未校验内容：非 MinerU 区域候选才需要。"""
    return not is_mineru_region_candidate(candidate)


def _review_rows_statement(route, paper_id, question_type, identity):
    statement = _candidate_context_statement().where(
        reviewable_job_clause(),
        mineru_review_visibility(identity),
    )
    required = QuestionCandidate.status == CandidateStatus.review_required
    provisional = and_(
        QuestionCandidate.status == CandidateStatus.approved,
        Question.quality_status == QuestionQuality.provisional,
    )
    if route == "required":
        statement = statement.where(required)
    elif route == "provisional":
        statement = statement.where(provisional)
    else:
        statement = statement.where(or_(required, provisional))
    if paper_id is not None:
        statement = statement.where(Paper.id == paper_id)
    if question_type is not None:
        statement = statement.where(QuestionCandidate.question_type == question_type)
    return statement


def _candidate_context_statement():
    return (
        select(QuestionCandidate, Paper, PaperQuestion, Question)
        .join(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
        .outerjoin(ImportBatch, ImportBatch.id == ImportJob.batch_id)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .outerjoin(
            PaperQuestion,
            PaperQuestion.candidate_id == QuestionCandidate.id,
        )
        .outerjoin(Question, Question.id == PaperQuestion.question_id)
    )


def _review_item(candidate, paper, relation, question):
    provisional = (
        question is not None
        and question.quality_status is QuestionQuality.provisional
        and candidate.status is CandidateStatus.approved
    )
    presented = _presentation(candidate)
    provenance = candidate_content_provenance(candidate)
    provenance.pop("presentation", None)  # 摘要不带答案、解析或教师备注引文。
    evidence = candidate.split_evidence if isinstance(candidate.split_evidence, dict) else {}
    return {
        "id": candidate.id,
        "review_route": "provisional" if provisional else "required",
        "status": candidate.status.value,
        "question_type": candidate.question_type.value,
        "stem_text": presented["stem_text"] or (
            "识别模型的内容安全过滤拦截了本题，请换用其他识别模型重解析或对照原图补录"
            if (evidence.get("recognition_failure") or {}).get("code") == "ZJW_QUESTION_CONTENT_FILTERED"
            else "识别结果格式异常，待重新识别或对照原图补录"
        ),
        "question_no": candidate.question_no,
        "paper_id": paper.id,
        "paper_title": paper.paper_title,
        "question_id": question.id if question is not None else None,
        "quality_status": question.quality_status.value if question is not None else None,
        "question_version": question.version if question is not None else None,
        "version": candidate.version,
        "content_provenance": provenance,
        "ai_review": serialize_ai_review(evidence.get("ai_review")),
        "recognition_review": evidence.get("recognition_review"),
        "source_type": evidence.get("source_type"),
        "manual_content_required": (evidence.get("source_type") == "pdf_manual" or is_zjw_manual_candidate(candidate)) and manual_content_missing(candidate),
    }


def _presentation(candidate: QuestionCandidate) -> dict:
    evidence = candidate.split_evidence if isinstance(candidate.split_evidence, dict) else {}
    markdown = evidence.get("content_markdown")
    return present_review_content(
        markdown if isinstance(markdown, str) else None,
        stem_text=candidate.stem_text,
        options_json=candidate.options_json,
        question_type=candidate.question_type.value,
        question_no=candidate.question_no,
        figures=figures_with_source_roles(candidate.figures, candidate.split_evidence),
    )



async def _candidate_detail(db, candidate, *, job, can_retry_ai_review: bool | None = None):
    data = _candidate(candidate, detail=True, job=job, can_retry_ai_review=can_retry_ai_review)
    if data["english_question_kind"] == READING:
        passage = await candidate_reading_passage(db, candidate)
        if passage:
            data["english_reading_passage"] = passage
    return data


def _candidate(candidate, *, detail=False, job=None, can_retry_ai_review: bool | None = None):
    evidence = candidate.split_evidence if isinstance(candidate.split_evidence, dict) else {}
    provenance = candidate_content_provenance(candidate)
    ai_review = serialize_ai_review(evidence.get("ai_review"))
    data = {
        "id": candidate.id,
        "status": candidate.status.value,
        "english_question_kind": evidence.get("english_question_kind"),
        "question_type": candidate.question_type.value,
        "stem_text": candidate.stem_text,
        "options_json": candidate.options_json,
        "answer_text": candidate.answer_text,
        "analysis_text": getattr(candidate, "analysis_text", None),
        "solution_text": candidate.solution_text,
        "key_point_text": getattr(candidate, "key_point_text", None),
        "notes_text": getattr(candidate, "notes_text", None),
        "formulas": candidate.formulas,
        "figures": figures_with_source_roles(candidate.figures, candidate.split_evidence),
        "content_fingerprint": candidate.content_fingerprint,
        "embedding_status": candidate.embedding_status,
        "version": candidate.version,
        "hard_gate_failed": candidate.hard_gate_failed,
        "duplicate_of_question_id": candidate.duplicate_of_question_id,
        "content_provenance": provenance,
        "ai_review": ai_review,
        "recognition_review": evidence.get("recognition_review"),
        "source_type": evidence.get("source_type"),
        "manual_content_required": (evidence.get("source_type") == "pdf_manual" or is_zjw_manual_candidate(candidate)) and manual_content_missing(candidate),
    }
    if job is not None:
        from app.services.questions.visual_reparse import can_reparse_candidate
        data["can_reparse"] = can_reparse_candidate(candidate, job)
        data["can_retry_ai_review"] = bool(can_retry_ai_review) if can_retry_ai_review is not None else False
    data.update(regeneration_fields(candidate))
    if detail:
        # 保留旧审核对照的 evidence ABI，只过滤本次新增的来源与 AI 审核数据。
        public_evidence = dict(evidence)
        from app.services.questions.zjw_formula_confirmation import STEM_FORMULA_CONFIRMATION

        public_evidence.pop(STEM_FORMULA_CONFIRMATION, None)
        if "content_provenance" in public_evidence:
            public_evidence["content_provenance"] = provenance
        if "ai_review" in public_evidence:
            public_evidence["ai_review"] = ai_review
        data.update(
            {
                "question_no": candidate.question_no,
                "page_range": candidate.page_range,
                "markdown_span": candidate.markdown_span,
                "block_ids": candidate.block_ids,
                "split_evidence": public_evidence if isinstance(candidate.split_evidence, dict) else None,
                "duplicate_evidence": candidate.duplicate_evidence,
                "bundle_hash": evidence.get("bundle_hash"),
                "content_hash": evidence.get("content_hash"),
            }
        )
    return with_english_group(data) if detail else data


def _question(question):
    return {
        "id": question.id,
        "question_number": question.question_number,
        "question_type": question.question_type.value,
        "stem_text": question.stem_text,
        "options_json": question.options_json,
        "answer_text": question.answer_text,
        "analysis_text": getattr(question, "analysis_text", None),
        "solution_text": question.solution_text,
        "key_point_text": getattr(question, "key_point_text", None),
        "notes_text": getattr(question, "notes_text", None),
        "content_provenance": question_content_provenance(question),
        "quality_status": question.quality_status.value,
        "version": question.version,
    }
