from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import scripts.runtime_storage as runtime_storage


REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "runtime_storage.py"


class RuntimeStorageTests(unittest.TestCase):
    def _run_storage(
        self,
        command: str,
        source: Path,
        target: Path,
    ) -> subprocess.CompletedProcess[str]:
        self.assertTrue(SCRIPT_PATH.is_file(), "runtime_storage.py is missing")
        return subprocess.run(
            (
                sys.executable,
                str(SCRIPT_PATH),
                command,
                "--source",
                str(source),
                "--target",
                str(target),
            ),
            cwd=REPO_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )

    def _migrate(
        self,
        source: Path,
        target: Path,
    ) -> subprocess.CompletedProcess[str]:
        return self._run_storage("migrate", source, target)

    def _check(
        self,
        source: Path,
        target: Path,
    ) -> subprocess.CompletedProcess[str]:
        return self._run_storage("check", source, target)

    def test_migrates_nested_storage_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            (source / "papers").mkdir(parents=True)
            target.mkdir()
            (source / "papers" / "one.pdf").write_bytes(b"pdf-one")
            (source / "metadata.json").write_text("{}", encoding="utf-8")

            first = self._migrate(source, target)
            second = self._migrate(source, target)

            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertIn("action=migrated", first.stdout)
            self.assertIn("files=2", first.stdout)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn("action=already_migrated", second.stdout)
            self.assertEqual((target / "papers" / "one.pdf").read_bytes(), b"pdf-one")
            self.assertEqual((target / "metadata.json").read_text(encoding="utf-8"), "{}")
            self.assertTrue((target / ".math-agent-storage-migration.json").is_file())

    def test_rejects_a_nonempty_target_without_migration_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            (source / "source.txt").write_text("source", encoding="utf-8")
            (target / "unrelated.txt").write_text("keep", encoding="utf-8")

            completed = self._migrate(source, target)

            self.assertNotEqual(completed.returncode, 0)
            self.assertIn("storage_target_conflict", completed.stderr)
            self.assertEqual((target / "unrelated.txt").read_text(), "keep")
            self.assertTrue((source / "source.txt").is_file())

    def test_rejects_source_changes_after_a_completed_migration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            (source / "one.txt").write_text("one", encoding="utf-8")
            first = self._migrate(source, target)
            self.assertEqual(first.returncode, 0, first.stderr)
            (source / "two.txt").write_text("two", encoding="utf-8")

            completed = self._migrate(source, target)

            self.assertNotEqual(completed.returncode, 0)
            self.assertIn("storage_source_changed", completed.stderr)
            self.assertFalse((target / "two.txt").exists())

    def test_allows_application_data_to_change_after_migration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            (source / "original.txt").write_text("original", encoding="utf-8")
            first = self._migrate(source, target)
            self.assertEqual(first.returncode, 0, first.stderr)
            (target / "generated.txt").write_text("generated", encoding="utf-8")

            completed = self._migrate(source, target)

            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("action=already_migrated", completed.stdout)
            self.assertEqual(
                (target / "generated.txt").read_text(encoding="utf-8"),
                "generated",
            )

    def test_check_allows_empty_storage_initialization(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()

            completed = self._check(source, target)

            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("action=initialization_required", completed.stdout)

    def test_check_requires_explicit_nonempty_source_migration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            (source / "legacy.txt").write_text("legacy", encoding="utf-8")

            completed = self._check(source, target)

            self.assertNotEqual(completed.returncode, 0)
            self.assertIn("storage_migration_required", completed.stderr)

    def test_check_accepts_migrated_storage_with_application_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            (source / "legacy.txt").write_text("legacy", encoding="utf-8")
            migrated = self._migrate(source, target)
            self.assertEqual(migrated.returncode, 0, migrated.stderr)
            (target / "generated.txt").write_text("generated", encoding="utf-8")

            completed = self._check(source, target)

            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("action=ready", completed.stdout)

    def test_rejects_symbolic_links_without_copying_them(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            outside = root / "outside.txt"
            outside.write_text("outside", encoding="utf-8")
            (source / "link.txt").symlink_to(outside)

            completed = self._migrate(source, target)

            self.assertNotEqual(completed.returncode, 0)
            self.assertIn("storage_symlink_rejected", completed.stderr)
            self.assertEqual(list(target.iterdir()), [])

    def test_rejects_the_reserved_marker_name_in_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            marker = source / ".math-agent-storage-migration.json"
            marker.write_text("legacy payload", encoding="utf-8")

            completed = self._migrate(source, target)

            self.assertNotEqual(completed.returncode, 0)
            self.assertIn("storage_reserved_marker_rejected", completed.stderr)
            self.assertEqual(list(target.iterdir()), [])

    def test_rejects_a_symbolic_link_as_the_target_marker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            outside = root / "outside.json"
            outside.write_text(
                '{"summary":{"bytes":0,"files":0},"version":1}',
                encoding="utf-8",
            )
            (target / ".math-agent-storage-migration.json").symlink_to(outside)

            completed = self._migrate(source, target)

            self.assertNotEqual(completed.returncode, 0)
            self.assertIn("storage_symlink_rejected", completed.stderr)
            self.assertEqual(
                outside.read_text(encoding="utf-8"),
                '{"summary":{"bytes":0,"files":0},"version":1}',
            )

    def test_exports_volume_storage_without_copying_legacy_marker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            (source / "papers").mkdir(parents=True)
            target.mkdir()
            (source / "papers" / "one.pdf").write_bytes(b"pdf-one")
            (source / runtime_storage.MARKER_NAME).write_text(
                "legacy migration metadata",
                encoding="utf-8",
            )

            first = runtime_storage.export_storage(source, target)
            second = runtime_storage.export_storage(source, target)

            self.assertEqual(first.action, "exported")
            self.assertEqual(second.action, "already_exported")
            self.assertEqual(first.summary.files, 1)
            self.assertEqual(first.summary.bytes, len(b"pdf-one"))
            self.assertEqual((target / "papers" / "one.pdf").read_bytes(), b"pdf-one")
            self.assertFalse((target / runtime_storage.MARKER_NAME).exists())
            self.assertTrue((target / runtime_storage.EXPORT_MARKER_NAME).is_file())
            self.assertTrue((source / runtime_storage.MARKER_NAME).is_file())

    def test_export_marker_allows_native_incremental_work_but_tracks_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            (source / "legacy.txt").write_text("legacy", encoding="utf-8")
            runtime_storage.export_storage(source, target)

            (target / "legacy.txt").unlink()
            (target / "native.txt").write_text("native", encoding="utf-8")

            self.assertEqual(
                runtime_storage.check_local_export_status(
                    target,
                    source_available=True,
                ).action,
                "ready",
            )
            self.assertEqual(
                runtime_storage.check_export_storage(source, target).action,
                "ready",
            )
            repeated = runtime_storage.export_storage(source, target)
            self.assertEqual(repeated.action, "already_exported")
            self.assertEqual((target / "native.txt").read_text(encoding="utf-8"), "native")
            self.assertFalse((target / "legacy.txt").exists())

            (source / "changed.txt").write_text("changed", encoding="utf-8")
            for operation in (
                lambda: runtime_storage.check_export_storage(source, target),
                lambda: runtime_storage.export_storage(source, target),
            ):
                with self.assertRaisesRegex(
                    runtime_storage.StorageMigrationError,
                    "storage_source_changed",
                ):
                    operation()

    def test_export_marker_still_rejects_invalid_metadata_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            (source / "legacy.txt").write_text("legacy", encoding="utf-8")
            runtime_storage.export_storage(source, target)

            marker = target / runtime_storage.EXPORT_MARKER_NAME
            marker.write_text("{}", encoding="utf-8")
            for operation in (
                lambda: runtime_storage.check_local_export_status(
                    target,
                    source_available=True,
                ),
                lambda: runtime_storage.check_export_storage(source, target),
            ):
                with self.assertRaisesRegex(
                    runtime_storage.StorageMigrationError,
                    "storage_export_marker_invalid",
                ):
                    operation()

            runtime_storage._write_export_marker(
                marker,
                runtime_storage._fingerprint_export_tree(
                    source,
                    ignore_legacy_marker=True,
                ),
            )
            outside = root / "outside.txt"
            outside.write_text("outside", encoding="utf-8")
            (target / "unsafe-link").symlink_to(outside)
            for operation in (
                lambda: runtime_storage.check_local_export_status(
                    target,
                    source_available=True,
                ),
                lambda: runtime_storage.check_export_storage(source, target),
            ):
                with self.assertRaisesRegex(
                    runtime_storage.StorageMigrationError,
                    "storage_symlink_rejected",
                ):
                    operation()

    def test_export_adopts_identical_target_and_rejects_same_size_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            identical = root / "identical"
            conflict = root / "conflict"
            for path in (source, identical, conflict):
                path.mkdir()
            (source / "value.bin").write_bytes(b"source")
            (identical / "value.bin").write_bytes(b"source")
            (conflict / "value.bin").write_bytes(b"target")

            adopted = runtime_storage.export_storage(source, identical)

            self.assertEqual(adopted.action, "already_exported")
            self.assertEqual((identical / "value.bin").read_bytes(), b"source")
            with self.assertRaisesRegex(
                runtime_storage.StorageMigrationError,
                "storage_target_conflict",
            ):
                runtime_storage.export_storage(source, conflict)
            self.assertEqual((source / "value.bin").read_bytes(), b"source")
            self.assertEqual((conflict / "value.bin").read_bytes(), b"target")
            self.assertFalse((conflict / runtime_storage.EXPORT_MARKER_NAME).exists())

    def test_export_rejects_symlinks_without_touching_external_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            outside = root / "outside.txt"
            outside.write_text("keep", encoding="utf-8")
            (source / "linked.txt").symlink_to(outside)

            with self.assertRaisesRegex(
                runtime_storage.StorageMigrationError,
                "storage_symlink_rejected",
            ):
                runtime_storage.export_storage(source, target)

            self.assertEqual(outside.read_text(encoding="utf-8"), "keep")
            self.assertEqual(list(target.iterdir()), [])

    def test_export_source_change_or_bad_copy_never_publishes_partial_target(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            source_file = source / "value.bin"
            source_file.write_bytes(b"before")
            real_copy = runtime_storage._copy_export_source

            def copy_then_change(copy_source: Path, staging: Path) -> None:
                real_copy(copy_source, staging)
                source_file.write_bytes(b"after")

            with mock.patch(
                "scripts.runtime_storage._copy_export_source",
                side_effect=copy_then_change,
            ):
                with self.assertRaisesRegex(
                    runtime_storage.StorageMigrationError,
                    "storage_source_changed",
                ):
                    runtime_storage.export_storage(source, target)

            self.assertEqual(list(target.iterdir()), [])

            source_file.write_bytes(b"stable")

            def copy_then_corrupt(copy_source: Path, staging: Path) -> None:
                real_copy(copy_source, staging)
                (staging / "value.bin").write_bytes(b"broken")

            with mock.patch(
                "scripts.runtime_storage._copy_export_source",
                side_effect=copy_then_corrupt,
            ):
                with self.assertRaisesRegex(
                    runtime_storage.StorageMigrationError,
                    "storage_verification_failed",
                ):
                    runtime_storage.export_storage(source, target)

            self.assertEqual(list(target.iterdir()), [])

    def test_export_rejects_target_changes_during_copy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            (source / "value.bin").write_bytes(b"source")
            real_copy = runtime_storage._copy_export_source

            def copy_then_create_conflict(copy_source: Path, staging: Path) -> None:
                real_copy(copy_source, staging)
                (target / "value.bin").write_bytes(b"local")

            with mock.patch(
                "scripts.runtime_storage._copy_export_source",
                side_effect=copy_then_create_conflict,
            ):
                with self.assertRaisesRegex(
                    runtime_storage.StorageMigrationError,
                    "storage_target_conflict",
                ):
                    runtime_storage.export_storage(source, target)

            self.assertEqual((target / "value.bin").read_bytes(), b"local")
            self.assertFalse((target / runtime_storage.EXPORT_MARKER_NAME).exists())

    def test_export_rollback_preserves_target_changed_after_publish(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            (source / "value.bin").write_bytes(b"source")
            real_fingerprint = runtime_storage._fingerprint_export_tree
            changed = False

            def change_published_target(
                fingerprint_root: Path,
                **kwargs,
            ):
                nonlocal changed
                published = target / "value.bin"
                if fingerprint_root == target and published.exists() and not changed:
                    published.write_bytes(b"LOCAL!")
                    changed = True
                return real_fingerprint(fingerprint_root, **kwargs)

            with mock.patch(
                "scripts.runtime_storage._fingerprint_export_tree",
                side_effect=change_published_target,
            ):
                with self.assertRaisesRegex(
                    runtime_storage.StorageMigrationError,
                    "storage_target_conflict",
                ):
                    runtime_storage.export_storage(source, target)

            self.assertTrue(changed)
            self.assertEqual(
                (target / "value.bin").read_bytes(),
                b"LOCAL!",
            )
            self.assertFalse((target / runtime_storage.EXPORT_MARKER_NAME).exists())

    def test_export_rollback_preserves_target_replaced_after_publish(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            (source / "value.bin").write_bytes(b"source")
            real_fingerprint = runtime_storage._fingerprint_export_tree
            replaced = False

            def replace_published_target(
                fingerprint_root: Path,
                **kwargs,
            ):
                nonlocal replaced
                published = target / "value.bin"
                if fingerprint_root == target and published.exists() and not replaced:
                    replacement = target / ".local-replacement"
                    replacement.write_bytes(b"local")
                    os.replace(replacement, published)
                    replaced = True
                return real_fingerprint(fingerprint_root, **kwargs)

            with mock.patch(
                "scripts.runtime_storage._fingerprint_export_tree",
                side_effect=replace_published_target,
            ):
                with self.assertRaisesRegex(
                    runtime_storage.StorageMigrationError,
                    "storage_target_conflict",
                ):
                    runtime_storage.export_storage(source, target)

            self.assertTrue(replaced)
            self.assertEqual((target / "value.bin").read_bytes(), b"local")
            self.assertFalse((target / runtime_storage.EXPORT_MARKER_NAME).exists())

    def test_export_rollback_preserves_replacement_after_identity_check(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            published = root / "value.bin"
            replacement = root / "replacement.bin"
            published.write_bytes(b"published")
            replacement.write_bytes(b"new-local")
            entry = runtime_storage._PublishedExportEntry(
                published,
                runtime_storage._published_identity(published),
            )
            real_rename = os.rename
            replaced = False

            def replace_before_quarantine(source: Path, destination: Path):
                nonlocal replaced
                if Path(source) == published and not replaced:
                    os.replace(replacement, published)
                    replaced = True
                return real_rename(source, destination)

            with mock.patch(
                "scripts.runtime_storage.os.rename",
                side_effect=replace_before_quarantine,
            ):
                runtime_storage._remove_export_entry(entry)

            self.assertTrue(replaced)
            self.assertEqual(published.read_bytes(), b"new-local")

    def test_export_rollback_restores_a_directory_with_concurrent_writes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            published = root / "published"
            published.mkdir()
            entry = runtime_storage._PublishedExportEntry(
                published,
                runtime_storage._published_identity(published),
            )
            (published / "concurrent.txt").write_text("keep", encoding="utf-8")

            runtime_storage._remove_export_entry(entry)

            self.assertTrue(published.is_dir())
            self.assertEqual(
                (published / "concurrent.txt").read_text(encoding="utf-8"),
                "keep",
            )
            self.assertEqual(list(root.glob(".math-agent-storage-rollback.*")), [])

    def test_export_rollback_never_overwrites_a_concurrently_recreated_name(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            published = root / "published.bin"
            replacement = root / "replacement.bin"
            published.write_bytes(b"published")
            replacement.write_bytes(b"changed-before-quarantine")
            entry = runtime_storage._PublishedExportEntry(
                published,
                runtime_storage._published_identity(published),
            )
            real_rename = os.rename
            real_restore = runtime_storage._rename_no_replace
            replaced = False

            def replace_before_quarantine(source: Path, destination: Path):
                nonlocal replaced
                if Path(source) == published and not replaced:
                    os.replace(replacement, published)
                    replaced = True
                return real_rename(source, destination)

            def recreate_before_restore(source: Path, destination: Path) -> None:
                Path(destination).write_bytes(b"concurrent-owner")
                real_restore(Path(source), Path(destination))

            with (
                mock.patch(
                    "scripts.runtime_storage.os.rename",
                    side_effect=replace_before_quarantine,
                ),
                mock.patch(
                    "scripts.runtime_storage._rename_no_replace",
                    side_effect=recreate_before_restore,
                ),
            ):
                runtime_storage._remove_export_entry(entry)

            self.assertEqual(published.read_bytes(), b"concurrent-owner")
            quarantines = list(root.glob(".math-agent-storage-rollback.*"))
            self.assertEqual(len(quarantines), 1)
            self.assertEqual(
                (quarantines[0] / published.name).read_bytes(),
                b"changed-before-quarantine",
            )

    def test_export_status_reports_four_explicit_states(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()

            self.assertEqual(
                runtime_storage.check_export_storage(source, target).action,
                "no_data",
            )
            (source / "value.txt").write_text("source", encoding="utf-8")
            self.assertEqual(
                runtime_storage.check_export_storage(source, target).action,
                "export_required",
            )
            (target / "value.txt").write_text("different", encoding="utf-8")
            with self.assertRaisesRegex(
                runtime_storage.StorageMigrationError,
                "storage_target_conflict",
            ):
                runtime_storage.check_export_storage(source, target)
            (target / "value.txt").unlink()
            runtime_storage.export_storage(source, target)
            self.assertEqual(
                runtime_storage.check_export_storage(source, target).action,
                "ready",
            )


if __name__ == "__main__":
    unittest.main()
