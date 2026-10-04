"""模型调用明细保留期：诊断调用照旧清理，生产对话明细永久保留。

真正执行 DELETE 需要独立维护角色 `math_agent_audit_maintenance`（本机未配置，见
`maintain_model_metrics` 的独立连接），因此这里验证的是清理任务的**选择条件**：
保留期改动影响的正是「哪些行会被选中删除」，删除本身（按 id 删除）未改动。
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.models import ModelCallAttempt
from app.tasks.model_metrics_tasks import maintain_metrics_batch, retention_targets
from tests.conftest import TEST_DB_SYNC_URL


@pytest.fixture
def sync_sessions(clean_business_tables):
    """绑定测试库的同步 session 工厂，用完释放连接池。"""

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _attempt(operation: str, created_at: datetime, aggregated_at: datetime | None):
    return ModelCallAttempt(
        attempt_id=uuid.uuid4(),
        logical_call_id=uuid.uuid4(),
        purpose="question_split" if operation == "production_chat" else "llm_analyzer",
        model="global:test-model",
        operation=operation,
        status="succeeded",
        duration_ms=1,
        usage_estimated=True,
        created_at=created_at,
        aggregated_at=aggregated_at,
    )


def _conditions(name: str, *, raw_before, summary_before):
    targets = {
        target_name: (model, conditions)
        for target_name, model, conditions in retention_targets(
            raw_before=raw_before, summary_before=summary_before
        )
    }
    return targets[name]


def test_retention_keeps_aggregated_production_chat_and_prunes_diagnostics(sync_sessions):
    """40 天前的生产对话明细保留，同期的连接测试明细仍会被选中清理。"""

    now = datetime.now(timezone.utc)
    raw_before = now - timedelta(days=30)
    summary_before = now - timedelta(days=3650)
    old = now - timedelta(days=40)
    with sync_sessions() as db:
        production = _attempt("production_chat", old, old)
        diagnostic = _attempt("provider_test", old, old)
        recent_production = _attempt("production_chat", now - timedelta(days=1), old)
        unaggregated = _attempt("provider_test", old, None)
        db.add_all([production, diagnostic, recent_production, unaggregated])
        db.commit()
        expected = diagnostic.attempt_id

    with sync_sessions() as db:
        model, conditions = _conditions(
            "attempts", raw_before=raw_before, summary_before=summary_before
        )
        selected = set(db.scalars(select(model.attempt_id).where(*conditions)).all())
    assert selected == {expected}


def test_retention_predicates_exclude_production_chat_for_attempts_and_outcomes():
    """两条明细表的选择条件都显式排除生产对话，避免过期清理删掉任务明细来源。"""

    now = datetime.now(timezone.utc)
    for name in ("attempts", "outcomes"):
        _, conditions = _conditions(
            name,
            raw_before=now - timedelta(days=30),
            summary_before=now - timedelta(days=3650),
        )
        compiled = str(
            select(1)
            .where(*conditions)
            .compile(compile_kwargs={"literal_binds": True})
        )
        assert "operation != 'production_chat'" in compiled


def test_maintenance_batch_refuses_to_run_without_the_maintenance_role(sync_sessions):
    """清理任务只能由独立维护角色执行，应用角色不能删除明细。"""

    with sync_sessions() as db:
        with pytest.raises(PermissionError):
            maintain_metrics_batch(db, now=datetime.now(timezone.utc))
