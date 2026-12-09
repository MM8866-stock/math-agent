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
from copy import deepcopy
from pathlib import PurePosixPath
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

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


@dataclass
class ArtifactReadMemo:
    """局部批读 memo；阶段 1 可独立使用，不依赖跨请求证明缓存。"""

    cache_enabled: bool = False
    metadata: dict = field(default_factory=dict)
    metadata_identity: dict = field(default_factory=dict)
    artifact_bytes: dict = field(default_factory=dict)
    artifact_provenance: dict = field(default_factory=dict)
    digests: dict = field(default_factory=dict)
    documents: dict = field(default_factory=dict)
    confirmed_documents: dict = field(default_factory=dict)
    materials: dict = field(default_factory=dict)
    digest_evidence: dict = field(default_factory=dict)
    identity_evidence: dict = field(default_factory=dict)

    def clear(self) -> None:
        for value in (self.metadata, self.metadata_identity, self.artifact_bytes, self.artifact_provenance,
                      self.digests, self.documents, self.confirmed_documents,
                      self.materials, self.digest_evidence, self.identity_evidence):
            value.clear()

    def discard_artifact_bytes(self, artifact_id) -> None:
        self.artifact_bytes.pop(artifact_id, None)
        self.artifact_provenance.pop(artifact_id, None)


@dataclass
class SourceMaterialReadContext(ArtifactReadMemo):
    """只读 GET 的请求局部证据，响应冻结后释放；可整体关闭跨请求缓存。"""

    cache_enabled: bool = True


def _file_identity(file_rec) -> tuple[str, int | None, str | None] | None:
    """缓存键里的稳定文件身份；同一 artifact 换文件记录时不能命中旧 memo。"""
    if file_rec is None:
        return None
    return (
        str(getattr(file_rec, "id", "")),
        getattr(file_rec, "size_bytes", None),
        getattr(file_rec, "sha256", None),
    )


def prefetch_artifacts(db, artifact_ids, *, context: ArtifactReadMemo | None) -> None:
    """限 ID 批量 JOIN，不扫描产物表；缺失也 memo，逐资源约束仍在读取时核对。"""
    if context is None:
        return
    ids = set()
    for raw in artifact_ids:
        try:
            parsed = uuid.UUID(str(raw))
        except (TypeError, ValueError, AttributeError):
            continue
        if parsed not in context.metadata:
            ids.add(parsed)
            continue
        artifact, file_rec = context.metadata[parsed]
        if (
            (artifact is not None and file_rec is not None and artifact.file_id != file_rec.id)
            or context.metadata_identity.get(parsed) != _file_identity(file_rec)
        ):
            # 文件记录身份已变化：丢弃旧 memo，按当前身份重新解析。
            context.metadata.pop(parsed, None)
            context.metadata_identity.pop(parsed, None)
            context.discard_artifact_bytes(parsed)
            ids.add(parsed)
    if not ids:
        return
    if isinstance(db, Session):
        ordered = sorted(ids, key=str)
        for start in range(0, len(ordered), 500):
            batch = ordered[start:start + 500]
            rows = db.execute(select(ProcessingArtifact, File).outerjoin(
                File, File.id == ProcessingArtifact.file_id,
            ).where(ProcessingArtifact.id.in_(batch))).all()
            for artifact_id in batch:
                context.metadata[artifact_id] = (None, None)
                context.metadata_identity[artifact_id] = None
            for artifact, file_rec in rows:
                context.metadata[artifact.id] = (artifact, file_rec)
                context.metadata_identity[artifact.id] = _file_identity(file_rec)
    else:
        # 非 ORM 的旧调用/局部 fake 不改变其读取协议。
        for artifact_id in ids:
            artifact = db.get(ProcessingArtifact, artifact_id)
            file_rec = db.get(File, artifact.file_id) if artifact is not None else None
            context.metadata[artifact_id] = (artifact, file_rec)
            context.metadata_identity[artifact_id] = _file_identity(file_rec)


def current_dependency_ids(job) -> list:
    outputs = job.stage_outputs or {}
    preparing = outputs.get("preparing_pdf") or {}
    mineru = outputs.get("mineru") or {}
    regions = outputs.get("regions") or {}
    return [preparing.get("artifact_id"), mineru.get("content_list"), regions.get("source_artifact_id")]


def artifact_evidence(artifact, file_rec) -> dict:
    """仅标量，用于证明键；不跨请求保存此字典。"""
    return {
        "artifact": {key: str(getattr(artifact, key, None)) for key in
                     ("id", "import_job_id", "stage", "artifact_type", "artifact_version", "file_id", "checksum")},
        "file": {key: str(getattr(file_rec, key, None)) for key in
                 ("id", "storage_key", "original_filename", "file_type", "mime_type", "size_bytes", "sha256")},
        "artifact_metadata": deepcopy(getattr(artifact, "artifact_metadata", None)),
    }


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
    context: ArtifactReadMemo | None = None,
) -> tuple[ProcessingArtifact, File, bytes]:
    """UUID 只用来定位。任务、类型、摘要和真实字节都必须同时成立。"""

    try:
        parsed_id = uuid.UUID(str(artifact_id))
    except (TypeError, ValueError, AttributeError) as exc:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "材料产物不存在") from exc
    if context is not None:
        prefetch_artifacts(db, [parsed_id], context=context)
        artifact, file_rec = context.metadata[parsed_id]
    else:
        artifact = db.get(ProcessingArtifact, parsed_id)
        file_rec = db.get(File, artifact.file_id) if artifact is not None else None
    if (
        artifact is None
        or file_rec is None
        or artifact.id != parsed_id
        or artifact.file_id != file_rec.id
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
    # ID 只定位局部 bytes；安全元数据或真实摘要变化必须重新走受控路径。
    # 类型、MIME、大小、expected_sha 和 magic 每次核对，宽松读取不能扩大后续信任。
    provenance = sha256_hex(canonical_json(artifact_evidence(artifact, file_rec))) if context is not None else None
    content = None
    if context is not None and context.artifact_provenance.get(parsed_id) == provenance:
        content = context.artifact_bytes.get(parsed_id)
    if content is None:
        try:
            file_fd = _open_file_record(file_rec)
            try:
                content = read_fd_bytes(file_fd, max_bytes=max_bytes)
            finally:
                os.close(file_fd)
        except (ImportStageError, FileDescriptorValidationError, OSError) as exc:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料产物无法读取") from exc
    if (
        not isinstance(content, bytes)
        or len(content) != file_rec.size_bytes
        or len(content) > max_bytes
        or sha256_hex(content) != file_rec.sha256
        or magic and not any(content.startswith(prefix) for prefix in magic)
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料产物校验失败")
    if context is not None:
        context.artifact_bytes[parsed_id] = content
        context.artifact_provenance[parsed_id] = provenance
    return artifact, file_rec, content


def current_source_sha256(db, job, *, context: SourceMaterialReadContext | None = None) -> str:
    """读取并核验任务当前的标准 PDF 产物，返回其 SHA-256；无法核验时抛错。"""
    outputs = (job.stage_outputs or {}).get("preparing_pdf")
    if not isinstance(outputs, dict) or "artifact_id" not in outputs:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前标准 PDF 无法核验")
    snapshot = {"pointer": outputs}
    if context is not None:
        prefetch_artifacts(db, [outputs["artifact_id"]], context=context)
        artifact_id = _uuid_text(outputs["artifact_id"])
        metadata = context.metadata.get(uuid.UUID(artifact_id)) if artifact_id is not None else None
        snapshot["metadata"] = artifact_evidence(*metadata) if metadata is not None else None
    memo_key = (str(job.id), "source", sha256_hex(canonical_json(snapshot)))
    if context is not None and memo_key in context.digests:
        digest, evidence = context.digests[memo_key]
        context.digest_evidence.setdefault(str(job.id), {})["source"] = evidence
        return digest
    _artifact, file_rec, _content = read_verified_artifact(
        db,
        job,
        outputs["artifact_id"],
        expected_types={"standard_pdf"},
        expected_file_types={"standard_pdf"},
        max_bytes=source_byte_limit(),
        mime_types={PDF_MIME},
        magic=(_PDF_MAGIC,),
        context=context,
    )
    recorded = outputs.get("checksum")
    if isinstance(recorded, str) and recorded != file_rec.sha256:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "当前标准 PDF 无法核验")
    if context is not None:
        evidence = {
            "sha256": sha256_hex(_content), "pointer": deepcopy(outputs),
            "metadata": artifact_evidence(_artifact, file_rec),
        }
        context.digests[memo_key] = (file_rec.sha256, evidence)
        context.digest_evidence.setdefault(str(job.id), {})["source"] = evidence
        context.discard_artifact_bytes(_artifact.id)
    return file_rec.sha256


def current_mineru_artifact_hash(db, job, *, context: SourceMaterialReadContext | None = None) -> str:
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
    snapshot = {"outputs": outputs, "regions": {
        key: regions.get(key) for key in ("source_artifact_id", "coordinate_space", "artifact_hash", "artifact_sha256")
    }}
    if context is not None:
        prefetch_artifacts(db, [content_id, source_id], context=context)
        snapshot["metadata"] = [
            artifact_evidence(*context.metadata[uuid.UUID(item)]) for item in (content_id, source_id)
        ]
    memo_key = (str(job.id), "mineru", sha256_hex(canonical_json(snapshot)))
    if context is not None and memo_key in context.digests:
        digest, evidence = context.digests[memo_key]
        context.digest_evidence.setdefault(str(job.id), {})["mineru"] = evidence
        return digest
    _content_artifact, _content_file, content_bytes = read_verified_artifact(
        db,
        job,
        content_id,
        expected_types={"mineru_content_list"},
        expected_file_types={"mineru_content_list"},
        max_bytes=source_byte_limit(),
        mime_types={JSON_MIME},
        context=context,
    )
    layout_artifact, layout_file, layout_bytes = read_verified_artifact(
        db,
        job,
        source_id,
        expected_types={"mineru_raw_json"},
        expected_file_types={"mineru_raw_json"},
        max_bytes=source_byte_limit(),
        mime_types={JSON_MIME},
        context=context,
    )
    _require_layout_name(layout_artifact, layout_file)
    from app.services.imports.source_material_verification_cache import cached_verification
    canonical = cached_verification({
        "kind": "layout-canonical", "raw_sha": sha256_hex(layout_bytes),
        "schema": {"layout_version": _LAYOUT_VERSION, "coordinate_space": _COORDINATE_SPACE,
                   "backends": sorted(_LAYOUT_BACKENDS), "filename": _LAYOUT_FILENAME},
        "metadata": artifact_evidence(layout_artifact, layout_file),
    }, lambda: _layout_canonical(layout_bytes), enabled=context is not None and context.cache_enabled)
    if regions.get("artifact_hash") != canonical:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "当前解析产物无法核验")
    recorded_sha = regions.get("artifact_sha256")
    if recorded_sha is not None and recorded_sha != sha256_hex(layout_bytes):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "当前解析产物无法核验")
    evidence = {
        "content_list_sha256": sha256_hex(content_bytes),
        "layout_canonical_sha256": canonical,
        "layout_sha256": sha256_hex(layout_bytes),
    }
    digest = sha256_hex(canonical_json(evidence))
    if context is not None:
        dependency_evidence = {
            **evidence, "pointer": deepcopy(outputs), "regions": deepcopy(snapshot["regions"]),
            "content": artifact_evidence(_content_artifact, _content_file),
            "layout": artifact_evidence(layout_artifact, layout_file),
        }
        context.digests[memo_key] = (digest, dependency_evidence)
        context.digest_evidence.setdefault(str(job.id), {})["mineru"] = dependency_evidence
        context.discard_artifact_bytes(_content_artifact.id)
        context.discard_artifact_bytes(layout_artifact.id)
    return digest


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
    try:
        pixmap = pymupdf.Pixmap(content)
        if pixmap.alpha:
            pixmap = pymupdf.Pixmap(pixmap, 0)
        if pixmap.colorspace != pymupdf.csRGB:
            pixmap = pymupdf.Pixmap(pymupdf.csRGB, pixmap)
    except (pymupdf.mupdf.FzErrorBase, RuntimeError, ValueError) as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料图片无法核验") from exc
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
