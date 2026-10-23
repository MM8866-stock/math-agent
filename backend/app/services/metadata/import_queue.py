"""新正式题发布时写入既有元数据持久队列；事务内没有 broker/LLM 调用。"""

import hashlib
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace

from sqlalchemy import func, select

from app.config import settings
from app.models import AuditEvent, ImportBatch, Paper
from app.models.question_metadata import QuestionMetadataRun
from app.services.imports.metadata_analysis import NAMESPACE, SCHEMA, selected_course_scope
from app.services.metadata.pipeline import recorded_run_model
from app.services.metadata.snapshot import (
    MetadataRunFailure,
    assert_question_supported,
    build_question_snapshot_sync,
)
from app.utils.errors import BusinessError
from app.utils.tracing import get_trace_id, new_trace_id


def enqueue_import_metadata_sync(db, *, question, job) -> QuestionMetadataRun | None:
    """调用方只在创建新题且附图引用 flush 后调用；沿用发布事务，不提交、不补跑旧题。

    业务输入/配置失败写可观察 failed run（坏课程范围无法满足 run 表约束时写审计）；
    数据库错误、结构错误不捕获，避免损坏事务被伪装成普通分析失败。
    """
    if job is None:
        return None
    inputs = job.stage_inputs or {}
    try:
        scope = selected_course_scope(inputs)
    except BusinessError:
        db.add(AuditEvent(entity_type="question", entity_id=question.id,
                          action="question.metadata_enqueue_failed", actor_role="system",
                          question_id=question.id, import_job_id=job.id, paper_id=job.paper_id,
                          evidence={"error_code": "metadata_import_config_invalid", "reason": "导入元数据分析选择无效，未发起模型调用"}))
        return None
    if scope is None:
        return None
    key = f"import:{job.id.hex}:{question.id.hex}"
    # 与手动创建采用相同的幂等锁域；新 Question 自身由发布事务持有。
    lock = int.from_bytes(hashlib.sha256(f"metadata-idempotency:{key}".encode()).digest()[:8], "big", signed=True)
    db.execute(select(func.pg_advisory_xact_lock(lock)))
    existing = db.scalar(select(QuestionMetadataRun).where(QuestionMetadataRun.idempotency_key == key).with_for_update())
    if existing is not None:
        return existing
    snapshot = build_question_snapshot_sync(db, question, course_scope=scope)
    frozen = inputs[NAMESPACE]
    model_config = frozen.get("model_config")
    config = deepcopy(model_config) if isinstance(model_config, dict) else {}
    config["import_origin"] = {"job_id": str(job.id), "selection_schema": SCHEMA}
    error = None
    try:
        if not settings.METADATA_ANALYSIS_ENABLED:
            raise MetadataRunFailure("metadata_config_disabled", "正式题发布时元数据分析功能未开启，未发起模型调用")
        if frozen.get("creation_error"):
            raise MetadataRunFailure("metadata_config_disabled", "创建导入时元数据分析功能未开启，请显式新建分析")
        if config.get("model_config_schema") != "metadata-model-config-v1":
            raise MetadataRunFailure("metadata_import_config_invalid", "导入缺少可信的元数据模型快照，请显式新建分析")
        recorded_run_model(SimpleNamespace(config_snapshot=config), "model")
        assert_question_supported(question)
        paper = db.get(Paper, job.paper_id)
        if paper is not None:
            assert_question_supported(paper)
    except MetadataRunFailure as exc:
        error = (exc.error_code, exc.message)
    except BusinessError:
        error = ("metadata_scope_unsupported", "该题来源的学科或学段不在高中数学分析范围内，未发起模型调用")
    moment = datetime.now(timezone.utc)
    batch = db.get(ImportBatch, job.batch_id) if job.batch_id else None
    run = QuestionMetadataRun(
        question_id=question.id, question_version=question.version,
        trace_id=get_trace_id() or getattr(job, "trace_id", None) or new_trace_id(),
        course_scope=scope, input_snapshot=snapshot.payload, input_hash=snapshot.input_hash,
        config_snapshot=config, idempotency_key=key,
        requested_by=batch.created_by if batch is not None else None,
        status="failed" if error else "queued", generation=0, enqueued_at=moment,
        finished_at=moment if error else None,
        error_code=error[0] if error else None, error_message=error[1] if error else None,
        stop_reason="import_analysis_unavailable" if error else None,
    )
    db.add(run)
    db.flush()
    return run
