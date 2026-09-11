"""Authenticated, source-bound evidence reads for the existing review workflow."""

import asyncio
import uuid

from sqlalchemy import select

from app.models import File, ImportJob, Paper, ProcessingArtifact, QuestionCandidate
from app.services.imports.stages.split import _read_artifact, _snapshot_artifact
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.utils.errors import BusinessError, ErrorCode


def _missing():
    return BusinessError(
        ErrorCode.RESOURCE_NOT_FOUND, "Candidate source evidence not found"
    )


async def _current_candidate(db, candidate_id):
    candidate = await db.scalar(
        select(QuestionCandidate)
        .join(ImportJob)
        .join(Paper, ImportJob.paper_id == Paper.id)
        .where(
            QuestionCandidate.id == candidate_id,
            Paper.current_result_job_id == ImportJob.id,
        )
    )
    if candidate is None:
        raise _missing()
    return candidate


async def _read_verified(db, artifact, *, maximum):
    try:
        snapshot = await db.run_sync(
            lambda session: _snapshot_artifact(session, artifact)
        )
        if snapshot.size_bytes > maximum:
            raise ValueError
        await db.rollback()
        return await asyncio.to_thread(_read_artifact, snapshot)
    except (ImportStageError, ValueError, OSError):
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT, "Source evidence verification failed"
        ) from None


async def read_split_evidence(db, candidate_id, *, kind, page, page_size):
    candidate = await _current_candidate(db, candidate_id)
    evidence = dict(candidate.split_evidence or {})
    try:
        artifact_id = uuid.UUID(evidence["source_artifact_id"])
    except (ValueError, TypeError, KeyError):
        raise _missing() from None
    artifact = await db.get(ProcessingArtifact, artifact_id)
    if (
        artifact is None
        or artifact.import_job_id != candidate.import_job_id
        or artifact.artifact_type != "mineru_markdown"
        or artifact.checksum != evidence.get("source_sha256")
    ):
        raise _missing()
    ranges = evidence.get(
        "excluded_ranges" if kind == "excluded" else "unmatched_answer_ranges"
    )
    if not isinstance(ranges, list):
        raise _missing()
    raw = await _read_verified(db, artifact, maximum=2 * 1024 * 1024)
    try:
        source = raw.decode("utf-8")
        items = []
        for item in ranges[(page - 1) * page_size : page * page_size]:
            start, end = item["start"], item["end"]
            if (
                type(start) is not int
                or type(end) is not int
                or not 0 <= start < end <= len(source)
            ):
                raise ValueError
            result = {"start": start, "end": end, "text": source[start:end]}
            if kind == "excluded":
                if item.get("reason") not in {
                    "header",
                    "footer",
                    "instruction",
                    "unclassified",
                }:
                    raise ValueError
                result["reason"] = item["reason"]
            else:
                number = item.get("question_no")
                result["question_no"] = (
                    number if isinstance(number, str) and len(number) <= 64 else None
                )
            items.append(result)
    except (ValueError, UnicodeError, KeyError, TypeError):
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT, "Source evidence verification failed"
        ) from None
    return {"items": items, "total": len(ranges), "page": page, "page_size": page_size}


async def read_candidate_figure(db, candidate_id, artifact_id):
    candidate = await _current_candidate(db, candidate_id)
    if not any(
        isinstance(item, dict) and item.get("artifact_id") == str(artifact_id)
        for item in (candidate.figures or [])
    ):
        raise _missing()
    artifact = await db.get(ProcessingArtifact, artifact_id)
    if (
        artifact is None
        or artifact.import_job_id != candidate.import_job_id
        or artifact.artifact_type != "mineru_image"
    ):
        raise _missing()
    file = await db.get(File, artifact.file_id)
    if file is None or file.mime_type not in {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
    }:
        raise _missing()
    mime = file.mime_type
    content = await _read_verified(db, artifact, maximum=20 * 1024 * 1024)
    return content, mime
