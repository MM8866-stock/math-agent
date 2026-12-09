"""compact-v2 的独立 wire 契约及保守门禁；不应用原文修正或来源建议。"""
from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Literal, Protocol

from pydantic import Field, JsonValue, ValidationError, field_validator

from app.services.imports.ai_review_contract import (
    CHECK_NAMES, Decision, Digest, Identifier, ReviewFailure, _Strict, _nonblank,
    generation_allowed,
)

COMPACT_SCHEMA = "question-ai-review-compact-v2"
FieldName = Literal["stem_text", "options_json", "answer_text", "solution_text", "figures"]
FieldState = Literal["ok", "missing", "misplaced", "incorrect", "uncertain", "not_applicable"]
SourceState = Literal["present", "absent", "uncertain"]


class ContentChecks(_Strict):
    source_completeness: Literal["complete", "incomplete", "uncertain"]
    transcription: Literal["consistent", "needs_correction", "uncertain"]
    figure_correspondence: Literal["matched", "mismatched", "not_applicable", "uncertain"]
    answer_correctness: Literal["correct", "incorrect", "uncertain", "not_checked"]
    solution_consistency: Literal["consistent", "inconsistent", "uncertain", "not_checked"]


class SourceContent(_Strict):
    answer: SourceState
    solution: SourceState


class FieldChecks(_Strict):
    stem_text: FieldState
    options_json: FieldState
    answer_text: FieldState
    solution_text: FieldState
    figures: FieldState


class Evidence(_Strict):
    image_ids: list[Identifier] = Field(min_length=1)
    observation: str = Field(min_length=1, max_length=500)

    @field_validator("observation")
    @classmethod
    def observation_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("review observation must not be blank")
        return value


class Correction(_Strict):
    field: FieldName
    value: str | dict[str, JsonValue]
    source: Literal["original"]
    reason: str = Field(min_length=1, max_length=300)
    evidence: Evidence

    @field_validator("reason")
    @classmethod
    def reason_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("correction reason must not be blank")
        return value


class SourceConflict(_Strict):
    field: Literal["bundle.answer_state", "bundle.solution_state"]
    declared: Literal["selected", "source_absent", "not_selected", "unknown"]
    observed: SourceState
    evidence: Evidence


class CompactIssue(_Strict):
    code: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    field: str = Field(min_length=1, max_length=80)
    certainty: Literal["confirmed", "uncertain"]
    message: str = Field(min_length=1, max_length=500)
    evidence: Evidence

    @field_validator("field", "message")
    @classmethod
    def text_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("review issue must not be blank")
        return value


class GeneratedContent(_Strict):
    text: str = Field(min_length=1, max_length=100_000)
    source: Literal["ai_generated"]
    reason: str = Field(min_length=1, max_length=300)

    @field_validator("text", "reason")
    @classmethod
    def text_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("generated content must not be blank")
        return value


class Generations(_Strict):
    answer_text: GeneratedContent | None
    solution_text: GeneratedContent | None


class CompactResult(_Strict):
    """唯一允许进入公开 result 的七组数据，不含身份、私有响应或请求。"""
    content_checks: ContentChecks
    source_content: SourceContent
    field_checks: FieldChecks
    corrections: list[Correction] = Field(max_length=20)
    source_conflicts: list[SourceConflict] = Field(max_length=10)
    issues: list[CompactIssue] = Field(max_length=20)
    generated_content: Generations


class CompactResponse(CompactResult):
    schema_version: Literal["question-ai-review-compact-v2"]
    candidate_id: Identifier
    bundle_hash: Digest
    input_content_hash: Digest
    inspected_image_ids: list[Identifier] = Field(min_length=1)


def _invalid() -> None:
    raise ReviewFailure("ai_review_invalid_response", "AI 审核返回存在遗漏或矛盾，请人工核对")


def _has_content(value: object) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return any(_has_content(item) for item in value)
    if isinstance(value, dict):
        # 空容器包装不是实际选项或配图。
        for key in ("options", "figures"):
            if key in value:
                return _has_content(value[key])
        return any(_has_content(item) for item in value.values())
    return value is not None and value is not False


def _issue_for(issues: Sequence[CompactIssue], *fields: str) -> bool:
    targets = set(fields)
    targets.update(f"field_checks.{field}" for field in fields)
    targets.update(f"content_checks.{field}" for field in fields)
    return any(issue.field in targets for issue in issues)


def _validate_semantics(response: CompactResponse, request: dict) -> None:
    """拒绝漏报及自相矛盾，不用模型的正常枚举替代候选实际字段检查。"""
    candidate, bundle = request["candidate"], request["bundle"]
    fields = response.field_checks.model_dump()
    corrected = {item.field for item in response.corrections}
    if len(corrected) != len(response.corrections):
        _invalid()
    for item in response.corrections:
        textual = item.field in {"stem_text", "answer_text", "solution_text"}
        if (fields[item.field] not in {"missing", "misplaced", "incorrect"}
                or (textual and not _nonblank(item.value))
                or (not textual and not isinstance(item.value, dict))
                or (item.field in {"answer_text", "solution_text"}
                    and getattr(response.source_content, item.field.removesuffix("_text")) != "present")
                or item.value == candidate.get(item.field)):
            _invalid()
    conflicts = {item.field: item for item in response.source_conflicts}
    if len(conflicts) != len(response.source_conflicts):
        _invalid()
    for item in response.source_conflicts:
        key = item.field.removeprefix("bundle.")
        source = key.removesuffix("_state")
        if item.declared != bundle.get(key) or item.observed != getattr(response.source_content, source):
            _invalid()
    for source in ("answer", "solution"):
        field = f"{source}_text"
        observed = getattr(response.source_content, source)
        generated = getattr(response.generated_content, field)
        if bundle.get(f"{source}_state") == "source_absent" and observed == "present":
            if f"bundle.{source}_state" not in conflicts:
                _invalid()
        if observed == "uncertain" and not _issue_for(response.issues, field, f"source_content.{source}"):
            _invalid()
        if generated is not None:
            if (fields[field] != "missing" or observed != "absent" or field in corrected
                    or _nonblank(candidate.get(field)) or not generation_allowed(request, source)):
                _invalid()
        check = response.content_checks.answer_correctness if source == "answer" else response.content_checks.solution_consistency
        if check == "not_checked" and (_nonblank(candidate.get(field)) or generated is not None):
            _invalid()
    for field, state in fields.items():
        generated = getattr(response.generated_content, field, None)
        if state in {"missing", "misplaced", "incorrect"}:
            if field not in corrected and generated is None and not _issue_for(response.issues, field):
                _invalid()
        if state == "uncertain" and not _issue_for(response.issues, field):
            _invalid()
        if field in {"stem_text", "answer_text", "solution_text"}:
            if state == "not_applicable" or (state == "ok" and not _nonblank(candidate.get(field))):
                _invalid()
    options_required = candidate.get("question_type") == "choice" or _has_content(candidate.get("options_json"))
    figures_required = _has_content(candidate.get("figures")) or bool(bundle.get("figure_assets")) or any(
        image.get("role", "").startswith("figure:") for image in request["images"]
    )
    if fields["options_json"] == "not_applicable" and options_required:
        _invalid()
    if fields["options_json"] == "ok" and options_required and not _has_content(candidate.get("options_json")):
        _invalid()
    if (fields["figures"] == "not_applicable" or response.content_checks.figure_correspondence == "not_applicable") and figures_required:
        _invalid()
    if fields["figures"] == "ok" and figures_required and not _has_content(candidate.get("figures")):
        _invalid()
    explanations = {
        "source_completeness": ("source_completeness", "question_completeness", "solvable", "stem_text", "bundle", "source", "bundle.parts"),
        "transcription": ("transcription", *fields),
        "figure_correspondence": ("figure_correspondence", "figures", "options_json"),
        "answer_correctness": ("answer_correctness", "answer_text"),
        "solution_consistency": ("solution_consistency", "solution_text"),
    }
    for name, state in response.content_checks.model_dump().items():
        if state in {"incomplete", "needs_correction", "mismatched", "incorrect", "inconsistent", "uncertain"}:
            if name == "transcription" and state == "needs_correction" and response.corrections:
                continue
            if not _issue_for(response.issues, *explanations[name]):
                _invalid()


def _project_checks(response: CompactResponse) -> dict:
    """旧十项仅为服务端门禁投影；正常枚举不扩写成虚构的模型证据。"""
    content = response.content_checks.model_dump()
    field_states = response.field_checks.model_dump()
    for field in ("answer_text", "solution_text"):
        if getattr(response.generated_content, field) is not None:
            field_states[field] = "ok"  # 已严格验证的补空；仍须内容正确性检查。

    def status(*states: str) -> str:
        if any(item in {"incomplete", "needs_correction", "mismatched", "incorrect", "inconsistent", "missing", "misplaced"} for item in states):
            return "failed"
        return "uncertain" if any(item in {"uncertain", "not_checked"} for item in states) else "passed"

    dependencies = {
        "source_completeness": [content["source_completeness"]],
        "question_completeness": [content["source_completeness"], field_states["stem_text"]],
        "figure_correspondence": [content["figure_correspondence"], field_states["figures"]],
        "transcription": [content["transcription"], *field_states.values()],
        "options_and_formulas": [content["transcription"], field_states["stem_text"], field_states["options_json"]],
        "answer_presence": [response.source_content.answer, field_states["answer_text"]],
        "solution_presence": [response.source_content.solution, field_states["solution_text"]],
        "solvable": [content["source_completeness"], field_states["stem_text"], content["answer_correctness"], content["solution_consistency"]],
        "answer_correctness": [content["answer_correctness"]],
        "solution_consistency": [content["solution_consistency"]],
    }
    for conflict in response.source_conflicts:
        dependencies["source_completeness"].append("uncertain")
        name = conflict.field.removeprefix("bundle.").removesuffix("_state")
        dependencies[f"{name}_presence"].append("uncertain")
    return {name: {
        "status": status(*dependencies[name]),
        "evidence": "服务端 compact-v2 枚举投影（非模型逐项论证）：" + ", ".join(dependencies[name]),
        "image_ids": [],
    } for name in CHECK_NAMES}


class _ReviewImageCoverage(Protocol):
    candidate_id: Identifier
    bundle_hash: Digest
    input_content_hash: Digest
    inspected_image_ids: list[Identifier]


def _validate_review_images(response: _ReviewImageCoverage, request: dict) -> set[str]:
    if (response.candidate_id != request["candidate_id"] or response.bundle_hash != request["bundle_hash"]
            or response.input_content_hash != request["input_content_hash"]):
        raise ReviewFailure("ai_review_identity_mismatch", "AI 审核结果与当前题目或材料不一致")
    expected = {image["image_id"] for image in request["images"]}
    if (not expected or set(response.inspected_image_ids) != expected
            or len(response.inspected_image_ids) != len(expected)):
        raise ReviewFailure("ai_review_image_coverage", "AI 审核未核对全部来源图片")
    return expected


def _validate_evidence_images(ids: list[str], expected: Collection[str]) -> None:
    if len(ids) != len(set(ids)) or not set(ids).issubset(expected):
        raise ReviewFailure("ai_review_image_coverage", "AI 审核引用了无效或重复的来源图片")


def evaluate_compact_response(response: CompactResponse, request: dict, *, blockers: list[str]) -> Decision:
    expected = _validate_review_images(response, request)
    for item in [*response.corrections, *response.source_conflicts, *response.issues]:
        _validate_evidence_images(item.evidence.image_ids, expected)
    _validate_semantics(response, request)
    checks = _project_checks(response)
    issues = [{"code": issue.code, "message": issue.message} for issue in response.issues]

    def problem(code: str, message: str) -> None:
        if not any(item["code"] == code for item in issues):
            issues.append({"code": code, "message": message})

    for name, check in checks.items():
        if check["status"] != "passed":
            problem(f"ai_review_{name}", f"AI 审核检查 {name} 尚未确认无误")
    for code in blockers:
        problem("ai_review_structural_gate", f"题目仍有结构或素材问题：{code}")
    if response.corrections:
        problem("ai_review_correction_pending", "原文修正仅为建议，尚未自动应用，请人工核对")
    if response.source_conflicts:
        problem("ai_review_source_conflict", "来源状态与图片观察存在冲突，请人工核对")
    if not _nonblank(request["candidate"].get("stem_text")):
        problem("ai_review_missing_stem", "题干字段缺失，不能自动通过")
    additions = {}
    for source in ("answer", "solution"):
        field = f"{source}_text"
        if _nonblank(request["candidate"].get(field)):
            continue
        observed = getattr(response.source_content, source)
        generated = getattr(response.generated_content, field)
        if observed != "absent":
            problem(f"ai_review_missing_source_{source}", "原图内容遗漏或是否存在尚不确定，不能自动补写")
        elif not generation_allowed(request, source):
            problem(f"ai_review_{source}_source_unconfirmed", "来源包含未选入审核的答案或解析，或所选版本不明，不能自动补写")
        elif generated is None:
            problem(f"ai_review_missing_{source}", "缺少经过一致性检查的答案或解析")
        else:
            additions[field] = generated.text
    dumped = response.model_dump()
    result = {name: dumped[name] for name in CompactResult.model_fields}
    return Decision("needs_review" if issues else "passed", checks, issues, {} if issues else additions, dumped, result)


# correction 的结构值本来可携带任意 JSON；公开接口只投影题目结构的已知键，
# 不把旧 record 中的请求/凭证/私有键经由嵌套 value 重新开放。
_PUBLIC_VALUE_KEYS = frozenset({
    "options", "figures", "label", "key", "text", "figure_id", "artifact_id",
    "source_part_id", "page_no", "rect", "sha256", "kind", "role", "option_label", "caption", "path",
}) | frozenset("ABCDEFGH")


def _public_value(value: JsonValue) -> JsonValue:
    if isinstance(value, dict):
        return {key: _public_value(item) for key, item in value.items() if key in _PUBLIC_VALUE_KEYS}
    if isinstance(value, list):
        return [_public_value(item) for item in value]
    return value


def serialize_compact_result(value: object) -> dict | None:
    """严格七组白名单；不接受任意历史 dict，也不公开结构值里的私有/未知键。"""
    try:
        result = CompactResult.model_validate(value).model_dump()
        for item in result["corrections"]:
            item["value"] = _public_value(item["value"])
        return result
    except (ValidationError, ValueError, TypeError, RecursionError):
        return None
