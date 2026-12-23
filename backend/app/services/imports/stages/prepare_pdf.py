"""统一生成或复用导入任务的标准 PDF。"""

from __future__ import annotations

from app.services.imports.worker_leases import attempt_owner

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import os
from pathlib import PurePosixPath
import random
import stat
import time
import uuid

import fitz
import httpx
from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AuditEvent,
    File,
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    Paper,
    ProcessingArtifact,
)
from app.services.imports.artifacts import find_artifact, get_or_create_artifact
from app.services.imports.artifact_versions import STANDARD_PDF_ARTIFACT_VERSION
from app.utils.errors import BusinessError
from app.services.imports.files import (
    PDF_MIME_TYPE,
    _open_uploads_directory,
    _promote_staging_file,
    _unlink_upload_names,
    _validate_pdf_document,
    _write_chunk,
)
from app.services.zjw import source_gate
from app.services.zjw.collector import (
    DEFAULT_MAX_RESPONSE_BYTES,
    FetchedHtml,
    ParsedDetailPage,
    SafeHtmlFetcher,
    parse_detail_page,
)
from app.services.zjw.asset_localizer import (
    ZjwAssetLocalizationCancelled,
    inline_html_assets,
)
from app.services.zjw.html_sanitizer import sanitize_html_fragment
from app.services.zjw.paper_marker_template import build_marked_paper_html
from app.services.zjw.paper_renderer import (
    PaperRenderRunner,
    ZjwPaperRenderError,
    ZjwPlaywrightPaperRunner,
    render_html_to_pdf,
)
from app.services.zjw.restrictions import (
    RESTRICTED_STATUS_REASONS,
    page_restriction,
)
from app.utils.file_descriptors import (
    FileDescriptorValidationError,
    read_fd_bytes,
    validate_regular_fd,
    verified_fd_path,
)
from app.utils.security import sanitize_filename


# v1 的渲染器在零网络策略下丢失远程公式图；v2 强制走本地 data: URI。
DEFAULT_ARTIFACT_VERSION = STANDARD_PDF_ARTIFACT_VERSION
SOURCE_HTML_MIME_TYPE = "text/html; charset=utf-8"
PREPARE_PDF_PROGRESS = Decimal("0.1000")
ATTEMPT_LEASE_SECONDS = 600
ATTEMPT_WAIT_SECONDS = 30.0


class ImportStageError(RuntimeError):
    """可安全持久化和向 worker 上抛的阶段错误。"""

    def __init__(self, code: str, message: str, *, retryable: bool = True) -> None:
        self.code = code
        self.safe_message = message
        self.retryable = retryable
        super().__init__(message)


class ImportStageFailurePersisted(ImportStageError):
    """本次阶段调用已在其所有权事务内提交了分类失败或取消。

    它仍是可见的 ImportStageError，不是 superseded，也不是成功。调度器必须
    停止本次派发，不用旧异常重新读取并改写可能已经重试的新任务。
    仅在失败事务提交成功后才能抛出。
    """


@dataclass(frozen=True)
class ImportStageFailureContext:
    """未提交收尾的不可变归属：已领 attempt 或尚未领 attempt 的锁内基线。"""

    job_id: uuid.UUID
    stage: str
    attempt_token: str | None = None
    attempt_owner: str | None = None
    claim_fingerprint: str | None = None


class ImportStageFailurePending(ImportStageError):
    """失败事务未能完成；最终写入必须重新锁定并核对此次调用的归属。

    不是已提交失败，也不代表已经失权。原异常仅留在进程内，持久化仍使用安全文案。
    """

    def __init__(self, context: ImportStageFailureContext, cause: Exception) -> None:
        self.context = context
        self.cause = cause
        super().__init__("IMPORT_STAGE_FAILURE_PENDING", "导入阶段失败收尾尚未提交")


class ImportStageSuperseded(ImportStageError):
    """迟到执行发现任务已被别的 worker 推进或终结。

    不是任务失败：领取时任务已处于终态或已越过本阶段，本次执行必须原样放弃，
    既不改状态也不清产物。调度器据此安静停止，不再排下一段。
    """


@dataclass(frozen=True)
class _StagedAsset:
    storage_key: str
    staging_name: str
    final_name: str


@dataclass(frozen=True)
class _FileInspection:
    size_bytes: int
    sha256: str
    page_count: int | None = None


@dataclass(frozen=True)
class _AttemptSnapshot:
    job_id: uuid.UUID
    paper_id: uuid.UUID
    attempt_token: str
    artifact_version: str
    paper_version: int
    source_provider: str
    source_external_id: str | None
    source_url: str | None
    canonical_url: str | None
    source_title: str | None
    paper_title: str
    original_filename: str | None
    standard_file_id: uuid.UUID | None
    content_hash: str | None
    source_html_file_id: uuid.UUID | None
    batch_id: uuid.UUID | None = None
    source_request_policy: dict | None = None


@dataclass(frozen=True)
class _AttemptClaim:
    snapshot: _AttemptSnapshot | None = None
    existing_artifact_id: uuid.UUID | None = None
    waiting_for_token: str | None = None


@dataclass
class _OpenStagedAsset:
    asset: _StagedAsset
    file_fd: int
    device: int
    inode: int


@dataclass
class _PreparedZjw:
    source_html: _OpenStagedAsset | None
    source_html_inspection: _FileInspection | None
    detail: ParsedDetailPage
    captured_at: datetime
    pdf: _OpenStagedAsset
    pdf_inspection: _FileInspection
    original_filename: str
    marker_metadata: dict | None = None
    render_asset_metadata: dict | None = None


def prepare_standard_pdf(
    db: Session,
    job_id: uuid.UUID,
    *,
    version: str = DEFAULT_ARTIFACT_VERSION,
    fetcher=None,
    renderer: PaperRenderRunner | None = None,
    sleeper=None,
    random_wait=None,
) -> ProcessingArtifact:
    """同步 Celery 阶段：短事务 claim，外部处理，再条件发布。"""

    claim = _claim_prepare_attempt(db, job_id, version)
    if claim.existing_artifact_id is not None:
        artifact = db.get(ProcessingArtifact, claim.existing_artifact_id)
        if artifact is None:
            raise ImportStageError("STANDARD_FILE_MISSING", "标准 PDF 产物不存在")
        file_rec = db.get(File, artifact.file_id)
        db.commit()
        if file_rec is None:
            raise ImportStageError("STANDARD_FILE_MISSING", "标准 PDF 产物不存在")
        inspection = _inspect_pdf_file(file_rec)
        if artifact.checksum != inspection.sha256:
            raise ImportStageError("STANDARD_ARTIFACT_MISMATCH", "标准 PDF 产物校验失败")
        return artifact
    if claim.waiting_for_token is not None:
        return _wait_for_active_attempt(db, job_id, version, claim.waiting_for_token)
    snapshot = claim.snapshot
    if snapshot is None:
        raise ImportStageError("PREPARE_PDF_FAILED", "标准 PDF 准备失败")

    prepared_zjw: _PreparedZjw | None = None
    try:
        if snapshot.source_provider == "local_upload":
            file_rec, inspection = _prepare_local_external(db, snapshot)
            return _publish_local_attempt(db, snapshot, file_rec, inspection)
        if snapshot.source_provider == "zjw":
            prepared_zjw = _prepare_zjw_external(
                db,
                snapshot,
                fetcher=fetcher or SafeHtmlFetcher(),
                renderer=renderer or ZjwPlaywrightPaperRunner(),
                sleeper=sleeper or time.sleep,
                random_wait=random_wait,
            )
            return _publish_zjw_attempt(db, snapshot, prepared_zjw)
        raise ImportStageError(
            "UNSUPPORTED_SOURCE_PROVIDER",
            "当前来源不能生成标准 PDF",
            retryable=False,
        )
    except ImportStageError as exc:
        if prepared_zjw is not None:
            _discard_prepared_zjw(prepared_zjw)
        _fail_attempt_if_current(db, snapshot, exc)
        raise
    except Exception as exc:
        if prepared_zjw is not None:
            _discard_prepared_zjw(prepared_zjw)
        stage_error = ImportStageError("PREPARE_PDF_FAILED", "标准 PDF 准备失败")
        _fail_attempt_if_current(db, snapshot, stage_error)
        raise stage_error from exc


def _claim_prepare_attempt(
    db: Session,
    job_id: uuid.UUID,
    version: str,
) -> _AttemptClaim:
    job = db.get(ImportJob, job_id, with_for_update=True)
    if job is None:
        db.rollback()
        raise ImportStageError("IMPORT_JOB_NOT_FOUND", "导入任务不存在", retryable=False)
    paper = db.get(Paper, job.paper_id, with_for_update=True)
    if paper is None:
        db.rollback()
        raise ImportStageError("PAPER_NOT_FOUND", "试卷不存在", retryable=False)
    existing = find_artifact(db, job.id, "standard_pdf", version)
    if existing is not None and _stage_succeeded(job):
        artifact_id = existing.id
        db.commit()
        return _AttemptClaim(existing_artifact_id=artifact_id)
    state = dict((job.stage_states or {}).get("preparing_pdf") or {})
    active_token = state.get("attempt_token")
    if state.get("status") == "running" and active_token and not _attempt_expired(state):
        db.commit()
        return _AttemptClaim(waiting_for_token=str(active_token))
    if job.cancel_requested:
        error = _cancelled_error()
        _mark_failed(db, job, error)
        db.commit()
        raise error
    source_artifact = find_artifact(db, job.id, "source_html", version)
    try:
        source_request_policy = _frozen_source_request_policy(
            job,
            source_provider=paper.source_provider,
            source_html_available=source_artifact is not None,
        )
    except ImportStageError as error:
        _mark_failed(db, job, error)
        db.commit()
        raise
    attempt_token = str(uuid.uuid4())
    _mark_started(
        db,
        job,
        attempt_token=attempt_token,
        artifact_version=version,
        paper_version=paper.version,
    )
    snapshot = _AttemptSnapshot(
        job_id=job.id,
        paper_id=paper.id,
        attempt_token=attempt_token,
        artifact_version=version,
        paper_version=paper.version,
        source_provider=paper.source_provider,
        source_external_id=paper.source_external_id,
        source_url=paper.source_url,
        canonical_url=paper.canonical_url,
        source_title=paper.source_title,
        paper_title=paper.paper_title,
        original_filename=paper.original_filename,
        standard_file_id=paper.standard_file_id,
        content_hash=paper.content_hash,
        source_html_file_id=None if source_artifact is None else source_artifact.file_id,
        batch_id=job.batch_id,
        source_request_policy=source_request_policy,
    )
    db.commit()
    return _AttemptClaim(snapshot=snapshot)


def _frozen_source_request_policy(
    job: ImportJob,
    *,
    source_provider: str,
    source_html_available: bool,
) -> dict | None:
    """读取冻结访问策略；仅无缓存来源页时允许按策略联网。"""

    if source_provider != "zjw" or source_html_available:
        return None


    raw = (job.stage_inputs or {}).get("source_request_policy")
    if not isinstance(raw, dict):
        raise ImportStageError(
            "ZJW_REQUEST_POLICY_INVALID",
            "组卷网访问策略缺失或无效",
            retryable=False,
        )
    try:
        min_seconds = int(raw["min_seconds"])
        max_seconds = int(raw["max_seconds"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ImportStageError(
            "ZJW_REQUEST_POLICY_INVALID",
            "组卷网访问策略缺失或无效",
            retryable=False,
        ) from exc
    if min_seconds < 10 or max_seconds > 20 or max_seconds < min_seconds:
        raise ImportStageError(
            "ZJW_REQUEST_POLICY_INVALID",
            "组卷网访问策略缺失或无效",
            retryable=False,
        )
    return {"min_seconds": min_seconds, "max_seconds": max_seconds}


def _attempt_expired(state: dict) -> bool:
    raw = state.get("attempt_expires_at")
    if not isinstance(raw, str):
        return True
    try:
        return datetime.fromisoformat(raw) <= datetime.now(timezone.utc)
    except ValueError:
        return True


def _wait_for_active_attempt(
    db: Session,
    job_id: uuid.UUID,
    version: str,
    attempt_token: str,
) -> ProcessingArtifact:
    deadline = time.monotonic() + ATTEMPT_WAIT_SECONDS
    while time.monotonic() < deadline:
        db.rollback()
        artifact = find_artifact(db, job_id, "standard_pdf", version)
        if artifact is not None:
            db.rollback()
            return artifact
        job = db.get(ImportJob, job_id)
        state = dict((job.stage_states or {}).get("preparing_pdf") or {}) if job else {}
        db.rollback()
        if state.get("attempt_token") != attempt_token:
            raise ImportStageError("PREPARE_PDF_ATTEMPT_STALE", "标准 PDF 尝试已失效")
        if state.get("status") in {"failed", "cancelled"}:
            error = state.get("error") or {}
            cancelled = state.get("status") == "cancelled"
            raise ImportStageError(
                str(error.get("code") or "PREPARE_PDF_FAILED"),
                str(error.get("message") or "标准 PDF 准备失败"),
                retryable=False if cancelled else bool(error.get("retryable", True)),
            )
        time.sleep(0.05)
    raise ImportStageSuperseded("PREPARE_PDF_IN_PROGRESS", "标准 PDF 阶段仍在处理中", retryable=False)


def _prepare_local_external(
    db: Session,
    snapshot: _AttemptSnapshot,
) -> tuple[File, _FileInspection]:
    if snapshot.standard_file_id is None:
        raise ImportStageError(
            "LOCAL_STANDARD_FILE_MISSING",
            "本地上传缺少标准 PDF",
            retryable=False,
        )
    file_rec = db.get(File, snapshot.standard_file_id)
    db.commit()
    if file_rec is None:
        raise ImportStageError(
            "LOCAL_STANDARD_FILE_MISSING",
            "本地上传缺少标准 PDF",
            retryable=False,
        )
    inspection = _inspect_pdf_file(file_rec)
    if snapshot.content_hash != inspection.sha256:
        raise ImportStageError(
            "LOCAL_CONTENT_HASH_MISMATCH",
            "本地标准 PDF 校验失败",
            retryable=False,
        )
    return file_rec, inspection


def _publish_local_attempt(
    db: Session,
    snapshot: _AttemptSnapshot,
    file_rec: File,
    inspection: _FileInspection,
) -> ProcessingArtifact:
    job, paper = _lock_current_attempt(db, snapshot)
    existing = find_artifact(db, job.id, "standard_pdf", snapshot.artifact_version)
    artifact = existing or get_or_create_artifact(
        db,
        job.id,
        "standard_pdf",
        snapshot.artifact_version,
        file_id=file_rec.id,
        checksum=inspection.sha256,
        artifact_metadata={
            "mime_type": PDF_MIME_TYPE,
            "size_bytes": inspection.size_bytes,
            "page_count": inspection.page_count,
        },
    )
    if paper.standard_file_id != file_rec.id or paper.content_hash != inspection.sha256:
        db.rollback()
        raise ImportStageError("STANDARD_ARTIFACT_MISMATCH", "标准 PDF 产物关联不一致")
    _mark_succeeded(db, job, artifact)
    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        error = ImportStageError("PREPARE_PDF_COMMIT_FAILED", "标准 PDF 阶段提交失败")
        raise error from exc
    return artifact


def _lock_current_attempt(
    db: Session,
    snapshot: _AttemptSnapshot,
) -> tuple[ImportJob, Paper]:
    db.rollback()
    job = db.get(ImportJob, snapshot.job_id, with_for_update=True)
    if job is None:
        db.rollback()
        raise ImportStageError("IMPORT_JOB_NOT_FOUND", "导入任务不存在", retryable=False)
    paper = db.get(Paper, snapshot.paper_id, with_for_update=True)
    state = dict((job.stage_states or {}).get("preparing_pdf") or {})
    if (
        paper is None
        or state.get("attempt_token") != snapshot.attempt_token
        or state.get("artifact_version") != snapshot.artifact_version
        or paper.version != snapshot.paper_version
    ):
        db.rollback()
        raise ImportStageError("PREPARE_PDF_ATTEMPT_STALE", "标准 PDF 尝试已失效")
    if job.cancel_requested:
        db.rollback()
        raise _cancelled_error()
    return job, paper


def _fail_attempt_if_current(
    db: Session,
    snapshot: _AttemptSnapshot,
    error: ImportStageError,
) -> None:
    db.rollback()
    job = db.get(ImportJob, snapshot.job_id, with_for_update=True)
    if job is None:
        db.rollback()
        return
    state = dict((job.stage_states or {}).get("preparing_pdf") or {})
    if state.get("attempt_token") != snapshot.attempt_token:
        db.rollback()
        return
    try:
        _mark_failed(db, job, error)
        db.commit()
    except Exception:
        db.rollback()


def _attempt_cancel_requested(db: Session, snapshot: _AttemptSnapshot) -> bool:
    db.rollback()
    job = db.get(ImportJob, snapshot.job_id)
    cancelled = job is None or bool(job.cancel_requested)
    db.rollback()
    return cancelled


def _validate_zjw_html_fd(
    db: Session,
    file_fd: int,
    snapshot: _AttemptSnapshot,
    source_url: str,
) -> tuple[str, ParsedDetailPage]:
    try:
        file_stat = validate_regular_fd(file_fd)
        content = read_fd_bytes(file_fd, max_bytes=DEFAULT_MAX_RESPONSE_BYTES)
    except FileDescriptorValidationError as exc:
        raise ImportStageError("ZJW_HTML_INVALID", "组卷网页面内容无效") from exc
    if file_stat.st_size <= 0:
        raise ImportStageError("ZJW_HTML_INVALID", "组卷网页面内容无效")
    try:
        html = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ImportStageError("ZJW_HTML_INVALID", "组卷网页面编码无效") from exc
    soup = BeautifulSoup(html, "html.parser")
    restriction = page_restriction(html, "paper")
    if restriction is not None:
        # 登录/验证码/限制页/脚本挑战：不可重试，并暂停父 batch，禁止自动再访问。
        raise _restricted_fetch_error(db, snapshot, restriction)
    if soup.body is None or len(" ".join(soup.body.stripped_strings)) < 4:
        raise ImportStageError("ZJW_HTML_INVALID", "组卷网页面缺少试卷内容")
    try:
        parsed = parse_detail_page(html, source_url)
    except Exception as exc:
        raise ImportStageError("ZJW_HTML_INVALID", "组卷网页面结构无效") from exc
    if snapshot.canonical_url and parsed.canonical_url != snapshot.canonical_url:
        raise ImportStageError(
            "ZJW_SOURCE_IDENTITY_CONFLICT",
            "组卷网页面来源身份不一致",
            retryable=False,
        )
    if (
        snapshot.source_external_id
        and parsed.source_external_id
        and parsed.source_external_id != snapshot.source_external_id
    ):
        raise ImportStageError(
            "ZJW_SOURCE_IDENTITY_CONFLICT",
            "组卷网页面来源身份不一致",
            retryable=False,
        )
    return html, parsed


def _apply_source_title_snapshot(
    db: Session,
    paper: Paper,
    snapshot: _AttemptSnapshot,
    detail: ParsedDetailPage,
    captured_at: datetime,
) -> None:
    from app.services.imports.submission import apply_zjw_source_title

    apply_zjw_source_title(
        db,
        paper,
        detail.source_title,
        fallback_url=snapshot.canonical_url or snapshot.source_url,
        province=detail.province,
        raw_grade=detail.grade,
        raw_exam_type=detail.exam_type,
        info_date=detail.info_date,
        captured_at=captured_at,
    )


def _zjw_filename_from_snapshot(snapshot: _AttemptSnapshot) -> str:
    raw = str(snapshot.source_external_id or snapshot.paper_id)
    safe_stem = "".join(
        character for character in raw if character.isalnum() or character in "-_"
    )
    return sanitize_filename(f"{safe_stem or snapshot.paper_id}.pdf")


def _prepare_zjw_external(
    db: Session,
    snapshot: _AttemptSnapshot,
    *,
    fetcher,
    renderer: PaperRenderRunner,
    sleeper=time.sleep,
    random_wait=None,
) -> _PreparedZjw:
    source_url = snapshot.canonical_url or snapshot.source_url
    if not source_url:
        raise ImportStageError(
            "ZJW_SOURCE_URL_MISSING",
            "组卷网试卷缺少来源地址",
            retryable=False,
        )
    source_asset: _OpenStagedAsset | None = None
    source_inspection: _FileInspection | None = None
    source_fd: int | None = None
    if snapshot.source_html_file_id is None:
        # 仅在即将首次抓取来源 HTML 前按 job 快照等待；复用缓存 HTML 时不等待不联网。
        _wait_before_source_fetch(db, snapshot, sleeper=sleeper, random_wait=random_wait)
        fetched = _run_zjw_source_fetch(db, snapshot, fetcher, source_url)
        captured_at = datetime.now(timezone.utc)
        html_bytes = fetched.html.encode("utf-8")
        if not html_bytes or len(html_bytes) > DEFAULT_MAX_RESPONSE_BYTES:
            raise ImportStageError("ZJW_HTML_INVALID", "组卷网页面内容无效")
        source_asset = _stage_bytes_open(html_bytes, ".html")
        source_fd = source_asset.file_fd
        source_inspection = _FileInspection(
            size_bytes=len(html_bytes),
            sha256=hashlib.sha256(html_bytes).hexdigest(),
        )
    else:
        source_file = db.get(File, snapshot.source_html_file_id)
        db.commit()
        if source_file is None:
            raise ImportStageError("SOURCE_HTML_MISSING", "来源页面产物不存在")
        if (
            source_file.file_type != "source_html"
            or source_file.mime_type != SOURCE_HTML_MIME_TYPE
        ):
            raise ImportStageError("INVALID_SOURCE_HTML", "来源页面文件用途无效")
        captured_at = source_file.created_at
        source_fd = _open_file_record(source_file)
    render_html_asset: _OpenStagedAsset | None = None
    marker_metadata: dict | None = None
    render_asset_metadata: dict | None = None
    try:
        html, detail = _validate_zjw_html_fd(
            db, source_fd, snapshot, source_url
        )
        if snapshot.source_html_file_id is not None and (
            source_file.size_bytes != len(html.encode("utf-8"))
            or source_file.sha256 != hashlib.sha256(html.encode("utf-8")).hexdigest()
        ):
            raise ImportStageError("INVALID_SOURCE_HTML", "来源页面校验失败")
        marked_html = build_marked_paper_html(
            html,
            source_url=source_url,
            paper_external_id=snapshot.source_external_id,
        )
        render_source_html = (
            marked_html.html
            if marked_html is not None
            else sanitize_html_fragment(html, base_url=source_url).html
        )
        try:
            # 渲染器零网络，公式与配图必须先在后端取回并内联成 data: URI。
            inlined = inline_html_assets(
                render_source_html,
                base_url=source_url,
                cancel_requested=lambda: _attempt_cancel_requested(db, snapshot),
            )
        except ZjwAssetLocalizationCancelled as exc:
            raise _cancelled_error() from exc
        if inlined.missing_source_urls:
            # 单张公式缺失也会令后续 OCR 不可逆地损失题意；不能以“部分成功”发布。
            raise ImportStageError(
                "ZJW_ASSET_INLINE_FAILED",
                f"组卷网公式或配图取回不完整（{len(inlined.missing_source_urls)} 张）",
            )
        render_html_asset = _stage_bytes_open(
            inlined.html.encode("utf-8"), ".html"
        )
        if marked_html is not None:
            marker_metadata = {
                "version": marked_html.marker_version,
                "question_count": marked_html.question_count,
                "markers": marked_html.markers,
            }
        render_asset_metadata = inlined.manifest
        pdf_asset = _reserve_open_asset(".pdf")
    except Exception:
        if render_html_asset is not None:
            _discard_open_asset(render_html_asset)
        if source_asset is not None:
            _discard_open_asset(source_asset)
        elif source_fd is not None:
            os.close(source_fd)
        raise
    try:
        rendered = render_html_to_pdf(
            html_fd=render_html_asset.file_fd if render_html_asset else source_fd,
            pdf_fd=pdf_asset.file_fd,
            runner=renderer,
            cancel_requested=lambda: _attempt_cancel_requested(db, snapshot),
        )
        inspection = _inspect_pdf_fd(pdf_asset.file_fd)
        if (
            rendered.sha256 != inspection.sha256
            or rendered.size_bytes != inspection.size_bytes
            or rendered.page_count != inspection.page_count
        ):
            raise ImportStageError("ZJW_RENDER_VALIDATION_FAILED", "渲染 PDF 校验失败")
    except ZjwPaperRenderError as exc:
        _discard_open_asset(pdf_asset)
        if render_html_asset is not None:
            _discard_open_asset(render_html_asset)
        if source_asset is not None:
            _discard_open_asset(source_asset)
        else:
            os.close(source_fd)
        if _attempt_cancel_requested(db, snapshot):
            raise _cancelled_error() from exc
        raise ImportStageError("ZJW_RENDER_FAILED", "组卷网页面渲染失败") from exc
    except Exception:
        _discard_open_asset(pdf_asset)
        if render_html_asset is not None:
            _discard_open_asset(render_html_asset)
        if source_asset is not None:
            _discard_open_asset(source_asset)
        else:
            os.close(source_fd)
        raise
    if render_html_asset is not None:
        _discard_open_asset(render_html_asset)
    if source_asset is None:
        os.close(source_fd)
    return _PreparedZjw(
        source_html=source_asset,
        source_html_inspection=source_inspection,
        detail=detail,
        captured_at=captured_at,
        pdf=pdf_asset,
        pdf_inspection=inspection,
        original_filename=snapshot.original_filename or _zjw_filename_from_snapshot(snapshot),
        marker_metadata=marker_metadata,
        render_asset_metadata=render_asset_metadata,
    )


def _publish_zjw_attempt(
    db: Session,
    snapshot: _AttemptSnapshot,
    prepared: _PreparedZjw,
) -> ProcessingArtifact:
    created_assets: list[_StagedAsset] = []
    job, paper = _lock_current_attempt(db, snapshot)
    existing = find_artifact(db, job.id, "standard_pdf", snapshot.artifact_version)
    if existing is not None:
        try:
            db.commit()
        except Exception as exc:
            db.rollback()
            raise ImportStageError(
                "PREPARE_PDF_COMMIT_FAILED",
                "标准 PDF 阶段提交失败",
            ) from exc
        _discard_prepared_zjw(prepared)
        return existing
    try:
        # 在提升暂存文件前拒绝无效分类或收卷范围冲突。
        _apply_source_title_snapshot(db, paper, snapshot, prepared.detail, prepared.captured_at)
        if prepared.source_html is not None:
            source_inspection = prepared.source_html_inspection
            if source_inspection is None:
                raise ImportStageError("INVALID_SOURCE_HTML", "来源页面校验失败")
            _persist_open_staged_artifact(
                db,
                job,
                created_assets=created_assets,
                version=snapshot.artifact_version,
                artifact_type="source_html",
                open_asset=prepared.source_html,
                original_filename=f"{snapshot.source_external_id or snapshot.paper_id}.html",
                mime_type=SOURCE_HTML_MIME_TYPE,
                file_type="source_html",
                created_at=prepared.captured_at,
                inspection=source_inspection,
                artifact_metadata={
                    "mime_type": SOURCE_HTML_MIME_TYPE,
                    "size_bytes": source_inspection.size_bytes,
                },
            )
        artifact_metadata = {
            "mime_type": PDF_MIME_TYPE,
            "size_bytes": prepared.pdf_inspection.size_bytes,
            "page_count": prepared.pdf_inspection.page_count,
        }
        if prepared.marker_metadata is not None:
            artifact_metadata["zjw_question_markers"] = prepared.marker_metadata
        if prepared.render_asset_metadata is not None:
            artifact_metadata["zjw_render_assets"] = prepared.render_asset_metadata
        artifact = _persist_open_staged_artifact(
            db,
            job,
            created_assets=created_assets,
            version=snapshot.artifact_version,
            artifact_type="standard_pdf",
            open_asset=prepared.pdf,
            original_filename=prepared.original_filename,
            mime_type=PDF_MIME_TYPE,
            file_type="standard_pdf",
            inspection=prepared.pdf_inspection,
            artifact_metadata=artifact_metadata,
        )
        paper.standard_file_id = artifact.file_id
        paper.content_hash = artifact.checksum
        if paper.original_filename is None:
            paper.original_filename = prepared.original_filename
        _mark_succeeded(db, job, artifact)
    except ImportStageError:
        db.rollback()
        raise
    except Exception as exc:
        _rollback_and_cleanup_created_assets(db, created_assets)
        error = ImportStageError("PREPARE_PDF_FAILED", "标准 PDF 准备失败")
        raise error from exc
    try:
        db.commit()
    except Exception as exc:
        _rollback_and_cleanup_created_assets(db, created_assets)
        error = ImportStageError("PREPARE_PDF_COMMIT_FAILED", "标准 PDF 阶段提交失败")
        raise error from exc
    _close_prepared_zjw(prepared)
    return artifact


def _wait_before_source_fetch(
    db: Session,
    snapshot: _AttemptSnapshot,
    *,
    sleeper,
    random_wait,
) -> None:
    """首次抓取来源 HTML 前按 job 快照等待；等待前后都检查取消。"""

    if _attempt_cancel_requested(db, snapshot):
        raise _cancelled_error()
    policy = snapshot.source_request_policy
    if policy:
        if random_wait is not None:
            seconds = float(random_wait())
        else:
            seconds = random.uniform(
                float(policy["min_seconds"]), float(policy["max_seconds"])
            )
        if seconds > 0:
            sleeper(seconds)
    if _attempt_cancel_requested(db, snapshot):
        raise _cancelled_error()


def _run_zjw_source_fetch(
    db: Session,
    snapshot: _AttemptSnapshot,
    fetcher,
    source_url: str,
) -> FetchedHtml:
    """抓取来源 HTML，把受限/登录/验证码/超时映射为不可重试安全错误并暂停父 batch。"""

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
    except source_gate.SourcePaused:
        if _attempt_cancel_requested(db, snapshot):
            raise _cancelled_error() from None
        raise _restricted_fetch_error(db, snapshot, "source_paused") from None
    except ImportStageError:
        raise
    except httpx.HTTPStatusError as exc:
        if _attempt_cancel_requested(db, snapshot):
            raise _cancelled_error() from None
        reason = RESTRICTED_STATUS_REASONS.get(exc.response.status_code)
        if reason is not None:
            raise _restricted_fetch_error(db, snapshot, reason) from None
        raise ImportStageError("ZJW_FETCH_FAILED", "组卷网页面抓取失败") from None
    except (httpx.TimeoutException, TimeoutError, asyncio.TimeoutError):
        if _attempt_cancel_requested(db, snapshot):
            raise _cancelled_error() from None
        raise _restricted_fetch_error(db, snapshot, "request_timeout") from None
    except Exception:
        # 用户取消触发的连接中断不是外站故障，必须保持 cancelled 语义。
        if _attempt_cancel_requested(db, snapshot):
            raise _cancelled_error() from None
        # 不把外站原始异常字符串传出，避免泄露敏感 URL 或响应体。
        raise ImportStageError("ZJW_FETCH_FAILED", "组卷网页面抓取失败") from None
    if not isinstance(fetched, FetchedHtml):
        raise ImportStageError("ZJW_FETCH_FAILED", "组卷网页面抓取失败")
    restriction = page_restriction(fetched.html, "paper")
    if restriction is not None:
        source_gate.pause(fetched.headers.get("retry-after"))
        raise _restricted_fetch_error(db, snapshot, restriction)
    return fetched


def _cancelled_error() -> ImportStageError:
    """返回统一的取消错误；取消不是失败，且不可重试。"""

    return ImportStageError(
        "PREPARE_PDF_CANCELLED",
        "标准 PDF 阶段已取消",
        retryable=False,
    )


def _restricted_fetch_error(
    db: Session,
    snapshot: _AttemptSnapshot,
    reason: str,
) -> ImportStageError:
    """暂停父 batch 并返回不可重试的脱敏受限错误。"""

    _pause_parent_batch(db, snapshot, reason)
    return ImportStageError("ZJW_ACCESS_RESTRICTED", "组卷网详情访问受限", retryable=False)


def _pause_parent_batch(db: Session, snapshot: _AttemptSnapshot, reason: str) -> None:
    """原子把父 batch 置为 paused 并写脱敏审计；不保存正文、Cookie 或敏感查询。"""

    if snapshot.batch_id is None:
        return
    db.rollback()
    try:
        batch = db.get(ImportBatch, snapshot.batch_id, with_for_update=True)
        if batch is None:
            db.rollback()
            return
        batch.discovery_status = ImportBatchDiscoveryStatus.paused
        batch.discovery_run_token = None
        batch.discovery_lease_expires_at = None
        batch.restricted_count = int(batch.restricted_count or 0) + 1
        summary = dict(batch.error_summary or {})
        summary["reason"] = reason
        summary["paused_by_detail_job"] = str(snapshot.job_id)
        batch.error_summary = summary
        db.add(
            AuditEvent(
                entity_type="import_batch",
                entity_id=batch.id,
                action="import.zjw_detail_restricted",
                actor_role="system",
                reason=reason,
                evidence={"retryable": False},
            )
        )
        db.commit()
    except Exception:
        db.rollback()


def _stage_bytes_open(content: bytes, suffix: str) -> _OpenStagedAsset:
    asset = _new_asset(suffix)
    file_fd = -1
    try:
        file_fd = _open_staging_readwrite(asset.staging_name)
        _write_chunk(file_fd, content)
        os.fsync(file_fd)
        os.lseek(file_fd, 0, os.SEEK_SET)
        file_stat = os.fstat(file_fd)
        return _OpenStagedAsset(
            asset=asset,
            file_fd=file_fd,
            device=file_stat.st_dev,
            inode=file_stat.st_ino,
        )
    except Exception:
        if file_fd >= 0:
            os.close(file_fd)
        _cleanup_asset(asset)
        raise


def _reserve_open_asset(suffix: str) -> _OpenStagedAsset:
    asset = _new_asset(suffix)
    file_fd = -1
    try:
        file_fd = _open_staging_readwrite(asset.staging_name)
        file_stat = os.fstat(file_fd)
        return _OpenStagedAsset(
            asset=asset,
            file_fd=file_fd,
            device=file_stat.st_dev,
            inode=file_stat.st_ino,
        )
    except Exception:
        if file_fd >= 0:
            os.close(file_fd)
        _cleanup_asset(asset)
        raise


def _persist_open_staged_artifact(
    db: Session,
    job: ImportJob,
    *,
    created_assets: list[_StagedAsset],
    version: str,
    artifact_type: str,
    open_asset: _OpenStagedAsset,
    original_filename: str,
    mime_type: str,
    file_type: str,
    inspection: _FileInspection,
    artifact_metadata: dict,
    created_at: datetime | None = None,
) -> ProcessingArtifact:
    _promote_open_asset(open_asset)
    asset = open_asset.asset
    created_assets.append(asset)
    file_rec = File(
        storage_key=asset.storage_key,
        original_filename=sanitize_filename(original_filename),
        mime_type=mime_type,
        size_bytes=inspection.size_bytes,
        sha256=inspection.sha256,
        file_type=file_type,
    )
    if created_at is not None:
        file_rec.created_at = created_at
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


def _open_staging_readwrite(staging_name: str) -> int:
    uploads_fd = _open_uploads_directory(create=True)
    try:
        return os.open(
            staging_name,
            os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
            dir_fd=uploads_fd,
        )
    finally:
        os.close(uploads_fd)


def _promote_open_asset(open_asset: _OpenStagedAsset) -> None:
    before = os.fstat(open_asset.file_fd)
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_dev != open_asset.device
        or before.st_ino != open_asset.inode
    ):
        raise ImportStageError("UNSAFE_STAGING_FILE", "staging 文件身份已变化")
    _promote_staging_file(open_asset.asset.staging_name, open_asset.asset.final_name)
    uploads_fd = _open_uploads_directory(create=False)
    try:
        final_fd = os.open(
            open_asset.asset.final_name,
            os.O_RDONLY | os.O_NOFOLLOW,
            dir_fd=uploads_fd,
        )
    finally:
        os.close(uploads_fd)
    try:
        after = os.fstat(final_fd)
    finally:
        os.close(final_fd)
    if after.st_dev != before.st_dev or after.st_ino != before.st_ino:
        raise ImportStageError("UNSAFE_STAGING_FILE", "发布文件身份校验失败")


def _discard_open_asset(open_asset: _OpenStagedAsset) -> None:
    try:
        os.close(open_asset.file_fd)
    finally:
        _cleanup_asset(open_asset.asset)


def _discard_prepared_zjw(prepared: _PreparedZjw) -> None:
    if prepared.source_html is not None:
        _discard_open_asset(prepared.source_html)
    _discard_open_asset(prepared.pdf)


def _close_prepared_zjw(prepared: _PreparedZjw) -> None:
    if prepared.source_html is not None:
        os.close(prepared.source_html.file_fd)
    os.close(prepared.pdf.file_fd)


def _new_asset(suffix: str) -> _StagedAsset:
    asset_id = str(uuid.uuid4())
    staging_name = f".{asset_id}{suffix}.staging"
    final_name = f"{asset_id}{suffix}"
    return _StagedAsset(
        storage_key=f"uploads/{final_name}",
        staging_name=staging_name,
        final_name=final_name,
    )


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
        with verified_fd_path(file_fd) as descriptor_path:
            file_stat = validate_regular_fd(file_fd)
            _validate_pdf_document(file_fd)
            digest = hashlib.sha256()
            os.lseek(file_fd, 0, os.SEEK_SET)
            while chunk := os.read(file_fd, 1024 * 1024):
                digest.update(chunk)
            with fitz.open(descriptor_path) as document:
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
    except (OSError, BusinessError) as exc:
        raise ImportStageError("FILE_NOT_READABLE", "不可变文件无法读取") from exc


def _mark_started(
    db: Session,
    job: ImportJob,
    *,
    attempt_token: str,
    artifact_version: str,
    paper_version: int,
) -> None:
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    states["preparing_pdf"] = {
        "status": "running",
        "progress": 0.0,
        "started_at": now.isoformat(),
        "attempt_owner": attempt_owner(), "attempt_token": attempt_token,
        "attempt_expires_at": datetime.fromtimestamp(
            now.timestamp() + ATTEMPT_LEASE_SECONDS,
            tz=timezone.utc,
        ).isoformat(),
        "artifact_version": artifact_version,
        "paper_version": paper_version,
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
    try:
        from app.services.imports.recognition import stage_after_prepare

        job.current_stage = stage_after_prepare(job.stage_inputs)
    except BusinessError as exc:
        raise ImportStageError(
            "PIPELINE_VERSION_UNSUPPORTED",
            str(exc.message),
            retryable=False,
        ) from exc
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
    cancelled = error.code == "PREPARE_PDF_CANCELLED"
    states = dict(job.stage_states or {})
    state = dict(states.get("preparing_pdf") or {})
    state.update(
        {
            "status": "cancelled" if cancelled else "failed",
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
    job.status = ImportJobStatus.cancelled if cancelled else ImportJobStatus.failed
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
        "import.prepare_pdf_cancelled" if cancelled else "import.prepare_pdf_failed",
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
