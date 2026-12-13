"""离线运行 Phoenix 收件与部署脚本。子进程只能看到临时目录内的命令。"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

try:
    import yaml
except ImportError:
    yaml = None

ROOT = Path(__file__).resolve().parents[2]
OPS = ROOT / "ops/phoenix"
SHA = "a" * 40


def archive(*extra: str) -> bytes:
    body = io.BytesIO()
    with tarfile.open(fileobj=body, mode="w:gz", pax_headers={"comment": SHA}) as bundle:
        for name in (".dockerignore", "backend/Dockerfile", "frontend/Dockerfile", *extra):
            bundle.addfile(tarfile.TarInfo(name))
    return body.getvalue()


FAKE_SUDO = r"""#!/bin/bash
set -eu
[[ "$1" = -n && "$2" = docker ]] || exit 90
shift 2
echo "$*" >> "$HOME/log"
case "$1" in
    compose)
        case " $* " in
            *" ps "*) echo 123456789abc ;;
            *" up "*)
                [[ " $* " != *" redis "* && " $* " != *" db "* ]] || exit 91
                if [[ "$*" == *previous.yaml* ]]; then
                    echo previous > "$HOME/live"
                else
                    echo candidate > "$HOME/live"
                fi ;;
            *" stop "*|*" start "*|*" config "*) ;;
            *) exit 92 ;;
        esac ;;
    inspect) printf 'sha256:%064d\n' 1 ;;
    image) [[ "$2" = tag ]] ;;
    build) cat > /dev/null ;;
    run) echo current ;;
    exec)
        case "$*" in
            *psql*)
                sql=$(cat)
                if [[ "$sql" == *alembic_version* ]]; then echo "$SCHEMA"
                elif [[ "$FAULT" = busy ]]; then echo t
                else echo f
                fi ;;
            *"python -"*) cat >/dev/null; [[ "$FAULT" != worker ]] ;;
            *pg_dump*) echo backup ;;
            *pg_restore*) [[ "$(cat)" = backup && "$FAULT" != backup ]] ;;
            *) exit 93 ;;
        esac ;;
    *) exit 94 ;;
esac
"""


class PhoenixDeployTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / "mathagent-migration/deployment"
        self.root.mkdir(parents=True)
        self.state = self.root / "last-success.json"
        self.log = self.home / "log"
        self.override = self.root / "live-images.yaml"
        shutil.copyfile(OPS / "deploy.sh", self.root / "deploy.sh")
        for tool in ("cat", "cp", "mkdir", "mktemp", "mv"):
            (self.home / tool).symlink_to(shutil.which(tool))
        self.stub("sudo", FAKE_SUDO)
        self.stub("curl", """#!/bin/bash
if [[ "$FAULT" = health && -f "$HOME/live" && "$(cat "$HOME/live")" = candidate ]]; then
    echo 503
else
    echo 200
fi
""")

    def stub(self, name: str, script: str) -> None:
        dest = self.home / name
        dest.write_text(script)
        dest.chmod(0o700)

    def receive(self, *, run=10, fault="", body=None, command=None, success=True):
        body = archive() if body is None else body
        command = command or f"deploy {run} {SHA} {hashlib.sha256(body).hexdigest()}"
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-S", OPS / "receive.py"],
            input=body, cwd=self.home, capture_output=True, timeout=15,
            env={"HOME": str(self.home), "PATH": str(self.home), "SSH_ORIGINAL_COMMAND": command,
                 "FAULT": fault, "SCHEMA": "old" if fault == "migration" else "current"},
        )
        self.assertEqual(result.returncode == 0, success, result.stderr.decode())
        return result.stdout

    def test_probe_and_rejected_input_never_start_deployment(self):
        self.assertIn(b"phoenix-deploy-ready", self.receive(command="probe"))
        self.receive(command="unsupported", success=False)
        self.receive(command=f"deploy 10 {SHA} {'0' * 64}", success=False)
        self.receive(body=archive("backend/.env"), success=False)
        self.receive(body=archive("backend/../file"), success=False)
        self.assertFalse(self.log.exists())
        self.assertFalse(self.state.exists())

    def test_success_backed_up_and_older_or_repeated_run_ignored(self):
        self.receive()
        self.assertEqual(json.loads(self.state.read_text()), {"run_number": 10, "sha": SHA})
        self.assertIn("mathagent-release-backend:" + SHA, self.override.read_text())
        self.assertIn("mathagent-release-frontend:" + SHA, self.override.read_text())
        self.assertTrue(any((self.root.parent / "backups").rglob("before.dump")))
        log = self.log.read_text()
        self.receive(run=9)
        self.receive(run=10)
        self.assertEqual(self.log.read_text(), log)

    def test_pending_jobs_and_migrations_do_not_stop_running_services(self):
        for reason in ("busy", "migration"):
            with self.subTest(reason=reason):
                self.receive(fault=reason, success=False)
                self.assertNotIn(" stop ", self.log.read_text())
                self.assertFalse(self.state.exists())

    def test_failed_drain_or_backup_restarts_old_services_without_switching(self):
        for reason in ("worker", "backup"):
            with self.subTest(reason=reason):
                self.log.write_text("")
                self.receive(fault=reason, success=False)
                self.assertIn(" start ", self.log.read_text())
                self.assertNotIn(" up ", self.log.read_text())
                self.assertFalse(self.state.exists())

    def test_bad_health_rolls_back_and_failed_run_is_retryable(self):
        self.receive(run=9)
        previous = self.state.read_bytes()
        # 上次成功的镜像是本次替换前的健康旧版本。
        (self.home / "live").write_text("previous\n")
        self.receive(fault="health", success=False)
        self.assertEqual((self.home / "live").read_text().strip(), "previous")
        self.assertIn("mathagent-rollback-api:", self.override.read_text())
        self.assertEqual(self.state.read_bytes(), previous)
        self.receive()
        self.assertEqual(json.loads(self.state.read_text())["run_number"], 10)

    @unittest.skipUnless(yaml, "用项目后端解释器提供 PyYAML")
    def test_workflow_only_accepts_successful_same_repo_main_push(self):
        workflow = yaml.load(
            (ROOT / ".github/workflows/phoenix-deploy.yml").read_text(), Loader=yaml.BaseLoader
        )
        self.assertEqual(workflow["on"], {
            "workflow_run": {"workflows": ["CI"], "branches": ["main"], "types": ["completed"]}
        })
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        job = workflow["jobs"]["deploy"]
        self.assertEqual(job["environment"], "phoenix")
        conditions = {clause.strip() for clause in job["if"].split("&&")}
        for clause in ("event == 'push'", "head_branch == 'main'", "conclusion == 'success'",
                       "head_repository.full_name == github.repository", "path == '.github/workflows/ci.yml'"):
            self.assertIn("github.event.workflow_run." + clause, conditions)
        checkout = job["steps"][0]["with"]
        self.assertEqual(checkout["ref"], "${{ github.event.workflow_run.head_sha }}")
        self.assertEqual(checkout["persist-credentials"], "false")
        for step in job["steps"]:
            if "run" in step:
                subprocess.run(["/bin/bash", "-n"], input=step["run"], text=True, check=True)

        # 用替身在出站前核对实际 shell 行为，不读取任何真实凭据或访问 GitHub。
        body = archive()
        (self.home / "context.tar.gz").write_bytes(body)
        digest = hashlib.sha256(body).hexdigest()
        (self.home / "cut").symlink_to(shutil.which("cut"))
        self.stub("rm", "#!/bin/bash\nexit 0\n")
        self.stub("sha256sum", f"#!/bin/bash\necho {digest}\n")
        self.stub("gh", '#!/bin/bash\necho "$LATEST"\n')
        self.stub("ssh", '#!/bin/bash\necho "$*" > "$HOME/log"\ncat > "$HOME/sent"\n')
        for latest in ("b" * 40, SHA):
            subprocess.run(
                ["/bin/bash", "-ec", job["steps"][-1]["run"]], cwd=self.home, check=True,
                env={"PATH": str(self.home), "HOME": str(self.home), "RUNNER_TEMP": str(self.home),
                     "PHOENIX_HOST": "192.0.2.1", "HOST_KEYS": "test", "DEPLOY_KEY": "test",
                     "GITHUB_REPOSITORY": "example/repo", "LATEST": latest, "COMMIT": SHA, "CI_NUMBER": "10"},
                capture_output=True, timeout=10,
            )
            self.assertEqual(self.log.exists(), latest == SHA)
        self.assertIn("StrictHostKeyChecking=yes", self.log.read_text())
        self.assertIn(f"deploy 10 {SHA} {digest}", self.log.read_text())
        self.assertEqual((self.home / "sent").read_bytes(), body)
