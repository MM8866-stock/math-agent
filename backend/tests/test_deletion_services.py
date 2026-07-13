import uuid

import pytest
from sqlalchemy import delete, select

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
    QuestionQuality,
    QuestionType,
)
from app.services.imports.deletion import delete_import, delete_job_result
from app.services.questions.deletion import delete_question
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import USER_ID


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
    _, paper, job = await _paper_job(db_session, title="当前结果")

    with pytest.raises(BusinessError) as caught:
        await delete_job_result(db_session, job.id, actor=ADMIN)

    assert caught.value.code is ErrorCode.RESULT_IS_CURRENT
    assert (await db_session.get(ImportJob, job.id)).status is ImportJobStatus.succeeded
    assert paper.current_result_job_id == job.id


@pytest.mark.asyncio
async def test_delete_historical_result_keeps_shared_files_and_referenced_question(
    db_session,
):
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
async def test_delete_import_removes_only_now_unreferenced_questions(db_session):
    batch, first_paper, first_job = await _paper_job(
        db_session,
        title="待删除试卷",
    )
    _, second_paper, second_job = await _paper_job(
        db_session,
        title="保留试卷",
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

    assert await db_session.get(Paper, first_paper.id) is None
    assert await db_session.get(Paper, second_paper.id) is not None
    assert await db_session.get(Question, shared.id) is not None
    assert await db_session.get(Question, unique.id) is None
    assert summary.deleted_papers == 1
    assert summary.deleted_questions == 1
    assert summary.retained_questions == 1


@pytest.mark.asyncio
async def test_delete_question_requires_zero_paper_references(db_session):
    _, paper, job = await _paper_job(db_session, title="题目删除保护")
    question = _question("受保护题", created_by_job_id=job.id)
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

    with pytest.raises(BusinessError) as caught:
        await delete_question(db_session, question.id, actor=ADMIN)
    assert caught.value.code is ErrorCode.RESOURCE_IN_USE

    await db_session.execute(
        delete(PaperQuestion).where(PaperQuestion.question_id == question.id)
    )
    await delete_question(db_session, question.id, actor=ADMIN)

    assert await db_session.get(Question, question.id) is None
