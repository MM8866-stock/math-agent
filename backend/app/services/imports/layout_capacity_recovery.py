"""显式恢复容量失败：只替换定位容量快照，同源解析产物保持原样。"""

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import uuid

from sqlalchemy import func, select

from app.clients.split_constants import LAYOUT_PURPOSE
from app.models import (
    AuditEvent, ImportJob, ImportJobStage, ImportJobStatus, ModelBinding,
    ModelBindingStatus, ProcessingArtifact, QuestionCandidate,
)
from app.schemas.layout_capacity import LayoutCapacityRecoveryRequest
from app.services.imports.layout_config import mineru_layout_config_recoverable
from app.services.imports.limits import MAX_LAYOUT_INPUT_CHARS
from app.services.imports.mineru_layout_adapter import MineruLayoutError, label_leaves, load_mineru_layout
from app.services.imports.mineru_snapshot import mineru_fingerprint, require_mineru_snapshot
from app.services.imports.recognition import locating_execution_error, reuse_enabled
from app.services.settings.layout_capacity import CAPACITY_VERSION_KIND, require_capacity_admin, validate_layout_capacity_activation
from app.services.settings.model_bindings import _chat_version_lock
from app.utils.errors import BusinessError, ErrorCode
from app.services.imports.worker_leases import restore_import_trace
from app.utils.tracing import trace_context

RECOVERY_STATE = "layout_capacity_recovery"
_LATER_STAGES = (
    "cropping_questions", "awaiting_region_review", "extracting_questions",
    "splitting", "embedding", "deduplicating", "routing", "question_review",
)


def _conflict(message):
    raise BusinessError(ErrorCode.VERSION_CONFLICT, message)


def _validate_source(db, job, body):
    from app.services.imports.stages.layout import _label_blocks_payload, _read_standard_pdf
    from app.services.imports.stages.prepare_pdf import ImportStageError
    from app.services.imports.stages.mineru import _validate_existing_artifact

    states, outputs = job.stage_states or {}, job.stage_outputs or {}
    prepared = outputs.get("preparing_pdf") or {}
    try:
        artifact = db.get(ProcessingArtifact, uuid.UUID(str(prepared.get("artifact_id"))))
    except (ValueError, TypeError):
        _conflict("Standard PDF reference is invalid")
    if (
        artifact is None or artifact.import_job_id != job.id
        or artifact.artifact_type != "standard_pdf"
        or artifact.checksum != body.expected_source_sha256
        or prepared.get("checksum") != body.expected_source_sha256
        or states.get("preparing_pdf", {}).get("status") != "succeeded"
        or states.get("mineru", {}).get("status") != "succeeded"
        or states.get("mineru", {}).get("standard_pdf_checksum") != body.expected_source_sha256
        or states.get("mineru", {}).get("mineru_fingerprint") != mineru_fingerprint(
            body.expected_source_sha256, (job.stage_inputs or {}).get("mineru_config") or {},
        )
    ):
        _conflict("Standard PDF or MinerU source fingerprint changed")
    artifact_evidence = []
    try:
        require_mineru_snapshot((job.stage_inputs or {}).get("mineru_config"))
        references = states["mineru"].get("artifact_ids") or {}
        if references != outputs.get("mineru") or not references.get("raw_json"):
            _conflict("Complete MinerU artifact references are unavailable")
        groups = {
            "markdown": [references.get("markdown")],
            "content_list": [references.get("content_list")],
            "raw_json": references["raw_json"],
            "image": references.get("images", []),
        }
        for kind, artifact_ids in groups.items():
            if not isinstance(artifact_ids, list):
                _conflict("MinerU artifact references are invalid")
            for artifact_id in artifact_ids:
                try:
                    parsed_id = uuid.UUID(str(artifact_id))
                except (ValueError, TypeError):
                    _conflict("MinerU artifact reference is invalid")
                stored = db.get(ProcessingArtifact, parsed_id)
                if (
                    stored is None or stored.import_job_id != job.id
                    or stored.stage != ImportJobStage.mineru
                    or stored.artifact_type != f"mineru_{kind}"
                ):
                    _conflict("MinerU artifact reference does not belong to the source")
                _validate_existing_artifact(db, stored)
                artifact_evidence.append({"artifact_id": str(stored.id), "sha256": stored.checksum})
        pdf_bytes, digest = _read_standard_pdf(db, {"job_id": job.id})
        adapted = load_mineru_layout(db, job.id, pdf_bytes)
        leaves = label_leaves(adapted)
        if digest != body.expected_source_sha256 or not adapted.get("ok") or not leaves:
            _conflict("Complete same-source MinerU layout is unavailable")
        # 容量证明必须使用本任务协议的完整输入，不得漏掉 v6 原文绑定。
        from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6
        text_bindings = (job.stage_inputs.get("layout_config") or {}).get("label_schema_version") == LABEL_SCHEMA_VERSION_V6
        # 证明此次错误确实由旧字符容量造成，而不是缺页/超块数等其他容量。
        try:
            _label_blocks_payload(leaves, max_chars=body.expected_max_input_chars, text_bindings=text_bindings)
        except ImportStageError as exc:
            if exc.code != "REGION_LAYOUT_TOO_LARGE":
                raise
        else:
            _conflict("Complete payload already fits the old capacity")
        payload = _label_blocks_payload(leaves, max_chars=MAX_LAYOUT_INPUT_CHARS, text_bindings=text_bindings)
    except (ImportStageError, MineruLayoutError) as exc:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Source integrity or complete layout capacity check failed") from exc
    return {
        "source_sha256": digest, "source_artifact_id": adapted["source_artifact_id"],
        "artifact_hash": adapted["artifact_hash"], "artifact_sha256": adapted["artifact_sha256"],
        "payload_sha256": hashlib.sha256(payload.encode()).hexdigest(),
        "payload_chars": len(payload), "page_count": adapted["page_count"], "leaf_blocks": len(leaves),
        "mineru_fingerprint": states["mineru"]["mineru_fingerprint"],
        "mineru_artifacts": artifact_evidence,
    }


async def recover_layout_capacity(db, *, job_id, body: LayoutCapacityRecoveryRequest, actor):
    """返回 (job, dispatched)；同 operation/request 只读返回，不重置调用预占。"""
    require_capacity_admin(actor)
    # 与配置激活同一用途锁；保证读取 target active 后不会被并发切换。
    await db.execute(select(func.pg_advisory_xact_lock(_chat_version_lock(LAYOUT_PURPOSE))))
    job = await db.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update().execution_options(populate_existing=True))
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    trace_id = await db.run_sync(lambda sync: restore_import_trace(sync, job))
    with trace_context(trace_id):
        request = body.model_dump(mode="json")
        states, inputs, outputs = job.stage_states or {}, job.stage_inputs or {}, job.stage_outputs or {}
        previous = states.get(RECOVERY_STATE)
        if previous is not None:
            if previous.get("operation_id") != str(body.operation_id) or previous.get("request") != request:
                _conflict("This job already has a capacity recovery operation")
            await db.commit()
            return job, False
        # 容量恢复会重新执行定位：旧协议快照在改写绑定、预占调用或排队前就拒绝，不刷新历史协议。
        retired = locating_execution_error(inputs)
        if retired:
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, retired)
        located = states.get("locating_questions") or {}
        if (
            job.status is not ImportJobStatus.failed or job.cancel_requested
            or job.current_stage != ImportJobStage.locating_questions
            or job.error_code != "REGION_LAYOUT_TOO_LARGE"
            or located.get("status") != "failed"
            or (located.get("error") or {}).get("code") != "REGION_LAYOUT_TOO_LARGE"
            or type(located.get("external_calls")) is not int or located["external_calls"] != 0
            or not reuse_enabled(inputs)
            or not mineru_layout_config_recoverable(inputs.get("layout_config"))
            or outputs.get("regions")
            or any(outputs.get(stage) for stage in _LATER_STAGES)
            or any(states.get(stage) not in (None, {}, {"status": "pending"}) for stage in _LATER_STAGES)
        ):
            _conflict("Only untouched zero-call locating capacity failures on the new reuse pipeline may be recovered")
        if await db.scalar(select(QuestionCandidate.id).where(QuestionCandidate.import_job_id == job.id).limit(1)):
            _conflict("Job already has question candidates")
        if await db.scalar(select(ProcessingArtifact.id).where(
            ProcessingArtifact.import_job_id == job.id,
            ProcessingArtifact.stage.not_in((ImportJobStage.preparing_pdf, ImportJobStage.mineru)),
        ).limit(1)):
            _conflict("Job already has layout or downstream artifacts")
        snapshot = inputs.get("layout_binding") or {}
        parameters = snapshot.get("request_parameters") or {}
        if (
            snapshot.get("binding_id") != str(body.expected_binding_id)
            or snapshot.get("config_version") != body.expected_config_version
            or snapshot.get("purpose") != LAYOUT_PURPOSE or snapshot.get("shared_from")
            or parameters.get("max_input_chars") != body.expected_max_input_chars
        ):
            _conflict("Frozen dedicated layout binding or capacity changed")
        source = await db.get(ModelBinding, body.expected_binding_id)
        target = await db.scalar(select(ModelBinding).where(ModelBinding.id == body.target_binding_id).with_for_update().execution_options(populate_existing=True))
        provenance = (target.migration_evidence or {}) if target else {}
        if (
            source is None or source.config_version != body.expected_config_version or source.purpose != LAYOUT_PURPOSE
            or target is None or target.config_version != body.target_config_version
            or target.status is not ModelBindingStatus.active or not target.is_enabled or target.purpose != LAYOUT_PURPOSE
            or provenance.get("kind") != CAPACITY_VERSION_KIND
            or provenance.get("source_binding_id") != str(source.id)
            or provenance.get("source_config_version") != source.config_version
            or target.provider_revision_id != source.provider_revision_id
            or target.provider_id != source.provider_id or target.model_name != source.model_name
            or {**source.parameters, "max_input_chars": MAX_LAYOUT_INPUT_CHARS} != target.parameters
            or snapshot.get("provider_version") != provenance.get("provider_version")
            or snapshot.get("provider_id") != str(source.provider_id)
            or snapshot.get("model_name") != source.model_name
            or any(value != source.parameters.get(key) for key, value in parameters.items())
        ):
            _conflict("Target is not an active same-connection capacity-only version of the frozen binding")
        await validate_layout_capacity_activation(db, target)
        checked = await db.run_sync(lambda session: _validate_source(session, job, body))
        after = deepcopy(snapshot)
        after.update(binding_id=str(target.id), config_version=target.config_version)
        after["request_parameters"] = {**parameters, "max_input_chars": MAX_LAYOUT_INPUT_CHARS}
        marker = {
            "operation_id": str(body.operation_id), "request": request, **checked,
            "max_calls": 1, "used_calls": 0, "created_at": datetime.now(timezone.utc).isoformat(),
            "actor_user_id": str(actor.user_id), "before_snapshot": deepcopy(snapshot),
            "after_snapshot": deepcopy(after), "before_locating_state": deepcopy(located),
        }
        job.stage_inputs = {**inputs, "layout_binding": after}
        job.stage_states = {**states, RECOVERY_STATE: marker}
        job.status = ImportJobStatus.queued
        job.finished_at = None
        job.celery_task_id = None
        job.error_code = None
        job.error_detail = None
        db.add(AuditEvent(
            entity_type="import_job", entity_id=job.id, action="import.layout_capacity_recovered",
            actor_user_id=actor.user_id, actor_role=actor.role.value,
            import_job_id=job.id, paper_id=job.paper_id,
            changes={"layout_binding": {"old": snapshot, "new": after},
                     "status": {"old": "failed", "new": "queued"}},
            evidence=marker,
        ))
        await db.commit()
        return job, True
