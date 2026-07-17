from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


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


if __name__ == "__main__":
    unittest.main()
