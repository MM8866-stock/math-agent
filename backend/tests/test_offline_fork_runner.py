"""离线并发隔离 Fork 执行器契约测试（纯逻辑，不连接数据库）。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys

import pytest

from tests.offline_fork_runner import IsolatedForkServer, run_isolated_python


def test_fork_runner_isolates_env_cwd_cold_app_imports_and_concurrency(tmp_path: Path):
    d1 = tmp_path / "case_a"
    d2 = tmp_path / "case_b"
    d1.mkdir()
    d2.mkdir()

    def run_one(target_dir: Path, token: str):
        code = """
import json, os, sys
from pathlib import Path
assert 'app' not in sys.modules and 'app.config' not in sys.modules
sys.stderr.write('diag-err\\n')
print(json.dumps({
    'cwd': os.path.realpath(os.getcwd()),
    'token': os.environ.get('UNIT_TOKEN'),
    'host_leak': os.environ.get('PYTEST_CURRENT_TEST'),
    'argv': sys.argv[1:],
}))
"""
        return run_isolated_python(
            code,
            cwd=target_dir,
            env={"PATH": "/usr/bin:/bin", "UNIT_TOKEN": token},
            argv=[f"--tag={token}"],
            timeout=15.0,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_one, d1, "alpha")
        f2 = pool.submit(run_one, d2, "beta")
        r1, r2 = f1.result(), f2.result()

    assert r1.returncode == 0 and r2.returncode == 0
    assert r1.stderr.strip() == "diag-err"
    assert r2.stderr.strip() == "diag-err"
    p1 = json.loads(r1.stdout)
    p2 = json.loads(r2.stdout)
    assert p1["cwd"] == str(d1.resolve()) and p1["token"] == "alpha" and p1["host_leak"] is None
    assert p2["cwd"] == str(d2.resolve()) and p2["token"] == "beta" and p2["host_leak"] is None
    assert p1["argv"] == ["--tag=alpha"] and p2["argv"] == ["--tag=beta"]


def test_fork_runner_enforces_nonzero_exit_and_timeout(tmp_path: Path):
    server = IsolatedForkServer()
    try:
        err = server.run(
            "import sys; sys.stderr.write('boom\\n'); sys.exit(3)",
            cwd=tmp_path,
            env={"PATH": "/usr/bin:/bin"},
            timeout=10.0,
        )
        assert err.returncode == 3
        assert "boom" in err.stderr

        with pytest.raises(subprocess.TimeoutExpired):
            server.run(
                "import time; time.sleep(5)",
                cwd=tmp_path,
                env={"PATH": "/usr/bin:/bin"},
                timeout=0.15,
            )
    finally:
        server.close()
        assert sys.executable


def test_module_child_prefetcher_deduplicates_concurrent_calls_and_cleans_up():
    from tests.offline_fork_runner import ModuleChildPrefetcher

    prefetcher = ModuleChildPrefetcher(__file__)
    calls = []

    def build():
        calls.append(1)
        return {"items": [1, 2]}

    # Inactive window passes straight through without caching.
    first = prefetcher.run_cached(("k",), build)
    first["items"].append(99)
    second = prefetcher.run_cached(("k",), build)
    assert len(calls) == 2 and second == {"items": [1, 2]}

    # Active window deduplicates concurrent identical keys and returns deep copies.
    prefetcher._active = True
    try:
        calls.clear()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: prefetcher.run_cached(("same",), build), range(6)))
        assert len(calls) == 1
        results[0]["items"].append(42)
        assert results[1] == {"items": [1, 2]}
    finally:
        prefetcher._active = False
        prefetcher._results.clear()
