"""用真实 pytest 生命周期执行本地假清理器；不连接数据库。"""
from pathlib import Path
import subprocess
import sys


def _run(tmp_path, *paths, cleanup_error=False, fail_fast=False):
    events = tmp_path / "events"
    conftest = f"""
from pathlib import Path
import pytest
from tests import conftest
from tests.committed_support import committed_case, committed_module_baseline

def mark(event):
    with Path({str(events)!r}).open("a") as output:
        output.write(event + "\\n")

def clean(slot, *, exclusive):
    assert slot == 'test-slot' and exclusive
    mark("clean")
    if {cleanup_error!r} and Path({str(events)!r}).read_text().count('clean') == 2:
        raise RuntimeError('CONTROLLED_CLEANUP_FAILURE')

conftest._truncate_business_tables = clean

@pytest.fixture(scope='session')
def setup_database():
    return 'test-slot'

@pytest.fixture(autouse=True)
def binding(committed_case):
    mark("open")
    try:
        yield
    finally:
        mark("closed")

@pytest.fixture
def broken(binding):
    raise ValueError("CONTROLLED_SETUP_FAILURE")
"""
    body = """
from conftest import mark

def test_one():
    mark("one")

def test_two():
    mark("two")

def test_three():
    mark("three")

def test_failure():
    mark("failure")
    raise AssertionError("CONTROLLED_CALL_FAILURE")

def test_setup_failure(broken):
    mark("unexpected")
"""
    (tmp_path / "conftest.py").write_text(conftest)
    for name in ("a", "b"):
        (tmp_path / f"test_{name}.py").write_text(body)
    result = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "--rootdir", str(tmp_path), *(["-x"] if fail_fast else []), *[str(tmp_path / item) for item in paths]],
        cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True, timeout=45,
    )
    return result, events.read_text().splitlines()


FIRST = "test_a.py::test_one"
NEXT = "test_a.py::test_two"


def test_three_tests_need_four_resets(tmp_path):
    result, events = _run(tmp_path, FIRST, NEXT, "test_a.py::test_three")
    assert result.returncode == 0, result.stdout
    assert events == ["clean", "open", "one", "closed", "clean", "open", "two",
                      "closed", "clean", "open", "three", "closed", "clean"]


def test_cleanup_after_setup_error(tmp_path):
    result, events = _run(tmp_path, "test_a.py::test_setup_failure", NEXT)
    assert result.returncode == 1 and "CONTROLLED_SETUP_FAILURE" in result.stdout
    assert events == ["clean", "open", "closed", "clean", "open", "two", "closed", "clean"]


def test_cleanup_failure_stops_next_case(tmp_path):
    result, events = _run(tmp_path, FIRST, NEXT, cleanup_error=True)
    assert result.returncode != 0 and "CONTROLLED_CLEANUP_FAILURE" in result.stdout
    assert events == ["clean", "open", "one", "closed", "clean"]


def test_module_reentry_reseeds(tmp_path):
    result, events = _run(tmp_path, FIRST, "test_b.py::test_one", NEXT)
    assert result.returncode == 0, result.stdout
    assert events == (["clean", "open", "one", "closed", "clean"] * 2
                      + ["clean", "open", "two", "closed", "clean"])



def test_fail_fast_closes_sessions_before_cleanup(tmp_path):
    result, events = _run(tmp_path, "test_a.py::test_failure", NEXT, fail_fast=True)
    assert result.returncode == 1 and "CONTROLLED_CALL_FAILURE" in result.stdout
    assert events == ["clean", "open", "failure", "closed", "clean"]
