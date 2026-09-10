from __future__ import annotations

import uuid
from datetime import datetime, timezone

from cryptography.fernet import Fernet
import pytest
from sqlalchemy import delete, func, select, update

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.models import (
    ImportBatch,
    File,
    ImportJob,
    ImportJobStatus,
    ModelBinding,
    ModelBindingReference,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
    ModelPurposeControl,
    Paper,
    ProcessingArtifact,
)
from app.services.imports.files import StoredUpload
from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot
from app.services.imports.submission import (
    LocalPdfMetadata,
    _create_duplicate_submission,
    _create_zjw_skip_job,
    _persist_zjw_paper,
    persist_local_pdf_submission,
)
from app.services.imports.zjw_discovery import DiscoveredPaper
from app.services.secrets import decrypt_secret, encrypt_secret
from app.services.settings.model_providers import (
    ProviderConnectionProbe,
    update_model_provider,
)
from app.schemas.settings import ModelProviderUpdate
from app.utils.errors import BusinessError, http_status_for


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


async def _reset_model_graph(db_session) -> None:
    await db_session.execute(delete(ProcessingArtifact))
    await db_session.execute(delete(ImportJob))
    await db_session.execute(delete(ImportBatch))
    await db_session.execute(delete(Paper))
    await db_session.execute(delete(File))
    await db_session.execute(delete(ModelBindingReference))
    await db_session.execute(
        update(ModelPurposeControl).values(
            mode="legacy",
            active_binding_id=None,
            generation=0,
        )
    )
    await db_session.execute(delete(ModelBinding))
    await db_session.execute(delete(ModelProviderRevision))
    await db_session.execute(delete(ModelProvider))
    await db_session.commit()


@pytest.fixture(autouse=True)
def model_secret_key(monkeypatch):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())


@pytest.mark.asyncio
async def test_local_import_job_freezes_active_embedding_snapshot(db_session):
    binding = await _seed_active_binding(db_session, version="embedding-v1")
    upload = StoredUpload(
        storage_key="uploads/paper.pdf",
        staging_name="paper.staging",
        final_name="paper.pdf",
        original_filename="paper.pdf",
        mime_type="application/pdf",
        size_bytes=1,
        sha256="a" * 64,
    )

    created = await persist_local_pdf_submission(
        db_session,
        upload=upload,
        metadata=LocalPdfMetadata(),
        identity=Identity(user_id=USER_ID, role=UserRole.admin),
    )
    job = await db_session.get(ImportJob, created.job_id)
    binding.status = ModelBindingStatus.retired
    await _seed_active_binding(db_session, version="embedding-v2", config_version=2)

    snapshot = job.stage_inputs["embedding_binding_snapshot"]
    assert snapshot["binding_id"] == str(binding.id)
    assert snapshot["embedding_version"] == "embedding-v1"
    reference = await db_session.scalar(
        select(ModelBindingReference).where(
            ModelBindingReference.owner_type == "import_job",
            ModelBindingReference.owner_id == job.id,
            ModelBindingReference.released_at.is_(None),
        )
    )
    assert reference is not None
    assert reference.binding_id == binding.id
    assert snapshot["max_input_tokens"] == 256
    assert snapshot["batch_token_budget"] == 512
    assert snapshot["batch_size"] == 16
    assert snapshot["max_concurrency"] == 1
    assert snapshot["timeout_seconds"] == 60
    assert snapshot["max_attempts"] == 3
    assert "api_url" not in snapshot
    assert "api_key" not in snapshot
    assert "api_key_ciphertext" not in snapshot


@pytest.mark.asyncio
async def test_freezing_rejects_quarantined_namespace_with_stable_error(db_session):
    binding = await _seed_active_binding(db_session, version="embedding-quarantined")
    binding.embedding_namespace_state = "quarantined"
    await db_session.flush()

    with pytest.raises(BusinessError) as caught:
        await freeze_embedding_binding_snapshot(db_session)

    assert caught.value.code.name == "EMBEDDING_NAMESPACE_QUARANTINED"
    assert caught.value.details == {"retryable": False, "reprocess_required": True}


@pytest.mark.asyncio
async def test_zjw_discovered_import_job_freezes_active_embedding_snapshot(db_session):
    binding = await _seed_active_binding(db_session, version="embedding-v1")
    batch = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
    db_session.add(batch)
    await db_session.flush()

    result = await _persist_zjw_paper(
        db_session,
        batch_id=batch.id,
        paper=DiscoveredPaper(
            source_url="https://zujuan.xkw.com/gzsx/shijuan/950001p1.html",
            canonical_url="https://zujuan.xkw.com/gzsx/shijuan/950001p1.html",
            source_external_id="950001",
            source_title="试卷",
            discovered_from_url=None,
        ),
        subject="math",
        identity=Identity(user_id=USER_ID, role=UserRole.admin),
    )
    job = await db_session.scalar(select(ImportJob).where(ImportJob.batch_id == batch.id))

    assert result[0] == "created"
    assert isinstance(result[1], uuid.UUID)
    assert job is not None
    assert result[1] == job.id
    assert job.stage_inputs["embedding_binding_snapshot"]["binding_id"] == str(binding.id)


@pytest.mark.asyncio
async def test_new_import_keeps_binding_revision_without_secret_snapshot(db_session):
    binding = await _seed_active_binding(db_session, version="embedding-v1")
    identity = Identity(user_id=USER_ID, role=UserRole.admin)
    first = await persist_local_pdf_submission(
        db_session,
        upload=_upload("revision-first.pdf", "e" * 64),
        metadata=LocalPdfMetadata(),
        identity=identity,
    )
    provider = await db_session.get(ModelProvider, binding.provider_id)
    provider.api_base_url = "https://replacement.example/v1"
    provider.api_key_ciphertext = encrypt_secret("replacement-key")
    provider.api_key_mask = "***-key"
    provider.version += 1
    await db_session.flush()
    db_session.add(
        ModelProviderRevision(
            provider_id=provider.id,
            provider_version=provider.version,
            provider_type=provider.provider_type,
            api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext,
            api_key_mask=provider.api_key_mask,
            created_by=USER_ID,
        )
    )
    await db_session.flush()

    second = await persist_local_pdf_submission(
        db_session,
        upload=_upload("revision-second.pdf", "f" * 64),
        metadata=LocalPdfMetadata(),
        identity=identity,
    )
    first_job = await db_session.get(ImportJob, first.job_id)
    second_job = await db_session.get(ImportJob, second.job_id)
    first_snapshot = first_job.stage_inputs["embedding_binding_snapshot"]
    second_snapshot = second_job.stage_inputs["embedding_binding_snapshot"]

    assert first_snapshot["provider_revision_version"] == 1
    assert second_snapshot["provider_revision_version"] == 1
    assert first_snapshot["provider_revision_id"] == second_snapshot["provider_revision_id"]
    assert all("key" not in key and "url" not in key for key in second_snapshot)


@pytest.mark.asyncio
async def test_failed_key_replacement_keeps_embedding_jobs_on_verified_revisions(
    db_session,
):
    binding = await _seed_active_binding(db_session, version="embedding-v1")
    identity = Identity(user_id=USER_ID, role=UserRole.admin)
    first = await persist_local_pdf_submission(
        db_session,
        upload=_upload("failed-replacement-first.pdf", "1" * 64),
        metadata=LocalPdfMetadata(),
        identity=identity,
    )

    result = await update_model_provider(
        db_session,
        provider_id=binding.provider_id,
        body=ModelProviderUpdate(
            version=1,
            api_url="https://replacement.example/v1",
            replace_api_key=True,
            confirm_replace_api_key=True,
            api_key="replacement-key",
        ),
        actor=identity,
        gateway=_FailedProviderGateway(),
    )

    provider = await db_session.get(ModelProvider, binding.provider_id)
    revisions = (
        await db_session.scalars(
            select(ModelProviderRevision)
            .where(ModelProviderRevision.provider_id == binding.provider_id)
            .order_by(ModelProviderRevision.provider_version)
        )
    ).all()
    second = await persist_local_pdf_submission(
        db_session,
        upload=_upload("failed-replacement-second.pdf", "2" * 64),
        metadata=LocalPdfMetadata(),
        identity=identity,
    )
    first_job = await db_session.get(ImportJob, first.job_id)
    second_job = await db_session.get(ImportJob, second.job_id)
    first_snapshot = first_job.stage_inputs["embedding_binding_snapshot"]
    second_snapshot = second_job.stage_inputs["embedding_binding_snapshot"]

    assert result.connection_test is not None
    assert result.connection_test.status == "failed"
    assert provider.version == 2
    assert provider.api_base_url == "https://api.siliconflow.cn/v1"
    assert decrypt_secret(provider.api_key_ciphertext) == "test-key"
    assert [revision.provider_version for revision in revisions] == [1, 2]
    assert all(
        revision.api_base_url == "https://api.siliconflow.cn/v1"
        and decrypt_secret(revision.api_key_ciphertext) == "test-key"
        for revision in revisions
    )
    assert first_snapshot["provider_revision_version"] == 1
    assert second_snapshot["provider_revision_version"] == 1
    assert first_snapshot["provider_revision_id"] == second_snapshot["provider_revision_id"]
    assert all("key" not in key and "url" not in key for key in first_snapshot)
    assert all("key" not in key and "url" not in key for key in second_snapshot)
    await _reset_model_graph(db_session)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("replacement_payload", "expected_current_secret"),
    [
        ({"name": "写入后已重包"}, "test-key"),
        (
            {
                "replace_api_key": True,
                "confirm_replace_api_key": True,
                "api_key": "replacement-key",
            },
            "replacement-key",
        ),
    ],
)
async def test_provider_write_rewraps_historical_snapshot_revisions(
    db_session,
    monkeypatch,
    replacement_payload,
    expected_current_secret,
):
    await db_session.execute(delete(ImportBatch))
    await db_session.execute(delete(Paper))
    await db_session.execute(delete(File))
    await _reset_model_graph(db_session)
    current_key = Fernet.generate_key().decode()
    previous_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", current_key)
    monkeypatch.setattr(settings, "MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS", [previous_key])
    binding = await _seed_active_binding(db_session, version="embedding-v1")
    identity = Identity(user_id=USER_ID, role=UserRole.admin)
    created = await persist_local_pdf_submission(
        db_session,
        upload=_upload("rewrap-history.pdf", "9" * 64),
        metadata=LocalPdfMetadata(),
        identity=identity,
    )
    job = await db_session.get(ImportJob, created.job_id)
    snapshot_revision_id = uuid.UUID(
        job.stage_inputs["embedding_binding_snapshot"]["provider_revision_id"]
    )
    snapshot_revision = await db_session.get(ModelProviderRevision, snapshot_revision_id)
    snapshot_revision.api_key_ciphertext = encrypt_secret(
        "test-key",
        encryption_key=previous_key,
    )
    await db_session.flush()

    result = await update_model_provider(
        db_session,
        provider_id=binding.provider_id,
        body=ModelProviderUpdate(version=1, **replacement_payload),
        actor=identity,
        gateway=_SuccessfulProviderGateway(),
    )

    monkeypatch.setattr(settings, "MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS", [])
    historical_revision = await db_session.get(
        ModelProviderRevision,
        snapshot_revision_id,
    )
    current_revision = await db_session.scalar(
        select(ModelProviderRevision)
        .where(ModelProviderRevision.provider_id == binding.provider_id)
        .order_by(ModelProviderRevision.provider_version.desc())
    )

    assert result.provider.version == 2
    assert decrypt_secret(historical_revision.api_key_ciphertext) == "test-key"
    assert decrypt_secret(current_revision.api_key_ciphertext) == expected_current_secret
    await db_session.execute(delete(ImportBatch))
    await db_session.execute(delete(Paper))
    await db_session.execute(delete(File))
    await _reset_model_graph(db_session)


@pytest.mark.asyncio
async def test_replacing_previous_key_keeps_new_provider_key_and_rewraps_history(
    db_session,
    monkeypatch,
):
    await db_session.execute(delete(ImportBatch))
    await db_session.execute(delete(Paper))
    await db_session.execute(delete(File))
    await _reset_model_graph(db_session)
    current_key = Fernet.generate_key().decode()
    previous_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", current_key)
    monkeypatch.setattr(settings, "MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS", [previous_key])
    binding = await _seed_active_binding(db_session, version="embedding-v1")
    identity = Identity(user_id=USER_ID, role=UserRole.admin)
    created = await persist_local_pdf_submission(
        db_session,
        upload=_upload("replace-previous-key.pdf", "8" * 64),
        metadata=LocalPdfMetadata(),
        identity=identity,
    )
    job = await db_session.get(ImportJob, created.job_id)
    historical_revision_id = uuid.UUID(
        job.stage_inputs["embedding_binding_snapshot"]["provider_revision_id"]
    )
    historical_revision = await db_session.get(
        ModelProviderRevision,
        historical_revision_id,
    )
    provider = await db_session.get(ModelProvider, binding.provider_id)
    provider.api_key_ciphertext = encrypt_secret(
        "old-provider-key",
        encryption_key=previous_key,
    )
    historical_revision.api_key_ciphertext = encrypt_secret(
        "historical-provider-key",
        encryption_key=previous_key,
    )
    await db_session.flush()

    result = await update_model_provider(
        db_session,
        provider_id=binding.provider_id,
        body=ModelProviderUpdate(
            version=provider.version,
            replace_api_key=True,
            confirm_replace_api_key=True,
            api_key="new-provider-key",
        ),
        actor=identity,
        gateway=_SuccessfulProviderGateway(),
    )

    monkeypatch.setattr(settings, "MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS", [])
    stored_provider = await db_session.get(ModelProvider, binding.provider_id)
    stored_history = await db_session.get(
        ModelProviderRevision,
        historical_revision_id,
    )

    assert decrypt_secret(stored_provider.api_key_ciphertext) == "new-provider-key"
    assert stored_provider.api_key_mask == "****-key"
    assert decrypt_secret(stored_history.api_key_ciphertext) == "historical-provider-key"
    assert result.provider.key_mask == "****-key"
    await db_session.execute(delete(ImportBatch))
    await db_session.execute(delete(Paper))
    await db_session.execute(delete(File))
    await _reset_model_graph(db_session)


@pytest.mark.asyncio
async def test_import_job_creation_requires_active_embedding_binding(db_session):
    upload = StoredUpload(
        storage_key="uploads/paper.pdf",
        staging_name="paper.staging",
        final_name="paper.pdf",
        original_filename="paper.pdf",
        mime_type="application/pdf",
        size_bytes=1,
        sha256="b" * 64,
    )

    with pytest.raises(BusinessError) as raised:
        await persist_local_pdf_submission(
            db_session,
            upload=upload,
            metadata=LocalPdfMetadata(),
            identity=Identity(user_id=USER_ID, role=UserRole.admin),
        )

    assert raised.value.code.value == "MODEL_NOT_CONFIGURED"
    assert http_status_for(raised.value.code) == 422
    assert await db_session.scalar(select(func.count(ImportJob.id))) == 0


@pytest.mark.asyncio
async def test_local_duplicate_job_reuses_original_embedding_snapshot(db_session):
    await _seed_active_binding(db_session, version="embedding-v1")
    upload = StoredUpload(
        storage_key="uploads/paper.pdf",
        staging_name="paper.staging",
        final_name="paper.pdf",
        original_filename="paper.pdf",
        mime_type="application/pdf",
        size_bytes=1,
        sha256="c" * 64,
    )
    identity = Identity(user_id=USER_ID, role=UserRole.admin)
    created = await persist_local_pdf_submission(
        db_session,
        upload=upload,
        metadata=LocalPdfMetadata(),
        identity=identity,
    )
    original = await db_session.get(ImportJob, created.job_id)
    paper = await db_session.get(Paper, original.paper_id)
    duplicate = await _create_duplicate_submission(
        db_session,
        upload=upload,
        metadata=LocalPdfMetadata(),
        paper=paper,
        identity=identity,
    )
    duplicate_job = await db_session.get(ImportJob, duplicate.job_id)

    assert duplicate_job.stage_inputs["embedding_binding_snapshot"] == original.stage_inputs[
        "embedding_binding_snapshot"
    ]


@pytest.mark.asyncio
async def test_zjw_duplicate_job_reuses_original_embedding_snapshot(db_session):
    await _seed_active_binding(db_session, version="embedding-v1")
    batch = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
    db_session.add(batch)
    await db_session.flush()
    paper = DiscoveredPaper(
        source_url="https://zujuan.xkw.com/gzsx/shijuan/950001p1.html",
        canonical_url="https://zujuan.xkw.com/gzsx/shijuan/950001p1.html",
        source_external_id="950001",
        source_title="试卷",
        discovered_from_url=None,
    )
    first = await _persist_zjw_paper(
        db_session,
        batch_id=batch.id,
        paper=paper,
        subject="math",
        identity=Identity(user_id=USER_ID, role=UserRole.admin),
    )
    assert first[0] == "created"
    assert isinstance(first[1], uuid.UUID)
    original = await db_session.scalar(select(ImportJob).where(ImportJob.batch_id == batch.id))
    existing = await db_session.get(Paper, original.paper_id)
    duplicate_batch = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
    db_session.add(duplicate_batch)
    await db_session.flush()
    duplicate = await _create_zjw_skip_job(
        db_session,
        batch_id=duplicate_batch.id,
        paper=paper,
        existing=existing,
        identity=Identity(user_id=USER_ID, role=UserRole.admin),
    )

    assert duplicate.stage_inputs["embedding_binding_snapshot"] == original.stage_inputs[
        "embedding_binding_snapshot"
    ]


@pytest.mark.asyncio
async def test_duplicate_without_source_snapshot_remains_terminal_skip(db_session):
    binding = await _seed_active_binding(db_session, version="embedding-v1")
    upload = StoredUpload(
        storage_key="uploads/paper.pdf",
        staging_name="paper.staging",
        final_name="paper.pdf",
        original_filename="paper.pdf",
        mime_type="application/pdf",
        size_bytes=1,
        sha256="d" * 64,
    )
    identity = Identity(user_id=USER_ID, role=UserRole.admin)
    created = await persist_local_pdf_submission(
        db_session,
        upload=upload,
        metadata=LocalPdfMetadata(),
        identity=identity,
    )
    original = await db_session.get(ImportJob, created.job_id)
    original.stage_inputs = {}
    binding.status = ModelBindingStatus.retired
    paper = await db_session.get(Paper, original.paper_id)

    duplicate = await _create_duplicate_submission(
        db_session,
        upload=upload,
        metadata=LocalPdfMetadata(),
        paper=paper,
        identity=identity,
    )
    duplicate_job = await db_session.get(ImportJob, duplicate.job_id)

    assert duplicate_job.status is ImportJobStatus.skipped_duplicate
    assert duplicate_job.current_stage is None
    assert "embedding_binding_snapshot" not in duplicate_job.stage_inputs


async def _seed_active_binding(db_session, *, version: str, config_version: int = 1):
    provider = ModelProvider(
        display_name=f"provider-{uuid.uuid4()}",
        provider_type="siliconflow",
        api_base_url="https://api.siliconflow.cn/v1",
        api_key_ciphertext=encrypt_secret("test-key"),
        api_key_mask="***-key",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db_session.add(provider)
    await db_session.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=USER_ID,
    )
    db_session.add(revision)
    await db_session.flush()
    binding = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters={
            "dimension": 1024,
            "encoding_format": "float",
            "batch_size": 16,
            "max_concurrency": 1,
            "timeout_seconds": 60,
            "max_attempts": 3,
            "max_input_tokens": 256,
            "batch_token_budget": 512,
            "vector_text_version": "question-v1",
            "api_path": "/embeddings",
        },
        embedding_version=version,
        config_version=config_version,
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db_session.add(binding)
    await db_session.flush()
    control = await db_session.get(ModelPurposeControl, "question_embedding")
    if control is not None:
        control.mode = "managed"
        control.generation = max(int(control.generation), 1)
        control.active_binding_id = binding.id
    return binding


def _upload(filename: str, sha256: str) -> StoredUpload:
    return StoredUpload(
        storage_key=f"uploads/{filename}",
        staging_name=f"{filename}.staging",
        final_name=filename,
        original_filename=filename,
        mime_type="application/pdf",
        size_bytes=1,
        sha256=sha256,
    )


class _FailedProviderGateway:
    async def probe(
        self,
        *,
        api_url: str,
        api_key: str,
        telemetry=None,
        telemetry_attempt_id=None,
    ) -> ProviderConnectionProbe:
        if telemetry is not None and telemetry_attempt_id is not None:
            telemetry.record(
                attempt_id=telemetry_attempt_id,
                status="gateway_rejected",
                duration_ms=1,
                token_usage=None,
                usage_estimated=True,
            )
        return ProviderConnectionProbe(
            status="failed",
            latency_ms=1,
            tested_at=datetime.now(timezone.utc),
            failure_reason="request_failed",
        )


class _SuccessfulProviderGateway:
    async def probe(
        self,
        *,
        api_url: str,
        api_key: str,
        telemetry=None,
        telemetry_attempt_id=None,
    ) -> ProviderConnectionProbe:
        if telemetry is not None and telemetry_attempt_id is not None:
            telemetry.record(
                attempt_id=telemetry_attempt_id,
                status="succeeded",
                duration_ms=1,
                token_usage=None,
                usage_estimated=True,
            )
        return ProviderConnectionProbe(
            status="success",
            latency_ms=1,
            tested_at=datetime.now(timezone.utc),
        )
