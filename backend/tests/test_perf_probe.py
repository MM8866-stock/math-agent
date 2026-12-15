"""诊断插件的离线契约，不注册插件，不连接数据库。"""

from types import SimpleNamespace

import pytest

from tests import perf_probe


def test_empty_metrics_are_zero():
    metrics = perf_probe.summarize([])
    assert metrics["count"] == metrics["total_s"] == 0
    assert metrics["median_s"] is metrics["min_s"] is metrics["max_s"] is None
    assert perf_probe.summarize([1, 5, 4, 3])["median_s"] == 3.5
    assert perf_probe.Probe().result(0)["comparable"] is False


def test_failed_run_is_not_a_speedup():
    probe = perf_probe.Probe()
    probe.instrumented = True
    probe.current = {"phases": {}}
    probe.nodes[1] = probe.current
    for phase in ("setup", "call", "teardown"):
        probe.pytest_runtest_logreport(SimpleNamespace(when=phase, outcome="passed", duration=0.1))
    assert probe.result(0)["comparable"] is True
    assert probe.result(1)["comparable"] is False
    probe.current["phases"]["call"]["outcome"] = "skipped"
    assert probe.result(0)["comparable"] is False


def test_nested_cleanup_is_not_double_counted(monkeypatch):
    probe = perf_probe.Probe()
    ticks = iter([0.0, 1.0, 4.0, 5.0])
    monkeypatch.setattr(perf_probe, "perf_counter", lambda: next(ticks))
    args = (None, None, "  truncate TABLE test", (), SimpleNamespace(), False)
    with probe.measure("cleanup"):
        probe.before_sql(*args)
        probe.after_sql(*args)
    metrics = probe.result(0)["metrics"]
    assert metrics["cleanup"]["total_s"] == 5.0
    assert metrics["truncate"]["total_s"] == 3.0
    assert metrics["cleanup"]["total_s"] >= metrics["truncate"]["total_s"]


async def test_timing_restores_helpers_after_failure():
    async def reset():
        raise ValueError("reset failed")

    module = SimpleNamespace(reset=reset)
    probe = perf_probe.Probe()
    with probe.stack:
        probe.wrap(module, "reset", "schema_reset")
        with pytest.raises(ValueError, match="reset failed"):
            await module.reset()
    assert module.reset is reset
    assert probe.result(1)["metrics"]["schema_reset"]["count"] == 1


def test_policy_insert_outside_cleanup_is_not_a_reseed():
    probe = perf_probe.Probe()
    args = (None, None, "INSERT INTO process_policies (id) VALUES (:id)", (), SimpleNamespace(), True)
    probe.before_sql(*args)
    probe.after_sql(*args)
    assert not probe.samples["seed_policies"]
    with probe.measure("cleanup"):
        probe.before_sql(*args)
        probe.after_sql(*args)
    assert len(probe.samples["seed_policies"]) == 1
    assert not probe.in_cleanup.get()
