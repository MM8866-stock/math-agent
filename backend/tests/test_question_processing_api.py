"""初加工 HTTP 契约：显式触发、乐观锁、列表状态筛选与语义检索入口。

验收依据：`docs/delivery/specs/2026-10-23-题库后台初加工第一版.md` 验收条件
1、2、5、6。所有 dispatcher 均以替身替换，不连 broker，不出站模型。
"""

import json
import uuid

import pytest
from sqlalchemy import select

from app.api import questions as questions_api
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.clients.split_constants import SOLUTION_GENERATION_PURPOSE
from app.models import ModelBinding, Question
from app.models.model_binding import ModelBindingStatus
from app.models.question_processing import QuestionProcessingResult, QuestionProcessingRun
from app.models.question_metadata import QuestionMetadataRun
from app.schemas.process_policy import parameter_defaults
from app.services.metadata.catalog import REQUIRED_DIMENSION_MAX_SCORES
from app.services.question_processing import jobs
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.test_question_processing_pipeline import (
    FakeGateway,
    make_question,
    prepare,
    seed_binding,
    seed_catalog,
    vector,
)


@pytest.fixture(autouse=True)
def _isolated_database(request):
    if "db_session" in request.fixturenames or "client" in request.fixturenames:
        request.getfixturevalue("committed_case")

BASE = "/api/v1/questions"


@pytest.fixture
def dispatched(monkeypatch):
    """替换 dispatcher：记录调用，绝不接触 broker。"""

    calls: list[str] = []

    def fake_dispatch(run_id, trace_id=None):
        calls.append(str(run_id))
        return True

    monkeypatch.setattr(questions_api, "try_dispatch", fake_dispatch)
    return calls


def error_code(response):
    return response.json().get("error", {}).get("code")


def error_message(response):
    """统一错误体：业务错误在 error.message，参数校验在 detail。"""

    body = response.json()
    return body.get("error", {}).get("message") or str(body.get("detail"))


async def switch_embedding_space(db):
    """切到同名模型的新向量绑定，验证索引空间依赖冻结的模型身份。"""

    binding = await db.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == QUESTION_EMBEDDING_PURPOSE,
            ModelBinding.status == ModelBindingStatus.active,
        )
    )
    assert binding is not None
    binding.status = ModelBindingStatus.retired
    await db.flush()
    return await seed_binding(
        db,
        QUESTION_EMBEDDING_PURPOSE,
        model_name=binding.model_name,
        config_version=binding.config_version + 1,
    )


async def state_of(client, question_id):
    response = await client.get(f"{BASE}/{question_id}/processing")
    assert response.status_code == 200, response.text
    return response.json()


async def trigger(
    client, question_id, *, state=None, key=None, version=1, mode=None, solution_thinking_level=None
):
    state = state or await state_of(client, question_id)
    body = {
        "version": version,
        "input_hash": state["input_hash"],
        "idempotency_key": key or uuid.uuid4().hex,
    }
    if mode is not None:
        body["mode"] = mode
    if solution_thinking_level is not None:
        body["solution_thinking_level"] = solution_thinking_level
    return await client.post(f"{BASE}/{question_id}/processing", json=body)


# --- 显式触发 ---------------------------------------------------------------


async def test_get_processing_returns_pending_before_any_run(client, db_session):
    question = await make_question(db_session)
    await db_session.commit()

    state = await state_of(client, question.id)

    assert state["status"] == "pending"
    assert state["run"] is None
    assert state["index_status"] == "unavailable"
    assert state["input_hash"] == state["input_hash"].lower()
    assert len(state["input_hash"]) == 64
    assert state["settings_url"] == "/settings/models"


async def test_post_processing_enqueues_and_dispatches(client, db_session, dispatched):
    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()

    response = await trigger(client, question.id)

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "queued"
    assert body["dispatch_pending"] is False
    assert dispatched, "入队后必须尝试派发"
    run = await db_session.scalar(
        select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question.id)
    )
    assert run.status == "queued"
    assert run.requested_by is not None


async def test_post_processing_is_idempotent_for_same_key(client, db_session, dispatched):
    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    state = await state_of(client, question.id)
    key = f"manual:{uuid.uuid4().hex}"

    first = await trigger(client, question.id, state=state, key=key)
    second = await trigger(client, question.id, state=state, key=key)

    assert first.status_code == second.status_code == 202
    runs = (
        await db_session.scalars(
            select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question.id)
        )
    ).all()
    assert len(runs) == 1, "同幂等键不得重复建任务"
    # 重复派发同一 queued run 是允许的（领取阶段幂等）；关键是不能多建任务。
    assert set(dispatched) == {str(runs[0].id)}


async def test_post_processing_rejects_mismatched_input_hash(client, db_session, dispatched):
    """版本对但摘要不符：必须拒绝，防止基于陈旧内容重复收费。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    question_id = question.id
    state = await state_of(client, question_id)

    response = await client.post(
        f"{BASE}/{question_id}/processing",
        json={"version": state["version"], "input_hash": "b" * 64, "idempotency_key": "k-hash"},
    )

    assert response.status_code == 409, response.text
    assert error_code(response) == "VERSION_CONFLICT"
    assert dispatched == []
    runs = (
        await db_session.scalars(
            select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question_id)
        )
    ).all()
    assert runs == [], "摘要不符不得留下任务"


async def test_post_processing_rejects_stale_version_after_edit(client, db_session, dispatched):
    """正文被改过（版本前进）后，旧版本+旧摘要的请求必须 409。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    state = await state_of(client, question.id)
    question.answer_text = "改写后的答案"
    await db_session.commit()

    response = await trigger(client, question.id, state=state)

    assert response.status_code == 409, response.text
    assert error_code(response) == "VERSION_CONFLICT"
    assert dispatched == []


async def test_post_processing_rejects_stale_version(client, db_session, dispatched):
    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    state = await state_of(client, question.id)

    response = await trigger(client, question.id, state=state, version=question.version + 5)

    assert response.status_code == 409, response.text
    assert dispatched == []


async def test_post_processing_validates_body_strictly(client, db_session):
    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    state = await state_of(client, question.id)

    bad_hash = await client.post(
        f"{BASE}/{question.id}/processing",
        json={"version": 1, "input_hash": "NOT-A-HASH", "idempotency_key": "k"},
    )
    bad_key = await client.post(
        f"{BASE}/{question.id}/processing",
        json={"version": 1, "input_hash": state["input_hash"], "idempotency_key": "非法 键"},
    )
    extra = await client.post(
        f"{BASE}/{question.id}/processing",
        json={
            "version": 1,
            "input_hash": state["input_hash"],
            "idempotency_key": "k",
            "force": True,
        },
    )

    assert bad_hash.status_code == 422
    assert bad_key.status_code == 422
    assert extra.status_code == 422, "多余字段必须被拒绝"


async def test_post_processing_404_for_unknown_question(client, db_session):
    response = await client.post(
        f"{BASE}/{uuid.uuid4()}/processing",
        json={"version": 1, "input_hash": "a" * 64, "idempotency_key": "k"},
    )

    assert response.status_code == 404


async def test_dispatch_failure_is_reported_but_run_persists(client, db_session, monkeypatch):
    """broker 不可用不得回滚待办，只标记派发待补。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    monkeypatch.setattr(questions_api, "try_dispatch", lambda run_id, trace_id=None: False)

    response = await trigger(client, question.id)

    assert response.status_code == 202, response.text
    assert response.json()["dispatch_pending"] is True
    run = await db_session.scalar(
        select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question.id)
    )
    assert run.status == "queued", "派发失败也必须留下持久待办"


# --- 列表状态筛选 -----------------------------------------------------------


async def test_list_exposes_pending_for_unprocessed_questions(client, db_session):
    question = await make_question(db_session)
    await db_session.commit()

    response = await client.get(BASE)

    assert response.status_code == 200
    item = next(entry for entry in response.json()["items"] if entry["id"] == str(question.id))
    assert item["processing_status"] == "pending"
    assert response.json()["search_mode"] == "keyword"


async def test_list_filters_by_processing_status(client, db_session, dispatched):
    await prepare(db_session)
    pending = await make_question(db_session)
    queued = await make_question(db_session)
    await db_session.commit()
    await trigger(client, queued.id)

    response = await client.get(BASE, params={"processing_status": "queued"})

    assert response.status_code == 200
    ids = {entry["id"] for entry in response.json()["items"]}
    assert str(queued.id) in ids
    assert str(pending.id) not in ids


async def test_list_reflects_ready_and_needs_review_states(client, db_session):
    await prepare(db_session)
    ready = await make_question(db_session)
    review = await make_question(db_session)
    await db_session.commit()
    from app.services.question_processing.pipeline import execute_run

    gateway = FakeGateway(
        chat=[VALID_CARD_FOR_API, REVIEW_CARD_FOR_API],
        embed=[vector(), vector()],
    )
    for question in (ready, review):
        run = await db_session.run_sync(
            lambda sync, q=question: jobs.enqueue_sync(sync, q, idempotency_key=uuid.uuid4().hex)
        )
        await db_session.commit()
        await execute_run(db_session, run_id=run.id, gateway=gateway)
    await db_session.commit()

    ready_list = await client.get(BASE, params={"processing_status": "ready"})
    review_list = await client.get(BASE, params={"processing_status": "needs_review"})

    assert {entry["id"] for entry in ready_list.json()["items"]} == {str(ready.id)}
    assert {entry["id"] for entry in review_list.json()["items"]} == {str(review.id)}


async def test_list_rejects_unknown_processing_status(client, db_session):
    response = await client.get(BASE, params={"processing_status": "done"})

    assert response.status_code == 422


# --- 关键词命中中文方法摘要（验收条件 4） -----------------------------------


async def test_keyword_search_hits_chinese_method_summary(client, db_session):
    """中文摘要命中：关键词检索必须覆盖派生全文，而不只看题干。"""

    await prepare(db_session)
    question = await make_question(db_session)
    question.stem_text = "已知两个集合，求公共元素。"
    await db_session.commit()
    from app.services.question_processing.pipeline import execute_run

    run = await db_session.run_sync(
        lambda sync: jobs.enqueue_sync(sync, question, idempotency_key=uuid.uuid4().hex)
    )
    await db_session.commit()
    await execute_run(db_session, run_id=run.id, gateway=FakeGateway(chat=[VALID_CARD_FOR_API], embed=[vector()]))
    await db_session.commit()

    response = await client.get(BASE, params={"q": "列举法"})

    assert response.status_code == 200
    assert str(question.id) in {entry["id"] for entry in response.json()["items"]}


async def test_keyword_search_ignores_invalidated_projection(client, db_session):
    """投影失效后不得再被关键词命中。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    from app.services.question_processing.pipeline import execute_run

    run = await db_session.run_sync(
        lambda sync: jobs.enqueue_sync(sync, question, idempotency_key=uuid.uuid4().hex)
    )
    await db_session.commit()
    await execute_run(db_session, run_id=run.id, gateway=FakeGateway(chat=[VALID_CARD_FOR_API], embed=[vector()]))
    await db_session.commit()
    await jobs.invalidate(db_session, question.id)
    await db_session.commit()

    response = await client.get(BASE, params={"q": "列举法"})

    assert response.status_code == 200
    assert str(question.id) not in {entry["id"] for entry in response.json()["items"]}


# --- 语义检索入口（验收条件 4、5） ------------------------------------------


async def test_semantic_search_requires_query(client, db_session):
    """缺少查询词仍按参数校验失败（400 VALIDATION_ERROR），不混入检索不可用码。"""

    await prepare(db_session)

    response = await client.get(BASE, params={"search_mode": "semantic"})

    assert response.status_code == 400, response.text
    assert error_code(response) == "VALIDATION_ERROR"


async def test_semantic_search_without_binding_fails_explicitly(client, db_session, monkeypatch):
    """未配置独立检索向量用途时明确失败（503），且零模型出站、绝不静默回退关键词。"""

    await seed_catalog(db_session)
    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE)
    await db_session.commit()
    calls: list[str] = []

    async def must_not_embed(*args, **kwargs):
        calls.append("embed")
        raise AssertionError("未配置检索向量模型时不得调用模型")

    monkeypatch.setattr("app.services.question_processing.search.embed_text", must_not_embed)

    response = await client.get(BASE, params={"search_mode": "semantic", "q": "求交集"})

    assert response.status_code == 503, response.text
    assert error_code(response) == "QUESTION_RETRIEVAL_MODEL_UNAVAILABLE"
    assert "配置" in error_message(response)
    assert "模型服务中心" in error_message(response)
    assert calls == []


async def test_semantic_search_ranks_by_derived_vector(client, db_session, monkeypatch):
    """语义检索只走独立派生向量空间，且不触发任何模型出站。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    from app.services.question_processing.pipeline import execute_run

    run = await db_session.run_sync(
        lambda sync: jobs.enqueue_sync(sync, question, idempotency_key=uuid.uuid4().hex)
    )
    await db_session.commit()
    await execute_run(db_session, run_id=run.id, gateway=FakeGateway(chat=[VALID_CARD_FOR_API], embed=[vector()]))
    await db_session.commit()

    calls: list[dict] = []

    class QueryGateway:
        async def embed(self, **kwargs):
            calls.append(kwargs)
            return {"data": [{"embedding": vector()}]}

    monkeypatch.setattr(
        "app.services.question_processing.pipeline.get_model_http_gateway",
        lambda: QueryGateway(),
    )

    response = await client.get(BASE, params={"search_mode": "semantic", "q": "求交集"})

    assert response.status_code == 200, response.text
    assert response.json()["search_mode"] == "semantic"
    assert str(question.id) in {entry["id"] for entry in response.json()["items"]}
    assert len(calls) == 1, "一次查询只做一次向量出站"


async def test_semantic_search_excludes_other_embedding_space(client, db_session, monkeypatch):
    """向量空间隔离：切到新检索模型后旧空间索引不得被召回（验收条件 4）。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    from app.services.question_processing.pipeline import execute_run

    run = await db_session.run_sync(
        lambda sync: jobs.enqueue_sync(sync, question, idempotency_key=uuid.uuid4().hex)
    )
    await db_session.commit()
    await execute_run(db_session, run_id=run.id, gateway=FakeGateway(chat=[VALID_CARD_FOR_API], embed=[vector()]))
    await db_session.commit()

    class QueryGateway:
        async def embed(self, **kwargs):
            return {"data": [{"embedding": vector()}]}

    monkeypatch.setattr(
        "app.services.question_processing.pipeline.get_model_http_gateway",
        lambda: QueryGateway(),
    )
    # 换绑一个新的检索向量空间：旧投影必须退出召回。
    await switch_embedding_space(db_session)
    await db_session.commit()

    embed_calls: list[str] = []

    async def must_not_embed(*args, **kwargs):
        embed_calls.append("embed")
        raise AssertionError("当前空间无索引时不得调用模型")

    monkeypatch.setattr("app.services.question_processing.search.embed_text", must_not_embed)

    response = await client.get(BASE, params={"search_mode": "semantic", "q": "求交集"})

    assert response.status_code == 503, response.text
    assert error_code(response) == "QUESTION_RETRIEVAL_INDEX_UNAVAILABLE"
    assert "没有可用索引" in error_message(response)
    assert "关键词" in error_message(response)
    assert embed_calls == []


async def test_semantic_search_model_failure_returns_query_failed(client, db_session, monkeypatch):
    """当前空间有索引但查询模型失败时返回 503 QUERY_FAILED，且不透传上游原始文本。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    from app.services.question_processing.pipeline import execute_run

    run = await db_session.run_sync(
        lambda sync: jobs.enqueue_sync(sync, question, idempotency_key=uuid.uuid4().hex)
    )
    await db_session.commit()
    await execute_run(db_session, run_id=run.id, gateway=FakeGateway(chat=[VALID_CARD_FOR_API], embed=[vector()]))
    await db_session.commit()

    async def failing_embed(*args, **kwargs):
        raise RuntimeError("upstream 401 invalid api key sk-live-secret-123")

    monkeypatch.setattr("app.services.question_processing.search.embed_text", failing_embed)

    response = await client.get(BASE, params={"search_mode": "semantic", "q": "求交集"})

    assert response.status_code == 503, response.text
    assert error_code(response) == "QUESTION_RETRIEVAL_QUERY_FAILED"
    assert "关键词" in error_message(response)
    assert "sk-live-secret-123" not in response.text


def test_retrieval_error_codes_map_to_503():
    """三个检索不可用码统一映射 503；全局 VALIDATION_ERROR 仍是 400。"""

    from app.utils.errors import ErrorCode, http_status_for

    for code in (
        ErrorCode.QUESTION_RETRIEVAL_MODEL_UNAVAILABLE,
        ErrorCode.QUESTION_RETRIEVAL_INDEX_UNAVAILABLE,
        ErrorCode.QUESTION_RETRIEVAL_QUERY_FAILED,
    ):
        assert http_status_for(code) == 503
    assert http_status_for(ErrorCode.VALIDATION_ERROR) == 400


async def test_semantic_search_does_not_write_projection(client, db_session, monkeypatch):
    """GET 语义检索必须零写入：不得顺手回填或改动投影行。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    from app.services.question_processing.pipeline import execute_run

    run = await db_session.run_sync(
        lambda sync: jobs.enqueue_sync(sync, question, idempotency_key=uuid.uuid4().hex)
    )
    await db_session.commit()
    await execute_run(db_session, run_id=run.id, gateway=FakeGateway(chat=[VALID_CARD_FOR_API], embed=[vector()]))
    await db_session.commit()
    before = await db_session.get(QuestionProcessingResult, question.id)
    snapshot = (before.valid, before.content_hash, before.embedding_space)

    class QueryGateway:
        async def embed(self, **kwargs):
            return {"data": [{"embedding": vector()}]}

    monkeypatch.setattr(
        "app.services.question_processing.pipeline.get_model_http_gateway",
        lambda: QueryGateway(),
    )
    response = await client.get(BASE, params={"search_mode": "semantic", "q": "求交集"})
    assert response.status_code == 200, response.text

    await db_session.rollback()
    after = await db_session.get(QuestionProcessingResult, question.id)
    assert (after.valid, after.content_hash, after.embedding_space) == snapshot


# --- 详情状态一致性（验收条件 6） -------------------------------------------


async def test_detail_reports_index_ready_only_in_matching_space(client, db_session):
    """切空间后详情不得误报索引可用，且 GET 零写入零模型调用。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    from app.services.question_processing.pipeline import execute_run

    run = await db_session.run_sync(
        lambda sync: jobs.enqueue_sync(sync, question, idempotency_key=uuid.uuid4().hex)
    )
    await db_session.commit()
    await execute_run(db_session, run_id=run.id, gateway=FakeGateway(chat=[VALID_CARD_FOR_API], embed=[vector()]))
    await db_session.commit()

    ready = await state_of(client, question.id)
    assert ready["index_status"] == "ready"

    # 切换到新的检索向量空间后，旧索引必须退出可用状态。
    await switch_embedding_space(db_session)
    await db_session.commit()
    projection = await db_session.get(QuestionProcessingResult, question.id)
    snapshot = (projection.valid, projection.embedding_space, projection.content_hash)

    switched = await state_of(client, question.id)

    assert switched["index_status"] == "unavailable", "旧空间索引不得继续报告可用"
    assert switched["index_error"] and "空间" in switched["index_error"]
    await db_session.rollback()
    after = await db_session.get(QuestionProcessingResult, question.id)
    assert (after.valid, after.embedding_space, after.content_hash) == snapshot, "GET 不得写投影"


async def test_detail_reports_index_unavailable_when_purpose_disabled(client, db_session):
    """检索用途被停用后详情如实报不可用，且不改数据。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    from app.services.question_processing.pipeline import execute_run

    run = await db_session.run_sync(
        lambda sync: jobs.enqueue_sync(sync, question, idempotency_key=uuid.uuid4().hex)
    )
    await db_session.commit()
    await execute_run(db_session, run_id=run.id, gateway=FakeGateway(chat=[VALID_CARD_FOR_API], embed=[vector()]))
    await db_session.commit()
    binding = await db_session.scalar(
        select(ModelBinding).where(ModelBinding.purpose == QUESTION_EMBEDDING_PURPOSE)
    )
    binding.is_enabled = False
    await db_session.commit()

    state = await state_of(client, question.id)

    assert state["index_status"] == "unavailable"
    assert state["index_error"]


async def test_detail_get_does_not_dispatch_or_call_models(client, db_session, dispatched, monkeypatch):
    """GET 详情是纯读：不派发、不出站。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()

    def explode(*args, **kwargs):
        raise AssertionError("GET must not call models")

    monkeypatch.setattr(
        "app.services.question_processing.pipeline.get_model_http_gateway", explode
    )

    await state_of(client, question.id)

    assert dispatched == []


async def test_detail_keeps_terminal_legacy_model_snapshot_readable(
    client, db_session, dispatched, monkeypatch
):
    question = await make_question(db_session)
    run = await db_session.run_sync(
        lambda sync: jobs.enqueue_sync(sync, question, idempotency_key=uuid.uuid4().hex)
    )
    config = {
        **{key: value for key, value in run.config_snapshot.items() if key != "mode"},
        "model": {
            "purpose": "question_enrichment",
            "binding_id": str(uuid.uuid4()),
            "model_name": "historical-chat",
            "config_version": 7,
            "process_policy_version": 4,
        },
    }
    run.status = "ready"
    run.config_snapshot = config
    run.finished_at = jobs.now()
    await db_session.commit()

    def unexpected_gateway():
        pytest.fail("终态详情读取不得初始化模型网关")

    monkeypatch.setattr(
        "app.services.question_processing.pipeline.get_model_http_gateway", unexpected_gateway
    )
    state = await state_of(client, question.id)

    assert state["status"] == "ready"
    assert state["run"]["mode"] == "full", "历史快照缺 mode 时按 full 兼容展示"
    assert state["run"]["model"] == {
        "model_name": "historical-chat",
        "config_version": 7,
        "process_policy_version": 4,
        "timeout_seconds": None,
        "thinking_level": None,
    }
    await db_session.refresh(run)
    assert run.config_snapshot == config
    assert dispatched == []


async def test_detail_status_is_stale_after_edit(client, db_session, dispatched):
    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    await trigger(client, question.id)
    await db_session.commit()

    question.stem_text = "题干已改写。"
    await db_session.commit()

    state = await state_of(client, question.id)

    assert state["status"] == "stale"


async def test_detail_404_for_unknown_question(client, db_session):
    response = await client.get(f"{BASE}/{uuid.uuid4()}/processing")

    assert response.status_code == 404


VALID_CARD_FOR_API = {
    "completeness": {"status": "analyzable", "reasons": [], "missing": [], "conflicts": []},
    "meaning": {
        "objects": ["集合"],
        "representations": ["列举"],
        "variables": [],
        "quantifiers": [],
        "conditions": ["A={1,2}", "B={2,3}"],
        "goal": "求交集",
        "fixed_relations": ["A∩B⊆A"],
        "varying_relations": [],
    },
    "steps": [
        {
            "id": "step:1",
            "action": "列举公共元素",
            "depends_on": [],
            "prerequisites": [],
            "evidence_type": "source",
            "evidence_refs": ["solution"],
        }
    ],
    "turning_points": [],
    "final_answer": {"text": "{2}", "step_ids": ["step:1"]},
    "assessment_scope": "hs_required",
    "difficulty": {
        key: {
            "level": "L2",
            "uncertain": False,
            "evidence_type": "source",
            "evidence_ref": "stem",
            "note": "由题干条件评估",
        }
        for key in REQUIRED_DIMENSION_MAX_SCORES
    },
    "knowledge": [{"stable_id": "hs.set.membership", "role": "core", "evidence_refs": ["stem"]}],
    "methods": [{"stable_id": "hs.methods.enumeration", "evidence_refs": ["solution"]}],
    "unmapped_concepts": [],
    "course_scope": {"applicable": ["hs_required"], "uncertain": False, "explanation": "必修范围"},
    "uncertainties": [],
    "retrieval_summary": "已知两集合并求交集，用列举法找出公共元素。",
}

REVIEW_CARD_FOR_API = json.loads(json.dumps(VALID_CARD_FOR_API))
REVIEW_CARD_FOR_API["uncertainties"] = ["题干存在歧义"]


SOLUTION_CARD_FOR_API = {
    key: VALID_CARD_FOR_API[key]
    for key in (
        "completeness",
        "meaning",
        "steps",
        "turning_points",
        "final_answer",
        "uncertainties",
        "retrieval_summary",
    )
}

# --- 已接受幂等键的终态重放（跨题、跨输入与并发） ---------------------------


async def test_accepted_key_replays_after_terminal_state(client, db_session, dispatched):
    """任务进入终态后，同一请求键重放必须返回原任务，不得重复收费。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    key = f"manual:{uuid.uuid4().hex}"

    first = await trigger(client, question.id, key=key)
    assert first.status_code == 202, first.text
    run = await db_session.scalar(
        select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question.id)
    )
    run.status = "ready"
    run.finished_at = run.created_at
    await db_session.commit()
    before = (
        await db_session.scalars(
            select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question.id)
        )
    ).all()
    assert len(before) == 1

    replay = await trigger(client, question.id, key=key)

    assert replay.status_code == 202, replay.text
    assert replay.json()["run"]["id"] == str(run.id), "重放必须返回原任务"
    after = (
        await db_session.scalars(
            select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question.id)
        )
    ).all()
    assert len(after) == 1, "终态重放不得新建任务"


async def test_accepted_key_replay_is_rejected_for_other_question(client, db_session, dispatched):
    """已接受键换到别的题目必须冲突，不得借键改写他人任务。"""

    await prepare(db_session)
    first = await make_question(db_session)
    second = await make_question(db_session)
    await db_session.commit()
    first_id, second_id = first.id, second.id
    key = f"manual:{uuid.uuid4().hex}"
    assert (await trigger(client, first_id, key=key)).status_code == 202
    run = await db_session.scalar(
        select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == first_id)
    )
    run.status = "ready"
    await db_session.commit()

    response = await trigger(client, second_id, key=key)

    assert response.status_code == 409, response.text
    assert error_code(response) == "VERSION_CONFLICT"
    assert (
        await db_session.scalars(
            select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == second_id)
        )
    ).all() == []


async def test_accepted_key_replay_is_rejected_after_input_change(client, db_session, dispatched):
    """已接受键重放时输入已变化必须冲突，避免把旧结论贴到新内容。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    key = f"manual:{uuid.uuid4().hex}"
    assert (await trigger(client, question.id, key=key)).status_code == 202
    run = await db_session.scalar(
        select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question.id)
    )
    run.status = "ready"
    await db_session.commit()
    question.answer_text = "改写后的答案"
    await db_session.commit()
    state = await state_of(client, question.id)

    response = await client.post(
        f"{BASE}/{question.id}/processing",
        json={"version": state["version"], "input_hash": state["input_hash"], "idempotency_key": key},
    )

    assert response.status_code == 409, response.text
    assert error_code(response) == "VERSION_CONFLICT"


async def test_distinct_keys_join_active_run_and_both_replay(client, db_session, dispatched):
    """活跃任务期间第二个键合并进同一任务；两个键在终态后都必须重放原任务。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    state = await state_of(client, question.id)
    key_a = f"a:{uuid.uuid4().hex}"
    key_b = f"b:{uuid.uuid4().hex}"

    first = await trigger(client, question.id, state=state, key=key_a)
    second = await trigger(client, question.id, state=state, key=key_b)

    assert first.status_code == second.status_code == 202
    runs = (
        await db_session.scalars(
            select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question.id)
        )
    ).all()
    assert len(runs) == 1, "第二个键必须合并进活跃任务"
    assert second.json()["run"]["id"] == first.json()["run"]["id"]
    run = runs[0]
    run.status = "needs_review"
    await db_session.commit()

    for key in (key_a, key_b):
        replay = await trigger(client, question.id, key=key)
        assert replay.status_code == 202, replay.text
        assert replay.json()["run"]["id"] == str(run.id)
    assert len(
        (await db_session.scalars(
            select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question.id)
        )).all()
    ) == 1, "两个已接受键都不得在终态后新建任务"


async def test_same_key_concurrently_creates_single_run(committed_case, dispatched):
    """并发同键（各自独立会话）只能产生一个任务，另一个复用同一任务。"""

    import asyncio

    from app.models.question_processing import QuestionProcessingIdempotencyKey
    from tests.conftest import TestSessionLocal

    async with TestSessionLocal() as setup:
        await prepare(setup)
        question = await make_question(setup)
        await setup.commit()
        question_id = question.id
    key = f"race:{uuid.uuid4().hex}"

    async def accept():
        async with TestSessionLocal() as session:
            locked = await session.get(Question, question_id, with_for_update=True)
            run = await session.run_sync(
                lambda sync: jobs.enqueue_sync(sync, locked, idempotency_key=key)
            )
            await session.commit()
            return run

    outcomes = await asyncio.gather(accept(), accept(), return_exceptions=True)
    errors = [item for item in outcomes if isinstance(item, Exception)]
    assert errors == [], f"并发同键不应报错：{errors}"
    run_ids = {str(item.id) for item in outcomes}
    assert len(run_ids) == 1, "并发同键必须收敛到同一任务"
    async with TestSessionLocal() as check:
        mapping = await check.get(QuestionProcessingIdempotencyKey, key)
        runs = (
            await check.scalars(
                select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question_id)
            )
        ).all()
    assert mapping is not None and str(mapping.run_id) in run_ids
    assert len(runs) == 1, "并发同键不得多建任务"


# --- v2：生成结果的可读状态（题目详情、元数据视图与任务结果） -------------


def derived_card_for_missing_inputs():
    """缺答案与解析时，解法步骤必须标为模型推导并引用原文证据。"""

    card = json.loads(json.dumps(VALID_CARD_FOR_API))
    card["steps"][0]["evidence_type"] = "derived"
    card["steps"][0]["evidence_refs"] = ["stem"]
    card["methods"][0]["evidence_refs"] = ["stem"]
    return card


async def test_generated_v2_result_is_readable_through_question_endpoints(
    client, db_session, dispatched
):
    """自动补全与八维难度写入后，题目详情、元数据视图、任务详情读到同一结果。"""

    await prepare(db_session)
    question = await make_question(db_session)
    question.answer_text = None
    question.solution_text = None
    await db_session.commit()
    question_id = question.id

    state = await state_of(client, question_id)
    accepted = await trigger(client, question_id, state=state, version=state["version"])
    assert accepted.status_code == 202, accepted.text
    run = await db_session.scalar(
        select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question_id)
    )
    from app.services.question_processing.pipeline import execute_run

    status = await execute_run(
        db_session,
        run_id=run.id,
        gateway=FakeGateway(chat=[derived_card_for_missing_inputs()], embed=[vector()]),
    )
    assert status == "ready"
    await db_session.commit()

    detail = await client.get(f"{BASE}/{question_id}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["answer_text"] == "{2}"
    assert body["solution_text"] == "第1步：列举公共元素"
    assert body["content_provenance"]["answer"]["source"] == "ai_generated"
    assert body["content_provenance"]["solution"]["source"] == "ai_generated"
    assert body["knowledge_points"]["entries"][0]["stable_id"] == "hs.set.membership"
    assert body["difficulty_score"] == 50
    assert body["knowledge_review_status"] == "suggested"
    assert body["knowledge_applicability"] == "current"
    assert body["difficulty_review_status"] == "suggested"
    assert body["difficulty_applicability"] == "current"

    metadata = await client.get(f"{BASE}/{question_id}/metadata")
    assert metadata.status_code == 200, metadata.text
    view = metadata.json()
    assert view["dimensions"]["knowledge"]["auto_filled"] is True
    assert view["dimensions"]["knowledge"]["entries"][0]["name"] == "集合的运算"
    assert view["dimensions"]["difficulty"]["auto_filled"] is True
    assert view["projection"]["difficulty_score"] == 50
    assert (
        view["projection"]["knowledge_points"]["entries"][0]["stable_id"]
        == "hs.set.membership"
    )

    state = await state_of(client, question_id)
    assert state["status"] == "ready"
    assert state["index_status"] == "ready"
    assert state["run"]["protocol_version"] == "question-enrichment-v2"
    result = state["run"]["result"]
    assert result["final_answer"] == {"text": "{2}", "step_ids": ["step:1"]}
    assert result["assessment_scope"] == "hs_required"
    assert set(result["difficulty"]) == set(REQUIRED_DIMENSION_MAX_SCORES)
    assert result["input_missing_fields"] == ["answer_text", "solution_text"]
    assert result["applied_fields"] == ["answer_text", "solution_text"]

    question_row = await db_session.get(Question, question_id)
    question_row.knowledge_points = None
    question_row.difficulty_score = None
    await db_session.commit()
    metadata = await client.get(f"{BASE}/{question_id}/metadata")
    assert metadata.status_code == 200, metadata.text
    empty_view = metadata.json()
    assert empty_view["dimensions"]["knowledge"]["auto_filled"] is False
    assert empty_view["dimensions"]["difficulty"]["auto_filled"] is False



# --- 解答模式 HTTP 契约：独立按钮只发 solution，旧客户端仍默认 full --------------


async def test_post_solution_processing_exposes_mode_timeout_and_thinking(
    client, db_session, dispatched
):
    """详情页解答按钮显式发 solution，POST/GET 都返回模式、180 秒预算与思考强度。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()

    state = await state_of(client, question.id)
    response = await trigger(
        client,
        question.id,
        state=state,
        mode="solution",
        solution_thinking_level="medium",
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "queued"
    assert body["run"]["mode"] == "solution"
    assert body["run"]["model"]["timeout_seconds"] == 180
    assert body["run"]["model"]["thinking_level"] == "medium"
    assert dispatched, "解答任务入队后必须尝试派发"
    run = await db_session.scalar(
        select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question.id)
    )
    assert run.config_snapshot["mode"] == "solution"
    assert run.config_snapshot["solution_thinking_level"] == "medium"
    assert "catalog" not in run.config_snapshot
    assert "rubric" not in run.config_snapshot

    fetched = await state_of(client, question.id)
    assert fetched["run"]["mode"] == "solution"
    assert fetched["run"]["model"]["timeout_seconds"] == 180
    assert fetched["run"]["model"]["thinking_level"] == "medium"


async def test_post_solution_without_thinking_uses_policy_default_and_omitted_mode_stays_full(
    client, db_session, dispatched
):
    """省略 mode 仍是旧 full；省略思考强度时解答任务冻结策略默认值。"""

    await prepare(db_session)
    full_question = await make_question(db_session)
    solution_question = await make_question(db_session)
    await db_session.commit()

    full = await trigger(client, full_question.id)
    solution = await trigger(client, solution_question.id, mode="solution")

    assert full.status_code == solution.status_code == 202
    full_run = full.json()["run"]
    assert full_run["mode"] == "full"
    assert set(full_run["model"]) == {
        "model_name",
        "config_version",
        "process_policy_version",
        "timeout_seconds",
        "thinking_level",
    }
    solution_run = solution.json()["run"]
    assert solution_run["mode"] == "solution"
    assert solution_run["model"]["timeout_seconds"] == 180
    assert (
        solution_run["model"]["thinking_level"]
        == parameter_defaults(SOLUTION_GENERATION_PURPOSE)["thinking_level"]
    )


async def test_solution_processing_succeeds_without_catalog_or_rubric(
    client, db_session, dispatched
):
    """没有已发布目录与八维量规也能完成解答，且不生成任何元数据。"""

    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE)
    await seed_binding(db_session, QUESTION_EMBEDDING_PURPOSE, model_name="embedding-model")
    question = await make_question(db_session)
    await db_session.commit()
    question_id = question.id
    state = await state_of(client, question_id)

    accepted = await trigger(
        client,
        question_id,
        state=state,
        mode="solution",
        solution_thinking_level="medium",
    )
    assert accepted.status_code == 202, accepted.text
    run = await db_session.scalar(
        select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question_id)
    )
    from app.services.question_processing.pipeline import execute_run

    status = await execute_run(
        db_session,
        run_id=run.id,
        gateway=FakeGateway(chat=[SOLUTION_CARD_FOR_API], embed=[vector()]),
    )
    assert status == "ready"
    await db_session.commit()

    state = await state_of(client, question_id)
    assert state["status"] == "ready"
    assert state["run"]["mode"] == "solution"
    assert state["run"]["model"]["timeout_seconds"] == 180
    assert state["run"]["model"]["thinking_level"] == "medium"
    result = state["run"]["result"]
    assert set(result) == set(SOLUTION_CARD_FOR_API) | {"input_missing_fields", "applied_fields"}
    assert result["input_missing_fields"] == []
    assert result["applied_fields"] == []
    for key in (
        "assessment_scope",
        "difficulty",
        "knowledge",
        "methods",
        "unmapped_concepts",
        "course_scope",
    ):
        assert key not in result
    metadata_runs = (
        await db_session.scalars(
            select(QuestionMetadataRun).where(QuestionMetadataRun.question_id == question_id)
        )
    ).all()
    assert metadata_runs == [], "解答模式不得自动串联元数据分析"
    row = await db_session.get(Question, question_id)
    assert row.answer_text == "A", "已有原文答案不得被解答结果覆盖"
    assert row.solution_text == "由交集定义直接列举公共元素。"
    assert row.knowledge_points is None
    assert row.difficulty_score is None


async def test_solution_mode_and_thinking_are_isolated_by_key_and_active_run(
    client, db_session, dispatched
):
    """同一幂等键或活跃任务不能混用 full/solution 或不同思考强度。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    question_id = question.id
    state = await state_of(client, question_id)
    key = f"manual:{uuid.uuid4().hex}"

    first = await trigger(
        client,
        question_id,
        state=state,
        key=key,
        mode="solution",
        solution_thinking_level="medium",
    )
    assert first.status_code == 202, first.text
    run_id = first.json()["run"]["id"]

    for kwargs in (
        {"key": key, "mode": "full"},
        {"key": key, "mode": "solution"},
        {"key": uuid.uuid4().hex, "mode": "full"},
        {"key": uuid.uuid4().hex, "mode": "solution"},
    ):
        response = await trigger(client, question_id, state=state, **kwargs)
        assert response.status_code == 409, response.text
        assert error_code(response) == "VERSION_CONFLICT"
        assert "处理模式或思考强度不同" in error_message(response)

    replay = await trigger(
        client,
        question_id,
        state=state,
        key=key,
        mode="solution",
        solution_thinking_level="medium",
    )
    assert replay.status_code == 202, replay.text
    assert replay.json()["run"]["id"] == run_id

    merged = await trigger(
        client,
        question_id,
        state=state,
        key=uuid.uuid4().hex,
        mode="solution",
        solution_thinking_level="medium",
    )
    assert merged.status_code == 202, merged.text
    assert merged.json()["run"]["id"] == run_id
    runs = (
        await db_session.scalars(
            select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question_id)
        )
    ).all()
    assert len(runs) == 1


async def test_post_solution_rejects_invalid_mode_and_thinking_combinations(
    client, db_session, dispatched
):
    """非解答模式带思考强度、非法强度与未知模式都按参数校验拒绝且不建任务。"""

    await prepare(db_session)
    question = await make_question(db_session)
    await db_session.commit()
    state = await state_of(client, question.id)

    full_with_thinking = await trigger(
        client, question.id, state=state, mode="full", solution_thinking_level="medium"
    )
    solution_bad_level = await trigger(
        client, question.id, state=state, mode="solution", solution_thinking_level="high"
    )
    unknown_mode = await trigger(client, question.id, state=state, mode="quick")

    assert full_with_thinking.status_code == 422, full_with_thinking.text
    assert "仅解答模式可指定本次思考强度" in error_message(full_with_thinking)
    assert solution_bad_level.status_code == 422, solution_bad_level.text
    assert unknown_mode.status_code == 422, unknown_mode.text
    runs = (
        await db_session.scalars(
            select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question.id)
        )
    ).all()
    assert runs == []
    assert dispatched == []
