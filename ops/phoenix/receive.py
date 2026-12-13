"""Phoenix 部署专用 SSH forced command。主机上只运行预装的部署脚本。"""

import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tarfile
import tempfile


ROOT = Path.home() / "mathagent-migration" / "deployment"
MAX_UPLOAD = 64 * 1024 * 1024
MAX_EXPANDED = 256 * 1024 * 1024
CHUNK = 1024 * 1024
COMMAND = re.compile(r"deploy ([1-9][0-9]{0,17}) ([0-9a-f]{40}) ([0-9a-f]{64})")


def upload_timeout(_signum, _frame) -> None:
    raise TimeoutError("archive upload timed out")


def receive(archive: Path, digest: str) -> None:
    total = 0
    checksum = hashlib.sha256()
    with archive.open("xb") as out:
        while block := sys.stdin.buffer.read(CHUNK):
            total += len(block)
            if total > MAX_UPLOAD:
                raise ValueError("archive exceeds upload limit")
            checksum.update(block)
            out.write(block)
    if checksum.hexdigest() != digest:
        raise ValueError("archive checksum mismatch")


def validate(archive: Path, sha: str) -> None:
    total = 0
    with gzip.open(archive, "rb") as stream:
        while block := stream.read(CHUNK):
            total += len(block)
            if total > MAX_EXPANDED:
                raise ValueError("archive exceeds expanded limit")

    required = {".dockerignore", "backend/Dockerfile", "frontend/Dockerfile"}
    seen = set()
    with tarfile.open(archive, mode="r|gz") as bundle:
        if bundle.pax_headers.get("comment") != sha:
            raise ValueError("git archive revision mismatch")
        for item in bundle:
            name = item.name
            parts = name.split("/")
            if (
                not (item.isdir() or item.isfile())
                or name in seen
                or len(seen) >= 20000
                or any(p in {"", ".", "..", ".git", ".npmrc"} or p.startswith(".env") for p in parts)
                or not (
                    parts[0] in {"backend", "frontend"}
                    or parts[:2] == ["scripts", "zjw"]
                    or (name == "scripts" and item.isdir())
                    or name == ".dockerignore"
                )
            ):
                raise ValueError("unexpected archive member")
            seen.add(name)
            if item.isfile():
                required.discard(name)
    if required:
        raise ValueError("missing Docker build files")


def main() -> None:
    command = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    if command == "probe":
        print("phoenix-deploy-ready")
        return
    match = COMMAND.fullmatch(command)
    if not match:
        raise ValueError("unsupported SSH command")

    number, sha, digest = match.groups()
    run = int(number)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=ROOT) as work:
        archive = Path(work) / "context.tar.gz"
        signal.signal(signal.SIGALRM, upload_timeout)
        signal.alarm(300)
        receive(archive, digest)
        validate(archive, sha)
        signal.alarm(0)
        # 仅在归档传输完成后占用正式库同步和部署共用的锁。
        with (ROOT / "production.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = ROOT / "last-success.json"
            if state.exists():
                last = json.loads(state.read_text())
                if run == last["run_number"] and sha != last["sha"]:
                    raise ValueError("CI run number already used for another commit")
                if run <= last["run_number"]:
                    print("Deployment superseded or already complete.")
                    return

            signal.signal(signal.SIGHUP, signal.SIG_IGN)
            subprocess.run(
                ["/bin/bash", str(ROOT / "deploy.sh"), sha, str(archive)],
                stdin=subprocess.DEVNULL,
                pass_fds=(lock.fileno(),),
                check=True,
            )
            staged = Path(work) / state.name
            staged.write_text(json.dumps({"run_number": run, "sha": sha}) + "\n")
            staged.replace(state)


if __name__ == "__main__":
    main()
