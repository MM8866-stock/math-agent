"""题目元数据接口的 HTTP 契约：身份、版本、批量、决策、取消与目录浏览。

派发用假 dispatcher（记录调用即可），不需要真实 worker 或模型。
"""

import uuid

import pytest
from sqlalchemy import select

from app.api import question_metadata as metadata_api
from app.config import settings
from app.models.question_metadata import MetadataTaxonomyVersion
from app.services.metadata import jobs
from app.services.metadata.application import save_model_assessment
from app.services.metadata.catalog import load_rubric_seed
from app.services.metadata.publishing import publish_rubric_seed, publish_taxonomy_seed
from app.services.questions.editing import update_question
from app.utils.errors import ErrorCode
from tests.test_question_metadata_concurrency import (
    OPERATOR,
    OTHER_SCOPE,
    SCOPE,
    enable_metadata,
    make_question,
)

CATALOG_KEY = "hs_math_v1"
RUBRIC_KEY = "hs_math_rubric_v1"
KNOWLEDGE_ENTRY = {
    "stable_id": "hs.set_logic.set.membership",
    "category": "knowledge",
    "role": "core",
    "evidence": [{"type": "source", "ref": "stem"}],
}
METHOD_ENTRY = {
    "stable_id": "hs.methods.classification",
    "category": "method",
    "role": "auxiliary",
    "evidence": [],
}


def _error_code(response) -> str | None:
    """在任意错误响应结构里找出业务错误码。"""

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "code" and isinstance(value, str):
                    return value
                found = walk(value)
                if found:
                    return found
        elif isinstance(node, list):
            for item in node:
                found = walk(item)
                if found:
                    return found
        return None

    return walk(response.json())


class FakeDispatcher:
    """记录派发的假 dispatcher；不连接 broker。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def delay(self, value: str) -> None:
        self.calls.append(value)


@pytest.fixture(autouse=True)
def isolate_api_tests(clean_business_tables):
    """路由会提交事务，因此每例都必须清理已提交数据。"""
    yield


@pytest.fixture
def dispatcher(monkeypatch) -> FakeDispatcher:
    stub = FakeDispatcher()
    monkeypatch.setattr(metadata_api, "dispatch_metadata_run", stub)
    return stub


async def _publish(db) -> MetadataTaxonomyVersion:
    await db.run_sync(lambda sync: publish_taxonomy_seed(sync, version_key=CATALOG_KEY))
    await db.run_sync(lambda sync: publish_rubric_seed(sync, version_key=RUBRIC_KEY))
    version = await db.scalar(
        select(MetadataTaxonomyVersion).where(
            MetadataTaxonomyVersion.version_key == CATALOG_KEY
        )
    )
    assert version is not None
    return version


def _run_url(question_id) -> str:
    return f"/api/v1/questions/{question_id}/metadata-runs"


async def _create_run(client, question, *, scope=SCOPE, key="run-key-1", version=None):
    return await client.post(
        _run_url(question.id),
        json={
            "question_version": question.version if version is None else version,
            "course_scope": scope,
            "idempotency_key": key,
        },
    )


async def _suggested_assessment(db, question, *, difficulty=False):
    """建一条已领取的 run 与一份模型建议评估（不经过真实模型）。"""

    run, _ = await jobs.create_run(
        db,
        question=question,
        question_version=question.version,
        course_scope=SCOPE,
        idempotency_key=f"suggest-{uuid.uuid4().hex}",
        requested_by=OPERATOR.user_id,
    )
    claim = await jobs.claim_run(db, worker_id="api-test-worker", run_id=run.id)
    assert claim is not None
    version = await db.scalar(
        select(MetadataTaxonomyVersion).where(
            MetadataTaxonomyVersion.version_key == CATALOG_KEY
        )
    )
    difficulty_levels = (
        {dimension.key: {"level": "L2"} for dimension in load_rubric_seed().dimensions}
        if difficulty
        else None
    )
    rubric_seed = load_rubric_seed() if difficulty else None
    saved = await save_model_assessment(
        db,
        run=run,
        generation=claim.generation,
        knowledge_result={"entries": [KNOWLEDGE_ENTRY]},
        difficulty_levels=difficulty_levels,
        rubric=rubric_seed,
        taxonomy_version_id=version.id if version is not None else None,
        needs_review=False,
    )
    return run, saved


async def test_run_and_view_require_identity(
    unauthenticated_client, db_session, monkeypatch
):
    # 鉴权旁路只在严格为 "1" 时开启；显式关掉，保证这条用例验证的是真实缺令牌路径。
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "0")
    question = await make_question(db_session)
    response = await _create_run(unauthenticated_client, question)
    assert response.status_code == 401
    assert (
        await unauthenticated_client.get(f"/api/v1/questions/{question.id}/metadata")
    ).status_code == 401
    assert (
        await unauthenticated_client.get("/api/v1/metadata/taxonomies/current")
    ).status_code == 401


async def test_create_run_returns_202_and_reuses_idempotency_key(
    client, db_session, dispatcher, monkeypatch
):
    enable_metadata(monkeypatch)
    question = await make_question(db_session)

    first = await _create_run(client, question)
    assert first.status_code == 202
    body = first.json()
    assert body["reused"] is False
    assert body["status"] == "queued"
    assert body["question_id"] == str(question.id)
    run_id = body["run_id"]
    assert dispatcher.calls == [run_id]

    second = await _create_run(client, question)
    assert second.status_code == 202
    assert second.json()["reused"] is True
    assert second.json()["run_id"] == run_id

    third = await _create_run(client, question, scope=OTHER_SCOPE)
    assert third.status_code == 409
    assert _error_code(third) == ErrorCode.IDEMPOTENCY_CONFLICT.value


async def test_create_run_rejects_when_feature_switch_is_off(
    client, db_session, dispatcher
):
    question = await make_question(db_session)
    response = await _create_run(client, question)
    assert response.status_code == 409
    assert _error_code(response) == ErrorCode.METADATA_CONFIG_DISABLED.value
    assert dispatcher.calls == []


async def test_create_run_rejects_non_math_and_unknown_scope(
    client, db_session, dispatcher, monkeypatch
):
    enable_metadata(monkeypatch)
    physics = await make_question(db_session, subject="物理")
    response = await _create_run(client, physics)
    assert response.status_code == 422
    assert _error_code(response) == ErrorCode.METADATA_SCOPE_UNSUPPORTED.value

    junior = await make_question(db_session, stage="初中")
    assert (await _create_run(client, junior)).status_code == 422

    question = await make_question(db_session)
    bad_scope = await client.post(
        _run_url(question.id),
        json={
            "question_version": question.version,
            "course_scope": "hs_unknown",
            "idempotency_key": "bad-scope",
        },
    )
    assert bad_scope.status_code == 422
    assert dispatcher.calls == []


async def test_create_run_conflicts_on_stale_question_version(
    client, db_session, dispatcher, monkeypatch
):
    enable_metadata(monkeypatch)
    question = await make_question(db_session)
    response = await _create_run(client, question, version=question.version + 3)
    assert response.status_code == 409
    assert _error_code(response) == ErrorCode.VERSION_CONFLICT.value
    assert dispatcher.calls == []


async def test_run_detail_is_scoped_to_path_question(
    client, db_session, dispatcher, monkeypatch
):
    enable_metadata(monkeypatch)
    question = await make_question(db_session)
    other = await make_question(db_session)
    run_id = (await _create_run(client, question)).json()["run_id"]

    detail = await client.get(f"{_run_url(question.id)}/{run_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["run_id"] == run_id
    assert body["status"] == "queued"
    assert body["course_scope"] == SCOPE
    assert set(body["budget"]) == {"max_calls", "used_calls", "remaining_calls"}

    foreign = await client.get(f"{_run_url(other.id)}/{run_id}")
    assert foreign.status_code == 404
    assert run_id not in foreign.text


async def test_batch_returns_per_item_results_and_rejects_over_limit(
    client, db_session, dispatcher, monkeypatch
):
    enable_metadata(monkeypatch)
    question = await make_question(db_session)
    unknown_id = uuid.uuid4()

    response = await client.post(
        "/api/v1/question-metadata/batches",
        json={
            "idempotency_key": "batch-1",
            "items": [
                {
                    "question_id": str(question.id),
                    "version": question.version,
                    "course_scope": SCOPE,
                },
                {
                    "question_id": str(unknown_id),
                    "version": 1,
                    "course_scope": SCOPE,
                },
            ],
        },
    )
    assert response.status_code == 202
    body = response.json()
    assert (body["accepted_count"], body["rejected_count"]) == (1, 1)
    first, second = body["items"]
    assert first["result"] == "accepted" and first["status"] == "queued"
    assert second["result"] == "rejected"
    assert second["reason"] == "question_not_found"
    assert body["limit"] == 20
    assert dispatcher.calls == [first["run_id"]]

    over_limit = await client.post(
        "/api/v1/question-metadata/batches",
        json={
            "idempotency_key": "batch-2",
            "items": [
                {
                    "question_id": str(question.id),
                    "version": question.version,
                    "course_scope": SCOPE,
                }
            ]
            * 21,
        },
    )
    assert over_limit.status_code == 422
    assert _error_code(over_limit) == ErrorCode.PAGE_LIMIT_EXCEEDED.value


async def test_confirm_knowledge_bumps_version_and_second_confirm_conflicts(
    client, db_session, dispatcher, monkeypatch
):
    enable_metadata(monkeypatch)
    await _publish(db_session)
    question = await make_question(db_session)
    run, saved = await _suggested_assessment(db_session, question)
    original_version = question.version

    response = await client.post(
        f"/api/v1/questions/{question.id}/metadata-decisions",
        json={
            "question_version": original_version,
            "decisions": [
                {
                    "dimension": "knowledge",
                    "action": "confirm",
                    "assessment_id": str(saved.assessment.id),
                }
            ],
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == original_version + 1
    knowledge = body["dimensions"]["knowledge"]
    assert knowledge["review_status"] == "confirmed"
    assert knowledge["applicability"] == "current"
    assert knowledge["calibration_status"] is None
    assert body["projection"]["knowledge_points"]["entries"][0]["stable_id"] == (
        KNOWLEDGE_ENTRY["stable_id"]
    )

    conflicted = await client.post(
        f"/api/v1/questions/{question.id}/metadata-decisions",
        json={
            "question_version": original_version,
            "decisions": [
                {
                    "dimension": "knowledge",
                    "action": "confirm",
                    "assessment_id": str(saved.assessment.id),
                }
            ],
        },
    )
    assert conflicted.status_code == 409
    assert _error_code(conflicted) == ErrorCode.VERSION_CONFLICT.value
    assert body["latest_run"]["id"] is not None


async def test_replace_difficulty_scores_and_validates_request(
    client, db_session, dispatcher, monkeypatch
):
    enable_metadata(monkeypatch)
    await _publish(db_session)
    question = await make_question(db_session)
    await _suggested_assessment(db_session, question, difficulty=True)
    dimensions = {
        dimension.key: {"level": "L2"} for dimension in load_rubric_seed().dimensions
    }

    response = await client.post(
        f"/api/v1/questions/{question.id}/metadata-decisions",
        json={
            "question_version": question.version,
            "decisions": [
                {
                    "dimension": "difficulty",
                    "action": "replace",
                    "reason": "按八维细则修正",
                    "difficulty_levels": dimensions,
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    difficulty = body["dimensions"]["difficulty"]
    assert difficulty["review_status"] == "confirmed"
    assert difficulty["calibration_status"] == "uncalibrated"
    assert difficulty["difficulty"]["final_score"] == 50
    assert difficulty["difficulty"]["label"] is None
    assert body["projection"]["difficulty_score"] == 50
    assert body["projection"]["difficulty_label"] is None

    after_version = body["version"]
    missing_reason = await client.post(
        f"/api/v1/questions/{question.id}/metadata-decisions",
        json={
            "question_version": after_version,
            "decisions": [
                {
                    "dimension": "difficulty",
                    "action": "replace",
                    "difficulty_levels": dimensions,
                }
            ],
        },
    )
    assert missing_reason.status_code == 422

    bad_catalog_id = await client.post(
        f"/api/v1/questions/{question.id}/metadata-decisions",
        json={
            "question_version": after_version,
            "decisions": [
                {
                    "dimension": "knowledge",
                    "action": "replace",
                    "reason": "手工修正",
                    "knowledge_entries": [
                        {"stable_id": "hs.not_in_catalog", "role": "core"}
                    ],
                }
            ],
        },
    )
    assert bad_catalog_id.status_code == 422
    assert _error_code(bad_catalog_id) == ErrorCode.METADATA_CATALOG_INVALID.value


async def test_replace_knowledge_accepts_catalog_entries_then_skip(
    client, db_session, dispatcher, monkeypatch
):
    enable_metadata(monkeypatch)
    await _publish(db_session)
    question = await make_question(db_session)
    await _suggested_assessment(db_session, question)

    replaced = await client.post(
        f"/api/v1/questions/{question.id}/metadata-decisions",
        json={
            "question_version": question.version,
            "decisions": [
                {
                    "dimension": "knowledge",
                    "action": "replace",
                    "reason": "按目录修正",
                    "knowledge_entries": [KNOWLEDGE_ENTRY, METHOD_ENTRY],
                }
            ],
        },
    )
    assert replaced.status_code == 200, replaced.text
    body = replaced.json()
    entries = body["projection"]["knowledge_points"]["entries"]
    assert [entry["stable_id"] for entry in entries] == [
        KNOWLEDGE_ENTRY["stable_id"],
        METHOD_ENTRY["stable_id"],
    ]
    assert entries[1]["category"] == "method"
    current = body["dimensions"]["knowledge"]
    assert current["current_source"] == "manual"
    assert current["current_assessment"]["id"] == body["projection"]["knowledge_points"]["assessment_id"]
    refreshed = (await client.get(f"/api/v1/questions/{question.id}/metadata")).json()
    assert refreshed["dimensions"]["knowledge"]["current_assessment"] == current["current_assessment"]

    skipped = await client.post(
        f"/api/v1/questions/{question.id}/metadata-decisions",
        json={
            "question_version": body["version"],
            "decisions": [
                {"dimension": "knowledge", "action": "skip", "reason": "本轮不采用"}
            ],
        },
    )
    assert skipped.status_code == 200
    assert skipped.json()["dimensions"]["knowledge"]["review_status"] == "skipped"


async def test_metadata_view_reports_status_and_hides_stale_projection(
    client, db_session, dispatcher, monkeypatch
):
    enable_metadata(monkeypatch)
    await _publish(db_session)
    question = await make_question(db_session)
    run, saved = await _suggested_assessment(db_session, question)

    fresh = await client.get(f"/api/v1/questions/{question.id}/metadata")
    assert fresh.status_code == 200
    body = fresh.json()
    knowledge = body["dimensions"]["knowledge"]
    assert knowledge["review_status"] == "suggested"
    assert knowledge["applicability"] == "current"
    assert knowledge["calibration_status"] is None
    assert knowledge["current_assessment"]["id"] == str(saved.assessment.id)
    assert body["latest_run"]["status"] == "running"
    # 有效模型结果直接写正式投影，且来源为 model。
    assert body["projection"]["knowledge_points"] is not None
    assert body["projection"]["knowledge_points"]["source"] == "model"

    await update_question(
        db_session,
        question=question,
        values={"stem_text": "题意已修改"},
        identity=OPERATOR,
    )
    stale = await client.get(f"/api/v1/questions/{question.id}/metadata")
    assert stale.status_code == 200
    stale_body = stale.json()
    assert stale_body["dimensions"]["knowledge"]["stale"] is True
    assert stale_body["dimensions"]["knowledge"]["applicability"] == "stale"
    assert "knowledge_points" not in stale_body["projection"]
    assert run.id is not None


async def test_cancel_run_is_idempotent(client, db_session, dispatcher, monkeypatch):
    enable_metadata(monkeypatch)
    question = await make_question(db_session)
    run_id = (await _create_run(client, question)).json()["run_id"]
    url = f"{_run_url(question.id)}/{run_id}/cancel"

    first = await client.post(url)
    assert first.status_code == 200
    assert first.json()["status"] == "cancelled"

    second = await client.post(url, json={"reason": "重复点击"})
    assert second.status_code == 200
    assert second.json()["status"] == "cancelled"

    foreign = await client.post(
        f"{_run_url(uuid.uuid4())}/{run_id}/cancel",
    )
    assert foreign.status_code == 404


async def test_taxonomy_endpoints_publish_state_and_entry_filters(
    client, db_session, monkeypatch
):
    unavailable = await client.get("/api/v1/metadata/taxonomies/current")
    assert unavailable.status_code == 503
    assert _error_code(unavailable) == ErrorCode.METADATA_CATALOG_UNAVAILABLE.value

    version = await _publish(db_session)
    current = await client.get("/api/v1/metadata/taxonomies/current")
    assert current.status_code == 200
    body = current.json()
    assert body["version_key"] == CATALOG_KEY
    assert body["entry_count"] > 0
    assert body["content_hash"] == version.content_hash

    entries = await client.get(
        f"/api/v1/metadata/taxonomies/{version.id}/entries",
        params={"keyword": "集合", "page": 1, "page_size": 5},
    )
    assert entries.status_code == 200
    entries_body = entries.json()
    assert entries_body["total"] >= 1
    assert 1 <= len(entries_body["items"]) <= 5
    assert all(
        "集合" in f"{item['name']}{item['stable_id']}"
        for item in entries_body["items"]
    )

    leaves = await client.get(
        f"/api/v1/metadata/taxonomies/{version.id}/entries",
        params={"parent": "hs.set_logic.set", "category": "knowledge"},
    )
    assert leaves.status_code == 200
    assert all(
        item["parent_stable_id"] == "hs.set_logic.set"
        and item["category"] == "knowledge"
        for item in leaves.json()["items"]
    )

    missing = await client.get(
        f"/api/v1/metadata/taxonomies/{uuid.uuid4()}/entries"
    )
    assert missing.status_code == 404
    assert body["status"] == "published"


async def test_dual_decision_and_detail_contract(client, db_session, monkeypatch):
    from app.models import DifficultyRubric

    enable_metadata(monkeypatch)
    taxonomy = await _publish(db_session)
    question = await make_question(db_session)
    run, saved = await _suggested_assessment(db_session, question, difficulty=True)
    rubric = await db_session.scalar(select(DifficultyRubric))
    saved.assessment.rubric_version_id = rubric.id
    await db_session.commit()
    initial = question.version
    url = f"/api/v1/questions/{question.id}/metadata"
    detail = await client.get(f"{_run_url(question.id)}/{run.id}")
    assert detail.status_code == 200
    assert detail.json()["assessment"]["taxonomy_version_id"] == str(taxonomy.id)
    assert detail.json()["assessment"]["rubric_id"] == str(rubric.id)
    payload = {
        "question_version": initial,
        "decisions": [
            {"dimension": dimension, "action": "confirm",
             "assessment_id": str(saved.assessment.id)}
            for dimension in ("knowledge", "difficulty")
        ],
    }
    response = await client.post(f"{url}-decisions", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["version"] == initial + 1
    for dimension in ("knowledge", "difficulty"):
        assert response.json()["dimensions"][dimension]["review_status"] == "confirmed"
    history = (await client.get(url)).json()
    assert history["assessment_history"][0]["id"] == str(saved.assessment.id)
    assert len(history["decision_history"]) == 2
    assert {item["question_version"] for item in history["decision_history"]} == {initial}
    assert (await client.post(f"{url}-decisions", json=payload)).status_code == 409


async def test_dual_decision_second_failure_rolls_back(client, db_session, monkeypatch):
    from app.models import AuditEvent
    from sqlalchemy import func

    enable_metadata(monkeypatch)
    await _publish(db_session)
    question = await make_question(db_session)
    _, saved = await _suggested_assessment(db_session, question, difficulty=True)
    await db_session.commit()
    url = f"/api/v1/questions/{question.id}/metadata"
    before = (await client.get(url)).json()
    audit_count = await db_session.scalar(select(func.count()).select_from(AuditEvent))
    response = await client.post(f"{url}-decisions", json={
        "question_version": before["version"],
        "decisions": [
            {"dimension": "knowledge", "action": "replace", "reason": "修正",
             "knowledge_entries": [KNOWLEDGE_ENTRY]},
            {"dimension": "difficulty", "action": "confirm",
             "assessment_id": str(uuid.uuid4())},
        ],
    })
    assert response.status_code == 404, response.text
    after = (await client.get(url)).json()
    assert after == before
    assert await db_session.scalar(select(func.count()).select_from(AuditEvent)) == audit_count


async def test_taxonomy_alias_search_preserves_filters_and_paging(client, db_session):
    from app.models.question_metadata import MetadataTaxonomyEntry

    taxonomy = await _publish(db_session)
    rows = (await db_session.scalars(select(MetadataTaxonomyEntry).where(
        MetadataTaxonomyEntry.taxonomy_version_id == taxonomy.id,
        MetadataTaxonomyEntry.parent_stable_id.is_not(None),
    ))).all()
    target = rows[0]
    siblings = [row for row in rows if row.parent_stable_id == target.parent_stable_id
                and row.category == target.category]
    assert len(siblings) >= 2
    for row in siblings[:2]:
        row.aliases = ["OnlyAliasNeedle", "OnlyAliasNeedleTwo"]
    await db_session.commit()
    url = f"/api/v1/metadata/taxonomies/{taxonomy.id}/entries"
    params = {"keyword": "aliasneedle", "parent": target.parent_stable_id,
              "category": target.category, "page_size": 1}
    first = await client.get(url, params=params)
    second = await client.get(url, params={**params, "page": 2})
    assert first.status_code == second.status_code == 200
    assert first.json()["total"] == second.json()["total"] == 2
    assert first.json()["items"][0]["stable_id"] != second.json()["items"][0]["stable_id"]
    empty = await client.get(url, params={**params, "parent": "not-a-parent"})
    assert empty.json()["total"] == 0
    injection = await client.get(url, params={"keyword": "' OR 1=1 --"})
    assert injection.status_code == 200 and injection.json()["total"] == 0


async def test_concurrent_dual_requests_one_wins(client, db_session, monkeypatch):
    import asyncio

    from app.database import get_async_session
    from app.main import app
    from tests.conftest import TestSessionLocal

    enable_metadata(monkeypatch)
    await _publish(db_session)
    question = await make_question(db_session)
    _, saved = await _suggested_assessment(db_session, question, difficulty=True)
    await db_session.commit()
    initial = question.version
    arrived = 0
    ready = asyncio.Event()

    async def independent_session():
        nonlocal arrived
        async with TestSessionLocal() as session:
            arrived += 1
            if arrived == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), timeout=5)
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    monkeypatch.setitem(app.dependency_overrides, get_async_session, independent_session)
    payload = {"question_version": initial, "decisions": [
        {"dimension": dimension, "action": "confirm",
         "assessment_id": str(saved.assessment.id)}
        for dimension in ("knowledge", "difficulty")
    ]}
    url = f"/api/v1/questions/{question.id}/metadata-decisions"
    responses = await asyncio.wait_for(asyncio.gather(
        client.post(url, json=payload), client.post(url, json=payload),
    ), timeout=10)
    assert sorted(response.status_code for response in responses) == [200, 409]
    winner = next(response for response in responses if response.status_code == 200)
    assert winner.json()["version"] == initial + 1
    loser = next(response for response in responses if response.status_code == 409)
    assert _error_code(loser) == ErrorCode.VERSION_CONFLICT.value


async def test_legacy_free_json_projection_is_readable(client, db_session, monkeypatch):
    """存量 legacy 自由 JSON 投影必须在详情接口下可读，而不是抛异常。"""
    from app.models.question_metadata import QuestionMetadataAssessment
    from app.services.metadata.application import (
        _APPLICABILITY_FIELD,
        _CURRENT_FIELD,
        _STATUS_FIELD,
    )

    legacy_knowledge = ["函数", "定义域"]
    enable_metadata(monkeypatch)
    question = await make_question(
        db_session, knowledge_points=legacy_knowledge, difficulty_score=70
    )
    legacy = QuestionMetadataAssessment(
        question_id=question.id,
        run_id=None,
        source="legacy",
        question_version=question.version,
        knowledge_result=question.knowledge_points,
        difficulty_final_score=question.difficulty_score,
        difficulty_label=question.difficulty_label,
    )
    db_session.add(legacy)
    await db_session.flush()
    for dimension in ("knowledge", "difficulty"):
        setattr(question, _CURRENT_FIELD[dimension], legacy.id)
        setattr(question, _STATUS_FIELD[dimension], "confirmed")
        setattr(question, _APPLICABILITY_FIELD[dimension], "current")
    await db_session.commit()

    response = await client.get(f"/api/v1/questions/{question.id}/metadata")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["legacy"] is True
    knowledge = body["dimensions"]["knowledge"]
    assert knowledge["entries"] is None
    assert knowledge["review_status"] == "confirmed"
    assert knowledge["current_source"] == "legacy"
    assert body["projection"]["knowledge_points"] == legacy_knowledge
    assert body["projection"]["difficulty_score"] == 70
    assert body["dimensions"]["difficulty"]["difficulty"]["dimensions"] is None
    assert body["dimensions"]["difficulty"]["difficulty"]["final_score"] == 70
