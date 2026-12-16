"""已发布组卷网题次的完整原解析。只引用封存件，不修改候选证据。"""

from __future__ import annotations

import uuid
from typing import Literal

from sqlalchemy import String, and_, cast, func, or_, select
from sqlalchemy.orm import Session

from app.models import (
    AuditEvent,
    CandidateStatus,
    File,
    ImportJob,
    ImportJobStage,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionSolutionSource,
)
from app.services.imports.ai_review_config import uses_solution_locator
from app.services.imports.limits import MAX_ASSET_BYTES
from app.services.imports.query_contracts import active_candidate_clause
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.questions.source_review import is_active_candidate, load_current_bundle
from app.utils.errors import BusinessError, ErrorCode


class _SourceError(Exception):
    def __init__(self, reason: Literal["no_evidence", "ambiguous", "missing_image"]):
        self.reason = reason
        super().__init__(reason)


def annotated_job_clause():
    """仅凭经归属校验的任务快照判断版本，缺图不改变试卷版本。"""
    return and_(
        Paper.source_provider == "zjw",
        ImportJob.paper_id == Paper.id,
        ImportJob.stage_inputs["pipeline_version"].astext == PIPELINE_ZJW_QUESTION,
        ImportJob.stage_inputs["source_edition"].astext == "annotated",
    )


def _publication_ids(candidate_id, job_id, paper_id):
    """只有已建题审计能证明正式题归属；duplicate_routed 可能发生在定稿前。"""
    return select(AuditEvent.question_id).where(
        AuditEvent.entity_type == "question_candidate", AuditEvent.entity_id == candidate_id,
        AuditEvent.action == "question.published", AuditEvent.candidate_id == candidate_id,
        AuditEvent.paper_id == paper_id, AuditEvent.import_job_id == job_id,
        AuditEvent.question_id.is_not(None),
    )


def _merged_publication(question_id, candidate_id, job_id, paper_id):
    # 只有该题次的原建题凭证及其直接归并指针同时匹配，才能复用另一卷的正式题。
    old = Question.__table__.alias("published_question")
    return _publication_ids(candidate_id, job_id, paper_id).join(
        old, old.c.id == AuditEvent.question_id,
    ).where(old.c.merged_into_id == question_id, old.c.created_by_job_id == job_id).correlate_except(
        AuditEvent, old,
    )


def _publication_conflict(question_id, job_id, paper_id):
    # 三处查询都关联外层候选。历史题可缺关系或摘要，但显式凭证不能指向另一题次或题包。
    relation_hash = PaperQuestion.source_evidence["bundle_hash"].astext
    candidate_hash = QuestionCandidate.split_evidence["bundle_hash"].astext
    relation = select(PaperQuestion.id).where(
        PaperQuestion.candidate_id == QuestionCandidate.id,
        or_(
            PaperQuestion.question_id != question_id,
            PaperQuestion.paper_id != paper_id,
            PaperQuestion.linked_by_job_id != job_id,
            PaperQuestion.source_order != QuestionCandidate.source_order,
            func.jsonb_typeof(PaperQuestion.source_evidence).not_in(("object", "null")),
            and_(relation_hash.is_not(None), relation_hash.is_distinct_from(candidate_hash)),
        ),
    ).correlate_except(PaperQuestion)
    old = Question.__table__.alias("audit_question")
    audit = _publication_ids(QuestionCandidate.id, job_id, paper_id).where(
        AuditEvent.question_id != question_id,
        ~select(old.c.id).where(
            old.c.id == AuditEvent.question_id, old.c.merged_into_id == question_id,
            old.c.created_by_job_id == job_id,
        ).correlate_except(old).exists(),
    ).correlate_except(AuditEvent)
    return or_(relation.exists(), audit.exists())


def _verify_target(db: Session, job: ImportJob, candidate: QuestionCandidate, question_id: uuid.UUID):
    question = db.get(Question, question_id)
    paper = db.get(Paper, job.paper_id)
    evidence = candidate.split_evidence
    if (
        question is None or paper is None or paper.source_provider != "zjw"
        or not isinstance(job.stage_inputs, dict)
        or job.stage_inputs.get("pipeline_version") != PIPELINE_ZJW_QUESTION
        or job.stage_inputs.get("source_edition") != "annotated"
        or "recognition_review" in job.stage_inputs
        or candidate.import_job_id != job.id or not is_active_candidate(candidate)
        or not isinstance(evidence, dict) or evidence.get("source_type") != "zjw_question"
        or evidence.get("pipeline_version") != PIPELINE_ZJW_QUESTION
    ):
        raise _SourceError("no_evidence")
    published_ids = {str(question_id)}
    if candidate.status is CandidateStatus.approved:
        if question.created_by_job_id != job.id or evidence.get("published_question_id") not in (None, str(question_id)):
            published_ids.update(str(v) for v in db.scalars(_merged_publication(
                question_id, candidate.id, job.id, job.paper_id,
            )))
        if question.created_by_job_id != job.id and len(published_ids) == 1:
            raise _SourceError("ambiguous")
    elif candidate.status is CandidateStatus.duplicate:
        if candidate.duplicate_of_question_id != question_id:
            raise _SourceError("ambiguous")
    else:
        raise _SourceError("no_evidence")
    if evidence.get("published_question_id") is not None and evidence["published_question_id"] not in published_ids:
        raise _SourceError("ambiguous")


def _verified_source(
    db: Session, job: ImportJob, candidate: QuestionCandidate, question_id: uuid.UUID,
    existing: QuestionSolutionSource | None,
) -> tuple[QuestionSolutionSource, bytes]:
    from app.services.zjw.question_llm import normalize_png, read_zjw_part_bytes

    _verify_target(db, job, candidate, question_id)
    evidence = candidate.split_evidence or {}
    key = evidence.get("question_key")
    digest = evidence.get("bundle_hash")
    if not isinstance(key, str) or not 0 < len(key) <= 64 or not isinstance(digest, str):
        raise _SourceError("no_evidence")
    try:
        bundle = load_current_bundle(db, job, candidate, expected_hash=digest)
        parts = bundle["parts"]
        answers = [part for part in parts if part["part_id"] == "answer"]
        if not answers:
            raise _SourceError("missing_image")
        if len(answers) != 1 or answers[0]["role"] != "answer_solution":
            raise _SourceError("ambiguous")
        part = answers[0]
        if (
            bundle.get("source_type") != "zjw_question"
            or bundle["answer_state"] != "selected" or bundle["solution_state"] != "selected"
            or part.get("kind") not in (None, "answer_render")
        ):
            raise _SourceError("ambiguous")
        if not part.get("image_artifact_id"):
            raise _SourceError("missing_image")
        if evidence["materials"].get("solution_image_sha256") not in (None, part["image_sha256"]):
            raise _SourceError("ambiguous")
        ids = evidence["materials"].get("image_artifact_ids")
        if ids is not None and ids != [item["image_artifact_id"] for item in parts]:
            raise _SourceError("ambiguous")
        artifact_id = uuid.UUID(str(part["image_artifact_id"]))
    except (KeyError, TypeError, ValueError, AttributeError, BusinessError) as exc:
        raise _SourceError("no_evidence") from exc

    values = dict(
        candidate_id=candidate.id, question_id=question_id, artifact_id=artifact_id,
        question_key=key, bundle_hash=digest, image_sha256=part["image_sha256"],
    )
    if existing is not None and any(getattr(existing, field) != value for field, value in values.items()):
        raise _SourceError("ambiguous")
    artifact = db.get(ProcessingArtifact, artifact_id)
    if artifact is None:
        raise _SourceError("missing_image")
    if (
        artifact.stage != ImportJobStage.extracting_questions
        or not isinstance(artifact.artifact_metadata, dict)
        or artifact.artifact_metadata.get("kind") not in (None, "answer_render")
    ):
        raise _SourceError("ambiguous")
    record = db.get(File, artifact.file_id)
    if (
        record is None or record.file_type != "zjw_question_image" or record.mime_type != "image/png"
        or not 0 < record.size_bytes <= MAX_ASSET_BYTES
    ):
        raise _SourceError("missing_image")
    try:
        png = read_zjw_part_bytes(db, job, bundle, "answer")
        if len(png) != record.size_bytes:
            raise _SourceError("missing_image")
        # 读封存件已校验所有权与摘要，另外核对 PNG 的 CRC、结束块及解码。
        normalize_png(png)
    except (ImportStageError, OSError, ValueError) as exc:
        raise _SourceError("missing_image") from exc
    return existing or QuestionSolutionSource(**values), png


def bind_solution_source(
    db: Session, job: ImportJob, candidate: QuestionCandidate, question_id: uuid.UUID,
) -> None:
    """定稿持有任务锁；仅在正式题 ID 已确定的 accepted 集合中调用。"""
    inputs = job.stage_inputs or {}
    strict = uses_solution_locator(inputs)
    if inputs.get("pipeline_version") != PIPELINE_ZJW_QUESTION or inputs.get("source_edition") != "annotated":
        return
    existing, conflict = db.execute(
        select(QuestionSolutionSource, _publication_conflict(question_id, job.id, job.paper_id))
        .select_from(QuestionCandidate)
        .outerjoin(QuestionSolutionSource, QuestionSolutionSource.candidate_id == QuestionCandidate.id)
        .where(QuestionCandidate.id == candidate.id)
    ).one()
    if conflict:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "原解析来源与已发布题目不一致")
    try:
        source, _ = _verified_source(db, job, candidate, question_id, existing)
    except _SourceError as exc:
        if existing is not None or exc.reason == "ambiguous":
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "原解析来源与已发布题目不一致") from None
        if strict:
            raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "无法核验组卷网原解析图片") from None
        # 历史版本允许没有原图的已发布题重入，不建立任何未经核实的引用。
        return
    if existing is None:
        db.add(source)


def published_target_clause():
    published_id = QuestionCandidate.split_evidence["published_question_id"].astext
    image_hash = QuestionCandidate.split_evidence["materials"]["solution_image_sha256"].astext
    merged = _merged_publication(Question.id, QuestionCandidate.id, ImportJob.id, Paper.id).where(
        or_(published_id.is_(None), published_id == cast(AuditEvent.question_id, String)),
    ).exists()
    direct = or_(published_id.is_(None), published_id == cast(Question.id, String))
    return and_(
        active_candidate_clause(),
        or_(image_hash.is_(None), image_hash == QuestionSolutionSource.image_sha256),
        ~_publication_conflict(Question.id, ImportJob.id, Paper.id),
        or_(
            and_(QuestionCandidate.status == CandidateStatus.approved,
                 or_(and_(direct, Question.created_by_job_id == ImportJob.id), merged)),
            and_(QuestionCandidate.status == CandidateStatus.duplicate, direct,
                 QuestionCandidate.duplicate_of_question_id == Question.id),
        ),
    )


def _published_sources(question_id: uuid.UUID):
    return (
        select(QuestionSolutionSource, Paper, QuestionCandidate)
        .select_from(QuestionSolutionSource)
        .join(QuestionCandidate, QuestionCandidate.id == QuestionSolutionSource.candidate_id)
        .join(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .join(Question, Question.id == QuestionSolutionSource.question_id)
        .where(
            QuestionSolutionSource.question_id == question_id,
            annotated_job_clause(),
            published_target_clause(),
        )
    )


async def list_solution_sources(db, question: Question) -> dict:
    rows = await db.execute(
        _published_sources(question.id)
        .with_only_columns(
            QuestionSolutionSource.id, Paper.id.label("paper_id"), Paper.paper_title,
            QuestionCandidate.source_order, QuestionCandidate.question_no,
        )
        .order_by(Paper.paper_title, Paper.id, QuestionCandidate.source_order, QuestionSolutionSource.id)
    )
    items = [dict(row) for row in rows.mappings()]
    # 旧题可能只有建题任务或试卷关系；未定稿的重复建议不能作为公开来源。
    if items:
        return {"has_zjw_annotated_source": True, "items": items}
    linked = select(func.coalesce(PaperQuestion.linked_by_job_id, QuestionCandidate.import_job_id)).outerjoin(
        QuestionCandidate, QuestionCandidate.id == PaperQuestion.candidate_id,
    ).where(
        PaperQuestion.question_id == question.id, PaperQuestion.paper_id == ImportJob.paper_id,
    ).correlate(ImportJob)
    published_duplicate = select(QuestionCandidate.id).where(
        QuestionCandidate.import_job_id == ImportJob.id,
        QuestionCandidate.duplicate_of_question_id == question.id,
        QuestionCandidate.status == CandidateStatus.duplicate,
        active_candidate_clause(),
        ImportJob.stage_outputs["question_review"]["status"].astext == "finalized",
        ImportJob.stage_outputs["question_review"]["publication_only"].astext == "true",
    ).exists()
    annotated = await db.scalar(
        select(ImportJob.id).join(Paper, Paper.id == ImportJob.paper_id)
        .where(
            annotated_job_clause(),
            or_(ImportJob.id == question.created_by_job_id, ImportJob.id.in_(linked), published_duplicate),
        ).limit(1)
    )
    return {"has_zjw_annotated_source": annotated is not None, "items": items}


def read_solution_source(db: Session, question_id: uuid.UUID, source_id: uuid.UUID) -> bytes:
    row = db.execute(
        _published_sources(question_id).add_columns(ImportJob).where(QuestionSolutionSource.id == source_id)
    ).one_or_none()
    if row is not None:
        source, _, candidate, job = row
        try:
            return _verified_source(db, job, candidate, question_id, source)[1]
        except _SourceError:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "原解析图片不存在或不可用") from None
    raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "原解析图片不存在或不可用")


def _historical_target(db: Session, job: ImportJob, candidate: QuestionCandidate) -> uuid.UUID:
    """收集明确的发布凭证；题号、题序和题干相似度均不能证明归属。"""
    evidence = candidate.split_evidence
    if not isinstance(evidence, dict):
        raise _SourceError("no_evidence")
    ids: set[uuid.UUID] = set()
    for relation in db.scalars(select(PaperQuestion).where(PaperQuestion.candidate_id == candidate.id)):
        if (
            relation.paper_id != job.paper_id or relation.linked_by_job_id not in (None, job.id)
            or relation.source_order != candidate.source_order
            or (relation.source_evidence is not None and (
                not isinstance(relation.source_evidence, dict)
                or relation.source_evidence.get("bundle_hash") not in (None, evidence.get("bundle_hash"))
            ))
        ):
            raise _SourceError("ambiguous")
        ids.add(relation.question_id)
    published_id = evidence.get("published_question_id")
    if published_id is not None:
        try:
            ids.add(uuid.UUID(str(published_id)))
        except ValueError as exc:
            raise _SourceError("ambiguous") from exc
    if candidate.status is CandidateStatus.duplicate:
        review = job.stage_outputs.get("question_review") if isinstance(job.stage_outputs, dict) else None
        if (
            isinstance(review, dict) and review.get("status") == "finalized"
            and review.get("publication_only") is True
            and candidate.duplicate_of_question_id is not None
        ):
            ids.add(candidate.duplicate_of_question_id)
        if not ids:
            raise _SourceError("no_evidence")
    publication_ids = db.scalars(_publication_ids(candidate.id, job.id, job.paper_id))
    ids.update(value for value in publication_ids if value is not None)
    if not ids:
        raise _SourceError("no_evidence")
    old = Question.__table__.alias("source_question")
    aliases = dict(db.execute(select(old.c.id, old.c.merged_into_id).where(
        old.c.id.in_(ids), old.c.merged_into_id.is_not(None), old.c.created_by_job_id == job.id,
    )).all())
    ids = {aliases.get(value, value) for value in ids}
    if len(ids) != 1:
        raise _SourceError("ambiguous")
    return ids.pop()


def backfill_solution_sources(db: Session, *, apply: bool = False) -> dict[str, int]:
    """按任务核对历史题次，默认只读。显式写入时复用定稿任务锁，事务由调用方管理。"""
    counts = dict(eligible=0, inserted=0, existing=0, no_evidence=0, ambiguous=0, missing_image=0)
    job_ids = db.scalars(
        select(ImportJob.id).join(Paper, Paper.id == ImportJob.paper_id)
        .where(annotated_job_clause()).order_by(ImportJob.id)
    ).all()
    for job_id in job_ids:
        job = db.get(ImportJob, job_id, with_for_update=apply, populate_existing=True)
        if job is None:
            continue
        candidates = db.scalars(
            select(QuestionCandidate).where(
                QuestionCandidate.import_job_id == job.id,
                QuestionCandidate.status.in_((CandidateStatus.approved, CandidateStatus.duplicate)),
                active_candidate_clause(),
            ).order_by(QuestionCandidate.source_order).execution_options(populate_existing=True)
        )
        for candidate in candidates:
            existing = db.scalar(
                select(QuestionSolutionSource).where(QuestionSolutionSource.candidate_id == candidate.id)
            )
            try:
                question_id = _historical_target(db, job, candidate)
                source, _ = _verified_source(db, job, candidate, question_id, existing)
            except _SourceError as exc:
                counts[exc.reason] += 1
                continue
            if existing is not None:
                counts["existing"] += 1
                continue
            counts["eligible"] += 1
            if apply:
                db.add(source)
                counts["inserted"] += 1
    if apply:
        db.flush()
    return counts
