"""裁剪清单的读取、保存、预览和确认。"""

from __future__ import annotations

import json
import uuid

from sqlalchemy.orm import Session

from app.models import ImportBatch, ImportJob, ImportJobStage, ImportJobStatus, ImportJobType
from app.services.imports.question_crops import CropError, changed_question_keys, crop_question, render_page_preview
from app.services.imports.question_regions import (
    RegionManifestError,
    low_confidence_tokens,
    manifest_errors,
    parse_region_manifest,
)
from app.services.imports.stages.extract import _artifact_bytes
from app.services.imports.recognition import MODE_VISION, frozen_binding_reason
from app.services.imports.stages.layout import _page_count, _read_standard_pdf, _store_json, _store_question
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.utils.errors import BusinessError, ErrorCode


def region_detail(db: Session, job_id: uuid.UUID, identity) -> dict:
    job = _job_for_actor(db, job_id, identity)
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


def page_preview(db: Session, job_id: uuid.UUID, page_no: int, identity) -> bytes:
    job = _job_for_actor(db, job_id, identity)
    pdf_bytes, _sha = _read_standard_pdf(db, {"job_id": job.id})
    try:
        return render_page_preview(pdf_bytes, page_no)
    except CropError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc


def question_preview(db: Session, job_id: uuid.UUID, question_key: str, part: int, identity) -> bytes:
    job = _job_for_actor(db, job_id, identity)
    regions = _regions(job)
    crop = (regions.get("crops") or {}).get(question_key)
    if not isinstance(crop, dict):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "题目裁剪不存在")
    ids = crop.get("preview_artifact_ids") or []
    if part < 0 or part >= len(ids):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪片段不存在")
    return _artifact_bytes(db, ids[part])


def save_regions(db: Session, job_id: uuid.UUID, expected_revision: int, payload: dict, identity) -> dict:
    job = _job_for_actor(db, job_id, identity, lock=True)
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
    previous = _manifest(db, regions)
    revision = int(regions["revision"]) + 1
    crops = dict(regions.get("crops") or {})
    changed = changed_question_keys(previous, manifest)
    for question in manifest["questions"]:
        key = question["question_key"]
        if key not in changed:
            continue
        crops.pop(key, None)
        if not question["valid"]:
            continue
        try:
            pdf, previews = crop_question(pdf_bytes, question["parts"])
        except CropError as exc:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
        crops[key] = _store_question(db, job, question, pdf, previews, source_sha, revision)
    for key in list(crops):
        if key not in {question["question_key"] for question in manifest["questions"]}:
            crops.pop(key, None)
    artifact = _store_json(db, job, manifest, revision, source_sha)
    outputs = dict(job.stage_outputs or {})
    outputs["regions"] = {**regions, "revision": revision, "manifest_artifact_id": str(artifact.id), "crops": crops}
    job.stage_outputs = outputs
    db.commit()
    return region_detail(db, job.id, identity)


def confirm_regions(db: Session, job_id: uuid.UUID, expected_revision: int, accepted: list[str], identity) -> dict:
    job = _job_for_actor(db, job_id, identity, lock=True)
    regions = _regions(job)
    if regions.get("confirmed_revision") == expected_revision and job.status is not ImportJobStatus.awaiting_region_review:
        db.commit()
        return {"confirmed": True, "dispatched": False, "revision": expected_revision}
    if job.status is not ImportJobStatus.awaiting_region_review:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前任务不在裁剪确认阶段")
    if regions.get("revision") != expected_revision:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪清单不是最新修订")
    manifest = _manifest(db, regions)
    errors = manifest_errors(manifest)
    if errors:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "仍有无效裁剪区域")
    required = set(low_confidence_tokens(manifest))
    if not required.issubset(set(accepted)):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "低置信区域尚未明确接受")
    # 模型在创建后换掉或停用时先说明原因，别等逐题识别跑到一半才失败。
    reason = frozen_binding_reason(
        db,
        (job.stage_inputs or {}).get("extract_binding"),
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


def _job_for_actor(db: Session, job_id: uuid.UUID, identity, *, lock: bool = False) -> ImportJob:
    job = db.get(ImportJob, job_id, with_for_update=lock)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    if identity.role.value != "admin":
        batch = db.get(ImportBatch, job.batch_id)
        if job.job_type is not ImportJobType.initial_import or batch is None or batch.created_by != identity.user_id:
            raise BusinessError(ErrorCode.PERMISSION_DENIED, "无权访问该导入任务的裁剪")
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
