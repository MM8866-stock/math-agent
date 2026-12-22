"""公共测试槽的身份边界。错误地址一律由替身模拟，不连接开发数据库。"""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from tests import conftest, db_guard
from tests.db_guard import SlotError, exclusive_test_slot, guarded_transaction


def _mock_setup(monkeypatch):
    reset = Mock()
    monkeypatch.setattr(conftest, "_ensure_test_database_exists", Mock())
    monkeypatch.setattr(conftest, "_reset_test_schema", reset)
    monkeypatch.setattr(conftest, "engine", SimpleNamespace(dispose=AsyncMock()))
    return conftest.setup_database.__wrapped__(SimpleNamespace(session=SimpleNamespace())), reset


@pytest.mark.parametrize("field, value", [
    ("database", "questionbank"), ("database", "other_test"), ("host", "other.invalid"),
    ("username", "different"), ("port", 77), ("port", 0), ("query", {"host": "other.invalid"}),
])
async def test_wrong_target_stops_before_reset(monkeypatch, field, value):
    fixture, reset = _mock_setup(monkeypatch)
    bad = make_url(conftest.TEST_DB_URL).set(**{field: value})
    monkeypatch.setattr(conftest, "TEST_DB_URL", bad.render_as_string(hide_password=False))
    with pytest.raises(SlotError, match="INVALID_TARGET"):
        await anext(fixture)
    conftest._ensure_test_database_exists.assert_not_called()
    reset.assert_not_called()


async def test_busy_slot_stops_before_reset(monkeypatch):
    fixture, reset = _mock_setup(monkeypatch)
    monkeypatch.setattr(conftest, "exclusive_test_slot", Mock(side_effect=SlotError("TEST_SLOT_BUSY")))
    with pytest.raises(SlotError, match="BUSY"):
        await anext(fixture)
    reset.assert_not_called()


@pytest.mark.parametrize("when", ["witness", "upgrade"])
async def test_upgrade_error_releases_guard(monkeypatch, when):
    fixture, reset = _mock_setup(monkeypatch)
    released = Mock()

    @contextmanager
    def owned(_engine):
        try:
            yield SimpleNamespace(closed=False, invalidated=False, info={"test_slot": {}})
        finally:
            released()

    probe = AsyncMock(side_effect=SlotError("WITNESS") if when == "witness" else None)
    monkeypatch.setattr(conftest, "exclusive_test_slot", owned)
    monkeypatch.setattr(conftest, "verify_async_target", probe)
    monkeypatch.setattr(conftest, "_upgrade_test_database", Mock(side_effect=ValueError("upgrade")))
    with pytest.raises(SlotError if when == "witness" else ValueError, match=when.upper() if when == "witness" else when):
        await anext(fixture)
    assert reset.call_count == int(when == "upgrade")
    released.assert_called_once()
    conftest.engine.dispose.assert_awaited_once()


@pytest.mark.parametrize("flag", ["closed", "invalidated"])
def test_lost_connection_never_reconnects(flag):
    slot = Mock(closed=False, invalidated=False)
    setattr(slot, flag, True)
    with pytest.raises(SlotError, match="INVALID_CONNECTION"):
        with guarded_transaction(slot):
            pytest.fail("lost slot was reused")
    slot.begin.assert_not_called()


def test_second_user_cannot_take_live_slot(setup_database):
    guard = create_engine(conftest.TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with pytest.raises(SlotError, match="BUSY"):
            with exclusive_test_slot(guard):
                pytest.fail("a second holder was admitted")
        with guard.connect() as other:
            assert other.scalar(text("SELECT 1")) == 1
            with pytest.raises(SlotError, match="BUSY"):
                with guarded_transaction(setup_database, exclusive=True):
                    pytest.fail("external user was missed")
        with guarded_transaction(setup_database) as owner:
            marker = dict(owner.info["test_slot"], tag="other-instance")
            with pytest.raises(SlotError, match="MISMATCHED"):
                db_guard._verify(owner, marker)
    finally:
        guard.dispose()


@pytest.mark.parametrize("field, value", [("host", "other.invalid"), ("username", "other")])
async def test_two_equally_wrong_targets_are_not_accepted(monkeypatch, field, value):
    fixture, reset = _mock_setup(monkeypatch)
    for key in ("TEST_DB_URL", "TEST_DB_SYNC_URL"):
        url = make_url(getattr(conftest, key)).set(**{field: value})
        monkeypatch.setattr(conftest, key, url.render_as_string(hide_password=False))
    with pytest.raises(SlotError, match="INVALID_TARGET"):
        await anext(fixture)
    conftest._ensure_test_database_exists.assert_not_called()
    reset.assert_not_called()


async def test_exit_error_still_resets_and_releases(monkeypatch):
    from contextlib import nullcontext

    fixture, reset = _mock_setup(monkeypatch)
    guard = Mock()
    monkeypatch.setattr(conftest, "create_engine", Mock(return_value=guard))
    lease = SimpleNamespace(closed=False, invalidated=False, info={"test_slot": {}})
    monkeypatch.setattr(conftest, "exclusive_test_slot", lambda _: nullcontext(lease))
    monkeypatch.setattr(conftest, "verify_async_target", AsyncMock())
    monkeypatch.setattr(conftest, "_upgrade_test_database", Mock())
    monkeypatch.setattr(conftest, "guarded_transaction", lambda *a, **kw: nullcontext())
    assert await anext(fixture) is lease
    with pytest.raises(ValueError, match="controlled"):
        await fixture.athrow(ValueError("controlled"))
    assert reset.call_count == 2
    guard.dispose.assert_called_once()
    conftest.engine.dispose.assert_awaited_once()


def test_invalidated_physical_connection_never_reused(setup_database):
    engine = create_engine(conftest.TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            connection.invalidate()
            with pytest.raises(SlotError, match="INVALID_CONNECTION"):
                with guarded_transaction(connection):
                    pytest.fail("an invalidated connection has been reused")
            assert connection.invalidated
    finally:
        engine.dispose()

@pytest.mark.parametrize("name", ["PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS"])
async def test_external_routing_stops_before_bootstrap(monkeypatch, name):
    fixture, reset = _mock_setup(monkeypatch)
    monkeypatch.setenv(name, "unexpected-routing-configuration")
    with pytest.raises(SlotError, match="INVALID_TARGET"):
        await anext(fixture)
    conftest._ensure_test_database_exists.assert_not_called()
    reset.assert_not_called()


async def test_production_is_rejected_before_bootstrap(monkeypatch):
    fixture, reset = _mock_setup(monkeypatch)
    monkeypatch.setitem(conftest.settings.__dict__, "ENV", " Production ")
    with pytest.raises(SlotError, match="INVALID_SOURCE"):
        await anext(fixture)
    conftest._ensure_test_database_exists.assert_not_called()
    reset.assert_not_called()


def test_unexpected_actual_endpoint_is_rejected(monkeypatch):
    import socket

    from app import _isolated_settings

    monkeypatch.setattr(_isolated_settings, "current", lambda: None)
    with socket.socket() as sock:
        connection = SimpleNamespace(connection=SimpleNamespace(driver_connection=sock))
        with pytest.raises(SlotError, match="UNVERIFIED_ENDPOINT"):
            db_guard.verify_local_endpoint(connection)


def test_migration_rejected_connection_is_closed_and_listener_removed(setup_database, monkeypatch):
    seen = []

    def fail(connection, marker):
        seen.append(connection)
        raise SlotError("TEST_SLOT_BAD_MIGRATION_TARGET")

    guard = create_engine(conftest.TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(db_guard, "_verify", fail)
            with pytest.raises(SlotError, match="BAD_MIGRATION_TARGET"):
                with db_guard.migration_guard(setup_database):
                    guard.connect()
            assert len(seen) == 1 and seen[0].closed
            with guard.connect() as probe:
                assert probe.scalar(text("SELECT 1")) == 1
            assert len(seen) == 1
    finally:
        guard.dispose()


def test_cleanup_failure_stops_next_case(tmp_path):
    """公共清理失败时必须立即中止会话，后续用例绝不在脏库基线上执行。"""
    first_case_marker = tmp_path / "first_case.ran"
    next_case_marker = tmp_path / "next_case.ran"
    child_conftest = """
from contextlib import nullcontext
import pytest
from tests import conftest
from tests.conftest import clean_business_tables  # noqa: F401

calls = 0


def failing_clean(slot, *, exclusive=True):
    global calls
    assert slot == "test-slot" and exclusive
    calls += 1
    if calls == 2:
        raise RuntimeError("CONTROLLED_CLEANUP_FAILURE")


conftest._truncate_business_tables = failing_clean
conftest.guarded_transaction = lambda *args, **kwargs: nullcontext()


@pytest.fixture(scope="session")
def setup_database():
    return "test-slot"
"""
    child_tests = f"""
from pathlib import Path


def test_first(clean_business_tables):
    Path({str(first_case_marker)!r}).write_text("ran")


def test_second(clean_business_tables):
    Path({str(next_case_marker)!r}).write_text("ran")
"""
    (tmp_path / "conftest.py").write_text(child_conftest)
    target = tmp_path / "test_cleanup_sentinel.py"
    target.write_text(child_tests)
    backend_root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(backend_root)
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "--rootdir",
            str(tmp_path),
            str(target),
        ],
        cwd=backend_root,
        env=env,
        text=True,
        capture_output=True,
        timeout=45,
    )
    output = result.stdout + result.stderr
    assert first_case_marker.exists(), output
    assert result.returncode != 0, output
    assert "测试库清理失败" in output, output
    assert not next_case_marker.exists(), output


def test_hybrid_cleanup_matches_full_baseline_across_cycles_triggers_and_sequences(
    setup_database, sync_session_factory
):
    """验证 L1 混合清理在循环外键、自引用、只追加触发器表、基线种子与回滚序列上与全库基线完全等价。"""
    import uuid
    from psycopg2 import sql
    from app.clients.split_constants import CHAT_MODEL_ROLES
    from app.models import (
        AuditEvent,
        ImportBatch,
        ImportJob,
        ImportJobStatus,
        ImportJobType,
        MetadataTaxonomyEntry,
        MetadataTaxonomyVersion,
        ModelBinding,
        ModelBindingStatus,
        ModelProvider,
        ModelProviderRevision,
        ModelPurposeOperation,
        Paper,
        ProcessPolicy,
        Question,
        QuestionMetadataAssessment,
        QuestionMetadataRun,
        QuestionQuality,
        QuestionType,
    )
    from app.models.model_purpose_control import KNOWN_MODEL_PURPOSES
    from app.schemas.process_policy import parameter_defaults

    conftest._truncate_business_tables(setup_database)

    # 1) 构造跨表循环外键、自引用、managed 用途指针、未知用途操作、变更策略与两张只追加触发器表。
    with sync_session_factory() as db:
        batch = ImportBatch(created_by=conftest.USER_ID, source="local_upload", input_payload={})
        paper = Paper(paper_title="L1 循环外键测试卷", source_provider="local_upload")
        db.add_all([batch, paper])
        db.flush()

        parent_job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.succeeded,
            stage_inputs={},
            stage_states={},
            stage_outputs={},
        )
        db.add(parent_job)
        db.flush()
        child_job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            parent_job_id=parent_job.id,
            job_type=ImportJobType.resplit,
            status=ImportJobStatus.succeeded,
            stage_inputs={},
            stage_states={},
            stage_outputs={},
        )
        db.add(child_job)
        db.flush()
        paper.created_by_job_id = parent_job.id
        paper.current_result_job_id = child_job.id

        question = Question(
            question_type=QuestionType.choice,
            stem_text="L1 清理等价性测试题",
            content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
            quality_status=QuestionQuality.active,
            created_by_job_id=child_job.id,
        )
        db.add(question)
        db.flush()
        run = QuestionMetadataRun(
            question_id=question.id,
            question_version=1,
            course_scope="hs_required",
            input_snapshot={},
            input_hash="a" * 64,
            config_snapshot={},
            idempotency_key=f"l1-run-{uuid.uuid4().hex}",
        )
        db.add(run)
        db.flush()
        parent_assessment = QuestionMetadataAssessment(
            question_id=question.id,
            run_id=run.id,
            source="model",
        )
        db.add(parent_assessment)
        db.flush()
        child_assessment = QuestionMetadataAssessment(
            question_id=question.id,
            run_id=run.id,
            parent_assessment_id=parent_assessment.id,
            source="manual",
        )
        db.add(child_assessment)
        db.flush()
        question.current_difficulty_assessment_id = parent_assessment.id
        question.current_knowledge_assessment_id = child_assessment.id

        taxonomy = MetadataTaxonomyVersion(
            version_key=f"l1-tax-{uuid.uuid4().hex[:10]}",
            title="L1 自引用目录",
            course_scopes=["hs_required"],
            source_manifest={},
            content_hash="b" * 64,
        )
        db.add(taxonomy)
        db.flush()
        db.add(
            MetadataTaxonomyEntry(
                taxonomy_version_id=taxonomy.id,
                stable_id="kp-root",
                name="根知识点",
                category="knowledge",
                parent_stable_id=None,
                course_scope="hs_required",
                aliases=[],
                source_refs=[],
                description="根",
            )
        )
        db.flush()
        db.add(
            MetadataTaxonomyEntry(
                taxonomy_version_id=taxonomy.id,
                stable_id="kp-leaf",
                name="子知识点",
                category="knowledge",
                parent_stable_id="kp-root",
                course_scope="hs_required",
                aliases=[],
                source_refs=[],
                description="子",
            )
        )

        provider = ModelProvider(
            display_name=f"l1-provider-{uuid.uuid4().hex[:8]}",
            provider_type="siliconflow",
            api_base_url="https://api.siliconflow.cn/v1",
            api_key_ciphertext=b"cipher",
            api_key_mask="***",
            is_enabled=True,
            version=1,
            created_by=conftest.USER_ID,
            updated_by=conftest.USER_ID,
        )
        db.add(provider)
        db.flush()
        revision = ModelProviderRevision(
            provider_id=provider.id,
            provider_version=1,
            provider_type=provider.provider_type,
            api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext,
            api_key_mask=provider.api_key_mask,
            created_by=conftest.USER_ID,
        )
        db.add(revision)
        db.flush()
        binding = ModelBinding(
            purpose="question_embedding",
            provider_id=provider.id,
            provider_revision_id=revision.id,
            model_name="Qwen/Qwen3-Embedding-8B",
            parameters={"dimension": 1024},
            embedding_version="question-v1",
            config_version=1,
            status=ModelBindingStatus.active,
            is_enabled=True,
            created_by=conftest.USER_ID,
            updated_by=conftest.USER_ID,
        )
        db.add(binding)
        db.flush()
        db.execute(
            text(
                "UPDATE model_purpose_controls "
                "SET mode='managed', generation=3, corpus_revision=2, "
                "active_binding_id=:bid, updated_by=:uid "
                "WHERE purpose='question_embedding'"
            ),
            {"bid": binding.id, "uid": conftest.USER_ID},
        )
        db.execute(
            text(
                "INSERT INTO model_purpose_controls "
                "(purpose, mode, generation, corpus_revision, active_binding_id) "
                "VALUES ('ephemeral_unknown_purpose', 'disabled', 1, 0, NULL)"
            )
        )
        db.add(
            ModelPurposeOperation(
                purpose="ephemeral_unknown_purpose",
                actor_id=conftest.USER_ID,
                operation="cutover",
                idempotency_key=f"op-{uuid.uuid4().hex}",
                request_hash="c" * 64,
                result={"ok": True},
            )
        )

        db.execute(
            text(
                "UPDATE process_policies SET version=2, created_by=:uid, "
                "parameters='{\"thinking_level\":\"mutated\"}'::jsonb "
                "WHERE purpose=:role"
            ),
            {"uid": conftest.USER_ID, "role": CHAT_MODEL_ROLES[0]},
        )
        db.execute(
            text("DELETE FROM process_policies WHERE purpose=:role"),
            {"role": CHAT_MODEL_ROLES[-1]},
        )
        db.add(
            ProcessPolicy(
                id=uuid.uuid4(),
                purpose="ephemeral_policy_role",
                version=1,
                parameters={"thinking_level": "high"},
                initialization_source="test-mutation",
                created_by=conftest.USER_ID,
            )
        )

        db.add(
            AuditEvent(
                entity_type="question",
                entity_id=question.id,
                action="l1.test.audit",
                actor_user_id=conftest.USER_ID,
                question_id=question.id,
                paper_id=paper.id,
                import_job_id=child_job.id,
            )
        )
        db.execute(
            text(
                "INSERT INTO model_call_attempts "
                "(attempt_id, logical_call_id, purpose, model, operation, status, duration_ms) "
                "VALUES (:aid, :lid, 'question_review', 'fixture', 'production_chat', 'succeeded', 1)"
            ),
            {"aid": uuid.uuid4(), "lid": uuid.uuid4()},
        )
        db.commit()

    conftest._truncate_business_tables(setup_database)

    meta = conftest._cleanup_plan_meta
    assert meta is not None
    assert {"audit_events", "model_call_attempts"} <= set(meta["trigger_tables"])
    assert set(meta["cycle_break_columns"]["papers"]) == {"created_by_job_id", "current_result_job_id"}
    assert {
        "current_difficulty_assessment_id",
        "current_knowledge_assessment_id",
        "merged_into_id",
    } <= set(meta["cycle_break_columns"]["questions"])

    with sync_session_factory() as db:
        raw_conn = db.connection().connection.driver_connection
        all_tables = db.execute(
            text(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = 'public' AND tablename <> 'alembic_version' "
                "ORDER BY tablename"
            )
        ).scalars().all()
        assert len(all_tables) >= 60
        for tbl in all_tables:
            if tbl in {"model_purpose_controls", "process_policies"}:
                continue
            count_sql = sql.SQL("SELECT count(*) FROM {}").format(
                sql.Identifier("public", tbl)
            ).as_string(raw_conn)
            assert db.connection().exec_driver_sql(count_sql).scalar_one() == 0, f"{tbl} 未清空"

        controls = db.execute(
            text(
                "SELECT purpose, mode, generation, corpus_revision, active_binding_id, updated_by "
                "FROM model_purpose_controls ORDER BY purpose"
            )
        ).all()
        assert controls == [
            (purpose, "legacy", 0, 0, None, None)
            for purpose in sorted(KNOWN_MODEL_PURPOSES)
        ]

        policies = db.execute(
            text(
                "SELECT purpose, version, parameters, initialization_source, created_by "
                "FROM process_policies ORDER BY purpose, version"
            )
        ).all()
        expected_policies = sorted(
            (
                role,
                1,
                {
                    key: value
                    for key, value in parameter_defaults(role).items()
                    if key.endswith("thinking_level")
                },
                "purpose-default:test-migration-baseline",
                None,
            )
            for role in CHAT_MODEL_ROLES
        )
        assert policies == expected_policies

        # 确认 BEFORE DELETE 触发器始终处于启用状态。
        trig_states = db.execute(
            text(
                "SELECT c.relname, t.tgenabled FROM pg_trigger t "
                "JOIN pg_class c ON c.oid = t.tgrelid "
                "WHERE NOT t.tgisinternal AND c.relname IN ('audit_events', 'model_call_attempts') "
                "  AND (t.tgtype & 2) <> 0 AND (t.tgtype & 8) <> 0"
            )
        ).all()
        assert dict(trig_states) == {"audit_events": "O", "model_call_attempts": "O"}

        last_value, is_called = db.execute(
            text("SELECT last_value, is_called FROM public.questions_question_number_seq")
        ).one()
        assert (last_value, is_called) == (1, False)

    # 确认清理事务内的 SET LOCAL synchronous_commit = off 不会外泄到锁连接会话（兼容服务端默认 off/on）。
    with setup_database.begin():
        original_sync_commit = setup_database.scalar(text("SHOW synchronous_commit"))
        setup_database.execute(text("SET synchronous_commit = on"))
    try:
        conftest._truncate_business_tables(setup_database)
        with setup_database.begin():
            assert setup_database.scalar(text("SHOW synchronous_commit")) == "on"
    finally:
        with setup_database.begin():
            setup_database.execute(
                text("SELECT set_config('synchronous_commit', :val, false)"),
                {"val": original_sync_commit},
            )

    # 2) 验证回滚事务中的 nextval() 使表仍为空但 is_called=True 时，L1 仍能正确复位序列。
    with sync_session_factory() as db:
        assert db.scalar(text("SELECT nextval('public.questions_question_number_seq')")) == 1
        db.rollback()
    with sync_session_factory() as db:
        assert db.scalar(text("SELECT count(*) FROM questions")) == 0
        assert db.execute(
            text("SELECT last_value, is_called FROM public.questions_question_number_seq")
        ).one() == (1, True)

    conftest._truncate_business_tables(setup_database)

    with sync_session_factory() as db:
        assert db.execute(
            text("SELECT last_value, is_called FROM public.questions_question_number_seq")
        ).one() == (1, False)
        assert db.scalar(text("SELECT nextval('public.questions_question_number_seq')")) == 1
        db.rollback()

    conftest._truncate_business_tables(setup_database)


def test_idempotent_cleanup_skips_back_to_back_plan_but_keeps_exclusivity_and_sql_invalidation(
    setup_database, sync_session_factory
):
    """连续无写入清理跳过重复 DO 块但仍严守独占锁；任何中间 SQL（含回滚）立即触发重新清理。"""
    conftest._invalidate_clean_baseline()
    exec_before = conftest._cleanup_sql_executions
    skip_before = conftest._cleanup_sql_skipped

    # 首次清理必须真实执行 DO 块并建立干净基线标记。
    conftest._truncate_business_tables(setup_database)
    assert conftest._cleanup_sql_executions == exec_before + 1
    assert conftest._cleanup_sql_skipped == skip_before

    # 无任何中间 SQL 时再次清理：跳过 70+ 表 DO 块，但仍执行 guarded_transaction 独占校验。
    conftest._truncate_business_tables(setup_database)
    assert conftest._cleanup_sql_executions == exec_before + 1
    assert conftest._cleanup_sql_skipped == skip_before + 1

    # 即便处于干净基线状态，若存在外部连接占用，独占检查仍必须拒绝。
    guard = create_engine(conftest.TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with guard.connect() as other:
            assert other.scalar(text("SELECT 1")) == 1
            with pytest.raises(SlotError, match="BUSY"):
                conftest._truncate_business_tables(setup_database)
    finally:
        guard.dispose()

    # 上面 other.scalar("SELECT 1") 触发了 SQL 监听并废止干净标记，因此下一次清理必须真实重跑 DO 块。
    conftest._truncate_business_tables(setup_database)
    assert conftest._cleanup_sql_executions == exec_before + 2

    # 回滚事务推进序列同样触发 SQL 监听废止标记，保证序列复位绝不漏跑。
    with sync_session_factory() as db:
        assert db.scalar(text("SELECT nextval('public.questions_question_number_seq')")) == 1
        db.rollback()
    conftest._truncate_business_tables(setup_database)
    assert conftest._cleanup_sql_executions == exec_before + 3
    with sync_session_factory() as db:
        assert db.execute(
            text("SELECT last_value, is_called FROM public.questions_question_number_seq")
        ).one() == (1, False)
    conftest._truncate_business_tables(setup_database)
