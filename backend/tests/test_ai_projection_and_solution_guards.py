"""AI 有效元数据直写正式投影、ai_current 筛选与解答防静默覆盖守卫测试。

全部在隔离测试库 questionbank_test 中运行，不访问正式库，不调用真实付费模型。
"""

import uuid

import pytest

from app.api import questions as questions_api
from app.models.question_metadata import QuestionMetadataAssessment
from app.models.question_processing import QuestionProcessingResult, QuestionProcessingRun
from app.services.metadata.application import apply_decision, save_model_assessment
from app.services.metadata.catalog import load_rubric_seed
from app.services.question_processing.jobs import enqueue_sync
from app.services.question_processing.pipeline import execute_run
from app.services.questions.content_provenance import field_content_hash
from app.services.questions.editing import update_question
from app.utils.errors import ErrorCode
from tests.test_question_metadata_application import SECOND_ENTRY
from tests.test_question_metadata_concurrency import (
    KNOWLEDGE_ENTRY,
    OPERATOR,
    OTHER_SCOPE,
    claimed_run,
    dimension_levels,
    enable_metadata,
    make_question,
    seed_rubric,
    seed_taxonomy,
    start_run,
)
from tests.test_question_processing_api import error_code, state_of
from tests.test_question_processing_pipeline import FakeGateway, vector
from tests.test_question_solution_preview import (
    BASE,
    setup_solution_question,
    solution_card,
)

pytestmark = pytest.mark.usefixtures("clean_business_tables")


@pytest.fixture
def dispatched(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        questions_api,
        "try_dispatch",
        lambda run_id, trace_id=None: calls.append(str(run_id)) or True,
    )
    return calls


def _ai_provenance(answer_text: str | None = None, solution_text: str | None = None) -> dict:
    prov: dict = {}
    if answer_text is not None:
        prov["answer"] = {
            "source": "ai_generated",
            "content_hash": field_content_hash(answer_text),
        }
    if solution_text is not None:
        prov["solution"] = {
            "source": "ai_generated",
            "content_hash": field_content_hash(solution_text),
        }
    return prov


async def test_valid_ai_metadata_writes_formal_projection_without_confirming(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    rubric = await seed_rubric(db_session)
    seed = load_rubric_seed()
    question = await make_question(db_session)
    run, _claim = await claimed_run(db_session, question)

    saved = await save_model_assessment(
        db_session,
        run=run,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY, SECOND_ENTRY]},
        difficulty_levels=dimension_levels("L2"),
        rubric=seed,
        rubric_version_id=rubric.id,
        taxonomy_version_id=taxonomy.id,
        needs_review=False,
    )

    assert saved.adopted is True
    assert saved.review_status == "suggested"
    assert question.knowledge_review_status == "suggested"
    assert question.difficulty_review_status == "suggested"
    assert question.knowledge_applicability == "current"
    assert question.difficulty_applicability == "current"
    assert question.current_knowledge_assessment_id == saved.assessment.id
    assert question.current_difficulty_assessment_id == saved.assessment.id

    kp = question.knowledge_points
    assert kp is not None
    assert kp["source"] == "model"
    assert kp["assessment_id"] == str(saved.assessment.id)
    assert [(e["stable_id"], e["category"]) for e in kp["entries"]] == [
        ("hs.function.definition", "knowledge"),
        ("hs.method.substitution", "method"),
    ]
    assert question.difficulty_score == saved.assessment.difficulty_final_score
    assert question.difficulty_rubric_id == rubric.id


async def test_explicit_reanalysis_replaces_ai_projection_while_import_origin_does_not(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    rubric = await seed_rubric(db_session)
    seed = load_rubric_seed()
    question = await make_question(db_session)

    run1, _ = await claimed_run(db_session, question, key="reanalyze-1")
    first = await save_model_assessment(
        db_session,
        run=run1,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        difficulty_levels=dimension_levels("L1"),
        rubric=seed,
        rubric_version_id=rubric.id,
        taxonomy_version_id=taxonomy.id,
    )
    run1.status = "succeeded"
    await db_session.flush()
    first_score = question.difficulty_score

    # 随导入发起的后台分析不得覆盖已有当前指针。
    import_run, _ = await claimed_run(db_session, question, key="import-origin-run")
    import_run.config_snapshot = {**import_run.config_snapshot, "import_origin": "paper_import"}
    await db_session.flush()
    ignored = await save_model_assessment(
        db_session,
        run=import_run,
        knowledge_result={"entries": [SECOND_ENTRY]},
        difficulty_levels=dimension_levels("L3"),
        rubric=seed,
        rubric_version_id=rubric.id,
        taxonomy_version_id=taxonomy.id,
    )
    import_run.status = "succeeded"
    await db_session.flush()
    assert ignored.adopted is False
    assert question.current_knowledge_assessment_id == first.assessment.id
    assert question.difficulty_score == first_score

    # 显式重分析允许替换原 AI 结果，但仍保持 model 来源与未确认状态。
    run2, _ = await claimed_run(db_session, question, key="reanalyze-2")
    second = await save_model_assessment(
        db_session,
        run=run2,
        knowledge_result={"entries": [SECOND_ENTRY]},
        difficulty_levels=dimension_levels("L3"),
        rubric=seed,
        rubric_version_id=rubric.id,
        taxonomy_version_id=taxonomy.id,
        needs_review=True,
    )
    assert second.adopted is True
    assert second.review_status == "needs_review"
    assert question.current_knowledge_assessment_id == second.assessment.id
    assert question.current_difficulty_assessment_id == second.assessment.id
    assert question.knowledge_review_status == "needs_review"
    assert question.difficulty_review_status == "needs_review"
    assert question.knowledge_points["source"] == "model"
    assert [e["stable_id"] for e in question.knowledge_points["entries"]] == [
        "hs.method.substitution"
    ]
    assert question.difficulty_score != first_score


async def test_protects_confirmed_skipped_stale_wrong_question_and_concurrent_runs(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    rubric = await seed_rubric(db_session)
    seed = load_rubric_seed()

    # 1) 人工确认维度受保护，未确认维度仍可由 AI 更新。
    q_confirmed = await make_question(db_session)
    run_c1, _ = await claimed_run(db_session, q_confirmed, key="c1")
    s_c1 = await save_model_assessment(
        db_session,
        run=run_c1,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        difficulty_levels=dimension_levels("L1"),
        rubric=seed,
        rubric_version_id=rubric.id,
        taxonomy_version_id=taxonomy.id,
    )
    run_c1.status = "succeeded"
    await db_session.flush()
    await apply_decision(
        db_session,
        question=q_confirmed,
        identity=OPERATOR,
        dimension="knowledge",
        action="confirm",
        question_version=q_confirmed.version,
        assessment_id=s_c1.assessment.id,
    )
    run_c2, _ = await claimed_run(db_session, q_confirmed, key="c2")
    s_c2 = await save_model_assessment(
        db_session,
        run=run_c2,
        knowledge_result={"entries": [SECOND_ENTRY]},
        difficulty_levels=dimension_levels("L3"),
        rubric=seed,
        rubric_version_id=rubric.id,
        taxonomy_version_id=taxonomy.id,
    )
    run_c2.status = "succeeded"
    await db_session.flush()
    assert s_c2.adopted is True
    assert q_confirmed.knowledge_review_status == "confirmed"
    assert q_confirmed.current_knowledge_assessment_id == s_c1.assessment.id
    assert [e["stable_id"] for e in q_confirmed.knowledge_points["entries"]] == [
        "hs.function.definition"
    ]
    assert q_confirmed.current_difficulty_assessment_id == s_c2.assessment.id
    assert q_confirmed.difficulty_review_status == "suggested"

    # 2) 跳过维度受保护，不被后续 AI 覆盖。
    q_skipped = await make_question(db_session)
    run_s1, _ = await claimed_run(db_session, q_skipped, key="s1")
    s_s1 = await save_model_assessment(
        db_session,
        run=run_s1,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    run_s1.status = "succeeded"
    await db_session.flush()
    await apply_decision(
        db_session,
        question=q_skipped,
        identity=OPERATOR,
        dimension="knowledge",
        action="skip",
        question_version=q_skipped.version,
        assessment_id=s_s1.assessment.id,
        reason="暂不采用",
    )
    run_s2, _ = await claimed_run(db_session, q_skipped, key="s2")
    s_s2 = await save_model_assessment(
        db_session,
        run=run_s2,
        knowledge_result={"entries": [SECOND_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    run_s2.status = "succeeded"
    await db_session.flush()
    assert s_s2.adopted is False
    assert q_skipped.knowledge_review_status == "skipped"
    assert q_skipped.current_knowledge_assessment_id == s_s1.assessment.id

    # 3) 过期结果（内容已改）不得顶替当前有效 AI 投影。
    q_stale = await make_question(db_session)
    run_st1, _ = await claimed_run(db_session, q_stale, key="st1")
    s_st1 = await save_model_assessment(
        db_session,
        run=run_st1,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    run_st1.status = "succeeded"
    await db_session.flush()
    run_st2, _ = await claimed_run(db_session, q_stale, key="st2")
    run_st2.status = "succeeded"
    await db_session.flush()
    await update_question(
        db_session,
        question=q_stale,
        values={"stem_text": "题干已变更，旧在途任务应过期"},
        identity=OPERATOR,
    )
    # 模拟当前已有新结果后，旧任务才迟到落库。
    run_st3, _ = await claimed_run(db_session, q_stale, key="st3")
    s_st3 = await save_model_assessment(
        db_session,
        run=run_st3,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    assert s_st3.adopted is True
    run_st3.status = "succeeded"
    run_st2.status = "running"
    await db_session.flush()
    late_stale = await save_model_assessment(
        db_session,
        run=run_st2,
        knowledge_result={"entries": [SECOND_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    run_st2.status = "succeeded"
    await db_session.flush()
    assert late_stale.stale is True
    assert late_stale.adopted is False
    assert q_stale.current_knowledge_assessment_id == s_st3.assessment.id
    assert q_stale.knowledge_applicability == "current"
    assert s_st1.assessment.id != s_st3.assessment.id

    # 4) 错题指针（当前指针指向他题评估）受保护，不能被静默改写。
    q_wrong = await make_question(db_session)
    q_wrong.current_knowledge_assessment_id = s_c1.assessment.id
    q_wrong.knowledge_review_status = "suggested"
    q_wrong.knowledge_applicability = "current"
    await db_session.flush()
    run_w, _ = await claimed_run(db_session, q_wrong, key="wrong-1")
    s_w = await save_model_assessment(
        db_session,
        run=run_w,
        knowledge_result={"entries": [SECOND_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    run_w.status = "succeeded"
    await db_session.flush()
    assert s_w.adopted is False
    assert q_wrong.current_knowledge_assessment_id == s_c1.assessment.id

    # 5) 并发代次过期（execution_stale）与范围被取代（scope_superseded）不得覆盖。
    q_conc = await make_question(db_session)
    run_old, claim_old = await claimed_run(db_session, q_conc, key="conc-old")
    run_old.status = "succeeded"
    await db_session.flush()
    await start_run(db_session, q_conc, scope=OTHER_SCOPE)
    run_old.status = "running"
    await db_session.flush()
    late_scope = await save_model_assessment(
        db_session,
        run=run_old,
        generation=claim_old.generation,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    assert late_scope.scope_superseded is True
    assert late_scope.adopted is False
    assert q_conc.current_knowledge_assessment_id is None
    run_old.status = "succeeded"
    await db_session.flush()

    run_gen, claim_gen = await claimed_run(db_session, q_conc, key="conc-gen")
    late_gen = await save_model_assessment(
        db_session,
        run=run_gen,
        generation=claim_gen.generation - 1,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    assert late_gen.assessment.computed_result["execution_stale"] is True
    assert late_gen.adopted is False
    assert q_conc.current_knowledge_assessment_id is None


async def test_ai_current_filter_matches_only_valid_current_model_assessments(
    monkeypatch, client, db_session
):
    enable_metadata(monkeypatch)
    taxonomy = await seed_taxonomy(db_session)
    rubric = await seed_rubric(db_session)
    seed = load_rubric_seed()

    # 1) 有效当前 AI（suggested 与 needs_review）应命中 ai_current。
    q_ai_suggested = await make_question(db_session)
    r1, _ = await claimed_run(db_session, q_ai_suggested, key="f1")
    await save_model_assessment(
        db_session,
        run=r1,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        difficulty_levels=dimension_levels("L2"),
        rubric=seed,
        rubric_version_id=rubric.id,
        taxonomy_version_id=taxonomy.id,
        needs_review=False,
    )
    r1.status = "succeeded"
    await db_session.flush()

    q_ai_review = await make_question(db_session)
    r2, _ = await claimed_run(db_session, q_ai_review, key="f2")
    await save_model_assessment(
        db_session,
        run=r2,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        difficulty_levels=dimension_levels("L2"),
        rubric=seed,
        rubric_version_id=rubric.id,
        taxonomy_version_id=taxonomy.id,
        needs_review=True,
    )
    r2.status = "succeeded"
    await db_session.flush()

    # 2) 已人工确认（confirmed_current）不应命中 ai_current。
    q_confirmed = await make_question(db_session)
    r3, _ = await claimed_run(db_session, q_confirmed, key="f3")
    s3 = await save_model_assessment(
        db_session,
        run=r3,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        difficulty_levels=dimension_levels("L2"),
        rubric=seed,
        rubric_version_id=rubric.id,
        taxonomy_version_id=taxonomy.id,
    )
    r3.status = "succeeded"
    await db_session.flush()
    await apply_decision(
        db_session,
        question=q_confirmed,
        identity=OPERATOR,
        dimension="knowledge",
        action="confirm",
        question_version=q_confirmed.version,
        assessment_id=s3.assessment.id,
    )

    # 3) 已跳过（skipped）不应命中 ai_current。
    q_skipped = await make_question(db_session)
    r4, _ = await claimed_run(db_session, q_skipped, key="f4")
    s4 = await save_model_assessment(
        db_session,
        run=r4,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    r4.status = "succeeded"
    await db_session.flush()
    await apply_decision(
        db_session,
        question=q_skipped,
        identity=OPERATOR,
        dimension="knowledge",
        action="skip",
        question_version=q_skipped.version,
        assessment_id=s4.assessment.id,
    )

    # 4) 已过期（stale）不应命中 ai_current。
    q_stale = await make_question(db_session)
    r5, _ = await claimed_run(db_session, q_stale, key="f5")
    await save_model_assessment(
        db_session,
        run=r5,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        taxonomy_version_id=taxonomy.id,
    )
    r5.status = "succeeded"
    await db_session.flush()
    await update_question(
        db_session,
        question=q_stale,
        values={"stem_text": "STALE_Q_UPDATED"},
        identity=OPERATOR,
    )

    # 5) 伪造为 suggested+current 但来源为 legacy 的评估不应命中 ai_current。
    q_legacy = await make_question(db_session)
    legacy_assessment = QuestionMetadataAssessment(
        question_id=q_legacy.id,
        source="legacy",
        question_version=q_legacy.version,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
    )
    db_session.add(legacy_assessment)
    await db_session.flush()
    q_legacy.current_knowledge_assessment_id = legacy_assessment.id
    q_legacy.knowledge_review_status = "suggested"
    q_legacy.knowledge_applicability = "current"

    await db_session.commit()

    resp_k = await client.get(f"{BASE}?knowledge_state=ai_current&page_size=50")
    assert resp_k.status_code == 200, resp_k.text
    ids_k = {item["id"] for item in resp_k.json()["items"]}
    assert ids_k == {str(q_ai_suggested.id), str(q_ai_review.id)}

    resp_d = await client.get(f"{BASE}?difficulty_state=ai_current&page_size=50")
    assert resp_d.status_code == 200, resp_d.text
    ids_d = {item["id"] for item in resp_d.json()["items"]}
    assert ids_d == {str(q_ai_suggested.id), str(q_ai_review.id), str(q_confirmed.id)}

    resp_confirmed = await client.get(f"{BASE}?knowledge_state=confirmed_current&page_size=50")
    assert resp_confirmed.status_code == 200, resp_confirmed.text
    assert {item["id"] for item in resp_confirmed.json()["items"]} == {str(q_confirmed.id)}


async def test_first_solution_saves_directly_and_existing_ai_requires_preview(
    monkeypatch, client, db_session, dispatched
):
    # 1) 首次无 AI 解答：直接生成并保存（preview=False 允许）。
    q1, qid1 = await setup_solution_question(db_session)
    state1 = await state_of(client, qid1)
    assert state1["requires_preview"] is False
    first_resp = await client.post(
        f"{BASE}/{qid1}/processing",
        json={
            "mode": "solution",
            "preview": False,
            "version": state1["version"],
            "input_hash": state1["input_hash"],
            "idempotency_key": uuid.uuid4().hex,
        },
    )
    assert first_resp.status_code == 202, first_resp.text
    run1_id = uuid.UUID(first_resp.json()["run"]["id"])
    assert len(dispatched) == 1

    card1 = solution_card(answer="x = 1", action="直接求解")
    assert (
        await execute_run(
            db_session,
            run_id=run1_id,
            gateway=FakeGateway(chat=[card1], embed=[vector(1.0)]),
        )
        == "ready"
    )
    await db_session.refresh(q1)
    assert q1.answer_text == "x = 1"

    # 2) 已有 AI 解答（ai_generated provenance）：网页/批量非 preview 请求必须被拒绝，不能静默覆盖。
    state_after = await state_of(client, qid1)
    assert state_after["requires_preview"] is True
    for mode in ("solution", "full"):
        blocked = await client.post(
            f"{BASE}/{qid1}/processing",
            json={
                "mode": mode,
                "preview": False,
                "version": state_after["version"],
                "input_hash": state_after["input_hash"],
                "idempotency_key": uuid.uuid4().hex,
            },
        )
        assert blocked.status_code == 409, blocked.text
        assert error_code(blocked) == ErrorCode.VERSION_CONFLICT.value

    # 3) 重新生成必须走 preview=True，且在 save 决策前不覆盖原正式答案。
    preview_resp = await client.post(
        f"{BASE}/{qid1}/processing",
        json={
            "mode": "solution",
            "preview": True,
            "version": state_after["version"],
            "input_hash": state_after["input_hash"],
            "idempotency_key": uuid.uuid4().hex,
        },
    )
    assert preview_resp.status_code == 202, preview_resp.text
    preview_run_id = uuid.UUID(preview_resp.json()["preview_run"]["id"])
    card2 = solution_card(answer="x = 2", action="预览重算")
    assert (
        await execute_run(
            db_session,
            run_id=preview_run_id,
            gateway=FakeGateway(chat=[card2], embed=[vector(1.0)]),
        )
        == "ready"
    )
    await db_session.refresh(q1)
    assert q1.answer_text == "x = 1"

    # 存在未处理预览时，非 preview 请求同样被拒绝。
    blocked_pending = await client.post(
        f"{BASE}/{qid1}/processing",
        json={
            "mode": "solution",
            "preview": False,
            "version": state_after["version"],
            "input_hash": state_after["input_hash"],
            "idempotency_key": uuid.uuid4().hex,
        },
    )
    assert blocked_pending.status_code == 409, blocked_pending.text
    assert error_code(blocked_pending) == ErrorCode.VERSION_CONFLICT.value

    # 显式保存预览后才更新正式答案。
    save_resp = await client.post(
        f"{BASE}/{qid1}/processing/{preview_run_id}/decision",
        json={
            "action": "save",
            "version": state_after["version"],
            "input_hash": state_after["input_hash"],
        },
    )
    assert save_resp.status_code == 200, save_resp.text
    await db_session.refresh(q1)
    assert q1.answer_text == "x = 2"


async def test_existing_final_answer_record_without_ai_provenance_also_blocks_non_preview(
    monkeypatch, client, db_session, dispatched
):
    q, qid = await setup_solution_question(db_session, answer_text="原卷答案", solution_text="原卷解析")
    # 构造已有 QuestionProcessingResult 且关联 run 含 final_answer 的场景。
    saved_run = QuestionProcessingRun(
        question_id=q.id,
        idempotency_key=uuid.uuid4().hex,
        trace_id=uuid.uuid4().hex,
        input_hash="h" * 64,
        input_snapshot={},
        config_snapshot={"mode": "solution"},
        status="ready",
        result={"final_answer": {"text": "42", "step_ids": ["step:1"]}},
    )
    db_session.add(saved_run)
    await db_session.flush()
    db_session.add(
        QuestionProcessingResult(
            question_id=q.id,
            run_id=saved_run.id,
            input_hash="h" * 64,
            content_hash="c" * 64,
            search_text="42",
        )
    )
    await db_session.commit()

    # 最新一次生成失败，也要从正式投影找回已有答案。
    db_session.add(QuestionProcessingRun(
        question_id=q.id, idempotency_key=uuid.uuid4().hex, trace_id=uuid.uuid4().hex,
        input_hash="h" * 64, input_snapshot={}, config_snapshot={"mode": "solution"}, status="failed",
    ))
    await db_session.commit()
    state = await state_of(client, qid)
    assert state["run"]["status"] == "failed"
    assert state["requires_preview"] is True
    resp = await client.post(
        f"{BASE}/{qid}/processing",
        json={
            "mode": "solution",
            "preview": False,
            "version": state["version"],
            "input_hash": state["input_hash"],
            "idempotency_key": uuid.uuid4().hex,
        },
    )
    assert resp.status_code == 409, resp.text
    assert error_code(resp) == ErrorCode.VERSION_CONFLICT.value
    assert dispatched == []


async def test_existing_ai_field_without_projection_blocks_automatic_generation(client, db_session):
    q, qid = await setup_solution_question(
        db_session, solution_text="原有步骤", provenance=_ai_provenance(solution_text="原有步骤"),
    )
    state = await state_of(client, qid)
    assert state["requires_preview"] is True
    assert await db_session.run_sync(
        enqueue_sync, q, idempotency_key=f"publish:{qid}", automatic=True, mode="solution",
    ) is None
    assert (await state_of(client, qid))["run"] is None
