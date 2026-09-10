"""在同一事务中发布候选题或复用已有正式题。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clients.embedding import EMBEDDING_ENCODING_FORMAT
from app.clients.embedding_constants import EMBEDDING_DIMENSION
from app.clients.embedding_validation import is_valid_embedding_vector
from app.models import (
    AuditEvent,
    CandidateStatus,
    ModelBinding,
    PaperQuestion,
    Question,
    QuestionEmbedding,
    QuestionQuality,
)
from app.services.questions.embedding_text import embedding_content_hash
from app.services.questions.figure_references import (
    replace_question_figure_references_sync,
    validate_question_figures_sync,
)


class PublishingError(RuntimeError):
    pass


@dataclass(frozen=True)
class Publication:
    question_id: uuid.UUID | None
    paper_question: PaperQuestion | None


def publish_candidate(
    db: Session,
    *,
    candidate,
    paper_id: uuid.UUID,
    job_id: uuid.UUID,
    kind: str,
    embedding_version: str | None,
    duplicate_question_id: uuid.UUID | None = None,
    duplicate_evidence: dict | None = None,
    review_policy_version: int | None = None,
    link_relation: bool = True,
    copy_embedding: bool = True,
    vector: Sequence[float] | None = None,
) -> Publication:
    if kind == "review_required":
        candidate.status = CandidateStatus.review_required
        candidate.duplicate_evidence = duplicate_evidence
        _audit(db, candidate, paper_id, job_id, "question.review_required", review_policy_version, duplicate_evidence)
        return Publication(None, None)
    if kind == "duplicate":
        if duplicate_question_id is None:
            raise PublishingError("duplicate target is required")
        candidate.status = CandidateStatus.duplicate
        candidate.duplicate_of_question_id = duplicate_question_id
        candidate.duplicate_similarity = (duplicate_evidence or {}).get("similarity")
        candidate.duplicate_evidence = duplicate_evidence
        relation = (
            _paper_question(
                db,
                candidate,
                paper_id,
                job_id,
                duplicate_question_id,
                duplicate_evidence,
            )
            if link_relation
            else None
        )
        _audit(db, candidate, paper_id, job_id, "question.duplicate_routed", review_policy_version, duplicate_evidence, duplicate_question_id)
        return Publication(duplicate_question_id, relation)
    if kind not in {"active", "provisional"}:
        raise PublishingError("unsupported publication kind")

    existing = db.scalar(
        select(PaperQuestion)
        .where(PaperQuestion.candidate_id == candidate.id)
        .with_for_update()
    )
    if existing is not None:
        return Publication(existing.question_id, existing)
    figures = validate_question_figures_sync(
        db,
        candidate.figures,
        import_job_id=candidate.import_job_id,
    )
    question = Question(
        question_type=candidate.question_type,
        stem_text=candidate.stem_text,
        options_json=candidate.options_json,
        answer_text=candidate.answer_text,
        solution_text=candidate.solution_text,
        formulas=candidate.formulas,
        figures=figures,
        content_fingerprint=candidate.content_fingerprint,
        quality_status=QuestionQuality(kind),
        created_by_job_id=job_id,
    )
    db.add(question)
    db.flush()
    replace_question_figure_references_sync(
        db,
        question_id=question.id,
        figures=figures,
    )
    if vector is not None:
        if embedding_version is None:
            raise PublishingError("candidate embedding is unavailable")
        _write_embedding(db, question, vector, embedding_version)
    elif copy_embedding:
        if embedding_version is None:
            raise PublishingError("candidate embedding is unavailable")
        _copy_embedding(db, candidate.id, question.id, embedding_version)
    candidate.status = CandidateStatus.approved
    candidate.duplicate_evidence = {
        **(duplicate_evidence or {}),
        "published_question_id": str(question.id),
    }
    relation = (
        _paper_question(
            db,
            candidate,
            paper_id,
            job_id,
            question.id,
            {"route": kind},
        )
        if link_relation
        else None
    )
    _audit(
        db,
        candidate,
        paper_id,
        job_id,
        "question.published",
        review_policy_version,
        {"route": kind, **(duplicate_evidence or {})},
        question.id,
    )
    return Publication(question.id, relation)


def _write_embedding(db: Session, question, vector: Sequence[float], version: str) -> None:
    values = [float(value) for value in vector]
    if not is_valid_embedding_vector(values, dimension=EMBEDDING_DIMENSION):
        raise PublishingError("publication embedding is invalid")
    existing = db.scalar(
        select(QuestionEmbedding).where(
            QuestionEmbedding.question_id == question.id,
            QuestionEmbedding.embedding_version == version,
        )
    )
    if existing is not None:
        return
    binding = db.scalar(
        select(ModelBinding).where(ModelBinding.embedding_version == version)
    )
    db.add(
        QuestionEmbedding(
            question_id=question.id,
            embedding_model=binding.model_name if binding is not None else "unknown",
            embedding_dimension=EMBEDDING_DIMENSION,
            output_dtype=EMBEDDING_ENCODING_FORMAT,
            embedding_version=version,
            content_hash=embedding_content_hash(
                {
                    "question_type": getattr(
                        question.question_type,
                        "value",
                        question.question_type,
                    ),
                    "stem_text": question.stem_text,
                    "options_json": question.options_json,
                    "formulas": question.formulas,
                }
            ),
            embedding=values,
        )
    )


def _copy_embedding(db: Session, candidate_id: uuid.UUID, question_id: uuid.UUID, version: str) -> None:
    source = db.scalar(
        select(QuestionEmbedding).where(
            QuestionEmbedding.candidate_id == candidate_id,
            QuestionEmbedding.embedding_version == version,
        )
    )
    if source is None:
        raise PublishingError("candidate embedding is unavailable")
    existing = db.scalar(
        select(QuestionEmbedding).where(
            QuestionEmbedding.question_id == question_id,
            QuestionEmbedding.embedding_version == version,
        )
    )
    if existing is None:
        db.add(
            QuestionEmbedding(
                question_id=question_id,
                embedding_model=source.embedding_model,
                embedding_dimension=source.embedding_dimension,
                output_dtype=source.output_dtype,
                embedding_version=source.embedding_version,
                content_hash=source.content_hash,
                embedding=source.embedding,
            )
        )


def _paper_question(db: Session, candidate, paper_id: uuid.UUID, job_id: uuid.UUID, question_id: uuid.UUID, evidence: dict | None) -> PaperQuestion:
    existing = db.scalar(
        select(PaperQuestion)
        .where(
            PaperQuestion.paper_id == paper_id,
            PaperQuestion.source_order == candidate.source_order,
        )
        .with_for_update()
    )
    if existing is not None:
        if existing.candidate_id != candidate.id or existing.question_id != question_id:
            raise PublishingError("paper question source order is already linked")
        return existing
    relation = PaperQuestion(
        paper_id=paper_id,
        question_id=question_id,
        candidate_id=candidate.id,
        source_order=candidate.source_order,
        question_no=candidate.question_no,
        page_range=candidate.page_range,
        markdown_span=candidate.markdown_span,
        block_ids=candidate.block_ids,
        source_evidence=evidence,
        linked_by_job_id=job_id,
    )
    db.add(relation)
    db.flush()
    return relation


def _audit(db: Session, candidate, paper_id, job_id, action, review_policy_version, evidence, question_id=None) -> None:
    db.add(
        AuditEvent(
            entity_type="question_candidate",
            entity_id=candidate.id,
            action=action,
            actor_role="system",
            evidence=evidence,
            import_job_id=job_id,
            candidate_id=candidate.id,
            question_id=question_id,
            paper_id=paper_id,
            review_policy_version=review_policy_version,
        )
    )
