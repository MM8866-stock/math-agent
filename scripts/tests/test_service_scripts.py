from __future__ import annotations

import os
from pathlib import Path
import plistlib
import shlex
import subprocess
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICE_SCRIPT = REPO_ROOT / "scripts" / "dev-services.sh"
NATIVE_ENV_SCRIPT = REPO_ROOT / "scripts" / "native-env.sh"
LAUNCH_AGENT_SCRIPT = REPO_ROOT / "scripts" / "install-macos-launch-agent.sh"
RUNTIME_TOOLS_DOCKERFILE = REPO_ROOT / "scripts" / "runtime-tools.Dockerfile"
FIXTURE_SECRETS = (
    "fixture-mineru-value-that-must-not-leak",
    "fixture-model-value-that-must-not-leak",
)


class ServiceScriptTests(unittest.TestCase):
    def _run_service(
        self,
        command: str,
        *,
        docker_ready: bool = True,
        runtime_initialized: bool = True,
        source_exists: bool = True,
    ) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
        self.assertTrue(SERVICE_SCRIPT.is_file(), "dev-services.sh is missing")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            command_log = root / "commands.log"
            runtime_file = root / ".env.runtime"
            source_file = root / "backend.env"
            legacy_storage = root / "storage"
            legacy_storage.mkdir()
            if source_exists:
                source_file.write_text(
                    f"MINERU_TOKEN={FIXTURE_SECRETS[0]}\n"
                    f"LLM_ANALYZER_API_KEY={FIXTURE_SECRETS[1]}\n",
                    encoding="utf-8",
                )
            if runtime_initialized:
                runtime_file.write_text(
                    "POSTGRES_USER=postgres\n"
                    "POSTGRES_PASSWORD=fixture-password\n"
                    "POSTGRES_DB=questionbank\n"
                    "DATABASE_URL_ASYNC=fixture-async-url\n"
                    "DATABASE_URL_SYNC=fixture-sync-url\n"
                    "REDIS_URL=redis://redis:6379/0\n"
                    f"MINERU_TOKEN={FIXTURE_SECRETS[0]}\n"
                    f"SILICONFLOW_API_KEY={FIXTURE_SECRETS[1]}\n"
                    "MODEL_SECRET_ENCRYPTION_KEY=fixture-fernet-key\n",
                    encoding="utf-8",
                )
                runtime_file.chmod(0o600)

            docker_stub = bin_dir / "docker"
            docker_stub.write_text(
                """#!/usr/bin/env bash
set -eu
printf '%s\\n' "$*" >> "$MATH_AGENT_TEST_COMMAND_LOG"
if [[ "${1-}" == "info" ]]; then
  exit "${MATH_AGENT_TEST_DOCKER_INFO_EXIT:-0}"
fi
exit 0
""",
                encoding="utf-8",
            )
            docker_stub.chmod(0o755)

            open_stub = bin_dir / "open"
            open_stub.write_text(
                """#!/usr/bin/env bash
set -eu
printf 'open %s\\n' "$*" >> "$MATH_AGENT_TEST_COMMAND_LOG"
""",
                encoding="utf-8",
            )
            open_stub.chmod(0o755)

            environment = os.environ.copy()
            environment.update(
                {
                    "PATH": f"{bin_dir}:{environment['PATH']}",
                    "MATH_AGENT_DOCKER_READY_TIMEOUT_SECONDS": "0",
                    "MATH_AGENT_DOCKER_READY_POLL_SECONDS": "0",
                    "MATH_AGENT_RUNTIME_ENV_FILE": str(runtime_file),
                    "MATH_AGENT_TEST_COMMAND_LOG": str(command_log),
                    "MATH_AGENT_LEGACY_STORAGE_DIR": str(legacy_storage),
                    "MATH_AGENT_STORAGE_VOLUME": "fixture-storage-volume",
                    "MATH_AGENT_TEST_DOCKER_INFO_EXIT": (
                        "0" if docker_ready else "1"
                    ),
                }
            )
            environment["MATH_AGENT_SOURCE_ENV_FILE"] = (
                str(source_file) if source_exists else ""
            )
            completed = subprocess.run(
                (str(SERVICE_SCRIPT), command),
                cwd=REPO_ROOT,
                env=environment,
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
            logged_commands = []
            if command_log.exists():
                logged_commands = [
                    shlex.split(line)
                    for line in command_log.read_text(encoding="utf-8").splitlines()
                ]
        return completed, logged_commands

    def _assert_no_fixture_secret(self, completed: subprocess.CompletedProcess[str]) -> None:
        combined_output = completed.stdout + completed.stderr
        for secret in FIXTURE_SECRETS:
            self.assertNotIn(secret, combined_output)

    def test_start_and_dev_select_the_expected_compose_files(self) -> None:
        start, start_commands = self._run_service("start")
        self.assertEqual(start.returncode, 0, start.stderr)
        self.assertTrue(any(parts[0] == "build" for parts in start_commands))
        self.assertTrue(any(parts[0] == "run" for parts in start_commands))
        start_compose = next(
            parts
            for parts in start_commands
            if parts[0] == "compose" and "up" in parts
        )
        self.assertIn(str(REPO_ROOT / "compose.yml"), start_compose)
        self.assertNotIn(str(REPO_ROOT / "compose.dev.yml"), start_compose)
        self.assertEqual(
            start_compose[-6:],
            ["up", "-d", "--build", "--pull", "missing", "--remove-orphans"],
        )
        start_volume_create = next(
            index
            for index, parts in enumerate(start_commands)
            if parts[:2] == ["volume", "create"]
        )
        self.assertLess(start_volume_create, start_commands.index(start_compose))
        start_storage_prepare = next(
            index
            for index, parts in enumerate(start_commands)
            if any(part.endswith("/runtime_storage.py") for part in parts)
            and "migrate" in parts
        )
        self.assertLess(start_storage_prepare, start_commands.index(start_compose))
        self._assert_no_fixture_secret(start)

        development, development_commands = self._run_service("dev")
        self.assertEqual(development.returncode, 0, development.stderr)
        development_compose = next(
            parts
            for parts in development_commands
            if parts[0] == "compose" and "up" in parts
        )
        self.assertIn(str(REPO_ROOT / "compose.yml"), development_compose)
        self.assertIn(str(REPO_ROOT / "compose.dev.yml"), development_compose)
        self.assertEqual(
            development_compose[-6:],
            ["up", "-d", "--build", "--pull", "missing", "--remove-orphans"],
        )
        development_volume_create = next(
            index
            for index, parts in enumerate(development_commands)
            if parts[:2] == ["volume", "create"]
        )
        self.assertLess(
            development_volume_create,
            development_commands.index(development_compose),
        )
        development_storage_prepare = next(
            index
            for index, parts in enumerate(development_commands)
            if any(part.endswith("/runtime_storage.py") for part in parts)
            and "migrate" in parts
        )
        self.assertLess(
            development_storage_prepare,
            development_commands.index(development_compose),
        )
        watch_commands = [
            parts
            for parts in development_commands
            if parts[0] == "compose" and "watch" in parts
        ]
        self.assertTrue(watch_commands, "dev must start Compose Watch")
        watch_compose = watch_commands[0]
        self.assertEqual(watch_compose[-2:], ["watch", "--no-up"])
        self._assert_no_fixture_secret(development)

    def test_migrate_storage_uses_runtime_tools_and_named_volume(self) -> None:
        completed, logged_commands = self._run_service("migrate-storage")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(
            any(parts[:2] == ["volume", "create"] for parts in logged_commands)
        )
        migration_commands = [
            parts
            for parts in logged_commands
            if parts[0] == "run"
            and any(part.endswith("/runtime_storage.py") for part in parts)
        ]
        self.assertTrue(migration_commands, "storage migration tool was not invoked")
        migration = migration_commands[0]
        self.assertIn("/source", migration)
        self.assertIn("/target", migration)
        self._assert_no_fixture_secret(completed)

    def test_start_does_not_require_a_host_python_or_source_env(self) -> None:
        completed, logged_commands = self._run_service(
            "start",
            source_exists=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(any(parts[0] == "build" for parts in logged_commands))
        runtime_run = next(parts for parts in logged_commands if parts[0] == "run")
        self.assertNotIn("--source", runtime_run)
        self.assertNotIn("python", {parts[0] for parts in logged_commands})
        self._assert_no_fixture_secret(completed)

    def test_doctor_aggregates_checks_without_starting_services(self) -> None:
        completed, logged_commands = self._run_service("doctor")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        compose_commands = [
            parts for parts in logged_commands if parts[0] == "compose"
        ]
        self.assertGreaterEqual(
            sum("config" in parts for parts in compose_commands),
            2,
        )
        self.assertFalse(any("up" in parts for parts in compose_commands))
        self.assertTrue(
            any(
                any(part.endswith("/runtime_storage.py") for part in parts)
                and "check" in parts
                for parts in logged_commands
            )
        )
        self.assertGreaterEqual(completed.stdout.count("[PASS]"), 5)
        self._assert_no_fixture_secret(completed)

    def test_doctor_reports_all_checks_before_returning_failure(self) -> None:
        completed, logged_commands = self._run_service(
            "doctor",
            docker_ready=False,
            runtime_initialized=False,
        )

        self.assertNotEqual(completed.returncode, 0)
        compose_commands = [
            parts for parts in logged_commands if parts[0] == "compose"
        ]
        self.assertGreaterEqual(
            sum("config" in parts for parts in compose_commands),
            2,
        )
        self.assertGreaterEqual(completed.stdout.count("[FAIL]"), 2)
        self._assert_no_fixture_secret(completed)

    def test_stop_status_and_logs_are_non_destructive(self) -> None:
        stopped, stop_commands = self._run_service("stop")
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        stop_compose = next(parts for parts in stop_commands if parts[0] == "compose")
        self.assertEqual(stop_compose[-2:], ["down", "--remove-orphans"])
        self.assertNotIn("-v", stop_compose)
        self.assertNotIn("--volumes", stop_compose)

        status, status_commands = self._run_service("status")
        self.assertEqual(status.returncode, 0, status.stderr)
        status_compose = next(parts for parts in status_commands if parts[0] == "compose")
        self.assertEqual(status_compose[-1], "ps")

        logs, log_commands = self._run_service("logs")
        self.assertEqual(logs.returncode, 0, logs.stderr)
        logs_compose = next(parts for parts in log_commands if parts[0] == "compose")
        self.assertEqual(logs_compose[-3:], ["logs", "--follow", "--tail=200"])

    def test_rejects_unknown_commands_without_calling_docker(self) -> None:
        completed, logged_commands = self._run_service("destroy-everything")
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(logged_commands, [])
        self.assertIn("start", completed.stderr)

    def test_docker_not_ready_fails_within_the_configured_bound(self) -> None:
        completed, logged_commands = self._run_service(
            "start",
            docker_ready=False,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertTrue(any(parts[0] == "info" for parts in logged_commands))
        self.assertFalse(any(parts[0] == "compose" for parts in logged_commands))
        self.assertIn("Docker Desktop", completed.stderr)
        self._assert_no_fixture_secret(completed)

    def test_scripts_are_executable_bash_programs(self) -> None:
        for script in (SERVICE_SCRIPT, LAUNCH_AGENT_SCRIPT):
            self.assertTrue(script.is_file(), f"{script.name} is missing")
            self.assertTrue(os.access(script, os.X_OK), f"{script.name} is not executable")
            completed = subprocess.run(
                ("bash", "-n", str(script)),
                cwd=REPO_ROOT,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_native_entrypoint_exposes_only_task2_commands(self) -> None:
        self.assertTrue(NATIVE_ENV_SCRIPT.is_file(), "native-env.sh is missing")
        self.assertTrue(os.access(NATIVE_ENV_SCRIPT, os.X_OK))
        syntax = subprocess.run(
            ("bash", "-n", str(NATIVE_ENV_SCRIPT)),
            cwd=REPO_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            python_stub = root / "python3.14"
            command_log = root / "commands.log"
            python_stub.write_text(
                "#!/usr/bin/env bash\n"
                "set -eu\n"
                "if [[ \"${1-}\" == \"-c\" ]]; then\n"
                "  echo 3.14\n"
                "  exit 0\n"
                "fi\n"
                "printf '%s\\n' \"$*\" >> \"$MATH_AGENT_TEST_COMMAND_LOG\"\n",
                encoding="utf-8",
            )
            python_stub.chmod(0o755)
            environment = os.environ.copy()
            environment.update(
                {
                    "MATH_AGENT_PYTHON": str(python_stub),
                    "MATH_AGENT_TEST_COMMAND_LOG": str(command_log),
                }
            )

            for command in ("doctor", "init-env", "bootstrap"):
                completed = subprocess.run(
                    (str(NATIVE_ENV_SCRIPT), command),
                    cwd=REPO_ROOT,
                    env=environment,
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)

            logged = command_log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(logged), 3)
            for command, line in zip(("doctor", "init-env", "bootstrap"), logged):
                self.assertIn(str(REPO_ROOT / "scripts" / "native_dev.py"), line)
                self.assertIn(f" {command} --root ", line)

            for command in ("export-storage", "integration-start", "start"):
                completed = subprocess.run(
                    (str(NATIVE_ENV_SCRIPT), command),
                    cwd=REPO_ROOT,
                    env=environment,
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(completed.returncode, 0)

        script = NATIVE_ENV_SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("export-storage", script)
        self.assertNotIn("integration-", script)

    def test_runtime_tools_image_contains_only_standard_library_runtime_tools(self) -> None:
        self.assertTrue(RUNTIME_TOOLS_DOCKERFILE.is_file())
        dockerfile = RUNTIME_TOOLS_DOCKERFILE.read_text(encoding="utf-8")
        self.assertIn("python:3.11-slim", dockerfile)
        self.assertIn("runtime_env.py", dockerfile)
        self.assertIn("runtime_storage.py", dockerfile)
        self.assertNotIn("requirements.txt", dockerfile)
        self.assertNotIn("node_modules", dockerfile)


class LaunchAgentTests(unittest.TestCase):
    def test_print_plist_describes_bounded_stable_start(self) -> None:
        self.assertTrue(
            LAUNCH_AGENT_SCRIPT.is_file(),
            "install-macos-launch-agent.sh is missing",
        )
        with tempfile.TemporaryDirectory() as directory:
            environment = os.environ.copy()
            environment["HOME"] = directory
            completed = subprocess.run(
                (str(LAUNCH_AGENT_SCRIPT), "--print-plist"),
                cwd=REPO_ROOT,
                env=environment,
                check=False,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr.decode())
            plist = plistlib.loads(completed.stdout)
            self.assertEqual(plist["Label"], "com.math-agent.compose")
            self.assertEqual(
                plist["ProgramArguments"],
                [str(SERVICE_SCRIPT), "start"],
            )
            self.assertTrue(plist["RunAtLoad"])
            self.assertFalse(plist["KeepAlive"]["SuccessfulExit"])
            self.assertGreaterEqual(plist["ThrottleInterval"], 10)
            self.assertIn(
                "/Applications/Docker.app/Contents/Resources/bin",
                plist["EnvironmentVariables"]["PATH"],
            )
            log_root = str(Path(directory) / "Library" / "Logs" / "math-agent")
            self.assertTrue(plist["StandardOutPath"].startswith(log_root))
            self.assertTrue(plist["StandardErrorPath"].startswith(log_root))
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_installer_rejects_unknown_commands(self) -> None:
        self.assertTrue(
            LAUNCH_AGENT_SCRIPT.is_file(),
            "install-macos-launch-agent.sh is missing",
        )
        completed = subprocess.run(
            (str(LAUNCH_AGENT_SCRIPT), "unsupported"),
            cwd=REPO_ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("install", completed.stderr)


if __name__ == "__main__":
    unittest.main()
