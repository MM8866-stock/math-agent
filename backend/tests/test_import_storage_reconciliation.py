"""导入存储硬崩孤儿对账测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import uuid

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import File
from app.services.imports.storage_reconciliation import (
    _reclaiming_name,
    reconcile_import_storage,
)
from app.tasks.celery_app import celery_app
from tests.conftest import TEST_DB_SYNC_URL


_GRACE_SECONDS = 3600
_RECONCILE_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
# 隔离条目的 mtime 被记成隔离那一轮的时间，所以回收轮必须把时钟推进超过一个宽限期。
_RECLAIM_NOW = _RECONCILE_NOW + timedelta(seconds=_GRACE_SECONDS + 1)


@pytest.fixture
def sync_session_factory(setup_database):
    """提供绑定测试库的同步 session 工厂，用完释放连接池。"""
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _reconcile(
    session_factory,
    *,
    grace_seconds: int = _GRACE_SECONDS,
    now: datetime = _RECONCILE_NOW,
):
    """开独立会话跑一轮对账：回收跨两轮，隔离轮与回收轮的时钟由调用方推进。"""

    with session_factory() as session:
        return reconcile_import_storage(
            session,
            now=now,
            grace_seconds=grace_seconds,
        )


def _file_row_exists(session_factory, storage_key: str) -> bool:
    """以独立会话复查 File 行是否仍在：对账不得改动或删除被引用的行。"""

    with session_factory() as session:
        row_id = session.scalar(select(File.id).where(File.storage_key == storage_key))
    return row_id is not None


def test_reconciliation_removes_old_unreferenced_final_and_staging_only(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """校验对账只清理无引用的旧结果与暂存文件，保留最近与已引用文件。"""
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

    orphans = (orphan_pdf, orphan_html, orphan_staging)

    # 第一轮只隔离：三个孤儿换到隔离名、字节不动，removed_names 为空。
    isolation = _reconcile(sync_session_factory)

    assert isolation.removed_names == ()
    assert sorted(item.name for item in uploads.iterdir()) == sorted(
        (
            _reclaiming_name(orphan_pdf.name),
            _reclaiming_name(orphan_html.name),
            _reclaiming_name(orphan_staging.name),
            referenced_name,
            recent_orphan.name,
        )
    )
    for orphan in orphans:
        assert not orphan.exists()
        assert (uploads / _reclaiming_name(orphan.name)).read_bytes() == b"asset"
    assert isolation.protected_count == 5
    # 被引用的 File 行、其字节与宽限期内的新孤儿都不受影响。
    assert referenced_path.exists()
    assert referenced_path.read_bytes() == b"asset"
    assert recent_orphan.exists()
    assert _file_row_exists(sync_session_factory, f"uploads/{referenced_name}")

    # 第二轮（隔离年龄超过宽限期）才真正删除，且报告的是原始键名。
    reclamation = _reconcile(sync_session_factory, now=_RECLAIM_NOW)

    assert set(reclamation.removed_names) == {
        orphan_pdf.name,
        orphan_html.name,
        orphan_staging.name,
    }
    for orphan in orphans:
        assert not orphan.exists()
        assert not (uploads / _reclaiming_name(orphan.name)).exists()
    assert reclamation.protected_count == 2
    assert referenced_path.exists()
    assert referenced_path.read_bytes() == b"asset"
    assert recent_orphan.exists()
    assert _file_row_exists(sync_session_factory, f"uploads/{referenced_name}")


def test_reconciliation_unlinks_matching_symlink_without_touching_target(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """校验对账删除指向目标的软链但不影响目标文件与 inode。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    uploads = settings.STORAGE_ROOT / "uploads"
    uploads.mkdir(parents=True, mode=0o700)
    target = tmp_path / "outside.pdf"
    target.write_bytes(b"sentinel")
    target_inode = target.stat().st_ino
    orphan_link = uploads / f".{uuid.uuid4()}.pdf.staging"
    orphan_link.symlink_to(target)
    quarantine = uploads / _reclaiming_name(orphan_link.name)

    isolation_at = datetime.now(timezone.utc)

    # 第一轮只隔离链接自身：removed_names 为空，隔离名仍是指向同一目标的符号链接。
    isolation = _reconcile(
        sync_session_factory,
        now=isolation_at,
        grace_seconds=0,
    )

    assert isolation.removed_names == ()
    assert not os.path.lexists(orphan_link)
    assert quarantine.is_symlink()
    assert os.readlink(quarantine) == str(target)
    assert target.read_bytes() == b"sentinel"
    assert target.stat().st_ino == target_inode

    # 第二轮（隔离年龄已超过同一个宽限期）才 unlink，removed_names 报原始键名。
    reclamation = _reconcile(
        sync_session_factory,
        now=isolation_at + timedelta(seconds=1),
        grace_seconds=0,
    )

    assert reclamation.removed_names == (orphan_link.name,)
    assert not os.path.lexists(orphan_link)
    assert not os.path.lexists(quarantine)
    # 只删链接本身：uploads 之外的链接目标 inode 与内容都不动。
    assert target.read_bytes() == b"sentinel"
    assert target.stat().st_ino == target_inode


def test_storage_reconciliation_task_is_registered_in_beat():
    """校验存储对账任务已注册并挂到 beat 定时任务上。"""
    assert "app.tasks.storage_tasks" in celery_app.conf.include
    schedule = celery_app.conf.beat_schedule["reconcile-import-storage"]
    assert schedule["task"] == "app.tasks.reconcile_import_storage"
