"""Same review authorization, verified source offsets, no arbitrary asset reads."""

import uuid

import pytest

from app.config import settings
from app.models import Paper, File
from tests.test_review_api import _make_candidate
from tests.test_candidate_split_stage import _add_artifact

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("clean_business_tables")]


async def seed(db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    paper, job, candidate = await _make_candidate(db, with_embedding=False)
    source = "😀title\n1. body\nAns1: x\n"
    artifact = await db.run_sync(
        lambda session: _add_artifact(
            session, tmp_path, job.id, "mineru_markdown", source.encode(), ".md"
        )
    )
    candidate.split_evidence = {
        "strategy": "llm",
        "source_artifact_id": str(artifact.id),
        "source_sha256": artifact.checksum,
        "excluded_ranges": [
            {"start": 0, "end": 7, "reason": "header"},
            {"start": 10, "end": 14, "reason": "unclassified"},
        ],
        "unmatched_answer_ranges": [{"start": 14, "end": 22, "question_no": "1"}],
    }
    await db.commit()
    return paper.id, job.id, candidate.id, artifact.id


async def test_source_evidence_uses_python_offsets_and_paginated_verified_artifact(
    client, db_session, tmp_path, monkeypatch
):
    _paper, _job, candidate, _artifact = await seed(db_session, tmp_path, monkeypatch)
    result = await client.get(
        f"/api/v1/question-candidates/{candidate}/split-evidence?kind=excluded&page_size=1"
    )
    assert result.status_code == 200
    assert result.json() == {
        "items": [{"start": 0, "end": 7, "reason": "header", "text": "😀title\n"}],
        "total": 2,
        "page": 1,
        "page_size": 1,
    }
    assert "storage" not in result.text
    assert (
        await client.get(
            f"/api/v1/question-candidates/{candidate}/split-evidence?kind=unknown"
        )
    ).status_code == 422
    assert (
        await client.get(
            f"/api/v1/question-candidates/{candidate}/split-evidence?page_size=1000"
        )
    ).status_code == 422


async def test_noncurrent_candidate_cannot_read_source_evidence(
    client, db_session, tmp_path, monkeypatch
):
    paper_id, _job, candidate, _artifact = await seed(db_session, tmp_path, monkeypatch)
    paper = await db_session.get(Paper, paper_id)
    paper.current_result_job_id = None
    await db_session.commit()
    result = await client.get(f"/api/v1/question-candidates/{candidate}/split-evidence")
    assert result.status_code == 404


async def test_wrong_owner_or_changed_source_is_never_returned(
    client, db_session, tmp_path, monkeypatch
):
    from app.models import QuestionCandidate, ProcessingArtifact

    _paper, _job, candidate_id, artifact_id = await seed(
        db_session, tmp_path, monkeypatch
    )
    artifact = await db_session.get(ProcessingArtifact, artifact_id)
    file = await db_session.get(File, artifact.file_id)
    (tmp_path / file.storage_key).write_bytes(b"private tampered source")
    result = await client.get(
        f"/api/v1/question-candidates/{candidate_id}/split-evidence"
    )
    assert result.status_code == 409
    assert "private tampered source" not in result.text
    candidate = await db_session.get(QuestionCandidate, candidate_id)
    candidate.split_evidence = {
        **candidate.split_evidence,
        "source_artifact_id": str(uuid.uuid4()),
    }
    await db_session.commit()
    assert (
        await client.get(f"/api/v1/question-candidates/{candidate_id}/split-evidence")
    ).status_code == 404


async def test_candidate_figure_requires_current_candidate_and_exact_reference(
    client, db_session, tmp_path, monkeypatch
):
    from app.models import QuestionCandidate

    _paper, job_id, candidate_id, _artifact = await seed(
        db_session, tmp_path, monkeypatch
    )
    png = b"\x89PNG\r\n\x1a\nfixture"
    artifact = await db_session.run_sync(
        lambda session: _add_artifact(
            session,
            tmp_path,
            job_id,
            "mineru_image",
            png,
            ".png",
            version="mineru-v1:image",
            artifact_metadata={"relative_path": "images/a.png"},
        )
    )
    file = await db_session.get(File, artifact.file_id)
    file.mime_type = "image/png"
    candidate = await db_session.get(QuestionCandidate, candidate_id)
    candidate.figures = [{"path": "images/a.png", "artifact_id": str(artifact.id)}]
    await db_session.commit()
    result = await client.get(
        f"/api/v1/question-candidates/{candidate_id}/figures/{artifact.id}"
    )
    assert result.status_code == 200
    assert result.content == png
    assert result.headers["x-content-type-options"] == "nosniff"
    assert (
        await client.get(
            f"/api/v1/question-candidates/{candidate_id}/figures/{uuid.uuid4()}"
        )
    ).status_code == 404


async def test_split_evidence_and_figures_reject_anonymous_readers(
    unauthenticated_client, db_session, tmp_path, monkeypatch
):
    _paper, _job, candidate_id, artifact_id = await seed(
        db_session, tmp_path, monkeypatch
    )
    for suffix in ("split-evidence", f"figures/{artifact_id}"):
        response = await unauthenticated_client.get(
            f"/api/v1/question-candidates/{candidate_id}/{suffix}"
        )
        assert response.status_code == 401


async def test_candidate_cannot_redirect_evidence_to_another_jobs_artifact(
    client, db_session, tmp_path, monkeypatch
):
    from app.models import ProcessingArtifact, QuestionCandidate

    _paper, _job, first_id, _artifact = await seed(db_session, tmp_path, monkeypatch)
    _paper2, _job2, _second_id, second_artifact_id = await seed(
        db_session, tmp_path, monkeypatch
    )
    other = await db_session.get(ProcessingArtifact, second_artifact_id)
    first = await db_session.get(QuestionCandidate, first_id)
    first.split_evidence = {
        **first.split_evidence,
        "source_artifact_id": str(other.id),
        "source_sha256": other.checksum,
    }
    await db_session.commit()
    response = await client.get(
        f"/api/v1/question-candidates/{first_id}/split-evidence"
    )
    assert response.status_code == 404
