"""导入、试卷及历史处理结果的引用安全删除。"""

import uuid
from dataclasses import asdict, dataclass

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError

from app.api.dependencies import Identity, UserRole
from app.models import (
    AuditEvent,
    File,
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportJob,
    ImportJobStatus,
    ImportSplitWindow,
    ModelBindingReference,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionFigureReference,
)
from app.services.settings.binding_references import invalidate_and_release_owner, lock_snapshot_scopes
from app.utils.errors import BusinessError, ErrorCode


@dataclass
class DeletionSummary:
    deleted_papers: int = 0
    deleted_jobs: int = 0
    deleted_artifacts: int = 0
    deleted_candidates: int = 0
    deleted_questions: int = 0
    retained_questions: int = 0
    deleted_files: int = 0

    def to_dict(self):
        return asdict(self)


async def delete_job_result(db, job_id: uuid.UUID, *, actor: Identity):
    _require_admin(actor)
    job, paper, _jobs = await _lock_job_and_paper(db, job_id)
    summaries = await _delete_job_results_locked(
        db,
        jobs=[job],
        paper=paper,
        actor=actor,
    )
    await db.commit()
    return summaries[0]


async def delete_import(db, job_id: uuid.UUID, *, actor: Identity):
    _require_admin(actor)
    root, paper, jobs = await _lock_job_and_paper(db, job_id)
    if root.status in {ImportJobStatus.queued, ImportJobStatus.running}:
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "Running import cannot be deleted")
    owns_paper = paper.created_by_job_id == root.id
    if root.status is ImportJobStatus.skipped_duplicate:
        owns_paper = False
    if not owns_paper:
        if paper.current_result_job_id == root.id:
            raise BusinessError(
                ErrorCode.RESULT_IS_CURRENT,
                "Current result cannot be deleted",
            )
        await _raise_if_artifacts_referenced_by_retained_questions(db, [root.id])
        summary = DeletionSummary(deleted_jobs=1)
        summary.deleted_candidates = await _delete_candidates(db, [root.id])
        artifacts, files = await _delete_artifacts(db, [root.id])
        summary.deleted_artifacts = artifacts
        summary.deleted_files = files
        await _append_import_deleted_audit(db, root, actor, summary)
        batch_id = root.batch_id
        await _release_job_references(db, [root.id])
        await db.delete(root)
        await db.flush()
        await _delete_empty_batch(db, batch_id)
        await db.commit()
        return summary
    if any(job.status in {ImportJobStatus.queued, ImportJobStatus.running} for job in jobs):
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "Paper has a running import")
    job_ids = [job.id for job in jobs]
    question_ids = set(
        (
            await db.scalars(
                select(PaperQuestion.question_id).where(
                    PaperQuestion.paper_id == paper.id
                )
            )
        ).all()
    )
    question_ids.update(
        (
            await db.scalars(
                select(Question.id).where(Question.created_by_job_id.in_(job_ids))
            )
        ).all()
    )
    await _raise_if_artifacts_referenced_by_retained_questions(
        db,
        job_ids,
        removable_question_ids=question_ids,
        deleted_paper_id=paper.id,
    )
    await db.execute(
        delete(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
    )
    summary = DeletionSummary(deleted_papers=1, deleted_jobs=len(jobs))
    summary.deleted_candidates = await _delete_candidates(db, job_ids)
    deleted, retained = await _delete_unreferenced_questions(db, question_ids)
    summary.deleted_questions = deleted
    summary.retained_questions = retained
    await db.flush()
    # The Paper FK still exists until the later flush. Keep its standard PDF
    # here; the explicit cleanup after deleting the paper removes it safely.
    artifacts, files = await _delete_artifacts(db, job_ids)
    summary.deleted_artifacts = artifacts
    summary.deleted_files = files
    standard_file_id = paper.standard_file_id
    paper.current_result_job_id = None
    paper.created_by_job_id = None
    await db.flush()
    await _append_import_deleted_audit(db, root, actor, summary)
    batch_ids = {job.batch_id for job in jobs}
    # 释放引用会触发查询与 autoflush；必须先于删除试卷执行，否则 autoflush 会在
    # import_jobs 仍引用 papers 时提前发出 DELETE 并违反外键。
    await _release_job_references(db, job_ids)
    await db.delete(paper)
    for job in jobs:
        await db.delete(job)
    await db.flush()
    if standard_file_id is not None:
        summary.deleted_files += await _delete_file_if_unreferenced(db, standard_file_id)
    for batch_id in batch_ids:
        await _delete_empty_batch(db, batch_id)
    await db.commit()
    return summary


async def delete_historical_results(db, paper_id: uuid.UUID, *, actor: Identity):
    _require_admin(actor)
    all_jobs, paper = await _lock_jobs_and_paper(db, paper_id)
    jobs = [
        job
        for job in sorted(all_jobs, key=lambda item: (item.created_at, item.id))
        if job.id != paper.current_result_job_id
        and job.status
        not in {
            ImportJobStatus.queued,
            ImportJobStatus.running,
            ImportJobStatus.result_deleted,
        }
    ]
    summaries = await _delete_job_results_locked(
        db,
        jobs=jobs,
        paper=paper,
        actor=actor,
    )
    totals = DeletionSummary()
    for summary in summaries:
        for field in totals.__dataclass_fields__:
            setattr(totals, field, getattr(totals, field) + getattr(summary, field))
    await db.commit()
    return totals


async def _lock_job_and_paper(db, job_id):
    paper_id = await db.scalar(
        select(ImportJob.paper_id).where(ImportJob.id == job_id)
    )
    if paper_id is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    jobs, paper = await _lock_jobs_and_paper(db, paper_id)
    job = next((item for item in jobs if item.id == job_id), None)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    return job, paper, jobs


async def _lock_jobs_and_paper(db, paper_id):
    # Configuration -> batch -> job -> paper is shared with import creation and
    # discovery. Include both selectable purposes to fence a concurrent resplit
    # adding its LLM reference between this read and the locked job re-scan.
    peeked = list(await db.scalars(select(ImportJob).where(ImportJob.paper_id == paper_id)))
    job_ids = [job.id for job in peeked]
    batch_ids = {job.batch_id for job in peeked}
    snapshots = [job.stage_inputs[key] for job in peeked
                 for key in ("embedding_binding_snapshot", "llm_binding_snapshot")
                 if isinstance((job.stage_inputs or {}).get(key), dict)]
    reference_binding_ids = await db.scalars(select(ModelBindingReference.binding_id).where(or_(
        (ModelBindingReference.owner_type == "import_job") & ModelBindingReference.owner_id.in_(job_ids),
        (ModelBindingReference.owner_type == "import_batch") & ModelBindingReference.owner_id.in_(batch_ids),
    )))
    snapshots.extend({"binding_id": str(binding_id)} for binding_id in reference_binding_ids)
    await db.run_sync(lambda session: lock_snapshot_scopes(session, snapshots,
        extra_purposes=["llm_analyzer", "question_embedding"]))
    await db.scalars(select(ImportBatch).where(ImportBatch.id.in_(batch_ids))
                     .order_by(ImportBatch.id).with_for_update())
    jobs = list(
        await db.scalars(
            select(ImportJob)
            .where(ImportJob.paper_id == paper_id)
            .order_by(ImportJob.id)
            .with_for_update()
        )
    )
    paper = await db.scalar(
        select(Paper).where(Paper.id == paper_id).with_for_update()
    )
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    # A reprocess creator can commit a child after the first Job scan while it
    # is waiting on the same Paper lock. Re-scan after Paper is locked so the
    # delete path cannot operate on a stale job set and hit an FK error.
    jobs = list(
        await db.scalars(
            select(ImportJob)
            .where(ImportJob.paper_id == paper_id)
            .order_by(ImportJob.id)
            .with_for_update()
        )
    )
    return jobs, paper


async def _delete_job_results_locked(db, *, jobs, paper, actor):
    if not jobs:
        return []
    for job in jobs:
        if paper.current_result_job_id == job.id:
            raise BusinessError(
                ErrorCode.RESULT_IS_CURRENT,
                "Current result cannot be deleted",
            )
        if job.status in {ImportJobStatus.queued, ImportJobStatus.running}:
            raise BusinessError(
                ErrorCode.RESOURCE_IN_USE,
                "Running result cannot be deleted",
            )

    active_jobs = [
        job for job in jobs if job.status is not ImportJobStatus.result_deleted
    ]
    if not active_jobs:
        return [DeletionSummary() for _job in jobs]
    job_ids = [job.id for job in active_jobs]
    question_ids_by_job = {
        job.id: await _result_question_ids(db, job.id) for job in active_jobs
    }
    removable_question_ids = set().union(*question_ids_by_job.values())
    await _raise_if_artifacts_referenced_by_retained_questions(
        db,
        job_ids,
        removable_question_ids=removable_question_ids,
        deleted_link_job_ids=job_ids,
    )
    candidate_counts = dict(
        (
            await db.execute(
                select(
                    QuestionCandidate.import_job_id,
                    func.count(QuestionCandidate.id),
                )
                .where(QuestionCandidate.import_job_id.in_(job_ids))
                .group_by(QuestionCandidate.import_job_id)
            )
        ).all()
    )
    await db.execute(
        delete(PaperQuestion).where(PaperQuestion.linked_by_job_id.in_(job_ids))
    )
    await db.execute(
        delete(QuestionCandidate).where(QuestionCandidate.import_job_id.in_(job_ids))
    )

    summaries: dict[uuid.UUID, DeletionSummary] = {}
    for job in active_jobs:
        summary = DeletionSummary(
            deleted_candidates=candidate_counts.get(job.id, 0),
        )
        deleted, retained = await _delete_unreferenced_questions(
            db,
            question_ids_by_job[job.id],
        )
        summary.deleted_questions = deleted
        summary.retained_questions = retained
        summaries[job.id] = summary
    await db.flush()

    for job in active_jobs:
        summary = summaries[job.id]
        summary.deleted_artifacts, summary.deleted_files = await _delete_artifacts(
            db,
            [job.id],
        )
        job.status = ImportJobStatus.result_deleted
        job.stage_inputs = {}
        job.stage_states = {}
        job.stage_outputs = {}
        job.error_code = None
        job.error_detail = None
        job.celery_task_id = None
        db.add(
            AuditEvent(
                entity_type="import_job",
                entity_id=job.id,
                action="import.result_deleted",
                actor_user_id=actor.user_id,
                actor_role=actor.role.value,
                import_job_id=job.id,
                paper_id=paper.id,
                evidence=summary.to_dict(),
            )
        )
    await _release_job_references(db, job_ids)
    return [summaries.get(job.id, DeletionSummary()) for job in jobs]


async def _release_job_references(db, job_ids: list[uuid.UUID]) -> None:
    if not job_ids:
        return

    def _release(session) -> None:
        for job_id in job_ids:
            invalidate_and_release_owner(
                session,
                owner_type="import_job",
                owner_id=job_id,
                reason="deleted",
            )

    await db.run_sync(_release)


async def _result_question_ids(db, job_id):
    question_ids = set(
        (
            await db.scalars(
                select(PaperQuestion.question_id).where(
                    PaperQuestion.linked_by_job_id == job_id
                )
            )
        ).all()
    )
    question_ids.update(
        (
            await db.scalars(
                select(Question.id).where(Question.created_by_job_id == job_id)
            )
        ).all()
    )
    return question_ids


async def _delete_candidates(db, job_ids):
    count = await db.scalar(
        select(func.count(QuestionCandidate.id)).where(
            QuestionCandidate.import_job_id.in_(job_ids)
        )
    )
    await db.execute(
        delete(QuestionCandidate).where(QuestionCandidate.import_job_id.in_(job_ids))
    )
    return count or 0


async def _raise_if_artifacts_referenced_by_retained_questions(
    db,
    job_ids,
    *,
    removable_question_ids=(),
    deleted_link_job_ids=(),
    deleted_paper_id=None,
):
    referenced_question_ids = set(
        (
            await db.scalars(
                select(QuestionFigureReference.question_id)
                .join(
                    ProcessingArtifact,
                    ProcessingArtifact.id == QuestionFigureReference.artifact_id,
                )
                .where(ProcessingArtifact.import_job_id.in_(job_ids))
                .distinct()
            )
        ).all()
    )
    if not referenced_question_ids:
        return

    removable_question_ids = set(removable_question_ids)
    for question_id in referenced_question_ids:
        if question_id not in removable_question_ids:
            raise BusinessError(
                ErrorCode.RESOURCE_IN_USE,
                "Import artifacts are referenced by retained questions",
            )
        remaining_reference = select(PaperQuestion.id).where(
            PaperQuestion.question_id == question_id
        )
        if deleted_link_job_ids:
            remaining_reference = remaining_reference.where(
                or_(
                    PaperQuestion.linked_by_job_id.is_(None),
                    PaperQuestion.linked_by_job_id.notin_(deleted_link_job_ids),
                )
            )
        if deleted_paper_id is not None:
            remaining_reference = remaining_reference.where(
                PaperQuestion.paper_id != deleted_paper_id
            )
        if await db.scalar(remaining_reference.limit(1)) is not None:
            raise BusinessError(
                ErrorCode.RESOURCE_IN_USE,
                "Import artifacts are referenced by retained questions",
            )


async def _delete_artifacts(db, job_ids, *, protected_paper_id=None):
    # Checkpoints are result references, unlike the independent production
    # spend ledger. Remove these FK owners before deleting their artifacts.
    await db.execute(delete(ImportSplitWindow).where(ImportSplitWindow.job_id.in_(job_ids)))
    artifacts = (
        await db.scalars(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id.in_(job_ids)
            )
        )
    ).all()
    file_ids = {artifact.file_id for artifact in artifacts}
    try:
        await db.execute(
            delete(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id.in_(job_ids)
            )
        )
    except IntegrityError as exc:
        if _constraint_name(exc) == "fk_question_figure_references_artifact":
            await db.rollback()
            raise BusinessError(
                ErrorCode.RESOURCE_IN_USE,
                "Import artifacts are referenced by retained questions",
            ) from exc
        raise
    await db.flush()
    deleted_files = 0
    for file_id in file_ids:
        deleted_files += await _delete_file_if_unreferenced(
            db,
            file_id,
            protected_paper_id=protected_paper_id,
        )
    return len(artifacts), deleted_files


def _constraint_name(error):
    candidates = [error.orig, getattr(error.orig, "__cause__", None)]
    for candidate in candidates:
        if candidate is None:
            continue
        direct = getattr(candidate, "constraint_name", None)
        if direct:
            return direct
        diagnostic = getattr(candidate, "diag", None)
        diagnostic_name = getattr(diagnostic, "constraint_name", None)
        if diagnostic_name:
            return diagnostic_name
    return None


async def _delete_file_if_unreferenced(db, file_id, *, protected_paper_id=None):
    artifact_ref = await db.scalar(
        select(ProcessingArtifact.id).where(ProcessingArtifact.file_id == file_id).limit(1)
    )
    paper_statement = select(Paper.id).where(Paper.standard_file_id == file_id)
    if protected_paper_id is not None:
        paper_statement = paper_statement.where(Paper.id != protected_paper_id)
    paper_ref = await db.scalar(paper_statement.limit(1))
    if artifact_ref is not None or paper_ref is not None:
        return 0
    file_record = await db.get(File, file_id)
    if file_record is None:
        return 0
    await db.delete(file_record)
    return 1


async def _delete_unreferenced_questions(db, question_ids):
    deleted_count = 0
    retained_count = 0
    for question_id in question_ids:
        referenced = await db.scalar(
            select(PaperQuestion.id)
            .where(PaperQuestion.question_id == question_id)
            .limit(1)
        )
        if referenced is not None:
            retained_count += 1
            continue
        question = await db.get(Question, question_id)
        if question is None:
            continue
        candidates = (
            await db.scalars(
                select(QuestionCandidate).where(
                    QuestionCandidate.duplicate_of_question_id == question_id
                )
            )
        ).all()
        for candidate in candidates:
            evidence = dict(candidate.duplicate_evidence or {})
            evidence["deleted_question_id"] = str(question_id)
            candidate.duplicate_evidence = evidence
            candidate.duplicate_of_question_id = None
        await db.delete(question)
        deleted_count += 1
    return deleted_count, retained_count


async def _append_import_deleted_audit(db, job, actor, summary):
    db.add(
        AuditEvent(
            entity_type="import_job",
            entity_id=job.id,
            action="import.deleted",
            actor_user_id=actor.user_id,
            actor_role=actor.role.value,
            import_job_id=job.id,
            paper_id=job.paper_id,
            evidence=summary.to_dict(),
        )
    )


async def _delete_empty_batch(db, batch_id):
    remaining = await db.scalar(
        select(ImportJob.id).where(ImportJob.batch_id == batch_id).limit(1)
    )
    if remaining is None:
        batch = await db.get(ImportBatch, batch_id)
        if batch is not None:
            if batch.source == "zjw" and batch.discovery_status in {
                ImportBatchDiscoveryStatus.pending, ImportBatchDiscoveryStatus.running,
                ImportBatchDiscoveryStatus.paused,
            }:
                return
            await db.run_sync(lambda session: invalidate_and_release_owner(session,
                owner_type="import_batch", owner_id=batch_id, reason="deleted"))
            await db.delete(batch)


def _require_admin(actor):
    if actor.role is not UserRole.admin:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Administrator permission required")
