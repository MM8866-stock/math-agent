"""把当前任务已验证的 MinerU 产物规则切分为稳定候选题。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
import re
import uuid

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import (
    AuditEvent,
    CandidateStatus,
    File,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ProcessingArtifact,
    QuestionCandidate,
)
from app.services.imports.artifacts import find_artifact
from app.services.imports.stages.mineru import _lease_expired
from app.services.imports.stages.prepare_pdf import ImportStageError, _open_file_record
from app.services.questions.fingerprint import question_fingerprint
from app.services.questions.normalization import (
    extract_formulas,
    extract_options,
    normalize_question,
)
from app.services.zjw.paper_rule_splitter import StableSplitChunk, split_markdown_candidates


DEFAULT_ARTIFACT_VERSION = "mineru-v1"
ATTEMPT_LEASE_SECONDS = 300
SPLIT_PROGRESS = Decimal("0.5000")


@dataclass(frozen=True)
class _Attempt:
    job_id: uuid.UUID
    token: str
    markdown_artifact_id: uuid.UUID
    content_artifact_id: uuid.UUID
    mineru_quality: dict
    image_artifacts: dict[str, uuid.UUID]


def run_split(
    db: Session,
    job_id: uuid.UUID,
    *,
    version: str = DEFAULT_ARTIFACT_VERSION,
) -> list[QuestionCandidate]:
    """领取切题尝试并以单次事务发布完整候选集合。"""

    try:
        claimed = _claim(db, job_id, version)
    except ImportStageError as error:
        if error.code not in {"SPLIT_IN_PROGRESS", "SPLIT_CANCELLED"}:
            _fail_claim(db, job_id, error)
        raise
    if isinstance(claimed, list):
        return claimed
    attempt = claimed
    try:
        markdown = _read_artifact(db, attempt.markdown_artifact_id).decode("utf-8")
        content_list = json.loads(_read_artifact(db, attempt.content_artifact_id))
        if not isinstance(content_list, list):
            raise ValueError("content-list must be a list")
        chunks = split_markdown_candidates(markdown)
        if not chunks:
            raise _error("SPLIT_EMPTY", "规则切题未生成候选题", retryable=False)
        rows = _build_candidates(attempt, markdown, content_list, chunks)
        return _publish(db, attempt, rows)
    except ImportStageError as error:
        _fail_if_current(db, attempt, error)
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, OSError, ValueError) as exc:
        error = _error("SPLIT_INPUT_INVALID", "切题输入产物无效", retryable=False)
        _fail_if_current(db, attempt, error)
        raise error from exc
    except Exception as exc:
        error = _error("SPLIT_FAILED", "规则切题阶段失败")
        _fail_if_current(db, attempt, error)
        raise error from exc


def _claim(db: Session, job_id: uuid.UUID, version: str) -> _Attempt | list[QuestionCandidate]:
    job = db.get(ImportJob, job_id, with_for_update=True)
    if job is None:
        db.rollback()
        raise _error("IMPORT_JOB_NOT_FOUND", "导入任务不存在", retryable=False)
    state = dict((job.stage_states or {}).get("splitting") or {})
    existing = _candidate_rows(db, job.id)
    if state.get("status") == "succeeded" and existing:
        db.commit()
        return existing
    if state.get("status") == "running" and state.get("attempt_token") and not _lease_expired(state):
        db.commit()
        raise _error("SPLIT_IN_PROGRESS", "规则切题阶段仍在处理中")
    if job.cancel_requested:
        error = _error("SPLIT_CANCELLED", "规则切题阶段已取消")
        _mark_failed(db, job, error)
        db.commit()
        raise error
    mineru_state = dict((job.stage_states or {}).get("mineru") or {})
    if mineru_state.get("status") != "succeeded":
        error = _error("MINERU_OUTPUT_INCOMPLETE", "当前任务缺少已验证 MinerU 产物", retryable=False)
        db.rollback()
        raise error
    markdown = find_artifact(db, job.id, "mineru_markdown", version)
    content = find_artifact(db, job.id, "mineru_content_list", version)
    raw = db.scalar(
        select(ProcessingArtifact).where(
            ProcessingArtifact.import_job_id == job.id,
            ProcessingArtifact.artifact_type == "mineru_raw_json",
            ProcessingArtifact.artifact_version.like(f"{version}:%"),
        )
    )
    if markdown is None or content is None or raw is None:
        error = _error("MINERU_OUTPUT_INCOMPLETE", "当前任务 MinerU 产物不完整", retryable=False)
        db.rollback()
        raise error
    for artifact in (markdown, content, raw):
        _validate_artifact(db, artifact)
    image_artifacts: dict[str, uuid.UUID] = {}
    images = db.scalars(
        select(ProcessingArtifact).where(
            ProcessingArtifact.import_job_id == job.id,
            ProcessingArtifact.artifact_type == "mineru_image",
            ProcessingArtifact.artifact_version.like(f"{version}:%"),
        )
    ).all()
    for artifact in images:
        _validate_artifact(db, artifact)
        relative_path = (artifact.artifact_metadata or {}).get("relative_path")
        if isinstance(relative_path, str) and relative_path:
            image_artifacts[relative_path] = artifact.id
    token = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    states["splitting"] = {
        "status": "running",
        "progress": 0.0,
        "attempt_token": token,
        "attempt_expires_at": datetime.fromtimestamp(now.timestamp() + ATTEMPT_LEASE_SECONDS, tz=timezone.utc).isoformat(),
        "artifact_version": version,
        "started_at": now.isoformat(),
        "finished_at": None,
        "error": None,
    }
    job.stage_states = states
    job.status = ImportJobStatus.running
    job.current_stage = ImportJobStage.splitting
    job.finished_at = None
    job.error_code = None
    job.error_detail = None
    _audit(db, job, "import.split_started")
    db.commit()
    return _Attempt(
        job.id,
        token,
        markdown.id,
        content.id,
        dict(mineru_state.get("quality") or {}),
        image_artifacts,
    )


def _build_candidates(
    attempt: _Attempt,
    markdown: str,
    content_list: list[dict],
    chunks: list[StableSplitChunk],
) -> list[QuestionCandidate]:
    interval_reasons = _interval_reasons(markdown, chunks)
    rows: list[QuestionCandidate] = []
    for source_order, chunk in enumerate(chunks, start=1):
        options = extract_options(chunk.content_markdown)
        formulas = extract_formulas(chunk.content_markdown)
        figure_paths = _extract_figure_paths(chunk.content_markdown)
        figures = [
            {"path": path, "artifact_id": str(attempt.image_artifacts[path])}
            for path in figure_paths
            if path in attempt.image_artifacts
        ]
        normalized = normalize_question({"stem": chunk.content_markdown, "options": options, "formulas": formulas})
        page_range, block_ids = _locate_evidence(chunk, content_list)
        reasons = sorted(
            interval_reasons
            | _content_reasons(
                chunk.content_markdown,
                normalized.question_type.value,
                options,
                figure_paths,
                attempt.image_artifacts,
            )
            | _mineru_reasons(attempt.mineru_quality, page_range, block_ids)
        )
        splitting_metrics = {
            "rule_version": "stable-markdown-rules-v1",
            "span_length": chunk.markdown_span["end"] - chunk.markdown_span["start"],
            "has_question_no": chunk.question_no is not None,
            "interval_reasons": sorted(interval_reasons),
        }
        completeness = {
            "stem_chars": len(normalized.stem),
            "option_count": len(options),
            "formula_count": len(formulas),
            "has_page_evidence": bool(page_range),
            "has_block_evidence": bool(block_ids),
        }
        payload = {
            "question_type": normalized.question_type.value,
            "stem": normalized.stem,
            "options": options,
            "formulas": formulas,
        }
        rows.append(
            QuestionCandidate(
                import_job_id=attempt.job_id,
                source_order=source_order,
                question_no=chunk.question_no,
                page_range=page_range,
                markdown_span=chunk.markdown_span,
                block_ids=block_ids,
                split_evidence={
                    "content_markdown": chunk.content_markdown,
                    "page_evidence": page_range,
                    "block_ids": block_ids,
                    "hard_gate_reasons": reasons,
                },
                question_type=normalized.question_type,
                stem_text=normalized.stem,
                options_json=list(options) or None,
                formulas=list(formulas) or None,
                figures=figures or None,
                content_fingerprint=question_fingerprint(payload),
                mineru_metrics=attempt.mineru_quality,
                splitting_metrics=splitting_metrics,
                completeness_metrics=completeness,
                confidence=_confidence(reasons),
                hard_gate_failed=bool(reasons),
                status=CandidateStatus.review_required if reasons else CandidateStatus.processing,
            )
        )
    return rows


def _publish(db: Session, attempt: _Attempt, rows: list[QuestionCandidate]) -> list[QuestionCandidate]:
    job = db.get(ImportJob, attempt.job_id, with_for_update=True)
    _assert_current(job, attempt)
    db.execute(delete(QuestionCandidate).where(QuestionCandidate.import_job_id == attempt.job_id))
    db.add_all(rows)
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    state = dict(states.get("splitting") or {})
    state.update(
        {
            "status": "succeeded",
            "progress": 1.0,
            "finished_at": now.isoformat(),
            "candidate_count": len(rows),
            "hard_gate_count": sum(row.hard_gate_failed for row in rows),
            "error": None,
        }
    )
    states["splitting"] = state
    job.stage_states = states
    outputs = dict(job.stage_outputs or {})
    outputs["splitting"] = {"candidate_count": len(rows)}
    job.stage_outputs = outputs
    job.current_stage = ImportJobStage.embedding
    job.progress = max(job.progress or Decimal("0"), SPLIT_PROGRESS)
    job.status = ImportJobStatus.running
    _audit(db, job, "import.split_succeeded", evidence={"candidate_count": len(rows)})
    db.commit()
    return _candidate_rows(db, attempt.job_id)


def _locate_evidence(chunk: StableSplitChunk, content_list: list[dict]) -> tuple[list[int], list[str]]:
    pages: set[int] = set()
    block_ids: list[str] = []
    compact_content = re.sub(r"\s+", "", chunk.content_markdown)
    for index, (block, page_no) in enumerate(_content_blocks(content_list)):
        text = str(block.get("text") or block.get("content") or block.get("markdown") or "")
        compact_text = re.sub(r"\s+", "", text)
        if compact_text and (compact_text in compact_content or compact_content[:40] in compact_text):
            if page_no > 0:
                pages.add(page_no)
            block_ids.append(str(block.get("id") or block.get("block_id") or index))
    return sorted(pages), block_ids


def _content_blocks(content_list: list) -> list[tuple[dict, int]]:
    blocks: list[tuple[dict, int]] = []
    for page_index, item in enumerate(content_list):
        if isinstance(item, list):
            blocks.extend((block, page_index + 1) for block in item if isinstance(block, dict))
        elif isinstance(item, dict):
            raw_page = item.get("page_idx", item.get("page_index", item.get("page_no")))
            page_no = raw_page if isinstance(raw_page, int) and "page_no" in item else None
            if page_no is None and isinstance(raw_page, int):
                page_no = raw_page + 1
            blocks.append((item, page_no or page_index + 1))
    return blocks


def _interval_reasons(markdown: str, chunks: list[StableSplitChunk]) -> set[str]:
    reasons: set[str] = set()
    ordered = sorted(chunks, key=lambda item: item.markdown_span["start"])
    previous_end = 0
    for chunk in ordered:
        start, end = chunk.markdown_span["start"], chunk.markdown_span["end"]
        if start < previous_end:
            reasons.add("overlap")
        if start > previous_end and markdown[previous_end:start].strip():
            reasons.add("gap")
        previous_end = max(previous_end, end)
    if previous_end < len(markdown) and markdown[previous_end:].strip():
        reasons.add("gap")
    return reasons


def _content_reasons(
    markdown: str,
    question_type: str,
    options: tuple[str, ...],
    figure_paths: tuple[str, ...],
    image_artifacts: dict[str, uuid.UUID],
) -> set[str]:
    reasons: set[str] = set()
    stripped = markdown.strip()
    if len(stripped) < 6 or re.search(r"(?:^|\n)\s*\d+\s*[.．、)]\s*$", stripped):
        reasons.add("truncation")
    if question_type == "choice" and len(options) < 2:
        reasons.add("broken_options")
    unresolved_figures = any(path not in image_artifacts for path in figure_paths)
    textual_reference = bool(re.search(r"见(?:上|下)?(?:图|表|文)", markdown))
    if unresolved_figures or (textual_reference and not figure_paths):
        reasons.add("dangling_references")
    return reasons


def _extract_figure_paths(markdown: str) -> tuple[str, ...]:
    references = re.findall(r"!\[[^]]*]\(([^)]+)\)", markdown)
    return tuple(reference.split()[0].strip("<>") for reference in references)


def _mineru_reasons(quality: dict, page_range: list[int], block_ids: list[str]) -> set[str]:
    covered = set(quality.get("covered_pages") or [])
    page_count = quality.get("pdf_pages", quality.get("pdf_page_count"))
    incomplete = not page_range or not block_ids
    if isinstance(page_count, int) and page_count > 0 and covered != set(range(1, page_count + 1)):
        incomplete = True
    return {"mineru_evidence_incomplete"} if incomplete else set()


def _confidence(reasons: list[str]) -> Decimal:
    return max(Decimal("0"), Decimal("0.98") - Decimal("0.12") * len(reasons))


def _read_artifact(db: Session, artifact_id: uuid.UUID) -> bytes:
    artifact = db.get(ProcessingArtifact, artifact_id)
    if artifact is None:
        raise _error("MINERU_OUTPUT_INCOMPLETE", "MinerU 产物引用失效", retryable=False)
    file_rec = db.get(File, artifact.file_id)
    if file_rec is None:
        raise _error("MINERU_OUTPUT_INCOMPLETE", "MinerU 文件引用失效", retryable=False)
    fd = _open_file_record(file_rec)
    try:
        chunks: list[bytes] = []
        while chunk := os.read(fd, 1024 * 1024):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _validate_artifact(db: Session, artifact: ProcessingArtifact) -> None:
    content = _read_artifact(db, artifact.id)
    if hashlib.sha256(content).hexdigest() != artifact.checksum:
        raise _error("MINERU_OUTPUT_INCOMPLETE", "MinerU 产物校验失败", retryable=False)


def _candidate_rows(db: Session, job_id: uuid.UUID) -> list[QuestionCandidate]:
    return list(
        db.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        )
    )


def _assert_current(job: ImportJob | None, attempt: _Attempt) -> None:
    state = dict((job.stage_states or {}).get("splitting") or {}) if job else {}
    if job is None or state.get("attempt_token") != attempt.token:
        raise _error("SPLIT_ATTEMPT_STALE", "规则切题尝试已失效")
    if job.cancel_requested:
        raise _error("SPLIT_CANCELLED", "规则切题阶段已取消")


def _fail_if_current(db: Session, attempt: _Attempt, error: ImportStageError) -> None:
    db.rollback()
    job = db.get(ImportJob, attempt.job_id, with_for_update=True)
    state = dict((job.stage_states or {}).get("splitting") or {}) if job else {}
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
    state = dict(states.get("splitting") or {})
    state.update(
        {
            "status": "cancelled" if error.code == "SPLIT_CANCELLED" else "failed",
            "finished_at": now.isoformat(),
            "error": {"code": error.code, "message": error.safe_message, "retryable": error.retryable},
        }
    )
    states["splitting"] = state
    job.stage_states = states
    job.status = ImportJobStatus.cancelled if error.code == "SPLIT_CANCELLED" else ImportJobStatus.failed
    job.current_stage = ImportJobStage.splitting
    job.finished_at = now
    job.error_code = error.code
    job.error_detail = {"message": error.safe_message, "retryable": error.retryable}
    _audit(
        db,
        job,
        "import.split_cancelled" if error.code == "SPLIT_CANCELLED" else "import.split_failed",
        reason=error.code,
        evidence={"retryable": error.retryable},
    )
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


def _error(code: str, message: str, *, retryable: bool = True) -> ImportStageError:
    return ImportStageError(code, message, retryable=retryable)
