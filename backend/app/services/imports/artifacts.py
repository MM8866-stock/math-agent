"""导入阶段不可变产物的幂等持久化。"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import ImportJobStage, ProcessingArtifact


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
