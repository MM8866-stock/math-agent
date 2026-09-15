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
    answer_section_start,
    extract_formulas,
    extract_options,
    normalize_question,
    question_body,
)
from app.services.zjw.paper_rule_splitter import StableSplitChunk, split_markdown_candidates


DEFAULT_ARTIFACT_VERSION = "mineru-v1"
ATTEMPT_LEASE_SECONDS = 300
SPLIT_PROGRESS = Decimal("0.5000")
_PAPER_TITLE_RE = re.compile(
    r"^#{1,6}\s+.*(?:试卷|测试卷|考试|练习卷|单元卷|模拟卷|期中|期末).*$"
)
_SECTION_STRUCTURE_RE = re.compile(
    r"^(?:#{1,6}\s*)?(?:[一二三四五六七八九十]+\s*[、.．]\s*)?"
    r"(?:单项|多项|不定项)?(?:选择题|填空题|解答题|证明题|判断题|计算题|综合题)$"
)


@dataclass(frozen=True)
class _ArtifactSnapshot:
    artifact_id: uuid.UUID
    file_id: uuid.UUID
    storage_key: str
    size_bytes: int
    checksum: str


@dataclass(frozen=True)
class _Attempt:
    job_id: uuid.UUID
    token: str
    markdown_artifact: _ArtifactSnapshot
    content_artifact: _ArtifactSnapshot
    raw_artifact: _ArtifactSnapshot
    mineru_quality: dict
    image_artifacts: dict[str, _ArtifactSnapshot]


def run_split(
    db: Session,
    job_id: uuid.UUID,
    *,
    version: str | None = None,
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
        markdown = _read_artifact(attempt.markdown_artifact).decode("utf-8")
        content_list = json.loads(_read_artifact(attempt.content_artifact))
        json.loads(_read_artifact(attempt.raw_artifact))
        if not isinstance(content_list, list):
            raise ValueError("content-list must be a list")
        for path in set(_extract_figure_paths(markdown)):
            snapshot = attempt.image_artifacts.get(path)
            if snapshot is not None:
                _read_artifact(snapshot)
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


def _claim(db: Session, job_id: uuid.UUID, version: str | None) -> _Attempt | list[QuestionCandidate]:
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
    version = _mineru_artifact_version(mineru_state, requested_version=version)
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
    markdown_snapshot = _snapshot_artifact(db, markdown)
    content_snapshot = _snapshot_artifact(db, content)
    raw_snapshot = _snapshot_artifact(db, raw)
    image_artifacts: dict[str, _ArtifactSnapshot] = {}
    images = db.scalars(
        select(ProcessingArtifact).where(
            ProcessingArtifact.import_job_id == job.id,
            ProcessingArtifact.artifact_type == "mineru_image",
            ProcessingArtifact.artifact_version.like(f"{version}:%"),
        )
    ).all()
    for artifact in images:
        snapshot = _snapshot_artifact(db, artifact)
        relative_path = (artifact.artifact_metadata or {}).get("relative_path")
        if isinstance(relative_path, str) and relative_path:
            image_artifacts[relative_path] = snapshot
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
        markdown_snapshot,
        content_snapshot,
        raw_snapshot,
        dict(mineru_state.get("quality") or {}),
        image_artifacts,
    )


def _mineru_artifact_version(mineru_state: dict, *, requested_version: str | None) -> str:
    """优先使用调用方指定版本，否则使用任务冻结的 MinerU 产物版本。"""

    if requested_version:
        return requested_version
    frozen_version = mineru_state.get("artifact_version")
    return frozen_version if isinstance(frozen_version, str) and frozen_version else DEFAULT_ARTIFACT_VERSION


def _build_candidates(
    attempt: _Attempt,
    markdown: str,
    content_list: list[dict],
    chunks: list[StableSplitChunk],
) -> list[QuestionCandidate]:
    candidate_interval_reasons, document_interval_evidence = _interval_analysis(markdown, chunks)
    rows: list[QuestionCandidate] = []
    for source_order, chunk in enumerate(chunks, start=1):
        interval_reasons = candidate_interval_reasons[source_order - 1]
        body = question_body(chunk.content_markdown)
        options = extract_options(body)
        formulas = extract_formulas(body)
        figure_paths = _extract_figure_paths(chunk.content_markdown)
        figures = [
            {"path": path, "artifact_id": str(attempt.image_artifacts[path].artifact_id)}
            for path in figure_paths
            if path in attempt.image_artifacts
        ]
        normalized = normalize_question({"stem": body, "options": options, "formulas": formulas})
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
        marker_metadata = (
            chunk.metadata if chunk.metadata.get("source") == "zjw_question_marker" else None
        )
        splitting_metrics = {
            "rule_version": "stable-markdown-rules-v1",
            "span_length": chunk.markdown_span["end"] - chunk.markdown_span["start"],
            "has_question_no": chunk.question_no is not None,
            "interval_reasons": sorted(interval_reasons),
            "split_strategy": "zjw_marker" if marker_metadata else "line_anchor",
            "marker": marker_metadata.get("marker") if marker_metadata else None,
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
                    "document_interval_evidence": document_interval_evidence,
                    "zjw_marker": marker_metadata,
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
    candidate_reasons, _document_evidence = _interval_analysis(markdown, chunks)
    return set().union(*candidate_reasons) if candidate_reasons else set()


def _interval_analysis(
    markdown: str,
    chunks: list[StableSplitChunk],
) -> tuple[list[set[str]], list[dict]]:
    candidate_reasons = [set() for _chunk in chunks]
    document_evidence: list[dict] = []
    ordered = sorted(enumerate(chunks), key=lambda item: item[1].markdown_span["start"])
    previous_owner_index: int | None = None
    previous_end = 0
    for original_index, chunk in ordered:
        start, end = chunk.markdown_span["start"], chunk.markdown_span["end"]
        if previous_owner_index is None:
            _assign_interval_gap(
                markdown,
                start=0,
                end=start,
                adjacent_indices=(original_index,),
                candidate_reasons=candidate_reasons,
                document_evidence=document_evidence,
            )
        else:
            if start < previous_end:
                candidate_reasons[previous_owner_index].add("overlap")
                candidate_reasons[original_index].add("overlap")
                if end > previous_end:
                    previous_owner_index = original_index
                    previous_end = end
            elif start > previous_end:
                _assign_interval_gap(
                    markdown,
                    start=previous_end,
                    end=start,
                    adjacent_indices=(previous_owner_index, original_index),
                    candidate_reasons=candidate_reasons,
                    document_evidence=document_evidence,
                )
                previous_owner_index = original_index
                previous_end = end
            else:
                previous_owner_index = original_index
                previous_end = end
        if previous_owner_index is None:
            previous_owner_index = original_index
            previous_end = end
    if previous_owner_index is not None:
        _assign_interval_gap(
            markdown,
            start=previous_end,
            end=len(markdown),
            adjacent_indices=(previous_owner_index,),
            candidate_reasons=candidate_reasons,
            document_evidence=document_evidence,
        )
    return candidate_reasons, document_evidence


def _assign_interval_gap(
    markdown: str,
    *,
    start: int,
    end: int,
    adjacent_indices: tuple[int, ...],
    candidate_reasons: list[set[str]],
    document_evidence: list[dict],
) -> None:
    text = markdown[start:end]
    if not text.strip():
        return
    if _is_ignorable_document_interval(text):
        document_evidence.append(
            {"kind": "ignored_structure", "markdown_span": {"start": start, "end": end}}
        )
        return
    for index in adjacent_indices:
        candidate_reasons[index].add("gap")


def _is_ignorable_document_interval(value: str) -> bool:
    stripped = value.strip()
    if answer_section_start(stripped) == 0:
        return True
    lines = [line.strip() for line in stripped.splitlines() if line.strip()]
    return bool(lines) and all(
        _PAPER_TITLE_RE.match(line) or _SECTION_STRUCTURE_RE.match(line) for line in lines
    )


def _content_reasons(
    markdown: str,
    question_type: str,
    options: tuple[str, ...],
    figure_paths: tuple[str, ...],
    image_artifacts: dict[str, _ArtifactSnapshot],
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


def _snapshot_artifact(db: Session, artifact: ProcessingArtifact) -> _ArtifactSnapshot:
    file_rec = db.get(File, artifact.file_id)
    if file_rec is None or not artifact.checksum or artifact.checksum != file_rec.sha256:
        raise _error("MINERU_OUTPUT_INCOMPLETE", "MinerU 产物校验摘要无效", retryable=False)
    return _ArtifactSnapshot(
        artifact_id=artifact.id,
        file_id=file_rec.id,
        storage_key=file_rec.storage_key,
        size_bytes=file_rec.size_bytes,
        checksum=artifact.checksum,
    )


def _read_artifact(snapshot: _ArtifactSnapshot) -> bytes:
    fd = _open_file_record(snapshot)
    try:
        chunks: list[bytes] = []
        digest = hashlib.sha256()
        size_bytes = 0
        while chunk := os.read(fd, 1024 * 1024):
            chunks.append(chunk)
            digest.update(chunk)
            size_bytes += len(chunk)
    finally:
        os.close(fd)
    if size_bytes != snapshot.size_bytes or digest.hexdigest() != snapshot.checksum:
        raise _error("SPLIT_ARTIFACT_CHANGED", "切题产物在领取后发生变化", retryable=False)
    return b"".join(chunks)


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
