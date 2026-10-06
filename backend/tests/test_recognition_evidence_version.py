"""识别证据的版本串必须落在 processing_artifacts.artifact_version 的列长内。

既有 test_recognition_execution.py 把 execution.persist 打了桩，因此真实写入
（File + ProcessingArtifact）从未被覆盖：版本串 `{key}-{name}-{sha256}` 长 76~82
字符，超过 varchar(64)，INSERT 被数据库拒绝后整题识别回滚，任务只报一句
RECOGNITION_REVIEW_FAILED。这里直接跑真实 persist 守住这条路径。
"""

import pytest
from sqlalchemy import select

from app.models import (
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    ProcessingArtifact,
)
from app.services.imports import recognition_execution as execution
from tests.conftest import TestSessionLocal, USER_ID

SHA256 = "2fc4bd680ad8d1029489f13b80b7d139bc8658b48dbf714b01ce838e79c69789"
EVIDENCE_NAMES = (
    "a-raw",
    "b-raw",
    "a-mineru-0",
    "b-mineru-0",
    "compare-raw",
    "recheck-raw",
)
COLUMN_LIMIT = 64


@pytest.mark.parametrize("name", EVIDENCE_NAMES)
def test_artifact_version_fits_column(name):
    version = execution._artifact_version("q0001", name, SHA256)

    assert len(version) <= COLUMN_LIMIT, version
    assert version.startswith(f"q0001-{name}-")
    assert SHA256[:16] in version


def test_artifact_version_falls_back_for_long_keys():
    version = execution._artifact_version("q" * 80, "compare-raw", SHA256)

    assert len(version) == COLUMN_LIMIT


@pytest.mark.asyncio
async def test_persist_writes_every_evidence_name(clean_business_tables):
    async with TestSessionLocal() as db:
        batch = ImportBatch(
            created_by=USER_ID,
            source="zjw",
            input_payload={},
            discovery_status=ImportBatchDiscoveryStatus.completed,
        )
        db.add(batch)
        await db.flush()
        paper = Paper(paper_title="evidence", subject="math", source_provider="zjw")
        db.add(paper)
        await db.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.running,
            current_stage=ImportJobStage.extracting_questions,
            stage_states={},
            stage_inputs={},
            stage_outputs={},
        )
        db.add(job)
        await db.commit()
        job_id = job.id

    for name in EVIDENCE_NAMES:
        async with TestSessionLocal() as db:
            job = await db.get(ImportJob, job_id)
            reference = await db.run_sync(
                lambda session: execution.persist(
                    session, job, "q0001", name, b"{}", ".json"
                )
            )
            assert reference["sha256"]

    async with TestSessionLocal() as db:
        versions = list(
            await db.scalars(
                select(ProcessingArtifact.artifact_version).where(
                    ProcessingArtifact.import_job_id == job_id
                )
            )
        )
    assert len(versions) == len(EVIDENCE_NAMES)
    assert all(len(version) <= COLUMN_LIMIT for version in versions)
