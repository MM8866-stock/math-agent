"""阶段 3 & 4：SSOT 查询谓词、数据库不变量对齐与状态机交叉矩阵离线单测。

不依赖外部数据库（``pytest --noconftest`` 兼容），验证：
1. DB 部分唯一索引与检查约束的真实谓词求值与 ``status_contracts`` / ``query_contracts`` 同步；
2. ``active_candidate_clause``（正向与 ``history=True`` 取反）与 ``is_active_candidate`` 在 6×5 矩阵上完全一致；
3. ``active_import_job_clause`` 与 ``superseding_newer_import_job_clause`` 在全状态、时序平局与跨卷隔离上真实执行求值；
4. ``cancel_job`` 与 ``retry_job`` 在全部 8 种 ``ImportJobStatus`` 上的终态幂等（不回填 trace）与重试准入；
5. ``revoke_content_approval``（含正文修订后的哈希更新）、``approval_blockers`` 与 ``_has_current_human_decision`` 矩阵。
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    create_engine,
    select,
    text,
)
from sqlalchemy.dialects import postgresql, sqlite

from app.api.dependencies import Identity, UserRole
from app.models.import_job import ImportJob, ImportJobStage, ImportJobStatus, ImportJobType
from app.models.question_candidate import CandidateStatus, QuestionCandidate
from app.services.imports.control import cancel_job, retry_job
from app.services.imports.query_contracts import (
    SUPERSEDED_SOURCE_ORDER_BASE,
    active_candidate_clause,
    active_import_job_clause,
    superseding_newer_import_job_clause,
)
from app.services.imports.stages.embed import _TERMINAL_JOB_STATUSES
from app.services.imports.stages.route import _has_current_human_decision
from app.services.imports.status_contracts import (
    ACTIVE_IMPORT_JOB_STATUSES,
    SUPERSEDING_IMPORT_JOB_STATUSES,
    TERMINAL_IMPORT_JOB_STATUSES,
)
from app.services.questions.paper_review import candidates_statement
from app.services.questions.source_review import (
    approval_blockers,
    content_hash_of,
    is_active_candidate,
    revoke_content_approval,
)
from app.utils.errors import BusinessError, ErrorCode

_BUNDLE_HASH = "a" * 64


# ---------------------------------------------------------------------------
# 1. DB 约束 / 索引真实谓词求值与 SSOT 契约对齐
# ---------------------------------------------------------------------------


def test_partial_unique_index_matches_active_import_job_statuses() -> None:
    """实际求值部分唯一索引 uq_import_jobs_one_running_per_paper 的 WHERE 谓词，确保命中集精确等于 ACTIVE_IMPORT_JOB_STATUSES。"""
    index = next(
        (idx for idx in ImportJob.__table__.indexes if idx.name == "uq_import_jobs_one_running_per_paper"),
        None,
    )
    assert index is not None, "Missing partial unique index uq_import_jobs_one_running_per_paper"
    assert index.unique is True
    assert [col.name for col in index.columns] == ["paper_id"]
    where_clause = index.dialect_options["postgresql"].get("where")
    assert where_clause is not None

    engine = create_engine("sqlite:///:memory:")
    meta = MetaData()
    tbl = Table(
        "import_jobs",
        meta,
        Column("id", Integer, primary_key=True),
        Column("status", String(32), nullable=False),
    )
    meta.create_all(engine)
    where_sql = str(where_clause)
    with engine.begin() as conn:
        for idx_no, status in enumerate(ImportJobStatus, start=1):
            conn.execute(tbl.insert().values(id=idx_no, status=status.value))
        matched = {
            row[0]
            for row in conn.execute(select(tbl.c.status).where(text(where_sql))).fetchall()
        }
    expected = {status.value for status in ACTIVE_IMPORT_JOB_STATUSES}
    assert matched == expected


def test_question_candidate_constraints_align_with_active_predicate() -> None:
    """验证唯一约束列名以及 source_order > 0 检查约束的真实布尔求值结果。"""
    unique = next(
        (
            c
            for c in QuestionCandidate.__table__.constraints
            if isinstance(c, UniqueConstraint) and c.name == "uq_question_candidates_job_source_order"
        ),
        None,
    )
    assert unique is not None
    assert [col.name for col in unique.columns] == ["import_job_id", "source_order"]

    check_constraints = [
        c for c in QuestionCandidate.__table__.constraints if isinstance(c, CheckConstraint)
    ]
    assert check_constraints, "Missing CheckConstraint on question_candidates"

    engine = create_engine("sqlite:///:memory:")
    meta = MetaData()
    tbl = Table(
        "question_candidates",
        meta,
        Column("id", Integer, primary_key=True),
        Column("source_order", Integer, nullable=False),
    )
    meta.create_all(engine)

    positive_enforced = False
    with engine.begin() as conn:
        conn.execute(tbl.insert().values(id=1, source_order=-1))
        conn.execute(tbl.insert().values(id=2, source_order=0))
        conn.execute(tbl.insert().values(id=3, source_order=1))
        for constraint in check_constraints:
            sql_expr = str(constraint.sqltext)
            if "source_order" not in sql_expr:
                continue
            passed_orders = {
                row[0]
                for row in conn.execute(select(tbl.c.source_order).where(text(sql_expr))).fetchall()
            }
            if passed_orders == {1}:
                positive_enforced = True
                break
    assert positive_enforced is True, "No CheckConstraint strictly enforces source_order > 0"


def test_embed_terminal_statuses_derived_from_ssot() -> None:
    """embed 阶段的不可改写终态集合应精确等于 TERMINAL_IMPORT_JOB_STATUSES - {failed}。"""
    assert _TERMINAL_JOB_STATUSES == TERMINAL_IMPORT_JOB_STATUSES - {ImportJobStatus.failed}
    assert ImportJobStatus.result_deleted in _TERMINAL_JOB_STATUSES
    assert ImportJobStatus.skipped_duplicate in _TERMINAL_JOB_STATUSES
    assert ImportJobStatus.failed not in _TERMINAL_JOB_STATUSES


def test_paper_review_candidates_statement_uses_active_and_history_predicates() -> None:
    """paper_review.candidates_statement 的正向与 history=True 路径分别绑定 active_candidate_clause 及其取反。"""
    admin = Identity(user_id=uuid.uuid4(), role=UserRole.admin)
    paper_id = uuid.uuid4()
    dialect = postgresql.dialect()

    active_sql = str(
        candidates_statement(admin, paper_id, history=False).compile(
            dialect=dialect, compile_kwargs={"literal_binds": True}
        )
    )
    history_sql = str(
        candidates_statement(admin, paper_id, history=True).compile(
            dialect=dialect, compile_kwargs={"literal_binds": True}
        )
    )
    expected_active = str(
        active_candidate_clause().compile(dialect=dialect, compile_kwargs={"literal_binds": True})
    )
    expected_history = str(
        (~active_candidate_clause()).compile(dialect=dialect, compile_kwargs={"literal_binds": True})
    )
    assert expected_active in active_sql
    assert expected_history in history_sql


# ---------------------------------------------------------------------------
# 2. active_candidate_clause（正向 & 取反 history=True）与 is_active_candidate 6×5 矩阵
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", list(CandidateStatus))
@pytest.mark.parametrize(
    "source_order",
    [
        0,
        1,
        SUPERSEDED_SOURCE_ORDER_BASE - 1,
        SUPERSEDED_SOURCE_ORDER_BASE,
        SUPERSEDED_SOURCE_ORDER_BASE + 1,
    ],
)
def test_active_candidate_sql_and_python_parity_matrix(
    status: CandidateStatus,
    source_order: int,
) -> None:
    """正向谓词与 history=True 取反谓词在真实 SQLite 执行下均与 is_active_candidate 100% 同构。"""
    candidate = SimpleNamespace(status=status, source_order=source_order)
    py_active = is_active_candidate(candidate)

    engine = create_engine("sqlite:///:memory:")
    meta = MetaData()
    tbl = Table(
        "question_candidates",
        meta,
        Column("id", Integer, primary_key=True),
        Column("status", String(32), nullable=False),
        Column("source_order", Integer, nullable=False),
    )
    meta.create_all(engine)
    active_where = str(
        active_candidate_clause().compile(
            dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    history_where = str(
        (~active_candidate_clause()).compile(
            dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    with engine.begin() as conn:
        conn.execute(tbl.insert().values(id=1, status=status.value, source_order=source_order))
        active_rows = conn.execute(select(tbl.c.id).where(text(active_where))).fetchall()
        history_rows = conn.execute(select(tbl.c.id).where(text(history_where))).fetchall()
    sql_active = len(active_rows) == 1
    sql_history = len(history_rows) == 1
    assert sql_active is py_active
    assert sql_history is (not py_active)
    expected = status is not CandidateStatus.superseded and 0 < source_order < SUPERSEDED_SOURCE_ORDER_BASE
    assert py_active is expected


# ---------------------------------------------------------------------------
# 3. active_import_job_clause & superseding_newer_import_job_clause 矩阵
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", list(ImportJobStatus))
def test_active_import_job_clause_matrix(status: ImportJobStatus) -> None:
    """在内存 SQLite 上真实执行 active_import_job_clause，防止 IN/NOT IN 反转漏检。"""
    engine = create_engine("sqlite:///:memory:")
    meta = MetaData()
    tbl = Table(
        "import_jobs",
        meta,
        Column("id", Integer, primary_key=True),
        Column("status", String(32), nullable=False),
    )
    meta.create_all(engine)
    where_sql = str(
        active_import_job_clause().compile(
            dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    with engine.begin() as conn:
        conn.execute(tbl.insert().values(id=1, status=status.value))
        hit = conn.execute(select(tbl.c.id).where(text(where_sql))).scalar_one_or_none() is not None
    assert hit is (status in ACTIVE_IMPORT_JOB_STATUSES)


@pytest.mark.parametrize("other_status", list(ImportJobStatus))
@pytest.mark.parametrize(
    "relation",
    [
        "older_time",
        "same_time_smaller_id",
        "same_job",
        "same_time_larger_id",
        "newer_time",
        "newer_other_paper",
    ],
)
def test_superseding_newer_import_job_clause_matrix(
    other_status: ImportJobStatus,
    relation: str,
) -> None:
    """验证 8 种任务状态 × 6 种时序/ID/跨卷关系的取代判定矩阵（含 skipped_duplicate 豁免、平局破平与跨卷隔离）。"""
    paper_id = uuid.uuid4()
    other_paper_id = uuid.uuid4()
    base_time = datetime(2026, 10, 9, 12, 0, 0, tzinfo=timezone.utc)
    base_id = uuid.UUID("00000000-0000-0000-0000-000000000005")
    smaller_id = uuid.UUID("00000000-0000-0000-0000-000000000004")
    larger_id = uuid.UUID("00000000-0000-0000-0000-000000000006")

    current_job = SimpleNamespace(id=base_id, paper_id=paper_id, created_at=base_time)

    other_time = {
        "older_time": base_time - timedelta(seconds=1),
        "same_time_smaller_id": base_time,
        "same_job": base_time,
        "same_time_larger_id": base_time,
        "newer_time": base_time + timedelta(seconds=1),
        "newer_other_paper": base_time + timedelta(seconds=10),
    }[relation]
    other_id = {
        "older_time": larger_id,
        "same_time_smaller_id": smaller_id,
        "same_job": base_id,
        "same_time_larger_id": larger_id,
        "newer_time": smaller_id,
        "newer_other_paper": larger_id,
    }[relation]
    row_paper_id = other_paper_id if relation == "newer_other_paper" else paper_id

    engine = create_engine("sqlite:///:memory:")
    meta = MetaData()
    tbl = Table(
        "import_jobs",
        meta,
        Column("id", String(36), primary_key=True),
        Column("paper_id", String(36), nullable=False),
        Column("status", String(32), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
    )
    meta.create_all(engine)

    clause = superseding_newer_import_job_clause(current_job)  # type: ignore[arg-type]
    # 1. 验证 PostgreSQL 编译结果包含/排除了精确的状态集合
    pg_literal = str(
        clause.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    assert "'skipped_duplicate'" not in pg_literal
    for s in SUPERSEDING_IMPORT_JOB_STATUSES:
        assert f"'{s.value}'" in pg_literal

    # 2. 用 SQLite 方言直接编译生产谓词并在内存表执行，验证 8×6 状态/时序/UUID 破平/跨卷隔离矩阵
    sqlite_compiled = clause.compile(
        dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}
    )
    sqlite_where = str(sqlite_compiled)
    for raw_uuid in (paper_id, base_id):
        sqlite_where = sqlite_where.replace(f"'{raw_uuid.hex}'", f"'{raw_uuid}'")

    with engine.begin() as conn:
        conn.execute(
            tbl.insert().values(
                id=str(other_id),
                paper_id=str(row_paper_id),
                status=other_status.value,
                created_at=other_time,
            )
        )
        hit = conn.execute(select(tbl.c.id).where(text(sqlite_where))).scalar_one_or_none() is not None

    is_same_paper_newer = relation in {"same_time_larger_id", "newer_time"}
    expected_supersede = is_same_paper_newer and (other_status in SUPERSEDING_IMPORT_JOB_STATUSES)
    assert hit is expected_supersede


# ---------------------------------------------------------------------------
# 4. cancel_job & retry_job 全枚举状态矩阵（含 result_deleted 回归与无副作用校验）
# ---------------------------------------------------------------------------


class _FakeControlDb:
    def __init__(self, job: SimpleNamespace) -> None:
        self._job = job
        self.added: list[object] = []
        self.committed = False
        self.run_sync_calls = 0
        self._scalar_calls = 0

    async def scalar(self, _stmt):
        self._scalar_calls += 1
        # 第一次 scalar 取 ImportJob；后续在 retry_job 中查询 ImportBatchItem 时返回 None（非 manifest 批次）
        if self._scalar_calls == 1:
            return self._job
        return None

    async def run_sync(self, _fn):
        self.run_sync_calls += 1
        return "trace-test-123"

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.committed = True


@pytest.mark.parametrize("status", list(ImportJobStatus))
def test_cancel_job_state_transition_matrix(status: ImportJobStatus) -> None:
    """所有终态（含 result_deleted）原样返回、不触发 trace 回填写库、不写审计；awaiting_region_review 立即取消；queued/running 仅标记请求。"""
    job = SimpleNamespace(
        id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        batch_id=uuid.uuid4(),
        status=status,
        cancel_requested=False,
        finished_at=None,
        trace_id=None,
    )
    db = _FakeControlDb(job)
    admin = Identity(user_id=uuid.uuid4(), role=UserRole.admin)

    returned = asyncio.run(cancel_job(db, job_id=job.id, identity=admin))
    assert returned is job

    if status in TERMINAL_IMPORT_JOB_STATUSES:
        assert job.status is status
        assert job.cancel_requested is False
        assert job.finished_at is None
        assert job.trace_id is None
        assert db.run_sync_calls == 0
        assert db.committed is False
        assert db.added == []
    elif status is ImportJobStatus.awaiting_region_review:
        assert job.status is ImportJobStatus.cancelled
        assert job.cancel_requested is True
        assert job.finished_at is not None
        assert db.run_sync_calls == 1
        assert db.committed is True
        assert len(db.added) == 1
        assert getattr(db.added[0], "action") == "import.cancelled"
    else:
        assert status in {ImportJobStatus.queued, ImportJobStatus.running}
        assert job.status is status
        assert job.cancel_requested is True
        assert job.finished_at is None
        assert db.run_sync_calls == 1
        assert db.committed is True
        assert len(db.added) == 1
        assert getattr(db.added[0], "action") == "import.cancel_requested"


@pytest.mark.parametrize("status", list(ImportJobStatus))
def test_retry_job_admission_matrix(status: ImportJobStatus) -> None:
    """retry_job 仅允许 failed 状态任务重新排队，其余所有状态（含 cancelled/result_deleted/skipped_duplicate）均拒绝并保持原状。"""
    original_finished_at = datetime(2026, 10, 9, 12, 0, 0, tzinfo=timezone.utc)
    job = SimpleNamespace(
        id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        batch_id=uuid.uuid4(),
        job_type=ImportJobType.initial_import,
        status=status,
        current_stage=ImportJobStage.embedding,
        stage_inputs={"pipeline_version": "mineru-region-v1"},
        stage_states={},
        cancel_requested=True,
        retry_count=1,
        finished_at=original_finished_at,
        celery_task_id="old-task",
        error_code="EMBEDDING_FAILED",
        error_detail={"message": "boom"},
    )
    db = _FakeControlDb(job)
    admin = Identity(user_id=uuid.uuid4(), role=UserRole.admin)

    if status is ImportJobStatus.failed:
        returned = asyncio.run(retry_job(db, job_id=job.id, identity=admin))
        assert returned is job
        assert job.status is ImportJobStatus.queued
        assert job.cancel_requested is False
        assert job.retry_count == 2
        assert job.finished_at is None
        assert job.celery_task_id is None
        assert job.error_code is None
        assert job.error_detail is None
        assert db.committed is True
        assert len(db.added) == 1
        assert getattr(db.added[0], "action") == "import.retry_requested"
    else:
        with pytest.raises(BusinessError) as exc_info:
            asyncio.run(retry_job(db, job_id=job.id, identity=admin))
        assert exc_info.value.code is ErrorCode.TASK_NOT_RETRYABLE
        assert job.status is status
        assert job.retry_count == 1
        assert job.finished_at == original_finished_at
        assert db.committed is False
        assert db.added == []


# ---------------------------------------------------------------------------
# 5. revoke_content_approval & approval_blockers & _has_current_human_decision 矩阵
# ---------------------------------------------------------------------------


def _make_candidate(
    *,
    status: CandidateStatus = CandidateStatus.approved,
    stem_text: str = "已知 $x > 0$，求 $x + \\frac{1}{x}$ 的最小值。",
    options_json: list[dict] | None = None,
    figures: list[dict] | None = None,
    problems: list[str] | None = None,
    ai_review: dict | None = None,
    pipeline_version: str = "mineru-region-v1",
    source_type: str | None = None,
    figure_refs: list[dict] | None = None,
    version: int = 2,
) -> SimpleNamespace:
    evidence: dict[str, object] = {
        "pipeline_version": pipeline_version,
        "bundle_hash": _BUNDLE_HASH,
        "problems": list(problems or []),
    }
    if source_type is not None:
        evidence["source_type"] = source_type
    if figure_refs is not None:
        evidence["figure_refs"] = figure_refs
    if ai_review is not None:
        evidence["ai_review"] = ai_review

    cand = SimpleNamespace(
        id=uuid.uuid4(),
        status=status,
        version=version,
        question_type=SimpleNamespace(value="calculation"),
        stem_text=stem_text,
        options_json=options_json,
        answer_text="2",
        solution_text="由基本不等式得最小值 2。",
        notes_text=None,
        formulas=[],
        figures=figures or [],
        split_evidence=evidence,
        hard_gate_failed=False,
        reviewed_by=uuid.uuid4(),
        reviewed_at=datetime.now(timezone.utc),
        duplicate_of_question_id=uuid.uuid4(),
        duplicate_similarity=0.95,
        duplicate_evidence={"reason": "similar"},
        embedding_status="succeeded",
        embedding_trace_id=None,
    )
    cand.split_evidence["content_hash"] = content_hash_of(cand)
    return cand


@pytest.mark.parametrize(
    ("initial_status", "expected_status"),
    [
        (CandidateStatus.approved, CandidateStatus.review_required),
        (CandidateStatus.duplicate, CandidateStatus.review_required),
        (CandidateStatus.review_required, CandidateStatus.review_required),
        (CandidateStatus.rejected, CandidateStatus.rejected),
    ],
)
def test_revoke_content_approval_status_and_metadata_matrix(
    initial_status: CandidateStatus,
    expected_status: CandidateStatus,
) -> None:
    """内容修订后：重算并写回新 content_hash，approved/duplicate 退回 review_required，清除批准与去重证据，AI 审核标 stale。"""
    cand = _make_candidate(
        status=initial_status,
        ai_review={"schema_version": "ai-review-v6", "status": "passed", "content_hash": "0" * 64},
    )
    old_hash = cand.split_evidence["content_hash"]
    cand.split_evidence["human_approval"] = {"decision": "approve"}
    cand.split_evidence["system_approval"] = {"decision": "approve"}
    cand.split_evidence["published_question_id"] = str(uuid.uuid4())

    # 真实模拟正文修订，确保 revoke_content_approval 重新计算并覆盖旧 content_hash
    cand.stem_text = "已知 $x > 0$，求 $x + \\frac{4}{x}$ 的最小值。"
    changed = revoke_content_approval(cand)
    assert changed is True
    assert cand.status is expected_status
    assert cand.reviewed_by is None
    assert cand.reviewed_at is None
    assert cand.duplicate_of_question_id is None
    assert cand.duplicate_similarity is None
    assert cand.duplicate_evidence is None
    assert cand.embedding_status == "stale"

    ev = cand.split_evidence
    assert ev["human_content_edited"] is True
    assert "human_approval" not in ev
    assert "system_approval" not in ev
    assert "published_question_id" not in ev
    assert ev["ai_review"]["status"] == "stale"
    assert ev["ai_review"]["stale_reason"] == "content_changed"
    assert ev["content_hash"] != old_hash
    assert ev["content_hash"] == content_hash_of(cand)


def test_revoke_content_approval_tracks_missing_stem_and_figure_problems() -> None:
    """清空题干或丢失配图引用时补写对应 problem 且置 hard_gate_failed=True；恢复后自动清除。"""
    art_id = str(uuid.uuid4())
    cand = _make_candidate(
        stem_text="",
        figures=[],
        figure_refs=[{"artifact_id": art_id, "source_part_id": "p1"}],
    )
    revoke_content_approval(cand)
    assert "missing_stem" in cand.split_evidence["problems"]
    assert "figure_asset_missing" in cand.split_evidence["problems"]
    assert cand.hard_gate_failed is True

    cand.stem_text = "补充后的完整题干"
    cand.figures = [{"artifact_id": art_id, "path": f"/api/v1/x/{art_id}", "role": "stem"}]
    revoke_content_approval(cand)
    assert "missing_stem" not in cand.split_evidence["problems"]
    assert "figure_asset_missing" not in cand.split_evidence["problems"]
    assert cand.hard_gate_failed is False


@pytest.mark.parametrize(
    ("ai_status", "hash_matches", "extra_bound_figure", "expected_blocked"),
    [
        (None, False, False, True),
        ("stale", True, False, True),
        ("passed", False, False, True),
        ("passed", True, False, False),
        (None, False, True, False),
    ],
)
def test_approval_blockers_formula_unconfirmed_matrix(
    ai_status: str | None,
    hash_matches: bool,
    extra_bound_figure: bool,
    expected_blocked: bool,
) -> None:
    """content_asset_formula_unconfirmed 仅在当前内容哈希匹配的 passed AI 审核或人工补绑合法配图时消解。"""
    cand = _make_candidate(
        problems=["content_asset_formula_unconfirmed"],
        figures=[{"artifact_id": str(uuid.uuid4()), "role": "stem"}] if extra_bound_figure else [],
    )
    if ai_status is not None:
        cand.split_evidence["ai_review"] = {
            "schema_version": "ai-review-v6",
            "status": ai_status,
            "content_hash": content_hash_of(cand) if hash_matches else "f" * 64,
        }
    blockers = approval_blockers(cand)
    assert ("content_asset_formula_unconfirmed" in blockers) is expected_blocked


@pytest.mark.parametrize("hard_problem", ["source_crop_incomplete", "source_structure_conflict"])
def test_approval_blockers_hard_source_problems_never_bypassed_by_ai_review(
    hard_problem: str,
) -> None:
    """source_crop_incomplete 与 source_structure_conflict 即使 AI 审核通过也不可消解。"""
    cand = _make_candidate(problems=[hard_problem])
    cand.split_evidence["ai_review"] = {
        "schema_version": "ai-review-v6",
        "status": "passed",
        "content_hash": content_hash_of(cand),
    }
    assert hard_problem in approval_blockers(cand)


@pytest.mark.parametrize(
    ("actor_override", "decision", "bundle_matches", "hash_matches", "expected"),
    [
        (None, "approve", True, True, True),
        (None, "duplicate", True, True, True),
        (None, "reject", True, True, True),
        ("system", "approve", True, True, False),
        (None, "unknown", True, True, False),
        (None, "approve", False, True, False),
        (None, "approve", True, False, False),
    ],
)
def test_route_has_current_human_decision_matrix(
    actor_override: str | None,
    decision: str,
    bundle_matches: bool,
    hash_matches: bool,
    expected: bool,
) -> None:
    """route._has_current_human_decision 严格校验操作人、决策类型、材料摘要与内容哈希。"""
    cand = _make_candidate(status=CandidateStatus.approved, version=3)
    actor = actor_override if actor_override is not None else str(cand.reviewed_by)
    cand.split_evidence["human_approval"] = {
        "actor_user_id": actor,
        "decision": decision,
        "bundle_hash": _BUNDLE_HASH if bundle_matches else "b" * 64,
        "content_hash": content_hash_of(cand) if hash_matches else "e" * 64,
        "candidate_version": 2,
    }
    assert _has_current_human_decision(cand) is expected
