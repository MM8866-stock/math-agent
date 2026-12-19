"""T5 worker 所有权：embedding 阶段重复/迟到/失权执行的离线回归测试。

范围
----
真实执行链 ``run_import_job`` → ``_run_import_job_locked`` → ``_run_stage`` →
``run_embedding`` → ``_claim`` / ``_publish`` / ``_assert_attempt_current`` /
``_fail_if_current`` / ``_fail_claim`` / ``_mark_failed`` / ``renew_embedding_lease`` /
``_cancel_requested`` / ``lock_embedding_failure_job`` / ``cancel_embedding_if_requested``
在「同一任务的向量阶段被重复派发、旧尝试迟到返回、或旧尝试已被替代」时，是否只让位
而不改写替代尝试，同时让当前尝试的真实失败仍然可见。

本测试只依赖仓库自身：``BACKEND`` 由本文件位置推出（``backend/tests`` 的上一级），
探针 ``import_embedding_ownership_probe.py`` 与本文件同目录；每个用例在独立子进程
``sys.executable -I -B <探针> <scenario>``（cwd=backend）中执行，按正常包导入仓库的
``app`` 模块，不按路径装载候选、不替换核心函数。

运行方式（离线、无 conftest、无数据库、无网络、无子服务）::

    cd backend
    python -m pytest --noconftest -p no:cacheprovider -q \
        tests/test_import_embedding_ownership_offline.py

子进程安装 audit hook，禁止 socket / 子进程 / 文件写入；数据库用 RecordingSession
（真实 ORM 对象 + 显式提交快照），外部 embedding client 是确定性的假 client。
被替换的只有外部边界：模型 snapshot 读取、绑定解析、向量落库 repository、确定性
异步 client；``_RUNNERS["embedding"]`` 只包一层把 client_factory 传进去。

局限：没有 PostgreSQL 行锁、独立事务、真实 worker 进程或多进程时序；
「另一个 worker 已提交」的替代尝试由同一 RecordingSession 快照模拟。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
import json
import os
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
BACKEND = TESTS_DIR.parent
CHILD = TESTS_DIR / "import_embedding_ownership_probe.py"
TIMEOUT_SECONDS = 120

_ALL_SCENARIOS = (
    "terminal_job",
    "baseline",
    "duplicate_dispatch",
    "stale_publish_vs_replacement",
    "owner_only_publish",
    "owner_only_failure_importstage",
    "owner_only_failure_embedding",
    "owner_only_failure_repository",
    "owner_only_failure_unclassified",
    "owner_only_lease_renewal",
    "failure_commit_window_retry",
    "claim_binding_error",
    "persist_failure_commit_error_with_replacement",
    "persist_failure_lock_error_with_replacement",
    "persist_failure_commit_error_visible",
    "generic_importstage_error",
    "codes_compat",
    "model_error_control",
    "unclassified_error_control",
    "response_invalid_control",
    "cancel_during_flight",
    "successor_stage_advanced",
    "reopened_claim_control",
    "owner_only_lease_renewal_via_client",
    "lease_renewal_after_token_rotation",
    "cancel_during_flight_with_recovery_marker",
    "claim_failure_commit_error_with_replacement",
    "claim_failure_commit_error_visible",
    "claim_failure_flush_error_visible",
    "pending_lock_failure_with_replacement",
    "renew_guard_successor_stage",
    "renew_guard_job_failed",
    "renew_guard_owner_mismatch",
    "renew_guard_reopened",
    "cancel_with_invalid_recovery_hash",
    "cancel_with_invalid_recovery_candidates",
)
_ISOLATION_ORDER = (
    "successor_stage_advanced",
    "baseline",
    "duplicate_dispatch",
    "model_error_control",
    "claim_binding_error",
)
_BATCH_CACHE: dict[str, dict] | None = None
_PREFETCHED_BATCHES: dict[tuple[str, ...], dict[str, dict]] = {}
_PREFETCHED_FRESH: dict[str, dict] = {}


def _child_env() -> dict[str, str]:
    """最小白名单环境：不继承任何数据库/Redis/模型配置。"""
    return {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": os.environ.get("HOME", "/tmp"),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONHASHSEED": "0",
    }


def _validate_payload(name: str, payload: dict) -> dict:
    assert payload["ok"] is True, payload.get("error", "probe child reported failure")
    assert payload["scenario"] == name
    assert payload["guards"]["audit_hook"].startswith("socket/subprocess")
    assert payload["guards"]["module_loading"].startswith("normal package import")
    return payload


_PROBE_BOOTSTRAP = (
    "import pathlib, sys\n"
    "_probe = pathlib.Path(sys.argv[1]).resolve(strict=True)\n"
    "sys.argv = [str(_probe), *sys.argv[2:]]\n"
    "exec(compile(_probe.read_bytes(), str(_probe), 'exec'), "
    "{'__name__': '__main__', '__file__': str(_probe)})\n"
)


def _exec_probe(argv: list[str]):
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    from tests.offline_fork_runner import run_isolated_python

    return run_isolated_python(
        _PROBE_BOOTSTRAP,
        cwd=str(BACKEND),
        env=_child_env(),
        argv=[str(CHILD), *argv],
        timeout=TIMEOUT_SECONDS,
    )


def _execute_probe_batch(scenarios: tuple[str, ...]) -> dict[str, dict]:
    completed = _exec_probe(["--batch", *scenarios])
    assert completed.returncode == 0, (
        f"probe batch child failed (exit {completed.returncode})\n"
        f"stderr:\n{completed.stderr[-4000:]}"
    )
    wrapper = json.loads(completed.stdout)
    assert wrapper.get("batch") is True
    results = wrapper["results"]
    assert set(results) == set(scenarios)
    return {name: _validate_payload(name, results[name]) for name in scenarios}


def _run_probe_batch(scenarios: tuple[str, ...]) -> dict[str, dict]:
    prefetched = _PREFETCHED_BATCHES.pop(scenarios, None)
    if prefetched is not None:
        return prefetched
    return _execute_probe_batch(scenarios)


def _execute_probe_single(name: str) -> dict:
    completed = _exec_probe([name])
    assert completed.returncode == 0, (
        f"probe child failed (exit {completed.returncode})\n"
        f"stderr:\n{completed.stderr[-4000:]}"
    )
    return _validate_payload(name, json.loads(completed.stdout))


def run_payload(name: str, *, fresh: bool = False) -> dict:
    global _BATCH_CACHE
    if fresh or name not in _ALL_SCENARIOS:
        prefetched = _PREFETCHED_FRESH.pop(name, None) if fresh else None
        if prefetched is not None:
            return prefetched
        return _execute_probe_single(name)
    if _BATCH_CACHE is None:
        _BATCH_CACHE = _run_probe_batch(_ALL_SCENARIOS)
    return copy.deepcopy(_BATCH_CACHE[name])


if "pytest" in sys.modules:
    import pytest as _pytest

    @_pytest.fixture(scope="module", autouse=True)
    def _prefetch_embedding_ownership_probes(request):
        global _BATCH_CACHE
        this_file = Path(__file__).resolve()
        selected = {
            item.originalname
            for item in request.session.items
            if Path(item.path).resolve() == this_file
        }
        need_isolation = "test_probe_isolation_between_scenarios" in selected
        need_all = bool(selected - {"test_probe_isolation_between_scenarios"})
        if need_all and need_isolation and _BATCH_CACHE is None:
            with ThreadPoolExecutor(max_workers=3) as pool:
                fut_all = pool.submit(_execute_probe_batch, _ALL_SCENARIOS)
                fut_iso = pool.submit(_execute_probe_batch, _ISOLATION_ORDER)
                fut_fresh = pool.submit(_execute_probe_single, "terminal_job")
                _BATCH_CACHE = fut_all.result()
                _PREFETCHED_BATCHES[_ISOLATION_ORDER] = fut_iso.result()
                _PREFETCHED_FRESH["terminal_job"] = fut_fresh.result()
        try:
            yield
        finally:
            _BATCH_CACHE = None
            _PREFETCHED_BATCHES.clear()
            _PREFETCHED_FRESH.clear()


def run_scenario(name: str) -> dict:
    payload = run_payload(name)
    provenance = payload["provenance"]
    types = provenance["types"]
    for key in (
        "runner_is_run_embedding",
        "error_type_shared",
        "failure_type_shared",
        "pending_type_shared",
        "recovery_shared",
        "lock_helper_shared",
    ):
        assert types[key] is True, f"{key} 不是仓库模块的同一对象"
    assert Path(provenance["backend"]).resolve() == BACKEND
    for module in provenance["modules"].values():
        assert Path(module["file"]).resolve().is_relative_to(BACKEND)
    return payload["observed"]


# --------------------------------------------------------------------------- #
# 装载：探针确实导入仓库 backend 的 app 模块
# --------------------------------------------------------------------------- #


def test_probe_imports_repository_modules() -> None:
    payload = run_payload("terminal_job")
    provenance = payload["provenance"]
    assert Path(provenance["backend"]).resolve() == BACKEND
    for name, relative in (
        ("embed", "app/services/imports/stages/embed.py"),
        ("dispatcher", "app/tasks/import_pipeline/dispatcher.py"),
        ("prepare_pdf", "app/services/imports/stages/prepare_pdf.py"),
        ("ai_review_recovery", "app/services/imports/ai_review_recovery.py"),
    ):
        module = provenance["modules"][name]
        assert Path(module["file"]).resolve() == (BACKEND / relative).resolve()
    types = provenance["types"]
    assert types["failure_persisted_mro"][:3] == [
        "ImportStageFailurePersisted",
        "ImportStageError",
        "RuntimeError",
    ]
    assert types["superseded_mro"][:2] == ["ImportStageSuperseded", "ImportStageError"]


def test_probe_child_runs_without_database_or_network() -> None:
    observed = run_scenario("terminal_job")
    assert observed["commits"] >= 1
    assert observed["client_calls"] == []


# --------------------------------------------------------------------------- #
# 正向对照：真实成功路径必须真的被走到
# --------------------------------------------------------------------------- #


def test_baseline_claim_publish_succeeds() -> None:
    observed = run_scenario("baseline")
    assert observed["result"] is True
    assert observed["status"] == "running"
    assert observed["stage"] == "deduplicating"
    assert observed["progress"] == "0.6500"
    assert observed["error_code"] is None
    assert observed["embedding_state"]["status"] == "succeeded"
    assert observed["embedding_state"]["candidate_count"] == 1
    assert observed["audits"] == [
        "import.embedding_started",
        "import.embedding_succeeded",
    ]
    assert observed["client_calls"] == [1]
    assert observed["upserts"][0]["vector_count"] == 1
    assert observed["candidate_embedding_status"] == ["succeeded"]
    assert observed["fail_unexpected"] == []


# --------------------------------------------------------------------------- #
# 重复派发：活跃租约必须让位
# --------------------------------------------------------------------------- #


def test_duplicate_dispatch_of_live_attempt_does_not_fail_job() -> None:
    """重复派发必须让位：任务保持 running，活跃尝试状态一字不改。"""
    observed = run_scenario("duplicate_dispatch")
    seeded = observed["seeded_embedding_state"]
    assert observed["result"] is False
    assert observed["fail_unexpected"] == [], (
        "并发控制信号被当成未归类异常落成失败："
        + json.dumps(observed["fail_unexpected"], ensure_ascii=False)
    )
    assert observed["status"] == "running", (
        f"重复派发把进行中的任务改成了 {observed['status']}；"
        f"error_code={observed['error_code']}"
    )
    assert observed["error_code"] is None
    assert observed["audits"] == [], f"重复派发写入了审计事件 {observed['audits']}"
    assert observed["client_calls"] == [], "重复派发不应触发新的向量请求"
    assert observed["stage"] == "embedding"
    assert observed["progress"] == "0.5000"
    assert observed["stage_outputs"] == {}
    assert observed["embedding_state"] == seeded, "活跃尝试的状态被重复派发覆盖"
    assert observed["embedding_state"]["attempt_token"] == "token-a-live"
    assert observed["embedding_state"]["attempt_owner"] == "worker-a"
    assert observed["candidate_embedding_status"] == [None]


# --------------------------------------------------------------------------- #
# 迟到返回：替代尝试已提交时旧尝试必须静默让位
# --------------------------------------------------------------------------- #


def test_stale_publish_does_not_clobber_replacement_attempt() -> None:
    """旧 token 的 _publish 必须静默让位，不得把替代尝试标成失败。"""
    observed = run_scenario("stale_publish_vs_replacement")
    replacement = observed["replacement"]
    assert observed["result"] is False
    assert observed["fail_unexpected"] == [], (
        "旧尝试的失效信号被当成未归类异常落成失败："
        + json.dumps(observed["fail_unexpected"], ensure_ascii=False)
    )
    assert observed["status"] == "running"
    assert observed["error_code"] is None
    assert observed["stage"] == "embedding"
    assert observed["embedding_state"] == replacement["embedding_state"], (
        "替代尝试 B 的 embedding 状态被旧尝试 A 的失败收尾覆盖"
    )
    assert observed["stage_outputs"] == replacement["stage_outputs"]
    assert observed["progress"] == replacement["progress"]
    assert observed["embedding_state"]["attempt_token"] == "token-b-replacement"
    assert observed["embedding_state"]["attempt_owner"] == "worker-b"
    # A 的真实 _claim 已提交 import.embedding_started；正确让位不能回删该已提交审计。
    assert replacement["audits"] == ["import.embedding_started"]
    assert observed["audits"] == replacement["audits"], (
        "旧尝试迟到返回在 B 提交之后写入了审计事件："
        + json.dumps(observed["audits"], ensure_ascii=False)
    )
    assert "import.embedding_failed" not in observed["audits"]
    assert "import.stage_unexpected_error" not in observed["audits"]
    assert observed["upserts"] == []
    assert observed["candidate_embedding_status"] == [None]


# --------------------------------------------------------------------------- #
# owner-only 替代：token 相同、owner 不同，旧尝试的每条返回路径都必须让位
# --------------------------------------------------------------------------- #


def _assert_owner_only_yield(observed: dict) -> None:
    replacement = observed["replacement"]
    assert observed["result"] is False, (
        f"owner-only 替代之后旧尝试仍返回 {observed['result']}；"
        f"status={observed['status']} error_code={observed['error_code']}"
    )
    assert observed["fail_unexpected"] == [], (
        "owner-only 失权被当成未归类异常："
        + json.dumps(observed["fail_unexpected"], ensure_ascii=False)
    )
    assert observed["status"] == "running", (
        f"owner-only 失权把替代尝试的任务改成了 {observed['status']}；"
        f"error_code={observed['error_code']}"
    )
    assert observed["error_code"] is None
    assert observed["stage"] == "embedding"
    assert observed["embedding_state"] == replacement["embedding_state"], (
        "替代尝试 B 的 embedding 状态被旧尝试改写"
    )
    assert observed["embedding_state"]["attempt_owner"] == "worker-b"
    assert observed["embedding_state"]["attempt_token"] == replacement["token"]
    assert observed["stage_outputs"] == replacement["stage_outputs"]
    assert observed["progress"] == replacement["progress"]
    assert observed["audits"] == replacement["audits"], (
        "owner-only 失权写入了审计事件：" + json.dumps(observed["audits"], ensure_ascii=False)
    )
    assert "import.embedding_failed" not in observed["audits"]
    assert "import.stage_unexpected_error" not in observed["audits"]
    assert observed["upserts"] == [], "失权尝试不得写入向量"
    assert observed["candidate_embedding_status"] == [None]


def test_owner_only_replacement_yields_on_publish() -> None:
    """成功返回路径：_publish 的 _assert_attempt_current 必须拦住 owner 变化。"""
    _assert_owner_only_yield(run_scenario("owner_only_publish"))


def test_owner_only_replacement_yields_on_import_stage_error() -> None:
    _assert_owner_only_yield(run_scenario("owner_only_failure_importstage"))


def test_owner_only_replacement_yields_on_embedding_error() -> None:
    _assert_owner_only_yield(run_scenario("owner_only_failure_embedding"))


def test_owner_only_replacement_yields_on_repository_error() -> None:
    _assert_owner_only_yield(run_scenario("owner_only_failure_repository"))


def test_owner_only_replacement_yields_on_unclassified_error() -> None:
    _assert_owner_only_yield(run_scenario("owner_only_failure_unclassified"))


def test_owner_only_replacement_blocks_lease_renewal() -> None:
    """可达写路径：旧尝试的租约续期不得改写替代尝试的租约/心跳字段。"""
    observed = run_scenario("owner_only_lease_renewal")
    replacement = observed["replacement"]
    assert observed["renewed"] is False, (
        "旧尝试仍成功续期了替代尝试的租约（renew_embedding_lease 只比对 token）"
    )
    assert observed["embedding_state"] == replacement["embedding_state"], (
        "旧尝试的心跳改写了替代尝试 B 的 embedding 状态："
        + json.dumps(observed["embedding_state"], ensure_ascii=False, default=str)
    )
    assert observed["embedding_state"]["attempt_owner"] == "worker-b"
    assert "last_heartbeat_at" not in observed["embedding_state"]
    assert observed["audits"] == replacement["audits"]
    assert observed["fail_unexpected"] == []
    assert observed["status"] == "running"
    assert observed["error_code"] is None


# --------------------------------------------------------------------------- #
# 失败提交窗口：A 的失败已提交、dispatcher 收尾前 B 重试
# --------------------------------------------------------------------------- #


def test_failure_commit_window_retry_survives_dispatcher() -> None:
    """真实失败提交之后出现的替代尝试 B 不得被 dispatcher 再覆盖。"""
    observed = run_scenario("failure_commit_window_retry")
    replacement = observed["replacement"]
    assert observed["result"] is False
    assert observed["fail_unexpected"] == [], (
        "dispatcher 把已提交的替代尝试当成未归类异常："
        + json.dumps(observed["fail_unexpected"], ensure_ascii=False)
    )
    assert observed["status"] == "running", (
        f"dispatcher 收尾把重试中的任务改成了 {observed['status']}；"
        f"error_code={observed['error_code']}"
    )
    assert observed["error_code"] is None
    assert observed["stage"] == "embedding"
    assert observed["embedding_state"] == replacement["embedding_state"], (
        "dispatcher 收尾覆盖了替代尝试 B 的状态"
    )
    assert observed["embedding_state"]["attempt_owner"] == "worker-b-retry"
    assert observed["stage_outputs"] == replacement["stage_outputs"]
    assert observed["progress"] == replacement["progress"]
    assert observed["audits"] == [
        "import.embedding_started",
        "import.embedding_failed",
    ], "A 的真实失败审计必须保留，且不得新增 unexpected 审计"
    assert observed["client_calls"] == [1], "让位路径不得再次领取或调用模型"
    assert observed["upserts"] == []
    assert observed["candidate_embedding_status"] == [None]


# --------------------------------------------------------------------------- #
# 领取失败：持锁失败归属，不先 rollback 重领，不提交配置快照
# --------------------------------------------------------------------------- #


def test_claim_binding_error_fails_while_holding_lock() -> None:
    observed = run_scenario("claim_binding_error")
    assert observed["result"] is False
    assert observed["status"] == "failed"
    assert observed["error_code"] == "EMBEDDING_BINDING_UNAVAILABLE"
    assert observed["embedding_state"]["status"] == "failed"
    assert observed["embedding_state"]["error"]["code"] == "EMBEDDING_BINDING_UNAVAILABLE"
    assert observed["embedding_state"]["error"]["retryable"] is True
    assert observed["audits"] == ["import.embedding_failed"]
    assert observed["fail_unexpected"] == []
    assert observed["client_calls"] == []
    events = observed["events_after_error"]
    assert events and events[0] == "commit", (
        "领取失败没有先在持锁状态提交失败："
        + json.dumps(events, ensure_ascii=False)
    )
    assert not any(isinstance(event, list) and event[0] == "get" for event in events), (
        "领取失败在归属确定前重新读取了任务：" + json.dumps(events, ensure_ascii=False)
    )
    assert observed["stage_inputs"].get("embedding_binding_snapshot") is None, (
        "领取失败不得提交绑定快照"
    )


# --------------------------------------------------------------------------- #
# 失败持久化故障缝：失败收尾自身出错时，不得毒化合法接管的新尝试
# --------------------------------------------------------------------------- #


def _assert_fault_does_not_poison_replacement(observed: dict) -> None:
    replacement = observed["replacement"]
    assert replacement, "替代尝试 B 没有被合法领取，场景没有进入目标窗口"
    assert replacement["embedding_state"]["status"] == "running"
    assert observed["result"] is False
    assert observed["fail_unexpected"] == [], (
        "失败持久化故障被当成未归类异常："
        + json.dumps(observed["fail_unexpected"], ensure_ascii=False)
    )
    assert observed["status"] == "running", (
        f"失败持久化故障把合法接管的 B 改成了 {observed['status']}；"
        f"error_code={observed['error_code']}"
    )
    assert observed["error_code"] is None
    assert observed["stage"] == "embedding"
    assert observed["embedding_state"] == replacement["embedding_state"], (
        "B 的 embedding 状态被 A 的故障收尾覆盖："
        + json.dumps(observed["embedding_state"], ensure_ascii=False, default=str)
    )
    assert observed["embedding_state"]["attempt_token"] == replacement["token"]
    assert observed["stage_outputs"] == replacement["stage_outputs"]
    assert observed["progress"] == replacement["progress"]
    assert observed["audits"] == replacement["audits"], (
        "A 的故障收尾在 B 的 started 审计之后写入了审计："
        + json.dumps(observed["audits"], ensure_ascii=False)
    )
    assert "import.stage_unexpected_error" not in observed["audits"]


def test_failure_commit_error_does_not_poison_replacement() -> None:
    """A 的失败 commit 抛错并释放锁后，B 合法领取，dispatcher 不得把 B 标失败。"""
    observed = run_scenario("persist_failure_commit_error_with_replacement")
    replacement = observed["replacement"]
    assert replacement["audits"] == [
        "import.embedding_started",
        "import.embedding_started",
    ], "B 的合法领取没有走真实 _claim（缺少第二次 started 审计）"
    _assert_fault_does_not_poison_replacement(observed)


def test_failure_lock_error_does_not_poison_replacement() -> None:
    """A 的失败加锁重读抛错并释放锁后，B 合法领取，dispatcher 不得把 B 标失败。"""
    observed = run_scenario("persist_failure_lock_error_with_replacement")
    _assert_fault_does_not_poison_replacement(observed)


def test_persistence_fault_without_replacement_stays_visible() -> None:
    """没有替代尝试时，真实持久化故障必须可见，不得静默 superseded 或冒称已持久化。"""
    observed = run_scenario("persist_failure_commit_error_visible")
    assert observed["replacement"] == {}
    assert observed["result"] is False
    assert observed["status"] == "failed", (
        f"持久化故障被静默吞掉：status={observed['status']} error_code={observed['error_code']}"
    )
    assert observed["error_code"] == "IMPORT_STAGE_UNEXPECTED"
    assert observed["fail_unexpected"][0]["exception"] == "RuntimeError"
    assert observed["fail_unexpected"][0]["message"] == "unit-only failure commit error"
    assert "import.stage_unexpected_error" in observed["audits"]
    assert "import.embedding_failed" not in observed["audits"], (
        "失败并未真正持久化，不得留下该尝试的 embedding_failed 审计"
    )


# --------------------------------------------------------------------------- #
# 兼容分支：其他 ImportStageError 仍走通用 unexpected，不被新类型吞掉
# --------------------------------------------------------------------------- #


def test_plain_import_stage_error_still_hits_unexpected_branch() -> None:
    observed = run_scenario("generic_importstage_error")
    assert observed["result"] is False
    assert observed["status"] == "failed"
    assert observed["error_code"] == "IMPORT_STAGE_UNEXPECTED"
    assert observed["fail_unexpected"], "普通 ImportStageError 未进入通用 unexpected 分支"
    assert observed["fail_unexpected"][0]["code"] == "UNIT_ONLY_STAGE_ERROR"
    assert observed["fail_unexpected"][0]["exception"] == "ImportStageError"
    assert "import.stage_unexpected_error" in observed["audits"]
    assert observed["client_calls"] == []


def test_error_codes_and_types_are_compatible() -> None:
    observed = run_scenario("codes_compat")
    claim_error = observed["claim_error"]
    assert claim_error["type"] == "ImportStageSuperseded"
    assert claim_error["code"] == "EMBEDDING_IN_PROGRESS"
    assert claim_error["retryable"] is True
    assert observed["persisted_type"] == "ImportStageFailurePersisted"
    assert observed["persisted_code"] == "EMBEDDING_RESPONSE_INVALID"
    assert observed["persisted_retryable"] is False
    assert observed["failed_status"] == "failed"
    assert observed["failed_error_code"] == "EMBEDDING_RESPONSE_INVALID"
    assert observed["failed_state_status"] == "failed"
    assert observed["failed_state_retryable"] is False
    assert observed["failed_finished_at"] is True
    assert observed["audits"] == [
        "import.embedding_started",
        "import.embedding_failed",
    ]


# --------------------------------------------------------------------------- #
# 负对照：当前尝试的真实失败与既有分支必须仍然可见
# --------------------------------------------------------------------------- #


def test_current_attempt_model_error_is_visible_failure() -> None:
    observed = run_scenario("model_error_control")
    assert observed["result"] is False
    assert observed["status"] == "failed"
    assert observed["error_code"] == "EMBEDDING_UPSTREAM_TIMEOUT"
    assert observed["embedding_state"]["status"] == "failed"
    assert observed["embedding_state"]["error"]["code"] == "EMBEDDING_UPSTREAM_TIMEOUT"
    assert observed["embedding_state"]["error"]["retryable"] is True
    assert observed["embedding_state"]["finished_at"] is not None
    assert "import.embedding_failed" in observed["audits"]
    assert "import.stage_unexpected_error" not in observed["audits"]
    assert observed["fail_unexpected"] == []


def test_unclassified_error_is_visible_failure() -> None:
    observed = run_scenario("unclassified_error_control")
    assert observed["status"] == "failed"
    assert observed["error_code"] == "EMBEDDING_FAILED"
    assert observed["embedding_state"]["status"] == "failed"
    assert "import.embedding_failed" in observed["audits"]
    assert observed["fail_unexpected"] == []


def test_response_invalid_is_visible_failure() -> None:
    observed = run_scenario("response_invalid_control")
    assert observed["status"] == "failed"
    assert observed["error_code"] == "EMBEDDING_RESPONSE_INVALID"
    assert observed["embedding_state"]["error"]["code"] == "EMBEDDING_RESPONSE_INVALID"
    assert "import.embedding_failed" in observed["audits"]
    assert observed["fail_unexpected"] == []
    assert observed["upserts"] == []


def test_cancel_during_flight_is_cancelled_not_failed() -> None:
    observed = run_scenario("cancel_during_flight")
    assert observed["result"] is False
    assert observed["status"] == "cancelled"
    assert observed["embedding_state"]["status"] == "cancelled"
    assert "import.embedding_cancelled" in observed["audits"]
    assert "import.stage_unexpected_error" not in observed["audits"]
    assert observed["fail_unexpected"] == []


# --------------------------------------------------------------------------- #
# 负对照：不应改动的边界
# --------------------------------------------------------------------------- #


def test_terminal_job_is_untouched() -> None:
    observed = run_scenario("terminal_job")
    assert observed["result"] is False
    assert observed["status"] == "succeeded"
    assert observed["stage"] == "routing"
    assert observed["audits"] == []
    assert observed["client_calls"] == []
    assert observed["error_code"] is None
    assert observed["fail_unexpected"] == []


def test_successor_stage_advanced_is_quiet_superseded() -> None:
    observed = run_scenario("successor_stage_advanced")
    assert observed["result"] is False
    assert observed["status"] == "running"
    assert observed["stage"] == "deduplicating"
    assert observed["audits"] == []
    assert observed["client_calls"] == []
    assert observed["embedding_state"] == observed["advanced"]["embedding_state"]
    assert observed["error_code"] is None


def test_reopened_claim_is_quiet_superseded() -> None:
    observed = run_scenario("reopened_claim_control")
    assert observed["result"] is False
    assert observed["status"] == "running"
    assert observed["stage"] == "embedding"
    assert observed["embedding_state"] is None
    assert observed["audits"] == []
    assert observed["client_calls"] == []
    assert observed["error_code"] is None


# --------------------------------------------------------------------------- #
# 租约续期与取消分类：owner/token 与 active recovery 标记
# --------------------------------------------------------------------------- #


def test_owner_only_replacement_blocks_heartbeat_renewal() -> None:
    """真实 client heartbeat 回调：owner-only 替代后旧尝试不得写 B 的租约。"""
    observed = run_scenario("owner_only_lease_renewal_via_client")
    replacement = observed["replacement"]
    assert observed["client_calls"] == [1]
    assert observed["result"] is False
    assert observed["status"] == "running"
    assert observed["stage"] == "embedding"
    assert observed["fail_unexpected"] == []
    assert observed["renewed"] is False, "旧尝试仍按 token-only 判定续期成功"
    assert observed["embedding_state"] == replacement["embedding_state"]
    assert observed["embedding_state"]["attempt_owner"] == "worker-b"
    assert "last_heartbeat_at" not in observed["embedding_state"]
    assert observed["audits"] == ["import.embedding_started"]


def test_token_rotation_still_blocks_lease_renewal() -> None:
    """对照：真实 _claim 换发新 token 后，旧尝试续期必须返回 False 且不动 B。"""
    observed = run_scenario("lease_renewal_after_token_rotation")
    replacement = observed["replacement"]
    assert observed["result"] is False
    assert observed["status"] == "running"
    assert observed["fail_unexpected"] == []
    assert observed["renewed"] is False
    assert observed["embedding_state"] == replacement["embedding_state"]
    assert observed["audits"] == replacement["audits"]
    assert observed["audits"] == [
        "import.embedding_started",
        "import.embedding_started",
    ]


def test_cancel_with_active_recovery_marker_keeps_embedding_cancelled() -> None:
    """active recovery marker + 当前 token/owner 的取消仍须保留阶段取消语义。"""
    observed = run_scenario("cancel_during_flight_with_recovery_marker")
    assert observed["result"] is False
    assert observed["status"] == "cancelled"
    assert observed["cancel_requested"] is True
    assert observed["fail_unexpected"] == []
    assert (observed["recovery_marker"] or {}).get("status") == "running"
    state = observed["embedding_state"]
    assert state["status"] == "cancelled"
    assert (state["error"] or {}).get("code") == "EMBEDDING_CANCELLED"
    assert "import.embedding_cancelled" in observed["audits"]


# --------------------------------------------------------------------------- #
# 本轮新增反例：领取失败故障、最终锁故障、续期/只读取消守卫、取消与来源失效并存
# --------------------------------------------------------------------------- #


def test_claim_commit_failure_does_not_poison_replacement() -> None:
    """领取提交故障 → B 真实接管 → dispatcher 不得改写 B。"""
    observed = run_scenario("claim_failure_commit_error_with_replacement")
    _assert_fault_does_not_poison_replacement(observed)


def test_claim_commit_failure_without_replacement_stays_visible() -> None:
    """无 B 时领取提交故障仍须以原异常可见，不能变成 Pending/Persisted 静默。"""
    observed = run_scenario("claim_failure_commit_error_visible")
    assert observed["raised"] is None
    assert observed["result"] is False
    assert observed["status"] == "failed"
    assert observed["error_code"] == "IMPORT_STAGE_UNEXPECTED"
    assert observed["fail_unexpected"] == [
        {
            "exception": "RuntimeError",
            "code": None,
            "message": "unit-only claim commit error",
        }
    ], json.dumps(observed["fail_unexpected"], ensure_ascii=False)
    assert "import.stage_unexpected_error" in observed["audits"]
    assert "import.embedding_failed" not in observed["audits"]
    state = observed["embedding_state"]
    assert state["status"] == "failed"
    assert state["error"]["code"] == "IMPORT_STAGE_UNEXPECTED"
    assert state["error"]["retryable"] is False
    # 安全文案与审计不得回显原异常正文。
    assert "unit-only claim commit error" not in json.dumps(
        state, ensure_ascii=False, default=str
    )
    assert "unit-only claim commit error" not in (observed["error_detail"] or "")


def test_claim_flush_failure_keeps_cancellation_visible() -> None:
    """领取失败路径的 flush 故障：取消仍须以 EMBEDDING_CANCELLED 可见收尾。"""
    observed = run_scenario("claim_failure_flush_error_visible")
    assert observed["raised"] is None
    assert observed["result"] is False
    assert observed["status"] == "cancelled"
    assert observed["error_code"] == "EMBEDDING_CANCELLED"
    assert observed["fail_unexpected"] == []
    state = observed["embedding_state"]
    assert state["status"] == "cancelled"
    assert state["error"]["code"] == "EMBEDDING_CANCELLED"
    assert state["error"]["retryable"] is False
    assert state["finished_at"]
    assert observed["audits"] == ["import.embedding_cancelled"]


def test_final_lock_failure_does_not_poison_replacement() -> None:
    """失败收尾与最终锁连续失败：异常逃逸但 B 不得被 same-stage/running 改写。"""
    observed = run_scenario("pending_lock_failure_with_replacement")
    replacement = observed["replacement"]
    assert replacement, "替代尝试 B 没有被合法领取，场景没有进入目标窗口"
    assert (observed["raised"] or "").startswith(
        "RuntimeError: unit-only final lock read error"
    ), observed["raised"]
    assert observed["fail_unexpected"] == []
    assert observed["status"] == "running"
    assert observed["error_code"] is None
    assert observed["embedding_state"] == replacement["embedding_state"]
    assert observed["stage_outputs"] == replacement["stage_outputs"]
    assert observed["progress"] == replacement["progress"]
    assert observed["audits"] == replacement["audits"]
    assert "import.stage_unexpected_error" not in observed["audits"]


def _assert_renew_guard(name: str) -> None:
    observed = run_scenario(name)
    assert observed["renewed"] is False, (
        f"{name}: 失效尝试仍续写了租约；before/after="
        + json.dumps([observed["before"], observed["after"]], ensure_ascii=False, default=str)
    )
    assert observed["cancel_signal"] is True, f"{name}: 只读取消信号没有识别失权"
    assert observed["before"] == observed["after"], (
        f"{name}: 续期守卫改写了替代状态；before/after="
        + json.dumps([observed["before"], observed["after"]], ensure_ascii=False, default=str)
    )
    assert observed["audits"] == ["import.embedding_started"]


def test_renew_guard_rejects_successor_stage() -> None:
    _assert_renew_guard("renew_guard_successor_stage")


def test_renew_guard_rejects_failed_job() -> None:
    _assert_renew_guard("renew_guard_job_failed")


def test_renew_guard_rejects_owner_mismatch() -> None:
    _assert_renew_guard("renew_guard_owner_mismatch")


def test_renew_guard_rejects_reopened_input() -> None:
    _assert_renew_guard("renew_guard_reopened")


def _assert_cancel_does_not_bypass_invalidation(name: str) -> None:
    observed = run_scenario(name)
    assert observed["result"] is False, observed
    assert observed["status"] == "cancelled"
    assert observed["audits"] == ["import.cancelled"], (
        f"{name}: 取消分类盖过了来源失效；audits="
        + json.dumps(observed["audits"], ensure_ascii=False)
    )
    assert "import.embedding_cancelled" not in observed["audits"]
    assert observed["embedding_state"] is None
    assert observed["fail_unexpected"] == []


def test_cancel_does_not_bypass_recovery_input_hash_invalidation() -> None:
    _assert_cancel_does_not_bypass_invalidation("cancel_with_invalid_recovery_hash")


def test_cancel_does_not_bypass_recovery_candidate_invalidation() -> None:
    _assert_cancel_does_not_bypass_invalidation(
        "cancel_with_invalid_recovery_candidates"
    )


def test_probe_isolation_between_scenarios() -> None:
    """批量模式在同一 -I -B 子进程内连续运行改写全局 seam/UPSSERTS 的场景，互不污染。"""
    order = (
        "successor_stage_advanced",
        "baseline",
        "duplicate_dispatch",
        "model_error_control",
        "claim_binding_error",
    )
    batch = _run_probe_batch(order)
    assert batch["baseline"]["provenance"]["types"]["runner_is_run_embedding"] is True
    assert batch["baseline"]["observed"]["result"] is True
    assert len(batch["baseline"]["observed"]["upserts"]) == 1
    assert batch["duplicate_dispatch"]["observed"]["upserts"] == []
    assert batch["duplicate_dispatch"]["observed"]["client_calls"] == []
    assert batch["claim_binding_error"]["observed"]["error_code"] == "EMBEDDING_BINDING_UNAVAILABLE"
    assert batch["claim_binding_error"]["observed"]["fail_unexpected"] == []
    for name in order:
        assert batch[name]["scenario"] == name

    fresh_terminal = run_payload("terminal_job", fresh=True)
    assert fresh_terminal["scenario"] == "terminal_job"
    assert fresh_terminal["observed"]["status"] == "succeeded"
