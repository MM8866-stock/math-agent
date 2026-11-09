"""明确的高中数学资格及只读配图完整性检查，不从题文推断学段或归属。"""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import File, ProcessingArtifact, Question, QuestionFigureReference
from app.services.composer_snapshots.storage import MAX_IMAGE_BYTES
from app.services.questions.figure_references import (
    normalize_question_figures,
    question_figure_values,
)
from app.utils.errors import BusinessError, ErrorCode

_HIGH_SCHOOL_GRADES = frozenset({"grade_10", "grade_11", "grade_12", "高一", "高二", "高三"})
_QUESTION_TYPES = frozenset({"choice", "fill_blank", "subjective", "proof"})
_IMAGE_MIMES = frozenset({
    "image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp", "image/tiff",
})
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def normalized_text(value: object) -> str | None:
    return value.strip().casefold() if isinstance(value, str) else None


def valid_digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def base_exclusion_reason(question: Question) -> str | None:
    """每题只记一个基础排除原因，便于不含题文的计数诊断。"""
    if normalized_text(question.subject) != "math":
        return "subject_not_math"
    if normalized_text(question.stage) not in {"high_school", "高中"}:
        return "stage_not_explicit_high_school"
    if question.grade is not None:
        grade = normalized_text(question.grade)
        if grade is None or (grade and grade not in _HIGH_SCHOOL_GRADES):
            return "grade_not_high_school"
    if question.quality_status != "active":
        return "quality_not_active"
    if question.question_type not in _QUESTION_TYPES:
        return "question_type_unsupported"
    return None


def explicit_high_school_math(question: Question) -> bool:
    """仅核明确字段、正式状态与题型；配图需要异步读取当前引用另核。"""
    return base_exclusion_reason(question) is None


def _invalid_figures() -> BusinessError:
    return BusinessError(ErrorCode.VERSION_CONFLICT, "原题配图引用不完整或冲突，无法可靠组卷")


def _relative_storage_key(value: object) -> bool:
    if not isinstance(value, str) or not value or "\\" in value:
        return False
    return all(part not in {"", ".", ".."} for part in value.split("/"))


def _valid_source_metadata(artifact: ProcessingArtifact, file_record: File) -> bool:
    if (
        file_record.mime_type not in _IMAGE_MIMES
        or not valid_digest(file_record.sha256)
        or artifact.checksum != file_record.sha256
        or type(file_record.size_bytes) is not int
        or not 0 < file_record.size_bytes <= MAX_IMAGE_BYTES
        or not _relative_storage_key(file_record.storage_key)
    ):
        return False
    if artifact.artifact_type == "mineru_image":
        return True
    metadata = artifact.artifact_metadata
    return (
        artifact.artifact_type == "question_figure"
        and isinstance(metadata, dict)
        and metadata.get("derived_from") in {"confirmed_part_png", "zjw_content_asset"}
        and isinstance(metadata.get("source_part_id"), str)
        and bool(metadata["source_part_id"].strip())
        and isinstance(metadata.get("bundle_hash"), str)
        and bool(metadata["bundle_hash"].strip())
        and isinstance(metadata.get("question_key"), str)
        and bool(metadata["question_key"].strip())
    )


async def has_verified_stem(db: AsyncSession, question: Question) -> bool:
    """核所有声明配图及题干归属；不读磁盘，实际字节由快照层统一核验。"""
    references = (await db.scalars(
        select(QuestionFigureReference)
        .where(QuestionFigureReference.question_id == question.id)
        .order_by(QuestionFigureReference.position)
    )).all()
    values = await question_figure_values(db, question.id)
    if len(references) != len(values) or any(
        reference.position != index for index, reference in enumerate(references)
    ):
        raise _invalid_figures()
    mirror = (
        normalize_question_figures(question.figures)
        if question.figures is not None else None
    )
    canonical = normalize_question_figures(values) or []
    if len(canonical) != len(references) or (
        question.figures is not None and len(mirror or []) != len(canonical)
    ):
        raise _invalid_figures()
    has_stem_figure = False
    for index, (reference, value) in enumerate(zip(references, canonical)):
        if str(reference.artifact_id) != value["artifact_id"] or reference.path != value["path"]:
            raise _invalid_figures()
        if mirror is not None:
            declaration = mirror[index]
            if (
                declaration["artifact_id"] != value["artifact_id"]
                or declaration["path"] != value["path"]
                or any(
                    key in declaration and declaration[key] != value.get(key)
                    for key in ("role", "option_label")
                )
            ):
                raise _invalid_figures()
        artifact = await db.get(ProcessingArtifact, reference.artifact_id)
        if artifact is None:
            raise _invalid_figures()
        file_record = await db.get(File, artifact.file_id)
        if file_record is None or not _valid_source_metadata(artifact, file_record):
            raise _invalid_figures()
        if value.get("role") == "stem" and value.get("option_label") is None:
            has_stem_figure = True
    return (
        isinstance(question.stem_text, str) and bool(question.stem_text.strip())
    ) or has_stem_figure


__all__ = ["explicit_high_school_math"]
