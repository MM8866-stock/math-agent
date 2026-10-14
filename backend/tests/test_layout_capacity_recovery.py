"""定位容量默认与显式恢复：真实 questionbank_test、合成源文件、外部全替身。"""

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import hashlib
import uuid

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool
from sqlalchemy.orm.attributes import flag_modified

from app.api.dependencies import Identity, UserRole
from app.clients.split_constants import LAYOUT_PURPOSE, QUESTION_SPLIT_PURPOSE, TEXT_PURPOSE, VISION_PURPOSE
from app.config import settings
from app.database import get_async_session
from app.models import AuditEvent, File, ImportJob, ImportJobStage, ImportJobStatus, ModelBinding, ModelBindingStatus, ModelProvider, ModelProviderRevision, PaperQuestion, ProcessingArtifact, QuestionCandidate
from app.schemas.layout_capacity import LayoutCapacityRecoveryRequest
from app.schemas.settings import LayoutCapacityVersionRequest, MetadataChatParameters, QuestionLayoutParameters, QuestionSplitDraftCreate, QuestionSplitParameters
from app.services.imports.control import retry_job
from app.services.imports.layout_capacity_recovery import RECOVERY_STATE, recover_layout_capacity
from app.services.imports.limits import MAX_LAYOUT_INPUT_CHARS
from app.services.imports.recognition import REUSE_POLICY, REUSE_VERSION, _binding_input_limit, _resolve_binding, describe_recognition_options, load_frozen_model
from app.services.imports.stages import layout
from app.services.imports.stages.mineru import run_mineru
from app.services.imports.stages.prepare_pdf import ImportStageSuperseded
from app.services.settings.layout_capacity import create_layout_capacity_version
from app.services.settings.model_bindings import activate_chat_binding, create_chat_binding_draft
from app.utils.errors import BusinessError, ErrorCode
from app.utils.security import create_jwt_token
from tests.conftest import TEST_DB_SYNC_URL, TestSessionLocal
from tests.mineru_region_fixtures import ADMIN, FakeMinerUClient, RecordingGateway, install_gateway, mineru_result, seed_region_job
from tests.test_crop_model_settings import CHAT_MODEL, _seed_provider


@pytest.fixture
def sessions(clean_business_tables):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


def seed_failure(sessions, tmp_path, monkeypatch, *, test_evidence=True):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    with sessions() as db:
        seeded = seed_region_job(db, settings.STORAGE_ROOT)
        job = db.get(ImportJob, seeded["job_id"])
        snapshot = deepcopy(job.stage_inputs["layout_binding"])
        binding = db.get(ModelBinding, uuid.UUID(snapshot["binding_id"]))
        binding.parameters = {**binding.parameters, "max_input_chars": 24000}
        snapshot.update(provider_id=str(binding.provider_id), request_parameters={
            key: value for key, value in binding.parameters.items()
            if key in {"max_input_chars", "max_output_tokens", "timeout_seconds", "supports_reasoning", "api_path"}
        })
        job.stage_inputs = {**job.stage_inputs, "layout_binding": snapshot, "reuse_policy": REUSE_POLICY,
                            "reuse_extraction_version": REUSE_VERSION, "recognition_mode": "mineru_llm", "review_mode": "manual"}
        # 合成探测审计替身，只有隔离测试库；生产不写 test_succeeded。
        revision = db.get(ModelProviderRevision, binding.provider_revision_id)
        revision.created_at = datetime.now(timezone.utc) - timedelta(minutes=2)
        if test_evidence:
            db.add_all([
                AuditEvent(entity_type="model_binding", entity_id=binding.id, action="model_binding.test_started",
                           actor_user_id=ADMIN.user_id, actor_role="admin", created_at=datetime.now(timezone.utc) - timedelta(minutes=1),
                           evidence={"status": "testing", "purpose": LAYOUT_PURPOSE,
                                     "provider_id": str(binding.provider_id), "model_name": binding.model_name}),
                AuditEvent(entity_type="model_binding", entity_id=binding.id, action="model_binding.test_succeeded",
                           actor_user_id=ADMIN.user_id, actor_role="admin", evidence={"status": "ready", "purpose": LAYOUT_PURPOSE,
                           "provider_id": str(binding.provider_id), "model_name": binding.model_name}),
            ])
        db.commit()
        result = mineru_result(tmp_path)
        document = json.loads(result.raw_json_paths[0].read_text())
        for page in document["pdf_info"]:
            for block in page["para_blocks"]:
                block["lines"][0]["spans"][0]["content"] += "完整数学文本 $x^2$" * 2000
            page["preproc_blocks"] = deepcopy(page["para_blocks"])
        result.raw_json_paths[0].write_text(json.dumps(document, ensure_ascii=False))
        mineru = FakeMinerUClient(result)
        run_mineru(db, job.id, client=mineru)
        run_locating = layout.run_locating_questions
        run_locating(db, job.id)
        db.refresh(job)
        assert job.status == ImportJobStatus.failed and job.error_code == "REGION_LAYOUT_TOO_LARGE"
        assert job.stage_states["locating_questions"]["external_calls"] == 0
        assert gateway.label_calls == 0
        capacity_body = LayoutCapacityVersionRequest(version=binding.config_version, expected_max_input_chars=24000, operation_id=uuid.uuid4())
        source_sha = job.stage_outputs["preparing_pdf"]["checksum"]
        frozen = deepcopy(job.stage_inputs)
    return seeded, gateway, mineru, capacity_body, source_sha, frozen


async def clone_and_activate(binding_id, body):
    async with TestSessionLocal() as db:
        clone = await create_layout_capacity_version(db, binding_id=binding_id, body=body, actor=ADMIN)
        await activate_chat_binding(db, binding_id=clone.id, expected_version=clone.config_version, actor=ADMIN)
        return clone


def recovery_body(frozen, capacity_body, source_sha, clone):
    return LayoutCapacityRecoveryRequest(
        operation_id=uuid.uuid4(), expected_source_sha256=source_sha,
        expected_binding_id=uuid.UUID(frozen["layout_binding"]["binding_id"]),
        expected_config_version=capacity_body.version, expected_max_input_chars=24000,
        target_binding_id=clone.id, target_config_version=clone.config_version,
    )


async def recover(job_id, body, actor=ADMIN):
    async with TestSessionLocal() as db:
        return await recover_layout_capacity(db, job_id=job_id, body=body, actor=actor)


def prepare_recovery(sessions, tmp_path, monkeypatch):
    seeded, gateway, mineru, capacity, sha, frozen = seed_failure(sessions, tmp_path, monkeypatch)
    clone = asyncio.run(clone_and_activate(uuid.UUID(frozen["layout_binding"]["binding_id"]), capacity))
    body = recovery_body(frozen, capacity, sha, clone)
    return seeded, gateway, mineru, capacity, frozen, clone, body


async def post(path, body, role="admin"):
    from app.main import app

    async def session():
        async with TestSessionLocal() as db:
            yield db
            await db.commit()
    app.dependency_overrides[get_async_session] = session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            headers = {} if role is None else {"Authorization": f"Bearer {create_jwt_token(str(ADMIN.user_id), role)}"}
            return await http.post(path, json=body, headers=headers)
    finally:
        app.dependency_overrides.clear()


def test_defaults_explicit_limits_and_historical_fallback():
    assert QuestionLayoutParameters().max_input_chars == MAX_LAYOUT_INPUT_CHARS
    assert QuestionSplitParameters().max_input_chars == 24000
    assert MetadataChatParameters().max_input_chars == 64000
    assert QuestionLayoutParameters(max_input_chars=17000).max_input_chars == 17000
    assert _binding_input_limit({}, dedicated_layout=True) == MAX_LAYOUT_INPUT_CHARS
    assert _binding_input_limit({}, dedicated_layout=False) == 24000
    assert _binding_input_limit({}, dedicated_layout=True, frozen=True) == 24000
    assert _binding_input_limit({"max_input_chars": 12000}, dedicated_layout=True, frozen=True) == 12000


@pytest.mark.parametrize("purpose,explicit,expected", [
    (LAYOUT_PURPOSE, None, MAX_LAYOUT_INPUT_CHARS), (LAYOUT_PURPOSE, 12000, 12000),
    (QUESTION_SPLIT_PURPOSE, None, 24000), (TEXT_PURPOSE, None, 24000), (VISION_PURPOSE, None, 24000),
])
async def test_direct_service_draft_defaults(sessions, purpose, explicit, expected):
    async with TestSessionLocal() as db:
        provider = await _seed_provider(db)
        parameters = {} if explicit is None else {"max_input_chars": explicit}
        body = QuestionSplitDraftCreate(provider_id=provider.id, model_name=CHAT_MODEL, parameters=parameters)
        if explicit is not None:
            with pytest.raises(BusinessError, match="process-policies"):
                await create_chat_binding_draft(db, purpose=purpose, actor=ADMIN, body=body)
        else:
            response = await create_chat_binding_draft(db, purpose=purpose, actor=ADMIN, body=body)
            assert response.parameters.api_path == "/chat/completions"
            stored = await db.get(ModelBinding, response.id)
            assert stored.parameters == {"api_path": "/chat/completions"}
        await db.commit()


async def test_draft_api_default_explicit_and_options(sessions, monkeypatch):
    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    async with TestSessionLocal() as db:
        provider = await _seed_provider(db)
    path = f"/api/v1/settings/model-bindings/{LAYOUT_PURPOSE}/drafts"
    default = await post(path, {"provider_id": str(provider.id), "model_name": CHAT_MODEL})
    assert default.status_code == 201
    explicit = await post(path, {"provider_id": str(provider.id), "model_name": CHAT_MODEL, "parameters": {"max_input_chars": 12000}})
    assert explicit.status_code == 422 and "process-policies" in explicit.text
    async with TestSessionLocal() as db:
        binding = await db.get(ModelBinding, uuid.UUID(default.json()["id"]))
        binding.status = ModelBindingStatus.active
        await db.commit()
        options = await describe_recognition_options(db)
        assert options["pdf_upload_limits"]["max_layout_input_chars"] == MAX_LAYOUT_INPUT_CHARS
        frozen, _ = await _resolve_binding(db, LAYOUT_PURPOSE, images=False)
        assert frozen["request_parameters"]["max_input_chars"] == MAX_LAYOUT_INPUT_CHARS


def test_recovery_complete_flow_idempotent_audit_and_no_ocr_or_approval(sessions, tmp_path, monkeypatch):
    seeded, gateway, mineru, capacity, frozen, clone, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    job_id = seeded["job_id"]
    with sessions() as db:
        source = db.get(ModelBinding, body.expected_binding_id)
        target = db.get(ModelBinding, clone.id)
        assert source.parameters["max_input_chars"] == 24000
        assert target.parameters == {**source.parameters, "max_input_chars": MAX_LAYOUT_INPUT_CHARS}
        assert (target.provider_id, target.provider_revision_id, target.model_name) == (source.provider_id, source.provider_revision_id, source.model_name)
        job = db.get(ImportJob, job_id)
        before_outputs, before_states = deepcopy(job.stage_outputs), deepcopy(job.stage_states)
        artifacts = [(a.id, a.checksum) for a in db.scalars(select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job_id))]
        assert load_frozen_model(db, frozen["layout_binding"], images=False).max_input_chars == 24000
    first, dispatch = asyncio.run(recover(job_id, body))
    assert dispatch and first.current_stage == ImportJobStage.locating_questions
    second, dispatch = asyncio.run(recover(job_id, body))
    assert not dispatch and second.status == ImportJobStatus.queued
    with sessions() as db:
        job = db.get(ImportJob, job_id)
        assert job.stage_outputs == before_outputs
        assert {k: v for k, v in job.stage_states.items() if k != RECOVERY_STATE} == before_states
        assert {k: v for k, v in job.stage_inputs.items() if k != "layout_binding"} == {k: v for k, v in frozen.items() if k != "layout_binding"}
        assert job.stage_inputs["layout_config"]["budgets"]["label_attempts"] == 3
        assert job.stage_states[RECOVERY_STATE]["payload_chars"] > 24000
        audit = db.scalar(select(AuditEvent).where(AuditEvent.action == "import.layout_capacity_recovered"))
        assert audit.actor_user_id == ADMIN.user_id and audit.changes["layout_binding"]["old"] == frozen["layout_binding"]
        assert not list(db.scalars(select(AuditEvent).where(AuditEvent.entity_id == clone.id, AuditEvent.action == "model_binding.test_succeeded")))
        assert [(a.id, a.checksum) for a in db.scalars(select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job_id))] == artifacts
        layout.run_locating_questions(db, job_id)
        db.refresh(job)
        assert job.status == ImportJobStatus.awaiting_region_review, job.error_detail
        assert not job.stage_outputs["regions"].get("confirmed_revision")
        assert job.stage_states[RECOVERY_STATE]["used_calls"] == 1
        assert job.stage_outputs["preparing_pdf"] == before_outputs["preparing_pdf"]
        assert job.stage_states["mineru"] == before_states["mineru"]
        assert not list(db.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job_id)))
        assert len(list(db.scalars(select(PaperQuestion).where(PaperQuestion.paper_id == seeded["paper_id"])))) == 2
        with pytest.raises(ImportStageSuperseded):
            layout.run_locating_questions(db, job_id)
    assert gateway.label_calls == 1 and gateway.vision_calls == 0 and gateway.embed_calls == 0
    assert mineru.submit_calls == 1 and mineru.poll_calls == 1
    _, dispatch = asyncio.run(recover(job_id, body))
    assert not dispatch
    async def repeated_clone():
        async with TestSessionLocal() as db:
            return await create_layout_capacity_version(db, binding_id=body.expected_binding_id, body=capacity, actor=ADMIN)
    assert asyncio.run(repeated_clone()).id == clone.id


@pytest.mark.parametrize("outcome", ["success", "timeout"])
def test_recovery_after_five_zero_call_failures_has_one_independent_call(sessions, tmp_path, monkeypatch, outcome):
    seeded, gateway, mineru, capacity, sha, frozen = seed_failure(sessions, tmp_path, monkeypatch)
    job_id = seeded["job_id"]

    async def ordinary_retry():
        async with TestSessionLocal() as db:
            return await retry_job(db, job_id=job_id, identity=ADMIN)

    for expected_attempts in range(2, 6):
        asyncio.run(ordinary_retry())
        with sessions() as db:
            layout.run_locating_questions(db, job_id)
            job = db.get(ImportJob, job_id)
            assert job.error_code == "REGION_LAYOUT_TOO_LARGE"
            assert job.stage_states["locating_questions"]["label_attempts"] == expected_attempts
            assert job.stage_states["locating_questions"]["external_calls"] == 0
    assert gateway.label_calls == 0
    clone = asyncio.run(clone_and_activate(uuid.UUID(frozen["layout_binding"]["binding_id"]), capacity))
    body = recovery_body(frozen, capacity, sha, clone)
    asyncio.run(recover(job_id, body))
    original_request = layout._request_labels
    calls = []

    async def request(*args, **kwargs):
        calls.append(1)
        with sessions() as observer:
            assert observer.get(ImportJob, job_id).stage_states[RECOVERY_STATE]["used_calls"] == 1
        if outcome == "timeout":
            raise TimeoutError("single authorized request timed out")
        return await original_request(*args, **kwargs)

    monkeypatch.setattr(layout, "_request_labels", request)
    with sessions() as db:
        layout.run_locating_questions(db, job_id)
        job = db.get(ImportJob, job_id)
        marker = job.stage_states[RECOVERY_STATE]
        assert marker["used_calls"] == 1
        assert marker["before_locating_state"]["label_attempts"] == 5
        assert job.stage_states["locating_questions"]["label_attempts"] == 6
        audit = db.scalar(select(AuditEvent).where(AuditEvent.action == "import.layout_capacity_recovered"))
        assert audit.evidence["before_locating_state"]["label_attempts"] == 5
        if outcome == "success":
            assert job.status == ImportJobStatus.awaiting_region_review
            assert not job.stage_outputs["regions"].get("confirmed_revision")
            with pytest.raises(ImportStageSuperseded):
                layout.run_locating_questions(db, job_id)
        else:
            assert job.status == ImportJobStatus.failed
            layout.run_locating_questions(db, job_id)
    if outcome == "timeout":
        asyncio.run(ordinary_retry())
        with sessions() as db:
            layout.run_locating_questions(db, job_id)
            assert db.get(ImportJob, job_id).stage_states[RECOVERY_STATE]["used_calls"] == 1
    _, dispatch = asyncio.run(recover(job_id, body))
    assert not dispatch and len(calls) == 1
    assert mineru.submit_calls == 1 and gateway.vision_calls == 0


@pytest.mark.parametrize("change", ["source", "binding", "version", "limit", "operation"])
def test_recovery_stale_parameters_and_operation_id_conflicts(sessions, tmp_path, monkeypatch, change):
    seeded, _, _, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    field, value = {"source": ("expected_source_sha256", "0" * 64), "binding": ("expected_binding_id", uuid.uuid4()),
                    "version": ("expected_config_version", 1), "limit": ("expected_max_input_chars", 1000),
                    "operation": ("operation_id", uuid.uuid4())}[change]
    if change == "operation":
        asyncio.run(recover(seeded["job_id"], body))
    stale = body.model_copy(update={field: value})
    with pytest.raises(BusinessError) as error:
        asyncio.run(recover(seeded["job_id"], stale))
    assert error.value.code == ErrorCode.VERSION_CONFLICT


@pytest.mark.parametrize("change", ["status", "stage", "error", "calls", "reuse", "shared", "regions", "cancel", "candidate"])
def test_recovery_wrong_state_rejected(sessions, tmp_path, monkeypatch, change):
    seeded, _, _, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    with sessions() as db:
        job = db.get(ImportJob, seeded["job_id"])
        if change == "status":
            job.status = ImportJobStatus.running
        elif change == "stage":
            job.current_stage = ImportJobStage.extracting_questions
        elif change == "error":
            job.error_code = "REGION_LABELS_INVALID"
        elif change == "calls":
            job.stage_states = {**job.stage_states, "locating_questions": {**job.stage_states["locating_questions"], "external_calls": 1}}
        elif change == "reuse":
            job.stage_inputs = {**job.stage_inputs, "reuse_policy": "old"}
        elif change == "shared":
            job.stage_inputs = {**job.stage_inputs, "layout_binding": {**job.stage_inputs["layout_binding"], "shared_from": QUESTION_SPLIT_PURPOSE}}
        elif change == "regions":
            job.stage_outputs = {**job.stage_outputs, "regions": {"confirmed_revision": 1}}
        elif change == "cancel":
            job.cancel_requested = True
        elif change == "candidate":
            db.add(QuestionCandidate(import_job_id=job.id, source_order=1, question_type="subjective", stem_text="已审材料", content_fingerprint="f" * 64))
        db.commit()
    with pytest.raises(BusinessError) as error:
        asyncio.run(recover(seeded["job_id"], body))
    # 未知/损坏的复用标记现在由版本解析器显式拒绝（不再静默落入"状态不符"分支）。
    assert error.value.code in {ErrorCode.VERSION_CONFLICT, ErrorCode.VALIDATION_ERROR}


@pytest.mark.parametrize("kind", ["pdf", "layout", "fingerprint"])
def test_source_integrity_rejected_without_mutation(sessions, tmp_path, monkeypatch, kind):
    seeded, _, _, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    with sessions() as db:
        job = db.get(ImportJob, seeded["job_id"])
        if kind == "fingerprint":
            job.stage_states = {**job.stage_states, "mineru": {**job.stage_states["mineru"], "mineru_fingerprint": "changed"}}
            db.commit()
        else:
            if kind == "pdf":
                artifact_id = job.stage_outputs["preparing_pdf"]["artifact_id"]
            else:
                artifact_id = next(str(a.id) for a in db.scalars(select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job.id)) if (a.artifact_metadata or {}).get("relative_path", "").endswith("layout.json"))
            artifact = db.get(ProcessingArtifact, uuid.UUID(artifact_id))
            record = db.get(File, artifact.file_id)
            (settings.STORAGE_ROOT / record.storage_key).write_bytes(b"changed")
    with pytest.raises(BusinessError):
        asyncio.run(recover(seeded["job_id"], body))
    with sessions() as db:
        assert RECOVERY_STATE not in db.get(ImportJob, seeded["job_id"]).stage_states


@pytest.mark.parametrize("failure", ["timeout", "invalid"])
def test_one_call_failure_duplicate_retry_and_expired_lease_never_resend(sessions, tmp_path, monkeypatch, failure):
    seeded, _, _, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    asyncio.run(recover(seeded["job_id"], body))
    calls = []
    async def fake(*args, **kwargs):
        with sessions() as observer:
            job = observer.get(ImportJob, seeded["job_id"])
            assert job.stage_states[RECOVERY_STATE]["used_calls"] == 1
            assert job.stage_states["locating_questions"]["external_calls"] == 1
        calls.append(1)
        if failure == "timeout":
            raise TimeoutError("do not disclose endpoint")
        return {"schema_version": "wrong", "labels": []}
    monkeypatch.setattr(layout, "_request_labels", fake)
    with sessions() as db:
        layout.run_locating_questions(db, seeded["job_id"])
        job = db.get(ImportJob, seeded["job_id"])
        assert job.status == ImportJobStatus.failed and job.error_detail["retryable"] is False
        layout.run_locating_questions(db, job.id)
    assert len(calls) == 1
    async def ordinary_retry():
        async with TestSessionLocal() as db:
            return await retry_job(db, job_id=seeded["job_id"], identity=ADMIN)
    asyncio.run(ordinary_retry())
    with sessions() as db:
        layout.run_locating_questions(db, seeded["job_id"])
        job = db.get(ImportJob, seeded["job_id"])
        assert job.status == ImportJobStatus.failed and job.error_code == "REGION_LAYOUT_BUDGET"
        assert job.stage_states[RECOVERY_STATE]["used_calls"] == 1
    assert len(calls) == 1


def test_cancel_before_request_and_late_result_do_not_publish(sessions, tmp_path, monkeypatch):
    seeded, _, _, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    asyncio.run(recover(seeded["job_id"], body))
    with sessions() as worker:
        attempt = layout._claim(worker, seeded["job_id"])
        assert layout._claim(worker, seeded["job_id"]) is None
        with sessions() as cancel:
            job = cancel.get(ImportJob, seeded["job_id"])
            job.cancel_requested = True
            cancel.commit()
        with pytest.raises(ImportStageSuperseded):
            layout._call(attempt, lambda: pytest.fail("cancelled request sent"), db=worker)
        worker.rollback()
        assert worker.get(ImportJob, seeded["job_id"]).stage_states[RECOVERY_STATE]["used_calls"] == 0


def test_expired_reserved_attempt_cannot_reclaim_and_late_response_rejected(sessions, tmp_path, monkeypatch):
    seeded, _, _, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    asyncio.run(recover(seeded["job_id"], body))
    with sessions() as worker:
        attempt = layout._claim(worker, seeded["job_id"])
        job = worker.get(ImportJob, seeded["job_id"])
        marker = job.stage_states[RECOVERY_STATE]
        attempt["source_sha256"] = marker["source_sha256"]
        attempt["mineru_layout"] = {k: marker[k] for k in ("source_artifact_id", "artifact_hash", "artifact_sha256")}
        layout._reserve_label_call(worker, attempt)
        with sessions() as reaper:
            current = reaper.get(ImportJob, job.id)
            current.stage_states = {**current.stage_states, "locating_questions": {**current.stage_states["locating_questions"], "attempt_expires_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}}
            reaper.commit()
            assert layout._claim(reaper, job.id) is None
            assert reaper.get(ImportJob, job.id).status == ImportJobStatus.failed
        with pytest.raises(ImportStageSuperseded):
            layout._current_label_attempt(worker, attempt)
        with sessions() as check:
            assert not check.get(ImportJob, job.id).stage_outputs.get("regions")


async def test_services_reject_nonadmin_before_db_access():
    actor = Identity(user_id=uuid.uuid4(), role=UserRole.user)
    capacity = LayoutCapacityVersionRequest(version=1, expected_max_input_chars=24000, operation_id=uuid.uuid4())
    body = LayoutCapacityRecoveryRequest(operation_id=uuid.uuid4(), expected_source_sha256="0" * 64,
        expected_binding_id=uuid.uuid4(), expected_config_version=1, expected_max_input_chars=24000,
        target_binding_id=uuid.uuid4(), target_config_version=2)
    for coro in (create_layout_capacity_version(None, binding_id=uuid.uuid4(), body=capacity, actor=actor),
                 recover_layout_capacity(None, job_id=uuid.uuid4(), body=body, actor=actor)):
        with pytest.raises(BusinessError) as error:
            await coro
        assert error.value.code == ErrorCode.PERMISSION_DENIED


@pytest.mark.parametrize("role,code", [(None, 401), ("user", 403)])
async def test_api_denies_unprivileged_operations(sessions, monkeypatch, role, code):
    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    capacity = LayoutCapacityVersionRequest(version=1, expected_max_input_chars=24000, operation_id=uuid.uuid4())
    body = LayoutCapacityRecoveryRequest(operation_id=uuid.uuid4(), expected_source_sha256="0" * 64,
        expected_binding_id=uuid.uuid4(), expected_config_version=1, expected_max_input_chars=24000,
        target_binding_id=uuid.uuid4(), target_config_version=2)
    first = await post(f"/api/v1/settings/model-bindings/{body.expected_binding_id}/layout-capacity-version", capacity.model_dump(mode="json"), role)
    second = await post(f"/api/v1/imports/{uuid.uuid4()}/layout-capacity-recovery", body.model_dump(mode="json"), role)
    assert first.status_code == code and second.status_code == code


def test_admin_api_clone_activate_recover_only_dispatches_once(sessions, tmp_path, monkeypatch):
    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    seeded, _, _, capacity, sha, frozen = seed_failure(sessions, tmp_path, monkeypatch)
    dispatches = []
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", lambda job_id: dispatches.append(job_id))
    source_id = uuid.UUID(frozen["layout_binding"]["binding_id"])
    response = asyncio.run(post(f"/api/v1/settings/model-bindings/{source_id}/layout-capacity-version", capacity.model_dump(mode="json")))
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "ready"
    clone_id, version = response.json()["id"], response.json()["config_version"]
    enabled = asyncio.run(post(f"/api/v1/settings/model-bindings/{clone_id}/activate", {"version": version}))
    assert enabled.status_code == 202 and enabled.json()["activated"] is True, enabled.text
    body = LayoutCapacityRecoveryRequest(operation_id=uuid.uuid4(), expected_source_sha256=sha,
        expected_binding_id=source_id, expected_config_version=capacity.version, expected_max_input_chars=24000,
        target_binding_id=uuid.UUID(clone_id), target_config_version=version)
    path = f"/api/v1/imports/{seeded['job_id']}/layout-capacity-recovery"
    first = asyncio.run(post(path, body.model_dump(mode="json")))
    repeat = asyncio.run(post(path, body.model_dump(mode="json")))
    assert first.status_code == 202 and first.json()["dispatched"] is True, first.text
    assert repeat.status_code == 202 and repeat.json()["dispatched"] is False
    assert dispatches == [str(seeded["job_id"])]


@pytest.mark.parametrize("reason", ["no_test", "provider_changed", "stale_version", "wrong_purpose"])
def test_capacity_clone_requires_genuine_same_revision_evidence(sessions, tmp_path, monkeypatch, reason):
    seeded, _, _, capacity, _, frozen = seed_failure(sessions, tmp_path, monkeypatch, test_evidence=reason != "no_test")
    binding_id = uuid.UUID(frozen["layout_binding"]["binding_id"])
    with sessions() as db:
        binding = db.get(ModelBinding, binding_id)
        if reason == "provider_changed":
            db.get(ModelProvider, binding.provider_id).version += 1
        elif reason == "wrong_purpose":
            binding.purpose = "unsupported"
        db.commit()
    if reason == "stale_version":
        capacity = capacity.model_copy(update={"version": 1})
    with pytest.raises(BusinessError) as error:
        asyncio.run(clone_and_activate(binding_id, capacity))
    assert error.value.code == ErrorCode.VERSION_CONFLICT


def test_complete_payload_preserves_every_id_and_text_and_enforces_200000():
    from app.services.imports.stages.prepare_pdf import ImportStageError

    blocks = [{"id": f"page-{i}", "page_no": 1, "rect": [1, 2, 3, 4],
               "text": "完整公式 x²≤1" * 1000} for i in range(10)]
    with pytest.raises(ImportStageError, match="24000"):
        layout._label_blocks_payload(blocks, max_chars=24000)
    payload = json.loads(layout._label_blocks_payload(blocks, max_chars=MAX_LAYOUT_INPUT_CHARS))
    rows = payload["blocks"] if "columns" not in payload else [dict(zip(payload["columns"], row)) for row in payload["blocks"]]
    assert [(row["id"], row["text"]) for row in rows] == [(b["id"], b["text"]) for b in blocks]
    blocks[0]["text"] = "数学全文" * MAX_LAYOUT_INPUT_CHARS
    with pytest.raises(ImportStageError, match="200000"):
        layout._label_blocks_payload(blocks, max_chars=MAX_LAYOUT_INPUT_CHARS)


def test_plain_retry_keeps_24000_snapshot_and_does_not_ocr(sessions, tmp_path, monkeypatch):
    seeded, gateway, mineru, _, _, frozen = seed_failure(sessions, tmp_path, monkeypatch)
    async def retry():
        async with TestSessionLocal() as db:
            return await retry_job(db, job_id=seeded["job_id"], identity=ADMIN)
    asyncio.run(retry())
    with sessions() as db:
        job = db.get(ImportJob, seeded["job_id"])
        assert job.stage_inputs == frozen
        layout.run_locating_questions(db, job.id)
        db.refresh(job)
        assert job.error_code == "REGION_LAYOUT_TOO_LARGE"
        assert RECOVERY_STATE not in job.stage_states and gateway.label_calls == 0
        assert mineru.submit_calls == 1


def test_worker_release_preserves_recovery_reservation_and_blocks_late_publication(sessions, tmp_path, monkeypatch):
    from app.services.imports.worker_leases import release_attempt

    monkeypatch.setattr(layout, "attempt_owner", lambda: str(ADMIN.user_id))
    seeded, _, _, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    asyncio.run(recover(seeded["job_id"], body))
    with sessions() as worker:
        attempt = layout._claim(worker, seeded["job_id"])
        job = worker.get(ImportJob, seeded["job_id"])
        marker = job.stage_states[RECOVERY_STATE]
        attempt["source_sha256"] = marker["source_sha256"]
        attempt["mineru_layout"] = {k: marker[k] for k in ("source_artifact_id", "artifact_hash", "artifact_sha256")}
        layout._reserve_label_call(worker, attempt)
        with sessions() as reaper:
            current = reaper.get(ImportJob, job.id, with_for_update=True)
            assert release_attempt(current, current.stage_states["locating_questions"]["attempt_owner"], attempt["token"])
            reaper.commit()
            assert current.stage_states[RECOVERY_STATE]["used_calls"] == 1
            assert layout._claim(reaper, job.id) is None
        with pytest.raises(ImportStageSuperseded):
            layout._publish(worker, attempt, b"unused", marker["source_sha256"], {"questions": []})
        assert not worker.get(ImportJob, job.id).stage_outputs.get("regions")


def test_cancel_during_single_call_blocks_returned_labels(sessions, tmp_path, monkeypatch):
    seeded, gateway, _, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    asyncio.run(recover(seeded["job_id"], body))
    original = gateway.chat
    async def cancelling(**kwargs):
        with sessions() as cancel:
            job = cancel.get(ImportJob, seeded["job_id"])
            assert job.stage_states[RECOVERY_STATE]["used_calls"] == 1
            job.cancel_requested = True
            cancel.commit()
        return await original(**kwargs)
    monkeypatch.setattr(gateway, "chat", cancelling)
    with sessions() as worker:
        with pytest.raises(ImportStageSuperseded):
            layout.run_locating_questions(worker, seeded["job_id"])
        assert not worker.get(ImportJob, seeded["job_id"]).stage_outputs.get("regions")
    assert gateway.label_calls == 1


def test_capacity_version_stale_before_activation_is_rejected(sessions, tmp_path, monkeypatch):
    _, _, _, capacity, _, frozen = seed_failure(sessions, tmp_path, monkeypatch)
    async def create():
        async with TestSessionLocal() as db:
            return await create_layout_capacity_version(db, binding_id=uuid.UUID(frozen["layout_binding"]["binding_id"]), body=capacity, actor=ADMIN)
    clone = asyncio.run(create())
    with sessions() as db:
        binding = db.get(ModelBinding, clone.id)
        db.get(ModelProvider, binding.provider_id).version += 1
        db.commit()
    async def activate():
        async with TestSessionLocal() as db:
            await activate_chat_binding(db, binding_id=clone.id, expected_version=clone.config_version, actor=ADMIN)
    with pytest.raises(BusinessError) as error:
        asyncio.run(activate())
    assert error.value.code == ErrorCode.VERSION_CONFLICT


def test_clone_operation_id_cannot_be_reused_with_changed_request(sessions, tmp_path, monkeypatch):
    _, _, _, capacity, frozen, _, _ = prepare_recovery(sessions, tmp_path, monkeypatch)
    async def repeat():
        async with TestSessionLocal() as db:
            return await create_layout_capacity_version(db, binding_id=uuid.UUID(frozen["layout_binding"]["binding_id"]),
                body=capacity.model_copy(update={"expected_max_input_chars": 12000}), actor=ADMIN)
    with pytest.raises(BusinessError):
        asyncio.run(repeat())


def test_source_tampering_after_recovery_stops_before_call(sessions, tmp_path, monkeypatch):
    seeded, gateway, _, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    asyncio.run(recover(seeded["job_id"], body))
    with sessions() as db:
        job = db.get(ImportJob, seeded["job_id"])
        artifact = db.get(ProcessingArtifact, uuid.UUID(job.stage_outputs["preparing_pdf"]["artifact_id"]))
        record = db.get(File, artifact.file_id)
        (settings.STORAGE_ROOT / record.storage_key).write_bytes(b"source has changed")
        layout.run_locating_questions(db, job.id)
        db.refresh(job)
        assert job.status == ImportJobStatus.failed
        assert job.stage_states[RECOVERY_STATE]["used_calls"] == 0
    assert gateway.label_calls == 0


def test_automatic_job_recovery_stops_at_manual_crops_through_dispatcher(sessions, tmp_path, monkeypatch):
    from app.tasks.import_pipeline import dispatcher

    seeded, gateway, mineru, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    with sessions() as db:
        job = db.get(ImportJob, seeded["job_id"])
        job.stage_inputs = {**job.stage_inputs, "review_mode": "automatic"}
        frozen = deepcopy(job.stage_inputs)
        db.commit()
    asyncio.run(recover(seeded["job_id"], body))
    monkeypatch.setattr("app.services.imports.region_review_v2.auto_confirm_regions", lambda *args: pytest.fail("recovery auto-confirmed"))
    monkeypatch.setitem(dispatcher._RUNNERS, "mineru", lambda *args: pytest.fail("MinerU restarted"))
    monkeypatch.setitem(dispatcher._RUNNERS, "preparing_pdf", lambda *args: pytest.fail("PDF rebuilt"))
    with sessions() as db:
        dispatcher.run_import_job(db, seeded["job_id"])
        assert dispatcher.run_import_job(db, seeded["job_id"]) is False
        job = db.get(ImportJob, seeded["job_id"], populate_existing=True)
        assert job.status == ImportJobStatus.awaiting_region_review
        assert job.stage_states["awaiting_region_review"]["mode"] == "manual"
        assert job.stage_inputs["review_mode"] == frozen["review_mode"] == "automatic"
        assert not job.stage_outputs["regions"]["confirmed_revision"]
    assert gateway.label_calls == 1 and mineru.submit_calls == 1


@pytest.mark.parametrize("calls", [None, False, "0", -1])
def test_recovery_requires_strict_zero_calls(sessions, tmp_path, monkeypatch, calls):
    seeded, _, _, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    with sessions() as db:
        job = db.get(ImportJob, seeded["job_id"])
        job.stage_states = {**job.stage_states, "locating_questions": {**job.stage_states["locating_questions"], "external_calls": calls}}
        flag_modified(job, "stage_states")  # False == 0；仍须实际持久化错误类型。
        db.commit()
    with pytest.raises(BusinessError):
        asyncio.run(recover(seeded["job_id"], body))


@pytest.mark.parametrize("kind", ["state", "output", "artifact"])
def test_recovery_refuses_downstream_evidence_even_without_regions(sessions, tmp_path, monkeypatch, kind):
    seeded, _, _, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    with sessions() as db:
        job = db.get(ImportJob, seeded["job_id"])
        if kind == "state":
            job.stage_states = {**job.stage_states, "awaiting_region_review": {"status": "succeeded"}}
        elif kind == "output":
            job.stage_outputs = {**job.stage_outputs, "embedding": {"count": 1}}
        else:
            source = db.get(ProcessingArtifact, uuid.UUID(job.stage_outputs["preparing_pdf"]["artifact_id"]))
            db.add(ProcessingArtifact(import_job_id=job.id, file_id=source.file_id,
                stage=ImportJobStage.cropping_questions, artifact_type="question_crop_pdf", artifact_version="test"))
        db.commit()
    with pytest.raises(BusinessError):
        asyncio.run(recover(seeded["job_id"], body))


@pytest.mark.parametrize("change", ["parameters", "provider", "model", "inactive", "version"])
def test_recovery_target_must_be_exact_active_capacity_clone(sessions, tmp_path, monkeypatch, change):
    seeded, _, _, _, _, clone, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    with sessions() as db:
        binding = db.get(ModelBinding, clone.id)
        if change == "parameters":
            binding.parameters = {**binding.parameters, "timeout_seconds": 101}
        elif change == "provider":
            revision = db.get(ModelProviderRevision, binding.provider_revision_id)
            different = ModelProviderRevision(
                provider_id=revision.provider_id, provider_version=revision.provider_version + 1,
                provider_type=revision.provider_type, api_base_url=revision.api_base_url,
                api_key_ciphertext=revision.api_key_ciphertext, api_key_mask=revision.api_key_mask,
                created_by=ADMIN.user_id,
            )
            db.add(different)
            db.flush()
            binding.provider_revision_id = different.id
        elif change == "model":
            binding.model_name = "changed-model"
        elif change == "inactive":
            binding.is_enabled = False
        else:
            body = body.model_copy(update={"target_config_version": clone.config_version + 1})
        db.commit()
    with pytest.raises(BusinessError):
        asyncio.run(recover(seeded["job_id"], body))


@pytest.mark.parametrize("change", ["old_started", "old_succeeded", "no_started", "wrong_started", "wrong_succeeded"])
def test_test_audit_must_match_same_revision_lifecycle(sessions, tmp_path, monkeypatch, change):
    _, _, _, capacity, _, frozen = seed_failure(sessions, tmp_path, monkeypatch, test_evidence=False)
    binding_id = uuid.UUID(frozen["layout_binding"]["binding_id"])
    with sessions() as db:
        binding = db.get(ModelBinding, binding_id)
        revision = db.get(ModelProviderRevision, binding.provider_revision_id)
        started = AuditEvent(entity_type="model_binding", entity_id=binding_id, action="model_binding.test_started",
            actor_role="admin", actor_user_id=ADMIN.user_id, created_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            evidence={"status": "testing", "purpose": LAYOUT_PURPOSE, "provider_id": str(binding.provider_id), "model_name": binding.model_name})
        succeeded = AuditEvent(entity_type="model_binding", entity_id=binding_id, action="model_binding.test_succeeded",
            actor_role="admin", actor_user_id=ADMIN.user_id, created_at=datetime.now(timezone.utc),
            evidence={"status": "ready", "purpose": LAYOUT_PURPOSE, "provider_id": str(binding.provider_id), "model_name": binding.model_name})
        if change.startswith("old"):
            event = started if change == "old_started" else succeeded
            event.created_at = revision.created_at - timedelta(seconds=1)
        elif change.startswith("wrong"):
            event = started if change == "wrong_started" else succeeded
            event.evidence = {**event.evidence, "model_name": "other-model"}
        if change != "no_started":
            db.add(started)
        db.add(succeeded)
        db.commit()
    with pytest.raises(BusinessError):
        asyncio.run(clone_and_activate(binding_id, capacity))


def test_capacity_clone_operation_remains_consumed_after_version_deletion(sessions, tmp_path, monkeypatch):
    _, _, _, capacity, _, frozen = seed_failure(sessions, tmp_path, monkeypatch)
    binding_id = uuid.UUID(frozen["layout_binding"]["binding_id"])
    async def create():
        async with TestSessionLocal() as db:
            return await create_layout_capacity_version(db, binding_id=binding_id, body=capacity, actor=ADMIN)
    clone = asyncio.run(create())
    with sessions() as db:
        db.delete(db.get(ModelBinding, clone.id))
        db.commit()
    with pytest.raises(BusinessError, match="deleted"):
        asyncio.run(create())


def test_concurrent_clone_and_recovery_requests_are_idempotent(sessions, tmp_path, monkeypatch):
    seeded, _, _, capacity, sha, frozen = seed_failure(sessions, tmp_path, monkeypatch)
    source_id = uuid.UUID(frozen["layout_binding"]["binding_id"])
    async def concurrent_clones():
        async def create():
            async with TestSessionLocal() as db:
                return await create_layout_capacity_version(db, binding_id=source_id, body=capacity, actor=ADMIN)
        return await asyncio.gather(create(), create())
    clones = asyncio.run(concurrent_clones())
    assert clones[0].id == clones[1].id
    clone = asyncio.run(clone_and_activate(source_id, capacity))
    body = recovery_body(frozen, capacity, sha, clone)
    async def concurrent_recoveries():
        return await asyncio.gather(recover(seeded["job_id"], body), recover(seeded["job_id"], body))
    assert sorted(dispatch for _, dispatch in asyncio.run(concurrent_recoveries())) == [False, True]


def test_queue_failure_persists_operation_for_reconciliation_not_api_replay(sessions, tmp_path, monkeypatch):
    from app.tasks.parse_tasks import reconcile_import_jobs

    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    seeded, _, _, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    sends = []
    def unavailable(job_id):
        sends.append(job_id)
        raise RuntimeError("queue unavailable")
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", unavailable)
    path = f"/api/v1/imports/{seeded['job_id']}/layout-capacity-recovery"
    for _ in range(2):
        result = asyncio.run(post(path, body.model_dump(mode="json")))
        assert result.status_code == 202 and result.json()["dispatched"] is False
    assert len(sends) == 1
    # 不检查真实机器 worker 租约；只测隔离测试任务的持久排队对账。
    monkeypatch.setattr("app.services.imports.worker_leases.recover_dead_leases", lambda *args, **kwargs: 0)
    queued = []
    with sessions() as db:
        reconcile_import_jobs(db, dispatcher=queued.append, minimum_age_seconds=0)
        assert queued == [str(seeded["job_id"])]
        assert db.get(ImportJob, seeded["job_id"]).stage_states[RECOVERY_STATE]["used_calls"] == 0


@pytest.mark.parametrize("failure", ["timeout", "http_500", "http_429"])
def test_real_chat_gateway_has_one_transport_attempt_on_failure(sessions, tmp_path, monkeypatch, failure):
    import httpx
    from app.services.settings import model_providers
    from app.tasks.import_pipeline.dispatcher import run_import_job

    seeded, _, _, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    asyncio.run(recover(seeded["job_id"], body))
    calls = []
    async def target(*args, **kwargs):
        return object()
    async def record(*args, **kwargs):
        pass  # 禁止用量服务的默认会话工厂触碰业务库。
    async def transport(**kwargs):
        calls.append(1)
        with sessions() as db:
            assert db.get(ImportJob, seeded["job_id"]).stage_states[RECOVERY_STATE]["used_calls"] == 1
        if failure == "timeout":
            raise TimeoutError
        request = httpx.Request("POST", "https://model.invalid/v1/chat/completions")
        response = httpx.Response(500 if failure == "http_500" else 429, request=request)
        raise httpx.HTTPStatusError("synthetic", request=request, response=response)
    # 网关的热容量读取自建短同步事务；测试必须把它绑到隔离库，否则会读业务库、
    # 因找不到测试模型在出站前以 MODEL_NOT_CONFIGURED 失败（调用计数会变成 0）。
    gateway = model_providers.ModelProviderHttpGateway(runtime_session_factory=sessions)
    monkeypatch.setattr(model_providers, "validate_provider_target", target)
    monkeypatch.setattr(model_providers, "record_chat_attempt_async", record)
    monkeypatch.setattr(gateway, "_request_chat", transport)
    monkeypatch.setattr(layout, "get_model_http_gateway", lambda: gateway)
    with sessions() as db:
        assert run_import_job(db, seeded["job_id"]) is False
        assert run_import_job(db, seeded["job_id"]) is False
        assert db.get(ImportJob, seeded["job_id"]).status == ImportJobStatus.failed
    assert len(calls) == 1


@pytest.mark.parametrize("kind", ["markdown", "images", "missing_markdown"])
def test_recovery_checks_all_mineru_artifacts(sessions, tmp_path, monkeypatch, kind):
    seeded, gateway, _, _, _, _, body = prepare_recovery(sessions, tmp_path, monkeypatch)
    with sessions() as db:
        job = db.get(ImportJob, seeded["job_id"])
        refs = job.stage_states["mineru"]["artifact_ids"]
        if kind == "images":
            image_path = settings.STORAGE_ROOT / "mineru-test-image.png"
            image_path.write_bytes(b"original-image")
            image_file = File(storage_key=image_path.name, original_filename=image_path.name,
                mime_type="image/png", size_bytes=14, sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(), file_type="mineru_image")
            db.add(image_file)
            db.flush()
            image = ProcessingArtifact(import_job_id=job.id, file_id=image_file.id,
                stage=ImportJobStage.mineru, artifact_type="mineru_image", artifact_version="test",
                checksum=image_file.sha256)
            db.add(image)
            db.flush()
            refs = {**refs, "images": [str(image.id)]}
            job.stage_states = {**job.stage_states, "mineru": {**job.stage_states["mineru"], "artifact_ids": refs}}
            job.stage_outputs = {**job.stage_outputs, "mineru": refs}
            db.commit()
        if kind == "missing_markdown":
            refs = {**refs, "markdown": None}
            job.stage_states = {**job.stage_states, "mineru": {**job.stage_states["mineru"], "artifact_ids": refs}}
            job.stage_outputs = {**job.stage_outputs, "mineru": refs}
            db.commit()
        else:
            artifact_id = refs[kind][0] if kind == "images" else refs[kind]
            artifact = db.get(ProcessingArtifact, uuid.UUID(artifact_id))
            record = db.get(File, artifact.file_id)
            (settings.STORAGE_ROOT / record.storage_key).write_bytes(b"corrupted")
    with pytest.raises(BusinessError):
        asyncio.run(recover(seeded["job_id"], body))
    assert gateway.label_calls == 0
