"""One-window production delivery with durable fencing and atomic finalization."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import time
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.llm.execution import DatabaseLlmExecutionAdmission, LlmCallContext, LlmExecutor
from app.models import (
    File,
    ImportJobStage,
    ImportJobStatus,
    ImportSplitWindow,
    ModelCallAttempt,
    ProcessingArtifact,
)
from app.models.production_split_budget import (
    ProductionSplitAttempt,
    ProductionSplitBudgetCounter,
    ProductionSplitRuntimeReservation,
)
from app.services.imports.artifacts import store_split_checkpoint
from app.services.imports.source_spans import (
    SourceSpanValidationError,
    build_source_units,
)
from app.services.imports.split_budget import DatabaseProductionSplitAdmission
from app.services.imports.split_candidates import build_split_candidates
from app.services.imports.split_config import restore_split_config
from app.services.imports.split_windows import (
    SplitWindowPlan,
    canonical_json,
    content_hash,
    materialize_split_window,
    merge_split_windows,
    plan_split_windows,
    replan_split_window,
    validate_split_window,
)
from app.services.imports.stages import split as rule
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.settings.binding_references import (
    find_owner_reference,
    guard_owner_write,
    lock_import_job_scope,
)
from app.utils.errors import BusinessError

WINDOW_LEASE_SECONDS = 120


@dataclass(frozen=True)
class LlmSplitAttempt:
    """一次 LLM 切题尝试：来源、配置、配置摘要与引用令牌。"""
    source: rule._Attempt
    config: object
    config_hash: str
    reference_token: uuid.UUID
    saved_plan: dict | None


def _error(code, *, retryable=False):
    return ImportStageError(
        code, "大模型切题未提交部分候选，请检查任务状态后处理", retryable=retryable
    )


def _claim(db, job_id, version):
    job = lock_import_job_scope(db, job_id)
    if job is None:
        raise _error("IMPORT_JOB_NOT_FOUND")
    config = restore_split_config(job.stage_inputs or {})
    if config.strategy != "llm":
        raise _error("LLM_SPLIT_UNAVAILABLE")
    config_hash = content_hash(config.to_state())
    outputs = dict(job.stage_outputs or {})
    finalized = outputs.get("split_finalized")
    if finalized:
        if finalized.get("config_hash") != config_hash or finalized.get(
            "plan_hash"
        ) != content_hash(outputs.get("split_plan")):
            raise _error("SPLIT_CHECKPOINT_INVALID")
        rows = rule._candidate_rows(db, job.id)
        if [str(row.id) for row in rows] != finalized.get("candidate_ids"):
            raise _error("SPLIT_CHECKPOINT_INVALID")
        db.commit()
        return rows
    reference = find_owner_reference(
        db,
        owner_type="import_job",
        owner_id=job.id,
        binding_id=config.llm_snapshot.binding_id,
    )
    if job.cancel_requested:
        raise _error("SPLIT_CANCELLED")
    if reference is None or reference.released_at is not None:
        raise _error("SPLIT_ATTEMPT_STALE")
    reference_token = reference.execution_token
    guard_owner_write(
        db,
        owner_type="import_job",
        owner_id=job.id,
        binding_id=config.llm_snapshot.binding_id,
        execution_token=reference_token,
    )
    source = rule._claim(db, job_id, version, lease_seconds=WINDOW_LEASE_SECONDS)
    if isinstance(source, list):
        # A legacy/rule result is not a successful LLM finalize marker.
        raise _error("SPLIT_CHECKPOINT_INVALID")
    return LlmSplitAttempt(
        source, config, config_hash, reference_token, outputs.get("split_plan")
    )


def _guard(db, attempt, *, window_hash=None):
    job = lock_import_job_scope(db, attempt.source.job_id)
    state = dict((job.stage_states or {}).get("splitting") or {}) if job else {}
    if job is None or state.get("attempt_token") != attempt.source.token:
        raise _error("SPLIT_ATTEMPT_STALE")
    if job.cancel_requested or job.status is ImportJobStatus.cancelled:
        raise _error("SPLIT_CANCELLED")
    if rule._lease_expired(state):
        raise _error("SPLIT_ATTEMPT_STALE", retryable=True)
    if (
        content_hash(restore_split_config(job.stage_inputs or {}).to_state())
        != attempt.config_hash
    ):
        raise _error("SPLIT_CHECKPOINT_INVALID")
    guard_owner_write(
        db,
        owner_type="import_job",
        owner_id=job.id,
        binding_id=attempt.config.llm_snapshot.binding_id,
        execution_token=attempt.reference_token,
    )
    if window_hash is not None:
        window = db.scalar(
            select(ImportSplitWindow)
            .where(
                ImportSplitWindow.job_id == job.id,
                ImportSplitWindow.window_hash == window_hash,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            window is None
            or window.state != "running"
            or window.execution_token != uuid.UUID(attempt.source.token)
            or window.lease_until <= datetime.now(timezone.utc)
        ):
            raise _error("SPLIT_ATTEMPT_STALE")
    return job


def _read_source(attempt):
    source = attempt.source
    markdown = rule._read_artifact(source.markdown_artifact).decode("utf-8")
    content = json.loads(rule._read_artifact(source.content_artifact))
    json.loads(rule._read_artifact(source.raw_artifact))
    if not isinstance(content, list):
        raise _error("SPLIT_INPUT_INVALID")
    images = {}
    for path, artifact in source.image_artifacts.items():
        rule._read_artifact(artifact)
        images[path] = {
            "artifact_id": str(artifact.artifact_id),
            "source_artifact_id": str(source.markdown_artifact.artifact_id),
        }
    manifest = build_source_units(
        markdown, content, images, artifact_id=str(source.markdown_artifact.artifact_id)
    )
    if manifest.source_sha256 != source.markdown_artifact.checksum:
        raise _error("SPLIT_ARTIFACT_CHANGED")
    return manifest


def _plan(attempt, manifest):
    if attempt.saved_plan is None:
        return plan_split_windows(
            manifest, attempt.config.limits, config_hash=attempt.config_hash
        )
    plan = SplitWindowPlan.from_state(attempt.saved_plan)
    if (
        plan.source_sha256 != manifest.source_sha256
        or plan.config_hash != attempt.config_hash
        or plan.windows[-1].core_end != sum(len(u.raw_text) for u in manifest.units)
    ):
        raise _error("SPLIT_CHECKPOINT_INVALID")
    return plan


def _row(db, job_id, window_hash):
    return db.scalar(
        select(ImportSplitWindow)
        .where(
            ImportSplitWindow.job_id == job_id,
            ImportSplitWindow.window_hash == window_hash,
        )
        .execution_options(populate_existing=True)
    )


def _load_checkpoint(db, attempt, manifest, plan, window, previous):
    row = _row(db, attempt.source.job_id, window.materialized_window_hash)
    if row is None or row.state != "validated":
        db.rollback()
        return None
    try:
        if row.source_hash != plan.source_sha256 or row.config_hash != plan.config_hash:
            raise ValueError
        artifact = db.get(ProcessingArtifact, row.result_artifact_id)
        if (
            artifact is None
            or artifact.import_job_id != attempt.source.job_id
            or artifact.artifact_type != "llm_split_checkpoint"
            or artifact.artifact_version != window.materialized_window_hash
        ):
            raise ValueError
        snapshot = rule._snapshot_artifact(db, artifact)
        if snapshot.size_bytes > 2 * 1024 * 1024:
            raise ValueError
        db.rollback()
        payload = json.loads(rule._read_artifact(snapshot))
        if (
            payload["source_hash"] != plan.source_sha256
            or payload["config_hash"] != plan.config_hash
            or payload["window_hash"] != window.materialized_window_hash
            or payload["message_hash"] != window.message_hash
        ):
            raise ValueError
        result = validate_split_window(
            manifest, window, payload["document"], previous=previous
        )
        return replace(
            result,
            checkpoint_artifact_id=str(snapshot.artifact_id),
            checkpoint_checksum=snapshot.checksum,
        )
    except (ValueError, KeyError, TypeError, OSError, ImportStageError):
        db.rollback()
        raise _error("SPLIT_CHECKPOINT_INVALID") from None


def _claim_window(db, attempt, plan, window):
    job = _guard(db, attempt)
    row = _row(db, job.id, window.materialized_window_hash)
    if row is None:
        count = db.scalar(
            select(func.count())
            .select_from(ImportSplitWindow)
            .where(ImportSplitWindow.job_id == job.id)
        )
        if count >= attempt.config.limits.max_windows:
            raise _error("SPLIT_WINDOW_LIMIT")
        row = ImportSplitWindow(
            job_id=job.id,
            plan_version=plan.plan_version,
            window_hash=window.materialized_window_hash,
            source_hash=plan.source_sha256,
            config_hash=plan.config_hash,
            core={"start": window.core_start, "end": window.core_end},
            visible=window.to_state(),
        )
        db.add(row)
    elif row.state == "running" and row.lease_until > datetime.now(timezone.utc):
        raise _error("SPLIT_IN_PROGRESS", retryable=True)
    elif row.state in {"validated", "superseded", "cancelled"}:
        raise _error("SPLIT_ATTEMPT_STALE")
    if window.supersedes_window_hash:
        old = _row(db, job.id, window.supersedes_window_hash)
        if old is None or old.state != "superseded":
            raise _error("SPLIT_CHECKPOINT_INVALID")
        db.flush()
        old.superseded_by = row.id
    row.state = "running"
    row.execution_token = uuid.UUID(attempt.source.token)
    row.lease_until = datetime.now(timezone.utc) + timedelta(
        seconds=WINDOW_LEASE_SECONDS
    )
    row.last_error_code = None
    job.stage_outputs = {**(job.stage_outputs or {}), "split_plan": plan.to_state()}
    db.commit()


class _WindowAdmission(DatabaseLlmExecutionAdmission):
    def __init__(self, attempt, window, session_factory):
        super().__init__(session_factory=session_factory)
        self.attempt, self.window = attempt, window

    async def load_target(self, snapshot, *, use_fallback):
        """加载模型目标前校验窗口围栏仍有效，失效则拒绝。"""
        async with self._session_factory() as db:
            await db.run_sync(
                lambda session: _guard(
                    session,
                    self.attempt,
                    window_hash=self.window.materialized_window_hash,
                )
            )
            await db.rollback()
        return await super().load_target(snapshot, use_fallback=use_fallback)


async def _execute_async(attempt, window):
    # Each synchronous Celery delivery owns its event loop. NullPool prevents
    # an asyncpg connection from leaking into the next asyncio.run invocation.
    engine = create_async_engine(settings.DATABASE_URL_ASYNC, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    context = LlmCallContext(
        logical_call_id=uuid.uuid4(),
        task_id=attempt.source.job_id,
        budget_scope="production_split",
        deadline=time.monotonic() + attempt.config.limits.window_deadline_ms / 1000,
    )
    try:
        executor = LlmExecutor(admission=_WindowAdmission(attempt, window, factory))
        return await executor.execute_llm_production_split(
            attempt.config.llm_snapshot,
            window.messages,
            context,
            split_admission=DatabaseProductionSplitAdmission(
                job_id=attempt.source.job_id,
                window_hash=window.materialized_window_hash,
                session_factory=factory,
            ),
        )
    finally:
        await engine.dispose()


def _execute_window(attempt, window):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_execute_async(attempt, window))
    raise RuntimeError("Production split runner must execute in the synchronous worker")


def _usage(db, job, config):
    windows = list(
        db.scalars(select(ImportSplitWindow).where(ImportSplitWindow.job_id == job.id))
    )
    for window in windows:
        attempts = list(
            db.scalars(
                select(ProductionSplitAttempt).where(
                    ProductionSplitAttempt.job_id == job.id,
                    ProductionSplitAttempt.window_hash == window.window_hash,
                )
            )
        )
        window.attempts_used = sum(a.dispatch_started_at is not None for a in attempts)
        window.consumed_units = sum(a.charged_units or 0 for a in attempts)
        logical_ids = {a.logical_call_id for a in attempts}
        window.runtime_ms = (
            int(
                db.scalar(
                    select(
                        func.coalesce(
                            func.sum(ProductionSplitRuntimeReservation.charged_ms), 0
                        )
                    ).where(
                        ProductionSplitRuntimeReservation.logical_call_id.in_(
                            logical_ids
                        )
                    )
                )
                or 0
            )
            if logical_ids
            else 0
        )
    counter = db.scalar(
        select(ProductionSplitBudgetCounter).where(
            ProductionSplitBudgetCounter.scope == "job",
            ProductionSplitBudgetCounter.scope_id == job.id,
        )
    )
    fallback = (
        db.scalar(
            select(ModelCallAttempt.attempt_id)
            .where(
                ModelCallAttempt.task_id == job.id,
                ModelCallAttempt.operation == "production_split",
                ModelCallAttempt.fallback_reason.is_not(None),
            )
            .limit(1)
        )
        is not None
    )
    usage = {
        "validated_windows": sum(w.state == "validated" for w in windows),
        "total_windows": len(
            (job.stage_outputs or {}).get("split_plan", {}).get("windows", [])
        ),
        "consumed_units": counter.charged_units if counter else 0,
        "limit_units": config.limits.job_units,
        "runtime_ms": counter.charged_runtime_ms if counter else 0,
        "runtime_limit_ms": config.limits.job_runtime_ms,
        "fallback_used": fallback,
    }
    job.stage_outputs = {**(job.stage_outputs or {}), "split_usage": usage}
    return usage


def _release_stage(job, usage):
    state = {
        **job.stage_states["splitting"],
        "attempt_token": None,
        "attempt_expires_at": None,
        "progress": usage["validated_windows"] / max(1, usage["total_windows"]),
    }
    job.stage_states = {**job.stage_states, "splitting": state}


def _checkpoint(db, attempt, plan, result):
    _verify_source_files(attempt)
    window = result.window
    stored = store_split_checkpoint(
        {
            "source_hash": plan.source_sha256,
            "config_hash": plan.config_hash,
            "window_hash": window.materialized_window_hash,
            "message_hash": window.message_hash,
            "document": result.spans.document.model_dump(mode="json"),
        }
    )
    job = _guard(db, attempt, window_hash=window.materialized_window_hash)
    if canonical_json((job.stage_outputs or {}).get("split_plan")) != canonical_json(
        plan.to_state()
    ):
        raise _error("SPLIT_CHECKPOINT_INVALID")
    row = _row(db, job.id, window.materialized_window_hash)
    file = File(
        storage_key=stored.storage_key,
        original_filename=stored.original_filename,
        mime_type=stored.mime_type,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        file_type="llm_split_checkpoint",
    )
    db.add(file)
    db.flush()
    artifact = ProcessingArtifact(
        import_job_id=job.id,
        file_id=file.id,
        stage=ImportJobStage.splitting,
        artifact_type="llm_split_checkpoint",
        artifact_version=window.materialized_window_hash,
        checksum=stored.sha256,
        artifact_metadata={
            "source_hash": plan.source_sha256,
            "config_hash": plan.config_hash,
            "window_hash": window.materialized_window_hash,
        },
    )
    db.add(artifact)
    db.flush()
    row.result_artifact_id, row.state, row.lease_until = artifact.id, "validated", None
    usage = _usage(db, job, attempt.config)
    # Keep this delivery's stage token through a possible immediate finalize.
    job.stage_states = {
        **job.stage_states,
        "splitting": {
            **job.stage_states["splitting"],
            "progress": usage["validated_windows"] / max(1, usage["total_windows"]),
        },
    }
    db.commit()
    return replace(
        result,
        checkpoint_artifact_id=str(artifact.id),
        checkpoint_checksum=stored.sha256,
    )


def _replan(db, attempt, manifest, plan, index):
    updated = replan_split_window(manifest, plan, index, attempt.config.limits)
    job = _guard(db, attempt, window_hash=plan.windows[index].materialized_window_hash)
    row = _row(db, job.id, plan.windows[index].materialized_window_hash)
    row.state, row.last_error_code, row.lease_until = (
        "superseded",
        "SPLIT_BOUNDARY_INCOMPLETE",
        None,
    )
    job.stage_outputs = {**job.stage_outputs, "split_plan": updated.to_state()}
    usage = _usage(db, job, attempt.config)
    _release_stage(job, usage)
    db.commit()


def _finalize(db, attempt, manifest, plan, results):
    _verify_source_files(attempt)
    merged = merge_split_windows(manifest, plan, results, attempt.config.limits)
    plan_hash = content_hash(plan.to_state())
    rows = build_split_candidates(
        manifest, merged, attempt.source, attempt.config, plan_hash=plan_hash
    )
    job = _guard(db, attempt)
    if canonical_json(job.stage_outputs.get("split_plan")) != canonical_json(
        plan.to_state()
    ):
        raise _error("SPLIT_CHECKPOINT_INVALID")
    for result in results:
        window = _row(db, job.id, result.window.materialized_window_hash)
        if (
            window is None
            or window.state != "validated"
            or window.result_artifact_id is None
            or window.source_hash != plan.source_sha256
            or window.config_hash != plan.config_hash
            or str(window.result_artifact_id) != result.checkpoint_artifact_id
        ):
            raise _error("SPLIT_CHECKPOINT_INVALID")
        artifact = db.get(ProcessingArtifact, window.result_artifact_id)
        if artifact is None or artifact.checksum != result.checkpoint_checksum:
            raise _error("SPLIT_CHECKPOINT_INVALID")
    if rule._candidate_rows(db, job.id):
        raise _error("SPLIT_CHECKPOINT_INVALID")
    db.add_all(rows)
    db.flush()
    usage = _usage(db, job, attempt.config)
    state = {
        **job.stage_states["splitting"],
        "status": "succeeded",
        "progress": 1.0,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "candidate_count": len(rows),
        "hard_gate_count": len(rows),
        "error": None,
    }
    job.stage_states = {**job.stage_states, "splitting": state}
    job.stage_outputs = {
        **job.stage_outputs,
        "splitting": {"candidate_count": len(rows)},
        "split_usage": usage,
        "split_finalized": {
            "config_hash": plan.config_hash,
            "source_hash": plan.source_sha256,
            "plan_hash": plan_hash,
            "candidate_ids": [str(r.id) for r in rows],
        },
    }
    job.current_stage = ImportJobStage.embedding
    job.progress = max(job.progress or Decimal("0"), rule.SPLIT_PROGRESS)
    job.status = ImportJobStatus.running
    rule._audit(
        db,
        job,
        "import.llm_split_succeeded",
        evidence={"candidate_count": len(rows), "window_count": len(results)},
    )
    db.commit()
    return rows


def _fail(db, job_id, attempt, error) -> ImportStageError:
    db.rollback()
    job = lock_import_job_scope(db, job_id)
    if job is None:
        db.rollback()
        return error
    if (
        attempt is not None
        and (job.stage_states or {}).get("splitting", {}).get("attempt_token")
        != attempt.source.token
    ):
        db.rollback()
        return error
    # Cancellation can revoke admission before the next checkpoint guard runs.
    # Resolve it under the owner lock, only after fencing out older attempts.
    if job.cancel_requested or job.status is ImportJobStatus.cancelled:
        error = _error("SPLIT_CANCELLED")
    if attempt is not None:
        for window in db.scalars(
            select(ImportSplitWindow).where(
                ImportSplitWindow.job_id == job.id,
                ImportSplitWindow.state == "running",
                ImportSplitWindow.execution_token == uuid.UUID(attempt.source.token),
            )
        ):
            window.state = "cancelled" if error.code == "SPLIT_CANCELLED" else "failed"
            window.last_error_code, window.lease_until = error.code, None
        _usage(db, job, attempt.config)
    rule._mark_failed(db, job, error)
    db.commit()
    return error


def _verify_source_files(attempt):
    """Recheck the immutable input outside all write transactions."""
    source = attempt.source
    for snapshot in (
        source.markdown_artifact,
        source.content_artifact,
        source.raw_artifact,
        *source.image_artifacts.values(),
    ):
        rule._read_artifact(snapshot)


def run_llm_split(db, job_id, *, version=None):
    """按窗口依次执行 LLM 切题并在全部完成后原子落库，失败时记录任务错误。"""
    attempt = None
    try:
        attempt = _claim(db, job_id, version)
        if isinstance(attempt, list):
            return attempt
        manifest = _read_source(attempt)
        plan = _plan(attempt, manifest)
        results = []
        executed = False
        for index in range(len(plan.windows)):
            window = materialize_split_window(
                manifest, plan, index, tuple(results), attempt.config.limits
            )
            plan = replace(
                plan,
                windows=(*plan.windows[:index], window, *plan.windows[index + 1 :]),
            )
            checkpoint = _load_checkpoint(
                db, attempt, manifest, plan, window, tuple(results)
            )
            if checkpoint is not None:
                results.append(checkpoint)
                continue
            if executed:
                break
            _claim_window(db, attempt, plan, window)
            completion = _execute_window(attempt, window)
            if completion.output_truncated:
                raise _error("OUTPUT_TRUNCATED")
            try:
                result = validate_split_window(
                    manifest, window, completion.content, previous=tuple(results)
                )
            except SourceSpanValidationError as error:
                if error.code == "SPLIT_BOUNDARY_INCOMPLETE":
                    _replan(db, attempt, manifest, plan, index)
                    return []
                raise
            result = _checkpoint(db, attempt, plan, result)
            results.append(result)
            executed = True
        if len(results) == len(plan.windows):
            # Recovering all checkpoints does not execute any HTTP. Persist the
            # identical materialized plan before the final CAS when necessary.
            job = _guard(db, attempt)
            job.stage_outputs = {**job.stage_outputs, "split_plan": plan.to_state()}
            db.commit()
            return _finalize(db, attempt, manifest, plan, results)
        job = _guard(db, attempt)
        # Do not freeze an unsent successor: its registry is derived only when
        # its own delivery begins after all preceding checkpoints are accepted.
        usage = _usage(db, job, attempt.config)
        _release_stage(job, usage)
        db.commit()
        return []
    except ImportStageError as error:
        if error.code not in {"SPLIT_IN_PROGRESS", "SPLIT_ATTEMPT_STALE"}:
            raise _fail(db, job_id, attempt, error) from None
        else:
            db.rollback()
        raise
    except SourceSpanValidationError as error:
        safe = _error(error.code)
        raise _fail(db, job_id, attempt, safe) from None
    except BusinessError as error:
        transient = error.code.value in {
            "UPSTREAM_TIMEOUT",
            "UPSTREAM_ERROR",
            "SPLIT_DEPENDENCY_UNAVAILABLE",
            "RATE_LIMITED",
        }
        safe = _error(
            error.code.value,
            retryable=transient and (error.details or {}).get("retryable", True),
        )
        raise _fail(db, job_id, attempt, safe) from None
    except (ValueError, UnicodeError, OSError):
        safe = _error("SPLIT_INPUT_INVALID")
        raise _fail(db, job_id, attempt, safe) from None
    except Exception:
        safe = _error("SPLIT_FAILED", retryable=True)
        raise _fail(db, job_id, attempt, safe) from None
