"""仅对相同来源、模型、窗口内容与前序上下文的 V3 失败续跑复用已验收单窗。"""
import hashlib
import json

from app.models import File, ImportJob, ImportJobStage, ImportJobStatus
from app.services.imports.artifacts import find_artifact, get_or_create_artifact, store_binary_asset
from app.services.imports.limits import MAX_ASSET_BYTES

KIND = "layout_verified_window"


def fingerprint(attempt, request_text, instruction, images, *, prior_payload=None):
    inputs = attempt["stage_inputs"]
    value = {
        "schema": "verified-window-v2", "source": attempt["source_sha256"],
        "prior_payload": prior_payload,
        "layout": attempt["mineru_layout"]["artifact_sha256"], "config": inputs["layout_config"],
        "binding": inputs["layout_binding"], "prompt": instruction, "request": request_text,
        "images": [hashlib.sha256(image).hexdigest() for image in images],
    }
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def save(db, job, key, payload):
    if find_artifact(db, job.id, KIND, key):
        return
    content = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
    stored = store_binary_asset(content, suffix=".json", filename="verified-window.json",
                                mime_type="application/json", max_bytes=MAX_ASSET_BYTES)
    file = File(storage_key=stored.storage_key, original_filename=stored.original_filename, mime_type="application/json",
                size_bytes=stored.size_bytes, sha256=stored.sha256, file_type=KIND)
    db.add(file)
    db.flush()
    get_or_create_artifact(db, job.id, KIND, key, file_id=file.id, stage=ImportJobStage.locating_questions,
                           checksum=file.sha256)


def load(db, job_id, key):
    from app.services.imports.stages.extract import _artifact_bytes
    from app.services.imports.stages.prepare_pdf import ImportStageError

    job = db.get(ImportJob, job_id)
    artifact = find_artifact(db, job.id, KIND, key)
    if not artifact and job.parent_job_id and job.stage_inputs.get("reprocess_mode") == "relocate":
        parent = db.get(ImportJob, job.parent_job_id)
        if (parent and parent.paper_id == job.paper_id and parent.status == ImportJobStatus.failed
                and parent.current_stage == ImportJobStage.locating_questions):
            artifact = find_artifact(db, parent.id, KIND, key)
    if artifact is None or artifact.stage != ImportJobStage.locating_questions:
        return None
    file = db.get(File, artifact.file_id)
    if not file or file.file_type != KIND or file.sha256 != artifact.checksum or file.size_bytes > MAX_ASSET_BYTES:
        raise ImportStageError("REGION_LAYOUT_INVALID", "已验收窗口文件不匹配，停止重复调用", retryable=False)
    return json.loads(_artifact_bytes(db, artifact.id)), str(artifact.id)
