"""Server-captured takeover authority shared by review selection and finalization.

Only immutable result anchors and execution generations are recorded: no source
text, timestamps, lease heartbeats or candidate edits participate in this fence.
"""
from sqlalchemy import String, and_, cast, func, literal, select
from sqlalchemy.dialects.postgresql import JSONB

from app.models import ImportJob, ImportJobStage, ImportJobStatus, Paper
from app.utils.errors import BusinessError, ErrorCode

SCHEMA = "crop-recovery-authority-v1"


def _processing_snapshot(job=ImportJob):
    other = ImportJob.__table__.alias("crop_recovery_other_jobs")
    states = other.c.stage_states
    # Tokens/operation ids distinguish re-execution even when its final status
    # matches the baseline. Deliberately omit mutable lease/updated_at clocks.
    generations = []
    for stage in (*[stage.value for stage in ImportJobStage], "ai_review"):
        state = states[stage]
        generations.extend((stage, func.jsonb_build_object(
            "status", state["status"].astext,
            "attempt_token", state["attempt_token"].astext,
            "operation_id", state["operation_id"].astext,
        )))
    for key in ("ai_review_recovery", "layout_capacity_recovery"):
        generations.extend((key, states[key]["operation_id"].astext))
    generations.extend(("crop_recovery", other.c.stage_outputs["regions"]["recovery"]["operation_id"].astext))
    value = func.jsonb_build_object(
        "retry_count", other.c.retry_count,
        "status", cast(other.c.status, String),
        "current_stage", cast(other.c.current_stage, String),
        "cancel_requested", other.c.cancel_requested,
        "generations", func.jsonb_build_object(*generations),
    )
    return (
        select(func.coalesce(func.jsonb_object_agg(cast(other.c.id, String), value), cast(literal("{}"), JSONB)))
        .where(other.c.paper_id == job.paper_id, other.c.id != job.id)
        .correlate(ImportJob)
        .scalar_subquery()
    )


def capture(db, job, paper, operation_id):
    """Caller holds job then paper locks; capture once, never repair on read."""
    processing = db.scalar(select(_processing_snapshot()).where(ImportJob.id == job.id))
    return {
        "schema_version": SCHEMA,
        "operation_id": operation_id,
        "retry_count": job.retry_count,
        "paper_id": str(paper.id),
        "paper_result_job_id": str(paper.current_result_job_id) if paper.current_result_job_id else None,
        "paper_version": paper.version,
        "processing": processing,
    }


def authority_clause():
    recovery = ImportJob.stage_outputs["regions"]["recovery"]
    authority = recovery["authority"]
    return and_(
        authority["schema_version"].astext == SCHEMA,
        authority["operation_id"].astext == recovery["operation_id"].astext,
        authority["operation_id"].astext.is_not(None),
        authority["retry_count"].astext == cast(ImportJob.retry_count, String),
        authority["paper_id"].astext == cast(Paper.id, String),
        authority.has_key("paper_result_job_id"),
        authority["paper_result_job_id"].astext.is_not_distinct_from(cast(Paper.current_result_job_id, String)),
        authority["paper_version"].astext == cast(Paper.version, String),
        authority["processing"] == _processing_snapshot(),
    )


def active_draft_clause():
    """The unfinalized takeover must still name exactly its captured baseline."""
    return and_(
        ImportJob.stage_inputs["pipeline_version"].astext == "mineru-region-v1",
        ImportJob.status == ImportJobStatus.awaiting_region_review,
        ImportJob.current_stage == ImportJobStage.awaiting_region_review,
        ImportJob.cancel_requested.is_(False),
        ImportJob.stage_outputs["regions"]["recovery"]["schema_version"].astext == "crop-review-draft-v1",
        ImportJob.stage_outputs["regions"]["recovery"]["policy"].astext == "pdf-draft-v1",
        authority_clause(),
    )


def manual_review_clause():
    """One SQL predicate for the active, confirmed manual content-review gate."""
    regions = ImportJob.stage_outputs["regions"]
    return and_(
        active_draft_clause(),
        regions["manual_bundles"]["active"].astext == "true",
        regions["confirmed_revision"].astext == regions["revision"].astext,
        ImportJob.stage_outputs["workflow"]["phase"].astext == "manual_content_required",
        ImportJob.stage_outputs["question_review"]["status"].astext == "pending",
    )


def assert_current(db, job, *, confirmed=False):
    clause = manual_review_clause() if confirmed else active_draft_clause()
    current = db.scalar(select(ImportJob.id).join(Paper, Paper.id == ImportJob.paper_id)
        .where(ImportJob.id == job.id, clause))
    if current is None:
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "裁剪恢复接管依据已失效，请重新加载当前结果")
