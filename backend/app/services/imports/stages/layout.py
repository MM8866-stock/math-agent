"""定位题目区域、生成逐题文件，并在人工确认前暂停。"""

from __future__ import annotations

import asyncio
from decimal import Decimal

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
import uuid

from sqlalchemy.orm import Session

from app.models import AuditEvent, File, ImportJob, ImportJobStage, ImportJobStatus, ProcessingArtifact
from app.services.imports.artifacts import get_or_create_artifact, store_binary_asset
from app.services.imports.question_crops import CROP_ALGORITHM_VERSION, CropError, crop_question
from app.services.imports.question_regions import RegionManifestError, parse_region_manifest
from app.services.imports.recognition import PIPELINE_REGION, load_frozen_model, pipeline_version
from app.services.imports.stages.prepare_pdf import ImportStageError, ImportStageSuperseded, _open_file_record
from app.services.settings.model_providers import get_model_http_gateway
from app.utils.errors import BusinessError

ATTEMPT_LEASE_SECONDS = 600
_LAYOUT_ATTEMPTS = 3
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

    blocks = _page_text_blocks(pdf_bytes)
    snapshot = attempt["stage_inputs"].get("layout_binding")
    if _frozen_binding_supports_images(db, snapshot):
        try:
            model = load_frozen_model(db, snapshot, images=True)
            pages = [
                render_page_preview(pdf_bytes, page_no)
                for page_no in range(1, _page_count(pdf_bytes) + 1)
            ]
            raw = _run_async(_request_layout(model, pages))
            if isinstance(raw, dict) and raw.get("schema_version"):
                return raw
        except ImportStageError as exc:
            if not exc.retryable:
                raise
            attempt["fallback_reason"] = exc.safe_message
        except Exception as exc:
            # 端点的图片能力标记和实际行为可能不一致，退回文本块定位，别让整次导入白跑。
            attempt["fallback_reason"] = f"{type(exc).__name__}: {exc}"[:200]
    model = load_frozen_model(db, snapshot, images=False)
    if not blocks:
        raise ImportStageError(
            "REGION_LAYOUT_NO_TEXT",
            "PDF 没有文本层，图片定位又失败，无法定位题目",
            retryable=False,
        )
    anchors = _rule_anchors(blocks)
    if len(anchors) >= 3:
        # 题号是可靠锚点：按版面顺序切段比让模型逐块分组稳定得多。
        return _manifest_from_anchors(anchors, blocks)
    raw = _manifest_from_blocks(_run_async(_request_text_layout(model, blocks)), blocks)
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

def _frozen_binding_supports_images(db: Session, snapshot: object) -> bool:
    """以数据库里的实际能力为准，旧快照的乐观标记不能决定走图片路径。"""

    if not isinstance(snapshot, dict):
        return False
    try:
        binding_id = uuid.UUID(str(snapshot["binding_id"]))
    except (KeyError, TypeError, ValueError):
        return False
    from app.models import ModelBinding

    binding = db.get(ModelBinding, binding_id)
    if binding is None or not isinstance(binding.parameters, dict):
        return False
    return binding.parameters.get("supports_images") is True


_MAX_BLOCKS = 400
_MAX_BLOCK_CHARS = 120
_MAX_TEXT_PAYLOAD_CHARS = 20000


def _page_text_blocks(pdf_bytes: bytes) -> list[dict[str, object]]:
    """提取带归一化坐标的文本块，供只支持文本的定位模型使用。"""

    import pymupdf

    document = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    blocks: list[dict[str, object]] = []
    try:
        for page_no, page in enumerate(document, start=1):
            width = page.rect.width or 1
            height = page.rect.height or 1
            for index, value in enumerate(page.get_text("blocks"), start=1):
                x0, y0, x1, y1, text, *_rest = value
                is_image = len(value) > 6 and int(value[6]) == 1
                cleaned = " ".join(str(text).split())[:_MAX_BLOCK_CHARS]
                if not cleaned and not is_image:
                    continue
                blocks.append(
                    {
                        "id": f"p{page_no}b{index}",
                        "page_no": page_no,
                        "rect": [
                            round(max(0.0, float(x0) / width * 1000), 1),
                            round(max(0.0, float(y0) / height * 1000), 1),
                            round(min(1000.0, float(x1) / width * 1000), 1),
                            round(min(1000.0, float(y1) / height * 1000), 1),
                        ],
                        "text": cleaned,
                        "image": bool(is_image),
                    }
                )
                if len(blocks) >= _MAX_BLOCKS:
                    return blocks
    finally:
        document.close()
    return blocks


async def _request_text_layout(model, blocks: list[dict]) -> dict:
    """只发送文本块与坐标，要求模型按题分组。"""

    instruction = (
        "下面是一份 PDF 每页的文本块及归一化坐标（0 到 1000，左上为原点）。"
        "请按题目分组：每道题要包含它的题号行、题干、选项和解答等所有属于该题的块，"
        "从该题题号所在块一直到下一题题号之前。只输出 question-regions-v1 JSON，"
        "不要输出解释或代码块标记："
        '{"schema_version":"question-regions-v1","questions":['
        '{"question_key":"q0001","source_order":1,"question_no":"1",'
        '"block_ids":["p1b1","p1b2"],"confidence":0.9}]}'
        "。跨页题把多页的块放进同一个 block_ids；不要输出题目正文；不要编造不存在的块。"
    )
    last_error: ImportStageError | None = None
    for _attempt in range(_LAYOUT_ATTEMPTS):
        payload = await get_model_http_gateway().chat(
            api_url=model.api_url,
            api_key=model.api_key,
            model=model.model_name,
            messages=[
                {"role": "system", "content": instruction},
                {"role": "user", "content": _blocks_payload(blocks)},
            ],
            temperature=model.temperature,
            top_p=model.top_p,
            max_output_tokens=model.max_output_tokens,
            response_format=model.response_format,
            api_path=model.api_path,
            timeout_seconds=model.timeout_seconds,
            api_style=model.api_style,
            custom_headers=model.custom_headers,
        )
        try:
            return _json_content(payload)
        except ImportStageError as exc:
            last_error = exc
    raise last_error or ImportStageError("REGION_LAYOUT_INVALID", "题目定位结果无法解析", retryable=True)


def _blocks_payload(blocks: list[dict]) -> str:
    """把文本块压进模型输入上限，仍保留每块的坐标与编号。"""

    text_blocks = [block for block in blocks if str(block.get("text") or "").strip()]
    for limit in (_MAX_BLOCK_CHARS, 48, 24, 12):
        trimmed = [
            {**block, "text": str(block["text"])[:limit]}
            for block in text_blocks
        ]
        text = json.dumps({"blocks": trimmed}, ensure_ascii=False)
        if len(text) <= _MAX_TEXT_PAYLOAD_CHARS:
            return text
    raise ImportStageError("REGION_LAYOUT_TOO_LARGE", "试卷文本超出定位模型输入上限", retryable=False)


def _manifest_from_blocks(payload: dict, blocks: list[dict]) -> dict:
    """把模型返回的块分组换算成区域清单；显式 parts 原样保留。"""

    from app.services.imports.question_regions import SCHEMA_VERSION

    raw_questions = payload.get("questions")
    if not isinstance(raw_questions, list):
        return payload
    converted: list[dict] = []
    for order, item in enumerate(raw_questions, start=1):
        if not isinstance(item, dict):
            continue
        question = dict(item)
        if not question.get("parts") and isinstance(question.get("block_ids"), list):
            question["parts"] = _parts_from_blocks(question["block_ids"], blocks)
        question.pop("block_ids", None)
        question.setdefault("source_order", order)
        question.setdefault("question_key", f"q{order:04d}")
        converted.append(question)
    manifest = {"schema_version": payload.get("schema_version") or SCHEMA_VERSION, "questions": converted}
    _fill_question_bands(manifest, blocks)
    return manifest


_FOOTER_PATTERN = re.compile(r"第\s*\d+\s*页|共\s*\d+\s*页|^\s*-?\s*\d+\s*-?\s*$")


def _fill_question_bands(manifest: dict, blocks: list[dict]) -> None:
    """按“本题到下一题之间”的版面范围补齐区域。

    定位模型常只圈出题号那一行；题干、选项和图形都在下方，因此用相邻题目的
    起始位置作为下边界，把这一段里的文字块和图形块都并进本题。
    """

    per_page: dict[int, list[list[float]]] = {}
    for block in blocks:
        if _is_footer(block):
            continue
        per_page.setdefault(int(block["page_no"]), []).append([float(v) for v in block["rect"]])

    tops: dict[int, list[float]] = {}
    for question in manifest["questions"]:
        for part in question.get("parts") or []:
            tops.setdefault(int(part["page_no"]), []).append(float(part["rect"][1]))

    for question in manifest["questions"]:
        for part in question.get("parts") or []:
            page_no = int(part["page_no"])
            rect = [float(value) for value in part["rect"]]
            later = [value for value in tops.get(page_no, []) if value > rect[1] + 5]
            if later:
                band_bottom = min(later) - 8
            else:
                below = [item[3] for item in per_page.get(page_no, []) if item[1] >= rect[1] - 5]
                band_bottom = max(below) if below else rect[3]
            band_bottom = max(band_bottom, rect[3])
            for candidate in per_page.get(page_no, []):
                if candidate[1] >= rect[1] - 12 and candidate[3] <= band_bottom + 12:
                    rect = [
                        min(rect[0], candidate[0]),
                        min(rect[1], candidate[1]),
                        max(rect[2], candidate[2]),
                        max(rect[3], candidate[3]),
                    ]
            rect[3] = min(rect[3], band_bottom)
            part["rect"] = [round(value, 1) for value in rect]


def _is_footer(block: dict) -> bool:
    text = str(block.get("text") or "").strip()
    return bool(text) and bool(_FOOTER_PATTERN.search(text))


_QUESTION_ANCHOR = re.compile(r"^\s*(\d{1,2})\s*[.．、)）]")
_ANSWER_HEADER = re.compile(r"参考答案|答案与解析|答案详解|^\s*答案\s*$")
_BAND_GAP = 4.0
_MIN_BAND = 10.0


def _rule_anchors(blocks: list[dict]) -> list[dict]:
    """按“题号加分隔符”找题目起点；进入答案区后停止。"""

    anchors: list[dict] = []
    for block in blocks:
        if block.get("image"):
            continue
        text = str(block.get("text") or "")
        if _ANSWER_HEADER.search(text):
            break
        match = _QUESTION_ANCHOR.match(text)
        if match is None:
            continue
        anchors.append(
            {
                "question_no": match.group(1),
                "page_no": int(block["page_no"]),
                "top": float(block["rect"][1]),
            }
        )
    anchors.sort(key=lambda item: (item["page_no"], item["top"]))
    return anchors


def _content_bounds(blocks: list[dict]) -> tuple[dict[int, tuple[float, float]], dict[int, float]]:
    """每页正文的上下边界，以及答案区标题所在位置。"""

    bounds: dict[int, tuple[float, float]] = {}
    answer_top: dict[int, float] = {}
    for block in blocks:
        page_no = int(block["page_no"])
        rect = [float(value) for value in block["rect"]]
        text = str(block.get("text") or "")
        if text and _ANSWER_HEADER.search(text):
            answer_top[page_no] = min(answer_top.get(page_no, rect[1]), rect[1])
            continue
        if _is_footer(block):
            continue
        current = bounds.get(page_no)
        bounds[page_no] = (
            min(current[0], rect[1]) if current else rect[1],
            max(current[1], rect[3]) if current else rect[3],
        )
    return bounds, answer_top


def _band_rect(page_no: int, top: float, bottom: float, blocks: list[dict]) -> list[float]:
    """把一条版面条带收敛成区域：纵向用条带，横向取带内块的最小/最大边界。"""

    if bottom <= top:
        bottom = top + _MIN_BAND
    inside = [
        [float(value) for value in block["rect"]]
        for block in blocks
        if int(block["page_no"]) == page_no
        and float(block["rect"][1]) >= top - 12
        and float(block["rect"][3]) <= bottom + 12
    ]
    if not inside:
        return [80.0, round(top, 1), 920.0, round(bottom, 1)]
    return [
        round(min(item[0] for item in inside), 1),
        round(top, 1),
        round(max(item[2] for item in inside), 1),
        round(bottom, 1),
    ]


def _manifest_from_anchors(anchors: list[dict], blocks: list[dict]) -> dict:
    """每题从自己的题号行延伸到下一题题号行之前，跨页自动接续。"""

    from app.services.imports.question_regions import SCHEMA_VERSION

    bounds, answer_top = _content_bounds(blocks)
    questions: list[dict] = []
    for index, anchor in enumerate(anchors):
        page_no = int(anchor["page_no"])
        top = float(anchor["top"])
        following = next(
            (item for item in anchors[index + 1 :] if int(item["page_no"]) == page_no),
            None,
        )
        page_bottom = bounds.get(page_no, (top, top))[1]
        if following is not None:
            bottom = float(following["top"]) - _BAND_GAP
        else:
            bottom = min(page_bottom, answer_top.get(page_no, page_bottom))
        parts = [
            {"page_no": page_no, "rect": _band_rect(page_no, top, bottom, blocks), "role": "question"}
        ]
        next_anchor = anchors[index + 1] if index + 1 < len(anchors) else None
        if following is None and next_anchor is not None and int(next_anchor["page_no"]) > page_no:
            for middle in range(page_no + 1, int(next_anchor["page_no"]) + 1):
                cont_top = bounds.get(middle, (None, None))[0]
                if cont_top is None:
                    continue
                if middle == int(next_anchor["page_no"]):
                    cont_bottom = float(next_anchor["top"]) - _BAND_GAP
                else:
                    cont_bottom = bounds[middle][1]
                if cont_bottom - cont_top < _MIN_BAND:
                    continue
                parts.append(
                    {"page_no": middle, "rect": _band_rect(middle, cont_top, cont_bottom, blocks), "role": "continuation"}
                )
        questions.append(
            {
                "question_key": f"q{index + 1:04d}",
                "source_order": index + 1,
                "question_no": anchor["question_no"],
                "confidence": 1.0,
                "parts": parts,
            }
        )
    return {"schema_version": SCHEMA_VERSION, "questions": questions}


def _parts_from_blocks(ids: list, all_blocks: list[dict]) -> list[dict]:
    by_id = {str(block["id"]): block for block in all_blocks}
    images_by_page: dict[int, list[list[float]]] = {}
    for block in all_blocks:
        if block.get("image"):
            images_by_page.setdefault(int(block["page_no"]), []).append(
                [float(item) for item in block["rect"]]
            )
    grouped: dict[int, list[list[float]]] = {}
    pages: list[int] = []
    for block_id in ids:
        block = by_id.get(str(block_id))
        if block is None:
            continue
        page_no = int(block["page_no"])
        if page_no not in grouped:
            grouped[page_no] = []
            pages.append(page_no)
        grouped[page_no].append([float(item) for item in block["rect"]])
    parts: list[dict] = []
    for page_no in pages:
        rects = grouped[page_no]
        merged = [
            min(rect[0] for rect in rects),
            min(rect[1] for rect in rects),
            max(rect[2] for rect in rects),
            max(rect[3] for rect in rects),
        ]
        # 图形没有文字块，模型点不到它们；把与题目范围重叠的图形一并扩进来。
        for _round in range(3):
            grown = [*merged]
            for image in images_by_page.get(page_no, []):
                if _overlaps(merged, image):
                    grown = [
                        min(grown[0], image[0]),
                        min(grown[1], image[1]),
                        max(grown[2], image[2]),
                        max(grown[3], image[3]),
                    ]
            if grown == merged:
                break
            merged = grown
        parts.append(
            {
                "page_no": page_no,
                "rect": merged,
                "role": "question",
            }
        )
    return parts


def _overlaps(left: list[float], right: list[float], margin: float = 25.0) -> bool:
    """矩形相交（含少量容差）时返回真，容差用于把紧邻题干的图形并入。"""

    return not (
        left[2] + margin < right[0]
        or right[2] + margin < left[0]
        or left[3] + margin < right[1]
        or right[3] + margin < left[1]
    )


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
    state = {**state, "status": "succeeded", "progress": 1, "finished_at": now.isoformat()}
    if attempt.get("fallback_reason"):
        # 图片定位退回文本定位时留下原因，便于排查模型能力与实际行为不一致。
        state["fallback"] = attempt["fallback_reason"]
    states["locating_questions"] = state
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
    """产物版本带上裁图算法与区域指纹：几何或算法变化都会生成新产物。"""

    tag = _crop_tag(question)
    pdf_artifact = _persist(db, job, pdf, ".pdf", "application/pdf", f"{question['question_key']}.pdf", "question_crop_pdf", f"crop-pdf-{question['question_key']}-r{revision}-{tag}", question, source_sha, revision)
    preview_ids = []
    for index, preview in enumerate(previews):
        artifact = _persist(db, job, preview, ".png", "image/png", f"{question['question_key']}-{index}.png", "question_crop_preview", f"crop-img-{question['question_key']}-{index}-r{revision}-{tag}", question, source_sha, revision)
        preview_ids.append(str(artifact.id))
    return {"pdf_artifact_id": str(pdf_artifact.id), "preview_artifact_ids": preview_ids, "checksum": hashlib.sha256(pdf).hexdigest()}


def _crop_tag(question: dict) -> str:
    parts = json.dumps(question.get("parts") or [], ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(parts.encode()).hexdigest()[:8]
    return f"{CROP_ALGORITHM_VERSION}-{digest}"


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
    parsed = _loads_object(content)
    if parsed is None:
        raise ImportStageError("REGION_LAYOUT_INVALID", "题目定位结果无法解析", retryable=True)
    return parsed


def _loads_object(content: str) -> dict | None:
    """容忍 ```json 代码块和前后解释文字，只取第一个完整 JSON 对象。"""

    text = content.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    candidates = [text.strip()]
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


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
