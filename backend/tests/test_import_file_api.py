"""模块职责：后端自动化测试（backend/tests/test_import_file_api.py）。"""

import asyncio
import hashlib
import io
import time
from pathlib import Path

import fitz
import pytest
import pytest_asyncio
from fastapi import UploadFile
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.api import imports as imports_api
from app.models import (
    AuditEvent,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    ProcessingArtifact,
)
from app.utils.security import create_jwt_token
from app.services.imports.execution_config import CONFIG_KEYS, execution_summary
from tests.test_execution_config import seed_chat


FAKE_PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
USER_ID = "00000000-0000-0000-0000-000000000001"
pytestmark = pytest.mark.usefixtures("active_embedding_binding")


@pytest_asyncio.fixture(autouse=True)
async def configured_import_models(active_embedding_binding, db_session, monkeypatch):
    """满足现行识别准入；保留真实上传/DB路径，不派发真实任务。"""
    await seed_chat(db_session)
    await db_session.commit()
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test-placeholder")
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.setattr(imports_api.dispatch_import_job, "delay", lambda *_: None)


def _auth_headers(
    user_id: str = "00000000-0000-0000-0000-000000000001",
) -> dict[str, str]:
    token = create_jwt_token(
        user_id,
        "user",
    )
    return {"Authorization": f"Bearer {token}"}


async def _upload(client, content: bytes | None = None, **data):
    if content is None:
        content = _pdf("default")
    user_id = data.pop("user_id", "00000000-0000-0000-0000-000000000001")
    return await client.post(
        "/api/v1/imports/file",
        headers=_auth_headers(user_id),
        files={"file": (data.pop("filename", "2026徐汇期末.pdf"), content, data.pop("mime", "application/pdf"))},
        data=data,
    )


def _pdf(label: str) -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), label)
    document.set_metadata({"title": label})
    content = document.tobytes()
    document.close()
    return content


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
    """确认上传 PDF 后文件、试卷、批次、任务与落盘文件关系完整，且存储键为相对路径。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    content = _pdf("complete-relationships")

    response = await _upload(unauthenticated_client, content=content)

    assert response.status_code == 202
    payload = response.json()
    assert payload["duplicate"] is False
    assert payload["paper_title"] == "2026徐汇期末"
    assert payload["job_status"] == "queued"
    assert payload["polling_url"] == f"/api/v1/imports/{payload['job_id']}"

    batch = await db_session.get(ImportBatch, payload["batch_id"])
    paper = await db_session.get(Paper, payload["paper_id"])
    job = await db_session.get(ImportJob, payload["job_id"])
    file_rec = await db_session.get(File, paper.standard_file_id)
    artifact = await db_session.scalar(
        select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job.id)
    )

    assert batch.source == "local_upload"
    assert str(batch.created_by) == "00000000-0000-0000-0000-000000000001"
    assert execution_summary(batch.input_payload)["complete"]
    assert execution_summary(job.stage_inputs)["complete"]
    assert {key: value for key, value in batch.input_payload.items() if key not in CONFIG_KEYS} == {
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
        "crop_recovery_policy": "pdf-draft-v1",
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
    assert artifact.artifact_version == "2"
    assert file_rec.original_filename == "2026徐汇期末.pdf"
    assert file_rec.mime_type == "application/pdf"
    assert file_rec.size_bytes == len(content)
    assert file_rec.file_type == "standard_pdf"
    assert not Path(file_rec.storage_key).is_absolute()
    assert (settings.STORAGE_ROOT / file_rec.storage_key).read_bytes() == content


@pytest.mark.asyncio
async def test_new_pdf_upload_dispatches_the_import_pipeline_once(
    unauthenticated_client,
    tmp_path,
    monkeypatch,
):
    """确认新 PDF 上传只派发一次导入流水线任务。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    dispatched: list[str] = []
    monkeypatch.setattr(
        imports_api.dispatch_import_job,
        "delay",
        lambda job_id: dispatched.append(job_id),
    )

    response = await _upload(
        unauthenticated_client,
        content=_pdf("dispatch-new-import"),
    )

    assert response.status_code == 202
    assert dispatched == [response.json()["job_id"]]


@pytest.mark.asyncio
async def test_duplicate_pdf_upload_does_not_dispatch_a_second_pipeline(
    unauthenticated_client,
    tmp_path,
    monkeypatch,
):
    """确认重复 PDF 上传返回 200 标记 duplicate 且不再派发流水线。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    dispatched: list[str] = []
    monkeypatch.setattr(
        imports_api.dispatch_import_job,
        "delay",
        lambda job_id: dispatched.append(job_id),
    )
    content = _pdf("dispatch-duplicate-import")

    first = await _upload(unauthenticated_client, content=content)
    duplicate = await _upload(unauthenticated_client, content=content)

    assert first.status_code == 202
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    assert duplicate.json()["polling_url"] == f"/api/v1/imports/{duplicate.json()['job_id']}"
    assert dispatched == [first.json()["job_id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("grade", ["高一", "高二", "高三"])
async def test_english_pdf_freezes_source_and_prevents_other_subject_reuse(
    unauthenticated_client, db_session, tmp_path, monkeypatch, grade,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    content = _pdf("Read the passage and answer questions 1 and 2.")
    metadata = dict(subject="english", grade=grade, review_mode="automatic")
    first = await _upload(unauthenticated_client, content, **metadata)
    assert first.status_code == 202, first.text
    paper = await db_session.get(Paper, first.json()["paper_id"])
    job = await db_session.get(ImportJob, first.json()["job_id"])
    assert (paper.subject, paper.stage, paper.grade, paper.region) == (
        "english", "high_school", grade, "上海",
    )
    assert job.stage_inputs["subject"] == "english"
    assert not job.stage_inputs["metadata_analysis"]["enabled"]
    duplicate = await _upload(unauthenticated_client, content, **metadata)
    assert duplicate.status_code == 200 and duplicate.json()["duplicate"]
    before = await _counts(db_session)
    conflict = await _upload(unauthenticated_client, content, subject="math")
    assert conflict.status_code in (409, 422), conflict.text
    other = "高二" if grade == "高一" else "高一"
    mismatch = await _upload(unauthenticated_client, content, subject="english", grade=other)
    assert mismatch.status_code in (409, 422), mismatch.text
    assert await _counts(db_session) == before
    await db_session.refresh(paper)
    assert (paper.subject, paper.grade) == ("english", grade)


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [
    {}, {"grade": "初三"}, {"grade": "高一", "metadata_course_scope": "hs_required"},
    {"grade": "高二", "region": "北京"}, {"grade": "高三", "stage": "middle_school"},
])
async def test_english_pdf_invalid_selection_never_creates_a_job(
    unauthenticated_client, db_session, tmp_path, monkeypatch, extra,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    before = await _counts(db_session)
    response = await _upload(unauthenticated_client, subject="english", **extra)
    assert response.status_code == 422, response.text
    assert await _counts(db_session) == before


@pytest.mark.asyncio
async def test_pdf_upload_accepts_custom_title_and_structured_fields(
    unauthenticated_client,
    db_session,
    tmp_path,
    monkeypatch,
):
    """确认上传可写入自定义标题与学段、年级、学期、年份、地区、考试类型等结构化字段。"""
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
    """确认同哈希的本地重复上传只新增跳过任务与批次，不重复落文件或试卷。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    content = _pdf("duplicate")
    baseline = await _counts(db_session)
    first = await _upload(
        unauthenticated_client,
        content=content,
        user_id="00000000-0000-0000-0000-000000000001",
    )

    second = await _upload(
        unauthenticated_client,
        content=content,
        filename="另一个名字.pdf",
        user_id="00000000-0000-0000-0000-000000000002",
    )

    assert second.status_code == 200
    payload = second.json()
    assert payload["duplicate"] is True
    assert payload["paper_id"] == first.json()["paper_id"]
    assert "existing_job_id" not in payload
    assert "existing_batch_id" not in payload
    assert payload["batch_id"] != first.json()["batch_id"]
    assert payload["job_id"] != first.json()["job_id"]
    skip_job = await db_session.get(ImportJob, payload["job_id"])
    duplicate_batch = await db_session.get(ImportBatch, payload["batch_id"])
    assert skip_job.status is ImportJobStatus.skipped_duplicate
    assert skip_job.paper_id == (await db_session.get(Paper, payload["paper_id"])).id
    assert str(duplicate_batch.created_by) == "00000000-0000-0000-0000-000000000002"
    assert await db_session.scalar(select(func.count()).select_from(File)) == baseline[File] + 1
    assert await db_session.scalar(select(func.count()).select_from(Paper)) == baseline[Paper] + 1
    assert await db_session.scalar(select(func.count()).select_from(ImportBatch)) == baseline[ImportBatch] + 2
    assert await db_session.scalar(select(func.count()).select_from(ImportJob)) == baseline[ImportJob] + 2
    assert len(list((settings.STORAGE_ROOT / "uploads").glob("*.pdf"))) == 1


@pytest.mark.asyncio
async def test_duplicate_cleanup_failure_creates_no_batch_job_or_audit(
    unauthenticated_client,
    db_session,
    tmp_path,
    monkeypatch,
):
    """确认重复清理失败时返回 STORAGE_CLEANUP_FAILED 且不新增批次、任务与审计。"""
    from app.services.imports import submission

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    content = _pdf("cleanup-failure")
    first = await _upload(unauthenticated_client, content=content)
    baseline = await _counts(db_session)

    async def fail_remove(upload):
        raise OSError("forced staging cleanup failure")

    monkeypatch.setattr(submission, "remove_stored_upload", fail_remove)
    second = await _upload(
        unauthenticated_client,
        content=content,
        user_id="00000000-0000-0000-0000-000000000002",
    )

    assert first.status_code == 202
    assert second.status_code == 500
    assert second.json()["error"]["code"] == "STORAGE_CLEANUP_FAILED"
    assert await _counts(db_session) == baseline


@pytest.mark.asyncio
async def test_concurrent_duplicate_cleanup_failure_commits_only_new_import(
    setup_database,
    tmp_path,
    monkeypatch,
):
    """确认并发场景下重复清理失败只提交新导入的一条批次、任务与审计记录。"""
    from app.database import get_async_session
    from app.main import app
    from app.services.imports import submission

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

    async def fail_remove(upload):
        raise OSError("forced staging cleanup failure")

    monkeypatch.setattr(submission, "remove_stored_upload", fail_remove)
    async with session_factory() as session:
        baseline_batches = await session.scalar(
            select(func.count()).select_from(ImportBatch)
        )
        baseline_jobs = await session.scalar(select(func.count()).select_from(ImportJob))
        baseline_audits = await session.scalar(
            select(func.count()).select_from(AuditEvent)
        )
    app.dependency_overrides[get_async_session] = independent_session
    transport = ASGITransport(app=app)
    content = _pdf("concurrent-cleanup-failure")
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            responses = await asyncio.gather(
                _upload(client, content=content, filename="并发甲.pdf"),
                _upload(client, content=content, filename="并发乙.pdf"),
            )
    finally:
        app.dependency_overrides.clear()

    assert sorted(response.status_code for response in responses) == [202, 500]
    failed = next(response for response in responses if response.status_code == 500)
    assert failed.json()["error"]["code"] == "STORAGE_CLEANUP_FAILED"
    async with session_factory() as session:
        content_hash = hashlib.sha256(content).hexdigest()
        paper_id = await session.scalar(
            select(Paper.id).where(Paper.content_hash == content_hash)
        )
        assert paper_id is not None
        assert await session.scalar(
            select(func.count()).select_from(ImportBatch)
        ) == baseline_batches + 1
        assert await session.scalar(
            select(func.count()).select_from(ImportJob)
        ) == baseline_jobs + 1
        assert await session.scalar(
            select(func.count()).select_from(AuditEvent)
        ) == baseline_audits + 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_same_hash_is_protected_by_database_unique_constraint(
    setup_database,
    tmp_path,
    monkeypatch,
):
    """确认并发同哈希上传由数据库唯一约束兜底，只保留一份试卷与一个文件。"""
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
    assert len(list((settings.STORAGE_ROOT / "uploads").glob("*.pdf"))) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "mime", "content", "expected_code"),
    [
        ("试卷.txt", "application/pdf", FAKE_PDF_BYTES, "UNSUPPORTED_FORMAT"),
        ("试卷.pdf", "text/plain", FAKE_PDF_BYTES, "MIME_MISMATCH"),
        ("试卷.pdf", "application/pdf", b"not a pdf", "INVALID_FILE"),
        ("试卷.pdf", "application/pdf", FAKE_PDF_BYTES, "INVALID_FILE"),
        (
            "试卷.pdf",
            "application/pdf",
            _pdf("broken-xref").replace(b"startxref\n", b"startxref\n9999999999", 1),
            "INVALID_FILE",
        ),
        (
            "试卷.pdf",
            "application/pdf",
            _pdf("polyglot") + b"<script>alert(1)</script>",
            "INVALID_FILE",
        ),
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
    """确认文件名、MIME 或内容非法的上传返回 415 对应错误码且不落库不落盘。"""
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
    """确认带路径穿越的文件名被清洗，存储键不含原始文件名且始终位于存储根目录内。"""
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
@pytest.mark.parametrize("symlink_target", ["root", "uploads"])
async def test_symlinked_storage_directories_are_rejected_without_writing_outside(
    unauthenticated_client,
    db_session,
    tmp_path,
    monkeypatch,
    symlink_target,
):
    """确认存储根或 uploads 目录是符号链接时上传失败且不写入链接目标。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("keep")
    storage_root = tmp_path / "storage"
    if symlink_target == "root":
        storage_root.symlink_to(outside, target_is_directory=True)
    else:
        storage_root.mkdir()
        (storage_root / "uploads").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(settings, "STORAGE_ROOT", storage_root)
    baseline = await _counts(db_session)

    response = await _upload(
        unauthenticated_client,
        content=_pdf(f"symlink-{symlink_target}"),
    )

    assert response.status_code == 500
    assert str(outside.resolve()) not in response.text
    assert sentinel.read_text() == "keep"
    assert list(outside.iterdir()) == [sentinel]
    assert await _counts(db_session) == baseline


@pytest.mark.asyncio
async def test_preexisting_staging_symlink_is_not_followed_or_overwritten(
    tmp_path,
    monkeypatch,
):
    """确认已存在的暂存符号链接不会被跟随或覆盖，保存上传时直接报错。"""
    from app.services.imports import files as import_files

    fixed_id = "11111111-1111-1111-1111-111111111111"
    storage_root = tmp_path / "storage"
    uploads = storage_root / "uploads"
    uploads.mkdir(parents=True)
    outside_file = tmp_path / "outside.pdf"
    outside_file.write_bytes(b"do-not-overwrite")
    (uploads / f".{fixed_id}.staging").symlink_to(outside_file)
    monkeypatch.setattr(settings, "STORAGE_ROOT", storage_root)
    upload = UploadFile(
        filename="paper.pdf",
        file=io.BytesIO(_pdf("preexisting-symlink")),
        headers={"content-type": "application/pdf"},
    )

    with monkeypatch.context() as scoped:
        scoped.setattr(import_files.uuid, "uuid4", lambda: fixed_id)
        with pytest.raises(Exception):
            await import_files.save_pdf_upload(upload)

    assert outside_file.read_bytes() == b"do-not-overwrite"
    assert (uploads / f".{fixed_id}.staging").is_symlink()


@pytest.mark.asyncio
async def test_slow_disk_write_does_not_block_event_loop(tmp_path, monkeypatch):
    """确认分块写盘在线程中执行，慢磁盘写入不阻塞事件循环。"""
    from app.services.imports import files as import_files

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    original_write = import_files._write_chunk
    write_finished_at: list[float] = []
    marker_at: list[float] = []

    def slow_write(file_fd, chunk):
        time.sleep(0.15)
        original_write(file_fd, chunk)
        write_finished_at.append(time.monotonic())

    async def mark_progress():
        await asyncio.sleep(0.02)
        marker_at.append(time.monotonic())

    monkeypatch.setattr(import_files, "_write_chunk", slow_write)
    upload_file = UploadFile(
        filename="paper.pdf",
        file=io.BytesIO(_pdf("non-blocking-write")),
        headers={"content-type": "application/pdf"},
    )

    upload, _ = await asyncio.gather(
        import_files.save_pdf_upload(upload_file),
        mark_progress(),
    )

    assert marker_at[0] < write_finished_at[0]
    await import_files.remove_stored_upload(upload)


@pytest.mark.asyncio
async def test_oversized_stream_stops_reading_and_removes_partial_file(
    tmp_path,
    monkeypatch,
):
    """确认超限流提前停止读取、报 FILE_TOO_LARGE 并清理已写入的部分文件。"""
    from app.services.imports.files import save_pdf_upload

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    monkeypatch.setattr(settings, "MAX_FILE_SIZE_MB", 1)
    stream = io.BytesIO(_pdf("large") + b"x" * (3 * 1024 * 1024))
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
    """确认落库失败时返回 500、回滚业务行并删除未被引用的物理文件。"""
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
    """确认提交失败时返回 500、回滚业务行并删除未被引用的物理文件。"""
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
    """确认未认证上传返回 401 且不落库、不创建存储目录。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    baseline = await _counts(db_session)

    response = await unauthenticated_client.post(
        "/api/v1/imports/file",
        files={"file": ("paper.pdf", _pdf("anonymous"), "application/pdf")},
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
    """确认上传与重复跳过都写审计，且审计与响应中不含 PDF 正文、存储路径和存储键。"""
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
    paper = await db_session.get(Paper, first.json()["paper_id"])
    file_rec = await db_session.get(File, paper.standard_file_id)
    serialized = " ".join(str(event.changes) + str(event.evidence) for event in events)
    assert content.decode() not in serialized
    assert str(settings.STORAGE_ROOT.resolve()) not in serialized
    assert file_rec.storage_key not in serialized
    response_payloads = first.text + second.text
    assert str(settings.STORAGE_ROOT.resolve()) not in response_payloads
    assert file_rec.storage_key not in response_payloads
    assert "storage_key" not in response_payloads
    assert first.json()["paper_id"] == second.json()["paper_id"]


@pytest.mark.asyncio
async def test_paper_without_results_can_be_reimported(db_session):
    """删掉导入任务后，同一文件应能重新导入；有活动任务或有题目时仍按重复处理。"""

    from app.services.imports.submission import _paper_has_results

    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(
        paper_title="空试卷",
        source_provider="local_upload",
        content_hash=hashlib.sha256(b"empty-paper").hexdigest(),
    )
    db_session.add_all([batch, paper])
    await db_session.flush()

    # 没有任何任务：可以重新导入
    assert await _paper_has_results(db_session, paper) is False

    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.queued,
        current_stage=ImportJobStage.preparing_pdf,
        stage_states={},
        stage_inputs={},
        stage_outputs={},
    )
    db_session.add(job)
    await db_session.flush()

    # 正在执行的任务：仍算重复，避免同一文件重复跑两遍
    assert await _paper_has_results(db_session, paper) is True

    job.status = ImportJobStatus.cancelled
    await db_session.flush()
    assert await _paper_has_results(db_session, paper) is False
