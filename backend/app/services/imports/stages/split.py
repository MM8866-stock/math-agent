"""把当前任务已验证的 MinerU 产物交给切题模型，生成稳定候选题。"""

from __future__ import annotations

from app.services.imports.worker_leases import attempt_owner

from collections import Counter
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

from app.clients.split_constants import QUESTION_SPLIT_PURPOSE
from app.models import (
    AuditEvent,
    CandidateStatus,
    File,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    Paper,
    ProcessingArtifact,
    QuestionCandidate,
)
from app.services.imports.artifacts import find_artifact
from app.services.imports.stages.mineru import (
    DEFAULT_ARTIFACT_VERSION as DEFAULT_MINERU_ARTIFACT_VERSION,
    _lease_expired,
)
from app.services.imports.stages.prepare_pdf import ImportStageError, ImportStageSuperseded, _open_file_record
from app.services.questions.fingerprint import question_fingerprint
from app.services.questions.normalization import (
    answer_section_start,
    extract_answer_solution,
    extract_formulas,
    extract_options,
    normalize_question,
    normalize_options,
    question_body,
    strip_original_question_no,
)
from app.services.imports.llm_question_split import (
    SplitModelError,
    split_markdown_with_model,
)
from app.services.zjw.paper_rule_splitter import (
    StableSplitChunk,
    reorder_markdown_by_marker_order,
    top_level_question_numbers,
)


DEFAULT_ARTIFACT_VERSION = DEFAULT_MINERU_ARTIFACT_VERSION
ATTEMPT_LEASE_SECONDS = 300
SPLIT_PROGRESS = Decimal("0.5000")
_SUPPORTED_ZJW_MARKER_VERSIONS = {
    "zjw-question-markers-v1",
    "zjw-question-markers-v2",
}
_ZJW_MARKER_REQUIRED_FIELDS = {"order", "no", "external", "paper", "type"}
_PAPER_TITLE_RE = re.compile(
    r"^#{1,6}\s+.*(?:试卷|测试卷|考试|练习卷|单元卷|模拟卷|期中|期末).*$"
)
_SECTION_STRUCTURE_RE = re.compile(
    r"^(?:#{1,6}\s*)?(?:[一二三四五六七八九十]+\s*[、.．]\s*)?"
    r"(?:单项|多项|不定项)?(?:选择题|填空题|解答题|证明题|判断题|计算题|综合题)$"
)
_GLOBAL_ANSWER_HEADING_RE = re.compile(
    r"(?m)^[ \t]*(?:#{1,6}[ \t]*)?(?:【)?"
    r"(?:参考答案|答案与解析|答案解析|试题解析|答案|解析)(?:】)?[ \t]*[:：]?[ \t]*$"
)
_NUMBERED_ANSWER_RE = re.compile(
    r"(?m)^[ \t]*(?:第[ \t]*)?(?P<no>\d{1,3})[ \t]*[.．、)）][ \t]*"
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
    zjw_marker_metadata: dict | None
    image_artifacts: dict[str, _ArtifactSnapshot]


@dataclass(frozen=True)
class _AnswerFields:
    answer: str | None
    solution: str | None
    markdown_span: dict[str, int]


def run_split(
    db: Session,
    job_id: uuid.UUID,
    *,
    version: str | None = None,
) -> list[QuestionCandidate]:
    """领取切题尝试并以单次事务发布完整候选集合。"""

    try:
        claimed = _claim(db, job_id, version)
    except ImportStageSuperseded:
        raise
    except ImportStageError as error:
        if error.code not in {"SPLIT_IN_PROGRESS", "SPLIT_CANCELLED"}:
            _fail_claim(db, job_id, error)
        raise
    if isinstance(claimed, list):
        return claimed
    attempt = claimed
    try:
        from app.services.imports.recognition import load_frozen_model
        from app.utils.errors import BusinessError
        job = db.get(ImportJob, job_id)
        frozen = (job.stage_inputs or {}).get("split_binding")
        if not isinstance(frozen, dict):
            raise ImportStageError("SPLIT_CONFIG_MISSING", "旧任务缺少切题执行配置，请显式按当前配置重新处理", retryable=False)
        try:
            model = load_frozen_model(db, frozen, purpose=QUESTION_SPLIT_PURPOSE, images=False)
        except BusinessError as exc:
            raise ImportStageError("SPLIT_CONFIG_UNAVAILABLE", exc.message, retryable=False) from None
        markdown = reorder_markdown_by_marker_order(
            _read_artifact(attempt.markdown_artifact).decode("utf-8")
        )
        content_list = json.loads(_read_artifact(attempt.content_artifact))
        json.loads(_read_artifact(attempt.raw_artifact))
        if not isinstance(content_list, list):
            raise ValueError("content-list must be a list")
        for path in set(_extract_figure_paths(markdown)):
            snapshot = attempt.image_artifacts.get(path)
            if snapshot is not None:
                _read_artifact(snapshot)

        def before_model_call() -> None:
            _renew_split_lease(db, attempt, seconds=int(model.timeout_seconds) + 60)

        chunks = split_markdown_with_model(
            markdown,
            model,
            content_list=content_list,
            before_call=before_model_call,
        )
        # 切题只走 LLM：规则切题不作为兜底，非模型产出的题块一律拒绝发布。
        _assert_model_split_result(chunks)
        _validate_zjw_marker_recovery(attempt.zjw_marker_metadata, chunks)
        if not chunks:
            raise ImportStageError("SPLIT_EMPTY", "切题模型未生成候选题", retryable=False)
        rows = _build_candidates(attempt, markdown, content_list, chunks)
        return _publish(db, attempt, rows)
    except ImportStageError as error:
        _fail_if_current(db, attempt, error)
        raise
    except SplitModelError as exc:
        error = ImportStageError(exc.code, exc.safe_message, retryable=exc.retryable)
        _fail_if_current(db, attempt, error)
        raise error from exc
    except (UnicodeDecodeError, json.JSONDecodeError, OSError, ValueError) as exc:
        error = ImportStageError("SPLIT_INPUT_INVALID", "切题输入产物无效", retryable=False)
        _fail_if_current(db, attempt, error)
        raise error from exc
    except Exception as exc:
        error = ImportStageError("SPLIT_FAILED", "切题阶段失败")
        _fail_if_current(db, attempt, error)
        raise error from exc


def _claim(db: Session, job_id: uuid.UUID, version: str | None) -> _Attempt | list[QuestionCandidate]:
    job = db.get(ImportJob, job_id, with_for_update=True)
    if job is None:
        db.rollback()
        raise ImportStageError("IMPORT_JOB_NOT_FOUND", "导入任务不存在", retryable=False)
    state = dict((job.stage_states or {}).get("splitting") or {})
    existing = _candidate_rows(db, job.id)
    if state.get("status") == "succeeded" and existing:
        db.commit()
        return existing
    if state.get("status") == "running" and state.get("attempt_token") and not _lease_expired(state):
        db.commit()
        raise ImportStageSuperseded("SPLIT_IN_PROGRESS", "切题阶段仍在处理中", retryable=False)
    if job.cancel_requested:
        error = ImportStageError("SPLIT_CANCELLED", "切题阶段已取消")
        _mark_failed(db, job, error)
        db.commit()
        raise error
    mineru_state = dict((job.stage_states or {}).get("mineru") or {})
    if mineru_state.get("status") != "succeeded":
        error = ImportStageError("MINERU_OUTPUT_INCOMPLETE", "当前任务缺少已验证 MinerU 产物", retryable=False)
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
        error = ImportStageError("MINERU_OUTPUT_INCOMPLETE", "当前任务 MinerU 产物不完整", retryable=False)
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
    zjw_marker_metadata = _zjw_marker_metadata(db, job, markdown)
    token = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    states["splitting"] = {
        "status": "running",
        "progress": 0.0,
        "attempt_owner": attempt_owner(), "attempt_token": token,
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
        zjw_marker_metadata,
        image_artifacts,
    )


def _mineru_artifact_version(mineru_state: dict, *, requested_version: str | None) -> str:
    """优先使用调用方指定版本，否则使用任务冻结的 MinerU 产物版本。"""

    if requested_version:
        return requested_version
    frozen_version = mineru_state.get("artifact_version")
    return frozen_version if isinstance(frozen_version, str) and frozen_version else DEFAULT_ARTIFACT_VERSION


def _zjw_marker_metadata(
    db: Session,
    job: ImportJob,
    markdown: ProcessingArtifact,
) -> dict | None:
    """返回与当前 Markdown 精确绑定的 ZJW marker 清单。

    空字典表示发现了损坏或无法验证的 provenance；调用方会把它当作
    低置信度 marker，而不是退化成无 marker 的普通切题。
    """

    return _zjw_marker_metadata_for_artifact(db, job, markdown, seen=set())


def _zjw_marker_metadata_for_artifact(
    db: Session,
    job: ImportJob,
    markdown: ProcessingArtifact,
    *,
    seen: set[uuid.UUID],
) -> dict | None:
    if job.id in seen:
        return {}
    seen.add(job.id)
    mineru_state = dict((job.stage_states or {}).get("mineru") or {})
    if not _matches_frozen_mineru_markdown(markdown, mineru_state):
        return {}
    inputs = job.stage_inputs if isinstance(job.stage_inputs, dict) else {}
    if "resplit_source" in inputs:
        source = inputs["resplit_source"]
        if not isinstance(source, dict):
            return {}
        marker_metadata = _zjw_marker_metadata_from_resplit_source(
            db,
            job,
            markdown,
            source,
            seen=seen,
        )
    elif _is_resplit_job(job):
        # 复制 Markdown 时 stage_inputs 可能没写上来源。标记以 Markdown 引用的祖先 PDF 为准。
        marker_metadata = _marker_metadata_from_markdown_reference(db, job, markdown)
        if marker_metadata is None:
            marker_metadata = {} if _lineage_has_zjw_marker_metadata(db, job) else None
    else:
        marker_metadata = _zjw_marker_metadata_from_standard(db, job, mineru_state)
    if marker_metadata is None and _is_zjw_paper(db, job):
        return {}
    return marker_metadata


def _matches_frozen_mineru_markdown(
    markdown: ProcessingArtifact,
    mineru_state: dict,
) -> bool:
    frozen_version = mineru_state.get("artifact_version")
    if frozen_version is not None and (
        not isinstance(frozen_version, str)
        or not frozen_version
        or frozen_version != markdown.artifact_version
    ):
        return False
    artifact_ids = mineru_state.get("artifact_ids")
    if artifact_ids is None:
        return True
    if not isinstance(artifact_ids, dict):
        return False
    frozen_markdown_id = artifact_ids.get("markdown")
    return isinstance(frozen_markdown_id, str) and frozen_markdown_id == str(markdown.id)


def _zjw_marker_metadata_from_resplit_source(
    db: Session,
    job: ImportJob,
    markdown: ProcessingArtifact,
    source: dict,
    *,
    seen: set[uuid.UUID],
) -> dict | None:
    if not _artifact_matches_reference(markdown, source, "copied_markdown"):
        return {}
    source_job_id = _metadata_uuid(source, "source_job_id")
    source_markdown_id = _metadata_uuid(source, "source_markdown_artifact_id")
    if source_job_id is None or source_markdown_id is None:
        return {}
    source_job = db.get(ImportJob, source_job_id)
    source_markdown = db.get(ProcessingArtifact, source_markdown_id)
    if (
        source_job is None
        or source_markdown is None
        or source_job.paper_id != job.paper_id
        or source_markdown.import_job_id != source_job.id
        or source_markdown.artifact_type != "mineru_markdown"
        or not _artifact_matches_reference(source_markdown, source, "source_markdown")
        or source_markdown.file_id != markdown.file_id
        or source_markdown.checksum != markdown.checksum
    ):
        return {}
    return _zjw_marker_metadata_for_artifact(
        db,
        source_job,
        source_markdown,
        seen=seen,
    )


def _zjw_marker_metadata_from_standard(
    db: Session,
    job: ImportJob,
    mineru_state: dict,
) -> dict | None:
    frozen_standard_id = mineru_state.get("standard_pdf_artifact_id")
    if frozen_standard_id is not None:
        standard_id = _metadata_uuid(mineru_state, "standard_pdf_artifact_id")
        standard = db.get(ProcessingArtifact, standard_id) if standard_id else None
        if (
            standard is None
            or standard.import_job_id != job.id
            or standard.artifact_type != "standard_pdf"
            or not _matches_frozen_standard_pdf(standard, mineru_state)
        ):
            return {}
        return _marker_metadata_from_standard_artifact(standard)
    standards = db.scalars(
        select(ProcessingArtifact)
        .where(
            ProcessingArtifact.import_job_id == job.id,
            ProcessingArtifact.artifact_type == "standard_pdf",
        )
        .order_by(ProcessingArtifact.created_at.desc())
    ).all()
    marker_standards = [
        standard for standard in standards if _standard_has_zjw_marker_metadata(standard)
    ]
    if not marker_standards:
        return None
    if len(marker_standards) != 1:
        return {}
    return _marker_metadata_from_standard_artifact(marker_standards[0])


def _matches_frozen_standard_pdf(
    standard: ProcessingArtifact,
    mineru_state: dict,
) -> bool:
    expected = {
        "standard_pdf_artifact_version": standard.artifact_version,
        "standard_pdf_file_id": str(standard.file_id),
        "standard_pdf_checksum": standard.checksum,
    }
    for key, actual_value in expected.items():
        frozen_value = mineru_state.get(key)
        if frozen_value is not None and frozen_value != actual_value:
            return False
    return True


def _marker_metadata_from_standard_artifact(
    standard: ProcessingArtifact,
) -> dict | None:
    artifact_metadata = standard.artifact_metadata
    if not isinstance(artifact_metadata, dict) or "zjw_question_markers" not in artifact_metadata:
        return None
    marker_metadata = artifact_metadata["zjw_question_markers"]
    return dict(marker_metadata) if isinstance(marker_metadata, dict) else {}


def _standard_has_zjw_marker_metadata(standard: ProcessingArtifact) -> bool:
    return isinstance(standard.artifact_metadata, dict) and "zjw_question_markers" in standard.artifact_metadata


def _marker_metadata_from_markdown_reference(
    db: Session,
    job: ImportJob,
    markdown: ProcessingArtifact,
) -> dict | None:
    """子任务 Markdown 上的 standard_pdf 引用指向祖先任务时，取那份标记。"""

    metadata = markdown.artifact_metadata if isinstance(markdown.artifact_metadata, dict) else {}
    reference = metadata.get("standard_pdf")
    if not isinstance(reference, dict):
        return None
    standard_id = _metadata_uuid(reference, "artifact_id")
    standard = db.get(ProcessingArtifact, standard_id) if standard_id else None
    if (
        standard is None
        or standard.artifact_type != "standard_pdf"
        or not _job_is_self_or_ancestor(db, job, standard.import_job_id)
    ):
        return None
    return _marker_metadata_from_standard_artifact(standard)


def _job_is_self_or_ancestor(db: Session, job: ImportJob, ancestor_id: uuid.UUID) -> bool:
    current: ImportJob | None = job
    seen: set[uuid.UUID] = set()
    for _ in range(20):
        if current is None or current.id in seen:
            return False
        seen.add(current.id)
        if current.id == ancestor_id:
            return True
        current = db.get(ImportJob, current.parent_job_id) if current.parent_job_id else None
    return False


def _lineage_has_zjw_marker_metadata(db: Session, job: ImportJob) -> bool:
    current: ImportJob | None = job
    seen: set[uuid.UUID] = set()
    while current is not None and current.id not in seen:
        seen.add(current.id)
        standards = db.scalars(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == current.id,
                ProcessingArtifact.artifact_type == "standard_pdf",
            )
        ).all()
        if any(_standard_has_zjw_marker_metadata(standard) for standard in standards):
            return True
        current = db.get(ImportJob, current.parent_job_id) if current.parent_job_id else None
    return False


def _artifact_matches_reference(
    artifact: ProcessingArtifact,
    reference: dict,
    prefix: str,
) -> bool:
    values = {
        "artifact_id": str(artifact.id),
        "artifact_version": artifact.artifact_version,
        "file_id": str(artifact.file_id),
        "checksum": artifact.checksum,
    }
    for suffix, actual_value in values.items():
        expected_value = reference.get(f"{prefix}_{suffix}")
        if (
            not isinstance(expected_value, str)
            or not isinstance(actual_value, str)
            or expected_value != actual_value
        ):
            return False
    return True


def _metadata_uuid(metadata: dict, key: str) -> uuid.UUID | None:
    value = metadata.get(key)
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _is_resplit_job(job: ImportJob) -> bool:
    return getattr(job.job_type, "value", job.job_type) == "resplit"


def _is_zjw_paper(db: Session, job: ImportJob) -> bool:
    paper = db.get(Paper, job.paper_id)
    return paper is not None and paper.source_provider == "zjw"


def _assert_model_split_result(chunks: list[StableSplitChunk]) -> None:
    """切题结果必须来自切题模型，规则切题不作为兜底。

    规则切题暂不启用；LLM 失败时直接失败，不允许把规则切题的题块当作
    兜底结果发布。
    """

    if any(chunk.metadata.get("source") != "llm" for chunk in chunks):
        raise ImportStageError("SPLIT_RESULT_NOT_LLM", "切题结果不是由切题模型产生", retryable=False)


def _validate_zjw_marker_recovery(
    marker_metadata: dict | None,
    chunks: list[StableSplitChunk],
) -> None:
    """有 ZJW 预期 marker 时，禁止把不完整恢复结果发布为候选题。"""

    marker_sources = {"zjw_question_marker", "zjw_marker_fallback"}
    if marker_metadata is None:
        if any(chunk.metadata.get("source") in marker_sources for chunk in chunks):
            raise _zjw_marker_recovery_error()
        return
    marker_version = marker_metadata.get("version")
    if marker_version not in _SUPPORTED_ZJW_MARKER_VERSIONS:
        raise _zjw_marker_recovery_error()
    # 模型切题只核对预期题号和题块里的行首题号。规则切题仍要求块来自可信 marker；
    # ``MAQEND`` 落款行不提供额外信息，OCR 丢失它不影响归位。
    llm_split = bool(chunks) and all(chunk.metadata.get("source") == "llm" for chunk in chunks)
    if not llm_split and any(
        chunk.metadata.get("source") != "zjw_question_marker" for chunk in chunks
    ):
        raise _zjw_marker_recovery_error()
    expected_count = marker_metadata.get("question_count")
    expected_markers = marker_metadata.get("markers")
    if not isinstance(expected_count, int) or expected_count <= 0:
        raise _zjw_marker_recovery_error()
    if not isinstance(expected_markers, list) or len(expected_markers) != expected_count:
        raise _zjw_marker_recovery_error()
    expected_question_numbers: list[str | None] = []
    for expected_order, marker in enumerate(expected_markers, start=1):
        if not isinstance(marker, dict) or not _ZJW_MARKER_REQUIRED_FIELDS.issubset(marker):
            raise _zjw_marker_recovery_error()
        try:
            order = int(marker.get("order"))
        except (TypeError, ValueError):
            raise _zjw_marker_recovery_error() from None
        if order != expected_order:
            raise _zjw_marker_recovery_error()
        raw_question_no = marker.get("no")
        question_no = str(raw_question_no).strip() if raw_question_no is not None else None
        expected_question_numbers.append(question_no or None)
    actual_question_numbers = [chunk.question_no for chunk in chunks]
    if actual_question_numbers != expected_question_numbers:
        raise _zjw_marker_recovery_error()
    for expected_marker, expected_question_no, chunk in zip(
        expected_markers,
        expected_question_numbers,
        chunks,
        strict=True,
    ):
        if not llm_split:
            actual_marker = chunk.metadata.get("marker")
            if not isinstance(actual_marker, dict) or not _marker_values_match(
                expected_marker, actual_marker
            ):
                raise _zjw_marker_recovery_error()
            question_numbers = top_level_question_numbers(chunk.content_markdown)
            # 规则切题必须恰好带一个行首题号，避免把空题干发布成候选题。
            if len(question_numbers) != 1:
                raise _zjw_marker_recovery_error()
            if (
                expected_question_no
                and expected_question_no.isdecimal()
                and int(question_numbers[0]) != int(expected_question_no)
            ):
                raise _zjw_marker_recovery_error()
        elif not (chunk.content_markdown or "").strip():
            raise _zjw_marker_recovery_error()


def _marker_values_match(expected: dict, actual: dict) -> bool:
    for key in _ZJW_MARKER_REQUIRED_FIELDS:
        expected_value = _normalized_marker_value(expected.get(key))
        actual_value = _normalized_marker_value(actual.get(key))
        if expected_value != actual_value:
            return False
    return True


def _normalized_marker_value(value: object) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _zjw_marker_recovery_error() -> ImportStageError:
    return ImportStageError(
        "ZJW_SPLIT_LOW_CONFIDENCE",
        "组卷网题块标记与切题结果不一致，已停止发布候选题",
        retryable=False,
    )


def _build_candidates(
    attempt: _Attempt,
    markdown: str,
    content_list: list[dict],
    chunks: list[StableSplitChunk],
) -> list[QuestionCandidate]:
    candidate_interval_reasons, document_interval_evidence = _interval_analysis(markdown, chunks)
    global_answers, global_heading_start = _global_answers(markdown, chunks)
    rows: list[QuestionCandidate] = []
    for source_order, chunk in enumerate(chunks, start=1):
        interval_reasons = candidate_interval_reasons[source_order - 1]
        structured = chunk.metadata.get("structured")
        structured = structured if isinstance(structured, dict) else None
        field_markdown = chunk.content_markdown
        if (
            global_heading_start is not None
            and chunk.markdown_span["start"] < global_heading_start < chunk.markdown_span["end"]
        ):
            field_markdown = markdown[chunk.markdown_span["start"] : global_heading_start]
        body = (
            str(structured["stem_text"])
            if structured is not None
            else question_body(field_markdown)
        )
        parsed_answer, parsed_solution = extract_answer_solution(field_markdown)
        answer = (structured.get("answer_text") or parsed_answer) if structured else parsed_answer
        solution = (structured.get("solution_text") or parsed_solution) if structured else parsed_solution
        answer_source_span: dict[str, int] | None = None
        solution_source_span: dict[str, int] | None = None
        trailing = _trailing_answer_fields(markdown, chunks, chunk)
        if trailing is not None:
            if not answer and trailing.answer:
                answer = trailing.answer
                answer_source_span = trailing.markdown_span
            if not solution and trailing.solution:
                solution = trailing.solution
                solution_source_span = trailing.markdown_span
        global_entry = global_answers.get(_canonical_question_no(chunk.question_no))
        if global_entry is not None:
            if not answer and global_entry.answer:
                answer = global_entry.answer
                answer_source_span = global_entry.markdown_span
            if not solution and global_entry.solution:
                solution = global_entry.solution
                solution_source_span = global_entry.markdown_span
        options = (
            normalize_options(structured["options_json"])
            if structured is not None
            else extract_options(body)
        )
        formulas = extract_formulas(body)
        figure_paths = _extract_figure_paths(chunk.content_markdown)
        figures = [
            {"path": path, "artifact_id": str(attempt.image_artifacts[path].artifact_id)}
            for path in figure_paths
            if path in attempt.image_artifacts
        ]
        normalized = normalize_question(
            {
                "stem": strip_original_question_no(body, chunk.question_no),
                "options": options,
                "formulas": formulas,
                "question_type": structured.get("question_type") if structured else None,
            },
            strip_leading_number=False,
        )
        page_range, block_ids = _locate_evidence(chunk, content_list)
        if structured is not None:
            page_range = [page["page_no"] for page in structured["source_pages"]] or page_range
            block_ids = structured["source_block_ids"] or block_ids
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
            | (
                {"llm_reported_incomplete"} if structured is not None and not structured["is_complete"] else set()
            )
            | (
                {"llm_reported_problem"} if structured is not None and structured["problems"] else set()
            )
            | (
                {"llm_window_problem"} if chunk.metadata.get("window_problems") else set()
            )
        )
        marker_metadata = (
            chunk.metadata if chunk.metadata.get("source") == "zjw_question_marker" else None
        )
        split_source = chunk.metadata.get("source")
        splitting_metrics = {
            "rule_version": (
                str(chunk.metadata.get("prompt_version") or "split-v1")
                if split_source == "llm"
                else "stable-markdown-rules-v2"
            ),
            "span_length": chunk.markdown_span["end"] - chunk.markdown_span["start"],
            "has_question_no": chunk.question_no is not None,
            "interval_reasons": sorted(interval_reasons),
            "split_strategy": (
                "llm"
                if split_source == "llm"
                else "zjw_marker"
                if marker_metadata
                else "line_anchor"
            ),
            "binding_id": chunk.metadata.get("binding_id") if split_source == "llm" else None,
            "config_version": chunk.metadata.get("config_version") if split_source == "llm" else None,
            "marker": marker_metadata.get("marker") if marker_metadata else None,
            "llm_confidence": structured.get("confidence") if structured else None,
            "llm_problems": structured.get("problems") if structured else None,
            "window_problems": chunk.metadata.get("window_problems"),
        }
        completeness = {
            "stem_chars": len(normalized.stem),
            "option_count": len(options),
            "formula_count": len(formulas),
            "has_answer": bool(answer),
            "has_solution": bool(solution),
            "llm_is_complete": structured.get("is_complete") if structured else None,
            "has_page_evidence": bool(page_range),
            "has_block_evidence": bool(block_ids),
        }
        payload = {
            "question_type": normalized.question_type.value,
            "stem": normalized.stem,
            "options": options,
            "formulas": formulas,
        }
        confidence = _confidence(reasons)
        if structured is not None:
            confidence = min(confidence, Decimal(str(structured["confidence"])))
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
                    "answer_markdown_span": answer_source_span,
                    "solution_markdown_span": solution_source_span,
                    "llm_structured": structured,
                    "page_evidence": page_range,
                    "block_ids": block_ids,
                    "hard_gate_reasons": reasons,
                    "document_interval_evidence": document_interval_evidence,
                    "zjw_marker": marker_metadata,
                },
                question_type=normalized.question_type,
                stem_text=normalized.stem,
                options_json=(structured["options_json"] if structured else list(options)) or None,
                answer_text=answer,
                solution_text=solution,
                formulas=list(formulas) or None,
                figures=figures or None,
                content_fingerprint=question_fingerprint(payload),
                mineru_metrics=attempt.mineru_quality,
                splitting_metrics=splitting_metrics,
                completeness_metrics=completeness,
                confidence=confidence,
                hard_gate_failed=bool(reasons),
                status=CandidateStatus.review_required if reasons else CandidateStatus.processing,
            )
        )
    return rows


def _canonical_question_no(value: str | None) -> str | None:
    if value is None or re.fullmatch(r"\d{1,3}", value.strip()) is None:
        return None
    return str(int(value.strip()))


def _global_answers(
    markdown: str, chunks: list[StableSplitChunk]
) -> tuple[dict[str, _AnswerFields], int | None]:
    """只用明确的集中答案标题和唯一题号回填，避免跨题错配。"""

    numbers = Counter(_canonical_question_no(chunk.question_no) for chunk in chunks)
    last_start = max(chunk.markdown_span["start"] for chunk in chunks)
    last_end = max(chunk.markdown_span["end"] for chunk in chunks)
    for heading in _GLOBAL_ANSWER_HEADING_RE.finditer(markdown):
        if heading.start() < last_start:
            continue
        matches = list(_NUMBERED_ANSWER_RE.finditer(markdown, heading.end()))
        if heading.start() < last_end and len(matches) < 2 and len(chunks) != 1:
            continue
        entries: dict[str, _AnswerFields] = {}
        duplicate_numbers: set[str] = set()
        for index, match in enumerate(matches):
            no = _canonical_question_no(match.group("no"))
            if no is None or numbers[no] != 1:
                continue
            end = matches[index + 1].start() if index + 1 < len(matches) else len(markdown)
            content = markdown[match.end() : end].strip()
            answer, solution = extract_answer_solution(content)
            if not answer:
                section_start = answer_section_start(content)
                prefix = content[:section_start].strip() if section_start is not None else content
                if prefix and (solution or "\n" not in prefix):
                    answer = prefix
            if no in entries:
                duplicate_numbers.add(no)
            elif answer or solution:
                entries[no] = _AnswerFields(
                    answer, solution, {"start": match.start(), "end": end}
                )
        for no in duplicate_numbers:
            entries.pop(no, None)
        if entries:
            return entries, heading.start()
    return {}, None


def _trailing_answer_fields(
    markdown: str, chunks: list[StableSplitChunk], chunk: StableSplitChunk
) -> _AnswerFields | None:
    """模型漏掉紧随题目的答案行时，从相邻区间补回明确标签。"""

    start = chunk.markdown_span["end"]
    end = min(
        (other.markdown_span["start"] for other in chunks if other.markdown_span["start"] >= start),
        default=len(markdown),
    )
    gap = markdown[start:end]
    if answer_section_start(gap) != len(gap) - len(gap.lstrip()):
        return None
    if _NUMBERED_ANSWER_RE.search(gap) is not None:
        return None
    answer, solution = extract_answer_solution(gap)
    if not answer and not solution:
        return None
    return _AnswerFields(answer, solution, {"start": start, "end": end})


def _publish(db: Session, attempt: _Attempt, rows: list[QuestionCandidate]) -> list[QuestionCandidate]:
    job = db.get(ImportJob, attempt.job_id, with_for_update=True)
    _assert_current(job, attempt)
    db.execute(delete(QuestionCandidate).where(QuestionCandidate.import_job_id == attempt.job_id))
    db.add_all(rows)
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    state = dict(states.get("splitting") or {})
    metrics = rows[0].splitting_metrics if rows else {}
    state.update(
        {
            "status": "succeeded",
            "progress": 1.0,
            "finished_at": now.isoformat(),
            "candidate_count": len(rows),
            "hard_gate_count": sum(row.hard_gate_failed for row in rows),
            "error": None,
            "split_strategy": metrics.get("split_strategy"),
            "binding_id": metrics.get("binding_id"),
            "config_version": metrics.get("config_version"),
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
    if len(top_level_question_numbers(markdown)) > 1:
        reasons.add("multiple_question_anchors")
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
        raise ImportStageError("MINERU_OUTPUT_INCOMPLETE", "MinerU 产物校验摘要无效", retryable=False)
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
        raise ImportStageError("SPLIT_ARTIFACT_CHANGED", "切题产物在领取后发生变化", retryable=False)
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
        raise ImportStageError("SPLIT_ATTEMPT_STALE", "切题尝试已失效")
    if job.cancel_requested:
        raise ImportStageError("SPLIT_CANCELLED", "切题阶段已取消")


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


def _renew_split_lease(db: Session, attempt: _Attempt, *, seconds: int) -> None:
    """在模型调用前续期。取消或被接管时抛出阶段错误，不在这里改终态。"""

    job = db.get(ImportJob, attempt.job_id, with_for_update=True)
    state = dict((job.stage_states or {}).get("splitting") or {}) if job else {}
    if job is None or state.get("attempt_token") != attempt.token:
        db.rollback()
        raise ImportStageError("SPLIT_ATTEMPT_STALE", "切题尝试已失效")
    if job.cancel_requested:
        db.rollback()
        raise ImportStageError("SPLIT_CANCELLED", "切题阶段已取消", retryable=False)
    now = datetime.now(timezone.utc)
    state["attempt_expires_at"] = datetime.fromtimestamp(
        now.timestamp() + max(ATTEMPT_LEASE_SECONDS, seconds),
        tz=timezone.utc,
    ).isoformat()
    states = dict(job.stage_states or {})
    states["splitting"] = state
    job.stage_states = states
    db.commit()
