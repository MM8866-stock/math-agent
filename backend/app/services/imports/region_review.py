"""裁剪清单的读取、保存、预览和确认。"""

from __future__ import annotations

import hashlib
import json
import uuid

from sqlalchemy.orm import Session

from app.models import ImportBatch, ImportJob, ImportJobStage, ImportJobStatus, ImportJobType
from app.services.imports.layout_config import LEGACY_CROP_PROFILE
from app.services.imports.layout_geometry import content_diagnostics
from app.services.imports.limits import CROP_DPI
from app.services.imports.question_crops import CropError, QuestionCropper, changed_question_keys, render_page_preview
from app.services.imports.question_regions import (
    RegionManifestError,
    low_confidence_tokens,
    manifest_errors,
    parse_region_manifest,
)
from app.services.imports.recognition import MODE_VISION, extraction_purpose, frozen_binding_reason, retired_recognition_error
from app.services.imports.region_review_assets import preview_bytes
from app.services.imports.region_review_v2 import is_mineru_region
from app.services.imports.stages.extract import _artifact_bytes
from app.services.imports.stages.layout import _page_count, _read_standard_pdf, _store_json, _store_question
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.imports.job_ownership import job_creator_id
from app.utils.errors import BusinessError, ErrorCode


def region_detail(db: Session, job_id: uuid.UUID, identity) -> dict:
    """返回裁剪审核详情（清单、逐题状态与错误），MinerU 区域任务转新版实现。"""
    job = _job_for_actor(db, job_id, identity)
    if is_mineru_region(job):
        from app.services.imports.region_review_v2 import region_detail as detail_v2

        return detail_v2(db, job, identity)
    regions = _regions(job)
    manifest = _manifest(db, regions)
    return {
        "job_id": job.id,
        "revision": regions["revision"],
        "confirmed_revision": regions.get("confirmed_revision"),
        "recognition_mode": (job.stage_inputs or {}).get("recognition_mode"),
        "status": job.status.value,
        # 区域来源：vision_labels / text_labels / text_anchor_rules / text_llm_blocks
        # / vision_llm（仅无文本层的扫描件）/ injected_locator。
        "route": regions.get("route"),
        "route_reason": regions.get("route_reason"),
        "route_note": regions.get("route_note"),
        "crop_profile": regions.get("crop_profile") or LEGACY_CROP_PROFILE,
        "page_count": regions.get("page_count"),
        "layout_stats": regions.get("layout_stats", {}),
        "diagnostics": _diagnostics(regions),
        "questions": [
            {
                **question,
                # 老清单里没有这个字段：统一回填，界面不必猜。
                "reviewed": question.get("reviewed") is True,
                "preview_urls": [
                    f"/api/v1/imports/{job.id}/regions/{question['question_key']}/preview?part={index}&revision={regions['revision']}"
                    for index, _part in enumerate(question["parts"])
                ] if question["valid"] else [],
            }
            for question in manifest["questions"]
        ],
        "errors": manifest_errors(manifest),
        "low_confidence": low_confidence_tokens(manifest),
    }


def page_preview(db: Session, job_id: uuid.UUID, page_no: int, identity, *, source_sha256: str | None = None) -> bytes:
    """渲染原页预览图，并校验源文件摘要与当前标准 PDF 一致。"""
    job = _job_for_actor(db, job_id, identity)
    from app.services.imports import crop_recovery
    if crop_recovery.is_recovery(job):
        pdf_bytes, sha, _artifact_id, _pages = crop_recovery.source_pdf(db, job, render=False)
    else:
        pdf_bytes, sha = _read_standard_pdf(db, {"job_id": job.id})
    if source_sha256 is not None and source_sha256 != sha:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "原页与当前标准 PDF 不一致")
    try:
        return render_page_preview(pdf_bytes, page_no)
    except CropError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc


def question_preview(
    db: Session,
    job_id: uuid.UUID,
    question_key: str,
    part: int,
    identity,
    *,
    revision: int | None = None,
    bundle_hash: str | None = None,
) -> bytes:
    """按题号与片段序号返回裁剪预览图，MinerU 区域任务转新版实现。"""
    job = _job_for_actor(db, job_id, identity)
    if is_mineru_region(job):
        from app.services.imports.region_review_v2 import question_preview as preview_v2

        return preview_v2(db, job, question_key, part, revision=revision, bundle_hash=bundle_hash)
    regions = _regions(job)
    if bundle_hash is not None:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪预览与材料摘要不一致")
    crop = (regions.get("crops") or {}).get(question_key)
    if not isinstance(crop, dict):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "题目裁剪不存在")
    ids = crop.get("preview_artifact_ids") or []
    if part < 0 or part >= len(ids):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪片段不存在")
    return preview_bytes(db, job, ids[part], revision=revision, current_revision=regions.get("revision"))


def save_regions(db: Session, job_id: uuid.UUID, expected_revision: int, payload: dict, identity) -> dict:
    """保存裁剪清单并重建逐题裁剪产物，修订号或源文件摘要不一致时拒绝。"""
    job = _job_for_actor(db, job_id, identity, lock=True)
    if is_mineru_region(job):
        from app.services.imports.region_review_v2 import save_regions as save_v2

        return save_v2(db, job, expected_revision, payload, identity)
    if retired := retired_recognition_error(job.stage_inputs):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, retired)
    if job.status is not ImportJobStatus.awaiting_region_review:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前任务不能修改裁剪")
    regions = _regions(job)
    if regions.get("revision") != expected_revision:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪清单已被其他人更新，请重新加载")
    pdf_bytes, source_sha = _read_standard_pdf(db, {"job_id": job.id})
    if source_sha != regions.get("source_sha256"):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "标准 PDF 与裁剪清单不一致")
    try:
        manifest = parse_region_manifest(payload, page_count=_page_count(pdf_bytes))
    except RegionManifestError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    if not manifest["questions"]:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪清单至少需要一道题")
    diagnostics = content_diagnostics(manifest, regions.get("block_evidence", []), manual=True)
    profile = regions.get("crop_profile") or LEGACY_CROP_PROFILE
    dpi = (regions.get("layout_config") or {}).get("crop_dpi", CROP_DPI)
    previous = _manifest(db, regions)
    revision = int(regions["revision"]) + 1
    crops = dict(regions.get("crops") or {})
    changed = changed_question_keys(previous, manifest)
    # 旧版数量校验可能未生成裁件；无几何改动的显式保存也应重建缺件。
    changed.update(question["question_key"] for question in manifest["questions"] if question.get("valid") and question["question_key"] not in crops)
    try:
        with QuestionCropper(pdf_bytes, profile=profile, dpi=dpi) as cropper:
            for question in manifest["questions"]:
                key = question["question_key"]
                if key not in changed:
                    continue
                crops.pop(key, None)
                if not question["valid"]:
                    continue
                pdf, previews = cropper.crop(question["parts"])
                crops[key] = _store_question(db, job, question, pdf, previews, source_sha, revision, crop_profile=profile, dpi=dpi)
    except CropError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    for key in list(crops):
        if key not in {question["question_key"] for question in manifest["questions"]}:
            crops.pop(key, None)
    artifact = _store_json(db, job, manifest, revision, source_sha)
    outputs = dict(job.stage_outputs or {})
    outputs["regions"] = {**regions, "revision": revision, "manifest_artifact_id": str(artifact.id), "crops": crops, "crop_profile": profile, "diagnostics": diagnostics, "accepted_warnings": []}
    job.stage_outputs = outputs
    db.commit()
    return region_detail(db, job.id, identity)


def confirm_regions(
    db: Session,
    job_id: uuid.UUID,
    expected_revision: int,
    accepted: list[str],
    identity,
    *,
    evidence_hash: str | None = None,
    page_reviewed: bool | list[int] | None = None,
    accepted_warning_reasons: dict | list | None = None,
    bundle_hashes: dict | None = None,
    confirmation_mode: str = "individual",
) -> dict:
    """确认裁剪清单并推进到逐题识别，校验修订号、有效区域与警告接受情况。"""
    job = _job_for_actor(db, job_id, identity, lock=True)
    if is_mineru_region(job):
        from app.services.imports.region_review_v2 import confirm_regions as confirm_v2

        return confirm_v2(
            db,
            job,
            expected_revision,
            accepted,
            identity,
            evidence_hash=evidence_hash,
            page_reviewed=page_reviewed,
            accepted_warning_reasons=accepted_warning_reasons,
            bundle_hashes=bundle_hashes,
            confirmation_mode=confirmation_mode,
        )
    if confirmation_mode != "individual":
        # 批量确认只属于新版整卷流程；旧清单没有批量核对语义，明确拒绝而不是假装接受。
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "旧流程只支持逐题确认")
    regions = _regions(job)
    if regions.get("confirmed_revision") == expected_revision and job.status is not ImportJobStatus.awaiting_region_review:
        db.commit()
        return {"confirmed": True, "dispatched": False, "revision": expected_revision}
    if job.status is not ImportJobStatus.awaiting_region_review:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前任务不在裁剪确认阶段")
    if retired := retired_recognition_error(job.stage_inputs):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, retired)
    if regions.get("revision") != expected_revision:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪清单不是最新修订")
    manifest = _manifest(db, regions)
    errors = manifest_errors(manifest)
    if errors or not manifest["questions"]:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "仍有无效裁剪区域或清单为空")
    required = set(low_confidence_tokens(manifest)) | {
        item["token"] for item in _diagnostics(regions) if item["severity"] == "warning"
    }
    if not required.issubset(set(accepted)):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "低置信区域或未归属内容尚未明确接受")
    # 模型在创建后换掉或停用时先说明原因，别等逐题识别跑到一半才失败。
    reason = frozen_binding_reason(
        db,
        (job.stage_inputs or {}).get("extract_binding"),
        purpose=extraction_purpose(job.stage_inputs or {}),
        images=(job.stage_inputs or {}).get("recognition_mode") == MODE_VISION,
    )
    if reason:
        raise BusinessError(ErrorCode.RECOGNITION_MODEL_UNAVAILABLE, reason)
    outputs = dict(job.stage_outputs or {})
    outputs["regions"] = {**regions, "confirmed_revision": expected_revision, "accepted_warnings": sorted(required)}
    job.stage_outputs = outputs
    job.status = ImportJobStatus.queued
    job.current_stage = ImportJobStage.extracting_questions
    job.error_code = None
    job.error_detail = None
    db.commit()
    return {"confirmed": True, "dispatched": True, "revision": expected_revision}


def reopen_regions(db: Session, job_id: uuid.UUID, expected_revision: int, identity) -> dict:
    """把任务退回裁剪审核阶段（仅 MinerU 区域任务支持）。"""
    job = _job_for_actor(db, job_id, identity, lock=True)
    if not is_mineru_region(job):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前流程不能重开裁剪审核")
    from app.services.imports.region_review_v2 import reopen_regions as reopen_v2

    return reopen_v2(db, job, expected_revision, identity)


def bundle_pdf(db: Session, job_id: uuid.UUID, question_key: str, identity, *, bundle_hash: str, revision: int | None = None, context=None) -> bytes:
    """下载指定题目的裁剪 PDF 材料。"""
    job = _job_for_actor(db, job_id, identity)
    from app.services.imports.region_review_v2 import bundle_pdf as pdf_v2

    return pdf_v2(db, job, question_key, bundle_hash=bundle_hash, revision=revision, context=context)


def bundle_image(
    db: Session, job_id: uuid.UUID, question_key: str, part_id: str, identity, *, bundle_hash: str, revision: int | None = None, context=None,
) -> bytes:
    """下载指定题目某个片段的裁剪图片材料。"""
    job = _job_for_actor(db, job_id, identity)
    from app.services.imports.region_review_v2 import bundle_image as image_v2

    return image_v2(db, job, question_key, part_id, bundle_hash=bundle_hash, revision=revision, context=context)


def bundle_figure(
    db: Session, job_id: uuid.UUID, question_key: str, figure_id: str, identity, *, bundle_hash: str | None = None, revision: int | None = None, context=None,
) -> bytes:
    """下载指定题目的配图材料，MinerU 区域任务转新版实现。"""
    job = _job_for_actor(db, job_id, identity)
    from app.services.imports.region_review_v2 import bundle_figure as figure_v2

    return figure_v2(db, job, question_key, figure_id, bundle_hash=bundle_hash, revision=revision, context=context)


_BATCH_NOT_LOADED = object()


def _assert_job_actor(db, job, identity, *, batch=_BATCH_NOT_LOADED) -> None:
    if identity.role.value != "admin":
        if batch is _BATCH_NOT_LOADED:
            batch = db.get(ImportBatch, job.batch_id) if job.batch_id is not None else None
        if job.job_type is not ImportJobType.initial_import or job_creator_id(job, batch) != identity.user_id:
            raise BusinessError(ErrorCode.PERMISSION_DENIED, "无权访问该导入任务的裁剪")


def _job_for_actor(db: Session, job_id: uuid.UUID, identity, *, lock: bool = False) -> ImportJob:
    job = db.get(ImportJob, job_id, with_for_update=lock)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    _assert_job_actor(db, job, identity)
    if (job.stage_outputs or {}).get("regions") is None and lock:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "任务还没有裁剪清单")
    return job


def _regions(job: ImportJob) -> dict:
    regions = (job.stage_outputs or {}).get("regions")
    if not isinstance(regions, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "任务还没有裁剪清单")
    return regions


def _manifest(db: Session, regions: dict) -> dict:
    try:
        content = _artifact_bytes(db, regions["manifest_artifact_id"])
        manifest = json.loads(content)
    except (ImportStageError, KeyError, json.JSONDecodeError) as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪清单无法读取") from exc
    if not isinstance(manifest, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪清单无法读取")
    return manifest


def _diagnostics(regions: dict) -> list[dict]:
    """警告接受记录绑定修订与具体块，不能用旧勾选接受新问题。"""
    result = []
    for issue in regions.get("diagnostics") or []:
        if issue.get("code") == "too_many_parts":
            continue
        digest = hashlib.sha256(json.dumps(issue, sort_keys=True).encode()).hexdigest()[:12]
        result.append({**issue, "token": f"r{regions['revision']}:{issue['block_id']}:{issue['code']}:{digest}"})
    return result
