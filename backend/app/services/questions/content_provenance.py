"""题目内容的字段级来源及审核元数据公开投影。"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from copy import deepcopy
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from app.models import Question, QuestionCandidate


_CONTENT_FIELDS = {
    "answer_text": "answer", "solution_text": "solution", "notes_text": "notes",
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


def serialize_ai_review(value: object) -> dict | None:
    """只公开约定审核元数据，不输出原始请求、响应、图片、prompt 或模型凭证。"""
    if not isinstance(value, dict):
        return None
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
        for key in check_names:
            check = checks.get(key)
            if isinstance(check, dict):
                public_check = {}
                if check.get("status") in (("passed", "failed", "uncertain", "deferred") if wire == TRANSCRIPTION_V6_SCHEMA
                                           else ("passed", "failed", "uncertain")):
                    public_check["status"] = check["status"]
                if isinstance(check.get("evidence"), str):
                    public_check["evidence"] = check["evidence"]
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
            result["result"] = public_result
    return result
