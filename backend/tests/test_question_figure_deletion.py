"""Deletion remains atomic when question figures reference import artifacts."""

import asyncio
import uuid
from functools import partial

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.api.dependencies import Identity, UserRole
from app.config import settings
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
from app.services.imports.artifacts import store_binary_asset
from app.services.imports.deletion import (
    delete_historical_results,
    delete_import,
    delete_job_result,
    delete_paper,
    delete_papers,
)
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
async def test_delete_owner_job_keeps_paper_whose_figure_is_still_referenced(db_session):
    """确认删除导入不再连带删除试卷：题图仍被留存题目引用时拒绝删除并保留全部资源。

    9f1f101d（“删除导入不再连带删除试卷”）之后，delete_import 只移除任务本身与不再被
    题目引用的产物；试卷与已入库题目留在试卷库，产物仍被引用时整次删除被拒绝。
    """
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

    with pytest.raises(BusinessError) as caught:
        await delete_import(db_session, job_id, actor=ADMIN)

    assert caught.value.code is ErrorCode.RESOURCE_IN_USE
    assert await db_session.get(Paper, paper_id) is not None
    assert await db_session.get(Question, question_id) is not None
    assert await db_session.get(ProcessingArtifact, artifact_id) is not None
    assert await db_session.get(File, file_id) is not None


@pytest.mark.asyncio
async def test_delete_non_owner_job_rejects_retained_question_figure(db_session):
    """确认删除非当前任务时因配图仍被引用而拒绝，保留资源与任务状态。"""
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
    """确认后续任务受保护时删除历史结果整体原子失败，不写删除审计。"""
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
    """确认删除预检后并发插入的配图引用获胜，删除事务回滚。"""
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
    """确认并发引用插入时产物删除获胜，引用不被保留。"""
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
    """确认删除先等待任务锁再锁试卷，避免锁顺序反转。"""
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
    """确认候选修改先等待任务锁再锁候选行。"""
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
    """确认重跑按 UUID 顺序锁定父任务与来源任务。"""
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
    """确认重跑子任务提交后删除流程会重新检查任务集合。"""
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

    async def gated_selection(_db, _inputs, _target_pipeline, **_kwargs):
        reprocess_locked.set()
        await release_reprocess.wait()
        return {"embedding_binding_snapshot": {"embedding_version": "question-v1:binding:test"}}

    # 配置冻结已统一收口到 execution_config.inherit_config（e0ef9259 把 freeze_region_selection 与
    # freeze_embedding_binding_snapshot 移出了 reprocessing）；它在 _lock_reprocess_jobs 取到父任务
    # 与试卷行锁之后才被调用，所以仍是这里要卡住的竞态点。
    from app.services.imports import execution_config

    monkeypatch.setattr(execution_config, "inherit_config", gated_selection)

    async with TestSessionLocal() as reprocess_session, TestSessionLocal() as delete_session:
        reprocess_task = asyncio.create_task(
            create_reprocess_job(
                reprocess_session,
                job_id=parent_id,
                mode="reparse",
                configuration_mode="inherit",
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
    """确认等待试卷锁期间提交的重复任务会被删除流程重新检查到。

    删除只作用于本次导入任务（9f1f101d 之后不再连带删除试卷），但试卷是否为空必须以
    加锁后重新查询到的任务集为准：并发的重复导入刚落库，试卷因此必须保留。
    """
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
            assert summary.deleted_jobs == 1
            assert summary.deleted_papers == 0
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
        # 重复导入落库后试卷不再“无剩余任务”，整卷被保留，重复任务本身也不属于本次删除。
        assert await verification_session.get(Paper, paper_id) is not None
        remaining_jobs = (
            await verification_session.scalars(
                select(ImportJob.id).where(ImportJob.paper_id == paper_id)
            )
        ).all()
        assert len(remaining_jobs) == 1


NEW_PIPELINE_VERSION = "mineru-region-v1"

# 新版流水线（mineru-region-v1）在任务上留下的验收产物：类型、写入阶段、落盘扩展名与 MIME。
# 来源：stages/layout.py（裁图/标签/证据）、question_source_bundle_io.py（材料包）、
# questions/source_review.py（从确认片段裁出的配图）。
NEW_PIPELINE_ARTIFACTS = (
    ("question_source_bundle", ImportJobStage.cropping_questions, ".json", "application/json"),
    ("question_crop_pdf", ImportJobStage.cropping_questions, ".pdf", "application/pdf"),
    ("question_crop_preview", ImportJobStage.cropping_questions, ".png", "image/png"),
    ("question_region_manifest", ImportJobStage.cropping_questions, ".json", "application/json"),
    ("question_block_labels", ImportJobStage.cropping_questions, ".json", "application/json"),
    ("layout_evidence", ImportJobStage.cropping_questions, ".json", "application/json"),
    ("question_figure", ImportJobStage.extracting_questions, ".png", "image/png"),
)

# 生产侧写 question_figure 时会带上这些字段，figure_references 校验也要求它们存在。
QUESTION_FIGURE_METADATA = {
    "question_key": "q1",
    "source_part_id": "part-1",
    "bundle_hash": "ab" * 32,
    "derived_from": "confirmed_part_png",
}


async def _mineru_region_paper(db, *, title):
    """建一张新版流水线导入的试卷，返回 (batch, paper, current_job)。"""

    batch, paper, current = await _paper_with_current_job(db, title=title)
    current.stage_inputs = {"pipeline_version": NEW_PIPELINE_VERSION}
    await db.flush()
    return batch, paper, current


async def _mineru_region_job(db, *, batch, paper, parent):
    """同一张试卷上的历史重切任务，仍然是新版流水线。"""

    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.resplit,
        parent_job_id=parent.id,
        status=ImportJobStatus.succeeded,
        current_stage=ImportJobStage.awaiting_region_review,
        stage_inputs={"pipeline_version": NEW_PIPELINE_VERSION},
        stage_states={"awaiting_region_review": {"status": "succeeded"}},
        stage_outputs={"regions": {"revision": 2, "confirmed_revision": 2}},
    )
    db.add(job)
    await db.flush()
    return job


async def _stored_artifact(db, *, job, artifact_type, stage, suffix, mime_type, metadata):
    """按生产路径写一份真实落盘产物，返回 (StoredUpload, File, ProcessingArtifact)。"""

    content = f"{artifact_type}:{uuid.uuid4().hex}".encode()
    stored = store_binary_asset(
        content,
        suffix=suffix,
        filename=f"{artifact_type}{suffix}",
        mime_type=mime_type,
        max_bytes=8 * 1024 * 1024,
    )
    file_record = File(
        storage_key=stored.storage_key,
        original_filename=stored.original_filename,
        mime_type=mime_type,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        file_type=artifact_type,
    )
    db.add(file_record)
    await db.flush()
    artifact = ProcessingArtifact(
        import_job_id=job.id,
        file_id=file_record.id,
        stage=stage,
        artifact_type=artifact_type,
        artifact_version=f"1:{uuid.uuid4().hex}",
        checksum=stored.sha256,
        artifact_metadata=metadata,
    )
    db.add(artifact)
    await db.flush()
    return stored, file_record, artifact


@pytest.mark.asyncio
async def test_delete_import_removes_mineru_region_artifacts_and_files(
    clean_business_tables,
    monkeypatch,
    tmp_path,
):
    """删掉新版任务：材料包、裁图、标签、证据与配图的产物和独占文件全部消失。"""

    del clean_business_tables
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    async with TestSessionLocal() as setup_session:
        batch, paper, current = await _mineru_region_paper(
            setup_session,
            title="新版导入产物清理",
        )
        historical = await _mineru_region_job(
            setup_session,
            batch=batch,
            paper=paper,
            parent=current,
        )
        deleted_artifacts = []
        for artifact_type, stage, suffix, mime_type in NEW_PIPELINE_ARTIFACTS:
            stored, file_record, artifact = await _stored_artifact(
                setup_session,
                job=historical,
                artifact_type=artifact_type,
                stage=stage,
                suffix=suffix,
                mime_type=mime_type,
                metadata=(
                    QUESTION_FIGURE_METADATA
                    if artifact_type == "question_figure"
                    else {"question_key": "q1", "revision": 2}
                ),
            )
            deleted_artifacts.append((stored.storage_key, file_record.id, artifact.id))
        # 与保留任务共享的一份文件：删掉目标任务不能带走它。
        shared_stored, shared_file, shared_artifact = await _stored_artifact(
            setup_session,
            job=current,
            artifact_type="mineru_image",
            stage=ImportJobStage.mineru,
            suffix=".png",
            mime_type="image/png",
            metadata={"page": 1},
        )
        await setup_session.commit()
        historical_id = historical.id
        paper_id = paper.id
        current_id = current.id
        shared_artifact_id = shared_artifact.id
        shared_file_id = shared_file.id

    for storage_key, _, _ in deleted_artifacts:
        assert (settings.STORAGE_ROOT / storage_key).is_file()

    async with TestSessionLocal() as delete_session:
        summary = await delete_import(delete_session, historical_id, actor=ADMIN)

    assert summary.deleted_jobs == 1
    assert summary.deleted_artifacts == len(NEW_PIPELINE_ARTIFACTS)
    assert summary.deleted_files == len(NEW_PIPELINE_ARTIFACTS)
    assert summary.deleted_papers == 0

    async with TestSessionLocal() as verify_session:
        assert await verify_session.get(ImportJob, historical_id) is None
        assert await verify_session.get(ImportJob, current_id) is not None
        assert await verify_session.get(Paper, paper_id) is not None
        for _, file_id, artifact_id in deleted_artifacts:
            assert await verify_session.get(ProcessingArtifact, artifact_id) is None
            assert await verify_session.get(File, file_id) is None
        assert await verify_session.get(ProcessingArtifact, shared_artifact_id) is not None
        assert await verify_session.get(File, shared_file_id) is not None
        shared_key_row = await verify_session.scalar(
            select(File.storage_key).where(
                File.storage_key == shared_stored.storage_key
            )
        )
        assert shared_key_row == shared_stored.storage_key
        # 磁盘侧：这些 key 不再被任何 File 行引用，落盘文件已可被孤儿对账任务回收。
        # （删除只负责 File 行，落盘字节按宽限期由 reconcile_import_storage 收回。）
        remaining_keys = set(
            (
                await verify_session.scalars(
                    select(File.storage_key).where(
                        File.storage_key.in_(
                            [storage_key for storage_key, _, _ in deleted_artifacts]
                        )
                    )
                )
            ).all()
        )
        assert remaining_keys == set()


@pytest.mark.asyncio
async def test_mineru_region_figure_shared_with_other_paper_is_kept(
    clean_business_tables,
    monkeypatch,
    tmp_path,
):
    """题图仍被另一张试卷的正式题引用时，删任务或删试卷都必须明确失败且不留孤儿引用。"""

    del clean_business_tables
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    async with TestSessionLocal() as setup_session:
        _, first_paper, first_job = await _mineru_region_paper(
            setup_session,
            title="新版题图来源卷",
        )
        _, second_paper, second_job = await _mineru_region_paper(
            setup_session,
            title="新版题图引用卷",
        )
        _, figure_file, figure_artifact = await _stored_artifact(
            setup_session,
            job=first_job,
            artifact_type="question_figure",
            stage=ImportJobStage.extracting_questions,
            suffix=".png",
            mime_type="image/png",
            metadata=QUESTION_FIGURE_METADATA,
        )
        question = _question(
            created_by_job_id=first_job.id,
            artifact=figure_artifact,
            stem="跨卷共享题图",
        )
        setup_session.add(question)
        await setup_session.flush()
        await _add_reference(
            setup_session,
            question=question,
            artifact=figure_artifact,
        )
        setup_session.add_all(
            [
                PaperQuestion(
                    paper_id=first_paper.id,
                    question_id=question.id,
                    source_order=1,
                    linked_by_job_id=first_job.id,
                ),
                PaperQuestion(
                    paper_id=second_paper.id,
                    question_id=question.id,
                    source_order=1,
                    linked_by_job_id=second_job.id,
                ),
            ]
        )
        await setup_session.commit()
        first_job_id = first_job.id
        first_paper_id = first_paper.id
        second_paper_id = second_paper.id
        figure_artifact_id = figure_artifact.id
        figure_file_id = figure_file.id
        figure_storage_key = figure_file.storage_key
        question_id = question.id

    assert (settings.STORAGE_ROOT / figure_storage_key).is_file()

    for attempt, target_id in (
        (partial(delete_import, actor=ADMIN), first_job_id),
        (partial(delete_paper, actor=ADMIN), first_paper_id),
    ):
        async with TestSessionLocal() as attempt_session:
            with pytest.raises(BusinessError) as caught:
                await attempt(attempt_session, target_id)
        assert caught.value.code is ErrorCode.RESOURCE_IN_USE
        assert caught.value.message == (
            "Import artifacts are referenced by retained questions"
        )

    async with TestSessionLocal() as verify_session:
        assert await verify_session.get(ImportJob, first_job_id) is not None
        assert await verify_session.get(Paper, first_paper_id) is not None
        assert await verify_session.get(Paper, second_paper_id) is not None
        assert await verify_session.get(Question, question_id) is not None
        assert (
            await verify_session.get(ProcessingArtifact, figure_artifact_id)
            is not None
        )
        assert await verify_session.get(File, figure_file_id) is not None
        reference = await verify_session.get(
            QuestionFigureReference,
            (question_id, 0),
        )
        assert reference is not None
        assert reference.artifact_id == figure_artifact_id
        # 全表没有指向已删除产物的孤儿引用。
        orphan = await verify_session.scalar(
            select(QuestionFigureReference.question_id)
            .outerjoin(
                ProcessingArtifact,
                ProcessingArtifact.id == QuestionFigureReference.artifact_id,
            )
            .where(ProcessingArtifact.id.is_(None))
            .limit(1)
        )
        assert orphan is None
    assert (settings.STORAGE_ROOT / figure_storage_key).is_file()


@pytest.mark.asyncio
async def test_mineru_region_deletion_requires_admin(db_session, monkeypatch, tmp_path):
    """非管理员删除新版任务、结果或试卷都被拒绝，且不产生任何改动。"""

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    _, paper, current = await _mineru_region_paper(db_session, title="新版删除授权")
    _, file_record, artifact = await _stored_artifact(
        db_session,
        job=current,
        artifact_type="question_figure",
        stage=ImportJobStage.extracting_questions,
        suffix=".png",
        mime_type="image/png",
        metadata=QUESTION_FIGURE_METADATA,
    )
    member = Identity(user_id=USER_ID, role=UserRole.user)
    for attempt in (
        partial(delete_import, db_session, current.id, actor=member),
        partial(delete_job_result, db_session, current.id, actor=member),
        partial(delete_paper, db_session, paper.id, actor=member),
        partial(delete_papers, db_session, [paper.id], actor=member),
    ):
        with pytest.raises(BusinessError) as caught:
            await attempt()
        assert caught.value.code is ErrorCode.PERMISSION_DENIED

    assert await db_session.get(ImportJob, current.id) is not None
    assert await db_session.get(Paper, paper.id) is not None
    assert await db_session.get(ProcessingArtifact, artifact.id) is not None
    assert await db_session.get(File, file_record.id) is not None
