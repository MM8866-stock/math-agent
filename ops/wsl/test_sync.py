"""Offline unit tests for ops/wsl/{code,data,standby,sync}.py.

All SSH, PostgreSQL, and service calls are mocked or pointed at temporary directories.
"""

from __future__ import annotations

import base64
import csv
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace
import uuid

import psycopg2
import pytest

WSL_DIR = Path(__file__).resolve().parent


def _load(name: str):
    if str(WSL_DIR) not in sys.path:
        sys.path.insert(0, str(WSL_DIR))
    spec = importlib.util.spec_from_file_location(name, WSL_DIR / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


code = _load("code")
data = _load("data")
standby = _load("standby")
sync = _load("sync")


def _git(cwd: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *args],
        cwd=cwd,
        capture_output=True,
        check=True,
    ).stdout


def _commit_file(repo: Path, rel: str, content: bytes, msg: str = "update", mode: int | None = None) -> str:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    if mode is not None:
        os.chmod(target, mode)
    _git(repo, "add", rel)
    _git(repo, "commit", "-m", msg)
    return _git(repo, "rev-parse", "HEAD").decode().strip()


@pytest.fixture
def git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    first = _commit_file(repo, "README.md", b"init\n", "initial")

    state = tmp_path / "state" / "code"
    state.mkdir(parents=True)
    for mod in (code, standby.source):
        monkeypatch.setattr(mod, "ROOT", repo.resolve())
        monkeypatch.setattr(mod, "REMOTE", repo.resolve())
        monkeypatch.setattr(mod, "FIRST", first)
        monkeypatch.setattr(mod, "STATE", state)
        monkeypatch.setattr(mod, "BASE", state / "baseline.json")
        monkeypatch.setattr(mod, "WINDOW", state / "window.json")
        monkeypatch.setattr(mod, "JOURNAL", state / "applying.json")
    return repo


# ---------------------------------------------------------------------------
# code.py tests
# ---------------------------------------------------------------------------


def test_code_work_integrity(git_repo: Path) -> None:
    (git_repo / "plain.txt").write_bytes(b"hello")
    (git_repo / "run.sh").write_bytes(b"#!/bin/sh\n")
    os.chmod(git_repo / "run.sh", 0o755)
    (git_repo / "link.txt").symlink_to(git_repo / "plain.txt")
    (git_repo / "sub").mkdir()
    (git_repo / "sub_link").symlink_to(git_repo / "sub")
    (git_repo / "sub" / "nested.txt").write_bytes(b"x")

    assert code.work("plain.txt") == "100644 " + hashlib.sha1(b"blob 5\0hello").hexdigest()
    assert code.work("run.sh").startswith("100755 ")
    assert code.work("missing.txt") is None
    assert code.work("link.txt") == "unsafe"
    assert code.work("sub") == "unsafe"
    assert code.work("sub_link/nested.txt") == "unsafe"


def test_code_scan_secrets_and_exclusions(git_repo: Path) -> None:
    base = code.head()
    clean = _commit_file(git_repo, "src/a.py", b"print('ok')\n", "clean commit")
    code.scan(base, clean)

    # 标识符、函数调用与明显的占位文本不算密钥。
    safe = _commit_file(
        git_repo,
        "src/placeholder.py",
        b'api_key = "sk-provider-sensitive-1234"\n'
        b'api_key = decrypt_secret_with_rotation(value)\n'
        b'WEAK_JWT_SECRET = "dev-secret-change-in-production"\n',
        "placeholder values",
    )
    code.scan(clean, safe)

    # Secret in blob (runtime-concatenated to avoid triggering code.SECRET on this test file)
    bad_blob = _commit_file(
        git_repo,
        "src/secret.py",
        b"TOKEN = '" + b"-----BEGIN " + b"RSA PRIVATE KEY" + b"-----\nabc'\n",
        "add file",
    )
    with pytest.raises(RuntimeError, match="sensitive_blob"):
        code.scan(clean, bad_blob)

    # Reset back to clean for next check
    _git(git_repo, "reset", "--hard", clean)
    bad_msg = _commit_file(
        git_repo,
        "src/b.py",
        b"x = 1\n",
        "leak " + "ghp_" + "a" * 32,
    )
    with pytest.raises(RuntimeError, match="sensitive_commit"):
        code.scan(clean, bad_msg)

    _git(git_repo, "reset", "--hard", clean)
    template = _commit_file(git_repo, ".env.example", b"FOO=bar\n", "env template")
    code.scan(clean, template)

    _git(git_repo, "reset", "--hard", clean)
    excl = _commit_file(git_repo, ".env.prod", b"FOO=bar\n", "env file")
    with pytest.raises(RuntimeError, match="excluded_path"):
        code.scan(clean, excl)

    # Symlink in commit -> unsupported_file
    _git(git_repo, "reset", "--hard", clean)
    (git_repo / "sym").symlink_to("src/a.py")
    _git(git_repo, "add", "sym")
    _git(git_repo, "commit", "-m", "symlink")
    sym_sha = code.head()
    with pytest.raises(RuntimeError, match="unsupported_file"):
        code.scan(clean, sym_sha)


def test_code_preflight_conflicts_and_isolation(git_repo: Path) -> None:
    old = code.head()
    _commit_file(git_repo, "app/ok.py", b"v1\n", "v1")
    old = code.head()

    _commit_file(git_repo, "app/ok.py", b"v2\n", "v2")
    _commit_file(git_repo, "app/dirty.py", b"new\n", "dirty")
    _commit_file(git_repo, "app/base_match.py", b"v2\n", "base match")
    _commit_file(git_repo, "alembic/versions/0001.py", b"pass\n", "manual path")
    _commit_file(git_repo, ".env", b"A=1\n", "excluded path")
    new = code.head()

    # Move HEAD back to old and update REF to new
    _git(git_repo, "reset", "--hard", old)
    _git(git_repo, "update-ref", code.REF, new)

    # Create local conflicts / baseline match
    (git_repo / "app/dirty.py").write_bytes(b"local edit\n")
    base_entry_new = code.entries(new)["app/base_match.py"]
    (git_repo / "app/base_match.py").write_bytes(b"v2\n")
    base = {"app/base_match.py": [None, base_entry_new]}

    conflicts, updates = code.preflight(old, new, base)
    assert set(conflicts) == {".env", "alembic/versions/0001.py", "app/dirty.py"}
    assert "app/ok.py" in updates
    assert "app/base_match.py" in updates


def test_code_write_file_concurrent_edit_and_atomic(git_repo: Path) -> None:
    _commit_file(git_repo, "f.txt", b"v1\n", "v1")
    sha1 = code.head()
    _commit_file(git_repo, "f.txt", b"v2\n", "v2")
    sha2 = code.head()
    _git(git_repo, "reset", "--hard", sha1)

    e1 = code.entries(sha1)["f.txt"]
    e2 = code.entries(sha2)["f.txt"]

    # Concurrent edit mismatch
    (git_repo / "f.txt").write_bytes(b"tampered\n")
    with pytest.raises(RuntimeError, match="concurrent_edit"):
        code.write_file("f.txt", e1, e2)

    # Valid update & delete
    (git_repo / "f.txt").write_bytes(b"v1\n")
    code.write_file("f.txt", e1, e2)
    assert (git_repo / "f.txt").read_bytes() == b"v2\n"
    code.write_file("f.txt", e2, None)
    assert not (git_repo / "f.txt").exists()


def test_code_apply_docs_only_and_rollback(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old = code.head()
    new = _commit_file(git_repo, "docs/guide.md", b"# Guide\n", "docs")
    _git(git_repo, "reset", "--hard", old)
    _git(git_repo, "update-ref", code.REF, new)

    calls: list[tuple] = []
    monkeypatch.setattr(code, "service", lambda *a: calls.append(("service", a)) or b"")
    monkeypatch.setattr(code, "worker", lambda check: calls.append(("worker", check)))
    monkeypatch.setattr(code, "restart", lambda: calls.append(("restart",)))

    _, updates = code.preflight(old, new, {})
    code.apply(old, new, updates, {}, time.time() + 60)
    assert code.head() == new
    assert calls == []
    assert not code.JOURNAL.exists()

    # Runtime change + failure in restart triggers full rollback
    old2 = code.head()
    new2 = _commit_file(git_repo, "backend/x.py", b"x = 2\n", "runtime")
    _git(git_repo, "reset", "--hard", old2)
    _git(git_repo, "update-ref", code.REF, new2)
    _, updates2 = code.preflight(old2, new2, {})

    def boom_restart() -> None:
        calls.append(("restart_attempt",))
        if len([c for c in calls if c == ("restart_attempt",)]) == 1:
            raise RuntimeError("service_unhealthy")

    monkeypatch.setattr(code, "restart", boom_restart)
    with pytest.raises(RuntimeError, match="service_unhealthy"):
        code.apply(old2, new2, updates2, {}, time.time() + 60)

    assert code.head() == old2
    assert not (git_repo / "backend/x.py").exists()
    assert not code.JOURNAL.exists()
    assert ("service", ("stop",)) in calls


def test_code_receive_gates_and_errors(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old = code.head()
    new = _commit_file(git_repo, "docs/a.md", b"hi\n", "docs")
    _git(git_repo, "reset", "--hard", old)

    def run_receive(msg: dict, monkeypatch_obj: pytest.MonkeyPatch) -> dict:
        buf = io.BytesIO(json.dumps(msg).encode() + b"\n")
        monkeypatch_obj.setattr(sys, "stdin", SimpleNamespace(buffer=buf))
        return code.receive()

    # 0. Plan mode with unreceived ref -> would_receive
    res = run_receive({"source": new, "mode": "plan", "bytes": 0}, monkeypatch)
    assert res["status"] == "would_receive"

    # 1. JOURNAL exists -> recovery_required
    _git(git_repo, "update-ref", code.REF, new)
    code.JOURNAL.write_text("{}")
    res = run_receive({"source": new, "mode": "plan", "bytes": 0}, monkeypatch)
    assert res["status"] == "recovery_required"
    code.JOURNAL.unlink()

    # 2. No baseline -> baseline_required
    res = run_receive({"source": new, "mode": "plan", "bytes": 0}, monkeypatch)
    assert res["status"] == "baseline_required"

    # 3. Bootstrap on old == source creates baseline in run mode
    _git(git_repo, "update-ref", "-d", code.REF)
    res = run_receive({"source": old, "mode": "run", "bytes": 0, "dirty": {}}, monkeypatch)
    assert res["status"] == "current"
    assert code.BASE.exists()

    _git(git_repo, "update-ref", code.REF, new)

    # 4. Plan mode -> awaiting_window
    res = run_receive({"source": new, "mode": "plan", "bytes": 0}, monkeypatch)
    assert res["status"] == "awaiting_window"

    # 5. Expired window -> awaiting_window
    code.save(code.WINDOW, {"source": new, "target": old, "expires": time.time() - 10})
    res = run_receive({"source": new, "mode": "run", "bytes": 0}, monkeypatch)
    assert res["status"] == "awaiting_window"

    # 6. Valid window -> applied (docs-only, no service calls)
    code.save(code.WINDOW, {"source": new, "target": old, "expires": time.time() + 60})
    res = run_receive({"source": new, "mode": "run", "bytes": 0}, monkeypatch)
    assert res["status"] == "applied"
    assert res["target"] == new

    # 7. Branch conflict when old == source and idle_git fails
    monkeypatch.setattr(code, "idle_git", lambda: (_ for _ in ()).throw(RuntimeError("not_main")))
    res = run_receive({"source": new, "mode": "run", "bytes": 0}, monkeypatch)
    assert res["status"] == "branch_conflict"
    assert res["pending"] is True


def test_code_send_ssh_routes_and_errors(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = code.head()
    hello_ok = {
        "machine": code.MACHINE,
        "repo": str(code.REMOTE),
        "received": src,
        "target": src,
        "bootstrap": False,
    }

    class FakeProc:
        def __init__(self, line: bytes, out: bytes, rc: int = 0) -> None:
            self.stdout = io.BytesIO(line)
            self._out = out
            self.returncode = rc

        def __enter__(self) -> FakeProc:
            return self

        def __exit__(self, *args) -> None:
            return None

        def communicate(self, data_in: bytes, timeout: int = 900) -> tuple[bytes, bytes]:
            return self._out, b""

    real_popen = subprocess.Popen

    def make_popen(queue: list[FakeProc]):
        def fake_popen(cmd_args, *a, **kw):
            if cmd_args and cmd_args[0] == "ssh":
                return queue.pop(0)
            return real_popen(cmd_args, *a, **kw)

        return fake_popen

    # Route 1 empty, Route 2 succeeds
    procs = [
        FakeProc(b"", b""),
        FakeProc(json.dumps(hello_ok).encode() + b"\n", json.dumps({"status": "current"}).encode()),
    ]
    monkeypatch.setattr(subprocess, "Popen", make_popen(procs))
    assert code.send("run")["status"] == "current"
    assert (code.STATE / "status.json").exists()

    # Wrong target
    bad_hello = dict(hello_ok, machine="bad")
    monkeypatch.setattr(
        subprocess,
        "Popen",
        make_popen([FakeProc(json.dumps(bad_hello).encode() + b"\n", b"{}")]),
    )
    with pytest.raises(RuntimeError, match="wrong_target"):
        code.send("plan")

    # All routes unavailable
    monkeypatch.setattr(
        subprocess,
        "Popen",
        make_popen([FakeProc(b"", b""), FakeProc(b"", b"")]),
    )
    with pytest.raises(RuntimeError, match="wsl_unavailable"):
        code.send("plan")


# ---------------------------------------------------------------------------
# data.py tests
# ---------------------------------------------------------------------------


def test_data_asset_integrity_and_install(tmp_path: Path) -> None:
    root = tmp_path / "storage"
    (root / "uploads").mkdir(parents=True)
    payload = b"pdf-bytes"
    digest = data.sha(payload)

    # install & read_asset
    data.install(root, "uploads/a.pdf", payload, digest)
    assert data.read_asset(root, "uploads/a.pdf", digest) == payload

    # FileExistsError re-verifies existing file
    data.install(root, "uploads/a.pdf", payload, digest)

    # Bad checksum & unsafe key
    with pytest.raises(RuntimeError, match="bad file"):
        data.install(root, "uploads/a.pdf", b"wrong", digest)
    with pytest.raises(RuntimeError, match="unsafe file key"):
        data.read_asset(root, "../etc/passwd", digest)
    with pytest.raises(RuntimeError, match="file checksum"):
        data.read_asset(root, "uploads/a.pdf", "0" * 64)

    # Symlink attachment rejected
    (root / "uploads/sym.pdf").symlink_to(root / "uploads/a.pdf")
    with pytest.raises(RuntimeError, match="missing or unsafe attachment"):
        data.read_asset(root, "uploads/sym.pdf", digest)


def test_data_missing_assets_and_send_files(tmp_path: Path) -> None:
    root = tmp_path / "storage"
    (root / "uploads").mkdir(parents=True)
    c1 = b"file-one"
    h1 = data.sha(c1)
    c2 = b"file-two"
    h2 = data.sha(c2)
    c3 = b"file-three"
    h3 = data.sha(c3)
    (root / "uploads/existing.bin").write_bytes(c1)

    class FakeCur:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

        def execute(self, sql, args=None):
            self.last = (sql, args)

        def fetchall(self):
            return [("uploads/alias_src.bin", h2)]

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

        def cursor(self):
            return FakeCur()

    wanted, aliases = data.missing_assets(
        FakeConn(),
        root,
        {
            "uploads/existing.bin": h1,
            "uploads/alias_dst.bin": h2,
            "uploads/new1.bin": h3,
            "uploads/new2.bin": h3,
        },
    )
    assert wanted == {"uploads/new1.bin": h3}
    assert aliases == {"uploads/alias_dst.bin": "uploads/alias_src.bin", "uploads/new2.bin": "uploads/new1.bin"}

    with pytest.raises(RuntimeError, match="unsafe file"):
        data.missing_assets(FakeConn(), root, {"uploads/x.bin": "not-a-sha"})

    # send_files chunking (>5 MiB)
    big = b"x" * (3 * 1024 * 1024)
    hb = data.sha(big)
    (root / "uploads/big1.bin").write_bytes(big)
    (root / "uploads/big2.bin").write_bytes(big)
    buf = io.BytesIO()
    data.send_files(root, buf, {"uploads/big1.bin": hb, "uploads/big2.bin": hb})
    buf.seek(0)
    pkt1 = data.receive(buf)
    pkt2 = data.receive(buf)
    assert len(pkt1) == 1 and len(pkt2) == 1
    assert base64.b64decode(pkt1["uploads/big1.bin"]) == big


def test_data_plan_conflicts_and_graph_isolation() -> None:
    def h(v: dict) -> str:
        return data.sha(data.canonical(v))

    p1 = "00000000-0000-0000-0000-000000000001"
    p2 = "00000000-0000-0000-0000-000000000002"
    p3 = "00000000-0000-0000-0000-000000000003"
    p4 = "00000000-0000-0000-0000-000000000004"
    p5 = "00000000-0000-0000-0000-000000000005"

    local = {
        "papers": {
            p1: {"papers": "v2"},
            p2: {"papers": "v2"},
            p3: {"papers": "v1"},
            p4: {"papers": "v1"},
        },
        "final": [p1, p2, p3, p4],
        "blocked": [p4],
        "links": [[p1, p3], [p2, p4]],
    }
    remote = {
        "papers": {
            p1: {"papers": "v1"},
            p2: {"papers": "v1"},
            p3: {"papers": "old_changed"},
            p5: {"papers": "remote_only"},
        },
        "final": [p1, p2, p3, p5],
        "blocked": [],
        "links": [],
    }
    state = {
        "initialized": True,
        "baseline": {p1: h({"papers": "v1"}), p2: h({"papers": "v1"}), p3: h({"papers": "v1"})},
        "unresolved": [],
    }
    groups, conflicts, blocked = data.plan(local, remote, state, adopt=False)
    # p3 has target_changed -> p1 linked to p3 gets related_conflict
    # p4 is blocked -> p2 linked to p4 gets deferred/blocked
    assert groups == []
    assert conflicts[p5] == "target_only_or_deleted"
    assert conflicts[p3] == "target_changed"
    assert conflicts[p1] == "related_conflict"
    assert set(blocked) == {p2, p4}

    # Unlinked clean update emits a group
    local["links"] = []
    remote["papers"][p3] = {"papers": "v1"}
    groups2, conflicts2, _ = data.plan(local, remote, state, adopt=False)
    assert ([p1], [p1]) in groups2
    assert ([p2], [p2]) in groups2
    assert conflicts2 == {p5: "target_only_or_deleted"}


def test_data_commit_gates_and_exceptions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(data, "BASE", tmp_path)
    p1 = "00000000-0000-0000-0000-000000000001"
    spec = {t: (["id"], ["id"]) for t in data.SCOPES}
    req = {
        "changes": {"papers": [p1]},
        "old": {p1: {"papers": "h0"}},
        "new": {p1: {"papers": "h1"}},
        "assets": {},
        "edges": [],
        "receipt": "rcpt1",
    }

    # Validation before DB lock
    with pytest.raises(RuntimeError, match="unexpected table"):
        data.commit(None, spec, req, {})
    with pytest.raises(RuntimeError, match="outside group"):
        data.commit(None, spec, dict(req, changes={"papers": ["other"]}), {"papers": ""})

    class FakeCur:
        def __init__(self, handler):
            self.handler = handler
            self.rows = []

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

        def execute(self, sql, args=None):
            self.rows = self.handler(sql, args)

        def fetchall(self):
            return self.rows

        def copy_expert(self, sql, buf):
            if "TO STDOUT" in sql:
                buf.write(b"row\n")

    class FakeConn:
        def __init__(self, handler):
            self.handler = handler

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

        def cursor(self):
            return FakeCur(self.handler)

    def make_handler(**overrides):
        fp_calls = 0

        def handle(sql, args):
            nonlocal fp_calls
            if "SELECT version_num FROM alembic_version" in sql:
                return overrides.get("alembic", [(data.REV,)])
            if "FROM pg_class t" in sql:
                return [(t, ["id"], ["id"]) for t in data.SCOPES]
            if "FROM embedding_rebuild_jobs" in sql:
                return overrides.get("embedding_rebuild", [])
            if "FROM model_hub_outbox" in sql:
                return overrides.get("outbox", [])
            if "SELECT p.id::text FROM papers p LEFT JOIN import_jobs" in sql:
                return overrides.get("ineligible", [])
            if "SELECT id::text FROM papers WHERE current_result_job_id IS NOT NULL" in sql:
                return [(p1,)]
            if "FROM import_jobs WHERE paper_id=" in sql:
                return overrides.get("active_import", [])
            if "FROM paper_questions pq" in sql:
                return overrides.get("edges", [])
            if "encode(sha256(" in sql:
                fp_calls += 1
                if "FROM papers b" not in sql:
                    return []
                if fp_calls <= len(data.SCOPES):
                    return overrides.get("before_fp", [(p1, "h0")])
                return overrides.get("after_fp", [(p1, "h1")])
            if "SELECT 1 FROM papers p JOIN questions q" in sql:
                return overrides.get("missing_vec", [])
            return []

        return handle

    payload = {"papers": base64.b64encode(b"1\n").decode()}

    with pytest.raises(RuntimeError, match="embedding rebuild active"):
        data.commit(FakeConn(make_handler(embedding_rebuild=[(1,)])), spec, req, payload)
    with pytest.raises(RuntimeError, match="outbox active"):
        data.commit(FakeConn(make_handler(outbox=[(1,)])), spec, req, payload)
    with pytest.raises(RuntimeError, match="active import"):
        data.commit(FakeConn(make_handler(active_import=[(1,)])), spec, req, payload)
    with pytest.raises(RuntimeError, match="target changed"):
        data.commit(FakeConn(make_handler(before_fp=[(p1, "wrong")])), spec, req, payload)
    with pytest.raises(RuntimeError, match="incomplete vector"):
        data.commit(FakeConn(make_handler(missing_vec=[(1,)])), spec, req, payload)

    # Happy path
    executed: list[str] = []
    base_h = make_handler()

    def tracking_handler(sql, args):
        executed.append(sql)
        return base_h(sql, args)

    data.commit(FakeConn(tracking_handler), spec, req, payload)
    assert any("INSERT INTO mathagent_replica.receipts" in s for s in executed)


def test_data_receiver_and_main_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    # receiver route fallback & errors
    class BadProc:
        def __init__(self, payload: bytes, rc: int = 0) -> None:
            self.stdout = io.BytesIO(payload)
            self.stdin = io.BytesIO()
            self.returncode = rc

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

        def poll(self):
            return self.returncode

        def terminate(self):
            pass

        def wait(self, timeout=45):
            return self.returncode

    monkeypatch.setattr(data, "TARGET", "wsl")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: BadProc(b""))
    with pytest.raises(RuntimeError, match="no available route"):
        with data.receiver("plan"):
            pass

    bad_hs = base64.b64encode(zlib_compress(b'"wrong"')) + b"\n"
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: BadProc(bad_hs))
    with pytest.raises(RuntimeError, match="invalid handshake"):
        with data.receiver("plan"):
            pass

    # main argument validation
    monkeypatch.setattr(data, "TARGET", "invalid")
    monkeypatch.setattr(sys, "argv", ["data.py", "plan"])
    with pytest.raises(RuntimeError, match="unrecognized target"):
        data.main()

    monkeypatch.setattr(data, "TARGET", "wsl")
    monkeypatch.setattr(sys, "argv", ["data.py", "bogus"])
    with pytest.raises(RuntimeError, match="use plan, run or audit"):
        data.main()


def zlib_compress(raw: bytes) -> bytes:
    import zlib

    return zlib.compress(raw, 2)


# ---------------------------------------------------------------------------
# data.py new Phoenix / rotation / ownership boundary tests
# ---------------------------------------------------------------------------


def test_data_oracle_ownership_and_alias_conflicts(monkeypatch: pytest.MonkeyPatch) -> None:
    def h(v: dict) -> str:
        return data.sha(data.canonical(v))

    p_owned = "00000000-0000-0000-0000-000000000011"
    p_foreign = "00000000-0000-0000-0000-000000000012"
    p_new = "00000000-0000-0000-0000-000000000013"
    p_alias_a = "00000000-0000-0000-0000-000000000014"
    p_alias_b = "00000000-0000-0000-0000-000000000015"

    monkeypatch.setattr(data, "TARGET", "oracle")
    local = {
        "papers": {
            p_owned: {"papers": "v2"},
            p_foreign: {"papers": "wsl_v2"},
            p_new: {"papers": "v1"},
            p_alias_a: {"papers": "v1"},
        },
        "final": [p_owned, p_foreign, p_new, p_alias_a],
        "blocked": [],
        "links": [],
        "identities": {"id_key": p_alias_a},
    }
    remote = {
        "papers": {
            p_owned: {"papers": "v1"},
            p_foreign: {"papers": "phoenix_existing"},
        },
        "final": [p_owned, p_foreign],
        "blocked": [],
        "links": [],
        "identities": {"id_key": p_alias_b},
    }
    state = {
        "initialized": True,
        "baseline": {p_owned: h({"papers": "v1"})},
        "owned": [p_owned],
        "unresolved": [],
    }
    groups, conflicts, blocked = data.plan(local, remote, state, adopt=False)
    assert ([p_owned], [p_owned]) in groups
    assert ([p_new], [p_new]) in groups
    assert p_foreign in blocked
    assert p_alias_a in blocked and p_alias_b in blocked
    assert conflicts == {}


def test_data_next_batch_cap_and_independence() -> None:
    g1 = (["01", "02"], ["01", "02"])
    g2 = (["03", "04"], ["03", "04"])
    g3 = (["05", "06"], ["05", "06"])
    g4 = (["07"], ["07"])
    oversized = (["08", "09", "10", "11", "12", "13"], ["08", "09", "10", "11", "12", "13"])

    groups = [g1, g2, g3, g4, oversized]
    batch, deferred = data.next_batch(
        groups, 5, 5, lambda group, affected: True, lambda group, affected, pids: True
    )
    assert batch == [g1, g2, g4]
    assert deferred == [g3, oversized]

    batch, deferred = data.next_batch(
        groups,
        5,
        5,
        lambda group, affected: group != g2[0],
        lambda group, affected, pids: True,
    )
    assert batch == [g1, g3, g4]

    batch, deferred = data.next_batch(
        [g1, g2],
        5,
        5,
        lambda group, affected: True,
        lambda group, affected, pids: not (set(affected) & pids),
    )
    assert batch == [g1, g2]


def test_data_plan_orders_owners_before_referencers_and_groups_cycles() -> None:
    previous = data.TARGET
    data.TARGET = "oracle"
    try:
        owner = "00000000-0000-0000-0000-000000000101"
        ref1 = "00000000-0000-0000-0000-000000000102"
        ref2 = "00000000-0000-0000-0000-000000000103"
        cycle_a = "00000000-0000-0000-0000-000000000104"
        cycle_b = "00000000-0000-0000-0000-000000000105"
        papers = {
            pid: {"papers": "v1"}
            for pid in (owner, ref1, ref2, cycle_a, cycle_b)
        }
        local = {
            "papers": papers,
            "final": sorted(papers),
            "blocked": [],
            "links": [
                [ref1, owner],
                [ref2, owner],
                [cycle_a, cycle_b],
                [cycle_b, cycle_a],
            ],
        }
        remote = {"papers": {}, "final": [], "blocked": [], "links": []}
        state = {"initialized": True, "baseline": {}, "unresolved": []}
        groups, conflicts, blocked = data.plan(local, remote, state, adopt=False)
        assert conflicts == {} and blocked == []
        order = [group for group, _ in groups]
        assert order.index([owner]) < order.index([ref1])
        assert order.index([owner]) < order.index([ref2])
        cycle = next(group for group in order if set(group) == {cycle_a, cycle_b})
        assert len(cycle) == 2
        affected = next(aff for group, aff in groups if ref1 in group)
        assert owner in affected
    finally:
        data.TARGET = previous


def test_data_absorb_keeps_pending_dependents_out() -> None:
    owner = "00000000-0000-0000-0000-000000000201"
    ref = "00000000-0000-0000-0000-000000000202"
    other = "00000000-0000-0000-0000-000000000203"
    future = "00000000-0000-0000-0000-000000000204"
    local = {
        "papers": {owner: {"p": "1"}, ref: {"p": "1"}},
        "links": [[ref, owner], [ref, other], [future, ref]],
    }
    remote = {
        "papers": {owner: {"p": "1"}, other: {"p": "1"}},
        "links": [[other, owner]],
    }
    data.absorb(remote, local, {owner: {"p": "1"}, ref: {"p": "1"}}, [ref])
    assert remote["papers"][ref] == {"p": "1"}
    assert [ref, owner] in remote["links"]
    assert [future, ref] not in remote["links"]


# ---------------------------------------------------------------------------
# standby.py tests (Phoenix compose deployment)
# ---------------------------------------------------------------------------


def test_standby_phoenix_deploy_gates(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    real_check_output = subprocess.check_output
    real_run = subprocess.run
    base = code.head()
    live_file = tmp_path / "release" / "live.json"
    live_file.parent.mkdir(parents=True)
    live_file.write_text(json.dumps({"base": base, "live": base}))
    monkeypatch.setattr(standby, "STATE", live_file)

    # 1. Unhealthy / changed Phoenix raises
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: b"bad status\n")
    monkeypatch.setattr(sys, "argv", ["standby.py", "plan"])
    with pytest.raises(RuntimeError, match="Phoenix changed or unhealthy"):
        standby.main()

    # 2. No deployable path changed -> current
    _commit_file(git_repo, "docs/only.md", b"doc\n", "docs only")
    health_reply = standby.check(base).encode() + b"\n"

    def fake_check_output(cmd, *a, **kw):
        if cmd[:1] == ["ssh"]:
            return health_reply
        return real_check_output(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "check_output", fake_check_output)
    standby.main()
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "current"

    # 3. Deployable file changed -> plan mode returns pending without ssh run
    (git_repo / ".dockerignore").write_text(".git\n")
    (git_repo / "frontend").mkdir(exist_ok=True)
    (git_repo / "frontend/x.txt").write_text("1\n")
    (git_repo / "scripts/zjw").mkdir(parents=True, exist_ok=True)
    (git_repo / "scripts/zjw/x.sh").write_text("#!/bin/sh\n")
    _git(git_repo, "add", ".dockerignore", "frontend/x.txt", "scripts/zjw/x.sh")
    head = _commit_file(git_repo, "backend/app.py", b"print(1)\n", "backend change")
    ssh_runs: list[tuple] = []
    real_run = subprocess.run

    def fake_run(cmd, *a, **kw):
        if cmd[:1] == ["ssh"]:
            ssh_runs.append((cmd, kw.get("input")))
            return SimpleNamespace(returncode=0)
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["standby.py", "plan"])
    standby.main()
    out = json.loads(capsys.readouterr().out)
    assert out == {"status": "pending", "live": base, "main": head}
    assert ssh_runs == []

    # 4. Run mode: unhealthy after deploy raises "release not healthy"
    monkeypatch.setattr(sys, "argv", ["standby.py", "run"])
    with pytest.raises(RuntimeError, match="release not healthy"):
        standby.main()
    assert len(ssh_runs) == 1 and ssh_runs[0][1]

    # 5. Run mode: healthy after deploy updates STATE
    replies = iter([standby.check(base).encode(), standby.check(head).encode()])
    monkeypatch.setattr(
        subprocess,
        "check_output",
        lambda cmd, *a, **kw: next(replies) if cmd[:1] == ["ssh"] else real_check_output(cmd, *a, **kw),
    )
    standby.main()
    assert json.loads(live_file.read_text()) == {"base": head, "live": head}

    # 6. Pending snapshot files guard when base != live and live..head touches file outside base..head
    live_file.write_text(json.dumps({"base": base, "live": head}))
    _git(git_repo, "reset", "--hard", base)
    _commit_file(git_repo, "backend/other.py", b"x=1\n", "other")
    # Make head an ancestor-like or use diff: base..head has backend/other.py,
    # base..live has backend/app.py, live..head has backend/app.py (removed) -> not in base..head!
    new_head = code.head()
    monkeypatch.setattr(
        subprocess,
        "check_output",
        lambda cmd, *a, **kw: standby.check(head).encode() if cmd[:1] == ["ssh"] else real_check_output(cmd, *a, **kw),
    )
    monkeypatch.setattr(sys, "argv", ["standby.py", "plan"])
    with pytest.raises(RuntimeError, match="pending snapshot files"):
        standby.main()
    assert new_head != head


# ---------------------------------------------------------------------------
# sync.py tests (code-only scheduler: wsl-code, oracle-code)
# ---------------------------------------------------------------------------


@pytest.fixture
def sync_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    base = tmp_path / "sync_state"
    base.mkdir()
    monkeypatch.setattr(sync, "BASE", base)
    monkeypatch.setattr(sync, "ROOT", tmp_path)
    return base


def test_sync_lock_and_pause_gates(sync_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: ran.append(cmd) or SimpleNamespace(returncode=0))

    # Lock contention skips
    with (sync_env / "wsl.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sync.tick("wsl-code", force=True)
    assert ran == []

    # Paused skips run/tick, allows plan
    (sync_env / "paused").touch()
    sync.tick("wsl-code", force=True)
    assert ran == []
    sync.tick("wsl-code", plan=True)
    assert len(ran) == 1 and ran[0][-1] == "plan"


def test_sync_commit_debounce_and_jobs_scope(sync_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert sync.JOBS == ("wsl-code", "oracle-code")
    ran: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: ran.append(cmd) or SimpleNamespace(returncode=0))

    # Commit debounce: < 60s does not trigger, >= 60s triggers
    (sync_env / "wsl-code.json").write_text(json.dumps({"start": 100.0, "next": 9999999999.0}))
    commit_flag = sync_env / "commit"
    commit_flag.touch()
    os.utime(commit_flag, (150.0, 150.0))

    monkeypatch.setattr(time, "time", lambda: 180.0)
    sync.tick("wsl-code")
    assert ran == []

    monkeypatch.setattr(time, "time", lambda: 220.0)
    sync.tick("wsl-code")
    assert len(ran) == 1

    # Non-code jobs rejected by CLI
    monkeypatch.setattr(sys, "argv", ["sync.py", "run", "oracle-data"])
    with pytest.raises(SystemExit):
        sync.main()


def test_sync_backoff_and_osascript_on_third_error(sync_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    rc = 1

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if cmd[0] == "osascript":
            return SimpleNamespace(returncode=0)
        return SimpleNamespace(returncode=rc)

    monkeypatch.setattr(subprocess, "run", fake_run)

    # oracle-code routes to standby.py
    sync.tick("oracle-code", force=True)
    assert calls[-1][-2].endswith("standby.py")

    # Consecutive failures: osascript fires only at errors == 3
    sync.tick("oracle-code", force=True)  # errors=2
    assert not any(c[0] == "osascript" for c in calls)
    sync.tick("oracle-code", force=True)  # errors=3
    assert sum(1 for c in calls if c[0] == "osascript") == 1
    sync.tick("oracle-code", force=True)  # errors=4
    assert sum(1 for c in calls if c[0] == "osascript") == 1
    state = json.loads((sync_env / "oracle-code.json").read_text())
    assert state["errors"] == 4

    # Success resets errors to 0
    rc = 0
    sync.tick("oracle-code", force=True)
    state2 = json.loads((sync_env / "oracle-code.json").read_text())
    assert state2["errors"] == 0


def test_sync_log_rotation_and_main_actions(sync_env: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    log = sync_env / "wsl-code.log"
    log.write_bytes(b"a" * (8 * 1024**2 + 1))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    sync.tick("wsl-code", force=True)
    assert (sync_env / "wsl-code.log.old").exists()

    monkeypatch.setattr(sys, "argv", ["sync.py", "pause"])
    sync.main()
    assert (sync_env / "paused").exists()

    monkeypatch.setattr(sys, "argv", ["sync.py", "status"])
    sync.main()
    assert "paused" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["sync.py", "resume"])
    sync.main()
    assert not (sync_env / "paused").exists()


# ---------------------------------------------------------------------------
# Real PostgreSQL SQL verification (disposable --network none container)
# ---------------------------------------------------------------------------

_MINIMAL_DDL = """
CREATE TABLE alembic_version (version_num varchar(32) NOT NULL);
CREATE TABLE import_batches (id uuid PRIMARY KEY, created_by uuid);
CREATE TABLE files (id uuid PRIMARY KEY, storage_key text, sha256 text);
CREATE TABLE papers (id uuid PRIMARY KEY, current_result_job_id uuid, created_by_job_id uuid, standard_file_id uuid);
CREATE TABLE import_jobs (
    id uuid PRIMARY KEY, paper_id uuid, job_type text, status text, error_code text,
    cancel_requested boolean DEFAULT false, batch_id uuid, celery_task_id varchar,
    parent_job_id uuid, detached_batch_creator_id uuid, stage_outputs jsonb
);
CREATE TABLE processing_artifacts (id uuid PRIMARY KEY, import_job_id uuid, file_id uuid);
CREATE SEQUENCE IF NOT EXISTS questions_question_number_seq;
CREATE TABLE questions (
    id uuid PRIMARY KEY, created_by_job_id uuid, question_number integer, quality_status text,
    merged_into_id uuid, current_knowledge_assessment_id uuid, current_difficulty_assessment_id uuid
);
CREATE TABLE question_candidates (id uuid PRIMARY KEY, import_job_id uuid, status text, embedding_status text, split_evidence jsonb);
CREATE TABLE question_metadata_runs (id uuid PRIMARY KEY, question_id uuid, status text, lease_owner text, lease_expires_at timestamptz);
CREATE TABLE question_metadata_assessments (id uuid PRIMARY KEY, question_id uuid);
CREATE TABLE question_metadata_decisions (id uuid PRIMARY KEY, question_id uuid);
CREATE TABLE question_processing_runs (id uuid PRIMARY KEY, question_id uuid, status text, lease_expires_at timestamptz);
CREATE TABLE question_processing_results (id uuid PRIMARY KEY, question_id uuid);
CREATE TABLE question_textbook_revisions (id uuid PRIMARY KEY, question_id uuid, textbook_key text, is_current boolean NOT NULL);
CREATE UNIQUE INDEX uq_question_textbook_current ON question_textbook_revisions (question_id, textbook_key) WHERE is_current;
CREATE TABLE question_textbook_links (id uuid PRIMARY KEY, revision_id uuid);
CREATE TABLE question_embeddings (id uuid PRIMARY KEY, question_id uuid, candidate_id uuid, embedding_version text);
CREATE TABLE question_figure_references (id uuid PRIMARY KEY, question_id uuid);
CREATE TABLE question_solution_sources (id uuid PRIMARY KEY, candidate_id uuid);
CREATE TABLE paper_questions (id uuid PRIMARY KEY, paper_id uuid, question_id uuid);
CREATE TABLE audit_events (id uuid PRIMARY KEY, import_job_id uuid, candidate_id uuid, question_id uuid, action text);
"""


class _PsqlCursor:
    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self.proc = proc
        self._rows: list[tuple] = []

    def __enter__(self) -> _PsqlCursor:
        return self

    def __exit__(self, *a) -> None:
        return None

    @staticmethod
    def _fmt_arg(val) -> str:
        if val is None:
            return "NULL"
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, int):
            return str(val)
        if isinstance(val, list):
            items = ",".join("'" + str(x).replace("'", "''") + "'" for x in val)
            return f"ARRAY[{items}]::text[]"
        return "'" + str(val).replace("'", "''") + "'"

    def _read_until_marker(self, marker: bytes = b"__PG_DONE__") -> list[bytes]:
        lines: list[bytes] = []
        assert self.proc.stdout is not None
        while True:
            line = self.proc.stdout.readline()
            if not line:
                err = self.proc.stderr.read().decode(errors="replace") if self.proc.stderr else ""
                if "uq_question_textbook_current" in err or "duplicate key value" in err:
                    raise psycopg2.errors.UniqueViolation(err)
                raise RuntimeError(f"psql exited: {err}")
            if line.strip() == marker:
                return lines
            lines.append(line)

    def execute(self, sql: str, args=None) -> None:
        if args:
            parts = sql.split("%s")
            sql = "".join(p + self._fmt_arg(a) for p, a in zip(parts, args)) + parts[-1]
        stripped = sql.lstrip()
        assert self.proc.stdin is not None
        if stripped.upper().startswith("SELECT"):
            wrapped = (
                "\\pset format csv\n"
                + sql.rstrip(";")
                + ";\n\\pset format unaligned\n\\echo __PG_DONE__\n"
            )
            self.proc.stdin.write(wrapped.encode())
            self.proc.stdin.flush()
            lines = self._read_until_marker()
            parsed = list(csv.reader(line.decode() for line in lines))
            rows: list[tuple] = []
            for row in parsed:
                conv = []
                for v in row:
                    if v.startswith("{") and v.endswith("}"):
                        conv.append([x for x in v[1:-1].split(",") if x])
                    elif v == "t":
                        conv.append(True)
                    elif v == "f":
                        conv.append(False)
                    else:
                        conv.append(v)
                rows.append(tuple(conv))
            self._rows = rows
        else:
            self.proc.stdin.write((sql.rstrip(";") + ";\n\\echo __PG_DONE__\n").encode())
            self.proc.stdin.flush()
            self._read_until_marker()
            self._rows = []

    def fetchall(self) -> list[tuple]:
        return self._rows

    def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None

    def copy_expert(self, sql: str, buf: io.BytesIO) -> None:
        assert self.proc.stdin is not None
        if "TO STDOUT" in sql:
            self.proc.stdin.write((sql.rstrip(";") + ";\n\\echo __PG_DONE__\n").encode())
            self.proc.stdin.flush()
            lines = self._read_until_marker()
            buf.write(b"".join(lines))
        else:
            raw = buf.getvalue()
            if raw and not raw.endswith(b"\n"):
                raw += b"\n"
            self.proc.stdin.write((sql.rstrip(";") + ";\n").encode() + raw + b"\\.\n\\echo __PG_DONE__\n")
            self.proc.stdin.flush()
            self._read_until_marker()


class _PsqlConn:
    def __init__(self, cid: str, db: str) -> None:
        self.cid = cid
        self.db = db
        self.proc = self._start()

    def _start(self) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            ["docker", "exec", "-i", self.cid, "psql", "-U", "postgres", "-d", self.db, "-X", "-q", "-t", "-A", "-v", "ON_ERROR_STOP=1"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def __enter__(self) -> _PsqlConn:
        if self.proc.poll() is not None:
            self.proc = self._start()
        self.cursor().execute("BEGIN")
        return self

    def __exit__(self, exc_type, *a) -> None:
        if self.proc.poll() is None:
            self.cursor().execute("ROLLBACK" if exc_type else "COMMIT")

    def cursor(self) -> _PsqlCursor:
        return _PsqlCursor(self.proc)

    def close(self) -> None:
        if self.proc.poll() is None:
            assert self.proc.stdin is not None
            self.proc.stdin.close()
            self.proc.wait(timeout=5)


def test_data_pg_textbook_current_switch_and_isolated_takeover() -> None:
    if not shutil.which("docker"):
        pytest.skip("docker not available")
    img = subprocess.run(
        ["docker", "image", "inspect", "pgvector/pgvector:pg16"],
        capture_output=True,
    )
    if img.returncode != 0:
        pytest.skip("pgvector/pgvector:pg16 image not present locally")

    cid = subprocess.check_output(
        [
            "docker", "run", "-d", "--rm", "--network", "none",
            "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
            "pgvector/pgvector:pg16",
        ],
        text=True,
    ).strip()

    try:
        ready = False
        for _ in range(60):
            logs = subprocess.run(["docker", "logs", cid], capture_output=True, text=True)
            # The image starts a temporary init server first; wait for the final one.
            if (logs.stdout + logs.stderr).count("database system is ready to accept connections") >= 2:
                r = subprocess.run(
                    ["docker", "exec", cid, "psql", "-U", "postgres", "-d", "postgres", "-c", "SELECT 1"],
                    capture_output=True,
                )
                if r.returncode == 0:
                    ready = True
                    break
            time.sleep(0.25)
        assert ready, "disposable postgres did not become ready"

        subprocess.run(
            ["docker", "exec", cid, "psql", "-U", "postgres", "-c", "CREATE DATABASE src_db"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["docker", "exec", cid, "psql", "-U", "postgres", "-c", "CREATE DATABASE tgt_db"],
            check=True,
            capture_output=True,
        )

        src_conn = _PsqlConn(cid, "src_db")
        tgt_conn = _PsqlConn(cid, "tgt_db")
        try:
            for conn in (src_conn, tgt_conn):
                with conn, conn.cursor() as c:
                    c.execute(_MINIMAL_DDL)
                    c.execute("INSERT INTO alembic_version VALUES (%s)", (data.REV,))

            p1 = str(uuid.uuid4())
            j1 = str(uuid.uuid4())
            q1 = str(uuid.uuid4())
            rev1 = str(uuid.uuid4())
            rev2 = str(uuid.uuid4())
            rev_other = str(uuid.uuid4())
            pq1 = str(uuid.uuid4())

            # 1) Textbook current switch: rev1 (true -> false) + rev2 (true)
            with src_conn, src_conn.cursor() as c:
                c.execute("INSERT INTO papers(id, current_result_job_id, created_by_job_id) VALUES (%s, %s, %s)", (p1, j1, j1))
                c.execute(
                    "INSERT INTO import_jobs(id, paper_id, job_type, status, stage_outputs) VALUES (%s, %s, 'initial_import', 'succeeded', %s)",
                    (j1, p1, json.dumps({"question_review": {"status": "finalized"}})),
                )
                c.execute("INSERT INTO questions(id, created_by_job_id, question_number, quality_status) VALUES (%s, %s, 1, 'active')", (q1, j1))
                c.execute("INSERT INTO question_textbook_revisions(id, question_id, textbook_key, is_current) VALUES (%s, %s, 'tb1', false)", (rev1, q1))
                c.execute("INSERT INTO question_textbook_revisions(id, question_id, textbook_key, is_current) VALUES (%s, %s, 'tb1', true)", (rev2, q1))

            with tgt_conn, tgt_conn.cursor() as c:
                c.execute("INSERT INTO papers(id, current_result_job_id, created_by_job_id) VALUES (%s, NULL, NULL)", (p1,))
                c.execute(
                    "INSERT INTO import_jobs(id, paper_id, job_type, status, error_code, cancel_requested, celery_task_id) VALUES (%s, %s, 'initial_import', 'cancelled', 'STANDBY_ISOLATED', true, NULL)",
                    (j1, p1),
                )
                c.execute("INSERT INTO questions(id, created_by_job_id, question_number, quality_status) VALUES (%s, %s, 1, 'active')", (q1, j1))
                c.execute("INSERT INTO question_textbook_revisions(id, question_id, textbook_key, is_current) VALUES (%s, %s, 'tb1', true)", (rev1, q1))

            with src_conn, src_conn.cursor() as sc:
                spec = data.schema(sc)
                payload, _ = data.export(
                    sc,
                    spec,
                    {"papers": [p1], "import_jobs": [p1], "question_textbook_revisions": [p1]},
                )

            # Happy path: isolated job takeover + textbook current switch
            with tgt_conn, tgt_conn.cursor() as tc:
                data.stage(tc, spec, payload)
                data.apply_rows(tc, spec, payload, {"papers": [p1], "import_jobs": [p1], "question_textbook_revisions": [p1]})
                tc.execute("SELECT current_result_job_id::text FROM papers WHERE id=%s", (p1,))
                assert tc.fetchone()[0] == j1
                tc.execute("SELECT status FROM import_jobs WHERE id=%s", (j1,))
                assert tc.fetchone()[0] == "succeeded"
                tc.execute("SELECT id::text, is_current FROM question_textbook_revisions WHERE question_id=%s ORDER BY is_current", (q1,))
                assert tc.fetchall() == [(rev1, False), (rev2, True)]

            # Negative 1: unrelated current revision on target cannot be silently retired
            with tgt_conn, tgt_conn.cursor() as tc:
                tc.execute("UPDATE question_textbook_revisions SET is_current=false WHERE id=%s", (rev2,))
                tc.execute("DELETE FROM question_textbook_revisions WHERE id=%s", (rev2,))
                tc.execute("INSERT INTO question_textbook_revisions(id, question_id, textbook_key, is_current) VALUES (%s, %s, 'tb2', true)", (rev_other, q1))
            with src_conn, src_conn.cursor() as sc:
                sc.execute("INSERT INTO question_textbook_revisions(id, question_id, textbook_key, is_current) VALUES (%s, %s, 'tb2', true)", (str(uuid.uuid4()), q1))
                tb_payload, _ = data.export(sc, spec, {"question_textbook_revisions": [p1]})
            with pytest.raises(psycopg2.errors.UniqueViolation):
                with tgt_conn, tgt_conn.cursor() as tc:
                    data.stage(tc, spec, tb_payload)
                    data.apply_rows(tc, spec, tb_payload, {"question_textbook_revisions": [p1]})

            # Negative 2: non-STANDBY_ISOLATED cancelled job cannot be taken over
            p2 = str(uuid.uuid4())
            j2 = str(uuid.uuid4())
            with src_conn, src_conn.cursor() as sc:
                sc.execute("INSERT INTO papers(id, current_result_job_id, created_by_job_id) VALUES (%s, %s, %s)", (p2, j2, j2))
                sc.execute(
                    "INSERT INTO import_jobs(id, paper_id, job_type, status, stage_outputs) VALUES (%s, %s, 'initial_import', 'succeeded', %s)",
                    (j2, p2, json.dumps({"question_review": {"status": "finalized"}})),
                )
                p2_payload, _ = data.export(sc, spec, {"papers": [p2], "import_jobs": [p2]})
            with tgt_conn, tgt_conn.cursor() as tc:
                tc.execute("INSERT INTO papers(id, current_result_job_id, created_by_job_id) VALUES (%s, NULL, NULL)", (p2,))
                tc.execute(
                    "INSERT INTO import_jobs(id, paper_id, job_type, status, error_code, cancel_requested, celery_task_id) VALUES (%s, %s, 'initial_import', 'cancelled', 'USER_CANCELLED', true, NULL)",
                    (j2, p2),
                )
            with pytest.raises(RuntimeError, match="owner conflict"):
                with tgt_conn, tgt_conn.cursor() as tc:
                    data.stage(tc, spec, p2_payload)
                    data.apply_rows(tc, spec, p2_payload, {"papers": [p2], "import_jobs": [p2]})

            # Negative 3: STANDBY_ISOLATED job with existing paper_questions cannot be taken over
            with tgt_conn, tgt_conn.cursor() as tc:
                tc.execute("UPDATE import_jobs SET error_code='STANDBY_ISOLATED' WHERE id=%s", (j2,))
                tc.execute("INSERT INTO paper_questions(id, paper_id, question_id) VALUES (%s, %s, %s)", (pq1, p2, q1))
            with pytest.raises(RuntimeError, match="owner conflict"):
                with tgt_conn, tgt_conn.cursor() as tc:
                    data.stage(tc, spec, p2_payload)
                    data.apply_rows(tc, spec, p2_payload, {"papers": [p2], "import_jobs": [p2]})

            # Oracle target: an unpublished succeeded copy of the same job is taken over,
            # but one that already has paper_questions is not.
            p3, j3, p4, j4 = (str(uuid.uuid4()) for _ in range(4))
            with src_conn, src_conn.cursor() as sc:
                for pid, jid in ((p3, j3), (p4, j4)):
                    sc.execute("INSERT INTO papers(id, current_result_job_id, created_by_job_id) VALUES (%s, %s, %s)", (pid, jid, jid))
                    sc.execute(
                        "INSERT INTO import_jobs(id, paper_id, job_type, status, stage_outputs) VALUES (%s, %s, 'initial_import', 'succeeded', %s)",
                        (jid, pid, json.dumps({"question_review": {"status": "finalized"}})),
                    )
                p3_payload, _ = data.export(sc, spec, {"papers": [p3], "import_jobs": [p3]})
                p4_payload, _ = data.export(sc, spec, {"papers": [p4], "import_jobs": [p4]})
            with tgt_conn, tgt_conn.cursor() as tc:
                for pid, jid in ((p3, j3), (p4, j4)):
                    tc.execute("INSERT INTO papers(id, current_result_job_id, created_by_job_id) VALUES (%s, NULL, NULL)", (pid,))
                    tc.execute(
                        "INSERT INTO import_jobs(id, paper_id, job_type, status, cancel_requested, celery_task_id) VALUES (%s, %s, 'initial_import', 'succeeded', false, NULL)",
                        (jid, pid),
                    )
                tc.execute("INSERT INTO paper_questions(id, paper_id, question_id) VALUES (%s, %s, %s)", (str(uuid.uuid4()), p4, q1))
            data.TARGET = "oracle"
            try:
                with tgt_conn, tgt_conn.cursor() as tc:
                    data.stage(tc, spec, p3_payload)
                    data.apply_rows(tc, spec, p3_payload, {"papers": [p3], "import_jobs": [p3]})
                    tc.execute("SELECT current_result_job_id::text FROM papers WHERE id=%s", (p3,))
                    assert tc.fetchone()[0] == j3
                    tc.execute("SELECT count(*) FROM papers WHERE id=%s AND current_result_job_id IS NULL", (p4,))
                    assert int(tc.fetchone()[0]) == 1
                with pytest.raises(RuntimeError, match="owner conflict"):
                    with tgt_conn, tgt_conn.cursor() as tc:
                        data.stage(tc, spec, p4_payload)
                        data.apply_rows(tc, spec, p4_payload, {"papers": [p4], "import_jobs": [p4]})
            finally:
                data.TARGET = "wsl"
        finally:
            src_conn.close()
            tgt_conn.close()
    finally:
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True)
