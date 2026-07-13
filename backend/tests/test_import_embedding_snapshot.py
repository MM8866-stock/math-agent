from __future__ import annotations

import uuid

from cryptography.fernet import Fernet
import pytest
from sqlalchemy import func, select

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
    Paper,
)
from app.services.imports.files import StoredUpload
from app.services.imports.submission import (
    LocalPdfMetadata,
    _create_duplicate_submission,
    _create_zjw_skip_job,
    _persist_zjw_paper,
    persist_local_pdf_submission,
)
from app.services.imports.zjw_discovery import DiscoveredPaper
from app.services.secrets import encrypt_secret
from app.utils.errors import BusinessError, ErrorCode


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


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
    assert snapshot["max_input_tokens"] == 128
    assert snapshot["batch_token_budget"] == 256
    assert "api_url" not in snapshot
    assert "api_key" not in snapshot
    assert "api_key_ciphertext" not in snapshot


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

    assert result == "created"
    assert job.stage_inputs["embedding_binding_snapshot"]["binding_id"] == str(binding.id)


@pytest.mark.asyncio
async def test_new_import_uses_latest_provider_revision_without_secret_snapshot(db_session):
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
    assert second_snapshot["provider_revision_version"] == 2
    assert first_snapshot["provider_revision_id"] != second_snapshot["provider_revision_id"]
    assert all("key" not in key and "url" not in key for key in second_snapshot)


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

    assert raised.value.code is ErrorCode.VERSION_CONFLICT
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
    assert await _persist_zjw_paper(
        db_session,
        batch_id=batch.id,
        paper=paper,
        subject="math",
        identity=Identity(user_id=USER_ID, role=UserRole.admin),
    ) == "created"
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
    binding = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters={
            "dimension": 1024,
            "encoding_format": "float",
            "batch_size": 16,
            "max_concurrency": 1,
            "timeout_seconds": 60,
            "max_attempts": 3,
            "max_input_tokens": 128,
            "batch_token_budget": 256,
            "vector_text_version": "question-v1",
            "api_path": "/embeddings",
        },
        config_version=config_version,
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    binding.parameters["vector_text_version"] = version
    db_session.add(binding)
    await db_session.flush()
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
