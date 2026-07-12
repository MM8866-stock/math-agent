"""统一生成或复用导入任务的标准 PDF。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import os
from pathlib import Path, PurePosixPath
import stat
from urllib.parse import urlsplit
import uuid

import fitz
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    AuditEvent,
    File,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    Paper,
    ProcessingArtifact,
)
from app.services.imports.artifacts import find_artifact, get_or_create_artifact
from app.services.imports.files import (
    PDF_MIME_TYPE,
    _close_file,
    _open_staging_file,
    _open_uploads_directory,
    _promote_staging_file,
    _sync_and_close,
    _unlink_upload_names,
    _validate_pdf_document,
    _write_chunk,
)
from app.services.zjw.collector import (
    DEFAULT_MAX_RESPONSE_BYTES,
    FetchedHtml,
    SafeHtmlFetcher,
    parse_detail_page,
)
from app.services.zjw.paper_renderer import (
    PaperRenderRunner,
    ZjwPaperRenderError,
    ZjwPlaywrightPaperRunner,
    render_html_to_pdf,
)
from app.utils.security import sanitize_filename


DEFAULT_ARTIFACT_VERSION = "1"
SOURCE_HTML_MIME_TYPE = "text/html; charset=utf-8"
PREPARE_PDF_PROGRESS = Decimal("0.1000")


class ImportStageError(RuntimeError):
    """可安全持久化和向 worker 上抛的阶段错误。"""

    def __init__(self, code: str, message: str, *, retryable: bool = True) -> None:
        self.code = code
        self.safe_message = message
        self.retryable = retryable
        super().__init__(message)


@dataclass(frozen=True)
class _StagedAsset:
    storage_key: str
    staging_name: str
    final_name: str
    absolute_staging_path: Path


@dataclass(frozen=True)
class _FileInspection:
    size_bytes: int
    sha256: str
    page_count: int | None = None


def prepare_standard_pdf(
    db: Session,
    job_id: uuid.UUID,
    *,
    version: str = DEFAULT_ARTIFACT_VERSION,
    fetcher=None,
    renderer: PaperRenderRunner | None = None,
) -> ProcessingArtifact:
    """同步 Celery 阶段：复用本地 PDF 或渲染组卷网页面。"""

    job = db.get(ImportJob, job_id, with_for_update=True)
    if job is None:
        raise ImportStageError("IMPORT_JOB_NOT_FOUND", "导入任务不存在", retryable=False)
    paper = db.get(Paper, job.paper_id, with_for_update=True)
    if paper is None:
        raise ImportStageError("PAPER_NOT_FOUND", "试卷不存在", retryable=False)

    existing = find_artifact(db, job.id, "standard_pdf", version)
    if existing is not None and _stage_succeeded(job):
        _validate_standard_artifact(db, paper, existing)
        db.rollback()
        return existing

    _mark_started(db, job)
    created_assets: list[_StagedAsset] = []
    try:
        if paper.source_provider == "local_upload":
            artifact = _prepare_local_pdf(db, job, paper, version, existing)
        elif paper.source_provider == "zjw":
            artifact = _prepare_zjw_pdf(
                db,
                job,
                paper,
                version,
                created_assets=created_assets,
                fetcher=fetcher or SafeHtmlFetcher(),
                renderer=renderer or ZjwPlaywrightPaperRunner(),
            )
        else:
            raise ImportStageError(
                "UNSUPPORTED_SOURCE_PROVIDER",
                "当前来源不能生成标准 PDF",
                retryable=False,
            )
    except ImportStageError as exc:
        try:
            _mark_failed(db, job, exc)
            db.commit()
        except Exception as commit_exc:
            _rollback_and_cleanup_created_assets(db, created_assets)
            commit_error = ImportStageError(
                "PREPARE_PDF_COMMIT_FAILED",
                "标准 PDF 阶段提交失败",
            )
            _persist_failure_after_rollback(db, job_id, commit_error)
            raise commit_error from commit_exc
        raise
    except Exception as exc:
        stage_error = ImportStageError("PREPARE_PDF_FAILED", "标准 PDF 准备失败")
        _rollback_and_cleanup_created_assets(db, created_assets)
        _persist_failure_after_rollback(db, job_id, stage_error)
        raise stage_error from exc

    try:
        _mark_succeeded(db, job, artifact)
    except Exception as exc:
        stage_error = ImportStageError("PREPARE_PDF_FAILED", "标准 PDF 准备失败")
        _rollback_and_cleanup_created_assets(db, created_assets)
        _persist_failure_after_rollback(db, job_id, stage_error)
        raise stage_error from exc
    try:
        db.commit()
    except Exception as exc:
        stage_error = ImportStageError(
            "PREPARE_PDF_COMMIT_FAILED",
            "标准 PDF 阶段提交失败",
        )
        _rollback_and_cleanup_created_assets(db, created_assets)
        _persist_failure_after_rollback(db, job_id, stage_error)
        raise stage_error from exc
    return artifact


def _prepare_local_pdf(
    db: Session,
    job: ImportJob,
    paper: Paper,
    version: str,
    existing: ProcessingArtifact | None,
) -> ProcessingArtifact:
    if paper.standard_file_id is None:
        raise ImportStageError(
            "LOCAL_STANDARD_FILE_MISSING",
            "本地上传缺少标准 PDF",
            retryable=False,
        )
    file_rec = db.get(File, paper.standard_file_id)
    if file_rec is None:
        raise ImportStageError(
            "LOCAL_STANDARD_FILE_MISSING",
            "本地上传缺少标准 PDF",
            retryable=False,
        )
    inspection = _inspect_pdf_file(file_rec)
    if paper.content_hash != inspection.sha256:
        raise ImportStageError(
            "LOCAL_CONTENT_HASH_MISMATCH",
            "本地标准 PDF 校验失败",
            retryable=False,
        )
    artifact = existing or get_or_create_artifact(
        db,
        job.id,
        "standard_pdf",
        version,
        file_id=file_rec.id,
        checksum=inspection.sha256,
        artifact_metadata={
            "mime_type": PDF_MIME_TYPE,
            "size_bytes": inspection.size_bytes,
            "page_count": inspection.page_count,
        },
    )
    if artifact.file_id != file_rec.id or artifact.checksum != inspection.sha256:
        raise ImportStageError(
            "STANDARD_ARTIFACT_MISMATCH",
            "标准 PDF 产物关联不一致",
            retryable=False,
        )
    return artifact


def _prepare_zjw_pdf(
    db: Session,
    job: ImportJob,
    paper: Paper,
    version: str,
    *,
    created_assets: list[_StagedAsset],
    fetcher,
    renderer: PaperRenderRunner,
) -> ProcessingArtifact:
    source_url = paper.canonical_url or paper.source_url
    if not source_url:
        raise ImportStageError(
            "ZJW_SOURCE_URL_MISSING",
            "组卷网试卷缺少来源地址",
            retryable=False,
        )
    if paper.standard_file_id is not None:
        raise ImportStageError(
            "ZJW_STANDARD_FILE_CONFLICT",
            "组卷网试卷已关联其他标准文件",
            retryable=False,
        )

    source_artifact = find_artifact(db, job.id, "source_html", version)
    if source_artifact is None:
        fetched = _run_fetch(fetcher, source_url)
        html_bytes = fetched.html.encode("utf-8")
        if not html_bytes or len(html_bytes) > DEFAULT_MAX_RESPONSE_BYTES:
            raise ImportStageError("ZJW_HTML_INVALID", "组卷网页面内容无效")
        source_artifact = _persist_bytes_artifact(
            db,
            job,
            created_assets=created_assets,
            version=version,
            artifact_type="source_html",
            suffix=".html",
            content=html_bytes,
            original_filename=f"{paper.source_external_id or paper.id}.html",
            mime_type=SOURCE_HTML_MIME_TYPE,
            file_type="source_html",
            artifact_metadata={
                "mime_type": SOURCE_HTML_MIME_TYPE,
                "size_bytes": len(html_bytes),
            },
        )
    source_file = db.get(File, source_artifact.file_id)
    if source_file is None:
        raise ImportStageError("SOURCE_HTML_MISSING", "来源页面产物不存在")
    html = _read_html_file(source_file)
    _apply_source_metadata(paper, html, source_url)

    pdf_asset = _reserve_asset(".pdf")
    try:
        source_path = _absolute_file_path(source_file)
        rendered = render_html_to_pdf(
            html_path=source_path,
            pdf_path=pdf_asset.absolute_staging_path,
            runner=renderer,
        )
        inspection = _inspect_staged_pdf(pdf_asset)
        if (
            rendered.sha256 != inspection.sha256
            or rendered.size_bytes != inspection.size_bytes
            or rendered.page_count != inspection.page_count
        ):
            raise ImportStageError("ZJW_RENDER_VALIDATION_FAILED", "渲染 PDF 校验失败")
    except ZjwPaperRenderError as exc:
        _cleanup_asset(pdf_asset)
        raise ImportStageError("ZJW_RENDER_FAILED", "组卷网页面渲染失败") from exc
    except Exception:
        _cleanup_asset(pdf_asset)
        raise
    original_filename = paper.original_filename or _zjw_filename(paper)
    artifact = _persist_staged_artifact(
        db,
        job,
        created_assets=created_assets,
        version=version,
        artifact_type="standard_pdf",
        asset=pdf_asset,
        original_filename=original_filename,
        mime_type=PDF_MIME_TYPE,
        file_type="standard_pdf",
        inspection=inspection,
        artifact_metadata={
            "mime_type": PDF_MIME_TYPE,
            "size_bytes": inspection.size_bytes,
            "page_count": inspection.page_count,
        },
    )

    if paper.standard_file_id is None:
        paper.standard_file_id = artifact.file_id
        paper.content_hash = artifact.checksum
    elif paper.standard_file_id != artifact.file_id or paper.content_hash != artifact.checksum:
        raise ImportStageError(
            "ZJW_STANDARD_FILE_CONFLICT",
            "组卷网试卷已关联其他标准文件",
            retryable=False,
        )
    if paper.original_filename is None:
        paper.original_filename = _zjw_filename(paper)
    return artifact


def _run_fetch(fetcher, source_url: str) -> FetchedHtml:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise ImportStageError(
            "ASYNC_CONTEXT_UNSUPPORTED",
            "同步 PDF 阶段不能在运行中的事件循环内调用",
            retryable=False,
        )
    try:
        fetched = asyncio.run(fetcher(source_url))
    except ImportStageError:
        raise
    except Exception as exc:
        raise ImportStageError("ZJW_FETCH_FAILED", "组卷网页面抓取失败") from exc
    if not isinstance(fetched, FetchedHtml):
        raise ImportStageError("ZJW_FETCH_FAILED", "组卷网页面抓取失败")
    return fetched


def _apply_source_metadata(paper: Paper, html: str, source_url: str) -> None:
    try:
        parsed = parse_detail_page(html, source_url)
    except Exception as exc:
        raise ImportStageError("ZJW_HTML_INVALID", "组卷网页面结构无效") from exc
    if paper.canonical_url and parsed.canonical_url != paper.canonical_url:
        raise ImportStageError(
            "ZJW_SOURCE_IDENTITY_CONFLICT",
            "组卷网页面来源身份不一致",
            retryable=False,
        )
    if (
        paper.source_external_id
        and parsed.source_external_id
        and parsed.source_external_id != paper.source_external_id
    ):
        raise ImportStageError(
            "ZJW_SOURCE_IDENTITY_CONFLICT",
            "组卷网页面来源身份不一致",
            retryable=False,
        )
    if not parsed.source_title:
        return
    previous_source_title = paper.source_title
    if (
        not paper.paper_title.strip()
        or paper.paper_title == _system_fallback_title(paper)
        or previous_source_title is not None
        and paper.paper_title == previous_source_title
    ):
        paper.paper_title = parsed.source_title
    paper.source_title = parsed.source_title


def _persist_bytes_artifact(
    db: Session,
    job: ImportJob,
    *,
    created_assets: list[_StagedAsset],
    version: str,
    artifact_type: str,
    suffix: str,
    content: bytes,
    original_filename: str,
    mime_type: str,
    file_type: str,
    artifact_metadata: dict,
) -> ProcessingArtifact:
    asset = _stage_bytes(content, suffix)
    inspection = _FileInspection(
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )
    return _persist_staged_artifact(
        db,
        job,
        created_assets=created_assets,
        version=version,
        artifact_type=artifact_type,
        asset=asset,
        original_filename=original_filename,
        mime_type=mime_type,
        file_type=file_type,
        inspection=inspection,
        artifact_metadata=artifact_metadata,
    )


def _persist_staged_artifact(
    db: Session,
    job: ImportJob,
    *,
    created_assets: list[_StagedAsset],
    version: str,
    artifact_type: str,
    asset: _StagedAsset,
    original_filename: str,
    mime_type: str,
    file_type: str,
    inspection: _FileInspection,
    artifact_metadata: dict,
) -> ProcessingArtifact:
    try:
        _promote_staging_file(asset.staging_name, asset.final_name)
    except Exception:
        _cleanup_asset(asset)
        raise
    created_assets.append(asset)
    file_rec = File(
        storage_key=asset.storage_key,
        original_filename=sanitize_filename(original_filename),
        mime_type=mime_type,
        size_bytes=inspection.size_bytes,
        sha256=inspection.sha256,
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
        checksum=inspection.sha256,
        artifact_metadata=artifact_metadata,
    )
    if artifact.file_id != file_rec.id:
        db.delete(file_rec)
        db.flush()
        _unlink_upload_names((asset.final_name,))
        created_assets.remove(asset)
    return artifact


def _stage_bytes(content: bytes, suffix: str) -> _StagedAsset:
    asset = _new_asset(suffix)
    file_fd = _open_staging_file(asset.staging_name)
    try:
        _write_chunk(file_fd, content)
        _sync_and_close(file_fd)
        file_fd = -1
        return asset
    except Exception:
        if file_fd >= 0:
            _close_file(file_fd)
        _cleanup_asset(asset)
        raise


def _reserve_asset(suffix: str) -> _StagedAsset:
    asset = _new_asset(suffix)
    try:
        file_fd = _open_staging_file(asset.staging_name)
        _sync_and_close(file_fd)
        return asset
    except Exception:
        _cleanup_asset(asset)
        raise


def _new_asset(suffix: str) -> _StagedAsset:
    asset_id = str(uuid.uuid4())
    staging_name = f".{asset_id}{suffix}.staging"
    final_name = f"{asset_id}{suffix}"
    return _StagedAsset(
        storage_key=f"uploads/{final_name}",
        staging_name=staging_name,
        final_name=final_name,
        absolute_staging_path=settings.STORAGE_ROOT / "uploads" / staging_name,
    )


def _inspect_staged_pdf(asset: _StagedAsset) -> _FileInspection:
    uploads_fd = _open_uploads_directory(create=False)
    try:
        file_fd = os.open(
            asset.staging_name,
            os.O_RDONLY | os.O_NOFOLLOW,
            dir_fd=uploads_fd,
        )
    finally:
        os.close(uploads_fd)
    try:
        return _inspect_pdf_fd(file_fd)
    finally:
        os.close(file_fd)


def _inspect_pdf_file(file_rec: File) -> _FileInspection:
    if file_rec.file_type != "standard_pdf":
        raise ImportStageError("INVALID_FILE_PURPOSE", "标准 PDF 文件用途无效")
    if file_rec.mime_type != PDF_MIME_TYPE:
        raise ImportStageError("INVALID_FILE_MIME", "标准 PDF MIME 无效")
    file_fd = _open_file_record(file_rec)
    try:
        inspection = _inspect_pdf_fd(file_fd)
    finally:
        os.close(file_fd)
    if inspection.size_bytes != file_rec.size_bytes or inspection.sha256 != file_rec.sha256:
        raise ImportStageError("INVALID_FILE_CHECKSUM", "标准 PDF 校验失败")
    return inspection


def _inspect_pdf_fd(file_fd: int) -> _FileInspection:
    try:
        file_stat = os.fstat(file_fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise ValueError("not regular")
        _validate_pdf_document(file_fd)
        digest = hashlib.sha256()
        os.lseek(file_fd, 0, os.SEEK_SET)
        while chunk := os.read(file_fd, 1024 * 1024):
            digest.update(chunk)
        with fitz.open(f"/proc/self/fd/{file_fd}") as document:
            page_count = int(document.page_count)
        return _FileInspection(
            size_bytes=file_stat.st_size,
            sha256=digest.hexdigest(),
            page_count=page_count,
        )
    except ImportStageError:
        raise
    except Exception as exc:
        raise ImportStageError("INVALID_PDF", "标准 PDF 结构无效") from exc


def _read_html_file(file_rec: File) -> str:
    if file_rec.file_type != "source_html" or file_rec.mime_type != SOURCE_HTML_MIME_TYPE:
        raise ImportStageError("INVALID_SOURCE_HTML", "来源页面文件用途无效")
    file_fd = _open_file_record(file_rec)
    try:
        file_stat = os.fstat(file_fd)
        if file_stat.st_size != file_rec.size_bytes or file_stat.st_size > DEFAULT_MAX_RESPONSE_BYTES:
            raise ImportStageError("INVALID_SOURCE_HTML", "来源页面校验失败")
        digest = hashlib.sha256()
        content = bytearray()
        while chunk := os.read(file_fd, 1024 * 1024):
            digest.update(chunk)
            content.extend(chunk)
        if digest.hexdigest() != file_rec.sha256:
            raise ImportStageError("INVALID_SOURCE_HTML", "来源页面校验失败")
        return bytes(content).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ImportStageError("INVALID_SOURCE_HTML", "来源页面编码无效") from exc
    finally:
        os.close(file_fd)


def _open_file_record(file_rec: File) -> int:
    storage_path = PurePosixPath(file_rec.storage_key)
    if len(storage_path.parts) != 2 or storage_path.parts[0] != "uploads":
        raise ImportStageError("UNSAFE_STORAGE_KEY", "文件存储标识无效", retryable=False)
    name = storage_path.parts[1]
    if name in {"", ".", ".."}:
        raise ImportStageError("UNSAFE_STORAGE_KEY", "文件存储标识无效", retryable=False)
    try:
        uploads_fd = _open_uploads_directory(create=False)
        try:
            return os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=uploads_fd)
        finally:
            os.close(uploads_fd)
    except Exception as exc:
        raise ImportStageError("FILE_NOT_READABLE", "不可变文件无法读取") from exc


def _absolute_file_path(file_rec: File) -> Path:
    storage_path = PurePosixPath(file_rec.storage_key)
    return settings.STORAGE_ROOT.joinpath(*storage_path.parts)


def _validate_standard_artifact(
    db: Session,
    paper: Paper,
    artifact: ProcessingArtifact,
) -> None:
    file_rec = db.get(File, artifact.file_id)
    if file_rec is None:
        raise ImportStageError("STANDARD_FILE_MISSING", "标准 PDF 产物不存在")
    inspection = _inspect_pdf_file(file_rec)
    if artifact.checksum != inspection.sha256:
        raise ImportStageError("STANDARD_ARTIFACT_MISMATCH", "标准 PDF 产物校验失败")
    if paper.standard_file_id != file_rec.id or paper.content_hash != inspection.sha256:
        raise ImportStageError("STANDARD_ARTIFACT_MISMATCH", "试卷标准 PDF 关联不一致")


def _mark_started(db: Session, job: ImportJob) -> None:
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    states["preparing_pdf"] = {
        "status": "running",
        "progress": 0.0,
        "started_at": now.isoformat(),
        "finished_at": None,
        "error": None,
    }
    job.stage_states = states
    job.status = ImportJobStatus.running
    job.current_stage = ImportJobStage.preparing_pdf
    job.started_at = job.started_at or now
    job.finished_at = None
    job.error_code = None
    job.error_detail = None
    _append_audit(db, job, "import.prepare_pdf_started")
    db.flush()


def _mark_succeeded(
    db: Session,
    job: ImportJob,
    artifact: ProcessingArtifact,
) -> None:
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    state = dict(states.get("preparing_pdf") or {})
    state.update(
        {
            "status": "succeeded",
            "progress": 1.0,
            "finished_at": now.isoformat(),
            "error": None,
        }
    )
    states["preparing_pdf"] = state
    outputs = dict(job.stage_outputs or {})
    outputs["preparing_pdf"] = {
        "artifact_id": str(artifact.id),
        "file_id": str(artifact.file_id),
        "artifact_version": artifact.artifact_version,
        "checksum": artifact.checksum,
    }
    job.stage_states = states
    job.stage_outputs = outputs
    job.status = ImportJobStatus.running
    job.current_stage = ImportJobStage.mineru
    job.progress = max(job.progress, PREPARE_PDF_PROGRESS)
    job.error_code = None
    job.error_detail = None
    _append_audit(
        db,
        job,
        "import.prepare_pdf_succeeded",
        evidence={
            "artifact_id": str(artifact.id),
            "file_id": str(artifact.file_id),
            "artifact_version": artifact.artifact_version,
        },
    )
    db.flush()


def _mark_failed(db: Session, job: ImportJob, error: ImportStageError) -> None:
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    state = dict(states.get("preparing_pdf") or {})
    state.update(
        {
            "status": "failed",
            "progress": 0.0,
            "finished_at": now.isoformat(),
            "error": {
                "code": error.code,
                "message": error.safe_message,
                "retryable": error.retryable,
            },
        }
    )
    states["preparing_pdf"] = state
    job.stage_states = states
    job.status = ImportJobStatus.failed
    job.current_stage = ImportJobStage.preparing_pdf
    job.finished_at = now
    job.error_code = error.code
    job.error_detail = {
        "message": error.safe_message,
        "retryable": error.retryable,
    }
    _append_audit(
        db,
        job,
        "import.prepare_pdf_failed",
        reason=error.code,
        evidence={"retryable": error.retryable},
    )
    db.flush()


def _append_audit(
    db: Session,
    job: ImportJob,
    action: str,
    *,
    reason: str | None = None,
    evidence: dict | None = None,
) -> None:
    db.add(
        AuditEvent(
            entity_type="import_job",
            entity_id=job.id,
            action=action,
            actor_role="system",
            reason=reason,
            evidence=evidence,
            import_job_id=job.id,
            paper_id=job.paper_id,
        )
    )


def _stage_succeeded(job: ImportJob) -> bool:
    return (job.stage_states or {}).get("preparing_pdf", {}).get("status") == "succeeded"


def _system_fallback_title(paper: Paper) -> str:
    if paper.source_external_id:
        return f"组卷网试卷 {paper.source_external_id}"
    source_url = paper.canonical_url or paper.source_url or ""
    stem = urlsplit(source_url).path.rsplit("/", 1)[-1]
    return f"组卷网试卷 {stem[:128]}"


def _zjw_filename(paper: Paper) -> str:
    raw = str(paper.source_external_id or paper.id)
    safe_stem = "".join(character for character in raw if character.isalnum() or character in "-_")
    return sanitize_filename(f"{safe_stem or paper.id}.pdf")


def _cleanup_asset(asset: _StagedAsset) -> None:
    _unlink_upload_names((asset.staging_name, asset.final_name))


def _rollback_and_cleanup_created_assets(
    db: Session,
    created_assets: list[_StagedAsset],
) -> None:
    db.rollback()
    unique_assets = {asset.storage_key: asset for asset in created_assets}
    try:
        for asset in unique_assets.values():
            if not _asset_has_database_reference(db, asset):
                _cleanup_asset(asset)
    finally:
        db.rollback()


def _asset_has_database_reference(db: Session, asset: _StagedAsset) -> bool:
    file_id = db.scalar(select(File.id).where(File.storage_key == asset.storage_key))
    artifact_id = db.scalar(
        select(ProcessingArtifact.id)
        .join(File, ProcessingArtifact.file_id == File.id)
        .where(File.storage_key == asset.storage_key)
    )
    return file_id is not None or artifact_id is not None


def _persist_failure_after_rollback(
    db: Session,
    job_id: uuid.UUID,
    error: ImportStageError,
) -> None:
    job = db.get(ImportJob, job_id, with_for_update=True)
    if job is None:
        db.rollback()
        return
    try:
        _mark_failed(db, job, error)
        db.commit()
    except Exception:
        db.rollback()
