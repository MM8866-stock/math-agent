"""导入、试卷及历史处理结果的引用安全删除。"""

import uuid
from dataclasses import asdict, dataclass

from sqlalchemy import delete, func, select

from app.api.dependencies import Identity, UserRole
from app.models import (
    AuditEvent,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
)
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
    job = await db.scalar(
        select(ImportJob).where(ImportJob.id == job_id).with_for_update()
    )
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    paper = await db.scalar(
        select(Paper).where(Paper.id == job.paper_id).with_for_update()
    )
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    if paper.current_result_job_id == job.id:
        raise BusinessError(ErrorCode.RESULT_IS_CURRENT, "Current result cannot be deleted")
    if job.status in {ImportJobStatus.queued, ImportJobStatus.running}:
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "Running result cannot be deleted")
    if job.status is ImportJobStatus.result_deleted:
        return DeletionSummary()
    summary = DeletionSummary()
    question_ids = set(
        (
            await db.scalars(
                select(PaperQuestion.question_id).where(
                    PaperQuestion.linked_by_job_id == job.id
                )
            )
        ).all()
    )
    question_ids.update(
        (
            await db.scalars(
                select(Question.id).where(Question.created_by_job_id == job.id)
            )
        ).all()
    )
    await db.execute(
        delete(PaperQuestion).where(PaperQuestion.linked_by_job_id == job.id)
    )
    summary.deleted_candidates = await _delete_candidates(db, [job.id])
    artifact_summary = await _delete_artifacts(db, [job.id])
    summary.deleted_artifacts = artifact_summary[0]
    summary.deleted_files = artifact_summary[1]
    deleted, retained = await _delete_unreferenced_questions(db, question_ids)
    summary.deleted_questions = deleted
    summary.retained_questions = retained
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
    await db.commit()
    return summary


async def delete_import(db, job_id: uuid.UUID, *, actor: Identity):
    _require_admin(actor)
    root = await db.scalar(
        select(ImportJob).where(ImportJob.id == job_id).with_for_update()
    )
    if root is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    if root.status in {ImportJobStatus.queued, ImportJobStatus.running}:
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "Running import cannot be deleted")
    paper = await db.scalar(
        select(Paper).where(Paper.id == root.paper_id).with_for_update()
    )
    owns_paper = paper is not None and paper.created_by_job_id == root.id
    if root.status is ImportJobStatus.skipped_duplicate:
        owns_paper = False
    if not owns_paper:
        summary = DeletionSummary(deleted_jobs=1)
        summary.deleted_candidates = await _delete_candidates(db, [root.id])
        artifacts, files = await _delete_artifacts(db, [root.id])
        summary.deleted_artifacts = artifacts
        summary.deleted_files = files
        await _append_import_deleted_audit(db, root, actor, summary)
        batch_id = root.batch_id
        await db.delete(root)
        await db.flush()
        await _delete_empty_batch(db, batch_id)
        await db.commit()
        return summary
    jobs = (
        await db.scalars(
            select(ImportJob)
            .where(ImportJob.paper_id == paper.id)
            .with_for_update()
        )
    ).all()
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
    await db.execute(
        delete(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
    )
    summary = DeletionSummary(deleted_papers=1, deleted_jobs=len(jobs))
    summary.deleted_candidates = await _delete_candidates(db, job_ids)
    artifacts, files = await _delete_artifacts(db, job_ids, protected_paper_id=paper.id)
    summary.deleted_artifacts = artifacts
    summary.deleted_files = files
    standard_file_id = paper.standard_file_id
    paper.current_result_job_id = None
    paper.created_by_job_id = None
    await db.flush()
    await _append_import_deleted_audit(db, root, actor, summary)
    batch_ids = {job.batch_id for job in jobs}
    await db.delete(paper)
    for job in jobs:
        await db.delete(job)
    await db.flush()
    if standard_file_id is not None:
        summary.deleted_files += await _delete_file_if_unreferenced(db, standard_file_id)
    deleted, retained = await _delete_unreferenced_questions(db, question_ids)
    summary.deleted_questions = deleted
    summary.retained_questions = retained
    for batch_id in batch_ids:
        await _delete_empty_batch(db, batch_id)
    await db.commit()
    return summary


async def delete_historical_results(db, paper_id: uuid.UUID, *, actor: Identity):
    _require_admin(actor)
    paper = await db.scalar(
        select(Paper).where(Paper.id == paper_id).with_for_update()
    )
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    job_ids = (
        await db.scalars(
            select(ImportJob.id).where(
                ImportJob.paper_id == paper.id,
                ImportJob.id != paper.current_result_job_id,
                ImportJob.status.notin_(
                    [
                        ImportJobStatus.queued,
                        ImportJobStatus.running,
                        ImportJobStatus.result_deleted,
                    ]
                ),
            )
        )
    ).all()
    totals = DeletionSummary()
    for job_id in job_ids:
        summary = await delete_job_result(db, job_id, actor=actor)
        for field in totals.__dataclass_fields__:
            setattr(totals, field, getattr(totals, field) + getattr(summary, field))
    return totals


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


async def _delete_artifacts(db, job_ids, *, protected_paper_id=None):
    artifacts = (
        await db.scalars(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id.in_(job_ids)
            )
        )
    ).all()
    file_ids = {artifact.file_id for artifact in artifacts}
    await db.execute(
        delete(ProcessingArtifact).where(
            ProcessingArtifact.import_job_id.in_(job_ids)
        )
    )
    await db.flush()
    deleted_files = 0
    for file_id in file_ids:
        deleted_files += await _delete_file_if_unreferenced(
            db,
            file_id,
            protected_paper_id=protected_paper_id,
        )
    return len(artifacts), deleted_files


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
            await db.delete(batch)


def _require_admin(actor):
    if actor.role is not UserRole.admin:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Administrator permission required")
