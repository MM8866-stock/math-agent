"""模型调用明细保留期维护任务的真实 PostgreSQL 隔离验收。

现有 `test_model_metrics_retention.py` 只验证**选择条件**与角色闸门，删除本身
（按 id 删除）没有真实执行过 —— 本机没有配置维护角色 `math_agent_audit_maintenance`。
本文件补上真实 DELETE：在隔离库里用维护角色连接，按固定 `now` 跑
`maintain_metrics_batch`，再从新物理连接读回，逐项核对。

前提（由隔离 runner 建立，不由本文件创建）：
- 角色 `math_agent_audit_maintenance` 已存在且持有最小授权（见
  `tools/migration_parity/metrics_retention_seed.py` 的 `role_statements`）；
- 环境变量 `METRICS_MAINTENANCE_PASSWORD` 是该角色的口令。维护 DSN 由本文件从
  测试库 DSN（`TEST_DB_SYNC_URL`，即 `questionbank_test`）换用户名/口令导出，
  因此只需注入这一个新键。

未配置时**直接失败而不是跳过**：跳过会让「没跑」看起来像「通过」。
"""

import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

# `tools.migration_parity` 位于仓库根，不在 backend 包内；隔离 worker 不保证根目录
# 在 sys.path 上，这里按文件位置显式补上，避免依赖运行环境。
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tools.migration_parity import metrics_retention_seed  # noqa: E402

from app.models import AuditEvent, ModelCallAttempt, ModelCallOutcome, ModelMetricDaily  # noqa: E402
from app.tasks.model_metrics_tasks import MAINTENANCE_ROLE, maintain_metrics_batch  # noqa: E402
from tests.conftest import TEST_DB_SYNC_URL  # noqa: E402

# 与 seed 冻结的 now 一致：断言与运行日期无关。
NOW = datetime(2026, 10, 8, 12, 0, tzinfo=timezone.utc)


def _maintenance_url() -> str:
    """维护角色的同步 DSN：从**测试库** DSN 换用户名与口令导出。

    必须以 ``TEST_DB_SYNC_URL``（``questionbank_test``）为基准，而不是
    ``DATABASE_URL_SYNC``：后者指向业务库 ``questionbank``，owner 在
    ``questionbank_test``，用错库会连到没有维护角色的库上。只依赖
    ``METRICS_MAINTENANCE_PASSWORD``（隔离 runner 注入）；不读日常 `.env`，也不改
    连接的默认角色。未配置即失败，不跳过 —— 跳过会把「没跑」伪装成「通过」。
    """

    secret = os.environ.get("METRICS_MAINTENANCE_PASSWORD", "").strip()
    if not secret:
        raise AssertionError("METRICS_MAINTENANCE_PASSWORD is required for isolated retention tests")
    return make_url(TEST_DB_SYNC_URL).set(
        username=MAINTENANCE_ROLE, password=secret
    ).render_as_string(hide_password=False)


@pytest.fixture
def owner_sessions(clean_business_tables):
    """owner（test_python）连接：种明细/审计行、读回全部业务行。"""

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    try:
        # setup_database 会 DROP/CREATE public，再用 Alembic 重建表；原表授权随旧 OID
        # 消失。角色/口令仍由 runner 建立，这里只由新表 owner 重授封闭的最小权限。
        with engine.begin() as connection:
            assert tuple(connection.execute(
                text("SELECT current_database(), current_user")
            ).one()) == ("questionbank_test", "test_python")
            role = connection.execute(text(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit "
                "FROM pg_roles WHERE rolname = :role"
            ), {"role": MAINTENANCE_ROLE}).one()
            assert tuple(role) == (False, False, False, False)
            for statement in metrics_retention_seed.schema_grants():
                connection.execute(text(statement))
        yield factory
    finally:
        engine.dispose()


@pytest.fixture
def maintenance_sessions(owner_sessions):
    """维护角色连接：唯一能写 model_metric_daily 与执行 DELETE 的身份。"""

    engine = create_engine(_maintenance_url(), poolclass=NullPool)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _seed(owner, maintenance):
    """种入覆盖边界的保留期前态；返回各表的期望 id。"""
    metrics_retention_seed.seed_rows(owner, maintenance, now=NOW)
    return {
        "expired_diagnostic": uuid.UUID("a0000000-0000-4000-8000-00000000a001"),
        "expired_production": uuid.UUID("a0000000-0000-4000-8000-00000000a002"),
        "recent_diagnostic": uuid.UUID("a0000000-0000-4000-8000-00000000a003"),
        "expired_unaggregated": uuid.UUID("a0000000-0000-4000-8000-00000000a004"),
        "future_unaggregated": uuid.UUID("a0000000-0000-4000-8000-00000000a005"),
        "outcome_expired_diagnostic": uuid.UUID("a0000000-0000-4000-8000-00000000b001"),
        "outcome_expired_production": uuid.UUID("a0000000-0000-4000-8000-00000000b002"),
        "outcome_recent_unaggregated": uuid.UUID("a0000000-0000-4000-8000-00000000b003"),
        "daily_old": uuid.UUID("a0000000-0000-4000-8000-00000000c001"),
        "daily_recent": uuid.UUID("a0000000-0000-4000-8000-00000000c002"),
        "audit_model_old": uuid.UUID("a0000000-0000-4000-8000-00000000d001"),
        "audit_paper_old": uuid.UUID("a0000000-0000-4000-8000-00000000d002"),
        "audit_model_recent": uuid.UUID("a0000000-0000-4000-8000-00000000d003"),
    }


def test_real_maintenance_deletes_expired_diagnostics_and_keeps_production(
    owner_sessions, maintenance_sessions
):
    """真实 DELETE：过期诊断明细与汇总/模型审计被清，生产对话与未过期明细保留。"""

    with owner_sessions() as owner, maintenance_sessions() as maintenance:
        ids = _seed(owner, maintenance)
        assert maintenance.scalar(text("SELECT current_user")) == MAINTENANCE_ROLE

        result = maintain_metrics_batch(maintenance, now=NOW)
        maintenance.commit()

    # 聚合计数：只有 a004（过期未聚合诊断）与 b003（未聚合结果）被选中聚合。
    assert result["aggregated_attempts"] == 1
    assert result["aggregated_outcomes"] == 1
    # 清理计数：a001/a004 两条过期诊断明细 + b001 一条结果 + c001 汇总 + d001 模型审计。
    assert result["deleted_attempts"] == 2
    assert result["deleted_outcomes"] == 1
    assert result["deleted_daily"] == 1
    assert result["deleted_audit"] == 1
    assert result["more_pending"] is False
    assert result.get("busy") is not True

    with owner_sessions() as owner:
        attempts = set(owner.scalars(select(ModelCallAttempt.attempt_id)).all())
        outcomes = set(owner.scalars(select(ModelCallOutcome.logical_call_id)).all())
        daily = set(owner.scalars(select(ModelMetricDaily.id)).all())
        audits = set(owner.scalars(select(AuditEvent.id)).all())
        metrics = {
            (row.day, row.operation): row
            for row in owner.scalars(
                select(ModelMetricDaily).where(
                    ModelMetricDaily.model == "global:retention-fixture"
                )
            )
        }

    # 生产对话明细永久保留 —— 删掉就无法回答某次导入花了多少 token。
    assert ids["expired_production"] in attempts
    assert ids["outcome_expired_production"] in outcomes
    # 未过期明细保留（诊断也保留，只是不到保留期）。
    assert ids["recent_diagnostic"] in attempts
    # 过期诊断明细（已聚合或未聚合）都被清理。
    assert ids["expired_diagnostic"] not in attempts
    assert ids["expired_unaggregated"] not in attempts
    assert ids["outcome_expired_diagnostic"] not in outcomes

    # 过期未聚合的诊断在删除前先被聚合：a004 的计数落在它自己的那天，不是无声丢失。
    aggregated = metrics.get((datetime(2026, 8, 9).date(), "provider_test"))
    assert aggregated is not None, "expired unaggregated diagnostic must be aggregated"
    assert aggregated.attempts == 1
    # 该明细 token_usage 为空，因此计为 unknown_usage 而不是 0 token 的已知用量。
    assert aggregated.unknown_usage_count == 1
    assert aggregated.total_tokens == 0
    # 未聚合结果同理：b003 的终态进 succeeded_calls。
    outcome_row = metrics.get((datetime(2026, 10, 1).date(), "provider_test"))
    assert outcome_row is not None
    assert outcome_row.succeeded_calls == 1

    # 未过期结果只是被聚合、并未被清理：仍可读回。
    assert ids["outcome_recent_unaggregated"] in outcomes

    # 汇总与审计：过期项删除，未过期与不可删项保留。
    assert ids["daily_old"] not in daily
    assert ids["daily_recent"] in daily
    assert ids["audit_model_old"] not in audits
    assert ids["audit_model_recent"] in audits
    # 题库审计（非模型实体）不可由本任务删除。
    assert ids["audit_paper_old"] in audits


def test_unaggregated_future_rows_are_retained_until_the_day_closes(
    owner_sessions, maintenance_sessions
):
    """尚未跨过 UTC 日界的明细不聚合也不删除 —— 「未聚合保留」的真实含义。"""

    with owner_sessions() as owner, maintenance_sessions() as maintenance:
        ids = _seed(owner, maintenance)
        result = maintain_metrics_batch(maintenance, now=NOW)
        maintenance.commit()

    # a005 落在 closed_before 之后，不参与本批聚合与清理。
    assert result["aggregated_attempts"] == 1  # 只有 a004
    with owner_sessions() as owner:
        row = owner.get(ModelCallAttempt, ids["future_unaggregated"])
        assert row is not None
        assert row.aggregated_at is None


def test_maintenance_role_is_enforced_on_a_real_connection(owner_sessions, maintenance_sessions):
    """真实连接上角色闸门仍然生效：owner 身份不能执行维护批处理。"""

    with owner_sessions() as owner:
        with pytest.raises(PermissionError):
            maintain_metrics_batch(owner, now=NOW)
        owner.execute(text(
            "INSERT INTO audit_events(id,entity_type,entity_id,action) "
            "VALUES (:id,'paper',:id,'paper.edited')"
        ), {"id": "a0000000-0000-4000-8000-00000000d004"})
        owner.commit()

    with maintenance_sessions() as maintenance:
        assert maintenance.scalar(text(
            "SELECT has_column_privilege(current_user, 'public.audit_events', 'id', 'UPDATE')"
        )) is True
        assert maintenance.scalar(text(
            "SELECT has_table_privilege(current_user, 'public.audit_events', 'UPDATE')"
        )) is False
        with pytest.raises(ProgrammingError) as rejected:
            maintenance.execute(text(
                "UPDATE audit_events SET action='tampered' WHERE id=:id"
            ), {"id": "a0000000-0000-4000-8000-00000000d004"})
        assert rejected.value.orig.pgcode == "42501"
        maintenance.rollback()
    with owner_sessions() as owner:
        assert owner.scalar(text(
            "SELECT action FROM audit_events WHERE id=:id"
        ), {"id": "a0000000-0000-4000-8000-00000000d004"}) == "paper.edited"


def test_batches_are_bounded_and_idempotent(owner_sessions, maintenance_sessions):
    """批量有界、more_pending 如实，重复执行不重复删除也不重复计数。"""

    with owner_sessions() as owner, maintenance_sessions() as maintenance:
        metrics_retention_seed.seed_unaggregated(owner, count=5, now=NOW)
        # 每批只处理 2 行：5 行里先做 2 行，more_pending 必须为真。
        first = maintain_metrics_batch(maintenance, now=NOW, batch_size=2)
        maintenance.commit()
        assert first["aggregated_attempts"] == 2
        assert first["more_pending"] is True

        second = maintain_metrics_batch(maintenance, now=NOW, batch_size=2)
        maintenance.commit()
        assert second["aggregated_attempts"] == 2
        assert second["more_pending"] is True

        third = maintain_metrics_batch(maintenance, now=NOW, batch_size=2)
        maintenance.commit()
        assert third["aggregated_attempts"] == 1
        assert third["more_pending"] is False

        # 幂等：再跑一次没有可聚合行、也没有可删行。
        again = maintain_metrics_batch(maintenance, now=NOW, batch_size=2)
        maintenance.commit()
        assert again["aggregated_attempts"] == 0
        assert again["deleted_attempts"] == 0
        assert again["more_pending"] is False


def test_maintenance_dsn_targets_the_same_slot_as_the_business_role(
    owner_sessions, maintenance_sessions
):
    """维护 DSN 与业务库同 host/port/database，且用户就是维护角色。"""

    source, target = make_url(TEST_DB_SYNC_URL), make_url(_maintenance_url())
    assert target.username == MAINTENANCE_ROLE
    assert (source.host, source.port or 5432, source.database) == (
        target.host, target.port or 5432, target.database
    )
    with maintenance_sessions() as maintenance:
        assert maintenance.scalar(text("SELECT current_user")) == MAINTENANCE_ROLE
    with owner_sessions() as owner:
        # 业务角色不能借由「切换连接角色」变成维护身份。
        assert owner.scalar(text("SELECT current_user")) != MAINTENANCE_ROLE
