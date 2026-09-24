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
from app.services.imports.recognition import (
    PIPELINE_REGION,
    frozen_binding_images_ok,
    load_frozen_model,
    pipeline_version,
)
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
        attempt["route"] = "injected_locator"
        return locator(pdf_bytes)
    from app.services.imports.question_crops import render_page_preview

    blocks = _page_text_blocks(pdf_bytes)
    snapshot = attempt["stage_inputs"].get("layout_binding")
    images_ok, images_reason = frozen_binding_images_ok(db, snapshot)
    if images_ok:
        try:
            model = load_frozen_model(db, snapshot, images=True)
            pages = [
                render_page_preview(pdf_bytes, page_no)
                for page_no in range(1, _page_count(pdf_bytes) + 1)
            ]
            raw = _run_async(_request_layout(model, pages))
            if not isinstance(raw, dict) or not raw.get("schema_version"):
                attempt["fallback_reason"] = "视觉模型没有返回 question-regions-v1 区域清单"
            else:
                stats: dict = {}
                aligned = _align_manifest_with_text(raw, blocks, stats)
                if aligned is not None and stats.get("anchor_fallbacks", 0) >= len(
                    aligned["questions"]
                ):
                    # 一道题的模型几何都没过检：这时是规则在切，不能对外说是视觉切的。
                    aligned = None
                if aligned is not None:
                    attempt["route"] = "vision_llm"
                    attempt["route_note"] = _layout_note(stats)
                    return aligned
                attempt["fallback_reason"] = (
                    "视觉模型的区域与文本层逐题核对不通过（漏题、重叠或只切到页边）"
                )
        except ImportStageError as exc:
            if not exc.retryable:
                raise
            attempt["fallback_reason"] = exc.safe_message
        except Exception as exc:
            # 端点的图片能力标记和实际行为可能不一致，退回文本定位，别让整次导入白跑。
            attempt["fallback_reason"] = f"{type(exc).__name__}: {exc}"[:200]
    else:
        # 与识别路径共用同一套图片能力判定；不能用图片时说明原因，不做静默换路。
        attempt["fallback_reason"] = images_reason or "冻结的模型不能接收图片"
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
        attempt["route"] = "text_anchor_rules"
        return _manifest_from_anchors(anchors, blocks)
    attempt["route"] = "text_llm_blocks"
    return _manifest_from_blocks(_run_async(_request_text_layout(model, blocks)), blocks)


_LAYOUT_SCHEMA_EXAMPLE = (
    '{"schema_version":"question-regions-v1","questions":['
    '{"question_key":"q0001","source_order":1,"question_no":"1","confidence":0.9,'
    '"parts":[{"page_no":1,"rect":[70,160,930,250],"role":"question"}]},'
    '{"question_key":"q0002","source_order":2,"question_no":"2","confidence":0.9,'
    '"parts":[{"page_no":1,"rect":[70,254,930,342],"role":"question"},'
    '{"page_no":2,"rect":[70,18,930,80],"role":"continuation"}]}]}'
)

_LAYOUT_INSTRUCTION = (
    "你是试卷版面切题助手：用户按页码顺序给出整页图片，请只依据卷面上题号的位置切出每道题，"
    "输出 question-regions-v1 JSON，格式示例："
    f"{_LAYOUT_SCHEMA_EXAMPLE}"
    "规则："
    "1) 每题一条，question_key 从 q0001 起递增，source_order 与题号顺序一致，question_no 是卷面题号；"
    "2) 一条区域从该题题号所在行开始，到下一题题号所在行的上方结束，题干、选项、图形、解答和答题留白都属于这一题；"
    "3) 一道题跨页时，parts 里按页分别给出，第二段起 role 用 continuation；"
    "4) rect 是 [左, 上, 右, 下]，用该页宽高归一化到 0 到 1000，左上角为原点，左小右大、上小下大；"
    "5) 页眉、页脚、页码、页脚声明、装订线和不含题目的页边不要放进区域；"
    "6) 大题下的小问（如 (1)(2)）与题干同属一题，不要拆成多条；"
    "7) 上下边界要落在题号行的真实位置上：不要把整页按等距网格均分，也不要把所有区域写成同一个高度；"
    "8) 同一页相邻区域首尾相接但不重叠，最后一道题的结束位置不要越过页脚；"
    "9) 题目看不清时宁可不给这一条，也不要用估计值凑数；"
    "10) 只输出 JSON，不要输出题目正文、解释、注释或代码块标记。"
)


async def _request_layout(model, pages: list[bytes]) -> dict:
    payload = await get_model_http_gateway().chat(
        api_url=model.api_url,
        api_key=model.api_key,
        model=model.model_name,
        messages=[
            {"role": "system", "content": _LAYOUT_INSTRUCTION},
            {"role": "user", "content": _layout_content(pages)},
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
    return _json_content(payload)


def _layout_content(pages: list[bytes]) -> list[dict[str, object]]:
    """每张图前面写清页码，模型才会用正确的 page_no 回坐标。"""

    import base64

    content: list[dict[str, object]] = [
        {"type": "text", "text": f"共 {len(pages)} 页，按页码从小到大给出："}
    ]
    for index, image in enumerate(pages, start=1):
        content.append({"type": "text", "text": f"第 {index} 页"})
        content.append({
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64," + base64.b64encode(image).decode("ascii")},
        })
    return content


_PART_ROLES = {"question", "continuation", "answer", "solution", "figure"}


_EDGE_MARGIN_TOP = 60.0
_EDGE_MARGIN_BOTTOM = 940.0
_SNAP_SLACK = 6.0
_MASKED_DIGITS = re.compile(r"\d+")


def _align_manifest_with_text(
    payload: dict, blocks: list[dict], stats: dict | None = None
) -> dict | None:
    """用文本层核对视觉图层：题号条带定名单与顺序，模型几何逐题过检才采用。

    - 区域吸附到“块中心落在区域里”的正文块边界，不切字，也不向外吞页边；
    - 每题跟题号条带逐题核对：条带里的正文块要基本盖住，边界不得越过条带；
      没过检的题改用条带几何并记进 stats，绝不静默换路；
    - 和题号条带对不上的多余区域直接丢掉并计数，整页假网格不会被当成题目；
    - 只有结构性错误（schema、题数、坐标非法）才整份判不可用，退回规则路径。
    返回 None 表示整份结果不可用。
    """

    from app.services.imports.question_regions import SCHEMA_VERSION

    if payload.get("schema_version") != SCHEMA_VERSION:
        return None
    raw_questions = payload.get("questions")
    if not isinstance(raw_questions, list) or len(raw_questions) < 2:
        return None
    pages_with_blocks = {int(block["page_no"]) for block in blocks}
    edges = _edge_block_ids(blocks)
    questions: list[dict] = []
    for order, item in enumerate(raw_questions, start=1):
        if not isinstance(item, dict):
            return None
        parts = item.get("parts")
        if not isinstance(parts, list) or not parts:
            if not isinstance(item.get("block_ids"), list):
                return None
            parts = _parts_from_blocks(item["block_ids"], blocks)
        aligned: list[dict] = []
        for part in parts:
            if not isinstance(part, dict):
                return None
            page_no = part.get("page_no")
            rect = _rect_values(part.get("rect"))
            if not isinstance(page_no, int) or isinstance(page_no, bool) or rect is None:
                return None
            role = part.get("role") if part.get("role") in _PART_ROLES else "question"
            covered = _blocks_in_rect(blocks, page_no, rect, edges) if page_no in pages_with_blocks else []
            if page_no in pages_with_blocks and not covered:
                # 区域里没有任何正文块：页边空白带，丢掉。
                continue
            aligned.append(
                {
                    "page_no": page_no,
                    "rect": _union_rect(covered) if covered else [round(value, 1) for value in rect],
                    # 模型原始坐标留着核对分组用，出清单前会摘掉。
                    "_raw": rect,
                    "role": role,
                }
            )
        question = {key: value for key, value in item.items() if key not in {"parts", "block_ids"}}
        question.setdefault("question_key", f"q{order:04d}")
        question.setdefault("source_order", order)
        question["parts"] = aligned
        questions.append(question)
    if blocks:
        questions = _assemble_from_bands(questions, blocks, stats)
    if not any(question["parts"] for question in questions):
        return None
    for question in questions:
        for part in question["parts"]:
            part.pop("_raw", None)
    _close_bands(questions)
    return {"schema_version": SCHEMA_VERSION, "questions": questions}


def _edge_block_ids(blocks: list[dict]) -> set[str]:
    """页眉页脚块：落在页边、跨页出现在同一位置且文字相同（数字按位掩掉）。

    浏览器打印出来的“日期 + 标题”页眉、“about:blank 1/4”页脚都走这条规则，
    不必为每种版面写死格式；只出现在一页的块不动。
    """

    groups: dict[tuple[int, int, str], list[dict]] = {}
    for block in blocks:
        rect = [float(value) for value in block["rect"]]
        if rect[1] >= _EDGE_MARGIN_TOP and rect[3] <= _EDGE_MARGIN_BOTTOM:
            continue
        key = (round(rect[1] / 5), round(rect[3] / 5), _masked_text(block))
        groups.setdefault(key, []).append(block)
    edges: set[str] = set()
    for items in groups.values():
        if len({int(block["page_no"]) for block in items}) >= 2:
            edges.update(str(block["id"]) for block in items)
    return edges


def _masked_text(block: dict) -> str:
    text = " ".join(str(block.get("text") or "").split())
    return _MASKED_DIGITS.sub("#", text) if text else f"image:{bool(block.get('image'))}"


def _blocks_in_rect(
    blocks: list[dict], page_no: int, rect: list[float], edges: set[str]
) -> list[dict]:
    """区域圈到的正文块：按“块中心是否落在区域里”判断归属。

    刻意不用“纵向相交”：页脚、相邻题的题号行只是蹭到边界时，不该算进这一题。
    """

    return [
        block
        for block in blocks
        if int(block["page_no"]) == page_no
        and str(block["id"]) not in edges
        and not _is_footer(block)
        and _covers_center(rect, block["rect"])
    ]


def _union_rect(blocks: list[dict]) -> list[float]:
    """这些块的外沿：区域边界落在块上，才不会把一行字切开。"""

    rects = [[float(value) for value in block["rect"]] for block in blocks]
    return [
        min(item[0] for item in rects),
        min(item[1] for item in rects),
        max(item[2] for item in rects),
        max(item[3] for item in rects),
    ]


def _covers_center(rect: list[float], block_rect: list[float]) -> bool:
    center_x = (float(block_rect[0]) + float(block_rect[2])) / 2
    center_y = (float(block_rect[1]) + float(block_rect[3])) / 2
    return rect[0] <= center_x <= rect[2] and rect[1] <= center_y <= rect[3]


def _band_content(band: dict, blocks: list[dict], edges: set[str]) -> dict[int, list[dict]]:
    """题号条带每页里的正文块：这道题真正要盖住的内容。"""

    content: dict[int, list[dict]] = {}
    for part in band["parts"]:
        page_no = int(part["page_no"])
        content[page_no] = _blocks_in_rect(
            blocks, page_no, [float(value) for value in part["rect"]], edges
        )
    return content


def _assemble_from_bands(
    questions: list[dict], blocks: list[dict], stats: dict | None = None
) -> list[dict]:
    """题号条带定名单与顺序；模型的分组跟条带一致才采用，否则用条带几何兜底。"""

    anchors = _rule_anchors(blocks)
    if len(anchors) < 3:
        return [question for question in questions if question["parts"]]
    edges = _edge_block_ids(blocks)
    bands = _manifest_from_anchors(anchors, blocks)["questions"]
    pending = [question for question in questions if question["parts"]]
    merged: list[dict] = []
    filled = 0
    for band in bands:
        content = _band_content(band, blocks, edges)
        candidate = _take_verified_candidate(pending, band, content, blocks, edges)
        if candidate is None:
            # 模型没给、或者它的分组跟文本层对不上：用题号条带兜底，置信度压低。
            merged.append({**band, "confidence": 0.6})
            filled += 1
            continue
        # 题号与顺序一律以条带为准：模型只决定分组，不能凭它的编号给题改名。
        merged.append(
            {
                **band,
                "parts": _band_geometry(band, content),
                "confidence": _candidate_confidence(candidate, band),
            }
        )
    if stats is not None:
        if filled:
            stats["anchor_fallbacks"] = filled
        if pending:
            stats["dropped_regions"] = len(pending)
    return merged


def _candidate_confidence(candidate: dict, band: dict) -> float:
    """采纳模型分组时用模型的置信度，缺了就用条带自己的。"""

    value = candidate.get("confidence", band.get("confidence", 1.0))
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 1.0
    return round(min(max(float(value), 0.0), 1.0), 4)


def _take_verified_candidate(
    pending: list[dict],
    band: dict,
    content: dict[int, list[dict]],
    blocks: list[dict],
    edges: set[str],
) -> dict | None:
    """从还没用过的模型区域里取出分组跟条带一致的那一条。"""

    for index, candidate in enumerate(pending):
        if _matches_band(candidate, band, content, blocks, edges):
            pending.pop(index)
            return candidate
    return None


def _matches_band(
    candidate: dict,
    band: dict,
    content: dict[int, list[dict]],
    blocks: list[dict],
    edges: set[str],
) -> bool:
    """模型区域圈的块，跟题号条带圈到的块是不是同一批。

    这是逐题核对的裁判：模型给整页等距网格、把页脚当题目、或者把上下题的块混进来，
    分页或块集合就对不上，这一题改由条带几何接管，并记进 stats 让人看见。
    """

    if {int(part["page_no"]) for part in candidate["parts"]} != {
        int(part["page_no"]) for part in band["parts"]
    }:
        return False
    for page_no, expected in content.items():
        if not expected:
            continue
        picked: set[str] = set()
        for part in candidate["parts"]:
            if int(part["page_no"]) != page_no:
                continue
            picked.update(
                str(block["id"])
                for block in _blocks_in_rect(blocks, page_no, part["_raw"], edges)
            )
        if picked != {str(block["id"]) for block in expected}:
            return False
    return True


def _band_geometry(band: dict, content: dict[int, list[dict]]) -> list[dict]:
    """模型定分组、文本层定坐标：矩形取内容外沿加裁剪边距。"""

    parts: list[dict] = []
    for band_part in band["parts"]:
        page_no = int(band_part["page_no"])
        page_blocks = content.get(page_no) or []
        if not page_blocks:
            continue
        outer = _union_rect(page_blocks)
        # 定位模型给的是整页等距网格，它的下沿常比本题内容低一行；裁剪边距只认内容
        # 外沿，模型下沿只用于不越过条带。
        bottom = min(
            outer[3] + _CROP_PADDING_BOTTOM,
            float(band_part["rect"][3]) + _SNAP_SLACK,
        )
        parts.append(
            {
                "page_no": page_no,
                "rect": [
                    round(max(0.0, outer[0] - _CROP_PADDING_LEFT), 1),
                    round(max(0.0, outer[1] - _CROP_PADDING_TOP), 1),
                    round(min(1000.0, outer[2] + _CROP_PADDING_RIGHT), 1),
                    round(min(1000.0, bottom), 1),
                ],
                "role": band_part.get("role") or "question",
            }
        )
    if parts:
        return parts
    # 条带这一页没有正文块（整页都是页眉页脚之类的极端情况）：保持条带原样。
    return [
        {"page_no": part["page_no"], "rect": list(part["rect"]), "role": part.get("role")}
        for part in band["parts"]
    ]


def _layout_note(stats: dict) -> str | None:
    """把模型没做到的部分写成人话：补了几题、丢了几块。"""

    notes: list[str] = []
    if stats.get("anchor_fallbacks"):
        notes.append(f"{stats['anchor_fallbacks']} 题改用题号条带")
    if stats.get("dropped_regions"):
        notes.append(f"{stats['dropped_regions']} 个模型区域与题号对不上，已忽略")
    return "；".join(notes) or None


def _rect_values(value: object) -> list[float] | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    try:
        numbers = [float(item) for item in value]
    except (TypeError, ValueError):
        return None
    if any(number < 0 or number > 1000 for number in numbers):
        return None
    if numbers[2] - numbers[0] <= 0 or numbers[3] - numbers[1] <= 0:
        return None
    return numbers


def _close_bands(questions: list[dict]) -> None:
    """同一页上按上边界排序，把每条带收在下一题开始之前。"""

    by_page: dict[int, list[dict]] = {}
    for question in questions:
        for part in question["parts"]:
            by_page.setdefault(part["page_no"], []).append(part)
    for parts in by_page.values():
        parts.sort(key=lambda part: part["rect"][1])
        for current, following in zip(parts, parts[1:]):
            limit = following["rect"][1] - _BAND_GAP
            if current["rect"][3] > limit:
                current["rect"][3] = round(max(limit, current["rect"][1] + _MIN_BAND), 1)


_MAX_BLOCKS = 400
_MAX_BLOCK_CHARS = 120
_MAX_TEXT_PAYLOAD_CHARS = 20000


_MAX_PAGE_ELEMENTS = 120


def _is_page_margin(box: list[float], height: float) -> bool:
    """页眉页脚区域内的图形（装订线、页眉横线）不算题目内容。坐标是 PDF 点。"""

    top = box[1] / height * 1000
    bottom = box[3] / height * 1000
    return top < _EDGE_MARGIN_TOP or bottom > _EDGE_MARGIN_BOTTOM


def _is_background(box: list[float], width: float, height: float) -> bool:
    """整页背景或边框：占据绝大部分页面，不能当成题目内容。"""

    return (box[2] - box[0]) > width * 0.9 and (box[3] - box[1]) > height * 0.5


def _is_content_element(box: list[float], width: float, height: float) -> bool:
    """值得进裁剪的图形元素：细长横线（答题线）或成块图形，忽略字形轮廓级碎片。"""

    box_width = box[2] - box[0]
    box_height = box[3] - box[1]
    if _is_background(box, width, height):
        return False
    if box_width >= 40 and box_height <= 4:
        return True
    return box_width >= 16 and box_height >= 16


def _element_block(
    page_no: int, suffix: str, box: list[float], width: float, height: float
) -> dict[str, object]:
    """把图形/图片包成“没有文字的内容块”，让区域几何能把它算进内容外沿。"""

    return {
        "id": f"p{page_no}{suffix}",
        "page_no": page_no,
        "rect": [
            round(max(0.0, box[0] / width * 1000), 1),
            round(max(0.0, box[1] / height * 1000), 1),
            round(min(1000.0, box[2] / width * 1000), 1),
            round(min(1000.0, box[3] / height * 1000), 1),
        ],
        "text": "",
        "image": True,
        "element": True,
    }


def _page_text_blocks(pdf_bytes: bytes) -> list[dict[str, object]]:
    """提取带归一化坐标的文本块与图形块。文字块供定位模型分组，图形块让裁剪不切图。"""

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
            for index, info in enumerate(page.get_image_info(), start=1):
                box = [float(value) for value in info["bbox"]]
                if _is_page_margin(box, height) or _is_background(box, width, height):
                    continue
                blocks.append(_element_block(page_no, f"e{index}", box, width, height))
                if index >= _MAX_PAGE_ELEMENTS:
                    break
            for index, drawing in enumerate(page.get_drawings(), start=1):
                rect = drawing.get("rect")
                if rect is None:
                    continue
                box = [float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)]
                if _is_page_margin(box, height) or not _is_content_element(box, width, height):
                    continue
                blocks.append(_element_block(page_no, f"g{index}", box, width, height))
                if index >= _MAX_PAGE_ELEMENTS:
                    break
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
            part["rect"] = [
                round(max(0.0, rect[0] - _CROP_PADDING_LEFT), 1),
                round(max(0.0, rect[1] - _CROP_PADDING_TOP), 1),
                round(min(1000.0, rect[2] + _CROP_PADDING_RIGHT), 1),
                round(min(1000.0, min(rect[3] + _CROP_PADDING_BOTTOM, band_bottom)), 1),
            ]


def _is_footer(block: dict) -> bool:
    text = str(block.get("text") or "").strip()
    return bool(text) and bool(_FOOTER_PATTERN.search(text))


_QUESTION_ANCHOR = re.compile(r"^\s*(\d{1,2})\s*[.．、)）]")
_ANSWER_HEADER = re.compile(r"参考答案|答案与解析|答案详解|^\s*答案\s*$")
_BAND_GAP = 4.0
_MIN_BAND = 10.0
# 裁剪边距（归一化 1000）：取自两份人工核验清单的均值——上/左约 5~10、下 22~26、
# 右 17~23。取整后既不再切图形与答题线，也不再把下一题的整段空白带进来。
_CROP_PADDING_TOP = 8.0
_CROP_PADDING_BOTTOM = 24.0
_CROP_PADDING_LEFT = 8.0
_CROP_PADDING_RIGHT = 20.0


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
    """每页正文的上下边界，以及答案区标题所在位置。

    页眉页脚（含浏览器打印出来的“日期 + 标题”行、“about:blank 1/4”这类页码）不算正文：
    否则最后一道题的条带会一直伸到页脚，跨页题的续段会从页眉开始。
    """

    bounds: dict[int, tuple[float, float]] = {}
    answer_top: dict[int, float] = {}
    edges = _edge_block_ids(blocks)
    for block in blocks:
        page_no = int(block["page_no"])
        rect = [float(value) for value in block["rect"]]
        text = str(block.get("text") or "")
        if text and _ANSWER_HEADER.search(text):
            answer_top[page_no] = min(answer_top.get(page_no, rect[1]), rect[1])
            continue
        if _is_footer(block) or str(block.get("id")) in edges:
            continue
        current = bounds.get(page_no)
        bounds[page_no] = (
            min(current[0], rect[1]) if current else rect[1],
            max(current[1], rect[3]) if current else rect[3],
        )
    return bounds, answer_top


def _band_rect(page_no: int, top: float, bottom: float, blocks: list[dict]) -> list[float]:
    """条带只决定收哪些内容；矩形取内容外沿加裁剪边距，不再等于条带本身。"""

    if bottom <= top:
        bottom = top + _MIN_BAND
    edges = _edge_block_ids(blocks)
    inside = [
        [float(value) for value in block["rect"]]
        for block in blocks
        if int(block["page_no"]) == page_no
        and str(block.get("id")) not in edges
        and float(block["rect"][1]) >= top - 12
        and float(block["rect"][3]) <= bottom + 12
    ]
    if not inside:
        return [80.0, round(top, 1), 920.0, round(bottom, 1)]
    return [
        round(max(0.0, min(item[0] for item in inside) - _CROP_PADDING_LEFT), 1),
        round(max(0.0, min(item[1] for item in inside) - _CROP_PADDING_TOP), 1),
        round(min(1000.0, max(item[2] for item in inside) + _CROP_PADDING_RIGHT), 1),
        round(min(1000.0, min(max(item[3] for item in inside) + _CROP_PADDING_BOTTOM, bottom)), 1),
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
    # 区域到底是谁切的必须留在状态里：视觉模型、题号锚点规则还是文本模型分组，
    # 以及为什么没走图片路径，界面和排查都靠它。
    route = attempt.get("route") or "text_anchor_rules"
    route_reason = attempt.get("fallback_reason")
    route_note = attempt.get("route_note")
    state["route"] = route
    if route_reason:
        state["fallback"] = route_reason
    if route_note:
        state["route_note"] = route_note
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
        "route": route,
        "route_reason": route_reason,
        "route_note": route_note,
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
    """清单产物版本带上内容指纹：重新定位后校对页读到的必须是最新区域。"""

    content = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode()
    tag = hashlib.sha256(content).hexdigest()[:8]
    return _persist(db, job, content, ".json", "application/json", "regions.json", "question_region_manifest", f"regions-r{revision}-{tag}", {}, source_sha, revision)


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
