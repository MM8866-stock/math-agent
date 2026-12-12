"""只读展示历史双路对照结果、素材与既有人工评价。"""

from __future__ import annotations

import hashlib
import os
import uuid

from sqlalchemy.orm import Session

from app.models import File, ImportJob, Paper, ProcessingArtifact
from app.services.imports.limits import MAX_ASSET_BYTES
from app.services.imports.recognition import EVALUATION_FLAG, RETIRED_RECOGNITION_MESSAGE, evaluation_enabled
from app.services.imports.stages.prepare_pdf import ImportStageError, _open_file_record
from app.services.questions.source_review import assert_mineru_actor, is_mineru_region_job
from app.utils.errors import BusinessError, ErrorCode


def summarize(rows: list[dict], prep_seconds: float | None, wait_seconds: float | None) -> dict:
    """按当前结果计算顶部计数与累计耗时；未知耗时不估算。"""

    def seconds(side: str, field: str = "seconds") -> float | None:
        values = [
            row[side].get(field)
            for row in rows
            if isinstance(row.get(side), dict) and isinstance(row[side].get(field), (int, float))
        ]
        return round(sum(values), 3) if values else None

    def status_count(side: str, status: str) -> int:
        return sum(1 for row in rows if (row.get(side) or {}).get("status") == status)

    evaluated = sum(1 for row in rows if (row.get("evaluation") or {}).get("verdict") not in {None, "pending"})
    return {
        "question_count": len(rows),
        "a_succeeded": status_count("a", "succeeded"),
        "a_failed": status_count("a", "failed"),
        "b_succeeded": status_count("b", "succeeded"),
        "b_failed": status_count("b", "failed"),
        "a_seconds_total": seconds("a"),
        "b_seconds_total": seconds("b"),
        "b_mineru_seconds_total": seconds("b", "mineru_seconds"),
        "b_llm_seconds_total": seconds("b", "llm_seconds"),
        "shared_prep_seconds": prep_seconds,
        "document_wait_seconds": wait_seconds,
        "evaluated": evaluated,
        "pending_evaluation": len(rows) - evaluated,
    }


def _question_pdf(images: list[bytes]) -> bytes:
    """把本题原图封装成逐题 PDF（每张图一页），不附加隐藏文本层。"""

    import fitz

    if not images:
        raise ImportStageError("QUESTION_EXTRACT_INVALID", "本题没有可封装的图片", retryable=False)
    document = fitz.open()
    try:
        for image in images:
            pixmap = fitz.Pixmap(image)
            page = document.new_page(width=pixmap.width, height=pixmap.height)
            page.insert_image(fitz.Rect(0, 0, pixmap.width, pixmap.height), stream=image)
        content = document.tobytes()
    finally:
        document.close()
    if not content.startswith(b"%PDF"):
        raise ImportStageError("QUESTION_EXTRACT_INVALID", "逐题 PDF 封装失败", retryable=True)
    return content


def asset_url(job_id: uuid.UUID, question_key: str, asset_key: str) -> str:
    """返回对照识别素材的下载地址。"""
    return f"/api/v1/imports/{job_id}/recognition-evaluation/{question_key}/assets/{asset_key}"


def evaluation_job(db: Session, job_id: uuid.UUID, identity) -> ImportJob:
    """读取实验任务并按现有规则校验访问权限。"""

    job = db.get(ImportJob, job_id)
    if job is None or not evaluation_enabled(job.stage_inputs):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "识别对照任务不存在")
    if is_mineru_region_job(job.stage_inputs):
        assert_mineru_actor(db, job, identity)
    return job


def evaluation_detail(db: Session, job_id: uuid.UUID, identity) -> dict:
    """对比页数据：题数、计数、耗时、两路结果与当前评价。"""

    job = evaluation_job(db, job_id, identity)
    stored = _stored_evaluation(job)
    questions = stored.get("questions") if isinstance(stored.get("questions"), dict) else {}
    rows = [
        _public_question(job, key, entry)
        for key, entry in sorted(questions.items(), key=lambda item: _sort_key(item[0], item[1]))
    ]
    paper = db.get(Paper, job.paper_id)
    return {
        "job_id": str(job.id),
        "paper_id": str(job.paper_id),
        "paper_title": paper.paper_title if paper is not None else None,
        "status": job.status.value,
        "source": stored.get("source"),
        "source_edition": (job.stage_inputs or {}).get("source_edition"),
        "shared_prep_seconds": stored.get("shared_prep_seconds"),
        "document_wait_seconds": stored.get("document_wait_seconds"),
        "summary": summarize(rows, stored.get("shared_prep_seconds"), stored.get("document_wait_seconds")),
        "questions": rows,
    }


def _public_question(job: ImportJob, question_key: str, entry: dict) -> dict:
    if not isinstance(entry, dict):
        entry = {}
    b_side = entry.get("b") if isinstance(entry.get("b"), dict) else {}
    return {
        "question_key": question_key,
        "source_order": entry.get("source_order"),
        "question_no": entry.get("question_no"),
        "parts": entry.get("parts") or [],
        "images": [_public_asset(job, question_key, item) for item in entry.get("images") or []],
        "a": entry.get("a") if isinstance(entry.get("a"), dict) else None,
        "b": {
            **b_side,
            "markdown_images": [
                _public_asset(job, question_key, item) for item in b_side.get("markdown_images") or []
            ],
        } if b_side else None,
        "evaluation": entry.get("evaluation") or {"verdict": "pending", "note": ""},
    }


def _public_asset(job: ImportJob, question_key: str, item: object) -> dict:
    if not isinstance(item, dict):
        return {}
    asset_key = item.get("asset_key")
    return {
        **item,
        "url": asset_url(job.id, question_key, str(asset_key)) if isinstance(asset_key, str) else None,
    }


def _sort_key(question_key: str, entry: object) -> tuple:
    order = entry.get("source_order") if isinstance(entry, dict) else None
    return (0, order, question_key) if isinstance(order, int) else (1, 0, question_key)


def _stored_evaluation(job: ImportJob) -> dict:
    if not isinstance(job.stage_outputs, dict):
        return {}
    stored = job.stage_outputs.get(EVALUATION_FLAG)
    return stored if isinstance(stored, dict) else {}


def evaluation_asset(db: Session, job_id: uuid.UUID, question_key: str, asset_key: str, identity) -> bytes:
    """按对比页记录的产物读取原图或 MinerU 图片，不按任意产物编号取值。"""

    job = evaluation_job(db, job_id, identity)
    stored = _stored_evaluation(job)
    questions = stored.get("questions") if isinstance(stored.get("questions"), dict) else {}
    entry = questions.get(question_key)
    if not isinstance(entry, dict):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "识别对照题目不存在")
    candidates = [
        *(entry.get("images") or []),
        *((entry.get("b") or {}).get("markdown_images") or [] if isinstance(entry.get("b"), dict) else []),
    ]
    artifact_id = next(
        (
            item.get("artifact_id")
            for item in candidates
            if isinstance(item, dict) and item.get("asset_key") == asset_key
        ),
        None,
    )
    if not isinstance(artifact_id, str):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "识别对照图片不存在")
    try:
        artifact = db.get(ProcessingArtifact, uuid.UUID(artifact_id))
    except ValueError as exc:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "识别对照图片不存在") from exc
    if artifact is None or artifact.import_job_id != job.id:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "识别对照图片不存在")
    file_rec = db.get(File, artifact.file_id)
    if file_rec is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "识别对照图片不存在")
    file_fd = _open_file_record(file_rec)
    try:
        os.lseek(file_fd, 0, os.SEEK_SET)
        content = os.read(file_fd, MAX_ASSET_BYTES + 1)
    finally:
        os.close(file_fd)
    if len(content) > MAX_ASSET_BYTES or hashlib.sha256(content).hexdigest() != file_rec.sha256:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "识别对照图片不存在")
    return content


def save_evaluation(db: Session, job_id: uuid.UUID, question_key: str, verdict: str, note: str, identity) -> dict:
    """旧入口继续鉴权，历史评价保持只读。"""
    evaluation_job(db, job_id, identity)
    raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, RETIRED_RECOGNITION_MESSAGE)
