"""模块职责：后端自动化测试（backend/tests/test_deletion_api.py）。"""

import uuid

import pytest

from app.api.dependencies import Identity, UserRole, get_current_identity
from app.main import app
from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    Question,
    QuestionQuality,
    QuestionType,
)
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import USER_ID

pytestmark = pytest.mark.usefixtures("committed_case")


async def _jobs(db_session):
    batch = ImportBatch(
        created_by=USER_ID,
        source="local_upload",
        input_payload={},
    )
    paper = Paper(
        paper_title=f"删除接口-{uuid.uuid4().hex[:8]}",
        source_provider="local_upload",
    )
    db_session.add_all([batch, paper])
    await db_session.flush()
    current = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    historical = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.resplit,
        status=ImportJobStatus.failed,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    db_session.add_all([current, historical])
    await db_session.flush()
    paper.created_by_job_id = current.id
    paper.current_result_job_id = current.id
    await db_session.flush()
    return paper, current, historical


@pytest.mark.asyncio
async def test_delete_historical_result_and_reject_current_result(client, db_session):
    """校验可删除历史结果，但删除当前结果返回 409 RESULT_IS_CURRENT。"""
    _, current, historical = await _jobs(db_session)

    deleted = await client.delete(
        f"/api/v1/import-jobs/{historical.id}/result"
    )
    current_result = await client.delete(
        f"/api/v1/import-jobs/{current.id}/result"
    )

    assert deleted.status_code == 200
    assert deleted.json()["deleted_candidates"] == 0
    assert current_result.status_code == 409
    assert current_result.json()["error"]["code"] == "RESULT_IS_CURRENT"


@pytest.mark.asyncio
async def test_delete_all_historical_results_for_paper(client, db_session):
    """校验按论文批量删除历史结果会把任务标记为已删除。"""
    paper, _, historical = await _jobs(db_session)

    response = await client.delete(
        f"/api/v1/papers/{paper.id}/historical-results"
    )

    assert response.status_code == 200
    assert (await db_session.get(ImportJob, historical.id)).status is ImportJobStatus.result_deleted


@pytest.mark.asyncio
async def test_delete_import_keeps_paper(client, db_session):
    """校验删除导入记录保留论文，并清空当前结果指针。"""
    paper, current, historical = await _jobs(db_session)
    historical.status = ImportJobStatus.result_deleted
    await db_session.flush()

    response = await client.delete(f"/api/v1/imports/{current.id}")

    assert response.status_code == 200
    assert response.json()["deleted_papers"] == 0
    assert response.json()["deleted_jobs"] == 1
    saved = await db_session.get(Paper, paper.id)
    assert saved is not None
    assert saved.created_by_job_id is None
    assert saved.current_result_job_id is None
    assert await db_session.get(ImportJob, current.id) is None


@pytest.mark.asyncio
async def test_delete_failed_import_drops_its_empty_paper(client, db_session):
    """导入失败留下的空试卷：删掉任务后试卷也不该再留着。"""

    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(
        paper_title=f"失败导入-{uuid.uuid4().hex[:8]}",
        source_provider="local_upload",
    )
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.failed,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    db_session.add(job)
    await db_session.flush()
    paper.created_by_job_id = job.id
    await db_session.flush()

    response = await client.delete(f"/api/v1/imports/{job.id}")

    assert response.status_code == 200
    assert response.json()["deleted_papers"] == 1
    assert await db_session.get(ImportJob, job.id) is None
    assert await db_session.get(Paper, paper.id) is None


@pytest.mark.asyncio
async def test_delete_question_api_detaches_referenced_papers(client, db_session):
    """校验被试卷引用的题目可以删除：接口解除引用后删除题目并回报影响范围。

    b647890a（题目库支持删除题目并解除引用它的试卷）之后，「被引用」不再是拒绝理由：
    题目从引用它的试卷中移除，接口返回 detached_papers。原先断言 409 RESOURCE_IN_USE
    的是更早的语义。
    """
    paper, current, _ = await _jobs(db_session)
    question = Question(
        question_type=QuestionType.subjective,
        stem_text="删除接口解除引用题",
        content_fingerprint="f" * 64,
        quality_status=QuestionQuality.active,
    )
    db_session.add(question)
    await db_session.flush()
    db_session.add(
        PaperQuestion(
            paper_id=paper.id,
            question_id=question.id,
            source_order=1,
            linked_by_job_id=current.id,
        )
    )
    await db_session.flush()

    response = await client.delete(f"/api/v1/questions/{question.id}")

    assert response.status_code == 200
    assert response.json()["detached_papers"] == 1
    assert await db_session.get(Question, question.id) is None
    assert await db_session.get(Paper, paper.id) is not None


@pytest.mark.asyncio
async def test_non_admin_cannot_use_deletion_endpoints(client, db_session):
    """校验非管理员调用各删除接口一律返回 403。"""
    paper, current, historical = await _jobs(db_session)
    question = Question(
        question_type=QuestionType.subjective,
        stem_text="普通用户不能删除",
        content_fingerprint="9" * 64,
        quality_status=QuestionQuality.active,
    )
    db_session.add(question)
    await db_session.commit()
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=USER_ID,
        role=UserRole.user,
    )

    responses = [
        await client.delete(f"/api/v1/import-jobs/{historical.id}/result"),
        await client.delete(f"/api/v1/imports/{current.id}"),
        await client.delete(f"/api/v1/papers/{paper.id}/historical-results"),
        await client.delete(f"/api/v1/questions/{question.id}"),
    ]

    assert [response.status_code for response in responses] == [403, 403, 403, 403]
