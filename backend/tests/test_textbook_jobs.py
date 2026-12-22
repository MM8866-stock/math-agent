"""Migration-backed tests, with the actual provider gateway on an in-process HTTP transport."""

import asyncio
import base64
import json
import uuid
from datetime import timedelta

import httpx
import pymupdf
import pytest
from sqlalchemy import delete, select, update

from app.config import settings
from app.models import ModelBinding, ModelBindingStatus, ModelProvider, ModelProviderRevision, Question
from app.models.model_provider_model import ModelProviderModel
from app.models.textbook_jobs import TextbookJob
from app.services.secrets import encrypt_secret
from app.services.settings.provider_gateway import ModelProviderHttpGateway
from app.services.textbooks import classifier, jobs
from app.services.textbooks.catalog import load_catalog
from tests.conftest import TestSessionLocal, USER_ID
from tests.test_model_concurrency_and_fallback import _StaticResolver
from tests.test_question_textbook import _orphan

BATCHES = "/api/v1/textbooks/sh-hs-math/batches"
pytestmark = pytest.mark.asyncio


@pytest.fixture
async def configured(clean_business_tables, db_session, tmp_path, monkeypatch):
    target = "https://textbook-vision.example.invalid/v1"
    cipher = encrypt_secret("fixture-only")
    provider = ModelProvider(
        display_name="教材隔离模拟", provider_type="custom", api_base_url=target,
        api_key_ciphertext=cipher, api_key_mask="***", created_by=USER_ID, updated_by=USER_ID,
    )
    db_session.add(provider)
    await db_session.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id, provider_version=provider.version, provider_type=provider.provider_type,
        api_base_url=target, api_key_ciphertext=cipher, api_key_mask="***", created_by=USER_ID,
    )
    db_session.add(revision)
    await db_session.flush()
    binding = ModelBinding(
        purpose="question_review", provider_id=provider.id, provider_revision_id=revision.id,
        model_name="vision-fixture", parameters={"api_path": "/chat/completions"}, config_version=1,
        status=ModelBindingStatus.active, created_by=USER_ID, updated_by=USER_ID,
    )
    model = ModelProviderModel(
        provider_id=provider.id, model_id=binding.model_name, display_name=binding.model_name,
        supports_images=True, supports_chat=True, context_window=100000, max_output_tokens=16000,
    )
    db_session.add_all([binding, model])
    await db_session.commit()
    monkeypatch.setattr(settings, "TEXTBOOK_MODEL_BINDING_ID", str(binding.id))
    monkeypatch.setattr(settings, "TEXTBOOK_CONTENTS_SOURCE_DIR", tmp_path)
    monkeypatch.setattr(settings, "TEXTBOOK_DAILY_MODEL_CALL_LIMIT", 3)
    with pymupdf.open() as synthetic:
        png = synthetic.new_page(width=50, height=50).get_pixmap().tobytes("png")
    # Synthetic pages keep the network-free gateway test self-contained in CI.
    contents = tuple(
        (f"{v.id}_{page}.png", png) for v in load_catalog().volumes for page in v.contents_pdf_pages
    )
    monkeypatch.setattr(classifier, "_contents_images", lambda _: contents)
    return binding


def _result(*links):
    return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({
        "outcome": "linked", "links": list(links), "reason": None,
    })}}]})


def _link(node="selective-1:2.2", role="primary"):
    return {"node_id": node, "evidence_field": "stem_text", "scope_key": "whole",
            "role": role, "evidence": "椭圆"}


def _gateway(factory, transport):
    return ModelProviderHttpGateway(
        resolver=_StaticResolver(), transport=httpx.MockTransport(transport),
        runtime_session_factory=factory, enable_fallback=True,
    )


async def _new_batch(client, questions, key="fixture"):
    result = await client.post(BATCHES, json={
        "question_ids": [str(q.id) for q in questions], "idempotency_key": key,
    })
    assert result.status_code == 202, result.text
    return result.json()


async def test_batch_pause_resume_idempotency_and_request_body(configured, client, db_session, sync_session_factory):
    question = await _orphan(db_session)
    preview = await client.post(f"{BATCHES}/preview", json={"question_ids": [str(question.id)]})
    assert preview.json()["max_model_calls"] == 1
    assert preview.json()["daily_calls_remaining"] == 3
    batch = await _new_batch(client, [question])
    assert batch["counts"] == {"queued": 1} and not batch["reused"]
    reused = await _new_batch(client, [question])
    assert reused["reused"] and reused["batch_id"] == batch["batch_id"]
    denied = await client.post(BATCHES, json={"question_ids": [str(uuid.uuid4())], "idempotency_key": "fixture"})
    assert denied.status_code == 409

    asked = []

    async def transport(request):
        body = json.loads(request.content)
        asked.append(body)
        assert request.url.host == "textbook-vision.example.invalid"
        assert request.headers["authorization"] == "Bearer fixture-only"
        assert body["response_format"] == {"type": "json_object"}
        assert body["max_tokens"] == 4096
        messages = body["messages"]
        attachments = [x for x in messages[1]["content"] if x["type"] == "image_url"]
        assert len(attachments) == 12
        for image in attachments:
            url = image["image_url"]["url"]
            assert url.startswith("data:image/png;base64,")
            assert base64.b64decode(url.split(",", 1)[1]).startswith(b"\x89PNG")
        tree = json.loads(messages[1]["content"][0]["text"])
        assert len(tree["tree"]) == 134
        assert set(tree["tree"][0]) == {"id", "parent_id", "type", "title"}
        assert "椭圆" in messages[1]["content"][-1]["text"]
        assert "fixture-only" not in str(messages) and str(question.id) not in str(messages)
        return _result(_link(), _link("required-2:8.2", "supporting"))

    gateway = _gateway(sync_session_factory, transport)
    path = f"{BATCHES}/{batch['batch_id']}"
    assert (await client.put(f"{path}/pause", json={"paused": True})).json()["state"] == "paused"
    assert await classifier.run_tick(db_session, gateway=gateway) == "idle"
    assert not asked
    assert (await client.put(f"{path}/pause", json={"paused": False})).json()["state"] == "running"
    assert await classifier.run_tick(db_session, gateway=gateway) == "linked"
    assert len(asked) == 1
    assert (await client.get(path)).json()["counts"] == {"linked": 1}
    list_result = await client.get("/api/v1/questions", params=[
        ("textbook_node", "selective-1:2.2"), ("textbook_node", "required-2:8.2"),
        ("textbook_scope", "supporting"),
    ])
    assert list_result.json()["total"] == 1
    detail = await client.get(f"/api/v1/questions/{question.id}")
    assert detail.json()["textbook"]["source"] == "ai"
    assert (await _new_batch(client, [question], "another-key"))["queued_count"] == 0
    assert await classifier.run_tick(db_session, gateway=gateway) == "idle"
    assert len(asked) == 1


async def test_timeout_never_resends_and_deleting_question_does_not_free_budget(
    configured, client, db_session, sync_session_factory, monkeypatch,
):
    monkeypatch.setattr(settings, "TEXTBOOK_DAILY_MODEL_CALL_LIMIT", 1)
    q1, q2 = [await _orphan(db_session) for _ in range(2)]
    await _new_batch(client, [q1])
    await _new_batch(client, [q2], "waiting")
    sent = []

    async def transport(request):
        sent.append(request)
        raise httpx.ReadTimeout("receipt not known", request=request)

    gateway = _gateway(sync_session_factory, transport)
    assert await classifier.run_tick(db_session, gateway=gateway) == "unknown"
    await db_session.execute(delete(Question).where(Question.id == q1.id))
    await db_session.commit()
    assert await classifier.run_tick(db_session, gateway=gateway) == "idle"
    assert len(sent) == 1
    receipt = await db_session.scalar(select(TextbookJob).where(TextbookJob.state == "unknown"))
    assert receipt.question_id is None and receipt.send_reserved_at is not None
    assert await jobs.reserved_calls(db_session) == 1


async def test_worker_recovery_claims_only_unreserved_receipts(configured, client, db_session):
    q1, q2 = [await _orphan(db_session) for _ in range(2)]
    await _new_batch(client, [q1, q2])
    first = await jobs.claim(db_session)
    assert first is not None
    async with TestSessionLocal() as concurrent:
        assert await jobs.claim(concurrent) is None
    await db_session.execute(update(TextbookJob).where(TextbookJob.id == first[0]).values(
        lease_expires_at=jobs.now() - timedelta(seconds=1),
    ))
    await db_session.commit()
    second = await jobs.claim(db_session)
    assert second[0] == first[0] and second[1] != first[1]
    await db_session.execute(update(TextbookJob).where(TextbookJob.id == first[0]).values(
        lease_expires_at=jobs.now() - timedelta(seconds=1), send_reserved_at=jobs.now(),
    ))
    await db_session.commit()
    last = await jobs.claim(db_session)
    assert last[0] != first[0]
    assert (await db_session.get(TextbookJob, first[0], populate_existing=True)).state == "unknown"


async def test_concurrent_edit_keeps_association_and_refuses_stale_job(
    configured, client, db_session, sync_session_factory, monkeypatch,
):
    question = await _orphan(db_session)
    qid, version = question.id, question.version
    await _new_batch(client, [question])
    monkeypatch.setattr("app.api.questions._dispatch_vector_refresh", lambda _: True)

    entered = asyncio.Event()
    proceed = asyncio.Event()

    async def transport(_request):
        entered.set()
        await proceed.wait()
        return _result(_link())

    gateway = _gateway(sync_session_factory, transport)
    work = asyncio.create_task(classifier.run_tick(db_session, gateway=gateway))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        root = f"/api/v1/questions/{qid}"
        response = await client.put(root + "/textbook", json={
            "version": version, "catalog_version": classifier.CATALOG_VERSION,
            "revision": 0, "action": "replace",
            "links": [{"node_id": "selective-1:2.1", "role": "primary", "evidence": "已人工核对"}],
        })
        assert response.status_code == 200, response.text
        changed = await client.patch(root, json={"version": version, "stem_text": "轮换题干"})
        assert changed.status_code == 200, changed.text
    finally:
        proceed.set()
    assert await asyncio.wait_for(work, timeout=8) == "superseded"
    view = (await client.get(root)).json()["textbook"]
    assert view["source"] == "manual" and view["links"][0]["node_id"] == "selective-1:2.1"
    assert (await client.get("/api/v1/questions", params={"textbook_node": "selective-1:2.1"})).json()["total"] == 1


async def test_incremental_outbox_duplicate_and_rollback(configured, db_session, sync_session_factory, monkeypatch):
    monkeypatch.setattr(settings, "TEXTBOOK_AUTO_LINK_ON_PUBLISH", True)
    committed = await _orphan(db_session)
    rollback = await _orphan(db_session)
    with sync_session_factory() as local:
        q = local.get(Question, committed.id)
        jobs.enqueue_on_publish_sync(local, q)
        jobs.enqueue_on_publish_sync(local, q)
        local.commit()
        jobs.enqueue_on_publish_sync(local, local.get(Question, rollback.id))
        local.rollback()
    rows = (await db_session.scalars(select(TextbookJob))).all()
    assert len(rows) == 1 and rows[0].question_id == committed.id and rows[0].batch_id is None


async def test_no_model_calls_when_budget_zero(configured, client, db_session, sync_session_factory, monkeypatch):
    monkeypatch.setattr(settings, "TEXTBOOK_DAILY_MODEL_CALL_LIMIT", 0)
    q = await _orphan(db_session)
    assert (await _new_batch(client, [q]))["counts"] == {"queued": 1}

    def transport(_request):
        pytest.fail("zero model budget must not contact provider")

    assert await classifier.run_tick(db_session, gateway=_gateway(sync_session_factory, transport)) == "idle"


async def test_admin_only_batch_endpoints(configured, client, db_session, monkeypatch):
    from app.api.dependencies import Identity, UserRole, get_current_identity
    from app.main import app

    q = await _orphan(db_session)
    batch = await _new_batch(client, [q])
    path = f"{BATCHES}/{batch['batch_id']}"
    monkeypatch.setitem(app.dependency_overrides, get_current_identity,
                        lambda: Identity(user_id=USER_ID, role=UserRole.user))
    for result in [
        await client.post(f"{BATCHES}/preview", json={"question_ids": [str(q.id)]}),
        await client.post(BATCHES, json={"question_ids": [str(q.id)], "idempotency_key": "notadmin"}),
        await client.get(path),
        await client.put(f"{path}/pause", json={"paused": True}),
    ]:
        assert result.status_code == 403


async def test_classifier_does_not_publish_fabricated_chapter(configured, client, db_session, sync_session_factory):
    q = await _orphan(db_session)
    batch = await _new_batch(client, [q])

    def transport(_request):
        return _result(_link("selective-1:2"))  # chapter, not a leaf

    assert await classifier.run_tick(db_session, gateway=_gateway(sync_session_factory, transport)) == "failed"
    assert (await client.get(f"{BATCHES}/{batch['batch_id']}")).json()["counts"] == {"failed": 1}
    assert (await client.get(f"/api/v1/questions/{q.id}")).json()["textbook"]["state"] == "unlinked"


@pytest.mark.parametrize("commit", [True, False])
async def test_real_publication_creates_outbox_atomically(configured, db_session, sync_session_factory, monkeypatch, commit):
    from tests.test_import_metadata_analysis import _publish, _publish_fixture

    monkeypatch.setattr(settings, "TEXTBOOK_AUTO_LINK_ON_PUBLISH", True)
    with sync_session_factory() as local:
        _, paper, job, candidate = _publish_fixture(local, selection={})
        publication = _publish(local, paper=paper, job=job, candidate=candidate)
        assert publication.question_id is not None
        assert local.scalar(select(TextbookJob.id).where(
            TextbookJob.question_id == publication.question_id,
        )) is not None
        if commit:
            local.commit()
        else:
            local.rollback()
    result = await db_session.scalar(select(TextbookJob))
    assert (result is not None) == commit


@pytest.mark.parametrize("mode", ["length", "content_filter", "refusal", "tools", "multiple", "delta", "error"])
async def test_reject_incomplete_or_non_answer_provider_responses(mode):
    from types import SimpleNamespace

    response = json.loads(_result(_link()).content)
    choice = response["choices"][0]
    if mode == "multiple":
        response["choices"].append(choice.copy())
    elif mode in {"length", "content_filter"}:
        choice["finish_reason"] = mode
    elif mode == "refusal":
        choice["message"]["refusal"] = "policy"
    elif mode == "tools":
        choice["message"]["tool_calls"] = [{"name": "unexpected"}]
    elif mode == "delta":
        choice["delta"] = {"content": "unexpected stream"}
    else:
        response["error"] = {"type": "unexpected"}
    job = SimpleNamespace(question_version=1, association_revision=0, catalog_version=classifier.CATALOG_VERSION)
    with pytest.raises(classifier.InputFailure, match="invalid_model_output"):
        classifier._parse(response, job)


async def test_legacy_option_key_is_preserved_but_unrelated_metadata_dropped():
    assert classifier._option_material({"options": [
        {"key": "A", "text": "椭圆", "storage_key": "private"},
    ]}) == [{"key": "A", "text": "椭圆"}]


@pytest.mark.parametrize("provisional", [True, False])
async def test_human_first_approval_queues_current_version_no_resubmit(
    configured, db_session, sync_session_factory, monkeypatch, provisional,
):
    from app.api.dependencies import Identity, UserRole
    from app.models import QuestionCandidate
    from app.models.question_candidate import CandidateStatus
    from app.services.questions.review import approve_candidate
    from tests.test_import_metadata_analysis import _publish, _publish_fixture

    monkeypatch.setattr(settings, "TEXTBOOK_AUTO_LINK_ON_PUBLISH", True)
    with sync_session_factory() as local:
        _, paper, job, candidate = _publish_fixture(local, selection={})
        cid = candidate.id
        if provisional:
            _publish(local, paper=paper, job=job, candidate=candidate, link_relation=True, kind="provisional")
        else:
            candidate.status = CandidateStatus.review_required
        local.commit()
    assert await db_session.scalar(select(TextbookJob)) is None
    current = await db_session.scalar(select(Question))
    candidate = await db_session.get(QuestionCandidate, cid)
    identity = Identity(user_id=USER_ID, role=UserRole.admin)
    question, _ = await approve_candidate(
        db_session, candidate=candidate, identity=identity, question_version=current.version if current else None,
    )
    await db_session.commit()
    task = await db_session.scalar(select(TextbookJob))
    assert task is not None and task.question_version == question.version
    # Editing/reapproving an already active question must neither invalidate nor create a new automatic job.
    await approve_candidate(db_session, candidate=candidate, identity=identity, question_version=question.version)
    await db_session.commit()
    assert len((await db_session.scalars(select(TextbookJob))).all()) == 1


async def test_whole_paper_review_queues_current_version(configured, db_session, sync_session_factory, monkeypatch):
    from app.services.questions.source_review import publish_approved_candidate
    from tests.test_import_metadata_analysis import _publish_fixture

    monkeypatch.setattr(settings, "TEXTBOOK_AUTO_LINK_ON_PUBLISH", True)
    with sync_session_factory() as local:
        _, _, job, candidate = _publish_fixture(local, selection={})
        candidate.reviewed_by = USER_ID
        candidate.split_evidence = {"human_approval": {"decision": "approve"}}
        question = publish_approved_candidate(local, job, candidate)
        local.commit()
        todo = local.scalar(select(TextbookJob).where(TextbookJob.question_id == question.id))
        assert todo is not None and todo.question_version == question.version


async def test_admin_retry_is_only_for_definitely_unsent_jobs(configured, client, db_session, sync_session_factory, monkeypatch):
    q = await _orphan(db_session)
    batch = await _new_batch(client, [q])
    path = f"{BATCHES}/{batch['batch_id']}/retry-unsent"
    get_source = classifier._contents_images

    def bad_source(_path):
        raise ValueError("non-matching directory hash")

    monkeypatch.setattr(classifier, "_contents_images", bad_source)
    assert await classifier.run_tick(db_session) == "contents_unavailable"
    assert (await client.post(path)).json()["retried_count"] == 1
    monkeypatch.setattr(classifier, "_contents_images", get_source)

    def transport(request):
        raise httpx.ReadTimeout("unknown", request=request)

    assert await classifier.run_tick(db_session, gateway=_gateway(sync_session_factory, transport)) == "unknown"
    assert (await client.post(path)).json()["retried_count"] == 0


async def test_never_treats_pdf_as_a_question_image():
    for mime in ("image/png", "image/jpeg", "image/webp"):
        assert not classifier._has_image_signature(mime, b"%PDF-1.7\\n...")
