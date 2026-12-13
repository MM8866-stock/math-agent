"""本机历史 PDF 逐图复核：只能加排重关系或撤销本次关系，不授予内容批准。"""
from __future__ import annotations

from copy import deepcopy
from datetime import timezone
from typing import Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from app.models import AuditEvent, CandidateStatus, ImportJob, ImportJobStatus, Paper
from app.services.imports.mineru_snapshot import canonical_hash
from app.services.imports.query_contracts import active_import_job_clause
from app.services.imports.recognition import PIPELINE_MINERU_REGION
from app.services.questions.figure_duplicates import (
    source_figures, validate_candidate_relations, verified_figure_identities,
)
from app.services.questions.review import (
    assert_version, candidate_for_mutation, linked_question, update_candidate,
)
from app.services.questions.source_review import (
    assert_mineru_actor, assert_review_tokens, content_hash_of, load_current_bundle,
)
from app.utils.errors import BusinessError, ErrorCode


class ReviewedPair(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    figure_id: str = Field(min_length=1, max_length=128)
    kept_figure_id: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=1000)
    visual_evidence: str = Field(min_length=1, max_length=1000)


class ReprintRepair(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: UUID
    paper_id: UUID
    candidate_id: UUID
    version: int = Field(strict=True, ge=1)
    status: Literal["review_required", "approved"]
    bundle_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    review_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    pairs: list[ReviewedPair] = Field(default_factory=list, max_length=128)
    restore_event_id: UUID | None = None
    confirmed: bool = Field(strict=True)

    @model_validator(mode="after")
    def require_confirmation(self):
        if not self.confirmed or bool(self.pairs) == bool(self.restore_event_id):
            raise ValueError("请逐对确认排重证据，或单独指定要恢复的修复记录")
        return self


_APPLY = "review.reprints_applied"
_RESTORE = "review.reprints_restored"


def _conflict():
    return BusinessError(ErrorCode.VERSION_CONFLICT, "配图来源、内容、审核状态或正式题关联有变化，请重新核对")


def repair_blocked(candidate):
    """即使整卷已成功，单题仍可能在排队或调用模型；未知状态默认不动。"""
    evidence = candidate.split_evidence or {}
    regeneration = evidence.get("regeneration")
    return bool(
        candidate.status not in (CandidateStatus.review_required, CandidateStatus.approved)
        or evidence.get("published_question_id")
        or regeneration is not None and (not isinstance(regeneration, dict)
                                         or regeneration.get("status") not in ("failed", "completed"))
    )


def _reviewed_at(candidate):
    stamp = candidate.reviewed_at
    return stamp.astimezone(timezone.utc).isoformat() if stamp else None


def repair_scope(job, candidate):
    """绑定原图、正文、全部审核证据与决定，不能只比较版本或图数。"""
    evidence = candidate.split_evidence or {}
    return {
        "job_id": str(job.id), "paper_id": str(job.paper_id), "candidate_id": str(candidate.id),
        "version": candidate.version, "status": candidate.status.value,
        "bundle_hash": evidence.get("bundle_hash"), "content_hash": content_hash_of(candidate),
        "review_hash": canonical_hash([
            evidence, str(candidate.reviewed_by), _reviewed_at(candidate), candidate.hard_gate_failed,
            str(candidate.duplicate_of_question_id), candidate.duplicate_evidence,
        ]),
    }


def _snapshot(job, candidate):
    evidence = candidate.split_evidence or {}
    return {
        **repair_scope(job, candidate), "figures": deepcopy(candidate.figures),
        "reviewed_by": str(candidate.reviewed_by) if candidate.reviewed_by else None,
        "reviewed_at": _reviewed_at(candidate),
        "approval": {k: deepcopy(evidence[k]) for k in ("human_approval", "system_approval") if k in evidence},
    }


def verified_assets(db, job, candidate, *, context=None):
    """强读确认材料，拒绝来源不明、漏图或同名异源，人工补图另走原审核流程。"""
    evidence = candidate.split_evidence or {}
    inputs = job.stage_inputs or {}
    if (job.status != ImportJobStatus.succeeded or job.cancel_requested
            or candidate.import_job_id != job.id
            or any(d.get("pipeline_version") != PIPELINE_MINERU_REGION
                   or d.get("source_type") == "pdf_manual" or "recognition_review" in d
                   for d in (inputs, evidence))):
        raise _conflict()
    assert_review_tokens(candidate, evidence.get("bundle_hash"), content_hash_of(candidate))
    bundle = load_current_bundle(db, job, candidate, expected_hash=evidence["bundle_hash"], context=context)
    assets = bundle["figure_assets"]
    refs = evidence.get("figure_refs") or []
    ids = verified_figure_identities(assets)
    figures = candidate.figures or []
    if (not ids or len(ids) != len(assets) or len(ids) != len(refs) or len(ids) != len(figures)
            or ids != verified_figure_identities(refs)
            or set(ids) != {f.get("artifact_id") for f in figures}):
        raise _conflict()
    return bundle


def reviewed_figures(candidate, pairs):
    """仅给尚未标记的原图追加逐对关系，保留已有决定，拒绝链、环、错题或选项冲突。"""
    ids = verified_figure_identities(candidate.split_evidence["figure_refs"])
    result = deepcopy(candidate.figures)
    indexed = {ids[f["artifact_id"]][0]: f for f in result}
    for pair in pairs:
        source = indexed.get(pair.figure_id)
        kept = indexed.get(pair.kept_figure_id)
        if source is None or kept is None or source.get("duplicate_of"):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "逐图确认与当前题配图冲突")
        source.update(duplicate_of=kept["artifact_id"], duplicate_reason=pair.reason, duplicate_origin="manual")
    try:
        validate_candidate_relations(candidate, {"figures": result})
    except ValueError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    return result


async def _restored_figures(db, event_id, job, candidate, current):
    event = await db.get(AuditEvent, event_id)
    if (not event or event.action != _APPLY or event.candidate_id != candidate.id
            or event.import_job_id != job.id or event.paper_id != job.paper_id
            or (event.changes or {}).get("after") != current):
        raise _conflict()
    old = event.changes["before"]["figures"]
    if source_figures(old) != source_figures(candidate.figures):
        raise _conflict()
    return old


def _receipt(event, replay):
    after = event.changes["after"]
    return {
        "event_id": str(event.id), "replayed": replay, "action": event.action,
        "next_scope": {k: after[k] for k in (
            "job_id", "paper_id", "candidate_id", "version", "status", "bundle_hash", "content_hash", "review_hash",
        )},
        "excluded": sum(bool(f.get("duplicate_of")) for f in after["figures"]),
    }


async def apply_reprint_repair(db, candidate_id, body: ReprintRepair, identity):
    """调用方拥有事务。不得通过本操作变相批准、重发或改写已关联正式题。"""
    if candidate_id != body.candidate_id:
        raise _conflict()
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    job = await db.get(ImportJob, candidate.import_job_id)
    if job.id != body.job_id or job.paper_id != body.paper_id:
        raise _conflict()
    await db.run_sync(lambda sync: assert_mineru_actor(sync, job, identity))
    paper = await db.get(Paper, job.paper_id)
    active = await db.scalar(select(ImportJob.id).where(
        ImportJob.paper_id == job.paper_id,
        active_import_job_clause(),
    ).limit(1))
    if (active or paper.current_result_job_id == job.id or repair_blocked(candidate)
            or await linked_question(db, candidate.id, for_update=True) is not None):
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "当前题已发布、不可修改或仍在处理中，请核对审核状态")
    before = _snapshot(job, candidate)
    request = body.model_dump(mode="json")
    event_id = uuid5(candidate.id, "reprints:" + canonical_hash(request))
    prior = await db.get(AuditEvent, event_id)
    if prior is not None:
        if (prior.candidate_id != candidate.id or prior.action not in (_APPLY, _RESTORE)
                or (prior.changes or {}).get("after") != before):
            raise _conflict()
        await db.run_sync(lambda sync: verified_assets(sync, job, candidate))
        return _receipt(prior, True)
    assert_version(candidate, body.version)
    if any(request[k] != v for k, v in repair_scope(job, candidate).items()):
        raise _conflict()
    await db.run_sync(lambda sync: verified_assets(sync, job, candidate))
    if body.restore_event_id:
        expected = await _restored_figures(db, body.restore_event_id, job, candidate, before)
    else:
        expected = reviewed_figures(candidate, body.pairs)
    # 显式 null 只用来撤销本次新增的关系；审核服务自行判定来源，禁止伪造 AI 来源。
    patches = [{**f, "duplicate_of": f.get("duplicate_of")} for f in expected]
    for patch in patches:
        patch.pop("duplicate_origin", None)
    await update_candidate(db, candidate=candidate, values={"figures": patches}, identity=identity,
                           bundle_hash=body.bundle_hash, content_hash=body.content_hash)
    if candidate.figures != expected or candidate.status != CandidateStatus.review_required:
        raise _conflict()
    event = AuditEvent(
        id=event_id, entity_type="question_candidate", entity_id=candidate.id,
        action=_RESTORE if body.restore_event_id else _APPLY,
        actor_user_id=identity.user_id, actor_role=identity.role.value, candidate_id=candidate.id,
        import_job_id=job.id, paper_id=job.paper_id,
        changes={"before": before, "after": _snapshot(job, candidate)}, evidence=request,
    )
    db.add(event)
    await db.flush()
    return _receipt(event, False)
