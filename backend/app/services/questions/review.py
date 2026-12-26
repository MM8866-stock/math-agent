"""候选题人工审核事务。"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import delete, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.config import settings
from app.models import (
    AuditEvent,
    CandidateStatus,
    ImportJob,
    ImportJobStatus,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
)
from app.services.questions.content_provenance import (
    candidate_content_provenance,
    mark_human_content_provenance,
)
from app.services.questions.fingerprint import question_fingerprint
from app.services.questions.embeddings import mark_embedding_content_changed
from app.services.questions.figure_duplicates import (
    effective_figures, has_figure_dispositions, has_relations, manual_relations, match_confirmed_sources, source_figures, validate_candidate_relations,
)
from app.services.questions.figure_references import (
    replace_question_figure_references,
    validate_question_figures,
)
from app.services.questions.figure_roles import figures_with_source_roles
from app.services.questions.publishing import (
    PublishingError, options_for_question, publish_candidate, zjw_formula_content_asset_ids,
)
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
from app.services.questions.automatic_review import valid_system_decision
from app.services.questions.source_review import (
    _LOCKED_REVIEWS,
    ZJW_FORMULA_UNCONFIRMED,
    _remember_locked_review,
    approval_blockers,
    assert_mineru_actor,
    assert_review_tokens,
    comparable_content_hash,
    finalize_reviewed_import,
    human_approval_payload,
    is_active_candidate,
    is_mineru_region_candidate,
    load_current_bundle,
    locked_review_job,
    private_review_candidate,
    refresh_routing_counts,
    remember_human_decision,
    assert_registered_content_editable,
    require_written_kind,
    reviewable_job_clause,
    revoke_content_approval,
    structural_fields,
)
from app.services.subjects import frozen_job_subject, is_english_subject, is_math_subject, same_subject
from app.utils.errors import BusinessError, ErrorCode, coerce_enum
from app.utils.tracing import ensure_entity_trace
from app.services.questions.regeneration import rejection_advice


async def candidate_or_404(
    db: AsyncSession,
    candidate_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> QuestionCandidate:
    """按 ID 取候选题，不存在抛 404；可选加行锁。"""
    statement = select(QuestionCandidate).where(QuestionCandidate.id == candidate_id)
    if for_update:
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )
    candidate = await db.scalar(statement)
    if candidate is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question candidate not found")
    return candidate


async def authorize_review_candidate(db: AsyncSession, candidate, identity: Identity | None, *, job=None) -> None:
    """校验当前身份能否访问该候选题（未发布材料需要 MinerU 权限）。"""
    if job is None:
        job = await db.get(ImportJob, candidate.import_job_id, populate_existing=True)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    if not private_review_candidate(candidate, job):
        return
    if identity is None:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "无权访问该导入任务的未发布材料")
    await db.run_sync(lambda sync: assert_mineru_actor(sync, job, identity))
    if getattr(job, "cancel_requested", False) or job.status == ImportJobStatus.cancelled:
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Import job is no longer reviewable")


async def candidate_for_read(
    db: AsyncSession,
    candidate_id: uuid.UUID,
    identity: Identity | None = None,
) -> QuestionCandidate:
    """与写入口相同权限/可见性，单次联查，不获取任何写锁。"""
    result = await db.execute(
        select(QuestionCandidate, ImportJob, Paper, reviewable_job_clause().label("visible"))
        .outerjoin(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
        .outerjoin(Paper, Paper.id == ImportJob.paper_id)
        .where(QuestionCandidate.id == candidate_id)
        .execution_options(populate_existing=True)
    )
    row = result.first()
    if row is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question candidate not found")
    candidate, job, paper, visible = row
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    await authorize_review_candidate(db, candidate, identity, job=job)
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    if is_mineru_region_candidate(candidate) and not is_active_candidate(candidate) or not visible:
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Candidate belongs to a historical import result")
    return candidate


async def candidate_for_mutation(
    db: AsyncSession,
    candidate_id: uuid.UUID,
    identity: Identity | None = None,
) -> QuestionCandidate:
    """取候选并加锁任务与试卷，校验审核权限与结果可见性后返回加锁候选。"""
    candidate = await candidate_or_404(db, candidate_id)
    job = await db.scalar(
        select(ImportJob)
        .where(ImportJob.id == candidate.import_job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    authorized_private = private_review_candidate(candidate, job)
    await authorize_review_candidate(db, candidate, identity, job=job)
    paper = await db.scalar(
        select(Paper)
        .where(Paper.id == job.paper_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    if is_mineru_region_candidate(candidate) and not is_active_candidate(candidate):
        raise BusinessError(
            ErrorCode.DRAFT_NOT_PUBLISHABLE,
            "Candidate belongs to a historical import result",
        )
    visible = await db.scalar(
        select(ImportJob.id)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .where(ImportJob.id == job.id, reviewable_job_clause())
    )
    if visible is None:
        raise BusinessError(
            ErrorCode.DRAFT_NOT_PUBLISHABLE,
            "Candidate belongs to a historical import result",
        )
    candidate = await candidate_or_404(db, candidate_id, for_update=True)
    if candidate.import_job_id != job.id or (
        is_mineru_region_candidate(candidate) and not is_active_candidate(candidate)
    ):
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Candidate belongs to a historical import result")
    if not authorized_private and private_review_candidate(candidate, job):
        await authorize_review_candidate(db, candidate, identity, job=job)
    _remember_locked_review(db.sync_session, job, paper, candidate, identity)
    return candidate


def _locked_candidate_context(db, candidate, identity):
    sync = getattr(db, "sync_session", None)
    if sync is None:
        return None
    state = inspect(candidate, raiseerr=False)
    if state is None or not state.identity or state.expired_attributes:
        return None
    context = sync.info.get(_LOCKED_REVIEWS, {}).get(state.identity[0])
    if (context is not None and context.candidate is candidate
            and context.identity == identity and context.matches(sync, candidate.import_job_id)):
        return context
    return None


async def _authorize_candidate_write(db, candidate, identity):
    context = _locked_candidate_context(db, candidate, identity)
    if context is None:
        # 公开服务函数可独立调用；没有确实持锁的写入口凭证就完整重新授权。
        await authorize_review_candidate(db, candidate, identity)
    return context


def assert_version(candidate: QuestionCandidate, version: int) -> None:
    """校验候选题版本号，不一致时抛版本冲突。"""
    if candidate.version != version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Question candidate version conflict",
        )


async def update_candidate(
    db: AsyncSession,
    *,
    candidate: QuestionCandidate,
    values: dict,
    identity: Identity,
    bundle_hash: str | None = None,
    content_hash: str | None = None,
) -> tuple[QuestionCandidate, bool]:
    """更新候选题字段（含配图校验）并记录审核审计，返回是否影响向量内容。"""
    locked = await _authorize_candidate_write(db, candidate, identity)
    if is_mineru_region_candidate(candidate):
        await db.run_sync(lambda sync: assert_registered_content_editable(sync, candidate))
    if (candidate.split_evidence or {}).get("source_type") == "pdf_manual":
        if locked is None:
            # Public service calls must acquire the same job -> paper -> candidate
            # locks as HTTP writes, not merely authorize an unlocked identity map.
            current = await candidate_for_mutation(db, candidate.id, identity)
            if current is not candidate:
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question candidate snapshot changed")
            locked = _locked_candidate_context(db, candidate, identity)
        if locked is None:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question candidate write lock changed")
        assert_review_tokens(candidate, bundle_hash, content_hash)
        # Strong-read every typed source asset before setattr, approval revocation,
        # audit, provenance or embedding mutation; text-only edits are not exempt.
        await db.run_sync(lambda sync: _load_bundle_with_context(sync, locked.job, candidate, expected_hash=bundle_hash))
    changes: dict[str, dict[str, object]] = {}
    if "english_question_kind" in values:
        from app.models.question import ENGLISH_WRITTEN_KINDS
        from app.services.imports.english_recognition import resolve_english_question_type

        kind = values.pop("english_question_kind")
        evidence = candidate.split_evidence or {}
        if (locked is None or not is_english_subject(locked.paper.subject)
                or not is_english_subject(frozen_job_subject(locked.job.stage_inputs))
                or candidate.status != CandidateStatus.review_required
                or evidence.get("english_question_kind") or kind not in ENGLISH_WRITTEN_KINDS
                or evidence.get("published_question_id")):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "仅能补录待审核英语题缺失的笔试题型")
        if is_mineru_region_candidate(candidate):
            assert_review_tokens(candidate, bundle_hash, content_hash)
        options = values.get("options_json", candidate.options_json)
        has_options = bool(options.get("options") if isinstance(options, dict) else options)
        if has_options != (kind == "single_choice"):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "仅独立单选使用顶层选项，题组内的选项请保留在题干中")
        values["question_type"] = resolve_english_question_type(kind, has_options=has_options).value
        changes["english_question_kind"] = {"old": None, "new": kind}
        candidate.split_evidence = {
            **evidence, "english_question_kind": kind, "requires_human_review": True,
            "problems": [p for p in evidence.get("problems") or [] if p != "english_question_kind_unverified"],
        }
    if "options_json" in values:
        from app.services.questions.option_figures import assert_option_identity
        assert_option_identity(values["options_json"])
    if "figures" in values:
        patches = values["figures"]
        editing_dispositions = has_figure_dispositions(candidate.figures) or has_figure_dispositions(patches)
        if editing_dispositions:
            assert_review_tokens(candidate, bundle_hash, content_hash)
            from app.services.questions.source_review import content_hash_of
            if (is_mineru_region_candidate(candidate) or content_hash is not None) and content_hash != content_hash_of(candidate):
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "配图或审核内容已变化，请重新加载")
        values["figures"] = await validate_question_figures(
            db, source_figures(patches), import_job_id=candidate.import_job_id,
        )
        if editing_dispositions:
            try:
                values["figures"] = manual_relations(candidate.figures, patches, values["figures"])
                validate_candidate_relations(candidate, values)
            except ValueError as exc:
                raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
        # 改动图像选项关联或配图排除/移除决定必须同时匹配材料与内容摘要，
        # 常规旧文本编辑不带摘要保持兼容。
        option_association = any(
            isinstance(item, dict) and item.get("option_label")
            for item in (values["figures"] or [])
        ) or any(
            isinstance(item, dict) and item.get("option_label")
            for item in (candidate.figures or [])
        )
        if (editing_dispositions or option_association) and is_mineru_region_candidate(candidate):
            assert_review_tokens(candidate, bundle_hash, content_hash)
            from app.services.questions.figure_references import validate_candidate_figure_sources_sync
            await db.run_sync(lambda sync: validate_candidate_figure_sources_sync(sync, candidate, values["figures"]))
    elif has_figure_dispositions(candidate.figures):
        try:
            validate_candidate_relations(candidate, values)
        except ValueError as exc:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    if "question_type" in values and values["question_type"] is not None:
        values["question_type"] = coerce_enum(
            QuestionType,
            values["question_type"],
            "question_type",
        )
    for field, value in values.items():
        old_value = getattr(candidate, field)
        if old_value != value:
            changes[field] = {
                "old": _audit_value(old_value),
                "new": _audit_value(value),
            }
            setattr(candidate, field, value)
    if candidate.question_type is QuestionType.choice and not candidate.options_json:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Choice questions require options",
        )
    structural = set(changes) & (structural_fields() | {"english_question_kind"})
    if structural & {"figures", "options_json"}:
        # 配图上的选项标签必须指向实际存在的选项标签；空文本选项缺绑定由
        # revoke_content_approval 的 problems 明确标记并阻塞批准。
        from app.services.questions.option_figures import assert_option_labels_referenced

        try:
            assert_option_labels_referenced(candidate.options_json, effective_figures(candidate.figures))
        except BusinessError as exc:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, exc.message) from exc
    mark_human_content_provenance(candidate, changes, candidate=True)
    vector_fields = {"question_type", "stem_text", "options_json", "formulas"}
    vector_content_changed = bool(set(changes) & vector_fields)
    if is_mineru_region_candidate(candidate) and structural:
        if vector_content_changed:
            candidate.content_fingerprint = question_fingerprint(
                {
                    "question_type": candidate.question_type,
                    "stem_text": candidate.stem_text,
                    "options_json": candidate.options_json,
                    "formulas": candidate.formulas,
                }
            )
        revoke_content_approval(candidate, invalidate_embedding=vector_content_changed)
        if vector_content_changed:
            await db.execute(
                delete(QuestionEmbedding).where(
                    QuestionEmbedding.candidate_id == candidate.id
                )
            )
    elif vector_content_changed:
        candidate.content_fingerprint = question_fingerprint(
            {
                "question_type": candidate.question_type,
                "stem_text": candidate.stem_text,
                "options_json": candidate.options_json,
                "formulas": candidate.formulas,
            }
        )
        candidate.embedding_status = "stale"
        mark_embedding_content_changed(candidate)
        await db.execute(
            delete(QuestionEmbedding).where(
                QuestionEmbedding.candidate_id == candidate.id
            )
        )
    await append_review_audit(
        db,
        candidate=candidate,
        identity=identity,
        action="review.edited",
        changes=changes or None,
    )
    await db.flush()
    return candidate, vector_content_changed


async def approve_candidate(
    db: AsyncSession,
    *,
    candidate: QuestionCandidate,
    identity: Identity,
    question_version: int | None = None,
    bundle_hash: str | None = None,
    content_hash: str | None = None,
) -> tuple[Question | None, bool]:
    """批准候选题；新管线只记录审核结论，正式题在整卷定稿时统一生成。

    返回 (正式题或 None, 是否需要生成向量)；None 表示整卷还有题未审完。
    """
    locked = await _authorize_candidate_write(db, candidate, identity)
    if candidate.status is CandidateStatus.rejected:
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Rejected candidates must be regenerated before approval")
    job = locked.job if locked is not None else await db.get(
        ImportJob, candidate.import_job_id, populate_existing=True,
    )
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    paper = locked.paper if locked is not None else await db.scalar(
        select(Paper)
        .where(Paper.id == job.paper_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    if (job_subject := frozen_job_subject(job.stage_inputs)) and not same_subject(
        paper.subject, job_subject
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "试卷学科与导入任务冻结学科不一致")
    require_written_kind(paper.subject, candidate)
    if is_mineru_region_candidate(candidate):
        return await _approve_mineru_candidate(
            db,
            candidate=candidate,
            job=job,
            identity=identity,
            bundle_hash=bundle_hash,
            content_hash=content_hash,
            locked=locked,
        )
    existing = await linked_question(db, candidate.id, for_update=True)
    if existing is not None:
        if not same_subject(paper.subject, existing.subject):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "已关联正式题与试卷学科不一致")
        require_written_kind(paper.subject, candidate, existing)
        if await db.scalar(Question.has_merged_sources(existing.id)) is not None:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "该题已由多份试卷共享，不能用单卷候选覆盖")
        if question_version is None or existing.version != question_version:
            raise BusinessError(
                ErrorCode.VERSION_CONFLICT,
                "Formal question version conflict",
            )
        # 初加工输入还包括答案、解析和规范附图，不能借用去重指纹判断失效。
        from app.services.metadata.snapshot import canonical_hash
        from app.services.question_processing.jobs import invalidate, snapshot_sync

        processing_input_hash = await db.run_sync(
            lambda sync: canonical_hash(snapshot_sync(sync, existing))
        )
        content_changed = existing.content_fingerprint != candidate.content_fingerprint
        if content_changed:
            mark_embedding_content_changed(existing)
            await db.execute(
                delete(QuestionEmbedding).where(
                    QuestionEmbedding.question_id == existing.id
                )
            )
        figures = await validate_question_figures(
            db,
            effective_figures(figures_with_source_roles(candidate.figures, candidate.split_evidence)),
            import_job_id=candidate.import_job_id,
        )
        from app.services.questions.option_figures import require_option_figure_binding
        require_option_figure_binding(candidate.options_json, figures)
        _copy_candidate_content(candidate, existing, figures=figures)
        if content_changed:
            # 正式题内容被候选题内容覆盖：旧的分析结果与投影必须失效（局部导入避免模块环）。
            from app.services.metadata.application import mark_metadata_stale

            await mark_metadata_stale(
                db,
                question=existing,
                reason="candidate_approved_content_changed",
                actor=identity,
            )
        await replace_question_figure_references(
            db,
            question_id=existing.id,
            figures=figures,
        )
        refreshed_processing_input_hash = await db.run_sync(
            lambda sync: canonical_hash(snapshot_sync(sync, existing))
        )
        if refreshed_processing_input_hash != processing_input_hash:
            await invalidate(db, existing.id)
        promoted = existing.quality_status is QuestionQuality.provisional
        if promoted:
            existing.quality_status = QuestionQuality.active
        existing.reviewed_by = identity.user_id
        existing.reviewed_at = datetime.now(timezone.utc)
        existing.updated_by = identity.user_id
        candidate.reviewed_by = identity.user_id
        candidate.reviewed_at = datetime.now(timezone.utc)
        await append_review_audit(
            db,
            candidate=candidate,
            identity=identity,
            action="review.approved",
            question_id=existing.id,
            paper_id=job.paper_id,
            evidence={"route": "provisional"},
        )
        await db.flush()
        if settings.TEXTBOOK_AUTO_LINK_ON_PUBLISH and promoted and is_math_subject(existing.subject):
            from app.services.textbooks.jobs import enqueue_on_publish_sync as enqueue_textbook

            await db.run_sync(lambda sync: enqueue_textbook(sync, existing))
        if (content_changed or promoted) and is_english_subject(existing.subject):
            from app.services.questions.english_vocabulary_store import (
                queue_english_vocabulary_refresh_on_commit,
            )

            queue_english_vocabulary_refresh_on_commit(
                db,
                existing.id,
                trace_id=existing.embedding_trace_id,
            )
        return existing, content_changed
    if candidate.status is not CandidateStatus.review_required:
        raise BusinessError(
            ErrorCode.DRAFT_NOT_PUBLISHABLE,
            "Candidate is not awaiting review",
        )
    embedding_version = await db.scalar(
        select(QuestionEmbedding.embedding_version)
        .where(QuestionEmbedding.candidate_id == candidate.id)
        .order_by(QuestionEmbedding.created_at.desc())
        .limit(1)
    )
    try:
        publication = await db.run_sync(
            lambda sync_db: publish_candidate(
                sync_db,
                candidate=candidate,
                paper_id=job.paper_id,
                job_id=job.id,
                kind="active",
                embedding_version=embedding_version,
                copy_embedding=embedding_version is not None,
                defer_textbook_enqueue=True,
            )
        )
    except PublishingError as exc:
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, str(exc)) from exc
    question = await db.get(Question, publication.question_id)
    if question is None:
        raise BusinessError(ErrorCode.INTERNAL_ERROR, "Published question not found")
    now = datetime.now(timezone.utc)
    if publication.created_question:
        ensure_entity_trace(question, attribute="embedding_trace_id")
        question.created_by = identity.user_id
        question.reviewed_by = identity.user_id
        question.reviewed_at = now
        question.updated_by = identity.user_id
    candidate.reviewed_by = identity.user_id
    candidate.reviewed_at = now
    await append_review_audit(
        db,
        candidate=candidate,
        identity=identity,
        action="review.approved",
        question_id=question.id,
        paper_id=job.paper_id,
        evidence={
            "route": "required",
            "embedding_pending": publication.created_question and embedding_version is None,
        },
    )
    await db.flush()
    if "routing" in (job.stage_outputs or {}) or "routing" in (job.stage_states or {}):
        candidates = (await db.scalars(select(QuestionCandidate).where(
            QuestionCandidate.import_job_id == job.id,
        ))).all()
        await db.run_sync(lambda sync: refresh_routing_counts(sync, job, candidates))
    if settings.TEXTBOOK_AUTO_LINK_ON_PUBLISH and publication.created_question and is_math_subject(question.subject):
        from app.services.textbooks.jobs import enqueue_on_publish_sync as enqueue_textbook

        await db.run_sync(lambda sync: enqueue_textbook(sync, question))
    return question, publication.created_question and embedding_version is None


async def link_duplicate(
    db: AsyncSession,
    *,
    candidate: QuestionCandidate,
    question_id: uuid.UUID,
    identity: Identity,
    bundle_hash: str | None = None,
    content_hash: str | None = None,
) -> QuestionCandidate:
    """把候选题判定为重复并关联到已有正式题，同时记录审计。"""
    await authorize_review_candidate(db, candidate, identity)
    if is_mineru_region_candidate(candidate):
        return await _link_mineru_duplicate(
            db,
            candidate=candidate,
            question_id=question_id,
            identity=identity,
            bundle_hash=bundle_hash,
            content_hash=content_hash,
        )
    job = await db.scalar(
        select(ImportJob)
        .where(ImportJob.id == candidate.import_job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    paper = await db.scalar(
        select(Paper)
        .where(Paper.id == job.paper_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    question = await db.scalar(
        select(Question)
        .where(Question.id == question_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if question is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question not found")
    if (job_subject := frozen_job_subject(job.stage_inputs)) and not same_subject(
        paper.subject, job_subject
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "试卷学科与导入任务冻结学科不一致")
    if not same_subject(paper.subject, question.subject):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "不能将候选题关联到其他学科的正式题")
    require_written_kind(paper.subject, candidate, question)
    relation = await db.scalar(
        select(PaperQuestion)
        .where(PaperQuestion.candidate_id == candidate.id)
        .with_for_update()
    )
    if relation is None:
        relation = await db.scalar(
            select(PaperQuestion)
            .where(
                PaperQuestion.paper_id == job.paper_id,
                PaperQuestion.source_order == candidate.source_order,
            )
            .with_for_update()
        )
        if relation is not None and relation.candidate_id != candidate.id:
            raise BusinessError(
                ErrorCode.DUPLICATE_PUBLISH,
                "Paper question source order is already linked",
            )
    if relation is None:
        relation = PaperQuestion(
            paper_id=job.paper_id,
            question_id=question.id,
            candidate_id=candidate.id,
            source_order=candidate.source_order,
            question_no=candidate.question_no,
            page_range=candidate.page_range,
            markdown_span=candidate.markdown_span,
            block_ids=candidate.block_ids,
            source_evidence={"review_link": True},
            linked_by_job_id=job.id,
        )
        db.add(relation)
    else:
        relation.question_id = question.id
        relation.source_evidence = {"review_link": True}
    candidate.status = CandidateStatus.duplicate
    candidate.duplicate_of_question_id = question.id
    candidate.duplicate_evidence = {"review_link": True}
    candidate.reviewed_by = identity.user_id
    candidate.reviewed_at = datetime.now(timezone.utc)
    await append_review_audit(
        db,
        candidate=candidate,
        identity=identity,
        action="review.duplicate_linked",
        question_id=question.id,
        paper_id=job.paper_id,
        evidence={"question_id": str(question.id)},
    )
    await db.flush()
    return candidate


async def reject_candidate(
    db: AsyncSession,
    *,
    candidate: QuestionCandidate,
    reason: str,
    identity: Identity,
    bundle_hash: str | None = None,
    content_hash: str | None = None,
) -> QuestionCandidate:
    """拒绝候选题并记录审核原因。"""
    await authorize_review_candidate(db, candidate, identity)
    reason = rejection_advice(reason)
    request = (candidate.split_evidence or {}).get("regeneration") or {}
    if request.get("id") and request.get("status") in {"queued", "running", "completed"}:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Queued repair advice cannot be changed")
    evidence = {**(candidate.split_evidence or {}), "rejection_reason": reason}
    if not request.get("id"):
        evidence.pop("regeneration", None)
    candidate.split_evidence = evidence
    if is_mineru_region_candidate(candidate):
        return await _reject_mineru_candidate(
            db,
            candidate=candidate,
            reason=reason,
            identity=identity,
            bundle_hash=bundle_hash,
            content_hash=content_hash,
        )
    candidate.status = CandidateStatus.rejected
    candidate.reviewed_by = identity.user_id
    candidate.reviewed_at = datetime.now(timezone.utc)
    await append_review_audit(
        db,
        candidate=candidate,
        identity=identity,
        action="review.rejected",
        reason=reason,
    )
    await db.flush()
    return candidate


async def linked_question(
    db: AsyncSession,
    candidate_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Question | None:
    """按候选关联查询已发布的正式题，可选加锁。"""
    statement = (
        select(Question)
        .join(PaperQuestion, PaperQuestion.question_id == Question.id)
        .where(PaperQuestion.candidate_id == candidate_id)
    )
    if for_update:
        statement = statement.with_for_update(of=Question)
    return await db.scalar(statement)


async def append_review_audit(
    db: AsyncSession,
    *,
    candidate: QuestionCandidate,
    identity: Identity,
    action: str,
    changes: dict | None = None,
    evidence: dict | None = None,
    reason: str | None = None,
    question_id: uuid.UUID | None = None,
    paper_id: uuid.UUID | None = None,
) -> None:
    """为候选题写入一条审核审计事件。"""
    db.add(
        AuditEvent(
            entity_type="question_candidate",
            entity_id=candidate.id,
            action=action,
            actor_user_id=identity.user_id,
            actor_role=identity.role.value,
            changes=changes,
            evidence=evidence,
            reason=reason,
            candidate_id=candidate.id,
            import_job_id=candidate.import_job_id,
            question_id=question_id,
            paper_id=paper_id,
        )
    )


def _audit_value(value):
    return value.value if hasattr(value, "value") else value


def _copy_candidate_content(candidate, question, *, figures):
    for field in (
        "question_type",
        "stem_text",
        "options_json",
        "answer_text",
        "analysis_text",
        "solution_text",
        "key_point_text",
        "notes_text",
        "formulas",
        "content_fingerprint",
    ):
        value = (
            getattr(candidate, field, None)
            if field in {"analysis_text", "key_point_text", "notes_text"}
            else getattr(candidate, field)
        )
        if field == "options_json":
            value = options_for_question(candidate, figures)
        setattr(question, field, value)
    question.content_provenance = candidate_content_provenance(candidate)
    question.figures = figures


def _load_bundle_with_context(sync, job, candidate, *, expected_hash):
    """用单次同步读上下文加载并强校验当前材料包，允许复用纯校验证明且结束即释放字节缓存。"""
    from app.services.imports.question_source_bundle_io import SourceMaterialReadContext

    context = SourceMaterialReadContext()
    try:
        return load_current_bundle(sync, job, candidate, expected_hash=expected_hash, context=context)
    finally:
        context.clear()


async def _approve_mineru_candidate(db, *, candidate, job, identity, bundle_hash, content_hash, locked=None):
    assert_review_tokens(candidate, bundle_hash, content_hash)
    blockers = approval_blockers(candidate, human_formula_review=True)
    if blockers:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Candidate content is not ready for approval: " + ", ".join(blockers),
        )

    def _load_bundle(sync) -> list[str]:
        from app.services.questions.zjw_formula_confirmation import require_current_stem_formula_confirmation

        current = locked if locked is not None and locked.matches(sync, job.id, identity=identity) else None
        fresh = current.job if current is not None else sync.get(ImportJob, job.id, populate_existing=True)
        bundle = _load_bundle_with_context(sync, fresh, candidate, expected_hash=bundle_hash)
        if has_relations(getattr(candidate, "figures", None)):
            try:
                match_confirmed_sources(candidate.figures, candidate.split_evidence, bundle)
            except ValueError as exc:
                raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
        require_current_stem_formula_confirmation(sync, fresh, candidate, bundle)
        evidence = candidate.split_evidence or {}
        if (
            bundle.get("source_type") == "zjw_question"
            and ZJW_FORMULA_UNCONFIRMED in (evidence.get("problems") or [])
        ):
            return sorted(zjw_formula_content_asset_ids(bundle, evidence))
        return []

    confirmed_formula_ids = await db.run_sync(_load_bundle)
    evidence = candidate.split_evidence or {}
    approval = evidence.get("system_approval") if valid_system_decision(candidate, job) else evidence.get("human_approval") or {}
    if (
        candidate.status is CandidateStatus.approved
        and approval.get("decision") == "approve"
        and approval.get("content_hash") == content_hash
    ):
        backfill_refreshed = False
        if (
            (job.stage_inputs or {}).get("pipeline_version") == PIPELINE_ZJW_QUESTION
            and isinstance(evidence.get("zjw_solution_backfill"), dict)
        ):
            def _sync_backfilled(sync) -> bool:
                from app.services.zjw.solution_backfill import sync_backfilled_published_question

                current = locked if locked is not None and locked.matches(sync, job.id, identity=identity) else None
                fresh = current.job if current is not None else sync.get(ImportJob, job.id, populate_existing=True)
                _, refreshed = sync_backfilled_published_question(
                    sync, fresh, candidate, actor_user_id=identity.user_id,
                )
                return refreshed

            backfill_refreshed = await db.run_sync(_sync_backfilled)
        # 已通过的单题不再提前建题；重复提交只复核整卷是否可以定稿。
        published_id = evidence.get("published_question_id")
        if published_id:
            question = await db.get(Question, uuid.UUID(str(published_id)))
            paper_row = locked.paper if locked is not None else await db.get(Paper, job.paper_id)
            if question is not None and paper_row is not None and not same_subject(paper_row.subject, question.subject):
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "已发布正式题与试卷学科不一致")
            if question is not None and comparable_content_hash(question, source=candidate) != comparable_content_hash(candidate):
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "Published question content hash conflict")
        await db.run_sync(lambda sync: finalize_reviewed_import(sync, job.id, _locked=locked))
        return await linked_question(db, candidate.id), backfill_refreshed
    granted = human_approval_payload(
        candidate,
        actor_user_id=identity.user_id,
        decision="approve",
        bundle_hash=bundle_hash,
        content_hash=content_hash,
    )
    # 公式分类不在内容哈希中，冻结批准时核对的图片 ID 供定稿使用。
    formula_confirmation = {"confirmed_formula_figure_ids": confirmed_formula_ids} if confirmed_formula_ids else {}
    granted.update(formula_confirmation)

    backfill_needs_refresh = False

    def _approve(sync):
        nonlocal backfill_needs_refresh
        current = locked if locked is not None and locked.matches(sync, job.id, identity=identity) else None
        fresh = current.job if current is not None else locked_review_job(sync, job.id)
        if getattr(fresh, "cancel_requested", False) or fresh.status == ImportJobStatus.cancelled:
            raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Import job is no longer reviewable")
        remember_human_decision(candidate, granted)
        now = datetime.now(timezone.utc)
        candidate.status = CandidateStatus.approved
        candidate.reviewed_by = identity.user_id
        candidate.reviewed_at = now
        sync.flush()
        if (
            (fresh.stage_inputs or {}).get("pipeline_version") == PIPELINE_ZJW_QUESTION
            and isinstance((candidate.split_evidence or {}).get("zjw_solution_backfill"), dict)
        ):
            from app.services.zjw.solution_backfill import sync_backfilled_published_question

            _, backfill_needs_refresh = sync_backfilled_published_question(
                sync, fresh, candidate, actor_user_id=identity.user_id,
            )
        # 整卷全部活动题通过后，由终审一次性建题并登记试卷关系。
        finalization_lock = current.after_candidate_write(sync) if current is not None else None
        finalize_reviewed_import(sync, fresh.id, _locked=finalization_lock)

    await db.run_sync(_approve)
    question = await linked_question(db, candidate.id)
    await append_review_audit(
        db,
        candidate=candidate,
        identity=identity,
        action="review.approved",
        question_id=question.id if question is not None else None,
        paper_id=job.paper_id,
        evidence={"route": "human", "bundle_hash": bundle_hash, "content_hash": content_hash, **formula_confirmation},
    )
    await db.flush()
    return question, backfill_needs_refresh


async def _link_mineru_duplicate(db, *, candidate, question_id, identity, bundle_hash, content_hash):
    assert_review_tokens(candidate, bundle_hash, content_hash)
    question = await db.get(Question, question_id, populate_existing=True)
    if question is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question not found")
    job = await db.get(ImportJob, candidate.import_job_id, populate_existing=True)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    paper = await db.get(Paper, job.paper_id, populate_existing=True)
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    if (job_subject := frozen_job_subject(job.stage_inputs)) and not same_subject(
        paper.subject, job_subject
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "试卷学科与导入任务冻结学科不一致")
    if not same_subject(paper.subject, question.subject):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "不能将候选题关联到其他学科的正式题")
    await db.run_sync(
        lambda sync: _load_bundle_with_context(
            sync, sync.get(ImportJob, candidate.import_job_id, populate_existing=True), candidate, expected_hash=bundle_hash
        )
    )
    evidence = candidate.split_evidence or {}
    approval = evidence.get("human_approval") or {}
    if (
        candidate.status is CandidateStatus.duplicate
        and candidate.duplicate_of_question_id == question.id
        and approval.get("decision") == "duplicate"
        and approval.get("content_hash") == content_hash
    ):
        await db.run_sync(lambda sync: finalize_reviewed_import(sync, candidate.import_job_id))
        return candidate
    granted = human_approval_payload(
        candidate,
        actor_user_id=identity.user_id,
        decision="duplicate",
        bundle_hash=bundle_hash,
        content_hash=content_hash,
    )

    def _link(sync):
        from app.services.imports.question_source_bundle_io import SourceMaterialReadContext

        fresh = locked_review_job(sync, job.id)
        locked_paper = sync.get(Paper, fresh.paper_id, with_for_update=True, populate_existing=True)
        if locked_paper is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
        locked_question = sync.get(Question, question.id, with_for_update=True, populate_existing=True)
        if locked_question is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question not found")
        if (locked_job_subject := frozen_job_subject(fresh.stage_inputs)) and not same_subject(
            locked_paper.subject, locked_job_subject
        ):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "试卷学科与导入任务冻结学科不一致")
        if not same_subject(locked_paper.subject, locked_question.subject):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "不能将候选题关联到其他学科的正式题")
        read_context = SourceMaterialReadContext()
        try:
            try:
                publish_candidate(
                    sync,
                    candidate=candidate,
                    paper_id=fresh.paper_id,
                    job_id=fresh.id,
                    kind="duplicate",
                    embedding_version=None,
                    duplicate_question_id=question.id,
                    duplicate_evidence={"review_link": True, "suggestion_only": False},
                    human_approval=granted,
                    link_relation=False,
                    copy_embedding=False,
                    source_context=read_context,
                )
            except PublishingError as exc:
                raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, str(exc)) from exc
        finally:
            read_context.clear()
        remember_human_decision(candidate, granted)
        candidate.reviewed_by = identity.user_id
        candidate.reviewed_at = datetime.now(timezone.utc)
        finalize_reviewed_import(sync, fresh.id)

    await db.run_sync(_link)
    await append_review_audit(
        db,
        candidate=candidate,
        identity=identity,
        action="review.duplicate_linked",
        question_id=question.id,
        paper_id=job.paper_id,
        evidence={"question_id": str(question.id), "bundle_hash": bundle_hash, "content_hash": content_hash},
    )
    await db.flush()
    return candidate


async def _reject_mineru_candidate(db, *, candidate, reason, identity, bundle_hash, content_hash):
    assert_review_tokens(candidate, bundle_hash, content_hash)
    job = await db.get(ImportJob, candidate.import_job_id, populate_existing=True)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    await db.run_sync(
        lambda sync: _load_bundle_with_context(sync, sync.get(ImportJob, job.id, populate_existing=True), candidate, expected_hash=bundle_hash)
    )
    evidence = dict(candidate.split_evidence or {})
    approval = evidence.get("human_approval") or {}
    if (
        candidate.status is CandidateStatus.rejected
        and approval.get("decision") == "reject"
        and approval.get("content_hash") == content_hash
    ):
        return candidate
    evidence["human_approval"] = {
        "actor_user_id": str(identity.user_id),
        "decision": "reject",
        "bundle_hash": bundle_hash,
        "content_hash": content_hash,
        "candidate_version": candidate.version,
        **({"result_version": candidate.version + 1} if "recognition_review" in evidence else {}),
    }
    candidate.split_evidence = evidence
    candidate.status = CandidateStatus.rejected
    candidate.reviewed_by = identity.user_id
    candidate.reviewed_at = datetime.now(timezone.utc)
    await append_review_audit(
        db,
        candidate=candidate,
        identity=identity,
        action="review.rejected",
        reason=reason,
        evidence={"bundle_hash": bundle_hash, "content_hash": content_hash, "complete": False},
    )
    await db.flush()
    return candidate
