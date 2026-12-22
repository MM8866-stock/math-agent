"""模块职责：后端自动化测试（backend/tests/test_deletion_services.py）。"""

import uuid

import pytest
from sqlalchemy import select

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
    ImportSplitWindow,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionFigureReference,
    QuestionQuality,
    QuestionType,
)
from app.services.imports.deletion import delete_import, delete_job_result
from app.services.questions.deletion import delete_question
from app.utils.errors import BusinessError, ErrorCode
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import USER_ID

pytestmark = pytest.mark.usefixtures("committed_case")


ADMIN = Identity(user_id=USER_ID, role=UserRole.admin)


async def _paper_job(db_session, *, title, batch=None, status=ImportJobStatus.succeeded):
    if batch is None:
        batch = ImportBatch(
            created_by=USER_ID,
            source="local_upload",
            input_payload={},
        )
        db_session.add(batch)
    paper = Paper(
        paper_title=title,
        source_provider="local_upload",
        source_external_id=uuid.uuid4().hex,
    )
    db_session.add(paper)
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=status,
        current_stage=ImportJobStage.routing,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    db_session.add(job)
    await db_session.flush()
    paper.created_by_job_id = job.id
    if status is ImportJobStatus.succeeded:
        paper.current_result_job_id = job.id
    await db_session.flush()
    return batch, paper, job


def _question(stem, *, created_by_job_id=None):
    return Question(
        question_type=QuestionType.subjective,
        stem_text=stem,
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        quality_status=QuestionQuality.active,
        created_by_job_id=created_by_job_id,
    )


@pytest.mark.asyncio
async def test_current_result_cannot_be_deleted(db_session):
    """校验当前结果不可删除，任务状态与论文指针保持不变。"""
    _, paper, job = await _paper_job(db_session, title="当前结果")

    with pytest.raises(BusinessError) as caught:
        await delete_job_result(db_session, job.id, actor=ADMIN)

    assert caught.value.code is ErrorCode.RESULT_IS_CURRENT
    assert (await db_session.get(ImportJob, job.id)).status is ImportJobStatus.succeeded
    assert paper.current_result_job_id == job.id


@pytest.mark.asyncio
async def test_deleting_current_reprocess_import_clears_paper_pointer(db_session):
    """删除「当前结果」这条重处理任务是允许的，只清掉试卷上的指针。

    9f1f101d（删除导入不再连带删除试卷）把 RESULT_IS_CURRENT 收回给「删试卷」这条路径
    （app/services/imports/deletion.py 的 _delete_job_results_locked）。删导入只拿掉这
    一条任务，试卷与已入库题目留在试卷库，指向被删任务的 current_result_job_id 由
    delete_import 置空即可。
    """
    batch, paper, initial = await _paper_job(db_session, title="当前重处理结果")
    reprocess = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.reparse,
        parent_job_id=initial.id,
        status=ImportJobStatus.succeeded,
        current_stage=ImportJobStage.routing,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    db_session.add(reprocess)
    await db_session.flush()
    paper.current_result_job_id = reprocess.id
    await db_session.flush()
    reprocess_id = reprocess.id

    summary = await delete_import(db_session, reprocess_id, actor=ADMIN)

    assert summary.deleted_jobs == 1
    assert await db_session.get(ImportJob, reprocess_id) is None
    assert paper.current_result_job_id is None
    # 同卷还有 initial 这条导入，因此试卷不被收回，仍留在试卷库。
    assert await db_session.get(Paper, paper.id) is not None
    assert await db_session.get(ImportJob, initial.id) is not None


@pytest.mark.asyncio
async def test_delete_historical_result_keeps_shared_files_and_referenced_question(
    db_session,
):
    """校验删除历史结果保留共享文件与被引用题目，并写入审计。"""
    batch, paper, current = await _paper_job(db_session, title="历史结果")
    historical = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.resplit,
        parent_job_id=current.id,
        status=ImportJobStatus.succeeded,
        current_stage=ImportJobStage.routing,
        stage_inputs={"private": "value"},
        stage_states={"routing": {"status": "succeeded"}},
        stage_outputs={"routing": {"candidate_count": 1}},
    )
    db_session.add(historical)
    await db_session.flush()
    file_record = File(
        storage_key=f"uploads/{uuid.uuid4()}.json",
        original_filename="result.json",
        mime_type="application/json",
        size_bytes=2,
        sha256="a" * 64,
        file_type="artifact",
    )
    question = _question("被当前结果引用", created_by_job_id=historical.id)
    candidate = QuestionCandidate(
        import_job_id=historical.id,
        source_order=1,
        question_type=QuestionType.subjective,
        stem_text=question.stem_text,
        content_fingerprint=question.content_fingerprint,
        status=CandidateStatus.approved,
    )
    db_session.add_all([file_record, question, candidate])
    await db_session.flush()
    db_session.add_all(
        [
            ProcessingArtifact(
                import_job_id=historical.id,
                file_id=file_record.id,
                stage=ImportJobStage.mineru,
                artifact_type="mineru_raw_json",
                artifact_version="1:raw",
                checksum=file_record.sha256,
            ),
            ProcessingArtifact(
                import_job_id=current.id,
                file_id=file_record.id,
                stage=ImportJobStage.mineru,
                artifact_type="mineru_raw_json",
                artifact_version="1:raw",
                checksum=file_record.sha256,
            ),
            PaperQuestion(
                paper_id=paper.id,
                question_id=question.id,
                source_order=1,
                linked_by_job_id=current.id,
            ),
        ]
    )
    await db_session.flush()

    summary = await delete_job_result(db_session, historical.id, actor=ADMIN)

    saved_job = await db_session.get(ImportJob, historical.id)
    assert saved_job.status is ImportJobStatus.result_deleted
    assert saved_job.stage_inputs == {}
    assert saved_job.stage_states == {}
    assert saved_job.stage_outputs == {}
    assert await db_session.get(QuestionCandidate, candidate.id) is None
    assert await db_session.get(File, file_record.id) is not None
    assert await db_session.get(Question, question.id) is not None
    assert summary.deleted_artifacts == 1
    assert summary.deleted_candidates == 1
    assert summary.deleted_files == 0
    assert summary.retained_questions == 1
    event = await db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.import_job_id == historical.id,
            AuditEvent.action == "import.result_deleted",
        )
    )
    assert event.actor_user_id == USER_ID


@pytest.mark.asyncio
async def test_delete_import_keeps_paper_and_its_questions(db_session):
    """校验删除导入记录保留论文及其题目，统计为 0 删除。"""
    batch, first_paper, first_job = await _paper_job(
        db_session,
        title="待删除导入",
    )
    _, second_paper, second_job = await _paper_job(
        db_session,
        title="另一张试卷",
        batch=batch,
    )
    shared = _question("共享题", created_by_job_id=first_job.id)
    unique = _question("仅第一张试卷使用", created_by_job_id=first_job.id)
    db_session.add_all([shared, unique])
    await db_session.flush()
    db_session.add_all(
        [
            PaperQuestion(
                paper_id=first_paper.id,
                question_id=shared.id,
                source_order=1,
                linked_by_job_id=first_job.id,
            ),
            PaperQuestion(
                paper_id=first_paper.id,
                question_id=unique.id,
                source_order=2,
                linked_by_job_id=first_job.id,
            ),
            PaperQuestion(
                paper_id=second_paper.id,
                question_id=shared.id,
                source_order=1,
                linked_by_job_id=second_job.id,
            ),
        ]
    )
    await db_session.flush()

    summary = await delete_import(db_session, first_job.id, actor=ADMIN)

    assert await db_session.get(ImportJob, first_job.id) is None
    assert await db_session.get(Paper, first_paper.id) is not None
    assert await db_session.get(Paper, second_paper.id) is not None
    assert await db_session.get(Question, shared.id) is not None
    assert await db_session.get(Question, unique.id) is not None
    assert summary.deleted_jobs == 1
    assert summary.deleted_papers == 0
    assert summary.deleted_questions == 0



@pytest.mark.asyncio
async def test_delete_import_drops_empty_paper_left_by_failed_import(db_session):
    """导入失败后删掉那条任务，它留下的空试卷也跟着消失。"""

    _, paper, failed = await _paper_job(
        db_session,
        title="失败导入留下的空试卷",
        status=ImportJobStatus.failed,
    )
    standard_pdf = File(
        storage_key=f"uploads/{uuid.uuid4()}.pdf",
        original_filename="failed.pdf",
        mime_type="application/pdf",
        size_bytes=4,
        sha256="d" * 64,
        file_type="upload",
    )
    orphan = _question("失败任务写下的题", created_by_job_id=failed.id)
    db_session.add_all([standard_pdf, orphan])
    await db_session.flush()
    paper.standard_file_id = standard_pdf.id
    await db_session.flush()

    summary = await delete_import(db_session, failed.id, actor=ADMIN)

    assert await db_session.get(ImportJob, failed.id) is None
    assert await db_session.get(Paper, paper.id) is None
    assert await db_session.get(Question, orphan.id) is None
    assert await db_session.get(File, standard_pdf.id) is None
    assert summary.deleted_papers == 1
    assert summary.deleted_jobs == 1
    assert summary.deleted_questions == 1
    assert summary.deleted_files >= 1


@pytest.mark.asyncio
async def test_delete_import_keeps_paper_that_still_has_questions(db_session):
    """试卷里还有题目时，删掉最后一条导入任务不动试卷。"""

    _, paper, job = await _paper_job(db_session, title="还有题目的试卷")
    question = _question("留下来的题", created_by_job_id=job.id)
    db_session.add(question)
    await db_session.flush()
    db_session.add(
        PaperQuestion(
            paper_id=paper.id,
            question_id=question.id,
            source_order=1,
            linked_by_job_id=job.id,
        )
    )
    await db_session.flush()

    summary = await delete_import(db_session, job.id, actor=ADMIN)

    assert await db_session.get(Paper, paper.id) is not None
    assert await db_session.get(Question, question.id) is not None
    assert summary.deleted_papers == 0
    assert summary.deleted_questions == 0


@pytest.mark.asyncio
async def test_delete_historical_result_rejects_referenced_question_figure(
    db_session,
):
    """校验历史结果中的题图被引用时拒绝删除。"""
    batch, paper, current = await _paper_job(db_session, title="保留历史题图")
    historical = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.resplit,
        parent_job_id=current.id,
        status=ImportJobStatus.succeeded,
        current_stage=ImportJobStage.routing,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    file_record = File(
        storage_key=f"artifacts/{uuid.uuid4()}.png",
        original_filename="figure.png",
        mime_type="image/png",
        size_bytes=8,
        sha256="b" * 64,
        file_type="artifact",
    )
    db_session.add_all([historical, file_record])
    await db_session.flush()
    artifact = ProcessingArtifact(
        import_job_id=historical.id,
        file_id=file_record.id,
        stage=ImportJobStage.mineru,
        artifact_type="mineru_image",
        artifact_version="1:image:1",
        checksum=file_record.sha256,
    )
    db_session.add(artifact)
    await db_session.flush()
    question = _question("当前结果仍引用历史题图", created_by_job_id=historical.id)
    question.figures = [{"artifact_id": str(artifact.id), "path": "figure.png"}]
    db_session.add(question)
    await db_session.flush()
    db_session.add_all(
        [
            QuestionFigureReference(
                question_id=question.id,
                position=0,
                artifact_id=artifact.id,
                path="figure.png",
            ),
            PaperQuestion(
                paper_id=paper.id,
                question_id=question.id,
                source_order=1,
                linked_by_job_id=current.id,
            ),
        ]
    )
    await db_session.flush()

    with pytest.raises(BusinessError) as caught:
        await delete_job_result(db_session, historical.id, actor=ADMIN)

    assert caught.value.code is ErrorCode.RESOURCE_IN_USE
    saved_job = await db_session.get(ImportJob, historical.id)
    assert saved_job.status is ImportJobStatus.succeeded
    assert await db_session.get(ProcessingArtifact, artifact.id) is not None
    assert await db_session.get(File, file_record.id) is not None


@pytest.mark.asyncio
async def test_delete_import_rejects_figure_used_by_another_paper(db_session):
    """校验题图被其他论文使用时拒绝删除导入。"""
    batch, first_paper, first_job = await _paper_job(
        db_session,
        title="题图来源试卷",
    )
    _, second_paper, second_job = await _paper_job(
        db_session,
        title="题图保留试卷",
        batch=batch,
    )
    file_record = File(
        storage_key=f"artifacts/{uuid.uuid4()}.png",
        original_filename="shared-figure.png",
        mime_type="image/png",
        size_bytes=8,
        sha256="c" * 64,
        file_type="artifact",
    )
    db_session.add(file_record)
    await db_session.flush()
    artifact = ProcessingArtifact(
        import_job_id=first_job.id,
        file_id=file_record.id,
        stage=ImportJobStage.mineru,
        artifact_type="mineru_image",
        artifact_version="1:image:1",
        checksum=file_record.sha256,
    )
    db_session.add(artifact)
    await db_session.flush()
    question = _question("另一试卷仍引用题图", created_by_job_id=first_job.id)
    question.figures = [{"artifact_id": str(artifact.id), "path": "shared.png"}]
    db_session.add(question)
    await db_session.flush()
    db_session.add_all(
        [
            QuestionFigureReference(
                question_id=question.id,
                position=0,
                artifact_id=artifact.id,
                path="shared.png",
            ),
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
    await db_session.flush()

    with pytest.raises(BusinessError) as caught:
        await delete_import(db_session, first_job.id, actor=ADMIN)

    assert caught.value.code is ErrorCode.RESOURCE_IN_USE
    assert await db_session.get(Paper, first_paper.id) is not None
    assert await db_session.get(Question, question.id) is not None
    assert await db_session.get(ProcessingArtifact, artifact.id) is not None
    assert await db_session.get(File, file_record.id) is not None


@pytest.mark.asyncio
async def test_delete_question_detaches_papers_before_removing_it(db_session):
    """删除题目会先解除试卷引用再删本体，并返回被解除的试卷数。

    b647890a（题目库支持删除题目并解除引用它的试卷）把这条路径从「有引用就
    RESOURCE_IN_USE」改成「解除引用后删除」：题库里的题目由多份试卷共享，删除后它会
    同时从引用它的试卷中消失，所以接口要回报影响范围。paper_questions.question_id 是
    ondelete=RESTRICT，必须先删引用行再删题目，否则会撞外键。
    """
    _, paper, job = await _paper_job(db_session, title="题目删除解绑")
    question = _question("被引用题", created_by_job_id=job.id)
    db_session.add(question)
    await db_session.flush()
    db_session.add(
        PaperQuestion(
            paper_id=paper.id,
            question_id=question.id,
            source_order=1,
            linked_by_job_id=job.id,
        )
    )
    await db_session.flush()

    result = await delete_question(db_session, question.id, actor=ADMIN)

    assert result == {"detached_papers": 1, "paper_ids": [str(paper.id)]}
    assert await db_session.get(Question, question.id) is None
    # 试卷本身留在试卷库，只是不再引用这道题。
    assert await db_session.get(Paper, paper.id) is not None
    assert (
        await db_session.scalar(
            select(PaperQuestion).where(PaperQuestion.question_id == question.id)
        )
        is None
    )


@pytest.mark.asyncio
async def test_delete_import_clears_split_window_referencing_its_artifact(db_session):
    """切题检查点属于被删任务自己，不能挡住产物删除。

    import_split_windows.result_artifact_id 指向同一条任务的 llm_split_checkpoint
    产物。删产物前必须先清掉这些检查点行，否则会撞上
    fk_import_split_windows_result_artifact_id_fkey，抛出裸 IntegrityError（HTTP 500）。
    """

    _, _, job = await _paper_job(db_session, title="带切题检查点的导入")
    checkpoint_file = File(
        storage_key=f"artifacts/{uuid.uuid4()}.json",
        original_filename="split-window.json",
        mime_type="application/json",
        size_bytes=8,
        sha256=uuid.uuid4().hex * 2,
        file_type="llm_split_checkpoint",
    )
    db_session.add(checkpoint_file)
    await db_session.flush()
    artifact = ProcessingArtifact(
        import_job_id=job.id,
        file_id=checkpoint_file.id,
        stage=ImportJobStage.splitting,
        artifact_type="llm_split_checkpoint",
        artifact_version="a" * 64,
        checksum=checkpoint_file.sha256,
    )
    db_session.add(artifact)
    await db_session.flush()
    window = ImportSplitWindow(
        job_id=job.id,
        plan_version="split-v1",
        window_hash="b" * 64,
        source_hash="c" * 64,
        config_hash="d" * 64,
        core={"start": 0, "end": 8},
        visible={"unit_start": 0, "unit_end": 8},
        state="validated",
        result_artifact_id=artifact.id,
    )
    db_session.add(window)
    await db_session.flush()
    window_id = window.id

    summary = await delete_import(db_session, job.id, actor=ADMIN)

    assert await db_session.get(ImportSplitWindow, window_id) is None
    assert await db_session.get(ImportJob, job.id) is None
    assert await db_session.get(ProcessingArtifact, artifact.id) is None
    assert await db_session.get(File, checkpoint_file.id) is None
    assert summary.deleted_artifacts == 1
    assert summary.deleted_files == 1


@pytest.mark.asyncio
async def test_prune_superseded_failed_jobs_cleans_unreferenced_failures_and_keeps_referenced(
    db_session,
):
    """成功后自动清理同卷无引用的纯失败记录，但不误删仍被保留题目配图或批次引用的失败记录。"""
    from app.services.imports.deletion import prune_superseded_failed_jobs_sync

    batch_failed, paper, failed_job = await _paper_job(
        db_session, title="成功后覆盖清理失败记录"
    )
    failed_job.status = ImportJobStatus.failed
    paper.created_by_job_id = failed_job.id
    paper.current_result_job_id = None

    batch_ok = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    db_session.add(batch_ok)
    await db_session.flush()
    succeeded_job = ImportJob(
        batch_id=batch_ok.id,
        paper_id=paper.id,
        job_type=ImportJobType.reparse,
        parent_job_id=failed_job.id,
        status=ImportJobStatus.succeeded,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    cancelled_job = ImportJob(
        batch_id=batch_ok.id,
        paper_id=paper.id,
        job_type=ImportJobType.resplit,
        status=ImportJobStatus.cancelled,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    db_session.add_all([succeeded_job, cancelled_job])
    await db_session.flush()

    orphan_file = File(
        storage_key=f"artifacts/{uuid.uuid4()}.json",
        original_filename="failed-layout.json",
        mime_type="application/json",
        size_bytes=16,
        sha256=uuid.uuid4().hex * 2,
        file_type="mineru_raw_json",
    )
    db_session.add(orphan_file)
    await db_session.flush()
    db_session.add(
        ProcessingArtifact(
            import_job_id=failed_job.id,
            file_id=orphan_file.id,
            stage=ImportJobStage.mineru,
            artifact_type="mineru_raw_json",
            artifact_version="v1",
            checksum=orphan_file.sha256,
        )
    )
    await db_session.flush()

    failed_id = failed_job.id
    failed_batch_id = batch_failed.id
    orphan_file_id = orphan_file.id
    succeeded_id = succeeded_job.id
    cancelled_id = cancelled_job.id

    summary = await db_session.run_sync(
        lambda sync: prune_superseded_failed_jobs_sync(
            sync, paper_id=paper.id, keep_job_id=succeeded_id
        )
    )
    await db_session.commit()

    assert summary.deleted_jobs == 1
    assert summary.deleted_artifacts == 1
    assert summary.deleted_files == 1
    assert await db_session.get(ImportJob, failed_id) is None
    assert await db_session.get(ImportBatch, failed_batch_id) is None
    assert await db_session.get(File, orphan_file_id) is None
    assert await db_session.get(ImportJob, succeeded_id) is not None
    assert await db_session.get(ImportJob, cancelled_id) is not None
    refreshed_paper = await db_session.get(Paper, paper.id)
    assert refreshed_paper is not None
    assert refreshed_paper.created_by_job_id == succeeded_id


@pytest.mark.asyncio
async def test_prune_superseded_failed_jobs_overwrites_failed_zjw_batch_items(
    db_session,
):
    """组卷网试卷重跑或新批次成功后，覆盖同卷与同地址的历史 failed 批次项并删除旧失败任务。"""
    from app.models import ImportBatchItem, ImportBatchItemStatus
    from app.services.imports.deletion import prune_superseded_failed_jobs_sync

    url = "https://zujuan.xkw.com/11p9988776.html"
    batch_main = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
    batch_old = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
    db_session.add_all([batch_main, batch_old])
    await db_session.flush()

    paper = Paper(
        paper_title="组卷网覆盖清理样例",
        subject="math",
        source_provider="zjw",
        source_url=url,
    )
    db_session.add(paper)
    await db_session.flush()

    failed_job = ImportJob(
        batch_id=batch_main.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        source_url=url,
        status=ImportJobStatus.failed,
        error_code="ZJW_ASSET_UNAVAILABLE",
        error_detail={"message": "题目图片无法安全下载", "retryable": True},
        stage_inputs={"source_url": url},
        stage_states={},
        stage_outputs={},
    )
    succeeded_job = ImportJob(
        batch_id=batch_main.id,
        paper_id=paper.id,
        job_type=ImportJobType.reparse,
        source_url=url,
        status=ImportJobStatus.succeeded,
        stage_inputs={"source_url": url},
        stage_states={},
        stage_outputs={},
    )
    db_session.add_all([failed_job, succeeded_job])
    await db_session.flush()
    succeeded_job.parent_job_id = failed_job.id
    paper.created_by_job_id = failed_job.id

    item_same_batch = ImportBatchItem(
        batch_id=batch_main.id,
        source_order=1,
        source_url=url,
        canonical_url=url,
        paper_title=paper.paper_title,
        paper_id=paper.id,
        job_id=failed_job.id,
        status=ImportBatchItemStatus.failed,
        error_code="ZJW_ASSET_UNAVAILABLE",
        error_detail={"message": "题目图片无法安全下载"},
    )
    item_old_batch = ImportBatchItem(
        batch_id=batch_old.id,
        source_order=1,
        source_url=url,
        canonical_url=url,
        paper_title="历史失败条目",
        paper_id=None,
        job_id=None,
        status=ImportBatchItemStatus.failed,
        error_code="RECOGNITION_REVIEW_FAILED",
        error_detail={"message": "识别处理失败"},
    )
    db_session.add_all([item_same_batch, item_old_batch])
    await db_session.flush()

    failed_id = failed_job.id
    succeeded_id = succeeded_job.id
    same_item_id = item_same_batch.id
    old_item_id = item_old_batch.id

    summary = await db_session.run_sync(
        lambda sync: prune_superseded_failed_jobs_sync(
            sync, paper_id=paper.id, keep_job_id=succeeded_id
        )
    )
    await db_session.commit()

    assert summary.deleted_jobs == 1
    assert await db_session.get(ImportJob, failed_id) is None
    assert await db_session.get(ImportJob, succeeded_id) is not None

    refreshed_same = await db_session.get(ImportBatchItem, same_item_id)
    assert refreshed_same is not None
    assert refreshed_same.status is ImportBatchItemStatus.awaiting_review
    assert refreshed_same.job_id == succeeded_id
    assert refreshed_same.error_code is None
    assert refreshed_same.error_detail is None

    refreshed_old = await db_session.get(ImportBatchItem, old_item_id)
    assert refreshed_old is not None
    assert refreshed_old.status is ImportBatchItemStatus.duplicate
    assert refreshed_old.paper_id == paper.id
    assert refreshed_old.job_id is None
    assert refreshed_old.error_code is None
    assert refreshed_old.error_detail is None


@pytest.mark.asyncio
async def test_prune_superseded_failed_jobs_ignores_cancelled_batch_item_reference(
    db_session,
):
    """已取消的历史批次项仍指向旧失败任务时，重解析成功后应自动清理该失败任务并保留取消项状态。"""
    from app.models import ImportBatchItem, ImportBatchItemStatus
    from app.services.imports.deletion import prune_superseded_failed_jobs_sync

    url = "https://zujuan.xkw.com/11p9988777.html"
    batch_cancelled = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
    db_session.add(batch_cancelled)
    await db_session.flush()

    paper = Paper(
        paper_title="取消批次后重解析成功样例",
        subject="math",
        source_provider="zjw",
        source_url=url,
    )
    db_session.add(paper)
    await db_session.flush()

    failed_job = ImportJob(
        batch_id=batch_cancelled.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        source_url=url,
        status=ImportJobStatus.failed,
        error_code="ZJW_QUESTION_FAILED",
        error_detail={"message": "BusinessError: 逐题识别未完成", "retryable": True},
        stage_inputs={"source_url": url},
        stage_states={},
        stage_outputs={},
    )
    succeeded_job = ImportJob(
        batch_id=batch_cancelled.id,
        paper_id=paper.id,
        job_type=ImportJobType.reparse,
        source_url=url,
        status=ImportJobStatus.succeeded,
        stage_inputs={"source_url": url},
        stage_states={},
        stage_outputs={},
    )
    db_session.add_all([failed_job, succeeded_job])
    await db_session.flush()
    succeeded_job.parent_job_id = failed_job.id
    paper.created_by_job_id = failed_job.id
    paper.current_result_job_id = succeeded_job.id

    cancelled_item = ImportBatchItem(
        batch_id=batch_cancelled.id,
        source_order=1,
        source_url=url,
        canonical_url=url,
        paper_title=paper.paper_title,
        paper_id=paper.id,
        job_id=failed_job.id,
        status=ImportBatchItemStatus.cancelled,
    )
    db_session.add(cancelled_item)
    await db_session.flush()

    failed_id = failed_job.id
    succeeded_id = succeeded_job.id
    cancelled_item_id = cancelled_item.id

    summary = await db_session.run_sync(
        lambda sync: prune_superseded_failed_jobs_sync(
            sync, paper_id=paper.id, keep_job_id=succeeded_id
        )
    )
    await db_session.commit()

    assert summary.deleted_jobs == 1
    assert await db_session.get(ImportJob, failed_id) is None
    assert await db_session.get(ImportJob, succeeded_id) is not None

    refreshed_item = await db_session.get(
        ImportBatchItem, cancelled_item_id, populate_existing=True
    )
    assert refreshed_item is not None
    assert refreshed_item.status is ImportBatchItemStatus.cancelled
    assert refreshed_item.job_id is None

    refreshed_paper = await db_session.get(Paper, paper.id, populate_existing=True)
    assert refreshed_paper is not None
    assert refreshed_paper.created_by_job_id == succeeded_id
    assert refreshed_paper.current_result_job_id == succeeded_id



