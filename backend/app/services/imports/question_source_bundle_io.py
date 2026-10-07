"""受控读取、裁剪和不可变产物写入。

这里只处理字节与归属，不解释区域修订。调用方负责事务，本模块不提交。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import uuid
from pathlib import PurePosixPath

import pymupdf

from app.config import settings
from app.models import File, ImportJobStage, ProcessingArtifact
from app.services.imports.artifacts import get_or_create_artifact, store_binary_asset
from app.services.imports.limits import (
    MAX_ASSET_BYTES as MAX_ASSET_BYTES,
    MAX_BUNDLE_BYTES as MAX_BUNDLE_BYTES,
    MAX_RENDER_PIXELS as MAX_PIXELS,
    MIB,
)
from app.services.imports.mineru_snapshot import canonical_hash
from app.services.imports.stages.prepare_pdf import ImportStageError, _open_file_record
from app.utils.errors import BusinessError, ErrorCode
from app.utils.file_descriptors import FileDescriptorValidationError, read_fd_bytes

PDF_MIME = "application/pdf"
PNG_MIME = "image/png"
JSON_MIME = "application/json"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PDF_MAGIC = b"%PDF-"
_LAYOUT_FILENAME = "layout.json"
_LAYOUT_VERSION = "3.4.4"
# 本地样本是 hybrid。B 的同版本契约也接受 vlm，不能把 vlm 当成唯一后端。
_LAYOUT_BACKENDS = frozenset({"hybrid", "vlm"})
_COORDINATE_SPACE = "mineru-page-points-3.4.4"
_PAGE_KEYS = {"Type", "MediaBox", "Rotate", "Resources", "Parent", "Contents"}
_IMAGE_KEYS = {
    "Type",
    "Subtype",
    "Width",
    "Height",
    "BitsPerComponent",
    "ColorSpace",
    "Length",
    "Filter",
    "DecodeParms",
}
_IMAGE_FILTERS = {"/FlateDecode", "/DCTDecode"}
_JPEG_SOF = {
    0xC0, 0xC1, 0xC2, 0xC3,
    0xC5, 0xC6, 0xC7,
    0xC9, 0xCA, 0xCB,
    0xCD, 0xCE, 0xCF,
}
_PDF_NUMBER = rb"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_IMAGE_CONTENT = re.compile(
    rb"\s*q\s+"
    + _PDF_NUMBER
    + rb"(?:\s+"
    + _PDF_NUMBER
    + rb"){5}\s+cm\s*/([A-Za-z0-9_.\-]+)\s+Do\s*Q\s*\Z"
)
_XOBJECT_DICT = re.compile(r"^<<\s*/([A-Za-z0-9_.\-]+)\s+(\d+)\s+0\s+R\s*>>$")
_FORBIDDEN_PDF = re.compile(
    r"/(?:EmbeddedFiles|EmbeddedFile|JavaScript|Filespec|Launch|RichMedia|Annots|Annot|OpenAction|AcroForm|OCProperties)\b"
)


def canonical_json(payload: object) -> bytes:
    """稳定 JSON。调用方必须先去掉不可序列化的对象。"""

    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def sha256_hex(content: bytes) -> str:
    """计算字节内容的 SHA-256 十六进制摘要。"""
    return hashlib.sha256(content).hexdigest()


def source_byte_limit() -> int:
    """返回源文件允许的最大字节数（由配置的文件大小上限换算）。"""
    return settings.MAX_FILE_SIZE_MB * MIB


def figure_resource_path(job_id: uuid.UUID, question_key: str, figure_id: str) -> str:
    """服务端资源 URL。不是磁盘路径，也不能由模型拼出来再回读。"""

    if "/" in question_key or "/" in figure_id or "\\" in question_key or "\\" in figure_id:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图路径无效")
    if question_key in {"", ".", ".."} or figure_id in {"", ".", ".."}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图路径无效")
    return (
        f"/api/v1/imports/{job_id}/question-source-bundles/"
        f"{question_key}/figures/{figure_id}"
    )


def persist_bytes(
    db,
    job,
    content: bytes,
    *,
    suffix: str,
    filename: str,
    mime: str,
    file_type: str,
    artifact_type: str,
    version: str,
    metadata: dict,
    max_bytes: int,
) -> ProcessingArtifact:
    """按内容版本写入。版本已存在时返回原行，不覆盖历史文件。"""

    if sha256_hex(content) != version or len(version) != 64 or any(character not in "0123456789abcdef" for character in version):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料版本无效")
    try:
        stored = store_binary_asset(
            content,
            suffix=suffix,
            filename=filename,
            mime_type=mime,
            max_bytes=max_bytes,
        )
    except ValueError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料产物超出允许范围") from exc
    file_rec = File(
        storage_key=stored.storage_key,
        original_filename=stored.original_filename,
        mime_type=mime,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        file_type=file_type,
    )
    db.add(file_rec)
    db.flush()
    artifact = get_or_create_artifact(
        db,
        job.id,
        artifact_type,
        version,
        file_id=file_rec.id,
        stage=ImportJobStage.cropping_questions,
        checksum=stored.sha256,
        artifact_metadata=metadata,
    )
    if artifact.import_job_id != job.id or artifact.checksum != stored.sha256:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料产物版本冲突")
    return artifact


def read_verified_artifact(
    db,
    job,
    artifact_id: object,
    *,
    expected_types: set[str],
    expected_file_types: set[str],
    max_bytes: int,
    expected_sha: str | None = None,
    mime_types: set[str] | None = None,
    magic: tuple[bytes, ...] = (),
) -> tuple[ProcessingArtifact, File, bytes]:
    """UUID 只用来定位。任务、类型、摘要和真实字节都必须同时成立。"""

    try:
        parsed_id = uuid.UUID(str(artifact_id))
    except (TypeError, ValueError, AttributeError) as exc:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "材料产物不存在") from exc
    artifact = db.get(ProcessingArtifact, parsed_id)
    file_rec = db.get(File, artifact.file_id) if artifact is not None else None
    if (
        artifact is None
        or file_rec is None
        or artifact.import_job_id != job.id
        or artifact.artifact_type not in expected_types
        or file_rec.file_type not in expected_file_types
    ):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "材料产物不存在")
    if mime_types is not None and file_rec.mime_type not in mime_types:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "材料产物不存在")
    if (
        not artifact.checksum
        or artifact.checksum != file_rec.sha256
        or file_rec.size_bytes > max_bytes
        or file_rec.size_bytes < 0
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料产物校验失败")
    if expected_sha is not None and expected_sha != file_rec.sha256:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料产物校验失败")
    try:
        file_fd = _open_file_record(file_rec)
        try:
            content = read_fd_bytes(file_fd, max_bytes=max_bytes)
        finally:
            os.close(file_fd)
    except (ImportStageError, FileDescriptorValidationError, OSError) as exc:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料产物无法读取") from exc
    if len(content) != file_rec.size_bytes or sha256_hex(content) != file_rec.sha256:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料产物校验失败")
    if magic and not any(content.startswith(prefix) for prefix in magic):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料产物校验失败")
    return artifact, file_rec, content


def current_source_sha256(db, job) -> str:
    """读取并核验任务当前的标准 PDF 产物，返回其 SHA-256；无法核验时抛错。"""
    outputs = (job.stage_outputs or {}).get("preparing_pdf")
    if not isinstance(outputs, dict) or "artifact_id" not in outputs:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前标准 PDF 无法核验")
    _artifact, file_rec, _content = read_verified_artifact(
        db,
        job,
        outputs["artifact_id"],
        expected_types={"standard_pdf"},
        expected_file_types={"standard_pdf"},
        max_bytes=source_byte_limit(),
        mime_types={PDF_MIME},
        magic=(_PDF_MAGIC,),
    )
    recorded = outputs.get("checksum")
    if isinstance(recorded, str) and recorded != file_rec.sha256:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "当前标准 PDF 无法核验")
    return file_rec.sha256


def current_mineru_artifact_hash(db, job) -> str:
    """当前解析摘要覆盖 content_list 与选中 layout.json 的内容，不含产物 ID。

    layout 只认 ``regions.source_artifact_id``，且该 ID 必须出现在当前
    ``mineru.raw_json`` 里。不取 raw_json 的第一份，也不用 B 的单独
    canonical hash 代替这份摘要。
    """

    outputs = (job.stage_outputs or {}).get("mineru")
    regions = (job.stage_outputs or {}).get("regions")
    if not isinstance(outputs, dict) or not isinstance(regions, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前解析产物无法核验")
    content_id = _uuid_text(outputs.get("content_list"))
    source_id = _uuid_text(regions.get("source_artifact_id"))
    raw_ids = _raw_json_ids(outputs.get("raw_json"))
    if content_id is None or source_id is None or source_id not in raw_ids:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前解析产物无法核验")
    if regions.get("coordinate_space") != _COORDINATE_SPACE:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前解析产物无法核验")
    _content_artifact, _content_file, content_bytes = read_verified_artifact(
        db,
        job,
        content_id,
        expected_types={"mineru_content_list"},
        expected_file_types={"mineru_content_list"},
        max_bytes=source_byte_limit(),
        mime_types={JSON_MIME},
    )
    layout_artifact, layout_file, layout_bytes = read_verified_artifact(
        db,
        job,
        source_id,
        expected_types={"mineru_raw_json"},
        expected_file_types={"mineru_raw_json"},
        max_bytes=source_byte_limit(),
        mime_types={JSON_MIME},
    )
    _require_layout_name(layout_artifact, layout_file)
    canonical = _layout_canonical(layout_bytes)
    if regions.get("artifact_hash") != canonical:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "当前解析产物无法核验")
    recorded_sha = regions.get("artifact_sha256")
    if recorded_sha is not None and recorded_sha != sha256_hex(layout_bytes):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "当前解析产物无法核验")
    return sha256_hex(canonical_json({
        "content_list_sha256": sha256_hex(content_bytes),
        "layout_canonical_sha256": canonical,
        "layout_sha256": sha256_hex(layout_bytes),
    }))


def crop_exact_png(pdf_bytes: bytes, page_no: int, rect: list[float], dpi: int) -> bytes:
    """按显示坐标精确裁 PNG：先检查整页像素，再向下/向上取整，不再扩边。"""

    if not isinstance(dpi, int) or isinstance(dpi, bool) or not 72 <= dpi <= 300:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪分辨率无效")
    if (
        not isinstance(pdf_bytes, bytes)
        or len(pdf_bytes) > source_byte_limit()
        or not pdf_bytes.startswith(_PDF_MAGIC)
    ):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "标准 PDF 无法裁剪")
    try:
        document = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "标准 PDF 无法裁剪") from exc
    try:
        if (
            not document.is_pdf
            or not isinstance(page_no, int)
            or isinstance(page_no, bool)
            or not 1 <= page_no <= document.page_count
        ):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪页码无效")
        page = document[page_no - 1]
        if _pixel_count(page.rect.width, page.rect.height, dpi) > MAX_PIXELS:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪图片像素超出上限")
        clip = _display_clip(page.rect, rect)
        pixmap = page.get_pixmap(dpi=dpi, alpha=False)
        try:
            pixels = _pixel_bounds(page.rect, clip, pixmap)
            if pixels.is_empty or pixels.width < 1 or pixels.height < 1:
                raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪区域超出页面")
            if pixels.width * pixels.height > MAX_PIXELS:
                raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪图片像素超出上限")
            target = pymupdf.Pixmap(pixmap.colorspace, pixels, False)
            target.copy(pixmap, pixels)
            content = target.tobytes("png")
        finally:
            pixmap = None
    finally:
        document.close()
    if len(content) > MAX_ASSET_BYTES or not content.startswith(_PNG_MAGIC):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪图片大小超出上限")
    return content


def assert_pdf_matches_pngs(pdf_bytes: bytes, pngs: list[bytes]) -> None:
    """逐题 PDF 必须是每页恰好一张已确认图像的展示，不能另附隐藏内容。"""

    if not pdf_bytes.startswith(_PDF_MAGIC):
        _pdf_mismatch()
    try:
        document = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "逐题 PDF 与片段 PNG 不一致") from exc
    try:
        if document.page_count != len(pngs) or not pngs:
            _pdf_mismatch()
        _assert_pdf_container(document)
        for index, png in enumerate(pngs):
            _assert_page_matches_png(document, document[index], png)
    finally:
        document.close()


def ensure_image_pixel_budget(content: bytes) -> None:
    """只读图像头。超过 9MP 或头不可读时不解码。"""

    _require_declared_budget(content)


def _rgb_samples(content: bytes) -> tuple[int, int, bytes]:
    width, height = _require_declared_budget(content)
    pixmap = pymupdf.Pixmap(content)
    if pixmap.alpha:
        pixmap = pymupdf.Pixmap(pixmap, 0)
    if pixmap.colorspace != pymupdf.csRGB:
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pixmap)
    if (
        pixmap.width != width
        or pixmap.height != height
        or pixmap.width * pixmap.height > MAX_PIXELS
    ):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料图片无法核验")
    return pixmap.width, pixmap.height, bytes(pixmap.samples)


def _pixel_count(width: float, height: float, dpi: int) -> int:
    return math.ceil(width * dpi / 72) * math.ceil(height * dpi / 72)


def _display_clip(bounds: pymupdf.Rect, normalized: list[float]) -> pymupdf.Rect:
    x0, y0, x1, y1 = normalized
    rect = pymupdf.Rect(
        bounds.x0 + bounds.width * x0 / 1000,
        bounds.y0 + bounds.height * y0 / 1000,
        bounds.x0 + bounds.width * x1 / 1000,
        bounds.y0 + bounds.height * y1 / 1000,
    ) & bounds
    if rect.is_empty or rect.width <= 1 or rect.height <= 1:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪区域超出页面")
    return rect


def _pixel_bounds(bounds: pymupdf.Rect, clip: pymupdf.Rect, source: pymupdf.Pixmap) -> pymupdf.IRect:
    if bounds.width <= 0 or bounds.height <= 0:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪区域超出页面")
    return pymupdf.IRect(
        math.floor((clip.x0 - bounds.x0) / bounds.width * source.width),
        math.floor((clip.y0 - bounds.y0) / bounds.height * source.height),
        math.ceil((clip.x1 - bounds.x0) / bounds.width * source.width),
        math.ceil((clip.y1 - bounds.y0) / bounds.height * source.height),
    ) & source.irect


def _uuid_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def _raw_json_ids(value: object) -> set[str]:
    if not isinstance(value, list) or not value:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前解析产物无法核验")
    parsed = set()
    for item in value:
        text = _uuid_text(item)
        if text is None:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前解析产物无法核验")
        parsed.add(text)
    return parsed


def _require_layout_name(artifact, file_rec) -> None:
    metadata = artifact.artifact_metadata if isinstance(artifact.artifact_metadata, dict) else {}
    relative = metadata.get("relative_path") or file_rec.original_filename
    if not isinstance(relative, str) or "\\" in relative:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前解析产物无法核验")
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or path.name != _LAYOUT_FILENAME:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前解析产物无法核验")


def _layout_canonical(content: bytes) -> str:
    try:
        payload = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前解析产物无法核验") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("_version_name") != _LAYOUT_VERSION
        or payload.get("_backend") not in _LAYOUT_BACKENDS
    ):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前解析产物无法核验")
    try:
        return canonical_hash(payload)
    except (TypeError, ValueError) as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前解析产物无法核验") from exc


def _pdf_mismatch() -> None:
    raise BusinessError(ErrorCode.VERSION_CONFLICT, "逐题 PDF 与片段 PNG 不一致")


def _assert_pdf_container(document) -> None:
    if (
        not document.is_pdf
        or document.is_encrypted
        or document.is_form_pdf
        or document.embfile_count()
    ):
        _pdf_mismatch()
    catalog_keys = set(document.xref_get_keys(document.pdf_catalog()))
    if not {"Type", "Pages"} <= catalog_keys <= {"Type", "Pages", "Info"}:
        _pdf_mismatch()
    for xref in range(1, document.xref_length()):
        if _FORBIDDEN_PDF.search(document.xref_object(xref)):
            _pdf_mismatch()


def _assert_page_matches_png(document, page, png: bytes) -> None:
    images = page.get_images(full=True)
    if len(images) != 1:
        _pdf_mismatch()
    xref, width, height, name = _require_image_meta(images[0])
    _assert_page_packaging(document, page, xref, width, height, name)
    ensure_image_pixel_budget(png)
    extracted = document.extract_image(xref)["image"]
    if _rgb_samples(extracted) != _rgb_samples(png):
        _pdf_mismatch()


def _require_image_meta(image) -> tuple[int, int, int, str]:
    if len(image) < 8:
        _pdf_mismatch()
    xref, smask, width, height = image[0], image[1], image[2], image[3]
    name = image[7]
    if (
        type(xref) is not int
        or type(width) is not int
        or type(height) is not int
        or smask not in {0, None}
        or not isinstance(name, str)
        or not name
        or width < 1
        or height < 1
    ):
        _pdf_mismatch()
    _reject_pixel_count(width, height)
    return xref, width, height, name


def _assert_page_packaging(document, page, xref: int, width: int, height: int, name: str) -> None:
    if set(document.xref_get_keys(page.xref)) != _PAGE_KEYS:
        _pdf_mismatch()
    rotate_kind, rotate_value = document.xref_get_key(page.xref, "Rotate")
    if rotate_kind != "int" or rotate_value != "0" or page.rotation:
        _pdf_mismatch()
    if (
        page.first_annot
        or page.first_widget
        or page.get_links()
        or page.get_oc_items()
        or page.get_fonts()
        or page.get_drawings()
        or page.get_text("text").strip()
    ):
        _pdf_mismatch()
    _assert_image_object(document, xref, width, height)
    if _image_resource_name(document, page, xref) != name:
        _pdf_mismatch()
    contents = page.get_contents()
    if len(contents) != 1:
        _pdf_mismatch()
    match = _IMAGE_CONTENT.fullmatch(document.xref_stream(contents[0]))
    if match is None or match.group(1).decode("ascii") != name:
        _pdf_mismatch()
    blocks = page.get_text("rawdict")["blocks"]
    shown = page.get_bboxlog()
    if len(blocks) != 1 or blocks[0].get("type") != 1 or len(shown) != 1 or shown[0][0] != "fill-image":
        _pdf_mismatch()
    rect = pymupdf.Rect(shown[0][1])
    bounds = page.rect
    if any(abs(getattr(rect, item) - getattr(bounds, item)) > 0.05 for item in ("x0", "y0", "x1", "y1")):
        _pdf_mismatch()


def _assert_image_object(document, xref: int, width: int, height: int) -> None:
    if set(document.xref_get_keys(xref)) - _IMAGE_KEYS:
        _pdf_mismatch()
    if document.xref_get_key(xref, "Subtype") != ("name", "/Image"):
        _pdf_mismatch()
    if _xref_int(document, xref, "Width") != width or _xref_int(document, xref, "Height") != height:
        _pdf_mismatch()
    filter_kind, filter_value = document.xref_get_key(xref, "Filter")
    if filter_kind not in {"null", "name"} or (filter_kind == "name" and filter_value not in _IMAGE_FILTERS):
        _pdf_mismatch()


def _image_resource_name(document, page, xref: int) -> str:
    kind, value = document.xref_get_key(page.xref, "Resources")
    if kind != "xref":
        _pdf_mismatch()
    resource_xref = int(value.split()[0])
    if set(document.xref_get_keys(resource_xref)) != {"XObject"}:
        _pdf_mismatch()
    raw_kind, raw = document.xref_get_key(resource_xref, "XObject")
    match = _XOBJECT_DICT.fullmatch(raw.strip()) if raw_kind == "dict" else None
    if match is None or int(match.group(2)) != xref:
        _pdf_mismatch()
    return match.group(1)


def _xref_int(document, xref: int, key: str) -> int | None:
    kind, value = document.xref_get_key(xref, key)
    if kind != "int":
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _require_declared_budget(content: bytes) -> tuple[int, int]:
    size = _declared_image_size(content)
    if size is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料图片无法核验")
    width, height = size
    if width < 1 or height < 1:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料图片无法核验")
    _reject_pixel_count(width, height)
    return width, height


def _reject_pixel_count(width: int, height: int) -> None:
    if width > MAX_PIXELS or height > MAX_PIXELS or width * height > MAX_PIXELS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪图片像素超出上限")


def _declared_image_size(content: bytes) -> tuple[int, int] | None:
    if not isinstance(content, (bytes, bytearray)):
        return None
    return _png_size(content) or _jpeg_size(content) or _gif_size(content) or _webp_size(content)


def _png_size(content: bytes) -> tuple[int, int] | None:
    if len(content) < 24 or not content.startswith(_PNG_MAGIC) or content[12:16] != b"IHDR":
        return None
    if int.from_bytes(content[8:12], "big") != 13:
        return None
    return int.from_bytes(content[16:20], "big"), int.from_bytes(content[20:24], "big")


def _jpeg_size(content: bytes) -> tuple[int, int] | None:
    if len(content) < 4 or content[:2] != b"\xff\xd8":
        return None
    index = 2
    while index + 1 < len(content):
        if content[index] != 0xFF:
            return None
        while index < len(content) and content[index] == 0xFF:
            index += 1
        if index >= len(content):
            return None
        marker = content[index]
        index += 1
        if marker in {0xD8, 0xD9} or marker == 0x01 or 0xD0 <= marker <= 0xD7:
            if marker == 0xD9:
                return None
            continue
        if index + 1 >= len(content):
            return None
        segment_length = int.from_bytes(content[index:index + 2], "big")
        if segment_length < 2 or index + segment_length > len(content):
            return None
        if marker in _JPEG_SOF:
            if segment_length < 7:
                return None
            height = int.from_bytes(content[index + 3:index + 5], "big")
            width = int.from_bytes(content[index + 5:index + 7], "big")
            return width, height
        if marker == 0xDA:
            return None
        index += segment_length
    return None


def _gif_size(content: bytes) -> tuple[int, int] | None:
    if len(content) < 10 or not content.startswith((b"GIF87a", b"GIF89a")):
        return None
    return int.from_bytes(content[6:8], "little"), int.from_bytes(content[8:10], "little")


def _webp_size(content: bytes) -> tuple[int, int] | None:
    if len(content) < 30 or content[:4] != b"RIFF" or content[8:12] != b"WEBP":
        return None
    offset = 12
    while offset + 8 <= len(content):
        tag = content[offset:offset + 4]
        size = int.from_bytes(content[offset + 4:offset + 8], "little")
        payload = offset + 8
        if payload + size > len(content):
            return None
        if tag == b"VP8X" and size >= 10:
            width = 1 + int.from_bytes(content[payload + 4:payload + 7], "little")
            height = 1 + int.from_bytes(content[payload + 7:payload + 10], "little")
            return width, height
        if tag == b"VP8 " and size >= 10:
            chunk = content[payload:payload + size]
            start = chunk.find(b"\x9d\x01\x2a")
            if start < 0 or start + 7 > len(chunk):
                return None
            return (
                int.from_bytes(chunk[start + 3:start + 5], "little") & 0x3FFF,
                int.from_bytes(chunk[start + 5:start + 7], "little") & 0x3FFF,
            )
        if tag == b"VP8L" and size >= 5 and content[payload] == 0x2F:
            bits = int.from_bytes(content[payload + 1:payload + 5], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        offset = payload + size + (size & 1)
    return None
