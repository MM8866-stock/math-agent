"""把当前任务的标准 PDF 转换为通过质量门禁的 MinerU 产物。"""

from __future__ import annotations

from app.services.imports.worker_leases import attempt_owner

import asyncio
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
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
from app.services.imports.mineru_snapshot import (
    MINERU_CONTRACT,
    frozen_mineru_limits,
    mineru_fingerprint,
    require_mineru_snapshot,
)
from app.services.imports.recognition import (
    PIPELINE_LEGACY,
    PIPELINE_MINERU_REGION,
    pipeline_version,
    stage_after_mineru,
)
from app.utils.errors import BusinessError
from app.services.zjw.paper_rule_splitter import reorder_markdown_by_marker_order
from app.services.imports.stages.prepare_pdf import (
    ImportStageError,
    ImportStageSuperseded,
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
# layout.json 可能只给裸图片文件名（MinerU 3.4.4/hybrid 实测如此），而实际文件解在
# images/ 这类目录里；content_list 则给 "images/<name>"。两种形状都要能解析，解析不到
# 仍然显式失败，不静默丢图。目录名与下载端的资产目录白名单保持一致。
LAYOUT_ASSET_DIRECTORIES = ("images", "page_images", "pages")


def _fd_content_factory(file_fd: int):
    """Create a fresh offset-zero async stream for every upload retry."""

    async def chunks():
        for chunk in iter_fd_chunks(file_fd):
            yield chunk

    return chunks


def reusable_mineru_batch(state: dict | None, *, fingerprint: str | None, checksum: str | None) -> str | None:
    """同指纹且源 PDF 未变时，返回可继续轮询的批次；否则不复用。"""

    if not isinstance(state, dict):
        return None
    batch = state.get("batch_id") or state.get("mineru_batch_id")
    if not isinstance(batch, str) or not batch.strip():
        return None
    if state.get("standard_pdf_checksum") != checksum:
        return None
    stored = state.get("mineru_fingerprint")
    if fingerprint is None:
        return None if stored else batch
    return batch if stored == fingerprint else None


def mineru_output_conflict(state: dict | None, *, fingerprint: str | None, checksum: str | None) -> bool:
    """已有批次或成功产物与当前源/指纹不一致时，禁止复用或静默重传。"""

    if not isinstance(state, dict) or fingerprint is None:
        return False
    batch = state.get("batch_id") or state.get("mineru_batch_id")
    has_batch = isinstance(batch, str) and bool(batch.strip())
    succeeded = state.get("status") == "succeeded"
    if not has_batch and not succeeded:
        return False
    return state.get("mineru_fingerprint") != fingerprint or state.get("standard_pdf_checksum") != checksum


def validate_region_mineru_output(result: MinerUResult, *, pdf_page_count: int) -> dict:
    """新流程只校验版面结构、页映射和资产，不用 Markdown 题干或公式质量挡下。"""

    asset_dir = result.asset_dir
    if asset_dir is None or not asset_dir.is_dir():
        raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 输出缺少产物目录")
    _reject_symlinks(asset_dir)
    markdown = _one_named_file(asset_dir, "full.md")
    content_list = _select_content_list(asset_dir)
    layout = asset_dir / "layout.json"
    if layout.parent != asset_dir or layout.is_symlink() or not layout.is_file():
        raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 输出缺少根目录 layout.json")
    _read_text(markdown)
    content = _read_json(content_list)
    if not isinstance(content, list):
        raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU content list 不是数组")
    payload = _read_json(layout)
    pages = _validated_layout_pages(payload, pdf_page_count=pdf_page_count)
    image_count = _validate_layout_assets(asset_dir, pages)
    return {
        "contract": MINERU_CONTRACT,
        "parser_version": payload.get("_version_name"),
        "parser_backend": payload.get("_backend"),
        "pdf_pages": pdf_page_count,
        "layout_pages": len(pages),
        "para_block_count": sum(len(page["para_blocks"]) for page in pages),
        "discarded_block_count": sum(len(page["discarded_blocks"]) for page in pages),
        "image_count": image_count,
        "layout_file": "layout.json",
        "content_list_file": content_list.relative_to(asset_dir).as_posix(),
        "markdown_file": markdown.relative_to(asset_dir).as_posix(),
        "layout_sha256": hashlib.sha256(layout.read_bytes()).hexdigest(),
        "text_quality_gate": "not_applied",
    }


def _validated_layout_pages(payload: object, *, pdf_page_count: int) -> list[dict]:
    if not isinstance(payload, dict):
        raise _local_error("MINERU_CONTRACT_UNSUPPORTED", "MinerU layout.json 不是对象")
    if payload.get("_version_name") != "3.4.4" or payload.get("_backend") not in ("hybrid", "vlm"):
        raise _local_error(
            "MINERU_CONTRACT_UNSUPPORTED", "MinerU 版面契约不是 3.4.4/hybrid 或 3.4.4/vlm，未猜测坐标"
        )
    pages = payload.get("pdf_info")
    if not isinstance(pages, list) or pdf_page_count < 1 or len(pages) != pdf_page_count:
        raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 页面数量与标准 PDF 不一致")
    checked: list[dict] = []
    for index, page in enumerate(pages):
        if not isinstance(page, dict):
            raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU page_idx 不是连续的 0 基页码")
        page_idx = page.get("page_idx")
        if isinstance(page_idx, bool) or page_idx != index:
            raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU page_idx 不是连续的 0 基页码")
        size = page.get("page_size")
        if (
            not isinstance(size, list)
            or len(size) != 2
            or any(isinstance(item, bool) or not isinstance(item, (int, float)) or item <= 0 for item in size)
        ):
            raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU page_size 无效")
        if not isinstance(page.get("para_blocks"), list) or not isinstance(page.get("discarded_blocks"), list):
            raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 页面缺少 para_blocks 或 discarded_blocks")
        checked.append(page)
    return checked


def _validate_layout_assets(asset_dir: Path, pages: list[dict]) -> int:
    count = 0
    for reference in _image_references(pages):
        _safe_asset(asset_dir, reference)
        count += 1
    return count


def _image_references(value: object) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"image_path", "img_path"} and isinstance(item, str) and item.strip():
                found.append(item)
            else:
                found.extend(_image_references(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_image_references(item))
    return found


def _asset_candidates(asset_dir: Path, relative: PurePosixPath) -> tuple[Path, ...]:
    """按 MinerU 实际产物形状列出候选路径。

    layout.json（3.4.4/hybrid 实测）里的 image_path 只有裸文件名，图片实际解在
    images/ 下；同一批产物的 content_list 给的是 "images/<name>"。只按相对解包根目录
    解析会让前者全部落空，于是整批产物被判成不完整。这里按「先按原样、再按已知资产
    目录」的顺序找，找不到仍然显式失败。
    """

    candidates = [asset_dir.joinpath(*relative.parts)]
    if len(relative.parts) == 1:
        candidates.extend(
            asset_dir / directory / relative.name
            for directory in LAYOUT_ASSET_DIRECTORIES
        )
    return tuple(candidates)


def _safe_asset(asset_dir: Path, reference: str) -> None:
    relative = PurePosixPath(reference.strip())
    if (
        not reference.strip()
        or "\\" in reference
        or "://" in reference
        or relative.is_absolute()
        or ".." in relative.parts
    ):
        raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 图片引用路径不安全")
    root = asset_dir.resolve()
    found: list[Path] = []
    for candidate in _asset_candidates(asset_dir, relative):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        resolved = candidate.resolve()
        if root != resolved and root not in resolved.parents:
            raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 图片引用越界")
        found.append(resolved)
    if not found:
        raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 图片资产不存在或不是普通文件")
    # 裸文件名可能在多个资产目录下各有一份；内容不同就无法唯一对应，不按目录顺序猜。
    if len({_file_digest(path) for path in found}) > 1:
        raise _local_error("MINERU_OUTPUT_AMBIGUOUS", "MinerU 图片引用对应多个内容不同的文件，未按目录猜测")


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _content_list_rank(name: str) -> int | None:
    if name.endswith("content_list_v2.json"):
        return 1
    if name.endswith("content_list.json"):
        return 0
    return None


def _select_content_list(asset_dir: Path) -> Path:
    """优先根目录 content_list.json，其次 content_list_v2.json。

    根契约之外，同一优先级出现多个文件时直接报歧义，不按文件名猜测。
    """

    for name in ("content_list.json", "content_list_v2.json"):
        path = asset_dir / name
        if path.is_file() and not path.is_symlink():
            return path
    grouped: dict[int, list[Path]] = {0: [], 1: []}
    for dirpath, dirnames, filenames in os.walk(asset_dir):
        dirnames.sort()
        for filename in filenames:
            rank = _content_list_rank(filename)
            if rank is None:
                continue
            path = Path(dirpath) / filename
            if path.is_symlink() or not path.is_file():
                continue
            if path.parent == asset_dir and filename in {"content_list.json", "content_list_v2.json"}:
                continue
            grouped[rank].append(path)
    for rank in (0, 1):
        found = grouped[rank]
        if len(found) > 1:
            raise _local_error(
                "MINERU_OUTPUT_AMBIGUOUS",
                "MinerU content list 存在多个同级候选，未按文件名猜测",
            )
        if len(found) == 1:
            return found[0]
    raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 输出缺少 content list")


def _content_list_metadata(result: MinerUResult) -> dict:
    """记录实际写入的 content list，而不是固定文件名。"""

    metadata: dict[str, str] = {"batch_id": result.batch_id}
    path = result.content_list_path
    root = result.asset_dir
    if path is None:
        return metadata
    if root is not None:
        try:
            metadata["content_list_file"] = path.resolve().relative_to(root.resolve()).as_posix()
            return metadata
        except (OSError, ValueError):
            pass
    metadata["content_list_file"] = path.name
    return metadata


def _one_named_file(asset_dir: Path, name: str) -> Path:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(asset_dir):
        dirnames.sort()
        if name in filenames:
            path = Path(dirpath) / name
            if path.is_symlink() or not path.is_file():
                raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 输出文件不是普通文件")
            found.append(path)
    if len(found) != 1:
        raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 输出文件不唯一或不存在")
    return found[0]


def _reject_symlinks(asset_dir: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(asset_dir):
        for name in [*dirnames, *filenames]:
            if (Path(dirpath) / name).is_symlink():
                raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 输出包含符号链接")


def _read_text(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU Markdown 不可读") from exc
    if not text.strip():
        raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU Markdown 为空")
    return text


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU JSON 产物不可读") from exc


def _pipeline_of(job: ImportJob) -> str:
    try:
        return pipeline_version(job.stage_inputs)
    except BusinessError as exc:
        raise _local_error("PIPELINE_VERSION_UNSUPPORTED", str(exc.message)) from exc


def _count(state: dict, key: str) -> int:
    try:
        return max(0, int(state.get(key) or 0))
    except (TypeError, ValueError):
        return 0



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
    pipeline: str = PIPELINE_LEGACY
    resume_batch_id: str | None = None
    mineru_fingerprint: str | None = None
    mineru_snapshot: dict | None = None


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
    except ImportStageSuperseded:
        raise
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
        if attempt.mineru_snapshot is not None:
            try:
                require_mineru_snapshot(attempt.mineru_snapshot)
            except BusinessError as exc:
                raise _local_error("MINERU_CONFIG_MISMATCH", str(exc.message)) from exc
        if _cancelled(db, attempt):
            raise _local_error("MINERU_CANCELLED", "MinerU 阶段已取消")
        file_rec = _standard_file(db, attempt.standard_artifact_id)
        file_fd = _open_file_record(file_rec)
        try:
            with verified_fd_path(file_fd) as pdf_path:
                if attempt.resume_batch_id:
                    batch_id = attempt.resume_batch_id
                else:
                    if attempt.mineru_snapshot is not None:
                        _reserve_submit_attempt(db, attempt)
                    batch_id = _run_async(
                        remote.submit_file(
                            pdf_path,
                            content_factory=_fd_content_factory(file_fd),
                            cancel_requested=lambda: _cancelled(db, attempt),
                        )
                    )
                    _mark_external_started(db, attempt, batch_id)
                with tempfile.TemporaryDirectory(prefix="mineru-") as temp_dir:
                    if attempt.mineru_snapshot is not None:
                        _mark_poll_started(db, attempt)
                    result = _run_async(
                        remote.poll_result(
                            batch_id,
                            Path(temp_dir) / "result",
                            cancel_requested=lambda: _cancelled(db, attempt),
                        )
                    )
                    if attempt.pipeline == PIPELINE_MINERU_REGION:
                        if result.asset_dir is None:
                            raise _local_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 输出缺少产物目录")
                        result.markdown_path = _one_named_file(result.asset_dir, "full.md")
                        result.content_list_path = _select_content_list(result.asset_dir)
                        layout_path = result.asset_dir / "layout.json"
                        if layout_path not in result.raw_json_paths:
                            result.raw_json_paths = (*result.raw_json_paths, layout_path)
                        quality = validate_region_mineru_output(
                            result, pdf_page_count=attempt.pdf_page_count
                        )
                    else:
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
    pipeline = _pipeline_of(job)
    new_pipeline = pipeline == PIPELINE_MINERU_REGION
    if (
        not new_pipeline
        and markdown
        and content
        and raw_artifacts
        and state.get("status") == "succeeded"
    ):
        _validate_existing_artifact(db, markdown)
        _validate_existing_artifact(db, content)
        for artifact in raw_artifacts:
            _validate_existing_artifact(db, artifact)
        db.commit()
        return markdown
    if state.get("status") == "running" and state.get("attempt_token"):
        if not _lease_expired(state):
            db.commit()
            raise ImportStageSuperseded("MINERU_IN_PROGRESS", "MinerU 阶段仍在处理中", retryable=False)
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
    snapshot = None
    fingerprint = None
    source_checksum = standard.checksum
    if (job.stage_inputs or {}).get("execution_config_schema") == "execution-config-v1":
        try:
            snapshot = require_mineru_snapshot(job.stage_inputs.get("mineru_config"))
        except BusinessError as exc:
            raise _local_error("MINERU_CONFIG_MISMATCH", exc.message) from exc
    if new_pipeline:
        raw_snapshot = (job.stage_inputs or {}).get("mineru_config")
        try:
            snapshot = require_mineru_snapshot(raw_snapshot)
        except BusinessError as exc:
            error = _local_error("MINERU_CONFIG_MISMATCH", str(exc.message))
            _mark_failed(db, job, error)
            db.commit()
            raise error from exc
        if standard.checksum != inspection.sha256:
            error = _local_error("STANDARD_ARTIFACT_MISMATCH", "标准 PDF 与解析指纹不一致，未复用旧产物")
            _mark_failed(db, job, error)
            db.commit()
            raise error
        source_checksum = inspection.sha256
        fingerprint = mineru_fingerprint(source_checksum, snapshot)
        if mineru_output_conflict(state, fingerprint=fingerprint, checksum=source_checksum):
            error = _local_error(
                "MINERU_FINGERPRINT_MISMATCH",
                "标准 PDF 或解析配置与已提交批次不符，未复用旧产物，请显式重新处理",
            )
            _mark_failed(db, job, error)
            db.commit()
            raise error
        if (
            markdown
            and content
            and raw_artifacts
            and state.get("status") == "succeeded"
            and state.get("mineru_fingerprint") == fingerprint
            and state.get("standard_pdf_checksum") == source_checksum
        ):
            _validate_existing_artifact(db, markdown)
            _validate_existing_artifact(db, content)
            for artifact in raw_artifacts:
                _validate_existing_artifact(db, artifact)
            db.commit()
            return markdown
    resume_batch = reusable_mineru_batch(state, fingerprint=fingerprint, checksum=source_checksum)
    submit_count = _count(state, "submit_count")
    poll_count = _count(state, "poll_count")
    submit_attempt_count = 0
    if snapshot is not None:
        submit_attempt_count = _count(state, "submit_attempt_count")
        submit_limit, poll_limit = frozen_mineru_limits(snapshot)
        if resume_batch and poll_count >= poll_limit:
            error = _local_error("MINERU_POLL_BUDGET", "整卷 MinerU 轮询次数已用尽，未重新上传")
            _mark_failed(db, job, error)
            db.commit()
            raise error
        if not resume_batch and submit_attempt_count >= submit_limit:
            error = _local_error("MINERU_SUBMIT_BUDGET", "整卷 MinerU 提交次数已用尽")
            _mark_failed(db, job, error)
            db.commit()
            raise error
    elif resume_batch:
        poll_count += 1
    else:
        submit_count += 1
    token = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    evidence = list(state.get("external_calls") or [])
    if resume_batch:
        evidence.append(
            {
                "attempt_token": token,
                "mineru_batch_id": resume_batch,
                "action": "poll",
                "recorded_at": now.isoformat(),
            }
        )
    states = dict(job.stage_states or {})
    states["mineru"] = {
        "status": "running",
        "progress": 0.0,
        "attempt_owner": attempt_owner(), "attempt_token": token,
        "attempt_expires_at": datetime.fromtimestamp(
            now.timestamp() + ATTEMPT_LEASE_SECONDS, tz=timezone.utc
        ).isoformat(),
        "artifact_version": version,
        "standard_pdf_artifact_id": str(standard.id),
        "standard_pdf_artifact_version": standard.artifact_version,
        "standard_pdf_file_id": str(standard.file_id),
        "standard_pdf_checksum": source_checksum,
        "started_at": now.isoformat(),
        "finished_at": None,
        "external_call_started": bool(resume_batch),
        "batch_id": resume_batch,
        "mineru_batch_id": resume_batch,
        "external_calls": evidence,
        "submit_count": submit_count,
        "poll_count": poll_count,
        "mineru_fingerprint": fingerprint,
        "error": None,
    }
    if snapshot is not None:
        states["mineru"]["submit_attempt_count"] = submit_attempt_count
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
        source_checksum,
        inspection.page_count or 0,
        pipeline,
        resume_batch,
        fingerprint,
        snapshot,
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


def _reserve_submit_attempt(db: Session, attempt: _Attempt) -> None:
    """预占一次上传。配置失败和取消不会进入这里。"""

    job, state = _locked_attempt_state(db, attempt)
    try:
        submit_limit, _poll_limit = frozen_mineru_limits(attempt.mineru_snapshot)
    except BusinessError as exc:
        db.rollback()
        error = _local_error("MINERU_CONFIG_MISMATCH", str(exc.message))
        _fail_if_current(db, attempt, error)
        raise error from exc
    attempts = _count(state, "submit_attempt_count")
    if attempts >= submit_limit:
        db.rollback()
        error = _local_error("MINERU_SUBMIT_BUDGET", "整卷 MinerU 提交次数已用尽")
        _fail_if_current(db, attempt, error)
        raise error
    state["submit_attempt_count"] = attempts + 1
    _store_mineru_state(job, state)
    db.commit()
    db.refresh(job)
    _assert_current(job, attempt)


def _mark_poll_started(db: Session, attempt: _Attempt) -> None:
    """记录一次 poll_result 启动，不是该次调用内部的 HTTP 轮询次数。"""

    job, state = _locked_attempt_state(db, attempt)
    try:
        _submit_limit, poll_limit = frozen_mineru_limits(attempt.mineru_snapshot)
    except BusinessError as exc:
        db.rollback()
        error = _local_error("MINERU_CONFIG_MISMATCH", str(exc.message))
        _fail_if_current(db, attempt, error)
        raise error from exc
    polls = _count(state, "poll_count")
    if polls >= poll_limit:
        db.rollback()
        error = _local_error("MINERU_POLL_BUDGET", "整卷 MinerU 轮询次数已用尽，未重新上传")
        _fail_if_current(db, attempt, error)
        raise error
    state["poll_count"] = polls + 1
    _store_mineru_state(job, state)
    db.commit()
    db.refresh(job)
    _assert_current(job, attempt)


def _locked_attempt_state(db: Session, attempt: _Attempt) -> tuple[ImportJob, dict]:
    job = db.get(ImportJob, attempt.job_id, with_for_update=True)
    if job is None:
        db.rollback()
        raise ImportStageError("IMPORT_JOB_NOT_FOUND", "导入任务不存在", retryable=False)
    db.refresh(job)
    state = dict((job.stage_states or {}).get("mineru") or {})
    if state.get("attempt_token") != attempt.token:
        db.rollback()
        raise _local_error("MINERU_ATTEMPT_STALE", "MinerU 尝试已失效")
    return job, state


def _store_mineru_state(job: ImportJob, state: dict) -> None:
    states = dict(job.stage_states or {})
    states["mineru"] = state
    job.stage_states = states


def _mark_external_started(db: Session, attempt: _Attempt, batch_id: str) -> None:
    job = db.get(ImportJob, attempt.job_id, with_for_update=True)
    if job is None:
        db.rollback()
        raise ImportStageError("IMPORT_JOB_NOT_FOUND", "导入任务不存在", retryable=False)
    db.refresh(job)
    state = dict((job.stage_states or {}).get("mineru") or {})
    if state.get("attempt_token") != attempt.token:
        db.rollback()
        raise _local_error("MINERU_ATTEMPT_STALE", "MinerU 尝试已失效")
    evidence = list(state.get("external_calls") or [])
    evidence.append(
        {
            "attempt_token": attempt.token,
            "mineru_batch_id": batch_id,
            "action": "submit",
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    counted = {
        "external_call_started": True,
        "batch_id": batch_id,
        "mineru_batch_id": batch_id,
        "external_calls": evidence,
    }
    if attempt.mineru_snapshot is not None:
        counted["submit_count"] = _count(state, "submit_count") + 1
    else:
        counted["poll_count"] = _count(state, "poll_count") + 1
    state.update(counted)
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
                **(
                    {"mineru_fingerprint": attempt.mineru_fingerprint}
                    if attempt.mineru_fingerprint
                    else {}
                ),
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
            metadata=_content_list_metadata(result),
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
    try:
        job.current_stage = stage_after_mineru(job.stage_inputs)
    except BusinessError as exc:
        raise _local_error("PIPELINE_VERSION_UNSUPPORTED", str(exc.message)) from exc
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
    except Exception as exc:
        _rollback_and_cleanup_created_assets(db, created_assets)
        created_assets.clear()
        raise _local_error("MINERU_COMMIT_FAILED", "MinerU 产物提交失败") from exc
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
    if (job is None or state.get("attempt_token") != attempt.token or job.current_stage is not ImportJobStage.mineru
            or job.cancel_requested and error.code != "MINERU_CANCELLED"):
        db.rollback()
        return
    _mark_failed(db, job, error)
    failure = deepcopy((job.stage_states or {}).get("mineru") or {})
    db.commit()
    error.crop_recovery_failure = failure


def _fail_claim(db: Session, job_id: uuid.UUID, error: ImportStageError) -> None:
    db.rollback()
    job = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
    if (job is None or job.current_stage is not ImportJobStage.mineru
            or job.cancel_requested and error.code != "MINERU_CANCELLED"):
        db.rollback()
        return
    state = (job.stage_states or {}).get("mineru") or {}
    failure = getattr(error, "crop_recovery_failure", None)
    if failure is not None:
        # A classified claim failure was already committed. Never re-fail a newer
        # attempt that happened to raise the same code.
        if job.status is not ImportJobStatus.failed or state != failure:
            db.rollback()
            return
    else:
        _mark_failed(db, job, error)
        failure = deepcopy((job.stage_states or {}).get("mineru") or {})
    db.commit()
    error.crop_recovery_failure = failure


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
    error.crop_recovery_failure = deepcopy(state)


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
