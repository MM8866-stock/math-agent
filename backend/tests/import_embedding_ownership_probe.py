"""T5 worker 所有权：embedding 阶段重复/迟到/失权执行的离线真实函数探针。

用法：``python -I -B import_embedding_ownership_probe.py <scenario>``，stdout 输出单个 JSON。

真实执行链（不做替身）：``run_import_job`` -> ``_run_import_job_locked`` ->
``_run_stage`` -> ``run_embedding`` -> ``_claim`` / ``_publish`` / ``_assert_attempt_current``
/ ``_fail_if_current`` / ``_fail_claim`` / ``_mark_failed`` / ``renew_embedding_lease`` /
``_cancel_requested`` / ``lock_embedding_failure_job`` / ``cancel_embedding_if_requested``，
以及 dispatcher 的 ImportStageFailurePending / Persisted / Superseded / 通用异常四个分支。

装载方式：本文件与测试文件一起放在 ``backend/tests/``，``BACKEND`` 由本文件位置推出
（``tests/`` 的上一级），子进程把 backend 放进 ``sys.path`` 后按正常包导入
``app.services.imports.stages.prepare_pdf``、``app.services.imports.ai_review_recovery``、
``app.services.imports.stages.embed``、``app.tasks.import_pipeline.dispatcher``。
不按路径装候选、不替换核心函数；provenance 只用于断言这些模块确实来自同一个仓库
backend，且异常类型与 recovery/lock helper 是同一个对象。

被替换的只有明确列出的外部边界：模型配置 snapshot 读取、绑定解析、向量落库
repository、确定性异步 client；``dispatcher._RUNNERS["embedding"]`` 只加一层薄包装，
把确定性 client_factory 传给真实 ``run_embedding``。另有若干场景用同一
RecordingSession 快照模拟「另一个 worker 已提交」的替代尝试 B（真实 ORM 对象，
不是真实数据库提交）。没有 PostgreSQL 行锁、独立事务或多进程。

进程内禁止 socket / 子进程 / 文件写入；不使用项目 conftest，不连数据库。
"""

from __future__ import annotations

import contextlib
import copy
import inspect
import io
import json
import os
import sys
import tempfile
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(TESTS_DIR)

# 设置解析只需要一个绝对路径；这个目录从不创建，也不允许测试写文件。
STORAGE_ROOT = os.path.join(
    tempfile.gettempdir(), "mathagent-unit-only-never-created", "storage"
)

VALUES = {
    "POSTGRES_USER": "unit_only",
    "POSTGRES_PASSWORD": "unit-only-not-a-real-password",
    "POSTGRES_DB": "questionbank",
    "DATABASE_URL_SYNC": "postgresql+psycopg2://unit_only:unit-only-not-a-real-password@127.0.0.1:1/questionbank",
    "DATABASE_URL_ASYNC": "postgresql+asyncpg://unit_only:unit-only-not-a-real-password@127.0.0.1:1/questionbank",
    "REDIS_URL": "redis://127.0.0.1:1/15",
    "STORAGE_ROOT": STORAGE_ROOT,
    "JWT_SECRET": "unit-only-not-production-secret-unit-only-not-production-secret",
    "AUTH_BYPASS_FOR_TEST": "0",
    "ENV": "test",
    "MODEL_HUB_SPLIT_REDIS_URL": "redis://127.0.0.1:1/15",
    "MODEL_HUB_SPLIT_REDIS_PREFIX": "unit-only-worker-probe",
}


def _deny_operational_io(event, args):
    if event in (
        "socket.connect",
        "socket.bind",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "subprocess.Popen",
        "os.system",
        "os.fork",
        "os.forkpty",
        "os.posix_spawn",
        "os.exec",
        "os.mkdir",
        "os.remove",
        "os.rmdir",
        "os.rename",
        "shutil.copyfile",
    ):
        raise AssertionError("operational_io_forbidden:" + event)
    if event == "open":
        mode, flags = args[1], args[2]
        if isinstance(mode, str) and any(flag in mode for flag in "wax+"):
            raise AssertionError("filesystem_write_forbidden")
        if isinstance(flags, int) and flags & (
            os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        ):
            raise AssertionError("filesystem_write_forbidden")


sys.addaudithook(_deny_operational_io)
sys.path.insert(0, BACKEND)

import app._isolated_settings as _isolated  # noqa: E402

_isolated.arm(VALUES)

from sqlalchemy import select  # noqa: E402
from sqlalchemy.sql import operators  # noqa: E402
from sqlalchemy.sql.elements import BindParameter, BooleanClauseList, Null  # noqa: E402
from sqlalchemy.sql.functions import Function  # noqa: E402
from sqlalchemy.sql.dml import Update  # noqa: E402
from sqlalchemy.sql.selectable import Select  # noqa: E402

from app.clients.embedding import EmbeddingClientConfig, EmbeddingError  # noqa: E402
from app.models import (  # noqa: E402
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    QuestionCandidate,
    QuestionType,
)
import app.services.imports.stages.prepare_pdf as prepare_pdf_module  # noqa: E402
import app.services.imports.ai_review_recovery as ai_review_recovery_module  # noqa: E402
import app.services.imports.stages.embed as embed_module  # noqa: E402
import app.tasks.import_pipeline.dispatcher as dispatcher  # noqa: E402

run_embedding = embed_module.run_embedding
ImportStageError = prepare_pdf_module.ImportStageError
ImportStageSuperseded = prepare_pdf_module.ImportStageSuperseded
ImportStageFailurePersisted = prepare_pdf_module.ImportStageFailurePersisted
ImportStageFailurePending = prepare_pdf_module.ImportStageFailurePending
ImportStageFailureContext = prepare_pdf_module.ImportStageFailureContext
from app.services.questions.embeddings import (  # noqa: E402
    EmbeddingBindingSnapshot,
    EmbeddingRepositoryError,
    ResolvedEmbeddingBinding,
)
from app.services.questions.source_review import CandidateStatus  # noqa: E402
from app.models.paper import Paper  # noqa: E402
from app.models.model_binding import ModelBinding  # noqa: E402
from app.models.model_purpose_control import ModelPurposeControl  # noqa: E402
from app.services.imports.ai_review_contract import canonical_hash  # noqa: E402

_BASE_ENV = dict(os.environ)
_BASE_CWD = os.getcwd()
_ORIGINAL_SEAMS = {
    "active_embedding_snapshot": embed_module.active_embedding_snapshot,
    "resolve_embedding_binding": embed_module.resolve_embedding_binding,
    "upsert_candidate_embeddings": embed_module.upsert_candidate_embeddings,
    "run_embedding": embed_module.run_embedding,
    "embed_time": embed_module.time,
    "runner_embedding": dispatcher._RUNNERS["embedding"],
    "fail_unexpected": dispatcher._fail_unexpected,
}


# --------------------------------------------------------------------------- #
# RecordingSession：显式提交快照，rollback 丢弃未提交改动
# --------------------------------------------------------------------------- #


def _snapshot(obj) -> dict:
    values = {}
    for key, value in vars(obj).items():
        if key == "_sa_instance_state":
            continue
        values[key] = copy.deepcopy(value)
    return values


def _materialize(entity, values):
    obj = entity()
    for key, value in values.items():
        setattr(obj, key, copy.deepcopy(value))
    return obj


class _Row:
    def __init__(self, mapping):
        self._mapping = mapping

    def __getattr__(self, name):
        try:
            return self._mapping[name]
        except KeyError as exc:  # pragma: no cover - 明确失败而非静默
            raise AttributeError(name) from exc


class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def all(self):
        return list(self._rows)

    def one_or_none(self):
        if len(self._rows) > 1:
            raise AssertionError("more than one row")
        return self._rows[0] if self._rows else None

    def scalar_one_or_none(self):
        row = self.one_or_none()
        return None if row is None else (row if isinstance(row, _Row) else row)

    def scalars(self):
        return _Scalars(_unwrap_single_column(self._rows))


def _unwrap_single_column(rows):
    """真实 Session.scalars 对单列投影返回标量值，不是 Row。"""
    values = list(rows)
    if values and isinstance(values[0], _Row) and len(values[0]._mapping) == 1:
        return [row._mapping[next(iter(row._mapping))] for row in values]
    return values


class _Scalars(list):
    def all(self):
        return list(self)


class _Store:
    def __init__(self):
        self.rows = {}
        self.audits = []
        self.commits = 0
        self.rollbacks = 0

    def put(self, obj):
        table = type(obj).__tablename__
        key = getattr(obj, "id", None)
        if key is None:
            key = getattr(obj, "purpose", None)
        self.rows[(table, str(key))] = _snapshot(obj)

    def seed(self, *objects):
        for obj in objects:
            self.put(obj)

    def rows_of(self, table):
        return [dict(values) for (name, _), values in self.rows.items() if name == table]


class RecordingSession:
    """真实 SQLAlchemy 语句的显式提交模拟：commit 落快照，rollback 丢弃未提交改动。"""

    def __init__(self, store):
        self.store = store
        self._live = []  # [(obj, committed_baseline)]
        self._new = []  # 未提交的新对象（AuditEvent 等）
        self.calls = []
        self.events = []
        # 精确故障缝：模拟真实 PG 的提交失败/加锁读取失败，不替换业务函数。
        self.fail_failure_commit = None
        self.fail_next_scalar = None
        # 本轮新增：领取事务提交失败、最终持锁读取连续失败。
        self.fail_claim_commit = None
        self.fail_scalar_queue = []
        self.fail_flush = None

    # -- 事务 ------------------------------------------------------------- #
    def commit(self):
        if self.fail_failure_commit is not None:
            for obj, _baseline in self._live:
                if isinstance(obj, ImportJob):
                    state = dict((obj.stage_states or {}).get("embedding") or {})
                    if state.get("status") in {"failed", "cancelled"}:
                        error = self.fail_failure_commit
                        self.fail_failure_commit = None
                        raise error
        if self.fail_claim_commit is not None:
            for obj, _baseline in self._live:
                if isinstance(obj, ImportJob):
                    state = dict((obj.stage_states or {}).get("embedding") or {})
                    # 只命中 _claim 写入 running 租约后的那次提交（run_ai_review 的
                    # 提交发生在领取之前，state 仍为空，不会误伤）。
                    if state.get("status") == "running" and state.get("attempt_token"):
                        error = self.fail_claim_commit
                        self.fail_claim_commit = None
                        raise error
        self.calls.append("commit")
        self.store.commits += 1
        self.events.append("commit")
        for obj, baseline in self._live:
            current = _snapshot(obj)
            if current != baseline:
                self.store.put(obj)
        self._live.clear()
        for audit in self._new:
            values = _snapshot(audit)
            self.store.audits.append(
                {
                    "action": values.get("action"),
                    "entity_id": values.get("entity_id"),
                    "reason": values.get("reason"),
                    "evidence": values.get("evidence"),
                }
            )
        self._new.clear()

    def rollback(self):
        self.calls.append("rollback")
        self.store.rollbacks += 1
        self.events.append("rollback")
        self._live.clear()
        self._new.clear()

    def flush(self):
        self.calls.append("flush")
        if self.fail_flush is not None:
            error = self.fail_flush
            self.fail_flush = None
            raise error

    @property
    def no_autoflush(self):
        return contextlib.nullcontext()

    # -- 读取 ------------------------------------------------------------- #
    def get(self, entity, ident, **kwargs):
        self.events.append(("get", entity.__tablename__, str(ident)))
        values = self.store.rows.get((entity.__tablename__, str(ident)))
        if values is None:
            return None
        obj = _materialize(entity, values)
        self._live.append((obj, copy.deepcopy(values)))
        return obj

    def add(self, obj):
        self._new.append(obj)

    def scalar(self, statement):
        if self.fail_scalar_queue:
            raise self.fail_scalar_queue.pop(0)
        if self.fail_next_scalar is not None:
            error = self.fail_next_scalar
            self.fail_next_scalar = None
            raise error
        rows = self._evaluate(statement)
        if not rows:
            return None
        row = rows[0]
        if isinstance(row, _Row):
            values = list(row._mapping.values())
            return values[0] if values else None
        return row

    def scalars(self, statement):
        return _Scalars(_unwrap_single_column(self._evaluate(statement)))

    def execute(self, statement, *args, **kwargs):
        if isinstance(statement, Update):
            raise AssertionError("unexpected UPDATE statement in offline probe")
        if not isinstance(statement, Select):
            raise AssertionError(f"unsupported statement {type(statement).__name__}")
        return _Result(self._evaluate(statement))

    # -- 语句求值 ---------------------------------------------------------- #
    def _evaluate(self, statement):
        descriptions = statement.column_descriptions
        expr = descriptions[0]["expr"] if descriptions else None
        if isinstance(expr, type) and hasattr(expr, "__mapper__"):
            entity = expr
            table = entity.__table__
            rows = [
                values
                for values in self.store.rows_of(table.name)
                if _where(statement.whereclause, values)
            ]
            rows = _ordered(statement, rows)
            result = []
            for values in rows:
                obj = _materialize(entity, values)
                self._live.append((obj, copy.deepcopy(values)))
                result.append(obj)
            return result
        if isinstance(expr, Function):
            source = expr.clauses[0]
            table = source.table
            rows = [
                values
                for values in self.store.rows_of(table.name)
                if _where(statement.whereclause, values)
            ]
            return [len(rows)]
        table = expr.table
        rows = [
            values
            for values in self.store.rows_of(table.name)
            if _where(statement.whereclause, values)
        ]
        rows = _ordered(statement, rows)
        columns = [description["expr"].key for description in descriptions]
        return [_Row({name: values.get(name) for name in columns}) for values in rows]


def _where(clause, row) -> bool:
    if clause is None:
        return True
    if isinstance(clause, BooleanClauseList):
        values = [_where(item, row) for item in clause.clauses]
        if clause.operator is operators.and_:
            return all(values)
        if clause.operator is operators.or_:
            return any(values)
        raise AssertionError(f"unsupported boolean operator {clause.operator}")
    operator = getattr(clause, "operator", None)
    left = getattr(clause, "left", None)
    right = getattr(clause, "right", None)
    key = getattr(left, "key", None)
    if key is None or operator is None:
        raise AssertionError(f"unsupported where clause {clause!r}")
    value = row.get(key)
    if isinstance(right, BindParameter):
        expected = right.value
    elif isinstance(right, Null):
        expected = None
    else:
        raise AssertionError(f"unsupported right operand {right!r}")
    if operator is operators.eq:
        return value == expected
    if operator is operators.ne:
        return value != expected
    if operator is operators.in_op:
        return value in list(expected)
    if operator is operators.is_:
        return value is expected
    if operator is operators.is_not:
        return value is not expected
    if operator is operators.is_distinct_from:
        return value != expected
    raise AssertionError(f"unsupported operator {operator}")


def _ordered(statement, rows):
    clauses = list(statement._order_by_clauses)
    if not clauses:
        return rows
    ordered = list(rows)
    for clause in reversed(clauses):
        element = getattr(clause, "element", clause)
        key = getattr(element, "key", None)
        if key is None:
            raise AssertionError(f"unsupported order clause {clause!r}")
        ordered.sort(key=lambda values: values.get(key))
    return ordered


# --------------------------------------------------------------------------- #
# 固定 seam：模型 snapshot / 绑定解析 / 向量落库 / 外部 client
# --------------------------------------------------------------------------- #

SNAPSHOT = EmbeddingBindingSnapshot(
    binding_id=uuid.UUID("11111111-1111-4111-8111-111111111111"),
    binding_config_version=1,
    provider_revision_id=uuid.UUID("22222222-2222-4222-8222-222222222222"),
    provider_revision_version=1,
    model_name="unit-only-embedding-model",
    embedding_version="unit-only-embedding-v1",
    api_path="/embeddings",
    max_input_tokens=8192,
    batch_token_budget=16384,
    batch_size=8,
    max_concurrency=1,
    timeout_seconds=30,
    max_attempts=2,
)

CLIENT_CONFIG = EmbeddingClientConfig(
    api_url="http://127.0.0.1:1/v1",
    api_key="unit-only-fake-key",
    max_input_tokens=8192,
    batch_token_budget=16384,
    batch_size=8,
    max_concurrency=1,
    timeout_seconds=30.0,
    max_attempts=2,
)

UPSSERTS = []


class DeterministicEmbeddingClient:
    """确定性异步 client：不建连接，只记录调用并可选注入外部边界状态。"""

    def __init__(self, config, *, log, on_embed=None, error=None, vectors=None):
        assert isinstance(config, EmbeddingClientConfig)
        self._log = log
        self._on_embed = on_embed
        self._error = error
        self._vectors = vectors

    async def embed(self, texts, cancel_requested=None, heartbeat=None):
        self._log["calls"].append(len(list(texts)))
        # 外部返回边界：真实 _claim（含 import.embedding_started 审计）已提交，
        # _publish 尚未执行；回调在此用 RecordingSession 快照模拟另一 worker 的提交。
        if self._on_embed is not None:
            self._on_embed()
        if self._error is not None:
            raise self._error
        if self._vectors is not None:
            return [list(vector) for vector in self._vectors]
        return [[0.5, -0.25] for _ in texts]


def _record_upsert(db, candidates, vectors, snapshot):
    UPSSERTS.append(
        {
            "candidate_ids": [str(candidate.id) for candidate in candidates],
            "vector_count": len(list(vectors)),
            "embedding_version": snapshot.embedding_version,
        }
    )


def _install_seams(log, *, on_embed=None, error=None, binding_error=None, vectors=None):
    embed_module.active_embedding_snapshot = lambda db, for_update=False: SNAPSHOT
    if binding_error is not None:

        def resolve_binding(db, saved_snapshot=None):
            raise binding_error

        embed_module.resolve_embedding_binding = resolve_binding
    else:
        embed_module.resolve_embedding_binding = (
            lambda db, saved_snapshot=None: ResolvedEmbeddingBinding(
                snapshot=SNAPSHOT, client_config=CLIENT_CONFIG
            )
        )
    embed_module.upsert_candidate_embeddings = _record_upsert

    def runner(db, job_id):
        return run_embedding(
            db,
            job_id,
            client_factory=lambda config: DeterministicEmbeddingClient(
                config, log=log, on_embed=on_embed, error=error, vectors=vectors
            ),
        )

    dispatcher._RUNNERS["embedding"] = runner

    real_fail_unexpected = dispatcher._fail_unexpected

    def recorded_fail_unexpected(db, job, stage, exc):
        log.setdefault("fail_unexpected", []).append(
            {
                "exception": type(exc).__name__,
                "code": getattr(exc, "code", None),
                "message": str(exc),
            }
        )
        return real_fail_unexpected(db, job, stage, exc)

    dispatcher._fail_unexpected = recorded_fail_unexpected


# --------------------------------------------------------------------------- #
# 种子数据（真实 ORM 实例，自造非秘密短字符串）
# --------------------------------------------------------------------------- #

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
CLOCK = datetime.now(timezone.utc)
LIVE_TOKEN = "token-a-live"
LIVE_OWNER = "worker-a"


def _embedding_state(token, owner, *, expires_in=300, status="running", base=None):
    # 租约时刻必须相对真实时钟，否则 _lease_expired 会按过期处理。
    anchor = base or datetime.now(timezone.utc)
    return {
        "status": status,
        "progress": 0.0,
        "attempt_owner": owner,
        "attempt_token": token,
        "attempt_expires_at": (anchor + timedelta(seconds=expires_in)).isoformat(),
        "binding_snapshot": SNAPSHOT.to_stage_state(),
        "started_at": NOW.isoformat(),
        "finished_at": None,
        "error": None,
    }


def _seed(
    store, *, status, stage, embedding_state, cancel=False, stage_outputs=None, extra_states=None
):
    job = ImportJob()
    job.id = uuid.uuid4()
    job.trace_id = uuid.uuid4().hex
    job.paper_id = uuid.uuid4()
    job.batch_id = uuid.uuid4()
    job.job_type = ImportJobType.initial_import
    job.status = status
    job.current_stage = stage
    job.progress = Decimal("0.5000")
    job.cancel_requested = cancel
    job.retry_count = 0
    job.stage_inputs = {}
    states = {"splitting": {"status": "succeeded"}}
    states.update(copy.deepcopy(extra_states or {}))
    if embedding_state is not None:
        states["embedding"] = copy.deepcopy(embedding_state)
    job.stage_states = states
    job.stage_outputs = copy.deepcopy(stage_outputs or {})
    job.error_code = None
    job.error_detail = None
    job.finished_at = None
    job.started_at = NOW
    job.created_at = NOW
    job.updated_at = NOW

    candidate = QuestionCandidate()
    candidate.id = uuid.uuid4()
    candidate.import_job_id = job.id
    candidate.source_order = 1
    candidate.question_no = "1"
    candidate.question_type = QuestionType.choice
    candidate.stem_text = "unit-only synthetic stem: compute 1 + 1"
    candidate.options_json = None
    candidate.formulas = None
    candidate.split_evidence = None
    candidate.content_fingerprint = "0" * 64
    candidate.status = CandidateStatus.review_required
    candidate.embedding_status = None
    candidate.version = 1
    candidate.created_at = NOW
    candidate.updated_at = NOW

    store.seed(job, candidate)
    return job, candidate


# --------------------------------------------------------------------------- #
# 观测
# --------------------------------------------------------------------------- #


def _observe(session, store, job_id, result, log):
    job = session.get(ImportJob, job_id)
    states = copy.deepcopy(job.stage_states or {})
    candidates = session.scalars(
        select(QuestionCandidate).where(QuestionCandidate.import_job_id == job_id)
    ).all()
    return {
        "result": result,
        "status": job.status.value,
        "stage": job.current_stage.value if job.current_stage else None,
        "progress": str(job.progress),
        "error_code": job.error_code,
        "error_detail": copy.deepcopy(job.error_detail),
        "cancel_requested": bool(job.cancel_requested),
        "embedding_state": copy.deepcopy(states.get("embedding")),
        "stage_inputs": copy.deepcopy(job.stage_inputs),
        "stage_outputs": copy.deepcopy(job.stage_outputs),
        "audits": [audit["action"] for audit in store.audits],
        "client_calls": list(log["calls"]),
        "candidate_embedding_status": [c.embedding_status for c in candidates],
        "commits": store.commits,
        "rollbacks": store.rollbacks,
        "upserts": copy.deepcopy(UPSSERTS),
        "fail_unexpected": copy.deepcopy(log.get("fail_unexpected", [])),
        "events": list(session.events),
    }


def _run(session, job_id):
    return dispatcher.run_import_job(session, job_id)


# --------------------------------------------------------------------------- #
# 场景
# --------------------------------------------------------------------------- #


def scenario_baseline():
    """0 基线：真实领取 + 确定性 client + 真实 _publish 成功路径。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    _install_seams(log)
    result = _run(session, job.id)
    return _observe(session, store, job.id, result, log)


def scenario_duplicate_dispatch():
    """1 活跃 attempt 的重复派发：真实 _claim 检测占用。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=_embedding_state(LIVE_TOKEN, LIVE_OWNER),
    )
    log = {"calls": []}
    _install_seams(log)
    seeded = copy.deepcopy(job.stage_states["embedding"])
    result = _run(session, job.id)
    observed = _observe(session, store, job.id, result, log)
    observed["seeded_embedding_state"] = seeded
    return observed


def scenario_stale_publish_vs_replacement():
    """2 旧尝试 A 返回时替代尝试 B 已提交：真实 _publish 必须按 token 拒绝。

    B 的「已提交」由 client 回调在外部返回边界用同一 RecordingSession 做两次
    快照式 commit 模拟（先让 A 租约过期，再写 B），发生在 A 的真实 _claim 与
    import.embedding_started 审计提交之后、_publish 之前；不是真实数据库提交。
    """
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    replacement = {}

    def commit_replacement():
        # 模拟另一个 worker 在 A 的租约过期后领取替代尝试 B：真实 ORM 对象，
        # 两次 RecordingSession 快照式 commit（不是真实数据库提交）。
        stale = session.get(ImportJob, job.id)
        state = dict(stale.stage_states["embedding"])
        state["attempt_expires_at"] = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        ).isoformat()
        stale.stage_states = {**stale.stage_states, "embedding": state}
        session.commit()
        replacement_state = _embedding_state("token-b-replacement", "worker-b")
        replacement_state["progress"] = 0.25
        replacement_state["started_at"] = NOW.isoformat()
        holder = session.get(ImportJob, job.id)
        holder.stage_states = {
            **(holder.stage_states or {}),
            "embedding": replacement_state,
        }
        holder.stage_outputs = {
            "embedding": {"candidate_count": 1, "note": "replacement-b"},
            "marker": "replacement-b",
        }
        holder.status = ImportJobStatus.running
        holder.current_stage = ImportJobStage.embedding
        holder.progress = Decimal("0.5200")
        holder.error_code = None
        holder.error_detail = None
        session.commit()
        replacement["embedding_state"] = copy.deepcopy(replacement_state)
        replacement["stage_outputs"] = copy.deepcopy(holder.stage_outputs)
        replacement["progress"] = str(holder.progress)
        # B 提交时刻已存在的审计：只有 A 的真实 _claim 写入的 embedding_started。
        replacement["audits"] = [audit["action"] for audit in store.audits]

    _install_seams(log, on_embed=commit_replacement)
    result = _run(session, job.id)
    observed = _observe(session, store, job.id, result, log)
    observed["replacement"] = replacement
    return observed


def scenario_model_error_control():
    """3 负对照：当前尝试的真实模型错误必须落成可见失败。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    error = EmbeddingError(
        "unit-only upstream timeout", retryable=True, code="EMBEDDING_UPSTREAM_TIMEOUT"
    )
    _install_seams(log, error=error)
    result = _run(session, job.id)
    return _observe(session, store, job.id, result, log)


def scenario_unclassified_error_control():
    """3b 负对照：未分类异常也必须落成可见失败，且不被 superseded 吞掉。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    _install_seams(log, error=RuntimeError("unit-only synthetic crash"))
    result = _run(session, job.id)
    return _observe(session, store, job.id, result, log)


def scenario_cancel_during_flight():
    """4a 飞行中取消：真实路径仍按取消语义收尾。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}

    def request_cancel():
        holder = session.get(ImportJob, job.id)
        holder.cancel_requested = True
        session.commit()

    _install_seams(log, on_embed=request_cancel)
    result = _run(session, job.id)
    return _observe(session, store, job.id, result, log)


def scenario_terminal_job():
    """4b 已终态任务：迟到的派发不改任何状态。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.succeeded,
        stage=ImportJobStage.routing,
        embedding_state=_embedding_state(
            "token-done", "worker-a", status="succeeded"
        ),
        stage_outputs={"embedding": {"candidate_count": 1}},
    )
    log = {"calls": []}
    _install_seams(log)
    result = _run(session, job.id)
    return _observe(session, store, job.id, result, log)


def scenario_successor_stage_advanced():
    """4c 派发提交与阶段领取之间，后继阶段已被另一个 worker 完成。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    advanced = {}

    def advance_stage(db):
        # 真实 dispatcher 在第 192 行提交后、阶段 runner 领取前，另一个 worker
        # 可能已跑完 embedding 并把任务推进到 deduplicating。
        holder = session.get(ImportJob, job.id)
        state = _embedding_state("token-done-by-other", "worker-c", status="succeeded")
        state["progress"] = 1.0
        state["candidate_count"] = 1
        holder.stage_states = {**(holder.stage_states or {}), "embedding": state}
        holder.current_stage = ImportJobStage.deduplicating
        holder.status = ImportJobStatus.running
        holder.progress = Decimal("0.6500")
        session.commit()
        advanced["embedding_state"] = copy.deepcopy(state)

    embed_module.run_embedding = _wrapped_runner(embed_module.run_embedding, log, advance_stage)
    _install_seams(log)
    # _install_seams 已按真实 run_embedding 重设 runner；这里换成注入版本。
    dispatcher._RUNNERS["embedding"] = embed_module.run_embedding
    result = _run(session, job.id)
    observed = _observe(session, store, job.id, result, log)
    observed["advanced"] = advanced
    return observed


def _wrapped_runner(real_runner, log, before):
    def runner(db, job_id):
        before(db)
        return real_runner(
            db,
            job_id,
            client_factory=lambda config: DeterministicEmbeddingClient(config, log=log),
        )

    return runner


# --------------------------------------------------------------------------- #
# 新增场景：owner-only 替代 / 失败提交窗口 / 领取失败 / 兼容分支
# --------------------------------------------------------------------------- #


def _commit_attempt_b(
    session,
    job_id,
    *,
    token,
    owner,
    progress=0.25,
    stage_outputs=None,
    extra_state=None,
):
    """模拟另一个 worker 已提交的替代尝试 B（真实 ORM 对象 + 快照式 commit）。"""
    holder = session.get(ImportJob, job_id)
    state = _embedding_state(token, owner)
    state["progress"] = progress
    if extra_state:
        state.update(extra_state)
    holder.stage_states = {**(holder.stage_states or {}), "embedding": state}
    if stage_outputs is not None:
        holder.stage_outputs = copy.deepcopy(stage_outputs)
    holder.status = ImportJobStatus.running
    holder.current_stage = ImportJobStage.embedding
    holder.progress = Decimal("0.5200")
    holder.error_code = None
    holder.error_detail = None
    session.commit()
    return {
        "embedding_state": copy.deepcopy(state),
        "stage_outputs": copy.deepcopy(holder.stage_outputs),
        "progress": str(holder.progress),
        "token": token,
        "owner": owner,
        "audits": [audit["action"] for audit in session.store.audits],
    }


def _owner_only_replace(session, job_id, replacement, stage_outputs):
    """在 client 外部返回边界提交「token 不变、owner 变成 worker-b」的替代尝试。"""

    def replace():
        holder = session.get(ImportJob, job_id)
        token = holder.stage_states["embedding"]["attempt_token"]
        replacement.update(
            _commit_attempt_b(
                session,
                job_id,
                token=token,
                owner="worker-b",
                stage_outputs=stage_outputs,
            )
        )
        replacement["note"] = "owner-only-b"

    return replace


def _owner_only_scenario(error, stage_outputs):
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    replacement = {}
    _install_seams(
        log,
        on_embed=_owner_only_replace(session, job.id, replacement, stage_outputs),
        error=error,
    )
    result = _run(session, job.id)
    observed = _observe(session, store, job.id, result, log)
    observed["replacement"] = replacement
    return observed


def scenario_owner_only_publish():
    """owner-only 替代（token 相同、owner 不同）之后，旧尝试的成功返回必须让位。"""
    return _owner_only_scenario(
        None,
        {
            "embedding": {"candidate_count": 1, "note": "owner-only-b"},
            "marker": "owner-only-b",
        },
    )


def scenario_owner_only_failure_importstage():
    """owner-only 替代之后，旧尝试的 ImportStageError 不得标坏 B。"""
    return _owner_only_scenario(
        ImportStageError("EMBEDDING_UPSTREAM_TIMEOUT", "unit-only upstream timeout"),
        {"marker": "owner-only-b"},
    )


def scenario_owner_only_failure_embedding():
    """owner-only 替代之后，旧尝试的 EmbeddingError 不得标坏 B。"""
    return _owner_only_scenario(
        EmbeddingError(
            "unit-only upstream timeout", retryable=True, code="EMBEDDING_UPSTREAM_TIMEOUT"
        ),
        {"marker": "owner-only-b"},
    )


def scenario_owner_only_failure_repository():
    """owner-only 替代之后，旧尝试的 EmbeddingRepositoryError 不得标坏 B。"""
    return _owner_only_scenario(
        EmbeddingRepositoryError(
            "unit-only repository unavailable",
            code="EMBEDDING_REPOSITORY_UNAVAILABLE",
            retryable=True,
        ),
        {"marker": "owner-only-b"},
    )


def scenario_owner_only_failure_unclassified():
    """owner-only 替代之后，旧尝试的未分类异常不得标坏 B。"""
    return _owner_only_scenario(
        RuntimeError("unit-only synthetic crash"), {"marker": "owner-only-b"}
    )


def scenario_owner_only_lease_renewal():
    """owner-only 替代之后，旧尝试的租约续期是否仍写 B 的状态（可达写路径）。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    _install_seams(log)
    attempt = embed_module._claim(session, job.id)
    holder = session.get(ImportJob, job.id)
    token = holder.stage_states["embedding"]["attempt_token"]
    replacement = _commit_attempt_b(
        session,
        job.id,
        token=token,
        owner="worker-b",
        progress=0.30,
        stage_outputs={"marker": "owner-only-b"},
    )

    # 真实 monotonic 无法在进程内推进 150 秒，只替换 embed 模块全局的时钟替身，
    # 让节流心跳判定「租约已过半」；续期函数本身仍是真实实现。
    ticks = iter(
        [0.0]
        + [float(embed_module.ATTEMPT_LEASE_SECONDS)] * 4
    )
    real_time = embed_module.time

    class _Clock:
        @staticmethod
        def monotonic():
            return next(ticks)

    embed_module.time = _Clock
    try:
        heartbeat = embed_module._throttled_lease_heartbeat(session, attempt)
        renewed = heartbeat()
    finally:
        embed_module.time = real_time
    cancel_signal = embed_module._cancel_requested(session, attempt)
    observed = _observe(session, store, job.id, None, log)
    observed["renewed"] = renewed
    observed["cancel_signal"] = cancel_signal
    observed["replacement"] = replacement
    return observed


def scenario_failure_commit_window_retry():
    """A 的失败事务已提交之后、dispatcher 收尾之前，另一个 worker 重试并提交 B。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    replacement = {}

    def runner(db, job_id):
        try:
            return run_embedding(
                db,
                job_id,
                client_factory=lambda config: DeterministicEmbeddingClient(
                    config,
                    log=log,
                    error=EmbeddingError(
                        "unit-only upstream timeout",
                        retryable=True,
                        code="EMBEDDING_UPSTREAM_TIMEOUT",
                    ),
                ),
            )
        except ImportStageFailurePersisted:
            # 真实失败已提交（failed + import.embedding_failed）；这里在 typed error
            # 传播、dispatcher 重读之前提交同一阶段的替代尝试 B。
            replacement.update(
                _commit_attempt_b(
                    db,
                    job_id,
                    token="token-b-retry",
                    owner="worker-b-retry",
                    progress=0.10,
                    stage_outputs={"marker": "retry-b"},
                )
            )
            raise

    _install_seams(log)
    dispatcher._RUNNERS["embedding"] = runner
    result = _run(session, job.id)
    observed = _observe(session, store, job.id, result, log)
    observed["replacement"] = replacement
    return observed


def scenario_claim_binding_error():
    """领取时绑定解析失败：持锁写失败，不提交配置快照，不先 rollback 再重领。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    marker = {}

    def unavailable(db, saved_snapshot=None):
        marker["event_index"] = len(session.events)
        raise EmbeddingRepositoryError(
            "unit-only binding unavailable",
            code="EMBEDDING_BINDING_UNAVAILABLE",
            retryable=True,
        )

    _install_seams(log)
    embed_module.resolve_embedding_binding = unavailable
    result = _run(session, job.id)
    events_after_error = list(session.events[marker["event_index"] :])
    observed = _observe(session, store, job.id, result, log)
    observed["events_after_error"] = events_after_error
    return observed


def scenario_generic_importstage_error():
    """普通 ImportStageError 仍走 dispatcher 的通用 unexpected 分支，不被新类型吞掉。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    _install_seams(log)

    def runner(db, job_id):
        raise ImportStageError("UNIT_ONLY_STAGE_ERROR", "unit-only untyped stage failure")

    dispatcher._RUNNERS["embedding"] = runner
    result = _run(session, job.id)
    return _observe(session, store, job.id, result, log)


def scenario_codes_compat():
    """错误类型与 code 兼容性：重复领取、当前尝试失败的类型化收尾。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=_embedding_state(LIVE_TOKEN, LIVE_OWNER),
    )
    _install_seams({"calls": []})
    claim_error = None
    try:
        embed_module._claim(session, job.id)
    except ImportStageError as exc:
        claim_error = {
            "type": type(exc).__name__,
            "code": exc.code,
            "message": exc.safe_message,
            "retryable": exc.retryable,
        }

    store2 = _Store()
    session2 = RecordingSession(store2)
    job2, _candidate2 = _seed(
        store2,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    _install_seams({"calls": []})
    attempt = embed_module._claim(session2, job2.id)
    persisted = embed_module._fail_if_current(
        session2,
        attempt,
        ImportStageError(
            "EMBEDDING_RESPONSE_INVALID", "题目向量数量与候选题不一致", retryable=False
        ),
    )
    job2_after = session2.get(ImportJob, job2.id)
    state2 = dict(job2_after.stage_states["embedding"])
    return {
        "claim_error": claim_error,
        "persisted_type": type(persisted).__name__,
        "persisted_code": persisted.code,
        "persisted_message": persisted.safe_message,
        "persisted_retryable": persisted.retryable,
        "failed_status": job2_after.status.value,
        "failed_error_code": job2_after.error_code,
        "failed_state_status": state2.get("status"),
        "failed_state_retryable": dict(state2.get("error") or {}).get("retryable"),
        "failed_finished_at": state2.get("finished_at") is not None,
        "audits": [audit["action"] for audit in store2.audits],
    }


def scenario_response_invalid_control():
    """真实 _publish 的向量数量校验失败：当前尝试按分类失败可见。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    _install_seams(log, vectors=[[0.5, -0.25], [0.25, 0.5]])
    result = _run(session, job.id)
    return _observe(session, store, job.id, result, log)


def scenario_reopened_claim_control():
    """重开裁剪把 extracting_questions 标 superseded：迟到领取必须安静放弃。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
        extra_states={"extracting_questions": {"status": "superseded"}},
    )
    log = {"calls": []}
    _install_seams(log)
    seeded_states = copy.deepcopy(job.stage_states)
    result = _run(session, job.id)
    observed = _observe(session, store, job.id, result, log)
    observed["seeded_states"] = seeded_states
    return observed


def _persistence_fault_scenario(*, fault, with_replacement):
    """失败持久化本身出错：释放锁后另一 worker 合法领取，dispatcher 再收尾。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    replacement = {}

    def arm_fault():
        holder = session.get(ImportJob, job.id)
        state = dict(holder.stage_states["embedding"])
        # 长模型调用期间租约已过期：B 的合法领取因此不再被 IN_PROGRESS 挡住。
        state["attempt_expires_at"] = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        ).isoformat()
        holder.stage_states = {**holder.stage_states, "embedding": state}
        session.commit()
        if fault == "commit":
            session.fail_failure_commit = RuntimeError("unit-only failure commit error")
        else:
            session.fail_next_scalar = RuntimeError("unit-only failure lock read error")

    def runner(db, job_id):
        try:
            return run_embedding(
                db,
                job_id,
                client_factory=lambda config: DeterministicEmbeddingClient(
                    config,
                    log=log,
                    on_embed=arm_fault,
                    error=EmbeddingError(
                        "unit-only upstream timeout",
                        retryable=True,
                        code="EMBEDDING_UPSTREAM_TIMEOUT",
                    ),
                ),
            )
        except Exception:
            if with_replacement:
                # A 的失败事务没有提交、行锁已释放；B 用真实 _claim 合法接管。
                second = RecordingSession(store)
                attempt_b = embed_module._claim(second, job_id)
                holder_b = second.get(ImportJob, job_id)
                replacement.update(
                    {
                        "embedding_state": copy.deepcopy(
                            holder_b.stage_states["embedding"]
                        ),
                        "stage_outputs": copy.deepcopy(holder_b.stage_outputs),
                        "progress": str(holder_b.progress),
                        "token": attempt_b.token,
                        "owner": attempt_b.owner,
                        "audits": [audit["action"] for audit in store.audits],
                    }
                )
            raise

    _install_seams(log)
    dispatcher._RUNNERS["embedding"] = runner
    result = _run(session, job.id)
    observed = _observe(session, store, job.id, result, log)
    observed["replacement"] = replacement
    observed["fault"] = fault
    return observed


def scenario_persist_failure_commit_error_with_replacement():
    """失败收尾的 commit 抛错 → B 合法领取 → dispatcher 不得毒化 B。"""
    return _persistence_fault_scenario(fault="commit", with_replacement=True)


def scenario_persist_failure_lock_error_with_replacement():
    """失败收尾的加锁重读抛错 → B 合法领取 → dispatcher 不得毒化 B。"""
    return _persistence_fault_scenario(fault="lock", with_replacement=True)


def scenario_persist_failure_commit_error_visible():
    """无替代尝试时，真实持久化故障必须仍可见（不得静默 superseded）。"""
    return _persistence_fault_scenario(fault="commit", with_replacement=False)


def _seed_paper(store, job):
    """忠实造一条 Paper 行：current_result_job_id 指向本任务，供 recovery 断言读取。"""
    paper = Paper()
    paper.id = job.paper_id
    paper.paper_title = "unit-only synthetic paper"
    paper.source_provider = "local_upload"
    paper.source_external_id = None
    paper.canonical_url = None
    paper.content_hash = None
    paper.current_result_job_id = job.id
    paper.created_at = NOW
    paper.updated_at = NOW
    store.put(paper)
    return paper


def _seed_model_binding(store):
    """忠实造 embedding 用途的绑定与控制行，供 recovery 范围的真实加锁读取。"""
    binding = ModelBinding()
    binding.id = SNAPSHOT.binding_id
    binding.purpose = "embedding"
    binding.status = "active"
    binding.provider_id = uuid.uuid4()
    binding.provider_revision_id = SNAPSHOT.provider_revision_id
    binding.config_version = SNAPSHOT.binding_config_version
    binding.embedding_version = SNAPSHOT.embedding_version
    binding.created_at = NOW
    binding.updated_at = NOW
    store.put(binding)
    control = ModelPurposeControl()
    control.purpose = "embedding"
    control.mode = "managed"
    control.generation = 0
    control.corpus_revision = 0
    control.active_binding_id = SNAPSHOT.binding_id
    control.updated_by = None
    control.updated_at = NOW
    store.put(control)
    return binding


class _HeartbeatClient:
    """走真实 run_embedding 的 heartbeat 回调：先提交替代，再续期，再返回向量。"""

    def __init__(self, config, *, log, before_heartbeat, record, vectors=None):
        assert isinstance(config, EmbeddingClientConfig)
        self._log = log
        self._before = before_heartbeat
        self._record = record
        self._vectors = vectors

    async def embed(self, texts, cancel_requested=None, heartbeat=None):
        self._log["calls"].append(len(list(texts)))
        self._before()
        if heartbeat is not None:
            self._record["renewed"] = heartbeat()
        if self._vectors is not None:
            return [list(vector) for vector in self._vectors]
        return [[0.5, -0.25] for _ in texts]


def _lease_heartbeat_scenario(*, rotate_token):
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    record = {}
    replacement = {}

    def before_heartbeat():
        holder = session.get(ImportJob, job.id)
        if rotate_token:
            state = dict(holder.stage_states["embedding"])
            state["attempt_expires_at"] = (
                datetime.now(timezone.utc) - timedelta(seconds=1)
            ).isoformat()
            holder.stage_states = {**holder.stage_states, "embedding": state}
            session.commit()
            second = RecordingSession(store)
            attempt_b = embed_module._claim(second, job.id)
            holder_b = second.get(ImportJob, job.id)
            replacement.update(
                {
                    "embedding_state": copy.deepcopy(holder_b.stage_states["embedding"]),
                    "stage_outputs": copy.deepcopy(holder_b.stage_outputs),
                    "progress": str(holder_b.progress),
                    "token": attempt_b.token,
                    "owner": attempt_b.owner,
                    "audits": [audit["action"] for audit in store.audits],
                }
            )
            return
        token = holder.stage_states["embedding"]["attempt_token"]
        replacement.update(
            _commit_attempt_b(
                session,
                job.id,
                token=token,
                owner="worker-b",
                progress=0.30,
                stage_outputs={"marker": "owner-only-b"},
            )
        )

    _install_seams(log)

    def runner(db, job_id):
        return run_embedding(
            db,
            job_id,
            client_factory=lambda config: _HeartbeatClient(
                config, log=log, before_heartbeat=before_heartbeat, record=record
            ),
        )

    dispatcher._RUNNERS["embedding"] = runner

    ticks = iter([0.0] + [float(embed_module.ATTEMPT_LEASE_SECONDS)] * 4)
    real_time = embed_module.time

    class _Clock:
        @staticmethod
        def monotonic():
            return next(ticks)

    embed_module.time = _Clock
    try:
        result = _run(session, job.id)
    finally:
        embed_module.time = real_time
    observed = _observe(session, store, job.id, result, log)
    observed["renewed"] = record.get("renewed")
    observed["replacement"] = replacement
    return observed


def scenario_owner_only_lease_renewal_via_client():
    """真实 client heartbeat 回调：owner-only 替代后旧尝试续期不得改 B 的租约。"""
    return _lease_heartbeat_scenario(rotate_token=False)


def scenario_lease_renewal_after_token_rotation():
    """对照：B 由真实 _claim 换发新 token 后，旧尝试续期必须返回 False 且不动 B。"""
    return _lease_heartbeat_scenario(rotate_token=True)


def scenario_cancel_during_flight_with_recovery_marker():
    """active recovery marker + 当前 token/owner 的取消分类（真实 recovery helper）。"""
    store = _Store()
    session = RecordingSession(store)
    job, candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    _seed_paper(store, job)
    _seed_model_binding(store)
    holder = session.get(ImportJob, job.id)
    holder.stage_inputs = {"embedding_binding_snapshot": SNAPSHOT.to_stage_state()}
    holder.stage_states = {
        **(holder.stage_states or {}),
        "ai_review_recovery": {
            "operation_id": uuid.uuid4().hex,
            "status": "running",
            "candidate_ids": [str(candidate.id)],
            "input_fingerprint": canonical_hash(holder.stage_inputs),
            "paper_result_job_id": str(job.id),
            "started_at": NOW.isoformat(),
        },
    }
    session.commit()

    log = {"calls": []}

    def cancel():
        current = session.get(ImportJob, job.id)
        current.cancel_requested = True
        session.commit()

    _install_seams(log, on_embed=cancel)
    result = _run(session, job.id)
    observed = _observe(session, store, job.id, result, log)
    observed["recovery_marker"] = copy.deepcopy(
        (session.get(ImportJob, job.id).stage_states or {}).get("ai_review_recovery")
    )
    return observed


# --------------------------------------------------------------------------- #
# 本轮新增：领取失败故障、最终锁故障、续期/只读取消守卫、取消与来源失效并存
# --------------------------------------------------------------------------- #


def _claim_failure_scenario(*, with_replacement):
    """_claim 的提交故障：Pending 收尾不得毒化 B，也不得静默吞掉失败。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    replacement = {}
    session.fail_claim_commit = RuntimeError("unit-only claim commit error")

    def runner(db, job_id):
        try:
            return run_embedding(
                db,
                job_id,
                client_factory=lambda config: DeterministicEmbeddingClient(config, log=log),
            )
        except ImportStageFailurePending:
            if with_replacement:
                # A 的领取事务未提交、行锁已释放；B 用真实 _claim 合法领取。
                second = RecordingSession(store)
                attempt_b = embed_module._claim(second, job_id)
                holder_b = second.get(ImportJob, job_id)
                replacement.update(
                    {
                        "embedding_state": copy.deepcopy(
                            holder_b.stage_states["embedding"]
                        ),
                        "stage_outputs": copy.deepcopy(holder_b.stage_outputs),
                        "progress": str(holder_b.progress),
                        "token": attempt_b.token,
                        "owner": attempt_b.owner,
                        "audits": [audit["action"] for audit in store.audits],
                    }
                )
            raise

    _install_seams(log)
    dispatcher._RUNNERS["embedding"] = runner
    try:
        result = _run(session, job.id)
        raised = None
    except Exception as exc:  # noqa: BLE001 - 记录逃逸类型，不吞
        result = None
        raised = f"{type(exc).__name__}: {exc}"
    observed = _observe(session, store, job.id, result, log)
    observed["replacement"] = replacement
    observed["raised"] = raised
    return observed


def scenario_claim_failure_commit_error_with_replacement():
    """领取提交故障 → B 真实接管 → dispatcher 不得改写 B。"""
    return _claim_failure_scenario(with_replacement=True)


def scenario_claim_failure_commit_error_visible():
    """无 B 时领取提交故障仍必须可见（原 RuntimeError，不是 Pending 类型）。"""
    return _claim_failure_scenario(with_replacement=False)


def scenario_claim_failure_flush_error_visible():
    """领取失败路径的 flush 故障：取消仍须以 EMBEDDING_CANCELLED 可见收尾。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    session.fail_flush = RuntimeError("unit-only claim flush error")

    def runner(db, job_id):
        # 调度器的早退取消检查已经通过；取消在进入 runner 后、_claim 之前到达。
        holder = db.get(ImportJob, job_id)
        holder.cancel_requested = True
        db.commit()
        return run_embedding(
            db,
            job_id,
            client_factory=lambda config: DeterministicEmbeddingClient(config, log=log),
        )

    _install_seams(log)
    dispatcher._RUNNERS["embedding"] = runner
    try:
        result = _run(session, job.id)
        raised = None
    except Exception as exc:  # noqa: BLE001
        result = None
        raised = f"{type(exc).__name__}: {exc}"
    observed = _observe(session, store, job.id, result, log)
    observed["raised"] = raised
    return observed


def scenario_pending_lock_failure_with_replacement():
    """失败收尾加锁读失败 → Pending；最终 lock 再次失败时不得凭 same-stage/running 写 B。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    replacement = {}

    def expire():
        holder = session.get(ImportJob, job.id)
        state = dict(holder.stage_states["embedding"])
        state["attempt_expires_at"] = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        ).isoformat()
        holder.stage_states = {**holder.stage_states, "embedding": state}
        session.commit()
        # 前一次失败收尾的加锁读与 dispatcher 最终加锁读各失败一次。
        session.fail_scalar_queue = [
            RuntimeError("unit-only failure lock read error"),
            RuntimeError("unit-only final lock read error"),
        ]

    def runner(db, job_id):
        try:
            return run_embedding(
                db,
                job_id,
                client_factory=lambda config: DeterministicEmbeddingClient(
                    config,
                    log=log,
                    on_embed=expire,
                    error=EmbeddingError(
                        "unit-only upstream timeout",
                        retryable=True,
                        code="EMBEDDING_UPSTREAM_TIMEOUT",
                    ),
                ),
            )
        except ImportStageFailurePending:
            second = RecordingSession(store)
            attempt_b = embed_module._claim(second, job_id)
            holder_b = second.get(ImportJob, job_id)
            replacement.update(
                {
                    "embedding_state": copy.deepcopy(holder_b.stage_states["embedding"]),
                    "stage_outputs": copy.deepcopy(holder_b.stage_outputs),
                    "progress": str(holder_b.progress),
                    "token": attempt_b.token,
                    "owner": attempt_b.owner,
                    "audits": [audit["action"] for audit in store.audits],
                }
            )
            raise

    _install_seams(log)
    dispatcher._RUNNERS["embedding"] = runner
    try:
        result = _run(session, job.id)
        raised = None
    except Exception as exc:  # noqa: BLE001
        result = None
        raised = f"{type(exc).__name__}: {exc}"
    observed = _observe(session, store, job.id, result, log)
    observed["replacement"] = replacement
    observed["raised"] = raised
    return observed


def _renew_guard_scenario(kind):
    """真实 _claim 领 A 后提交变体 B，再调真实 renew / _cancel_requested。"""
    store = _Store()
    session = RecordingSession(store)
    job, _candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    log = {"calls": []}
    _install_seams(log)
    attempt = embed_module._claim(session, job.id)
    holder = session.get(ImportJob, job.id)
    states = dict(holder.stage_states or {})
    state = dict(states["embedding"])
    if kind == "successor_stage":
        state.update({"status": "succeeded", "progress": 1.0, "finished_at": NOW.isoformat()})
        holder.current_stage = ImportJobStage.deduplicating
    elif kind == "job_failed":
        state.update(
            {
                "status": "failed",
                "error": {"code": "EMBEDDING_FAILED", "safe_message": "unit-only", "retryable": False},
            }
        )
        holder.status = ImportJobStatus.failed
        holder.error_code = "EMBEDDING_FAILED"
    elif kind == "owner_mismatch":
        state["attempt_owner"] = "worker-b"
    elif kind == "reopened":
        states["extracting_questions"] = {"status": "superseded"}
    else:  # pragma: no cover - 明确失败
        raise AssertionError(f"unknown guard kind: {kind}")
    states["embedding"] = state
    holder.stage_states = states
    session.commit()
    before = copy.deepcopy(
        (session.get(ImportJob, job.id).stage_states or {}).get("embedding")
    )
    renewed = embed_module.renew_embedding_lease(session, attempt)
    cancel_signal = embed_module._cancel_requested(session, attempt)
    after = copy.deepcopy(
        (session.get(ImportJob, job.id).stage_states or {}).get("embedding")
    )
    return {
        "kind": kind,
        "renewed": renewed,
        "cancel_signal": cancel_signal,
        "before": before,
        "after": after,
        "token": attempt.token,
        "owner": attempt.owner,
        "audits": [audit["action"] for audit in store.audits],
        "commits": store.commits,
    }


def scenario_renew_guard_successor_stage():
    return _renew_guard_scenario("successor_stage")


def scenario_renew_guard_job_failed():
    return _renew_guard_scenario("job_failed")


def scenario_renew_guard_owner_mismatch():
    return _renew_guard_scenario("owner_mismatch")


def scenario_renew_guard_reopened():
    return _renew_guard_scenario("reopened")


def _cancel_with_invalid_recovery_scenario(kind):
    """active marker + 取消同时存在：真正的来源/候选失效必须先于取消分类。"""
    store = _Store()
    session = RecordingSession(store)
    job, candidate = _seed(
        store,
        status=ImportJobStatus.running,
        stage=ImportJobStage.embedding,
        embedding_state=None,
    )
    _seed_paper(store, job)
    _seed_model_binding(store)
    holder = session.get(ImportJob, job.id)
    holder.stage_inputs = {"embedding_binding_snapshot": SNAPSHOT.to_stage_state()}
    marker = {
        "operation_id": uuid.uuid4().hex,
        "status": "running",
        "candidate_ids": [str(candidate.id)],
        "input_fingerprint": canonical_hash(holder.stage_inputs),
        "paper_result_job_id": str(job.id),
        "started_at": NOW.isoformat(),
    }
    if kind == "hash":
        marker["input_fingerprint"] = "0" * 64
    elif kind == "candidates":
        marker["candidate_ids"] = [str(uuid.uuid4())]
    else:  # pragma: no cover
        raise AssertionError(f"unknown invalidation: {kind}")
    holder.stage_states = {**(holder.stage_states or {}), "ai_review_recovery": marker}
    session.commit()

    log = {"calls": []}
    _install_seams(log)

    def runner(db, job_id):
        # 取消在调度器早退检查之后、_claim 之前到达，与来源失效同时存在。
        holder = db.get(ImportJob, job_id)
        holder.cancel_requested = True
        db.commit()
        return run_embedding(
            db,
            job_id,
            client_factory=lambda config: DeterministicEmbeddingClient(config, log=log),
        )

    dispatcher._RUNNERS["embedding"] = runner
    result = _run(session, job.id)
    observed = _observe(session, store, job.id, result, log)
    observed["invalidation"] = kind
    return observed


def scenario_cancel_with_invalid_recovery_hash():
    return _cancel_with_invalid_recovery_scenario("hash")


def scenario_cancel_with_invalid_recovery_candidates():
    return _cancel_with_invalid_recovery_scenario("candidates")



SCENARIOS = {
    "baseline": scenario_baseline,
    "duplicate_dispatch": scenario_duplicate_dispatch,
    "stale_publish_vs_replacement": scenario_stale_publish_vs_replacement,
    "model_error_control": scenario_model_error_control,
    "unclassified_error_control": scenario_unclassified_error_control,
    "cancel_during_flight": scenario_cancel_during_flight,
    "terminal_job": scenario_terminal_job,
    "successor_stage_advanced": scenario_successor_stage_advanced,
    "owner_only_publish": scenario_owner_only_publish,
    "owner_only_failure_importstage": scenario_owner_only_failure_importstage,
    "owner_only_failure_embedding": scenario_owner_only_failure_embedding,
    "owner_only_failure_repository": scenario_owner_only_failure_repository,
    "owner_only_failure_unclassified": scenario_owner_only_failure_unclassified,
    "owner_only_lease_renewal": scenario_owner_only_lease_renewal,
    "failure_commit_window_retry": scenario_failure_commit_window_retry,
    "claim_binding_error": scenario_claim_binding_error,
    "generic_importstage_error": scenario_generic_importstage_error,
    "codes_compat": scenario_codes_compat,
    "response_invalid_control": scenario_response_invalid_control,
    "reopened_claim_control": scenario_reopened_claim_control,
    "persist_failure_commit_error_with_replacement": (
        scenario_persist_failure_commit_error_with_replacement
    ),
    "persist_failure_lock_error_with_replacement": (
        scenario_persist_failure_lock_error_with_replacement
    ),
    "persist_failure_commit_error_visible": (
        scenario_persist_failure_commit_error_visible
    ),
    "owner_only_lease_renewal_via_client": (
        scenario_owner_only_lease_renewal_via_client
    ),
    "lease_renewal_after_token_rotation": (
        scenario_lease_renewal_after_token_rotation
    ),
    "cancel_during_flight_with_recovery_marker": (
        scenario_cancel_during_flight_with_recovery_marker
    ),
    "claim_failure_commit_error_with_replacement": (
        scenario_claim_failure_commit_error_with_replacement
    ),
    "claim_failure_commit_error_visible": (
        scenario_claim_failure_commit_error_visible
    ),
    "claim_failure_flush_error_visible": (
        scenario_claim_failure_flush_error_visible
    ),
    "pending_lock_failure_with_replacement": (
        scenario_pending_lock_failure_with_replacement
    ),
    "renew_guard_successor_stage": scenario_renew_guard_successor_stage,
    "renew_guard_job_failed": scenario_renew_guard_job_failed,
    "renew_guard_owner_mismatch": scenario_renew_guard_owner_mismatch,
    "renew_guard_reopened": scenario_renew_guard_reopened,
    "cancel_with_invalid_recovery_hash": scenario_cancel_with_invalid_recovery_hash,
    "cancel_with_invalid_recovery_candidates": (
        scenario_cancel_with_invalid_recovery_candidates
    ),
}


def _provenance():
    """记录从仓库 backend 正常导入的模块与关键 callable 的类型身份。"""
    return {
        "backend": BACKEND,
        "modules": {
            "embed": {"file": embed_module.__file__},
            "dispatcher": {"file": dispatcher.__file__},
            "prepare_pdf": {"file": prepare_pdf_module.__file__},
            "ai_review_recovery": {"file": ai_review_recovery_module.__file__},
        },
        "types": {
            "runner_is_run_embedding": (
                dispatcher._RUNNERS.get("embedding") is embed_module.run_embedding
            ),
            "error_type_shared": (
                embed_module.ImportStageError is prepare_pdf_module.ImportStageError
            ),
            "failure_type_shared": (
                dispatcher.ImportStageFailurePersisted
                is prepare_pdf_module.ImportStageFailurePersisted
            ),
            "pending_type_shared": (
                dispatcher.ImportStageFailurePending
                is prepare_pdf_module.ImportStageFailurePending
            ),
            "recovery_shared": (
                embed_module.assert_recovery_current_sync
                is ai_review_recovery_module.assert_recovery_current_sync
                is inspect.getclosurevars(dispatcher.lock_embedding_failure_job).globals["assert_recovery_current_sync"]
            ),
            "lock_helper_shared": (
                dispatcher.lock_embedding_failure_job
                is embed_module.lock_embedding_failure_job
            ),
            "failure_persisted_mro": [
                cls.__name__ for cls in ImportStageFailurePersisted.__mro__
            ],
            "superseded_mro": [cls.__name__ for cls in ImportStageSuperseded.__mro__],
        },
    }


def _reset_state() -> None:
    embed_module.active_embedding_snapshot = _ORIGINAL_SEAMS["active_embedding_snapshot"]
    embed_module.resolve_embedding_binding = _ORIGINAL_SEAMS["resolve_embedding_binding"]
    embed_module.upsert_candidate_embeddings = _ORIGINAL_SEAMS["upsert_candidate_embeddings"]
    embed_module.run_embedding = _ORIGINAL_SEAMS["run_embedding"]
    embed_module.time = _ORIGINAL_SEAMS["embed_time"]
    dispatcher._RUNNERS["embedding"] = _ORIGINAL_SEAMS["runner_embedding"]
    dispatcher._fail_unexpected = _ORIGINAL_SEAMS["fail_unexpected"]
    UPSSERTS.clear()
    os.environ.clear()
    os.environ.update(_BASE_ENV)
    os.chdir(_BASE_CWD)


def _execute_scenario(name: str) -> dict:
    scenario = SCENARIOS[name]
    stderr_buffer = io.StringIO()
    _reset_state()
    try:
        provenance = _provenance()
        with contextlib.redirect_stderr(stderr_buffer):
            observed = scenario()
        return {
            "ok": True,
            "scenario": name,
            "guards": {
                "audit_hook": "socket/subprocess/filesystem-write forbidden",
                "session": "RecordingSession (explicit commit snapshot, no database)",
                "module_loading": "normal package import from repository backend",
            },
            "provenance": provenance,
            "observed": observed,
            "stderr": stderr_buffer.getvalue(),
        }
    except Exception:
        return {
            "ok": False,
            "scenario": name,
            "error": traceback.format_exc(),
            "stderr": stderr_buffer.getvalue(),
        }
    finally:
        _reset_state()


def main(argv):
    if len(argv) >= 3 and argv[1] == "--batch":
        payload = {
            "batch": True,
            "results": {name: _execute_scenario(name) for name in argv[2:]},
        }
    else:
        payload = _execute_scenario(argv[1])
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
