"""模块职责：项目开发、运行与验收脚本（scripts/runtime_storage.py）。"""

from __future__ import annotations

import argparse
import ctypes
from dataclasses import asdict, dataclass
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile


MARKER_NAME = ".math-agent-storage-migration.json"
MARKER_VERSION = 1
EXPORT_MARKER_NAME = ".math-agent-storage-export.json"
EXPORT_MARKER_VERSION = 1
_AT_FDCWD = -100
_RENAME_EXCL = 0x00000004
_RENAME_NOREPLACE = 1


class StorageMigrationError(RuntimeError):
    """存储迁移失败时抛出的错误，消息即稳定的原因码。"""
    pass


@dataclass(frozen=True)
class StorageSummary:
    """存储树摘要：文件数与总字节数。"""
    files: int
    bytes: int


@dataclass(frozen=True)
class StorageMigrationResult:
    """迁移或导出检查的结果：动作名与目标存储摘要。"""
    action: str
    summary: StorageSummary


@dataclass(frozen=True)
class _StorageFingerprint:
    summary: StorageSummary
    sha256: str


@dataclass(frozen=True)
class _PublishedIdentity:
    device: int
    inode: int
    kind: str
    size: int | None = None
    sha256: str | None = None


@dataclass(frozen=True)
class _PublishedExportEntry:
    path: Path
    identity: _PublishedIdentity


def _summarize(root: Path) -> StorageSummary:
    files = 0
    total_bytes = 0
    for path in sorted(root.rglob("*")):
        if path.name == MARKER_NAME and path.parent == root:
            continue
        if path.is_symlink():
            raise StorageMigrationError("storage_symlink_rejected")
        if path.is_file():
            files += 1
            total_bytes += path.stat().st_size
    return StorageSummary(files=files, bytes=total_bytes)


def _read_marker(path: Path) -> StorageSummary:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload["version"] != MARKER_VERSION:
            raise ValueError("unsupported marker version")
        summary = payload["summary"]
        return StorageSummary(files=int(summary["files"]), bytes=int(summary["bytes"]))
    except (KeyError, TypeError, ValueError, json.JSONDecodeError, OSError) as error:
        raise StorageMigrationError("storage_marker_invalid") from error


def _validate_source_marker_name(source: Path) -> None:
    reserved_path = source / MARKER_NAME
    if reserved_path.is_symlink() or reserved_path.exists():
        raise StorageMigrationError("storage_reserved_marker_rejected")


def _target_marker_path(target: Path) -> Path:
    marker_path = target / MARKER_NAME
    if marker_path.is_symlink():
        raise StorageMigrationError("storage_symlink_rejected")
    return marker_path


def _write_marker(path: Path, summary: StorageSummary) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{MARKER_NAME}.",
        suffix=".tmp",
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(
                {
                    "version": MARKER_VERSION,
                    "summary": asdict(summary),
                },
                handle,
                sort_keys=True,
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _copy_source(source: Path, target: Path) -> None:
    for entry in sorted(source.iterdir()):
        destination = target / entry.name
        if entry.is_dir():
            shutil.copytree(entry, destination)
        else:
            shutil.copy2(entry, destination)


def _chown_tree(root: Path, uid: int | None, gid: int | None) -> None:
    if uid is None or gid is None:
        return
    for path in [root, *sorted(root.rglob("*"))]:
        os.chown(path, uid, gid, follow_symlinks=False)


def _fingerprint_export_tree(
    root: Path,
    *,
    ignore_legacy_marker: bool = False,
    ignore_export_marker: bool = False,
) -> _StorageFingerprint:
    if root.is_symlink() or not root.is_dir():
        raise StorageMigrationError("storage_directory_missing")

    digest = hashlib.sha256()
    files = 0
    total_bytes = 0
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root)
        if path.is_symlink():
            raise StorageMigrationError("storage_symlink_rejected")
        if len(relative.parts) == 1 and (
            (ignore_legacy_marker and path.name == MARKER_NAME)
            or (ignore_export_marker and path.name == EXPORT_MARKER_NAME)
        ):
            if not path.is_file():
                raise StorageMigrationError("storage_reserved_marker_rejected")
            continue

        encoded_path = relative.as_posix().encode("utf-8")
        if path.is_dir():
            digest.update(b"D\0" + encoded_path + b"\0")
            continue
        if not path.is_file():
            raise StorageMigrationError("storage_unsupported_entry")

        size = path.stat().st_size
        digest.update(b"F\0" + encoded_path + b"\0" + str(size).encode("ascii") + b"\0")
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
        digest.update(b"\0")
        files += 1
        total_bytes += size
    return _StorageFingerprint(
        summary=StorageSummary(files=files, bytes=total_bytes),
        sha256=digest.hexdigest(),
    )


def _export_marker_path(target: Path) -> Path:
    marker = target / EXPORT_MARKER_NAME
    if marker.is_symlink():
        raise StorageMigrationError("storage_symlink_rejected")
    return marker


def _read_export_marker(path: Path) -> _StorageFingerprint:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload["version"] != EXPORT_MARKER_VERSION:
            raise ValueError("unsupported export marker version")
        source = payload["source"]
        sha256 = str(source["sha256"])
        if len(sha256) != 64 or any(character not in "0123456789abcdef" for character in sha256):
            raise ValueError("invalid export digest")
        return _StorageFingerprint(
            summary=StorageSummary(
                files=int(source["files"]),
                bytes=int(source["bytes"]),
            ),
            sha256=sha256,
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError, OSError) as error:
        raise StorageMigrationError("storage_export_marker_invalid") from error


def _write_export_marker(path: Path, fingerprint: _StorageFingerprint) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{EXPORT_MARKER_NAME}.",
        suffix=".tmp",
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(
                {
                    "version": EXPORT_MARKER_VERSION,
                    "source": {
                        "files": fingerprint.summary.files,
                        "bytes": fingerprint.summary.bytes,
                        "sha256": fingerprint.sha256,
                    },
                },
                handle,
                sort_keys=True,
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _validate_export_source(source: Path) -> None:
    marker = source / EXPORT_MARKER_NAME
    if marker.is_symlink() or marker.exists():
        raise StorageMigrationError("storage_reserved_marker_rejected")


def _copy_export_source(source: Path, staging: Path) -> None:
    for path in sorted(source.rglob("*"), key=lambda item: item.relative_to(source).as_posix()):
        relative = path.relative_to(source)
        if path.is_symlink():
            raise StorageMigrationError("storage_symlink_rejected")
        if len(relative.parts) == 1 and path.name == MARKER_NAME:
            if not path.is_file():
                raise StorageMigrationError("storage_reserved_marker_rejected")
            continue

        destination = staging / relative
        if path.is_dir():
            destination.mkdir(parents=True, exist_ok=True)
        elif path.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination, follow_symlinks=False)
        else:
            raise StorageMigrationError("storage_unsupported_entry")


def _regular_file_identity(path: Path) -> _PublishedIdentity:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        file_fd = os.open(path, flags)
    except OSError as error:
        raise StorageMigrationError("storage_target_conflict") from error
    try:
        before = os.fstat(file_fd)
        if not stat.S_ISREG(before.st_mode):
            raise StorageMigrationError("storage_target_conflict")
        digest = hashlib.sha256()
        offset = 0
        while chunk := os.pread(file_fd, 1024 * 1024, offset):
            digest.update(chunk)
            offset += len(chunk)
        after = os.fstat(file_fd)
        if (
            before.st_dev != after.st_dev
            or before.st_ino != after.st_ino
            or before.st_size != after.st_size
        ):
            raise StorageMigrationError("storage_target_conflict")
        return _PublishedIdentity(
            device=before.st_dev,
            inode=before.st_ino,
            kind="file",
            size=before.st_size,
            sha256=digest.hexdigest(),
        )
    finally:
        os.close(file_fd)


def _published_identity(path: Path) -> _PublishedIdentity:
    try:
        metadata = path.lstat()
    except OSError as error:
        raise StorageMigrationError("storage_target_conflict") from error
    if stat.S_ISLNK(metadata.st_mode):
        raise StorageMigrationError("storage_symlink_rejected")
    if stat.S_ISDIR(metadata.st_mode):
        return _PublishedIdentity(
            device=metadata.st_dev,
            inode=metadata.st_ino,
            kind="directory",
        )
    if stat.S_ISREG(metadata.st_mode):
        return _regular_file_identity(path)
    raise StorageMigrationError("storage_unsupported_entry")


def _remove_export_entry(entry: _PublishedExportEntry) -> None:
    path = entry.path
    try:
        quarantine_root = Path(
            tempfile.mkdtemp(
                dir=path.parent,
                prefix=".math-agent-storage-rollback.",
            )
        )
    except OSError:
        return
    quarantined = quarantine_root / path.name
    moved = False
    try:
        # Rename first so identity validation and deletion apply to the same inode.
        # A concurrent replacement is captured in quarantine and is never unlinked.
        os.rename(path, quarantined)
        moved = True
        try:
            current = _published_identity(quarantined)
        except StorageMigrationError:
            _restore_quarantined_entry(path, quarantined)
            return
        if current != entry.identity:
            _restore_quarantined_entry(path, quarantined)
            return
        if entry.identity.kind == "file":
            quarantined.unlink()
        elif entry.identity.kind == "directory":
            if any(quarantined.iterdir()):
                _restore_quarantined_entry(path, quarantined)
                return
            quarantined.rmdir()
    except OSError:
        # Never recurse into or overwrite an entry changed by another process.
        if moved:
            _restore_quarantined_entry(path, quarantined)
    finally:
        try:
            quarantine_root.rmdir()
        except OSError:
            # A non-empty quarantine is retained as recovery evidence.
            pass


def _restore_quarantined_entry(path: Path, quarantined: Path) -> bool:
    """Restore a concurrently changed entry unless its original name was recreated."""

    try:
        if path.exists() or path.is_symlink() or not quarantined.exists():
            return False
        _rename_no_replace(quarantined, path)
        return True
    except OSError:
        return False


def _rename_no_replace(source: Path, destination: Path) -> None:
    """Atomically rename without replacing a concurrently created destination."""

    libc = ctypes.CDLL(None, use_errno=True)
    encoded_source = os.fsencode(source)
    encoded_destination = os.fsencode(destination)
    result: int | None = None

    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        renamex_np = libc.renamex_np
        renamex_np.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        renamex_np.restype = ctypes.c_int
        result = renamex_np(encoded_source, encoded_destination, _RENAME_EXCL)
    elif hasattr(libc, "renameat2"):
        renameat2 = libc.renameat2
        renameat2.argtypes = (
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        )
        renameat2.restype = ctypes.c_int
        result = renameat2(
            _AT_FDCWD,
            encoded_source,
            _AT_FDCWD,
            encoded_destination,
            _RENAME_NOREPLACE,
        )

    if result is not None:
        if result == 0:
            return
        error_number = ctypes.get_errno()
        raise OSError(
            error_number,
            os.strerror(error_number),
            os.fspath(destination),
        )

    if source.is_file():
        os.link(source, destination, follow_symlinks=False)
        source.unlink()
        return
    raise OSError(
        errno.ENOTSUP,
        "atomic no-replace rename is unavailable",
        os.fspath(destination),
    )


def _publish_export_entry(
    source: Path,
    destination: Path,
    published: list[_PublishedExportEntry],
) -> None:
    if source.is_symlink():
        raise StorageMigrationError("storage_symlink_rejected")
    if source.is_dir():
        try:
            destination.mkdir()
        except FileExistsError as error:
            raise StorageMigrationError("storage_target_conflict") from error
        published.append(
            _PublishedExportEntry(destination, _published_identity(destination))
        )
        for child in sorted(source.iterdir(), key=lambda item: item.name):
            _publish_export_entry(child, destination / child.name, published)
        shutil.copystat(source, destination, follow_symlinks=False)
        source.rmdir()
        return
    if not source.is_file():
        raise StorageMigrationError("storage_unsupported_entry")
    expected = _published_identity(source)
    try:
        os.link(source, destination, follow_symlinks=False)
    except FileExistsError as error:
        raise StorageMigrationError("storage_target_conflict") from error
    if _published_identity(destination) != expected:
        raise StorageMigrationError("storage_target_conflict")
    published.append(_PublishedExportEntry(destination, expected))
    source.unlink()


def export_storage(source: Path, target: Path) -> StorageMigrationResult:
    """把卷内存储导出到宿主目录：已有导出标记则复核，否则复制并写标记。"""
    source = Path(source)
    target = Path(target)
    if source.is_symlink() or target.is_symlink() or not source.is_dir() or not target.is_dir():
        raise StorageMigrationError("storage_directory_missing")

    _validate_export_source(source)
    source_before = _fingerprint_export_tree(source, ignore_legacy_marker=True)
    marker_path = _export_marker_path(target)
    target_fingerprint = _fingerprint_export_tree(target, ignore_export_marker=True)

    if marker_path.exists():
        marker_fingerprint = _read_export_marker(marker_path)
        if marker_fingerprint != source_before:
            raise StorageMigrationError("storage_source_changed")
        return StorageMigrationResult(
            action="already_exported",
            summary=target_fingerprint.summary,
        )

    if any(target.iterdir()):
        if target_fingerprint != source_before:
            raise StorageMigrationError("storage_target_conflict")
        _write_export_marker(marker_path, source_before)
        return StorageMigrationResult(
            action="already_exported",
            summary=source_before.summary,
        )

    staging = Path(
        tempfile.mkdtemp(
            dir=target,
            prefix=".math-agent-storage-export.",
        )
    )
    try:
        _copy_export_source(source, staging)
        staged_fingerprint = _fingerprint_export_tree(staging)
        source_after = _fingerprint_export_tree(source, ignore_legacy_marker=True)
        if source_after != source_before:
            raise StorageMigrationError("storage_source_changed")
        if staged_fingerprint != source_before:
            raise StorageMigrationError("storage_verification_failed")

        published: list[_PublishedExportEntry] = []
        try:
            if any(entry != staging for entry in target.iterdir()):
                raise StorageMigrationError("storage_target_conflict")
            for entry in sorted(staging.iterdir(), key=lambda item: item.name):
                _publish_export_entry(entry, target / entry.name, published)
            staging.rmdir()
            source_after_publish = _fingerprint_export_tree(
                source,
                ignore_legacy_marker=True,
            )
            if source_after_publish != source_before:
                raise StorageMigrationError("storage_source_changed")
            if _fingerprint_export_tree(target) != source_before:
                raise StorageMigrationError("storage_target_conflict")
        except StorageMigrationError:
            for destination in reversed(published):
                _remove_export_entry(destination)
            raise
        except OSError as error:
            for destination in reversed(published):
                _remove_export_entry(destination)
            raise StorageMigrationError("storage_export_publish_failed") from error

        _write_export_marker(marker_path, source_before)
        return StorageMigrationResult(
            action="exported",
            summary=source_before.summary,
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def check_export_storage(source: Path, target: Path) -> StorageMigrationResult:
    """只读检查卷到宿主的导出状态，返回 ready/no_data/export_required 之一。"""
    source = Path(source)
    target = Path(target)
    if source.is_symlink() or target.is_symlink() or not source.is_dir() or not target.is_dir():
        raise StorageMigrationError("storage_directory_missing")

    _validate_export_source(source)
    source_fingerprint = _fingerprint_export_tree(source, ignore_legacy_marker=True)
    target_fingerprint = _fingerprint_export_tree(target, ignore_export_marker=True)
    marker_path = _export_marker_path(target)
    result_summary = source_fingerprint.summary
    if marker_path.exists():
        marker_fingerprint = _read_export_marker(marker_path)
        if marker_fingerprint != source_fingerprint:
            raise StorageMigrationError("storage_source_changed")
        action = "ready"
        result_summary = target_fingerprint.summary
    elif not any(target.iterdir()):
        empty_digest = hashlib.sha256().hexdigest()
        action = (
            "no_data"
            if source_fingerprint.summary.files == 0
            and source_fingerprint.sha256 == empty_digest
            else "export_required"
        )
    elif target_fingerprint == source_fingerprint:
        action = "ready"
    else:
        raise StorageMigrationError("storage_target_conflict")
    return StorageMigrationResult(action=action, summary=result_summary)


def check_local_export_status(
    target: Path,
    *,
    source_available: bool,
) -> StorageMigrationResult:
    """不挂载源卷，仅按导出标记与源可用性判断本地导出状态。"""
    target = Path(target)
    if target.is_symlink() or not target.is_dir():
        raise StorageMigrationError("storage_directory_missing")

    target_fingerprint = _fingerprint_export_tree(target, ignore_export_marker=True)
    marker_path = _export_marker_path(target)
    if marker_path.exists():
        _read_export_marker(marker_path)
        action = "ready"
    elif any(target.iterdir()):
        raise StorageMigrationError("storage_target_conflict")
    else:
        action = "export_required" if source_available else "no_data"
    return StorageMigrationResult(action=action, summary=target_fingerprint.summary)


def migrate_storage(
    source: Path,
    target: Path,
    *,
    target_uid: int | None = None,
    target_gid: int | None = None,
) -> StorageMigrationResult:
    """把旧存储一次性迁移到目标目录：写标记防重复，并按需调整属主。"""
    source = Path(source)
    target = Path(target)
    if not source.is_dir() or not target.is_dir():
        raise StorageMigrationError("storage_directory_missing")

    _validate_source_marker_name(source)
    source_summary = _summarize(source)
    marker_path = _target_marker_path(target)
    if marker_path.exists():
        marker_summary = _read_marker(marker_path)
        if marker_summary != source_summary:
            raise StorageMigrationError("storage_source_changed")
        return StorageMigrationResult(
            action="already_migrated",
            summary=marker_summary,
        )

    if any(target.iterdir()):
        raise StorageMigrationError("storage_target_conflict")

    _copy_source(source, target)
    target_summary = _summarize(target)
    if target_summary != source_summary:
        raise StorageMigrationError("storage_verification_failed")
    _write_marker(marker_path, source_summary)
    _chown_tree(target, target_uid, target_gid)
    return StorageMigrationResult(action="migrated", summary=source_summary)


def check_storage(source: Path, target: Path) -> StorageMigrationResult:
    """只读检查迁移状态，返回 ready/initialization_required，异常时抛稳定原因码。"""
    source = Path(source)
    target = Path(target)
    if not source.is_dir() or not target.is_dir():
        raise StorageMigrationError("storage_directory_missing")

    _validate_source_marker_name(source)
    source_summary = _summarize(source)
    marker_path = _target_marker_path(target)
    if marker_path.exists():
        marker_summary = _read_marker(marker_path)
        if marker_summary != source_summary:
            raise StorageMigrationError("storage_source_changed")
        return StorageMigrationResult(action="ready", summary=marker_summary)

    if any(target.iterdir()):
        raise StorageMigrationError("storage_target_conflict")
    if any(source.iterdir()):
        raise StorageMigrationError("storage_migration_required")
    return StorageMigrationResult(
        action="initialization_required",
        summary=source_summary,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Migrate legacy runtime storage")
    subparsers = parser.add_subparsers(dest="command", required=True)
    migrate = subparsers.add_parser("migrate", help="copy legacy storage once")
    migrate.add_argument("--source", type=Path, required=True)
    migrate.add_argument("--target", type=Path, required=True)
    migrate.add_argument("--target-uid", type=int)
    migrate.add_argument("--target-gid", type=int)
    check = subparsers.add_parser("check", help="check storage migration state")
    check.add_argument("--source", type=Path, required=True)
    check.add_argument("--target", type=Path, required=True)
    export = subparsers.add_parser("export", help="export volume storage to the host")
    export.add_argument("--source", type=Path, required=True)
    export.add_argument("--target", type=Path, required=True)
    check_export = subparsers.add_parser(
        "check-export",
        help="check volume-to-host export state",
    )
    check_export.add_argument("--source", type=Path, required=True)
    check_export.add_argument("--target", type=Path, required=True)
    local_status = subparsers.add_parser(
        "local-status",
        help="check the local export marker without mounting the source",
    )
    local_status.add_argument("--target", type=Path, required=True)
    local_status.add_argument("--source-available", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    """按 migrate/check/export/check-export/local-status 子命令分发，失败只输出原因码并返回 1。"""
    arguments = _build_parser().parse_args(argv)
    try:
        if arguments.command == "migrate":
            result = migrate_storage(
                arguments.source,
                arguments.target,
                target_uid=arguments.target_uid,
                target_gid=arguments.target_gid,
            )
        elif arguments.command == "check":
            result = check_storage(arguments.source, arguments.target)
        elif arguments.command == "export":
            result = export_storage(arguments.source, arguments.target)
        elif arguments.command == "check-export":
            result = check_export_storage(arguments.source, arguments.target)
        else:
            result = check_local_export_status(
                arguments.target,
                source_available=arguments.source_available,
            )
    except StorageMigrationError as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception:
        print("storage_migration_failed", file=sys.stderr)
        return 1

    print(
        f"action={result.action} "
        f"files={result.summary.files} "
        f"bytes={result.summary.bytes}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
