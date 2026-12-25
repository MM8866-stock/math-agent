"""公开审核投影。模型负责语义分类，是否应用只认服务端裁决与已保存的差异。"""
from __future__ import annotations

from typing import Literal, get_args

from pydantic import JsonValue, model_validator

from app.services.imports.ai_review_compact import Evidence, _has_content
from app.services.imports.ai_review_contract import Identifier, _Strict
from app.services.imports.ai_review_reprints import FigureExclusion, FigureProof, exclusion_pairs
from app.services.imports.ai_review_text import STRUCTURAL_FALLBACK, verification_failure_code
from app.services.imports.ai_review_transcription_v4 import FieldName
from app.services.questions.review_consistency import PDF_ISSUES

DisplayStatus = Literal["passed", "corrected", "needs_review", "failed", "stale"]
FailureReason = Literal[
    "timeout",
    "service_error",
    "model_unavailable",
    "budget_exhausted",
    "latex_invalid",
    "response_invalid",
    "source_invalid",
    "secondary_failed",
    "record_invalid",
]
DisplayField = FieldName
Action = Literal["add", "remove", "replace", "deduplicate", "reassign", "reorder", "exclude_figure", "none"]
Outcome = Literal["applied", "verified", "pending", "rejected", "unresolved"]
IssueType = Literal[
    "text_missing", "text_extra", "text_incorrect", "duplicate_transcription",
    "formula_missing", "formula_symbol", "formula_number", "formula_script", "formula_structure",
    "option_missing", "option_duplicate", "option_misplaced", "option_label",
    "figure_missing", "figure_duplicate", "figure_assignment", "figure_option_binding",
    "content_assignment", "subquestion_missing", "cross_page_join", "order",
    "source_unreadable", "ambiguous", "source_conflict", "source_incomplete", "asset_unavailable",
    "answer_option_mismatch", "figure_reference", "structure_inconsistent",
]

_TEXT = ("stem_text", "options_json", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text")
_MATH = (*_TEXT, "formulas")
# 排除重复图单独走 figure_exclusions 和独立二审，禁止借字段替换增删资产。
REPAIR_RULES: dict[IssueType, tuple[tuple[DisplayField, ...], tuple[Action, ...]]] = {
    "text_missing": (_TEXT, ("add",)),
    "text_extra": (_TEXT, ("remove",)),
    "text_incorrect": (_TEXT, ("replace",)),
    "duplicate_transcription": (_MATH, ("deduplicate",)),
    "formula_missing": (_MATH, ("add",)),
    "formula_symbol": (_MATH, ("replace",)),
    "formula_number": (_MATH, ("replace",)),
    "formula_script": (_MATH, ("replace",)),
    "formula_structure": (_MATH, ("replace", "remove")),
    "option_missing": (("options_json",), ("add",)),
    "option_duplicate": (("options_json",), ("deduplicate",)),
    "option_misplaced": (("options_json",), ("reorder", "reassign")),
    "option_label": (("options_json",), ("replace",)),
    "figure_assignment": (("figures",), ("reassign",)),
    "figure_option_binding": (("figures",), ("reassign",)),
    "content_assignment": (_TEXT, ("add", "remove", "reassign")),
    "subquestion_missing": (_TEXT, ("add",)),
    "cross_page_join": (_TEXT, ("replace", "add", "reorder")),
    "order": (_MATH, ("reorder",)),
}


def validate_repair_kind(field: str, issue_type: str, action: str) -> None:
    fields, actions = REPAIR_RULES.get(issue_type, ((), ()))
    if field not in fields or action not in actions:
        raise ValueError(f"fields.{field} 的问题类型与修正动作不匹配")


class DisplayItem(_Strict):
    outcome: Outcome
    action: Action
    field: DisplayField | None = None
    issue_type: IssueType | None = None
    before: JsonValue = None
    after: JsonValue = None
    evidence: Evidence | None = None
    figure_id: Identifier | None = None
    kept_figure_id: Identifier | None = None
    code: str | None = None
    # 仅承载服务端固定中文说明，见 _server_detail；模型观察只能放在 evidence。
    detail: str | None = None

    @model_validator(mode="after")
    def require_applied_proof(self):
        if self.outcome == "applied":
            if (not self.field or not self.evidence or self.action == "none"
                    or not {"before", "after"} <= self.model_fields_set or self.before == self.after):
                raise ValueError("已应用记录缺少字段、实际差异或证据")
            if self.action == "exclude_figure":
                if (self.field != "figures" or self.issue_type != "figure_duplicate"
                        or not self.figure_id or not self.kept_figure_id or self.figure_id == self.kept_figure_id):
                    raise ValueError("缺少配图排除证据")
            elif self.issue_type:
                validate_repair_kind(self.field, self.issue_type, self.action)
        elif {"before", "after"} & self.model_fields_set:
            raise ValueError("未应用的提议不能提供实际差异")
        return self


class ReviewDisplay(_Strict):
    status: DisplayStatus
    items: list[DisplayItem]
    stale_reason: Literal["content_changed"] | None = None
    failure_reason: FailureReason | None = None

    @model_validator(mode="after")
    def coherent_status(self):
        if self.stale_reason and self.status != "stale":
            raise ValueError("只有过期记录可声明失效原因")
        if self.failure_reason and self.status != "failed":
            raise ValueError("只有失败记录可声明失败原因")
        if self.status in ("passed", "corrected"):
            outcomes = {item.outcome for item in self.items}
            if outcomes - {"applied", "verified"} or ("applied" in outcomes) != (self.status == "corrected"):
                raise ValueError("审核状态与修正结果冲突")
        return self


class AppliedExclusions(_Strict):
    """只在写入事务确认实际新增排除时保存，旧记录不根据初审提议补造。"""
    before: int
    after: int
    pairs: list[FigureProof]

    @model_validator(mode="after")
    def check_delta(self):
        excluded = {pair.figure_id for pair in self.pairs}
        if (not self.pairs or self.after < 1 or self.before - self.after != len(self.pairs)
                or len(excluded) != len(self.pairs) or any(pair.kept_figure_id in excluded for pair in self.pairs)
                or not all(pair.proves_pair() for pair in self.pairs)):
            raise ValueError("排除图对与实际变化不符")
        return self


def applied_exclusions(request: dict, figures: list, operations: list[dict]) -> dict | None:
    original = request["candidate"]
    prior = exclusion_pairs(original, request)
    final = exclusion_pairs({**original, "figures": figures}, request)
    new = {pair["figure_id"]: pair["kept_figure_id"] for pair in final if pair not in prior}
    if not new:
        return None
    pairs = [FigureProof.model_validate({k: op[k] for k in FigureProof.model_fields}) for op in operations
             if new.get(op["figure_id"]) == op["kept_figure_id"]]
    return AppliedExclusions(before=len(figures) - len(prior), after=len(figures) - len(final), pairs=pairs).model_dump()


# 仅依据后端可信错误码、后端固定中文校验文案与二审结构化元数据归类，绝不透传模型自由文本或上游正文。
_FAILURE_REASON_BY_CODE: dict[str, FailureReason] = {
    "ai_review_timeout": "timeout",
    "secondary_review_timeout": "timeout",
    "timeout": "timeout",
    "ai_review_call_failed": "service_error",
    "secondary_review_call_failed": "service_error",
    "ai_review_internal_error": "service_error",
    "ai_review_receipt_unknown": "service_error",
    "ai_review_interrupted": "service_error",
    "ai_review_model_unavailable": "model_unavailable",
    "ai_review_config_invalid": "model_unavailable",
    "secondary_review_unavailable": "model_unavailable",
    "secondary_review_unconfigured": "model_unavailable",
    "secondary_review_disabled": "model_unavailable",
    "secondary_review_policy_off": "model_unavailable",
    "secondary_review_model_unavailable": "model_unavailable",
    "ai_review_budget_exhausted": "budget_exhausted",
    "ai_review_invalid_response": "response_invalid",
    "ai_review_identity_mismatch": "response_invalid",
    "ai_review_image_coverage": "response_invalid",
    "ai_review_generation_forbidden": "response_invalid",
    "ai_review_post_repair_verify_invalid": "response_invalid",
    "ai_review_post_repair_verify_mismatch": "response_invalid",
    "ai_review_post_repair_verify_coverage": "response_invalid",
    "ai_review_figure_mapping_incomplete": "response_invalid",
    "ai_review_source_missing": "source_invalid",
    "ai_review_source_invalid": "source_invalid",
    "ai_review_source_too_large": "source_invalid",
    "ai_review_input_too_large": "source_invalid",
    "ai_review_post_repair_verify_input_too_large": "source_invalid",
    "ai_review_source_changed": "source_invalid",
    "ai_review_post_repair_verify_failed": "secondary_failed",
}


def _map_failure_code(code: object, message: object = None) -> FailureReason | None:
    if not isinstance(code, str) or not code:
        return None
    if code == "ai_review_invalid_response" and isinstance(message, str) and (
        "LaTeX" in message or "非法控制字符" in message
    ):
        return "latex_invalid"
    return _FAILURE_REASON_BY_CODE.get(code)


def _classify_failure_reason(record: dict, public: dict) -> FailureReason | None:
    verify = public.get("post_repair_verification")
    if isinstance(verify, dict) and verify.get("triggered") and not verify.get("verified"):
        verify_code = verify.get("failure_code") or verify.get("skip_reason") or verification_failure_code(record)
        mapped = _map_failure_code(verify_code)
        if mapped is not None:
            return mapped
        if verify.get("failure_kind") == "technical":
            return "secondary_failed"
    fallback: FailureReason | None = None
    for row in reversed(public.get("issues", [])):
        if not isinstance(row, dict):
            continue
        mapped = _map_failure_code(row.get("code"), row.get("message"))
        if mapped is None:
            continue
        if mapped != "secondary_failed":
            return mapped
        fallback = mapped
    return fallback


# 仅翻译已知业务代码，未编码的历史记录不从 reason、message 或证据文案猜测原因。
_ISSUES = {
    "ai_review_source_conflict": (None, "source_conflict"),
    "missing_figure": ("figures", "figure_missing"),
    "solution_figure_required": ("figures", "figure_missing"),
    "figure_reference_invalid": ("figures", "figure_reference"),
    "figure_duplicate_invalid": ("figures", "structure_inconsistent"),
    "figure_binding": ("figures", "figure_assignment"),
    "option_figure_invalid": ("figures", "figure_option_binding"),
    "option_binding_invalid": ("options_json", "figure_option_binding"),
    "option_prefix_unresolved": ("options_json", "option_label"),
    "answer_option_invalid": ("answer_text", "answer_option_mismatch"),
    "ai_review_formula_transcription_missing": ("formulas", "formula_missing"),
    "ai_review_missing_stem": ("stem_text", "text_missing"),
    "ai_review_structural_gate": (None, "structure_inconsistent"),
    "ai_review_figure_mapping_incomplete": ("figures", "figure_assignment"),
    "ai_review_figure_exclusion_unconfirmed": ("figures", "ambiguous"),
}


_STRUCTURAL_GATE = "ai_review_structural_gate"


def _server_detail(code: object, message: object) -> str | None:
    """结构门禁文案均来自 structural_problem 等服务端常量；PDF 检查须与固定文案逐字相同。
    其他问题码的 message 可能含模型观察原文，不得透传。"""
    if not isinstance(message, str) or not message.strip():
        return None
    if code == _STRUCTURAL_GATE or (isinstance(code, str) and PDF_ISSUES.get(code) == message):
        return message
    return None


def _problem(row: dict, *, outcome: Outcome = "unresolved") -> DisplayItem:
    code = row.get("code")
    field, kind = _ISSUES.get(code, (None, code if code in get_args(IssueType) else None))
    target = row.get("field")
    if isinstance(target, str):
        target = target.removeprefix("field_checks.")
        if target in get_args(DisplayField):
            field = target
        elif target == "figure_correspondence":
            field = "figures"
    attrs = {"field": field, "issue_type": kind, "code": code, "evidence": row.get("evidence"),
             "detail": _server_detail(code, row.get("message"))}
    return DisplayItem(action="none", outcome=outcome, **{k: v for k, v in attrs.items() if v is not None})


def _repair_kind(field: str, observations: dict) -> dict:
    # 仅取经校验的语义编码，禁止通过公开投影传出被否决的候选正文。
    item = observations.get(field)
    if isinstance(item, dict) and ("action" in item or "issue_type" in item):
        validate_repair_kind(field, item.get("issue_type"), item.get("action"))
        if "value" not in item:
            raise ValueError("缺少修正值")
        Evidence.model_validate(item.get("evidence"))
        return {"action": item["action"], "issue_type": item["issue_type"]}
    return {}


def _applied(row: dict, observations: dict) -> DisplayItem:
    field, before, after = row["field"], row["before"], row["after"]
    details = _repair_kind(field, observations)
    if details and observations[field]["evidence"] != row["evidence"]:
        raise ValueError("修正证据不匹配")
    if not details:
        action = ("reassign" if field == "figures" else "add" if not _has_content(before)
                  else "remove" if not _has_content(after) else "replace")
        details = {"action": action}
    return DisplayItem(field=field, outcome="applied", before=before, after=after, evidence=row["evidence"], **details)


def _pending_exclusions(record: dict, items: list[DisplayItem], outcome: Outcome) -> list[DisplayItem]:
    """只投影逐对有证据的提议，已有关系和本次已实际应用的关系不再算作待处理。"""
    wire = record.get("_validated_response")
    operations = wire.get("figure_exclusions") if isinstance(wire, dict) else None
    if not operations:
        return []
    original = record.get("_original_content")
    refs = original.get("figures") if isinstance(original, dict) else None
    bundle = record.get("_bundle")
    assets = bundle.get("figure_assets") if isinstance(bundle, dict) else None
    identifiers = {a["artifact_id"]: a["figure_id"] for a in assets or []
                   if isinstance(a, dict) and a.get("artifact_id") and a.get("figure_id")}
    excluded = {item.figure_id for item in items if item.action == "exclude_figure"}
    for ref in refs or []:
        if isinstance(ref, dict) and ref.get("duplicate_of"):
            existing = identifiers.get(ref.get("artifact_id")) or ref.get("figure_id")
            if not existing:
                return []  # 无法确认与旧关系是否重合，保留原始二审结论。
            excluded.add(existing)
    proposals = []
    for raw in operations:
        op = FigureExclusion.model_validate(raw)
        if op.figure_id in excluded or not op.proves_pair():
            continue
        if identifiers and not {op.figure_id, op.kept_figure_id}.issubset(identifiers.values()):
            continue
        proposals.append(DisplayItem(
            field="figures", issue_type="figure_duplicate", action="exclude_figure", outcome=outcome,
            figure_id=op.figure_id, kept_figure_id=op.kept_figure_id, evidence=op.evidence,
        ))
        excluded.add(op.figure_id)
    return proposals


def _display(record: dict, public: dict) -> ReviewDisplay:
    status = public.get("status")
    if status not in ("passed", "needs_review", "failed", "stale"):
        raise ValueError("未知审核状态")
    if record.get("result") is not None and "result" not in public:
        raise ValueError("审核结果未通过历史格式校验")
    result = public.get("result", {})
    wire = record.get("_validated_response")
    observations = wire.get("fields") if isinstance(wire, dict) else None
    if not isinstance(observations, dict):
        observations = {}
    items = []
    verify = public.get("post_repair_verification", {})
    verification_failed = verify.get("triggered") and not verify.get("verified")
    if status != "failed" and not verification_failed:
        for row in result.get("applied_corrections", []):
            items.append(_applied(row, observations))

    # 二审可仅因文字否决，同时已逐对确认排除重复图片。两种裁决不能互相覆盖。
    if status != "failed" and "_applied_figure_exclusions" in record:
        receipt = AppliedExclusions.model_validate(record["_applied_figure_exclusions"])
        for pair in receipt.pairs:
            items.append(DisplayItem(
                field="figures", issue_type="figure_duplicate", action="exclude_figure", outcome="applied",
                figure_id=pair.figure_id, kept_figure_id=pair.kept_figure_id, evidence=pair.evidence,
                before=receipt.before, after=receipt.after,
            ))

    outcome = "rejected" if verification_failed and verify.get("failure_kind") == "rejected" else "pending"
    codes = {row.get("code") for row in public.get("issues", [])}
    if (status != "failed" and "ai_review_figure_exclusion_unconfirmed" not in codes
            and (verification_failed or "ai_review_correction_requires_human" in codes)):
        items.extend(_pending_exclusions(record, items, outcome))
    if verification_failed:
        proposed = public.get("primary_proposed_fields", [])
        for field in proposed:
            details = _repair_kind(field, observations) or {"action": "none"}
            if details["action"] != "none":
                details["evidence"] = observations[field]["evidence"]
            items.append(DisplayItem(field=field, outcome=outcome, **details))
        proposed_fields = {item.field for item in items if item.outcome == outcome and item.field}
        for row in verify.get("issues", []):
            item = _problem(row, outcome=outcome)
            if status == "failed" and item.field is None and item.issue_type is None:
                continue
            if item.field not in proposed_fields and item not in items:
                items.append(item)
        if status != "failed" and not any(item.outcome == outcome for item in items):
            items.append(DisplayItem(action="none", outcome=outcome))
    elif verify.get("triggered"):
        items.append(DisplayItem(action="none", outcome="verified"))

    outcomes = result.get("repair_outcomes", [])
    doubts = {row["field"]: row for row in result.get("unresolved", [])}
    blocked = {row["field"]: row["code"] for row in outcomes if row["status"] == "blocked"}
    covered = {item.field for item in items if item.field and item.action != "exclude_figure"}
    if not verification_failed:
        for row in result.get("corrections", []):
            field = row["field"]
            if field not in covered and field not in doubts:
                details = _repair_kind(field, observations) or {"action": "none"}
                if field in blocked:
                    details["code"] = blocked.pop(field)
                items.append(DisplayItem(field=field, outcome="pending", evidence=row["evidence"], **details))
                covered.add(field)
    for row in outcomes:
        if row["status"] == "unresolved" or row["field"] in blocked:
            item = _problem(doubts.get(row["field"], row))
            if item not in items:
                items.append(item)
                if item.field:
                    covered.add(item.field)

    # 同一问题会在 field_checks、repair_outcomes 与顶层 issues 中反复出现。
    # 优先保留带原图证据的字段记录；额外的确定性结构门禁单列。
    for row in result.get("issues", []):
        item = _problem(row)
        if (row.get("certainty") == "confirmed" and item.field
                and any(i.field == item.field and i.outcome == "applied" and i.action != "exclude_figure" for i in items)):
            continue
        if item not in items and (item.field not in covered or item.code in _ISSUES):
            items.append(item)
    has_problem = any(item.outcome in ("pending", "unresolved", "rejected") for item in items)
    for row in public.get("issues", []):
        if not has_problem or row.get("code") in _ISSUES:
            item = _problem(row)
            if status == "failed" and item.field is None and item.issue_type is None:
                continue
            if item not in items:
                items.append(item)
    # 旧版 v7 会为同一学科门禁同时保存通用兜底与具体文案；已有具体结构说明时，兜底文案不再单列。
    if any(item.code == _STRUCTURAL_GATE and item.detail not in (None, STRUCTURAL_FALLBACK) for item in items):
        items = [item for item in items if not (item.code == _STRUCTURAL_GATE and item.detail == STRUCTURAL_FALLBACK)]
    if status == "passed":
        if any(item.outcome in ("pending", "unresolved", "rejected") for item in items):
            status = "needs_review"
        elif any(item.outcome == "applied" for item in items):
            status = "corrected"
    if status == "needs_review" and not any(item.outcome in ("pending", "unresolved", "rejected") for item in items):
        items.append(DisplayItem(action="none", outcome="pending"))
    extra: dict[str, object] = {}
    if status == "stale" and record.get("stale_reason") == "content_changed":
        extra["stale_reason"] = "content_changed"
    elif status == "failed":
        failure_reason = _classify_failure_reason(record, public)
        if failure_reason is not None:
            extra["failure_reason"] = failure_reason
    return ReviewDisplay(status=status, items=items, **extra)


def public_review_display(record: dict, public: dict) -> dict:
    try:
        display = _display(record, public)
    except (ValueError, TypeError, RecursionError):
        # 兼容损坏的旧审计，明确标记异常，不能据此新造通过或已应用记录。
        if public.get("status") == "stale":
            display = ReviewDisplay(
                status="stale",
                items=[DisplayItem(action="none", outcome="unresolved", code="invalid_review_record")],
            )
        else:
            display = ReviewDisplay(
                status="failed",
                items=[],
                failure_reason="record_invalid",
            )
    return display.model_dump(exclude_unset=True)
