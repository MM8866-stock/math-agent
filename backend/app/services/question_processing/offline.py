"""在调用方的单题事务中接收已生成的解答、分析和教材结果。全程不派发模型任务。"""

from dataclasses import replace
from hashlib import sha256
import re
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.models import PaperQuestion, Question, QuestionQuality
from app.models.question_metadata import MetadataTaxonomyVersion, QuestionMetadataAssessment, QuestionMetadataRun
from app.models.question_processing import (
    QuestionProcessingIdempotencyKey, QuestionProcessingResult, QuestionProcessingRun,
)
from app.schemas.textbook import TextbookModelResult
from app.services.audit import append_audit_event
from app.services.metadata.application import (
    _current_assessment, _knowledge_projection, _projection_present, _resolve_rubric, save_model_assessment,
)
from app.services.metadata.catalog import load_catalog_seed
from app.services.metadata.jobs import ACTIVE_RUN_STATUSES
from app.services.metadata.matrix import MATRIX_KEYS, MATRIX_VERSION, load_matrix_seed, matrix_label, matrix_snapshot
from app.services.metadata.prompts import catalog_categories
from app.services.metadata.schemas import validate_analysis_payload
from app.services.metadata.snapshot import (
    MetadataRunFailure, allowed_source_refs, build_question_snapshot, canonical_hash, rubric_snapshot_sync,
)
from app.services.question_processing import jobs
from app.services.question_processing.pipeline import publish_generation
from app.services.question_processing.schemas import CARD_VERSION, needs_review, validate_card
from app.services.questions.content_provenance import question_content_provenance
from app.services.questions.figure_references import question_figure_values
from app.services.textbooks.catalog import CATALOG_VERSION, DATA, load_catalog
from app.services.textbooks.model_results import _normal, _texts, apply_model_result
from app.services.textbooks.queries import textbook_views, unlinked
from app.utils.tracing import new_trace_id


class _Binding(BaseModel):
    """只提取两种批次清单中用于定位和防止过期写入的字段。"""

    model_config = ConfigDict(extra="ignore")
    batch: str = Field(min_length=1, max_length=100)
    paper_id: UUID
    question_id: UUID
    source_order: int = Field(strict=True, gt=0)
    question_no: str | None
    question_number: int = Field(strict=True, validation_alias=AliasChoices("question_number", "bank_no"))
    version: int = Field(strict=True, ge=1)
    input_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    option_labels: list[str | None]
    analysis_scope: str
    analysis_input_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    result_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def _require(condition, message):
    if not condition:
        raise MetadataRunFailure("offline_conflict", message)


async def _catalogs(db, question, binding, scope):
    nested = "versions" in binding
    versions = binding["versions"] if nested else binding
    prefix = "catalog" if nested else "taxonomy"
    seed = load_catalog_seed()
    catalog = await db.scalar(select(MetadataTaxonomyVersion).where(
        MetadataTaxonomyVersion.subject == "math", MetadataTaxonomyVersion.status == "published",
        MetadataTaxonomyVersion.version_key == seed.version_key,
    ).with_for_update(read=True))
    _require(catalog is not None and scope in catalog.course_scopes
             and versions[f"{prefix}_id"] == str(catalog.id)
             and versions[f"{prefix}_version"] == catalog.version_key
             and versions[f"{prefix}_hash"] == catalog.content_hash == seed.content_hash
             and versions["card_version"] == CARD_VERSION, "知识目录或解答协议已变化")
    row, rubric, mapping = await _resolve_rubric(db, question=question, parent_assessment=None, frozen={
        "version_key": MATRIX_VERSION, "content_hash": load_matrix_seed().content_hash,
    })
    _require(versions["matrix_version"] == MATRIX_VERSION and versions["matrix_hash"] == rubric.content_hash
             and versions.get("matrix_id", str(row.id)) == str(row.id)
             and await db.run_sync(rubric_snapshot_sync, row.id) == matrix_snapshot(), "难度规则已变化")
    return catalog, catalog_categories(seed), row, rubric, mapping


async def _textbook(db, question, binding, result, current, *, can_replace, reused):
    if result is None:
        return current.revision, "not_provided"
    versions = binding.get("versions", binding)
    # 两份清单分别冻结了目录文件字节摘要和规范化目录对象摘要。
    digest = sha256(DATA.read_bytes()).hexdigest() if "versions" in binding else canonical_hash(load_catalog().model_dump())
    _require(versions["textbook_hash"] == digest and result.catalog_version == CATALOG_VERSION
             and versions.get("textbook_version", versions.get("catalog_version")) == CATALOG_VERSION
             and result.version == binding["version"]
             and binding.get("association_revision", result.revision) == result.revision, "教材来源版本不一致")
    if current.source == "manual":
        return current.revision, "manual_" + current.state
    if result.outcome != "linked":
        return current.revision, result.outcome
    replacing = current.state == "linked"
    if replacing:
        def keys(links):
            return sorted((x.scope_key, x.node_id, x.role, x.evidence) for x in links)
        if current.catalog_version == result.catalog_version and keys(current.links) == keys(result.links):
            _require(reused or result.revision == current.revision, "教材关联版本已变化")
            for link in result.links:
                _require(any(_normal(link.evidence) in text for text in _texts(getattr(question, link.evidence_field))),
                         "教材关联证据已不在指定字段中")
            return current.revision, "reused"
        # 旧双卡重放只能补缺失的关联，不能套用已过期题目版本覆盖后来生成的教材。
        _require(can_replace and current.source == "ai" and current.revision == result.revision,
                 "教材关联已有不同结果或版本已变化")
    # 入库前已核实原始 version。锁内的版本增量只来自本题双卡保存。
    applied = await apply_model_result(db, question.id, result.model_copy(update={"version": question.version}))
    _require(applied["applied"], "教材关联未写入")
    return applied["textbook"].revision, "replaced" if replacing else "linked"


def _analysis(raw, categories, snapshot):
    validated = validate_analysis_payload(
        raw, catalog_categories=categories, dimension_keys=MATRIX_KEYS,
        figure_positions=[f["position"] for f in snapshot.payload["figures"]],
        source_refs=allowed_source_refs(snapshot.payload),
    )
    # 仅来源标签异议或缺少原解析可以按待审建议保存，不抹掉模型给出的异议。
    _require(validated.payload["assessment_scope"] == snapshot.course_scope and validated.knowledge_entries
             and not validated.unmapped_concepts
             and all(not item["uncertain"] for item in validated.difficulty_levels.values())
             and all(i["severity"] == "low" or i["type"] in {"missing_solution", "source_tag_conflict"}
                     for i in validated.issues), "独立分析存在阻断疑点或课程范围不符")
    return validated


async def _external_pair(db, question, binding, projection, prior, solution, analysis, snapshot, categories, catalog, row):
    """批次的其他写入者已提交双卡时，只有能逐项证明同源才能复用并补关联。"""
    digest = binding.get("result_sha256")
    _require(isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest), "复用已有解答须核实原件摘要")
    run = await db.get(QuestionProcessingRun, projection.run_id)
    _require(run and run.question_id == question.id and run.status == "ready" and run.result
             and run.input_hash == projection.input_hash == binding["input_hash"]
             and run.config_snapshot.get("imported_artifact_sha256") == digest
             and prior and prior.status == "succeeded" and prior.input_hash == snapshot.input_hash
             and prior.course_scope == snapshot.course_scope, "其他任务已产生不同的当前结果")
    for record in (run, prior):
        model = record.config_snapshot.get("model") or {}
        _require(model.get("source") == "external_batch_import" and model.get("batch") == binding["batch"]
                 and model.get("result_sha256") == digest and model.get("paper_id") == binding["paper_id"]
                 and model.get("question_id") == binding["question_id"]
                 and model.get("source_order") == binding["source_order"], "双卡来源不一致")
    applied = run.result.get("applied_fields")
    _require(isinstance(applied, list) and set(applied) <= {"answer_text", "solution_text"}
             and run.result == {**solution, "applied_fields": applied}, "已保存解答与原件不一致")
    before = dict(snapshot.payload)
    for field in applied:
        before[field] = run.input_snapshot[field]
    _require(canonical_hash(before) == binding["analysis_input_hash"], "无法确认离线分析的原始输入")
    _analysis(analysis, categories, replace(snapshot, payload=before, input_hash=binding["analysis_input_hash"]))
    validated = _analysis(analysis, categories, snapshot)
    assessment = await db.get(QuestionMetadataAssessment, question.current_knowledge_assessment_id) if (
        question.current_knowledge_assessment_id
    ) else None
    _require(assessment and assessment.id == question.current_difficulty_assessment_id
             and assessment.question_id == question.id and assessment.run_id == prior.id
             and assessment.input_hash == snapshot.input_hash and assessment.source == "model"
             and assessment.taxonomy_version_id == catalog.id and assessment.rubric_version_id == row.id
             and question.knowledge_applicability == question.difficulty_applicability == "current"
             and (assessment.evidence or {}).get("external_analysis_payload") == analysis
             and (assessment.knowledge_result or {}).get("entries") == validated.knowledge_entries
             and assessment.issues == validated.issues, "正式分析记录或投影与原件不一致")
    dimensions = {d["key"]: d for d in assessment.difficulty_result["dimensions"]}
    levels = validated.difficulty_levels
    _require(dimensions.keys() == levels.keys()
             and all(dimensions[k].get(field) == value for k, level in levels.items() for field, value in level.items())
             and assessment.difficulty_label == matrix_label(*(levels[k]["level"] for k in MATRIX_KEYS))
             and all(assessment.evidence.get(k) == validated.payload[k] for k in
                     ("facts", "steps", "methods", "pitfalls", "unmapped_concepts", "source_tag_check"))
             and assessment.evidence.get("courses", {}).get("assessment_scope") == snapshot.course_scope,
             "正式难度或证据与原件不一致")
    return run, assessment


async def _same_current_pair(db, question, run, prior, solution, analysis, snapshot, catalog, row):
    """新清单绑定当前版本时，教材单独变更无需复制已有双卡。"""
    if not (run and run.status == "ready" and run.question_id == question.id and run.result
            and prior and prior.status == "succeeded" and prior.input_hash == snapshot.input_hash
            and prior.course_scope == snapshot.course_scope
            and question.current_knowledge_assessment_id
            and question.current_knowledge_assessment_id == question.current_difficulty_assessment_id
            and question.knowledge_applicability == question.difficulty_applicability == "current"):
        return None
    applied = run.result.get("applied_fields")
    if not isinstance(applied, list) or run.result != {**solution, "applied_fields": applied}:
        return None
    assessment = await db.get(QuestionMetadataAssessment, question.current_knowledge_assessment_id)
    if (assessment and assessment.question_id == question.id and assessment.run_id == prior.id
            and assessment.source == "model" and assessment.input_hash == snapshot.input_hash
            and assessment.taxonomy_version_id == catalog.id and assessment.rubric_version_id == row.id
            and (assessment.evidence or {}).get("external_analysis_payload") == analysis):
        return assessment
    return None


async def _save_analysis(db, question, run, snapshot, validated, catalog, row, rubric, mapping, raw, *, refresh_projections):
    provenance = {
        "offline_processing_run_id": str(run.id), "model": run.config_snapshot["model"],
        "original_analysis_input_hash": run.config_snapshot["original_analysis_input_hash"],
        "catalog_version_key": catalog.version_key, "catalog_content_hash": catalog.content_hash,
        "rubric_version_key": rubric.version_key, "rubric_content_hash": rubric.content_hash,
    }
    # 仅在锁内确认旧投影均可替换后，才使用统一生成的指针切换策略。
    if refresh_projections:
        provenance["processing_run_id"] = str(run.id)
    meta = QuestionMetadataRun(
        question_id=question.id, question_version=question.version, trace_id=run.trace_id,
        course_scope=snapshot.course_scope, input_hash=snapshot.input_hash, input_snapshot=snapshot.payload,
        config_snapshot=provenance, idempotency_key=f"offline-analysis:{run.id}", status="running",
        generation=1, created_at=func.clock_timestamp(), first_claimed_at=jobs.now(),
    )
    db.add(meta)
    await db.flush()
    evidence = {key: validated.payload[key] for key in (
        "facts", "steps", "methods", "pitfalls", "unmapped_concepts", "source_tag_check",
    )}
    evidence.update(
        courses={"course_scope": meta.course_scope, "assessment_scope": validated.payload["assessment_scope"]},
        catalog={"version_key": catalog.version_key, "content_hash": catalog.content_hash},
        figures=[{k: f[k] for k in ("position", "artifact_id", "role")} for f in snapshot.payload["figures"]],
        original_analysis_input_hash=provenance["original_analysis_input_hash"],
        external_analysis_payload=raw,
    )
    saved = await save_model_assessment(
        db, run=meta, knowledge_result={"entries": validated.knowledge_entries},
        difficulty_levels=validated.difficulty_levels, rubric=rubric, rubric_version_id=row.id,
        taxonomy_version_id=catalog.id, grade_mapping=mapping, grade_mapping_version=rubric.version_key if mapping else None,
        model_snapshot=provenance, evidence=evidence, issues=validated.issues, needs_review=validated.needs_review,
    )
    _require(not (saved.stale or saved.scope_superseded or saved.assessment.computed_result["execution_stale"]),
             "分析保存时输入已变化")
    _require(question.current_knowledge_assessment_id == question.current_difficulty_assessment_id == saved.assessment.id
             and question.knowledge_applicability == question.difficulty_applicability == "current",
             "新分析未同时成为当前知识点和难度")
    if "knowledge" in refresh_projections:
        question.knowledge_points = await _knowledge_projection(db, saved.assessment)
    if "difficulty" in refresh_projections:
        question.difficulty_score = saved.assessment.difficulty_final_score
        question.difficulty_label = saved.assessment.difficulty_label
        question.difficulty_rubric_id = row.id
    meta.status, meta.finished_at = "succeeded", jobs.now()
    await db.flush()
    return meta, saved.assessment


async def save_offline(db, *, binding: dict, card: dict, analysis: dict, textbook: dict | None, source: str,
                       overwrite_ai: bool = False) -> dict:
    """调用方负责授权、单题提交、失败回滚及提交后新会话回读。"""
    b = _Binding.model_validate(binding)
    _require(type(overwrite_ai) is bool, "覆盖开关必须为布尔值")
    _require(isinstance(source, str) and 0 < len(source.strip()) <= 128, "缺少离线生成来源")
    book = TextbookModelResult.model_validate(textbook) if textbook is not None else None
    question = await db.scalar(select(Question).where(
        Question.id == b.question_id, Question.quality_status == QuestionQuality.active,
    ).with_for_update().execution_options(populate_existing=True))
    _require(question and question.question_number == b.question_number, "正式题已变化")
    occurrence = await db.scalar(select(PaperQuestion).where(
        PaperQuestion.paper_id == b.paper_id, PaperQuestion.question_id == question.id,
        PaperQuestion.source_order == b.source_order, PaperQuestion.question_no == b.question_no,
    ).with_for_update(read=True))
    _require(occurrence is not None, "原卷题次不匹配")
    payload = await db.run_sync(jobs.snapshot_sync, question)
    figures = await question_figure_values(db, question.id)
    _require(canonical_hash(payload) == b.input_hash and [f.get("option_label") for f in figures] == b.option_labels
             and binding.get("figure_values", figures) == figures and binding.get("figures", payload["figures"]) == payload["figures"]
             and len(figures) == len(payload["figures"]) and all(
                 a.get(k) == v.get(k) for a, v in zip(figures, payload["figures"], strict=True)
                 for k in ("artifact_id", "path", "role")), "题面或配图绑定已变化")
    solution = validate_card(card, catalog=None, snapshot=payload, mode="solution")
    _require(not needs_review(solution) and solution["final_answer"], "解答尚待复核")
    catalog, categories, row, rubric, mapping = await _catalogs(db, question, binding, b.analysis_scope)
    original = await build_question_snapshot(db, question, course_scope=b.analysis_scope)
    key = "offline:" + canonical_hash([b.question_id, b.version, b.input_hash, b.analysis_input_hash, card, analysis])
    run = await db.scalar(select(QuestionProcessingRun).where(QuestionProcessingRun.idempotency_key == key))
    projection = await db.get(QuestionProcessingResult, question.id, populate_existing=True)
    prior = await db.run_sync(jobs.latest_metadata, question.id)
    current_book = (await textbook_views(db, [question.id])).get(question.id) or unlinked()
    previous_run = await db.get(QuestionProcessingRun, projection.run_id) if projection and projection.valid else None
    fresh = question.version == b.version and original.input_hash == b.analysis_input_hash
    _require(not await db.scalar(select(QuestionProcessingRun.id).where(
        QuestionProcessingRun.question_id == question.id,
        QuestionProcessingRun.status.in_((*jobs.ACTIVE, jobs.AWAITING_DECISION)),
    ).limit(1)), "存在进行中的任务或尚未决定的解答预览")
    _require(not await db.scalar(select(QuestionMetadataRun.id).where(
        QuestionMetadataRun.question_id == question.id, QuestionMetadataRun.status.in_(ACTIVE_RUN_STATUSES),
    ).limit(1)), "存在进行中的独立分析")
    _require(not any(getattr(question, f"{d}_review_status") in ("confirmed", "skipped")
                     for d in ("knowledge", "difficulty")), "保留既有人工确认或跳过记录")
    same_external = bool(previous_run and b.result_sha256
                         and previous_run.config_snapshot.get("imported_artifact_sha256") == b.result_sha256)
    previous = {
        "previous_processing_run_id": None, "previous_metadata_run_id": None,
        "previous_textbook_revision": current_book.revision or None,
    }
    previous_assessments = {}
    overwritten = False
    reused = run is not None
    matching = None
    if (not reused and overwrite_ai and fresh and previous_run and not same_external
            and previous_run.input_hash == projection.input_hash == b.input_hash):
        matching = await _same_current_pair(db, question, previous_run, prior, solution, analysis, original, catalog, row)
    if reused:
        _require(run.status == "ready" and projection and projection.valid and projection.run_id == run.id
                 and prior and prior.status == "succeeded" and prior.config_snapshot.get("offline_processing_run_id") == str(run.id)
                 and prior.input_hash == original.input_hash, "已保存记录失效或已被替换")
        meta = prior
        assessment = await db.scalar(select(QuestionMetadataAssessment).where(QuestionMetadataAssessment.run_id == meta.id))
        _require(assessment and assessment.id == question.current_knowledge_assessment_id
                 == question.current_difficulty_assessment_id and assessment.input_hash == original.input_hash
                 and question.knowledge_applicability == question.difficulty_applicability == "current"
                 and (assessment.evidence or {}).get("external_analysis_payload") == analysis,
                 "已保存评估失效或已被替换")
    elif matching is not None:
        run, meta, assessment, reused = previous_run, prior, matching, True
    elif projection and projection.valid and (not overwrite_ai or same_external):
        run, assessment = await _external_pair(
            db, question, binding, projection, prior, solution, analysis, original, categories, catalog, row,
        )
        meta, reused = prior, True
    else:
        _require(fresh, "题目版本或分析输入已变化")
        provenance = question_content_provenance(question)
        ai_fields = {f"{k}_text" for k in ("answer", "solution")
                     if provenance.get(k, {}).get("source") == "ai_generated"}
        _require(overwrite_ai or not ai_fields, "题目已有 AI 正文，禁止离线替换")
        if projection and projection.valid:
            _require(previous_run and previous_run.question_id == question.id
                     and previous_run.status in ("ready", "needs_review") and previous_run.result
                     and previous_run.input_hash == projection.input_hash, "已有解答来源不一致")
            previous["previous_processing_run_id"] = str(previous_run.id)
        overwritten = bool(ai_fields or previous["previous_processing_run_id"])
        refresh_projections = set()
        for dimension in ("knowledge", "difficulty"):
            existing = await _current_assessment(db, question, dimension)
            if existing is None:
                _require(not _projection_present(question, dimension)
                         and getattr(question, f"current_{dimension}_assessment_id") is None,
                         "不能替换来源不明的存量投影")
            else:
                _require(overwrite_ai and existing.question_id == question.id and existing.source == "model",
                         "不能替换已有评估或人工数据")
                previous_assessments[dimension] = {
                    "assessment_id": str(existing.id), "run_id": str(existing.run_id) if existing.run_id else None,
                }
                if _projection_present(question, dimension):
                    refresh_projections.add(dimension)
                overwritten = True
        old_runs = {item["run_id"] for item in previous_assessments.values()}
        if len(old_runs) == 1:
            previous["previous_metadata_run_id"] = old_runs.pop()
        # 分析绑定仍按完整快照核实，证据白名单与解答生成相同，剔除经哈希确认的旧 AI 正文。
        evidence_payload = {**original.payload, **dict.fromkeys(ai_fields)}
        validated = _analysis(analysis, categories, replace(original, payload=evidence_payload))
        now = jobs.now()
        run = QuestionProcessingRun(
            question_id=question.id, idempotency_key=key, trace_id=new_trace_id(), status="ready",
            input_snapshot=payload, input_hash=b.input_hash, generation=1, attempts=0,
            started_at=now, finished_at=now, created_at=func.clock_timestamp(),
            config_snapshot={
                "mode": "solution", "protocol_version": jobs.SCHEMA_VERSION, "card_version": CARD_VERSION,
                "model": {"model_name": source, "provider_id": None, "source": "offline"},
                "prior_metadata_run_id": str(prior.id) if prior else None,
                "prior_course_scope": prior.course_scope if prior else None,
                "original_analysis_input_hash": b.analysis_input_hash, "binding": b.model_dump(mode="json"),
                "overwrite_ai": overwrite_ai, "previous_assessments": previous_assessments, **previous,
            },
        )
        db.add(run)
        await db.flush()
        db.add(QuestionProcessingIdempotencyKey(idempotency_key=key, run_id=run.id))
        await publish_generation(db, question, run, solution, None, "离线结果未生成检索向量")
        await db.flush()
        snapshot = await build_question_snapshot(db, question, course_scope=b.analysis_scope)
        if snapshot.input_hash != original.input_hash:
            # 二次校验不能用刚生成的正文为原卡补做证据。
            expected = dict(original.payload)
            for field in solution["applied_fields"]:
                _require(not (expected[field] or "").strip() or field in ai_fields, "已有原文不能被覆盖")
                expected[field] = getattr(question, field)
            _require(snapshot.payload == expected, "分析输入出现非本次生成导致的变化")
            validated = _analysis(analysis, categories, snapshot)
        meta, assessment = await _save_analysis(
            db, question, run, snapshot, validated, catalog, row, rubric, mapping, analysis,
            refresh_projections=refresh_projections,
        )
    revision, status = await _textbook(
        db, question, binding, book, current_book, can_replace=overwrite_ai and fresh, reused=reused,
    )
    overwritten = overwritten or status == "replaced"
    if reused and status == "replaced":
        previous.update(previous_processing_run_id=str(run.id), previous_metadata_run_id=str(meta.id))
    if not reused or status == "replaced":
        await append_audit_event(
            db, entity_type="question", entity_id=question.id, action="question.offline.generated",
            actor=None, trace_id=run.trace_id, context={"question_id": question.id, "paper_id": b.paper_id},
            evidence={"processing_run_id": str(run.id), "metadata_run_id": str(meta.id),
                      "assessment_id": str(assessment.id), "source_order": b.source_order, "version": question.version,
                      "overwritten": overwritten, **previous, "previous_assessments": previous_assessments,
                      "textbook_revision": revision, "textbook_status": status},
        )
    await db.flush()
    return {
        "question_id": str(question.id), "processing_run_id": str(run.id), "metadata_run_id": str(meta.id),
        "assessment_id": str(assessment.id), "version": question.version, "input_hash": run.input_hash,
        "analysis_input_hash": meta.input_hash, "textbook_revision": revision, "textbook_status": status, "reused": reused,
        "overwritten": overwritten, **previous,
    }
