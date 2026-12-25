"""组卷网解析版独立二审的触发条件与可重放裁决。"""

from dataclasses import replace

from app.services.imports.ai_review_adjudication import is_secondary_off
from app.services.imports.ai_review_config import ZJW_RESOLUTION_POLICY, pdf_consistency
from app.services.imports.ai_review_contract import Decision, ReviewFailure, canonical_hash, evaluate_response
from app.services.imports.ai_review_safeguards import (
    evaluate_verification_response, high_risk_repair_reasons, verification_expectations,
)
from app.services.questions.solution_figures import solution_crop_refs, solution_crop_refs_match
from app.services.zjw.solution_figure_detection import (
    SOLUTION_FIGURE_FIELD, SOLUTION_FIGURE_REVIEW_REASON, ZJW_SOLUTION_CROP,
    validate_solution_figure_detection,
)


def reference_policy(request: dict) -> bool:
    return (request.get("source_context") or {}).get("resolution_policy") == ZJW_RESOLUTION_POLICY


def missing_page_evidence(detection: dict) -> bool:
    return detection == {"status": "uncertain", "regions": [], "reason": "missing_page_evidence"}


def verification_reasons(request: dict, decision: Decision) -> list[str]:
    reasons = high_risk_repair_reasons(request["candidate"], decision.corrections)
    if is_secondary_off(request):
        # 独立开关关闭自动二审时，仅保留双模型硬门禁 figure_exclusions 以阻止单方隐藏重复图。
        return ["figure_exclusions"] if "figure_exclusions" in reasons else []
    # OCR 数学关系更正可能仅差一个符号、常数或负号，正文大改阈值不能证明安全。
    # 仅在新 PDF 合同且没有其他二审理由时添加，不影响历史任务和组卷网。
    if not reasons and pdf_consistency(request) and "formulas" in decision.corrections:
        joint = {"stem_text", "answer_text", "solution_text"}.intersection(decision.corrections)
        reasons.append("formula_and_text_modified" if joint else "formula_index_modified")
    if reference_policy(request):
        if decision.corrections and not reasons:
            reasons.append("transcription_modified")
        status = request["bundle"][SOLUTION_FIGURE_FIELD]["status"]
        if status in ("found", "uncertain"):
            reasons.append(f"solution_figure_{status}")
    if decision.status == "needs_review" and not reasons:
        return ["primary_review_uncertain"]
    return reasons


def _invalid() -> ReviewFailure:
    return ReviewFailure("ai_review_post_repair_verify_invalid", "二次审核凭证与当前题目或原解析不一致，请人工核对")


def check_reference_source(request: dict, evidence: dict, source_bundle: dict, final: dict) -> None:
    """重放时不读文件，把送审原图和派生图逐一绑定到当前任务与候选。"""
    bundle = request["bundle"]
    detection = bundle.get(SOLUTION_FIGURE_FIELD)
    if not isinstance(detection, dict) or detection != evidence.get(SOLUTION_FIGURE_FIELD):
        raise _invalid()
    parts = {part["part_id"]: part for part in source_bundle["parts"]}
    manifest = {image["image_id"]: (image["role"], image["sha256"]) for image in request["images"]}
    # 当前图框须与提取时的摘要一致；改框后仍可复用的题干公式凭证不重放此判据。
    materials = evidence["materials"]
    if (bundle.get("bundle_hash") != request["bundle_hash"]
            or len(manifest) != len(request["images"])
            or any(item.get(key) != "selected" for item in (bundle, source_bundle)
                   for key in ("answer_state", "solution_state"))
            or parts.get("answer", {}).get("role") != "answer_solution"
            or materials.get("solution_image_sha256") != parts["answer"]["image_sha256"]
            or materials.get("solution_detection_hash") != canonical_hash(detection)
            or [part["part_id"] for part in bundle["parts"]] != list(parts)
            or any(manifest.get(f"part:{part['part_id']}") != (part["role"], part["image_sha256"])
                   for part in [*parts.values(), *bundle["parts"]])):
        raise _invalid()
    crops = [asset for asset in bundle["figure_assets"] if asset.get("kind") == ZJW_SOLUTION_CROP]
    refs = solution_crop_refs(evidence)
    regions = detection["regions"]
    figures = final.get("figures") or []
    solution_ids = [item["artifact_id"] for item in figures if item.get("role") == "solution"]
    if (len(refs) != len(crops) or len(crops) != len(regions)
            or solution_ids != [item["artifact_id"] for item in crops]
            or not solution_crop_refs_match(evidence, figures)
            or (detection["status"] != "uncertain" and validate_solution_figure_detection(bundle, detection) != detection)
            or (detection["status"] == "uncertain" and (regions or not detection.get("reason")))):
        raise _invalid()
    for ref, crop, region in zip(refs, crops, regions):
        if (region != {"source_part_id": crop["source_part_id"], "rect": crop["rect"]}
                or ref.get("source_sha256") != parts[crop["source_part_id"]]["image_sha256"]
                or any(ref.get(key) != crop[key] for key in ("source_part_id", "artifact_id", "rect", "sha256"))):
            raise _invalid()


_check_source = check_reference_source


def resolve_reference_review(
    request: dict, decision: Decision, *, evidence: dict, source_bundle: dict, blockers: list[str],
    verification: dict, attempts: list[dict], secondary_enabled: bool,
) -> Decision:
    """只认最后一次独立复核的原始响应。保存和读取凭证遵循相同的核销范围。"""
    final = {**request["candidate"], **decision.corrections}
    _check_source(request, evidence, source_bundle, final)
    reasons = verification_reasons(request, decision)
    if not reasons:
        if verification or (attempts and attempts[-1].get("phase") == "verify"):
            raise _invalid()
        return decision
    if (not secondary_enabled or verification.get("triggered") is not True
            or verification.get("verified") is not True or verification.get("reasons") != reasons
            or verification.get("issues") != [] or not attempts
            or attempts[-1].get("phase") != "verify" or attempts[-1].get("status") != "received"):
        raise _invalid()
    wire = decision.response or {}
    fields = wire["fields"]
    expected = verification_expectations(request, final, reasons, primary_fields=fields)
    if not evaluate_verification_response(attempts[-1].get("raw_result"), expected)[0]:
        raise _invalid()
    if decision.status == "passed" or wire["material"] != "complete":
        return decision

    # 定位缺少页级证据不等于原解析缺图。只有二审对着完整原图确认无图才能撤销此项。
    detection = request["bundle"][SOLUTION_FIGURE_FIELD]
    if missing_page_evidence(detection) and SOLUTION_FIGURE_REVIEW_REASON in blockers:
        # 只撤候选定位声明对应的一项，题包若有独立同名门禁仍须保留。
        blockers = blockers.copy()
        blockers.remove(SOLUTION_FIGURE_REVIEW_REASON)
    projected = dict(fields)
    for name, value in fields.items():
        if not isinstance(value, dict) or "problem" not in value:
            continue
        if (name not in {"solution_text", "notes_text"} or value["problem"] != "ambiguous"
                or not str(request["candidate"].get(name) or "").strip()):
            return decision
        # verification_expectations 已要求二审逐一给出对照原解析的非实质差异证据。
        projected[name] = "match"
    reviewed = evaluate_response({**wire, "fields": projected}, request, blockers=blockers)
    if reviewed.status != "passed" or reviewed.corrections != decision.corrections:
        return decision
    # 保留首审原判，重放必须再次取得同一份二审凭证，不能直接信任投影结果。
    return replace(reviewed, response=decision.response)
