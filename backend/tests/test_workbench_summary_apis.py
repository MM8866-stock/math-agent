"""导入全局汇总、按卷审核上下文与工作台待办角标接口回归测试。"""

import uuid
from datetime import timedelta

import pytest

from app.api.dependencies import Identity, UserRole
from app.models import (
    CandidateStatus,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    QuestionCandidate,
    QuestionType,
)
from app.services.imports.recognition import PIPELINE_MINERU_REGION
from app.services.questions.paper_review import count_actionable_review_papers, list_papers
from tests.test_review_api import _make_import


@pytest.fixture(autouse=True)
def isolated_database(request):
    if "db_session" in request.fixturenames:
        request.getfixturevalue("clean_business_tables")


@pytest.mark.asyncio
async def test_import_list_summary_and_active_status_filter(client, db_session):
    """导入列表返回不受分页/状态限制的全局汇总，并支持 status=active 合并排队与处理中。"""
    p_queued, j_queued = await _make_import(db_session)
    p_queued.source_provider = "local_upload"
    p_queued.paper_title = "排队试卷"
    j_queued.status = ImportJobStatus.queued

    p_running, j_running = await _make_import(db_session)
    p_running.source_provider = "local_upload"
    p_running.paper_title = "运行试卷"
    j_running.status = ImportJobStatus.running

    p_crop, j_crop = await _make_import(db_session)
    p_crop.source_provider = "local_upload"
    p_crop.paper_title = "待裁剪试卷"
    j_crop.status = ImportJobStatus.awaiting_region_review
    j_crop.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}

    p_review, j_review = await _make_import(db_session)
    p_review.source_provider = "local_upload"
    p_review.paper_title = "待审核试卷"
    j_review.status = ImportJobStatus.succeeded
    j_review.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}
    j_review.stage_states = {"question_review": {"status": "pending"}}

    p_failed, j_failed = await _make_import(db_session)
    p_failed.source_provider = "local_upload"
    p_failed.paper_title = "失败试卷"
    j_failed.status = ImportJobStatus.failed

    await db_session.commit()

    # 即使每页只取 1 条且筛选 failed，summary 依然给出该来源的全局真实计数。
    resp = await client.get(
        "/api/v1/imports",
        params={"source": "local_upload", "completion": "other", "status": "failed", "page": 1, "page_size": 1},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert len(body["items"]) == 1
    assert body["summary"] == {
        "active_count": 2,
        "awaiting_crop_count": 1,
        "review_pending_count": 1,
        "failed_count": 1,
        "completed_count": 0,
    }

    active_resp = await client.get(
        "/api/v1/imports",
        params={"source": "local_upload", "completion": "other", "status": "active"},
    )
    assert active_resp.status_code == 200
    active_ids = {item["id"] for item in active_resp.json()["items"]}
    assert active_ids == {str(j_queued.id), str(j_running.id)}


@pytest.mark.asyncio
async def test_replaced_pending_import_leaves_worklist_and_summary(client, db_session):
    paper, historical = await _make_import(db_session)
    historical.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}
    historical.stage_states = {"question_review": {"status": "pending"}}
    current = ImportJob(
        batch_id=historical.batch_id,
        paper_id=paper.id,
        job_type=historical.job_type,
        status=ImportJobStatus.succeeded,
        stage_inputs=historical.stage_inputs,
        stage_states={"question_review": {"status": "succeeded"}},
        created_at=historical.created_at + timedelta(seconds=1),
    )
    newer_pending = ImportJob(
        batch_id=historical.batch_id,
        paper_id=paper.id,
        job_type=historical.job_type,
        status=ImportJobStatus.succeeded,
        stage_inputs=historical.stage_inputs,
        stage_states={"question_review": {"status": "pending"}},
        created_at=historical.created_at + timedelta(seconds=2),
    )
    db_session.add_all([current, newer_pending])
    await db_session.flush()
    paper.current_result_job_id = current.id
    await db_session.commit()

    for completion, expected in [("other", newer_pending), ("completed", current)]:
        response = await client.get("/api/v1/imports", params={"completion": completion})
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        assert [job["id"] for job in body["items"]] == [str(expected.id)]
        assert body["summary"]["review_pending_count"] == 1
        assert body["summary"]["completed_count"] == 1
    history = await client.get(f"/api/v1/imports/{historical.id}")
    assert history.status_code == 200
    assert history.json()["stage_states"]["question_review"]["status"] == "pending"


@pytest.mark.asyncio
async def test_paper_candidates_returns_paper_summary_even_when_pending_empty(client, db_session):
    """按卷审核在默认 pending 为空时仍返回真实试卷标题与各状态计数；不存在的试卷返回 null。"""
    paper, job = await _make_import(db_session)
    paper.paper_title = "2026年浦东二模数学"
    job.status = ImportJobStatus.succeeded
    job.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}
    job.stage_states = {"extracting_questions": {"status": "succeeded"}}

    db_session.add_all(
        [
            QuestionCandidate(
                import_job_id=job.id,
                source_order=1,
                question_type=QuestionType.choice,
                stem_text="已通过题",
                status=CandidateStatus.approved,
                content_fingerprint="1" * 64,
            ),
            QuestionCandidate(
                import_job_id=job.id,
                source_order=2,
                question_type=QuestionType.choice,
                stem_text="已拒绝题",
                status=CandidateStatus.rejected,
                content_fingerprint="2" * 64,
            ),
        ]
    )
    await db_session.commit()

    resp = await client.get(
        f"/api/v1/reviews/papers/{paper.id}/candidates",
        params={"status": "pending"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["items"] == []
    assert body["total"] == 0
    assert body["paper"] == {
        "paper_id": str(paper.id),
        "paper_title": "2026年浦东二模数学",
        "total_count": 2,
        "pending_count": 0,
        "approved_count": 1,
        "manual_approved_count": 0,
        "rejected_count": 1,
        "regenerating_count": 0,
        "regeneration_failed_count": 0,
    }

    missing = await client.get(
        f"/api/v1/reviews/papers/{uuid.uuid4()}/candidates",
        params={"status": "pending"},
    )
    assert missing.status_code == 200
    assert missing.json()["paper"] is None


@pytest.mark.asyncio
async def test_workbench_counts_aggregates_imports_and_actionable_reviews(client, db_session):
    """工作台角标接口准确汇总待裁剪/失败任务数与待处理审核试卷数。"""
    p_crop, j_crop = await _make_import(db_session)
    p_crop.source_provider = "local_upload"
    j_crop.status = ImportJobStatus.awaiting_region_review
    j_crop.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}

    p_fail, j_fail = await _make_import(db_session)
    p_fail.source_provider = "zjw"
    j_fail.status = ImportJobStatus.failed

    p_review, j_review = await _make_import(db_session)
    p_review.source_provider = "local_upload"
    j_review.status = ImportJobStatus.succeeded
    j_review.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}
    db_session.add(
        QuestionCandidate(
            import_job_id=j_review.id,
            source_order=1,
            question_type=QuestionType.fill_blank,
            stem_text="待审核题",
            status=CandidateStatus.review_required,
            content_fingerprint="3" * 64,
        )
    )
    await db_session.commit()

    resp = await client.get("/api/v1/imports/workbench-counts")
    assert resp.status_code == 200
    assert resp.json() == {
        "import_attention_count": 2,
        "awaiting_crop_jobs": 1,
        "failed_jobs": 1,
        "active_jobs": 0,
        "review_actionable_papers": 1,
    }


@pytest.mark.asyncio
async def test_superseded_actionable_job_not_counted_after_newer_approved_job(client, db_session):
    """同一试卷旧任务有待审题、但被更新的无待审题任务覆盖时，不应误算待处理计数。"""
    paper, old_job = await _make_import(db_session)
    old_job.status = ImportJobStatus.succeeded
    old_job.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}
    old_job.stage_states = {"extracting_questions": {"status": "succeeded"}}
    db_session.add(
        QuestionCandidate(
            import_job_id=old_job.id,
            source_order=1,
            question_type=QuestionType.fill_blank,
            stem_text="旧任务待审题",
            status=CandidateStatus.review_required,
            content_fingerprint="4" * 64,
        )
    )

    newer_job = ImportJob(
        batch_id=old_job.batch_id,
        paper_id=paper.id,
        job_type=ImportJobType.reparse,
        status=ImportJobStatus.succeeded,
        stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION},
        stage_states={"extracting_questions": {"status": "succeeded"}},
        created_at=old_job.created_at + timedelta(seconds=1),
    )
    db_session.add(newer_job)
    await db_session.flush()
    paper.current_result_job_id = newer_job.id
    db_session.add(
        QuestionCandidate(
            import_job_id=newer_job.id,
            source_order=1,
            question_type=QuestionType.fill_blank,
            stem_text="新任务已通过题",
            status=CandidateStatus.approved,
            content_fingerprint="5" * 64,
        )
    )
    await db_session.commit()

    admin = Identity(user_id=uuid.uuid4(), role=UserRole.admin)
    assert await count_actionable_review_papers(db_session, admin) == 0
    papers_resp = await client.get("/api/v1/reviews/papers", params={"status": "actionable"})
    assert papers_resp.status_code == 200
    assert papers_resp.json()["total"] == 0
    counts_resp = await client.get("/api/v1/imports/workbench-counts")
    assert counts_resp.status_code == 200
    assert counts_resp.json()["review_actionable_papers"] == 0


@pytest.mark.asyncio
async def test_non_admin_review_visibility_isolation_on_generated_projections(db_session):
    """非管理员仅可见自己创建的未发布待审试卷与全员可见的已发布待审试卷。"""
    owner_id = uuid.uuid4()
    other_id = uuid.uuid4()

    p_private, j_private = await _make_import(db_session)
    j_private.job_type = ImportJobType.initial_import
    j_private.status = ImportJobStatus.succeeded
    j_private.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}
    j_private.stage_states = {"extracting_questions": {"status": "succeeded"}}
    p_private.current_result_job_id = None
    batch_private = await db_session.get(ImportBatch, j_private.batch_id)
    assert batch_private is not None
    batch_private.created_by = owner_id
    db_session.add(
        QuestionCandidate(
            import_job_id=j_private.id,
            source_order=1,
            question_type=QuestionType.choice,
            stem_text="所有者未发布待审题",
            status=CandidateStatus.review_required,
            content_fingerprint="6" * 64,
        )
    )

    p_published, j_published = await _make_import(db_session)
    j_published.job_type = ImportJobType.initial_import
    j_published.status = ImportJobStatus.succeeded
    j_published.stage_inputs = {}
    p_published.current_result_job_id = j_published.id
    batch_published = await db_session.get(ImportBatch, j_published.batch_id)
    assert batch_published is not None
    batch_published.created_by = other_id
    db_session.add(
        QuestionCandidate(
            import_job_id=j_published.id,
            source_order=1,
            question_type=QuestionType.choice,
            stem_text="历史共享已发布待审题",
            status=CandidateStatus.review_required,
            content_fingerprint="7" * 64,
        )
    )
    await db_session.commit()

    owner_ident = Identity(user_id=owner_id, role=UserRole.user)
    other_ident = Identity(user_id=other_id, role=UserRole.user)
    admin_ident = Identity(user_id=uuid.uuid4(), role=UserRole.admin)

    assert await count_actionable_review_papers(db_session, owner_ident) == 2
    assert await count_actionable_review_papers(db_session, other_ident) == 1
    assert await count_actionable_review_papers(db_session, admin_ident) == 2

    other_list = await list_papers(db_session, other_ident, "actionable", 1, 20)
    assert [item["paper_id"] for item in other_list["items"]] == [p_published.id]
    owner_list = await list_papers(db_session, owner_ident, "actionable", 1, 20)
    assert {item["paper_id"] for item in owner_list["items"]} == {p_private.id, p_published.id}
