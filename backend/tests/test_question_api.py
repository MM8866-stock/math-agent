"""模块职责：后端自动化测试（backend/tests/test_question_api.py）。"""

from datetime import datetime, timedelta, timezone
import uuid

import pytest
from sqlalchemy import select

from app.models import (
    CandidateStatus,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
)
from tests.conftest import USER_ID


async def _make_question_with_source(
    db_session,
    *,
    stem_text=None,
    question_type=QuestionType.choice,
    quality_status=QuestionQuality.active,
    exam_year=2026,
    region=None,
    exam_type="期末",
):
    marker = uuid.uuid4().hex[:8]
    batch = ImportBatch(
        created_by=USER_ID,
        source="zjw",
        input_payload={"marker": marker},
    )
    paper = Paper(
        paper_title=f"来源试卷-{marker}",
        source_provider="zjw",
        source_external_id=marker,
        subject="math",
        grade="grade_11",
        exam_year=exam_year,
        region=region or f"区域-{marker}",
        exam_type=exam_type,
    )
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
    )
    db_session.add(job)
    await db_session.flush()
    question = Question(
        question_type=question_type,
        stem_text=stem_text or f"唯一题干-{marker}",
        options_json=(
            [{"key": "A", "text": "1"}, {"key": "B", "text": "2"}]
            if question_type is QuestionType.choice
            else None
        ),
        answer_text=None,
        solution_text=None,
        formulas=None,
        figures=None,
        content_fingerprint=marker.ljust(64, "d"),
        subject="math",
        grade="grade_11",
        quality_status=quality_status,
        created_by_job_id=job.id,
    )
    db_session.add(question)
    await db_session.flush()
    relation = PaperQuestion(
        paper_id=paper.id,
        question_id=question.id,
        source_order=2,
        question_no="二、1",
        linked_by_job_id=job.id,
    )
    db_session.add(relation)
    await db_session.flush()
    return question, paper, job


@pytest.mark.asyncio
async def test_list_questions_searches_stem_and_secondary_number(client, db_session):
    """确认题目列表支持按题干与副题号搜索。"""
    question, _, _ = await _make_question_with_source(
        db_session,
        stem_text="只用于题干检索的函数题",
    )

    by_stem = await client.get(
        "/api/v1/questions", params={"q": "题干检索"}
    )
    by_number = await client.get(
        "/api/v1/questions", params={"q": str(question.question_number)}
    )

    assert by_stem.status_code == 200
    assert [item["id"] for item in by_stem.json()["items"]] == [str(question.id)]
    assert [item["id"] for item in by_number.json()["items"]] == [
        str(question.id)
    ]


@pytest.mark.asyncio
async def test_list_questions_filters_through_paper_sources(client, db_session):
    """确认题目列表可通过试卷来源条件筛选并返回试卷数。"""
    region = f"来源筛选-{uuid.uuid4().hex[:8]}"
    question, _, _ = await _make_question_with_source(
        db_session,
        region=region,
        exam_year=2025,
        exam_type="期中",
    )

    response = await client.get(
        "/api/v1/questions",
        params={
            "subject": "math",
            "question_type": "choice",
            "grade": "grade_11",
            "exam_year": 2025,
            "region": region,
            "exam_type": "期中",
        },
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [str(question.id)]
    assert response.json()["items"][0]["paper_count"] == 1


@pytest.mark.asyncio
async def test_question_detail_returns_low_weight_number_and_full_content(
    client, db_session
):
    """确认题目详情返回低权重题号与完整内容字段。"""
    question, _, _ = await _make_question_with_source(db_session)

    response = await client.get(f"/api/v1/questions/{question.id}")

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(question.id)
    assert body["question_number"] == question.question_number
    assert body["options_json"] == question.options_json
    assert body["answer_text"] is None
    assert body["solution_text"] is None
    assert body["paper_count"] == 1


@pytest.mark.asyncio
async def test_patch_question_updates_fingerprint_and_nullable_content(
    clean_business_tables, client, db_session, monkeypatch
):
    """确认修改题目会更新指纹与可空内容，并触发向量刷新派发。"""
    question, _, _ = await _make_question_with_source(db_session)
    old_fingerprint = question.content_fingerprint
    db_session.add(
        QuestionEmbedding(
            question_id=question.id,
            embedding_model="BAAI/bge-m3",
            embedding_dimension=1024,
            output_dtype="float32",
            embedding_version="siliconflow:bge-m3:v1",
            content_hash=question.content_fingerprint,
            embedding=[1.0] + [0.0] * 1023,
        )
    )
    await db_session.flush()

    calls = []
    monkeypatch.setattr(
        "app.api.questions.dispatch_question_embedding_refresh.delay",
        lambda question_id: calls.append(question_id),
    )
    response = await client.patch(
        f"/api/v1/questions/{question.id}",
        json={
            "version": question.version,
            "stem_text": "修改后的正式题题干",
            "answer_text": None,
            "solution_text": None,
        },
    )

    assert response.status_code == 200
    assert response.json()["stem_text"] == "修改后的正式题题干"
    assert response.json()["content_fingerprint"] != old_fingerprint
    assert response.json()["answer_text"] is None
    assert response.json()["solution_text"] is None
    embedding = await db_session.scalar(
        select(QuestionEmbedding).where(
            QuestionEmbedding.question_id == question.id
        )
    )
    assert embedding is None
    assert calls == [str(question.id)]


@pytest.mark.asyncio
async def test_patch_content_edit_bumps_version_exactly_once(clean_business_tables, client, db_session):
    """内容编辑一次只递增一个版本，不因内部 flush 顺序多算一次。"""
    question, _, _ = await _make_question_with_source(db_session)
    old_fingerprint = question.content_fingerprint
    db_session.add(
        QuestionEmbedding(
            question_id=question.id,
            embedding_model="BAAI/bge-m3",
            embedding_dimension=1024,
            output_dtype="float32",
            embedding_version="siliconflow:bge-m3:v1",
            content_hash=question.content_fingerprint,
            embedding=[1.0] + [0.0] * 1023,
        )
    )
    await db_session.flush()
    version_before = question.version
    assert question.updated_by is None

    response = await client.patch(
        f"/api/v1/questions/{question.id}",
        json={"version": version_before, "stem_text": "版本号只应加一"},
    )

    assert response.status_code == 200
    assert response.json()["version"] == version_before + 1
    assert response.json()["stem_text"] == "版本号只应加一"
    assert response.json()["content_fingerprint"] != old_fingerprint


@pytest.mark.asyncio
async def test_patch_choice_question_requires_options(clean_business_tables, client, db_session):
    """确认选择题缺少选项时返回 400 VALIDATION_ERROR。"""
    question, _, _ = await _make_question_with_source(db_session)

    response = await client.patch(
        f"/api/v1/questions/{question.id}",
        json={"version": question.version, "options_json": None},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_patch_question_rejects_stale_version(clean_business_tables, client, db_session):
    """确认版本过期时返回 409 VERSION_CONFLICT。"""
    question, _, _ = await _make_question_with_source(db_session)

    response = await client.patch(
        f"/api/v1/questions/{question.id}",
        json={"version": 999, "stem_text": "不会保存"},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERSION_CONFLICT"


@pytest.mark.asyncio
async def test_question_embedding_refresh_endpoint_dispatches_single_question(
    client,
    db_session,
    monkeypatch,
):
    """确认单题向量刷新接口派发一次任务并返回排队状态。"""
    question, _, _ = await _make_question_with_source(db_session)
    calls = []
    monkeypatch.setattr(
        "app.api.questions.dispatch_question_embedding_refresh.delay",
        lambda question_id: calls.append(question_id),
    )

    response = await client.post(f"/api/v1/questions/{question.id}/embedding/refresh")

    assert response.status_code == 202
    assert response.json() == {
        "question_id": str(question.id),
        "queued": True,
        "dispatch_pending": False,
    }
    assert calls == [str(question.id)]


@pytest.mark.asyncio
async def test_question_embedding_refresh_endpoint_survives_broker_failure(
    client,
    db_session,
    monkeypatch,
):
    """确认 broker 失败时接口仍返回成功并标记待派发。"""
    question, _, _ = await _make_question_with_source(db_session)
    monkeypatch.setattr(
        "app.api.questions.dispatch_question_embedding_refresh.delay",
        lambda _question_id: (_ for _ in ()).throw(RuntimeError("broker unavailable")),
    )

    response = await client.post(f"/api/v1/questions/{question.id}/embedding/refresh")

    assert response.status_code == 202
    assert response.json() == {
        "question_id": str(question.id),
        "queued": False,
        "dispatch_pending": True,
    }


@pytest.mark.asyncio
async def test_question_papers_return_every_occurrence_and_original_number(
    client, db_session
):
    """确认题目试卷接口返回每次出现及各自原始题号与来源引用。"""
    question, first_paper, first_job = await _make_question_with_source(db_session)
    marker = uuid.uuid4().hex[:8]
    second_paper = Paper(
        paper_title=f"第二来源-{marker}",
        source_provider="zjw",
        source_external_id=marker,
        exam_year=2024,
        region="浦东",
        exam_type="一模",
    )
    db_session.add(second_paper)
    await db_session.flush()
    db_session.add(
        PaperQuestion(
            paper_id=second_paper.id,
            question_id=question.id,
            source_order=5,
            question_no="18",
            linked_by_job_id=first_job.id,
        )
    )
    await db_session.flush()

    response = await client.get(f"/api/v1/questions/{question.id}/papers")

    assert response.status_code == 200
    items = {item["paper_id"]: item for item in response.json()["items"]}
    assert items[str(first_paper.id)]["question_no"] == "二、1"
    assert items[str(second_paper.id)]["question_no"] == "18"
    assert items[str(second_paper.id)]["source_citation"] == "2024年浦东一模"


@pytest.mark.asyncio
async def test_duplicate_candidates_preserve_candidate_history(client, db_session):
    """确认重复候选保留候选历史与重复证据。"""
    question, _, job = await _make_question_with_source(db_session)
    candidate = QuestionCandidate(
        import_job_id=job.id,
        source_order=9,
        question_no="9",
        question_type=question.question_type,
        stem_text="重复导入时的原始候选",
        options_json=question.options_json,
        content_fingerprint="e" * 64,
        status=CandidateStatus.duplicate,
        duplicate_of_question_id=question.id,
        duplicate_evidence={"similarity": 0.999},
    )
    db_session.add(candidate)
    await db_session.flush()

    response = await client.get(
        f"/api/v1/questions/{question.id}/duplicate-candidates"
    )

    assert response.status_code == 200
    assert response.json()["items"][0]["id"] == str(candidate.id)
    assert response.json()["items"][0]["stem_text"] == "重复导入时的原始候选"
    assert response.json()["items"][0]["duplicate_evidence"] == {
        "similarity": 0.999
    }


@pytest.mark.asyncio
async def test_similar_questions_use_same_embedding_version(
    client,
    db_session,
    active_embedding_binding,
):
    """确认相似题检索使用同一嵌入版本并返回相似度与结构匹配标记。"""
    source, _, _ = await _make_question_with_source(db_session)
    target, _, _ = await _make_question_with_source(
        db_session,
        stem_text="同版本的相似题",
    )
    other_version, _, _ = await _make_question_with_source(
        db_session,
        stem_text="不同版本不参与比较",
    )
    binding = await db_session.get(ModelBinding, active_embedding_binding)
    version = binding.embedding_version
    retired_version = f"{version}:retired"
    db_session.add(
        ModelBinding(
            purpose="question_embedding",
            provider_id=binding.provider_id,
            provider_revision_id=binding.provider_revision_id,
            model_name=binding.model_name,
            parameters=binding.parameters,
            embedding_version=retired_version,
            config_version=binding.config_version + 1,
            status=ModelBindingStatus.retired,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
    )
    db_session.add_all(
        [
            QuestionEmbedding(
                question_id=source.id,
                embedding_model="BAAI/bge-m3",
                embedding_dimension=1024,
                output_dtype="float32",
                embedding_version=version,
                content_hash=source.content_fingerprint,
                embedding=[1.0] + [0.0] * 1023,
                created_at=datetime.now(timezone.utc) - timedelta(days=1),
            ),
            QuestionEmbedding(
                question_id=source.id,
                embedding_model="BAAI/bge-m3",
                embedding_dimension=1024,
                output_dtype="float32",
                embedding_version=retired_version,
                content_hash=source.content_fingerprint,
                embedding=[0.0, 1.0] + [0.0] * 1022,
                created_at=datetime.now(timezone.utc),
            ),
            QuestionEmbedding(
                question_id=target.id,
                embedding_model="BAAI/bge-m3",
                embedding_dimension=1024,
                output_dtype="float32",
                embedding_version=version,
                content_hash=target.content_fingerprint,
                embedding=[0.99, 0.01] + [0.0] * 1022,
            ),
            QuestionEmbedding(
                question_id=other_version.id,
                embedding_model="BAAI/bge-m3",
                embedding_dimension=1024,
                output_dtype="float32",
                embedding_version=f"{version}:other",
                content_hash=other_version.content_fingerprint,
                embedding=[1.0] + [0.0] * 1023,
            ),
        ]
    )
    await db_session.flush()

    response = await client.get(
        f"/api/v1/questions/{source.id}/similar", params={"limit": 5}
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [str(target.id)]
    assert response.json()["items"][0]["similarity"] > 0.99
    assert response.json()["items"][0]["structural_match"] is True


@pytest.mark.asyncio
async def test_similar_questions_reject_quarantined_namespace(
    client,
    db_session,
    active_embedding_binding,
):
    """确认相似题检索遇到隔离命名空间时返回不可重试的隔离错误。"""
    source, _, _ = await _make_question_with_source(db_session)
    binding = await db_session.get(ModelBinding, active_embedding_binding)
    binding.embedding_namespace_state = "quarantined"
    await db_session.flush()

    response = await client.get(f"/api/v1/questions/{source.id}/similar")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "EMBEDDING_NAMESPACE_QUARANTINED"
    assert response.json()["error"]["details"] == {
        "retryable": False,
        "reprocess_required": True,
    }


@pytest.mark.asyncio
async def test_question_audit_events_include_editor_identity(client, db_session):
    """确认题目审计事件包含编辑者身份与字段变更。"""
    question, _, _ = await _make_question_with_source(db_session)
    update = await client.patch(
        f"/api/v1/questions/{question.id}",
        json={"version": question.version, "stem_text": "写入审计的题干"},
    )

    response = await client.get(f"/api/v1/questions/{question.id}/audit-events")

    assert update.status_code == 200
    assert response.status_code == 200
    event = response.json()["items"][0]
    assert event["action"] == "question.updated"
    assert event["actor_user_id"] == str(USER_ID)
    assert event["actor_role"] == "admin"
    assert event["changes"]["stem_text"]["new"] == "写入审计的题干"
