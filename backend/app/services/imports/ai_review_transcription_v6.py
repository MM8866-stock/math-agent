"""transcription-v6：安全原文修复，及显式、仅解析正文的延后重生成标记。

v5 的确定性修复/图像身份协议原样复用；新语义只在 v6 生效，不按诊断文字推断归属。
"""
from __future__ import annotations

from copy import deepcopy
from typing import Literal

from pydantic import Field, ValidationError, field_validator

from app.services.imports.ai_review_compact import Evidence
from app.services.imports.ai_review_contract import Decision, Digest, Identifier, ReviewFailure, _Strict, _nonblank
from app.services.imports.ai_review_figure_safety import (
    FigureBindingError, _confirmed_formula_asset_ids, bound_figures, complete_figure_assets,
    extract_formula_decisions, formula_transcription_present_in_candidate,
)
from app.services.imports.ai_review_transcription_v4 import FieldChecks, FieldName, _invalid, _options_safe, _valid_value
from app.services.imports.ai_review_transcription_v5 import (
    SYSTEM_PROMPT as V5_SYSTEM_PROMPT,
    TRANSCRIPTION_V5_CHECK_NAMES, TRANSCRIPTION_V5_SCHEMA,
    AppliedCorrection, RepairOutcome, TranscriptionV5Response, TranscriptionV5Result,
    Unresolved, V5Issue, _explicit_options, _issue_resolved, _project, _target,
    evaluate_transcription_v5_response, resolved_problem_codes as v5_resolved_problem_codes,
    serialize_transcription_v5_result,
)

TRANSCRIPTION_V6_SCHEMA = "question-ai-review-transcription-v6"
TRANSCRIPTION_V6_CHECK_NAMES = TRANSCRIPTION_V5_CHECK_NAMES
SOLUTION_REGENERATION_KEY = "solution_regeneration_required"


class _Scoped(_Strict):
    # 空数组明确表示未知归属，不允许服务端凭关键词补齐。
    affected_fields: list[FieldName] = Field(max_length=7)

    @field_validator("affected_fields")
    @classmethod
    def unique_fields(cls, value: list[FieldName]) -> list[FieldName]:
        if len(value) != len(set(value)):
            raise ValueError("affected_fields must be unique")
        return value


class V6Issue(V5Issue, _Scoped):
    pass


class V6Unresolved(Unresolved, _Scoped):
    pass


class SolutionRegeneration(_Strict):
    field: Literal["solution_text"]
    reason: str = Field(min_length=1, max_length=500)
    evidence: Evidence

    @field_validator("reason")
    @classmethod
    def nonblank_reason(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("solution regeneration reason must not be blank")
        return value


class TranscriptionV6Result(TranscriptionV5Result):
    schema_version: Literal["question-ai-review-transcription-v6"]
    issues: list[V6Issue] = Field(max_length=20)
    unresolved: list[V6Unresolved] = Field(max_length=20)
    solution_regeneration: SolutionRegeneration | None
    confirmed_formula_figure_ids: list[Identifier] = Field(default_factory=list, max_length=50)

    @field_validator("confirmed_formula_figure_ids")
    @classmethod
    def unique_confirmed_formula_ids(cls, value: list[Identifier]) -> list[Identifier]:
        if len(value) != len(set(value)):
            raise ValueError("confirmed_formula_figure_ids must be unique")
        return value


class TranscriptionV6Response(TranscriptionV6Result):
    candidate_id: Identifier
    bundle_hash: Digest
    input_content_hash: Digest
    inspected_image_ids: list[Identifier] = Field(min_length=1)


class V6RepairOutcome(RepairOutcome):
    status: Literal["applied", "unresolved", "blocked", "deferred"]


class MarkerImage(_Strict):
    image_id: Identifier
    sha256: Digest


class SolutionRegenerationMarker(SolutionRegeneration):
    required: Literal[True]
    review_schema: Literal["question-ai-review-transcription-v6"]
    candidate_id: Identifier
    bundle_hash: Digest
    input_content_hash: Digest
    solution_content_hash: Digest
    images: list[MarkerImage] = Field(min_length=1)
    model: dict[str, str | int]


class SavedTranscriptionV6Result(TranscriptionV6Result):
    applied_corrections: list[AppliedCorrection] = Field(max_length=20)
    repair_outcomes: list[V6RepairOutcome] = Field(max_length=40)
    deferred_issues: list[V6Issue] = Field(max_length=20)
    solution_regeneration_required: SolutionRegenerationMarker | None


def _as_v5(response: TranscriptionV6Response) -> TranscriptionV5Response:
    value = response.model_dump(exclude={"solution_regeneration", "confirmed_formula_figure_ids"})
    value["schema_version"] = TRANSCRIPTION_V5_SCHEMA
    for item in [*value["issues"], *value["unresolved"]]:
        item.pop("affected_fields")
    return TranscriptionV5Response.model_validate(value)


def _validate_confirmed_formula_ids(response: TranscriptionV6Response, request: dict) -> list[str]:
    confirmed_ids = list(response.confirmed_formula_figure_ids)
    if not confirmed_ids:
        return []
    # 先保留身份与图片覆盖协议错误优先级，不把覆盖缺失降格为 invalid_response。
    if (response.candidate_id != request["candidate_id"]
            or response.bundle_hash != request["bundle_hash"]
            or response.input_content_hash != request["input_content_hash"]):
        raise ReviewFailure("ai_review_identity_mismatch", "AI 审核结果与当前题目或材料不一致")
    expected = {image["image_id"] for image in request["images"]}
    if not expected or set(response.inspected_image_ids) != expected or len(response.inspected_image_ids) != len(expected):
        raise ReviewFailure("ai_review_image_coverage", "AI 审核未核对全部来源图片")
    source_context = request.get("source_context")
    if not isinstance(source_context, dict) or source_context.get("pipeline_version") != "zjw-question-llm-v1":
        _invalid("仅组卷网来源允许使用 confirmed_formula_figure_ids")
    bundle = request["bundle"]
    assets = bundle.get("figure_assets") or []
    artifact_to_fid = {
        asset.get("artifact_id"): asset.get("figure_id")
        for asset in assets
        if isinstance(asset, dict) and asset.get("artifact_id") and asset.get("figure_id")
    }
    bound_ids: set[str] = set()
    for ref in request["candidate"].get("figures") or []:
        if not isinstance(ref, dict):
            continue
        if isinstance(ref.get("figure_id"), str) and ref["figure_id"]:
            bound_ids.add(ref["figure_id"])
        art = ref.get("artifact_id")
        if isinstance(art, str) and art in artifact_to_fid:
            bound_ids.add(artifact_to_fid[art])
    extract_declared = extract_formula_decisions(bundle)
    confirmed_set = _confirmed_formula_asset_ids(
        bundle, request["images"], source_context, confirmed_content_formula_ids=confirmed_ids,
    )
    for fid in confirmed_ids:
        if fid in bound_ids:
            _invalid(f"已绑定候选配图 {fid} 不得列入 confirmed_formula_figure_ids")
        if fid not in extract_declared:
            _invalid(f"confirmed_formula_figure_ids 中的 {fid} 未在主识别 asset_decisions 中声明为 formula")
        if fid not in confirmed_set:
            _invalid(f"confirmed_formula_figure_ids 中的 {fid} 无法与已核对的 content_asset 来源图唯一对应")
    return confirmed_ids


def _solution_only(item: V6Issue | V6Unresolved) -> bool:
    return (_target(item.field) in {"solution_text", "transcription"}
            and item.affected_fields == ["solution_text"]
            and (not isinstance(item, V6Issue) or not item.resolved_by)
            and (not isinstance(item, V6Unresolved) or item.code in {"source_unreadable", "ambiguous"}))


def _marker(response: TranscriptionV6Response, request: dict) -> dict | None:
    for item in [*response.issues, *response.unresolved]:
        target = _target(item.field)
        if target in FieldChecks.model_fields and item.affected_fields and item.affected_fields != [target]:
            _invalid(f"字段级问题(field='{item.field}') 的 affected_fields 只能为 ['{target}']")
    declaration = response.solution_regeneration
    if declaration is None:
        return None
    ids = declaration.evidence.image_ids
    manifest = {image["image_id"]: image for image in request["images"]}
    if len(ids) != len(set(ids)) or not set(ids).issubset(manifest):
        raise ReviewFailure("ai_review_image_coverage", "AI 审核引用了无效或重复的来源图片")
    pending = [item for item in response.unresolved if item.field == "solution_text"]
    if (not pending or not all(_solution_only(item) for item in pending)
            or any(item.field == "solution_text" for item in response.corrections)
            or response.field_checks.solution_text not in {"missing", "misplaced", "incorrect", "uncertain"}):
        _invalid("solution_regeneration 仅允许在 solution_text 存在 unresolved 且未给 correction 时声明")
    from app.services.questions.content_provenance import field_content_hash

    return SolutionRegenerationMarker.model_validate({
        **declaration.model_dump(), "required": True, "review_schema": TRANSCRIPTION_V6_SCHEMA,
        "candidate_id": request["candidate_id"], "bundle_hash": request["bundle_hash"],
        "input_content_hash": request["input_content_hash"],
        "solution_content_hash": field_content_hash(request["candidate"].get("solution_text")),
        "images": [{"image_id": image_id, "sha256": manifest[image_id]["sha256"]} for image_id in ids],
        "model": deepcopy(request["model"]),
    }).model_dump()


def _confirmed_formula_transcriptions_present(bundle: dict, confirmed_ids: list[str], candidate: dict) -> tuple[bool, list[str]]:
    """每张被确认的 formula content_asset 的转写都必须真实出现在最终正文；否则不自动消解门禁。"""
    declared = extract_formula_decisions(bundle)
    confirmed = set(confirmed_ids)
    missing = [
        figure_id for figure_id, item in declared.items()
        if figure_id in confirmed
        and not formula_transcription_present_in_candidate(item.get("transcription") or "", candidate)
    ]
    return (not missing, missing)


def resolved_problem_codes(result: dict, candidate: dict, corrections: dict, *, bundle: dict, images: list[dict],
                           source_context: dict | None = None) -> set[str]:
    confirmed_ids = result.get("confirmed_formula_figure_ids") or []
    resolved = v5_resolved_problem_codes(
        result, candidate, corrections, bundle=bundle, images=images,
        source_context=source_context, confirmed_content_formula_ids=confirmed_ids,
    )
    if result.get("content_checks", {}).get("source_completeness") != "complete":
        return resolved
    # 新协议允许确证当前显式身份，不逼模型制造 no-op correction；未知域仍是独立门禁。
    try:
        bindings = bound_figures(candidate, bundle, images)
        images_complete = complete_figure_assets(
            bindings, bundle, images, source_context, confirmed_content_formula_ids=confirmed_ids,
        )
    except FigureBindingError:
        images_complete = False
    pending = [*result.get("issues", []), *result.get("unresolved", [])]
    if (images_complete and result.get("field_checks", {}).get("options_json") == "ok" and _explicit_options(candidate)
            and not any(_target(item.get("field", "")) == "options_json"
                        or "options_json" in item.get("affected_fields", [])
                        or (_target(item.get("field", "")) == "transcription" and not item.get("affected_fields"))
                        for item in pending)):
        resolved.update({"option_identity_invalid", "option_labels_incomplete", "option_prefix_unresolved", "option_labels_unresolved"})
    extract_declared = extract_formula_decisions(bundle)
    if extract_declared:
        confirmed_set = _confirmed_formula_asset_ids(
            bundle, images, source_context, confirmed_content_formula_ids=confirmed_ids,
        )
        transcriptions_present, _missing = _confirmed_formula_transcriptions_present(bundle, confirmed_ids, candidate)
        if (
            set(extract_declared).issubset(confirmed_set)
            and transcriptions_present
            and images_complete
            and result.get("content_checks", {}).get("figure_correspondence") in {"matched", "not_applicable"}
            and result.get("field_checks", {}).get("figures") in {"ok", "not_applicable"}
            and not any(
                _target(item.get("field", "")) in {"figures", "figure_correspondence"}
                or "figures" in item.get("affected_fields", [])
                for item in pending
            )
        ):
            resolved.add("content_asset_formula_unconfirmed")
    if result.get(SOLUTION_REGENERATION_KEY):
        resolved.update({"missing_solution", "solution_expected_missing"})
    return resolved


def evaluate_transcription_v6_response(response: TranscriptionV6Response, request: dict, *, blockers: list[str]) -> Decision:
    # v5 保有唯一的身份、真图覆盖、语义闭环、非 no-op、联合配图安全修复实现。
    confirmed_formula_ids = _validate_confirmed_formula_ids(response, request)
    legacy = _as_v5(response)
    base = evaluate_transcription_v5_response(
        legacy, request, blockers=blockers, confirmed_content_formula_ids=confirmed_formula_ids,
    )
    marker = _marker(response, request)
    remaining = [item for item in response.issues if not _issue_resolved(item, base.corrections)]
    deferred = [item for item in remaining if marker and _solution_only(item)]
    blocking = [item for item in remaining if item not in deferred]
    checks = deepcopy(base.checks)
    outcomes = deepcopy(base.result["repair_outcomes"])
    if marker:
        proxy = legacy.model_copy(deep=True)
        proxy.unresolved = [old for old, item in zip(legacy.unresolved, response.unresolved) if not _solution_only(item)]
        proxy.field_checks.solution_text = "ok" if _nonblank(request["candidate"].get("solution_text")) else "not_applicable"
        proxy.source_content.solution = "present" if _nonblank(request["candidate"].get("solution_text")) else "absent"
        # 内容级异常必须由 LLM 在该域显式声明仅影响解析，不能从字段或诊断文字推断。
        transcription = [item for item in [*remaining, *response.unresolved] if _target(item.field) == "transcription"]
        explicit_transcription = bool(transcription) and all(_solution_only(item) for item in transcription)
        if explicit_transcription:
            proxy.content_checks.transcription = "consistent"
        _, _, relaxed = _project(proxy, base.corrections, [item.model_dump() for item in blocking])
        if base.result["content_checks"]["transcription"] != "consistent" and not explicit_transcription:
            # 别处恰有修正也不能把未归属的内容级疑问归给解析。
            for name in ("transcription", "options_and_formulas"):
                relaxed[name] = checks[name]
        for name, check in checks.items():
            if check["status"] != "passed" and relaxed[name]["status"] == "passed":
                check.update(status="deferred", evidence="仅解析正文的未修问题已独立标记，留待后续 AI 重生成；未声称原文已修复")
        deferred_fields = {item.field for item in response.unresolved if _solution_only(item)}
        for item in outcomes:
            if item["status"] == "unresolved" and item["field"] in deferred_fields:
                item["status"] = "deferred"
    for check in checks.values():
        check["evidence"] = check["evidence"].replace("transcription-v5", "transcription-v6")
    dumped = response.model_dump()
    result = {**deepcopy(base.result), "schema_version": TRANSCRIPTION_V6_SCHEMA,
              "unresolved": deepcopy(dumped["unresolved"]), "issues": [item.model_dump() for item in blocking],
              "solution_regeneration": deepcopy(dumped["solution_regeneration"]),
              "repair_outcomes": outcomes, "deferred_issues": [item.model_dump() for item in deferred],
              SOLUTION_REGENERATION_KEY: marker}
    if dumped["confirmed_formula_figure_ids"]:
        # 仅在确有双视觉公式确认时写入该键，保证历史 transcription-v6 审核结果重放比对完全兼容。
        result["confirmed_formula_figure_ids"] = deepcopy(dumped["confirmed_formula_figure_ids"])
    final = {**request["candidate"], **base.corrections}
    resolved = resolved_problem_codes(result, final, base.corrections, bundle=request["bundle"], images=request["images"],
                                      source_context=request.get("source_context"))
    issues = [{"code": item.code, "message": item.message} for item in blocking]

    def problem(code: str, message: str) -> None:
        if not any(item["code"] == code and item["message"] == message for item in issues):
            issues.append({"code": code, "message": message})

    _present, missing_formula_ids = _confirmed_formula_transcriptions_present(
        request["bundle"], result.get("confirmed_formula_figure_ids") or [], final,
    )
    if missing_formula_ids:
        # 双视觉只证明图片是公式；正文是否真的转写进来必须由确定性存在性核验把关。
        problem("ai_review_formula_transcription_missing",
                "AI 审核确认的公式转写未出现在最终正文中：" + "、".join(missing_formula_ids))

    for item in outcomes:
        if item["status"] not in {"applied", "deferred"}:
            problem("ai_review_repair_" + item["status"], item["message"])
    for name, check in checks.items():
        if check["status"] not in {"passed", "deferred"}:
            problem(f"ai_review_{name}", f"AI 图文审核检查 {name} 尚未确认无误")
    for code in blockers:
        if code not in resolved:
            problem("ai_review_structural_gate", f"题目仍有结构或素材问题：{code}")
    if not _nonblank(final.get("stem_text")) or final.get("stem_text") == "（题干未识别）":
        problem("ai_review_missing_stem", "题干字段缺失，不能自动通过")
    for field in ("options_json", "formulas"):
        if not _valid_value(field, final.get(field)):
            problem("ai_review_structural_gate", f"题目仍有无效字段结构：{field}")
    if not _options_safe(final.get("options_json"), final):
        problem("ai_review_structural_gate", "选项结构或配图身份仍需人工核对")
    return Decision("needs_review" if issues else "passed", checks, issues, {}, dumped, result, base.corrections)


def serialize_solution_regeneration_marker(value: object) -> dict | None:
    try:
        marker = SolutionRegenerationMarker.model_validate(value).model_dump()
        from app.services.questions.content_provenance import _REVIEW_MODEL_FIELDS

        ids = marker["evidence"]["image_ids"]
        if (len(ids) != len(set(ids)) or ids != [image["image_id"] for image in marker["images"]]):
            return None
        marker["model"] = {key: val for key, val in marker["model"].items() if key in _REVIEW_MODEL_FIELDS}
        return marker
    except (ValidationError, ValueError, TypeError, RecursionError):
        return None


def serialize_transcription_v6_result(value: object) -> dict | None:
    try:
        result = SavedTranscriptionV6Result.model_validate(value).model_dump()
        legacy = {key: deepcopy(result[key]) for key in TranscriptionV5Result.model_fields}
        legacy["schema_version"] = TRANSCRIPTION_V5_SCHEMA
        for item in [*legacy["issues"], *legacy["unresolved"]]:
            item.pop("affected_fields")
        legacy["applied_corrections"] = result["applied_corrections"]
        legacy["repair_outcomes"] = [{**item, "status": "unresolved" if item["status"] == "deferred" else item["status"]}
                                     for item in result["repair_outcomes"]]
        public = serialize_transcription_v5_result(legacy)
        if public is None:
            return None
        result["corrections"], result["applied_corrections"] = public["corrections"], public["applied_corrections"]
        if result[SOLUTION_REGENERATION_KEY] is not None:
            marker = serialize_solution_regeneration_marker(result[SOLUTION_REGENERATION_KEY])
            if marker is None:
                return None
            result[SOLUTION_REGENERATION_KEY] = marker
        return result
    except (ValidationError, ValueError, TypeError, RecursionError):
        return None


SYSTEM_PROMPT = V5_SYSTEM_PROMPT.replace(TRANSCRIPTION_V5_SCHEMA, TRANSCRIPTION_V6_SCHEMA) + r"""
v6 补充与优先规则（覆盖前文同项）：仍只审核/修复图文转录，本轮绝不解题、生成解析、验算或修改原图数学错误。
每个 issues 和 unresolved 元素必须增加 affected_fields，枚举为七候选字段的不重复数组。字段级问题只填该字段；内容级问题由你对照全部原图明确列出实际受影响字段，归属未知填[]，禁止为了放行而猜归属。source_completeness/figure_correspondence 即使 affected_fields 仅解析也仍阻断；素材/图/未知问题不属于仅解析正文。
新增必填 solution_regeneration，可为 null 或 {"field":"solution_text","reason":"具体未修问题及为何需后续重生成","evidence":E}。仅解析正文无法从原图安全精确修复（不清楚/歧义）时，给 solution_text 的真实异常 field_checks、同字段 unresolved（code=source_unreadable或ambiguous，affected_fields=["solution_text"]）和此声明，不给该字段 correction、不生成内容。不把审核意见写进 solution_text/notes_text。
若仅解析异常同时令 content_checks.transcription 为 needs_correction/uncertain，必须另给 field=transcription、affected_fields=["solution_text"] 的明确 issue；uncertain 还须同域 unresolved。若该内容域另有题干/选项/答案/公式/备注/图/未知问题，逐项明确其真实 affected_fields，不得把整个域虚报为仅解析。
仅当原文可精确转录时仍沿前文给 confirmed correction；不要把所有可修解析一律延后。原文不完整、素材缺失、配图错配不能伪报为仅解析正文问题；对应 unresolved/source/figure 问题照实保留，不能通过标记豁免。
issue、checks 继续如实描述修前状态；solution_regeneration 是请求服务器独立保存的后续重生成标记，不代表你批准、已修复或已生成。本轮不输出任何服务器字段（solution_regeneration_required/deferred_issues/applied_corrections/repair_outcomes/status）。
当前显式选项若已与完整原图一致，直接 options_json=ok，保留原标签，无需为遗留诊断码伪造 no-op correction。旧字符串/key 或无效/不完整身份不得按位置补标签；缺图/未知门禁仍阻断。
常见校验红线（务必逐条遵守）：1) field_checks 仅允许 ok/missing/misplaced/incorrect/uncertain/not_applicable，严禁填 needs_correction（needs_correction 仅用于 content_checks.transcription）。2) 若 source_content.answer/solution/notes 为 present，但候选对应 answer_text/solution_text/notes_text 为空或缺失，则对应 field_checks 必须为 missing（禁止填 ok；如原图【标注】/备注混入解析，须拆出并在 corrections 补 notes_text）。3) 字段级 issues（field 为七字段之一）的 resolved_by 若非空必须严格等于 [field]，affected_fields 只能为 [field]；涉及多字段修复的 issue 请把 field 设为 "transcription"。4) formulas 是可选辅助列表：当原图中的所有数学公式均已准确内嵌转写进 stem_text/options_json/answer_text/solution_text（如 $...$）时，候选 formulas 为 null 或 [] 完全合法，此时 field_checks.formulas 必须填 not_applicable，严禁仅因 formulas 为空而报错（如 formula_field_missing / formula_transcription_incomplete）或要求另造公式列表。
新增可选字段 confirmed_formula_figure_ids（默认 []，不重复的 figure_id 数组）：仅对组卷网来源中 bundle.extract_asset_decisions 已声明 kind="formula" 的 content_asset 生效（图片标签也会标注 extract_decision="formula"）。你必须逐张查看对应真图：只有当你独立视觉确认整张图片纯粹是行内数学符号、字母或纯公式（完全不含几何图形、坐标轴、统计图、表格或示意图）且其内容已准确转写进正文时，才把该 figure_id 列入 confirmed_formula_figure_ids；若该图实际是配图或含图形/表格，严禁列入并如实报告缺图问题。图片标签中标注 asset_kind="formula_asset" 的图同样只是公式资源、不是题目配图。若全部非配图资源均为公式资源或经你确认的纯公式图且无真实配图，figures 与 figure_correspondence 可填 not_applicable。
"""
