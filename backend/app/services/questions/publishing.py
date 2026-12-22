"""在同一事务中发布候选题或复用已有正式题。"""

from __future__ import annotations

from dataclasses import dataclass
import inspect
import re
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditEvent, CandidateStatus, File, ImportJob, Paper, PaperQuestion, ProcessingArtifact, Question, QuestionEmbedding, QuestionQuality
from app.services.imports.ai_review_config import ai_review_enabled
from app.services.imports.question_crops import MAX_IMAGE_BYTES
from app.services.imports.review_mode import RULES_POLICY, automatic_review_enabled, recognition_requires_human
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.questions.quality_router import route_quality
from app.services.questions.automatic_review import _valid_ai_system_approval, recorded_ai_system_decision, requires_human_review
from app.services.questions.content_provenance import candidate_content_provenance
from app.services.questions.figure_references import (
    replace_question_figure_references_sync,
    validate_question_figures_sync,
)
from app.services.questions.figure_duplicates import (
    effective_figures, has_figure_dispositions, has_relations, has_removed_figures, source_figures, validate_candidate_relations,
)
from app.services.questions.figure_roles import figures_with_source_roles
from app.services.questions.import_identity import find_exact_target
from app.services.questions.option_figures import (
    require_option_figure_binding,
    structured_option_entries,
)
from app.services.questions.review_consistency import current_pdf_issue
from app.services.questions.review_text import clean_option_list
from app.services.questions.source_review import (
    approval_blockers,
    comparable_content_hash,
    content_hash_of,
    is_mineru_region_candidate,
    is_mineru_region_job,
    option_figure_gate_applies,
    published_source,
    require_written_kind,
)
from app.services.subjects import (
    frozen_job_subject,
    is_english_subject,
    is_math_subject,
    is_shanghai_rollout_subject,
    normalize_shanghai_high_school_grade,
    normalize_shanghai_high_school_stage,
    normalize_subject_code,
    same_subject,
    shanghai_rollout_subject_code,
)
from app.utils.errors import BusinessError
from app.utils.tracing import get_trace_id, new_trace_id, normalize_trace_id


class PublishingError(RuntimeError):
    """候选发布失败异常。"""
    pass


@dataclass(frozen=True)
class Publication:
    """发布结果：正式题 ID 与其在试卷中的关联记录。"""
    question_id: uuid.UUID | None
    paper_question: PaperQuestion | None
    created_question: bool = False



def normalize_options_json(value):
    """把选项值规范化为字符串列表，无法规范化时原样返回。"""
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    if isinstance(value, dict):
        options = value.get("options")
    elif isinstance(value, list):
        options = value
    else:
        return value
    if (
        not isinstance(options, list)
        or not options
        or not all(isinstance(item, dict) for item in options)
    ):
        return value
    cleaned = clean_option_list(value)
    return cleaned if cleaned else value


def options_for_question(candidate, figures) -> object:
    """所有正式题写入保留显式标签及清洗文本，旧字符串/key 格式仍兼容。"""
    entries = structured_option_entries(candidate.options_json)
    if entries is None:
        return normalize_options_json(candidate.options_json)
    from app.services.questions.review_text import clean_review_markdown
    return {"options": [{"label": entry["label"], "text": clean_review_markdown(entry["text"]) or entry["text"]} for entry in entries]}


def publish_candidate(
    db: Session,
    *,
    candidate,
    paper_id: uuid.UUID,
    job_id: uuid.UUID,
    kind: str,
    embedding_version: str | None,
    duplicate_question_id: uuid.UUID | None = None,
    duplicate_evidence: dict | None = None,
    review_policy_version: int | None = None,
    link_relation: bool = True,
    copy_embedding: bool = True,
    human_approval: dict | None = None,
    system_approval: dict | None = None,
    source_context=None,
    defer_textbook_enqueue: bool = False,
) -> Publication:
    """把候选题发布为正式题：按路由校验批准方式、处理重复并写审计。"""

    if system_approval is not None and requires_human_review(candidate):
        raise PublishingError("regenerated candidates require human review")
    job = _publish_job(db, job_id)
    source_paper = db.get(Paper, paper_id, with_for_update=True, populate_existing=True)
    job_subject = frozen_job_subject(getattr(job, "stage_inputs", None))
    if job_subject is not None and source_paper is not None and not same_subject(
        source_paper.subject, job_subject
    ):
        raise PublishingError("source paper subject conflicts with frozen import subject")
    expected_subject = (
        normalize_subject_code(source_paper.subject)
        if source_paper is not None
        else (job_subject or "math")
    )
    ai_review = ai_review_enabled(getattr(job, "stage_inputs", None))
    if has_relations(getattr(candidate, "figures", None)) and kind != "review_required":
        if not is_mineru_region_job(getattr(job, "stage_inputs", None)):
            raise PublishingError("排除重复图前必须核验当前试卷材料")
        if system_approval is not None and (not ai_review or any(
            row.get("duplicate_of") and row.get("duplicate_origin") != "ai" for row in candidate.figures
        )):
            raise PublishingError("排除重复图须独立复审或人工确认")
    if has_removed_figures(getattr(candidate, "figures", None)) and kind != "review_required" and system_approval is not None:
        raise PublishingError("移除多余配图须人工确认")
    if ai_review and (candidate.import_job_id != job.id or paper_id != job.paper_id):
        raise PublishingError("system review candidate does not belong to this import")
    if recognition_requires_human(getattr(job, "stage_inputs", None)) and kind != "review_required":
        if system_approval is not None or kind == "provisional":
            raise PublishingError("recognition review always requires human approval")
        _require_mineru_approval(candidate, kind, human_approval)
        # 未完成来源适配的新格式不得跌入旧发布分支。
        if not is_mineru_region_job(getattr(job, "stage_inputs", None)):
            raise PublishingError("recognition source adapter is unavailable")
    # 新版不能用 provisional 绕过批准，题目终审前也不挂试卷关联。
    if job is not None and is_mineru_region_job(getattr(job, "stage_inputs", None)):
        if kind != "review_required":
            if kind == "provisional":
                raise PublishingError("human approval cannot be bypassed by provisional publication")
            if not _mineru_evidence_present(candidate):
                raise PublishingError("new pipeline candidate evidence is missing")
            human_formula_ids = frozenset()
            if system_approval is not None:
                _require_system_approval(job, candidate, kind, system_approval)
            else:
                _require_mineru_approval(candidate, kind, human_approval)
                human_formula_ids = _human_confirmed_formula_ids(human_approval)
            _require_mineru_source(
                db, job, candidate, context=source_context,
                human_confirmed_formula_ids=human_formula_ids,
            )
            link_relation = False
    elif is_mineru_region_candidate(candidate) and kind != "review_required":
        if kind == "provisional":
            raise PublishingError("human approval cannot be bypassed by provisional publication")
        _require_mineru_approval(candidate, kind, human_approval)
        link_relation = False
    if kind == "review_required":
        candidate.status = CandidateStatus.review_required
        candidate.duplicate_evidence = duplicate_evidence
        _audit(db, candidate, paper_id, job_id, "question.review_required", review_policy_version, duplicate_evidence)
        return Publication(None, None)
    try:
        english_kind = require_written_kind(expected_subject, candidate)
    except BusinessError as exc:
        raise PublishingError(exc.message) from exc
    if kind == "duplicate":
        if duplicate_question_id is None:
            raise PublishingError("duplicate target is required")
        duplicate_target = db.get(
            Question, duplicate_question_id, with_for_update=True, populate_existing=True
        )
        if duplicate_target is None:
            raise PublishingError("duplicate target is unavailable")
        if not same_subject(expected_subject, duplicate_target.subject):
            raise PublishingError("duplicate target subject conflict")
        if english_kind and duplicate_target.english_question_kind != english_kind:
            raise PublishingError("重复题与来源的英语笔试题型不一致")
        candidate.status = CandidateStatus.duplicate
        candidate.duplicate_of_question_id = duplicate_question_id
        candidate.duplicate_similarity = (duplicate_evidence or {}).get("similarity")
        candidate.duplicate_evidence = duplicate_evidence
        relation = (
            _paper_question(
                db,
                candidate,
                paper_id,
                job_id,
                duplicate_question_id,
                duplicate_evidence,
            )
            if link_relation
            else None
        )
        _audit(db, candidate, paper_id, job_id, "question.duplicate_routed", review_policy_version, duplicate_evidence, duplicate_question_id)
        return Publication(duplicate_question_id, relation)
    if kind not in {"active", "provisional"}:
        raise PublishingError("unsupported publication kind")

    existing = db.scalar(select(PaperQuestion).where(PaperQuestion.candidate_id == candidate.id).with_for_update())
    # 重处理或仅发布题目时，审计可能先于试卷关系存在。重入不再另建一份归档。
    original = published_source(db, candidate.id, job_id, paper_id)
    if existing is not None or original is not None:
        target_id = (original.merged_into_id or original.id) if original is not None else existing.question_id
        if existing is not None and (
            existing.question_id != target_id or existing.paper_id != paper_id
            or existing.linked_by_job_id not in (None, job_id) or existing.source_order != candidate.source_order
        ):
            raise PublishingError("published question relation conflict")
        question = db.get(Question, target_id, with_for_update=True, populate_existing=True)
        if question is None:
            raise PublishingError("published question is unavailable")
        if not same_subject(expected_subject, question.subject):
            raise PublishingError("published question subject conflict")
        if english_kind and question.english_question_kind != english_kind:
            raise PublishingError("已发布题与来源的英语笔试题型不一致")
        if comparable_content_hash(original or question, source=candidate) != comparable_content_hash(candidate):
            raise PublishingError("published question content hash conflict")
        candidate.status = CandidateStatus.approved
        if link_relation and existing is None:
            existing = _paper_question(db, candidate, paper_id, job_id, target_id, {"route": kind})
        return Publication(target_id, existing)
    figures = validate_question_figures_sync(
        db,
        effective_figures(figures_with_source_roles(candidate.figures, candidate.split_evidence)),
        import_job_id=candidate.import_job_id,
    )
    try:
        require_option_figure_binding(candidate.options_json, figures)
    except BusinessError as exc:
        raise PublishingError(exc.message) from exc
    rollout_subject = shanghai_rollout_subject_code(expected_subject)
    if rollout_subject is not None:
        raw_grade = (
            source_paper.grade
            if source_paper is not None and source_paper.grade
            else ((getattr(job, "stage_inputs", None) or {}).get("grade") if job is not None else None)
        )
        try:
            question_subject = rollout_subject
            question_stage = normalize_shanghai_high_school_stage(
                source_paper.stage if source_paper is not None else None,
                subject=rollout_subject,
            )
            question_grade = normalize_shanghai_high_school_grade(
                raw_grade if isinstance(raw_grade, str) else None,
                subject=rollout_subject,
            )
        except BusinessError as exc:
            raise PublishingError(exc.message) from exc
    else:
        question_subject = source_paper.subject if source_paper is not None else (job_subject or "math")
        question_stage = source_paper.stage if source_paper is not None else None
        question_grade = source_paper.grade if source_paper is not None else None
    question = Question(
        question_type=candidate.question_type,
        english_question_kind=english_kind,
        stem_text=candidate.stem_text,
        options_json=options_for_question(candidate, figures),
        answer_text=candidate.answer_text,
        analysis_text=getattr(candidate, "analysis_text", None),
        solution_text=candidate.solution_text,
        key_point_text=getattr(candidate, "key_point_text", None),
        notes_text=getattr(candidate, "notes_text", None),
        content_provenance=candidate_content_provenance(candidate),
        formulas=candidate.formulas,
        figures=figures,
        content_fingerprint=candidate.content_fingerprint,
        subject=question_subject,
        stage=question_stage,
        grade=question_grade,
        # 复制已有向量时保留其来源；需要新生成时沿当前发布执行的 trace。
        embedding_trace_id=(
            normalize_trace_id(getattr(candidate, "embedding_trace_id", None))
            if copy_embedding else None
        ) or get_trace_id() or new_trace_id(),
        quality_status=QuestionQuality(kind),
        created_by_job_id=job_id,
    )
    # 只有完整通过原有门禁的正式题才能归档。保留本卷原题及配图，供原解回读和重入核验。
    match = find_exact_target(db, question) if kind == "active" else None
    if match is not None and not same_subject(match[0].subject, question.subject):
        match = None
    route = {"route": kind}
    if match is not None:
        shared, method = match
        question.merged_into_id = shared.id
        route.update(merged_into_id=str(shared.id), match=method)
    db.add(question)
    db.flush()
    replace_question_figure_references_sync(
        db,
        question_id=question.id,
        figures=figures,
    )
    if match is None:
        if is_math_subject(question.subject) and not is_shanghai_rollout_subject(question.subject):
            from app.services.question_processing.jobs import enqueue_on_publish_sync

            enqueue_on_publish_sync(db, question)
            if not defer_textbook_enqueue:
                from app.services.textbooks.jobs import enqueue_on_publish_sync as enqueue_textbook

                enqueue_textbook(db, question)
        if copy_embedding:
            if embedding_version is None:
                raise PublishingError("candidate embedding is unavailable")
            _copy_embedding(db, candidate.id, question.id, embedding_version)
        if is_math_subject(question.subject) and not is_shanghai_rollout_subject(question.subject):
            from app.services.metadata.import_queue import enqueue_import_metadata_sync

            enqueue_import_metadata_sync(db, question=question, job=job)
        if is_english_subject(question.subject):
            from app.services.questions.english_vocabulary_store import (
                queue_english_vocabulary_refresh_on_commit,
            )

            queue_english_vocabulary_refresh_on_commit(
                db,
                question.id,
                trace_id=question.embedding_trace_id,
            )
    target_id = question.merged_into_id or question.id
    candidate.status = CandidateStatus.approved
    if (duplicate_evidence or {}).get("publication_snapshot"):
        duplicate_evidence = {**duplicate_evidence, "published_question_id": str(target_id)}
    candidate.duplicate_evidence = duplicate_evidence
    relation = (
        _paper_question(
            db,
            candidate,
            paper_id,
            job_id,
            target_id,
            route,
        )
        if link_relation
        else None
    )
    _audit(db, candidate, paper_id, job_id, "question.published", review_policy_version, route, question.id)
    if match is not None:
        db.flush()  # 后续原卷核验需要立刻读到这条建题审计。
    return Publication(target_id, relation, created_question=match is None)


def _copy_embedding(db: Session, candidate_id: uuid.UUID, question_id: uuid.UUID, version: str) -> None:
    source = db.scalar(select(QuestionEmbedding).where(QuestionEmbedding.candidate_id == candidate_id, QuestionEmbedding.embedding_version == version))
    if source is None:
        raise PublishingError("candidate embedding is unavailable")
    existing = db.scalar(select(QuestionEmbedding).where(QuestionEmbedding.question_id == question_id, QuestionEmbedding.embedding_version == version))
    if existing is None:
        db.add(QuestionEmbedding(question_id=question_id, embedding_model=source.embedding_model, embedding_dimension=source.embedding_dimension, output_dtype=source.output_dtype, embedding_version=source.embedding_version, content_hash=source.content_hash, embedding=source.embedding))


def _paper_question(db: Session, candidate, paper_id: uuid.UUID, job_id: uuid.UUID, question_id: uuid.UUID, evidence: dict | None) -> PaperQuestion:
    existing = db.scalar(select(PaperQuestion).where(PaperQuestion.paper_id == paper_id, PaperQuestion.source_order == candidate.source_order).with_for_update())
    if existing is not None:
        if existing.candidate_id != candidate.id or existing.question_id != question_id:
            raise PublishingError("paper question source order is already linked")
        return existing
    relation = PaperQuestion(paper_id=paper_id, question_id=question_id, candidate_id=candidate.id, source_order=candidate.source_order, question_no=candidate.question_no, page_range=candidate.page_range, markdown_span=candidate.markdown_span, block_ids=candidate.block_ids, source_evidence=evidence, linked_by_job_id=job_id)
    db.add(relation)
    db.flush()
    return relation


def _audit(db: Session, candidate, paper_id, job_id, action, review_policy_version, evidence, question_id=None) -> None:
    db.add(AuditEvent(entity_type="question_candidate", entity_id=candidate.id, action=action, actor_role="system", evidence=evidence, import_job_id=job_id, candidate_id=candidate.id, question_id=question_id, paper_id=paper_id, review_policy_version=review_policy_version))


def _require_mineru_approval(candidate, kind: str, approval: dict | None) -> None:
    expected = "duplicate" if kind == "duplicate" else "approve"
    if not isinstance(approval, dict) or approval.get("decision") != expected:
        raise PublishingError("human approval is required")
    actor = str(approval.get("actor_user_id") or "")
    if not actor or actor in {"system", "None"}:
        raise PublishingError("human approval is required")
    _require_approval_tokens(candidate, approval)


def _require_approval_tokens(candidate, approval: dict) -> None:
    evidence = candidate.split_evidence if isinstance(candidate.split_evidence, dict) else {}
    if approval.get("bundle_hash") != evidence.get("bundle_hash"):
        raise PublishingError("human approval does not match source bundle")
    expected_hash = evidence.get("content_hash") or content_hash_of(candidate)
    if approval.get("content_hash") != expected_hash:
        raise PublishingError("human approval does not match candidate content")
    try:
        approved_version = int(approval.get("candidate_version"))
    except (TypeError, ValueError) as exc:
        raise PublishingError("human approval does not match candidate version") from exc
    if approved_version != int(candidate.version):
        raise PublishingError("human approval does not match candidate version")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


def _require_system_approval(job, candidate, kind: str, approval: dict) -> None:
    from app.services.questions.quality_router import ReviewPolicySnapshot
    from app.services.questions.source_review import content_hash_of

    if requires_human_review(candidate):
        raise PublishingError("regenerated candidates require human review")
    if not automatic_review_enabled(job) or kind != "active":
        raise PublishingError("system approval requires an automatic import")
    if ai_review_enabled(getattr(job, "stage_inputs", None)):
        # 终审建题时候选已置为 approved，按“已记录批准”形态校验凭证；
        # AI 凭证自带 input/result 双版本，不能用 candidate_version 令牌再比一次。
        if not (
            recorded_ai_system_decision(candidate, job)
            or _valid_ai_system_approval(candidate, job, approval, stage="input")
        ):
            raise PublishingError("current AI review and system approval are required")
        return
    if approval.get("actor_role") != "system" or approval.get("policy") != RULES_POLICY or approval.get("decision") != "approve":
        raise PublishingError("system approval policy is invalid")
    policy = (job.stage_inputs or {}).get("review_policy_snapshot")
    if not isinstance(policy, dict) or approval.get("review_policy_version") != policy.get("version"):
        raise PublishingError("system approval policy is stale")
    evidence = candidate.split_evidence or {}
    if current_pdf_issue(candidate, job) or approval_blockers(candidate) or evidence.get("problems"):
        raise PublishingError("candidate requires manual review")
    if route_quality(candidate, ReviewPolicySnapshot.from_state(policy)).kind != "active":
        raise PublishingError("candidate requires manual quality review")
    if approval.get("content_hash") != content_hash_of(candidate):
        raise PublishingError("system approval does not match current content")
    _require_approval_tokens(candidate, approval)


def _publish_job(db, job_id):
    return db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)


def _mineru_evidence_present(candidate) -> bool:
    evidence = getattr(candidate, "split_evidence", None)
    if not isinstance(evidence, dict):
        return False
    key = evidence.get("question_key")
    bundle_hash = evidence.get("bundle_hash")
    return isinstance(key, str) and bool(key) and isinstance(bundle_hash, str) and _HASH_RE.fullmatch(bundle_hash) is not None


def _accepts_context_kwarg(fn) -> bool:
    try:
        parameters = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return "context" in parameters or any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in parameters.values()
    )


def _zjw_review_formula_ids(candidate, evidence: dict, bundle: dict) -> set[str]:
    """当前有效 AI 审核对纯公式 content_asset 的双视觉确认，身份须同时匹配内容、材料与图片摘要。"""
    record = evidence.get("ai_review")
    if not isinstance(record, dict) or record.get("status") != "passed":
        return set()
    if (record.get("bundle_hash") != evidence.get("bundle_hash")
            or record.get("content_hash") != content_hash_of(candidate)):
        return set()
    result = record.get("result")
    ids = result.get("confirmed_formula_figure_ids") if isinstance(result, dict) else None
    if not isinstance(ids, list):
        return set()
    assets = {
        item.get("figure_id"): item
        for item in bundle.get("figure_assets") or [] if isinstance(item, dict)
    }
    declared = {
        item.get("figure_id"): item
        for item in evidence.get("asset_decisions") or []
        if isinstance(item, dict) and isinstance(item.get("figure_id"), str)
    }
    manifest = {
        item.get("image_id"): item
        for item in record.get("_image_manifest") or [] if isinstance(item, dict)
    }
    from app.services.imports.ai_review_figure_safety import formula_transcription_present_in_candidate

    candidate_text = {
        key: getattr(candidate, key, None)
        for key in ("stem_text", "answer_text", "solution_text", "options_json", "formulas")
    }
    confirmed = set()
    for figure_id in ids:
        asset = assets.get(figure_id) if isinstance(figure_id, str) else None
        decision = declared.get(figure_id) if isinstance(figure_id, str) else None
        image = manifest.get(f"figure:{figure_id}") if isinstance(figure_id, str) else None
        if (
            asset is None
            or decision is None
            or asset.get("kind") == "formula_asset"
            or decision.get("kind") != "formula"
            or not isinstance(asset.get("sha256"), str)
            or not asset["sha256"]
            or image is None
            or image.get("sha256") != asset["sha256"]
            or not formula_transcription_present_in_candidate(decision.get("transcription") or "", candidate_text)
        ):
            continue
        confirmed.add(figure_id)
    return confirmed


def zjw_formula_content_asset_ids(bundle: dict, evidence: dict) -> set[str]:
    """定位当前材料包内由识别结果明确分类为公式的内容图。"""
    rows = evidence.get("asset_decisions")
    if not isinstance(rows, list):
        return set()
    kinds = {
        row["figure_id"]: row.get("kind")
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("figure_id"), str)
    }
    return {
        asset["figure_id"]
        for asset in bundle.get("figure_assets") or []
        if isinstance(asset, dict) and asset.get("kind") == "content_asset"
        and isinstance(asset.get("figure_id"), str) and kinds.get(asset["figure_id"]) == "formula"
    }


def _human_confirmed_formula_ids(approval: dict | None) -> frozenset[str]:
    """从调用方已验证的人工通过凭证读取当时确认的公式图片。"""
    if not isinstance(approval, dict) or approval.get("decision") != "approve":
        return frozenset()
    ids = approval.get("confirmed_formula_figure_ids")
    if not isinstance(ids, list) or not all(isinstance(item, str) and item for item in ids):
        return frozenset()
    return frozenset(ids)


def unresolved_zjw_content_assets(
    bundle: dict, candidate, evidence: dict, *, job=None,
    human_confirmed_formula_ids: frozenset[str] = frozenset(),
) -> list[str]:
    """逐张核对组卷网 content_asset 是否合法绑图或已获公式确认。"""
    assets = [
        item for item in bundle.get("figure_assets") or []
        if isinstance(item, dict) and item.get("kind") != "formula_asset" and item.get("figure_id")
    ]
    if not assets:
        return []
    decisions = {
        item.get("figure_id"): item
        for item in evidence.get("asset_decisions") or []
        if isinstance(item, dict) and isinstance(item.get("figure_id"), str)
    }
    # 历史材料没有逐图声明契约，保持只读兼容，不新增拒绝。
    if not decisions and not human_confirmed_formula_ids:
        return []
    bound: set[str] = set()
    for ref in getattr(candidate, "figures", None) or []:
        if not isinstance(ref, dict) or (ref.get("role") not in {"stem", "solution"} and ref.get("excluded") is not True):
            continue
        figure_id = ref.get("figure_id")
        if isinstance(figure_id, str) and figure_id:
            bound.add(figure_id)
        artifact_id = ref.get("artifact_id")
        if isinstance(artifact_id, str) and artifact_id:
            for asset in assets:
                if str(asset.get("artifact_id")) == artifact_id:
                    bound.add(asset["figure_id"])
    from app.services.questions.zjw_formula_confirmation import confirmed_stem_formula_ids

    disposed = bound | _zjw_review_formula_ids(candidate, evidence, bundle) | confirmed_stem_formula_ids(
        candidate, evidence, bundle=bundle, job=job,
    )
    if human_confirmed_formula_ids:
        disposed.update(human_confirmed_formula_ids & zjw_formula_content_asset_ids(bundle, evidence))
    return [asset["figure_id"] for asset in assets if asset["figure_id"] not in disposed]


def _require_mineru_source(
    db, job, candidate, *, context=None, human_confirmed_formula_ids: frozenset[str] = frozenset(),
) -> None:
    evidence = candidate.split_evidence if isinstance(candidate.split_evidence, dict) else {}
    has_option_figures = any(isinstance(item, dict) and item.get("option_label") for item in candidate.figures or [])
    duplicate_figures = has_relations(candidate.figures)
    disposed_figures = has_figure_dispositions(candidate.figures)
    if disposed_figures:
        if content_hash_of(candidate) != evidence.get("content_hash"):
            raise PublishingError("配图排除或移除决定与当前内容不一致")
        try:
            validate_candidate_relations(candidate)
        except ValueError as exc:
            raise PublishingError(str(exc)) from exc
    if has_option_figures or disposed_figures:
        from app.services.questions.figure_references import validate_candidate_figure_sources_sync
        # 选项图来源核验复用当前请求共享的材料 memo，避免重复读盘/渲染同一份来源图。
        previous_context = db.info.get("source_material_context") if hasattr(db, "info") else None
        if context is not None and hasattr(db, "info"):
            db.info["source_material_context"] = context
        try:
            validate_candidate_figure_sources_sync(db, candidate, candidate.figures)
        except BusinessError as exc:
            raise PublishingError("duplicate figure does not match current question source" if duplicate_figures
                                  else "option figure does not match current question source") from exc
        finally:
            if context is not None and hasattr(db, "info"):
                if previous_context is None:
                    db.info.pop("source_material_context", None)
                else:
                    db.info["source_material_context"] = previous_context
    if evidence.get("source_type") == "pdf_manual":
        from app.services.questions.source_review import load_current_bundle
        try:
            if evidence.get("content_hash") != content_hash_of(candidate):
                raise ValueError("content changed")
            bundle = load_current_bundle(db, job, candidate, expected_hash=evidence.get("bundle_hash"), context=context)
            if (evidence.get("materials") or {}).get("crop_pdf_sha256") != bundle["crop_pdf_sha256"]:
                raise ValueError("source changed")
            if candidate.status is not CandidateStatus.rejected and approval_blockers(candidate):
                raise ValueError("incomplete candidate")
            figures = validate_question_figures_sync(db, source_figures(candidate.figures), import_job_id=job.id)
            owned = {item["artifact_id"] for item in figures or []}
            for ref in evidence.get("figure_refs") or []:
                if str(ref.get("artifact_id")) not in owned:
                    raise ValueError("figure missing")
                _assert_source_asset(db, candidate, ref, evidence.get("bundle_hash"))
            if option_figure_gate_applies(candidate):
                require_option_figure_binding(candidate.options_json, effective_figures(candidate.figures))
        except (BusinessError, KeyError, TypeError, ValueError, AttributeError) as exc:
            raise PublishingError("human approval does not match manual PDF source") from exc
        return
    # 整卷复用任务（whole-mineru-reuse-v1）只冻结复用策略，不写识别材料命名空间；
    # 它们没有识别材料可比对，必须按已确认裁剪来源校验，不能因为「需要人工审核」
    # 就落进识别材料分支并被误判为源不匹配。
    if "recognition_review" in (job.stage_inputs or {}):
        from app.services.imports.recognition_execution import current_material, read_asset
        try:
            material = current_material(
                db,
                job,
                evidence.get('question_key'),
                **({"context": context} if context is not None and _accepts_context_kwarg(current_material) else {}),
            )
            if material['bundle_hash'] != evidence.get('bundle_hash') or evidence.get('content_hash') != content_hash_of(candidate):
                raise ValueError('source or content changed')
            for part in material['parts']:
                read_asset(db, job, part['asset'])
            _require_recognition_figures(db, job, candidate, evidence, material, read_asset)
            if candidate.status is not CandidateStatus.rejected and approval_blockers(candidate):
                raise ValueError('incomplete candidate')
        except (BusinessError, ImportStageError, KeyError, TypeError, ValueError, AttributeError, OSError):
            raise PublishingError('human approval does not match recognition source') from None
        return
    if (job.stage_inputs or {}).get("pipeline_version") == "zjw-question-llm-v1":
        from app.services.questions.solution_figures import ZJW_SOLUTION_CROP, require_solution_figure_sources
        from app.services.questions.source_review import load_current_bundle
        from app.services.zjw.question_llm import read_zjw_part_bytes

        try:
            if evidence.get("content_hash") != content_hash_of(candidate):
                raise ValueError
            bundle = load_current_bundle(db, job, candidate, expected_hash=evidence.get("bundle_hash"), context=context)
            for part in bundle["parts"]:
                read_zjw_part_bytes(db, job, bundle, part["part_id"])
            for asset in bundle.get("figure_assets") or []:
                read_zjw_part_bytes(db, job, bundle, asset["figure_id"], figure=True)
            figures = validate_question_figures_sync(db, source_figures(candidate.figures), import_job_id=job.id)
            if not has_option_figures:
                try:
                    require_solution_figure_sources(db, job, candidate, bundle, figures or [])
                except BusinessError as exc:
                    raise PublishingError(exc.message) from exc
            owned = {item["artifact_id"] for item in figures or []}
            assets = {str(item.get("artifact_id")) for item in bundle.get("figure_assets") or []}
            for ref in evidence.get("figure_refs") or []:
                if ref.get("kind") == ZJW_SOLUTION_CROP:
                    continue  # 已按当前候选及原 PNG 校验，派生图不改写冻结包。
                if str(ref.get("artifact_id")) not in owned & assets:
                    raise ValueError
                _assert_source_asset(db, candidate, ref, evidence.get("bundle_hash"))
            # 逐图核验出处与处置，人工凭证只覆盖批准时明确核对的公式图。
            unresolved = unresolved_zjw_content_assets(
                bundle, candidate, evidence, job=job,
                human_confirmed_formula_ids=human_confirmed_formula_ids,
            )
            if unresolved:
                raise PublishingError("zjw content asset disposition incomplete: " + ", ".join(sorted(unresolved)))
        except ImportStageError as exc:
            if exc.retryable:
                raise
            raise PublishingError("human approval does not match source materials") from exc
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise PublishingError("human approval does not match source materials") from exc
        return
    if ai_review_enabled(getattr(job, "stage_inputs", None)):
        from app.services.imports.question_source_bundle import read_bundle_materials
        from app.services.questions.source_review import load_current_bundle

        if evidence.get("content_hash") != content_hash_of(candidate):
            raise PublishingError("system approval does not match current content")
        bundle = load_current_bundle(db, job, candidate, expected_hash=evidence.get("bundle_hash"), context=context)
        if context is not None and _accepts_context_kwarg(read_bundle_materials):
            read_bundle_materials(db, job, bundle, context=context)
        else:
            read_bundle_materials(db, job, bundle)
    regions = job.stage_outputs.get("regions") if isinstance(getattr(job, "stage_outputs", None), dict) else None
    if not isinstance(regions, dict) or regions.get("confirmed_revision") != regions.get("revision"):
        raise PublishingError("human approval does not match confirmed source")
    bundles = regions.get("bundles") if isinstance(regions.get("bundles"), dict) else {}
    if bundles.get("active") is False:
        raise PublishingError("human approval does not match confirmed source")
    questions = bundles.get("questions") if isinstance(bundles.get("questions"), dict) else {}
    entry = questions.get(evidence.get("question_key"))
    if not isinstance(entry, dict) or entry.get("bundle_hash") != evidence.get("bundle_hash"):
        raise PublishingError("human approval does not match confirmed source")
    materials = evidence.get("materials")
    images = materials.get("image_sha256") if isinstance(materials, dict) else None
    pdf_sha = materials.get("crop_pdf_sha256") if isinstance(materials, dict) else None
    if (
        not isinstance(pdf_sha, str)
        or _HASH_RE.fullmatch(pdf_sha) is None
        or not isinstance(images, list)
        or not images
        or any(not isinstance(item, str) or _HASH_RE.fullmatch(item) is None for item in images)
    ):
        raise PublishingError("human approval does not match source materials")
    if "figure_asset_missing" in (evidence.get("problems") or []):
        raise PublishingError("source figure asset is missing")
    refs = evidence.get("figure_refs") or []
    if not isinstance(refs, list):
        raise PublishingError("source figure asset is missing")
    for ref in refs:
        if not isinstance(ref, dict) or not ref.get("artifact_id"):
            raise PublishingError("source figure asset is missing")
    # 覆盖检查必须包括不展示的原图，不能因排除而豁免来源核验。
    figures = validate_question_figures_sync(db, source_figures(candidate.figures), import_job_id=candidate.import_job_id)
    owned = {item["artifact_id"] for item in figures or []}
    for ref in refs:
        if str(ref["artifact_id"]) not in owned:
            raise PublishingError("source figure asset is missing")
        _assert_source_asset(db, candidate, ref, evidence.get("bundle_hash"))
    if option_figure_gate_applies(candidate):
        try:
            require_option_figure_binding(candidate.options_json, effective_figures(candidate.figures) if disposed_figures else figures)
        except BusinessError as exc:
            raise PublishingError(exc.message) from exc


def _assert_source_asset(db, candidate, ref, bundle_hash) -> None:
    try:
        artifact_id = uuid.UUID(str(ref["artifact_id"]))
    except (TypeError, ValueError) as exc:
        raise PublishingError("source figure asset is missing") from exc
    artifact = db.get(ProcessingArtifact, artifact_id)
    if artifact is None or getattr(artifact, "import_job_id", None) != candidate.import_job_id:
        raise PublishingError("source figure asset is missing")
    if getattr(artifact, "artifact_type", None) not in {"question_figure", "mineru_image"}:
        raise PublishingError("source figure asset is missing")
    file_rec = db.get(File, getattr(artifact, "file_id", None))
    if file_rec is None or not str(getattr(file_rec, "mime_type", "")).startswith("image/"):
        raise PublishingError("source figure asset is missing")
    if artifact.artifact_type == "mineru_image":
        return
    metadata = artifact.artifact_metadata if isinstance(getattr(artifact, "artifact_metadata", None), dict) else {}
    size = getattr(file_rec, "size_bytes", None)
    if (
        metadata.get("derived_from") not in {"confirmed_part_png", "zjw_content_asset"}
        or metadata.get("bundle_hash") != bundle_hash
        or not metadata.get("source_part_id")
        or metadata.get("source_part_id") != ref.get("source_part_id")
        or getattr(artifact, "checksum", None) != getattr(file_rec, "sha256", None)
        or type(size) is not int
        or size < 1
        or size > MAX_IMAGE_BYTES
    ):
        raise PublishingError("source figure asset is missing")


def _required_recognition_figures(material: dict) -> dict[str, dict]:
    """列出材料里必须随题携带的来源配图；筛选规则与候选写入保持一致。"""
    part_ids = {part.get("part_id") for part in material.get("parts") or [] if isinstance(part, dict)}
    required = {}
    for asset in material.get("figure_assets") or []:
        if not isinstance(asset, dict) or not asset.get("artifact_id"):
            continue
        # 公式正文已经转录为文本，原始公式图片保存在材料证据中，不重复附到正式题。
        if asset.get("kind") in {"formula_asset", "question_render"} or asset.get("source_part_id") not in part_ids:
            continue
        required[str(asset["artifact_id"])] = asset
    return required


def _require_recognition_figures(db, job, candidate, evidence, material, read_asset) -> None:
    """冻结的来源配图必须仍被当前 figures 覆盖，且归属与摘要仍与权威材料一致。

    允许人工修改配图角色，但任何一张必需配图都不能被静默丢掉。
    """
    required = _required_recognition_figures(material)
    refs = evidence.get("figure_refs") if isinstance(evidence.get("figure_refs"), list) else []
    covered = {str(item.get("artifact_id")) for item in candidate.figures or []
               if isinstance(item, dict) and item.get("artifact_id")}
    linked = set()
    for ref in refs:
        if not isinstance(ref, dict) or not ref.get("artifact_id"):
            raise ValueError("source figure reference is invalid")
        artifact_id = str(ref["artifact_id"])
        asset = required.get(artifact_id)
        digest = str(ref.get("sha256") or "")
        if asset is None or not digest or digest != str(asset.get("sha256") or ""):
            raise ValueError("source figure reference changed")
        if artifact_id not in covered:
            raise ValueError("source figure is missing")
        linked.add(artifact_id)
        read_asset(db, job, {"artifact_id": artifact_id, "sha256": digest})
    if required.keys() - linked:
        raise ValueError("required source figure is not attached")
