"""导入存储硬崩孤儿对账测试。"""

from __future__ import annotations

from datetime import datetime, timezone
import os
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import File
from app.services.imports.storage_reconciliation import reconcile_import_storage
from app.tasks.celery_app import celery_app
from tests.conftest import TEST_DB_SYNC_URL


@pytest.fixture
def sync_session_factory(setup_database):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def test_reconciliation_removes_old_unreferenced_final_and_staging_only(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    uploads = settings.STORAGE_ROOT / "uploads"
    uploads.mkdir(parents=True, mode=0o700)
    referenced_name = f"{uuid.uuid4()}.pdf"
    orphan_pdf = uploads / f"{uuid.uuid4()}.pdf"
    orphan_html = uploads / f"{uuid.uuid4()}.html"
    orphan_staging = uploads / f".{uuid.uuid4()}.pdf.staging"
    recent_orphan = uploads / f"{uuid.uuid4()}.pdf"
    referenced_path = uploads / referenced_name
    for path in (referenced_path, orphan_pdf, orphan_html, orphan_staging, recent_orphan):
        path.write_bytes(b"asset")
    old_timestamp = datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()
    for path in (referenced_path, orphan_pdf, orphan_html, orphan_staging):
        os.utime(path, (old_timestamp, old_timestamp), follow_symlinks=False)

    with sync_session_factory() as session:
        session.add(
            File(
                storage_key=f"uploads/{referenced_name}",
                original_filename="referenced.pdf",
                mime_type="application/pdf",
                size_bytes=5,
                sha256="a" * 64,
                file_type="standard_pdf",
            )
        )
        session.commit()

        result = reconcile_import_storage(
            session,
            now=datetime(2026, 1, 1, tzinfo=timezone.utc),
            grace_seconds=3600,
        )

    assert set(result.removed_names) == {
        orphan_pdf.name,
        orphan_html.name,
        orphan_staging.name,
    }
    assert referenced_path.exists()
    assert recent_orphan.exists()


def test_reconciliation_unlinks_matching_symlink_without_touching_target(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    uploads = settings.STORAGE_ROOT / "uploads"
    uploads.mkdir(parents=True, mode=0o700)
    target = tmp_path / "outside.pdf"
    target.write_bytes(b"sentinel")
    orphan_link = uploads / f".{uuid.uuid4()}.pdf.staging"
    orphan_link.symlink_to(target)

    with sync_session_factory() as session:
        result = reconcile_import_storage(
            session,
            now=datetime.now(timezone.utc),
            grace_seconds=0,
        )

    assert result.removed_names == (orphan_link.name,)
    assert not orphan_link.exists()
    assert target.read_bytes() == b"sentinel"


def test_storage_reconciliation_task_is_registered_in_beat():
    assert "app.tasks.storage_tasks" in celery_app.conf.include
    schedule = celery_app.conf.beat_schedule["reconcile-import-storage"]
    assert schedule["task"] == "app.tasks.reconcile_import_storage"


def test_split_checkpoint_orphans_are_cleaned_but_referenced_results_are_kept(sync_session_factory, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    from app.services.imports.artifacts import store_split_checkpoint
    protected = store_split_checkpoint({"document": {}})
    orphan = store_split_checkpoint({"document": {"test": True}})
    uploads = settings.STORAGE_ROOT / "uploads"
    staging = uploads / f".{uuid.uuid4()}.split.json.staging"
    staging.write_bytes(b"partial")
    unrelated = uploads / f"{uuid.uuid4()}.json"
    unrelated.write_bytes(b"user asset")
    with sync_session_factory() as db:
        db.add(File(storage_key=protected.storage_key, original_filename=protected.original_filename,
            mime_type=protected.mime_type, size_bytes=protected.size_bytes,
            sha256=protected.sha256, file_type="llm_split_checkpoint"))
        db.commit()
        result = reconcile_import_storage(db, grace_seconds=0)
    assert set(result.removed_names) == {orphan.final_name, staging.name}
    assert (settings.STORAGE_ROOT / protected.storage_key).exists()
    assert unrelated.read_bytes() == b"user asset"
