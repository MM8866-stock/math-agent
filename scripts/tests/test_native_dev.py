from __future__ import annotations

import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

import scripts.runtime_storage as runtime_storage


REPO_ROOT = Path(__file__).resolve().parents[2]
NATIVE_DEV_PATH = REPO_ROOT / "scripts" / "native_dev.py"
NATIVE_ENV_SCRIPT = REPO_ROOT / "scripts" / "native-env.sh"


def _write_project_layout(root: Path) -> dict[str, bytes]:
    backend = root / "backend"
    frontend = root / "frontend"
    zjw = root / "scripts" / "zjw"
    for directory in (backend, frontend, zjw):
        directory.mkdir(parents=True, exist_ok=True)

    (root / ".python-version").write_text("3.14\n", encoding="utf-8")
    (root / ".nvmrc").write_text("24\n", encoding="utf-8")
    (backend / "requirements-dev.txt").write_text(
        "celery==5.6.3\npytest==9.1.1\nruff==0.15.22\n",
        encoding="utf-8",
    )
    (frontend / "package.json").write_text(
        json.dumps(
            {
                "name": "frontend",
                "engines": {"node": "24.x", "npm": "11.x"},
                "devDependencies": {"@playwright/test": "1.60.0"},
            }
        ),
        encoding="utf-8",
    )
    (frontend / "package-lock.json").write_text(
        json.dumps({"name": "frontend", "lockfileVersion": 3, "packages": {}}),
        encoding="utf-8",
    )
    (zjw / "package.json").write_text(
        json.dumps(
            {
                "name": "math-agent-zjw-scripts",
                "engines": {"node": "24.x", "npm": "11.x"},
                "dependencies": {"playwright": "1.60.0"},
            }
        ),
        encoding="utf-8",
    )
    (zjw / "package-lock.json").write_text(
        json.dumps(
            {
                "name": "math-agent-zjw-scripts",
                "lockfileVersion": 3,
                "packages": {},
            }
        ),
        encoding="utf-8",
    )

    env_bytes = (
        "POSTGRES_USER=postgres\n"
        "POSTGRES_PASSWORD=fixture-password\n"
        "POSTGRES_DB=questionbank\n"
        "DATABASE_URL_ASYNC=postgresql+asyncpg://postgres:fixture-password@127.0.0.1:5432/questionbank\n"
        "DATABASE_URL_SYNC=postgresql+psycopg2://postgres:fixture-password@127.0.0.1:5432/questionbank\n"
        "REDIS_URL=redis://127.0.0.1:6379/0\n"
        "AUTH_BYPASS_FOR_TEST=1\n"
        "MINERU_TOKEN=fixture-mineru\n"
        "SILICONFLOW_API_KEY=fixture-siliconflow\n"
        "LLM_ANALYZER_API_KEY=fixture-siliconflow\n"
        "MODEL_SECRET_ENCRYPTION_KEY=fixture-fernet\n"
    ).encode()
    (backend / ".env").write_bytes(env_bytes)
    (backend / ".env").chmod(0o600)

    storage = backend / "storage"
    storage.mkdir()
    storage_bytes = b"do-not-touch-storage"
    (storage / "sentinel.txt").write_bytes(storage_bytes)

    browser = root / "home" / "Library" / "Caches" / "ms-playwright" / "chromium_headless_shell-1223"
    browser.mkdir(parents=True)
    browser_binary = browser / "chrome-headless-shell"
    browser_binary.write_text("browser", encoding="utf-8")
    browser_binary.chmod(0o755)

    for target in (
        backend / ".venv",
        frontend / "node_modules",
        zjw / "node_modules",
    ):
        target.mkdir()
        (target / "old-marker.txt").write_text("old", encoding="utf-8")

    return {"env": env_bytes, "storage": storage_bytes}


class FakeRunner:
    def __init__(
        self,
        *,
        fail_python_install: bool = False,
        fail_python_create: bool = False,
        fail_zjw_install: bool = False,
        storage_volume_exists: bool = True,
        storage_live_action: str = "ready",
        docker_cli_available: bool = True,
        docker_engine_available: bool = True,
        model_status: str = "bootstrap-required",
        model_status_fails: bool = False,
    ) -> None:
        self.fail_python_install = fail_python_install
        self.fail_python_create = fail_python_create
        self.fail_zjw_install = fail_zjw_install
        self.storage_volume_exists = storage_volume_exists
        self.storage_live_action = storage_live_action
        self.docker_cli_available = docker_cli_available
        self.docker_engine_available = docker_engine_available
        self.model_status = model_status
        self.model_status_fails = model_status_fails
        self.calls: list[tuple[tuple[str, ...], Path | None]] = []
        self.command_envs: list[dict[str, str]] = []

    def __call__(
        self,
        command: list[str] | tuple[str, ...],
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        parts = tuple(str(part) for part in command)
        workdir = None if cwd is None else Path(cwd)
        self.calls.append((parts, workdir))
        self.command_envs.append({} if env is None else dict(env))

        executable = Path(parts[0]).name
        stdout = ""
        stderr = ""
        returncode = 0

        if executable == "python3.14" and parts[1:3] == ("-m", "venv"):
            target = Path(parts[-1])
            (target / "bin").mkdir(parents=True)
            (target / "bin" / "python").write_text("python", encoding="utf-8")
            (target / "bin" / "celery").write_text(
                f"#!{target / 'bin' / 'python'}\n",
                encoding="utf-8",
            )
            (target / "bin" / "celery").chmod(0o755)
            if self.fail_python_create:
                returncode = 1
        elif executable == "python3.14" and "--version" in parts:
            stdout = "Python 3.14.6\n"
        elif executable == "node" and "--version" in parts:
            stdout = "v24.18.0\n"
        elif executable == "npm" and "--version" in parts:
            stdout = "11.16.0\n"
        elif executable == "docker" and parts[1:] == ("version",):
            if not self.docker_cli_available:
                returncode = 1
        elif executable == "docker" and parts[1:] == ("info",):
            if not self.docker_engine_available:
                returncode = 1
        elif (
            executable == "docker"
            and parts[1:3] == ("volume", "inspect")
            and not self.storage_volume_exists
        ):
            returncode = 1
        elif executable == "docker" and len(parts) > 1 and parts[1] == "run":
            if self.storage_live_action == "conflict":
                returncode = 1
                stderr = "storage_target_conflict\n"
            else:
                stdout = f"action={self.storage_live_action} files=1 bytes=5\n"
        elif executable == "npm" and "ci" in parts:
            assert workdir is not None
            manifest = json.loads((workdir / "package.json").read_text(encoding="utf-8"))
            if self.fail_zjw_install and manifest["name"] == "math-agent-zjw-scripts":
                returncode = 1
            else:
                modules = workdir / "node_modules"
                (modules / ".bin").mkdir(parents=True)
                (modules / ".package-lock.json").write_text("{}", encoding="utf-8")
                (modules / "installed-marker.txt").write_text(
                    manifest["name"], encoding="utf-8"
                )
                playwright = modules / ".bin" / "playwright"
                playwright.write_text("playwright", encoding="utf-8")
                playwright.chmod(0o755)
        elif executable == "playwright" and "--version" in parts:
            stdout = "Version 1.60.0\n"
        elif executable == "celery" and "--version" in parts:
            stdout = "5.6.3\n"
        elif executable == "python" and "app.cli" in parts and "model-status" in parts:
            if self.model_status_fails:
                returncode = 1
            else:
                stdout = f"{self.model_status}\n"
        elif executable == "python" and "-c" in parts:
            stdout = "3.14|Darwin|arm64\n"
        elif executable == "python" and "--version" in parts:
            stdout = "Python 3.14.6\n"
        elif (
            executable == "python"
            and "pip" in parts
            and "install" in parts
            and self.fail_python_install
        ):
            returncode = 1

        return subprocess.CompletedProcess(parts, returncode, stdout, stderr)


def _snapshot(root: Path) -> tuple[tuple[str, str], ...]:
    entries: list[tuple[str, str]] = []
    for path in sorted(root.rglob("*")):
        relative = str(path.relative_to(root))
        if path.is_symlink():
            entries.append((relative, f"link:{os.readlink(path)}"))
        elif path.is_file():
            entries.append((relative, hashlib.sha256(path.read_bytes()).hexdigest()))
        else:
            entries.append((relative, "directory"))
    return tuple(entries)


class NativeDevContractTests(unittest.TestCase):
    def _module(self):
        self.assertTrue(NATIVE_DEV_PATH.is_file(), "scripts/native_dev.py is missing")
        return importlib.import_module("scripts.native_dev")

    def test_native_module_and_entrypoint_are_present(self) -> None:
        self.assertTrue(NATIVE_DEV_PATH.is_file(), "scripts/native_dev.py is missing")
        self.assertTrue(NATIVE_ENV_SCRIPT.is_file(), "scripts/native-env.sh is missing")
        self.assertTrue(os.access(NATIVE_ENV_SCRIPT, os.X_OK))

    def test_default_runner_bounds_a_stalled_subprocess(self) -> None:
        native_dev = self._module()
        env = dict(os.environ)
        env["MATH_AGENT_COMMAND_TIMEOUT_SECONDS"] = "0.05"

        started = time.monotonic()
        result = native_dev._invoke(
            native_dev._default_runner,
            [sys.executable, "-c", "import time; time.sleep(1)"],
            env=env,
        )
        elapsed = time.monotonic() - started

        self.assertNotEqual(result.returncode, 0)
        self.assertLess(elapsed, 0.5)

    def test_default_runner_terminates_descendants_after_timeout(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            child_pid_path = Path(directory) / "child.pid"
            child_ready_path = Path(directory) / "child.ready"
            child_command = (
                "from pathlib import Path; import signal,time; "
                "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                f"Path({str(child_ready_path)!r}).write_text('ready'); "
                "time.sleep(60)"
            )
            command = (
                "from pathlib import Path; import subprocess,sys,time; "
                f"ready=Path({str(child_ready_path)!r}); "
                "child=subprocess.Popen([sys.executable,'-c',"
                f"{child_command!r}], stdout=subprocess.DEVNULL, "
                "stderr=subprocess.DEVNULL); "
                f"Path({str(child_pid_path)!r}).write_text(str(child.pid)); "
                "[(time.sleep(0.01)) for _ in range(100) if not ready.exists()]; "
                "time.sleep(60)"
            )
            env = dict(os.environ)
            env["MATH_AGENT_COMMAND_TIMEOUT_SECONDS"] = "0.3"

            result = native_dev._invoke(
                native_dev._default_runner,
                [sys.executable, "-c", command],
                env=env,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(child_pid_path.is_file())
            child_pid = int(child_pid_path.read_text(encoding="utf-8"))
            try:
                for _ in range(50):
                    state = subprocess.run(
                        ("ps", "-o", "stat=", "-p", str(child_pid)),
                        check=False,
                        capture_output=True,
                        text=True,
                    ).stdout.strip()
                    if not state or state.startswith("Z"):
                        break
                    time.sleep(0.02)
                self.assertTrue(not state or state.startswith("Z"), state)
            finally:
                try:
                    os.kill(child_pid, 9)
                except ProcessLookupError:
                    pass

    def test_doctor_reports_all_failures_without_mutating_the_project(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)
            (root / "backend" / ".env").unlink()
            for target in (
                root / "backend" / ".venv",
                root / "frontend" / "node_modules",
                root / "scripts" / "zjw" / "node_modules",
            ):
                for child in target.iterdir():
                    child.unlink()
                target.rmdir()
            before = _snapshot(root)
            runner = FakeRunner()

            report = native_dev.run_doctor(
                root,
                runner=runner,
                environ={"HOME": str(root / "home")},
            )

            self.assertFalse(report.ok)
            failed_labels = {check.label for check in report.checks if not check.ok}
            self.assertIn("backend/.env", failed_labels)
            self.assertIn("Python dependencies", failed_labels)
            self.assertIn("frontend dependencies", failed_labels)
            self.assertIn("ZJW dependencies", failed_labels)
            self.assertGreaterEqual(len(failed_labels), 4)
            self.assertEqual(_snapshot(root), before)
            forbidden = {"install", "ci", "up", "create", "start", "rm"}
            for command, _ in runner.calls:
                self.assertTrue(forbidden.isdisjoint(command), command)
            output = io.StringIO()
            with redirect_stdout(output):
                native_dev._print_report(report)
            self.assertIn("init-env", output.getvalue())

    def test_doctor_continues_after_unreadable_dependency_locks(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)

            with (
                mock.patch(
                    "scripts.native_dev._lock_hash",
                    side_effect=OSError("fixture unreadable Python lock"),
                ),
                mock.patch(
                    "scripts.native_dev._node_lock_hash",
                    side_effect=OSError("fixture unreadable Node lock"),
                ),
            ):
                report = native_dev.run_doctor(
                    root,
                    runner=FakeRunner(),
                    environ={"HOME": str(root / "home")},
                )

            checks = {check.label: check.ok for check in report.checks}
            self.assertFalse(checks["Python dependencies"])
            self.assertFalse(checks["Python dependency runtime"])
            self.assertFalse(checks["frontend dependencies"])
            self.assertFalse(checks["ZJW dependencies"])
            self.assertIn("Playwright Chromium cache", checks)
            self.assertTrue(any(label.startswith("storage status:") for label in checks))

    def test_doctor_reports_explicit_storage_and_tooling_states(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)
            storage = root / "backend" / "storage"

            def storage_check(
                *,
                volume_exists: bool = True,
                live_action: str = "ready",
            ):
                report = native_dev.run_doctor(
                    root,
                    runner=FakeRunner(
                        storage_volume_exists=volume_exists,
                        storage_live_action=live_action,
                    ),
                    environ={"HOME": str(root / "home")},
                )
                return next(
                    check
                    for check in report.checks
                    if check.label.startswith("storage status:")
                )

            conflict = storage_check()
            self.assertEqual(conflict.label, "storage status: conflict")
            self.assertFalse(conflict.ok)

            (storage / "sentinel.txt").unlink()
            export_required = storage_check(live_action="export_required")
            self.assertEqual(export_required.label, "storage status: export_required")
            self.assertFalse(export_required.ok)

            no_data = storage_check(volume_exists=False)
            self.assertEqual(no_data.label, "storage status: no_data")

            tooling_unavailable = native_dev.run_doctor(
                root,
                runner=FakeRunner(docker_engine_available=False),
                environ={"HOME": str(root / "home")},
            )
            storage_check_result = next(
                check
                for check in tooling_unavailable.checks
                if check.label.startswith("storage status:")
            )
            self.assertEqual(
                storage_check_result.label,
                "storage status: tooling-unavailable",
            )
            self.assertFalse(storage_check_result.ok)
            self.assertTrue(no_data.ok)

            source = root / "export-source"
            source.mkdir()
            (source / "value.txt").write_text("ready", encoding="utf-8")
            runtime_storage.export_storage(source, storage)
            ready = storage_check()
            self.assertEqual(ready.label, "storage status: ready")
            self.assertTrue(ready.ok)

    def test_doctor_reports_model_readiness_without_network_or_writes(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)
            before = _snapshot(root)

            def model_check(*, status: str = "bootstrap-required", fails: bool = False):
                report = native_dev.run_doctor(
                    root,
                    runner=FakeRunner(model_status=status, model_status_fails=fails),
                    environ={"HOME": str(root / "home")},
                )
                return next(
                    check
                    for check in report.checks
                    if check.label.startswith("model readiness:")
                )

            active = model_check(status="active")
            self.assertEqual(active.label, "model readiness: active")
            self.assertTrue(active.ok)

            bootstrap = model_check(status="bootstrap-required")
            self.assertEqual(bootstrap.label, "model readiness: bootstrap-required")
            self.assertTrue(bootstrap.ok)

            rebuild = model_check(status="rebuild-required")
            self.assertEqual(rebuild.label, "model readiness: rebuild-required")
            self.assertTrue(rebuild.ok)

            broken = model_check(status="configuration-error")
            self.assertEqual(broken.label, "model readiness: configuration-error")
            self.assertFalse(broken.ok)

            failed = model_check(fails=True)
            self.assertEqual(failed.label, "model readiness: configuration-error")
            self.assertFalse(failed.ok)

            self.assertEqual(_snapshot(root), before)

    def test_doctor_model_readiness_only_calls_readonly_status(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)
            runner = FakeRunner(model_status="active")

            native_dev.run_doctor(
                root,
                runner=runner,
                environ={"HOME": str(root / "home")},
            )

            model_calls = [
                command
                for command, _ in runner.calls
                if "app.cli" in command
            ]
            self.assertTrue(model_calls, "doctor must invoke the model CLI")
            for command in model_calls:
                self.assertIn("model-status", command)
                self.assertNotIn("configure-model", command)
                self.assertNotIn("--replace-temporary-key", command)

    def test_doctor_model_readiness_ignores_cli_log_lines(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)

            def noisy_runner(command, *, cwd=None, env=None):
                del cwd, env
                return subprocess.CompletedProcess(
                    command,
                    0,
                    "INFO sqlalchemy.engine.Engine BEGIN\nactive\n",
                    "",
                )

            check = native_dev._model_readiness_check(
                noisy_runner,
                {},
                root / "backend",
            )

            self.assertEqual(check.label, "model readiness: active")
            self.assertTrue(check.ok)

    def test_doctor_reports_storage_io_errors_as_conflicts(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)

            with mock.patch.object(
                native_dev,
                "check_local_export_status",
                side_effect=PermissionError("fixture storage is unreadable"),
            ):
                report = native_dev.run_doctor(
                    root,
                    runner=FakeRunner(),
                    environ={"HOME": str(root / "home")},
                )

            storage = next(
                check
                for check in report.checks
                if check.label.startswith("storage status:")
            )
            self.assertEqual(storage.label, "storage status: conflict")
            self.assertFalse(storage.ok)

    def test_bootstrap_switches_all_dependency_domains_only_after_smoke(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = _write_project_layout(root)
            runner = FakeRunner()

            native_dev.bootstrap_dependencies(
                root,
                runner=runner,
                environ={"HOME": str(root / "home")},
            )

            backend = root / "backend"
            active_venv = backend / ".venv"
            lock_hash = hashlib.sha256(
                (backend / "requirements-dev.txt").read_bytes()
            ).hexdigest()
            stable_venv = backend / ".venvs" / lock_hash
            self.assertTrue(active_venv.is_symlink())
            self.assertEqual(active_venv.resolve(), stable_venv.resolve())
            celery_shebang = (stable_venv / "bin" / "celery").read_text(
                encoding="utf-8"
            )
            self.assertEqual(
                celery_shebang,
                f"#!{stable_venv.resolve() / 'bin' / 'python'}\n",
            )
            self.assertTrue(
                (root / "frontend" / "node_modules" / "installed-marker.txt").is_file()
            )
            self.assertTrue(
                (
                    root
                    / "scripts"
                    / "zjw"
                    / "node_modules"
                    / "installed-marker.txt"
                ).is_file()
            )
            self.assertEqual((backend / ".env").read_bytes(), original["env"])
            self.assertEqual(
                (backend / "storage" / "sentinel.txt").read_bytes(),
                original["storage"],
            )
            for project in (
                root / "frontend",
                root / "scripts" / "zjw",
            ):
                self.assertEqual(
                    (project / "node_modules" / ".math-agent-lock-sha256").read_text(
                        encoding="utf-8"
                    ),
                    hashlib.sha256((project / "package-lock.json").read_bytes()).hexdigest()
                    + "\n",
                )
            (root / "frontend" / "package-lock.json").write_text(
                (root / "frontend" / "package-lock.json").read_text(encoding="utf-8")
                + "\n",
                encoding="utf-8",
            )
            stale_checks = native_dev._node_project_checks(
                root / "frontend",
                "frontend",
                "node",
                "npm",
                FakeRunner(),
                {"HOME": str(root / "home")},
            )
            self.assertFalse(stale_checks[0].ok)
            npm_staging_dirs = [
                cwd
                for command, cwd in runner.calls
                if Path(command[0]).name == "npm" and "ci" in command
            ]
            self.assertEqual(len(npm_staging_dirs), 2)
            for staging_dir in npm_staging_dirs:
                self.assertIsNotNone(staging_dir)
                self.assertTrue(staging_dir.name.startswith(".node_modules."))

    def test_failed_final_install_preserves_all_previous_targets(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = _write_project_layout(root)
            before_targets = {
                relative: _snapshot(root / relative)
                for relative in (
                    Path("backend/.venv"),
                    Path("frontend/node_modules"),
                    Path("scripts/zjw/node_modules"),
                )
            }

            with self.assertRaises(native_dev.BootstrapError):
                native_dev.bootstrap_dependencies(
                    root,
                    runner=FakeRunner(fail_zjw_install=True),
                    environ={"HOME": str(root / "home")},
                )

            for relative, snapshot in before_targets.items():
                self.assertEqual(_snapshot(root / relative), snapshot)
            self.assertEqual((root / "backend" / ".env").read_bytes(), original["env"])
            self.assertEqual(
                (root / "backend" / "storage" / "sentinel.txt").read_bytes(),
                original["storage"],
            )
            self.assertEqual(list((root / "backend" / ".venvs").iterdir()), [])
            self.assertEqual(list((root / "frontend").glob(".node_modules.*")), [])
            self.assertEqual(list((root / "scripts" / "zjw").glob(".node_modules.*")), [])

    def test_bootstrap_missing_env_runs_no_dependency_install(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)
            (root / "backend" / ".env").unlink()
            targets = {
                relative: _snapshot(root / relative)
                for relative in (
                    Path("backend/.venv"),
                    Path("frontend/node_modules"),
                    Path("scripts/zjw/node_modules"),
                )
            }
            runner = FakeRunner()

            with self.assertRaises(native_dev.BootstrapError):
                native_dev.bootstrap_dependencies(
                    root,
                    runner=runner,
                    environ={"HOME": str(root / "home")},
                )

            for relative, snapshot in targets.items():
                self.assertEqual(_snapshot(root / relative), snapshot)
            for command, _ in runner.calls:
                self.assertNotIn("ci", command)
                self.assertFalse("pip" in command and "install" in command)

    def test_bootstrap_rejects_a_competing_dependency_lock(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = _write_project_layout(root)
            runner = FakeRunner()

            with native_dev._bootstrap_lock(root):
                with self.assertRaisesRegex(
                    native_dev.BootstrapError,
                    "another native dependency bootstrap is running",
                ):
                    native_dev.bootstrap_dependencies(
                        root,
                        runner=runner,
                        environ={"HOME": str(root / "home")},
                    )

            self.assertEqual(runner.calls, [])
            self.assertEqual((root / "backend" / ".env").read_bytes(), original["env"])
            self.assertEqual(
                (root / "backend" / "storage" / "sentinel.txt").read_bytes(),
                original["storage"],
            )

    def test_python_install_failure_preserves_all_previous_targets(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = _write_project_layout(root)
            targets = {
                relative: _snapshot(root / relative)
                for relative in (
                    Path("backend/.venv"),
                    Path("frontend/node_modules"),
                    Path("scripts/zjw/node_modules"),
                )
            }

            with self.assertRaises(native_dev.BootstrapError):
                native_dev.bootstrap_dependencies(
                    root,
                    runner=FakeRunner(fail_python_install=True),
                    environ={"HOME": str(root / "home")},
                )

            for relative, snapshot in targets.items():
                self.assertEqual(_snapshot(root / relative), snapshot)
            self.assertEqual((root / "backend" / ".env").read_bytes(), original["env"])
            self.assertEqual(
                (root / "backend" / "storage" / "sentinel.txt").read_bytes(),
                original["storage"],
            )

    def test_python_venv_creation_failure_removes_partial_install(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = _write_project_layout(root)
            targets = {
                relative: _snapshot(root / relative)
                for relative in (
                    Path("backend/.venv"),
                    Path("frontend/node_modules"),
                    Path("scripts/zjw/node_modules"),
                )
            }

            with self.assertRaises(native_dev.BootstrapError):
                native_dev.bootstrap_dependencies(
                    root,
                    runner=FakeRunner(fail_python_create=True),
                    environ={"HOME": str(root / "home")},
                )

            self.assertEqual(list((root / "backend" / ".venvs").iterdir()), [])
            self.assertEqual((root / "backend" / ".env").read_bytes(), original["env"])
            self.assertEqual(
                (root / "backend" / "storage" / "sentinel.txt").read_bytes(),
                original["storage"],
            )
            for relative, snapshot in targets.items():
                self.assertEqual(_snapshot(root / relative), snapshot)

    def test_atomic_switch_failure_rolls_back_all_previous_targets(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)
            targets = {
                relative: _snapshot(root / relative)
                for relative in (
                    Path("backend/.venv"),
                    Path("frontend/node_modules"),
                    Path("scripts/zjw/node_modules"),
                )
            }
            real_replace = os.replace

            def fail_zjw_switch(source, target):
                source_path = Path(source)
                target_path = Path(target)
                if (
                    source_path.name == "node_modules"
                    and target_path == (root / "scripts" / "zjw" / "node_modules").resolve()
                ):
                    raise OSError("fixture swap failure")
                return real_replace(source, target)

            with mock.patch("scripts.native_dev.os.replace", side_effect=fail_zjw_switch):
                with self.assertRaises(native_dev.BootstrapError):
                    native_dev.bootstrap_dependencies(
                        root,
                        runner=FakeRunner(),
                        environ={"HOME": str(root / "home")},
                    )

            for relative, snapshot in targets.items():
                self.assertEqual(_snapshot(root / relative), snapshot)

    def test_doctor_authenticates_with_env_values_without_putting_them_in_commands(
        self,
    ) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)
            bootstrap_runner = FakeRunner()
            native_dev.bootstrap_dependencies(
                root,
                runner=bootstrap_runner,
                environ={"HOME": str(root / "home")},
            )
            runner = FakeRunner()

            report = native_dev.run_doctor(
                root,
                runner=runner,
                environ={"HOME": str(root / "home")},
            )

            credential_index = next(
                index
                for index, (command, _) in enumerate(runner.calls)
                if any("psycopg2.connect" in part for part in command)
            )
            command = runner.calls[credential_index][0]
            command_env = runner.command_envs[credential_index]
            self.assertNotIn("fixture-password", " ".join(command))
            self.assertTrue(any("asyncpg.connect" in part for part in command))
            self.assertIn("fixture-password", command_env["DATABASE_URL_ASYNC"])
            self.assertIn("fixture-password", command_env["DATABASE_URL_SYNC"])
            credential_check = next(
                check
                for check in report.checks
                if check.label == "PostgreSQL/Redis credentials"
            )
            self.assertTrue(credential_check.ok)
            output = io.StringIO()
            with redirect_stdout(output):
                native_dev._print_report(report)
            self.assertNotIn("fixture-password", output.getvalue())

    def test_doctor_rejects_inconsistent_postgres_primitives_and_urls(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)
            env_path = root / "backend" / ".env"
            env_path.write_text(
                env_path.read_text(encoding="utf-8").replace(
                    "postgresql+asyncpg://postgres:fixture-password",
                    "postgresql+asyncpg://postgres:different-password",
                ),
                encoding="utf-8",
            )
            env_path.chmod(0o600)

            report = native_dev.run_doctor(
                root,
                runner=FakeRunner(),
                environ={"HOME": str(root / "home")},
            )

            env_check = next(check for check in report.checks if check.label == "backend/.env")
            self.assertFalse(env_check.ok)

    def test_doctor_rejects_unexpected_database_and_redis_url_schemes(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)
            env_path = root / "backend" / ".env"
            content = env_path.read_text(encoding="utf-8")
            content = content.replace("postgresql+asyncpg://", "postgresql://")
            content = content.replace("redis://", "http://")
            env_path.write_text(content, encoding="utf-8")
            env_path.chmod(0o600)

            report = native_dev.run_doctor(
                root,
                runner=FakeRunner(),
                environ={"HOME": str(root / "home")},
            )

            env_check = next(check for check in report.checks if check.label == "backend/.env")
            self.assertFalse(env_check.ok)

    def test_doctor_aggregates_malformed_database_port_as_a_failed_check(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)
            env_path = root / "backend" / ".env"
            env_path.write_text(
                env_path.read_text(encoding="utf-8").replace(
                    ":5432/questionbank",
                    ":not-a-port/questionbank",
                ),
                encoding="utf-8",
            )
            env_path.chmod(0o600)

            report = native_dev.run_doctor(
                root,
                runner=FakeRunner(),
                environ={"HOME": str(root / "home")},
            )

            labels = {check.label for check in report.checks}
            self.assertIn("backend/.env", labels)
            self.assertIn("Python 3.14", labels)
            self.assertFalse(
                next(
                    check for check in report.checks if check.label == "backend/.env"
                ).ok
            )

    def test_doctor_compares_live_storage_volume_after_local_export(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)
            storage = root / "backend" / "storage"
            (storage / "sentinel.txt").unlink()
            source = root / "export-source"
            source.mkdir()
            (source / "value.txt").write_text("ready", encoding="utf-8")
            runtime_storage.export_storage(source, storage)

            runner = FakeRunner(storage_live_action="conflict")
            report = native_dev.run_doctor(
                root,
                runner=runner,
                environ={"HOME": str(root / "home")},
            )

            storage_check = next(
                check
                for check in report.checks
                if check.label.startswith("storage status:")
            )
            self.assertEqual(storage_check.label, "storage status: conflict")
            self.assertFalse(storage_check.ok)
            live_command = next(
                command
                for command, _ in runner.calls
                if command[:2] == ("docker", "run")
            )
            self.assertIn(
                "type=volume,source=math-agent-storage-data,target=/source,readonly",
                live_command,
            )
            self.assertTrue(
                any(
                    argument.startswith("type=bind,source=")
                    and argument.endswith(",target=/target,readonly")
                    for argument in live_command
                )
            )

    def test_init_env_without_default_runtime_source_bootstraps_a_fresh_clone(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)
            env_path = root / "backend" / ".env"
            env_path.unlink()

            with mock.patch.dict(os.environ, {}, clear=True):
                exit_code = native_dev.main(["init-env", "--root", str(root)])

            self.assertEqual(exit_code, 0)
            self.assertTrue(env_path.is_file())
            self.assertEqual(env_path.stat().st_mode & 0o777, 0o600)
            self.assertTrue(native_dev._env_file_status(root / "backend"))

    def test_init_env_rejects_an_explicit_missing_runtime_source(self) -> None:
        native_dev = self._module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_project_layout(root)
            env_path = root / "backend" / ".env"
            env_path.unlink()
            missing_source = root / "explicit-missing.env"

            with mock.patch.dict(
                os.environ,
                {"MATH_AGENT_RUNTIME_SOURCE": str(missing_source)},
                clear=True,
            ):
                exit_code = native_dev.main(["init-env", "--root", str(root)])

            self.assertEqual(exit_code, 1)
            self.assertFalse(env_path.exists())

    def test_generated_dependency_paths_and_native_env_are_git_ignored(self) -> None:
        gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        env_example = (REPO_ROOT / "backend" / ".env.example").read_text(
            encoding="utf-8"
        )

        self.assertIn("backend/.venvs/", gitignore)
        self.assertIn("backend/.venv.*", gitignore)
        self.assertIn("backend/.env.*.tmp", gitignore)
        self.assertIn("frontend/.node_modules.*", gitignore)
        self.assertIn("scripts/zjw/.node_modules.*", gitignore)
        for key in (
            "POSTGRES_USER",
            "POSTGRES_PASSWORD",
            "POSTGRES_DB",
            "AUTH_BYPASS_FOR_TEST",
            "SILICONFLOW_API_KEY",
        ):
            self.assertIn(f"{key}=", env_example)

        ignored_candidates = (
            "backend/.venvs/fixture/bin/python",
            "backend/.venv.link-fixture",
            "backend/.env.fixture.tmp",
            "frontend/.node_modules.fixture/package.json",
            "scripts/zjw/.node_modules.fixture/package.json",
        )
        completed = subprocess.run(
            ("git", "check-ignore", "--stdin"),
            cwd=REPO_ROOT,
            input="\n".join(ignored_candidates) + "\n",
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(
            set(completed.stdout.splitlines()),
            set(ignored_candidates),
        )


if __name__ == "__main__":
    unittest.main()
