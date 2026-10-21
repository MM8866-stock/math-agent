"""第一次审核的受控资源读取。

只按任务、类型和摘要取字节。调用方负责修订号和材料摘要是否仍是当前版本。
"""

from __future__ import annotations

import uuid

from app.services.imports.question_source_bundle_io import (
    JSON_MIME,
    MAX_ASSET_BYTES,
    PDF_MIME,
    PNG_MIME,
    read_verified_artifact,
    source_byte_limit,
)
from app.utils.errors import BusinessError, ErrorCode

_PDF_MAGIC = b"%PDF-"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def read_job_bytes(
    db,
    job,
    artifact_id,
    *,
    expected_types: set[str],
    expected_sha: str | None = None,
    mime_types: set[str] | None = None,
    magic: tuple[bytes, ...] = (),
    max_bytes: int = MAX_ASSET_BYTES,
    context=None,
) -> tuple[object, bytes]:
    """产物必须属于本任务。跨任务、坏摘要和错误类型都当作不存在或冲突。"""

    artifact, _file_rec, content = read_verified_artifact(
        db,
        job,
        artifact_id,
        context=context,
        expected_types=expected_types,
        expected_file_types=expected_types,
        max_bytes=max_bytes,
        expected_sha=expected_sha,
        mime_types=mime_types,
        magic=magic,
    )
    if artifact.import_job_id != job.id:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "材料产物不存在")
    return artifact, content


def read_json_artifact(db, job, artifact_id, *, expected_types: set[str]) -> dict:
    """按类型读取任务产物并解析为 JSON 字典，校验失败抛冲突错误。"""
    import json

    _artifact, content = read_job_bytes(
        db,
        job,
        artifact_id,
        expected_types=expected_types,
        mime_types={JSON_MIME},
        max_bytes=source_byte_limit(),
    )
    try:
        payload = json.loads(content)
    except json.JSONDecodeError as exc:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料产物校验失败") from exc
    if not isinstance(payload, dict):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料产物校验失败")
    return payload


def preview_bytes(db, job, artifact_id, *, revision: int | None, current_revision: int | None = None, context=None) -> bytes:
    """读取题目裁剪预览 PNG，并校验产物修订号。"""
    artifact, content = read_job_bytes(
        db,
        job,
        artifact_id,
        context=context,
        expected_types={"question_crop_preview"},
        mime_types={PNG_MIME},
        magic=(_PNG_MAGIC,),
    )
    _require_revision(artifact, revision, current_revision)
    return content


def crop_pdf_bytes(
    db,
    job,
    artifact_id,
    *,
    revision: int | None,
    expected_sha: str | None,
    current_revision: int | None = None,
    context=None,
) -> bytes:
    """读取题目裁剪 PDF，校验摘要与修订号后返回字节。"""
    artifact, content = read_job_bytes(
        db,
        job,
        artifact_id,
        context=context,
        expected_types={"question_crop_pdf"},
        expected_sha=expected_sha,
        mime_types={PDF_MIME},
        magic=(_PDF_MAGIC,),
    )
    _require_revision(artifact, revision, current_revision)
    return content


def _require_revision(artifact, revision: int | None, current_revision: int | None = None) -> None:
    if revision is None:
        return
    recorded = (artifact.artifact_metadata or {}).get("revision")
    if revision == recorded or revision == current_revision:
        return
    raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪预览已过期")


def bundle_part(bundle: dict, part_id: str) -> dict:
    """按片段 ID 在材料包中查找唯一条目，不存在时抛 404。"""
    if not isinstance(part_id, str) or "/" in part_id or "\\" in part_id or part_id in {"", ".", ".."}:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "题目片段不存在")
    matches = [part for part in bundle.get("parts") or [] if part.get("part_id") == part_id]
    if len(matches) != 1:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "题目片段不存在")
    return matches[0]


def bundle_figure(bundle: dict, figure_id: str) -> dict:
    """按配图 ID 在材料包中查找唯一条目，不存在时抛 404。"""
    if not isinstance(figure_id, str) or "/" in figure_id or "\\" in figure_id or figure_id in {"", ".", ".."}:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "配图不存在")
    matches = [item for item in bundle.get("figure_assets") or [] if item.get("figure_id") == figure_id]
    if len(matches) != 1:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "配图不存在")
    return matches[0]


def figure_is_unique(bundles: list[dict], figure_id: str) -> None:
    """确认配图 ID 在相关材料包中只出现一次，否则抛 404。"""
    found = 0
    for bundle in bundles:
        found += sum(1 for item in bundle.get("figure_assets") or [] if item.get("figure_id") == figure_id)
    if found != 1:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "配图不存在")


def resource_url(job_id: uuid.UUID, question_key: str, kind: str, ident: str, bundle_hash: str, revision: int) -> str:
    """按材料类型拼接带摘要与修订参数的下载地址。"""
    if kind == "pdf":
        path = f"/api/v1/imports/{job_id}/bundles/{question_key}/pdf"
    elif kind == "image":
        path = f"/api/v1/imports/{job_id}/bundles/{question_key}/images/{ident}"
    else:
        path = f"/api/v1/imports/{job_id}/bundles/{question_key}/figures/{ident}"
    return f"{path}?bundle_hash={bundle_hash}&revision={revision}"
