"""Deletion remains atomic when question figures reference import artifacts."""

import asyncio
import uuid

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.api.dependencies import Identity, UserRole
from app.models import (
    AuditEvent,
    CandidateStatus,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionFigureReference,
    QuestionQuality,
    QuestionType,
)
from app.services.imports import deletion as deletion_service
from app.services.imports.deletion import (
    delete_historical_results,
    delete_import,
    delete_job_result,
)
from app.services.imports import reprocessing as reprocessing_service
from app.services.imports import submission as submission_service
from app.services.imports.files import StoredUpload
from app.services.imports.reprocessing import (
    _lock_reprocess_jobs,
    create_reprocess_job,
)
from app.services.imports.submission import (
    LocalPdfMetadata,
    _create_duplicate_submission,
)
from app.services.questions.review import candidate_for_mutation
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TestSessionLocal, USER_ID


ADMIN = Identity(user_id=USER_ID, role=UserRole.admin)


async def _paper_with_current_job(db_session, *, title):
    batch = ImportBatch(
        created_by=USER_ID,
        source="local_upload",
        input_payload={},
    )
    paper = Paper(
        paper_title=title,
        source_provider="local_upload",
        source_external_id=uuid.uuid4().hex,
    )
    db_session.add_all([batch, paper])
    await db_session.flush()
    current = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
        current_stage=ImportJobStage.routing,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    db_session.add(current)
    await db_session.flush()
    paper.created_by_job_id = current.id
    paper.current_result_job_id = current.id
    await db_session.flush()
    return batch, paper, current


async def _historical_job(db_session, *, batch, paper, parent):
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.resplit,
        parent_job_id=parent.id,
        status=ImportJobStatus.succeeded,
        current_stage=ImportJobStage.routing,
        stage_inputs={"marker": uuid.uuid4().hex},
        stage_states={"routing": {"status": "succeeded"}},
        stage_outputs={"routing": {"candidate_count": 1}},
    )
    db_session.add(job)
    await db_session.flush()
    return job


async def _image_artifact(db_session, job):
    marker = uuid.uuid4().hex
    file_record = File(
        storage_key=f"artifacts/{marker}.png",
        original_filename=f"{marker}.png",
        mime_type="image/png",
        size_bytes=8,
        sha256=marker.ljust(64, "0"),
        file_type="artifact",
    )
    db_session.add(file_record)
    await db_session.flush()
    artifact = ProcessingArtifact(
        import_job_id=job.id,
        file_id=file_record.id,
        stage=ImportJobStage.mineru,
        artifact_type="mineru_image",
        artifact_version=f"1:{marker}",
        checksum=file_record.sha256,
    )
    db_session.add(artifact)
    await db_session.flush()
    return file_record, artifact


def _question(*, created_by_job_id, artifact, stem):
    return Question(
        question_type=QuestionType.subjective,
        stem_text=stem,
        figures=[{"artifact_id": str(artifact.id), "path": "figure.png"}],
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        quality_status=QuestionQuality.active,
        created_by_job_id=created_by_job_id,
    )


async def _add_reference(db_session, *, question, artifact):
    db_session.add(
        QuestionFigureReference(
            question_id=question.id,
            position=0,
            artifact_id=artifact.id,
            path="figure.png",
        )
    )
    await db_session.flush()


@pytest.mark.asyncio
async def test_delete_import_removes_figure_used_only_by_target_paper(db_session):
    _, paper, current = await _paper_with_current_job(
        db_session,
        title="仅目标试卷引用题图",
    )
    file_record, artifact = await _image_artifact(db_session, current)
    question = _question(
        created_by_job_id=current.id,
        artifact=artifact,
        stem="仅目标试卷持有的题图",
    )
    db_session.add(question)
    await db_session.flush()
    await _add_reference(db_session, question=question, artifact=artifact)
    db_session.add(
        PaperQuestion(
            paper_id=paper.id,
            question_id=question.id,
            source_order=1,
            linked_by_job_id=current.id,
        )
    )
    await db_session.flush()
    paper_id = paper.id
    job_id = current.id
    question_id = question.id
    artifact_id = artifact.id
    file_id = file_record.id

    summary = await delete_import(db_session, job_id, actor=ADMIN)

    assert summary.deleted_papers == 1
    assert summary.deleted_questions == 1
    assert summary.deleted_artifacts == 1
    assert await db_session.get(Paper, paper_id) is None
    assert await db_session.get(Question, question_id) is None
    assert await db_session.get(ProcessingArtifact, artifact_id) is None
    assert await db_session.get(File, file_id) is None


@pytest.mark.asyncio
async def test_delete_non_owner_job_rejects_retained_question_figure(db_session):
    batch, paper, current = await _paper_with_current_job(
        db_session,
        title="非 owner 历史题图",
    )
    historical = await _historical_job(
        db_session,
        batch=batch,
        paper=paper,
        parent=current,
    )
    file_record, artifact = await _image_artifact(db_session, historical)
    question = _question(
        created_by_job_id=current.id,
        artifact=artifact,
        stem="当前结果引用非 owner job 题图",
    )
    db_session.add(question)
    await db_session.flush()
    await _add_reference(db_session, question=question, artifact=artifact)
    db_session.add(
        PaperQuestion(
            paper_id=paper.id,
            question_id=question.id,
            source_order=1,
            linked_by_job_id=current.id,
        )
    )
    await db_session.flush()
    historical_id = historical.id
    artifact_id = artifact.id
    file_id = file_record.id

    with pytest.raises(BusinessError) as caught:
        await delete_import(db_session, historical_id, actor=ADMIN)

    assert caught.value.code is ErrorCode.RESOURCE_IN_USE
    assert (await db_session.get(ImportJob, historical_id)).status is ImportJobStatus.succeeded
    assert await db_session.get(ProcessingArtifact, artifact_id) is not None
    assert await db_session.get(File, file_id) is not None


@pytest.mark.asyncio
async def test_delete_historical_results_is_atomic_when_later_job_is_protected(
    db_session,
):
    batch, paper, current = await _paper_with_current_job(
        db_session,
        title="批量历史删除原子性",
    )
    first = await _historical_job(
        db_session,
        batch=batch,
        paper=paper,
        parent=current,
    )
    second = await _historical_job(
        db_session,
        batch=batch,
        paper=paper,
        parent=first,
    )
    _, first_artifact = await _image_artifact(db_session, first)
    _, second_artifact = await _image_artifact(db_session, second)
    first_candidate = QuestionCandidate(
        import_job_id=first.id,
        source_order=1,
        question_type=QuestionType.subjective,
        stem_text="第一个历史结果候选题",
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        status=CandidateStatus.review_required,
    )
    protected = _question(
        created_by_job_id=second.id,
        artifact=second_artifact,
        stem="第二个历史结果受保护题",
    )
    db_session.add_all([first_candidate, protected])
    await db_session.flush()
    await _add_reference(
        db_session,
        question=protected,
        artifact=second_artifact,
    )
    db_session.add(
        PaperQuestion(
            paper_id=paper.id,
            question_id=protected.id,
            source_order=1,
            linked_by_job_id=current.id,
        )
    )
    await db_session.flush()
    paper_id = paper.id
    first_id = first.id
    second_id = second.id
    candidate_id = first_candidate.id
    first_artifact_id = first_artifact.id
    second_artifact_id = second_artifact.id

    with pytest.raises(BusinessError) as caught:
        await delete_historical_results(db_session, paper_id, actor=ADMIN)

    assert caught.value.code is ErrorCode.RESOURCE_IN_USE
    assert (await db_session.get(ImportJob, first_id)).status is ImportJobStatus.succeeded
    assert (await db_session.get(ImportJob, second_id)).status is ImportJobStatus.succeeded
    assert await db_session.get(QuestionCandidate, candidate_id) is not None
    assert await db_session.get(ProcessingArtifact, first_artifact_id) is not None
    assert await db_session.get(ProcessingArtifact, second_artifact_id) is not None
    deleted_event = await db_session.scalar(
        select(AuditEvent.id).where(
            AuditEvent.import_job_id.in_([first_id, second_id]),
            AuditEvent.action == "import.result_deleted",
        )
    )
    assert deleted_event is None


@pytest.mark.asyncio
async def test_reference_insert_after_delete_preflight_wins_and_rolls_back_delete(
    clean_business_tables,
    monkeypatch,
):
    del clean_business_tables
    async with TestSessionLocal() as setup_session:
        batch, paper, current = await _paper_with_current_job(
            setup_session,
            title="引用插入与删除竞态",
        )
        historical = await _historical_job(
            setup_session,
            batch=batch,
            paper=paper,
            parent=current,
        )
        _, artifact = await _image_artifact(setup_session, historical)
        question = _question(
            created_by_job_id=current.id,
            artifact=artifact,
            stem="并发插入引用",
        )
        setup_session.add(question)
        await setup_session.commit()
        historical_id = historical.id
        artifact_id = artifact.id
        question_id = question.id

    preflight_complete = asyncio.Event()
    release_delete = asyncio.Event()
    original_preflight = (
        deletion_service._raise_if_artifacts_referenced_by_retained_questions
    )

    async def gated_preflight(*args, **kwargs):
        await original_preflight(*args, **kwargs)
        preflight_complete.set()
        await release_delete.wait()

    monkeypatch.setattr(
        deletion_service,
        "_raise_if_artifacts_referenced_by_retained_questions",
        gated_preflight,
    )

    async with TestSessionLocal() as reference_session, TestSessionLocal() as delete_session:
        delete_task = asyncio.create_task(
            delete_job_result(delete_session, historical_id, actor=ADMIN)
        )
        try:
            await asyncio.wait_for(preflight_complete.wait(), timeout=5)
            reference_session.add(
                QuestionFigureReference(
                    question_id=question_id,
                    position=0,
                    artifact_id=artifact_id,
                    path="figure.png",
                )
            )
            await reference_session.flush()
            release_delete.set()
            await asyncio.sleep(0.05)
            assert not delete_task.done()
            await reference_session.commit()

            with pytest.raises(BusinessError) as caught:
                await asyncio.wait_for(delete_task, timeout=5)
            assert caught.value.code is ErrorCode.RESOURCE_IN_USE
            assert not delete_session.in_transaction()
            assert await delete_session.get(ProcessingArtifact, artifact_id) is not None
        finally:
            release_delete.set()
            if not delete_task.done():
                delete_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await delete_task

    async with TestSessionLocal() as verification_session:
        saved_job = await verification_session.get(ImportJob, historical_id)
        assert saved_job.status is ImportJobStatus.succeeded
        assert await verification_session.get(ProcessingArtifact, artifact_id) is not None
        reference = await verification_session.get(
            QuestionFigureReference,
            (question_id, 0),
        )
        assert reference is not None


@pytest.mark.asyncio
async def test_artifact_delete_wins_against_concurrent_reference_insert(
    clean_business_tables,
):
    del clean_business_tables
    async with TestSessionLocal() as setup_session:
        _, _, current = await _paper_with_current_job(
            setup_session,
            title="删除先提交的竞态",
        )
        _, artifact = await _image_artifact(setup_session, current)
        question = _question(
            created_by_job_id=current.id,
            artifact=artifact,
            stem="并发引用失败",
        )
        setup_session.add(question)
        await setup_session.commit()
        artifact_id = artifact.id
        question_id = question.id

    async with TestSessionLocal() as delete_session, TestSessionLocal() as reference_session:
        await delete_session.execute(
            delete(ProcessingArtifact).where(ProcessingArtifact.id == artifact_id)
        )
        reference_session.add(
            QuestionFigureReference(
                question_id=question_id,
                position=0,
                artifact_id=artifact_id,
                path="figure.png",
            )
        )
        insert_task = asyncio.create_task(reference_session.flush())
        await asyncio.sleep(0.05)
        assert not insert_task.done()
        await delete_session.commit()

        with pytest.raises(IntegrityError):
            await asyncio.wait_for(insert_task, timeout=5)
        await reference_session.rollback()

    async with TestSessionLocal() as verification_session:
        assert await verification_session.get(ProcessingArtifact, artifact_id) is None
        reference = await verification_session.get(
            QuestionFigureReference,
            (question_id, 0),
        )
        assert reference is None


@pytest.mark.asyncio
async def test_deletion_waits_for_job_before_locking_paper(clean_business_tables):
    del clean_business_tables
    async with TestSessionLocal() as setup_session:
        _, paper, current = await _paper_with_current_job(
            setup_session,
            title="删除锁顺序",
        )
        await setup_session.commit()
        paper_id = paper.id
        job_id = current.id

    async with TestSessionLocal() as worker_session, TestSessionLocal() as delete_session:
        await worker_session.execute(
            select(ImportJob).where(ImportJob.id == job_id).with_for_update()
        )
        delete_task = asyncio.create_task(
            delete_import(delete_session, job_id, actor=ADMIN)
        )
        try:
            await asyncio.sleep(0.05)
            assert not delete_task.done()
            await asyncio.wait_for(
                worker_session.execute(
                    select(Paper).where(Paper.id == paper_id).with_for_update()
                ),
                timeout=1,
            )
            await worker_session.rollback()
            summary = await asyncio.wait_for(delete_task, timeout=5)
            assert summary.deleted_papers == 1
        finally:
            if worker_session.in_transaction():
                await worker_session.rollback()
            if not delete_task.done():
                delete_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await delete_task


@pytest.mark.asyncio
async def test_candidate_mutation_waits_for_job_before_locking_candidate(
    clean_business_tables,
):
    del clean_business_tables
    async with TestSessionLocal() as setup_session:
        _, _, current = await _paper_with_current_job(
            setup_session,
            title="候选审核锁顺序",
        )
        candidate = QuestionCandidate(
            import_job_id=current.id,
            source_order=1,
            question_type=QuestionType.subjective,
            stem_text="候选审核锁顺序",
            content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
            status=CandidateStatus.review_required,
        )
        setup_session.add(candidate)
        await setup_session.commit()
        job_id = current.id
        candidate_id = candidate.id

    async with TestSessionLocal() as worker_session, TestSessionLocal() as review_session:
        await worker_session.execute(
            select(ImportJob).where(ImportJob.id == job_id).with_for_update()
        )
        review_task = asyncio.create_task(
            candidate_for_mutation(review_session, candidate_id)
        )
        try:
            await asyncio.sleep(0.05)
            assert not review_task.done()
            await asyncio.wait_for(
                worker_session.execute(
                    select(QuestionCandidate)
                    .where(QuestionCandidate.id == candidate_id)
                    .with_for_update()
                ),
                timeout=1,
            )
            await worker_session.rollback()
            locked_candidate = await asyncio.wait_for(review_task, timeout=5)
            assert locked_candidate.id == candidate_id
        finally:
            if worker_session.in_transaction():
                await worker_session.rollback()
            if review_session.in_transaction():
                await review_session.rollback()
            if not review_task.done():
                review_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await review_task


@pytest.mark.asyncio
async def test_reprocess_locks_parent_and_source_jobs_in_uuid_order(
    clean_business_tables,
):
    del clean_business_tables
    source_id = uuid.UUID(int=1)
    parent_id = uuid.UUID(int=2)
    async with TestSessionLocal() as setup_session:
        batch = ImportBatch(
            created_by=USER_ID,
            source="local_upload",
            input_payload={},
        )
        paper = Paper(
            paper_title="重处理多任务锁顺序",
            source_provider="local_upload",
        )
        setup_session.add_all([batch, paper])
        await setup_session.flush()
        source = ImportJob(
            id=source_id,
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.resplit,
            status=ImportJobStatus.succeeded,
            current_stage=ImportJobStage.routing,
            stage_inputs={},
            stage_states={},
            stage_outputs={},
        )
        parent = ImportJob(
            id=parent_id,
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.succeeded,
            current_stage=ImportJobStage.routing,
            stage_inputs={},
            stage_states={},
            stage_outputs={},
        )
        setup_session.add_all([source, parent])
        await setup_session.commit()

    async with TestSessionLocal() as worker_session, TestSessionLocal() as reprocess_session:
        await worker_session.execute(
            select(ImportJob).where(ImportJob.id == source_id).with_for_update()
        )
        reprocess_task = asyncio.create_task(
            _lock_reprocess_jobs(
                reprocess_session,
                parent_job_id=parent_id,
                artifact_job_id=source_id,
            )
        )
        try:
            await asyncio.sleep(0.05)
            assert not reprocess_task.done()
            await asyncio.wait_for(
                worker_session.execute(
                    select(ImportJob)
                    .where(ImportJob.id == parent_id)
                    .with_for_update()
                ),
                timeout=1,
            )
            await worker_session.rollback()
            locked_parent, locked_source = await asyncio.wait_for(
                reprocess_task,
                timeout=5,
            )
            assert locked_parent.id == parent_id
            assert locked_source.id == source_id
        finally:
            if worker_session.in_transaction():
                await worker_session.rollback()
            if reprocess_session.in_transaction():
                await reprocess_session.rollback()
            if not reprocess_task.done():
                reprocess_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await reprocess_task


@pytest.mark.asyncio
async def test_delete_import_rechecks_jobs_after_reprocess_child_commits(
    clean_business_tables,
    monkeypatch,
):
    del clean_business_tables
    async with TestSessionLocal() as setup_session:
        batch, paper, parent = await _paper_with_current_job(
            setup_session,
            title="重处理与整卷删除竞态",
        )
        marker = uuid.uuid4().hex
        file_record = File(
            storage_key=f"artifacts/{marker}.pdf",
            original_filename="paper.pdf",
            mime_type="application/pdf",
            size_bytes=8,
            sha256=marker.ljust(64, "0"),
            file_type="artifact",
        )
        setup_session.add(file_record)
        await setup_session.flush()
        setup_session.add(
            ProcessingArtifact(
                import_job_id=parent.id,
                file_id=file_record.id,
                stage=ImportJobStage.preparing_pdf,
                artifact_type="standard_pdf",
                artifact_version="1",
                checksum=file_record.sha256,
            )
        )
        await setup_session.commit()
        parent_id = parent.id
        paper_id = paper.id

    reprocess_locked = asyncio.Event()
    release_reprocess = asyncio.Event()

    async def gated_snapshot(_db):
        reprocess_locked.set()
        await release_reprocess.wait()
        return {"embedding_version": "question-v1:binding:test"}

    monkeypatch.setattr(
        reprocessing_service,
        "freeze_embedding_binding_snapshot",
        gated_snapshot,
    )

    async with TestSessionLocal() as reprocess_session, TestSessionLocal() as delete_session:
        reprocess_task = asyncio.create_task(
            create_reprocess_job(
                reprocess_session,
                job_id=parent_id,
                mode="reparse",
                identity=ADMIN,
            )
        )
        delete_task = None
        try:
            await asyncio.wait_for(reprocess_locked.wait(), timeout=5)
            delete_task = asyncio.create_task(
                delete_import(delete_session, parent_id, actor=ADMIN)
            )
            await asyncio.sleep(0.05)
            assert not delete_task.done()
            release_reprocess.set()
            child = await asyncio.wait_for(reprocess_task, timeout=5)
            with pytest.raises(BusinessError) as caught:
                await asyncio.wait_for(delete_task, timeout=5)
            assert caught.value.code is ErrorCode.RESOURCE_IN_USE
            assert child.paper_id == paper_id
        finally:
            release_reprocess.set()
            if not reprocess_task.done():
                reprocess_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await reprocess_task
            if delete_task is not None and not delete_task.done():
                delete_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await delete_task

    async with TestSessionLocal() as verification_session:
        assert await verification_session.get(Paper, paper_id) is not None
        children = (
            await verification_session.scalars(
                select(ImportJob).where(
                    ImportJob.parent_job_id == parent_id
                )
            )
        ).all()
        assert len(children) == 1


@pytest.mark.asyncio
async def test_delete_import_rechecks_duplicate_job_committed_while_waiting_for_paper(
    clean_business_tables,
    monkeypatch,
):
    del clean_business_tables
    async with TestSessionLocal() as setup_session:
        _, paper, parent = await _paper_with_current_job(
            setup_session,
            title="重复导入与整卷删除竞态",
        )
        await setup_session.commit()
        paper_id = paper.id
        parent_id = parent.id

    duplicate_locked = asyncio.Event()
    release_duplicate = asyncio.Event()
    original_existing_job = submission_service._existing_job

    async def gated_existing_job(db, saved_paper_id):
        duplicate_locked.set()
        await release_duplicate.wait()
        return await original_existing_job(db, saved_paper_id)

    monkeypatch.setattr(
        submission_service,
        "_existing_job",
        gated_existing_job,
    )
    upload = StoredUpload(
        storage_key="uploads/duplicate.pdf",
        staging_name="duplicate.staging",
        final_name="duplicate.pdf",
        original_filename="duplicate.pdf",
        mime_type="application/pdf",
        size_bytes=8,
        sha256="d" * 64,
    )

    async def create_duplicate():
        async with TestSessionLocal() as session:
            response = await _create_duplicate_submission(
                session,
                upload=upload,
                metadata=LocalPdfMetadata(),
                paper=paper,
                identity=ADMIN,
            )
            await session.commit()
            return response

    duplicate_task = asyncio.create_task(create_duplicate())
    delete_task = None
    try:
        await asyncio.wait_for(duplicate_locked.wait(), timeout=5)
        async with TestSessionLocal() as delete_session:
            delete_task = asyncio.create_task(
                delete_import(delete_session, parent_id, actor=ADMIN)
            )
            await asyncio.sleep(0.05)
            assert not delete_task.done()
            release_duplicate.set()
            duplicate_response = await asyncio.wait_for(duplicate_task, timeout=5)
            summary = await asyncio.wait_for(delete_task, timeout=5)
            assert summary.deleted_jobs == 2
            assert duplicate_response.paper_id == paper_id
    finally:
        release_duplicate.set()
        if not duplicate_task.done():
            duplicate_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await duplicate_task
        if delete_task is not None and not delete_task.done():
            delete_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await delete_task

    async with TestSessionLocal() as verification_session:
        assert await verification_session.get(Paper, paper_id) is None
        remaining_jobs = await verification_session.scalar(
            select(ImportJob.id).where(ImportJob.paper_id == paper_id).limit(1)
        )
        assert remaining_jobs is None
