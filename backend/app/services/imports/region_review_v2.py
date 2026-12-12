"""mineru-region-v1 的第一次人工审核。

保存重算有效区域并只重裁变化题。确认才冻结材料包。重开撤销确认和识别租约，
不删除 MinerU 缓存，也不改原始解析证据。
"""

from __future__ import annotations

from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6

import hashlib
import inspect
import json
import uuid
from copy import deepcopy
from datetime import datetime, timezone

from sqlalchemy import select

from app.models import AuditEvent, ImportJobStage, ImportJobStatus, Paper, PaperQuestion, QuestionCandidate
from app.services.imports.ai_review_config import ai_review_enabled
from app.services.imports.layout_config import CROP_PROFILE
from app.services.imports.layout_evidence import recompute_effective_regions
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION, block_fields_enabled
from app.services.imports.mineru_reuse_labels import read_label_context, question_block_roles, require_bundle_roles
from app.services.imports.limits import CROP_DPI
from app.services.imports.question_crops import CropError, QuestionCropper
from app.services.imports.question_regions import (
    SCHEMA_VERSION_V2,
    RegionManifestError,
    manifest_errors,
    parse_region_manifest,
)
from app.services.imports.question_source_bundle import (
    build_draft_bundle,
    build_figure_assets,
    confirm_question_source_bundles,
    load_confirmed_bundle,
    _load_confirmed_document,
    reopen_question_source_bundles,
)
from app.services.imports.question_source_bundle_io import (
    prefetch_artifacts,
    current_dependency_ids,
    current_mineru_artifact_hash,
    current_source_sha256,
    sha256_hex,
)
from app.services.imports.recognition import MODE_VISION, PIPELINE_MINERU_REGION, extraction_purpose, frozen_binding_reason, retired_recognition_error
from app.services.imports.review_mode import RULES_POLICY, automatic_review_enabled
from app.services.imports.region_review_assets import (
    bundle_figure as figure_record,
    bundle_part,
    crop_pdf_bytes,
    figure_is_unique,
    preview_bytes,
    read_job_bytes,
    read_json_artifact,
    resource_url,
)
from app.services.imports.stages.layout import _page_count, _read_standard_pdf, _store_json, _store_question
from app.utils.errors import BusinessError, ErrorCode

_ROLE_RANK = {"material": 0, "shared": 0, "question": 1, "continuation": 2, "figure": 3, "table": 4, "answer": 5, "solution": 6}
_BUNDLE_SOURCE = {"blocks": "block", "block": "block", "manual_region": "manual", "manual_override": "manual", "shared_material": "block"}
_STATUS_MAP = {"linked": "selected", "source_absent": "source_absent", "not_selected": "not_selected", "unresolved": "unknown"}
_PUBLISHED = "已正式发布或已建立正式关联的候选不能重开裁剪，请显式重新处理"
_ISSUE_KEYS = ("code", "severity", "block_id", "page_no", "rect", "question_keys")


def _needs_block_roles(stage_inputs: dict | None) -> bool:
    from app.services.imports.layout_graphic_semantics import LABEL_SCHEMA_VERSION_V5
    frozen = stage_inputs or {}
    return block_fields_enabled(frozen) or (frozen.get("layout_config") or {}).get("label_schema_version") in {LABEL_SCHEMA_VERSION_V5, LABEL_SCHEMA_VERSION_V6}


def is_mineru_region(job) -> bool:
    """判断任务是否使用 MinerU 区域流水线。"""
    return (getattr(job, "stage_inputs", None) or {}).get("pipeline_version") == PIPELINE_MINERU_REGION


def region_detail(db, job, identity) -> dict:
    """返回新版裁剪审核详情：题目、材料摘要、诊断与低置信提示。"""
    from app.services.imports import crop_recovery
    if crop_recovery.is_recovery(job):
        return crop_recovery.detail(db, job, identity)
    regions = _regions(job)
    manifest = _stored_manifest(db, job, regions)
    pages = _pages(regions, manifest)
    blocks, _labels = _layout_inputs(db, job, regions)
    plain = _issue_list(regions.get("diagnostics"))
    evidence = _evidence_hash(db, job, regions, manifest, plain)
    diagnostics = _annotate(regions.get("revision"), evidence, plain)
    drafts = regions.get("draft_bundles") if isinstance(regions.get("draft_bundles"), dict) else {}
    questions = []
    hashes = {}
    for question in manifest.get("questions") or []:
        key = question["question_key"]
        draft = drafts.get(key) if isinstance(drafts.get(key), dict) else None
        digest = draft.get("bundle_hash") if draft else None
        hashes[key] = digest
        questions.append({
            **question,
            "reviewed": question.get("reviewed") is True,
            "draft_bundle_hash": digest,
            "preview_urls": _preview_urls(job, regions, question, digest),
            "pdf_url": resource_url(job.id, key, "pdf", "", digest, regions["revision"]) if digest else None,
        })
    bundles = regions.get("bundles") if isinstance(regions.get("bundles"), dict) else {}
    return {
        "job_id": job.id,
        "schema_version": SCHEMA_VERSION_V2,
        "pipeline_version": PIPELINE_MINERU_REGION,
        "revision": regions["revision"],
        "confirmed_revision": regions.get("confirmed_revision"),
        "evidence_hash": evidence,
        "recognition_mode": (job.stage_inputs or {}).get("recognition_mode"),
        "recognition_strategy": (job.stage_inputs or {}).get("recognition_strategy"),
        "review_policy": (job.stage_inputs or {}).get("review_policy"),
        "review_mode": (job.stage_inputs or {}).get("review_mode"),
        "reuse_policy": (job.stage_inputs or {}).get("reuse_policy"),
        "reuse_extraction_version": (job.stage_inputs or {}).get("reuse_extraction_version"),
        "status": job.status.value,
        "route": regions.get("route"),
        "route_reason": regions.get("route_reason"),
        "route_note": regions.get("route_note"),
        "crop_profile": regions.get("crop_profile") or CROP_PROFILE,
        "page_count": regions.get("page_count") or len(pages),
        "pages": pages,
        "coverage_pages": [item["page_no"] for item in pages],
        "blocks": blocks,
        "layout_stats": regions.get("layout_stats", {}),
        "diagnostics": diagnostics,
        "hard_errors": [item for item in diagnostics if item.get("severity") == "error"],
        "warning_tokens": _required_tokens(manifest, diagnostics, regions.get("revision"), evidence),
        "questions": questions,
        "shared_materials": manifest.get("shared_materials") or regions.get("shared_materials") or [],
        "manual_regions": manifest.get("manual_regions") or regions.get("manual_regions") or [],
        "block_overrides": manifest.get("block_overrides") or regions.get("block_overrides") or [],
        "part_evidence": regions.get("part_evidence") or [],
        "draft_bundle_hashes": hashes,
        "bundle_confirmation": _confirmation(bundles),
        "errors": manifest_errors(manifest),
        "low_confidence": _low_tokens(manifest, regions.get("revision"), evidence),
    }

def bootstrap_drafts(db, job, pdf_bytes: bytes) -> None:
    """定位发布成功后立刻按已裁件生成逐题材料草稿。

    第一次审核必须能看到材料摘要，不能等一次无改动保存。这里复用刚裁好的逐题
    PDF/PNG：只读取已存预览文件算 PNG 摘要，写回对应 crop 但不重裁、不加修订号，
    也不确认；第一次不改区域直接保存要靠这份摘要判定裁剪件可复用。
    硬错误或无效题不生成假草稿，等人工改好后再由保存重建。
    """

    regions = (job.stage_outputs or {}).get("regions")
    if not is_mineru_region(job) or not isinstance(regions, dict):
        return
    if regions.get("revision") != 1 or regions.get("confirmed_revision") or regions.get("draft_bundles"):
        return
    crops = regions.get("crops") if isinstance(regions.get("crops"), dict) else {}
    if not crops:
        return
    diagnostics = _issue_list(regions.get("diagnostics"))
    if _unscoped_hard(diagnostics):
        return
    blocked = {
        key
        for issue in diagnostics
        if issue.get("severity") == "error"
        for key in issue.get("question_keys") or []
    }
    manifest = _stored_manifest(db, job, regions)
    rendered = {
        question["question_key"]
        for question in manifest["questions"]
        if question.get("valid") and question["question_key"] in crops and question["question_key"] not in blocked
    }
    if not rendered:
        return
    profile = regions.get("crop_profile") or CROP_PROFILE
    dpi = int((regions.get("layout_config") or {}).get("crop_dpi") or CROP_DPI)
    revision = int(regions["revision"])
    prepared = {key: {**crops[key], "image_sha256": _crop_image_shas(db, job, crops[key])} for key in rendered}
    drafts = _build_drafts(
        db, job, manifest, prepared, revision, regions.get("source_sha256"), profile, dpi,
        pdf_bytes, regions.get("block_evidence") or [], rendered,
    )
    if _needs_block_roles(job.stage_inputs):
        context = read_label_context(db, job, regions)
        drafts = _bind_draft_roles(drafts, manifest, context["labels"])
    # 读产物摘要会触发自动 flush：草稿必须换成新对象写回。原地改已提交的那份不会
    # 再进 UPDATE，提交后草稿就没了。
    # PNG 摘要随草稿一起落回 crops：顺序与 preview_artifact_ids 对齐，缺了第一次
    # 无改动保存就把每道有效题当变化题重裁一遍。
    job.stage_outputs = {
        **(job.stage_outputs or {}),
        "regions": {**regions, "crops": {**crops, **prepared}, "draft_bundles": drafts},
    }


def save_regions(db, job, expected_revision: int, payload: dict, identity) -> dict:
    """保存 v2 裁剪清单并重建裁剪与诊断，要求显式使用 question-regions-v2。"""
    db.refresh(job)
    if retired := retired_recognition_error(job.stage_inputs):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, retired)
    from app.services.imports import crop_recovery
    if crop_recovery.is_recovery(job):
        return crop_recovery.save(db, job, expected_revision, payload, identity)
    regions = _require_revision(job, expected_revision)
    if job.status is not ImportJobStatus.awaiting_region_review:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前任务不能修改裁剪")
    pdf_bytes, source_sha = _source_pdf(db, job, regions)
    page_count = _page_count(pdf_bytes)
    if payload.get("schema_version") != SCHEMA_VERSION_V2:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "新版裁剪必须显式使用 question-regions-v2")
    # manual_role 只从可信的已存修订派生，客户端不能新造或删除该证据。
    payload = {**payload}
    for field in ("questions", "shared_materials"):
        if isinstance(payload.get(field), list):
            payload[field] = [
                {**owner, "parts": [
                    {key: value for key, value in part.items() if key != "manual_role"}
                    if isinstance(part, dict) else part for part in owner["parts"]
                ]}
                if isinstance(owner, dict) and isinstance(owner.get("parts"), list) else owner
                for owner in payload[field]
            ]
    try:
        requested = parse_region_manifest(payload, page_count=page_count)
    except RegionManifestError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    if not requested["questions"]:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪清单至少需要一道题")
    previous = _stored_manifest(db, job, regions)
    blocks, labels = _layout_inputs(db, job, regions)
    try:
        recomputed = _recompute(requested, blocks, labels, page_count, previous)
    except RegionManifestError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    manifest = _restore_manual(recomputed["manifest"], requested)
    diagnostics = [
        *(recomputed.get("diagnostics") or []),
        *_source_layout_issues(regions, previous, blocks, labels, page_count, recomputed),
        *_owner_diagnostics(manifest, blocks),
    ]
    for issue in diagnostics:
        if issue.get("severity") == "error":
            for question in manifest["questions"]:
                if not issue.get("question_keys") or question["question_key"] in issue["question_keys"]:
                    if issue["code"] not in question["errors"]:
                        question["errors"].append(issue["code"])
                    question["valid"] = False
    manifest["errors"] = manifest_errors(manifest)
    _assign(db, job, regions, manifest, diagnostics, recomputed, source_sha, pdf_bytes, previous)
    db.commit()
    return region_detail(db, job, identity)


def confirm_regions(
    db,
    job,
    expected_revision: int,
    accepted: list[str],
    identity,
    *,
    evidence_hash: str | None = None,
    page_reviewed: bool | list[int] | None = None,
    accepted_warning_reasons: dict | list | None = None,
    bundle_hashes: dict | None = None,
    confirmation_mode: str = "individual",
    commit: bool = True,
) -> dict:
    """确认裁剪：校验证据摘要、原页覆盖与警告处置后推进逐题识别。"""
    db.refresh(job)
    from app.services.imports import crop_recovery
    if crop_recovery.is_recovery(job):
        return crop_recovery.confirm(db, job, expected_revision, accepted, identity, evidence_hash=evidence_hash,
            page_reviewed=page_reviewed, accepted_warning_reasons=accepted_warning_reasons, bundle_hashes=bundle_hashes,
            confirmation_mode=confirmation_mode, commit=commit)
    if confirmation_mode not in {"individual", "bulk", "system"}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪确认方式无效")
    if confirmation_mode == "system" and (identity is not None or not automatic_review_enabled(job)):
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "当前任务未开启规则自动审核")
    regions = _regions(job)
    if _already_confirmed(job, regions, expected_revision, evidence_hash):
        if commit:
            db.commit()
        return {"confirmed": True, "dispatched": False, "revision": expected_revision}
    if job.status is not ImportJobStatus.awaiting_region_review:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前任务不在裁剪确认阶段")
    if retired := retired_recognition_error(job.stage_inputs):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, retired)
    if regions.get("revision") != expected_revision:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪清单不是最新修订")
    manifest = _stored_manifest(db, job, regions)
    plain = _issue_list(regions.get("diagnostics"))
    current_hash = _evidence_hash(db, job, regions, manifest, plain)
    diagnostics = _annotate(regions.get("revision"), current_hash, plain)
    if evidence_hash != current_hash:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "证据摘要与当前修订不一致")
    if confirmation_mode == "individual" and not _pages_reviewed(page_reviewed, _pages(regions, manifest)):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "原页覆盖尚未核对")
    hard = [item for item in diagnostics if item.get("severity") == "error"]
    invalid = manifest.get("valid") is False or bool(manifest_errors(manifest)) or not manifest.get("questions")
    invalid = invalid or any(not question.get("valid") for question in manifest["questions"])
    if hard or invalid:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "仍有无效裁剪区域或未处置的硬错误")
    reasons = _reasons(accepted_warning_reasons)
    required = _required_tokens(manifest, diagnostics, regions.get("revision"), current_hash)
    if confirmation_mode == "system" and required:
        if not ai_review_enabled(job.stage_inputs):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪有待确认警告，已转人工审核")
        reasons = {token: "自动策略默认接受" for token in required}
    if confirmation_mode != "system" and not set(required).issubset(set(accepted)):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪警告尚未接受")
    if not block_fields_enabled(job.stage_inputs):
        reason = frozen_binding_reason(
            db,
            (job.stage_inputs or {}).get("extract_binding"),
            purpose=extraction_purpose(job.stage_inputs or {}),
            images=(job.stage_inputs or {}).get("recognition_mode") == MODE_VISION,
        )
        if reason:
            raise BusinessError(ErrorCode.RECOGNITION_MODEL_UNAVAILABLE, reason)
    try:
        drafts = _sealed_drafts(db, job, regions, manifest)
        claimed = bundle_hashes or {item["question_key"]: item["bundle_hash"] for item in drafts}
        if claimed != {item["question_key"]: item["bundle_hash"] for item in drafts}:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料摘要与确认版本不一致")
        _verify_drafts(db, job, drafts)
        confirm_question_source_bundles(
            db,
            job,
            drafts,
            confirmed_by="system:rules-v1" if confirmation_mode == "system" else str(identity.user_id),
            confirmed_at=datetime.now(timezone.utc).isoformat(),
        )
        stored = _regions(job)
        outputs = dict(job.stage_outputs or {})
        outputs["regions"] = {
            **stored,
            "accepted_warnings": sorted(required),
            "accepted_warning_reasons": {token: reasons.get(token, "") for token in required},
            "evidence_hash": current_hash,
            "page_review": {
                "mode": confirmation_mode,
                "coverage_reviewed": confirmation_mode == "individual",
                "pages": [item["page_no"] for item in _pages(stored, manifest)] if confirmation_mode == "individual" else [],
            },
        }
        job.stage_outputs = outputs
        job.status = ImportJobStatus.queued
        job.current_stage = ImportJobStage.extracting_questions
        job.error_code = None
        job.error_detail = None
        now = datetime.now(timezone.utc).isoformat()
        states = dict(job.stage_states or {})
        states["awaiting_region_review"] = {
            "status": "succeeded", "finished_at": now, "mode": confirmation_mode,
            "summary": "系统规则审核：裁剪已通过" if confirmation_mode == "system" else "整卷裁剪已确认" if confirmation_mode == "bulk" else "裁剪已逐页确认",
        }
        job.stage_states = states
        db.add(AuditEvent(
            entity_type="import_job", entity_id=job.id, action="import.regions_confirmed",
            actor_role="system" if confirmation_mode == "system" else identity.role.value,
            actor_user_id=None if confirmation_mode == "system" else identity.user_id,
            import_job_id=job.id, paper_id=job.paper_id,
            evidence={"mode": confirmation_mode, "revision": expected_revision, "evidence_hash": current_hash},
        ))
        if commit:
            db.commit()
    except BusinessError:
        if commit:
            db.rollback()
        raise
    return {"confirmed": True, "dispatched": True, "revision": expected_revision, "evidence_hash": current_hash}


def auto_confirm_regions(db, job) -> bool:
    """定位事务内执行规则确认；失败只转人工，不伪造用户逐页查看记录。"""
    if not automatic_review_enabled(job):
        return False
    try:
        with db.begin_nested():
            regions = _regions(job)
            manifest = _stored_manifest(db, job, regions)
            plain = _issue_list(regions.get("diagnostics"))
            evidence = _evidence_hash(db, job, regions, manifest, plain)
            confirm_regions(
                db, job, regions["revision"], [], None,
                evidence_hash=evidence, confirmation_mode="system", commit=False,
            )
    except BusinessError as exc:
        states = dict(job.stage_states or {})
        states["awaiting_region_review"] = {
            "status": "pending", "mode": "system", "policy": RULES_POLICY,
            "summary": "规则校验未通过，已转人工裁剪审核",
            "error_code": exc.code.value,
        }
        job.stage_states = states
        db.add(AuditEvent(
            entity_type="import_job", entity_id=job.id, action="import.region_auto_review_deferred",
            actor_role="system", import_job_id=job.id, paper_id=job.paper_id,
            evidence={"policy": RULES_POLICY, "code": exc.code.value},
        ))
        return False
    return True


def reopen_regions(db, job, expected_revision: int, identity) -> dict:
    """重开已确认的裁剪审核，废弃逐题识别结果并回到裁剪阶段。"""
    db.refresh(job)
    if retired := retired_recognition_error(job.stage_inputs):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, retired)
    from app.services.imports import crop_recovery
    if crop_recovery.is_recovery(job):
        return crop_recovery.reopen(db, job, expected_revision, identity)
    _require_revision(job, expected_revision)
    if job.status is ImportJobStatus.cancelled:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "已取消的任务不能重开裁剪")
    _reject_published(db, job)
    reopen_question_source_bundles(db, job)
    from app.services.imports.ai_review_recovery import handoff_review_only_for_recrop
    handoff_review_only_for_recrop(db, job, identity)
    states = dict(job.stage_states or {})
    previous = dict(states.get("extracting_questions") or {})
    # 下游只按 attempt_token 核对执行权：重开必须换掉令牌，已领取的执行才不能
    # 凭原令牌把任务写回 succeeded。可复用的识别缓存与向量结论保持原样。
    states["extracting_questions"] = {
        "status": "superseded",
        "applicable": False,
        "attempt_token": str(uuid.uuid4()),
        "attempt_expires_at": None,
        "questions": previous.get("questions") if isinstance(previous.get("questions"), dict) else {},
        "superseded_reason": "region_review_reopened",
    }
    downstream = ["embedding", "deduplicating", "routing"]
    if "ai_review" in (job.stage_inputs or {}):
        downstream.insert(0, "ai_review")
        _invalidate_ai_reviews_for_recrop(db, job)
    for name in downstream:
        states[name] = {
            **dict(states.get(name) or {}),
            "status": "superseded",
            "applicable": False,
            "attempt_token": str(uuid.uuid4()),
            "attempt_owner": None,
            "attempt_expires_at": None,
            "superseded_reason": "region_review_reopened",
        }
    job.stage_states = states
    _reopen_question_review(job)
    job.status = ImportJobStatus.awaiting_region_review
    job.current_stage = ImportJobStage.awaiting_region_review
    job.error_code = None
    job.error_detail = None
    db.commit()
    return region_detail(db, job, identity)


def _invalidate_ai_reviews_for_recrop(db, job) -> None:
    """撤销裁剪材料上的 AI 结论，不把重裁错误标记成人工正文编辑。"""
    from app.services.questions.source_review import is_active_candidate

    candidates = db.scalars(
        select(QuestionCandidate)
        .where(QuestionCandidate.import_job_id == job.id)
        .order_by(QuestionCandidate.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    for candidate in candidates:
        if not is_active_candidate(candidate):
            continue
        evidence = deepcopy(candidate.split_evidence or {})
        review = evidence.get("ai_review")
        if not isinstance(review, dict):
            continue
        review["status"] = "stale"
        review["stale_reason"] = "region_review_reopened"
        review["issues"] = [{
            "code": "ai_review_recrop_required",
            "message": "裁剪已重开，原 AI 审核结论失效，需按新材料重新审核",
        }]
        for key in ("human_approval", "system_approval", "published_question_id"):
            evidence.pop(key, None)
        candidate.split_evidence = evidence
        candidate.reviewed_by = None
        candidate.reviewed_at = None
        candidate.embedding_status = "stale"
        # Recrop invalidates review material, not vector content: retain its trace.
        from app.services.questions.embeddings import ensure_embedding_trace

        ensure_embedding_trace(candidate)


def _reopen_question_review(job) -> None:
    """重开让第二次审核重新可做：终态必须先回到明确的待审状态。

    rejected/finalized 是终态，审核范围与可见性都按它们排除本任务；重新识别和
    分流出的新候选都是 review_required，不回到待审就谁也审核不了。已正式发布的
    任务由 _reject_published 在更早处拒绝重开，轮不到这里。
    """

    outputs = dict(job.stage_outputs or {})
    review = outputs.get("question_review")
    if isinstance(review, dict) and review.get("status") in {"finalized", "rejected"}:
        outputs["question_review"] = {"status": "pending"}
        job.stage_outputs = outputs
    states = dict(job.stage_states or {})
    review_state = states.get("question_review")
    if isinstance(review_state, dict) and review_state.get("status") in {"finalized", "rejected"}:
        states["question_review"] = {"status": "pending"}
        job.stage_states = states


def question_preview(db, job, question_key: str, part: int, *, revision: int | None, bundle_hash: str | None) -> bytes:
    """按题号与片段序号返回裁剪预览图。"""
    regions = _regions(job)
    draft = (regions.get("draft_bundles") or {}).get(question_key)
    if bundle_hash is not None and (not isinstance(draft, dict) or draft.get("bundle_hash") != bundle_hash):
        confirmed = _confirmed_or_none(db, job, question_key, bundle_hash)
        if confirmed is None:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪预览与材料摘要不一致")
    crop = (regions.get("crops") or {}).get(question_key)
    if not isinstance(crop, dict):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "题目裁剪不存在")
    ids = crop.get("preview_artifact_ids") or []
    if part < 0 or part >= len(ids):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪片段不存在")
    return preview_bytes(db, job, ids[part], revision=revision, current_revision=regions.get("revision"))


def bundle_pdf(db, job, question_key: str, *, bundle_hash: str, revision: int | None, context=None) -> bytes:
    """下载指定题目的裁剪 PDF 材料。"""
    bundle = _authorized_bundle(db, job, question_key, bundle_hash, revision, context=context)
    return crop_pdf_bytes(
        db, job, bundle["crop_pdf_artifact_id"], revision=revision, context=context,
        expected_sha=bundle["crop_pdf_sha256"], current_revision=bundle.get("region_revision"),
    )


def bundle_image(db, job, question_key: str, part_id: str, *, bundle_hash: str, revision: int | None, context=None) -> bytes:
    """下载指定题目某片段的裁剪图片材料。"""
    bundle = _authorized_bundle(db, job, question_key, bundle_hash, revision, context=context)
    part = bundle_part(bundle, part_id)
    return preview_bytes(db, job, part["image_artifact_id"], revision=revision, current_revision=bundle.get("region_revision"), context=context)


def bundle_figure(db, job, question_key: str, figure_id: str, *, bundle_hash: str | None, revision: int | None, context=None) -> bytes:
    """下载指定题目的配图，并校验其在当前材料包中唯一。"""
    if bundle_hash is None:
        bundle = _current_confirmed(db, job, question_key, context=context)
        if revision is not None and bundle.get("region_revision") != revision:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料修订已过期")
    else:
        bundle = _authorized_bundle(db, job, question_key, bundle_hash, revision, context=context)
    figure_is_unique(_current_bundles(db, job, bundle, figure_id, context=context), figure_id)
    figure = figure_record(bundle, figure_id)
    expected = {"question_figure"} if figure.get("asset_kind") != "mineru_image" else {"mineru_image"}
    _artifact, content = read_job_bytes(
        db,
        job,
        figure["artifact_id"],
        context=context,
        expected_types=expected,
        expected_sha=figure["sha256"],
        mime_types={"image/png", "image/jpeg", "image/gif", "image/webp"},
    )
    return content


def _assign(db, job, regions, manifest, diagnostics, recomputed, source_sha, pdf_bytes, previous) -> None:
    profile = regions.get("crop_profile") or CROP_PROFILE
    dpi = int((regions.get("layout_config") or {}).get("crop_dpi") or CROP_DPI)
    revision = int(regions["revision"]) + 1
    crops = dict(regions.get("crops") or {})
    drafts = dict(regions.get("draft_bundles") or {})
    # 题号参与材料摘要，但不影响裁剪；复用图片时由 _retarget 同步清单题号。
    affected = _affected(previous, manifest, source_sha, _mineru_hash(db, job), profile, dpi, include_question_no=False)
    for question in manifest["questions"]:
        key = question["question_key"]
        if not question.get("valid"):
            crops.pop(key, None)
            drafts.pop(key, None)
            continue
        if key not in affected and not _reusable_draft(drafts.get(key), crops.get(key), question):
            affected.add(key)
    original = regions.get("original_manifest")
    rendered: set[str] = set()
    try:
        with QuestionCropper(pdf_bytes, profile=profile, dpi=dpi) as cropper:
            for question in manifest["questions"]:
                key = question["question_key"]
                if not question.get("valid"):
                    continue
                if key not in affected:
                    if key in drafts:
                        drafts[key] = _retarget(drafts[key], revision, question.get("source_order"), question.get("question_no"))
                    continue
                crops.pop(key, None)
                drafts.pop(key, None)
                pdf, previews = cropper.crop(question["parts"])
                stored = _store_question(db, job, question, pdf, previews, source_sha, revision, crop_profile=profile, dpi=dpi)
                image_shas = [hashlib.sha256(item).hexdigest() for item in previews]
                _verify_crop(db, job, stored, image_shas, hashlib.sha256(pdf).hexdigest(), revision)
                crops[key] = {**stored, "image_sha256": image_shas, "revision": revision}
                rendered.add(key)
    except CropError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    keys = {question["question_key"] for question in manifest["questions"]}
    for key in list(crops):
        if key not in keys:
            crops.pop(key, None)
            drafts.pop(key, None)
    if not _unscoped_hard(diagnostics):
        drafts.update(_build_drafts(
            db, job, manifest, crops, revision, source_sha, profile, dpi, pdf_bytes,
            recomputed.get("evidence") or [], rendered,
        ))
    if _needs_block_roles(job.stage_inputs):
        drafts = _bind_draft_roles(drafts, manifest, recomputed["labels"])
    artifact = _store_json(db, job, manifest, revision, source_sha)
    outputs = dict(job.stage_outputs or {})
    outputs["regions"] = {
        **regions,
        "revision": revision,
        "manifest_artifact_id": str(artifact.id),
        "crops": crops,
        "crop_profile": profile,
        "diagnostics": _plain(diagnostics),
        "accepted_warnings": [],
        "accepted_warning_reasons": {},
        "draft_bundles": drafts,
        "part_evidence": recomputed.get("part_evidence") or [],
        "shared_materials": manifest.get("shared_materials") or [],
        "block_overrides": manifest.get("block_overrides") or [],
        "manual_regions": manifest.get("manual_regions") or [],
        "evidence_hash": None,
        "original_manifest": original,
    }
    outputs["regions"]["evidence_hash"] = _evidence_hash(db, job, outputs["regions"], manifest, diagnostics)
    job.stage_outputs = outputs


def _reusable_draft(draft, crop, question) -> bool:
    if not isinstance(draft, dict) or not isinstance(crop, dict):
        return False
    parts = question.get("parts") or []
    shas = crop.get("image_sha256") or []
    ids = crop.get("preview_artifact_ids") or []
    return len(shas) == len(parts) and len(ids) == len(parts) and bool(draft.get("bundle_hash"))


def _build_drafts(db, job, manifest, crops, revision, source_sha, profile, dpi, pdf_bytes, evidence, rendered: set[str]) -> dict:
    mineru_hash = _mineru_hash(db, job)
    shared = {item["material_key"]: item for item in manifest.get("shared_materials") or []}
    references = _reference_map(manifest)
    drafts = {}
    for question in manifest["questions"]:
        if question["question_key"] not in rendered or not question.get("valid"):
            continue
        crop = crops.get(question["question_key"])
        if not isinstance(crop, dict):
            continue
        parts = _bundle_parts(question, crop)
        draft = build_draft_bundle(
            question_key=question["question_key"],
            question_no=question.get("question_no"),
            region_revision=revision,
            source_sha256=source_sha,
            mineru_artifact_hash=mineru_hash,
            parts=parts,
            crop_pdf_artifact_id=crop["pdf_artifact_id"],
            crop_pdf_sha256=crop["checksum"],
            crop_profile=profile,
            crop_dpi=dpi,
            source_order=question["source_order"],
            shared_material_refs=_shared_refs(question, parts, references),
            answer_state=_state(question, parts, "answer"),
            solution_state=_state(question, parts, "solution"),
        )
        requests = _figure_requests(draft["parts"], evidence, shared)
        if requests:
            assets, problems = build_figure_assets(
                db, job, question_key=question["question_key"], parts=draft["parts"], requests=requests, pdf_bytes=pdf_bytes, crop_dpi=dpi,
            )
            problems = _drop_dedicated_figure_problems(draft["parts"], problems)
            draft = build_draft_bundle(
                question_key=question["question_key"],
                question_no=question.get("question_no"),
                region_revision=revision,
                source_sha256=source_sha,
                mineru_artifact_hash=mineru_hash,
                parts=draft["parts"],
                crop_pdf_artifact_id=crop["pdf_artifact_id"],
                crop_pdf_sha256=crop["checksum"],
                crop_profile=profile,
                crop_dpi=dpi,
                source_order=question["source_order"],
                shared_material_refs=draft["shared_material_refs"],
                figure_assets=assets,
                problems=problems,
                answer_state=draft["answer_state"],
                solution_state=draft["solution_state"],
            )
        drafts[question["question_key"]] = draft
    return drafts


def _bind_draft_roles(drafts, manifest, labels):
    from app.services.imports.question_source_bundle import compute_bundle_hash
    result = dict(drafts)
    for question in manifest["questions"]:
        key = question["question_key"]
        if key not in result:
            continue
        from app.services.imports.question_source_bundle import _validate_graphic_semantics
        _validate_graphic_semantics(result[key])
        draft = {**result[key], "block_role_version": BLOCK_FIELDS_VERSION}
        draft["block_roles"] = question_block_roles(question, draft["parts"], labels, manifest)
        from app.services.imports.layout_graphic_semantics import GraphicSemanticsVersionError, labels_graphic_semantics_version
        try:
            semantics = labels_graphic_semantics_version(labels)
        except GraphicSemanticsVersionError as exc:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, str(exc)) from exc
        if semantics is not None:
            draft["graphic_semantics_version"] = semantics
        else:
            draft.pop("graphic_semantics_version", None)
        draft["bundle_hash"] = compute_bundle_hash(draft)
        result[key] = draft
    return result


def _sealed_drafts(db, job, regions, manifest) -> list[dict]:
    drafts = regions.get("draft_bundles") if isinstance(regions.get("draft_bundles"), dict) else {}
    sealed = []
    context = read_label_context(db, job, regions) if _needs_block_roles(job.stage_inputs) else None
    for question in manifest["questions"]:
        draft = drafts.get(question["question_key"])
        if not isinstance(draft, dict) or draft.get("region_revision") != regions.get("revision"):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "确认材料尚未生成")
        if draft.get("problems"):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图尚未生成可靠资产")
        if context is not None:
            require_bundle_roles(draft, context)
        sealed.append(draft)
    if len(sealed) != len(manifest["questions"]):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "确认材料尚未生成")
    return sealed


def _verify_drafts(db, job, drafts: list[dict]) -> None:
    for draft in drafts:
        crop_pdf_bytes(
            db, job, draft["crop_pdf_artifact_id"], revision=draft["region_revision"],
            expected_sha=draft["crop_pdf_sha256"], current_revision=draft["region_revision"],
        )
        for part in draft["parts"]:
            _artifact, content = read_job_bytes(
                db, job, part["image_artifact_id"], expected_types={"question_crop_preview"}, expected_sha=part["image_sha256"], mime_types={"image/png"}, magic=(b"\x89PNG\r\n\x1a\n",),
            )
            if sha256_hex(content) != part["image_sha256"]:
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "确认材料校验失败")


def _verify_crop(db, job, stored, image_shas, pdf_sha, revision) -> None:
    crop_pdf_bytes(db, job, stored["pdf_artifact_id"], revision=revision, expected_sha=pdf_sha, current_revision=revision)
    ids = stored.get("preview_artifact_ids") or []
    if len(ids) != len(image_shas):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪图片数量不一致")
    for artifact_id, digest in zip(ids, image_shas, strict=True):
        preview_bytes(db, job, artifact_id, revision=revision, current_revision=revision)
        _artifact, content = read_job_bytes(
            db, job, artifact_id, expected_types={"question_crop_preview"}, expected_sha=digest, mime_types={"image/png"}, magic=(b"\x89PNG\r\n\x1a\n",),
        )
        if sha256_hex(content) != digest:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪图片校验失败")


def _crop_image_shas(db, job, crop: dict) -> list[str]:
    """已存预览文件的 PNG 摘要：核验产物归属和真实字节，不重新裁剪。"""

    shas = []
    for artifact_id in crop.get("preview_artifact_ids") or []:
        _artifact, content = read_job_bytes(
            db, job, artifact_id, expected_types={"question_crop_preview"}, mime_types={"image/png"}, magic=(b"\x89PNG\r\n\x1a\n",),
        )
        shas.append(sha256_hex(content))
    return shas


def _bundle_parts(question: dict, crop: dict) -> list[dict]:
    ids = crop.get("preview_artifact_ids") or []
    shas = crop.get("image_sha256") or []
    if len(ids) != len(question["parts"]) or len(shas) != len(question["parts"]):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪图片数量不一致")
    parts = []
    for part, artifact_id, digest in zip(question["parts"], ids, shas, strict=True):
        role = "shared" if part.get("role") == "material" else part.get("role")
        source = _BUNDLE_SOURCE.get(part.get("source"), "generated")
        if part.get("source") == "shared_material" and not part.get("block_ids"):
            source = "generated"
        parts.append({
            "page_no": part["page_no"],
            "rect": list(part["rect"]),
            "role": role,
            "block_ids": list(part.get("block_ids") or []),
            "source": source,
            "image_artifact_id": artifact_id,
            "image_sha256": digest,
            "material_key": part.get("material_key"),
        })
    return parts


def _shared_refs(question: dict, parts: list[dict], references: dict[str, list[str]]) -> list[dict]:
    refs = []
    for key in question.get("shared_material_keys") or []:
        owned = [part for part in parts if part.get("material_key") == key]
        if not owned:
            continue
        refs.append({"material_key": key, "question_keys": references.get(key) or [question["question_key"]]})
    return refs


def _figure_requests(parts: list[dict], evidence: list[dict], shared: dict) -> list[dict]:
    requests = []
    seen = set()
    for block in evidence:
        if not isinstance(block, dict):
            continue
        kind = "table" if block.get("role") == "table" or block.get("kind") == "table" else None
        if kind is None and block.get("role") != "figure" and block.get("kind") != "figure":
            continue
        if block.get("disposition") in {"excluded", "container"}:
            continue
        rect = block.get("rect")
        page_no = block.get("page_no")
        if not isinstance(rect, list) or not isinstance(page_no, int):
            continue
        containers = [part for part in parts if part["page_no"] == page_no and _contains(part["rect"], rect) and _area(rect) + 0.05 < _area(part["rect"])]
        if not containers:
            continue
        part = min(containers, key=lambda item: _area(item["rect"]))
        identity = (part["part_id"], tuple(rect))
        if identity in seen:
            continue
        seen.add(identity)
        requests.append({
            "source_part_id": part["part_id"],
            "page_no": page_no,
            "rect": rect,
            "kind": kind or "figure",
            "block_ids": [block.get("block_id") or block.get("id")],
        })
    return requests


def _drop_dedicated_figure_problems(parts: list[dict], problems: list[dict]) -> list[dict]:
    roles = {part["part_id"]: part.get("role") for part in parts}
    return [item for item in problems if roles.get(item.get("source_part_id")) not in {"figure", "table"}]


def _state(question: dict, parts: list[dict], role: str) -> str:
    has = any(part["role"] == role for part in parts)
    raw = question.get("solution_status") if role == "solution" else question.get("answer_status")
    mapped = _STATUS_MAP.get(raw, "unknown")
    if has:
        return "selected"
    if mapped == "selected":
        return "not_selected"
    if role == "solution" and raw is None:
        status = question.get("answer_status")
        if status in {"source_absent", "not_selected"}:
            return _STATUS_MAP[status]
        return "unknown"
    return mapped


def _retarget(draft: dict, revision: int, source_order: int | None, question_no: str | None) -> dict:
    from app.services.imports.question_source_bundle import _validate_graphic_semantics
    _validate_graphic_semantics(draft)
    return build_draft_bundle(
        question_key=draft["question_key"],
        question_no=question_no,
        region_revision=revision,
        source_sha256=draft["source_sha256"],
        mineru_artifact_hash=draft["mineru_artifact_hash"],
        parts=draft["parts"],
        crop_pdf_artifact_id=draft["crop_pdf_artifact_id"],
        crop_pdf_sha256=draft["crop_pdf_sha256"],
        crop_profile=draft["crop_profile"],
        crop_dpi=draft["crop_dpi"],
        source_order=source_order or draft["source_order"],
        render_parameters=draft.get("render_parameters"),
        shared_material_refs=draft.get("shared_material_refs"),
        figure_assets=draft.get("figure_assets"),
        problems=draft.get("problems"),
        answer_state=draft.get("answer_state"),
        solution_state=draft.get("solution_state"),
        block_roles=draft.get("block_roles"),
        graphic_semantics_version=draft.get("graphic_semantics_version"),
    )


def _recompute(manifest, blocks, labels, page_count, previous) -> dict:
    kwargs = {"page_count": page_count}
    if "previous_manifest" in inspect.signature(recompute_effective_regions).parameters:
        kwargs["previous_manifest"] = previous
    return recompute_effective_regions(manifest, blocks, labels, **kwargs)


def _restore_manual(manifest: dict, requested: dict) -> dict:
    by_key = {question["question_key"]: question for question in requested["questions"]}
    for question in manifest["questions"]:
        source = by_key.get(question["question_key"])
        if source is None:
            continue
        question["source_order"] = source["source_order"]
        question["question_no"] = source.get("question_no")
        question["section_key"] = source.get("section_key")
        question["reviewed"] = source.get("reviewed") is True
        if source.get("answer_status"):
            question["answer_status"] = source["answer_status"]
        if source.get("solution_status"):
            question["solution_status"] = source["solution_status"]
        question["parts"] = _order_parts(question.get("parts") or [], source.get("parts") or [])
    manifest["questions"] = sorted(manifest["questions"], key=lambda item: (item["source_order"], item["question_key"]))
    return manifest


def _order_parts(parts: list[dict], requested: list[dict]) -> list[dict]:
    rank = {}
    for index, part in enumerate(requested):
        rank[(part.get("part_id"), tuple(part.get("block_ids") or []), part.get("role"))] = index
        rank[(None, tuple(part.get("block_ids") or []), part.get("role"))] = index
    def key(part):
        exact = (part.get("part_id"), tuple(part.get("block_ids") or []), part.get("role"))
        loose = (None, tuple(part.get("block_ids") or []), part.get("role"))
        if exact in rank:
            return (0, rank[exact])
        if loose in rank:
            return (0, rank[loose])
        return (1, _ROLE_RANK.get(part.get("role"), 9))
    return sorted(parts, key=key)


def _affected(previous, current, source_sha, mineru_hash, profile, dpi, *, include_question_no: bool = True) -> set[str]:
    old = {item["question_key"]: item for item in previous.get("questions") or []}
    new = {item["question_key"]: item for item in current.get("questions") or []}
    old_shared = {item["material_key"]: item for item in previous.get("shared_materials") or []}
    new_shared = {item["material_key"]: item for item in current.get("shared_materials") or []}
    changed_materials = {
        key for key in set(old_shared) | set(new_shared)
        if _json(_material_body(old_shared.get(key))) != _json(_material_body(new_shared.get(key)))
    }
    affected = set()
    for key in set(old) | set(new):
        if key not in old or key not in new:
            affected.add(key)
            continue
        before = _question_body(old[key], source_sha, mineru_hash, profile, dpi, include_question_no=include_question_no)
        after = _question_body(new[key], source_sha, mineru_hash, profile, dpi, include_question_no=include_question_no)
        refs = set(old[key].get("shared_material_keys") or []) | set(new[key].get("shared_material_keys") or [])
        if before != after or refs & changed_materials:
            affected.add(key)
    return affected


def _question_body(question, source_sha, mineru_hash, profile, dpi, *, include_question_no: bool = True) -> str:
    return _json({
        "question_no": question.get("question_no") if include_question_no else None,
        "parts": [
            {
                "page_no": part.get("page_no"), "rect": part.get("rect"), "role": part.get("role"),
                "block_ids": list(part.get("block_ids") or []), "source": part.get("source"),
                "material_key": part.get("material_key"), "shared_part_id": part.get("shared_part_id"),
            }
            for part in question.get("parts") or []
        ],
        "shared": list(question.get("shared_material_keys") or []),
        "answer_status": question.get("answer_status"),
        "solution_status": question.get("solution_status"),
        "valid": question.get("valid") is True,
        "source_sha256": source_sha,
        "mineru_artifact_hash": mineru_hash,
        "crop_profile": profile,
        "crop_dpi": dpi,
    })


def _material_body(material) -> dict:
    if not isinstance(material, dict):
        return {}
    return {
        "parts": [
            {"page_no": part.get("page_no"), "rect": part.get("rect"), "block_ids": list(part.get("block_ids") or [])}
            for part in material.get("parts") or []
        ],
        "question_keys": sorted(material.get("question_keys") or []),
    }


def _source_layout_issues(regions, previous, blocks, labels, page_count, recomputed) -> list[dict]:
    """重算解释不了的源版面错误/警告必须跨保存保留。

    重算只按当前片段几何和块归属推导诊断，MinerU 版面适配器给出的页级问题
    （例如 page_content_unmapped）不在其中，也没有可改的片段。一个问题是不是
    源版面按“上一修订重算能否得出”判定：能得出的留给重算，得出不了的不能因为
    片段几何没变就从清单里消失。

    归属检查（dangling_owner 等）和几何一样是保存自己按当前清单现算的，同样
    留给当前重算：上一轮存下的这类错误在修正后不会再算出来，保留下来只会让
    清单永远无法确认。
    """

    stored = [
        issue
        for issue in _issue_list(regions.get("diagnostics"))
        if issue.get("severity") in {"warning", "error"}
    ]
    if not stored:
        return []
    try:
        replayed = _recompute(previous, blocks, labels, page_count, previous)
    except RegionManifestError:
        # 上一修订无法重放时不猜，也不把可能已经解决的几何问题留在清单里。
        return []
    known = {_issue_key(issue) for issue in _derived_diagnostics(recomputed, blocks)}
    known.update(_issue_key(issue) for issue in _derived_diagnostics(replayed, blocks))
    kept = []
    for issue in stored:
        plain = {key: issue.get(key) for key in _ISSUE_KEYS}
        key = _issue_key(plain)
        if key in known:
            continue
        known.add(key)
        kept.append(plain)
    return kept


def _derived_diagnostics(recomputed, blocks) -> list[dict]:
    """一次保存自己算得出的诊断：重算结果加按清单现算的归属检查。"""

    return [
        *(recomputed.get("diagnostics") or []),
        *_owner_diagnostics(recomputed["manifest"], blocks),
    ]


def _owner_diagnostics(manifest: dict, blocks: list[dict]) -> list[dict]:
    known = {block.get("id") for block in blocks}
    questions = {question["question_key"] for question in manifest["questions"]}
    referenced = {key for question in manifest["questions"] for key in question.get("shared_material_keys") or []}
    issues = []
    seen = set()
    for override in manifest.get("block_overrides") or []:
        block_id = override.get("block_id")
        if block_id in seen:
            issues.append(_issue("duplicate_block_override", "error", block_id, None))
        seen.add(block_id)
        owner_type = override.get("owner_type")
        owner_key = override.get("owner_key")
        if block_id not in known:
            issues.append(_issue("unknown_block_override", "error", block_id, None))
        elif owner_type == "question" and owner_key not in questions:
            issues.append(_issue("dangling_owner", "error", block_id, override.get("rect") and None))
        elif owner_type == "shared_material" and owner_key not in referenced:
            issues.append(_issue("dangling_owner", "error", block_id, None))
    return issues


def _issue(code: str, severity: str, block_id, page_no) -> dict:
    return {"code": code, "severity": severity, "block_id": block_id or code, "page_no": page_no, "question_keys": []}


def _issue_key(issue: dict) -> str:
    return _json({key: issue.get(key) for key in _ISSUE_KEYS})


def _layout_inputs(db, job, regions) -> tuple[list[dict], dict]:
    from app.services.imports import crop_recovery
    if crop_recovery.is_recovery(job):
        return crop_recovery.layout_inputs(db, job, regions)
    if _needs_block_roles(job.stage_inputs):
        context = read_label_context(db, job, regions)
        return context["blocks"], context["original_labels"]
    try:
        labels_payload = read_json_artifact(db, job, regions.get("label_artifact_id"), expected_types={"question_block_labels"})
        evidence_payload = read_json_artifact(db, job, regions.get("evidence_artifact_id"), expected_types={"layout_evidence"})
    except BusinessError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "布局证据无法核验") from exc
    labels = labels_payload.get("labels") if isinstance(labels_payload.get("labels"), dict) else {}
    blocks = evidence_payload.get("blocks") if isinstance(evidence_payload.get("blocks"), list) else []
    if not blocks:
        blocks = [_block_from_evidence(item) for item in evidence_payload.get("block_evidence") or [] if isinstance(item, dict)]
    return [block for block in blocks if isinstance(block, dict)], labels


def _block_from_evidence(item: dict) -> dict:
    block_id = item.get("id") or item.get("block_id")
    return {
        "id": block_id,
        "page_no": item.get("page_no"),
        "rect": item.get("rect"),
        "kind": item.get("kind") or "text",
        "text": item.get("text") or "",
        **({"binding_text": item["binding_text"]} if "binding_text" in item else {}),
        "column": item.get("column") or 0,
        "reading_order": item.get("reading_order") or 0,
        # 版面证据的原因码决定多问块警告（multi_question_atom），重建块不能丢。
        "reason_code": item.get("reason_code"),
        "label_input": True,
    }


def _stored_manifest(db, job, regions) -> dict:
    try:
        payload = read_json_artifact(db, job, regions.get("manifest_artifact_id"), expected_types={"question_region_manifest"})
    except BusinessError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪清单无法读取") from exc
    if payload.get("schema_version") != SCHEMA_VERSION_V2:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "新版裁剪清单版本不受支持")
    return _without_retired_part_limit(payload, regions.get("page_count"))


def _without_retired_part_limit(payload: dict, page_count: int) -> dict:
    """只读兼容旧诊断：重验结构/几何，保留其他硬错误，不写回或生成材料。

    不能直接删除 errors 再设 valid：旧片段可能仍越界、重叠或共享关系失配。
    归属/源版面等非解析器错误也不能由这次兼容读取清除，须显式保存重算。
    """
    questions = payload.get("questions") or []
    old_errors = payload.get("errors") or []
    if not any("too_many_parts" in (q.get("errors") or []) for q in questions) and not any(
        issue.get("code") == "too_many_parts" for issue in old_errors
    ):
        return payload
    try:
        checked = parse_region_manifest(payload, page_count=page_count)
    except RegionManifestError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪清单无法校验，请显式保存修复") from exc
    result = deepcopy(payload)
    for original in result["questions"]:
        # 解析器会排序，但读取兼容不改变持久化的片段或题目顺序。
        matches = [q for q in checked["questions"] if q["question_key"] == original["question_key"]]
        fresh_errors = [code for q in matches for code in q["errors"]] if matches else ["invalid_question_key"]
        errors = original.get("errors") or []
        original["errors"] = list(dict.fromkeys([*(code for code in errors if code != "too_many_parts"), *fresh_errors]))
        original["valid"] = not original["errors"] and (original.get("valid") is not False or "too_many_parts" in errors)
    result["errors"] = [issue for issue in old_errors if issue.get("code") != "too_many_parts"]
    for issue in manifest_errors(result):
        if issue not in result["errors"]:
            result["errors"].append(issue)
    result["valid"] = bool(result["questions"]) and not result["errors"] and all(q.get("valid") for q in result["questions"])
    return result


def _evidence_hash(db, job, regions, manifest, diagnostics) -> str:
    body = {
        "schema": "region-review-evidence-v1",
        "source_sha256": _source_digest(db, job, regions),
        "mineru_artifact_hash": _mineru_hash(db, job),
        "layout_artifact_hash": regions.get("artifact_hash"),
        "questions": [_question_body(question, "", "", "", 0) for question in manifest.get("questions") or []],
        "shared_materials": [_material_body(item) | {"material_key": item.get("material_key")} for item in manifest.get("shared_materials") or []],
        "block_overrides": manifest.get("block_overrides") or [],
        "manual_regions": manifest.get("manual_regions") or [],
        "diagnostics": _plain(diagnostics),
    }
    return sha256_hex(_json(body).encode())


def _annotate(revision, evidence: str, diagnostics: list[dict]) -> list[dict]:
    prefix = evidence[:12]
    result = []
    for issue in diagnostics:
        plain = {
            key: issue.get(key)
            for key in ("code", "severity", "block_id", "page_no", "rect", "question_keys")
            if key in issue or key in {"code", "severity", "block_id"}
        }
        digest = hashlib.sha256(_json(plain).encode()).hexdigest()[:12]
        token = f"r{revision}:{prefix}:{issue.get('block_id')}:{issue.get('code')}:{digest}"
        result.append({**issue, "token": token})
    return result
 
 
def _required_tokens(manifest, diagnostics, revision, evidence: str) -> list[str]:
    tokens = [item["token"] for item in diagnostics if item.get("severity") == "warning"]
    tokens.extend(_low_tokens(manifest, revision, evidence))
    return tokens
 
 
def _low_tokens(manifest, revision, evidence: str) -> list[str]:
    head = f"r{revision}:{str(evidence)[:12]}"
    tokens = []
    for question in manifest.get("questions") or []:
        if question.get("reviewed") is True:
            continue
        if "low_confidence" in (question.get("warnings") or []):
            tokens.append(f"{head}:{question['question_key']}:low_confidence")
    return tokens


def _pages(regions, manifest) -> list[dict]:
    raw = regions.get("pages") or []
    pages = []
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get("page_no"), int):
            pages.append({"page_no": item["page_no"], "width": item.get("width"), "height": item.get("height")})
        elif isinstance(item, int) and not isinstance(item, bool):
            pages.append({"page_no": item})
    if pages:
        return pages
    count = regions.get("page_count")
    if not isinstance(count, int):
        count = max([part["page_no"] for question in manifest.get("questions") or [] for part in question.get("parts") or []] or [0])
    return [{"page_no": number} for number in range(1, count + 1)]


def _pages_reviewed(page_reviewed, pages: list[dict]) -> bool:
    numbers = {item["page_no"] for item in pages}
    if not numbers:
        return False
    if page_reviewed is True:
        return True
    if isinstance(page_reviewed, list) and all(isinstance(item, int) and not isinstance(item, bool) for item in page_reviewed):
        return set(page_reviewed) == numbers
    return False


def _reasons(value) -> dict[str, str]:
    if value is None:
        return {}
    pairs = value.items() if isinstance(value, dict) else None
    if pairs is None and isinstance(value, list):
        pairs = [(item.get("token"), item.get("reason")) for item in value if isinstance(item, dict)]
    if pairs is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "警告理由无效")
    result = {}
    for token, reason in pairs:
        if not isinstance(token, str) or not isinstance(reason, str) or len(reason.strip()) > 200:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "警告理由必须指向具体对象")
        result[token] = reason.strip()
    return result


def _already_confirmed(job, regions, expected_revision, evidence_hash) -> bool:
    bundles = regions.get("bundles") if isinstance(regions.get("bundles"), dict) else {}
    if job.status is ImportJobStatus.awaiting_region_review or bundles.get("active") is not True:
        return False
    if regions.get("confirmed_revision") != expected_revision or regions.get("revision") != expected_revision:
        return False
    if evidence_hash is not None and evidence_hash != regions.get("evidence_hash"):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "证据摘要与当前修订不一致")
    return True


def _authorized_bundle(db, job, question_key: str, bundle_hash: str, revision: int | None, *, context=None) -> dict:
    confirmed = _confirmed_or_none(db, job, question_key, bundle_hash, context=context)
    draft = (_regions(job).get("draft_bundles") or {}).get(question_key)
    bundle = confirmed
    if bundle is None and isinstance(draft, dict) and draft.get("bundle_hash") == bundle_hash:
        bundle = draft
    if bundle is None:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料摘要与当前版本不一致")
    if revision is not None and bundle.get("region_revision") != revision:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料修订已过期")
    if bundle.get("source_type") == "pdf_manual":
        from app.services.imports.manual_source_bundle import read_materials
        read_materials(db, job, bundle, context=context)
    return bundle


def _current_confirmed(db, job, question_key: str, *, context=None) -> dict:
    from app.services.imports import crop_recovery, manual_source_bundle
    if crop_recovery.is_recovery(job):
        return manual_source_bundle.load(db, job, question_key, context=context)
    try:
        return load_confirmed_bundle(db, job, question_key, context=context)
    except BusinessError as exc:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料不是当前确认版本") from exc


def _confirmed_or_none(db, job, question_key: str, bundle_hash: str, *, context=None):
    from app.services.imports import crop_recovery, manual_source_bundle
    try:
        if crop_recovery.is_recovery(job):
            return manual_source_bundle.load(db, job, question_key, expected_hash=bundle_hash, context=context)
        return load_confirmed_bundle(db, job, question_key, expected_hash=bundle_hash, context=context)
    except BusinessError:
        return None


def _current_bundles(db, job, selected: dict, figure_id: str | None = None, *, context=None) -> list[dict]:
    # draft → 完整有效 confirmed → selected；任何 confirmed 失败均保留 draft。
    # 即使 confirmed 不含该图，只要 draft 含图也必须完整取证，才能决定是否覆盖。
    by_key = {}
    drafts = _regions(job).get("draft_bundles") or {}
    if isinstance(drafts, dict):
        by_key.update((key, item) for key, item in drafts.items() if isinstance(item, dict))
    state = (_regions(job).get("bundles") or {}).get("questions") or {}
    selected_key = selected.get("question_key")
    if context is None:
        # 写入/旧调用没有只读快照，不启用请求局部事实或 GET 的证明复用。
        if isinstance(state, dict) and (_regions(job).get("bundles") or {}).get("active") is True:
            for key in state:
                if key == selected_key:
                    continue
                try:
                    by_key[key] = load_confirmed_bundle(db, job, key)
                except BusinessError:
                    continue
        by_key[selected_key] = selected
        return list(by_key.values())
    memo = context

    def mentions(bundle):
        return any(item.get("figure_id") == figure_id for item in bundle.get("figure_assets") or [])
    if isinstance(state, dict) and (_regions(job).get("bundles") or {}).get("active") is True:
        ids = [entry.get("artifact_id") for entry in state.values() if isinstance(entry, dict)]
        prefetch_artifacts(db, [*ids, *current_dependency_ids(job)], context=memo)
        related = []
        for key in state:
            if key == selected_key:
                continue  # selected 在旧流程中无条件最后覆盖。
            try:
                document = _load_confirmed_document(db, job, key, None, context=memo)
                if figure_id is None or mentions(document) or mentions(by_key.get(key, {})):
                    related.append((key, document))
                # 两者均不包含目标 ID，完整有效与损坏回退的计数贡献都严格为 0。
            except BusinessError:
                continue
        # 所有相关题的二进制元数据同批读取；不能退回每相关题一组 SQL。
        binary_ids = []
        for _key, document in related:
            binary_ids.extend(part["image_artifact_id"] for part in document["parts"])
            binary_ids.append(document["crop_pdf_artifact_id"])
            binary_ids.extend(item["artifact_id"] for item in document["figure_assets"])
        prefetch_artifacts(db, binary_ids, context=memo)
        for key, document in related:
            retained_bytes = set(memo.artifact_bytes)
            retained_materials = set(memo.materials)
            try:
                by_key[key] = load_confirmed_bundle(db, job, key, context=memo)
            except BusinessError:
                continue
            finally:
                # 唯一性只需要有效清单，不把相关题 PNG/PDF 沿整卷累积驻留。
                for item in set(memo.artifact_bytes) - retained_bytes:
                    memo.discard_artifact_bytes(item)
                for item in set(memo.materials) - retained_materials:
                    memo.materials.pop(item, None)
    by_key[selected_key] = selected
    return list(by_key.values())


def _confirmation(bundles: dict) -> dict:
    questions = bundles.get("questions") if isinstance(bundles.get("questions"), dict) else {}
    return {
        "active": bundles.get("active") is True,
        "confirmed_revision": bundles.get("confirmed_revision"),
        "questions": {
            key: {"bundle_hash": value.get("bundle_hash"), "region_revision": value.get("region_revision")}
            for key, value in questions.items() if isinstance(value, dict)
        },
    }


def _reject_published(db, job) -> None:
    candidates = list(db.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id)).all())
    links = list(db.scalars(select(PaperQuestion).where(PaperQuestion.linked_by_job_id == job.id)).all())
    linked_ids = {link.candidate_id for link in links}
    for candidate in candidates:
        status = candidate.status.value if hasattr(candidate.status, "value") else str(candidate.status)
        if status == "approved" or (status == "duplicate" and (candidate.duplicate_of_question_id or candidate.id in linked_ids)):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, _PUBLISHED)
    paper = db.get(Paper, job.paper_id) if getattr(job, "paper_id", None) else None
    if paper is not None and paper.current_result_job_id == job.id:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, _PUBLISHED)


def _preview_urls(job, regions, question, digest) -> list[str]:
    if not question.get("valid"):
        return []
    urls = []
    for index, _part in enumerate(question.get("parts") or []):
        url = f"/api/v1/imports/{job.id}/regions/{question['question_key']}/preview?part={index}&revision={regions['revision']}"
        if digest:
            url += f"&bundle_hash={digest}"
        urls.append(url)
    return urls


def _source_pdf(db, job, regions):
    pdf_bytes, source_sha = _read_standard_pdf(db, {"job_id": job.id})
    if source_sha != regions.get("source_sha256") or source_sha != current_source_sha256(db, job):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "标准 PDF 与裁剪清单不一致")
    return pdf_bytes, source_sha


def _source_digest(db, job, regions) -> str:
    try:
        return current_source_sha256(db, job)
    except BusinessError:
        return str(regions.get("source_sha256") or "")


def _mineru_hash(db, job) -> str:
    try:
        return current_mineru_artifact_hash(db, job)
    except BusinessError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前解析产物无法核验") from exc


def _regions(job) -> dict:
    regions = (job.stage_outputs or {}).get("regions")
    if not isinstance(regions, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "任务还没有裁剪清单")
    return regions


def _require_revision(job, expected_revision: int) -> dict:
    regions = _regions(job)
    if regions.get("revision") != expected_revision:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪清单已被其他人更新，请重新加载")
    return regions



def _unscoped_hard(diagnostics: list[dict]) -> bool:
    return any(item.get("severity") == "error" and not item.get("question_keys") for item in diagnostics)


def _reference_map(manifest: dict) -> dict[str, list[str]]:
    result = {}
    for question in manifest.get("questions") or []:
        for key in question.get("shared_material_keys") or []:
            result.setdefault(key, [])
            if question["question_key"] not in result[key]:
                result[key].append(question["question_key"])
    return {key: sorted(values) for key, values in result.items()}


def _plain(diagnostics: list[dict]) -> list[dict]:
    return [{key: value for key, value in issue.items() if key != "token"} for issue in diagnostics]


def _issue_list(value) -> list[dict]:
    return [dict(item) for item in value if isinstance(item, dict) and item.get("code") != "too_many_parts"] if isinstance(value, list) else []


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _contains(outer, inner) -> bool:
    return inner[0] >= outer[0] - 0.02 and inner[1] >= outer[1] - 0.02 and inner[2] <= outer[2] + 0.02 and inner[3] <= outer[3] + 0.02


def _area(rect) -> float:
    return max(0.0, (rect[2] - rect[0]) * (rect[3] - rect[1]))
