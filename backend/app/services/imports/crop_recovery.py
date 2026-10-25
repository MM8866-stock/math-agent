"""Bounded PDF recovery drafts. This is not an accepted locator result.

The source PDF and immutable parser evidence are independently verified. Semantic
uncertainty is kept for the human editor; no automatic owner/field inference runs.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import uuid

from sqlalchemy import select

from app.models import AuditEvent, CandidateStatus, ImportJob, ImportJobStage, ImportJobStatus, Paper, PaperQuestion, ProcessingArtifact, Question, QuestionCandidate
from app.services.imports.layout_config import CROP_PROFILE
from app.services.imports.limits import CROP_DPI, MAX_PDF_PAGES
from app.services.imports.question_crops import CropError, QuestionCropper, render_page_preview
from app.services.imports.question_regions import RegionManifestError, manifest_errors, parse_region_manifest
from app.services.imports.question_source_bundle_io import canonical_json, persist_bytes, read_verified_artifact, source_byte_limit
from app.services.imports.region_review_assets import read_json_artifact
from app.utils.errors import BusinessError, ErrorCode

POLICY = "pdf-draft-v1"
SCHEMA = "crop-review-draft-v1"


# Explicit allowlists keep unknown/programming/storage/security failures blocking.
_RECOVERABLE = {
    "mineru": {"MINERU_NOT_CONFIGURED", "MINERU_TOKEN_EXPIRED", "MINERU_SUBMIT_FAILED", "MINERU_UPLOAD_FAILED",
        "MINERU_REMOTE_FAILED", "MINERU_POLL_TIMEOUT", "MINERU_HTTP_TEMPORARY", "MINERU_HTTP_REJECTED",
        "MINERU_RESPONSE_TOO_LARGE", "MINERU_RESPONSE_INVALID", "MINERU_ARCHIVE_INVALID", "MINERU_ARCHIVE_TRUNCATED",
        "MINERU_SUBMIT_BUDGET", "MINERU_POLL_BUDGET"},
    "locating_questions": {"REGION_LABELS_INVALID", "REGION_LAYOUT_INVALID", "REGION_LAYOUT_EMPTY", "REGION_LAYOUT_BUDGET",
        "REGION_LAYOUT_TOO_LARGE", "REGION_LAYOUT_OUTPUT_TOO_LARGE", "REGION_LAYOUT_TRANSPORT_FAILED", "REGION_CROP_FAILED", "MINERU_LAYOUT_MISSING", "MINERU_LAYOUT_INVALID",
        "MINERU_LAYOUT_PAGE_MISSING", "MODEL_NOT_CONFIGURED", "LLM_SERVICE_UNAVAILABLE", "PARSE_TIMEOUT", "UPSTREAM_TIMEOUT"},
}


def policy_supported(job) -> bool:
    return (job.stage_inputs or {}).get("crop_recovery_policy") in (None, POLICY)


def enabled(job) -> bool:
    return (job.stage_inputs or {}).get("crop_recovery_policy") == POLICY


def is_recovery(job) -> bool:
    regions = (job.stage_outputs or {}).get("regions") or {}
    return isinstance(regions, dict) and "recovery" in regions


def recovery_state(job):
    regions = (job.stage_outputs or {}).get("regions") or {}
    value = regions.get("recovery")
    if not isinstance(value, dict) or value.get("schema_version") != SCHEMA or value.get("policy") != POLICY:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪恢复版本不受支持")
    return regions, value


def workflow(job):
    if not is_recovery(job):
        return None
    regions, _ = recovery_state(job)
    review = (job.stage_outputs or {}).get("question_review") or {}
    phase = "finalized" if review.get("status") in {"finalized", "rejected"} else "manual_content_required" if regions.get("confirmed_revision") else "crop_review"
    return {"phase": phase, "manual_content_required": phase == "manual_content_required"}


def source_pdf(db, job, *, render=True, context=None):
    outputs = (job.stage_outputs or {}).get("preparing_pdf") or {}
    artifact_id = outputs.get("artifact_id")
    if artifact_id is None:
        # Local uploads already have a job-owned standard artifact before preparation.
        file_id = (job.stage_inputs or {}).get("standard_file_id")
        try:
            file_id = uuid.UUID(str(file_id))
        except (ValueError, TypeError, AttributeError):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "恢复缺少可核验 PDF 来源") from None
        artifacts = db.scalars(select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job.id, ProcessingArtifact.artifact_type == "standard_pdf", ProcessingArtifact.file_id == file_id)).all()
        if len(artifacts) != 1:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "恢复 PDF 来源不唯一")
        artifact_id = artifacts[0].id
    artifact, file_rec, content = read_verified_artifact(db, job, artifact_id, expected_types={"standard_pdf"}, expected_file_types={"standard_pdf"},
        max_bytes=source_byte_limit(), mime_types={"application/pdf"}, magic=(b"%PDF-",), context=context)
    if outputs.get("checksum") is not None and outputs["checksum"] != file_rec.sha256:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "恢复 PDF 来源摘要冲突")
    import pymupdf
    pages = []
    try:
        with pymupdf.open(stream=content, filetype="pdf") as document:
            if not document.is_pdf or document.is_encrypted or not 1 <= document.page_count <= MAX_PDF_PAGES:
                raise CropError("PDF 页数或加密状态不在可恢复范围")
            for index, page in enumerate(document, 1):
                if page.rect.is_empty or page.rect.is_infinite:
                    raise CropError("PDF 页面尺寸无效")
                pages.append({"page_no": index, "width": page.rect.width, "height": page.rect.height})
                if render:
                    # Every page must support both the editor preview and the real crop profile.
                    render_page_preview(content, index)
                    from app.services.imports.question_crops import _check_pixels
                    _check_pixels(page.rect, CROP_DPI)
                    pixmap = page.get_pixmap(dpi=CROP_DPI, alpha=False)
                    del pixmap
    except CropError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    except Exception as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "PDF 无法安全渲染，不能创建恢复草稿") from exc
    return content, file_rec.sha256, str(artifact.id), pages


def _json_artifact(db, job, payload, kind):
    content = canonical_json(payload)
    return persist_bytes(db, job, content, suffix=".json", filename=f"{kind}.json", mime="application/json", file_type=kind,
        artifact_type=kind, version=hashlib.sha256(content).hexdigest(), metadata={"schema_version": payload.get("schema_version")}, max_bytes=source_byte_limit())


def layout_inputs(db, job, regions=None):
    regions = regions or recovery_state(job)[0]
    evidence = read_json_artifact(db, job, regions["recovery_evidence_artifact_id"], expected_types={"crop_recovery_evidence"})
    return evidence.get("blocks") or [], evidence.get("labels") or {}


def _digest(regions, manifest, diagnostics):
    return hashlib.sha256(canonical_json({"schema": SCHEMA, "revision": regions["revision"], "source": regions["source_sha256"],
        "source_artifact_id": regions["recovery"]["source_artifact_id"], "evidence": regions["recovery_evidence_artifact_id"],
        "manifest": manifest, "diagnostics": diagnostics})).hexdigest()


def _manifest(db, job, regions):
    return read_json_artifact(db, job, regions["manifest_artifact_id"], expected_types={"question_region_manifest"})


def _ownership(manifest, blocks, labels):
    result = []
    for block in blocks:
        label = labels.get(block["id"]) or {}
        if label.get("owner_type") == "unresolved":
            result.append({"code": "undisposed_block", "severity": "error", "block_id": block["id"], "page_no": block["page_no"], "question_keys": []})
        elif label.get("owner_type") == "excluded" and not str(label.get("reason") or "").strip():
            result.append({"code": "excluded_reason_missing", "severity": "error", "block_id": block["id"], "question_keys": []})
    return result


def recover(db, job_id, identity, *, operation_id, expected_source_sha256, expected_revision=None, expected_evidence_hash=None):
    from app.services.imports.region_review import _assert_job_actor
    job = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    _assert_job_actor(db, job, identity)
    if not policy_supported(job):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪恢复策略版本不受支持")
    request = {"operation_id": str(operation_id), "source_sha256": expected_source_sha256, "revision": expected_revision, "evidence_hash": expected_evidence_hash}
    if is_recovery(job):
        regions, value = recovery_state(job)
        if value.get("request") != request:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "恢复操作已存在，请重新加载")
        if job.cancel_requested or job.status is ImportJobStatus.cancelled:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "任务已取消")
        source_pdf(db, job, render=False)
        return detail(db, job, identity)
    if (job.stage_inputs or {}).get("pipeline_version") != "mineru-region-v1" or job.status is not ImportJobStatus.failed or job.cancel_requested:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前任务不能接管为裁剪草稿")
    regions = (job.stage_outputs or {}).get("regions") or {}
    if regions.get("confirmed_revision") or regions and not regions.get("recovery"):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "已有定位结果，不能覆盖为恢复草稿")
    if expected_revision != regions.get("revision") or expected_evidence_hash != regions.get("evidence_hash"):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪证据已变化")
    publish(db, job, reason_code=job.error_code or "IMPORT_STAGE_FAILED", operation_id=str(operation_id), request=request, expected_sha=expected_source_sha256, identity=identity)
    db.commit()
    return detail(db, job, identity)


def publish(db, job, *, reason_code, operation_id=None, request=None, expected_sha=None, evidence=None, identity=None):
    """Caller holds the job lock and owns the stage token. No commit or external calls."""
    from app.services.imports.region_review_v2 import _reject_published
    if job.cancel_requested or job.status is ImportJobStatus.cancelled:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "任务已取消")
    paper = db.get(Paper, job.paper_id, with_for_update=True, populate_existing=True)
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    _reject_published(db, job)
    existing = (job.stage_outputs or {}).get("regions")
    if existing:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "已有裁剪清单，不能隐式覆盖")
    content, sha, artifact_id, pages = source_pdf(db, job)
    if expected_sha is not None and sha != expected_sha:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "恢复 PDF 来源已变化")
    if evidence is None:
        # Only verified full parser evidence, never PDF native/heuristic semantic extraction.
        from app.services.imports.mineru_layout_adapter import load_mineru_layout, label_leaves, MineruLayoutError
        try:
            adapted = load_mineru_layout(db, job.id, content)
        except MineruLayoutError as exc:
            # Missing parser output is expected after a parser failure; a reference,
            # path or byte-integrity failure in a previously successful parser is not.
            if ((job.stage_states or {}).get("mineru") or {}).get("status") == "succeeded":
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "已保存解析来源无法核验") from exc
            adapted = {}
        evidence = {"blocks": label_leaves(adapted), "projection": {}}
    from app.services.imports.crop_recovery_projection import project_response
    if evidence.get("source_sha256") not in {None, sha}:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "定位恢复证据不属于当前 PDF")
    blocks = evidence.get("blocks") or []
    projection = evidence.get("projection") or project_response(None, blocks)
    labels = projection.get("labels") or project_response(None, blocks)["labels"]
    from app.services.imports.layout_geometry import build_question_regions
    if projection.get("questions"):
        built, _extras = build_question_regions(projection["questions"], projection.get("shared_materials") or [], labels, blocks)
        manifest = parse_region_manifest(built, page_count=len(pages))
    else:
        manifest = parse_region_manifest({"schema_version": "question-regions-v2", "questions": [], "shared_materials": [], "block_overrides": [], "manual_regions": []}, page_count=len(pages))
    persisted = _json_artifact(db, job, {"schema_version": "crop-recovery-evidence-v1", "source_sha256": sha, "blocks": blocks, "labels": labels,
        "issues": projection.get("issues") or [], "response_sha256": evidence.get("response_sha256")}, "crop_recovery_evidence")
    from app.services.imports.crop_recovery_authority import capture
    operation_id = operation_id or str(uuid.uuid4())
    authority = capture(db, job, paper, operation_id)
    recovery = {"schema_version": SCHEMA, "policy": POLICY, "source_mode": "mineru_verified" if blocks else "pdf_only", "reason_code": str(reason_code)[:64],
        "operation_id": operation_id, "authority": authority, "source_sha256": sha, "source_artifact_id": artifact_id,
        "requires_manual_confirmation": True, "manual_content_required": True, "issues": projection.get("issues") or [],
        "conflicting_block_ids": projection.get("conflicting_block_ids") or [], "request": request}
    regions = {"revision": 0, "confirmed_revision": None, "source_sha256": sha, "source_artifact_id": artifact_id, "pages": pages, "page_count": len(pages),
        "recovery": recovery, "recovery_evidence_artifact_id": str(persisted.id), "crops": {}, "draft_bundles": {}, "crop_profile": CROP_PROFILE,
        "original_manifest": manifest, "diagnostics": [], "route": "manual_recovery", "route_reason": str(reason_code)[:64]}
    _assign(db, job, regions, manifest, blocks, labels, content, previous=None)
    now = datetime.now(timezone.utc).isoformat()
    states = deepcopy(job.stage_states or {})
    for stage in ("preparing_pdf", "mineru", "locating_questions", "extracting_questions", "ai_review", "embedding", "deduplicating", "routing"):
        if stage in states:
            states[stage] = {**states[stage], "attempt_token": str(uuid.uuid4()), "attempt_expires_at": None}
    states["awaiting_region_review"] = {"status": "pending", "mode": "manual", "summary": "自动流程未完成，等待人工裁剪审核", "created_at": now}
    job.stage_states = states
    job.status = ImportJobStatus.awaiting_region_review
    job.current_stage = ImportJobStage.awaiting_region_review
    job.finished_at = None
    job.progress = max(job.progress or 0, Decimal("0.4000"))
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.crop_recovery_created",
        actor_role=identity.role.value if identity is not None else "system", actor_user_id=identity.user_id if identity is not None else None,
        import_job_id=job.id, paper_id=job.paper_id,
        evidence={"policy": POLICY, "operation_id": recovery["operation_id"], "reason_code": recovery["reason_code"], "source_sha256": sha}))


def try_automatic(db, job, stage, *, evidence=None):
    if (not enabled(job) or job.status is not ImportJobStatus.failed or stage not in _RECOVERABLE
            or job.cancel_requested or (job.stage_outputs or {}).get("regions")):
        return False
    code = str(job.error_code or "IMPORT_STAGE_FAILED")
    if code not in _RECOVERABLE[stage]:
        return False
    try:
        with db.begin_nested():
            publish(db, job, reason_code=code, evidence=evidence)
        return True
    except (BusinessError, CropError, RegionManifestError):
        return False


def _assign(db, job, regions, manifest, blocks, labels, pdf, *, previous):
    from app.services.imports.stages.layout import _store_json, _store_question
    from app.services.imports.crop_recovery_projection import suggested_fields
    from app.services.imports.manual_source_bundle import build
    from app.services.imports.region_review_v2 import _question_body
    revision = regions["revision"] + 1
    diagnostics = _ownership(manifest, blocks, labels)
    diagnostics.extend({"code": issue["code"], "severity": "error", "block_id": issue["question_key"], "question_keys": [issue["question_key"]]} for issue in manifest_errors(manifest))
    crops, drafts = {}, {}
    old_questions = {q["question_key"]: q for q in (previous or {}).get("questions") or []}
    suggestions = suggested_fields(manifest, labels, blocks)
    with QuestionCropper(pdf, profile=CROP_PROFILE, dpi=CROP_DPI) as cropper:
        for question in manifest["questions"]:
            key = question["question_key"]
            if not question["valid"]:
                continue
            old = old_questions.get(key)
            crop = (regions.get("crops") or {}).get(key)
            same = old and _question_body(old, "", "", CROP_PROFILE, CROP_DPI) == _question_body(question, "", "", CROP_PROFILE, CROP_DPI)
            try:
                if not same or not isinstance(crop, dict) or not crop.get("image_sha256"):
                    rendered, previews = cropper.crop(question["parts"])
                    crop = {**_store_question(db, job, question, rendered, previews, regions["source_sha256"], revision, crop_profile=CROP_PROFILE, dpi=CROP_DPI),
                        "image_sha256": [hashlib.sha256(p).hexdigest() for p in previews]}
                crops[key] = crop
                drafts[key] = build(question, crop, revision=revision, source_sha=regions["source_sha256"], recovery=regions["recovery"], suggestions=suggestions[key])
            except CropError:
                question["valid"] = False
                question["errors"] = [*question.get("errors", []), "crop_render_failed"]
                diagnostics.append({"code": "crop_render_failed", "severity": "error", "block_id": key, "question_keys": [key]})
    artifact = _store_json(db, job, manifest, revision, regions["source_sha256"])
    updated = {**regions, "revision": revision, "manifest_artifact_id": str(artifact.id), "crops": crops, "draft_bundles": drafts,
        "diagnostics": diagnostics, "accepted_warnings": [], "accepted_warning_reasons": {}, "confirmed_revision": None}
    updated["evidence_hash"] = _digest(updated, manifest, diagnostics)
    job.stage_outputs = {**(job.stage_outputs or {}), "regions": updated, "workflow": {"phase": "crop_review", "manual_content_required": False}}


def detail(db, job, identity):
    from app.services.imports.region_review_v2 import _annotate, _required_tokens, _preview_urls, _confirmation
    regions, recovery = recovery_state(job)
    manifest = _manifest(db, job, regions)
    blocks, original = layout_inputs(db, job, regions)
    labels = regions.get("effective_labels") or original
    diagnostics = _annotate(regions["revision"], regions["evidence_hash"], regions["diagnostics"])
    hashes = {key: item["bundle_hash"] for key, item in regions["draft_bundles"].items()}
    safe_recovery = {key: value for key, value in recovery.items() if key not in {"request", "source_artifact_id"}}
    safe_recovery["unassigned_block_ids"] = [b["id"] for b in blocks if (labels.get(b["id"]) or {}).get("owner_type") == "unresolved"]
    return {"job_id": job.id, "schema_version": "question-regions-v2", "pipeline_version": "mineru-region-v1", "revision": regions["revision"],
        "confirmed_revision": regions.get("confirmed_revision"), "evidence_hash": regions["evidence_hash"], "status": job.status.value,
        "route": "manual_recovery", "route_reason": recovery["reason_code"], "crop_profile": CROP_PROFILE, "pages": regions["pages"], "page_count": regions["page_count"],
        "coverage_pages": [p["page_no"] for p in regions["pages"]], "blocks": blocks, "diagnostics": diagnostics, "hard_errors": [d for d in diagnostics if d["severity"] == "error"],
        "warning_tokens": _required_tokens(manifest, diagnostics, regions["revision"], regions["evidence_hash"]), "draft_bundle_hashes": hashes,
        "questions": [{**q, "draft_bundle_hash": hashes.get(q["question_key"]), "preview_urls": _preview_urls(job, regions, q, hashes.get(q["question_key"]))} for q in manifest["questions"]],
        "shared_materials": manifest.get("shared_materials", []), "manual_regions": manifest.get("manual_regions", []), "block_overrides": manifest.get("block_overrides", []),
        "part_evidence": regions.get("part_evidence", []), "errors": manifest_errors(manifest), "low_confidence": [],
        "bundle_confirmation": _confirmation(regions.get("manual_bundles") or {}), "recovery": safe_recovery, "workflow": workflow(job),
        "capabilities": {"create_question": True, "draw_regions": True, "assign_blocks": bool(blocks), "confirm": not regions.get("confirmed_revision"), "manual_content": True}}


def save(db, job, expected_revision, payload, identity):
    from app.services.imports.region_review_v2 import _restore_manual, _recompute
    regions, _ = recovery_state(job)
    if job.cancel_requested or job.status is not ImportJobStatus.awaiting_region_review or regions.get("confirmed_revision"):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "当前恢复草稿不可编辑")
    if regions["revision"] != expected_revision:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪清单已变化")
    from app.services.imports.crop_recovery_authority import assert_current
    db.get(Paper, job.paper_id, with_for_update=True, populate_existing=True)
    assert_current(db, job)
    pdf, sha, artifact_id, _pages = source_pdf(db, job, render=False)
    if sha != regions["source_sha256"] or artifact_id != regions["recovery"]["source_artifact_id"]:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "恢复 PDF 来源已变化")
    try:
        requested = parse_region_manifest(payload, page_count=regions["page_count"])
        blocks, labels = layout_inputs(db, job, regions)
        previous = _manifest(db, job, regions)
        recomputed = _recompute(requested, blocks, labels, regions["page_count"], previous)
        manifest = _restore_manual(recomputed["manifest"], requested)
    except RegionManifestError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    _assign(db, job, {**regions, "effective_labels": recomputed["labels"], "part_evidence": recomputed.get("part_evidence") or []}, manifest, blocks, recomputed["labels"], pdf, previous=previous)
    # Derived geometry diagnostics are authoritative; undisposed blocks remain hard.
    current = job.stage_outputs["regions"]
    diagnostics = [*current["diagnostics"], *recomputed["diagnostics"]]
    current = {**current, "diagnostics": diagnostics}
    current["evidence_hash"] = _digest(current, manifest, diagnostics)
    job.stage_outputs = {**job.stage_outputs, "regions": current}
    db.commit()
    return detail(db, job, identity)


def confirm(db, job, expected_revision, accepted, identity, *, evidence_hash=None, page_reviewed=None, accepted_warning_reasons=None, bundle_hashes=None, confirmation_mode="individual", commit=True):
    from app.services.imports.region_review_v2 import _pages_reviewed, _annotate, _required_tokens, _reasons
    from app.services.imports.manual_source_bundle import read_materials
    regions, _ = recovery_state(job)
    if identity is None or confirmation_mode != "individual":
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "恢复裁剪必须逐页人工确认")
    if job.cancel_requested or job.status is not ImportJobStatus.awaiting_region_review or regions["revision"] != expected_revision or evidence_hash != regions["evidence_hash"]:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪确认依据已变化")
    hashes = {key: b["bundle_hash"] for key, b in regions["draft_bundles"].items()}
    if bundle_hashes != hashes:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料摘要与当前版本不一致")
    from app.services.imports.crop_recovery_authority import assert_current
    db.get(Paper, job.paper_id, with_for_update=True, populate_existing=True)
    assert_current(db, job)
    if regions.get("confirmed_revision") == expected_revision:
        return _confirmed_result(job, regions)
    manifest = _manifest(db, job, regions)
    if not manifest["questions"] or any(not q["valid"] for q in manifest["questions"]) or any(d["severity"] == "error" for d in regions["diagnostics"]):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "仍有未处置内容或无效裁剪")
    if not _pages_reviewed(page_reviewed, regions["pages"]):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "原页覆盖尚未核对")
    diagnostics = _annotate(expected_revision, evidence_hash, regions["diagnostics"])
    required = _required_tokens(manifest, diagnostics, expected_revision, evidence_hash)
    reasons = _reasons(accepted_warning_reasons)
    if not set(required).issubset(accepted):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪警告尚未接受")
    reason_tokens = {issue["token"] for issue in diagnostics if issue.get("severity") == "warning" and issue.get("requires_reason")}
    if any(not reasons.get(token) for token in reason_tokens):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪警告仍缺少人工理由")
    source_pdf(db, job, render=False)
    now = datetime.now(timezone.utc).isoformat()
    pointers = {}
    for key, draft in regions["draft_bundles"].items():
        read_materials(db, job, draft)
        from app.services.imports.manual_source_bundle import digest
        bundle = {**draft, "confirmed_by": str(identity.user_id), "confirmed_at": now}
        bundle["bundle_hash"] = digest(bundle)
        artifact = _json_artifact(db, job, bundle, "manual_question_source_bundle")
        pointers[key] = {"artifact_id": str(artifact.id), "bundle_hash": bundle["bundle_hash"], "region_revision": expected_revision}
        _candidate(db, job, bundle)
    outputs = deepcopy(job.stage_outputs)
    outputs["regions"] = {**regions, "confirmed_revision": expected_revision, "manual_bundles": {"active": True, "confirmed_revision": expected_revision, "questions": pointers},
        "accepted_warnings": required, "accepted_warning_reasons": {token: reasons.get(token, "") for token in required}, "page_review": {"mode": "individual", "pages": [p["page_no"] for p in regions["pages"]]}}
    outputs["workflow"] = {"phase": "manual_content_required", "manual_content_required": True}
    outputs["question_review"] = {"status": "pending"}
    job.stage_outputs = outputs
    job.stage_states = {**job.stage_states, "awaiting_region_review": {"status": "succeeded", "summary": "恢复裁片已逐页人工确认", "finished_at": now}, "question_review": {"status": "pending", "summary": "待人工补录与逐题审核"}}
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.manual_crop_confirmed", actor_role=identity.role.value, actor_user_id=identity.user_id,
        import_job_id=job.id, paper_id=job.paper_id, evidence={"revision": expected_revision, "evidence_hash": evidence_hash, "candidate_count": len(pointers)}))
    if commit:
        db.commit()
    return _confirmed_result(job, job.stage_outputs["regions"])


def _confirmed_result(job, regions):
    return {"confirmed": True, "dispatched": False, "revision": regions["revision"], "evidence_hash": regions["evidence_hash"],
        "workflow": workflow(job), "candidate_count": len((regions.get("manual_bundles") or {}).get("questions") or {})}


def _candidate(db, job, bundle):
    from app.services.questions.source_review import candidate_content_hash
    from app.services.questions.fingerprint import question_fingerprint
    fields = bundle["suggested_fields"]
    problems = [] if fields["stem_text"].strip() else ["missing_stem"]
    candidate = QuestionCandidate(import_job_id=job.id, source_order=bundle["source_order"], question_no=bundle.get("question_no"),
        page_range={"pages": [p["page_no"] for p in bundle["parts"]]}, question_type="unknown", stem_text=fields["stem_text"], options_json=fields.get("options_json"),
        answer_text=fields.get("answer_text"), solution_text=fields.get("solution_text"), notes_text=fields.get("notes_text"), hard_gate_failed=bool(problems),
        status=CandidateStatus.review_required, confidence=Decimal("0.4000"), split_evidence={},
        content_fingerprint=question_fingerprint({"question_type": "unknown", "stem_text": fields["stem_text"], "options_json": fields.get("options_json"), "formulas": None}))
    db.add(candidate)
    db.flush()
    refs = {field: [] for field in ("stem_markdown", "options", "answer", "solution", "formulas")}
    for segment in fields["source_segments"]:
        field = {"stem": "stem_markdown", "option": "options"}.get(segment["field"], segment["field"])
        if field in refs and segment["part_id"] not in refs[field]:
            refs[field].append(segment["part_id"])
    candidate.split_evidence = {"pipeline_version": "mineru-region-v1", "source_type": "pdf_manual", "question_key": bundle["question_key"], "bundle_hash": bundle["bundle_hash"],
        "region_revision": bundle["region_revision"], "bound_region_revision": bundle["region_revision"], "requires_human_review": True, "manual_content_required": bool(problems),
        "source_refs": refs, "source_segments": fields["source_segments"], "part_refs": bundle["parts"], "materials": {"crop_pdf_sha256": bundle["crop_pdf_sha256"], "image_sha256": [p["image_sha256"] for p in bundle["parts"]]},
        "problems": problems, "content_hash": candidate_content_hash(question_type="unknown", stem_text=candidate.stem_text, options_json=candidate.options_json,
            answer_text=candidate.answer_text, solution_text=candidate.solution_text, notes_text=candidate.notes_text, formulas=None, figures=None)}


def reopen(db, job, expected_revision, identity):
    from app.services.questions.source_review import _tombstone_order, is_active_candidate
    regions, _ = recovery_state(job)
    if regions["revision"] != expected_revision or job.cancel_requested or job.status is ImportJobStatus.cancelled:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪版本已变化或任务已取消")
    paper = db.get(Paper, job.paper_id, with_for_update=True, populate_existing=True)
    if (paper is None or paper.current_result_job_id == job.id
            or db.scalar(select(PaperQuestion.id).where(PaperQuestion.linked_by_job_id == job.id).limit(1)) is not None
            or db.scalar(select(Question.id).where(Question.created_by_job_id == job.id).limit(1)) is not None):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "已登记正式题目的恢复结果不能重开")
    from app.services.imports.crop_recovery_authority import assert_current
    assert_current(db, job)
    candidates = db.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id).with_for_update()).all()
    used = {int(candidate.source_order) for candidate in candidates}
    for candidate in candidates:
        if not is_active_candidate(candidate):
            continue
        evidence = {**(candidate.split_evidence or {}), "superseded": True, "superseded_reason": "region_review_reopened"}
        for key in ("human_approval", "system_approval"):
            evidence.pop(key, None)
        candidate.split_evidence = evidence
        evidence["history_source_order"] = candidate.source_order
        candidate.source_order = _tombstone_order(used)
        candidate.status = CandidateStatus.superseded
        candidate.duplicate_of_question_id = None
        candidate.reviewed_by = None
        candidate.reviewed_at = None
    states = deepcopy(job.stage_states)
    for stage in ("extracting_questions", "ai_review", "embedding", "deduplicating", "routing"):
        states[stage] = {**states.get(stage, {}), "attempt_token": str(uuid.uuid4()), "status": "superseded", "applicable": False, "attempt_expires_at": None}
    states["awaiting_region_review"] = {"status": "pending", "mode": "manual"}
    job.stage_states = states
    job.stage_outputs = {**job.stage_outputs, "regions": {**regions, "confirmed_revision": None, "manual_bundles": {"active": False}},
        "workflow": {"phase": "crop_review", "manual_content_required": False}, "question_review": {"status": "pending"}}
    job.status = ImportJobStatus.awaiting_region_review
    job.current_stage = ImportJobStage.awaiting_region_review
    db.commit()
    return detail(db, job, identity)
