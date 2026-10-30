"""逐题系统批准：历史规则与独立 AI 审核使用各自冻结的凭证。"""

from datetime import datetime, timezone
import hashlib
import json

from app.models import AuditEvent, CandidateStatus, ImportJobStatus
from app.services.imports.ai_review_config import REVIEW_POLICY as AI_REVIEW_POLICY, ai_review_enabled
from app.services.imports.review_mode import RULES_POLICY, automatic_review_enabled
from app.services.questions.source_review import approval_blockers, content_hash_of, load_current_bundle, review_only_originally_succeeded
from app.utils.errors import BusinessError, ErrorCode


def requires_human_review(candidate) -> bool:
    """修复来源由服务端写入且编辑接口不可改；历史修复也不依赖新增标记。"""
    evidence = candidate.split_evidence or {}
    return bool(
        evidence.get("requires_human_review")
        or evidence.get("generation_id")
        or evidence.get("regenerated_from_id")
    )


def automatic_candidate_problem(candidate, duplicate, quality, *, job=None) -> str | None:
    """AI 策略只跳过置信度/抽查，不跳过重生成、去重及来源结构硬门禁。"""
    ai_review = ai_review_enabled(getattr(job, "stage_inputs", None))
    if requires_human_review(candidate):
        return "regeneration_requires_human_review"
    if duplicate.kind != "new":
        return "duplicate_requires_review"
    evidence = candidate.split_evidence or {}
    if approval_blockers(candidate) or candidate.hard_gate_failed or evidence.get("problems"):
        return "recognition_requires_review"
    if ai_review:
        from app.services.imports.ai_review import ai_review_problem, current_ai_review_passed

        if not current_ai_review_passed(candidate, job):
            return ai_review_problem(candidate, job) or "ai_review_required"
    elif quality is None or quality.kind != "active":
        return "quality_requires_review"
    if evidence.get("content_hash") != content_hash_of(candidate):
        return "content_changed"
    return None


def _snapshot_hash(value: object) -> str | None:
    if not isinstance(value, dict):
        return None
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def system_approval_payload(candidate, *, policy_version: int, job=None) -> dict:
    """AI 凭证绑定审核/冻结策略及批准前后版本；未传 job 保留 rules-v1 接口。"""
    evidence = candidate.split_evidence or {}
    approval = {
        "actor_role": "system",
        "policy": RULES_POLICY,
        "review_policy_version": policy_version,
        "decision": "approve",
        "bundle_hash": evidence.get("bundle_hash"),
        "content_hash": content_hash_of(candidate),
        "candidate_version": int(candidate.version),
    }
    if ai_review_enabled(getattr(job, "stage_inputs", None)):
        approval.update({
            "policy": AI_REVIEW_POLICY,
            "candidate_id": str(candidate.id),
            "import_job_id": str(job.id),
            "paper_id": str(job.paper_id),
            "result_version": int(candidate.version) + 1,
            "duplicate_kind": "new",
            "ai_review_hash": _snapshot_hash(evidence.get("ai_review")),
            "review_binding_hash": _snapshot_hash(job.stage_inputs.get("ai_review")),
            "review_policy_hash": _snapshot_hash(job.stage_inputs.get("review_policy_snapshot")),
        })
    return approval


def _valid_ai_system_approval(candidate, job, approval: dict, *, stage: str = "input") -> bool:
    """同一凭证在发布前校验输入版本，批准后校验结果版本，落库/终审时再校验题目绑定。

    stage: input=发布前（processing/review_required）；recorded=已批准但整卷未定稿；
    published=已建正式题。延迟发布后批准与建题分两步，不能再用单一 published 布尔。
    """
    from app.services.imports.ai_review import current_ai_review_passed

    if not ai_review_enabled(getattr(job, "stage_inputs", None)) or requires_human_review(candidate):
        return False
    evidence = candidate.split_evidence or {}
    if (
        getattr(job, "cancel_requested", False)
        or (getattr(job, "status", None) not in {ImportJobStatus.running, ImportJobStatus.succeeded}
            and not review_only_originally_succeeded(job))
        or getattr(candidate, "reviewed_by", None) is not None
        or evidence.get("human_approval")
        or evidence.get("human_content_edited")
        or getattr(candidate, "duplicate_of_question_id", None) is not None
        or approval_blockers(candidate)
        or candidate.hard_gate_failed
        or evidence.get("problems")
        or not current_ai_review_passed(candidate, job)
    ):
        return False
    policy = job.stage_inputs.get("review_policy_snapshot")
    if not isinstance(policy, dict):
        return False
    input_version = approval.get("candidate_version")
    result_version = approval.get("result_version")
    if (
        type(input_version) is not int or input_version < 1
        or type(result_version) is not int or result_version != input_version + 1
        or candidate.version != (input_version if stage == "input" else result_version)
    ):
        return False
    if stage == "published":
        if (
            candidate.status is not CandidateStatus.approved
            or not evidence.get("published_question_id")
            or approval.get("published_question_id") != evidence.get("published_question_id")
        ):
            return False
    elif stage == "recorded":
        if candidate.status is not CandidateStatus.approved or evidence.get("published_question_id"):
            return False
    elif candidate.status not in {CandidateStatus.processing, CandidateStatus.review_required}:
        return False
    return (
        approval.get("actor_role") == "system"
        and approval.get("policy") == AI_REVIEW_POLICY
        and approval.get("decision") == "approve"
        and approval.get("duplicate_kind") == "new"
        and approval.get("candidate_id") == str(candidate.id)
        and approval.get("import_job_id") == str(job.id) == str(candidate.import_job_id)
        and approval.get("paper_id") == str(job.paper_id)
        and approval.get("review_policy_version") == policy.get("version")
        and bool(evidence.get("bundle_hash"))
        and approval.get("bundle_hash") == evidence.get("bundle_hash")
        and approval.get("content_hash") == evidence.get("content_hash") == content_hash_of(candidate)
        and bool(approval.get("ai_review_hash"))
        and approval.get("ai_review_hash") == _snapshot_hash(evidence.get("ai_review"))
        and bool(approval.get("review_binding_hash"))
        and approval.get("review_binding_hash") == _snapshot_hash(job.stage_inputs.get("ai_review"))
        and bool(approval.get("review_policy_hash"))
        and approval.get("review_policy_hash") == _snapshot_hash(policy)
    )


def recorded_ai_system_decision(candidate, job) -> bool:
    """判断已批准候选是否仍持有有效的 AI 系统凭证；整卷定稿前不要求正式题。"""
    if requires_human_review(candidate):
        return False
    if not automatic_review_enabled(job) or candidate.status is not CandidateStatus.approved:
        return False
    approval = (candidate.split_evidence or {}).get("system_approval")
    if not isinstance(approval, dict):
        return False
    if not ai_review_enabled(getattr(job, "stage_inputs", None)):
        evidence = candidate.split_evidence or {}
        return (
            approval.get("actor_role") == "system"
            and approval.get("policy") == RULES_POLICY
            and approval.get("decision") == "approve"
            and bool(evidence.get("bundle_hash"))
            and approval.get("bundle_hash") == evidence.get("bundle_hash")
            and approval.get("content_hash") == evidence.get("content_hash") == content_hash_of(candidate)
        )
    return _valid_ai_system_approval(candidate, job, approval, stage="recorded")


def valid_system_decision(candidate, job) -> bool:
    """内容变化即失效；旧/人工任务即便携带同名 JSON 也不能冒充系统结论。

    已批准但整卷未定稿的候选同样返回 True，避免分流与终审把它当作待人工审核。
    """
    if requires_human_review(candidate):
        return False
    if not automatic_review_enabled(job) or candidate.status is not CandidateStatus.approved:
        return False
    evidence = candidate.split_evidence or {}
    approval = evidence.get("system_approval")
    if not isinstance(approval, dict):
        return False
    if not evidence.get("published_question_id"):
        return recorded_ai_system_decision(candidate, job)
    if ai_review_enabled(getattr(job, "stage_inputs", None)):
        return _valid_ai_system_approval(candidate, job, approval, stage="published")
    return (
        approval.get("actor_role") == "system"
        and approval.get("policy") == RULES_POLICY
        and approval.get("decision") == "approve"
        and bool(evidence.get("bundle_hash"))
        and approval.get("bundle_hash") == evidence.get("bundle_hash")
        and approval.get("content_hash") == evidence.get("content_hash") == content_hash_of(candidate)
    )


def approve_automatically(db, job, candidate, *, embedding_version: str, policy_version: int, duplicate=None) -> None:
    """只记录系统批准结论；正式题在整卷定稿时统一创建，不提前入库。"""
    if not automatic_review_enabled(job):
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "当前任务未开启自动审核")
    if requires_human_review(candidate):
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "重生成候选必须人工复审")
    ai_review = ai_review_enabled(job.stage_inputs)
    # embedding_version 保留在签名里供调用方复用；建题时会重新读取候选当前向量。
    del embedding_version
    if valid_system_decision(candidate, job):
        return
    if ai_review:
        if duplicate is None or automatic_candidate_problem(candidate, duplicate, None, job=job):
            raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "当前候选未满足 AI 自动批准门禁")
    # 先保存调用方已有变化，再冻结本次输入版本；候选批准状态/凭证只在最后一起 flush。
    db.flush()
    approval = system_approval_payload(candidate, policy_version=policy_version, job=job)
    if not ai_review:
        from app.services.imports.question_source_bundle import read_bundle_materials

        bundle = load_current_bundle(db, job, candidate, expected_hash=approval["bundle_hash"])
        read_bundle_materials(db, job, bundle)
    evidence = dict(candidate.split_evidence or {})
    evidence["system_approval"] = approval
    candidate.split_evidence = evidence
    candidate.status = CandidateStatus.approved
    candidate.reviewed_by = None
    candidate.reviewed_at = datetime.now(timezone.utc)
    db.add(AuditEvent(
        entity_type="question_candidate", entity_id=candidate.id,
        action="review.auto_approved", actor_role="system", rule_version=approval["policy"],
        import_job_id=job.id, paper_id=job.paper_id, candidate_id=candidate.id,
        review_policy_version=policy_version, evidence=approval,
    ))
    db.flush()
    if ai_review and not recorded_ai_system_decision(candidate, job):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "AI 自动批准后的候选版本或凭证已失效")
