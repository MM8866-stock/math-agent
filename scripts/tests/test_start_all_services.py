from __future__ import annotations

import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest


REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "start-all-services.sh"


class StartAllServicesTests(unittest.TestCase):
    def _run_bash(
        self,
        body: str,
        *,
        timeout: float = 20,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ("bash", "-c", body),
            cwd=REPO_ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    @staticmethod
    def _is_live_process(pid: int) -> bool:
        result = subprocess.run(
            ("ps", "-o", "stat=", "-p", str(pid)),
            check=False,
            capture_output=True,
            text=True,
        )
        state = result.stdout.strip()
        return result.returncode == 0 and bool(state) and not state.startswith("Z")

    def test_script_is_executable_and_has_valid_bash_syntax(self) -> None:
        self.assertTrue(SCRIPT.is_file())
        self.assertTrue(os.access(SCRIPT, os.X_OK))
        completed = subprocess.run(
            ("bash", "-n", str(SCRIPT)),
            cwd=REPO_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_managed_process_uses_its_own_group_and_stops_grandchildren(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "runtime"
            child_file = Path(directory) / "child.pid"
            marker = "managed-grandchild-marker"
            python_code = (
                "import pathlib,subprocess,sys,time; "
                f"child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(300)','{marker}']); "
                "pathlib.Path(sys.argv[1]).write_text(str(child.pid)); time.sleep(300)"
            )
            body = f"""
source {shlex.quote(str(SCRIPT))}
RUNTIME_DIR={shlex.quote(str(runtime))}
PID_DIR="${{RUNTIME_DIR}}/pids"
LOG_DIR="${{RUNTIME_DIR}}/logs"
LOCK_ROOT="${{RUNTIME_DIR}}/locks"
OPERATION_LOCK="${{LOCK_ROOT}}/operation.lock"
CELERY_LOCK="${{LOCK_ROOT}}/celery.lock"
VENV_PYTHON={shlex.quote(sys.executable)}
ensure_runtime_dirs
start_managed_process fixture /tmp {marker} {shlex.quote(sys.executable)} -c {shlex.quote(python_code)} {shlex.quote(str(child_file))}
for _ in $(seq 1 100); do [[ -f {shlex.quote(str(child_file))} ]] && break; sleep 0.02; done
read_process_record fixture
printf 'record=%s:%s\n' "${{MANAGED_PID}}" "${{MANAGED_PGID}}"
stop_managed_process fixture
[[ ! -e "${{PID_DIR}}/fixture.pid" ]]
"""
            completed = self._run_bash(body)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            record = next(
                line.removeprefix("record=")
                for line in completed.stdout.splitlines()
                if line.startswith("record=")
            )
            pid, pgid = record.split(":")
            self.assertEqual(pid, pgid)
            child_pid = int(child_file.read_text(encoding="utf-8"))
            for _ in range(50):
                if not self._is_live_process(child_pid):
                    break
                time.sleep(0.02)
            self.assertFalse(self._is_live_process(child_pid))
            self.assertEqual((runtime.stat().st_mode & 0o777), 0o700)
            self.assertEqual(((runtime / "pids").stat().st_mode & 0o777), 0o700)
            self.assertEqual(((runtime / "logs").stat().st_mode & 0o777), 0o700)
            self.assertEqual(
                ((runtime / "logs" / "fixture.log").stat().st_mode & 0o777),
                0o600,
            )

    def test_stale_reused_pid_is_not_signalled(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            body = f"""
source {shlex.quote(str(SCRIPT))}
RUNTIME_DIR={shlex.quote(str(runtime))}
PID_DIR="${{RUNTIME_DIR}}/pids"
LOG_DIR="${{RUNTIME_DIR}}/logs"
LOCK_ROOT="${{RUNTIME_DIR}}/locks"
ensure_runtime_dirs
printf '%s\t%s\t%s\n' "$$" "$$" definitely-not-this-shell >"${{PID_DIR}}/api.pid"
if stop_managed_process api; then exit 21; fi
kill -0 "$$"
[[ ! -e "${{PID_DIR}}/api.pid" ]]
printf 'shell-alive\n'
"""
            completed = self._run_bash(body)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("shell-alive", completed.stdout)
            self.assertIn("PID/PGID", completed.stderr)

    def test_persistent_celery_lock_rejects_a_second_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first"
            second = Path(directory) / "second"
            lock_root = Path(directory) / "global-locks"
            marker = "app.tasks.celery_app"
            body = f"""
source {shlex.quote(str(SCRIPT))}
RUNTIME_DIR={shlex.quote(str(first))}
PID_DIR="${{RUNTIME_DIR}}/pids"
LOG_DIR="${{RUNTIME_DIR}}/logs"
LOCK_ROOT={shlex.quote(str(lock_root))}
CELERY_LOCK="${{LOCK_ROOT}}/celery-beat.lock"
VENV_PYTHON={shlex.quote(sys.executable)}
ensure_runtime_dirs
claim_celery_lock
start_managed_process celery /tmp {marker} {shlex.quote(sys.executable)} -c {shlex.quote('import time; time.sleep(300)')} {marker}
publish_celery_lock
FIRST_PID_DIR="${{PID_DIR}}"
RUNTIME_DIR={shlex.quote(str(second))}
PID_DIR="${{RUNTIME_DIR}}/pids"
LOG_DIR="${{RUNTIME_DIR}}/logs"
ensure_runtime_dirs
if claim_celery_lock; then exit 22; fi
PID_DIR="${{FIRST_PID_DIR}}"
stop_managed_process celery
"""
            completed = self._run_bash(body)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("Celery worker+beat", completed.stderr)
            self.assertFalse((lock_root / "celery-beat.lock").exists())

    def test_custom_api_port_is_forwarded_to_next_server(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backend = root / "backend"
            frontend = root / "frontend"
            (backend / ".venv" / "bin").mkdir(parents=True)
            (frontend / "node_modules").mkdir(parents=True)
            (backend / ".env").write_text("AUTH_BYPASS_FOR_TEST=1\n", encoding="utf-8")
            for executable in (backend / ".venv" / "bin" / "python", backend / ".venv" / "bin" / "celery"):
                executable.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
                executable.chmod(0o755)
            body = f"""
source {shlex.quote(str(SCRIPT))}
RUNTIME_DIR={shlex.quote(str(root / 'runtime'))}
PID_DIR="${{RUNTIME_DIR}}/pids"; LOG_DIR="${{RUNTIME_DIR}}/logs"; LOCK_ROOT="${{RUNTIME_DIR}}/locks"
BACKEND_DIR={shlex.quote(str(backend))}; FRONTEND_DIR={shlex.quote(str(frontend))}
VENV_PYTHON="${{BACKEND_DIR}}/.venv/bin/python"; VENV_CELERY="${{BACKEND_DIR}}/.venv/bin/celery"
API_PORT=8123; SKIP_MIGRATE=1
validate_api_binding() {{ return 0; }}
is_port_listening() {{ return 1; }}
service_is_managed_running() {{ return 1; }}
claim_celery_lock() {{ return 0; }}
publish_celery_lock() {{ return 0; }}
wait_for_port() {{ return 0; }}
wait_for_http() {{ printf 'http:%s\n' "$2"; }}
wait_for_celery() {{ printf 'celery-ready\n'; }}
start_managed_process() {{ local name=$1; shift 3; printf '%s:%s\n' "${{name}}" "$*"; STARTED_SERVICES="${{name}} ${{STARTED_SERVICES}}"; }}
start_apps
"""
            completed = self._run_bash(body)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("BACKEND_INTERNAL_URL=http://127.0.0.1:8123", completed.stdout)
            self.assertIn("http:http://127.0.0.1:3000/imports", completed.stdout)
            self.assertIn("celery-ready", completed.stdout)

    def test_failed_start_rolls_back_only_this_invocation(self) -> None:
        body = f"""
source {shlex.quote(str(SCRIPT))}
start_infra() {{ return 0; }}
start_apps() {{ STARTED_SERVICES='api '; return 37; }}
stop_managed_process() {{ printf 'stopped:%s\n' "$1"; }}
cmd_start
"""
        completed = self._run_bash(body)
        self.assertEqual(completed.returncode, 37)
        self.assertEqual(completed.stdout.strip(), "stopped:api")

    def test_start_flags_and_non_loopback_bypass_guard(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backend = root / "backend"
            backend.mkdir()
            python_stub = root / "python"
            python_stub.write_text("#!/usr/bin/env bash\nprintf '1\\n'\n", encoding="utf-8")
            python_stub.chmod(0o755)
            body = f"""
source {shlex.quote(str(SCRIPT))}
parse_start_options --skip-infra --skip-migrate --skip-frontend
printf 'flags=%s:%s:%s\n' "${{SKIP_INFRA}}" "${{SKIP_MIGRATE}}" "${{SKIP_FRONTEND}}"
BACKEND_DIR={shlex.quote(str(backend))}
VENV_PYTHON={shlex.quote(str(python_stub))}
API_HOST=0.0.0.0
if validate_api_binding; then exit 23; fi
"""
            completed = self._run_bash(body)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("flags=1:1:1", completed.stdout)
            self.assertIn("AUTH_BYPASS_FOR_TEST=1", completed.stderr)

    def test_status_works_without_runtime_pid_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dev_services = root / "dev-services"
            dev_services.write_text(
                "#!/usr/bin/env bash\nprintf 'infra-status\\n'\n",
                encoding="utf-8",
            )
            dev_services.chmod(0o755)
            environment = os.environ.copy()
            environment.update(
                {
                    "MATH_AGENT_RUNTIME_DIR": str(root / "runtime"),
                    "MATH_AGENT_APP_LOCK_DIR": str(root / "locks"),
                    "MATH_AGENT_DEV_SERVICES_SCRIPT": str(dev_services),
                    "MATH_AGENT_VENV_PYTHON": str(root / "missing-python"),
                    "MATH_AGENT_API_PORT": "9",
                    "MATH_AGENT_FRONTEND_PORT": "9",
                }
            )
            completed = subprocess.run(
                (str(SCRIPT), "status"),
                cwd=REPO_ROOT,
                env=environment,
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("infra-status", completed.stdout)
            self.assertIn("managed=no", completed.stdout)


if __name__ == "__main__":
    unittest.main()
