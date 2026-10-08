"""区域流水线的规则自动批准，与人工批准使用分离的凭证和审计。"""

from datetime import datetime, timezone

from app.models import AuditEvent, CandidateStatus, Question
from app.services.imports.review_mode import RULES_POLICY, automatic_review_enabled
from app.services.questions.source_review import approval_blockers, content_hash_of, load_current_bundle
from app.utils.errors import BusinessError, ErrorCode


def requires_human_review(candidate) -> bool:
    """修复来源由服务端写入且编辑接口不可改；历史修复也不依赖新增标记。"""
    evidence = candidate.split_evidence or {}
    return bool(
        evidence.get("requires_human_review")
        or evidence.get("generation_id")
        or evidence.get("regenerated_from_id")
    )


def automatic_candidate_problem(candidate, duplicate, quality) -> str | None:
    """任务显式选自动后，复用质量下限；相似/重复建议不自动变成发布决定。"""
    if requires_human_review(candidate):
        return "regeneration_requires_human_review"
    if duplicate.kind != "new":
        return "duplicate_requires_review"
    evidence = candidate.split_evidence or {}
    if approval_blockers(candidate) or candidate.hard_gate_failed or evidence.get("problems"):
        return "recognition_requires_review"
    if quality is None or quality.kind not in {"active", "provisional"}:
        return "quality_requires_review"
    if evidence.get("content_hash") != content_hash_of(candidate):
        return "content_changed"
    return None


def system_approval_payload(candidate, *, policy_version: int) -> dict:
    """构造规则自动批准的决策载荷：策略版本、材料摘要与候选版本。"""
    evidence = candidate.split_evidence or {}
    return {
        "actor_role": "system",
        "policy": RULES_POLICY,
        "review_policy_version": policy_version,
        "decision": "approve",
        "bundle_hash": evidence.get("bundle_hash"),
        "content_hash": content_hash_of(candidate),
        "candidate_version": int(candidate.version),
    }


def valid_system_decision(candidate, job) -> bool:
    """内容变化即失效；旧/人工任务即便携带同名JSON也不能冒充系统结论。"""
    if requires_human_review(candidate):
        return False
    if not automatic_review_enabled(job) or candidate.status is not CandidateStatus.approved:
        return False
    evidence = candidate.split_evidence or {}
    approval = evidence.get("system_approval")
    if not isinstance(approval, dict):
        return False
    return (
        approval.get("actor_role") == "system"
        and approval.get("policy") == RULES_POLICY
        and approval.get("decision") == "approve"
        and bool(evidence.get("published_question_id"))
        and bool(evidence.get("bundle_hash"))
        and approval.get("bundle_hash") == evidence.get("bundle_hash")
        and approval.get("content_hash") == evidence.get("content_hash") == content_hash_of(candidate)
    )


def approve_automatically(db, job, candidate, *, embedding_version: str, policy_version: int) -> None:
    """在调用方保存点内发布；不提交，不将导入者填写为人工审核人。"""
    from app.services.imports.question_source_bundle import read_bundle_materials
    from app.services.questions.publishing import publish_candidate

    if not automatic_review_enabled(job):
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "当前任务未开启规则自动审核")
    if requires_human_review(candidate):
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "重生成候选必须人工复审")
    approval = system_approval_payload(candidate, policy_version=policy_version)
    bundle = load_current_bundle(db, job, candidate, expected_hash=approval["bundle_hash"])
    read_bundle_materials(db, job, bundle)
    result = publish_candidate(
        db, candidate=candidate, paper_id=job.paper_id, job_id=job.id,
        kind="active", embedding_version=embedding_version,
        review_policy_version=policy_version, link_relation=False, system_approval=approval,
    )
    evidence = dict(candidate.split_evidence or {})
    evidence["system_approval"] = approval
    evidence["published_question_id"] = str(result.question_id)
    candidate.split_evidence = evidence
    candidate.reviewed_by = None
    candidate.reviewed_at = datetime.now(timezone.utc)
    question = db.get(Question, result.question_id)
    question.reviewed_at = candidate.reviewed_at
    db.add(AuditEvent(
        entity_type="question_candidate", entity_id=candidate.id,
        action="review.auto_approved", actor_role="system", rule_version=RULES_POLICY,
        import_job_id=job.id, paper_id=job.paper_id, candidate_id=candidate.id,
        question_id=result.question_id, review_policy_version=policy_version, evidence=approval,
    ))
    db.flush()
