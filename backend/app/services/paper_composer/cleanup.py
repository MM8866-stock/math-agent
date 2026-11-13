"""Two-phase garbage collection confined to unreferenced composer resources.

Paper/snapshot deletion commits before any file is unlinked. A second, fresh
READ COMMITTED transaction takes the promotion lock and checks current references;
therefore a database rollback cannot resurrect a saved paper whose image is gone.
"""

from __future__ import annotations

import errno
import os
import re
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ComposerResource, ComposerSnapshot, ComposerSnapshotFigure, ComposedPaper,
    ComposedPaperItem, DifficultyReferenceEntry, File,
)
from app.services.paper_composer.previews import lock_composer_resources
from app.utils.errors import BusinessError, ErrorCode

_ORPHAN_GRACE = timedelta(hours=24)
_SERVER_FILE = re.compile(r"(?:[0-9a-f]{32}\.(?:png|jpg|gif|webp|bmp|tif)|\.[0-9a-f]{32}\.tmp)")
_RESOURCE_SUFFIX = {
    "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif",
    "image/webp": "webp", "image/bmp": "bmp", "image/tiff": "tif",
}


async def _begin_cleanup_transaction(db: AsyncSession) -> None:
    if db.in_transaction():
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "资源回收需要独立、未使用的事务")
    await db.connection(execution_options={"isolation_level": "READ COMMITTED"})
    await db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))


def _open_namespace(storage_root: Path) -> int | None:
    """Open every absolute directory component without following symbolic links."""
    absolute_root = Path(os.path.abspath(storage_root))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(absolute_root.anchor, flags)
    try:
        for component in (*absolute_root.parts[1:], "composer"):
            next_descriptor = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_descriptor
        return descriptor
    except FileNotFoundError:
        os.close(descriptor)
        return None
    except BaseException:
        os.close(descriptor)
        raise


def _unlink_server_file(descriptor: int, name: str, *, cutoff: float) -> str:
    """Verify the exact flat, regular-file target before a descriptor-relative unlink.

    A recently touched file waits for the same grace as an untracked temporary
    copy. The open file and directory entry must still describe the same inode;
    no symbolic link or directory is removed, even when it has a UUID filename.
    """
    if _SERVER_FILE.fullmatch(name) is None:
        raise OSError(errno.EINVAL, "Not a composer-managed filename")
    try:
        before = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
    except FileNotFoundError:
        return "missing"
    if not stat.S_ISREG(before.st_mode):
        raise OSError(errno.EINVAL, "Not a regular composer file")
    file_descriptor = os.open(
        name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor,
    )
    try:
        opened = os.fstat(file_descriptor)
        current = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        if (
            not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(current.st_mode)
            or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            != (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns)
            or (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns)
            != (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns)
        ):
            raise OSError(errno.EINVAL, "Composer file changed during verification")
        if current.st_mtime >= cutoff:
            return "fresh"
        # The absolute namespace was opened component by component above; name
        # is a verified server filename and this entry matches the open inode.
        os.unlink(name, dir_fd=descriptor)
        return "deleted"
    finally:
        os.close(file_descriptor)


async def _remove_expired_metadata(
    db: AsyncSession, *, now: datetime, cutoff: datetime, counts: dict[str, int],
) -> None:
    await _begin_cleanup_transaction(db)
    paper_ids = list((await db.scalars(
        select(ComposedPaper.id).where(
            ComposedPaper.state == "preview", ComposedPaper.expires_at <= now,
        ).order_by(ComposedPaper.id).with_for_update(skip_locked=True),
    )).all())
    await lock_composer_resources(db)
    # Recheck under the same locks; receipts are independent historical rows and
    # are deliberately never deleted or nulled by this collector.
    if paper_ids:
        removed = (await db.scalars(
            delete(ComposedPaper).where(
                ComposedPaper.id.in_(paper_ids), ComposedPaper.state == "preview",
                ComposedPaper.expires_at <= now,
            ).returning(ComposedPaper.id).execution_options(synchronize_session=False),
        )).all()
        counts["previews_removed"] = len(removed)
    has_item = select(ComposedPaperItem.id).where(
        ComposedPaperItem.snapshot_id == ComposerSnapshot.id,
    ).exists()
    has_reference_entry = select(DifficultyReferenceEntry.id).where(
        DifficultyReferenceEntry.snapshot_id == ComposerSnapshot.id,
    ).exists()
    snapshot_ids = list((await db.scalars(
        select(ComposerSnapshot.id).where(
            ComposerSnapshot.created_at < cutoff, ~has_item, ~has_reference_entry,
        ).order_by(ComposerSnapshot.id).with_for_update(skip_locked=True),
    )).all())
    if snapshot_ids:
        removed = (await db.scalars(
            delete(ComposerSnapshot).where(
                ComposerSnapshot.id.in_(snapshot_ids), ComposerSnapshot.created_at < cutoff,
                ~has_item, ~has_reference_entry,
            ).returning(ComposerSnapshot.id).execution_options(synchronize_session=False),
        )).all()
        counts["snapshots_removed"] = len(removed)
    await db.commit()


async def _remove_unreferenced_files(
    db: AsyncSession, *, cutoff: datetime, storage_root: Path, counts: dict[str, int],
) -> None:
    await _begin_cleanup_transaction(db)
    await lock_composer_resources(db)
    has_figure = select(ComposerSnapshotFigure.id).where(
        ComposerSnapshotFigure.resource_id == ComposerResource.id,
    ).exists()
    resources = list((await db.scalars(
        select(ComposerResource).where(
            ComposerResource.created_at < cutoff, ~has_figure,
        ).order_by(ComposerResource.id).with_for_update(skip_locked=True)
        .execution_options(populate_existing=True),
    )).all())
    source_keys = set((await db.scalars(
        select(File.storage_key).where(File.storage_key.startswith("composer/")),
    )).all())
    descriptor: int | None = None
    namespace_invalid = False
    try:
        try:
            descriptor = _open_namespace(storage_root)
        except OSError:
            namespace_invalid = True
            counts["ignored_files"] += 1
        for resource in resources:
            suffix = _RESOURCE_SUFFIX.get(resource.mime_type)
            expected_key = f"composer/{resource.id.hex}.{suffix}" if suffix else None
            if resource.storage_key in source_keys:
                continue
            if namespace_invalid or resource.storage_key != expected_key:
                counts["file_errors"] += 1
                continue
            try:
                result = "missing" if descriptor is None else _unlink_server_file(
                    descriptor, resource.storage_key.removeprefix("composer/"),
                    cutoff=cutoff.timestamp(),
                )
            except OSError:
                counts["file_errors"] += 1
                continue
            if result == "fresh":
                continue
            # Phase one has already committed removal of all expired references.
            # The resource row and promotion lock prevent a new figure reference
            # while we unlink. A DELETE failure leaves only an unreferenced row.
            removed = (await db.scalars(
                delete(ComposerResource).where(
                    ComposerResource.id == resource.id, ~has_figure,
                ).returning(ComposerResource.id).execution_options(synchronize_session=False),
            )).all()
            counts["resources_removed"] += len(removed)
        protected = source_keys | set((await db.scalars(select(ComposerResource.storage_key))).all())
        if descriptor is not None:
            for name in sorted(os.listdir(descriptor)):
                if f"composer/{name}" in protected:
                    continue
                if _SERVER_FILE.fullmatch(name) is None:
                    counts["ignored_files"] += 1
                    continue
                try:
                    result = _unlink_server_file(descriptor, name, cutoff=cutoff.timestamp())
                except OSError as exc:
                    if exc.errno in {errno.EINVAL, errno.ELOOP, errno.EISDIR, errno.ENOTDIR}:
                        counts["ignored_files"] += 1
                    else:
                        counts["file_errors"] += 1
                    continue
                if result == "deleted":
                    counts["orphan_files_removed"] += 1
        await db.commit()
    finally:
        if descriptor is not None:
            os.close(descriptor)


async def cleanup_expired(
    db: AsyncSession, *, now: datetime, storage_root: Path,
) -> dict[str, int]:
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "资源回收时间必须包含时区")
    now = now.astimezone(timezone.utc)
    counts = {
        "previews_removed": 0, "snapshots_removed": 0, "resources_removed": 0,
        "orphan_files_removed": 0, "file_errors": 0, "ignored_files": 0,
    }
    try:
        await _remove_expired_metadata(db, now=now, cutoff=now - _ORPHAN_GRACE, counts=counts)
        await _remove_unreferenced_files(
            db, cutoff=now - _ORPHAN_GRACE, storage_root=storage_root, counts=counts,
        )
        return counts
    except BaseException:
        if db.in_transaction():
            await db.rollback()
        raise
