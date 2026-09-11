"""按 ImportJob 阶段调度新导入流水线。"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import uuid

from sqlalchemy import delete

from app.models import AuditEvent, ImportJobStage, ImportJobStatus, ImportJobType, Paper, PaperQuestion, Question, QuestionCandidate
from app.services.imports.stages.embed import run_embedding
from app.services.imports.stages.mineru import run_mineru
from app.services.imports.stages.prepare_pdf import prepare_standard_pdf
from app.services.imports.stages.route import run_route
from app.services.imports.stages.split import run_split
from app.services.settings.binding_references import (
    invalidate_and_release_owner,
    release_owner_reference,
    lock_import_job_scope,
)

STAGE_ORDER = ("preparing_pdf", "mineru", "splitting", "embedding", "deduplicating", "routing")
_RUNNERS = {"preparing_pdf": prepare_standard_pdf, "mineru": run_mineru, "splitting": run_split, "embedding": run_embedding, "routing": run_route}


def next_stage(stage: str | None, *, status: str | None = None) -> str | None:
    if status in {"succeeded", "cancelled", "failed", "skipped_duplicate"}:
        return None
    if stage is None:
        return STAGE_ORDER[0]
    try:
        return STAGE_ORDER[STAGE_ORDER.index(stage) + 1]
    except (ValueError, IndexError):
        return None


def run_import_job(db, job_id: uuid.UUID) -> bool:
    """Run at most one stage; caller queues another job only after return."""
    job = lock_import_job_scope(db, job_id)
    if job is None or job.status in {ImportJobStatus.succeeded, ImportJobStatus.cancelled, ImportJobStatus.skipped_duplicate, ImportJobStatus.failed, ImportJobStatus.result_deleted}:
        db.commit()
        return False
    if job.cancel_requested:
        _cancel(db, job)
        db.commit()
        return False
    stage = job.current_stage.value if job.current_stage else "preparing_pdf"
    if stage == "deduplicating":
        _complete_deduplicating(db, job)
        db.commit()
        return True
    db.commit()
    _RUNNERS[stage](db, job_id)
    job = lock_import_job_scope(db, job_id)
    if job is None or job.status in {ImportJobStatus.failed, ImportJobStatus.cancelled}:
        db.commit()
        return False
    if job.current_stage == ImportJobStage.routing and (job.stage_states or {}).get("routing", {}).get("status") == "succeeded":
        _finalize(db, job)
        db.commit()
        return False
    db.commit()
    return True


def _complete_deduplicating(db, job):
    states = dict(job.stage_states or {})
    states["deduplicating"] = {"status": "succeeded", "progress": 1.0, "finished_at": datetime.now(timezone.utc).isoformat(), "error": None}
    job.stage_states = states
    job.current_stage = ImportJobStage.routing
    job.progress = max(job.progress, Decimal("0.7200"))
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.deduplicating_succeeded", actor_role="system", import_job_id=job.id, paper_id=job.paper_id))


def _finalize(db, job):
    paper = db.get(Paper, job.paper_id, with_for_update=True)
    if paper is None:
        raise RuntimeError("import paper is unavailable")
    pending = _pending_relations(db, job)
    db.execute(delete(PaperQuestion).where(PaperQuestion.paper_id == paper.id, PaperQuestion.linked_by_job_id.is_distinct_from(job.id)))
    for candidate, question in pending:
        db.add(
            PaperQuestion(
                paper_id=paper.id,
                question_id=question.id,
                candidate_id=candidate.id,
                source_order=candidate.source_order,
                question_no=candidate.question_no,
                page_range=candidate.page_range,
                markdown_span=candidate.markdown_span,
                block_ids=candidate.block_ids,
                source_evidence={"route": "reprocess"},
                linked_by_job_id=job.id,
            )
        )
    paper.current_result_job_id = job.id
    job.status = ImportJobStatus.succeeded
    job.finished_at = datetime.now(timezone.utc)
    job.progress = 1
    release_owner_reference(
        db,
        owner_type="import_job",
        owner_id=job.id,
        reason="completed",
    )
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.result_switched", actor_role="system", import_job_id=job.id, paper_id=paper.id))


def _pending_relations(db, job):
    if job.job_type is ImportJobType.initial_import:
        return []
    routing = (job.stage_outputs or {}).get("routing")
    raw_relations = routing.get("relations") if isinstance(routing, dict) else None
    if not isinstance(raw_relations, list):
        raise RuntimeError("reprocess routing relations are unavailable")
    pending = []
    for item in raw_relations:
        try:
            candidate_id = uuid.UUID(item["candidate_id"])
            question_id = uuid.UUID(item["question_id"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("reprocess routing relation is invalid") from exc
        candidate = db.get(QuestionCandidate, candidate_id, with_for_update=True)
        question = db.get(Question, question_id, with_for_update=True)
        if (
            candidate is None
            or candidate.import_job_id != job.id
            or question is None
        ):
            raise RuntimeError("reprocess routing relation is invalid")
        pending.append((candidate, question))
    return pending


def _cancel(db, job):
    job.status = ImportJobStatus.cancelled
    job.finished_at = datetime.now(timezone.utc)
    invalidate_and_release_owner(
        db,
        owner_type="import_job",
        owner_id=job.id,
        reason="cancelled",
    )
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.cancelled", actor_role="system", import_job_id=job.id, paper_id=job.paper_id))
