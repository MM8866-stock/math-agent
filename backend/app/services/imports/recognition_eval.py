"""临时双路识别对照：逐题 A=原图→视觉 LLM，B=逐题 PDF→MinerU→文本 LLM。

只复用底层识别函数，不生成候选题、不写向量、不改试卷正式关联。结果保存在
``stage_outputs["recognition_evaluation"]``，每题处理后立即提交；耗时用本地计时，
测不到的时间留空。评价只保留当前值。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import PurePosixPath
import re
import tempfile
import time
import uuid

from sqlalchemy.orm import Session

from app.models import (
    AuditEvent,
    File,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    Paper,
    ProcessingArtifact,
)
from app.services.imports.artifacts import get_or_create_artifact, store_binary_asset
from app.services.imports.limits import MAX_ASSET_BYTES
from app.services.imports.recognition import (
    EVALUATION_FLAG,
    EVALUATION_TEXT_BINDING,
    PIPELINE_ZJW_QUESTION,
    evaluation_enabled,
    load_frozen_model,
    pipeline_version,
)
from app.services.imports.stages.extract import (
    _artifact_bytes,
    _manifest,
    _structure_text,
    _validated_result,
    _vision_extract,
    safe_extract_error,
)
from app.services.imports.stages.layout import _run_async
from app.services.imports.stages.prepare_pdf import (
    ImportStageError,
    ImportStageSuperseded,
    _open_file_record,
)
from app.services.questions.source_review import assert_mineru_actor, is_mineru_region_job
from app.services.zjw.question_llm import (
    _cookie_for,
    _ensure_not_restricted,
    _fetch_page,
    _persist_png,
    _prepare_question,
    _questions,
    _recognize_prepared,
    _vision,
)
from app.services.zjw.question_render import render_question_png
from app.utils.errors import BusinessError, ErrorCode

SCHEMA = "recognition-evaluation-v1"
SOURCE_PDF = "pdf"
SOURCE_ZJW = "zjw"
VERDICTS = ("pending", "a_better", "b_better", "equal", "both_wrong")
MAX_NOTE_CHARS = 500
_ASSET_TYPE = "recognition_eval_mineru_image"
_IMAGE_REF = re.compile(r"(!\[[^\]]*\]\()([^)\s]+)(\))")
_MESSAGE_CHARS = 300
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_MAX_MINERU_PIXELS = 8_000_000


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


def run_recognition_evaluation(
    db: Session,
    job_id: uuid.UUID,
    *,
    a_call=None,
    b_call=None,
    fetcher=None,
    renderer=None,
) -> None:
    """按题先 A 后 B 执行；单路失败只记该路错误，继续另一路和后续题。"""

    job = _claim(db, job_id)
    if job is None:
        return
    try:
        if pipeline_version(job.stage_inputs) == PIPELINE_ZJW_QUESTION:
            _run_zjw(db, job, a_call=a_call, b_call=b_call, fetcher=fetcher, renderer=renderer)
        else:
            _run_pdf(db, job, a_call=a_call, b_call=b_call)
    except ImportStageSuperseded:
        db.rollback()
    except Exception as exc:
        _fail(db, job, exc)


class _Context:
    """一次实验的固定信息：来源、共用准备耗时和题目总数。"""

    def __init__(self, source: str, prep_seconds: float | None, total: int) -> None:
        self.source = source
        self.prep_seconds = prep_seconds
        self.total = total


def _run_pdf(db: Session, job: ImportJob, *, a_call, b_call) -> None:
    """按生产 region-v1 路径读取已确认裁剪：题目清单加逐题裁剪产物，不用材料包索引。"""

    regions = (job.stage_outputs or {}).get("regions") if isinstance(job.stage_outputs, dict) else None
    if not isinstance(regions, dict) or regions.get("confirmed_revision") != regions.get("revision"):
        raise ImportStageError("REGION_NOT_CONFIRMED", "裁剪清单尚未确认", retryable=False)
    manifest = _manifest(db, regions)
    questions = manifest.get("questions") if isinstance(manifest, dict) else None
    if not isinstance(questions, list) or not questions:
        raise ImportStageError("REGION_MANIFEST_INVALID", "裁剪清单没有题目", retryable=False)
    crops = regions.get("crops") if isinstance(regions.get("crops"), dict) else {}
    context = _Context(SOURCE_PDF, _prep_seconds(job), len(questions))
    saved = _saved_questions(job)
    for question in questions:
        question_key = question["question_key"]
        entry = dict(saved.get(question_key) or {})
        if _succeeded(entry, "a") and _succeeded(entry, "b"):
            continue
        if _cancel_requested(db, job.id):
            _cancel(db, job)
            return
        entry.update({"question_key": question_key, "source_order": question.get("source_order")})
        try:
            crop = crops.get(question_key)
            if not isinstance(crop, dict):
                raise ImportStageError("CROP_ARTIFACT_MISSING", "裁剪产物不存在", retryable=False)
            pdf = _artifact_bytes(db, crop.get("pdf_artifact_id"))
            images = [
                _artifact_bytes(db, artifact_id)
                for artifact_id in crop.get("preview_artifact_ids") or []
            ]
        except Exception as exc:
            error = _side_error(exc)
            entry.update({
                "question_no": entry.get("question_no"),
                "images": entry.get("images") or [],
                "a": entry.get("a") or _failed_side(error),
                "b": entry.get("b") or _failed_side(error),
            })
            _save_question(db, job, question_key, entry, context)
            continue
        entry["question_no"] = question.get("question_no")
        # region-v1 的 part 只有页号、矩形和角色，没有 part_id：按顺序合成稳定编号。
        entry["parts"] = [
            {"part_id": f"p{index:02d}", "role": part.get("role"), "page_no": part.get("page_no")}
            for index, part in enumerate(question.get("parts") or [], start=1)
        ]
        entry["images"] = [
            {
                "part_id": part["part_id"],
                "role": part["role"],
                "asset_key": part["part_id"],
                "artifact_id": artifact_id,
            }
            for part, artifact_id in zip(entry["parts"], crop.get("preview_artifact_ids") or [])
        ]
        if not _succeeded(entry, "a"):
            entry["a"] = _run_side(
                lambda: _vision_a(db, job, question, crop, images, a_call)
            )
            _save_question(db, job, question_key, entry, context)
        if not _succeeded(entry, "b"):
            entry["b"] = _run_b(db, job, question_key, pdf, b_call=b_call)
            _save_question(db, job, question_key, entry, context)
    _finish(db, job, context)


def _run_zjw(db: Session, job: ImportJob, *, a_call, b_call, fetcher, renderer) -> None:
    inputs = job.stage_inputs or {}
    edition = inputs.get("source_edition")
    source_url = inputs.get("source_url")
    if edition not in {"student", "annotated"} or not isinstance(source_url, str):
        raise ImportStageError("ZJW_SOURCE_INVALID", "逐题导入缺少原卷版本或地址", retryable=False)
    from app.services.zjw.question_fetch import QuestionFetcher

    fetcher = fetcher or QuestionFetcher()
    jar = _cookie_for(db, job) if edition == "annotated" else None
    started = time.perf_counter()
    paper_html = _fetch_page(fetcher, source_url, jar)
    _ensure_not_restricted(paper_html)
    questions = _questions(paper_html, source_url)
    context = _Context(SOURCE_ZJW, _elapsed(started), len(questions))
    saved = _saved_questions(job)
    for question in questions:
        question_key = question["question_key"]
        entry = dict(saved.get(question_key) or {})
        if _succeeded(entry, "a") and _succeeded(entry, "b"):
            continue
        if _cancel_requested(db, job.id):
            _cancel(db, job)
            return
        entry.update({
            "question_key": question_key,
            "source_order": question["source_order"],
            "question_no": question.get("question_no"),
        })
        try:
            prepared = _prepare_question(
                question,
                edition=edition,
                jar=jar,
                fetcher=fetcher,
                renderer=renderer or render_question_png,
                cancel_requested=lambda: _cancel_requested(db, job.id),
            )
            bundle, images = _persist_zjw_materials(db, job, question_key, prepared)
        except Exception as exc:
            error = _side_error(exc)
            entry.update({
                "images": entry.get("images") or [],
                "a": entry.get("a") or _failed_side(error),
                "b": entry.get("b") or _failed_side(error),
            })
            _save_question(db, job, question_key, entry, context)
            continue
        entry["parts"] = [
            {"part_id": part["part_id"], "role": part.get("role"), "page_no": None}
            for part in bundle["parts"]
        ]
        entry["images"] = images
        if not _succeeded(entry, "a"):
            entry["a"] = _run_side(
                lambda bundle=bundle, prepared=prepared, question=question: _zjw_a(
                    db, job, bundle, prepared, edition, question["source_order"], a_call
                )
            )
            _save_question(db, job, question_key, entry, context)
        if not _succeeded(entry, "b"):
            entry["b"] = _run_b(
                db, job, question_key, _question_pdf(prepared["images"]), b_call=b_call
            )
            _save_question(db, job, question_key, entry, context)
    _finish(db, job, context)


def _vision_a(
    db: Session, job: ImportJob, question: dict, crop: dict, images: list[bytes], a_call
) -> dict:
    """A 路按生产 region-v1 路径只看本题原图，不看 MinerU 文本或原卷隐藏文本层。"""

    if a_call is not None:
        raw = a_call(db, job, question, images)
    else:
        raw = _run_async(_vision_extract(db, job, question, images))
    return _validated_result(question, raw, crop)


def _zjw_a(db, job, bundle, prepared, edition, source_order, a_call) -> dict:
    """组卷网 A 路复用来源逐题的视觉识别（渲染图 + 配图）。"""

    if a_call is not None:
        raw = a_call(db, job, bundle, prepared["images"])

        def invoke(correction):
            # 注入的替身只调用一次，忽略 correction。
            return raw

    else:

        def invoke(correction):
            return _run_async(_vision(db, job.id, prepared, correction=correction))

    return _recognize_prepared(bundle, invoke, source_order=source_order, edition=edition)


def _run_b(db: Session, job: ImportJob, question_key: str, pdf: bytes, *, b_call) -> dict:
    """B 路只把本题 PDF 交给 MinerU，再用文本模型整理 MinerU 输出。

    本题内从 MinerU 调用到产物保存、文本整理的任何失败都只记为该路错误：不中断
    另一路，也不中断后续题目。
    """

    started = time.perf_counter()
    try:
        if b_call is not None:
            markdown, images = b_call(db, job, question_key, pdf)
        else:
            markdown, images = _mineru_markdown(question_key, pdf)
        mineru_seconds = _elapsed(started)
        stored = _store_mineru_markdown(db, job, question_key, markdown, images)
    except ImportStageSuperseded:
        raise
    except Exception as exc:
        seconds = _elapsed(started)
        return {
            "status": "failed",
            "seconds": seconds,
            "mineru_seconds": seconds,
            "llm_seconds": None,
            "result": None,
            "markdown": None,
            "markdown_images": [],
            "skipped_images": [],
            "error": _side_error(exc),
        }
    started = time.perf_counter()
    try:
        result = _text_structure(db, job, stored["markdown"])
        normalized = _normalize_text_result(result)
        if not normalized["stem_markdown"].strip():
            raise ImportStageError("QUESTION_EXTRACT_EMPTY_STEM", "文本整理没有识别出题干", retryable=True)
    except Exception as exc:
        return {
            "status": "failed",
            "seconds": round(mineru_seconds + _elapsed(started), 3),
            "mineru_seconds": mineru_seconds,
            "llm_seconds": _elapsed(started),
            "result": None,
            "markdown": stored["markdown"],
            "markdown_images": stored["images"],
            "skipped_images": stored["skipped"],
            "error": _side_error(exc),
        }
    llm_seconds = _elapsed(started)
    return {
        "status": "succeeded",
        "seconds": round(mineru_seconds + llm_seconds, 3),
        "mineru_seconds": mineru_seconds,
        "llm_seconds": llm_seconds,
        "result": normalized,
        "markdown": stored["markdown"],
        "markdown_images": stored["images"],
        "skipped_images": stored["skipped"],
        "error": None,
    }


def _mineru_markdown(question_key: str, pdf: bytes) -> tuple[str, list[tuple[str, bytes]]]:
    """逐题 PDF 交给标准 MinerU 客户端（上传、轮询、下载）。"""

    from pathlib import Path

    from app.pipeline.mineru_client import MinerUClient, MinerUError

    client = MinerUClient()
    try:
        with tempfile.TemporaryDirectory(prefix="mineru-eval-") as temp_dir:
            path = Path(temp_dir) / f"{question_key}.pdf"
            path.write_bytes(pdf)
            batch_id = _run_async(client.submit_file(path))
            result = _run_async(client.poll_result(batch_id, Path(temp_dir) / "result"))
            markdown = result.full_md
            images = _asset_files(result)
    except MinerUError as exc:
        raise ImportStageError(exc.code, exc.message, retryable=exc.retryable) from exc
    if not markdown.strip():
        raise ImportStageError(
            "MINERU_QUESTION_EMPTY",
            f"题目 {question_key} 的 MinerU 解析结果为空",
            retryable=True,
        )
    return markdown, images


def _asset_files(result) -> list[tuple[str, bytes]]:
    """读取本次 MinerU 结果里的图片字节；临时目录离开作用域后不可再读。"""

    if result.asset_dir is None or not result.asset_dir.is_dir():
        return []
    assets: list[tuple[str, bytes]] = []
    for path in sorted(item for item in result.asset_dir.rglob("*") if item.is_file()):
        if path.is_symlink() or path.suffix.lower() in {".json", ".md"}:
            continue
        relative = path.relative_to(result.asset_dir).as_posix()
        content = path.read_bytes()
        if not content or len(content) > MAX_ASSET_BYTES:
            continue
        assets.append((relative, content))
    return assets


def _store_mineru_markdown(db, job, question_key: str, markdown: str, images) -> dict:
    """把 MinerU 图片存成产物，并把 Markdown 里的图片引用换成接口地址。

    单张图片转不出 PNG 只跳过并记录文件名：MinerU 会给出各种位图，一张坏图不该
    让整题的 B 路失败，Markdown 正文照常整理。
    """

    urls: dict[str, str] = {}
    stored: list[dict] = []
    skipped: list[str] = []
    for index, (relative, content) in enumerate(images):
        try:
            png = _mineru_image_png(content)
        except Exception:
            skipped.append(relative)
            continue
        asset_key = f"mineru-{index}"
        artifact = _persist_mineru_image(db, job, png, question_key, asset_key, relative)
        url = asset_url(job.id, question_key, asset_key)
        urls[relative] = url
        urls[PurePosixPath(relative).name] = url
        stored.append({"asset_key": asset_key, "name": relative, "artifact_id": str(artifact.id)})
    return {"markdown": _rewrite_images(markdown, urls), "images": stored, "skipped": skipped}


def _mineru_image_png(content: bytes) -> bytes:
    """MinerU 的图片不一定是 PNG：PNG 直接复用，其他位图用 PyMuPDF 转成 PNG。"""

    if content.startswith(_PNG_MAGIC):
        return content
    import fitz

    try:
        pixmap = fitz.Pixmap(content)
        if pixmap.width * pixmap.height > _MAX_MINERU_PIXELS:
            raise ValueError("图片像素超出上限")
        rendered = pixmap.tobytes("png")
    except Exception as exc:
        raise ImportStageError("MINERU_IMAGE_INVALID", "MinerU 图片无法转成 PNG", retryable=False) from exc
    if len(rendered) > MAX_ASSET_BYTES:
        raise ImportStageError("MINERU_IMAGE_INVALID", "MinerU 图片无法转成 PNG", retryable=False)
    return rendered


def _rewrite_images(markdown: str, urls: dict[str, str]) -> str:
    def replace(match: re.Match) -> str:
        target = match.group(2)
        url = urls.get(target) or urls.get(PurePosixPath(target).name)
        return f"{match.group(1)}{url}{match.group(3)}" if url else match.group(0)

    return _IMAGE_REF.sub(replace, markdown)


def _persist_mineru_image(db, job, png: bytes, question_key: str, asset_key: str, relative: str):
    version = f"eval-{question_key}-{hashlib.sha256(relative.encode()).hexdigest()[:16]}"[:64]
    stored = store_binary_asset(
        png, suffix=".png", filename=f"{asset_key}.png", mime_type="image/png", max_bytes=MAX_ASSET_BYTES
    )
    file_rec = File(
        storage_key=stored.storage_key,
        original_filename=stored.original_filename,
        mime_type="image/png",
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        file_type=_ASSET_TYPE,
    )
    db.add(file_rec)
    db.flush()
    return get_or_create_artifact(
        db,
        job.id,
        _ASSET_TYPE,
        version,
        file_id=file_rec.id,
        stage=ImportJobStage.extracting_questions,
        checksum=stored.sha256,
        artifact_metadata={"question_key": question_key, "asset_key": asset_key, "source_name": relative},
    )


def _persist_zjw_materials(db, job, question_key: str, prepared: dict) -> tuple[dict, list[dict]]:
    """组卷网题目片段按现有产物类型落库，供 A 路和对比页复用。"""

    bundle = json.loads(json.dumps(prepared["bundle"]))
    images: list[dict] = []
    for part, content in zip(bundle["parts"], prepared["images"]):
        artifact = _persist_png(
            db,
            job,
            content,
            version=f"zjw-{question_key}-{part['part_id']}-{part['image_sha256'][:16]}",
            metadata={
                "question_key": question_key,
                "part_id": part["part_id"],
                "kind": part.get("kind"),
                "bundle_hash": bundle["bundle_hash"],
            },
        )
        part["image_artifact_id"] = str(artifact.id)
        images.append({
            "part_id": part["part_id"],
            "role": part.get("role"),
            "asset_key": f"part-{part['part_id']}",
            "artifact_id": str(artifact.id),
        })
    for asset in bundle["figure_assets"]:
        raw = next(item["image"] for item in prepared["assets"] if item["figure_id"] == asset["figure_id"])
        artifact = _persist_png(
            db,
            job,
            raw,
            version=f"zjw-{question_key}-{asset['figure_id']}-{asset['sha256'][:16]}",
            metadata={
                "question_key": question_key,
                "figure_id": asset["figure_id"],
                "source_part_id": asset["source_part_id"],
                "kind": "content_asset",
                "derived_from": "zjw_content_asset",
                "bundle_hash": bundle["bundle_hash"],
            },
            artifact_type="question_figure",
        )
        asset["artifact_id"] = str(artifact.id)
    return bundle, images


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


def _text_structure(db, job, markdown: str) -> dict:
    model = load_frozen_model(db, (job.stage_inputs or {}).get(EVALUATION_TEXT_BINDING), images=False)
    return _run_async(_structure_text(model, markdown, job_id=job.id))


def _normalize_text_result(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise ImportStageError("QUESTION_EXTRACT_INVALID", "文本整理结果无效", retryable=True)
    options = [
        {"label": item["label"], "text": item["text"]}
        for item in raw.get("options") or []
        if isinstance(item, dict) and isinstance(item.get("label"), str) and isinstance(item.get("text"), str)
    ]
    formulas = [str(item) for item in raw.get("formulas") or [] if isinstance(item, (str, int, float)) and not isinstance(item, bool)]
    return {
        "stem_markdown": raw.get("stem_markdown") if isinstance(raw.get("stem_markdown"), str) else "",
        "options": options,
        "answer": raw.get("answer") if isinstance(raw.get("answer"), str) else "",
        "solution": raw.get("solution") if isinstance(raw.get("solution"), str) else "",
        "formulas": formulas,
    }


def _run_side(call) -> dict:
    """执行一路识别并记录本地耗时；失败也计时，不吞掉接管或取消。"""

    started = time.perf_counter()
    try:
        result = call()
    except ImportStageSuperseded:
        raise
    except Exception as exc:
        return {"status": "failed", "seconds": _elapsed(started), "result": None, "error": _side_error(exc)}
    return {"status": "succeeded", "seconds": _elapsed(started), "result": result, "error": None}


def _failed_side(error: dict) -> dict:
    return {"status": "failed", "seconds": None, "result": None, "error": error}


def _side_error(exc: Exception) -> dict:
    code = getattr(exc, "code", None) or "RECOGNITION_EVALUATION_FAILED"
    code = str(getattr(code, "value", code))[:64]
    if isinstance(exc, ImportStageError):
        message = safe_extract_error(exc)
    elif isinstance(exc, BusinessError):
        message = str(exc.message)[:_MESSAGE_CHARS]
    else:
        message = f"{type(exc).__name__}: 识别未完成"
    return {"code": code, "message": message}


def _elapsed(started: float) -> float:
    return round(time.perf_counter() - started, 3)


def _prep_seconds(job: ImportJob) -> float | None:
    """共用准备耗时只累计解析与定位的实际处理时间，人工确认等待不计入。"""

    states = job.stage_states if isinstance(job.stage_states, dict) else {}
    values = [
        value
        for value in (_stage_seconds(states.get(name)) for name in ("preparing_pdf", "locating_questions"))
        if value is not None
    ]
    return round(sum(values), 3) if values else None


def _stage_seconds(state: object) -> float | None:
    if not isinstance(state, dict):
        return None
    started = _moment(state.get("started_at"))
    finished = _moment(state.get("finished_at"))
    if started is None or finished is None or finished < started:
        return None
    return (finished - started).total_seconds()


def _moment(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _wait_seconds(job: ImportJob, now: datetime) -> float | None:
    created = job.created_at
    if created is None:
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return round((now - created).total_seconds(), 3)


def _claim(db: Session, job_id: uuid.UUID) -> ImportJob | None:
    job = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
    if job is None or not evaluation_enabled(job.stage_inputs):
        db.commit()
        return None
    if job.cancel_requested:
        job.status = ImportJobStatus.cancelled
        job.finished_at = datetime.now(timezone.utc)
        db.commit()
        return None
    if job.current_stage != ImportJobStage.extracting_questions:
        db.commit()
        raise ImportStageSuperseded("EVALUATION_SUPERSEDED", "识别对照已不再适用", retryable=False)
    if job.status not in {ImportJobStatus.queued, ImportJobStatus.running, ImportJobStatus.failed}:
        db.commit()
        return None
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    state = dict(states.get("extracting_questions") or {})
    states["extracting_questions"] = {
        **state,
        "status": "running",
        "recognition_evaluation": True,
        "started_at": state.get("started_at") or now.isoformat(),
        "error": None,
    }
    job.stage_states = states
    job.status = ImportJobStatus.running
    job.started_at = job.started_at or now
    job.finished_at = None
    db.commit()
    return job


def _cancel(db: Session, job: ImportJob) -> None:
    """取消请求在阶段边界生效：标记取消并结束，已保存的逐题结果保留。"""

    current = db.get(ImportJob, job.id, with_for_update=True, populate_existing=True)
    if current is None:
        db.commit()
        return
    current.status = ImportJobStatus.cancelled
    current.finished_at = datetime.now(timezone.utc)
    db.commit()


def _saved_questions(job: ImportJob) -> dict:
    if not isinstance(job.stage_outputs, dict):
        return {}
    stored = job.stage_outputs.get(EVALUATION_FLAG)
    if not isinstance(stored, dict) or not isinstance(stored.get("questions"), dict):
        return {}
    return stored["questions"]


def _succeeded(entry: dict, side: str) -> bool:
    return (entry.get(side) or {}).get("status") == "succeeded"


def _cancel_requested(db: Session, job_id: uuid.UUID) -> bool:
    job = db.get(ImportJob, job_id)
    return bool(job is not None and (job.cancel_requested or job.status is ImportJobStatus.cancelled))


def _save_question(db: Session, job: ImportJob, question_key: str, entry: dict, context: _Context) -> None:
    """每题保存一次；已保存的评价只保留当前值。"""

    # 本题新创建的图片产物还挂在当前事务里：先提交它们，否则下面重新加锁读取前的
    # 回滚会把产物行丢掉，保存下来的 artifact_id 就成了指向空行的引用。提交失败才
    # 回滚，避免脏事务连本题的结果一起毁掉。
    try:
        db.commit()
    except Exception:
        db.rollback()
    current = db.get(ImportJob, job.id, with_for_update=True, populate_existing=True)
    if current is None or current.status in {ImportJobStatus.cancelled, ImportJobStatus.succeeded}:
        db.commit()
        raise ImportStageSuperseded("EVALUATION_SUPERSEDED", "识别对照已不再适用", retryable=False)
    # 取消请求只停止后续题；本题已经得到的结果照常保存。
    outputs = dict(current.stage_outputs or {})
    stored = dict(outputs.get(EVALUATION_FLAG) or {})
    questions = dict(stored.get("questions") or {})
    previous = dict(questions.get(question_key) or {})
    questions[question_key] = {
        **entry,
        "evaluation": previous.get("evaluation") or entry.get("evaluation") or _pending_evaluation(),
    }
    outputs[EVALUATION_FLAG] = {
        **stored,
        "schema": SCHEMA,
        "source": context.source,
        "shared_prep_seconds": context.prep_seconds,
        "questions": questions,
    }
    current.stage_outputs = outputs
    states = dict(current.stage_states or {})
    state = dict(states.get("extracting_questions") or {})
    states["extracting_questions"] = {
        **state,
        "status": "running",
        "recognition_evaluation": True,
        "question_count": context.total,
        "finished_count": len(questions),
    }
    current.stage_states = states
    db.commit()


def _pending_evaluation() -> dict:
    return {"verdict": "pending", "note": ""}


def _finish(db: Session, job: ImportJob, context: _Context) -> None:
    """实验结束：登记成功并结束任务，不生成候选题、不进入向量与分流。"""

    db.rollback()
    current = db.get(ImportJob, job.id, with_for_update=True, populate_existing=True)
    if current is None:
        db.commit()
        return
    if current.cancel_requested or current.status is ImportJobStatus.cancelled:
        current.status = ImportJobStatus.cancelled
        current.finished_at = datetime.now(timezone.utc)
        db.commit()
        return
    now = datetime.now(timezone.utc)
    outputs = dict(current.stage_outputs or {})
    stored = dict(outputs.get(EVALUATION_FLAG) or {})
    questions = dict(stored.get("questions") or {})
    outputs[EVALUATION_FLAG] = {
        **stored,
        "schema": SCHEMA,
        "source": context.source,
        "shared_prep_seconds": context.prep_seconds,
        "document_wait_seconds": _wait_seconds(current, now),
        "questions": questions,
    }
    current.stage_outputs = outputs
    states = dict(current.stage_states or {})
    state = dict(states.get("extracting_questions") or {})
    states["extracting_questions"] = {
        **state,
        "status": "succeeded",
        "recognition_evaluation": True,
        "finished_at": now.isoformat(),
        "question_count": len(questions),
        "finished_count": len(questions),
        "error": None,
    }
    current.stage_states = states
    current.status = ImportJobStatus.succeeded
    current.finished_at = now
    current.progress = 1
    current.error_code = None
    current.error_detail = None
    db.add(
        AuditEvent(
            entity_type="import_job",
            entity_id=current.id,
            action="import.recognition_evaluation_succeeded",
            actor_role="system",
            import_job_id=current.id,
            paper_id=current.paper_id,
            evidence={"question_count": len(questions), "source": context.source},
        )
    )
    db.commit()


def _fail(db: Session, job: ImportJob, exc: Exception) -> None:
    db.rollback()
    current = db.get(ImportJob, job.id, with_for_update=True, populate_existing=True)
    if current is None or current.cancel_requested:
        db.commit()
        return
    error = _side_error(exc)
    now = datetime.now(timezone.utc)
    states = dict(current.stage_states or {})
    state = dict(states.get("extracting_questions") or {})
    states["extracting_questions"] = {
        **state,
        "status": "failed",
        "recognition_evaluation": True,
        "finished_at": now.isoformat(),
        "error": {**error, "retryable": True},
    }
    current.stage_states = states
    current.status = ImportJobStatus.failed
    current.current_stage = ImportJobStage.extracting_questions
    current.error_code = error["code"]
    current.error_detail = {"message": error["message"], "retryable": True}
    current.finished_at = now
    db.commit()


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
        "evaluation": entry.get("evaluation") or _pending_evaluation(),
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
    """保存当前评价：未核对 / A 更好 / B 更好 / 相当 / 两者都错，加一条备注。"""

    if verdict not in VERDICTS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "评价选项不受支持")
    if not isinstance(note, str):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "备注必须是文本")
    note = note.strip()[:MAX_NOTE_CHARS]
    job = db.get(ImportJob, job_id, with_for_update=True)
    if job is None or not evaluation_enabled(job.stage_inputs):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "识别对照任务不存在")
    if is_mineru_region_job(job.stage_inputs):
        assert_mineru_actor(db, job, identity)
    outputs = dict(job.stage_outputs or {})
    stored = dict(outputs.get(EVALUATION_FLAG) or {})
    questions = dict(stored.get("questions") or {})
    entry = questions.get(question_key)
    if not isinstance(entry, dict):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "识别对照题目不存在")
    entry = {**entry, "evaluation": {"verdict": verdict, "note": note}}
    questions[question_key] = entry
    outputs[EVALUATION_FLAG] = {**stored, "questions": questions}
    job.stage_outputs = outputs
    db.commit()
    return _public_question(job, question_key, entry)
