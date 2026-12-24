"""整卷复用执行器：按有效块角色从已存 MinerU 版面程序组装字段，保留材料、租约与发布机制。

旧版 confirmed-spans-v1（文本模型整理与单题 MinerU 重解析兜底）已退役，由
`retired_recognition_error` 在执行入口统一拒绝，本模块只执行 confirmed-block-fields-v2。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

from app.models import ImportJob
from app.services.imports.mineru_reuse_content import ReuseUnavailable, extract_content, prepare_layout
from app.services.imports.question_source_bundle_io import read_verified_artifact, source_byte_limit
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION, reuse_extraction_version
from app.services.imports.mineru_reuse_labels import read_label_context, require_bundle_roles
from app.services.imports.stages import extract as e
from app.services.imports.stages.prepare_pdf import ImportStageSuperseded


def _read_layout(db, job):
    outputs = job.stage_outputs
    _, _, pdf = read_verified_artifact(db, job, outputs["preparing_pdf"]["artifact_id"],
        expected_types={"standard_pdf"}, expected_file_types={"standard_pdf"},
        max_bytes=source_byte_limit(), mime_types={"application/pdf"}, magic=(b"%PDF-",))
    _, _, raw = read_verified_artifact(db, job, outputs["regions"]["source_artifact_id"],
        expected_types={"mineru_raw_json"}, expected_file_types={"mineru_raw_json"},
        max_bytes=source_byte_limit(), mime_types={"application/json"})
    prepared = prepare_layout(json.loads(raw), pdf)
    from app.services.imports.question_source_bundle_io import sha256_hex
    if sha256_hex(pdf) != outputs["regions"].get("source_sha256") or prepared.get("artifact_hash") != outputs["regions"].get("artifact_hash"):
        raise ReuseUnavailable("REUSE_LAYOUT_INVALID", "整卷版面与确认原件不一致", recrop=True)
    prepared["label_context"] = read_label_context(db, job, outputs["regions"])
    if set(prepared["by_id"]) != set(prepared["label_context"]["labels"]):
        raise ReuseUnavailable("REUSE_LABEL_INVALID", "块标签未覆盖同源版面", recrop=True)
    for block in prepared["label_context"]["blocks"]:
        original = prepared["by_id"][block["id"]]
        if any(block.get(field) != original.get(field) for field in ("page_no", "rect", "kind")):
            raise ReuseUnavailable("REUSE_LABEL_INVALID", "定位块证据与同源整卷版面不一致", recrop=True)
    return prepared


def _reserve(db, attempt, progress, key, fingerprint, revision, hashes):
    """本题程序组装执行前预占；中断后同一指纹不再重复组装。"""
    job = e._lock_mineru_job(db, attempt)
    if not e._mineru_attempt_current(db, job, attempt, revision=revision, bundle_hashes=hashes,
                                   fingerprints={key: fingerprint}):
        db.rollback()
        raise ImportStageSuperseded("EXTRACT_SUPERSEDED", "材料或执行权已变化", retryable=False)
    states = dict(job.stage_states or {})
    state = dict(states["extracting_questions"])
    questions = dict(state.get("questions") or {})
    saved = dict(questions.get(key) or {})
    operations = dict(saved.get("reuse_operations") or {})
    calls = dict(operations.get(fingerprint) or {})
    if calls.get("block_assembly"):
        db.rollback()
        raise ReuseUnavailable("REUSE_ASSEMBLY_OCCUPIED", "本次程序组装已占用或中断，请人工处理或重新确认裁剪")
    calls["block_assembly"] = {"reserved_at": datetime.now(timezone.utc).isoformat(), "attempt_token": attempt["token"]}
    operations[fingerprint] = calls
    saved.update(reuse_operations=operations, status="running", input_fingerprint=fingerprint, bundle_hash=hashes[key])
    questions[key] = saved
    saved["reuse_status"] = "reusing"
    state.update(questions=questions,
                 attempt_expires_at=(datetime.now(timezone.utc) + timedelta(seconds=e.ATTEMPT_LEASE_SECONDS)).isoformat())
    states["extracting_questions"] = state
    job.stage_states = states
    db.commit()
    progress[key] = saved


def structure(db, job, bundle, content, order):
    if reuse_extraction_version(job.stage_inputs) != BLOCK_FIELDS_VERSION:
        raise ReuseUnavailable("REUSE_VERSION_INVALID", "字段提取版本与冻结策略不一致")
    if content.get("version") != BLOCK_FIELDS_VERSION or content.get("bundle_hash") != bundle.get("bundle_hash"):
        raise ReuseUnavailable("REUSE_VERSION_INVALID", "组装原文与确认材料版本不一致", recrop=True)
    from app.services.imports.block_field_assembly import assemble_fields
    raw = assemble_fields(bundle, content, source_edition=job.stage_inputs.get("source_edition"))
    result = e.validate_visual_result(
        bundle, raw, source_order=order, source_edition=job.stage_inputs.get("source_edition"),
        preserve_source_text=True,
    )
    result["assembly"] = raw["assembly"]
    return result


def assembled_reuse_evidence(content, result, *, reason=None):
    issues = content.get("issues") or []
    notes = [reason] if reason else []
    notes.extend(dict.fromkeys(issue["message"] for issue in issues))
    note = (result.get("assembly") or {}).get("review_note")
    if note:
        notes.append(note)
    if not notes:
        notes.append("按有效块角色程序组装，未调用逐题文本或视觉模型")
    if result["problems"]:
        notes.append("待人工核对：" + "、".join(result["problems"]))
    return {
        "status": "needs_recrop" if any(issue.get("recrop") for issue in issues) else "assembly_review_required" if result["problems"] else "whole_reused",
        "reason": "\n\n".join(notes),
        "code": issues[0]["code"] if issues else result["problems"][0] if result["problems"] else None,
        "extraction_version": BLOCK_FIELDS_VERSION, "source_atoms": content.get("source_atoms", []),
        "content_parts": content["parts"], "content_blocks": content["blocks"],
    }


def placeholder(bundle, order, message, code, recrop=False, *, content=None, source_edition=None):
    # Source-integrity failures have no usable text. If extraction already
    # recovered verified spans, keep their fields even when figure validation or
    # an interrupted assembly prevented normal completion. This is still blocked
    # for review, not a retry of an external request or a fabricated success.
    raw = {"stem_markdown": "（题干未识别）", "options": [], "answer": "", "solution": "", "formulas": [], "figure_refs": [],
           "source_refs": {"stem_markdown": [p["part_id"] for p in bundle["parts"] if p["role"] in {"question", "shared"}], "answer": [], "solution": []},
           "problems": ["missing_stem", "source_crop_incomplete" if recrop else "recognition_failed"]}
    result = e.validate_visual_result(bundle, raw, source_order=order, model_output=False)
    result["assembly"] = {"version": BLOCK_FIELDS_VERSION, "method": "deterministic_block_roles", "model_calls": 0,
                          "field_sources": [], "unassigned_content": [], "issues": []}
    if content is not None and content.get("version") == BLOCK_FIELDS_VERSION and content.get("bundle_hash") == bundle.get("bundle_hash"):
        from app.services.imports.block_field_assembly import assemble_fields
        recovered = assemble_fields(bundle, content, source_edition=source_edition)
        recovered["figure_refs"] = []
        recovered["problems"].append("assembly_validation_failed")
        if bundle.get("figure_assets"):
            recovered["problems"].append("figure_binding_unresolved")
            recovered["assembly"]["unassigned_figures"] = [
                {"figure_id": a["figure_id"], "source_part_id": a["source_part_id"], "reason": "assembly_validation_failed"}
                for a in bundle["figure_assets"]
            ]
        result = e.validate_visual_result(bundle, recovered, source_order=order, source_edition=source_edition, preserve_source_text=True)
        result["assembly"] = recovered["assembly"]
        result["reuse"] = assembled_reuse_evidence(content, result, reason=message)
        recrop = recrop or any(issue.get("recrop") for issue in content.get("issues") or [])
    result["assembly"]["issues"] = [*result["assembly"].get("issues", []), {"code": code, "message": message, "recrop": recrop}]
    result["reuse"] = {**result.get("reuse", {}),
                       "status": "needs_recrop" if recrop else "assembly_failed",
                       "reason": result.get("reuse", {}).get("reason") or message, "code": code, "extraction_version": BLOCK_FIELDS_VERSION}
    return result


def run_reuse_extract(db, job_id):
    current = db.get(ImportJob, job_id)
    if current is None or reuse_extraction_version(current.stage_inputs) != BLOCK_FIELDS_VERSION:
        raise ReuseUnavailable("REUSE_VERSION_INVALID", "字段提取仅支持按有效块角色程序组装")
    attempt = e._claim(db, job_id)
    if attempt is None:
        return
    job = db.get(ImportJob, job_id)
    regions = (job.stage_outputs or {}).get("regions") or {}
    revision = regions.get("revision")
    if regions.get("confirmed_revision") != revision:
        e._fail_mineru(db, attempt, {}, 0, code="REGION_NOT_CONFIRMED", message="裁剪尚未确认", failed_key="", retryable=False)
        return
    index = e._bundle_index(db, regions)
    hashes = {key: digest for key, digest, _ in index}
    progress = dict((job.stage_states.get("extracting_questions") or {}).get("questions") or {})
    count = int((job.stage_states.get("extracting_questions") or {}).get("model_calls") or 0)
    results = []
    skipped_audio: dict[str, str] = {}
    # Bundle integrity failures are not OCR failures. Never submit unverified
    # images or silently publish only a subset of the current confirmed questions.
    bundles = [e._load_confirmed_bundle(db, job, key, digest) for key, digest, _ in index]
    try:
        prepared = _read_layout(db, job)
        preparation_error = None
    except Exception as exc:
        from app.utils.errors import BusinessError
        message = exc.message if isinstance(exc, BusinessError) else e.safe_extract_error(exc)
        prepared, preparation_error = None, ReuseUnavailable("REUSE_LAYOUT_INVALID", message, recrop=True)
    for position, (bundle, (_, digest, order)) in enumerate(zip(bundles, index), 1):
        key = bundle["question_key"]
        fingerprint = e._input_fingerprint(bundle, job.stage_inputs)
        def gate(key=key, fingerprint=fingerprint):
            return e._gate_mineru(db, attempt, revision=revision, bundle_hashes=hashes, fingerprints={key: fingerprint})

        gate()
        if e._verified_english_audio(bundle):
            skipped_audio[key] = fingerprint
            continue
        saved = progress.get(key) or {}
        roles, bundle_error = None, preparation_error
        if not bundle_error:
            try:
                roles = require_bundle_roles(bundle, prepared["label_context"])
            except Exception:
                bundle_error = ReuseUnavailable("REUSE_LABEL_INVALID", "确认后的有效块角色无法核验，请重新确认裁剪", recrop=True)
        if not bundle_error and saved.get("input_fingerprint") == fingerprint and saved.get("result") and saved.get("status") in {"succeeded", "manual_required"}:
            result = {**saved["result"], "source_order": order, "region_revision": revision}
        else:
            reuse_reason, content = None, None
            try:
                if bundle_error:
                    raise bundle_error
                content = extract_content(bundle, prepared, other_bundles=bundles, block_roles=roles)
            except ImportStageSuperseded:
                raise
            except Exception as exc:
                reuse_reason = exc if isinstance(exc, ReuseUnavailable) else ReuseUnavailable("REUSE_UNAVAILABLE", e.safe_extract_error(exc), recrop=True)
            try:
                if reuse_reason:
                    raise reuse_reason
                _reserve(db, attempt, progress, key, fingerprint, revision, hashes)
                result = structure(db, job, bundle, content, order)
                gate()
                result["reuse"] = assembled_reuse_evidence(content, result)
            except ImportStageSuperseded:
                raise
            except Exception as exc:
                gate()
                result = placeholder(bundle, order, e.safe_extract_error(exc), str(getattr(exc, "code", "REUSE_STRUCTURE_FAILED")), getattr(exc, "recrop", False),
                                     content=content, source_edition=job.stage_inputs.get("source_edition"))
            result["input_fingerprint"] = fingerprint
            progress[key] = {**progress.get(key, {}), "status": "manual_required" if result["problems"] else "succeeded", "bundle_hash": digest,
                             "input_fingerprint": fingerprint, "region_revision": revision, "result": e._state_result(result)}
        results.append(result)
        e._record_mineru_progress(db, attempt, progress, position, len(index), count, revision, hashes, fingerprints={key: fingerprint})
    gate()
    e._publish_mineru_candidates(db, attempt, results, revision, hashes, count, 0, skipped_audio=skipped_audio)
