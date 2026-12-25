"""题目内容的字段级来源及审核元数据公开投影。"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from copy import deepcopy
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from app.models import Question, QuestionCandidate


_CONTENT_FIELDS = {
    "answer_text": "answer", "analysis_text": "analysis", "solution_text": "solution",
    "key_point_text": "key_point", "notes_text": "notes",
    "stem_text": "stem", "options_json": "options", "formulas": "formulas", "figures": "figures",
}
_SOURCES = frozenset({"original", "ai_generated", "human"})
_AI_PROVENANCE_FIELDS = ("model_name", "provider_id", "generated_at", "review_schema")
_REVIEW_MODEL_FIELDS = (
    "binding_id", "config_version", "purpose", "model_name", "provider_id",
    "provider_version", "process_policy_version",
)
_REVIEW_CHECKS = (
    "source_completeness", "question_completeness", "figure_correspondence",
    "transcription", "options_and_formulas", "answer_presence", "solution_presence",
    "solvable", "answer_correctness", "solution_consistency",
)


def field_content_hash(value: str | None) -> str:
    """返回字段原文 UTF-8 的小写 SHA-256 hex；None 按空串，不做空白或 Unicode 归一化。"""
    return hashlib.sha256((value if value is not None else "").encode("utf-8")).hexdigest()


def _clean_content_provenance(subject: object, provenance: object) -> dict:
    if not isinstance(provenance, dict):
        return {}
    result = {}
    for field, key in _CONTENT_FIELDS.items():
        value = getattr(subject, field, None)
        entry = provenance.get(key)
        structured = field in {"options_json", "formulas", "figures"}
        if not value or not isinstance(entry, dict) or (not structured and not isinstance(value, str)):
            continue
        source = entry.get("source")
        if not isinstance(source, str) or source not in _SOURCES:
            continue
        if source == "ai_generated" and field not in {"answer_text", "solution_text"}:
            continue
        if structured:
            from app.services.imports.ai_review_contract import canonical_hash

            content_hash = canonical_hash(value)
        else:
            content_hash = field_content_hash(value)
        if entry.get("content_hash") != content_hash:
            # 不用当前内容重签旧来源，尤其不能把旧 AI 标记套到新文本上。
            continue
        cleaned = {"source": source, "content_hash": content_hash}
        if source == "ai_generated":
            for name in _AI_PROVENANCE_FIELDS:
                if isinstance(entry.get(name), str):
                    cleaned[name] = entry[name]
        result[key] = cleaned
    # 后续解析重生成是独立工作标记，不是正文来源；空解析也必须能携带。
    from app.services.imports.ai_review_transcription_v6 import (
        SOLUTION_REGENERATION_KEY, serialize_solution_regeneration_marker,
    )

    marker = serialize_solution_regeneration_marker(provenance.get(SOLUTION_REGENERATION_KEY))
    if marker is not None and marker["solution_content_hash"] == field_content_hash(getattr(subject, "solution_text", None)):
        result[SOLUTION_REGENERATION_KEY] = marker
    if "presentation" in provenance:
        from app.services.questions.pdf_presentation import current_presentation
        if layout := current_presentation(subject, provenance["presentation"]):
            result["presentation"] = layout
    return result


def candidate_content_provenance(candidate: QuestionCandidate) -> dict:
    """复制候选的有效字段来源；未知来源及过期 hash 均不推测补齐。"""
    evidence = getattr(candidate, "split_evidence", None)
    provenance = evidence.get("content_provenance") if isinstance(evidence, dict) else None
    return _clean_content_provenance(candidate, provenance)


def question_content_provenance(question: Question) -> dict:
    """复制正式题的有效字段来源，旧题 NULL 来源对外返回空对象。"""
    return _clean_content_provenance(question, getattr(question, "content_provenance", None))


def mark_human_content_provenance(
    subject: Question | QuestionCandidate,
    changed_fields: Iterable[str],
    *,
    candidate: bool = False,
) -> None:
    """在写入文本后调用，只传实际变化字段；人工清空时移除对应来源。

    仅供人工编辑事务使用，生成引擎应直接保存自己的来源，不调用此函数。
    重新赋值 JSON 对象以触发 ORM 脏检查，不原地修改已有 JSON 或另一字段来源。
    """
    changed = set(changed_fields) & _CONTENT_FIELDS.keys()
    if not changed:
        return
    if candidate:
        original_evidence = getattr(subject, "split_evidence", None)
        original_provenance = (
            original_evidence.get("content_provenance")
            if isinstance(original_evidence, dict)
            else None
        )
    else:
        original_provenance = getattr(subject, "content_provenance", None)
    provenance = deepcopy(original_provenance) if isinstance(original_provenance, dict) else {}
    if "solution_text" in changed:
        # 只清除针对旧解析的任务标记；修改其他字段不能冒充解析已修。
        provenance.pop("solution_regeneration_required", None)
    for field in changed:
        key = _CONTENT_FIELDS[field]
        value = getattr(subject, field, None)
        if value is None or value == "":
            provenance.pop(key, None)
        else:
            if field in {"options_json", "formulas", "figures"}:
                from app.services.imports.ai_review_contract import canonical_hash

                content_hash = canonical_hash(value)
            else:
                content_hash = field_content_hash(value)
            provenance[key] = {"source": "human", "content_hash": content_hash}
    if candidate:
        original = getattr(subject, "split_evidence", None)
        evidence = deepcopy(original) if isinstance(original, dict) else {}
        evidence["content_provenance"] = provenance
        cast("QuestionCandidate", subject).split_evidence = evidence
    else:
        cast("Question", subject).content_provenance = provenance


_PROPOSED_REPAIR_FIELDS = (
    "stem_text", "options_json", "answer_text", "analysis_text", "solution_text",
    "key_point_text", "figures", "notes_text", "formulas",
)
_TECHNICAL_VERIFY_CODES = frozenset({
    "ai_review_timeout", "ai_review_call_failed", "ai_review_model_unavailable",
    "secondary_review_unavailable", "secondary_review_unconfigured",
    "ai_review_budget_exhausted", "ai_review_receipt_unknown",
})


def _proposed_repair_fields(value: dict) -> list[str]:
    """仅从初审有效结构化响应提取字段名，不泄漏提示词或未核实修后正文。"""
    validated = value.get("_validated_response")
    if not isinstance(validated, dict):
        return []
    proposed: list[str] = []
    fields = validated.get("fields")
    if isinstance(fields, dict):
        for name in _PROPOSED_REPAIR_FIELDS:
            obs = fields.get(name)
            if isinstance(obs, dict) and "value" in obs:
                proposed.append(name)
    raw_corrections = validated.get("corrections")
    if isinstance(raw_corrections, list):
        for item in raw_corrections:
            if isinstance(item, dict) and isinstance(item.get("field"), str) and item["field"] in _PROPOSED_REPAIR_FIELDS:
                if item["field"] not in proposed:
                    proposed.append(item["field"])
    return proposed


def _public_verification(value: dict) -> tuple[dict | None, str | None, str | None]:
    from app.services.imports.ai_review_text import verification_failure_code

    raw_verify = value.get("post_repair_verification")
    if not isinstance(raw_verify, dict):
        return None, None, None
    triggered = raw_verify.get("triggered") is True
    verified = raw_verify.get("verified") is True
    reasons = [item for item in (raw_verify.get("reasons") or []) if isinstance(item, str)]
    v_issues = [
        {key: item[key] for key in ("code", "field", "message") if isinstance(item.get(key), str)}
        for item in (raw_verify.get("issues") or [])
        if isinstance(item, dict) and isinstance(item.get("message"), str)
    ]
    failure_code = verification_failure_code(value) if triggered and not verified else None
    failure_kind: str | None = None
    if triggered and not verified:
        if isinstance(raw_verify.get("failure_kind"), str):
            failure_kind = raw_verify["failure_kind"]
        elif v_issues:
            failure_kind = "rejected"
        elif failure_code in _TECHNICAL_VERIFY_CODES:
            failure_kind = "technical"
        elif failure_code is not None:
            failure_kind = "invalid_response"
        else:
            failure_kind = "rejected"
    public_verify: dict[str, object] = {
        "triggered": triggered,
        "verified": verified,
        "reasons": reasons,
        "issues": v_issues,
    }
    if failure_code is not None:
        public_verify["failure_code"] = failure_code
    if failure_kind is not None:
        public_verify["failure_kind"] = failure_kind
    if isinstance(raw_verify.get("model_name"), str):
        public_verify["model_name"] = raw_verify["model_name"]
    if isinstance(raw_verify.get("mode"), str):
        public_verify["mode"] = raw_verify["mode"]
    if type(raw_verify.get("overturned_primary_needs_review")) is bool:
        public_verify["overturned_primary_needs_review"] = raw_verify["overturned_primary_needs_review"]
    if isinstance(raw_verify.get("secondary_modified_fields"), list):
        public_verify["secondary_modified_fields"] = [
            item for item in raw_verify["secondary_modified_fields"] if isinstance(item, str)
        ]
    return public_verify, failure_code, failure_kind


def serialize_ai_review(value: object) -> dict | None:
    """只公开约定审核元数据，不输出原始请求、响应、图片、prompt 或模型凭证。"""
    if not isinstance(value, dict):
        return None
    from app.services.imports.ai_review_display import public_review_display
    from app.services.imports.ai_review_text import field_label, public_check_evidence

    result = {}
    for key in ("schema", "response_schema", "status", "bundle_hash", "input_content_hash", "content_hash", "reviewed_at"):
        if isinstance(value.get(key), str):
            result[key] = value[key]
    for key in ("candidate_version", "result_version"):
        if type(value.get(key)) is int:
            result[key] = value[key]
    issues = value.get("issues")
    if isinstance(issues, list):
        result["issues"] = [
            {key: issue[key] for key in ("code", "message") if isinstance(issue.get(key), str)}
            for issue in issues
            if isinstance(issue, dict)
        ]
    model = value.get("model")
    if isinstance(model, dict):
        result["model"] = {
            key: model[key] for key in _REVIEW_MODEL_FIELDS
            if type(model.get(key)) in (str, int)
        }
    checks = value.get("checks")
    if isinstance(checks, dict):
        from app.services.imports.ai_review_transcription import TRANSCRIPTION_CHECK_NAMES, TRANSCRIPTION_SCHEMA
        from app.services.imports.ai_review_transcription_v4 import TRANSCRIPTION_V4_CHECK_NAMES, TRANSCRIPTION_V4_SCHEMA
        from app.services.imports.ai_review_transcription_v5 import TRANSCRIPTION_V5_CHECK_NAMES, TRANSCRIPTION_V5_SCHEMA
        from app.services.imports.ai_review_transcription_v6 import TRANSCRIPTION_V6_CHECK_NAMES, TRANSCRIPTION_V6_SCHEMA

        from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA

        nested = value.get("result")
        wire = value.get("response_schema") or (nested.get("schema_version") if isinstance(nested, dict) else None)
        if wire in (TRANSCRIPTION_V6_SCHEMA, TRANSCRIPTION_V7_SCHEMA):
            check_names = TRANSCRIPTION_V6_CHECK_NAMES
        elif wire == TRANSCRIPTION_V5_SCHEMA:
            check_names = TRANSCRIPTION_V5_CHECK_NAMES
        elif wire == TRANSCRIPTION_V4_SCHEMA:
            check_names = TRANSCRIPTION_V4_CHECK_NAMES
        else:
            check_names = TRANSCRIPTION_CHECK_NAMES if wire == TRANSCRIPTION_SCHEMA else _REVIEW_CHECKS
        public_checks = {}
        allowed_statuses = (
            ("passed", "failed", "uncertain", "deferred")
            if wire in (TRANSCRIPTION_V6_SCHEMA, TRANSCRIPTION_V7_SCHEMA)
            else ("passed", "failed", "uncertain")
        )
        for key in check_names:
            check = checks.get(key)
            if isinstance(check, dict):
                public_check = {}
                if check.get("status") in allowed_statuses:
                    public_check["status"] = check["status"]
                if isinstance(check.get("evidence"), str):
                    public_check["evidence"] = public_check_evidence(key, check["evidence"])
                if isinstance(check.get("image_ids"), list):
                    public_check["image_ids"] = [item for item in check["image_ids"] if isinstance(item, str)]
                public_checks[key] = public_check
            elif type(check) in (str, int, bool):
                public_checks[key] = check
        result["checks"] = public_checks
    if value.get("result") is not None:
        from app.services.imports.ai_review_compact import serialize_compact_result
        from app.services.imports.ai_review_transcription import TRANSCRIPTION_SCHEMA, serialize_transcription_result
        from app.services.imports.ai_review_transcription_v4 import TRANSCRIPTION_V4_SCHEMA, serialize_transcription_v4_result
        from app.services.imports.ai_review_transcription_v5 import TRANSCRIPTION_V5_SCHEMA, serialize_transcription_v5_result
        from app.services.imports.ai_review_transcription_v6 import TRANSCRIPTION_V6_SCHEMA, serialize_transcription_v6_result

        from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA, serialize_transcription_v7_result

        nested = value["result"]
        if isinstance(nested, dict) and nested.get("schema_version") == TRANSCRIPTION_V7_SCHEMA:
            public_result = serialize_transcription_v7_result(nested)
        elif isinstance(nested, dict) and nested.get("schema_version") == TRANSCRIPTION_V6_SCHEMA:
            public_result = serialize_transcription_v6_result(nested)
        elif isinstance(nested, dict) and nested.get("schema_version") == TRANSCRIPTION_V5_SCHEMA:
            public_result = serialize_transcription_v5_result(nested)
        elif isinstance(nested, dict) and nested.get("schema_version") == TRANSCRIPTION_V4_SCHEMA:
            public_result = serialize_transcription_v4_result(nested)
        elif isinstance(nested, dict) and nested.get("schema_version") == TRANSCRIPTION_SCHEMA:
            public_result = serialize_transcription_result(nested)
        else:
            public_result = serialize_compact_result(nested)
        if public_result is not None:
            # 仅审核恢复在裁决之后撤销写入，历史 result 仍可能带有模拟的应用审计。
            if any(item.get("code") == "ai_review_correction_requires_human" for item in result.get("issues", [])):
                if "applied_corrections" in public_result:
                    public_result["applied_corrections"] = []
                if "repair_outcomes" in public_result:
                    public_result["repair_outcomes"] = [
                        row for row in public_result["repair_outcomes"] if row["status"] != "applied"
                    ]
            result["result"] = public_result
    public_verify, failure_code, failure_kind = _public_verification(value)
    if public_verify is not None:
        result["post_repair_verification"] = public_verify
        if value.get("result") is None and public_verify.get("triggered") and not public_verify.get("verified"):
            proposed = _proposed_repair_fields(value)
            if proposed:
                result["primary_proposed_fields"] = proposed
            field_text = "、".join(field_label(field) for field in proposed)
            if failure_kind == "technical":
                detail = (
                    "独立二审模型不可用或未配置"
                    if failure_code in {"secondary_review_unavailable", "secondary_review_unconfigured"}
                    else "独立二审调用超时"
                    if failure_code == "ai_review_timeout"
                    else "独立二审技术调用失败"
                )
                result["pending_verification_summary"] = (
                    f"初审已完成并建议修正{field_text}，因{detail}暂未应用修正；可通过重试失败审核恢复二审，或人工核对后处理。"
                    if field_text
                    else f"初审已完成，因{detail}未能完成复核；可通过重试失败审核恢复二审，或人工核对。"
                )
            else:
                result["pending_verification_summary"] = (
                    f"初审建议修正{field_text}，但独立二审未确认通过，修正未自动保存；请对照原图与以下复核意见人工确认。"
                    if field_text
                    else "初审结果经独立二审后未通过，请对照原图与以下复核意见人工确认。"
                )
    result["display"] = public_review_display(value, result)
    return result
