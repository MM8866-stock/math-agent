"""确认裁剪后按冻结路径逐题识别，并一次性发布候选题。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import os
import uuid

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.models import (
    AuditEvent,
    CandidateStatus,
    File,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ProcessingArtifact,
    QuestionCandidate,
    QuestionType,
)
from app.services.imports.recognition import MODE_VISION, load_frozen_model, pipeline_version, PIPELINE_REGION
from app.services.imports.stages.layout import _json_content, _run_async
from app.services.imports.stages.prepare_pdf import ImportStageError, ImportStageSuperseded, _open_file_record
from app.services.settings.model_providers import get_model_http_gateway

ATTEMPT_LEASE_SECONDS = 600

_EXTRACT_SCHEMA = (
    '{"question_no":"1","stem_markdown":"...","options":[{"label":"A","text":"..."}],'
    '"answer":"","solution":"","formulas":[],"figure_refs":[],"problems":[]}'
)


def run_extracting_questions(db: Session, job_id: uuid.UUID, *, extractor=None) -> None:
    """逐题识别。任一题失败只保留该题错误，不发布半份候选题。"""

    attempt = _claim(db, job_id)
    if attempt is None:
        return
    job = db.get(ImportJob, job_id)
    regions = (job.stage_outputs or {}).get("regions") if job else None
    if not isinstance(regions, dict) or regions.get("confirmed_revision") != regions.get("revision"):
        _fail(db, attempt, "REGION_NOT_CONFIRMED", "裁剪清单尚未确认")
        return
    manifest = _manifest(db, regions)
    mode = (job.stage_inputs or {}).get("recognition_mode")
    results: list[dict] = []
    state = dict((job.stage_states or {}).get("extracting_questions") or {})
    progress = dict(state.get("questions") or {})
    total = len(manifest["questions"])
    for index, question in enumerate(manifest["questions"], start=1):
        if not question.get("valid"):
            _fail(db, attempt, "REGION_INVALID", "确认清单仍包含无效区域")
            return
        key = question["question_key"]
        saved = progress.get(key) or {}
        if saved.get("status") == "succeeded" and saved.get("revision") == regions["revision"]:
            # 上一轮已经识别过的题直接复用：重试不会把同一道题再调一遍模型。
            results.append(saved["result"])
            _record_progress(db, attempt, progress, index, total)
            continue
        try:
            result = _extract_one(db, job, question, regions, mode, extractor)
        except Exception as exc:
            progress[key] = {"status": "failed", "revision": regions["revision"], "message": str(exc)}
            _remember(db, attempt, progress, failed_key=key, message=str(exc))
            return
        progress[key] = {"status": "succeeded", "revision": regions["revision"], "result": result}
        results.append(result)
        _record_progress(db, attempt, progress, index, total)
    # 整份都识别不出题干，说明模型没有按约定字段返回（或图片不可读）。这时发布
    # 候选题只会把空壳当成功，宁可让任务失败并留下原因。
    if results and all(not result["stem_markdown"] for result in results):
        _fail(
            db,
            attempt,
            "QUESTION_EXTRACT_EMPTY",
            "全部题目都没有识别出题干，已停止发布候选题",
        )
        return
    _publish_candidates(db, attempt, results, mode, regions)


def _extract_one(db, job, question, regions, mode, extractor) -> dict:
    crop = (regions.get("crops") or {}).get(question["question_key"]) or {}
    pdf = _artifact_bytes(db, crop.get("pdf_artifact_id"))
    images = [_artifact_bytes(db, artifact_id) for artifact_id in crop.get("preview_artifact_ids") or []]
    if extractor is not None:
        result = extractor(question, images, pdf, mode)
    elif mode == MODE_VISION:
        result = _run_async(_vision_extract(db, job, question, images))
    else:
        result = _mineru_extract(db, job, question, pdf)
    return _validated_result(question, result, crop)


def _validated_result(question: dict, result: dict, crop: dict) -> dict:
    if not isinstance(result, dict):
        raise ImportStageError("QUESTION_EXTRACT_INVALID", "题目识别结果无效", retryable=True)
    stem = result.get("stem_markdown") if isinstance(result.get("stem_markdown"), str) else ""
    options = result.get("options") if isinstance(result.get("options"), list) else []
    problems = result.get("problems") if isinstance(result.get("problems"), list) else []
    if not stem:
        problems = [*problems, "missing_stem"]
    if result.get("figure_refs"):
        # 先裁题流水线还没有图形区域资产：带图形的题必须进人工审核，既不能拿整题
        # 裁剪图冒充图形，也不能只凭模型的文字线索就当成完整题发布。
        problems = [*problems, "figure_asset_missing"]
    return {
        "question_key": question["question_key"],
        "source_order": question["source_order"],
        "question_no": result.get("question_no") or question.get("question_no"),
        "stem_markdown": stem,
        "options": [item for item in options if isinstance(item, dict)],
        "answer": result.get("answer") if isinstance(result.get("answer"), str) else "",
        "solution": result.get("solution") if isinstance(result.get("solution"), str) else "",
        "formulas": result.get("formulas") if isinstance(result.get("formulas"), list) else [],
        "figure_refs": result.get("figure_refs") if isinstance(result.get("figure_refs"), list) else [],
        "problems": [str(item) for item in problems],
        "parts": question["parts"],
        "crop": crop,
    }


def _vision_prompt() -> str:
    """逐题视觉识别的提示词：必须给出字段模式，模型自创键名会导致题干全空。"""

    return (
        "下面这些图片是同一道题的裁剪。只根据图片里能看到的内容整理，缺失字段留空，"
        "不要补写，也不要引用其他题。返回 JSON："
        + _EXTRACT_SCHEMA
    )


async def _vision_extract(db, job, question, images: list[bytes]) -> dict:
    import base64

    model = load_frozen_model(db, (job.stage_inputs or {}).get("extract_binding"), images=True)
    content: list[dict[str, object]] = [{
        "type": "text",
        "text": _vision_prompt(),
    }]
    for image in images:
        content.append({
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64," + base64.b64encode(image).decode("ascii")},
        })
    payload = await get_model_http_gateway().chat(
        api_url=model.api_url,
        api_key=model.api_key,
        model=model.model_name,
        messages=[{"role": "user", "content": content}],
        temperature=0,
        top_p=1,
        max_output_tokens=model.max_output_tokens,
        response_format="json_object",
        api_path=model.api_path,
        timeout_seconds=model.timeout_seconds,
        api_style=model.api_style,
        custom_headers=model.custom_headers,
    )
    return _json_content(payload)


def _mineru_extract(db, job, question, pdf: bytes) -> dict:
    """逐题 PDF 交给 MinerU，再让共用的文本模型整理成统一结构。"""

    import tempfile
    from pathlib import Path

    from app.pipeline.mineru_client import MinerUClient, MinerUError

    client = MinerUClient()
    try:
        with tempfile.TemporaryDirectory(prefix="mineru-question-") as temp_dir:
            path = Path(temp_dir) / f"{question['question_key']}.pdf"
            path.write_bytes(pdf)
            batch_id = _run_async(client.submit_file(path))
            result = _run_async(client.poll_result(batch_id, Path(temp_dir) / "result"))
            markdown = result.full_md
    except MinerUError as exc:
        error = ImportStageError(exc.code, exc.message, retryable=exc.retryable)
        raise error from exc
    if not markdown.strip():
        raise ImportStageError(
            "MINERU_QUESTION_EMPTY",
            f"题目 {question['question_key']} 的 MinerU 解析结果为空",
            retryable=True,
        )
    model = load_frozen_model(db, (job.stage_inputs or {}).get("extract_binding"), images=False)
    return _run_async(_structure_text(model, markdown))


async def _structure_text(model, markdown: str) -> dict:
    """只根据该题的 MinerU 文本整理字段，缺失内容留空。"""

    instruction = (
        "下面是一道题的 MinerU 文本。只根据这段文本整理内容，缺失字段留空，"
        "不要补写，也不要引用其他题。返回 JSON："
        + _EXTRACT_SCHEMA
    )
    payload = await get_model_http_gateway().chat(
        api_url=model.api_url,
        api_key=model.api_key,
        model=model.model_name,
        messages=[
            {"role": "system", "content": instruction},
            {"role": "user", "content": markdown[: model.max_input_chars]},
        ],
        temperature=0,
        top_p=1,
        max_output_tokens=model.max_output_tokens,
        response_format="json_object",
        api_path=model.api_path,
        timeout_seconds=model.timeout_seconds,
        api_style=model.api_style,
        custom_headers=model.custom_headers,
    )
    return _json_content(payload)


def _publish_candidates(db, attempt, results, mode, regions) -> None:
    job = db.get(ImportJob, attempt["job_id"], with_for_update=True)
    if job is None or job.cancel_requested:
        db.commit()
        raise ImportStageSuperseded("EXTRACT_SUPERSEDED", "逐题识别已不再适用", retryable=False)
    db.execute(delete(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id))
    for result in results:
        stem = result["stem_markdown"] or "（题干未识别）"
        problems = result["problems"]
        db.add(QuestionCandidate(
            import_job_id=job.id,
            source_order=result["source_order"],
            question_no=result["question_no"],
            page_range={"pages": [part["page_no"] for part in result["parts"]]},
            split_evidence={
                "question_key": result["question_key"],
                "revision": regions["revision"],
                "recognition_mode": mode,
                "regions": result["parts"],
                "crop_pdf_artifact_id": result["crop"].get("pdf_artifact_id"),
                "preview_artifact_ids": result["crop"].get("preview_artifact_ids") or [],
                "source_sha256": regions.get("source_sha256"),
                "figure_refs": result["figure_refs"] or [],
            },
            question_type=QuestionType.choice if result["options"] else QuestionType.subjective,
            stem_text=stem,
            options_json={"options": result["options"]} if result["options"] else None,
            answer_text=result["answer"] or None,
            solution_text=result["solution"] or None,
            formulas={"items": result["formulas"]} if result["formulas"] else None,
            figures=None,
            content_fingerprint=hashlib.sha256(f"{result['question_key']}\n{stem}".encode()).hexdigest(),
            confidence=Decimal("0.8000") if not problems else Decimal("0.4000"),
            hard_gate_failed=bool(problems),
            status=CandidateStatus.review_required if problems else CandidateStatus.processing,
            splitting_metrics={"recognition_mode": mode, "problems": problems},
        ))
    states = dict(job.stage_states or {})
    state = dict(states.get("extracting_questions") or {})
    if not _holds_attempt(state, attempt):
        db.rollback()
        raise ImportStageSuperseded("EXTRACT_SUPERSEDED", "逐题识别已由另一次执行接管", retryable=False)
    states["extracting_questions"] = {
        "status": "succeeded",
        "progress": 1,
        "question_count": len(results),
        "finished_count": len(results),
    }
    # 候选题已重新发布，下游输入已经变了：旧的向量/去重/分流结果必须作废，
    # 否则分流看到“已成功”就直接返回，新候选题拿不到向量也不会被分流。
    for stale in ("embedding", "deduplicating", "routing"):
        states.pop(stale, None)
    job.stage_states = states
    job.current_stage = ImportJobStage.embedding
    job.status = ImportJobStatus.running
    job.progress = max(job.progress, Decimal("0.5500"))
    job.error_code = None
    job.error_detail = None
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.questions_extracted", actor_role="system", import_job_id=job.id, paper_id=job.paper_id, evidence={"question_count": len(results), "recognition_mode": mode}))
    db.commit()


def _claim(db: Session, job_id: uuid.UUID):
    """占住识别阶段并写下租约，让对账知道这阶段还活着。"""

    job = db.get(ImportJob, job_id, with_for_update=True)
    if job is None or pipeline_version(job.stage_inputs) != PIPELINE_REGION:
        db.commit()
        return None
    if job.cancel_requested:
        job.status = ImportJobStatus.cancelled
        job.finished_at = datetime.now(timezone.utc)
        db.commit()
        return None
    if job.current_stage != ImportJobStage.extracting_questions:
        db.commit()
        raise ImportStageSuperseded("EXTRACT_SUPERSEDED", "逐题识别已不再适用", retryable=False)
    token = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    # 重试要能接着跑：认领时保留已经识别过的逐题进度，只更新租约与状态。
    states["extracting_questions"] = {
        **dict(states.get("extracting_questions") or {}),
        "status": "running",
        "attempt_token": token,
        "attempt_expires_at": (now + timedelta(seconds=ATTEMPT_LEASE_SECONDS)).isoformat(),
        "started_at": now.isoformat(),
        "error": None,
    }
    job.stage_states = states
    job.status = ImportJobStatus.running
    db.commit()
    return {"job_id": job_id, "token": token}


def _manifest(db, regions: dict) -> dict:
    artifact = db.get(ProcessingArtifact, uuid.UUID(str(regions["manifest_artifact_id"])))
    content = _artifact_bytes(db, artifact.id if artifact else None)
    manifest = json.loads(content)
    if not isinstance(manifest, dict):
        raise ImportStageError("REGION_MANIFEST_INVALID", "裁剪清单无效", retryable=False)
    return manifest


def _artifact_bytes(db, artifact_id) -> bytes:
    artifact = db.get(ProcessingArtifact, uuid.UUID(str(artifact_id)))
    file_rec = db.get(File, artifact.file_id) if artifact else None
    if file_rec is None:
        raise ImportStageError("CROP_ARTIFACT_MISSING", "裁剪产物不存在", retryable=False)
    file_fd = _open_file_record(file_rec)
    try:
        chunks = []
        while chunk := os.read(file_fd, 1024 * 1024):
            chunks.append(chunk)
    finally:
        os.close(file_fd)
    content = b"".join(chunks)
    if hashlib.sha256(content).hexdigest() != file_rec.sha256:
        raise ImportStageError("CROP_ARTIFACT_CHANGED", "裁剪产物已变化", retryable=False)
    return content


def _remember(db, attempt, progress, *, failed_key: str, message: str) -> None:
    db.rollback()
    job = db.get(ImportJob, attempt["job_id"], with_for_update=True)
    if job is None:
        db.commit()
        return
    states = dict(job.stage_states or {})
    state = dict(states.get("extracting_questions") or {})
    if not _holds_attempt(state, attempt):
        db.rollback()
        return
    states["extracting_questions"] = {"status": "failed", "questions": progress}
    job.stage_states = states
    job.status = ImportJobStatus.failed
    job.current_stage = ImportJobStage.extracting_questions
    job.error_code = "QUESTION_EXTRACT_FAILED"
    job.error_detail = {"message": message, "question_key": failed_key, "retryable": True}
    job.finished_at = datetime.now(timezone.utc)
    db.commit()


def _fail(db, attempt, code: str, message: str) -> None:
    # 被接管的执行不能写失败状态：那会把正在跑的另一次执行的进度覆盖掉。
    job = db.get(ImportJob, attempt["job_id"])
    state = dict(((job.stage_states or {}).get("extracting_questions") or {})) if job else {}
    if not _holds_attempt(state, attempt):
        return
    _remember(db, attempt, {}, failed_key="", message=message)
    job = db.get(ImportJob, attempt["job_id"])
    if job is not None:
        job.error_code = code
        db.commit()


def _record_progress(db, attempt, progress, done: int, total: int) -> None:
    """每完成一题就把进度写回数据库并续租。

    识别是逐题调模型的长阶段：状态只留在内存里，界面看不到进度，对账还会以为
    任务卡死而反复重派，同一个任务会被并发跑好几遍。进度与租约都必须落库。
    """

    job = db.get(ImportJob, attempt["job_id"], with_for_update=True)
    if job is None:
        db.commit()
        return
    states = dict(job.stage_states or {})
    state = dict(states.get("extracting_questions") or {})
    if not _holds_attempt(state, attempt):
        db.rollback()
        raise ImportStageSuperseded("EXTRACT_SUPERSEDED", "逐题识别已由另一次执行接管", retryable=False)
    state.update(
        {
            "questions": dict(progress),
            "finished_count": done,
            "question_count": total,
            "attempt_expires_at": (
                datetime.now(timezone.utc) + timedelta(seconds=ATTEMPT_LEASE_SECONDS)
            ).isoformat(),
        }
    )
    states["extracting_questions"] = state
    job.stage_states = states
    db.commit()


def _holds_attempt(state: dict, attempt: dict) -> bool:
    """这次执行是否还持有该阶段的租约。"""

    token = state.get("attempt_token")
    return token is None or token == attempt.get("token")
