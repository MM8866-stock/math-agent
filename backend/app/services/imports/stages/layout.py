"""定位题目区域、生成逐题文件，并在人工确认前暂停。"""

from __future__ import annotations

import asyncio
from decimal import Decimal

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import uuid

from sqlalchemy.orm import Session

from app.models import AuditEvent, File, ImportJob, ImportJobStage, ImportJobStatus, ProcessingArtifact
from app.services.imports.artifacts import get_or_create_artifact, store_binary_asset
from app.services.imports.question_crops import CropError, crop_question
from app.services.imports.question_regions import RegionManifestError, parse_region_manifest
from app.services.imports.recognition import PIPELINE_REGION, load_frozen_model, pipeline_version
from app.services.imports.stages.prepare_pdf import ImportStageError, ImportStageSuperseded, _open_file_record
from app.services.settings.model_providers import get_model_http_gateway
from app.utils.errors import BusinessError

ATTEMPT_LEASE_SECONDS = 600
_MAX_ASSET_BYTES = 8 * 1024 * 1024

def run_locating_questions(db: Session, job_id: uuid.UUID, *, locator=None) -> None:
    """渲染整页并保存区域清单。确认前不调用逐题识别。"""

    attempt = _claim(db, job_id)
    if attempt is None:
        return
    try:
        pdf_bytes, source_sha = _read_standard_pdf(db, attempt)
        manifest = parse_region_manifest(
            _locate(db, attempt, pdf_bytes, locator),
            page_count=_page_count(pdf_bytes),
        )
        _publish(db, attempt, pdf_bytes, source_sha, manifest)
    except ImportStageSuperseded:
        raise
    except (ImportStageError, RegionManifestError, CropError, BusinessError) as exc:
        _fail(db, attempt, exc)
    except Exception as exc:
        _fail(db, attempt, exc)


def _claim(db: Session, job_id: uuid.UUID):
    job = db.get(ImportJob, job_id, with_for_update=True)
    if job is None or pipeline_version(job.stage_inputs) != PIPELINE_REGION:
        db.commit()
        return None
    if job.cancel_requested:
        job.status = ImportJobStatus.cancelled
        job.finished_at = datetime.now(timezone.utc)
        db.commit()
        return None
    if job.current_stage != ImportJobStage.locating_questions:
        db.commit()
        raise ImportStageSuperseded("REGION_STAGE_SUPERSEDED", "题目定位已不再适用", retryable=False)
    token = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    states["locating_questions"] = {
        "status": "running",
        "attempt_token": token,
        "attempt_expires_at": (now + timedelta(seconds=ATTEMPT_LEASE_SECONDS)).isoformat(),
        "started_at": now.isoformat(),
    }
    job.stage_states = states
    job.status = ImportJobStatus.running
    db.commit()
    return {"job_id": job_id, "token": token, "stage_inputs": dict(job.stage_inputs or {})}


def _locate(db: Session, attempt: dict, pdf_bytes: bytes, locator) -> dict:
    if locator is not None:
        return locator(pdf_bytes)
    from app.services.imports.question_crops import render_page_preview

    model = load_frozen_model(db, attempt["stage_inputs"].get("layout_binding"), images=True)
    pages = []
    page_count = _page_count(pdf_bytes)
    for page_no in range(1, page_count + 1):
        pages.append(render_page_preview(pdf_bytes, page_no))
    raw = _run_async(_request_layout(model, pages))
    if isinstance(raw, dict) and raw.get("schema_version"):
        return raw
    raise ImportStageError("REGION_LAYOUT_INVALID", "题目定位结果无法解析", retryable=True)


async def _request_layout(model, pages: list[bytes]) -> dict:
    import base64

    content: list[dict[str, object]] = [{
        "type": "text",
        "text": (
            "只根据这些页面图片返回 question-regions-v1 JSON。"
            "坐标是每页宽高的 0 到 1000，跨页题使用同一个 question_key。"
            "不要输出题目正文。"
        ),
    }]
    for image in pages:
        encoded = base64.b64encode(image).decode("ascii")
        content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{encoded}"},
        })
    payload = await get_model_http_gateway().chat(
        api_url=model.api_url,
        api_key=model.api_key,
        model=model.model_name,
        messages=[{"role": "user", "content": content}],
        temperature=model.temperature,
        top_p=model.top_p,
        max_output_tokens=model.max_output_tokens,
        response_format=model.response_format,
        api_path=model.api_path,
        timeout_seconds=model.timeout_seconds,
        api_style=model.api_style,
        custom_headers=model.custom_headers,
    )
    return _json_content(payload)


def _publish(db: Session, attempt: dict, pdf_bytes: bytes, source_sha: str, manifest: dict) -> None:
    job = db.get(ImportJob, attempt["job_id"], with_for_update=True)
    state = ((job.stage_states or {}).get("locating_questions") or {}) if job else {}
    if job is None or state.get("attempt_token") != attempt["token"] or job.cancel_requested:
        db.commit()
        raise ImportStageSuperseded("REGION_STAGE_SUPERSEDED", "题目定位已不再适用", retryable=False)
    crops = {}
    for question in manifest["questions"]:
        if not question["valid"]:
            continue
        pdf, previews = crop_question(pdf_bytes, question["parts"])
        crops[question["question_key"]] = _store_question(db, job, question, pdf, previews, source_sha, 1)
    manifest_artifact = _store_json(db, job, manifest, 1, source_sha)
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    states["locating_questions"] = {**state, "status": "succeeded", "progress": 1, "finished_at": now.isoformat()}
    states["cropping_questions"] = {"status": "succeeded", "progress": 1, "finished_at": now.isoformat()}
    outputs = dict(job.stage_outputs or {})
    outputs["regions"] = {
        "revision": 1,
        "confirmed_revision": None,
        "source_sha256": source_sha,
        "manifest_artifact_id": str(manifest_artifact.id),
        "crops": crops,
        "original_manifest": manifest,
    }
    job.stage_states = states
    job.stage_outputs = outputs
    job.status = ImportJobStatus.awaiting_region_review
    job.current_stage = ImportJobStage.awaiting_region_review
    job.progress = max(job.progress, Decimal("0.4000"))
    db.add(AuditEvent(
        entity_type="import_job",
        entity_id=job.id,
        action="import.region_review_ready",
        actor_role="system",
        import_job_id=job.id,
        paper_id=job.paper_id,
        evidence={"revision": 1, "question_count": len(manifest["questions"])},
    ))
    db.commit()


def _store_question(db, job, question, pdf: bytes, previews: list[bytes], source_sha: str, revision: int) -> dict:
    pdf_artifact = _persist(db, job, pdf, ".pdf", "application/pdf", f"{question['question_key']}.pdf", "question_crop_pdf", f"crop-pdf-{question['question_key']}-r{revision}", question, source_sha, revision)
    preview_ids = []
    for index, preview in enumerate(previews):
        artifact = _persist(db, job, preview, ".png", "image/png", f"{question['question_key']}-{index}.png", "question_crop_preview", f"crop-img-{question['question_key']}-{index}-r{revision}", question, source_sha, revision)
        preview_ids.append(str(artifact.id))
    return {"pdf_artifact_id": str(pdf_artifact.id), "preview_artifact_ids": preview_ids, "checksum": hashlib.sha256(pdf).hexdigest()}


def _store_json(db, job, manifest, revision: int, source_sha: str):
    content = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode()
    return _persist(db, job, content, ".json", "application/json", "regions.json", "question_region_manifest", f"regions-r{revision}", {}, source_sha, revision)


def _persist(db, job, content: bytes, suffix: str, mime: str, filename: str, artifact_type: str, version: str, question: dict, source_sha: str, revision: int):
    stored = store_binary_asset(content, suffix=suffix, filename=filename, mime_type=mime, max_bytes=_MAX_ASSET_BYTES)
    file_rec = File(
        storage_key=stored.storage_key,
        original_filename=stored.original_filename,
        mime_type=mime,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        file_type=artifact_type,
    )
    db.add(file_rec)
    db.flush()
    return get_or_create_artifact(
        db,
        job.id,
        artifact_type,
        version,
        file_id=file_rec.id,
        stage=ImportJobStage.cropping_questions,
        checksum=stored.sha256,
        artifact_metadata={
            "question_key": question.get("question_key"),
            "revision": revision,
            "source_sha256": source_sha,
            "recognition_mode": (job.stage_inputs or {}).get("recognition_mode"),
            "parts": question.get("parts") or [],
        },
    )


def _read_standard_pdf(db: Session, attempt: dict) -> tuple[bytes, str]:
    job = db.get(ImportJob, attempt["job_id"])
    outputs = (job.stage_outputs or {}).get("preparing_pdf") if job else None
    if not isinstance(outputs, dict):
        raise ImportStageError("STANDARD_PDF_MISSING", "标准 PDF 不存在", retryable=False)
    artifact = db.get(ProcessingArtifact, uuid.UUID(outputs["artifact_id"]))
    file_rec = db.get(File, artifact.file_id) if artifact else None
    if file_rec is None or artifact.checksum != file_rec.sha256:
        raise ImportStageError("STANDARD_PDF_MISSING", "标准 PDF 校验失败", retryable=False)
    file_fd = _open_file_record(file_rec)
    try:
        chunks = []
        while chunk := os.read(file_fd, 1024 * 1024):
            chunks.append(chunk)
    finally:
        os.close(file_fd)
    content = b"".join(chunks)
    if hashlib.sha256(content).hexdigest() != file_rec.sha256:
        raise ImportStageError("STANDARD_PDF_CHANGED", "标准 PDF 已变化", retryable=False)
    return content, file_rec.sha256


def _page_count(pdf_bytes: bytes) -> int:
    import fitz

    document = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        return document.page_count
    finally:
        document.close()


def _json_content(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise ImportStageError("REGION_LAYOUT_INVALID", "题目定位结果无法解析", retryable=True)
    choices = payload.get("choices")
    content = choices[0].get("message", {}).get("content") if isinstance(choices, list) and choices else None
    if isinstance(content, dict):
        return content
    if not isinstance(content, str):
        raise ImportStageError("REGION_LAYOUT_INVALID", "题目定位结果无法解析", retryable=True)
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ImportStageError("REGION_LAYOUT_INVALID", "题目定位结果无法解析", retryable=True) from exc
    if not isinstance(parsed, dict):
        raise ImportStageError("REGION_LAYOUT_INVALID", "题目定位结果无法解析", retryable=True)
    return parsed


def _fail(db: Session, attempt: dict, exc: Exception) -> None:
    db.rollback()
    job = db.get(ImportJob, attempt["job_id"], with_for_update=True)
    if job is None:
        db.commit()
        return
    code = getattr(exc, "code", None) or "REGION_LAYOUT_FAILED"
    code = getattr(code, "value", code)
    message = getattr(exc, "safe_message", None) or getattr(exc, "message", None) or str(exc)
    states = dict(job.stage_states or {})
    states["locating_questions"] = {"status": "failed", "error": {"code": code, "message": message, "retryable": True}}
    job.stage_states = states
    job.status = ImportJobStatus.failed
    job.current_stage = ImportJobStage.locating_questions
    job.error_code = str(code)[:64]
    job.error_detail = {"message": message, "retryable": True}
    job.finished_at = datetime.now(timezone.utc)
    db.commit()


def _run_async(awaitable):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)
    raise ImportStageError("ASYNC_CONTEXT_UNSUPPORTED", "定位阶段不能在事件循环中调用", retryable=False)
