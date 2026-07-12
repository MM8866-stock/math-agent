import asyncio
import hashlib
import io
from pathlib import Path

import pytest
from fastapi import UploadFile
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import (
    AuditEvent,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    Paper,
    ProcessingArtifact,
)
from app.utils.security import create_jwt_token


PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


def _auth_headers() -> dict[str, str]:
    token = create_jwt_token(
        "00000000-0000-0000-0000-000000000001",
        "user",
    )
    return {"Authorization": f"Bearer {token}"}


async def _upload(client, content: bytes = PDF_BYTES, **data):
    return await client.post(
        "/api/v1/imports/file",
        headers=_auth_headers(),
        files={"file": (data.pop("filename", "2026徐汇期末.pdf"), content, data.pop("mime", "application/pdf"))},
        data=data,
    )


def _pdf(label: str) -> bytes:
    return PDF_BYTES + label.encode()


async def _counts(db_session) -> dict[type, int]:
    models = (File, ImportBatch, Paper, ImportJob, ProcessingArtifact, AuditEvent)
    return {
        model: await db_session.scalar(select(func.count()).select_from(model))
        for model in models
    }


@pytest.mark.asyncio
async def test_pdf_upload_creates_complete_immutable_relationships(
    unauthenticated_client,
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    content = _pdf("complete-relationships")

    response = await _upload(unauthenticated_client, content=content)

    assert response.status_code == 202
    payload = response.json()
    assert payload["duplicate"] is False
    assert payload["paper_title"] == "2026徐汇期末"
    assert payload["job_status"] == "queued"
    assert payload["polling_url"] == f"/api/v1/import-jobs/{payload['job_id']}"

    batch = await db_session.get(ImportBatch, payload["batch_id"])
    paper = await db_session.get(Paper, payload["paper_id"])
    job = await db_session.get(ImportJob, payload["job_id"])
    file_rec = await db_session.get(File, paper.standard_file_id)
    artifact = await db_session.scalar(
        select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job.id)
    )

    assert batch.source == "local_upload"
    assert str(batch.created_by) == "00000000-0000-0000-0000-000000000001"
    assert batch.input_payload == {
        "original_filename": "2026徐汇期末.pdf",
        "paper_title": "2026徐汇期末",
        "subject": "math",
        "stage": None,
        "grade": None,
        "semester": None,
        "exam_year": None,
        "region": None,
        "exam_type": None,
        "content_hash": file_rec.sha256,
        "size_bytes": len(content),
    }
    assert paper.source_provider == "local_upload"
    assert paper.original_filename == "2026徐汇期末.pdf"
    assert paper.paper_title == "2026徐汇期末"
    assert paper.subject == "math"
    assert paper.content_hash == file_rec.sha256
    assert paper.created_by_job_id == job.id
    assert paper.current_result_job_id is None
    assert job.batch_id == batch.id
    assert job.paper_id == paper.id
    assert job.status is ImportJobStatus.queued
    assert job.current_stage is ImportJobStage.preparing_pdf
    assert job.celery_task_id is None
    assert artifact.file_id == file_rec.id
    assert artifact.stage is ImportJobStage.preparing_pdf
    assert artifact.artifact_type == "standard_pdf"
    assert artifact.artifact_version == "1"
    assert file_rec.original_filename == "2026徐汇期末.pdf"
    assert file_rec.mime_type == "application/pdf"
    assert file_rec.size_bytes == len(content)
    assert file_rec.file_type == "standard_pdf"
    assert not Path(file_rec.storage_key).is_absolute()
    assert (settings.STORAGE_ROOT / file_rec.storage_key).read_bytes() == content


@pytest.mark.asyncio
async def test_pdf_upload_accepts_custom_title_and_structured_fields(
    unauthenticated_client,
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")

    response = await _upload(
        unauthenticated_client,
        content=_pdf("custom-fields"),
        filename="模拟卷.final.PDF",
        paper_title="自定义标题",
        subject="math",
        stage="high_school",
        grade="grade_12",
        semester="spring",
        exam_year="2026",
        region="上海",
        exam_type="期末",
    )

    assert response.status_code == 202
    paper = await db_session.get(Paper, response.json()["paper_id"])
    assert paper.paper_title == "自定义标题"
    assert paper.original_filename == "模拟卷.final.PDF"
    assert paper.stage == "high_school"
    assert paper.grade == "grade_12"
    assert paper.semester == "spring"
    assert paper.exam_year == 2026
    assert paper.region == "上海"
    assert paper.exam_type == "期末"


@pytest.mark.asyncio
async def test_same_local_hash_creates_skip_job_without_second_file_or_paper(
    unauthenticated_client,
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    content = _pdf("duplicate")
    baseline = await _counts(db_session)
    first = await _upload(unauthenticated_client, content=content)

    second = await _upload(
        unauthenticated_client,
        content=content,
        filename="另一个名字.pdf",
    )

    assert second.status_code == 200
    payload = second.json()
    assert payload["duplicate"] is True
    assert payload["paper_id"] == first.json()["paper_id"]
    assert payload["existing_job_id"] == first.json()["job_id"]
    assert payload["existing_batch_id"] == first.json()["batch_id"]
    assert payload["batch_id"] != first.json()["batch_id"]
    assert payload["job_id"] != first.json()["job_id"]
    skip_job = await db_session.get(ImportJob, payload["job_id"])
    assert skip_job.status is ImportJobStatus.skipped_duplicate
    assert skip_job.paper_id == (await db_session.get(Paper, payload["paper_id"])).id
    assert await db_session.scalar(select(func.count()).select_from(File)) == baseline[File] + 1
    assert await db_session.scalar(select(func.count()).select_from(Paper)) == baseline[Paper] + 1
    assert await db_session.scalar(select(func.count()).select_from(ImportBatch)) == baseline[ImportBatch] + 2
    assert await db_session.scalar(select(func.count()).select_from(ImportJob)) == baseline[ImportJob] + 2
    assert len(list((settings.STORAGE_ROOT / "imports").glob("*.pdf"))) == 1


@pytest.mark.asyncio
async def test_concurrent_same_hash_is_protected_by_database_unique_constraint(
    setup_database,
    tmp_path,
    monkeypatch,
):
    from app.database import get_async_session
    from app.main import app

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    database_url = make_url(settings.DATABASE_URL_ASYNC)
    test_url = database_url.set(database=f"{database_url.database}_test")
    engine = create_async_engine(test_url, poolclass=NullPool)
    session_factory = async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )

    async def independent_session():
        async with session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_async_session] = independent_session
    transport = ASGITransport(app=app)
    content = _pdf("concurrent-unique")
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            responses = await asyncio.gather(
                _upload(client, content=content, filename="并发甲.pdf"),
                _upload(client, content=content, filename="并发乙.pdf"),
            )
    finally:
        app.dependency_overrides.clear()

    assert sorted(response.status_code for response in responses) == [200, 202]
    assert sorted(response.json()["duplicate"] for response in responses) == [False, True]
    paper_ids = {response.json()["paper_id"] for response in responses}
    assert len(paper_ids) == 1
    async with session_factory() as session:
        paper_count = await session.scalar(
            select(func.count()).select_from(Paper).where(
                Paper.content_hash == hashlib.sha256(content).hexdigest()
            )
        )
    await engine.dispose()
    assert paper_count == 1
    assert len(list((settings.STORAGE_ROOT / "imports").glob("*.pdf"))) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "mime", "content", "expected_code"),
    [
        ("试卷.txt", "application/pdf", PDF_BYTES, "UNSUPPORTED_FORMAT"),
        ("试卷.pdf", "text/plain", PDF_BYTES, "MIME_MISMATCH"),
        ("试卷.pdf", "application/pdf", b"not a pdf", "MIME_MISMATCH"),
    ],
)
async def test_invalid_pdf_creates_no_business_rows(
    unauthenticated_client,
    db_session,
    tmp_path,
    monkeypatch,
    filename,
    mime,
    content,
    expected_code,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    baseline = await _counts(db_session)

    response = await _upload(
        unauthenticated_client,
        filename=filename,
        mime=mime,
        content=content,
    )

    assert response.status_code == 415
    assert response.json()["error"]["code"] == expected_code
    assert await _counts(db_session) == baseline
    assert not list((settings.STORAGE_ROOT).rglob("*"))


@pytest.mark.asyncio
async def test_path_traversal_is_sanitized_and_never_used_as_storage_path(
    unauthenticated_client,
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")

    response = await _upload(
        unauthenticated_client,
        content=_pdf("traversal"),
        filename="../../../../敏感目录/试卷.pdf",
    )

    assert response.status_code == 202
    paper = await db_session.get(Paper, response.json()["paper_id"])
    file_rec = await db_session.get(File, paper.standard_file_id)
    assert paper.original_filename == "试卷.pdf"
    assert file_rec.original_filename == "试卷.pdf"
    assert "试卷.pdf" not in file_rec.storage_key
    assert (settings.STORAGE_ROOT / file_rec.storage_key).resolve().is_relative_to(
        settings.STORAGE_ROOT.resolve()
    )


@pytest.mark.asyncio
async def test_oversized_stream_stops_reading_and_removes_partial_file(
    tmp_path,
    monkeypatch,
):
    from app.services.imports.files import save_pdf_upload

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    monkeypatch.setattr(settings, "MAX_FILE_SIZE_MB", 1)
    stream = io.BytesIO(PDF_BYTES + b"x" * (3 * 1024 * 1024))
    upload = UploadFile(filename="large.pdf", file=stream, headers={"content-type": "application/pdf"})

    with pytest.raises(Exception) as exc_info:
        await save_pdf_upload(upload)

    assert getattr(exc_info.value, "code", None).value == "FILE_TOO_LARGE"
    assert stream.tell() < len(stream.getvalue())
    assert not list(settings.STORAGE_ROOT.rglob("*"))


@pytest.mark.asyncio
async def test_database_failure_removes_unreferenced_physical_file(
    unauthenticated_client,
    db_session,
    tmp_path,
    monkeypatch,
):
    from app.services.imports import submission

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    baseline = await _counts(db_session)

    async def fail_persist(*args, **kwargs):
        raise RuntimeError("forced database failure")

    monkeypatch.setattr(submission, "persist_local_pdf_submission", fail_persist)
    response = await _upload(unauthenticated_client)

    assert response.status_code == 500
    assert str(settings.STORAGE_ROOT.resolve()) not in response.text
    assert not list(settings.STORAGE_ROOT.rglob("*"))
    assert await _counts(db_session) == baseline


@pytest.mark.asyncio
async def test_commit_failure_removes_unreferenced_physical_file(
    unauthenticated_client,
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    baseline = await _counts(db_session)
    session_type = type(db_session)
    original_commit = session_type.commit
    calls = 0

    async def fail_first_commit(session):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("forced commit failure")
        return await original_commit(session)

    monkeypatch.setattr(session_type, "commit", fail_first_commit)

    response = await _upload(
        unauthenticated_client,
        content=_pdf("commit-failure"),
    )

    assert response.status_code == 500
    assert not list(settings.STORAGE_ROOT.rglob("*"))
    assert await _counts(db_session) == baseline


@pytest.mark.asyncio
async def test_anonymous_upload_is_rejected_without_side_effects(
    unauthenticated_client,
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    baseline = await _counts(db_session)

    response = await unauthenticated_client.post(
        "/api/v1/imports/file",
        files={"file": ("paper.pdf", PDF_BYTES, "application/pdf")},
    )

    assert response.status_code == 401
    assert await _counts(db_session) == baseline
    assert not settings.STORAGE_ROOT.exists()


@pytest.mark.asyncio
async def test_upload_and_duplicate_skip_are_audited_without_pdf_body(
    unauthenticated_client,
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    content = _pdf("audit")
    first = await _upload(unauthenticated_client, content=content)
    second = await _upload(unauthenticated_client, content=content)

    batch_ids = [first.json()["batch_id"], second.json()["batch_id"]]
    events = list(
        (
            await db_session.scalars(
                select(AuditEvent)
                .where(AuditEvent.entity_id.in_(batch_ids))
                .order_by(AuditEvent.created_at)
            )
        ).all()
    )
    assert [event.action for event in events] == [
        "import.created",
        "import.duplicate_skipped",
    ]
    assert events[0].actor_user_id == events[1].actor_user_id
    assert events[0].paper_id == events[1].paper_id
    serialized = " ".join(str(event.changes) + str(event.evidence) for event in events)
    assert content.decode() not in serialized
    assert first.json()["paper_id"] == second.json()["paper_id"]
