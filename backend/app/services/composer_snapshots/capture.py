"""Capture complete visible question content without retaining live-source dependencies."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.question_figures import referenced_figure_bytes
from app.config import settings
from app.models import (
    ComposerResource, ComposerSnapshot, ComposerSnapshotFigure, File, Paper,
    PaperQuestion, ProcessingArtifact, Question, QuestionFigureReference,
    QuestionMetadataAssessment,
)
from app.services.composer_snapshots.storage import (
    IMAGE_SUFFIXES, check_paper_image_budget, copy_verified_image, read_storage_bytes,
    validate_image,
)
from app.services.composer_snapshots.types import CapturedFigure, CapturedQuestion
from app.services.metadata.snapshot import canonical_hash
from app.services.questions.content_provenance import question_content_provenance
from app.services.questions.english_passage import READING, ReadingPassage, formal_reading_passages
from app.services.questions.figure_references import (
    normalize_question_figures, question_figure_values,
)
from app.utils.errors import BusinessError, ErrorCode

_PAPER_FIELDS = (
    "paper_title", "source_provider", "source_external_id", "source_url", "source_title",
    "subject", "stage", "grade", "semester", "exam_year", "region", "exam_type",
)
_KNOWLEDGE_FIELDS = (
    "stable_id", "name", "category", "role", "sub_question", "confidence",
    "evidence_type", "evidence_refs", "evidence",
)
_DIMENSION_FIELDS = (
    "key", "name", "level", "uncertain", "score", "max_score", "evidence_type",
    "evidence_ref", "note",
)


@dataclass(frozen=True)
class _SourceFigure:
    material: dict[str, Any]
    raw: bytes


def _invalid_source() -> BusinessError:
    return BusinessError(ErrorCode.VERSION_CONFLICT, "原题或配图来源不完整，无法生成完整快照")


def _json_default(value: object) -> object:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError("unsupported snapshot value")


def _freeze(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False, default=_json_default))
    except (TypeError, ValueError) as exc:
        raise _invalid_source() from exc


def _public_record(value: object, keys: tuple[str, ...]) -> dict[str, Any]:
    """Projection of declared metadata, not generic redaction of an arbitrary config."""
    if not isinstance(value, dict):
        return {}
    result = {}
    for key in keys:
        item = value.get(key)
        if item is None or type(item) in {str, int, float, bool}:
            if key in value:
                result[key] = item
        elif isinstance(item, list) and all(type(entry) in {str, int, float, bool} for entry in item):
            result[key] = list(item)
    return result


def _knowledge_projection(value: object) -> object:
    if isinstance(value, list):
        return [_public_record(entry, _KNOWLEDGE_FIELDS) for entry in value if isinstance(entry, dict)]
    if not isinstance(value, dict):
        return None
    result = _public_record(value, ("schema_version", "taxonomy_version", "assessment_id", "source"))
    if isinstance(value.get("entries"), list):
        result["entries"] = _knowledge_projection(value["entries"])
    else:
        result.update(_public_record(value, _KNOWLEDGE_FIELDS))
    return result


def _public_provenance(question: Question) -> dict[str, Any]:
    # Keep the application's hash-verified field provenance, plus declared legacy
    # source/page descriptors. Never copy an arbitrary nested provider config.
    result = question_content_provenance(question)
    legacy = _public_record(question.content_provenance, ("provider", "page", "source_title", "source_url"))
    result.update(legacy)
    return result


async def _metadata(db: AsyncSession, question: Question) -> dict[str, Any]:
    fields = (
        "difficulty_score", "difficulty_label", "difficulty_rubric_id",
        "current_knowledge_assessment_id", "current_difficulty_assessment_id",
        "knowledge_review_status", "knowledge_applicability",
        "difficulty_review_status", "difficulty_applicability",
    )
    result = {field: getattr(question, field) for field in fields}
    result["knowledge_points"] = _knowledge_projection(question.knowledge_points)
    for dimension in ("knowledge", "difficulty"):
        assessment_id = getattr(question, f"current_{dimension}_assessment_id")
        if assessment_id is None:
            result[f"{dimension}_assessment"] = None
            continue
        assessment = await db.get(QuestionMetadataAssessment, assessment_id)
        if assessment is None or assessment.question_id != question.id:
            raise _invalid_source()
        common = (
            "id", "source", "question_version", "input_hash", "taxonomy_version_id",
            "taxonomy_content_hash", "rubric_version_id", "rubric_content_hash",
            "calibration_status",
        )
        summary = {field: getattr(assessment, field) for field in common}
        computed = assessment.computed_result
        scope = computed.get("course_scope") if isinstance(computed, dict) else None
        summary["course_scope"] = scope if isinstance(scope, str) else None
        if dimension == "knowledge":
            summary["knowledge_result"] = _knowledge_projection(assessment.knowledge_result)
        else:
            summary.update({field: getattr(assessment, field) for field in (
                "difficulty_total_score", "difficulty_final_score", "difficulty_label",
            )})
            dimensions = assessment.difficulty_result
            raw_dimensions = dimensions.get("dimensions") if isinstance(dimensions, dict) else None
            summary["difficulty_result"] = {
                "dimensions": [_public_record(entry, _DIMENSION_FIELDS) for entry in raw_dimensions if isinstance(entry, dict)]
            } if isinstance(raw_dimensions, list) else None
        result[f"{dimension}_assessment"] = summary
    return _freeze(result)


async def _sources(db: AsyncSession, question: Question) -> list[dict[str, Any]]:
    rows = (await db.execute(
        select(Paper, PaperQuestion)
        .join(PaperQuestion, PaperQuestion.paper_id == Paper.id)
        .where(PaperQuestion.question_id == question.id)
        .order_by(Paper.id, PaperQuestion.source_order)
    )).all()
    result = []
    for paper, occurrence in rows:
        entry = {field: getattr(paper, field) for field in _PAPER_FIELDS}
        entry.update({
            "paper_id": str(paper.id), "source_order": occurrence.source_order,
            "question_no": occurrence.question_no,
            "page_range": _public_record(occurrence.page_range, ("start", "end", "pages")),
        })
        result.append(entry)
    return _freeze(result)


async def checked_figure_references(
    db: AsyncSession, question: Question, *, invalid: Callable[[], BusinessError],
) -> AsyncIterator[tuple[QuestionFigureReference, dict[str, str]]]:
    """Read canonical references and check any historical mirror declaration."""
    references = (await db.scalars(
        select(QuestionFigureReference)
        .where(QuestionFigureReference.question_id == question.id)
        .order_by(QuestionFigureReference.position)
    )).all()
    values = await question_figure_values(db, question.id)
    if len(references) != len(values) or any(row.position != index for index, row in enumerate(references)):
        raise invalid()
    # None means no legacy mirror declaration; normalized references remain
    # authoritative. An explicit list must match completely, including null roles.
    mirror = normalize_question_figures(question.figures) if question.figures is not None else None
    if question.figures is not None and len(mirror or []) != len(values):
        raise invalid()
    canonical = normalize_question_figures(values) or []
    if len(canonical) != len(values):
        raise invalid()
    for index, (reference, value) in enumerate(zip(references, canonical)):
        if str(reference.artifact_id) != value["artifact_id"] or reference.path != value["path"]:
            raise invalid()
        if mirror is not None:
            declaration = mirror[index]
            if declaration["artifact_id"] != value["artifact_id"] or declaration["path"] != value["path"]:
                raise invalid()
            if any(key in declaration and declaration[key] != value.get(key) for key in ("role", "option_label")):
                raise invalid()
        yield reference, value


def matches_snapshot_figure(
    position: int, reference: ComposerSnapshotFigure, resource: ComposerResource,
    figure: object,
) -> bool:
    suffix = IMAGE_SUFFIXES.get(resource.mime_type)
    return (
        reference.position == position
        and isinstance(figure, dict)
        and set(figure) == {"artifact_id", "path", "role", "option_label"}
        and figure["artifact_id"] == str(resource.id)
        and figure["path"] == f"题图 {position + 1}"
        and figure["role"] == reference.role
        and figure["option_label"] == reference.option_label
        and suffix is not None
        and resource.storage_key == f"composer/{resource.id.hex}.{suffix}"
    )


async def _source_figures(
    db: AsyncSession, question: Question, *, storage_root: Path,
) -> tuple[_SourceFigure, ...]:
    result = []
    total_bytes = 0
    async for reference, value in checked_figure_references(db, question, invalid=_invalid_source):
        artifact = await db.get(ProcessingArtifact, reference.artifact_id)
        if artifact is None or artifact.artifact_type not in {"mineru_image", "question_figure"}:
            raise _invalid_source()
        file_record = await db.get(File, artifact.file_id)
        if file_record is None or artifact.checksum != file_record.sha256:
            raise _invalid_source()
        raw = read_storage_bytes(storage_root=storage_root, storage_key=file_record.storage_key)
        if artifact.artifact_type == "question_figure":
            referenced_figure_bytes(artifact, file_record, raw)
        validate_image(
            raw=raw, expected_sha256=file_record.sha256, expected_size=file_record.size_bytes,
            mime_type=file_record.mime_type,
        )
        total_bytes += len(raw)
        check_paper_image_budget(total_bytes)
        result.append(_SourceFigure(material={
            "source_artifact_id": str(artifact.id), "source_file_id": str(file_record.id),
            "reference_path": reference.path, "position": reference.position, "role": value.get("role"),
            "option_label": value.get("option_label"), "sha256": file_record.sha256,
            "size_bytes": file_record.size_bytes, "mime_type": file_record.mime_type,
        }, raw=raw))
    return tuple(result)


async def _material(
    db: AsyncSession, question: Question, *, matching_basis: dict[str, Any], storage_root: Path,
    passages: dict[UUID, ReadingPassage] | None = None,
) -> tuple[dict[str, Any], tuple[_SourceFigure, ...], str]:
    figures = await _source_figures(db, question, storage_root=storage_root)
    raw_payload = {
        "question_number": question.question_number, "question_type": question.question_type,
        "subject": question.subject, "stage": question.stage, "grade": question.grade,
        "stem_text": question.stem_text, "options_json": question.options_json,
        "answer_text": question.answer_text,
        "solution_text": question.solution_text,
        "notes_text": question.notes_text, "formulas": question.formulas,
        "content_provenance": _public_provenance(question),
        "figures": [figure.material for figure in figures],
        "metadata": await _metadata(db, question), "sources": await _sources(db, question),
        "matching_basis": matching_basis,
    }
    if question.english_question_kind is not None:
        raw_payload["english_question_kind"] = question.english_question_kind
    if question.english_question_kind == READING:
        if passages is None:
            passages = await formal_reading_passages(db, [question.id])
        if question.id in passages:
            raw_payload["english_reading_passage"] = passages[question.id]
    # 仅在分析或点睛非空时写入快照载荷，保持历史不含这两字段的已组卷哈希稳定。
    if getattr(question, "analysis_text", None) is not None:
        raw_payload["analysis_text"] = question.analysis_text
    if getattr(question, "key_point_text", None) is not None:
        raw_payload["key_point_text"] = question.key_point_text
    payload = _freeze(raw_payload)
    digest = canonical_hash({"schema_version": 1, "source_question_id": str(question.id), "payload": payload})
    return payload, figures, digest


async def current_source_hash(
    db: AsyncSession, question: Question, *, matching_basis: dict[str, Any],
    passages: dict[UUID, ReadingPassage] | None = None,
) -> str:
    """Read the same source material; never create snapshots, files or resource IDs."""
    _, _, digest = await _material(
        db, question, matching_basis=matching_basis, storage_root=settings.STORAGE_ROOT, passages=passages,
    )
    return digest


async def capture_question(
    db: AsyncSession, question: Question, *, matching_basis: dict[str, Any], storage_root: Path,
    passages: dict[UUID, ReadingPassage] | None = None,
) -> CapturedQuestion:
    """Validate all source figures before copying; flush but leave transaction ownership to caller."""
    payload, source_figures, digest = await _material(
        db, question, matching_basis=matching_basis, storage_root=storage_root, passages=passages,
    )
    snapshot_id = uuid4()
    figures = []
    for source in source_figures:
        material = source.material
        copied = copy_verified_image(
            raw=source.raw, expected_sha256=material["sha256"], expected_size=material["size_bytes"],
            mime_type=material["mime_type"], storage_root=storage_root,
        )
        figures.append(CapturedFigure(
            id=copied.id, position=material["position"], role=material["role"],
            option_label=material["option_label"], mime_type=copied.mime_type,
            size_bytes=copied.size_bytes, sha256=copied.sha256, storage_key=copied.storage_key,
        ))
    if "presentation" in payload["content_provenance"]:
        from app.services.questions.pdf_presentation import remap_snapshot
        remap_snapshot(payload["content_provenance"], {
            source.material["source_artifact_id"]: str(figure.id)
            for source, figure in zip(source_figures, figures, strict=True)
        })
    payload["figures"] = [{
        "artifact_id": str(figure.id), "path": f"题图 {figure.position + 1}",
        "role": figure.role, "option_label": figure.option_label,
    } for figure in figures]
    db.add(ComposerSnapshot(
        id=snapshot_id, source_question_id=question.id, source_version=question.version,
        schema_version=1, source_hash=digest, payload=_freeze(payload),
    ))
    db.add_all([ComposerResource(
        id=figure.id, storage_key=figure.storage_key, sha256=figure.sha256,
        mime_type=figure.mime_type, size_bytes=figure.size_bytes,
    ) for figure in figures])
    # Make the two parents visible to the unit-of-work before association rows;
    # there are deliberately no ORM relationships to the live source entities.
    await db.flush()
    db.add_all([ComposerSnapshotFigure(
        snapshot_id=snapshot_id, position=figure.position, resource_id=figure.id,
        role=figure.role, option_label=figure.option_label,
    ) for figure in figures])
    await db.flush()
    return CapturedQuestion(
        snapshot_id=snapshot_id, source_question_id=question.id, source_version=question.version,
        source_hash=digest, payload=_freeze(payload), figures=tuple(figures),
    )
