"""B5: real HTTP/PG contracts for explicit, immutable import split selection."""

import copy
import asyncio
import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select, text

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.models import ImportBatch, ImportJob, ImportJobStatus, ModelBindingReference
from app.schemas.model_hub import LlmAnalyzerDraftCreate, ModelBindingActivateRequest
from app.services.settings.llm_bindings import (
    activate_llm_binding, create_llm_binding_draft, test_llm_binding as probe_binding,
)
from app.services.imports.submission import persist_zjw_discovered_papers
from app.services.imports.zjw_discovery import DiscoveredPaper
from app.tasks.discovery_tasks import get_zjw_discovery_dispatcher, run_zjw_discovery_worker
from app.utils.security import create_jwt_token
from tests.conftest import TestSessionLocal
from tests.test_import_file_api import _pdf
from tests.test_llm_bindings import FakeChatGateway, _seed_provider, _split_probe_payload

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("active_embedding_binding")]
ACTOR_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
ADMIN = Identity(user_id=ACTOR_ID, role=UserRole.admin)


def headers(role="admin"):
    return {"Authorization": f"Bearer {create_jwt_token(str(ACTOR_ID), role)}"}


@pytest.fixture(autouse=True)
def isolated_dispatch(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "LLM_IMPORT_SPLIT_ENABLED", True)
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", lambda *_: None)
    from app.main import app

    class Dispatcher:
        async def dispatch(self, *_):
            return "not-sent-to-celery"

    app.dependency_overrides[get_zjw_discovery_dispatcher] = Dispatcher
    yield
    app.dependency_overrides.pop(get_zjw_discovery_dispatcher, None)


async def analyzer(session, name="split-model", generation=0, old_id=None):
    provider = await _seed_provider(session, name=name)
    draft = await create_llm_binding_draft(
        session, purpose="llm_analyzer", actor=ADMIN,
        body=LlmAnalyzerDraftCreate(provider_id=provider.id, model_name=name),
    )
    await session.commit()
    await probe_binding(session, binding_id=draft.id, expected_version=draft.config_version,
                        actor=ADMIN, gateway=FakeChatGateway([_split_probe_payload()]))
    await session.run_sync(lambda db: activate_llm_binding(db, draft.id, actor=ADMIN,
        body=ModelBindingActivateRequest(version=draft.config_version,
            expected_generation=generation, expected_active_binding_id=old_id,
            idempotency_key=f"activate-{name}")))
    await session.commit()
    return draft


async def upload(client, *, content=None, role="admin", **fields):
    return await client.post("/api/v1/imports/file", headers=headers(role),
        files={"file": ("sample.pdf", content or _pdf("split-selection"), "application/pdf")},
        data=fields)


async def test_split_options_are_role_scoped_and_do_not_probe(unauthenticated_client, db_session):
    binding = await analyzer(db_session)
    regular = await unauthenticated_client.get("/api/v1/imports/split-options", headers=headers("user"))
    admin = await unauthenticated_client.get("/api/v1/imports/split-options", headers=headers())
    assert regular.status_code == admin.status_code == 200
    assert regular.json()["strategies"] == [{"value": "rule", "available": True, "reason_code": None}]
    assert regular.json()["analyzer"] is None
    assert admin.json()["analyzer"]["generation"] == 1
    assert admin.json()["analyzer"]["model_name"] == binding.model_name
    assert admin.json()["limits"]["job_units"] == 100000
    assert "llm.example" not in admin.text
    assert "test-llm-key" not in admin.text


@pytest.mark.parametrize("role,fields,status,code", [
    ("user", {"split_strategy": "llm", "llm_cost_acknowledged": "true", "expected_analyzer_generation": "1"}, 403, "PERMISSION_DENIED"),
    ("admin", {"split_strategy": "llm", "expected_analyzer_generation": "1"}, 422, "SPLIT_NOT_ALLOWED"),
    ("admin", {"split_strategy": "rule", "llm_cost_acknowledged": "true"}, 422, "SPLIT_NOT_ALLOWED"),
    ("admin", {"split_strategy": "rule", "expected_analyzer_generation": "1"}, 422, "SPLIT_NOT_ALLOWED"),
    ("admin", {"split_strategy": "llm", "llm_cost_acknowledged": "true", "expected_analyzer_generation": "0"}, 409, "VERSION_CONFLICT"),
])
async def test_selection_rejection_creates_no_jobs(unauthenticated_client, db_session, role, fields, status, code):
    await analyzer(db_session)
    response = await upload(unauthenticated_client, role=role, **fields)
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert await db_session.scalar(select(func.count()).select_from(ImportJob)) == 0
    assert await db_session.scalar(select(func.count()).select_from(ImportBatch)) == 0


async def test_missing_managed_analyzer_rejected_before_job_creation(unauthenticated_client, db_session):
    response = await upload(unauthenticated_client, split_strategy="llm", llm_cost_acknowledged="true", expected_analyzer_generation="0")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "LLM_SPLIT_UNAVAILABLE"
    assert await db_session.scalar(select(func.count()).select_from(ImportBatch)) == 0


async def test_default_rule_has_no_llm_snapshot_and_duplicate_keeps_actual_strategy(unauthenticated_client, db_session):
    content = _pdf("duplicate-strategy")
    first = await upload(unauthenticated_client, content=content, role="user")
    assert first.status_code == 202
    assert first.json()["split_strategy"] == "rule"
    original = await db_session.get(ImportJob, first.json()["job_id"])
    assert original.stage_inputs["split_config"] == {"strategy": "rule"}
    assert "llm_binding_snapshot" not in original.stage_inputs
    duplicate = await upload(unauthenticated_client, content=content, split_strategy="llm", llm_cost_acknowledged="true", expected_analyzer_generation="0")
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    assert duplicate.json()["split_strategy"] == "rule"


async def test_pdf_llm_snapshot_and_retry_are_immutable(unauthenticated_client, db_session):
    first_binding = await analyzer(db_session)
    response = await upload(unauthenticated_client, split_strategy="llm", llm_cost_acknowledged="true", expected_analyzer_generation="1")
    assert response.status_code == 202
    assert response.json()["split_strategy"] == "llm"
    job = await db_session.get(ImportJob, response.json()["job_id"])
    job_id = job.id
    frozen = copy.deepcopy(job.stage_inputs)
    assert frozen["split_config"]["llm_snapshot"]["binding_id"] == str(first_binding.id)
    assert frozen["llm_binding_snapshot"] == frozen["split_config"]["llm_snapshot"]
    assert "test-llm-key" not in str(frozen)
    references = list(await db_session.scalars(select(ModelBindingReference).where(ModelBindingReference.owner_id == job.id)))
    assert len(references) == 2
    job.status = ImportJobStatus.failed
    await db_session.commit()
    await analyzer(db_session, "new-model", generation=1, old_id=first_binding.id)
    denied = await unauthenticated_client.post(f"/api/v1/imports/{job_id}/retry", headers=headers(), json={"split_strategy": "rule"})
    assert denied.status_code == 422
    retried = await unauthenticated_client.post(f"/api/v1/imports/{job_id}/retry", headers=headers())
    assert retried.status_code == 202
    await db_session.refresh(job)
    assert job.stage_inputs == frozen
    assert retried.json()["split_model"] == "split-model"


async def test_zjw_children_keep_batch_snapshot_and_terminal_release_is_scoped(unauthenticated_client, db_session):
    first_binding = await analyzer(db_session)
    response = await unauthenticated_client.post("/api/v1/imports/zjw-batches", headers=headers(), json={
        "urls": "https://zujuan.xkw.com/gzsx/shijuan/950001p1.html",
        "split_strategy": "llm", "llm_cost_acknowledged": True, "expected_analyzer_generation": 1,
    })
    assert response.status_code == 202
    batch_id = uuid.UUID(response.json()["batch_id"])
    batch = await db_session.get(ImportBatch, batch_id)
    frozen = copy.deepcopy(batch.input_payload["split_config"])
    await analyzer(db_session, "second-model", generation=1, old_id=first_binding.id)

    async def forbidden_fetch(_url):
        raise AssertionError("detail-only discovery must not fetch a list page")

    await run_zjw_discovery_worker(batch_id, fetch=forbidden_fetch, session_factory=TestSessionLocal, dispatch=lambda _: None)
    await db_session.refresh(batch)
    assert batch.discovery_status.value == "completed"
    child = await db_session.scalar(select(ImportJob).where(ImportJob.batch_id == batch_id))
    assert child.stage_inputs["split_config"] == frozen
    refs = list(await db_session.scalars(select(ModelBindingReference).where(ModelBindingReference.binding_id == first_binding.id)))
    assert next(r for r in refs if r.owner_type == "import_batch").released_at is not None
    assert next(r for r in refs if r.owner_type == "import_job").released_at is None


async def test_explicit_llm_missing_snapshot_does_not_fall_back_on_discovery(unauthenticated_client, db_session):
    from app.models import ImportBatchDiscoveryStatus
    batch = ImportBatch(created_by=ACTOR_ID, source="zjw", discovery_status=ImportBatchDiscoveryStatus.running,
                        input_payload={"split_config": {"strategy": "llm"}})
    db_session.add(batch)
    await db_session.commit()
    from app.utils.errors import BusinessError
    with pytest.raises(BusinessError) as caught:
        await persist_zjw_discovered_papers(db_session, batch_id=batch.id, papers=[DiscoveredPaper(
            source_url="https://zujuan.xkw.com/gzsx/shijuan/950002p1.html",
            canonical_url="https://zujuan.xkw.com/gzsx/shijuan/950002p1.html", source_external_id="950002",
            source_title="test", discovered_from_url=None,
        )], normalized_subject="math", identity=ADMIN)
    assert caught.value.code.value == "LLM_SPLIT_UNAVAILABLE"


async def test_reprocess_default_rule_does_not_inherit_parent_llm_authorization(unauthenticated_client, db_session):
    await analyzer(db_session)
    response = await upload(unauthenticated_client, split_strategy="llm", llm_cost_acknowledged="true", expected_analyzer_generation="1")
    assert response.status_code == 202
    parent = await db_session.get(ImportJob, response.json()["job_id"])
    original = copy.deepcopy(parent.stage_inputs)
    parent.status = ImportJobStatus.failed
    await db_session.commit()
    rule = await unauthenticated_client.post(f"/api/v1/imports/{parent.id}/reprocess", headers=headers(), json={"mode": "reparse"})
    assert rule.status_code == 202
    assert rule.json()["split_strategy"] == "rule"
    child = await db_session.get(ImportJob, rule.json()["id"])
    assert "llm_binding_snapshot" not in child.stage_inputs
    child.status = ImportJobStatus.failed
    await db_session.commit()
    llm = await unauthenticated_client.post(f"/api/v1/imports/{parent.id}/reprocess", headers=headers(), json={
        "mode": "reparse", "split_strategy": "llm", "llm_cost_acknowledged": True, "expected_analyzer_generation": 1,
    })
    assert llm.status_code == 202
    assert llm.json()["split_strategy"] == "llm"
    await db_session.refresh(parent)
    assert parent.stage_inputs == original


async def test_delete_mixed_snapshot_job_does_not_lock_owner_before_configuration(unauthenticated_client, db_session):
    """A real second PG transaction must wait before taking the job/paper lock."""
    from app.services.imports.deletion import delete_import
    from app.services.settings.binding_references import lock_import_job_scope, lock_snapshot_scopes

    await analyzer(db_session)
    response = await upload(unauthenticated_client, split_strategy="llm", llm_cost_acknowledged="true", expected_analyzer_generation="1")
    job = await db_session.get(ImportJob, response.json()["job_id"])
    job_id = job.id
    snapshots = [job.stage_inputs[key] for key in ("embedding_binding_snapshot", "llm_binding_snapshot")]
    job.status = ImportJobStatus.failed
    await db_session.commit()
    pid = asyncio.Future()

    async def delete_in_another_transaction():
        async with TestSessionLocal() as deleting:
            pid.set_result(await deleting.scalar(text("SELECT pg_backend_pid()")))
            return await delete_import(deleting, job_id, actor=ADMIN)

    async with TestSessionLocal() as holding:
        await holding.run_sync(lambda db: lock_snapshot_scopes(db, snapshots))
        pending = asyncio.create_task(delete_in_another_transaction())
        try:
            deleting_pid = await asyncio.wait_for(pid, 3)
            async with TestSessionLocal() as observer:
                for _ in range(200):
                    if pending.done():
                        pending.result()
                        pytest.fail("delete completed despite held configuration locks")
                    if await observer.scalar(text("SELECT cardinality(pg_blocking_pids(:pid))"), {"pid": deleting_pid}):
                        break
                    await asyncio.sleep(0.01)
                else:
                    pytest.fail("delete did not wait on the held model configuration")
            # If deletion already holds the job lock, this closes the cycle.
            locked = await asyncio.wait_for(holding.run_sync(lambda db: lock_import_job_scope(db, job_id)), 4)
            assert locked.id == job_id
            await holding.commit()
            result = await asyncio.wait_for(pending, 4)
            assert result.deleted_jobs == 1
        finally:
            await holding.rollback()
            if not pending.done():
                pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


async def test_deleting_last_child_keeps_active_discovery_and_its_reference(unauthenticated_client, db_session):
    from app.services.imports.deletion import delete_import
    from app.models import ImportBatchDiscoveryStatus

    binding = await analyzer(db_session)
    response = await unauthenticated_client.post("/api/v1/imports/zjw-batches", headers=headers(), json={
        "urls": "https://zujuan.xkw.com/gzsx/shijuan/950005p1.html", "split_strategy": "llm",
        "llm_cost_acknowledged": True, "expected_analyzer_generation": 1,
    })
    batch_id = uuid.UUID(response.json()["batch_id"])
    batch = await db_session.get(ImportBatch, batch_id)
    batch.discovery_status = ImportBatchDiscoveryStatus.paused
    summary = await persist_zjw_discovered_papers(db_session, batch_id=batch_id,
        papers=[DiscoveredPaper(source_url="https://zujuan.xkw.com/gzsx/shijuan/950005p1.html",
            canonical_url="https://zujuan.xkw.com/gzsx/shijuan/950005p1.html", source_external_id="950005", source_title="test", discovered_from_url=None)],
        normalized_subject="math", identity=ADMIN)
    child = await db_session.get(ImportJob, summary.created_job_ids[0])
    child.status = ImportJobStatus.failed
    await db_session.commit()
    await delete_import(db_session, child.id, actor=ADMIN)
    assert await db_session.get(ImportBatch, batch_id, populate_existing=True) is not None
    reference = await db_session.scalar(select(ModelBindingReference).where(
        ModelBindingReference.owner_id == batch_id, ModelBindingReference.binding_id == binding.id))
    assert reference.released_at is None
    cancelled = await unauthenticated_client.post(f"/api/v1/imports/batches/{batch_id}/cancel-discovery", headers=headers())
    assert cancelled.status_code == 200
    await db_session.refresh(reference)
    assert reference.released_at is not None
