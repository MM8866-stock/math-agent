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
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
    ImportJobStatus,
    ImportSplitWindow,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionFigureReference,
    QuestionSolutionSource,
)
from app.services.imports.status_contracts import ACTIVE_IMPORT_JOB_STATUSES
from app.utils.errors import BusinessError, ErrorCode


@dataclass
class DeletionSummary:
    """删除操作的结果统计：按试卷、任务、产物、候选、题目与文件分类计数。"""
    deleted_papers: int = 0
    deleted_jobs: int = 0
    deleted_artifacts: int = 0
    deleted_candidates: int = 0
    deleted_questions: int = 0
    retained_questions: int = 0
    deleted_files: int = 0

    def to_dict(self):
        """以字典形式返回统计结果，便于接口序列化。"""
        return asdict(self)


# 试卷库直接删除试卷时，审计记在试卷上；按导入任务删除的审计在写入处使用 import.deleted。
_PAPER_DELETED_ACTION = "paper.deleted"
# 已终止且不再由批次调度的历史清单项不应阻止清理被成功结果替代的旧失败任务。
_INACTIVE_BATCH_ITEM_STATUSES = (
    ImportBatchItemStatus.cancelled,
    ImportBatchItemStatus.duplicate,
    ImportBatchItemStatus.skipped,
)


async def delete_job_result(db, job_id: uuid.UUID, *, actor: Identity):
    """管理员删除单个导入任务的产物与结果，提交事务后返回该任务的删除统计。"""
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
    """管理员删除整条导入记录及其重跑子任务与关联文件，运行中的任务会被拒绝。"""
    _require_admin(actor)
    root, paper, jobs = await _lock_job_and_paper(db, job_id)
    if root.status in {ImportJobStatus.queued, ImportJobStatus.running}:
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "Running import cannot be deleted")
    if any(
        job.parent_job_id == root.id
        and job.status in {ImportJobStatus.queued, ImportJobStatus.running}
        for job in jobs
    ):
        raise BusinessError(
            ErrorCode.RESOURCE_IN_USE,
            "A reprocess of this import is still running",
            details={"reason": "import_reprocess_running"},
        )
    # 导入删除只拿掉这一条任务，以及不再被题目引用的产物。已入库题目和同卷的其他导入都
    # 留下；试卷本身到试卷库单独删。但这条任务要是没留下任何结果（导入失败、被放弃），
    # 那张空试卷会跟着一起消失：它不在试卷库里，却会挡住同一个文件重新导入。
    await _raise_if_artifacts_referenced_by_retained_questions(db, [root.id])
    # 题目的 created_by_job_id 是 ON DELETE SET NULL，任务删掉后就找不到归属了，先取出来。
    orphan_question_ids = set(
        (
            await db.scalars(
                select(Question.id).where(Question.created_by_job_id == root.id)
            )
        ).all()
    )
    if paper.current_result_job_id == root.id:
        paper.current_result_job_id = None
    if paper.created_by_job_id == root.id:
        paper.created_by_job_id = None
    await db.flush()
    summary = DeletionSummary(deleted_jobs=1)
    summary.deleted_candidates = await _delete_candidates(db, [root.id])
    artifacts, files = await _delete_artifacts(db, [root.id])
    summary.deleted_artifacts = artifacts
    summary.deleted_files = files
    batch_id = root.batch_id
    await db.delete(root)
    await db.flush()
    dropped_paper = await _drop_paper_left_empty(
        db,
        paper=paper,
        orphan_question_ids=orphan_question_ids,
    )
    if dropped_paper is not None:
        summary.deleted_papers = dropped_paper.deleted_papers
        summary.deleted_questions = dropped_paper.deleted_questions
        summary.retained_questions = dropped_paper.retained_questions
        summary.deleted_files += dropped_paper.deleted_files
    await _append_import_deleted_audit(db, root, actor, summary)
    await _delete_empty_batch(db, batch_id)
    await db.commit()
    return summary


async def delete_paper(db, paper_id: uuid.UUID, *, actor: Identity):
    """按试卷删除：清理它的全部处理结果，保留被其他试卷引用的题目。"""

    _require_admin(actor)
    jobs, paper = await _lock_jobs_and_paper(db, paper_id)
    summary = await _delete_paper_locked(
        db,
        paper=paper,
        jobs=jobs,
        actor=actor,
        action=_PAPER_DELETED_ACTION,
    )
    await db.commit()
    return summary


async def delete_papers(db, paper_ids: list[uuid.UUID], *, actor: Identity):
    """批量删除试卷，逐张独立提交，返回每张的结果。

    试卷库里的试卷都已导入成功，不再因为还有任务在跑而拒绝。
    单张失败不回滚其他已删除的试卷。
    """

    _require_admin(actor)
    results: list[dict] = []
    for paper_id in _unique_paper_ids(paper_ids):
        try:
            jobs, paper = await _lock_jobs_and_paper(db, paper_id)
            summary = await _delete_paper_locked(
                db,
                paper=paper,
                jobs=jobs,
                actor=actor,
                action=_PAPER_DELETED_ACTION,
            )
        except BusinessError as error:
            await db.rollback()
            results.append(_failed_deletion(paper_id, error.code.value, error.message))
            continue
        except IntegrityError:
            await db.rollback()
            results.append(
                _failed_deletion(
                    paper_id,
                    ErrorCode.RESOURCE_IN_USE.value,
                    "Paper is still referenced by retained content",
                )
            )
            continue
        await db.commit()
        results.append(
            {
                "paper_id": str(paper_id),
                "status": "deleted",
                "summary": summary.to_dict(),
            }
        )
    return results


async def delete_historical_results(db, paper_id: uuid.UUID, *, actor: Identity):
    """管理员清理某试卷中除当前结果外的历史导入结果，返回各项删除数量合计。"""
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


async def _delete_paper_locked(db, *, paper, jobs, actor, action: str):
    """删除一张试卷及其全部处理结果；调用方负责提交事务。

    ``action`` 决定审计事件归属：``import.deleted`` 沿用导入中心按任务删除的口径，
    ``paper.deleted`` 用于试卷库直接删除试卷。
    """

    # 导入中心按任务删除时，进行中的任务不能拆掉。试卷库删除的是已经导入成功的试卷，
    # 不拿「还有任务在跑」挡删除。
    if action != _PAPER_DELETED_ACTION and any(
        job.status in {ImportJobStatus.queued, ImportJobStatus.running} for job in jobs
    ):
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "Paper has a running import")
    # 审计要记在创建该试卷的任务上，而该引用随后会被清空，因此先取出来。
    creator_job = next(
        (job for job in jobs if job.id == paper.created_by_job_id),
        None,
    )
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
    # 正式题删除先级联释放原解析引用，候选和封存件均受 RESTRICT 保护。
    deleted, retained = await _delete_unreferenced_questions(db, question_ids, deleting_job_ids=job_ids)
    summary.deleted_questions = deleted
    summary.retained_questions = retained
    await db.flush()
    summary.deleted_candidates = await _delete_candidates(db, job_ids)
    # 先解除试卷对标准 PDF 文件的引用：该文件下一步就可能被删除，而 Paper 行要到
    # 本函数末尾才删除，否则删除 files 会违反 papers_standard_file_id_fkey。
    standard_file_id = paper.standard_file_id
    paper.current_result_job_id = None
    paper.created_by_job_id = None
    paper.standard_file_id = None
    await db.flush()
    artifacts, files = await _delete_artifacts(db, job_ids)
    summary.deleted_artifacts = artifacts
    summary.deleted_files = files
    if action == _PAPER_DELETED_ACTION:
        await _append_paper_deleted_audit(db, paper, actor, summary)
    elif creator_job is not None:
        await _append_import_deleted_audit(db, creator_job, actor, summary)
    batch_ids = {job.batch_id for job in jobs if job.batch_id is not None}
    await db.delete(paper)
    for job in jobs:
        await db.delete(job)
    await db.flush()
    if standard_file_id is not None:
        summary.deleted_files += await _delete_file_if_unreferenced(db, standard_file_id)
    for batch_id in batch_ids:
        await _delete_empty_batch(db, batch_id)
    return summary


async def _drop_paper_left_empty(db, *, paper, orphan_question_ids):
    """删掉最后一个导入任务后，清掉它留下的空试卷。

    只有这张试卷确实什么都没剩下时才动手：没有别的导入任务，也没有任何题目。这类试卷
    来自失败的导入或被放弃的尝试，既不出现在试卷库里，又会挡住同一个文件重新导入。
    返回 None 表示试卷还有内容，保持原样。
    """

    remaining_job_id = await db.scalar(
        select(ImportJob.id).where(ImportJob.paper_id == paper.id).limit(1)
    )
    if remaining_job_id is not None:
        return None
    linked_question_id = await db.scalar(
        select(PaperQuestion.id).where(PaperQuestion.paper_id == paper.id).limit(1)
    )
    if linked_question_id is not None:
        return None
    summary = DeletionSummary(deleted_papers=1)
    if orphan_question_ids:
        summary.deleted_questions, summary.retained_questions = (
            await _delete_unreferenced_questions(db, orphan_question_ids)
        )
    # 先解除试卷对标准 PDF 的引用：该文件下一步就可能被删除，否则会违反
    # papers_standard_file_id_fkey。
    standard_file_id = paper.standard_file_id
    paper.current_result_job_id = None
    paper.created_by_job_id = None
    paper.standard_file_id = None
    await db.flush()
    await db.delete(paper)
    await db.flush()
    if standard_file_id is not None:
        summary.deleted_files = await _delete_file_if_unreferenced(db, standard_file_id)
    return summary


def _unique_paper_ids(paper_ids: list[uuid.UUID]) -> list[uuid.UUID]:
    """按请求顺序去重，避免同一张试卷在批内被处理两次。"""

    seen: set[uuid.UUID] = set()
    ordered: list[uuid.UUID] = []
    for paper_id in paper_ids:
        if paper_id in seen:
            continue
        seen.add(paper_id)
        ordered.append(paper_id)
    return ordered


def _failed_deletion(paper_id: uuid.UUID, code: str, message: str) -> dict:
    return {
        "paper_id": str(paper_id),
        "status": "failed",
        "code": code,
        "message": message,
    }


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
    summaries: dict[uuid.UUID, DeletionSummary] = {}
    for job in active_jobs:
        summary = DeletionSummary(
            deleted_candidates=candidate_counts.get(job.id, 0),
        )
        deleted, retained = await _delete_unreferenced_questions(
            db,
            question_ids_by_job[job.id],
            deleting_job_ids=job_ids,
        )
        summary.deleted_questions = deleted
        summary.retained_questions = retained
        summaries[job.id] = summary
    await db.flush()
    await _remove_candidates(db, job_ids)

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
    return [summaries.get(job.id, DeletionSummary()) for job in jobs]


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
    await _remove_candidates(db, job_ids)
    return count or 0


async def _remove_candidates(db, job_ids):
    try:
        await db.execute(
            delete(QuestionCandidate).where(QuestionCandidate.import_job_id.in_(job_ids))
        )
    except IntegrityError as exc:
        if _constraint_name(exc) != "fk_question_solution_sources_candidate":
            raise
        await db.rollback()
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "原解析仍被正式题引用") from exc


def _solution_references(job_ids):
    # 同时核对两个受保护的外键，历史数据即使归属不一致也不可强删。
    return (
        select(QuestionSolutionSource.question_id)
        .join(QuestionCandidate, QuestionCandidate.id == QuestionSolutionSource.candidate_id)
        .join(ProcessingArtifact, ProcessingArtifact.id == QuestionSolutionSource.artifact_id)
        .where(or_(QuestionCandidate.import_job_id.in_(job_ids), ProcessingArtifact.import_job_id.in_(job_ids)))
    )


def _other_solution_reference(question_id, deleting_job_ids):
    # 仅发布题目时没有 PaperQuestion，另一个任务的来源仍需保留。
    return (
        select(QuestionSolutionSource.id)
        .join(QuestionCandidate, QuestionCandidate.id == QuestionSolutionSource.candidate_id)
        .where(
            QuestionSolutionSource.question_id == question_id,
            QuestionCandidate.import_job_id.not_in(deleting_job_ids),
        ).limit(1)
    )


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
                .union(_solution_references(job_ids))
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
        if (
            await db.scalar(remaining_reference.limit(1)) is not None
            or await db.scalar(_other_solution_reference(question_id, job_ids)) is not None
        ):
            raise BusinessError(
                ErrorCode.RESOURCE_IN_USE,
                "Import artifacts are referenced by retained questions",
            )


async def _delete_artifacts(db, job_ids):
    artifacts = (
        await db.scalars(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id.in_(job_ids)
            )
        )
    ).all()
    file_ids = {artifact.file_id for artifact in artifacts}
    # 切题检查点是这条任务自己的中间态：import_split_windows.job_id 是 ON DELETE
    # CASCADE，result_artifact_id 只指向本任务的 llm_split_checkpoint 产物。先清掉
    # 这些行，否则删产物会撞上 fk_import_split_windows_result_artifact_id_fkey。
    await db.execute(
        delete(ImportSplitWindow).where(ImportSplitWindow.job_id.in_(job_ids))
    )
    try:
        await db.execute(
            delete(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id.in_(job_ids)
            )
        )
    except IntegrityError as exc:
        if _constraint_name(exc) in {
            "fk_question_figure_references_artifact", "fk_question_solution_sources_artifact",
        }:
            await db.rollback()
            raise BusinessError(
                ErrorCode.RESOURCE_IN_USE,
                "Import artifacts are referenced by retained questions",
            ) from exc
        raise
    await db.flush()
    deleted_files = 0
    # 固定文件锁定顺序，避免两个并发删除以不同顺序加锁而相互死锁。
    for file_id in sorted(file_ids, key=str):
        deleted_files += await _delete_file_if_unreferenced(db, file_id)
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


async def _delete_file_if_unreferenced(db, file_id):
    """删除已无任何产物与试卷引用的文件。

    并发删除两份各自持有同一文件最后一个引用的试卷时，双方都可能读到对方尚未提交的
    旧引用而都保留文件。因此先锁定 File 行，再在锁内重查引用。
    """

    file_record = await db.get(File, file_id, with_for_update=True)
    if file_record is None:
        return 0
    artifact_ref = await db.scalar(
        select(ProcessingArtifact.id).where(ProcessingArtifact.file_id == file_id).limit(1)
    )
    paper_ref = await db.scalar(
        select(Paper.id).where(Paper.standard_file_id == file_id).limit(1)
    )
    if artifact_ref is not None or paper_ref is not None:
        return 0
    await db.delete(file_record)
    return 1


async def _delete_unreferenced_questions(db, question_ids, *, deleting_job_ids=()):
    """删除已无试卷引用的题目。

    并发删除两份共享同一题目的试卷时，双方都可能看到对方尚未提交的 paper_questions
    行而各自保留题目。因此按稳定顺序先锁定 Question 行，再在锁内重查引用。锁顺序固定
    可避免两个并发删除相互死锁。
    """

    deleted_count = 0
    retained_count = 0
    for question_id in sorted(question_ids, key=str):
        question = await db.get(Question, question_id, with_for_update=True)
        if question is None:
            continue
        referenced = await db.scalar(
            select(PaperQuestion.id)
            .where(PaperQuestion.question_id == question_id)
            .limit(1)
        )
        if (
            referenced is not None
            or await db.scalar(_other_solution_reference(question_id, deleting_job_ids)) is not None
            or await db.scalar(Question.has_merged_sources(question_id))
        ):
            retained_count += 1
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


async def _append_paper_deleted_audit(db, paper, actor, summary):
    """试卷级删除的审计：主体是试卷本身，删除后仍可按 paper_id 回查。"""

    db.add(
        AuditEvent(
            entity_type="paper",
            entity_id=paper.id,
            action=_PAPER_DELETED_ACTION,
            actor_user_id=actor.user_id,
            actor_role=actor.role.value,
            paper_id=paper.id,
            evidence=summary.to_dict(),
        )
    )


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
    """删除已无任何任务的批次。

    并发删除同一批次下最后两个任务时，双方都可能看到对方尚未提交的任务而都保留批次。
    因此先锁定批次行，再在锁内重查剩余任务。
    """

    if batch_id is None:
        return
    batch = await db.get(ImportBatch, batch_id, with_for_update=True)
    if batch is None:
        return
    remaining = await db.scalar(
        select(ImportJob.id).where(ImportJob.batch_id == batch_id).limit(1)
    )
    manifest = await db.scalar(
        select(ImportBatchItem.id).where(ImportBatchItem.batch_id == batch_id).limit(1)
    )
    if remaining is None and manifest is None:
        await db.delete(batch)


def _delete_file_if_unreferenced_sync(db, file_id: uuid.UUID) -> int:
    file_record = db.get(File, file_id, with_for_update=True)
    if file_record is None:
        return 0
    artifact_ref = db.scalar(
        select(ProcessingArtifact.id).where(ProcessingArtifact.file_id == file_id).limit(1)
    )
    paper_ref = db.scalar(
        select(Paper.id).where(Paper.standard_file_id == file_id).limit(1)
    )
    if artifact_ref is not None or paper_ref is not None:
        return 0
    db.delete(file_record)
    return 1


def _supersede_failed_batch_items_sync(
    db,
    *,
    paper: Paper,
    keep_job: ImportJob | None,
    failed_job_ids: list[uuid.UUID],
) -> list[str]:
    """将已被成功任务覆盖的历史失败批次项转为 awaiting_review/duplicate，解除对旧失败任务的绑定。

    使用 skip_locked 避免在已持 Paper 锁后与批次调度器（batch→item→paper）发生锁序反转死锁；
    非 failed 状态的活动批次项绝不改写。
    """
    keep_job_id = keep_job.id if keep_job is not None else None
    keep_batch_id = keep_job.batch_id if keep_job is not None else None
    conditions = []
    if failed_job_ids:
        conditions.append(ImportBatchItem.job_id.in_(failed_job_ids))
    # 同试卷或同组卷网地址下 job_id 为空的历史失败条目，在成功入库后也一并覆盖，不再滞留失败态。
    conditions.append(ImportBatchItem.paper_id == paper.id)
    if paper.source_provider == "zjw" and paper.source_url:
        conditions.append(ImportBatchItem.canonical_url == paper.source_url)
        conditions.append(ImportBatchItem.source_url == paper.source_url)

    items = list(
        db.scalars(
            select(ImportBatchItem)
            .where(
                ImportBatchItem.status == ImportBatchItemStatus.failed,
                or_(*conditions),
            )
            .order_by(ImportBatchItem.id)
            .with_for_update(skip_locked=True)
        )
    )
    if not items:
        return []

    same_batch_claimed = (
        keep_job_id is not None
        and keep_batch_id is not None
        and db.scalar(
            select(ImportBatchItem.id)
            .where(
                ImportBatchItem.batch_id == keep_batch_id,
                ImportBatchItem.job_id == keep_job_id,
            )
            .limit(1)
        )
        is not None
    )
    updated_ids: list[str] = []
    for item in items:
        if (
            keep_job_id is not None
            and keep_batch_id is not None
            and item.batch_id == keep_batch_id
            and item.job_id in failed_job_ids
            and not same_batch_claimed
        ):
            item.status = ImportBatchItemStatus.awaiting_review
            item.job_id = keep_job_id
            item.paper_id = paper.id
            same_batch_claimed = True
        else:
            item.status = ImportBatchItemStatus.duplicate
            item.job_id = None
            item.paper_id = paper.id
        item.error_code = None
        item.error_detail = None
        item.version += 1
        updated_ids.append(str(item.id))
    if updated_ids:
        db.flush()
    return updated_ids


def prune_superseded_failed_jobs_sync(
    db,
    *,
    paper_id: uuid.UUID,
    keep_job_id: uuid.UUID,
    supersede_batch_items: bool = True,
    delete_empty_batches: bool = True,
    skip_locked_jobs: bool = False,
) -> DeletionSummary:
    """清理同试卷下已无保留引用的历史纯失败记录，避免列表中残留重复失败项。

    严格遵守引用安全：仅覆盖 `status=failed` 的历史批次项并删除未被当前结果、已入库题目、
    保留配图、运行中子任务或活动批次 manifest 指向的失败任务；调用方负责提交事务。
    """
    summary = DeletionSummary()
    paper = db.scalar(select(Paper).where(Paper.id == paper_id).with_for_update())
    if paper is None:
        return summary
    jobs = list(
        db.scalars(
            select(ImportJob)
            .where(ImportJob.paper_id == paper_id)
            .order_by(ImportJob.id)
            .with_for_update(skip_locked=skip_locked_jobs)
        )
    )
    keep_job = next((job for job in jobs if job.id == keep_job_id), None)
    running_parents = {
        job.parent_job_id
        for job in jobs
        if job.parent_job_id is not None
        and job.status in ACTIVE_IMPORT_JOB_STATUSES
    }
    candidates = [
        job
        for job in jobs
        if job.id != keep_job_id
        and job.id != paper.current_result_job_id
        and job.status is ImportJobStatus.failed
        and job.id not in running_parents
    ]
    superseded_batch_item_ids = (
        _supersede_failed_batch_items_sync(
            db,
            paper=paper,
            keep_job=keep_job,
            failed_job_ids=[job.id for job in candidates],
        )
        if supersede_batch_items
        else []
    )
    if not candidates and not superseded_batch_item_ids:
        return summary

    cleaned_ids: list[str] = []
    batch_ids: set[uuid.UUID] = set()
    for failed_job in candidates:
        # 保护仍处于活动状态的批次 manifest、已入库题目与保留配图引用；
        # 已取消/重复/跳过的历史批次项不再阻止清理已被新任务替代的旧失败记录（外键 ON DELETE SET NULL）。
        if (
            db.scalar(
                select(ImportBatchItem.id)
                .where(
                    ImportBatchItem.job_id == failed_job.id,
                    ImportBatchItem.status.notin_(_INACTIVE_BATCH_ITEM_STATUSES),
                )
                .limit(1)
            )
            is not None
        ):
            continue
        if db.scalar(select(PaperQuestion.id).where(PaperQuestion.linked_by_job_id == failed_job.id).limit(1)) is not None:
            continue
        if db.scalar(select(Question.id).where(Question.created_by_job_id == failed_job.id).limit(1)) is not None:
            continue
        has_fig_ref = db.scalar(
            select(QuestionFigureReference.artifact_id)
            .join(ProcessingArtifact, ProcessingArtifact.id == QuestionFigureReference.artifact_id)
            .where(ProcessingArtifact.import_job_id == failed_job.id)
            .limit(1)
        )
        if has_fig_ref is not None or db.scalar(_solution_references([failed_job.id]).limit(1)) is not None:
            continue

        if paper.created_by_job_id == failed_job.id:
            paper.created_by_job_id = keep_job_id

        cand_count = db.scalar(
            select(func.count(QuestionCandidate.id)).where(
                QuestionCandidate.import_job_id == failed_job.id
            )
        ) or 0
        db.execute(
            delete(QuestionCandidate).where(QuestionCandidate.import_job_id == failed_job.id)
        )
        summary.deleted_candidates += cand_count

        artifacts = list(
            db.scalars(
                select(ProcessingArtifact).where(
                    ProcessingArtifact.import_job_id == failed_job.id
                )
            )
        )
        file_ids = {artifact.file_id for artifact in artifacts}
        db.execute(
            delete(ImportSplitWindow).where(ImportSplitWindow.job_id == failed_job.id)
        )
        db.execute(
            delete(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == failed_job.id
            )
        )
        db.flush()
        summary.deleted_artifacts += len(artifacts)
        for file_id in sorted(file_ids, key=str):
            summary.deleted_files += _delete_file_if_unreferenced_sync(db, file_id)

        if failed_job.batch_id is not None:
            batch_ids.add(failed_job.batch_id)
        cleaned_ids.append(str(failed_job.id))
        db.delete(failed_job)
        summary.deleted_jobs += 1

    if cleaned_ids or superseded_batch_item_ids:
        db.flush()
        if delete_empty_batches:
            for batch_id in sorted(batch_ids, key=str):
                batch = db.get(ImportBatch, batch_id, with_for_update=True)
                if batch is None:
                    continue
                rem_job = db.scalar(select(ImportJob.id).where(ImportJob.batch_id == batch_id).limit(1))
                rem_item = db.scalar(select(ImportBatchItem.id).where(ImportBatchItem.batch_id == batch_id).limit(1))
                if rem_job is None and rem_item is None:
                    db.delete(batch)
        db.add(
            AuditEvent(
                entity_type="import_job",
                entity_id=keep_job_id,
                action="import.failed_superseded_cleaned",
                actor_role="system",
                import_job_id=keep_job_id,
                paper_id=paper_id,
                evidence={
                    "cleaned_job_ids": cleaned_ids,
                    "superseded_batch_item_ids": superseded_batch_item_ids,
                    **summary.to_dict(),
                },
            )
        )
    return summary


def _require_admin(actor):
    if actor.role is not UserRole.admin:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Administrator permission required")
