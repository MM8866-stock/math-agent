"""Retention has a separate identity, transactional receipts and no lost late rows."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import uuid

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.models import AuditEvent, ModelCallAttempt, ModelCallOutcome, ModelMetricDaily
from tests.conftest import TEST_DB_SYNC_URL
from tests.test_model_metrics import attempt

NOW = datetime(2026, 9, 12, 12, tzinfo=timezone.utc)
TABLES = "audit_events, model_call_attempts, model_call_outcomes, model_metric_daily"


@pytest.fixture
def maintenance(clean_business_tables):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    with engine.begin() as connection:
        assert connection.scalar(
            text("SELECT to_regrole('math_agent_audit_maintenance') IS NULL")
        )
        connection.execute(text("CREATE ROLE math_agent_audit_maintenance NOLOGIN"))
        connection.execute(text("GRANT math_agent_audit_maintenance TO CURRENT_USER"))
        connection.execute(
            text("GRANT USAGE ON SCHEMA public TO math_agent_audit_maintenance")
        )
        connection.execute(
            text(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLES} TO math_agent_audit_maintenance"
            )
        )

    @contextmanager
    def factory():
        with engine.connect() as connection:
            connection.execute(text("SET ROLE math_agent_audit_maintenance"))
            connection.commit()
            with Session(bind=connection) as db:
                yield db
            connection.execute(text("RESET ROLE"))
            connection.commit()

    try:
        yield engine, factory
    finally:
        with engine.begin() as connection:
            connection.execute(
                text(f"REVOKE ALL ON {TABLES} FROM math_agent_audit_maintenance")
            )
            connection.execute(
                text("REVOKE USAGE ON SCHEMA public FROM math_agent_audit_maintenance")
            )
            connection.execute(
                text("REVOKE math_agent_audit_maintenance FROM CURRENT_USER")
            )
            connection.execute(text("DROP ROLE math_agent_audit_maintenance"))
        engine.dispose()


def test_closed_utc_days_are_incremental_idempotent_and_accept_late_rows(maintenance):
    from app.tasks.model_metrics_tasks import maintain_metrics_batch

    engine, factory = maintenance
    old = NOW - timedelta(days=2)
    with Session(engine) as db:
        db.add_all(
            [
                attempt(created_at=old, token_usage=20, usage_estimated=False),
                attempt(created_at=NOW.replace(hour=0), duration_ms=40),
            ]
        )
        db.commit()
    with factory() as db:
        first = maintain_metrics_batch(db, now=NOW)
        db.commit()
        assert first["aggregated_attempts"] == 1
        assert maintain_metrics_batch(db, now=NOW)["aggregated_attempts"] == 0
        db.commit()
    with Session(engine) as db:
        db.add(attempt(created_at=old, duration_ms=30))
        db.commit()
    with factory() as db:
        assert maintain_metrics_batch(db, now=NOW)["aggregated_attempts"] == 1
        db.commit()
        (daily,) = db.scalars(select(ModelMetricDaily)).all()
        assert daily.day == old.date()
        assert daily.attempts == 2 and daily.duration_sum_ms == 40
        assert daily.total_tokens == 20 and daily.unknown_usage_count == 1
        assert daily.known_usage_count == 1 and daily.estimated_usage_count == 0


def test_retention_aggregates_before_delete_and_preserves_late_history(maintenance):
    from app.tasks.model_metrics_tasks import maintain_metrics_batch

    engine, factory = maintenance
    old = NOW - timedelta(days=31)
    identifier = uuid.uuid4()
    with Session(engine) as db:
        db.add(
            attempt(
                logical_id=identifier,
                created_at=old,
                token_usage=7,
                usage_estimated=False,
            )
        )
        db.add(
            ModelCallOutcome(
                logical_call_id=identifier,
                purpose="llm_analyzer",
                model="fixture-model",
                operation="chat",
                status="succeeded",
                duration_ms=10,
                created_at=old,
            )
        )
        db.add(attempt(created_at=NOW - timedelta(days=6)))
        db.commit()
    with factory() as db:
        result = maintain_metrics_batch(db, now=NOW, batch_size=1)
        db.commit()
        assert result["aggregated_attempts"] == 1 and result["deleted_attempts"] == 1
        assert result["aggregated_outcomes"] == 1 and result["deleted_outcomes"] == 1
        assert db.scalar(select(func.count()).select_from(ModelCallAttempt)) == 1
        daily = db.scalar(
            select(ModelMetricDaily).where(ModelMetricDaily.day == old.date())
        )
        assert (
            daily.attempts == 1
            and daily.succeeded_calls == 1
            and daily.total_tokens == 7
        )
    # Once raw history is gone a late arrival must add, not rebuild from the remainder.
    with Session(engine) as db:
        db.add(attempt(created_at=old, token_usage=3, usage_estimated=True))
        db.commit()
    with factory() as db:
        maintain_metrics_batch(db, now=NOW)
        db.commit()
        daily = db.scalar(
            select(ModelMetricDaily).where(ModelMetricDaily.day == old.date())
        )
        assert (
            daily.attempts == 2
            and daily.total_tokens == 10
            and daily.estimated_usage_count == 1
        )


def test_failed_batch_rolls_back_aggregate_receipts_and_deletion(
    maintenance, monkeypatch
):
    from app.tasks import model_metrics_tasks as module

    engine, factory = maintenance
    with Session(engine) as db:
        db.add(attempt(created_at=NOW - timedelta(days=31)))
        db.commit()
    original = module._prune

    def fail(*args, **kwargs):
        raise RuntimeError("simulated failure before prune")

    monkeypatch.setattr(module, "_prune", fail)
    with factory() as db:
        with pytest.raises(RuntimeError, match="simulated"):
            module.maintain_metrics_batch(db, now=NOW)
        db.rollback()
        assert db.scalar(select(func.count()).select_from(ModelMetricDaily)) == 0
        assert db.scalar(select(ModelCallAttempt)).aggregated_at is None
    monkeypatch.setattr(module, "_prune", original)
    with factory() as db:
        result = module.maintain_metrics_batch(db, now=NOW)
        db.commit()
        assert result["deleted_attempts"] == 1
        assert db.scalar(select(ModelMetricDaily)).attempts == 1


def test_only_old_model_audit_is_pruned_and_near_week_raw_is_kept(maintenance):
    from app.tasks.model_metrics_tasks import maintain_metrics_batch

    engine, factory = maintenance
    with Session(engine) as db:
        for entity, age in (
            ("model_provider", 366),
            ("model_binding", 364),
            ("question", 400),
        ):
            db.add(
                AuditEvent(
                    entity_type=entity,
                    entity_id=uuid.uuid4(),
                    action="fixture",
                    created_at=NOW - timedelta(days=age),
                )
            )
        db.add(attempt(created_at=NOW - timedelta(days=366)))
        db.commit()
    with factory() as db:
        result = maintain_metrics_batch(db, now=NOW)
        db.commit()
        assert result["deleted_audit"] == 1 and result["deleted_daily"] == 1
        assert set(db.scalars(select(AuditEvent.entity_type))) == {
            "model_binding",
            "question",
        }


def test_application_cannot_maintain_or_mutate_metrics(maintenance):
    from app.tasks.model_metrics_tasks import maintain_metrics_batch

    engine, _factory = maintenance
    with Session(engine) as db:
        with pytest.raises(PermissionError, match="maintenance"):
            maintain_metrics_batch(db, now=NOW)
        db.rollback()
        db.add(
            ModelMetricDaily(
                day=NOW.date(),
                purpose="llm_analyzer",
                model="fixture",
                operation="chat",
                aggregated_at=NOW,
            )
        )
        with pytest.raises(DBAPIError, match="maintenance"):
            db.flush()
        db.rollback()
        row = ModelCallOutcome(
            logical_call_id=uuid.uuid4(),
            purpose="llm_analyzer",
            model="fixture",
            operation="chat",
            status="failed",
            duration_ms=1,
        )
        db.add(row)
        db.commit()
        db.delete(row)
        with pytest.raises(DBAPIError, match="append-only"):
            db.flush()
        db.rollback()


def test_configured_maintenance_schedule_survives_celery_configuration(monkeypatch):
    import subprocess
    import sys

    monkeypatch.setenv(
        "MODEL_METRICS_MAINTENANCE_DATABASE_URL",
        "postgresql+psycopg2://math_agent_audit_maintenance:fixture@127.0.0.1:64321/questionbank",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from app.tasks.celery_app import celery_app; "
            "job = celery_app.conf.beat_schedule.get('maintain-model-metrics'); "
            "assert job and job['task'] == 'app.tasks.maintain_model_metrics'; "
        "assert job['schedule'].minute == {15}; "
        "assert celery_app.conf.task_routes['app.tasks.maintain_model_metrics']['queue'] == 'model-metrics-maintenance'",
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_concurrent_maintenance_is_fenced_without_double_aggregation(maintenance):
    from app.tasks.model_metrics_tasks import maintain_metrics_batch

    engine, factory = maintenance
    with Session(engine) as db:
        db.add_all([attempt(created_at=NOW - timedelta(days=2)) for _ in range(2)])
        db.commit()
    with factory() as first:
        assert (
            maintain_metrics_batch(first, now=NOW, batch_size=1)["aggregated_attempts"]
            == 1
        )
        with factory() as second:
            result = maintain_metrics_batch(second, now=NOW, batch_size=1)
            assert result.get("busy") is True
            assert result["aggregated_attempts"] == 0
            second.commit()
        first.commit()
    with factory() as db:
        assert maintain_metrics_batch(db, now=NOW)["aggregated_attempts"] == 1
        db.commit()
        assert db.scalar(select(ModelMetricDaily)).attempts == 2


def test_maintenance_failures_are_reported_without_urls_or_secrets(monkeypatch, caplog):
    from app.config import settings
    from app.tasks.model_metrics_tasks import maintain_model_metrics

    monkeypatch.setattr(
        settings, "MODEL_METRICS_MAINTENANCE_DATABASE_URL", "invalid-password-canary"
    )
    with pytest.raises(RuntimeError, match="Model metrics maintenance failed"):
        maintain_model_metrics()
    assert "maintenance failed" in caplog.text
    assert "password-canary" not in caplog.text


def test_metrics_migration_matches_metadata_and_rejects_nonempty_downgrade(maintenance):
    from pathlib import Path
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from app.database import Base

    engine, _factory = maintenance
    with engine.connect() as connection:
        assert (
            compare_metadata(MigrationContext.configure(connection), Base.metadata)
            == []
        )
    with Session(engine) as db:
        db.add(
            ModelCallOutcome(
                logical_call_id=uuid.uuid4(),
                purpose="llm_analyzer",
                model="fixture",
                operation="production_split",
                status="failed",
                duration_ms=1,
            )
        )
        db.commit()
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", TEST_DB_SYNC_URL.replace("%", "%%"))
    with pytest.raises(RuntimeError, match="retention-aware"):
        command.downgrade(config, "0033_import_split_windows")
    with engine.connect() as connection:
        assert (
            connection.scalar(text("SELECT version_num FROM alembic_version"))
            == "0034_model_metrics_indexes"
        )
