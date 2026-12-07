"""把已验证的 MinerU 3.4.4 版面产物收成完整块清单。

坐标只来自文件名确定的 ``layout.json``。本地已核对的 ``content_list.json`` /
``content_list_v2.json`` 使用 0..1000 归一化坐标，``model.json`` 使用 0..1；
它们都不能替换 layout 的页面 point。缺页、缺框、未知版本或无法逆映射时失败，
不按数值大小猜单位，也不截断成一份看似完整的清单。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from pathlib import PurePosixPath
from typing import Any

import pymupdf

from app.services.imports.layout_blocks import QUESTION_START, reading_order
from app.services.imports.limits import MAX_LAYOUT_BLOCKS, MAX_PDF_PAGES
from app.services.imports.mineru_snapshot import canonical_hash

LAYOUT_FILENAME = "layout.json"
BLOCK_SCHEMA_VERSION = "mineru-page-blocks-v1"
COORDINATE_SPACE = "mineru-page-points-3.4.4"
COORDINATE_TRANSFORM_VERSION = "mineru-display-space-v1"
SUPPORTED_VERSION = "3.4.4"
SUPPORTED_BACKENDS = frozenset({"hybrid", "vlm"})
_MAX_ARTIFACT_BYTES = 32 * 1024 * 1024
_PAGE_SIZE_TOLERANCE = 2.0
_UNVERIFIED_COORDINATE_SPACE = (
    "该页显示空间与原始坐标空间尺寸相同，无法自动核验 MinerU 坐标属于哪个空间，"
    "请在第一次审核对照原页确认题框位置"
)
_START_ANYWHERE = re.compile(
    r"(?:^|[\n。；;])\s*(?:\d{1,3}\s*[.．、)）]|[【\[]?例\s*\d+|第\s*\d+\s*题|Example\s+\d+)",
    re.I,
)
_KIND = {
    "text": "text",
    "title": "text",
    "header": "text",
    "footer": "text",
    "page_number": "text",
    "code": "text",
    "code_body": "text",
    "algorithm": "text",
    "interline_equation": "formula",
    "equation": "formula",
    "equation_interline": "formula",
    "image": "figure",
    "image_body": "figure",
    "figure": "figure",
    "table": "table",
    "table_body": "table",
}


class MineruLayoutError(ValueError):
    """产物缺失或无法读取；不是某一页的坐标诊断。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def label_leaves(adapted: dict[str, Any]) -> list[dict]:
    """归题输入只含有效叶块。契约失败时不返回半份清单。"""

    if not adapted.get("ok"):
        return []
    return [block for block in adapted.get("blocks") or [] if block.get("label_input")]


def load_mineru_layout(
    db,
    job_id,
    pdf_bytes: bytes,
    *,
    artifacts: list[dict[str, Any]] | None = None,
    max_pages: int = MAX_PDF_PAGES,
    max_blocks: int = MAX_LAYOUT_BLOCKS,
) -> dict[str, Any]:
    """读取任务上已保存的 MinerU 产物，或使用调用方给出的同形清单。"""

    selected = artifacts if artifacts is not None else _artifacts_from_job(db, job_id)
    layout_artifact = _select_named(selected, LAYOUT_FILENAME)
    if layout_artifact is None:
        return _failed("MINERU_LAYOUT_MISSING", "已验证产物里没有 layout.json")
    try:
        payload = json.loads(_artifact_bytes(layout_artifact).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _failed("MINERU_LAYOUT_INVALID", "layout.json 不是合法 JSON")
    adapted = adapt_mineru_layout(
        payload,
        pdf_bytes,
        artifact_id=layout_artifact.get("artifact_id"),
        artifact_sha256=hashlib.sha256(_artifact_bytes(layout_artifact)).hexdigest(),
        relative_path=str(layout_artifact.get("relative_path") or LAYOUT_FILENAME),
    )
    _note_unused_content_lists(adapted, selected)
    leaves = [block for block in adapted["blocks"] if block.get("label_input")]
    if adapted["page_count"] > max_pages:
        _reject(adapted, "REGION_LAYOUT_TOO_LARGE", f"PDF 共 {adapted['page_count']} 页，超过 {max_pages} 页；请按完整题目或章节拆成多个文件重新上传，未截断任何页面")
    elif len(leaves) > max_blocks:
        _reject(adapted, "REGION_LAYOUT_TOO_LARGE", f"内容块共 {len(leaves)} 个，超过 {max_blocks} 个；请按完整题目或章节拆成多个文件重新上传，未截断任何块")
    return adapted


def adapt_mineru_layout(
    layout: object,
    pdf_bytes: bytes,
    *,
    artifact_id: str | None = None,
    artifact_sha256: str | None = None,
    relative_path: str = LAYOUT_FILENAME,
) -> dict[str, Any]:
    """把一份 layout 对象映射到标准 PDF 的 0..1000 显示坐标。"""

    result = _empty_result(layout, artifact_id, artifact_sha256, relative_path)
    if not isinstance(layout, dict) or not isinstance(layout.get("pdf_info"), list):
        return _fail_result(result, "MINERU_LAYOUT_INVALID", "layout.json 缺少 pdf_info")
    version = layout.get("_version_name")
    backend = layout.get("_backend")
    if version != SUPPORTED_VERSION or backend not in SUPPORTED_BACKENDS:
        return _fail_result(result, "MINERU_LAYOUT_VERSION", "MinerU 版面版本或后端不在已验证契约内")
    result["parser"] = {
        "version_name": version,
        "backend": backend,
        "contract": f"mineru-layout-{version}",
        "verified_locally": backend == "hybrid",
    }
    try:
        document = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        raise MineruLayoutError("STANDARD_PDF_INVALID", "标准 PDF 无法读取") from exc
    try:
        pages = _detach_stray_spans(layout["pdf_info"], result["diagnostics"])
        if document.page_count < 1 or len(pages) != document.page_count:
            return _fail_result(result, "MINERU_LAYOUT_PAGE_MISSING", "layout 页数与标准 PDF 不一致，未补造空页")
        seen: set[int] = set()
        mapped_blocks: list[dict] = []
        for expected, (page, raw_page) in enumerate(zip(document, pages, strict=True)):
            page_error = _take_page(result, page, raw_page, expected, artifact_id, mapped_blocks)
            if page_error is not None:
                return page_error
            seen.add(expected)
        if seen != set(range(document.page_count)):
            return _fail_result(result, "MINERU_LAYOUT_PAGE_MISSING", "layout 页码没有覆盖全部原页")
    finally:
        document.close()
    _annotate(mapped_blocks)
    result["blocks"] = mapped_blocks
    result["ok"] = True
    return result


def _take_page(result, page, raw_page, expected: int, artifact_id, mapped_blocks) -> dict | None:
    if not isinstance(raw_page, dict):
        return _fail_result(result, "MINERU_LAYOUT_INVALID", "layout 页面不是对象")
    page_idx = raw_page.get("page_idx")
    if page_idx != expected:
        return _fail_result(result, "MINERU_LAYOUT_PAGE_MISSING", "layout 页码缺失、重复或被重排")
    page_size = _page_size(raw_page.get("page_size"))
    if page_size is None:
        return _fail_result(result, "MINERU_COORDINATES_UNMAPPABLE", "layout 页面尺寸无效")
    display = page.rect
    if page.rotation not in {0, 90, 180, 270} or not _size_matches(page_size, display.width, display.height):
        return _fail_result(result, "MINERU_COORDINATES_UNMAPPABLE", "版面坐标无法逆映射到原页显示空间")
    if _coordinate_space_unverified(page):
        result["diagnostics"].append(_issue(
            "rotated_page_coordinate_space_unverified", "warning",
            page_no=expected + 1, message=_UNVERIFIED_COORDINATE_SPACE,
        ))
    if any(_nonzero_angle(block) for block in _raw_blocks(raw_page)):
        return _fail_result(result, "MINERU_COORDINATES_UNMAPPABLE", "块旋转角无法逆映射，未猜测坐标")
    para_boxes = _boxes(raw_page.get("para_blocks"))
    pre_boxes = _boxes(raw_page.get("preproc_blocks"))
    if raw_page.get("preproc_blocks") is not None and para_boxes != pre_boxes:
        result["diagnostics"].append(_issue("preproc_blocks_differ", "info", page_no=expected + 1))
    leaves_here: list[dict] = []
    for source in ("para_blocks", "discarded_blocks"):
        raw_blocks = raw_page.get(source)
        if not isinstance(raw_blocks, list):
            return _fail_result(result, "MINERU_LAYOUT_INVALID", "layout 块列表无效")
        for ordinal, raw in enumerate(raw_blocks):
            built = _convert_block(
                raw, source, ordinal, expected + 1,
                page_idx=expected, page_size=page_size, display=display, artifact_id=artifact_id,
            )
            if isinstance(built, str):
                return _fail_result(result, built, "layout 块缺少可用边界，未伪造坐标")
            mapped_blocks.extend(built)
            leaves_here.extend(block for block in built if block["label_input"])
    content = _pdf_has_content(page)
    if page.rotation == 0 and not _coordinate_space_unverified(page) and (leaves_here or content):
        supplements = _supplement_uncovered_pdf_text_blocks(
            page,
            leaves_here=leaves_here,
            page_no=expected + 1,
            page_idx=expected,
            page_size=page_size,
            display=display,
            artifact_id=artifact_id,
        )
        for sup in supplements:
            mapped_blocks.append(sup)
            leaves_here.append(sup)
            result["diagnostics"].append(
                _issue("pdf_text_supplement_added", "info", page_no=expected + 1, block_id=sup["block_id"])
            )
    blank = not leaves_here and not content
    if not leaves_here and content:
        result["diagnostics"].append(
            _issue("page_content_unmapped", "warning", page_no=expected + 1, block_id=f"page-{expected + 1}")
        )
    result["pages"].append({
        "page_no": expected + 1,
        "page_idx": expected,
        "page_size": [page_size[0], page_size[1]],
        "display_size": [round(display.width, 2), round(display.height, 2)],
        "rotation": page.rotation,
        "cropbox": [round(float(value), 2) for value in page.cropbox],
        "blank": blank,
        "block_count": len(leaves_here),
    })
    result["page_count"] = expected + 1
    return None


def _convert_block(raw, source: str, ordinal: int, page_no: int, *, page_idx: int, page_size, display, artifact_id):
    if not isinstance(raw, dict) or not _bbox_in_page(raw.get("bbox"), page_size):
        return "MINERU_BBOX_MISSING"
    children = raw.get("blocks")
    if isinstance(children, list) and children:
        parent_id = _block_id(page_no, source, ordinal, None)
        parent = _node(
            raw, source, ordinal, None, page_no, page_idx, page_size, display, artifact_id,
            label_input=False, parent_id=None,
        )
        converted = [parent]
        for index, child in enumerate(children):
            if not isinstance(child, dict) or not _bbox_in_page(child.get("bbox"), page_size):
                return "MINERU_BBOX_MISSING"
            converted.append(_node(
                child, source, ordinal, index, page_no, page_idx, page_size, display, artifact_id,
                label_input=True, parent_id=parent_id,
            ))
        parent["child_ids"] = [block["block_id"] for block in converted[1:]]
        return converted
    rows = _vertical_rows(raw)
    if rows:
        parent_id = _block_id(page_no, source, ordinal, None)
        parent = _node(
            raw, source, ordinal, None, page_no, page_idx, page_size, display, artifact_id,
            label_input=False, parent_id=None,
        )
        children = []
        for index, row in enumerate(rows):
            child = _node(
                raw, source, ordinal, index, page_no, page_idx, page_size, display, artifact_id,
                label_input=True, parent_id=parent_id,
            )
            child["rect"] = _normalize(_union(row), page_size, display)
            child["text"] = _span_text(row)
            child["content_spans"] = _content_spans(row, page_size, display)
            child["asset_ref"] = _asset_ref(row)
            child["source_locator"] += f".rows[{index}]"
            child["reason_code"] = "multi_question_atom" if _multi_question(child["text"]) else None
            children.append(child)
        parent["child_ids"] = [child["block_id"] for child in children]
        parent["reason_code"] = None
        return [parent, *children]
    return [_node(
        raw, source, ordinal, None, page_no, page_idx, page_size, display, artifact_id,
        label_input=True, parent_id=None,
    )]


def _node(raw, source, ordinal, child, page_no, page_idx, page_size, display, artifact_id, *, label_input, parent_id) -> dict:
    block_id = _block_id(page_no, source, ordinal, child)
    text = _block_text(raw)
    kind = _KIND.get(str(raw.get("type") or "text").lower(), "text")
    locator = f"pdf_info[{page_idx}].{source}[{ordinal}]"
    if child is not None and isinstance(raw.get("blocks"), list):
        locator += f".blocks[{child}]"
    return {
        "id": block_id,
        "block_id": block_id,
        "page_no": page_no,
        "kind": kind,
        "source_type": raw.get("type"),
        "text": text,
        "content_spans": _content_spans(_spans(raw), page_size, display),
        "reuse_unmapped": bool(raw.get("reuse_unmapped")) or any(
            _finite_bbox(span.get("bbox")) is None
            and (_text_span(span) or bool(span.get("image_path")))
            for span in _spans(raw)
        ),
        "image": kind in {"figure", "table"},
        "bbox_source": f"layout.json:pdf_info[{page_idx}].{source}",
        "coordinate_space": COORDINATE_SPACE,
        "rect": _normalize(raw["bbox"], page_size, display),
        "source_artifact_id": artifact_id,
        "source_locator": locator,
        "parent_id": parent_id,
        "child_ids": [],
        "asset_ref": _asset_ref(_spans(raw)),
        "reading_order": 0,
        "column": 0,
        "column_id": 0,
        "zone": 0,
        "zone_id": 0,
        "disposition": "container" if not label_input else "candidate",
        "reason_code": "multi_question_atom" if label_input and _multi_question(text) else None,
        "label_input": label_input,
    }


def _annotate(blocks: list[dict]) -> None:
    leaves = [block for block in blocks if block.get("label_input")]
    if not leaves:
        return
    probed = {block["id"]: block for block in reading_order(leaves)}
    leaf_index = 0
    for block in blocks:
        if not block.get("label_input"):
            continue
        found = probed[block["id"]]
        block["column"] = found["column"]
        block["column_id"] = found["column"]
        block["zone"] = found["zone"]
        block["zone_id"] = found["zone"]
        block["reading_order"] = leaf_index
        leaf_index += 1


def _normalize(bbox, page_size, display) -> list[float]:
    width, height = page_size
    box = (
        display.x0 + float(bbox[0]) / width * display.width,
        display.y0 + float(bbox[1]) / height * display.height,
        display.x0 + float(bbox[2]) / width * display.width,
        display.y0 + float(bbox[3]) / height * display.height,
    )
    origins = (display.x0, display.y0, display.x0, display.y0)
    spans = (display.width, display.height, display.width, display.height)
    return [
        round(min(1000.0, max(0.0, 1000.0 * (value - origin) / span)), 2)
        for value, origin, span in zip(box, origins, spans, strict=True)
    ]


def _artifacts_from_job(db, job_id) -> list[dict[str, Any]]:
    from app.models import File, ImportJob, ProcessingArtifact
    from app.services.imports.stages.prepare_pdf import ImportStageError, _open_file_record

    try:
        job_uuid = job_id if isinstance(job_id, uuid.UUID) else uuid.UUID(str(job_id))
    except (TypeError, ValueError) as exc:
        raise MineruLayoutError("MINERU_OUTPUT_INCOMPLETE", "导入任务不存在") from exc
    job = db.get(ImportJob, job_uuid)
    state = ((job.stage_states or {}).get("mineru") or {}) if job is not None else {}
    artifact_ids = (state.get("artifact_ids") or {}) if isinstance(state, dict) else {}
    if job is None or state.get("status") != "succeeded":
        raise MineruLayoutError("MINERU_OUTPUT_INCOMPLETE", "当前任务缺少已验证 MinerU 产物")
    wanted = [*(artifact_ids.get("raw_json") or [])]
    if artifact_ids.get("content_list"):
        wanted.append(artifact_ids["content_list"])
    artifacts = []
    for artifact_id in wanted:
        try:
            parsed_id = uuid.UUID(str(artifact_id))
        except (TypeError, ValueError) as exc:
            raise MineruLayoutError("MINERU_OUTPUT_INCOMPLETE", "MinerU 产物引用无效") from exc
        artifact = db.get(ProcessingArtifact, parsed_id)
        file_rec = db.get(File, artifact.file_id) if artifact is not None else None
        if (
            artifact is None
            or artifact.import_job_id != job.id
            or file_rec is None
            or artifact.checksum != file_rec.sha256
        ):
            raise MineruLayoutError("MINERU_OUTPUT_INCOMPLETE", "MinerU 产物引用无效")
        try:
            file_fd = _open_file_record(file_rec)
            try:
                chunks: list[bytes] = []
                total = 0
                while chunk := os.read(file_fd, 1024 * 1024):
                    total += len(chunk)
                    if total > _MAX_ARTIFACT_BYTES:
                        raise MineruLayoutError("REGION_LAYOUT_TOO_LARGE", "MinerU 产物超过读取上限，未截断")
                    chunks.append(chunk)
            finally:
                os.close(file_fd)
        except ImportStageError as exc:
            raise MineruLayoutError("MINERU_OUTPUT_INCOMPLETE", "MinerU 产物无法读取") from exc
        content = b"".join(chunks)
        if hashlib.sha256(content).hexdigest() != file_rec.sha256:
            raise MineruLayoutError("MINERU_OUTPUT_INCOMPLETE", "MinerU 产物校验失败")
        relative = (artifact.artifact_metadata or {}).get("relative_path") or file_rec.original_filename
        artifacts.append({"artifact_id": str(artifact.id), "relative_path": relative, "content": content})
    return artifacts


def _select_named(artifacts: list[dict], filename: str) -> dict | None:
    matches = []
    for artifact in artifacts:
        relative = str(artifact.get("relative_path") or "")
        path = PurePosixPath(relative)
        if path.name != filename or ".." in path.parts or path.is_absolute():
            continue
        matches.append(artifact)
    if not matches:
        return None
    matches.sort(key=lambda artifact: (len(PurePosixPath(str(artifact.get("relative_path"))).parts), str(artifact.get("relative_path"))))
    shortest = len(PurePosixPath(str(matches[0].get("relative_path"))).parts)
    chosen = [artifact for artifact in matches if len(PurePosixPath(str(artifact.get("relative_path"))).parts) == shortest]
    digests = {hashlib.sha256(_artifact_bytes(artifact)).hexdigest() for artifact in chosen}
    if len(digests) != 1:
        raise MineruLayoutError("MINERU_LAYOUT_AMBIGUOUS", "存在多份不一致的 layout.json，未猜测使用哪一份")
    return chosen[0]


def _note_unused_content_lists(result: dict, artifacts: list[dict]) -> None:
    for artifact in artifacts:
        name = PurePosixPath(str(artifact.get("relative_path") or "")).name
        if name == LAYOUT_FILENAME:
            continue
        if name.endswith("model.json"):
            kind = "model-json-norm-1"
        elif name.endswith("content_list_v2.json"):
            kind = "content-list-v2-norm-1000"
        elif name.endswith("content_list.json"):
            kind = "content-list-norm-1000"
        else:
            continue
        result["diagnostics"].append({
            "code": "content_list_not_coordinate_source",
            "severity": "info",
            "block_id": f"artifact-{kind}",
            "page_no": None,
            "coordinate_contract": kind,
        })


def _empty_result(layout, artifact_id, artifact_sha256, relative_path) -> dict[str, Any]:
    canonical = canonical_hash(layout) if isinstance(layout, (dict, list)) else None
    return {
        "schema_version": BLOCK_SCHEMA_VERSION,
        "ok": False,
        "error_code": None,
        "error_message": None,
        "artifact_hash": canonical,
        "artifact_sha256": artifact_sha256,
        "source_artifact_id": artifact_id,
        "relative_path": relative_path,
        "parser": None,
        "coordinate_space": COORDINATE_SPACE,
        "coordinate_transform_version": COORDINATE_TRANSFORM_VERSION,
        "page_count": 0,
        "pages": [],
        "blocks": [],
        "diagnostics": [],
    }


def _fail_result(result: dict, code: str, message: str) -> dict:
    result["ok"] = False
    result["error_code"] = code
    result["error_message"] = message
    result["blocks"] = []
    result["diagnostics"].append(_issue(code, "error", page_no=None, block_id="layout"))
    return result


def _failed(code: str, message: str) -> dict:
    return _fail_result(_empty_result({}, None, None, LAYOUT_FILENAME), code, message)


def _reject(result: dict, code: str, message: str) -> None:
    result["ok"] = False
    result["error_code"] = code
    result["error_message"] = message
    result["blocks"] = []
    result["diagnostics"].append(_issue(code, "error", page_no=None, block_id="layout"))


def _issue(code: str, severity: str, *, page_no, block_id: str | None = None, message: str | None = None) -> dict:
    issue = {
        "code": code,
        "severity": severity,
        "block_id": block_id or f"page-{page_no}",
        "page_no": page_no,
        "question_keys": [],
    }
    if message is not None:
        issue["message"] = message
    return issue


def _artifact_bytes(artifact: dict) -> bytes:
    content = artifact.get("content")
    if isinstance(content, bytes):
        return content
    if isinstance(content, str):
        return content.encode("utf-8")
    raise MineruLayoutError("MINERU_LAYOUT_INVALID", "MinerU 产物内容无效")


def _page_size(value) -> tuple[float, float] | None:
    if not isinstance(value, list) or len(value) < 2 or any(isinstance(item, bool) for item in value[:2]):
        return None
    try:
        width, height = float(value[0]), float(value[1])
    except (TypeError, ValueError):
        return None
    if width <= 1 or height <= 1:
        return None
    return width, height


def _size_matches(page_size, width: float, height: float) -> bool:
    return abs(page_size[0] - width) <= _PAGE_SIZE_TOLERANCE and abs(page_size[1] - height) <= _PAGE_SIZE_TOLERANCE


def _coordinate_space_unverified(page) -> bool:
    """显示空间与未旋转坐标空间在尺寸比对下无法区分时，本地分辨不出 MinerU 报的是哪一套。

    两种来源：

    1. 显示空间是未旋转页面的点镜像（180°）或整体平移（CropBox 原点不为 (0,0)）：两套空间
       的尺寸必然一致，``page_size`` 分辨不出 bbox 属于哪一套。
    2. 90°/270° 交换宽高：非正方形页面上未旋转尺寸与显示尺寸相差超过
       ``_PAGE_SIZE_TOLERANCE``，按未旋转尺寸声明会在尺寸比对处失败关闭；只有正方形或近
       正方形页面（宽高差落在该容差内）两套尺寸都能通过比对，本地同样分辨不出。

    rotation=0 且 CropBox 原点为 (0,0) 时显示空间就是未旋转坐标空间本身，不存在错配，不告警。
    """

    if page.rotation == 180 or page.cropbox.x0 != 0 or page.cropbox.y0 != 0:
        return True
    if page.rotation in {90, 270}:
        display = page.rect
        return _size_matches((page.cropbox.width, page.cropbox.height), display.width, display.height)
    return False


def _bbox_in_page(value, page_size) -> bool:
    box = _finite_bbox(value)
    if box is None or page_size is None:
        return False
    width, height = page_size
    if max(box) <= 1.5 and max(width, height) > 50:
        return False
    limits = (width, height, width, height)
    inside = all(-1 <= number <= limit + 1 for number, limit in zip(box, limits, strict=True))
    return inside and box[2] > box[0] and box[3] > box[1]


def _finite_bbox(value) -> list[float] | None:
    if not isinstance(value, list) or len(value) != 4 or any(isinstance(item, bool) for item in value):
        return None
    try:
        box = [float(item) for item in value]
    except (TypeError, ValueError):
        return None
    if not all(number == number and abs(number) != float("inf") for number in box):
        return None
    return box


def _raw_blocks(page: dict) -> list[dict]:
    blocks = []
    for key in ("para_blocks", "discarded_blocks"):
        blocks.extend(block for block in page.get(key) or [] if isinstance(block, dict))
        for block in page.get(key) or []:
            if isinstance(block, dict):
                blocks.extend(child for child in block.get("blocks") or [] if isinstance(child, dict))
    return blocks


def _boxes(blocks) -> list[tuple] | None:
    if not isinstance(blocks, list):
        return None
    boxes = []
    for block in blocks:
        if not isinstance(block, dict) or not isinstance(block.get("bbox"), list):
            return None
        boxes.append(tuple(block["bbox"]))
    return boxes


def _nonzero_angle(block: dict) -> bool:
    if block.get("angle") not in (None, 0):
        return True
    return any(_nonzero_angle(child) for child in block.get("blocks") or [] if isinstance(child, dict))


def _spans(block: dict) -> list[dict]:
    spans = []
    for line in block.get("lines") or []:
        if isinstance(line, dict):
            spans.extend(span for span in line.get("spans") or [] if isinstance(span, dict))
    return spans


_SPAN_TOLERANCE = 2.0


def _inside(outer, inner, tolerance: float = _SPAN_TOLERANCE) -> bool:
    return (
        inner[0] >= outer[0] - tolerance and inner[1] >= outer[1] - tolerance
        and inner[2] <= outer[2] + tolerance and inner[3] <= outer[3] + tolerance
    )

def _bbox_area(bbox: list[float]) -> float:
    return max(0.0, bbox[2] - bbox[0]) * max(0.0, bbox[3] - bbox[1])


def _leaf_nodes(page: dict) -> list[dict]:
    nodes = []
    for source in ("para_blocks", "discarded_blocks"):
        for raw in page.get(source) or []:
            if not isinstance(raw, dict):
                continue
            children = raw.get("blocks")
            if isinstance(children, list) and children:
                nodes.extend(child for child in children if isinstance(child, dict))
            else:
                nodes.append(raw)
    return nodes


def _with_span_sources(raw, locator: str):
    """固定原始出现位置；在迁移、拆行前标注，不按内容或 bbox 推断身份。"""
    if not isinstance(raw, dict):
        return raw
    node = dict(raw)
    lines = []
    for line_index, line in enumerate(raw.get("lines") or []):
        if not isinstance(line, dict):
            lines.append(line)
            continue
        # 每个数组位置独立复制，即使调用方在多个位置重用了同一个 dict。
        spans = [
            {**span, "_source_locator": f"{locator}.lines[{line_index}].spans[{span_index}]"}
            if isinstance(span, dict) else span
            for span_index, span in enumerate(line.get("spans") or [])
        ]
        lines.append({**line, "spans": spans})
    node["lines"] = lines
    if isinstance(raw.get("blocks"), list):
        node["blocks"] = [
            _with_span_sources(child, f"{locator}.blocks[{index}]")
            for index, child in enumerate(raw["blocks"])
        ]
    return node


def _detach_stray_spans(pages: list, diagnostics: list[dict]) -> list:
    """摘下父框外的 span；仅在唯一、尺寸相称的空文本叶块中保留越界文字。"""

    import copy

    pages = copy.deepcopy(pages)
    for page_index, page in enumerate(pages):
        if not isinstance(page, dict):
            continue
        for source in ("para_blocks", "discarded_blocks"):
            if isinstance(page.get(source), list):
                page[source] = [
                    _with_span_sources(raw, f"pdf_info[{page_index}].{source}[{index}]")
                    for index, raw in enumerate(page[source])
                ]
    stray_sources = []
    for page_index, page in enumerate(pages):
        if not isinstance(page, dict):
            continue
        for node in _leaf_nodes(page):
            parent = _finite_bbox(node.get("bbox"))
            if parent is None:
                continue
            stray = []
            for line in node.get("lines") or []:
                if not isinstance(line, dict):
                    continue
                spans = [span for span in line.get("spans") or [] if isinstance(span, dict)]
                outside = [
                    (span, bbox)
                    for span in spans
                    if (bbox := _finite_bbox(span.get("bbox"))) is not None and not _inside(parent, bbox)
                ]
                if outside:
                    stray.extend(outside)
                    outside_ids = {id(span) for span, _bbox in outside}
                    line["spans"] = [span for span in spans if id(span) not in outside_ids]
            if not stray:
                continue
            node["lines"] = [line for line in node.get("lines") or [] if not isinstance(line, dict) or line.get("spans")]
            stray_sources.append({"page_index": page_index, "source": node, "strays": stray})

    assignments = {}
    unresolved_sources = set()
    for record in stray_sources:
        page_index = record["page_index"]
        source = record["source"]
        for span, bbox in record["strays"]:
            if not _text_span(span):
                unresolved_sources.add(id(source))
                continue
            local_hosts = _empty_text_hosts(pages[page_index], bbox, source)
            target = None
            target_page = page_index
            if len(local_hosts) == 1:
                target = local_hosts[0]
            elif not local_hosts and page_index + 1 < len(pages) and isinstance(pages[page_index + 1], dict):
                following_hosts = _empty_text_hosts(pages[page_index + 1], bbox, source)
                if len(following_hosts) == 1:
                    target = following_hosts[0]
                    target_page = page_index + 1
            if target is None:
                unresolved_sources.add(id(source))
                continue
            key = (target_page, id(target))
            assignments.setdefault(key, {"target": target, "items": []})["items"].append((record, span))

    relocated = set()
    for (target_page, _target_id), assignment in assignments.items():
        target = assignment["target"]
        items = assignment["items"]
        spans = [span for _record, span in items]
        union = _union(spans)
        target_bbox = _finite_bbox(target.get("bbox"))
        if (
            target_bbox is None
            or not _inside(target_bbox, union)
            or _bbox_area(target_bbox) > 2 * _bbox_area(union) + _SPAN_HOST_AREA_TOLERANCE
        ):
            unresolved_sources.update(id(record["source"]) for record, _span in items)
            continue
        target["lines"] = [
            *(target.get("lines") or []),
            {"bbox": list(target["bbox"]), "spans": spans},
        ]
        for record, _span in items:
            relocation = (id(record["source"]), target_page)
            if relocation in relocated:
                continue
            relocated.add(relocation)
            diagnostics.append(_issue(
                "mineru_span_relocated", "warning", page_no=target_page + 1,
                message="MinerU 越界文字已按坐标迁入唯一空文本叶块，请人工核对",
            ))

    for record in stray_sources:
        if id(record["source"]) not in unresolved_sources:
            continue
        record["source"]["reuse_unmapped"] = True
        diagnostics.append(_issue(
            "mineru_span_outside_parent", "warning", page_no=record["page_index"] + 1,
            message="MinerU 有 span 坐标落在所属块外且没有唯一合适的空文本宿主，已丢弃，请对照原页核对",
        ))
    return pages


def _empty_text_hosts(page: dict, bbox: list[float], source: dict) -> list[dict]:
    hosts = []
    for candidate in _leaf_nodes(page):
        candidate_bbox = _finite_bbox(candidate.get("bbox"))
        if (
            candidate is source
            or candidate_bbox is None
            or _block_text(candidate)
            or str(candidate.get("type") or "text").lower() not in {"text", "title"}
            or not _inside(candidate_bbox, bbox)
        ):
            continue
        hosts.append(candidate)
    return hosts


_SPAN_HOST_AREA_TOLERANCE = 1.0

def _vertical_rows(block: dict) -> list[list[dict]] | None:
    spans = [
        (span, bbox)
        for span in _spans(block)
        if (bbox := _finite_bbox(span.get("bbox"))) is not None
    ]
    if len(spans) < 2:
        return None
    spans.sort(key=lambda row: (row[1][1], row[1][0]))
    rows = [[spans[0][0]]]
    for span, bbox in spans[1:]:
        previous_bbox = _finite_bbox(rows[-1][-1].get("bbox"))
        if bbox[1] >= previous_bbox[3] - 0.5:
            rows.append([span])
        else:
            rows[-1].append(span)
    return rows if len(rows) > 1 else None


def _union(spans: list[dict]) -> list[float]:
    boxes = [box for span in spans if (box := _finite_bbox(span.get("bbox"))) is not None]
    return [
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    ]


def _block_text(block: dict) -> str:
    return _span_text(_spans(block))

def _text_span(span: dict) -> bool:
    if span.get("image_path"):
        return False
    return any(
        isinstance(span.get(field), str) and bool(span[field].strip())
        for field in ("content", "html")
    )


def _span_text(spans: list[dict]) -> str:
    parts = []
    for span in spans:
        value = span.get("content")
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(span.get("html"), str):
            parts.append(span["html"])
    return "".join(parts).strip()


def _content_spans(spans, page_size, display):
    """原始数学/HTML不经标签用纯文本折叠，附可验证的显示坐标。"""
    return [
        {
            "source_locator": span.get("_source_locator"),
            "rect": _normalize(box, page_size, display) if (box := _finite_bbox(span.get("bbox"))) is not None else None,
            "type": span.get("type"),
            "content": span.get("content"),
            "html": span.get("html"),
            "image_path": span.get("image_path"),
        }
        for span in spans
    ]


def _asset_ref(spans: list[dict]) -> str | None:
    for span in spans:
        reference = span.get("image_path")
        if not isinstance(reference, str) or not reference.strip():
            continue
        path = PurePosixPath(reference.strip())
        if path.is_absolute() or ".." in path.parts or ":" in reference:
            return None
        return path.as_posix()
    return None


def _multi_question(text: str) -> bool:
    return len(_START_ANYWHERE.findall(text or "")) >= 2


def _block_id(page_no: int, source: str, ordinal: int, child: int | None) -> str:
    prefix = "b" if source == "para_blocks" else "s" if source == "pdf_text_supplement" else "x"
    base = f"p{page_no}{prefix}{ordinal:04d}"
    return base if child is None else f"{base}c{child:02d}"


def _rect_covered_by_any(rect: list[float], existing: list[list[float]]) -> bool:
    area = _bbox_area(rect)
    width = max(0.0, rect[2] - rect[0])
    height = max(0.0, rect[3] - rect[1])
    if area <= 0 or width <= 0 or height <= 0:
        return True
    for other in existing:
        ox = min(rect[2], other[2]) - max(rect[0], other[0])
        oy = min(rect[3], other[3]) - max(rect[1], other[1])
        if ox <= 0 or oy <= 0:
            continue
        if (ox * oy) / area >= 0.2 or (oy / height >= 0.5 and ox / width >= 0.2):
            return True
    return False


def _has_existing_between(top_rect: list[float], bottom_rect: list[float], existing: list[list[float]]) -> bool:
    if bottom_rect[1] <= top_rect[3]:
        return False
    band_top, band_bottom = top_rect[3], bottom_rect[1]
    band_left = min(top_rect[0], bottom_rect[0])
    band_right = max(top_rect[2], bottom_rect[2])
    for other in existing:
        if other[3] > band_top and other[1] < band_bottom and other[2] > band_left and other[0] < band_right:
            return True
    return False


# 显示坐标恒为 0..1000，用固定宽度换算“页宽比例”阈值。
_SUPPLEMENT_PAGE_WIDTH_UNITS = 1000.0
_MEANINGFUL_SINGLE_CHAR = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]")


def _supplement_text_is_meaningful(text: str) -> bool:
    """过滤纯空白、孤立标点与页码噪声，但保留 A–H 选项字母、0–9 和单字答案。"""
    compact = re.sub(r"\s+", "", text or "")
    if not compact:
        return False
    if len(compact) >= 2:
        return True
    return _MEANINGFUL_SINGLE_CHAR.fullmatch(compact) is not None


def _horizontal_gap(left: list[float], right: list[float]) -> float:
    """两个矩形在水平方向上的最近距离；重叠或相交时返回 0。"""
    return max(0.0, left[0] - right[2], right[0] - left[2])


def _rows_share_column(prev: list[float], curr: list[float]) -> bool:
    """相邻漏检行是否属于同一栏：横向投影重叠足够，或左边界基本对齐。"""
    overlap = min(prev[2], curr[2]) - max(prev[0], curr[0])
    narrower = min(max(1.0, prev[2] - prev[0]), max(1.0, curr[2] - curr[0]))
    if overlap > 0 and overlap / narrower >= 0.5:
        return True
    return abs(prev[0] - curr[0]) <= _SUPPLEMENT_PAGE_WIDTH_UNITS * 0.05


def _supplement_uncovered_pdf_text_blocks(
    page,
    *,
    leaves_here: list[dict],
    page_no: int,
    page_idx: int,
    page_size: tuple[float, float],
    display,
    artifact_id: str | None,
) -> list[dict]:
    """对带原生文字层的数字 PDF 补齐与全部 MinerU 块无重叠的漏检文本块。

    只做确定性的几何无重叠检测，不依赖关键词或版式启发式；补齐块沿用相同
    0..1000 显示坐标与确定性 source_locator，交上游定位模型统一判归属。
    """
    existing_rects = [b["rect"] for b in leaves_here if _finite_bbox(b.get("rect")) is not None]
    raw_dict = page.get_text("dict")
    display_size = (float(display.width), float(display.height))
    uncovered_fragments: list[dict] = []
    for block in raw_dict.get("blocks") or []:
        if block.get("type") != 0:
            continue
        for line in block.get("lines") or []:
            direction = line.get("dir") or (1.0, 0.0)
            if abs(float(direction[0]) - 1.0) > 0.1 or abs(float(direction[1])) > 0.1:
                continue
            raw_bbox = line.get("bbox")
            bbox = _finite_bbox(list(raw_bbox)) if isinstance(raw_bbox, (list, tuple)) else None
            if bbox is None or not _bbox_in_page(bbox, display_size):
                continue
            text = "".join(
                str(span.get("text") or "")
                for span in (line.get("spans") or [])
                if isinstance(span, dict)
            ).strip()
            if not text:
                continue
            norm = _normalize(bbox, display_size, display)
            if _rect_covered_by_any(norm, existing_rects):
                continue
            uncovered_fragments.append({"bbox": bbox, "rect": norm, "text": text})
    if not uncovered_fragments:
        return []

    # 同行片段按纵中心合并（例如被矢量公式隔开的“【答案】（1）”与“．”），但横向
    # 间距超过“2.5 行高或 6% 页宽”时视为跨栏/跨区，保留各自独立可裁切边界。
    uncovered_fragments.sort(key=lambda item: (item["rect"][1], item["rect"][0]))
    rows: list[list[dict]] = []
    for frag in uncovered_fragments:
        f_mid = (frag["rect"][1] + frag["rect"][3]) / 2.0
        f_h = max(1.0, frag["rect"][3] - frag["rect"][1])
        placed = False
        for row in reversed(rows):
            r_top = min(x["rect"][1] for x in row)
            r_bot = max(x["rect"][3] for x in row)
            r_left = min(x["rect"][0] for x in row)
            r_right = max(x["rect"][2] for x in row)
            r_mid = (r_top + r_bot) / 2.0
            r_h = max(1.0, r_bot - r_top)
            gap = _horizontal_gap(frag["rect"], [r_left, r_top, r_right, r_bot])
            max_gap = max(f_h * 2.5, _SUPPLEMENT_PAGE_WIDTH_UNITS * 0.06)
            if abs(f_mid - r_mid) <= 0.6 * max(f_h, r_h) and gap <= max_gap:
                row.append(frag)
                placed = True
                break
        if not placed:
            rows.append([frag])

    merged_rows: list[dict] = []
    for row in rows:
        row.sort(key=lambda item: item["rect"][0])
        joined = " ".join(item["text"] for item in row).strip()
        if not _supplement_text_is_meaningful(joined):
            continue
        row_bbox = [
            min(item["bbox"][0] for item in row),
            min(item["bbox"][1] for item in row),
            max(item["bbox"][2] for item in row),
            max(item["bbox"][3] for item in row),
        ]
        merged_rows.append({
            "bbox": row_bbox,
            "rect": _normalize(row_bbox, display_size, display),
            "text": joined,
        })
    if not merged_rows:
        return []

    # 纵向行间距紧密且中间未隔着既有 MinerU 块的漏检行聚为同一补充块（段落空隙处
    # 自然分开）；横向无重叠且左边界错位的行属于不同栏，禁止揉进同一跨栏块。
    merged_rows.sort(key=lambda item: (item["rect"][1], item["rect"][0]))
    clusters: list[list[dict]] = [[merged_rows[0]]]
    for row in merged_rows[1:]:
        prev = clusters[-1][-1]
        prev_h = max(1.0, prev["rect"][3] - prev["rect"][1])
        curr_h = max(1.0, row["rect"][3] - row["rect"][1])
        gap = row["rect"][1] - prev["rect"][3]
        if (
            _rows_share_column(prev["rect"], row["rect"])
            and gap <= 0.65 * max(prev_h, curr_h)
            and not _has_existing_between(prev["rect"], row["rect"], existing_rects)
        ):
            clusters[-1].append(row)
        else:
            clusters.append([row])

    supplements: list[dict] = []
    for ordinal, cluster in enumerate(clusters):
        block_bbox = [
            min(row["bbox"][0] for row in cluster),
            min(row["bbox"][1] for row in cluster),
            max(row["bbox"][2] for row in cluster),
            max(row["bbox"][3] for row in cluster),
        ]
        # 避免补充块框与既有 MinerU 块重叠造成跨块误切，同时允许整行文字包含内嵌矢量公式。
        block_rect = _normalize(block_bbox, display_size, display)
        locator = f"pdf_info[{page_idx}].pdf_text_supplement[{ordinal}]"
        block_id = _block_id(page_no, "pdf_text_supplement", ordinal, None)
        content_spans = [
            {
                "source_locator": f"{locator}.lines[{line_idx}].spans[0]",
                "rect": row["rect"],
                "type": "text",
                "content": row["text"],
                "html": None,
                "image_path": None,
            }
            for line_idx, row in enumerate(cluster)
        ]
        full_text = "\n".join(row["text"] for row in cluster)
        supplements.append({
            "id": block_id,
            "block_id": block_id,
            "page_no": page_no,
            "kind": "text",
            "source_type": "text",
            "text": full_text,
            "content_spans": content_spans,
            "reuse_unmapped": False,
            "image": False,
            "bbox_source": f"pdf_text_supplement:page[{page_idx}]",
            "coordinate_space": COORDINATE_SPACE,
            "rect": block_rect,
            "source_artifact_id": artifact_id,
            "source_locator": locator,
            "parent_id": None,
            "child_ids": [],
            "asset_ref": None,
            "reading_order": 0,
            "column": 0,
            "column_id": 0,
            "zone": 0,
            "zone_id": 0,
            "disposition": "candidate",
            "reason_code": "multi_question_atom" if _multi_question(full_text) else None,
            "label_input": True,
        })
    return supplements


def _pdf_has_content(page) -> bool:
    if page.get_text("text").strip() or page.get_images():
        return True
    return bool(page.get_drawings())


# 题号形态与原生文本块共用，避免两套定义。
_ = QUESTION_START
