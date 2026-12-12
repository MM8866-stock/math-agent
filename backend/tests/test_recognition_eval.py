"""已退役实验的历史结果与重处理门禁。"""
import uuid
from types import SimpleNamespace
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool
from app.models import ImportBatch, ImportJob, ImportJobStatus, ImportJobStage, ImportJobType, Paper
from app.services.imports import recognition_eval
from app.services.imports.recognition import EVALUATION_FLAG, PIPELINE_REGION
from app.utils.errors import BusinessError
HASH = "ab" * 32


def _binding(name: str) -> dict:
    return {
        "binding_id": str(uuid.uuid4()),
        "config_version": 1,
        "purpose": "question_extract_vision",
        "model_name": name,
        "supports_images": True,
        "request_parameters": {},
    }


def test_summary_counts_sides_and_keeps_unknown_durations_empty():
    """验证汇总按路统计成功失败与耗时，未知耗时保持为空。"""
    rows = [
        {"a": {"status": "succeeded", "seconds": 2.0}, "b": {"status": "failed", "seconds": 1.0}, "evaluation": {"verdict": "a_better"}},
        {"a": {"status": "failed", "seconds": None}, "b": {"status": "succeeded", "seconds": 3.5, "mineru_seconds": 2.5, "llm_seconds": 1.0}, "evaluation": {"verdict": "pending"}},
    ]
    summary = recognition_eval.summarize(rows, None, 120.0)
    assert summary["question_count"] == 2
    assert (summary["a_succeeded"], summary["a_failed"], summary["b_succeeded"], summary["b_failed"]) == (1, 1, 1, 1)
    assert summary["a_seconds_total"] == 2.0
    assert summary["b_seconds_total"] == 4.5
    assert summary["b_mineru_seconds_total"] == 2.5
    assert summary["shared_prep_seconds"] is None
    assert (summary["evaluated"], summary["pending_evaluation"]) == (1, 1)


@pytest.fixture
def evaluation_sessions(setup_database):
    """提供绑定测试库的会话工厂，用例结束后释放引擎。"""
    from tests.conftest import TEST_DB_SYNC_URL

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        engine.dispose()


def _database_job(db, *, evaluation=True) -> ImportJob:
    from tests.conftest import USER_ID

    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="识别对照数据库用例", source_provider="local_upload", content_hash=uuid.uuid4().hex)
    db.add_all([batch, paper])
    db.flush()
    inputs = {
        "pipeline_version": PIPELINE_REGION,
        "recognition_mode": "vision_llm",
        "extract_binding": _binding("vision"),
        "evaluation_text_binding": _binding("text"),
        "layout_config": {},
    }
    if evaluation:
        inputs[EVALUATION_FLAG] = True
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.queued,
        current_stage=ImportJobStage.extracting_questions,
        stage_inputs=inputs,
        stage_outputs={},
        stage_states={},
    )
    db.add(job)
    db.commit()
    return job


def test_database_non_evaluation_job_has_no_comparison(evaluation_sessions):
    """验证非对比任务查询对比详情时报错。"""
    with evaluation_sessions() as db:
        job = _database_job(db, evaluation=False)
        with pytest.raises(BusinessError):
            recognition_eval.evaluation_detail(db, job.id, SimpleNamespace(user_id=None, role="admin"))


@pytest.mark.asyncio
async def test_reprocess_api_rejects_evaluation_job(client, db_session, clean_business_tables):
    """重新处理会把结果推进正式流水线，实验任务必须被拒绝。"""

    from app.api.dependencies import Identity, UserRole, get_current_identity
    from app.main import app

    batch = ImportBatch(created_by=uuid.uuid4(), source="local_upload", input_payload={})
    paper = Paper(paper_title="识别对照重处理", source_provider="local_upload")
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
        current_stage=ImportJobStage.extracting_questions,
        stage_inputs={
            "pipeline_version": PIPELINE_REGION,
            "evaluation_text_binding": _binding("text"),
            EVALUATION_FLAG: True,
        },
        stage_outputs={},
        stage_states={},
    )
    db_session.add(job)
    await db_session.commit()
    app.dependency_overrides[get_current_identity] = lambda: Identity(user_id=uuid.uuid4(), role=UserRole.admin)

    response = await client.post(f"/api/v1/imports/{job.id}/reprocess", json={"mode": "reparse"})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "识别对照" in response.json()["error"]["message"]
