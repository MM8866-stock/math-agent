"""新版逐题材料的内容摘要、人工批准与配图补充。

不读取或修改冻结材料包模块；调用方只使用 question_source_bundle 的公开函数。
"""

from __future__ import annotations

import hashlib
import inspect as py_inspect
import math
import re
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timezone

import pymupdf
from sqlalchemy import and_, case, event, false, func, inspect, or_, select, true
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    AuditEvent,
    CandidateStatus,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionQuality,
    QuestionSolutionSource,
)
from app.services.imports.artifacts import get_or_create_artifact, store_binary_asset
from app.services.imports.question_crops import MAX_IMAGE_BYTES
from app.services.imports.jsonb_contracts import parse_ai_review_record
from app.services.imports.query_contracts import (
    SUPERSEDED_SOURCE_ORDER_BASE as SUPERSEDED_SOURCE_ORDER_BASE,
    active_candidate_clause,
    superseding_newer_import_job_clause,
)
from app.services.imports.recognition import PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION
from app.services.imports.status_contracts import REVIEW_DECIDED_CANDIDATE_STATUSES
from app.services.questions.figure_duplicates import (
    effective_figures, has_figure_dispositions, validate_candidate_relations,
)
from app.services.questions.figure_roles import figures_with_source_roles, source_figure_role
from app.services.questions.import_identity import lock_import_identity
from app.services.questions.option_figures import unbound_option_labels
from app.services.imports.job_ownership import job_creator_id, initial_job_creator_clause
from app.models.question import ENGLISH_WRITTEN_KINDS
from app.services.subjects import frozen_job_subject, is_english_subject, is_math_subject, same_subject
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import ensure_entity_trace
from app.services.questions.embeddings import ensure_embedding_trace, mark_embedding_content_changed

REVIEW_POLICY = "two-human-gates-v1"
ZJW_FORMULA_UNCONFIRMED = "content_asset_formula_unconfirmed"
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_PART_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ABSENT_SOURCE = frozenset({"source_absent", "not_selected"})
_STRUCTURAL_FIELDS = frozenset(
    {
        "question_type",
        "stem_text",
        "options_json",
        "answer_text",
        "analysis_text",
        "solution_text",
        "key_point_text",
        "notes_text",
        "formulas",
        "figures",
    }
)


def is_mineru_region_job(stage_inputs: object) -> bool:
    # Compatibility name: both paths reuse the existing private content review,
    # but only mineru-region-v1 has the separate region-confirmation gate.
    """判断任务是否走 MinerU 区域或组卷网逐题流水线。"""
    return isinstance(stage_inputs, dict) and ("recognition_review" in stage_inputs or stage_inputs.get("pipeline_version") in {PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION})


def is_mineru_region_candidate(candidate: object) -> bool:
    """判断候选是否来自 MinerU 区域或组卷网逐题流水线。"""
    evidence = getattr(candidate, "split_evidence", None)
    if not isinstance(evidence, dict):
        return False
    return "recognition_review" in evidence or evidence.get("pipeline_version") in {PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION} or evidence.get("review_policy") == REVIEW_POLICY


def assert_registered_content_editable(db: Session, candidate) -> None:
    """已登记的原卷题在题库中修改：审核页改过后与正式题不一致，定稿无法再通过。

    解析回填会把已登记题退回待审、通过时同步正式题，旧式候选通过时直接覆盖正式题，两者保留修改入口。
    """
    if not is_mineru_region_candidate(candidate) or isinstance(
        (candidate.split_evidence or {}).get("zjw_solution_backfill"), dict
    ):
        return
    if db.scalar(select(PaperQuestion.id).where(PaperQuestion.candidate_id == candidate.id).limit(1)) is not None:
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "本题已登记为正式题，请到题库中修改")


def private_review_candidate(candidate: object, job: object) -> bool:
    """判断候选题是否属于需授权才能查看的未发布材料。"""
    stage_inputs = getattr(job, "stage_inputs", None)
    return is_mineru_region_job(stage_inputs) or is_mineru_region_candidate(candidate)


_BATCH_NOT_LOADED = object()


def assert_mineru_actor(db: Session, job, identity, *, batch=_BATCH_NOT_LOADED) -> None:
    """未发布新版材料只给管理员，或初次导入批次的创建者。重处理只给管理员。"""

    role = getattr(getattr(identity, "role", None), "value", getattr(identity, "role", None))
    if role == "admin":
        return
    job_type = getattr(job, "job_type", None)
    job_type_value = getattr(job_type, "value", job_type)
    if job_type_value != ImportJobType.initial_import.value:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "无权访问该导入任务的未发布材料")
    if batch is _BATCH_NOT_LOADED:
        batch_id = getattr(job, "batch_id", None)
        batch = db.get(ImportBatch, batch_id) if batch_id is not None else None
    creator_id = job_creator_id(job, batch)
    if creator_id is None or creator_id != getattr(identity, "user_id", None):
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "无权访问该导入任务的未发布材料")


def mineru_review_visibility(identity):
    """历史审核队列仍共享；新版未发布结果按任务所有者收窄。"""

    legacy = and_(
        ImportJob.has_recognition_review_input.is_(False),
        or_(
            ImportJob.pipeline_version.is_(None),
            ImportJob.pipeline_version.notin_((PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION)),
        ),
    )
    role = getattr(getattr(identity, "role", None), "value", getattr(identity, "role", None))
    if role == "admin":
        return true()
    if identity is None:
        return legacy
    return or_(
        legacy,
        initial_job_creator_clause(identity.user_id),
    )


def locked_review_job(db: Session, job_id: uuid.UUID) -> ImportJob:
    """锁内读取提交后的任务，避免 expire_on_commit=False 时拿到取消前的旧对象。"""

    job = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    if getattr(job, "cancel_requested", False) or getattr(job, "status", None) == ImportJobStatus.cancelled:
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Import job is no longer reviewable")
    return job



_LOCKED_REVIEWS = "question_review_locked_entities"


@event.listens_for(Session, "after_transaction_end")
def _forget_locked_reviews(db, transaction) -> None:
    contexts = db.info.get(_LOCKED_REVIEWS)
    if contexts and any(
        context.transaction is transaction or context.nested_transaction is transaction
        for context in contexts.values()
    ):
        db.info.pop(_LOCKED_REVIEWS, None)


@event.listens_for(Session, "do_orm_execute")
def _forget_locked_reviews_on_statement(execution) -> None:
    # bulk DML 可绕过 identity map（synchronize_session=False），不能沿用旧快照。
    if not execution.is_select:
        execution.session.info.pop(_LOCKED_REVIEWS, None)


def _entity_snapshot(entity) -> dict:
    # JSON 字段原地修改也应失效；字符串正文不复制底层内容。
    from copy import deepcopy

    state = inspect(entity)
    return deepcopy({key: state.dict[key] for key in state.mapper.column_attrs.keys() if key in state.dict})


@dataclass(frozen=True)
class _LockedReviewContext:
    """只由写入口在 job -> paper -> candidate 锁链完成后登记的事务内凭证。"""

    session: Session
    transaction: object
    nested_transaction: object
    job: ImportJob
    paper: Paper
    candidate: QuestionCandidate
    identity: object
    snapshots: tuple[dict, dict, dict]

    def matches(self, db: Session, job_id, *, identity=None, check_candidate=True) -> bool:
        candidate_state = inspect(self.candidate)
        if (
            not candidate_state.identity
            or db is not self.session
            or db.get_transaction() is not self.transaction
            or not self.transaction.is_active
            or db.get_nested_transaction() is not self.nested_transaction
            or db.info.get(_LOCKED_REVIEWS, {}).get(candidate_state.identity[0]) is not self
            or inspect(self.job).identity != (job_id,)
            or (identity is not None and self.identity != identity)
        ):
            return False
        entities = (self.job, self.paper, self.candidate)
        for entity, snapshot in zip(entities if check_candidate else entities[:2], self.snapshots):
            state = inspect(entity)
            if (state.session is not db or not state.persistent or state.expired_attributes
                    or state.modified or entity in db.deleted
                    or snapshot != {key: state.dict[key] for key in snapshot if key in state.dict}):
                return False
        return (
            self.candidate.import_job_id == self.job.id
            and self.job.paper_id == self.paper.id
            and (not is_mineru_region_candidate(self.candidate) or is_active_candidate(self.candidate))
        )

    def after_candidate_write(self, db: Session):
        # 仅批准实现自身的同步写入之后调用；任务/试卷变化仍必须退回完整锁取。
        if not self.matches(db, self.job.id, check_candidate=False):
            return None
        context = replace(self, snapshots=(*self.snapshots[:2], _entity_snapshot(self.candidate)))
        db.info[_LOCKED_REVIEWS][self.candidate.id] = context
        return context


def _remember_locked_review(db: Session, job, paper, candidate, identity) -> _LockedReviewContext:
    context = _LockedReviewContext(
        db, db.get_transaction(), db.get_nested_transaction(), job, paper, candidate, identity,
        tuple(_entity_snapshot(entity) for entity in (job, paper, candidate)),
    )
    contexts = db.info.setdefault(_LOCKED_REVIEWS, {})
    # 提交/回滚后旧凭证绝不沿用，包括 expire_on_commit=False 的会话。
    if contexts and next(iter(contexts.values())).transaction is not context.transaction:
        contexts.clear()
    contexts[candidate.id] = context
    return context


def is_active_candidate(candidate: object) -> bool:
    """判断候选是否仍有效（未被取代且在有效来源序号内）。"""
    status = getattr(candidate, "status", None)
    if status is CandidateStatus.superseded or status == CandidateStatus.superseded:
        return False
    try:
        order = int(getattr(candidate, "source_order"))
    except (TypeError, ValueError):
        return False
    return 0 < order < SUPERSEDED_SOURCE_ORDER_BASE


def candidate_content_hash(
    *,
    question_type: object,
    stem_text: object,
    options_json: object,
    answer_text: object,
    solution_text: object,
    formulas: object,
    figures: object,
    notes_text: object = None,
    analysis_text: object = None,
    key_point_text: object = None,
) -> str:
    """覆盖题目内容及非空分析/点睛/原文备注；空值保持历史摘要，不是向量指纹。"""

    import json

    type_value = question_type.value if hasattr(question_type, "value") else question_type
    payload = {
        "question_type": type_value,
        "stem_text": stem_text or "",
        "options_json": options_json,
        "answer_text": answer_text or "",
        "solution_text": solution_text or "",
        "formulas": formulas,
        "figures": list(figures or []),
    }
    # Do not add empty keys: existing approvals and legacy review caches bind
    # to the exact old payload bytes when these optional fields are absent.
    if analysis_text:
        payload["analysis_text"] = analysis_text
    if key_point_text:
        payload["key_point_text"] = key_point_text
    if notes_text:
        payload["notes_text"] = notes_text
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def content_hash_of(candidate: object) -> str:
    """按候选内容字段计算内容摘要。"""
    return candidate_content_hash(
        question_type=getattr(candidate, "question_type", None),
        stem_text=getattr(candidate, "stem_text", None),
        options_json=getattr(candidate, "options_json", None),
        answer_text=getattr(candidate, "answer_text", None),
        analysis_text=getattr(candidate, "analysis_text", None),
        solution_text=getattr(candidate, "solution_text", None),
        key_point_text=getattr(candidate, "key_point_text", None),
        notes_text=getattr(candidate, "notes_text", None),
        formulas=getattr(candidate, "formulas", None),
        figures=getattr(candidate, "figures", None),
    )


def comparable_content_hash(subject: object, *, source: object | None = None) -> str:
    """Compare published content with candidate provenance, keeping explicit role edits distinct."""
    # publishing imports this module at module scope, so import its normalizer locally to avoid a circular import.
    from app.services.questions.publishing import normalize_options_json

    evidence_owner = source if source is not None else subject
    figures = figures_with_source_roles(
        getattr(subject, "figures", None), getattr(evidence_owner, "split_evidence", None)
    )
    return candidate_content_hash(
        question_type=getattr(subject, "question_type", None),
        stem_text=getattr(subject, "stem_text", None),
        options_json=normalize_options_json(getattr(subject, "options_json", None)),
        answer_text=getattr(subject, "answer_text", None),
        analysis_text=getattr(subject, "analysis_text", None),
        solution_text=getattr(subject, "solution_text", None),
        key_point_text=getattr(subject, "key_point_text", None),
        notes_text=getattr(subject, "notes_text", None),
        formulas=getattr(subject, "formulas", None),
        figures=effective_figures(figures),
    )


def assert_review_tokens(candidate: object, bundle_hash: str | None, content_hash: str | None) -> None:
    """新版必须同时匹配材料摘要和内容摘要；历史候选可以不传。"""

    if not is_mineru_region_candidate(candidate):
        if bundle_hash is None and content_hash is None:
            return
        evidence = getattr(candidate, "split_evidence", None) or {}
        if bundle_hash is not None and bundle_hash != evidence.get("bundle_hash"):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question candidate source bundle conflict")
        if content_hash is not None and content_hash != evidence.get("content_hash"):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question candidate content hash conflict")
        return
    evidence = getattr(candidate, "split_evidence", None) or {}
    expected_bundle = evidence.get("bundle_hash")
    expected_content = evidence.get("content_hash") or content_hash_of(candidate)
    if not _HASH_RE.fullmatch(bundle_hash or "") or bundle_hash != expected_bundle:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question candidate source bundle conflict")
    if not _HASH_RE.fullmatch(content_hash or "") or content_hash != expected_content:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question candidate content hash conflict")



def is_zjw_manual_candidate(candidate) -> bool:
    evidence = getattr(candidate, "split_evidence", None) or {}
    failure = evidence.get("recognition_failure")
    return (evidence.get("pipeline_version") == PIPELINE_ZJW_QUESTION
            and isinstance(failure, dict) and failure.get("schema") == "zjw-question-response-v1")


def manual_content_missing(candidate) -> bool:
    evidence = candidate.split_evidence or {}
    if evidence.get("source_type") == "pdf_manual" or is_zjw_manual_candidate(candidate):
        return not str(candidate.stem_text or "").strip()
    return ("recognition_review" in evidence and not (candidate.stem_text or "").strip()) or (
        "reuse" in evidence and "missing_stem" in (evidence.get("problems") or [])
    )

def option_figure_gate_applies(candidate: object) -> bool:
    """图像选项身份门禁作用于所有确认材料候选题（MinerU 区域、识别复核与组卷网），与定稿发布校验保持一致。"""
    return is_mineru_region_candidate(candidate)


def _is_zjw_candidate(candidate: object) -> bool:
    """组卷网候选的配图角色门禁不依赖识别失败分支，非破坏性 uncertain 候选同样适用。"""
    evidence = getattr(candidate, "split_evidence", None) or {}
    return (
        evidence.get("pipeline_version") == PIPELINE_ZJW_QUESTION
        or evidence.get("source_type") == "zjw_question"
    )


def _unassigned_figure(candidate: object) -> bool:
    return any(
        isinstance(item, dict) and item.get("role") not in {"stem", "solution"}
        for item in (effective_figures(getattr(candidate, "figures", None)) or [])
    )


def _current_ai_review_resolved(candidate: object, evidence: dict) -> bool:
    """当前有效 AI 审核已通过且仍对应当前内容时，其消解过的阻断码不再重复拦截。"""
    summary = parse_ai_review_record(evidence.get("ai_review"))
    if summary is None or summary.status != "passed":
        return False
    try:
        return summary.content_hash == content_hash_of(candidate)
    except (TypeError, ValueError, AttributeError):
        return False


def _human_bound_formula_figure(candidate: object, evidence: dict) -> bool:
    """人工把原公式图重新绑定为合法配图后，视为已显式处置该不确定性。"""
    refs = {
        str(item.get("artifact_id"))
        for item in (evidence.get("figure_refs") or [])
        if isinstance(item, dict) and item.get("artifact_id")
    }
    bound = {
        str(item.get("artifact_id"))
        for item in (getattr(candidate, "figures", None) or [])
        if isinstance(item, dict) and item.get("artifact_id") and item.get("role") in {"stem", "solution"}
    }
    return bool(bound - refs)


def require_written_kind(subject: str, candidate, *targets: Question) -> str | None:
    """仅允许有明确笔试题型的英语候选批准、关联或定稿。"""
    if not is_english_subject(subject):
        return None
    kind = (candidate.split_evidence or {}).get("english_question_kind")
    if kind not in ENGLISH_WRITTEN_KINDS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "英语题缺少有效笔试题型，请核对来源并重新识别，听力和口语不入库")
    if any(target.english_question_kind != kind for target in targets):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "英语笔试题型与正式题不一致，请核对来源和题型")
    return kind


def approval_blockers(candidate: object, *, human_formula_review: bool = False) -> list[str]:
    """列出批准门禁，仅允许明确的组卷网人工通过处置未确认公式。"""
    evidence = getattr(candidate, "split_evidence", None) or {}
    problems = evidence.get("problems") if isinstance(evidence.get("problems"), list) else []
    blockers = []
    try:
        validate_candidate_relations(candidate)
    except ValueError:
        blockers.append("figure_duplicate_invalid")
    from app.services.questions.option_figures import assert_option_identity
    try:
        assert_option_identity(getattr(candidate, "options_json", None))
    except BusinessError:
        blockers.append("option_identity_invalid")
    stem = getattr(candidate, "stem_text", None) or ""
    if (evidence.get("source_type") == "pdf_manual" or is_zjw_manual_candidate(candidate)) and getattr(candidate, "question_type", None) == "unknown":
        blockers.append("unknown_question_type")
    if (evidence.get("regeneration") or {}).get("status") in {"queued", "running"}:
        blockers.append("reparse_in_progress")
    if "source_crop_incomplete" in problems:
        blockers.append("source_crop_incomplete")
    if "source_structure_conflict" in problems:
        blockers.append("source_structure_conflict")
    if not str(stem).strip() or stem == "（题干未识别）" or "missing_stem" in problems:
        blockers.append("missing_stem")
    zjw = _is_zjw_candidate(candidate)
    figures_unassigned = zjw and _unassigned_figure(candidate)
    ai_review_resolved = _current_ai_review_resolved(candidate, evidence)
    if "figure_asset_missing" in problems and (not _figures_cover_refs(candidate) or figures_unassigned):
        blockers.append("figure_asset_missing")
    if figures_unassigned:
        blockers.append("figure_role_unresolved")
    if "figure_asset_uncertain" in problems and not ai_review_resolved and figures_unassigned:
        blockers.append("figure_asset_uncertain")
    if (
        ZJW_FORMULA_UNCONFIRMED in problems
        and not (human_formula_review and zjw)
        and not ai_review_resolved
        and not _human_bound_formula_figure(candidate, evidence)
    ):
        from app.services.questions.zjw_formula_confirmation import all_stem_formulas_confirmed

        if not all_stem_formulas_confirmed(candidate, evidence):
            blockers.append(ZJW_FORMULA_UNCONFIRMED)
    if (
        option_figure_gate_applies(candidate)
        and unbound_option_labels(getattr(candidate, "options_json", None), getattr(candidate, "figures", None))
    ):
        # 空文本（纯图片）选项必须绑定有效题干配图才能批准；不按图数量或顺序推断。
        blockers.append("option_figure_missing")
    if zjw and evidence.get("answer_state") == "selected":
        from app.services.zjw.restrictions import KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256

        materials = evidence.get("materials") if isinstance(evidence.get("materials"), dict) else {}
        image_digests = materials.get("image_sha256") if isinstance(materials.get("image_sha256"), list) else []
        solution_digest = materials.get("solution_image_sha256")
        if any(
            isinstance(digest, str) and digest in KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256
            for digest in (*image_digests, solution_digest)
        ):
            blockers.append("zjw_answer_rate_limited")
        has_solution_text = any(
            str(getattr(candidate, field, None) or "").strip()
            for field in ("answer_text", "analysis_text", "solution_text", "key_point_text")
        )
        has_solution_figure = any(
            isinstance(item, dict) and item.get("role") == "solution"
            for item in (effective_figures(getattr(candidate, "figures", None)) or [])
        )
        if not has_solution_text and not has_solution_figure:
            blockers.append("missing_annotated_solution")
    return blockers


def human_approval_payload(
    candidate: object,
    *,
    actor_user_id: uuid.UUID,
    decision: str,
    bundle_hash: str,
    content_hash: str,
) -> dict[str, object]:
    """构造人工批准的决策载荷，缺少决策或操作人时抛校验错误。"""
    if decision not in {"approve", "duplicate"}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Human review decision is required")
    if not actor_user_id:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Human review decision is required")
    return {
        "actor_user_id": str(actor_user_id),
        "decision": decision,
        "bundle_hash": bundle_hash,
        "content_hash": content_hash,
        "candidate_version": int(candidate.version),
    }


def remember_human_decision(candidate, approval: dict, *, published_question_id: uuid.UUID | None = None) -> None:
    """把人工批准决策写入候选的切题证据中。"""
    evidence = dict(candidate.split_evidence or {})
    evidence["human_approval"] = {
        "actor_user_id": approval["actor_user_id"],
        "decision": approval["decision"],
        "bundle_hash": approval["bundle_hash"],
        "content_hash": approval["content_hash"],
        "candidate_version": approval["candidate_version"],
    }
    if "confirmed_formula_figure_ids" in approval:
        evidence["human_approval"]["confirmed_formula_figure_ids"] = approval["confirmed_formula_figure_ids"]
    if "recognition_review" in evidence:
        # SQLAlchemy version_id_col increments when this decision is flushed.
        evidence["human_approval"]["result_version"] = int(candidate.version) + 1
    if published_question_id is not None:
        evidence["published_question_id"] = str(published_question_id)
    candidate.split_evidence = evidence


def revoke_content_approval(
    candidate, *, invalidate_embedding: bool = True, embedding_content_changed: bool = True,
    stem_formula_confirmation: dict | None = None,
) -> bool:
    """内容变化后撤销旧批准和依赖内容的去重建议，但保留用户刚写入的正文。"""

    if not is_mineru_region_candidate(candidate):
        return False
    from app.services.questions.zjw_formula_confirmation import STEM_FORMULA_CONFIRMATION

    evidence = dict(candidate.split_evidence or {})
    evidence["content_hash"] = content_hash_of(candidate)
    if (
        evidence.get("pipeline_version") in {PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION}
        or "recognition_review" in evidence
        or "ai_review" in evidence
    ):
        evidence["human_content_edited"] = True
    ai_review = evidence.get("ai_review")
    if isinstance(ai_review, dict):
        evidence["ai_review"] = {
            **ai_review,
            "status": "stale",
            "stale_reason": "content_changed",
            "stale_at": datetime.now(timezone.utc).isoformat(),
        }
    evidence.pop("human_approval", None)
    evidence.pop("system_approval", None)
    evidence.pop("published_question_id", None)
    problems = list(evidence.get("problems") or [])
    had_formula_confirmation = evidence.pop(STEM_FORMULA_CONFIRMATION, None) is not None
    if stem_formula_confirmation is not None:
        evidence[STEM_FORMULA_CONFIRMATION] = stem_formula_confirmation
    elif had_formula_confirmation and ZJW_FORMULA_UNCONFIRMED not in problems:
        problems.append(ZJW_FORMULA_UNCONFIRMED)
    if not str(candidate.stem_text or "").strip():
        if "missing_stem" not in problems:
            problems.append("missing_stem")
    else:
        problems = [item for item in problems if item != "missing_stem"]
    if _figures_cover_refs(candidate, evidence):
        problems = [item for item in problems if item != "figure_asset_missing"]
    elif "figure_asset_missing" not in problems:
        # 有引用但当前 figures 未覆盖（被清空或替换）同样记为缺图，不能静默丢图。
        problems.append("figure_asset_missing")
    if option_figure_gate_applies(candidate):
        if unbound_option_labels(candidate.options_json, candidate.figures):
            # 空文本（纯图片）选项未绑定有效题干配图：保持可见并明确待人工核对。
            if "option_figure_missing" not in problems:
                problems.append("option_figure_missing")
        else:
            problems = [item for item in problems if item != "option_figure_missing"]
    evidence["problems"] = problems
    if evidence.get("source_type") == "pdf_manual" or is_zjw_manual_candidate(candidate):
        evidence["manual_content_required"] = not bool(str(candidate.stem_text or "").strip())
        evidence["requires_human_review"] = True
    candidate.split_evidence = evidence
    candidate.hard_gate_failed = bool(approval_blockers(candidate))
    if candidate.status in {CandidateStatus.approved, CandidateStatus.duplicate}:
        candidate.status = CandidateStatus.review_required
    candidate.reviewed_by = None
    candidate.reviewed_at = None
    candidate.duplicate_of_question_id = None
    candidate.duplicate_similarity = None
    candidate.duplicate_evidence = None
    if invalidate_embedding:
        candidate.embedding_status = "stale"
        if embedding_content_changed:
            mark_embedding_content_changed(candidate)
        else:
            ensure_embedding_trace(candidate)
    return True


def structural_fields() -> frozenset[str]:
    """返回候选的结构化字段名列表。"""
    return _STRUCTURAL_FIELDS


def plan_candidate_release(existing: list, results: list[dict]) -> list[dict]:
    """未变题保留原行；变化或删除题腾出 source_order 后标记为历史。"""

    active = [item for item in existing if is_active_candidate(item)]
    by_key = {}
    for item in active:
        evidence = item.split_evidence if isinstance(item.split_evidence, dict) else {}
        key = evidence.get("question_key")
        if isinstance(key, str):
            by_key[key] = item
    used_orders = {int(item.source_order) for item in existing}
    actions: list[dict] = []
    seen: set[str] = set()
    for result in results:
        key = result["question_key"]
        seen.add(key)
        current = by_key.get(key)
        fingerprint = result.get("input_fingerprint")
        previous = current.split_evidence or {} if current is not None else {}
        protected = bool(previous.get("human_content_edited") or previous.get("previous_review_candidate_id")
                         or has_figure_dispositions(getattr(current, "figures", None)))
        # 重新配置识别模型不意味着可以覆盖同一份封存材料上的人工编辑和已核对的排除关系。
        same_material = bool(previous.get("bundle_hash") and previous["bundle_hash"] == result.get("bundle_hash"))
        unchanged = same_material if protected else previous.get("input_fingerprint") == fingerprint
        if current is not None and unchanged:
            actions.append({"op": "keep", "candidate": current, "result": result})
            continue
        if current is not None:
            actions.append({"op": "supersede", "candidate": current, "source_order": _tombstone_order(used_orders)})
        actions.append({"op": "insert", "result": result,
                        **({"previous_review": current} if protected else {})})
    for key, current in by_key.items():
        if key not in seen:
            actions.append({"op": "supersede", "candidate": current, "source_order": _tombstone_order(used_orders)})
    return actions


def review_job_order():
    """A currently authorized takeover precedes older published/pending results."""
    from app.services.imports.crop_recovery_authority import manual_review_clause
    return (case((manual_review_clause(), 1), else_=0).desc(), ImportJob.created_at.desc(), ImportJob.id.desc())


def review_only_originally_succeeded(job) -> bool:
    """仅恢复执行期间继承原有 succeeded 资格，不提升 failed 或历史任务。"""
    states = getattr(job, "stage_states", None) or {}
    marker = states.get("ai_review_recovery") if isinstance(states, dict) else None
    original = marker.get("original_job") if isinstance(marker, dict) else None
    return bool(
        job.status == ImportJobStatus.queued and job.current_stage == ImportJobStage.embedding
        and isinstance(marker, dict) and marker.get("mode") == "current_model_review_only"
        and marker.get("status") in {"pending", "running"} and not marker.get("pipeline_finished_at")
        and isinstance(original, dict) and original.get("status") == "succeeded"
        and not getattr(job, "cancel_requested", False)
    )


def reviewable_pending_clause():
    """新版可审核待处理任务过滤条件（基于存储生成列，避免解压大 JSONB）。"""
    return and_(
        or_(
            ImportJob.has_recognition_review_input.is_(True),
            ImportJob.pipeline_version.in_((PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION)),
        ),
        or_(
            ImportJob.status.in_((ImportJobStatus.running, ImportJobStatus.succeeded)),
            # 仅审核恢复临时排队不应让原本可见的待审结果消失；不能使原本
            # failed 的历史结果变为可见，其他最新结果与审核状态围栏照常生效。
            and_(
                ImportJob.status == ImportJobStatus.queued,
                ImportJob.cancel_requested.is_(False),
                ImportJob.current_stage == ImportJobStage.embedding,
                ImportJob.ai_review_recovery_active.is_(True),
            ),
        ),
        or_(
            ImportJob.routing_state_status.in_(("awaiting_human_review", "succeeded")),
            and_(
                ImportJob.has_ai_review_input.is_(False),
                ImportJob.extracting_state_status == "succeeded",
            ),
        ),
        or_(
            ImportJob.pipeline_version == PIPELINE_ZJW_QUESTION,
            ImportJob.question_review_output_status.is_(None),
            ImportJob.question_review_output_status.in_((
                "awaiting",
                "pending",
                "",
                "rejected",
            )),
        ),
    )


def reviewable_job_clause(*, paper_ids=None):
    """当前正式结果，或最新一份尚未替换正式关联的新版待审结果。"""

    pending = reviewable_pending_clause()
    from app.services.imports.crop_recovery_authority import manual_review_clause
    manual = manual_review_clause()
    latest = (
        select(ImportJob.id)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .where(or_(pending, manual))
        .distinct(ImportJob.paper_id)
        .order_by(ImportJob.paper_id, *review_job_order())
        .correlate(None)
    )
    if paper_ids is not None:
        latest = latest.where(
            ImportJob.paper_id == paper_ids
            if isinstance(paper_ids, (uuid.UUID, str))
            else ImportJob.paper_id.in_(paper_ids)
        )
    return or_(ImportJob.id == Paper.current_result_job_id, ImportJob.id.in_(latest))


def assert_job_reviewable(job: ImportJob, paper: Paper, latest_pending_id: uuid.UUID | None) -> None:
    """确认任务仍是可审核的当前结果，否则抛不可发布错误。"""
    if paper.current_result_job_id == job.id:
        return
    if latest_pending_id == job.id and is_mineru_region_job(job.stage_inputs):
        review = ((job.stage_outputs or {}).get("question_review") or {})
        if review.get("status") not in {"finalized", "rejected"}:
            return
    raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Candidate belongs to a historical import result")


def _accepts_context_kwarg(fn) -> bool:
    try:
        parameters = py_inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return "context" in parameters or any(
        param.kind is py_inspect.Parameter.VAR_KEYWORD for param in parameters.values()
    )


def _clear_candidate_bytes(context) -> None:
    """释放单题原始字节缓存，保留同卷共享的 standard_pdf/layout 摘要与产物元数据。"""
    context.materials.clear()
    context.artifact_bytes.clear()
    context.artifact_provenance.clear()


def load_current_bundle(db: Session, job: ImportJob, candidate, *, expected_hash: str, context=None):
    """读取候选当前材料包并校验摘要，不一致时抛版本冲突。"""
    if context is None:
        # 同一请求已注入共享材料 memo 时复用，避免终审各分支重复读盘/渲染。
        session_info = getattr(db, "info", None)
        if isinstance(session_info, dict):
            context = session_info.get("source_material_context")
    evidence = candidate.split_evidence or {}
    question_key = evidence.get("question_key")
    if evidence.get("source_type") == "pdf_manual":
        from app.services.imports.manual_source_bundle import load
        bundle = load(
            db, job, question_key, expected_hash=expected_hash,
            **({"context": context} if context is not None and _accepts_context_kwarg(load) else {}),
        )
        if (evidence.get("region_revision") != bundle["region_revision"]
                or (evidence.get("materials") or {}).get("image_sha256") != [part["image_sha256"] for part in bundle["parts"]]):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "人工来源候选与当前材料不一致")
        return bundle
    if "recognition_review" in (job.stage_inputs or {}):
        from app.services.imports.recognition_execution import current_material
        try:
            material = current_material(
                db, job, question_key,
                **({"context": context} if context is not None and _accepts_context_kwarg(current_material) else {}),
            )
            if material['bundle_hash'] != expected_hash:
                raise ValueError('source changed')
            return material
        except (KeyError, TypeError, ValueError):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Recognition source verification failed") from None
    if not isinstance(question_key, str) or not question_key:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question candidate source bundle conflict")
    if (job.stage_inputs or {}).get("pipeline_version") == PIPELINE_ZJW_QUESTION:
        from app.services.zjw.question_llm import zjw_bundle_hash

        try:
            entry = job.stage_outputs["zjw_questions"]["questions"][question_key]
            bundle = entry["bundle"]
            if bundle.get("source_type") != "zjw_question" or bundle.get("question_key") != question_key or bundle.get("bundle_hash") != expected_hash or zjw_bundle_hash(bundle) != expected_hash:
                raise ValueError
            if not bundle.get("parts") or any(part.get("role") not in {"question", "shared", "answer", "solution", "answer_solution"} or part.get("page_no") is not None or part.get("rect") is not None for part in bundle["parts"]):
                raise ValueError
            if (evidence.get("materials") or {}).get("image_sha256") != [part["image_sha256"] for part in bundle["parts"]]:
                raise ValueError
            return bundle
        except (KeyError, TypeError, ValueError):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question candidate source bundle conflict") from None
    from app.services.imports import question_source_bundle
    try:
        bundle = question_source_bundle.load_confirmed_bundle(
            db, job, question_key, expected_hash=expected_hash,
            **({"context": context} if context is not None and _accepts_context_kwarg(question_source_bundle.load_confirmed_bundle) else {}),
        )
    except BusinessError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question candidate source bundle conflict") from exc
    if not isinstance(bundle, dict) or bundle.get("bundle_hash") != expected_hash:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question candidate source bundle conflict")
    return bundle


def publish_approved_candidate(db: Session, job, candidate, *, context=None) -> Question:
    """整卷定稿时为已通过候选创建正式题；单题通过阶段不再提前入库。

    依赖候选上已写入的 human_approval / system_approval 凭证；终审时用当前候选版本
    重建令牌，避免 remember_human_decision 落库时 version_id_col 自增导致的版本漂移。
    """

    from app.services.questions.automatic_review import valid_system_decision
    from app.services.questions.publishing import PublishingError, publish_candidate

    evidence = dict(candidate.split_evidence or {})
    system_decision = valid_system_decision(candidate, job)
    approval = dict((evidence.get("system_approval") if system_decision else evidence.get("human_approval")) or {})
    if approval.get("decision") != "approve":
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Approval is incomplete")
    if not system_decision or "result_version" not in approval:
        # 人工凭证与 rules-v1 系统凭证记录的是批准瞬间的候选版本，落库后 version_id_col 会自增；
        # 终审建题按当前版本重建令牌，只改版本号，不动材料与内容摘要。
        # AI 凭证自带 input/result 双版本，保持不变。
        approval["candidate_version"] = int(candidate.version)
    embedding_version = db.scalar(
        select(QuestionEmbedding.embedding_version)
        .where(QuestionEmbedding.candidate_id == candidate.id)
        .order_by(QuestionEmbedding.created_at.desc())
        .limit(1)
    )
    try:
        publication = publish_candidate(
            db,
            candidate=candidate,
            paper_id=job.paper_id,
            job_id=job.id,
            kind="active",
            embedding_version=embedding_version,
            copy_embedding=embedding_version is not None,
            # 系统批准的相似匹配只留审计，建新题时不能被默认 None 清空。
            duplicate_evidence=(
                candidate.duplicate_evidence
                if system_decision and approval.get("duplicate_resolution") == "new" else None
            ),
            human_approval=None if system_decision else approval,
            system_approval=approval if system_decision else None,
            link_relation=False,
            source_context=context,
            defer_textbook_enqueue=True,
        )
    except PublishingError as exc:
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, str(exc)) from exc
    question = db.get(Question, publication.question_id)
    if question is None:
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Approved question is unavailable")
    # 归档时返回的是共享题，切勿用本卷的审核人、时间或向量追踪覆盖它。
    if not publication.created_question:
        return question
    # 不把正式题 ID 写回候选证据：写入会让 version_id_col 再自增，
    # 使 AI/人工凭证的结果版本与当前版本失配；建题幂等改由试卷关系表承担。
    if candidate.reviewed_by is not None:
        question.created_by = candidate.reviewed_by
        question.reviewed_by = candidate.reviewed_by
    ensure_entity_trace(question, attribute="embedding_trace_id")
    question.reviewed_at = question.reviewed_at or datetime.now(timezone.utc)
    if settings.TEXTBOOK_AUTO_LINK_ON_PUBLISH and is_math_subject(question.subject):
        from app.services.textbooks.jobs import enqueue_on_publish_sync as enqueue_textbook

        db.flush()
        enqueue_textbook(db, question)
    return question


def _routing_counts(
    candidates: list[QuestionCandidate], *, db: Session | None = None, job: ImportJob | None = None,
) -> dict[str, int]:
    """候选批准后仍可能归档，按本次建题审计还原发布时的归属，重入不重复扣减。"""
    archived = 0
    if db is not None and job is not None:
        approved = [c.id for c in candidates if c.status is CandidateStatus.approved]
        if approved:
            query = select(AuditEvent.entity_id).where(
                AuditEvent.entity_type == "question_candidate", AuditEvent.entity_id.in_(approved),
                AuditEvent.candidate_id == AuditEvent.entity_id, AuditEvent.action == "question.published",
                AuditEvent.import_job_id == job.id, AuditEvent.paper_id == job.paper_id,
                AuditEvent.evidence["merged_into_id"].astext.is_not(None),
            ).distinct()
            archived = len(db.scalars(query).all())
    status_counts = Counter(candidate.status.value for candidate in candidates)
    return {
        "candidate_count": len(candidates),
        "review_required_count": status_counts["review_required"],
        "created_count": status_counts["approved"] - archived,
        "duplicate_count": status_counts["duplicate"] + archived,
    }


def refresh_routing_counts(db: Session, job: ImportJob, candidates: list[QuestionCandidate]) -> None:
    """只改任务统计，不能写回候选导致批准凭证版本失效。"""
    outputs = dict(job.stage_outputs or {})
    states = dict(job.stage_states or {})
    if "routing" not in outputs and "routing" not in states:
        return
    counts = _routing_counts(candidates, db=db, job=job)
    if "routing" in outputs:
        job.stage_outputs = {**outputs, "routing": {**outputs["routing"], **counts}}
    if "routing" in states:
        job.stage_states = {**states, "routing": {**states["routing"], **counts}}


def published_source(db: Session, candidate_id, job_id, paper_id, *, merged_into=None) -> Question | None:
    """按完整建题凭证读取本卷原题，供首次发布核对和重试时复用。"""
    from app.services.questions.solution_sources import _publication_ids

    query = select(Question).where(
        Question.created_by_job_id == job_id,
        Question.id.in_(_publication_ids(candidate_id, job_id, paper_id)),
    ).execution_options(include_merged_questions=True)
    if merged_into is not None:
        query = query.where(Question.merged_into_id == merged_into)
    return db.scalar(query)


def _accepted_question(db: Session, job, candidate, *, context=None) -> Question:
    """取已通过候选的正式题；本任务尚未建题的在此一次创建。

    除旧 published_question_id 与试卷关系外，组卷网仅发布题目时也可按来源引用重入。
    """

    evidence = candidate.split_evidence or {}
    question_id = evidence.get("published_question_id")
    if question_id:
        question = db.get(Question, uuid.UUID(str(question_id)), with_for_update=True, populate_existing=True)
        if question is not None:
            return question
    relation = db.scalar(
        select(PaperQuestion).where(PaperQuestion.candidate_id == candidate.id).with_for_update()
    )
    if relation is not None:
        question = db.get(Question, relation.question_id, with_for_update=True, populate_existing=True)
        if question is not None:
            return question
    if (job.stage_inputs or {}).get("pipeline_version") == PIPELINE_ZJW_QUESTION:
        published_id = db.scalar(
            select(QuestionSolutionSource.question_id).where(QuestionSolutionSource.candidate_id == candidate.id)
        )
        if published_id is not None:
            question = db.get(Question, published_id, with_for_update=True, populate_existing=True)
            if question is None:
                raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "已发布的组卷网题目不存在")
            return question
    return publish_approved_candidate(db, job, candidate, context=context)


def _definite_review_pending(db: Session, job_id: uuid.UUID) -> int | None:
    """仅在 pending 可精确计算时提前返回；系统凭证有效性仍由完整流程核验。"""
    # no_autoflush 等直接调用保留 identity map 中尚未落库的候选行为。
    if any(
        isinstance(row, QuestionCandidate) and row.import_job_id == job_id
        for collection in (db.new, db.dirty, db.deleted) for row in collection
    ):
        return None
    regeneration = func.coalesce(
        QuestionCandidate.split_evidence["regeneration"]["status"].astext.in_(("queued", "running")),
        false(),
    )
    terminal = tuple(REVIEW_DECIDED_CANDIDATE_STATUSES)
    definite_pending = or_(
        QuestionCandidate.status.notin_(terminal),
        regeneration,
        and_(QuestionCandidate.reviewed_by.is_(None), QuestionCandidate.status != CandidateStatus.approved),
    )
    # valid_system_decision 首先要求 approved；其余状态不可能凭系统结论免审。
    uncertain = and_(
        QuestionCandidate.status == CandidateStatus.approved,
        QuestionCandidate.reviewed_by.is_(None),
        ~regeneration,
    )
    result = db.execute(
        select(func.count().filter(definite_pending), func.count().filter(uncertain))
        .select_from(QuestionCandidate)
        .where(
            QuestionCandidate.import_job_id == job_id,
            active_candidate_clause(),
        )
    ).one()
    pending, unknown = result
    return pending if pending and not unknown else None


def finalize_reviewed_import(
    db: Session, job_id: uuid.UUID, *, _locked: _LockedReviewContext | None = None, partial: bool = False,
) -> dict:
    """全部活动候选通过后才替换试卷关联；不以部分通过冒充整卷登记。

    例外只有一种：组卷网试卷由审核员显式要求 partial=True，仅登记已有有效结论的题并记录
    其余题数；之后每次定稿自动把新通过的题按原题序追加，直到没有遗留题为止。
    """

    from app.services.questions.automatic_review import valid_system_decision
    from app.services.imports.ai_review_config import ai_review_enabled
    from app.services.imports.review_mode import recognition_requires_human

    locked = _locked if _locked is not None and _locked.matches(db, job_id) else None
    job = locked.job if locked is not None else db.get(
        ImportJob, job_id, with_for_update=True, populate_existing=True,
    )
    if job is None or not is_mineru_region_job(job.stage_inputs):
        return {"status": "not_applicable"}
    if getattr(job, "cancel_requested", False) or job.status == ImportJobStatus.cancelled:
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Import job is no longer reviewable")
    paper = locked.paper if locked is not None else db.get(
        Paper, job.paper_id, with_for_update=True, populate_existing=True,
    )
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    if (job_subject := frozen_job_subject(job.stage_inputs)) and not same_subject(
        paper.subject, job_subject
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "试卷学科与导入任务冻结学科不一致")
    review = dict(((job.stage_outputs or {}).get("question_review") or {}))
    from app.services.imports.crop_recovery import is_recovery
    manual_recovery = is_recovery(job)
    ai_review = ai_review_enabled(job.stage_inputs) and not manual_recovery
    if manual_recovery:
        from app.services.imports.crop_recovery import recovery_state
        regions, _recovery = recovery_state(job)
        if (regions.get("confirmed_revision") != regions.get("revision")
                or (regions.get("manual_bundles") or {}).get("active") is not True):
            raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "人工裁剪来源尚未确认")
    if (ai_review and job.status not in {ImportJobStatus.running, ImportJobStatus.succeeded}
            and not review_only_originally_succeeded(job)):
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "AI review import is no longer reviewable")
    if manual_recovery and not review.get("current_result_replaced"):
        # A historical takeover may replace an already-known newer result, but
        # never one produced or retried after its server-captured authority.
        from app.services.imports.crop_recovery_authority import assert_current
        assert_current(db, job, confirmed=True)
    if ai_review and not review.get("current_result_replaced"):
        # 只拦截迟到的首次关系切换；已登记结果的重入不覆盖后来的正式结果。
        # 仅显式声明的状态集合（排除 skipped_duplicate）会阻断旧任务首次定稿。
        newer_job = db.scalar(
            select(ImportJob.id).where(superseding_newer_import_job_clause(job)).limit(1)
        )
        if newer_job is not None:
            raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Import job was superseded by a newer result")
    zjw = (job.stage_inputs or {}).get("pipeline_version") == PIPELINE_ZJW_QUESTION
    # 只把真实登记过的历史结果交给增量补题；旧 publication_only 摘要不是登记凭证。
    registered = bool(review.get("current_result_replaced")) or (
        "current_result_replaced" not in review
        and not review.get("publication_only")
        and paper.current_result_job_id == job.id
    )
    mode = _finalize_mode(zjw, partial, registered, review, paper, job)
    # 已登记定稿卷可能走增量修复，必须先保留其原有整卷分支。
    if mode == "full" and not (not zjw and registered and review.get("status") == "finalized"):
        pending = _definite_review_pending(db, job.id)
        if pending is not None:
            return {"status": "awaiting", "pending": pending}
    candidates = [
        row
        for row in db.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job.id)
            .order_by(QuestionCandidate.source_order)
        ).all()
        if is_active_candidate(row)
    ]
    repaired = any((row.split_evidence or {}).get("generation_id") for row in candidates)
    if not zjw and repaired and registered and review.get("status") == "finalized":
        return finalize_repaired_import(db, job, paper, candidates, review)
    def _undecided(row) -> bool:
        return (
            row.status not in REVIEW_DECIDED_CANDIDATE_STATUSES
            or ((row.split_evidence or {}).get("regeneration") or {}).get("status") in {"queued", "running"}
            or (row.reviewed_by is None and not valid_system_decision(row, job))
        )

    held: list[QuestionCandidate] = []
    if mode == "full":
        pending = sum(1 for row in candidates if _undecided(row))
        if not candidates or pending:
            return {"status": "awaiting", "pending": pending}
        rejected = sum(row.status is CandidateStatus.rejected for row in candidates)
        if rejected and rejected < len(candidates):
            # 保存建议或重生成会推进拒绝题的版本；整卷未就绪时不校验其旧批准证据，
            # 也不能因此回滚另一题刚作出的有效审核结论。全拒绝保留下方兼容摘要。
            return {"status": "awaiting", "pending": rejected}
        checked = candidates
    else:
        # 部分登记：被驳回、待审、重生成中或结论无效的题一律留待之后处理，不进入本次校验与登记。
        held = [row for row in candidates if _undecided(row) or row.status is CandidateStatus.rejected]
        checked = [row for row in candidates if row not in held]
        if not checked:
            return {"status": "awaiting", "pending": len(held)}
        if not held and mode == "partial":
            mode, checked = "full", candidates
        rejected = sum(row.status is CandidateStatus.rejected for row in held)
    lock_import_identity(db, checked)
    accepted = []
    system_count = sum(valid_system_decision(row, job) for row in checked)
    from app.services.imports.question_source_bundle_io import SourceMaterialReadContext

    read_context = SourceMaterialReadContext()
    try:
        for candidate in checked:
            if candidate.status is CandidateStatus.rejected:
                continue
            try:
                evidence = candidate.split_evidence or {}
                system_decision = valid_system_decision(candidate, job)
                approval = evidence.get("system_approval") if system_decision else evidence.get("human_approval") or {}
                if ai_review and system_decision:
                    # AI 凭证不代替当前资产读取；终审再次核验 PDF/PNG/配图及内容哈希。
                    from app.services.questions.publishing import PublishingError, _require_mineru_source

                    try:
                        _require_mineru_source(db, job, candidate, context=read_context)
                    except PublishingError as exc:
                        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, str(exc)) from exc
                if manual_recovery or recognition_requires_human(job.stage_inputs):
                    actor = str(approval.get("actor_user_id") or "")
                    # result_version 只在候选确实经过识别复核命名空间时由 remember_human_decision 记录；
                    # 整卷复用等没有该标记的候选改由状态、材料摘要与内容摘要校验，不要求不存在的字段。
                    result_version_recorded = "recognition_review" in evidence
                    if (not actor or actor in {"system", "None"}
                            or actor != str(candidate.reviewed_by)
                            or approval.get('decision') != {CandidateStatus.approved: 'approve', CandidateStatus.duplicate: 'duplicate', CandidateStatus.rejected: 'reject'}.get(candidate.status)
                            or approval.get('bundle_hash') != evidence.get('bundle_hash')
                            or (result_version_recorded and (
                                type(approval.get("result_version")) is not int
                                or approval["result_version"] != candidate.version))
                            or approval.get("content_hash") != content_hash_of(candidate)):
                        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Current human recognition review is required")
                    # 最终关系切换再次读取当前材料，不能只相信历史批准 JSON。
                    from app.services.questions.publishing import (
                        PublishingError, _human_confirmed_formula_ids, _require_mineru_source,
                    )
                    try:
                        _require_mineru_source(
                            db, job, candidate, context=read_context,
                            human_confirmed_formula_ids=(
                                frozenset() if system_decision else _human_confirmed_formula_ids(approval)
                            ),
                        )
                    except PublishingError as exc:
                        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, str(exc)) from exc
                if approval.get("content_hash") != evidence.get("content_hash") or approval.get("bundle_hash") != evidence.get("bundle_hash"):
                    raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question candidate content hash conflict")
                if candidate.status is CandidateStatus.duplicate:
                    if approval.get("decision") != "duplicate" or candidate.duplicate_of_question_id is None:
                        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Duplicate review decision is incomplete")
                    question = db.get(
                        Question, candidate.duplicate_of_question_id, with_for_update=True, populate_existing=True
                    )
                else:
                    if approval.get("decision") != "approve":
                        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Approval is incomplete")
                    # 单题通过只记录结论；整卷到这里才一次性建正式题。
                    question = _accepted_question(db, job, candidate, context=read_context)
                if question is None:
                    raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Approved question is unavailable")
                shared = question
                if candidate.status is CandidateStatus.approved:
                    question = published_source(
                        db, candidate.id, job.id, paper.id, merged_into=shared.id,
                    ) or shared
                resolved_target = shared if question.merged_into_id else question
                if not same_subject(paper.subject, question.subject) or not same_subject(
                    paper.subject, resolved_target.subject
                ):
                    raise BusinessError(ErrorCode.VERSION_CONFLICT, "终审挂接题目与试卷学科不一致")
                require_written_kind(paper.subject, candidate, question, resolved_target)
                if ai_review and system_decision and (
                    (
                        (candidate.split_evidence or {}).get("published_question_id") not in (None, str(question.id))
                    )
                    or question.created_by_job_id != job.id
                    or question.quality_status is not QuestionQuality.active
                ):
                    raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "AI approved question no longer matches its publication")
                if (
                    zjw
                    and candidate.status is CandidateStatus.approved
                    and isinstance(evidence.get("zjw_solution_backfill"), dict)
                    and comparable_content_hash(question, source=candidate) != comparable_content_hash(candidate)
                ):
                    from app.services.zjw.solution_backfill import sync_backfilled_published_question

                    synced_question, _ = sync_backfilled_published_question(
                        db, job, candidate, actor_user_id=candidate.reviewed_by,
                    )
                    if synced_question is not None:
                        question = synced_question
                if candidate.status is CandidateStatus.approved and comparable_content_hash(question, source=candidate) != comparable_content_hash(candidate):
                    raise BusinessError(ErrorCode.VERSION_CONFLICT, "Published question content hash conflict")
                accepted.append((candidate, shared if question.merged_into_id else question))
            finally:
                # 逐题完成后立即释放单题 PDF/PNG 字节，保持 O(1) 内存占用，同时保留整卷级摘要复用。
                _clear_candidate_bytes(read_context)
    finally:
        read_context.clear()
    refresh_routing_counts(db, job, candidates)
    if mode != "full":
        return _finalize_zjw_partial(db, job, paper, review, accepted, held, rejected, append=mode == "append")
    if zjw:
        # 组卷网逐题导入和补题共用完整校验，全部通过后才登记正式关系。
        return _finalize_zjw_import(db, job, paper, review, accepted, rejected)
    if (review.get("status") == "finalized" and registered) or (
        review.get("status") == "rejected" and not accepted
    ):
        _sync_question_review_state(job, review)

        return {
            "status": review["status"],
            "partial": bool(review.get("partial")),
            "published_count": review.get("published_count", 0),
            "rejected_count": review.get("rejected_count", 0),
        }
    if not accepted:
        _store_question_review(
            job,
            {
                "status": "rejected",
                "partial": True,
                "published_count": 0,
                "rejected_count": rejected,
                "current_result_replaced": False,
            },
        )
        db.add(
            AuditEvent(
                entity_type="import_job",
                entity_id=job.id,
                action="import.question_review_rejected",
                actor_role="user",
                import_job_id=job.id,
                paper_id=paper.id,
                evidence={"published_count": 0, "rejected_count": rejected, "complete": False},
            )
        )
        db.flush()
        return {"status": "rejected", "partial": True, "published_count": 0, "rejected_count": rejected}
    if manual_recovery and not review.get("current_result_replaced"):
        # Recheck immediately before the irreversible result-link switch. The
        # caller still holds job -> paper locks throughout human finalization.
        assert_current(db, job, confirmed=True)
    _replace_paper_questions(db, job, paper, accepted)
    partial = rejected > 0
    _store_question_review(
        job,
        {
            "status": "finalized",
            "partial": partial,
            "published_count": len(accepted),
            "rejected_count": rejected,
            "current_result_replaced": True,
            "automatic_count": system_count,
        },
    )
    job.status = ImportJobStatus.succeeded
    job.finished_at = datetime.now(timezone.utc)
    job.progress = 1
    db.add(
        AuditEvent(
            entity_type="import_job",
            entity_id=job.id,
            action="import.question_review_finalized",
            actor_role="system" if system_count == len(candidates) else "user",
            import_job_id=job.id,
            paper_id=paper.id,
            evidence={"published_count": len(accepted), "rejected_count": rejected, "automatic_count": system_count, "complete": not partial},
        )
    )
    db.flush()
    return {"status": "finalized", "partial": partial, "published_count": len(accepted), "rejected_count": rejected}


def _finalize_mode(zjw, partial, registered, review, paper, job) -> str:
    """full：全部通过才登记；partial：审核员显式要求首次部分登记；append：已部分登记后自动追加。"""
    if not zjw:
        if partial:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "仅组卷网试卷支持部分登记")
        return "full"
    if registered and review.get("partial") is True and paper.current_result_job_id == job.id:
        return "append"
    if not partial:
        return "full"
    if paper.current_result_job_id not in (None, job.id):
        # 首次登记会替换试卷现有关系；已有其他结果时，部分结果不能顶替更完整的旧结果。
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "该试卷已有正式结果，部分登记不能替换它，请整卷审核通过后再登记")
    return "partial"


def _new_relation(job, candidate, question, paper) -> PaperQuestion:
    from app.services.questions.automatic_review import valid_system_decision

    evidence = candidate.split_evidence or {}
    return PaperQuestion(
        paper_id=paper.id,
        question_id=question.id,
        candidate_id=candidate.id,
        source_order=candidate.source_order,
        question_no=candidate.question_no,
        page_range=candidate.page_range,
        markdown_span=candidate.markdown_span,
        block_ids=candidate.block_ids,
        source_evidence={
            "review_decision": candidate.status.value,
            "bundle_hash": evidence.get("bundle_hash"),
            "content_hash": evidence.get("content_hash"),
            "review_mode": "system" if valid_system_decision(candidate, job) else "human",
        },
        linked_by_job_id=job.id,
    )


def _append_paper_questions(db, job, paper, accepted) -> int:
    """只给尚无关系的题序补关系；已登记的题不改写，被其他结果占用的题序直接报冲突。"""
    existing = {
        row.source_order: row
        for row in db.scalars(select(PaperQuestion).where(PaperQuestion.paper_id == paper.id).with_for_update()).all()
    }
    added = 0
    for candidate, question in accepted:
        relation = existing.get(candidate.source_order)
        if relation is not None:
            if relation.candidate_id == candidate.id and relation.question_id == question.id:
                continue
            # 已登记的题被驳回后重生成：新题接替原题序，原正式题本身不改。
            if not _rejected_ancestor_relation(db, candidate, relation, job.id):
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "原卷题序已被其他结果占用")
            db.delete(relation)
            db.flush()
        db.add(_new_relation(job, candidate, question, paper))
        added += 1
    db.flush()
    return added


def _finalize_zjw_partial(db, job, paper, review, accepted, held, rejected, *, append: bool) -> dict:
    """组卷网部分登记：仅登记已通过的题；没有遗留题时回到完整定稿状态。"""
    from app.services.imports.ai_review_config import ai_review_enabled
    from app.services.questions.automatic_review import valid_system_decision
    from app.services.questions.solution_sources import bind_solution_source

    for _candidate, question in accepted:
        if not same_subject(paper.subject, question.subject):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "终审挂接题目与试卷学科不一致")
    for candidate, question in accepted:
        bind_solution_source(db, job, candidate, question.id)
    if append:
        _append_paper_questions(db, job, paper, accepted)
    else:
        _replace_paper_questions(db, job, paper, accepted)
    # 系统批准凭证已失效的题退回待审，否则它既没登记，审核中心又当它已通过。
    for candidate in held:
        if candidate.status is CandidateStatus.approved and candidate.reviewed_by is None \
                and not valid_system_decision(candidate, job):
            evidence = dict(candidate.split_evidence or {})
            evidence.pop("system_approval", None)
            candidate.split_evidence = evidence
            candidate.status = CandidateStatus.review_required
    # 还有遗留题时审核并未结束：不能标 finalized，否则重审、配图框选、批次与导入列表都会当整卷已完成。
    summary = {
        "status": "pending" if held else "finalized",
        "partial": bool(held),
        "published_count": len(accepted),
        "rejected_count": rejected,
        "held_count": len(held),
        "current_result_replaced": True,
        "publication_only": False,
    }
    if ai_review_enabled(job.stage_inputs):
        summary["automatic_count"] = sum(valid_system_decision(candidate, job) for candidate, _ in accepted)
    _store_question_review(job, summary)
    if held:
        states = dict(job.stage_states or {})
        states["question_review"] = {
            **dict(states.get("question_review") or {}),
            "status": "pending",
            "published_count": len(accepted),
            "held_count": len(held),
            "summary": f"已登记 {len(accepted)} 题，另有 {len(held)} 题待审核后补入",
        }
        job.stage_states = states
    db.add(AuditEvent(
        entity_type="import_job", entity_id=job.id, action="import.question_review_partial_registered",
        actor_role="user", import_job_id=job.id, paper_id=paper.id,
        evidence={"published_count": len(accepted), "held_count": len(held), "append": append},
    ))
    db.flush()
    return summary


def _replace_paper_questions(db, job, paper, accepted) -> None:
    """按原题序登记正式关系并切换当前试卷结果；只写关系，不改题库里的题目内容。"""

    for _candidate, question in accepted:
        if not same_subject(paper.subject, question.subject):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "终审挂接题目与试卷学科不一致")
    existing = list(
        db.scalars(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id).with_for_update()
        ).all()
    )
    for relation in existing:
        db.delete(relation)
    db.flush()
    for candidate, question in accepted:
        db.add(_new_relation(job, candidate, question, paper))
    paper.current_result_job_id = job.id


def _finalize_zjw_import(db, job, paper, review, accepted, rejected):
    """组卷网定稿：全部通过才登记 PaperQuestion，否则保持仅发布题目。"""
    from app.services.questions.solution_sources import bind_solution_source

    for _candidate, question in accepted:
        if not same_subject(paper.subject, question.subject):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "终审挂接题目与试卷学科不一致")
    for candidate, question in accepted:
        bind_solution_source(db, job, candidate, question.id)

    # 此字段记录本任务曾完成登记；是否仍为当前结果由回执另行核对指针。
    # 保留登记事实，防止旧任务重复定稿时覆盖后续新版结果。
    registered = bool(review.get("current_result_replaced"))
    if accepted and not rejected and not registered:
        _replace_paper_questions(db, job, paper, accepted)
        registered = True
    from app.services.imports.ai_review_config import ai_review_enabled
    from app.services.questions.automatic_review import valid_system_decision

    summary = {
        "status": "finalized" if accepted else "rejected",
        "partial": rejected > 0,
        "published_count": len(accepted),
        "rejected_count": rejected,
        "current_result_replaced": registered,
        "publication_only": not registered,
    }
    if ai_review_enabled(job.stage_inputs):
        summary["automatic_count"] = sum(valid_system_decision(candidate, job) for candidate, _ in accepted)
    _store_question_review(job, summary)
    db.flush()
    return summary


def finalize_repaired_import(db, job, paper, candidates, review):
    """定稿卷的补题只追加原题序空位，绝不删除或更新此前通过的题。"""
    if paper.current_result_job_id != job.id:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "原卷发布结果已变更")
    if (job_subject := frozen_job_subject(job.stage_inputs)) and not same_subject(
        paper.subject, job_subject
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "试卷学科与导入任务冻结学科不一致")
    from app.services.imports.question_source_bundle_io import SourceMaterialReadContext

    lock_import_identity(db, candidates)
    accepted = [row for row in candidates if row.status in {CandidateStatus.approved, CandidateStatus.duplicate}]
    read_context = SourceMaterialReadContext()
    try:
        for candidate in accepted:
            evidence = candidate.split_evidence or {}
            if not evidence.get("generation_id"):
                continue
            approval = evidence.get("human_approval") or {}
            decision = "duplicate" if candidate.status is CandidateStatus.duplicate else "approve"
            if (approval.get("decision") != decision or approval.get("bundle_hash") != evidence.get("bundle_hash")
                    or approval.get("content_hash") != evidence.get("content_hash")):
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "修复题审核摘要冲突")
            question_id = candidate.duplicate_of_question_id if decision == "duplicate" else None
            question = (
                db.get(Question, uuid.UUID(str(question_id)), with_for_update=True, populate_existing=True)
                if question_id
                else None
            )
            if question is None and decision != "duplicate":
                # 补题也只在此刻建正式题，之前单题通过没有提前入库。
                try:
                    question = _accepted_question(db, job, candidate, context=read_context)
                finally:
                    _clear_candidate_bytes(read_context)
            if question is None:
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "修复题发布内容冲突")
            if not same_subject(paper.subject, question.subject):
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "修复题与原卷学科不一致")
            if decision == "approve" and comparable_content_hash(
                published_source(db, candidate.id, job.id, paper.id, merged_into=question.id) or question,
                source=candidate,
            ) != comparable_content_hash(candidate):
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "修复题发布内容冲突")
            relation = db.scalar(select(PaperQuestion).where(PaperQuestion.paper_id == paper.id,
                                                             PaperQuestion.source_order == candidate.source_order).with_for_update())
            if relation is not None and relation.candidate_id == candidate.id and relation.question_id == question.id:
                continue
            if relation is not None and not _rejected_ancestor_relation(db, candidate, relation, job.id):
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "原卷题序已被其他结果占用")
            if relation is None:
                relation = PaperQuestion(paper_id=paper.id, source_order=candidate.source_order, linked_by_job_id=job.id)
                db.add(relation)
            # Replace only the explicitly rejected ancestor's slot; never edit its formal question.
            relation.question_id = question.id
            relation.candidate_id = candidate.id
            relation.question_no = candidate.question_no
            relation.page_range = candidate.page_range
            relation.markdown_span = candidate.markdown_span
            relation.block_ids = candidate.block_ids
            relation.source_evidence = {"review_decision": decision, "bundle_hash": evidence.get("bundle_hash"),
                                        "content_hash": evidence.get("content_hash"), "generation_id": evidence["generation_id"]}
    finally:
        read_context.clear()
    refresh_routing_counts(db, job, candidates)
    rejected = sum(row.status is CandidateStatus.rejected for row in candidates)
    pending = len(candidates) - len(accepted) - rejected
    summary = {**review, "published_count": len(accepted), "rejected_count": rejected,
               "partial": bool(rejected or pending), "repair_pending_count": pending}
    _store_question_review(job, summary)
    db.flush()
    return summary


def _rejected_ancestor_relation(db, candidate, relation, job_id):
    if relation.linked_by_job_id != job_id:
        return False
    parent_id = (candidate.split_evidence or {}).get("regenerated_from_id")
    seen = set()
    while parent_id and parent_id not in seen:
        seen.add(parent_id)
        parent = db.get(QuestionCandidate, uuid.UUID(str(parent_id)))
        if (parent is None or parent.import_job_id != job_id or parent.status is not CandidateStatus.rejected
                or (parent.split_evidence or {}).get("history_source_order") != candidate.source_order):
            return False
        if parent.id == relation.candidate_id:
            return True
        parent_id = (parent.split_evidence or {}).get("regenerated_from_id")
    return False


def build_source_comparison(candidate, job_id: uuid.UUID, bundle: dict) -> dict:
    """构建来源对照：片段、字段引用与配图信息。"""
    evidence = candidate.split_evidence if isinstance(candidate.split_evidence, dict) else {}
    from app.services.imports.block_field_assembly import assembled_source_states
    source_states = assembled_source_states(bundle, evidence.get("assembly"), evidence.get("source_refs"))
    parts = []
    for part in bundle.get("parts") or []:
        if not isinstance(part, dict):
            continue
        page_no = part.get("page_no")
        part_id = part.get("part_id")
        item = {
            "part_id": part_id,
            "role": part.get("role"),
            "page_no": page_no,
            "rect": part.get("rect"),
            "image_sha256": part.get("image_sha256"),
            "image_path": f"/api/v1/question-candidates/{candidate.id}/source-materials/parts/{part_id}",
        }
        if isinstance(page_no, int) and not isinstance(page_no, bool):
            item["page_preview_path"] = f"/api/v1/imports/{job_id}/pages/{page_no}/preview"
        parts.append(item)
    figures = []
    for figure in bundle.get("figure_assets") or []:
        if not isinstance(figure, dict):
            continue
        path = figure.get("path") if is_controlled_api_path(figure.get("path")) else None
        if bundle.get("source_type") == "zjw_question" or bundle.get("origin"):
            path = f"/api/v1/question-candidates/{candidate.id}/source-materials/figures/{figure['figure_id']}"
        figures.append(
            {
                "figure_id": figure.get("figure_id"),
                "source_part_id": figure.get("source_part_id"),
                "artifact_id": figure.get("artifact_id"),
                "sha256": figure.get("sha256"),
                "path": path,
            }
        )
    zjw = bundle.get("source_type") == "zjw_question"
    manual = bundle.get("source_type") == "pdf_manual"
    return {
        "candidate_id": candidate.id,
        "job_id": job_id,
        "version": candidate.version,
        "source_type": "pdf_manual" if manual else "zjw_question" if zjw else "pdf_region",
        "manual_content_required": manual_content_missing(candidate) if manual else False,
        "question_key": evidence.get("question_key"),
        "bundle_hash": evidence.get("bundle_hash"),
        "content_hash": evidence.get("content_hash"),
        "input_fingerprint": evidence.get("input_fingerprint"),
        "region_revision": None if zjw else evidence.get("region_revision"),
        "bound_region_revision": None if zjw else evidence.get("bound_region_revision"),
        "crop_pdf_path": None if zjw else f"/api/v1/question-candidates/{candidate.id}/source-materials/pdf",
        "crop_pdf_sha256": bundle.get("crop_pdf_sha256"),
        "parts": parts,
        "field_refs": evidence.get("source_refs") if isinstance(evidence.get("source_refs"), dict) else {},
        "figure_assets": figures,
        "answer_state": source_states["answer"],
        "solution_state": source_states["solution"],
    }


def read_source_material(db: Session, job: ImportJob, candidate, *, kind: str, part_id: str | None = None, context=None) -> tuple[bytes, str]:
    """读取候选来源材料（片段图片或原 PDF），校验归属与摘要。"""
    # 只有显式材料 GET context 才复用请求证据；旧内部/写调用保持无缓存强校验。
    evidence = candidate.split_evidence or {}
    bundle = load_current_bundle(db, job, candidate, expected_hash=evidence.get("bundle_hash"), context=context)
    if bundle.get("source_type") != "pdf_manual" and "recognition_review" in (job.stage_inputs or {}):
        from app.services.imports.question_source_bundle_io import prefetch_artifacts
        refs = [part.get('asset', {}).get('artifact_id') for part in bundle['parts']]
        refs.extend(figure.get('artifact_id') for figure in bundle.get('figure_assets', []))
        prefetch_artifacts(db, refs, context=context)
        from app.services.imports.recognition_execution import read_asset
        from app.services.imports.recognition_eval import _question_pdf
        if kind == "pdf":
            return _question_pdf([read_asset(db, job, part['asset'], context=context) for part in bundle['parts']]), "application/pdf"
        rows = bundle.get('figure_assets', []) if kind == 'figure' else bundle['parts']
        for part in rows:
            if part.get('figure_id' if kind == 'figure' else 'part_id') == part_id:
                ref = {'artifact_id': part['artifact_id'], 'sha256': part['sha256']} if kind == 'figure' else part['asset']
                return read_asset(db, job, ref, context=context), 'image/png'
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Recognition source part not found")
    if bundle.get("source_type") == "zjw_question":
        if kind not in {"part", "figure"}:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "This source has no PDF")
        if not _PART_ID_RE.fullmatch(part_id or ""):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "Source part is invalid")
        from app.services.imports.stages.prepare_pdf import ImportStageError
        from app.services.zjw.question_llm import read_zjw_part_bytes

        try:
            return read_zjw_part_bytes(db, job, bundle, part_id, figure=kind == "figure"), "image/png"
        except (ImportStageError, BusinessError, KeyError, TypeError, ValueError, OSError):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Source evidence verification failed") from None
    if kind == "figure":
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Candidate source figure not found")
    pdf, images = _read_materials(db, job, bundle, context=context)
    if kind == "pdf":
        _verify_bytes(pdf, bundle.get("crop_pdf_sha256"))
        return pdf, "application/pdf"
    if not _PART_ID_RE.fullmatch(part_id or ""):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Source part is invalid")
    parts = [part for part in bundle.get("parts") or [] if isinstance(part, dict)]
    for index, part in enumerate(parts):
        if part.get("part_id") == part_id:
            if index >= len(images):
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "Source evidence verification failed")
            _verify_bytes(images[index], part.get("image_sha256"))
            return images[index], "image/png"
    raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Candidate source evidence not found")


def supplement_candidate_figure(
    db: Session,
    candidate,
    *,
    source_part_id: str,
    rect: list[float],
    reason: str,
    bundle_hash: str,
    identity=None,
) -> dict:
    """为已确认候选补充来源配图，校验权限、材料包与坐标范围。"""
    if not is_mineru_region_candidate(candidate):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Only a confirmed visual candidate can add a figure")
    if not _PART_ID_RE.fullmatch(source_part_id):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Source part is invalid")
    evidence = dict(candidate.split_evidence or {})
    if evidence.get("bundle_hash") != bundle_hash:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question candidate source bundle conflict")
    job = db.get(ImportJob, candidate.import_job_id, with_for_update=True, populate_existing=True)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    if identity is not None:
        assert_mineru_actor(db, job, identity)
    if getattr(job, "cancel_requested", False) or getattr(job, "status", None) == ImportJobStatus.cancelled:
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Import job is no longer reviewable")
    assert_registered_content_editable(db, candidate)
    bundle = load_current_bundle(db, job, candidate, expected_hash=bundle_hash)
    if bundle.get("source_type") == "zjw_question":
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "逐题来源没有 PDF 坐标，请使用已有来源配图")
    parts = [part for part in bundle.get("parts") or [] if isinstance(part, dict)]
    selected = next((part for part in parts if part.get("part_id") == source_part_id), None)
    if selected is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Source part is not in the confirmed bundle")
    if not rect_within(selected.get("rect"), rect):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "裁剪范围超出已确认片段，需要重开裁剪",
            details={"reopen_crop": True},
        )
    _pdf, images = _read_materials(db, job, bundle)
    index = parts.index(selected)
    png = images[index]
    _verify_bytes(png, selected.get("image_sha256"))
    try:
        cropped = crop_confirmed_part_png(png, selected["rect"], rect)
    except ValueError as exc:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "裁剪范围超出已确认片段，需要重开裁剪",
            details={"reopen_crop": True},
        ) from exc
    digest = hashlib.sha256(cropped).hexdigest()
    question_key = evidence.get("question_key")
    version = _figure_artifact_version(
        digest,
        bundle_hash=bundle_hash,
        question_key=question_key,
        source_part_id=source_part_id,
    )
    # 历史产物只按像素摘要命名；同任务别的题可能已占用该版本，复用前必须核对产物身份。
    existing = _reusable_figure_artifact(
        db,
        job.id,
        (f"question-figure-{digest[:20]}", version),
        bundle_hash=bundle_hash,
        question_key=question_key,
        source_part_id=source_part_id,
    )
    if existing is None:
        stored = store_binary_asset(
            cropped,
            suffix=".png",
            filename=f"{source_part_id}.png",
            mime_type="image/png",
            max_bytes=MAX_IMAGE_BYTES,
        )
        file_rec = File(
            storage_key=stored.storage_key,
            original_filename=stored.original_filename,
            mime_type="image/png",
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            file_type="question_figure",
        )
        db.add(file_rec)
        db.flush()
        existing = get_or_create_artifact(
            db,
            job.id,
            "question_figure",
            version,
            file_id=file_rec.id,
            stage=ImportJobStage.extracting_questions,
            checksum=digest,
            artifact_metadata={
                "question_key": question_key,
                "candidate_id": str(candidate.id),
                "source_part_id": source_part_id,
                "bundle_hash": bundle_hash,
                "candidate_version": candidate.version,
                "rect": rect,
                "reason": reason,
                "source_sha256": selected.get("image_sha256"),
                "derived_from": "confirmed_part_png",
            },
        )
    path = f"/api/v1/question-candidates/{candidate.id}/figures/{existing.id}"
    figures = [dict(item) for item in candidate.figures or [] if isinstance(item, dict)]
    if not any(item.get("artifact_id") == str(existing.id) for item in figures):
        role = source_figure_role(source_part_id, evidence.get("part_refs"), evidence.get("source_refs"))
        figure = {"artifact_id": str(existing.id), "path": path}
        if role:
            figure["role"] = role
        figures.append(figure)
        candidate.figures = figures
        refs = [dict(item) for item in evidence.get("figure_refs") or [] if isinstance(item, dict)]
        for ref in refs:
            if ref.get("source_part_id") == source_part_id and not ref.get("artifact_id"):
                ref["artifact_id"] = str(existing.id)
                ref["path"] = path
        evidence["figure_refs"] = refs
        if _figures_cover_refs(candidate, evidence):
            evidence["problems"] = [item for item in evidence.get("problems") or [] if item != "figure_asset_missing"]
        candidate.split_evidence = evidence
        # The vector text is unchanged by adding a confirmed figure crop.
        revoke_content_approval(candidate, embedding_content_changed=False)
    db.flush()
    return {
        "artifact_id": existing.id,
        "path": path,
        "sha256": digest,
        "content_hash": (candidate.split_evidence or {}).get("content_hash"),
        "bundle_hash": bundle_hash,
        "version": candidate.version,
    }


def rect_within(outer: object, inner: object) -> bool:
    """判断内矩形是否完全落在外矩形内。"""
    parsed_outer = _rect(outer)
    parsed_inner = _rect(inner)
    if parsed_outer is None or parsed_inner is None:
        return False
    return (
        parsed_inner[0] >= parsed_outer[0]
        and parsed_inner[1] >= parsed_outer[1]
        and parsed_inner[2] <= parsed_outer[2]
        and parsed_inner[3] <= parsed_outer[3]
    )


def crop_confirmed_part_png(png: bytes, part_rect: list[float], requested: list[float]) -> bytes:
    """在已确认片段图片内裁剪指定矩形，越界或超限时抛错。"""
    return next(crop_confirmed_part_pngs(png, part_rect, (requested,)))


def crop_confirmed_part_pngs(
    png: bytes, part_rect: list[float], requested_rects: Iterable[list[float]],
) -> Iterator[bytes]:
    """只解码一次确认片段，按请求顺序生成各图框的像素。"""
    if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) > MAX_IMAGE_BYTES:
        raise ValueError("confirmed part image is invalid")
    try:
        pixmap = pymupdf.Pixmap(png)
    except (pymupdf.mupdf.FzErrorBase, RuntimeError, ValueError) as exc:
        raise ValueError("confirmed part image is invalid") from exc
    for requested in requested_rects:
        if not rect_within(part_rect, requested):
            raise ValueError("crop exceeds confirmed part")
        box = pymupdf.IRect(*_pixel_box(part_rect, requested, pixmap.width, pixmap.height))
        try:
            cropped = pymupdf.Pixmap(pixmap.colorspace, box, bool(pixmap.alpha))
            cropped.copy(pixmap, box)
            rendered = cropped.tobytes("png")
        except (pymupdf.mupdf.FzErrorBase, RuntimeError, ValueError) as exc:
            raise ValueError("confirmed part image is invalid") from exc
        if len(rendered) > MAX_IMAGE_BYTES:
            raise ValueError("cropped figure exceeds 8MiB")
        yield rendered


def absent_source(state: object) -> bool:
    """判断答案或解答状态是否属于「无来源」集合。"""
    return state in _ABSENT_SOURCE


def _figures_cover_refs(candidate, evidence: dict | None = None) -> bool:
    from app.services.questions.solution_figures import solution_crop_refs_match

    payload = evidence if evidence is not None else (getattr(candidate, "split_evidence", None) or {})
    refs = payload.get("figure_refs") if isinstance(payload.get("figure_refs"), list) else []
    figures = getattr(candidate, "figures", None) or []
    owned = {str(item.get("artifact_id")) for item in figures if isinstance(item, dict) and item.get("artifact_id")}
    if not refs:
        return "figure_asset_missing" not in (payload.get("problems") or [])
    for ref in refs:
        if not isinstance(ref, dict) or not ref.get("artifact_id") or str(ref.get("artifact_id")) not in owned:
            return False
    return solution_crop_refs_match(payload, figures)

def _figure_artifact_version(
    digest: str,
    *,
    bundle_hash: str,
    question_key: object,
    source_part_id: str,
) -> str:
    """把题目身份并入版本，让同任务里不同题的相同像素各写各的产物。"""

    owner = hashlib.sha256(
        f"{question_key}|{source_part_id}|{bundle_hash}".encode("utf-8")
    ).hexdigest()[:12]
    return f"question-figure-{digest[:20]}-{owner}"


def _reusable_figure_artifact(
    db: Session,
    job_id: uuid.UUID,
    versions: tuple[str, ...],
    *,
    bundle_hash: str,
    question_key: object,
    source_part_id: str,
) -> ProcessingArtifact | None:
    """只复用属于本任务、且身份就是当前题当前片段的补图产物。"""

    for version in versions:
        artifact = db.scalar(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == job_id,
                ProcessingArtifact.artifact_type == "question_figure",
                ProcessingArtifact.artifact_version == version,
            )
        )
        if artifact is None or getattr(artifact, "import_job_id", None) != job_id:
            continue
        metadata = artifact.artifact_metadata if isinstance(getattr(artifact, "artifact_metadata", None), dict) else {}
        if (
            metadata.get("derived_from") == "confirmed_part_png"
            and metadata.get("bundle_hash") == bundle_hash
            and metadata.get("question_key") == question_key
            and metadata.get("source_part_id") == source_part_id
        ):
            return artifact
    return None


def _sync_question_review_state(job, review: dict) -> None:
    """把定稿结果同步到任务阶段状态，供导入中心的列表和详情展示。"""
    review_status = review.get("status")
    if review_status not in {"finalized", "rejected"}:
        return

    # 列表和详情只读 stage_states；不写这一份就会一直显示「待第二次审核」和「去审核」。
    states = dict(getattr(job, "stage_states", None) or {})
    state = dict(states.get("question_review") or {})
    state["status"] = "succeeded"
    if review_status == "finalized":
        published_count = review.get("published_count", 0)
        rejected_count = review.get("rejected_count", 0)
        partial = bool(review.get("partial"))
        summary = f"审核定稿：{published_count} 题入库"
        automatic_count = review.get("automatic_count", 0)
        if automatic_count:
            from app.services.imports.ai_review_config import ai_review_enabled

            reviewer = "AI " if ai_review_enabled(getattr(job, "stage_inputs", None)) else "系统规则"
            summary += f"（{reviewer}通过 {automatic_count} 题）"
        state["automatic_count"] = automatic_count
        if partial:
            summary += f"（含 {rejected_count} 题被拒绝）"
        state["summary"] = summary
        state["published_count"] = published_count
        state["rejected_count"] = rejected_count
        state["partial"] = partial
    else:
        rejected_count = review.get("rejected_count", 0)
        state["summary"] = f"审核定稿：{rejected_count} 题全部被拒绝，未入库"
    now = datetime.now(timezone.utc)
    state["finished_at"] = now.isoformat()
    states["question_review"] = state
    job.stage_states = states
    if review_status == "finalized":
        job.finished_at = now
    from app.services.imports.crop_recovery import is_recovery
    if is_recovery(job):
        job.stage_outputs = {**(job.stage_outputs or {}), "workflow": {"phase": "finalized", "manual_content_required": False}}
        job.status = ImportJobStatus.succeeded
        job.finished_at = now
        job.progress = 1


def _store_question_review(job: ImportJob, review: dict) -> None:
    from app.services.imports.ai_review_config import REVIEW_POLICY as AI_REVIEW_POLICY, ai_review_enabled

    if ai_review_enabled(getattr(job, "stage_inputs", None)):
        review = {**review, "policy": AI_REVIEW_POLICY}
    if review.get("status") in {"finalized", "rejected"} and review_only_originally_succeeded(job):
        # 人工终审先于飞行中的重审：在同一 job 锁内结束恢复，令迟到响应失效。
        from app.services.imports.ai_review_recovery import stop_review_only_for_finalization
        stop_review_only_for_finalization(job)
    outputs = dict(job.stage_outputs or {})
    outputs["question_review"] = review
    job.stage_outputs = outputs
    _sync_question_review_state(job, review)


def _read_materials(db: Session, job: ImportJob, bundle: dict, *, context=None):
    if bundle.get("source_type") == "pdf_manual":
        from app.services.imports.manual_source_bundle import read_materials
        return read_materials(db, job, bundle, context=context)
    if "recognition_review" in (job.stage_inputs or {}):
        from app.services.imports.recognition_execution import read_asset
        from app.services.imports.recognition_eval import _question_pdf
        images = [read_asset(db, job, part['asset']) for part in bundle['parts']]
        return _question_pdf(images), images
    from app.services.imports import question_source_bundle
    from app.services.imports.stages.prepare_pdf import ImportStageError
    try:
        pdf, images = question_source_bundle.read_bundle_materials(db, job, bundle, **({"context": context} if context is not None else {}))
    except BusinessError:
        raise
    except (ImportStageError, KeyError, TypeError, ValueError, OSError) as exc:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Source evidence verification failed") from exc
    if not isinstance(pdf, (bytes, bytearray)) or not isinstance(images, list):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Source evidence verification failed")
    return bytes(pdf), [bytes(item) if isinstance(item, (bytes, bytearray)) else b"" for item in images]


def _verify_bytes(content: bytes, expected_sha: object) -> None:
    if (
        len(content) > MAX_IMAGE_BYTES
        or not isinstance(expected_sha, str)
        or hashlib.sha256(content).hexdigest() != expected_sha
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Source evidence verification failed")


def is_controlled_api_path(path: object) -> bool:
    if not isinstance(path, str) or len(path) > 512:
        return False
    if "\\" in path or ".." in path or "://" in path or path.startswith("//"):
        return False
    return path.startswith("/api/v1/")


def _rect(value: object) -> tuple[float, float, float, float] | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    try:
        numbers = tuple(float(item) for item in value)
    except (TypeError, ValueError):
        return None
    if any(isinstance(item, bool) or not math.isfinite(number) or not 0 <= number <= 1000 for item, number in zip(value, numbers)):
        return None
    if numbers[0] >= numbers[2] or numbers[1] >= numbers[3]:
        return None
    return numbers  # type: ignore[return-value]


def _pixel_box(part_rect: list[float], requested: list[float], width: int, height: int) -> tuple[int, int, int, int]:
    outer = _rect(part_rect)
    inner = _rect(requested)
    if outer is None or inner is None or width < 1 or height < 1:
        raise ValueError("crop exceeds confirmed part")
    scale_x = width / (outer[2] - outer[0])
    scale_y = height / (outer[3] - outer[1])
    x0 = math.floor((inner[0] - outer[0]) * scale_x)
    y0 = math.floor((inner[1] - outer[1]) * scale_y)
    x1 = math.ceil((inner[2] - outer[0]) * scale_x)
    y1 = math.ceil((inner[3] - outer[1]) * scale_y)
    x0 = max(0, min(width - 1, x0))
    y0 = max(0, min(height - 1, y0))
    x1 = max(x0 + 1, min(width, x1))
    y1 = max(y0 + 1, min(height, y1))
    return x0, y0, x1, y1


def _tombstone_order(used: set[int]) -> int:
    order = max([SUPERSEDED_SOURCE_ORDER_BASE, *used]) + 1
    while order in used:
        order += 1
    used.add(order)
    return order
