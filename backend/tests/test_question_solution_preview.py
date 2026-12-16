"""解答预览（preview=true）与人工保存/放弃决策（decision）后端测试。

覆盖接口约定：
- POST /api/v1/questions/{id}/processing (mode="solution", preview=True)
- GET /api/v1/questions/{id}/processing 返回 preview_run 且正式 status/run 保持
- POST /api/v1/questions/{id}/processing/{run_id}/decision ({action, version, input_hash})

所有模型出站均使用 FakeGateway，不发起真实 HTTP，不接触正式库与外部付费模型。
"""

import copy
import json
import uuid

import pytest

from app.api import questions as questions_api
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.clients.split_constants import SOLUTION_GENERATION_PURPOSE
from app.models import Question
from app.models.question_processing import QuestionProcessingResult, QuestionProcessingRun
from app.services.question_processing import pipeline
from app.services.question_processing.pipeline import execute_run
from app.services.questions.content_provenance import field_content_hash
from tests.test_question_processing_api import error_code, state_of
from tests.test_question_processing_pipeline import (
    SOLUTION_CARD,
    VALID_CARD,
    FakeGateway,
    _confirm_generated_metadata,
    make_question,
    prepare,
    seed_binding,
    vector,
)

pytestmark = pytest.mark.usefixtures("clean_business_tables")

BASE = "/api/v1/questions"
EXPECTED_RUN_KEYS = {
    "id",
    "status",
    "input_hash",
    "mode",
    "created_at",
    "started_at",
    "finished_at",
    "attempts",
    "error_code",
    "error_message",
    "protocol_version",
    "catalog_version",
    "model",
    "result",
}


@pytest.fixture
def dispatched(monkeypatch):
    """替换 dispatcher：记录调用，绝不接触 broker。"""

    calls: list[str] = []
    monkeypatch.setattr(
        questions_api,
        "try_dispatch",
        lambda run_id, trace_id=None: calls.append(str(run_id)) or True,
    )
    return calls


def solution_card(
    *,
    answer="{2}",
    action="列举公共元素",
    evidence_type="derived",
    evidence_refs=None,
    uncertainties=None,
    completeness_status="analyzable",
    reasons=None,
    retrieval_summary=None,
):
    card = copy.deepcopy(SOLUTION_CARD)
    card["completeness"]["status"] = completeness_status
    if reasons is not None:
        card["completeness"]["reasons"] = reasons
    card["steps"][0]["action"] = action
    card["steps"][0]["evidence_type"] = evidence_type
    card["steps"][0]["evidence_refs"] = evidence_refs or ["stem"]
    card["final_answer"] = (
        {"text": answer, "step_ids": ["step:1"]} if answer is not None else None
    )
    if uncertainties is not None:
        card["uncertainties"] = uncertainties
    if retrieval_summary is not None:
        card["retrieval_summary"] = retrieval_summary
    return card


def patch_gateway(monkeypatch, *, chat=None, embed=None):
    gw = FakeGateway(chat=chat or [], embed=embed or [])
    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: gw)
    return gw


async def setup_solution_question(
    db_session, *, answer_text=None, solution_text=None, provenance=None, model_name=None
):
    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE, model_name=model_name)
    await seed_binding(db_session, QUESTION_EMBEDDING_PURPOSE, model_name="embedding-model")
    question = await make_question(db_session)
    question.answer_text = answer_text
    question.solution_text = solution_text
    if provenance is not None:
        question.content_provenance = provenance
    await db_session.commit()
    return question, question.id


async def create_formal_ready_question(client, db_session):
    await prepare(db_session)
    question = await make_question(db_session)
    question.answer_text = "A"
    question.solution_text = "原正式解析"
    await db_session.commit()
    qid = question.id

    state = await state_of(client, qid)
    resp = await client.post(
        f"{BASE}/{qid}/processing",
        json={
            "mode": "full",
            "version": state["version"],
            "input_hash": state["input_hash"],
            "idempotency_key": uuid.uuid4().hex,
        },
    )
    assert resp.status_code == 202, resp.text
    formal_run_id = uuid.UUID(resp.json()["run"]["id"])
    assert (
        await execute_run(
            db_session,
            run_id=formal_run_id,
            gateway=FakeGateway(chat=[VALID_CARD], embed=[vector(1.0)]),
        )
        == "ready"
    )
    await db_session.refresh(question)
    return question, qid, formal_run_id


async def trigger_preview(client, qid, *, state=None, version=None):
    state = state or await state_of(client, qid)
    return await client.post(
        f"{BASE}/{qid}/processing",
        json={
            "mode": "solution",
            "preview": True,
            "version": version if version is not None else state["version"],
            "input_hash": state["input_hash"],
            "idempotency_key": uuid.uuid4().hex,
        },
    )


async def run_preview(
    client, db_session, qid, *, chat=None, embed=None, expected_status="ready"
):
    resp = await trigger_preview(client, qid)
    assert resp.status_code == 202, resp.text
    submit_body = resp.json()
    preview_run_id = uuid.UUID(submit_body["preview_run"]["id"])
    gw = FakeGateway(
        chat=chat if chat is not None else [solution_card()],
        embed=embed if embed is not None else [vector(2.0)],
    )
    assert await execute_run(db_session, run_id=preview_run_id, gateway=gw) == expected_status
    return preview_run_id, submit_body, gw


async def decide_preview(
    client, qid, run_id, *, action, version=None, input_hash=None
):
    if version is None or input_hash is None:
        state = await state_of(client, qid)
        version = state["version"] if version is None else version
        input_hash = state["input_hash"] if input_hash is None else input_hash
    return await client.post(
        f"{BASE}/{qid}/processing/{run_id}/decision",
        json={"action": action, "version": version, "input_hash": input_hash},
    )


# --- 1. 正式解答与检索投影在提交、成功未保存、失败、放弃时不变 ---


async def test_preview_submit_and_success_keep_formal_run_and_projection_unchanged(
    client, db_session, dispatched
):
    """提交 preview 及成功未保存期间，正式 status/run、原文与检索投影均保持不变。"""

    question, qid, formal_run_id = await create_formal_ready_question(client, db_session)
    before_proj = await db_session.get(QuestionProcessingResult, qid)
    before_snapshot = (
        before_proj.search_text,
        before_proj.content_hash,
        list(before_proj.embedding),
    )

    submit_resp = await trigger_preview(client, qid)
    assert submit_resp.status_code == 202, submit_resp.text
    submit_body = submit_resp.json()
    assert submit_body["status"] == "ready"
    assert submit_body["run"]["id"] == str(formal_run_id)
    assert set(submit_body["preview_run"]) >= EXPECTED_RUN_KEYS
    assert submit_body["preview_run"]["mode"] == "solution"
    assert submit_body["preview_run"]["status"] == "queued"
    assert submit_body["preview_run"]["id"] != str(formal_run_id)

    fetched = await state_of(client, qid)
    assert fetched["status"] == "ready"
    assert fetched["run"]["id"] == str(formal_run_id)
    assert set(fetched["preview_run"]) == set(fetched["run"])

    preview_run_id = uuid.UUID(submit_body["preview_run"]["id"])
    card = solution_card(answer="新预览答案", action="新预览解题步骤")
    assert (
        await execute_run(
            db_session,
            run_id=preview_run_id,
            gateway=FakeGateway(chat=[card], embed=[vector(2.0)]),
        )
        == "ready"
    )

    after_get = await state_of(client, qid)
    assert after_get["status"] == "ready"
    assert after_get["run"]["id"] == str(formal_run_id)
    assert after_get["preview_run"]["id"] == str(preview_run_id)
    assert after_get["preview_run"]["status"] == "ready"
    assert after_get["preview_run"]["result"]["final_answer"]["text"] == "新预览答案"

    await db_session.refresh(question)
    assert question.answer_text == "A"
    assert question.solution_text == "原正式解析"

    after_proj = await db_session.get(QuestionProcessingResult, qid, populate_existing=True)
    assert after_proj.run_id == formal_run_id
    assert after_proj.valid is True
    assert (
        after_proj.search_text,
        after_proj.content_hash,
        list(after_proj.embedding),
    ) == before_snapshot


async def test_preview_failure_and_discard_keep_formal_run_and_projection_unchanged(
    client, db_session, dispatched
):
    """preview 失败或放弃时，正式 status/run、题目文本与检索投影均不受影响。"""

    question, qid, formal_run_id = await create_formal_ready_question(client, db_session)

    # 失败路径
    failed_id, _, _ = await run_preview(
        client,
        db_session,
        qid,
        chat=[TimeoutError("preview timeout")],
        embed=[],
        expected_status="failed",
    )
    after_fail = await state_of(client, qid)
    assert after_fail["status"] == "ready"
    assert after_fail["run"]["id"] == str(formal_run_id)
    assert after_fail["preview_run"]["id"] == str(failed_id)
    assert after_fail["preview_run"]["error_code"] == "processing_timeout"

    # 成功但放弃路径
    preview_id, _, _ = await run_preview(client, db_session, qid)
    discard_resp = await decide_preview(client, qid, preview_id, action="discard")
    assert discard_resp.status_code == 200, discard_resp.text
    assert discard_resp.json()["status"] == "ready"
    assert discard_resp.json()["run"]["id"] == str(formal_run_id)

    await db_session.refresh(question)
    assert question.answer_text == "A"
    assert question.solution_text == "原正式解析"
    proj = await db_session.get(QuestionProcessingResult, qid, populate_existing=True)
    assert proj.run_id == formal_run_id and proj.valid is True


# --- 2. 保存时才生效且不重复解答模型，原文与人工保护 ---


async def test_preview_save_applies_solution_without_recalling_chat_model(
    client, db_session, dispatched, monkeypatch
):
    """保存 preview 时才写入题目的空答案/解析与检索投影，且绝不再次调用解答模型。"""

    question, qid = await setup_solution_question(db_session)
    preview_id, _, _ = await run_preview(client, db_session, qid)

    await db_session.refresh(question)
    assert question.answer_text is None and question.solution_text is None

    save_gw = patch_gateway(monkeypatch, embed=[vector(3.0)])
    save_resp = await decide_preview(client, qid, preview_id, action="save")
    assert save_resp.status_code == 200, save_resp.text
    assert len(save_gw.chat_calls) == 0
    assert save_resp.json()["status"] == "ready"
    assert save_resp.json()["run"]["id"] == str(preview_id)

    await db_session.refresh(question)
    assert question.answer_text == "{2}"
    assert question.solution_text == "第1步：列举公共元素"
    assert question.content_provenance["answer"]["source"] == "ai_generated"
    assert question.content_provenance["solution"]["source"] == "ai_generated"

    proj = await db_session.get(QuestionProcessingResult, qid, populate_existing=True)
    assert proj is not None and proj.valid is True and proj.run_id == preview_id


async def test_preview_save_protects_original_and_human_text(
    client, db_session, dispatched, monkeypatch
):
    """保存 preview 时，原文（original）与人工（human）答案/解析不被覆盖。"""

    question, qid = await setup_solution_question(
        db_session,
        answer_text="原文答案",
        solution_text="人工解析",
        provenance={
            "answer": {"source": "original", "content_hash": field_content_hash("原文答案")},
            "solution": {"source": "human", "content_hash": field_content_hash("人工解析")},
        },
    )
    card = solution_card(
        answer="模型覆盖尝试",
        action="模型解析覆盖尝试",
        evidence_type="source",
        evidence_refs=["solution"],
    )
    preview_id, _, _ = await run_preview(client, db_session, qid, chat=[card])

    save_gw = patch_gateway(monkeypatch, embed=[vector(4.0)])
    save_resp = await decide_preview(client, qid, preview_id, action="save")
    assert save_resp.status_code == 200, save_resp.text
    assert len(save_gw.chat_calls) == 0

    await db_session.refresh(question)
    assert question.answer_text == "原文答案"
    assert question.solution_text == "人工解析"
    assert question.content_provenance["answer"]["source"] == "original"
    assert question.content_provenance["solution"]["source"] == "human"


async def test_preview_save_updates_ai_solution_and_marks_confirmed_metadata_stale(
    client, db_session, dispatched, monkeypatch
):
    """AI 管理的解析在保存 preview 时才更新并使已确认元数据失效；未保存前保持有效。"""

    question, qid, _ = await create_formal_ready_question(client, db_session)
    await _confirm_generated_metadata(db_session, question)
    question.solution_text = "旧模型解析"
    question.content_provenance = {
        **(question.content_provenance or {}),
        "solution": {"source": "ai_generated", "content_hash": field_content_hash("旧模型解析")},
    }
    await db_session.commit()

    preview_id, _, _ = await run_preview(
        client, db_session, qid, chat=[solution_card(action="新版AI解析")]
    )
    await db_session.refresh(question)
    assert question.solution_text == "旧模型解析"
    assert question.knowledge_points is not None

    patch_gateway(monkeypatch, embed=[vector(5.0)])
    save_resp = await decide_preview(client, qid, preview_id, action="save")
    assert save_resp.status_code == 200, save_resp.text

    await db_session.refresh(question)
    assert question.solution_text == "第1步：新版AI解析"
    assert question.answer_text == "A"
    assert question.knowledge_applicability == "stale"
    assert question.difficulty_applicability == "stale"


# --- 3. 放弃与 needs_review 不可保存 ---


async def test_discarded_preview_cannot_be_saved_later(
    client, db_session, dispatched, monkeypatch
):
    """已放弃的 preview 再次执行 save 必须被拒绝，且不得修改题目或正式 run。"""

    _, qid, formal_run_id = await create_formal_ready_question(client, db_session)
    preview_id, _, _ = await run_preview(client, db_session, qid)

    assert (await decide_preview(client, qid, preview_id, action="discard")).status_code == 200

    save_gw = patch_gateway(monkeypatch)
    retry_save = await decide_preview(client, qid, preview_id, action="save")
    assert retry_save.status_code == 409
    assert error_code(retry_save) == "VERSION_CONFLICT"
    assert len(save_gw.chat_calls) == 0
    assert (await state_of(client, qid))["run"]["id"] == str(formal_run_id)


async def test_needs_review_preview_cannot_be_saved(
    client, db_session, dispatched, monkeypatch
):
    """存在不确定性（needs_review）的 preview 禁止保存，仅允许放弃。"""

    question, qid, formal_run_id = await create_formal_ready_question(client, db_session)
    review_card = solution_card(
        answer=None,
        completeness_status="needs_review",
        reasons=["题干条件不足"],
        uncertainties=["题干条件不足以唯一确定答案"],
    )
    preview_id, _, _ = await run_preview(
        client, db_session, qid, chat=[review_card], expected_status="needs_review"
    )
    assert (await state_of(client, qid))["preview_run"]["status"] == "needs_review"

    save_gw = patch_gateway(monkeypatch)
    save_resp = await decide_preview(client, qid, preview_id, action="save")
    assert save_resp.status_code == 409
    assert error_code(save_resp) == "VERSION_CONFLICT"
    assert len(save_gw.chat_calls) == 0

    await db_session.refresh(question)
    assert question.answer_text == "A"
    assert (await state_of(client, qid))["run"]["id"] == str(formal_run_id)
    assert (await decide_preview(client, qid, preview_id, action="discard")).status_code == 200


# --- 4. 旧输入、冲突/新任务、权限、重复决定等关键路径 ---


async def test_preview_decision_rejects_stale_input_and_version_conflict(
    client, db_session, dispatched, monkeypatch
):
    """旧 version 或题干变更导致的旧 input_hash 在 decision 时必须被 409 拒绝。"""

    _, qid = await setup_solution_question(db_session)
    old_state = await state_of(client, qid)
    preview_id, _, _ = await run_preview(client, db_session, qid)

    bad_ver = await decide_preview(
        client,
        qid,
        preview_id,
        action="save",
        version=old_state["version"] + 99,
        input_hash=old_state["input_hash"],
    )
    assert bad_ver.status_code == 409 and error_code(bad_ver) == "VERSION_CONFLICT"

    bad_hash = await decide_preview(
        client,
        qid,
        preview_id,
        action="save",
        version=old_state["version"],
        input_hash="0" * 64,
    )
    assert bad_hash.status_code == 409 and error_code(bad_hash) == "VERSION_CONFLICT"

    live_q = await db_session.get(Question, qid)
    live_q.stem_text = "题干已修改：求 A∪B。"
    live_q.version += 1
    await db_session.commit()

    patch_gateway(monkeypatch)
    stale_resp = await decide_preview(
        client,
        qid,
        preview_id,
        action="save",
        version=live_q.version,
        input_hash=old_state["input_hash"],
    )
    assert stale_resp.status_code == 409 and error_code(stale_resp) == "VERSION_CONFLICT"


async def test_preview_conflict_with_full_mode_or_superseded_by_newer_run(
    client, db_session, dispatched
):
    """full 模式不允许 preview=true；新任务覆盖后旧 preview_run 不可再保存。"""

    _, qid = await setup_solution_question(db_session)
    state = await state_of(client, qid)

    invalid_mode = await client.post(
        f"{BASE}/{qid}/processing",
        json={
            "mode": "full",
            "preview": True,
            "version": state["version"],
            "input_hash": state["input_hash"],
            "idempotency_key": uuid.uuid4().hex,
        },
    )
    assert invalid_mode.status_code == 422

    first_id, _, _ = await run_preview(client, db_session, qid)
    second_resp = await trigger_preview(client, qid)
    assert second_resp.status_code == 202
    assert uuid.UUID(second_resp.json()["preview_run"]["id"]) != first_id

    old_save = await decide_preview(client, qid, first_id, action="save")
    assert old_save.status_code == 409 and error_code(old_save) == "VERSION_CONFLICT"


async def test_preview_and_decision_require_authentication(
    unauthenticated_client, db_session
):
    """未认证调用提交 preview 与 decision 接口必须返回 401。"""

    question = await make_question(db_session)
    await db_session.commit()
    qid = question.id

    unauth_post = await unauthenticated_client.post(
        f"{BASE}/{qid}/processing",
        json={
            "mode": "solution",
            "preview": True,
            "version": 1,
            "input_hash": "a" * 64,
            "idempotency_key": uuid.uuid4().hex,
        },
    )
    assert unauth_post.status_code == 401
    unauth_decide = await unauthenticated_client.post(
        f"{BASE}/{qid}/processing/{uuid.uuid4()}/decision",
        json={"action": "save", "version": 1, "input_hash": "a" * 64},
    )
    assert unauth_decide.status_code == 401


async def test_preview_isolated_by_requester_identity(
    client, db_session, dispatched
):
    """其他用户不可查看或决策他人发起的 preview_run。"""

    from app.api.dependencies import Identity, UserRole, get_current_identity
    from app.main import app

    _, qid = await setup_solution_question(db_session)
    resp = await trigger_preview(client, qid)
    assert resp.status_code == 202
    preview_id = uuid.UUID(resp.json()["preview_run"]["id"])
    state = await state_of(client, qid)

    prev_override = app.dependency_overrides[get_current_identity]
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=uuid.UUID("00000000-0000-0000-0000-0000000000bb"),
        role=UserRole.user,
    )
    try:
        assert (await state_of(client, qid))["preview_run"] is None
        other_decide = await decide_preview(
            client,
            qid,
            preview_id,
            action="save",
            version=state["version"],
            input_hash=state["input_hash"],
        )
        assert other_decide.status_code == 404
    finally:
        app.dependency_overrides[get_current_identity] = prev_override


async def test_duplicate_decision_is_idempotent_and_cross_action_rejected(
    client, db_session, dispatched, monkeypatch
):
    """重复 save 幂等且不重复调用模型，save 后再 discard 必须被 409 拒绝。"""

    _, qid = await setup_solution_question(db_session)
    preview_id, _, _ = await run_preview(client, db_session, qid)

    save_gw = patch_gateway(monkeypatch, embed=[vector(2.0)])
    first_save = await decide_preview(client, qid, preview_id, action="save")
    assert first_save.status_code == 200, first_save.text

    second_save = await decide_preview(client, qid, preview_id, action="save")
    assert second_save.status_code == 200
    assert second_save.json()["run"]["id"] == str(preview_id)

    discard_after_save = await decide_preview(client, qid, preview_id, action="discard")
    assert discard_after_save.status_code == 409
    assert error_code(discard_after_save) == "VERSION_CONFLICT"
    assert len(save_gw.chat_calls) == 0


# --- 5. 不合规模型响应拒绝、跨模型同 Schema、正式列表/检索不泄露预览 ---


async def test_preview_rejects_invalid_model_response_and_blocks_save(
    client, db_session, dispatched
):
    """不合规模型响应会使 preview_run 失败并拒绝保存，正式状态与投影不变。"""

    _, qid, formal_run_id = await create_formal_ready_question(client, db_session)
    bad_card = solution_card()
    bad_card["final_answer"] = {"text": "{2}", "step_ids": ["step:not-exist"]}

    preview_id, _, _ = await run_preview(
        client, db_session, qid, chat=[bad_card], embed=[], expected_status="failed"
    )
    stored = await db_session.get(QuestionProcessingRun, preview_id)
    assert stored is not None and stored.error_code == "processing_output_invalid"

    state = await state_of(client, qid)
    assert state["status"] == "ready"
    assert state["run"]["id"] == str(formal_run_id)
    assert state["preview_run"]["status"] == "failed"

    save_failed = await decide_preview(client, qid, preview_id, action="save")
    assert save_failed.status_code == 409 and error_code(save_failed) == "VERSION_CONFLICT"

    proj = await db_session.get(QuestionProcessingResult, qid, populate_existing=True)
    assert proj.run_id == formal_run_id and proj.valid is True


@pytest.mark.parametrize("model_name", ["deepseek-chat", "qwen-max", "gpt-4o"])
async def test_different_model_names_share_same_solution_schema(
    client, db_session, dispatched, model_name
):
    """不同 model_name 的解答预览任务下发同一 solution output_schema 并经同一校验合同。"""

    _, qid = await setup_solution_question(db_session, model_name=model_name)
    preview_id, submit_body, gw = await run_preview(client, db_session, qid)

    assert submit_body["preview_run"]["model"]["model_name"] == model_name
    sent = json.loads(gw.chat_calls[0]["messages"][1]["content"][0]["text"])
    assert set(sent["output_schema"]["properties"]) == set(SOLUTION_CARD) | {
        "entry",
        "verification",
        "pitfall",
    }
    assert (await state_of(client, qid))["preview_run"]["id"] == str(preview_id)


async def test_list_and_search_do_not_leak_unsaved_preview(
    client, db_session, dispatched, monkeypatch
):
    """正式题库列表筛选与关键词/语义检索均不泄露未保存的 preview 状态或内容。"""

    # 先建立一条已入库检索空间的正式题，确保语义检索索引空间可用。
    await create_formal_ready_question(client, db_session)
    preview_q = await make_question(db_session)
    preview_q.answer_text = None
    preview_q.solution_text = None
    await db_session.commit()
    qid = preview_q.id

    marker = "预览专属关键词XYZ987"
    await run_preview(
        client,
        db_session,
        qid,
        chat=[solution_card(action=marker, retrieval_summary=marker)],
    )

    ready_list = await client.get(BASE, params={"processing_status": "ready"})
    assert ready_list.status_code == 200
    assert str(qid) not in {item["id"] for item in ready_list.json()["items"]}

    pending_list = await client.get(BASE, params={"processing_status": "pending"})
    assert pending_list.status_code == 200
    assert str(qid) in {item["id"] for item in pending_list.json()["items"]}

    kw_search = await client.get(BASE, params={"q": marker})
    assert kw_search.status_code == 200
    assert str(qid) not in {item["id"] for item in kw_search.json()["items"]}

    patch_gateway(monkeypatch, embed=[vector(2.0)])
    sem_search = await client.get(
        BASE, params={"search_mode": "semantic", "q": marker}
    )
    assert sem_search.status_code == 200, sem_search.text
    assert str(qid) not in {item["id"] for item in sem_search.json()["items"]}
