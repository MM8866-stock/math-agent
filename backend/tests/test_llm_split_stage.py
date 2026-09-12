"""Real PG/storage tests for one-window delivery and atomic candidate output."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import uuid

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.llm.models import LlmCallMetrics, LlmCompletion
from app.models import (
    File,
    ImportJob,
    ImportJobStage,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
    ModelPurposeControl,
    ProcessingArtifact,
    QuestionCandidate,
)
from app.services.imports.llm_snapshot import LlmBindingSnapshot
from app.services.imports.source_spans import build_source_units
from app.services.imports.split_config import SplitConfig, SplitLimits
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.imports.stages.split import run_split
from app.services.settings.binding_references import acquire_snapshot_reference
from tests.conftest import TEST_DB_SYNC_URL
from tests.test_candidate_split_stage import _create_ready_job
from tests.test_llm_split_windows import document, question, span

pytestmark = pytest.mark.usefixtures("clean_business_tables")


@pytest.fixture
def sessions(setup_database, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        engine.dispose()


def seed(db, markdown="1.A\n2.B\n", *, limits=None, ciphertext=b"not-a-real-secret"):
    job_id = _create_ready_job(
        db,
        settings.STORAGE_ROOT,
        markdown,
        [
            {"text": text, "page_idx": 0, "id": f"b{i}"}
            for i, text in enumerate(markdown.splitlines(keepends=True))
        ],
    )
    actor = uuid.uuid4()
    provider = ModelProvider(
        display_name="split-fixture",
        provider_type="openai-compatible",
        api_base_url="https://split.example/v1",
        api_key_ciphertext=ciphertext,
        api_key_mask="****test",
        is_enabled=True,
        created_by=actor,
        updated_by=actor,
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
        created_by=actor,
    )
    db.add(revision)
    db.flush()
    binding_id = uuid.uuid4()
    binding = ModelBinding(
        id=binding_id,
        purpose="llm_analyzer",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="split-fixture",
        config_version=1,
        embedding_version=f"none:llm_analyzer:{binding_id}",
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=actor,
        updated_by=actor,
        parameters={
            "schema_version": 1,
            "temperature": 0.1,
            "max_tokens": 4096,
            "timeout_seconds": 30,
            "response_format": {"type": "json_object"},
            "prompt_version": "model-hub-split-v1",
            "output_schema_version": "production-split-v1",
        },
    )
    db.add(binding)
    db.flush()
    control = db.get(ModelPurposeControl, "llm_analyzer")
    control.mode, control.active_binding_id, control.generation = (
        "managed",
        binding.id,
        1,
    )
    config = SplitConfig(
        strategy="llm",
        llm_snapshot=LlmBindingSnapshot.from_models(binding, revision),
        limits=limits or SplitLimits(core_tokens=4, context_tokens=0),
        authorized_by=actor,
        authorized_at=datetime.now(timezone.utc),
    )
    job = db.get(ImportJob, job_id)
    job.stage_inputs = config.to_inputs()
    db.flush()
    acquire_snapshot_reference(
        db,
        snapshot=config.llm_snapshot.to_stage_state(),
        owner_type="import_job",
        owner_id=job_id,
    )
    db.commit()
    return job_id


def completion(payload):
    return LlmCompletion(
        json.dumps(payload),
        LlmCallMetrics(
            role="analyzer",
            model="split-fixture",
            prompt_version="model-hub-split-v1",
            prompt_hash="a" * 64,
            prompt_chars=10,
            status_code=200,
            duration_ms=1,
            total_tokens=20,
        ),
    )


def simple_call(calls, *, db=None):
    manifest = build_source_units("1.A\n2.B\n")

    def call(_attempt, window):
        if db is not None:
            assert not db.in_transaction(), "HTTP must not hold the caller transaction"
        calls.append(window.core_start)
        i = 1 if window.core_start == 0 else 2
        return completion(document(question(f"q{i}", span(i, manifest=manifest))))

    return call


def candidate_count(db, job_id):
    return db.scalar(
        select(func.count())
        .select_from(QuestionCandidate)
        .where(QuestionCandidate.import_job_id == job_id)
    )


def test_resume_reuses_only_validated_checkpoints(sessions, monkeypatch):
    from app.models import ImportSplitWindow
    from app.services.imports.stages import llm_split

    calls = []
    with sessions() as db:
        job_id = seed(db)
        monkeypatch.setattr(llm_split, "_execute_window", simple_call(calls, db=db))
        assert run_split(db, job_id) == []
        assert calls == [0]
        assert candidate_count(db, job_id) == 0
        job = db.get(ImportJob, job_id)
        assert job.current_stage is ImportJobStage.splitting
        assert job.stage_outputs["split_usage"]["validated_windows"] == 1
        db.rollback()

        class Crash(BaseException):
            pass

        def crash(_attempt, window):
            calls.append(window.core_start)
            raise Crash()

        monkeypatch.setattr(llm_split, "_execute_window", crash)
        with pytest.raises(Crash):
            run_split(db, job_id)
        job = db.get(ImportJob, job_id)
        state = dict(job.stage_states["splitting"])
        state["attempt_expires_at"] = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        ).isoformat()
        job.stage_states = {**job.stage_states, "splitting": state}
        running = db.scalar(
            select(ImportSplitWindow).where(
                ImportSplitWindow.job_id == job_id, ImportSplitWindow.state == "running"
            )
        )
        running.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    with sessions() as db:
        monkeypatch.setattr(llm_split, "_execute_window", simple_call(calls, db=db))
        rows = run_split(db, job_id)
        assert calls == [0, 4, 4]  # First checkpoint is not paid for again.
        assert len(rows) == 2
        assert rows[0].split_evidence["content_markdown"] == "1.A\n"
        assert all(
            r.hard_gate_failed
            and "llm_split_requires_review" in r.split_evidence["hard_gate_reasons"]
            for r in rows
        )
        identifiers = [r.id for r in rows]
        rows[0].stem_text = "human edit"
        db.commit()
        repeated = run_split(db, job_id)
        assert [r.id for r in repeated] == identifiers
        assert repeated[0].stem_text == "human edit"
        assert calls == [0, 4, 4]


def test_cancel_fences_late_window_response(sessions, monkeypatch):
    from app.models import ImportSplitWindow
    from app.services.imports.stages import llm_split
    from app.services.settings.binding_references import (
        invalidate_and_release_owner,
        lock_import_job_scope,
    )

    with sessions() as db:
        job_id = seed(db)

        def late(attempt, window):
            assert not db.in_transaction()
            with sessions() as canceller:
                job = lock_import_job_scope(canceller, job_id)
                job.cancel_requested = True
                invalidate_and_release_owner(
                    canceller,
                    owner_type="import_job",
                    owner_id=job_id,
                    reason="cancelled",
                )
                canceller.commit()
            return simple_call([])(attempt, window)

        monkeypatch.setattr(llm_split, "_execute_window", late)
        with pytest.raises(ImportStageError) as error:
            run_split(db, job_id)
        assert error.value.code == "SPLIT_CANCELLED"
        assert candidate_count(db, job_id) == 0
        window = db.scalar(
            select(ImportSplitWindow).where(ImportSplitWindow.job_id == job_id)
        )
        assert window.state == "cancelled"
        assert window.result_artifact_id is None


def test_cancel_before_production_admission_finishes_cancelled(sessions, monkeypatch):
    from cryptography.fernet import Fernet
    from app.api.dependencies import Identity, UserRole
    from app.models import ImportJobStatus, ImportSplitWindow
    from app.models.production_split_budget import ProductionSplitAttempt
    from app.services.imports.control import cancel_job
    from app.services.imports.stages import llm_split
    from app.services.secrets import encrypt_secret
    from tests.conftest import TEST_DB_URL
    from tests.test_llm_execution import Gateway

    monkeypatch.setattr(
        settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode()
    )
    monkeypatch.setattr(settings, "DATABASE_URL_ASYNC", TEST_DB_URL)
    monkeypatch.setattr(
        settings, "MODEL_HUB_SPLIT_REDIS_PREFIX", f"b7-cancel:{uuid.uuid4()}"
    )
    gateway = Gateway([])
    executor = llm_split.LlmExecutor
    monkeypatch.setattr(
        llm_split, "LlmExecutor", lambda **kwargs: executor(gateway=gateway, **kwargs)
    )
    admission = llm_split.DatabaseProductionSplitAdmission
    acquire = admission.acquire

    async def cancel_then_acquire(self, *, call_context):
        async with self.session_factory() as canceller:
            await cancel_job(
                canceller,
                job_id=self.job_id,
                identity=Identity(user_id=uuid.uuid4(), role=UserRole.admin),
            )
        return await acquire(self, call_context=call_context)

    monkeypatch.setattr(admission, "acquire", cancel_then_acquire)
    with sessions() as db:
        job_id = seed(db, ciphertext=encrypt_secret("fixture-credential"))
        with pytest.raises(ImportStageError) as error:
            run_split(db, job_id)
        job = db.get(ImportJob, job_id, populate_existing=True)
        assert job.status is ImportJobStatus.cancelled
        assert job.error_code == error.value.code == "SPLIT_CANCELLED"
        assert job.error_detail["retryable"] is False
        assert job.stage_states["splitting"]["status"] == "cancelled"
        window = db.scalar(
            select(ImportSplitWindow).where(ImportSplitWindow.job_id == job_id)
        )
        assert window.state == "cancelled"
        assert window.last_error_code == "SPLIT_CANCELLED"
        assert window.result_artifact_id is None
        assert window.lease_until is None
        assert candidate_count(db, job_id) == 0
        assert gateway.calls == []
        assert db.scalar(
            select(func.count())
            .select_from(ProductionSplitAttempt)
            .where(ProductionSplitAttempt.job_id == job_id)
        ) == 0


def test_uncancelled_admission_conflict_remains_failed(sessions, monkeypatch):
    from app.models import ImportJobStatus, ImportSplitWindow
    from app.services.imports.stages import llm_split
    from app.utils.errors import BusinessError, ErrorCode

    def conflict(*_args):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "private ownership details")

    monkeypatch.setattr(llm_split, "_execute_window", conflict)
    with sessions() as db:
        job_id = seed(db)
        with pytest.raises(ImportStageError) as error:
            run_split(db, job_id)
        job = db.get(ImportJob, job_id, populate_existing=True)
        assert job.status is ImportJobStatus.failed
        assert job.error_code == error.value.code == "VERSION_CONFLICT"
        assert job.error_detail["retryable"] is False
        assert "private ownership details" not in str(error.value)
        assert candidate_count(db, job_id) == 0
        assert db.scalar(
            select(ImportSplitWindow.state).where(ImportSplitWindow.job_id == job_id)
        ) == "failed"


def test_late_failure_cannot_cancel_a_replacement_attempt(sessions, monkeypatch):
    from app.models import ImportJobStatus, ImportSplitWindow
    from app.services.imports.stages import llm_split
    from app.services.settings.binding_references import lock_import_job_scope
    from app.utils.errors import BusinessError, ErrorCode

    replacement_token = uuid.uuid4()
    with sessions() as db:
        job_id = seed(db)

        def replaced(*_args):
            assert not db.in_transaction()
            with sessions() as successor:
                job = lock_import_job_scope(successor, job_id)
                job.cancel_requested = True
                job.stage_states = {
                    **job.stage_states,
                    "splitting": {
                        **job.stage_states["splitting"],
                        "attempt_token": str(replacement_token),
                    },
                }
                window = successor.scalar(
                    select(ImportSplitWindow).where(ImportSplitWindow.job_id == job_id)
                )
                window.execution_token = replacement_token
                successor.commit()
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "execution replaced")

        monkeypatch.setattr(llm_split, "_execute_window", replaced)
        with pytest.raises(ImportStageError) as error:
            run_split(db, job_id)
        assert error.value.code == "VERSION_CONFLICT"
        job = db.get(ImportJob, job_id, populate_existing=True)
        assert job.status is ImportJobStatus.running
        assert job.error_code is None
        assert job.stage_states["splitting"]["attempt_token"] == str(replacement_token)
        assert job.stage_states["splitting"]["status"] == "running"
        window = db.scalar(
            select(ImportSplitWindow).where(ImportSplitWindow.job_id == job_id)
        )
        assert window.state == "running"
        assert window.execution_token == replacement_token
        assert window.last_error_code is None
        assert candidate_count(db, job_id) == 0


def test_finalization_rolls_back_partial_candidates(sessions, monkeypatch):
    from app.services.imports.stages import llm_split

    with sessions() as db:
        job_id = seed(db)
        calls = []
        monkeypatch.setattr(llm_split, "_execute_window", simple_call(calls, db=db))
        run_split(db, job_id)
        inserted = []

        def interrupt(_mapper, _connection, target):
            inserted.append(target.source_order)
            if target.source_order == 2:
                raise RuntimeError("private crash details")

        event.listen(QuestionCandidate, "before_insert", interrupt)
        try:
            with pytest.raises(ImportStageError) as error:
                run_split(db, job_id)
            assert "private crash details" not in str(error.value)
        finally:
            event.remove(QuestionCandidate, "before_insert", interrupt)
        assert inserted == [1, 2]
        assert candidate_count(db, job_id) == 0
        assert db.get(ImportJob, job_id).current_stage is ImportJobStage.splitting
        db.rollback()
        rows = run_split(db, job_id)
        assert len(rows) == 2
        assert calls == [0, 4]


@pytest.mark.parametrize("damage", ["missing", "checksum"])
def test_bad_checkpoint_is_not_silently_recomputed(sessions, monkeypatch, damage):
    from app.models import ImportSplitWindow
    from app.services.imports.stages import llm_split

    with sessions() as db:
        job_id = seed(db)
        calls = []
        monkeypatch.setattr(llm_split, "_execute_window", simple_call(calls, db=db))
        run_split(db, job_id)
        window = db.scalar(
            select(ImportSplitWindow).where(ImportSplitWindow.job_id == job_id)
        )
        artifact = db.get(ProcessingArtifact, window.result_artifact_id)
        file = db.get(File, artifact.file_id)
        path = Path(settings.STORAGE_ROOT) / file.storage_key
        if damage == "missing":
            path.unlink()
        else:
            path.write_bytes(b"corrupt checkpoint")
        db.rollback()
        with pytest.raises(ImportStageError) as error:
            run_split(db, job_id)
        assert error.value.code == "SPLIT_CHECKPOINT_INVALID"
        assert error.value.retryable is False
        assert calls == [0]
        assert candidate_count(db, job_id) == 0


def test_one_replan_retains_cost_history_and_complete_core_partition(
    sessions, monkeypatch
):
    from app.models import ImportSplitWindow
    from app.services.imports.stages import llm_split

    source = build_source_units("1.A\nend\n")
    calls = []
    with sessions() as db:
        job_id = seed(db, "1.A\nend\n")

        def call(_attempt, window):
            calls.append((window.core_start, window.replan_index))
            if window.core_start == 4:
                return completion(document())
            return completion(
                document(
                    question(
                        "a",
                        span(1, 2 if window.replan_index else 1, manifest=source),
                        complete=bool(window.replan_index),
                    )
                )
            )

        monkeypatch.setattr(llm_split, "_execute_window", call)
        assert run_split(db, job_id) == []
        assert run_split(db, job_id) == []
        rows = run_split(db, job_id)
        assert len(rows) == 1
        assert calls == [(0, 0), (0, 1), (4, 0)]
        assert rows[0].markdown_span == {"start": 0, "end": 8}
        states = db.scalars(
            select(ImportSplitWindow.state).where(ImportSplitWindow.job_id == job_id)
        ).all()
        assert sorted(states) == ["superseded", "validated", "validated"]


def test_dispatcher_keeps_unfinished_split_in_splitting(sessions, monkeypatch):
    from app.services.imports.stages import llm_split
    from app.tasks.import_pipeline.dispatcher import run_import_job

    with sessions() as db:
        job_id = seed(db)
        calls = []
        monkeypatch.setattr(llm_split, "_execute_window", simple_call(calls, db=db))
        assert run_import_job(db, job_id) is True
        assert db.get(ImportJob, job_id).current_stage is ImportJobStage.splitting
        assert candidate_count(db, job_id) == 0
        db.rollback()
        assert run_import_job(db, job_id) is True
        assert db.get(ImportJob, job_id).current_stage is ImportJobStage.embedding
        assert candidate_count(db, job_id) == 2


def test_rule_pipeline_does_not_call_llm(sessions, monkeypatch):
    from app.services.imports.stages import llm_split

    with sessions() as db:
        job_id = _create_ready_job(
            db, settings.STORAGE_ROOT, "1. 已知函数求值\n2. 证明结论成立", []
        )

        def forbidden(*_args):
            raise AssertionError("rule must not dispatch an LLM")

        monkeypatch.setattr(llm_split, "_execute_window", forbidden)
        rows = run_split(db, job_id)
        assert len(rows) == 2
        assert all(
            "llm_split_requires_review" not in r.split_evidence["hard_gate_reasons"]
            for r in rows
        )


def test_dependency_error_is_redacted_and_preserves_retryability(sessions, monkeypatch):
    from app.services.imports.stages import llm_split
    from app.utils.errors import BusinessError, ErrorCode

    with sessions() as db:
        job_id = seed(db)

        def unavailable(*_args):
            raise BusinessError(
                ErrorCode.SPLIT_DEPENDENCY_UNAVAILABLE, "private database URL"
            )

        monkeypatch.setattr(llm_split, "_execute_window", unavailable)
        with pytest.raises(ImportStageError) as error:
            run_split(db, job_id)
        assert error.value.code == "SPLIT_DEPENDENCY_UNAVAILABLE"
        assert error.value.retryable is True
        assert "private database URL" not in str(error.value)
        assert candidate_count(db, job_id) == 0


def test_changed_source_after_dispatch_rejects_checkpoint(sessions, monkeypatch):
    from app.services.imports.stages import llm_split

    with sessions() as db:
        job_id = seed(db)

        def changed(attempt, window):
            path = (
                Path(settings.STORAGE_ROOT)
                / attempt.source.markdown_artifact.storage_key
            )
            path.write_bytes(b"changed source")
            return simple_call([])(attempt, window)

        monkeypatch.setattr(llm_split, "_execute_window", changed)
        with pytest.raises(ImportStageError) as error:
            run_split(db, job_id)
        assert error.value.code == "SPLIT_ARTIFACT_CHANGED"
        assert candidate_count(db, job_id) == 0


def test_checkpoint_pointer_swap_is_fenced_at_finalize(sessions, monkeypatch):
    from app.models import ImportSplitWindow
    from app.services.imports.stages import llm_split

    with sessions() as db:
        job_id = seed(db)
        monkeypatch.setattr(llm_split, "_execute_window", simple_call([]))
        run_split(db, job_id)
        original = llm_split._finalize

        def swapped(db, *args):
            row = db.scalar(
                select(ImportSplitWindow).where(ImportSplitWindow.job_id == job_id)
            )
            row.result_artifact_id = db.scalar(
                select(ProcessingArtifact.id).where(
                    ProcessingArtifact.import_job_id == job_id,
                    ProcessingArtifact.artifact_type == "mineru_markdown",
                )
            )
            db.commit()
            return original(db, *args)

        monkeypatch.setattr(llm_split, "_finalize", swapped)
        with pytest.raises(ImportStageError) as error:
            run_split(db, job_id)
        assert error.value.code == "SPLIT_CHECKPOINT_INVALID"
        assert candidate_count(db, job_id) == 0


@pytest.mark.asyncio
async def test_non_retryable_split_does_not_reauthorize_the_same_job(
    sessions, monkeypatch
):
    from app.services.imports.stages import llm_split
    from app.services.imports.control import retry_job
    from app.api.dependencies import Identity, UserRole
    from app.utils.errors import BusinessError
    from tests.conftest import TestSessionLocal

    with sessions() as db:
        job_id = seed(db)
        monkeypatch.setattr(
            llm_split, "_execute_window", lambda *_: completion({"invalid": True})
        )
        with pytest.raises(ImportStageError):
            run_split(db, job_id)
    async with TestSessionLocal() as db:
        with pytest.raises(BusinessError) as error:
            await retry_job(
                db,
                job_id=job_id,
                identity=Identity(user_id=uuid.uuid4(), role=UserRole.admin),
            )
        assert error.value.code.value == "TASK_NOT_RETRYABLE"


def test_failed_split_is_not_automatically_redispatched(sessions, monkeypatch):
    from app.services.imports.stages import llm_split
    from app.tasks.import_pipeline.dispatcher import run_import_job
    from app.models import ImportJobStatus

    with sessions() as db:
        job_id = seed(db)
        db.get(ImportJob, job_id).status = ImportJobStatus.failed
        db.commit()

        def forbidden(*_args):
            raise AssertionError("failed job was dispatched without a user retry")

        monkeypatch.setattr(llm_split, "_execute_window", forbidden)
        assert run_import_job(db, job_id) is False


@pytest.mark.asyncio
async def test_deletion_removes_checkpoints_before_artifacts_not_budget_spend(
    sessions, monkeypatch
):
    from app.models import ImportJobStatus, ImportSplitWindow
    from app.models.production_split_budget import ProductionSplitBudgetCounter
    from app.services.imports.deletion import delete_import
    from app.services.imports.stages import llm_split
    from app.api.dependencies import Identity, UserRole
    from tests.conftest import TestSessionLocal

    with sessions() as db:
        job_id = seed(db)
        monkeypatch.setattr(llm_split, "_execute_window", simple_call([]))
        run_split(db, job_id)
        db.get(ImportJob, job_id).status = ImportJobStatus.failed
        db.add(
            ProductionSplitBudgetCounter(
                scope="job", scope_id=job_id, limit_units=100000, charged_units=17
            )
        )
        db.commit()
    async with TestSessionLocal() as db:
        result = await delete_import(
            db, job_id, actor=Identity(user_id=uuid.uuid4(), role=UserRole.admin)
        )
        assert result.deleted_artifacts == 4
        assert await db.scalar(select(func.count()).select_from(ImportSplitWindow)) == 0
        spent = await db.scalar(
            select(ProductionSplitBudgetCounter.charged_units).where(
                ProductionSplitBudgetCounter.scope_id == job_id
            )
        )
        assert spent == 17


def test_real_split_executor_uses_budget_and_metadata_across_worker_loops(
    sessions, monkeypatch
):
    from cryptography.fernet import Fernet
    from app.models import ModelCallAttempt
    from app.models.production_split_budget import ProductionSplitAttempt
    from app.services.secrets import encrypt_secret
    from app.services.imports.stages import llm_split
    from tests.conftest import TEST_DB_URL
    from tests.test_llm_execution import Gateway, _payload

    monkeypatch.setattr(
        settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode()
    )
    monkeypatch.setattr(settings, "DATABASE_URL_ASYNC", TEST_DB_URL)
    monkeypatch.setattr(
        settings, "MODEL_HUB_SPLIT_REDIS_PREFIX", f"b7-wire:{uuid.uuid4()}"
    )
    manifest = build_source_units("1.A\n2.B\n")
    gateway = Gateway(
        [
            _payload(
                json.dumps(document(question(f"q{i}", span(i, manifest=manifest))))
            )
            for i in (1, 2)
        ]
    )
    executor = llm_split.LlmExecutor
    monkeypatch.setattr(
        llm_split, "LlmExecutor", lambda **kwargs: executor(gateway=gateway, **kwargs)
    )
    with sessions() as db:
        job_id = seed(db, ciphertext=encrypt_secret("fixture-credential"))
        assert run_split(db, job_id) == []
        rows = run_split(db, job_id)
        assert len(rows) == 2
        assert len(gateway.calls) == 2
        assert (
            db.get(ImportJob, job_id).stage_outputs["split_usage"]["consumed_units"]
            == 34
        )
        assert (
            db.scalar(
                select(func.count())
                .select_from(ProductionSplitAttempt)
                .where(ProductionSplitAttempt.job_id == job_id)
            )
            == 2
        )
        metadata = db.scalars(
            select(ModelCallAttempt).where(ModelCallAttempt.task_id == job_id)
        ).all()
        assert len(metadata) == 2
        assert all(row.operation == "production_split" for row in metadata)


def test_checkpoint_migration_matches_metadata_and_refuses_nonempty_rollback(
    sessions, monkeypatch
):
    from alembic import command
    from alembic.config import Config
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from app.database import Base
    from app.models import ImportSplitWindow
    from app.services.imports.stages import llm_split

    with sessions() as db:
        assert (
            compare_metadata(MigrationContext.configure(db.connection()), Base.metadata)
            == []
        )
        db.rollback()
        job_id = seed(db)
        monkeypatch.setattr(llm_split, "_execute_window", simple_call([]))
        run_split(db, job_id)
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", TEST_DB_SYNC_URL)
    with pytest.raises(RuntimeError, match="checkpoints require"):
        command.downgrade(config, "0032_production_split_budget")
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(ImportSplitWindow)) == 1
