from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile


MARKER_NAME = ".math-agent-storage-migration.json"
MARKER_VERSION = 1


class StorageMigrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class StorageSummary:
    files: int
    bytes: int


@dataclass(frozen=True)
class StorageMigrationResult:
    action: str
    summary: StorageSummary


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


def migrate_storage(
    source: Path,
    target: Path,
    *,
    target_uid: int | None = None,
    target_gid: int | None = None,
) -> StorageMigrationResult:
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
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = _build_parser().parse_args(argv)
    try:
        if arguments.command == "migrate":
            result = migrate_storage(
                arguments.source,
                arguments.target,
                target_uid=arguments.target_uid,
                target_gid=arguments.target_gid,
            )
        else:
            result = check_storage(arguments.source, arguments.target)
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
