"""把统一生成结果写入元数据复核流程，事务和题目锁由 finish_run 持有。"""

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import select

from app.models.question_metadata import MetadataTaxonomyVersion, QuestionMetadataRun
from app.services.audit import append_audit_event
from app.services.metadata.application import (
    _check_difficulty_evidence,
    _clear_projection,
    _current_assessment,
    _knowledge_projection,
    _projection_present,
    _resolve_rubric,
    save_model_assessment,
)
from app.services.metadata.matrix import MATRIX_VERSION
from app.services.metadata.schemas import allowed_evidence_refs
from app.services.metadata.snapshot import (
    MetadataRunFailure,
    build_question_snapshot,
    normalize_course_scope,
)
from app.utils.errors import BusinessError


async def _protected_fields(db, question, input_hash):
    """通用保存器会切换非 confirmed 的指针，需保留跳过、人工及存量维度。"""
    protected = {}
    stale = []
    for dimension in ("knowledge", "difficulty"):
        status = getattr(question, f"{dimension}_review_status")
        current = await _current_assessment(db, question, dimension)
        if (
            status in ("confirmed", "skipped")
            or (current is not None and current.source != "model")
            or (current is None and _projection_present(question, dimension))
        ):
            # 生成输入会剔除 AI 旧文，同文重写也会标记 applied_fields，故按评估哈希判断。
            # 无指针或无哈希的存量投影无法比较，原样保留，避免新建同时间戳的历史记录。
            applicability = f"{dimension}_applicability"
            if (
                current is not None and current.input_hash and current.input_hash != input_hash
                and (getattr(question, applicability) != "stale" or _projection_present(question, dimension))
            ):
                setattr(question, applicability, "stale")
                _clear_projection(question, dimension)
                stale.append(dimension)
            protected[dimension] = {
                field: getattr(question, field)
                for field in (
                    f"current_{dimension}_assessment_id",
                    f"{dimension}_review_status",
                    applicability,
                )
            }
    if stale:
        await append_audit_event(
            db, entity_type="question", entity_id=question.id,
            action="question.metadata.stale", actor=None, reason="generated_solution_changed",
            context={"question_id": question.id}, evidence={"dimensions": stale},
        )
    return protected


def _knowledge_entries(card):
    step_ids = {step["id"] for step in card["steps"]}
    return [
        {
            "stable_id": item["stable_id"],
            "name": item["name"],
            "category": "knowledge",
            "role": item["role"],
            "sub_question": item.get("sub_question"),
            "evidence": [
                {"type": "derived" if ref in step_ids else "source", "ref": ref}
                for ref in item["evidence_refs"]
            ],
        }
        for item in card["knowledge"]
    ]


async def save_generated_metadata(db, *, question, run, card) -> None:
    """仅消费已验证的生成卡；规则或快照失效时由外层回滚整个生成事务。"""
    key = f"processing:{run.id}"
    existing = await db.scalar(
        select(QuestionMetadataRun).where(QuestionMetadataRun.idempotency_key == key)
    )
    if existing is not None:
        if (
            existing.question_id == question.id
            and existing.status == "succeeded"
            and existing.config_snapshot.get("processing_run_id") == str(run.id)
        ):
            return
        raise MetadataRunFailure("metadata_conflict", "生成评估任务标识冲突")
    if run.question_id != question.id or run.status not in ("ready", "needs_review"):
        raise MetadataRunFailure("metadata_invalid", "生成任务与题目或结果状态不符")
    try:
        await _save(db, question, run, card, key)
    except BusinessError as exc:
        raise MetadataRunFailure(exc.code.value, exc.message) from exc


async def _save(db, question, run, card, key):
    config = run.config_snapshot
    try:
        catalog_id = UUID(config["catalog_id"])
        rubric_id = UUID(config["rubric_id"])
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise MetadataRunFailure("catalog_unavailable", "缺少生成时的目录或难度规则版本") from exc
    prior = config.get("prior_course_scope")
    scope = normalize_course_scope(prior if prior is not None else card.get("assessment_scope"))
    catalog = await db.get(MetadataTaxonomyVersion, catalog_id, populate_existing=True)
    if (
        catalog is None or catalog.status != "published"
        or catalog.version_key != config.get("catalog_version")
        or catalog.content_hash != config.get("catalog_hash")
        or scope not in catalog.course_scopes
    ):
        raise MetadataRunFailure("catalog_unavailable", "生成时的知识目录或课程范围已失效")
    rubric, rules, mapping = await _resolve_rubric(
        db, question=question, parent_assessment=SimpleNamespace(rubric_version_id=rubric_id)
    )
    if (
        rubric.id != rubric_id or not rubric.is_published or not rules.content_hash
        or rules.content_hash != config.get("rubric_hash")
        or rules.version_key != config.get("rubric_version_key", rules.version_key)
    ):
        raise MetadataRunFailure("rubric_unavailable", "生成时的难度规则已失效")

    # 此时答案和解析已补空并刷新，人工复核必须使用补空后的内容哈希。
    snapshot = await build_question_snapshot(db, question, course_scope=scope)
    levels = card.get("difficulty")
    if not isinstance(levels, dict):
        raise MetadataRunFailure("metadata_invalid", "生成结果缺少难度维度")
    refs = allowed_evidence_refs(
        [step["id"] for step in card["steps"]],
        [figure["position"] for figure in snapshot.payload["figures"]],
    )
    _check_difficulty_evidence(levels, refs)
    entries = _knowledge_entries(card)
    protected = await _protected_fields(db, question, snapshot.input_hash)
    provenance = {
        "processing_run_id": str(run.id),
        "processing_generation": run.generation,
        "protocol_version": config.get("protocol_version"),
        "card_version": config.get("card_version", 1),
        "taxonomy_version_key": catalog.version_key,
        "taxonomy_content_hash": catalog.content_hash,
        "rubric_version_key": rules.version_key,
        "rubric_content_hash": rules.content_hash,
        "model": config.get("model"),
    }
    # 直接在本事务内保存终态，无任务派发、模型调用或额外预算预约。
    metadata_run = QuestionMetadataRun(
        question_id=question.id, question_version=question.version,
        trace_id=run.trace_id, requested_by=run.requested_by,
        input_snapshot=snapshot.payload, input_hash=snapshot.input_hash,
        course_scope=scope, config_snapshot=provenance,
        idempotency_key=key, generation=run.generation, status="running",
        first_claimed_at=datetime.now(timezone.utc),
    )
    db.add(metadata_run)
    await db.flush()
    saved = await save_model_assessment(
        db, run=metadata_run, knowledge_result={"entries": entries},
        difficulty_levels=levels, rubric=rules, rubric_version_id=rubric.id,
        taxonomy_version_id=catalog.id, grade_mapping=mapping,
        grade_mapping_version=rules.version_key if mapping else None,
        model_snapshot=provenance,
        evidence={
            "processing_run_id": str(run.id),
            "steps": card["steps"],
            "methods": [{**item, "category": "method"} for item in card["methods"]],
            "unmapped_concepts": card["unmapped_concepts"],
            "courses": {"course_scope": scope, "assessment_scope": None if card["course_scope"]["uncertain"] else scope},
            "catalog": {"version_key": catalog.version_key, "content_hash": catalog.content_hash},
        },
        needs_review=(
            run.status == "needs_review" or not entries
            or any(isinstance(level, dict) and level.get("uncertain") for level in levels.values())
        ),
    )
    if saved.stale or saved.scope_superseded or saved.assessment.computed_result["execution_stale"]:
        raise MetadataRunFailure("metadata_stale", "生成评估已不适用于当前题目")
    assessment = saved.assessment
    for fields in protected.values():
        for field, value in fields.items():
            setattr(question, field, value)
    if "knowledge" not in protected:
        question.knowledge_points = await _knowledge_projection(db, assessment) if entries else None
    if "difficulty" not in protected:
        question.difficulty_score = assessment.difficulty_final_score
        question.difficulty_label = (
            assessment.difficulty_label
            if rules.version_key == MATRIX_VERSION or assessment.calibration_status == "calibrated"
            else None
        )
        question.difficulty_rubric_id = rubric.id
    metadata_run.status = "succeeded"
    metadata_run.finished_at = datetime.now(timezone.utc)
    await db.flush()
    await append_audit_event(
        db, entity_type="question", entity_id=question.id,
        action="question.metadata.generated", actor=None, trace_id=run.trace_id,
        context={"question_id": question.id},
        evidence={
            "processing_run_id": str(run.id), "metadata_run_id": str(metadata_run.id),
            "assessment_id": str(assessment.id), "review_status": saved.review_status,
            "protected_dimensions": list(protected), "version": question.version,
        },
    )
