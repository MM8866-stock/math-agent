from __future__ import annotations

import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

import scripts.runtime_storage as runtime_storage


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCRIPT = REPO_ROOT / "scripts" / "dev-services.sh"
INTEGRATION_SCRIPT = REPO_ROOT / "scripts" / "integration-services.sh"
NATIVE_ENV_SCRIPT = REPO_ROOT / "scripts" / "native-env.sh"
LAUNCH_AGENT_SCRIPT = REPO_ROOT / "scripts" / "install-macos-launch-agent.sh"
RUNTIME_TOOLS_DOCKERFILE = REPO_ROOT / "scripts" / "runtime-tools.Dockerfile"
FIXTURE_SECRETS = (
    "fixture-mineru-value-that-must-not-leak",
    "fixture-model-value-that-must-not-leak",
)


class ServiceScriptTests(unittest.TestCase):
    def _run_script(
        self,
        script: Path,
        command: str,
        *,
        docker_ready: bool = True,
        storage_ready: bool = True,
        native_exit: int = 0,
    ) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
        self.assertTrue(script.is_file(), f"{script.name} is missing")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            command_log = root / "commands.log"
            backend_env = root / "backend.env"
            runtime_env = root / "runtime.env"
            storage = root / "storage"
            storage.mkdir()
            if storage_ready:
                storage_source = root / "storage-source"
                storage_source.mkdir()
                runtime_storage.export_storage(storage_source, storage)
            for env_file, database_host, redis_host in (
                (backend_env, "127.0.0.1", "127.0.0.1"),
                (runtime_env, "db", "redis"),
            ):
                env_file.write_text(
                    "POSTGRES_USER=postgres\n"
                    "POSTGRES_PASSWORD=fixture-password\n"
                    "POSTGRES_DB=questionbank\n"
                    f"DATABASE_URL_ASYNC=postgresql+asyncpg://postgres:fixture-password@{database_host}:5432/questionbank\n"
                    f"DATABASE_URL_SYNC=postgresql+psycopg2://postgres:fixture-password@{database_host}:5432/questionbank\n"
                    f"REDIS_URL=redis://{redis_host}:6379/0\n"
                    f"MINERU_TOKEN={FIXTURE_SECRETS[0]}\n"
                    f"SILICONFLOW_API_KEY={FIXTURE_SECRETS[1]}\n"
                    "MODEL_SECRET_ENCRYPTION_KEY=fixture-fernet-key\n",
                    encoding="utf-8",
                )
                env_file.chmod(0o600)

            docker_stub = bin_dir / "docker"
            docker_stub.write_text(
                "#!/usr/bin/env bash\n"
                "set -eu\n"
                "printf '%s\\n' \"$*\" >> \"$MATH_AGENT_TEST_COMMAND_LOG\"\n"
                "if [[ \"${1-}\" == \"info\" ]]; then\n"
                "  exit \"${MATH_AGENT_TEST_DOCKER_INFO_EXIT:-0}\"\n"
                "fi\n"
                "exit 0\n",
                encoding="utf-8",
            )
            docker_stub.chmod(0o755)

            open_stub = bin_dir / "open"
            open_stub.write_text(
                "#!/usr/bin/env bash\n"
                "printf 'open %s\\n' \"$*\" >> \"$MATH_AGENT_TEST_COMMAND_LOG\"\n",
                encoding="utf-8",
            )
            open_stub.chmod(0o755)

            native_stub = bin_dir / "native-env"
            native_stub.write_text(
                "#!/usr/bin/env bash\n"
                "set -eu\n"
                "printf 'native %s\\n' \"$*\" >> \"$MATH_AGENT_TEST_COMMAND_LOG\"\n"
                "exit \"${MATH_AGENT_TEST_NATIVE_EXIT:-0}\"\n",
                encoding="utf-8",
            )
            native_stub.chmod(0o755)

            environment = os.environ.copy()
            environment.update(
                {
                    "PATH": f"{bin_dir}:{environment['PATH']}",
                    "MATH_AGENT_BACKEND_ENV_FILE": str(backend_env),
                    "MATH_AGENT_RUNTIME_ENV_FILE": str(runtime_env),
                    "MATH_AGENT_NATIVE_ENV_SCRIPT": str(native_stub),
                    "MATH_AGENT_PYTHON": sys.executable,
                    "MATH_AGENT_SOURCE_ENV_FILE": "",
                    "MATH_AGENT_LEGACY_STORAGE_DIR": str(storage),
                    "MATH_AGENT_STORAGE_VOLUME": "fixture-storage-volume",
                    "MATH_AGENT_STORAGE_DIR": str(storage),
                    "MATH_AGENT_RUNTIME_TOOLS_IMAGE": "fixture-runtime-tools:local",
                    "MATH_AGENT_DOCKER_READY_TIMEOUT_SECONDS": "0",
                    "MATH_AGENT_DOCKER_READY_POLL_SECONDS": "0",
                    "MATH_AGENT_TEST_COMMAND_LOG": str(command_log),
                    "MATH_AGENT_TEST_DOCKER_INFO_EXIT": "0" if docker_ready else "1",
                    "MATH_AGENT_TEST_NATIVE_EXIT": str(native_exit),
                }
            )
            completed = subprocess.run(
                (str(script), command),
                cwd=REPO_ROOT,
                env=environment,
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
            logged = []
            if command_log.exists():
                logged = [
                    shlex.split(line)
                    for line in command_log.read_text(encoding="utf-8").splitlines()
                ]
        return completed, logged

    def _assert_no_fixture_secret(self, completed: subprocess.CompletedProcess[str]) -> None:
        combined_output = completed.stdout + completed.stderr
        for secret in FIXTURE_SECRETS:
            self.assertNotIn(secret, combined_output)

    def test_default_environment_commands_delegate_to_native_entrypoint(self) -> None:
        for command in ("doctor", "init-env", "bootstrap"):
            completed, logged = self._run_script(DEFAULT_SCRIPT, command)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(logged, [["native", command]])
            self._assert_no_fixture_secret(completed)

    def test_default_start_manages_only_postgres_and_redis(self) -> None:
        completed, logged = self._run_script(DEFAULT_SCRIPT, "start")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        compose = next(parts for parts in logged if parts[0] == "compose" and "up" in parts)
        self.assertIn(str(REPO_ROOT / "compose.yml"), compose)
        self.assertNotIn(str(REPO_ROOT / "compose.integration.yml"), compose)
        self.assertEqual(compose[-5:], ["up", "-d", "--wait", "db", "redis"])
        self.assertNotIn("--remove-orphans", compose)
        self.assertNotIn("--build", compose)
        self.assertFalse(any(parts[0] in {"build", "run", "volume"} for parts in logged))
        self._assert_no_fixture_secret(completed)

    def test_default_start_stops_before_compose_when_storage_requires_export(self) -> None:
        completed, logged = self._run_script(
            DEFAULT_SCRIPT,
            "start",
            storage_ready=False,
        )

        self.assertNotEqual(completed.returncode, 0)
        self.assertFalse(any(parts[0] == "compose" and "up" in parts for parts in logged))
        self.assertIn("export-storage", completed.stderr)

    def test_default_start_fails_when_native_doctor_rejects_credentials(self) -> None:
        completed, logged = self._run_script(
            DEFAULT_SCRIPT,
            "start",
            native_exit=1,
        )

        self.assertNotEqual(completed.returncode, 0)
        compose_index = next(
            index
            for index, parts in enumerate(logged)
            if parts[0] == "compose" and "up" in parts
        )
        doctor_index = logged.index(["native", "doctor"])
        self.assertLess(compose_index, doctor_index)

    def test_default_stop_status_and_logs_are_service_scoped(self) -> None:
        stopped, stop_log = self._run_script(DEFAULT_SCRIPT, "stop")
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        stop = next(parts for parts in stop_log if parts[0] == "compose")
        self.assertEqual(stop[-3:], ["stop", "db", "redis"])
        self.assertNotIn("down", stop)
        self.assertNotIn("--remove-orphans", stop)
        self.assertNotIn("-v", stop)

        status, status_log = self._run_script(DEFAULT_SCRIPT, "status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(next(parts for parts in status_log if parts[0] == "compose")[-3:], ["ps", "db", "redis"])

        logs, logs_log = self._run_script(DEFAULT_SCRIPT, "logs")
        self.assertEqual(logs.returncode, 0, logs.stderr)
        self.assertEqual(
            next(parts for parts in logs_log if parts[0] == "compose")[-5:],
            ["logs", "--follow", "--tail=200", "db", "redis"],
        )

    def test_integration_start_and_dev_use_only_integration_files(self) -> None:
        started, start_log = self._run_script(INTEGRATION_SCRIPT, "start")
        self.assertEqual(started.returncode, 0, started.stderr)
        start = next(parts for parts in start_log if parts[0] == "compose" and "up" in parts)
        self.assertIn(str(REPO_ROOT / "compose.integration.yml"), start)
        self.assertNotIn(str(REPO_ROOT / "compose.yml"), start)
        self.assertNotIn(str(REPO_ROOT / "compose.integration.dev.yml"), start)
        self.assertNotIn("--remove-orphans", start)

        development, dev_log = self._run_script(INTEGRATION_SCRIPT, "dev")
        self.assertEqual(development.returncode, 0, development.stderr)
        up = next(parts for parts in dev_log if parts[0] == "compose" and "up" in parts)
        watch = next(parts for parts in dev_log if parts[0] == "compose" and "watch" in parts)
        for command in (up, watch):
            self.assertIn(str(REPO_ROOT / "compose.integration.yml"), command)
            self.assertIn(str(REPO_ROOT / "compose.integration.dev.yml"), command)
        self.assertEqual(watch[-2:], ["watch", "--no-up"])
        self.assertNotIn("--remove-orphans", up)
        self._assert_no_fixture_secret(development)

    def test_integration_stop_status_and_logs_preserve_volumes(self) -> None:
        stopped, stop_log = self._run_script(INTEGRATION_SCRIPT, "stop")
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        stop = next(parts for parts in stop_log if parts[0] == "compose")
        self.assertEqual(stop[-1], "down")
        self.assertNotIn("-v", stop)
        self.assertNotIn("--volumes", stop)
        self.assertNotIn("--remove-orphans", stop)

        status, status_log = self._run_script(INTEGRATION_SCRIPT, "status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(next(parts for parts in status_log if parts[0] == "compose")[-1], "ps")

        logs, logs_log = self._run_script(INTEGRATION_SCRIPT, "logs")
        self.assertEqual(logs.returncode, 0, logs.stderr)
        self.assertEqual(
            next(parts for parts in logs_log if parts[0] == "compose")[-3:],
            ["logs", "--follow", "--tail=200"],
        )

    def test_default_export_storage_uses_readonly_source_and_current_user(self) -> None:
        completed, logged = self._run_script(DEFAULT_SCRIPT, "export-storage")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(any(parts[0] == "build" for parts in logged))
        export = next(
            parts
            for parts in logged
            if parts[0] == "run" and "runtime_storage.py" in " ".join(parts)
        )
        self.assertIn("--user", export)
        self.assertTrue(
            any(
                part
                == "type=volume,source=fixture-storage-volume,target=/source,readonly"
                for part in export
            )
        )
        self.assertTrue(
            any(part.startswith("type=bind,source=") and part.endswith(",target=/target") for part in export)
        )
        self.assertIn("export", export)
        self.assertFalse(any(parts[:2] == ["volume", "create"] for parts in logged))
        self.assertNotIn("chown", " ".join(export))
        self._assert_no_fixture_secret(completed)

    def test_command_boundaries_and_legacy_entrypoints(self) -> None:
        for command in ("dev", "migrate-storage", "integration-start"):
            completed, logged = self._run_script(DEFAULT_SCRIPT, command)
            self.assertNotEqual(completed.returncode, 0)
            self.assertEqual(logged, [])
        for command in ("init-env", "bootstrap", "migrate-storage", "export-storage", "integration-start"):
            completed, logged = self._run_script(INTEGRATION_SCRIPT, command)
            self.assertNotEqual(completed.returncode, 0)
            self.assertEqual(logged, [])
        self.assertFalse(LAUNCH_AGENT_SCRIPT.exists())
        self.assertFalse((REPO_ROOT / "compose.dev.yml").exists())

    def test_scripts_are_executable_and_docker_wait_is_bounded(self) -> None:
        tracked_mode = subprocess.run(
            (
                "git",
                "ls-files",
                "--stage",
                "--",
                str(NATIVE_ENV_SCRIPT.relative_to(REPO_ROOT)),
            ),
            cwd=REPO_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(tracked_mode.returncode, 0, tracked_mode.stderr)
        self.assertTrue(
            tracked_mode.stdout.startswith("100755 "),
            "native-env.sh must be executable in a clean checkout",
        )
        for script in (DEFAULT_SCRIPT, INTEGRATION_SCRIPT, NATIVE_ENV_SCRIPT):
            self.assertTrue(script.is_file(), f"{script.name} is missing")
            self.assertTrue(os.access(script, os.X_OK), f"{script.name} is not executable")
            syntax = subprocess.run(
                ("bash", "-n", str(script)),
                cwd=REPO_ROOT,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(syntax.returncode, 0, syntax.stderr)
        for script in (DEFAULT_SCRIPT, INTEGRATION_SCRIPT):
            completed, logged = self._run_script(script, "start", docker_ready=False)
            self.assertNotEqual(completed.returncode, 0)
            self.assertTrue(any(parts[0] == "info" for parts in logged))
            self.assertFalse(any(parts[0] == "compose" for parts in logged))
            self.assertIn("Docker Desktop", completed.stderr)

    def test_runtime_tools_image_is_only_used_by_explicit_export(self) -> None:
        dockerfile = RUNTIME_TOOLS_DOCKERFILE.read_text(encoding="utf-8")
        self.assertIn("python:3.11-slim", dockerfile)
        self.assertIn("runtime_env.py", dockerfile)
        self.assertIn("runtime_storage.py", dockerfile)
        default_script = DEFAULT_SCRIPT.read_text(encoding="utf-8")
        integration_script = INTEGRATION_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("runtime-tools", default_script)
        self.assertIn("runtime_storage", default_script)
        self.assertNotIn("runtime-tools", integration_script)
        self.assertNotIn("runtime_storage", integration_script)
        self.assertNotIn("backend/.env", integration_script)


if __name__ == "__main__":
    unittest.main()
