#!/usr/bin/env python3
"""Push committed Mac main objects to WSL. The WSL helper must be installed separately.

On WSL, pause all editors and Git writers before granting a one-shot maintenance
window with `python3 ~/.local/share/mathagent-wsl-sync/code.py allow <full-sha>`.
An unattended run never opens a window or resets a worktree.
"""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

STATE = Path.home() / ".local/state/mathagent-wsl-sync/code"
REMOTE = Path("/home/meng/projects/math-agent")
ROOT = Path(
    os.environ.get("MATH_SYNC_ROOT", "/Users/mac/Documents/project/MathAgent")
).resolve()
REF = "refs/remotes/mac/main"
MAIN = "refs/heads/main"
MACHINE = "967d95de91e56cddaa43ec2c4476914e3c4166ee8647ebaf9f8b102c8356c311"
FIRST = "646d6f9faaf7b3f54106eed678c30ca2c8ccfa18"
BASE = STATE / "baseline.json"
WINDOW = STATE / "window.json"
JOURNAL = STATE / "applying.json"
SSH = [
    "ssh",
    "-oBatchMode=yes",
    "-oStrictHostKeyChecking=yes",
    "-oConnectTimeout=12",
    "-oServerAliveInterval=15",
    "-oServerAliveCountMax=3",
]
ROUTES = [
    ["-oHostKeyAlias=100.77.148.127", "-J", "meng-win", "meng@127.0.0.1"],
    ["meng-wsl"],
]
HELPER = "python3 -I ~/.local/share/mathagent-wsl-sync/code.py receive"
EXCLUDE = re.compile(
    r"(^|/)(?:\.env(?!(?:\.example|\.sample|\.template)(?:/|$))(?:\..*)?|\.runtime|\.venv|node_modules|\.next|\.ssh|\.aws|\.npmrc|\.netrc|id_rsa|id_ed25519|credentials\.json|.*\.(?:pem|p12|pfx|key|sqlite3?|dump))(/|$)|^backend/storage/",
    re.I,
)
SECRET = re.compile(
    rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|(?:gh[pousr]_|github_pat_|sk-(?:proj-)?)[a-zA-Z0-9_-]{24,}|(?:AKIA|ASIA)[0-9A-Z]{16}"
)
ASSIGN = re.compile(
    rb"(?im)^\s*[\w-]*(?:password|secret|api_key|access_token)\s*[:=]\s*['\"]?([A-Za-z0-9+/_-]{20,})"
)
PLACEHOLDER = re.compile(
    rb"(?i)dev-secret|change-in-production|synthetic|sensitive|example|placeholder|dummy|fake|changeme"
)
MANUAL = re.compile(
    r"(^|/)(?:\.githooks|\.github|alembic|migrations|requirements[^/]*|.*\.lock|.*lock\.json|pnpm-lock\.yaml|package\.json|pyproject\.toml|alembic\.ini|\.gitattributes|\.gitmodules|\.env[^/]*|Dockerfile[^/]*|(?:docker-)?compose[^/]*\.ya?ml|next\.config\..*)(/|$)|^backend/app/config(?:\.py|/)|^scripts/(?:app|dev)-services\.sh$"
)


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def sensitive(data):
    for match in SECRET.finditer(data):
        if not PLACEHOLDER.search(match.group(0)):
            return True
    for match in ASSIGN.finditer(data):
        if PLACEHOLDER.search(match.group(1)):
            continue
        if data[match.end() : match.end() + 1] == b"(":
            continue
        return True
    return False


def save(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(json.dumps(value, sort_keys=True).encode())
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


@contextlib.contextmanager
def lock(path):
    with path.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def cmd(*args, data=None, cwd=None, seconds=120):
    return subprocess.run(
        args,
        cwd=cwd or ROOT,
        input=data,
        capture_output=True,
        check=True,
        timeout=seconds,
    ).stdout


def git(*args, data=None):
    return cmd(
        "git",
        "--no-replace-objects",
        "--literal-pathspecs",
        "-c",
        "core.hooksPath=/dev/null",
        *args,
        data=data,
    )


def head():
    return git("rev-parse", "--verify", "HEAD").decode().strip()


def received():
    return git("for-each-ref", "--format=%(objectname)", REF).decode().strip()


def repo():
    require(
        Path(git("rev-parse", "--show-toplevel").decode().strip()) == ROOT
        and (ROOT / ".git").is_dir()
        and not (ROOT / ".git").is_symlink(),
        "wrong_worktree",
    )
    git("merge-base", "--is-ancestor", FIRST, "HEAD")


def idle_git():
    require(git("symbolic-ref", "-q", "HEAD").strip() == MAIN.encode(), "not_main")
    for flag in (
        "MERGE_HEAD",
        "CHERRY_PICK_HEAD",
        "REVERT_HEAD",
        "rebase-apply",
        "rebase-merge",
        "sequencer",
        "index.lock",
        "BISECT_LOG",
    ):
        require(not (ROOT / ".git" / flag).exists(), "git_busy")
    require(not git("ls-files", "-u"), "unmerged_index")


def paths(raw):
    return [os.fsdecode(name) for name in raw.split(b"\0") if name]


def entries(commit=None):
    rows = git("ls-tree", "-rz", commit) if commit else git("ls-files", "--stage", "-z")
    result = {}
    for row in rows.split(b"\0"):
        if row:
            info, name = row.split(b"\t", 1)
            parts = info.decode().split()
            result[os.fsdecode(name)] = parts[0] + " " + parts[2 if commit else 1]
    return result


def work(name):
    path = ROOT / name
    if any(p.is_symlink() for p in path.parents if p != ROOT):
        return "unsafe"
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    except NotADirectoryError:
        return "unsafe"
    if not stat.S_ISREG(st.st_mode):
        return "unsafe"
    h = hashlib.sha1(f"blob {st.st_size}\0".encode(), usedforsecurity=False)
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return ("100755 " if st.st_mode & 0o111 else "100644 ") + h.hexdigest()


def inventory(commit):
    tree, index = entries(commit), entries()
    names = (
        tree.keys()
        | index.keys()
        | set(paths(git("ls-files", "-oz", "--exclude-standard")))
    )
    dirty = {}
    for name in names:
        if EXCLUDE.search(name):
            continue
        item = [index.get(name), work(name)]
        if item != [tree.get(name)] * 2:
            dirty[name] = item
    require(commit == head() and index == entries(), "snapshot_changed")
    return dirty


def scan(base, source):
    """Check intermediate commits too, including files removed before the tip."""
    git("merge-base", "--is-ancestor", base, source)
    revisions = git("rev-list", source, "^" + base).splitlines()
    seen = set()
    for rev in revisions:
        sha = rev.decode()
        require(not sensitive(git("cat-file", "commit", sha)), "sensitive_commit")
        diff = (
            git(
                "diff-tree",
                "--root",
                "-m",
                "-r",
                "--no-commit-id",
                "--no-renames",
                "--raw",
                "--no-abbrev",
                "-z",
                sha,
            )
            .rstrip(b"\0")
            .split(b"\0")
        )
        for info, name in zip(diff[::2], diff[1::2], strict=len(diff) > 1):
            _, mode, _, oid, change = info.split()
            if change == b"D":
                continue
            require(not EXCLUDE.search(os.fsdecode(name)), "excluded_path")
            require(mode in (b"100755", b"100644"), "unsupported_file")
            if oid not in seen:
                require(
                    not sensitive(git("cat-file", "blob", oid.decode())),
                    "sensitive_blob",
                )
                seen.add(oid)


def send(mode):
    repo()
    idle_git()
    source = head()
    for route in ROUTES:
        with subprocess.Popen(
            [*SSH, *route, HELPER],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as proc:
            line = proc.stdout.readline()
            if not line:
                continue
            hello = json.loads(line)
            require(
                hello["machine"] == MACHINE and hello["repo"] == str(REMOTE),
                "wrong_target",
            )
            base = hello["received"] or hello["target"]
            require(re.fullmatch("[0-9a-f]{40}", base), "invalid_ref")
            pack = b""
            if source != base:
                scan(base, source)
                if mode == "run":
                    pack = git(
                        "pack-objects",
                        "--stdout",
                        "--revs",
                        data=f"{source}\n^{base}\n".encode(),
                    )
            dirty = (
                inventory(source)
                if hello["bootstrap"] and hello["target"] == source
                else None
            )
            msg = {"source": source, "dirty": dirty, "mode": mode, "bytes": len(pack)}
            idle_git()
            require(head() == source, "source_changed")
            try:
                out, _ = proc.communicate(
                    json.dumps(msg).encode() + b"\n" + pack, timeout=900
                )
            except subprocess.TimeoutExpired:
                proc.kill()
                raise
            require(proc.returncode == 0 and out, "receiver_failed")
            report = json.loads(out)
            if mode == "run":
                save(STATE / "status.json", report)
            return report
    raise RuntimeError("wsl_unavailable")


def preflight(old, new, base):
    idle_git()
    require(head() == old and received() == new, "target_changed")
    git("merge-base", "--is-ancestor", old, new)
    before, after, index = entries(old), entries(new), entries()
    changed = sorted(
        n for n in before.keys() | after.keys() if before.get(n) != after.get(n)
    )
    conflicts, updates = [], {}
    for name in changed:
        a, b = before.get(name), after.get(name)
        actual = work(name)
        if (
            MANUAL.search(name)
            or EXCLUDE.search(name)
            or index.get(name) != a
            or actual == "unsafe"
            or (b and b.split()[0] not in ("100644", "100755"))
            or (actual != a and not (actual == b and base.get(name) == [a, b]))
        ):
            conflicts.append(name)
        else:
            updates[name] = [a, actual, b]
    return conflicts, updates


def service(*args):
    return cmd("./scripts/app-services.sh", *args, seconds=180)


def worker(check):
    cmd(
        ".venv/bin/python",
        "-c",
        """
import socket, sys
from urllib.parse import urlsplit
from app.tasks.celery_app import celery_app
p = urlsplit(celery_app.conf.broker_url)
if (p.hostname, p.port, p.path) != ("127.0.0.1", 16379, "/5"):
    sys.exit(1)
name = "ma-main@" + socket.gethostname()
i = celery_app.control.inspect(destination=[name], timeout=3)
if i.ping() != {name: {"ok": "pong"}}:
    sys.exit(2)
if sys.argv[1] == "idle":
    for probe in (i.active, i.reserved, i.scheduled):
        if probe() != {name: []}:
            sys.exit(3)
    with celery_app.connection_for_read() as connection:
        if connection.default_channel.queue_declare(queue="celery", passive=True).message_count:
            sys.exit(4)
""",
        check,
        cwd=ROOT / "backend",
        seconds=30,
    )


def restart():
    since = time.time()
    service("restart")
    while time.time() - since < 90:
        try:
            service("status")
            for url in ("18000/api/v1/health", "13000/imports", "13000/questions"):
                response = cmd(
                    "curl",
                    "-fsS",
                    "--noproxy",
                    "*",
                    "--max-time",
                    "8",
                    "-w",
                    "\n%{http_code}",
                    "http://127.0.0.1:" + url,
                )
                body, status = response.rsplit(b"\n", 1)
                require(status == b"200", "http_status")
                if "health" in url:
                    require(json.loads(body)["status"] == "ok", "health")
            worker("ping")
            log = Path.home() / "mac-deploy/ma/main/logs/beat.log"
            require(log.stat().st_mtime >= since, "beat_not_started")
            return
        except (subprocess.CalledProcessError, OSError, ValueError, RuntimeError):
            time.sleep(2)
    raise RuntimeError("service_unhealthy")


def write_file(name, expected, target):
    if expected == target:
        return
    path = ROOT / name
    require(work(name) == expected, "concurrent_edit")
    if not target:
        path.unlink()
        return
    mode, oid = target.split()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        stream.write(git("cat-file", "blob", oid))
        os.fchmod(stream.fileno(), int(mode[-3:], 8))
    try:
        require(work(name) == expected, "concurrent_edit")
        if expected is None:
            os.link(tmp, path)
        else:
            os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def update_index(updates, old, new):
    index = entries()
    data = bytearray()
    for name, values in updates.items():
        require(index.get(name) == values[old], "index_changed")
        value = values[new] or ("0 " + "0" * 40)
        data.extend(value.encode() + b"\t" + os.fsencode(name) + b"\0")
    git("update-index", "-z", "--index-info", data=data)


def apply(old, new, updates, base, expiry):
    runtime = any(not n.startswith("docs/") and not n.endswith(".md") for n in updates)
    if runtime:
        service("status")
        worker("idle")
    save(JOURNAL, {"before": old, "after": new, "paths": updates, "runtime": runtime})
    written = []
    indexed = moved = stopped = False
    try:
        if runtime:
            service("stop", "web", "api", "beat")
            worker("idle")
            service("stop", "worker")
            stopped = True
        require(time.time() < expiry, "expired")
        require(preflight(old, new, base) == ([], updates), "preflight_changed")
        for name, (_, actual, target) in updates.items():
            write_file(name, actual, target)
            written.append(name)
        update_index(updates, 0, 2)
        indexed = True
        idle_git()
        git("update-ref", MAIN, new, old)
        moved = True
        require(all(work(n) == v[2] for n, v in updates.items()), "changed_after_apply")
        if runtime:
            restart()
    except BaseException:
        if moved:
            if runtime:
                service("stop")
            idle_git()
            git("update-ref", MAIN, old, new)
        if indexed:
            update_index(updates, 2, 0)
        for name in reversed(written):
            _, actual, target = updates[name]
            write_file(name, target, actual)
        if stopped:
            restart()
        elif runtime:
            # An in-flight task may have appeared after admission was closed.
            # systemctl start preserves an already running worker.
            service("start")
            service("status")
        JOURNAL.unlink()
        raise
    JOURNAL.unlink()


def receive():
    old, ref = head(), received()
    hello = {
        "machine": MACHINE,
        "repo": str(ROOT),
        "received": ref,
        "target": old,
        "bootstrap": not BASE.exists(),
    }
    print(json.dumps(hello), flush=True)
    msg = json.loads(sys.stdin.buffer.readline())
    source, mode, size = msg["source"], msg["mode"], msg["bytes"]
    require(
        re.fullmatch("[0-9a-f]{40}", source) and mode in ("run", "plan"),
        "invalid_request",
    )
    report = {
        "status": "current",
        "source": source,
        "target": old,
        "received": ref,
        "pending": source != old,
        "bytes": size,
        "conflicts": [],
        "checked_at": int(time.time()),
    }
    if hello["bootstrap"] and old == source:
        mac = msg["dirty"]
        local = inventory(old)
        common = {n: v for n, v in local.items() if v == mac.get(n)}
        differing = sorted((mac.keys() | local.keys()) - common.keys())
        baseline = {"head": old, "common": common, "different": differing}
        if mode == "run":
            save(BASE, baseline)
    elif BASE.exists():
        baseline = json.loads(BASE.read_bytes())
    else:
        baseline = None
    if baseline is not None:
        report["common_dirty"] = len(baseline["common"])
        report["initial_differences"] = len(baseline["different"])
        report["review_paths"] = baseline["different"]
    if mode == "plan" and ref != source:
        return dict(report, status="would_receive")
    if ref != source:
        if size:
            pack = sys.stdin.buffer.read(size)
            require(len(pack) == size, "incomplete_pack")
            git("index-pack", "--stdin", "--strict", data=pack)
        git("merge-base", "--is-ancestor", ref or old, source)
        git("update-ref", REF, source, ref or "0" * 40)
        report["received"] = source
    if JOURNAL.exists():
        return dict(report, status="recovery_required")
    if not baseline:
        return dict(report, status="baseline_required")
    if old == source:
        try:
            idle_git()
        except (RuntimeError, subprocess.CalledProcessError):
            return dict(report, status="branch_conflict", pending=True)
        return report
    try:
        conflicts, updates = preflight(old, source, baseline["common"])
    except (RuntimeError, subprocess.CalledProcessError):
        return dict(report, status="branch_conflict")
    conflicts = sorted(set(conflicts) | (set(updates) & set(baseline["different"])))
    if conflicts:
        return dict(report, status="conflict", conflicts=conflicts)
    permit = json.loads(WINDOW.read_bytes()) if WINDOW.exists() else {}
    if (
        mode != "run"
        or permit.get("source") != source
        or permit.get("target") != old
        or permit.get("expires", 0) <= time.time()
    ):
        return dict(report, status="awaiting_window")
    with lock(STATE.parent / "target.lock"):
        WINDOW.unlink()
        apply(old, source, updates, baseline["common"], permit["expires"])
        for name in updates:
            baseline["common"].pop(name, None)
        baseline["head"] = source
        save(BASE, baseline)
    return dict(report, status="applied", pending=False, target=source)


def main():
    global ROOT
    os.umask(0o077)
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"
    for key in list(os.environ):
        if key.startswith(
            ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_", "GIT_CONFIG_")
        ):
            del os.environ[key]
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    action = sys.argv[1]
    with lock(STATE / "code.lock"):
        if action in ("run", "plan"):
            return send(action)
        ROOT = REMOTE
        require(
            hashlib.sha256(Path("/etc/machine-id").read_bytes()).hexdigest() == MACHINE,
            "wrong_machine",
        )
        repo()
        if action == "receive":
            return receive()
        if action == "allow":
            idle_git()
            require(
                received() == sys.argv[2] and re.fullmatch("[0-9a-f]{40}", sys.argv[2]),
                "wrong_revision",
            )
            permit = {
                "source": sys.argv[2],
                "target": head(),
                "expires": int(time.time()) + 600,
            }
            save(WINDOW, permit)
            return permit
        raise RuntimeError("invalid_action")


if __name__ == "__main__":
    try:
        report = main()
        print(json.dumps(report))
        if sys.argv[1] == "run" and report.get("status") in {
            "conflict",
            "branch_conflict",
            "baseline_required",
            "recovery_required",
        }:
            sys.exit(2)
    except Exception as error:
        reason = str(error) if isinstance(error, RuntimeError) else type(error).__name__
        print(json.dumps({"status": "error", "reason": reason}), flush=True)
        sys.exit(1)
