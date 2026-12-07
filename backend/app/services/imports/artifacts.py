"""导入阶段不可变产物的幂等持久化。"""

from __future__ import annotations

import uuid
import hashlib
import json

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import ImportJobStage, ProcessingArtifact


def store_split_checkpoint(payload):
    """Write bounded validated boundaries using the immutable upload protocol.

    Files written before a fenced/failed DB commit are deliberate orphans for
    the grace-period reconciler. Never overwrite another window's result.
    """
    from app.services.imports.files import (
        StoredUpload, _open_staging_file, _write_chunk, _sync_and_close,
        _promote_staging_file,
    )

    content = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if len(content) > 2 * 1024 * 1024:
        raise ValueError("split checkpoint exceeds bounded size")
    identity = uuid.uuid4()
    final = f"{identity}.split.json"
    staging = f".{final}.staging"
    fd = _open_staging_file(staging)
    try:
        _write_chunk(fd, content)
    finally:
        _sync_and_close(fd)
    _promote_staging_file(staging, final)
    return StoredUpload(storage_key=f"uploads/{final}", staging_name=staging, final_name=final,
        original_filename="split-checkpoint.json", mime_type="application/json",
        size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest())


def store_binary_asset(
    content: bytes,
    *,
    suffix: str,
    filename: str,
    mime_type: str,
    max_bytes: int,
):
    """按暂存、校验、提升的顺序写入不可变产物。"""

    if suffix not in {".pdf", ".png", ".json", ".html"} or len(content) > max_bytes:
        raise ValueError("generated import asset is outside the allowed bounds")
    from app.services.imports.files import (
        StoredUpload,
        _open_staging_file,
        _promote_staging_file,
        _sync_and_close,
        _write_chunk,
    )
    from app.utils.security import sanitize_filename

    identity = uuid.uuid4()
    final = f"{identity}{suffix}"
    staging = f".{final}.staging"
    file_fd = _open_staging_file(staging)
    try:
        _write_chunk(file_fd, content)
    finally:
        _sync_and_close(file_fd)
    _promote_staging_file(staging, final)
    return StoredUpload(
        storage_key=f"uploads/{final}",
        staging_name=staging,
        final_name=final,
        original_filename=sanitize_filename(filename),
        mime_type=mime_type,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )


def get_or_create_artifact(
    db: Session,
    job_id: uuid.UUID,
    artifact_type: str,
    version: str,
    *,
    file_id: uuid.UUID | None = None,
    stage: ImportJobStage = ImportJobStage.preparing_pdf,
    checksum: str | None = None,
    artifact_metadata: dict | None = None,
) -> ProcessingArtifact:
    """按任务、类型和版本返回唯一产物，并安全处理并发唯一冲突。"""

    existing = _find_artifact(db, job_id, artifact_type, version)
    if existing is not None:
        return existing
    if file_id is None:
        raise ValueError("file_id is required when creating an artifact")

    artifact = ProcessingArtifact(
        import_job_id=job_id,
        file_id=file_id,
        stage=stage,
        artifact_type=artifact_type,
        artifact_version=version,
        checksum=checksum,
        artifact_metadata=artifact_metadata,
    )
    try:
        with db.begin_nested():
            db.add(artifact)
            db.flush()
        return artifact
    except IntegrityError:
        winner = _find_artifact(db, job_id, artifact_type, version)
        if winner is None:
            raise
        return winner


def find_artifact(
    db: Session,
    job_id: uuid.UUID,
    artifact_type: str,
    version: str,
) -> ProcessingArtifact | None:
    """读取指定任务版本的产物。"""

    return _find_artifact(db, job_id, artifact_type, version)


def _find_artifact(
    db: Session,
    job_id: uuid.UUID,
    artifact_type: str,
    version: str,
) -> ProcessingArtifact | None:
    return db.scalar(
        select(ProcessingArtifact).where(
            ProcessingArtifact.import_job_id == job_id,
            ProcessingArtifact.artifact_type == artifact_type,
            ProcessingArtifact.artifact_version == version,
        )
    )
