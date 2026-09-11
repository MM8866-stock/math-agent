"""导入存储中硬崩遗留文件的安全对账清理。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import os
import re
import stat

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import File
from app.services.imports.files import _open_uploads_directory


_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_FINAL_PATTERN = re.compile(rf"^(?P<id>{_UUID})\.(?:pdf|html|split\.json)$")
_STAGING_PATTERN = re.compile(rf"^\.(?P<id>{_UUID})\.(?P<ext>pdf|html|split\.json)\.staging$")


@dataclass(frozen=True)
class StorageReconciliationResult:
    """一次安全对账的删除摘要。"""

    removed_names: tuple[str, ...]
    protected_count: int
    ignored_count: int


def reconcile_import_storage(
    db: Session,
    *,
    now: datetime | None = None,
    grace_seconds: int,
) -> StorageReconciliationResult:
    """删除超过宽限期且数据库未引用的导入 final/staging 文件。"""

    active_now = now or datetime.now(timezone.utc)
    referenced_keys = set(
        db.scalars(select(File.storage_key).where(File.storage_key.like("uploads/%")))
    )
    db.rollback()
    try:
        uploads_fd = _open_uploads_directory(create=False)
    except FileNotFoundError:
        return StorageReconciliationResult((), 0, 0)
    removed: list[str] = []
    protected_count = 0
    ignored_count = 0
    try:
        for name in os.listdir(uploads_fd):
            storage_key = _storage_key_for_candidate(name)
            if storage_key is None:
                ignored_count += 1
                continue
            try:
                file_stat = os.stat(name, dir_fd=uploads_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not (stat.S_ISREG(file_stat.st_mode) or stat.S_ISLNK(file_stat.st_mode)):
                ignored_count += 1
                continue
            if active_now.timestamp() - file_stat.st_mtime < grace_seconds:
                protected_count += 1
                continue
            if storage_key in referenced_keys:
                protected_count += 1
                continue
            if _is_currently_referenced(db, storage_key):
                protected_count += 1
                continue
            try:
                os.unlink(name, dir_fd=uploads_fd)
            except FileNotFoundError:
                continue
            removed.append(name)
        if removed:
            os.fsync(uploads_fd)
    finally:
        os.close(uploads_fd)
    return StorageReconciliationResult(
        removed_names=tuple(sorted(removed)),
        protected_count=protected_count,
        ignored_count=ignored_count,
    )


def _storage_key_for_candidate(name: str) -> str | None:
    if _FINAL_PATTERN.fullmatch(name):
        return f"uploads/{name}"
    staging = _STAGING_PATTERN.fullmatch(name)
    if staging:
        return f"uploads/{staging.group('id')}.{staging.group('ext')}"
    return None


def _is_currently_referenced(db: Session, storage_key: str) -> bool:
    referenced = db.scalar(select(File.id).where(File.storage_key == storage_key))
    db.rollback()
    return referenced is not None
