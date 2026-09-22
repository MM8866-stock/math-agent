"""把当前任务的标准 PDF 转换为通过质量门禁的 MinerU 产物。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import tempfile
import uuid

from sqlalchemy import select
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
from app.pipeline.mineru_client import MinerUClient, MinerUError, MinerUResult
from app.services.imports.artifacts import find_artifact, get_or_create_artifact
from app.services.imports.artifact_versions import (
    MINERU_ARTIFACT_VERSION,
    STANDARD_PDF_ARTIFACT_VERSION,
)
from app.services.imports.mineru_quality import validate_mineru_result
from app.services.zjw.paper_rule_splitter import reorder_markdown_by_marker_order
from app.services.imports.stages.prepare_pdf import (
    ImportStageError,
    _cleanup_asset,
    _inspect_pdf_file,
    _new_asset,
    _open_file_record,
    _open_staging_readwrite,
    _promote_open_asset,
    _rollback_and_cleanup_created_assets,
    _write_chunk,
    _OpenStagedAsset,
    _StagedAsset,
)
from app.utils.file_descriptors import iter_fd_chunks, verified_fd_path
from app.utils.security import sanitize_filename


DEFAULT_ARTIFACT_VERSION = MINERU_ARTIFACT_VERSION
MINERU_PROGRESS = Decimal("0.3000")
ATTEMPT_LEASE_SECONDS = 600
MAX_RAW_JSON_BYTES = 64 * 1024 * 1024


def _fd_content_factory(file_fd: int):
    """Create a fresh offset-zero async stream for every upload retry."""

    async def chunks():
        for chunk in iter_fd_chunks(file_fd):
            yield chunk

    return chunks


@dataclass(frozen=True)
class _Attempt:
    job_id: uuid.UUID
    paper_id: uuid.UUID
    token: str
    version: str
    standard_artifact_id: uuid.UUID
    standard_artifact_version: str
    standard_file_id: uuid.UUID
    standard_checksum: str | None
    pdf_page_count: int


def _standard_pdf_reference(attempt: _Attempt) -> dict[str, str | None]:
    return {
        "artifact_id": str(attempt.standard_artifact_id),
        "artifact_version": attempt.standard_artifact_version,
        "file_id": str(attempt.standard_file_id),
        "checksum": attempt.standard_checksum,
    }


def run_mineru(
    db: Session,
    job_id: uuid.UUID,
    *,
    client: MinerUClient | None = None,
    version: str = DEFAULT_ARTIFACT_VERSION,
) -> ProcessingArtifact:
    """短事务领取尝试，锁外调用 MinerU，最后按 attempt token 条件发布。"""

    try:
        existing = _claim(db, job_id, version)
    except ImportStageError as exc:
        error = _localize_error(exc)
        if error.code != "MINERU_IN_PROGRESS":
            _fail_claim(db, job_id, error)
        if error is exc:
            raise
        raise error from exc
    if isinstance(existing, ProcessingArtifact):
        return existing
    attempt = existing
    created_assets: list[_StagedAsset] = []
    remote = client or MinerUClient()
    try:
        file_rec = _standard_file(db, attempt.standard_artifact_id)
        file_fd = _open_file_record(file_rec)
        try:
            with verified_fd_path(file_fd) as pdf_path:
                batch_id = _run_async(
                    remote.submit_file(
                        pdf_path,
                        content_factory=_fd_content_factory(file_fd),
                        cancel_requested=lambda: _cancelled(db, attempt),
                    )
                )
                _mark_external_started(db, attempt, batch_id)
                with tempfile.TemporaryDirectory(prefix="mineru-") as temp_dir:
                    result = _run_async(
                        remote.poll_result(
                            batch_id,
                            Path(temp_dir) / "result",
                            cancel_requested=lambda: _cancelled(db, attempt),
                        )
                    )
                    quality = validate_mineru_result(result, pdf_page_count=attempt.pdf_page_count)
                    return _publish(db, attempt, result, quality, created_assets)
        finally:
            os.close(file_fd)
    except ImportStageError as exc:
        error = _localize_error(exc)
        _fail_if_current(db, attempt, error)
        if error is exc:
            raise
        raise error from exc
    except MinerUError as exc:
        error = ImportStageError(exc.code, exc.message, retryable=exc.retryable)
        _fail_if_current(db, attempt, error)
        raise error from exc
    except Exception as exc:
        error = _local_error("MINERU_FAILED", "MinerU 阶段失败")
        _fail_if_current(db, attempt, error)
        raise error from exc
    finally:
        if created_assets:
            _rollback_and_cleanup_created_assets(db, created_assets)


def _claim(db: Session, job_id: uuid.UUID, version: str) -> _Attempt | ProcessingArtifact:
    job = db.get(ImportJob, job_id, with_for_update=True)
    if job is None:
        db.rollback()
        raise ImportStageError("IMPORT_JOB_NOT_FOUND", "导入任务不存在", retryable=False)
    markdown = find_artifact(db, job.id, "mineru_markdown", version)
    content = find_artifact(db, job.id, "mineru_content_list", version)
    raw_artifacts = db.scalars(
        select(ProcessingArtifact).where(
            ProcessingArtifact.import_job_id == job.id,
            ProcessingArtifact.artifact_type == "mineru_raw_json",
            ProcessingArtifact.artifact_version.like(f"{version}:%"),
        )
    ).all()
    state = dict((job.stage_states or {}).get("mineru") or {})
    if markdown and content and raw_artifacts and state.get("status") == "succeeded":
        _validate_existing_artifact(db, markdown)
        _validate_existing_artifact(db, content)
        for artifact in raw_artifacts:
            _validate_existing_artifact(db, artifact)
        db.commit()
        return markdown
    if state.get("status") == "running" and state.get("attempt_token"):
        if not _lease_expired(state):
            db.commit()
            raise _local_error("MINERU_IN_PROGRESS", "MinerU 阶段仍在处理中")
    if job.cancel_requested:
        error = _local_error("MINERU_CANCELLED", "MinerU 阶段已取消")
        _mark_failed(db, job, error)
        db.commit()
        raise error
    standard = _select_standard_pdf(db, job)
    if standard is None:
        error = ImportStageError("STANDARD_FILE_MISSING", "当前任务缺少 v2 标准 PDF", retryable=False)
        _mark_failed(db, job, error)
        db.commit()
        raise error
    paper = db.get(Paper, job.paper_id)
    if paper is not None and paper.source_provider == "zjw" and not _has_complete_zjw_render_assets(standard):
        error = ImportStageError(
            "ZJW_RENDER_ASSETS_MISSING",
            "组卷网标准 PDF 缺少完整公式资源，请重新解析",
            retryable=False,
        )
        _mark_failed(db, job, error)
        db.commit()
        raise error
    file_rec = db.get(File, standard.file_id)
    if file_rec is None:
        error = ImportStageError("STANDARD_FILE_MISSING", "当前任务标准 PDF 引用失效", retryable=False)
        _mark_failed(db, job, error)
        db.commit()
        raise error
    inspection = _inspect_pdf_file(file_rec)
    token = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    states["mineru"] = {
        "status": "running",
        "progress": 0.0,
        "attempt_token": token,
        "attempt_expires_at": datetime.fromtimestamp(
            now.timestamp() + ATTEMPT_LEASE_SECONDS, tz=timezone.utc
        ).isoformat(),
        "artifact_version": version,
        "standard_pdf_artifact_id": str(standard.id),
        "standard_pdf_artifact_version": standard.artifact_version,
        "standard_pdf_file_id": str(standard.file_id),
        "standard_pdf_checksum": standard.checksum,
        "started_at": now.isoformat(),
        "finished_at": None,
        "external_call_started": False,
        "batch_id": None,
        "error": None,
    }
    job.stage_states = states
    job.status = ImportJobStatus.running
    job.current_stage = ImportJobStage.mineru
    job.started_at = job.started_at or now
    job.finished_at = None
    job.error_code = None
    job.error_detail = None
    _audit(db, job, "import.mineru_started")
    db.commit()
    return _Attempt(
        job.id,
        job.paper_id,
        token,
        version,
        standard.id,
        standard.artifact_version,
        standard.file_id,
        standard.checksum,
        inspection.page_count or 0,
    )


def _select_standard_pdf(db: Session, job: ImportJob) -> ProcessingArtifact | None:
    """Resolve the exact v2 PDF published by preparing_pdf for this job.

    旧本地上传 PDF 未经过 ZJW 渲染，不存在公式资源丢失风险；为使停在
    MinerU 阶段的历史任务可重试，验证同一文件后仅迁移其 artifact 引用。
    ZJW 旧产物绝不走这条迁移路径。
    """

    output = (job.stage_outputs or {}).get("preparing_pdf")
    if isinstance(output, dict):
        try:
            artifact_id = uuid.UUID(str(output["artifact_id"]))
        except (KeyError, TypeError, ValueError):
            artifact_id = None
        if artifact_id is not None:
            selected = db.get(ProcessingArtifact, artifact_id)
            if (
                selected is not None
                and selected.import_job_id == job.id
                and selected.artifact_type == "standard_pdf"
                and selected.artifact_version == STANDARD_PDF_ARTIFACT_VERSION
                and str(output.get("file_id")) == str(selected.file_id)
                and output.get("checksum") == selected.checksum
            ):
                return selected
    selected = find_artifact(
        db,
        job.id,
        "standard_pdf",
        STANDARD_PDF_ARTIFACT_VERSION,
    )
    if selected is not None:
        return selected
    return _migrate_legacy_local_standard_pdf(db, job)


def _migrate_legacy_local_standard_pdf(
    db: Session,
    job: ImportJob,
) -> ProcessingArtifact | None:
    """Create a v2 reference for one verified legacy local-upload PDF only."""

    paper = db.get(Paper, job.paper_id)
    if paper is None or paper.source_provider != "local_upload":
        return None
    legacy = find_artifact(db, job.id, "standard_pdf", "1")
    if legacy is None:
        return None
    file_rec = db.get(File, legacy.file_id)
    if file_rec is None:
        return None
    inspection = _inspect_pdf_file(file_rec)
    if legacy.checksum != inspection.sha256:
        raise ImportStageError("STANDARD_ARTIFACT_MISMATCH", "标准 PDF 产物校验失败")
    return get_or_create_artifact(
        db,
        job.id,
        "standard_pdf",
        STANDARD_PDF_ARTIFACT_VERSION,
        file_id=file_rec.id,
        stage=ImportJobStage.preparing_pdf,
        checksum=inspection.sha256,
        artifact_metadata={
            "mime_type": file_rec.mime_type,
            "size_bytes": inspection.size_bytes,
            "page_count": inspection.page_count,
            "migrated_from": {
                "artifact_id": str(legacy.id),
                "artifact_version": legacy.artifact_version,
            },
        },
    )


def _has_complete_zjw_render_assets(artifact: ProcessingArtifact) -> bool:
    metadata = artifact.artifact_metadata
    if (
        artifact.artifact_version != STANDARD_PDF_ARTIFACT_VERSION
        or not isinstance(metadata, dict)
    ):
        return False
    assets = metadata.get("zjw_render_assets")
    return (
        isinstance(assets, dict)
        and assets.get("mode") == "data_uri"
        and assets.get("missing_count") == 0
        and isinstance(assets.get("inlined_count"), int)
        and assets["inlined_count"] >= 0
        and isinstance(assets.get("render_byte_size"), int)
        and assets["render_byte_size"] >= 0
        and isinstance(assets.get("assets"), list)
    )


def _mark_external_started(db: Session, attempt: _Attempt, batch_id: str) -> None:
    job = db.get(ImportJob, attempt.job_id, with_for_update=True)
    if job is None:
        db.rollback()
        raise ImportStageError("IMPORT_JOB_NOT_FOUND", "导入任务不存在", retryable=False)
    db.refresh(job)
    state = dict((job.stage_states or {}).get("mineru") or {})
    evidence = list(state.get("external_calls") or [])
    evidence.append(
        {
            "attempt_token": attempt.token,
            "mineru_batch_id": batch_id,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    state.update(
        {
            "external_call_started": True,
            "batch_id": batch_id,
            "mineru_batch_id": batch_id,
            "external_calls": evidence,
        }
    )
    states = dict(job.stage_states or {})
    states["mineru"] = state
    job.stage_states = states
    _audit(db, job, "import.mineru_submitted", evidence={"batch_id": batch_id})
    db.commit()
    db.refresh(job)
    _assert_current(job, attempt)


def _ordered_mineru_markdown(payload: bytes) -> bytes:
    """MinerU 落盘前按题块标记的 order 恢复 Markdown 顺序。"""

    try:
        markdown = payload.decode("utf-8")
    except UnicodeDecodeError:
        return payload
    return reorder_markdown_by_marker_order(markdown).encode("utf-8")



def _publish(
    db: Session,
    attempt: _Attempt,
    result: MinerUResult,
    quality: dict,
    created_assets: list[_StagedAsset],
) -> ProcessingArtifact:
    job = db.get(ImportJob, attempt.job_id, with_for_update=True)
    _assert_current(job, attempt)
    if job.cancel_requested:
        raise _local_error("MINERU_CANCELLED", "MinerU 阶段已取消")
    assert result.markdown_path and result.content_list_path
    artifacts = [
        _persist_bytes(
            db,
            job,
            created_assets,
            _ordered_mineru_markdown(result.markdown_path.read_bytes()),
            suffix=".md",
            artifact_type="mineru_markdown",
            artifact_version=attempt.version,
            filename="mineru.md",
            mime_type="text/markdown; charset=utf-8",
            file_type="mineru_markdown",
            metadata={
                "quality": quality,
                "batch_id": result.batch_id,
                "standard_pdf": _standard_pdf_reference(attempt),
            },
        ),
        _persist_bytes(
            db,
            job,
            created_assets,
            result.content_list_path.read_bytes(),
            suffix=".json",
            artifact_type="mineru_content_list",
            artifact_version=attempt.version,
            filename="content_list.json",
            mime_type="application/json",
            file_type="mineru_content_list",
            metadata={"batch_id": result.batch_id},
        ),
    ]
    image_artifact_ids: list[str] = []
    if result.asset_dir:
        for image in sorted(path for path in result.asset_dir.rglob("*") if path.is_file()):
            if image in {result.markdown_path, result.content_list_path} or image.suffix.lower() == ".json":
                continue
            relative = image.relative_to(result.asset_dir).as_posix()
            artifact = _persist_bytes(
                db,
                job,
                created_assets,
                image.read_bytes(),
                suffix=image.suffix.lower() or ".bin",
                artifact_type="mineru_image",
                artifact_version=f"{attempt.version}:{hashlib.sha256(relative.encode()).hexdigest()[:16]}",
                filename=image.name,
                mime_type=_image_mime(image),
                file_type="mineru_image",
                metadata={"relative_path": relative, "batch_id": result.batch_id},
            )
            image_artifact_ids.append(str(artifact.id))
    markdown_artifact, content_artifact = artifacts
    raw_json_artifact_ids: list[str] = []
    for raw_path, relative, content in _raw_json_files(result):
        artifact = _persist_bytes(
            db,
            job,
            created_assets,
            content,
            suffix=".json",
            artifact_type="mineru_raw_json",
            artifact_version=(
                f"{attempt.version}:{hashlib.sha256(relative.encode()).hexdigest()[:16]}"
            ),
            filename=raw_path.name,
            mime_type="application/json",
            file_type="mineru_raw_json",
            metadata={"relative_path": relative, "batch_id": result.batch_id},
        )
        raw_json_artifact_ids.append(str(artifact.id))
    now = datetime.now(timezone.utc)
    state = dict((job.stage_states or {}).get("mineru") or {})
    state.update(
        {
            "status": "succeeded",
            "progress": 1.0,
            "finished_at": now.isoformat(),
            "request_id": result.request_id,
            "batch_id": result.batch_id,
            "quality": quality,
            "artifact_ids": {
                "markdown": str(markdown_artifact.id),
                "content_list": str(content_artifact.id),
                "images": image_artifact_ids,
                "raw_json": raw_json_artifact_ids,
            },
            "error": None,
        }
    )
    states = dict(job.stage_states or {})
    states["mineru"] = state
    outputs = dict(job.stage_outputs or {})
    outputs["mineru"] = state["artifact_ids"]
    job.stage_states = states
    job.stage_outputs = outputs
    job.status = ImportJobStatus.running
    job.current_stage = ImportJobStage.splitting
    job.progress = max(job.progress, MINERU_PROGRESS)
    job.finished_at = None
    job.error_code = None
    job.error_detail = None
    _audit(
        db,
        job,
        "import.mineru_succeeded",
        evidence={"batch_id": result.batch_id, "quality": quality},
    )
    try:
        db.commit()
    except Exception:
        _rollback_and_cleanup_created_assets(db, created_assets)
        created_assets.clear()
        raise _local_error("MINERU_COMMIT_FAILED", "MinerU 产物提交失败")
    created_assets.clear()
    return markdown_artifact


def _persist_bytes(
    db: Session,
    job: ImportJob,
    created_assets: list[_StagedAsset],
    content: bytes,
    *,
    suffix: str,
    artifact_type: str,
    artifact_version: str,
    filename: str,
    mime_type: str,
    file_type: str,
    metadata: dict,
) -> ProcessingArtifact:
    asset = _new_asset(suffix)
    file_fd = _open_staging_readwrite(asset.staging_name)
    open_asset: _OpenStagedAsset | None = None
    try:
        _write_chunk(file_fd, content)
        os.fsync(file_fd)
        identity = os.fstat(file_fd)
        open_asset = _OpenStagedAsset(asset, file_fd, identity.st_dev, identity.st_ino)
        _promote_open_asset(open_asset)
        created_assets.append(asset)
        digest = hashlib.sha256(content).hexdigest()
        file_rec = File(
            storage_key=asset.storage_key,
            original_filename=sanitize_filename(filename),
            mime_type=mime_type,
            size_bytes=len(content),
            sha256=digest,
            file_type=file_type,
        )
        db.add(file_rec)
        db.flush()
        artifact = get_or_create_artifact(
            db,
            job.id,
            artifact_type,
            artifact_version,
            file_id=file_rec.id,
            stage=ImportJobStage.mineru,
            checksum=digest,
            artifact_metadata=metadata,
        )
        if artifact.file_id != file_rec.id:
            db.delete(file_rec)
            db.flush()
            _cleanup_asset(asset)
            created_assets.remove(asset)
        return artifact
    except Exception:
        if asset not in created_assets:
            _cleanup_asset(asset)
        raise
    finally:
        os.close(file_fd)


def _raw_json_files(result: MinerUResult) -> list[tuple[Path, str, bytes]]:
    if result.asset_dir is None:
        raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 原始 JSON 缺少产物根目录")
    root = result.asset_dir.resolve()
    files: list[tuple[Path, str, bytes]] = []
    for path in result.raw_json_paths:
        try:
            resolved = path.resolve(strict=True)
            relative = resolved.relative_to(root).as_posix()
            if path.is_symlink() or not path.is_file() or path.suffix.lower() != ".json":
                raise ValueError("invalid raw json file")
            size = path.stat().st_size
            if size > MAX_RAW_JSON_BYTES:
                raise ValueError("raw json too large")
            content = path.read_bytes()
            json.loads(content.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise _local_error(
                "MINERU_OUTPUT_INCOMPLETE", "MinerU 原始 JSON 产物无效"
            ) from exc
        files.append((path, relative, content))
    return files


def _standard_file(db: Session, artifact_id: uuid.UUID) -> File:
    artifact = db.get(ProcessingArtifact, artifact_id)
    if artifact is None or artifact.artifact_type != "standard_pdf":
        raise ImportStageError("STANDARD_FILE_MISSING", "当前任务标准 PDF 引用失效", retryable=False)
    file_rec = db.get(File, artifact.file_id)
    if file_rec is None:
        raise ImportStageError("STANDARD_FILE_MISSING", "当前任务标准 PDF 引用失效", retryable=False)
    _inspect_pdf_file(file_rec)
    db.commit()
    return file_rec


def _validate_existing_artifact(db: Session, artifact: ProcessingArtifact) -> None:
    file_rec = db.get(File, artifact.file_id)
    if file_rec is None or file_rec.sha256 != artifact.checksum:
        raise _local_error("MINERU_OUTPUT_INCOMPLETE", "已有 MinerU 产物引用失效")
    fd = _open_file_record(file_rec)
    try:
        digest = hashlib.sha256()
        while chunk := os.read(fd, 1024 * 1024):
            digest.update(chunk)
    finally:
        os.close(fd)
    if digest.hexdigest() != file_rec.sha256:
        raise _local_error("MINERU_OUTPUT_INCOMPLETE", "已有 MinerU 产物损坏")


def _assert_current(job: ImportJob | None, attempt: _Attempt) -> None:
    state = dict((job.stage_states or {}).get("mineru") or {}) if job else {}
    if job is None or state.get("attempt_token") != attempt.token:
        raise _local_error("MINERU_ATTEMPT_STALE", "MinerU 尝试已失效")
    if job.cancel_requested:
        raise _local_error("MINERU_CANCELLED", "MinerU 阶段已取消")


def _cancelled(db: Session, attempt: _Attempt) -> bool:
    db.rollback()
    job = db.get(ImportJob, attempt.job_id)
    state = dict((job.stage_states or {}).get("mineru") or {}) if job else {}
    cancelled = job is None or job.cancel_requested or state.get("attempt_token") != attempt.token
    db.rollback()
    return cancelled


def _fail_if_current(db: Session, attempt: _Attempt, error: ImportStageError) -> None:
    db.rollback()
    job = db.get(ImportJob, attempt.job_id, with_for_update=True)
    state = dict((job.stage_states or {}).get("mineru") or {}) if job else {}
    if job is None or state.get("attempt_token") != attempt.token:
        db.rollback()
        return
    _mark_failed(db, job, error)
    db.commit()


def _fail_claim(db: Session, job_id: uuid.UUID, error: ImportStageError) -> None:
    db.rollback()
    job = db.get(ImportJob, job_id, with_for_update=True)
    if job is None:
        db.rollback()
        return
    _mark_failed(db, job, error)
    db.commit()


def _mark_failed(db: Session, job: ImportJob, error: ImportStageError) -> None:
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    state = dict(states.get("mineru") or {})
    state.update(
        {
            "status": "failed",
            "finished_at": now.isoformat(),
            "error": {"code": error.code, "message": error.safe_message, "retryable": error.retryable},
        }
    )
    states["mineru"] = state
    job.stage_states = states
    job.status = ImportJobStatus.cancelled if error.code == "MINERU_CANCELLED" else ImportJobStatus.failed
    job.current_stage = ImportJobStage.mineru
    job.finished_at = now
    job.error_code = error.code
    job.error_detail = {"message": error.safe_message, "retryable": error.retryable}
    _audit(db, job, "import.mineru_cancelled" if error.code == "MINERU_CANCELLED" else "import.mineru_failed", reason=error.code, evidence={"retryable": error.retryable})
    db.flush()


def _audit(db: Session, job: ImportJob, action: str, *, reason=None, evidence=None) -> None:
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


def _run_async(awaitable):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)
    raise ImportStageError("ASYNC_CONTEXT_UNSUPPORTED", "同步 MinerU 阶段不能在事件循环中调用", retryable=False)


def _image_mime(path: Path) -> str:
    return {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(path.suffix.lower(), "application/octet-stream")


def _lease_expired(state: dict) -> bool:
    raw = state.get("attempt_expires_at")
    if not isinstance(raw, str):
        return True
    try:
        expires_at = datetime.fromisoformat(raw)
        if expires_at.tzinfo is None:
            return True
        return expires_at <= datetime.now(timezone.utc)
    except (TypeError, ValueError):
        return True


def _local_error(code: str, message: str) -> ImportStageError:
    return ImportStageError(code, message, retryable=False)


def _localize_error(error: ImportStageError) -> ImportStageError:
    if not error.retryable:
        return error
    return _local_error(error.code, error.safe_message)
