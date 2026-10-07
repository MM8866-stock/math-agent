"""Question figure previews remain authenticated and scoped to the question."""

import hashlib
import uuid

from sqlalchemy import select

from app.config import settings
from app.models import (
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    ProcessingArtifact,
    Question,
    QuestionFigureReference,
    QuestionQuality,
    QuestionType,
)


async def test_question_figure_requires_reference_and_serves_image(
    client,
    db_session,
    tmp_path,
    monkeypatch,
):
    """校验题图需先有引用才可取图，未引用时返回 404。"""
    storage_root = tmp_path / "storage"
    monkeypatch.setattr(settings, "STORAGE_ROOT", storage_root)
    content = b"\x89PNG\r\n\x1a\nfixture"
    digest = hashlib.sha256(content).hexdigest()
    batch = ImportBatch(created_by=uuid.uuid4(), source="local_upload", input_payload={})
    paper = Paper(paper_title="题图试卷", source_provider="local_upload")
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
    )
    file_record = File(
        storage_key="artifacts/figure.png",
        original_filename="figure.png",
        mime_type="image/png",
        size_bytes=len(content),
        sha256=digest,
        file_type="artifact",
    )
    db_session.add_all([job, file_record])
    await db_session.flush()
    artifact = ProcessingArtifact(
        import_job_id=job.id,
        file_id=file_record.id,
        stage=ImportJobStage.mineru,
        artifact_type="mineru_image",
        artifact_version="1:image:1",
        checksum=digest,
    )
    db_session.add(artifact)
    await db_session.flush()
    question = Question(
        question_type=QuestionType.subjective,
        stem_text="含题图的问题",
        content_fingerprint="f" * 64,
        quality_status=QuestionQuality.active,
        figures=[{"path": "images/figure.png", "artifact_id": str(artifact.id)}],
    )
    unrelated = Question(
        question_type=QuestionType.subjective,
        stem_text="另一道题",
        content_fingerprint="e" * 64,
        quality_status=QuestionQuality.active,
        figures=[{"path": "forged.png", "artifact_id": str(artifact.id)}],
    )
    db_session.add_all([question, unrelated])
    await db_session.flush()
    db_session.add(
        QuestionFigureReference(
            question_id=question.id,
            position=0,
            artifact_id=artifact.id,
            path="images/figure.png",
        )
    )
    await db_session.commit()
    question_id = question.id
    unrelated_id = unrelated.id
    artifact_id = artifact.id
    file_id = file_record.id
    path = storage_root / file_record.storage_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)

    served = await client.get(
        f"/api/v1/questions/{str(question_id).upper()}/figures/"
        f"{str(artifact_id).upper()}"
    )
    denied = await client.get(
        f"/api/v1/questions/{str(unrelated_id).upper()}/figures/"
        f"{str(artifact_id).upper()}"
    )

    assert served.status_code == 200
    assert served.headers["content-type"].startswith("image/png")
    assert served.content == content
    assert denied.status_code == 404
    assert await db_session.scalar(select(File.id).where(File.id == file_id))
