"""模块职责：后端自动化测试（backend/tests/test_review_api.py）。"""

import uuid

import pytest
from sqlalchemy import select

from app.models import (
    AuditEvent,
    CandidateStatus,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
)
from app.services.questions.embeddings import stale_embedding_ids
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import USER_ID

pytestmark = pytest.mark.usefixtures("committed_case")


async def _make_import(db_session, *, title="2026年徐汇期末"):
    batch = ImportBatch(
        created_by=USER_ID,
        source="zjw",
        input_payload={"urls": ["https://zujuan.xkw.com/paper/1"]},
    )
    paper = Paper(
        paper_title=title,
        source_provider="zjw",
        source_external_id=str(uuid.uuid4()),
        exam_year=2026,
        region="徐汇",
        exam_type="期末",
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
    paper.current_result_job_id = job.id
    await db_session.flush()
    return paper, job


async def _make_candidate(
    db_session,
    *,
    status=CandidateStatus.review_required,
    source_order=1,
    stem_text="已知函数 $f(x)=x^2$，求最小值。",
    with_embedding=True,
):
    paper, job = await _make_import(db_session)
    candidate = QuestionCandidate(
        import_job_id=job.id,
        source_order=source_order,
        question_no=str(source_order),
        page_range={"start": 1, "end": 1},
        markdown_span={"start": 10, "end": 80},
        block_ids={"items": ["block-1"]},
        split_evidence={"rule": "numbered_heading"},
        question_type=QuestionType.choice,
        stem_text=stem_text,
        options_json=[
            {"key": "A", "text": "0"},
            {"key": "B", "text": "1"},
        ],
        answer_text=None,
        solution_text=None,
        formulas={"items": ["f(x)=x^2"]},
        figures=None,
        content_fingerprint="a" * 64,
        hard_gate_failed=status is CandidateStatus.review_required,
        status=status,
    )
    db_session.add(candidate)
    await db_session.flush()
    if with_embedding:
        db_session.add(
            QuestionEmbedding(
                candidate_id=candidate.id,
                embedding_model="BAAI/bge-m3",
                embedding_dimension=1024,
                output_dtype="float32",
                embedding_version="siliconflow:bge-m3:v1",
                content_hash=candidate.content_fingerprint,
                embedding=[0.0] * 1024,
            )
        )
    await db_session.flush()
    return paper, job, candidate


async def _make_provisional(db_session):
    paper, job, candidate = await _make_candidate(
        db_session,
        status=CandidateStatus.approved,
    )
    question = Question(
        question_type=candidate.question_type,
        stem_text=candidate.stem_text,
        options_json=candidate.options_json,
        answer_text=candidate.answer_text,
        solution_text=candidate.solution_text,
        formulas=candidate.formulas,
        figures=candidate.figures,
        content_fingerprint=candidate.content_fingerprint,
        quality_status=QuestionQuality.provisional,
        created_by_job_id=job.id,
    )
    db_session.add(question)
    await db_session.flush()
    db_session.add(
        QuestionEmbedding(
            question_id=question.id,
            embedding_model="BAAI/bge-m3",
            embedding_dimension=1024,
            output_dtype="float32",
            embedding_version="siliconflow:bge-m3:v1",
            content_hash=question.content_fingerprint,
            embedding=[0.0] * 1024,
        )
    )
    relation = PaperQuestion(
        paper_id=paper.id,
        question_id=question.id,
        candidate_id=candidate.id,
        source_order=candidate.source_order,
        question_no=candidate.question_no,
        page_range=candidate.page_range,
        markdown_span=candidate.markdown_span,
        block_ids=candidate.block_ids,
        linked_by_job_id=job.id,
    )
    db_session.add(relation)
    await db_session.flush()
    return paper, job, candidate, question


@pytest.mark.asyncio
async def test_required_review_queue_returns_required_candidate(client, db_session):
    """验证必审队列返回待复核候选的完整展示字段。"""
    paper, _, candidate = await _make_candidate(db_session)

    response = await client.get("/api/v1/reviews", params={"route": "required"})

    assert response.status_code == 200, response.text
    assert response.json()["items"] == [
        {
            "id": str(candidate.id),
            "review_route": "required",
            "status": "review_required",
            "question_type": "choice",
            "stem_text": candidate.stem_text,
            "question_no": "1",
            "paper_id": str(paper.id),
            "paper_title": paper.paper_title,
            "question_id": None,
            "quality_status": None,
            "question_version": None,
            "version": 1,
            "content_provenance": {},
            "ai_review": None,
            "recognition_review": None,
            "source_type": None,
            "manual_content_required": False,
        }
    ]


@pytest.mark.asyncio
async def test_provisional_review_queue_uses_linked_formal_question(
    client, db_session
):
    """验证建议复核队列使用已关联的正式题信息，并标记为建议态。"""
    paper, _, candidate, question = await _make_provisional(db_session)

    response = await client.get(
        "/api/v1/reviews", params={"route": "provisional"}
    )

    assert response.status_code == 200
    assert response.json()["items"][0] == {
        "id": str(candidate.id),
        "review_route": "provisional",
        "status": "approved",
        "question_type": "choice",
        "stem_text": candidate.stem_text,
        "question_no": "1",
        "paper_id": str(paper.id),
        "paper_title": paper.paper_title,
        "question_id": str(question.id),
        "quality_status": "provisional",
        "question_version": question.version,
        "version": 1,
        "content_provenance": {},
        "ai_review": None,
        "recognition_review": None,
        "source_type": None,
        "manual_content_required": False,
    }


@pytest.mark.asyncio
async def test_review_queue_filters_by_paper(client, db_session):
    """验证复核队列按试卷筛选，只返回该试卷下的候选。"""
    first_paper, _, first = await _make_candidate(db_session, stem_text="第一题")
    await _make_candidate(db_session, stem_text="第二题")

    response = await client.get(
        "/api/v1/reviews", params={"paper_id": str(first_paper.id)}
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [str(first.id)]


@pytest.mark.asyncio
async def test_review_queue_and_mutations_exclude_historical_result_candidates(
    client, db_session
):
    """验证复核队列与变更接口都排除历史结果任务产生的候选。"""
    paper, current_job, current_candidate = await _make_candidate(db_session)
    historical_job = ImportJob(
        batch_id=current_job.batch_id,
        paper_id=paper.id,
        job_type=ImportJobType.resplit,
        parent_job_id=current_job.id,
        status=ImportJobStatus.succeeded,
    )
    db_session.add(historical_job)
    await db_session.flush()
    historical_candidate = QuestionCandidate(
        import_job_id=historical_job.id,
        source_order=1,
        question_no="1",
        question_type=QuestionType.choice,
        stem_text="历史结果候选题",
        options_json=[{"key": "A", "text": "0"}, {"key": "B", "text": "1"}],
        content_fingerprint="b" * 64,
        hard_gate_failed=True,
        status=CandidateStatus.review_required,
    )
    db_session.add(historical_candidate)
    await db_session.flush()
    current_candidate_id = str(current_candidate.id)
    historical_candidate_id = str(historical_candidate.id)
    await db_session.commit()

    listed = await client.get("/api/v1/reviews", params={"paper_id": str(paper.id)})
    patched = await client.patch(
        f"/api/v1/question-candidates/{historical_candidate_id}",
        json={"version": 1, "stem_text": "不应更新"},
    )

    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [current_candidate_id]
    assert patched.status_code == 422
    assert patched.json()["error"]["code"] == "DRAFT_NOT_PUBLISHABLE"


@pytest.mark.asyncio
async def test_review_context_returns_candidate_source_and_formal_question(
    client, db_session
):
    """验证复核上下文同时返回候选、来源试卷与关联的正式题。"""
    paper, _, candidate, question = await _make_provisional(db_session)

    response = await client.get(
        f"/api/v1/question-candidates/{candidate.id}/review-context"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["candidate"]["id"] == str(candidate.id)
    assert body["candidate"]["page_range"] == {"start": 1, "end": 1}
    assert body["paper"] == {
        "id": str(paper.id),
        "paper_title": paper.paper_title,
        "subject": "math",
        "standard_file_id": None,
        "source_url": None,
    }
    assert body["formal_question"]["id"] == str(question.id)
    assert body["formal_question"]["quality_status"] == "provisional"


@pytest.mark.asyncio
async def test_english_review_context_labels_each_passage_from_the_same_import_only(client, db_session):
    from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
    from tests.test_english_passage import _three

    texts = list(_three(71).values())
    paper, job, candidate = await _make_candidate(db_session, stem_text=texts[1], with_embedding=False, source_order=19)
    paper.subject, paper.region, paper.exam_type, paper.grade = "english", "上海", "高考真题", "高三"
    paper.current_result_job_id = None
    job.stage_inputs = {"subject": "english", "pipeline_version": PIPELINE_ZJW_QUESTION}
    job.stage_states = {"routing": {"status": "awaiting_human_review"}}
    job.stage_outputs = {"question_review": {"status": "pending"}}
    candidate.question_type = QuestionType.subjective
    candidate.split_evidence = {"english_question_kind": "reading_comprehension"}
    candidate.options_json = None
    for order, raw in ((18, texts[0]), (20, texts[2])):
        db_session.add(QuestionCandidate(
            import_job_id=job.id, source_order=order, question_type=QuestionType.subjective,
            stem_text=raw, split_evidence={"english_question_kind": "reading_comprehension"},
            status=CandidateStatus.approved, content_fingerprint=uuid.uuid4().hex * 2,
        ))
    await db_session.flush()
    response = await client.get(f"/api/v1/question-candidates/{candidate.id}/review-context")
    assert response.status_code == 200, response.text
    row = response.json()["candidate"]
    assert row["english_reading_passage"] == "B"
    assert row["english_group"]["items"][0]["number"] == "75"


@pytest.mark.asyncio
async def test_english_candidate_review_shows_cloze_without_changing_editable_text(client, db_session):
    raw = "She ___41___ home.\n\n41.A. ran  B. runs  C. walked  D. goes"
    paper, _, candidate = await _make_candidate(db_session, stem_text=raw, with_embedding=False)
    paper.subject = "english"
    candidate.split_evidence = {"english_question_kind": "cloze"}
    candidate.question_type = QuestionType.subjective
    candidate.options_json = None
    await db_session.flush()
    response = await client.get(f"/api/v1/question-candidates/{candidate.id}/review-context")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["paper"]["subject"] == "english"
    assert body["candidate"]["stem_text"] == raw
    group = body["candidate"]["english_group"]
    assert group["passage"] == "She ___41___ home."
    assert [item["number"] for item in group["items"]] == ["41"]
    assert group["items"][0]["options"][2] == {"label": "C", "text": "walked"}


@pytest.mark.asyncio
async def test_patch_candidate_updates_fingerprint_and_keeps_nullable_content(
    client, db_session, monkeypatch
):
    """验证修改候选会更新内容指纹、保留可空字段并触发嵌入刷新。"""
    _, _, candidate = await _make_candidate(db_session)
    old_fingerprint = candidate.content_fingerprint
    calls = []
    monkeypatch.setattr(
        "app.api.reviews.dispatch_candidate_embedding_refresh.delay",
        lambda candidate_id: calls.append(candidate_id),
    )

    response = await client.patch(
        f"/api/v1/question-candidates/{candidate.id}",
        json={
            "version": 1,
            "stem_text": "修改后的题干",
            "answer_text": None,
            "solution_text": None,
        },
    )

    assert response.status_code == 200
    assert response.json()["stem_text"] == "修改后的题干"
    assert response.json()["answer_text"] is None
    assert response.json()["solution_text"] is None
    assert response.json()["content_fingerprint"] != old_fingerprint
    assert response.json()["version"] == 2
    assert response.json()["embedding_status"] == "stale"
    embedding = await db_session.scalar(
        select(QuestionEmbedding).where(
            QuestionEmbedding.candidate_id == candidate.id
        )
    )
    assert embedding is None
    assert calls == [str(candidate.id)]


@pytest.mark.asyncio
async def test_patch_candidate_rejects_stale_version(client, db_session):
    """验证版本过期的候选修改返回冲突且不写入。"""
    _, _, candidate = await _make_candidate(db_session)

    response = await client.patch(
        f"/api/v1/question-candidates/{candidate.id}",
        json={"version": 99, "stem_text": "不会保存"},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERSION_CONFLICT"


@pytest.mark.asyncio
async def test_patch_choice_candidate_requires_options(client, db_session):
    """验证选择题候选不允许把选项置空。"""
    _, _, candidate = await _make_candidate(db_session)

    response = await client.patch(
        f"/api/v1/question-candidates/{candidate.id}",
        json={"version": 1, "options_json": None},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_approve_required_candidate_creates_active_question_and_relation(
    client, db_session
):
    """验证通过必审候选会创建正式题与试卷关联，并复制既有嵌入。"""
    paper, job, candidate = await _make_candidate(db_session)

    response = await client.post(
        f"/api/v1/question-candidates/{candidate.id}/approve",
        json={"version": 1},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["quality_status"] == "active"
    question = await db_session.get(Question, uuid.UUID(body["id"]))
    assert question is not None
    assert question.created_by_job_id == job.id
    assert question.created_by == USER_ID
    relation = await db_session.scalar(
        select(PaperQuestion).where(PaperQuestion.candidate_id == candidate.id)
    )
    assert relation is not None
    assert relation.paper_id == paper.id
    assert relation.question_id == question.id
    copied_embedding = await db_session.scalar(
        select(QuestionEmbedding).where(
            QuestionEmbedding.question_id == question.id
        )
    )
    assert copied_embedding is not None


@pytest.mark.asyncio
async def test_approve_edited_required_candidate_never_copies_stale_embedding(
    client, db_session, active_embedding_binding, monkeypatch
):
    """验证人工修改后的必审候选不复用过期嵌入，而是派发重新计算。"""
    del active_embedding_binding
    _, _, candidate = await _make_candidate(db_session)
    candidate_refresh_calls = []
    question_refresh_calls = []
    monkeypatch.setattr(
        "app.api.reviews.dispatch_candidate_embedding_refresh.delay",
        lambda candidate_id: candidate_refresh_calls.append(candidate_id),
    )
    monkeypatch.setattr(
        "app.api.reviews.dispatch_question_embedding_refresh.delay",
        lambda question_id: question_refresh_calls.append(question_id),
    )
    edited = await client.patch(
        f"/api/v1/question-candidates/{candidate.id}",
        json={"version": candidate.version, "stem_text": "人工修正后的必审题"},
    )

    response = await client.post(
        f"/api/v1/question-candidates/{candidate.id}/approve",
        json={"version": edited.json()["version"]},
    )

    assert edited.status_code == 200
    assert response.status_code == 200
    question_id = uuid.UUID(response.json()["id"])
    question = await db_session.get(Question, question_id)
    assert question.stem_text == "人工修正后的必审题"
    embedding = await db_session.scalar(
        select(QuestionEmbedding).where(
            QuestionEmbedding.question_id == question_id
        )
    )
    assert embedding is None
    pending_question_ids, _ = await db_session.run_sync(stale_embedding_ids)
    assert question_id in pending_question_ids
    assert candidate_refresh_calls == [str(candidate.id)]
    assert question_refresh_calls == [str(question_id)]
    await db_session.rollback()


@pytest.mark.asyncio
async def test_candidate_embedding_refresh_endpoint_dispatches_single_candidate(
    client,
    db_session,
    monkeypatch,
):
    """验证嵌入刷新接口只针对单个候选派发任务并返回排队结果。"""
    _, _, candidate = await _make_candidate(db_session)
    calls = []
    monkeypatch.setattr(
        "app.api.reviews.dispatch_candidate_embedding_refresh.delay",
        lambda candidate_id: calls.append(candidate_id),
    )

    response = await client.post(
        f"/api/v1/question-candidates/{candidate.id}/embedding/refresh"
    )

    assert response.status_code == 202
    assert response.json() == {
        "candidate_id": str(candidate.id),
        "queued": True,
        "dispatch_pending": False,
    }
    assert calls == [str(candidate.id)]


@pytest.mark.asyncio
async def test_approve_provisional_rejects_stale_formal_question_version(
    client, db_session
):
    """验证正式题版本过期时通过建议复核候选返回冲突，且不改动正式题。"""
    _, _, candidate, question = await _make_provisional(db_session)
    question_id = question.id
    stale_version = question.version
    question.stem_text = "其他用户已更新的正式题"
    await db_session.commit()

    response = await client.post(
        f"/api/v1/question-candidates/{candidate.id}/approve",
        json={
            "version": candidate.version,
            "question_version": stale_version,
        },
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERSION_CONFLICT"
    current = await db_session.get(Question, question_id)
    assert current.stem_text == "其他用户已更新的正式题"


@pytest.mark.asyncio
async def test_approve_provisional_candidate_upgrades_existing_question(
    client, db_session
):
    """验证建议复核候选通过后可升级既有正式题，并清空待重算的嵌入。"""
    _, _, candidate, question = await _make_provisional(db_session)
    formal_version = question.version
    edited = await client.patch(
        f"/api/v1/question-candidates/{candidate.id}",
        json={
            "version": candidate.version,
            "stem_text": "人工修正后的建议复核题",
            "options_json": [
                {"key": "A", "text": "2"},
                {"key": "B", "text": "3"},
            ],
            "answer_text": "A",
            "solution_text": "人工确认解析",
        },
    )

    response = await client.post(
        f"/api/v1/question-candidates/{candidate.id}/approve",
        json={
            "version": edited.json()["version"],
            "question_version": formal_version,
        },
    )

    assert edited.status_code == 200
    assert response.status_code == 200
    assert response.json()["id"] == str(question.id)
    assert response.json()["quality_status"] == "active"
    saved = await db_session.get(Question, question.id)
    assert saved.quality_status is QuestionQuality.active
    assert saved.stem_text == "人工修正后的建议复核题"
    assert saved.options_json == ["2", "3"]
    assert saved.answer_text == "A"
    assert saved.solution_text == "人工确认解析"
    assert saved.content_fingerprint == candidate.content_fingerprint
    embedding = await db_session.scalar(
        select(QuestionEmbedding).where(
            QuestionEmbedding.question_id == question.id
        )
    )
    assert embedding is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["speaking", "listening_group", None, "translation"])
async def test_english_duplicate_rejects_nonwritten_or_different_kind(client, db_session, kind):
    paper, _, candidate = await _make_candidate(db_session)
    paper.subject = "english"
    candidate.split_evidence = {"english_question_kind": kind}
    target = Question(
        subject="english", english_question_kind="guided_writing", question_type=QuestionType.subjective,
        stem_text=candidate.stem_text, content_fingerprint=candidate.content_fingerprint,
        quality_status=QuestionQuality.active,
    )
    db_session.add(target)
    await db_session.commit()
    candidate_id = candidate.id
    response = await client.post(
        f"/api/v1/question-candidates/{candidate_id}/link-duplicate",
        json={"version": candidate.version, "question_id": str(target.id)},
    )
    assert response.status_code in (400, 409, 422), response.text
    assert "笔试题型" in response.text
    assert await db_session.scalar(select(PaperQuestion).where(PaperQuestion.candidate_id == candidate_id)) is None
    await db_session.refresh(candidate)
    assert candidate.status == CandidateStatus.review_required


@pytest.mark.asyncio
async def test_english_candidate_cannot_link_duplicate_to_math(client, db_session):
    paper, _, candidate = await _make_candidate(db_session, stem_text="Choose the best answer.")
    paper.subject = "english"
    target = Question(
        subject="math", question_type=QuestionType.choice, stem_text=candidate.stem_text,
        content_fingerprint=candidate.content_fingerprint, quality_status=QuestionQuality.active,
    )
    db_session.add(target)
    await db_session.commit()
    candidate_id = candidate.id
    response = await client.post(
        f"/api/v1/question-candidates/{candidate_id}/link-duplicate",
        json={"version": candidate.version, "question_id": str(target.id)},
    )
    assert response.status_code in (400, 409), response.text
    assert await db_session.scalar(
        select(PaperQuestion).where(PaperQuestion.candidate_id == candidate_id)
    ) is None
    await db_session.refresh(candidate)
    assert candidate.status == CandidateStatus.review_required
    assert candidate.duplicate_of_question_id is None


@pytest.mark.asyncio
async def test_link_duplicate_keeps_candidate_and_links_paper_to_target(
    client, db_session
):
    """验证重复关联保留候选，并把试卷指向既有正式题。"""
    paper, _, candidate = await _make_candidate(db_session)
    target = Question(
        question_type=QuestionType.choice,
        stem_text="已有正式题",
        options_json=[{"key": "A", "text": "1"}],
        content_fingerprint="b" * 64,
        quality_status=QuestionQuality.active,
    )
    db_session.add(target)
    await db_session.flush()

    response = await client.post(
        f"/api/v1/question-candidates/{candidate.id}/link-duplicate",
        json={"version": 1, "question_id": str(target.id)},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "duplicate"
    assert response.json()["duplicate_of_question_id"] == str(target.id)
    relation = await db_session.scalar(
        select(PaperQuestion).where(PaperQuestion.candidate_id == candidate.id)
    )
    assert relation is not None
    assert relation.paper_id == paper.id
    assert relation.question_id == target.id


@pytest.mark.asyncio
async def test_reject_candidate_requires_reason_and_records_actor(client, db_session):
    """验证驳回候选必须给出理由，并把操作者与理由写入审计事件。"""
    missing_reason = await client.post(
        f"/api/v1/question-candidates/{uuid.uuid4()}/reject",
        json={"version": 1, "reason": ""},
    )
    _, _, candidate = await _make_candidate(db_session)
    response = await client.post(
        f"/api/v1/question-candidates/{candidate.id}/reject",
        json={"version": 1, "reason": "切题范围错误"},
    )

    # 拒绝重生成流程要求非空建议，schema 在进入对象查询前校验。
    assert missing_reason.status_code == 422
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "rejected"
    event = await db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.candidate_id == candidate.id,
            AuditEvent.action == "review.rejected",
        )
    )
    assert event is not None
    assert event.actor_user_id == USER_ID
    assert event.actor_role == "admin"
    assert event.reason == "切题范围错误"


@pytest.mark.asyncio
async def test_candidate_patch_saves_and_clears_notes_without_touching_vector(
    client, db_session, monkeypatch
):
    """候选 PATCH 保存/清空原文备注，且不改指纹、不删向量（备注不是向量内容）。"""
    _paper, _job, candidate = await _make_candidate(db_session)
    fingerprint = candidate.content_fingerprint
    monkeypatch.setattr(
        "app.api.reviews.dispatch_candidate_embedding_refresh.delay",
        lambda *args, **kwargs: pytest.fail("备注不是向量内容，不应投递向量刷新"),
    )

    saved = await client.patch(
        f"/api/v1/question-candidates/{candidate.id}",
        json={"version": 1, "notes_text": "【备注】仅供培优班"},
    )
    assert saved.status_code == 200
    assert saved.json()["notes_text"] == "【备注】仅供培优班"
    assert saved.json()["content_fingerprint"] == fingerprint
    assert saved.json()["version"] == 2
    assert (
        await db_session.scalar(
            select(QuestionEmbedding).where(
                QuestionEmbedding.candidate_id == candidate.id
            )
        )
        is not None
    )

    cleared = await client.patch(
        f"/api/v1/question-candidates/{candidate.id}",
        json={"version": 2, "notes_text": None},
    )
    assert cleared.status_code == 200
    assert cleared.json()["notes_text"] is None
    assert cleared.json()["version"] == 3
