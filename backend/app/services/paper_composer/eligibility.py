"""明确的学科、学段与上海来源卷资格及只读配图完整性检查，不从题文推断学段或归属。"""

from __future__ import annotations

import re

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import File, Paper, ProcessingArtifact, Question
from app.services.composer_snapshots.capture import checked_figure_references
from app.services.composer_snapshots.storage import IMAGE_SUFFIXES, MAX_IMAGE_BYTES
from app.services.paper_composer.types import EnglishGrade, ShanghaiRolloutSubject
from app.utils.errors import BusinessError, ErrorCode

_EXPLICIT_HIGH_SCHOOL_STAGES = frozenset({"high_school", "高中"})
_HIGH_SCHOOL_GRADES = frozenset({"grade_10", "grade_11", "grade_12", "高一", "高二", "高三"})
_QUESTION_TYPES = frozenset({"choice", "fill_blank", "subjective", "proof"})
_ENGLISH_QUESTION_TYPES = frozenset({"choice", "fill_blank", "subjective"})
ENGLISH_GRADE_ALIASES: dict[EnglishGrade, tuple[str, ...]] = {
    "高一": ("高一", "grade_10"),
    "高二": ("高二", "grade_11"),
    "高三": ("高三", "grade_12"),
}
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def normalized_text(value: object) -> str | None:
    return value.strip().casefold() if isinstance(value, str) else None


def valid_digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def is_shanghai_region(value: object) -> bool:
    return isinstance(value, str) and value.strip().startswith("上海")


def is_eligible_shanghai_source_paper(
    paper: Paper, *, subject: ShanghaiRolloutSubject, grade: EnglishGrade,
) -> bool:
    """同一条来源卷必须同时满足指定学科、明确高中学段、所选年级与上海地区。"""
    aliases = ENGLISH_GRADE_ALIASES.get(grade)
    if aliases is None or subject not in {"english", "physics"}:
        return False
    return (
        normalized_text(paper.subject) == subject
        and normalized_text(paper.stage) in _EXPLICIT_HIGH_SCHOOL_STAGES
        and normalized_text(paper.grade) in aliases
        and is_shanghai_region(paper.region)
    )


def is_eligible_english_source_paper(paper: Paper, *, grade: EnglishGrade) -> bool:
    """同一条来源卷必须同时满足英语学科、明确高中学段、所选年级与上海地区。"""
    return is_eligible_shanghai_source_paper(paper, subject="english", grade=grade)


def shanghai_question_exclusion_reason(
    question: Question, *, subject: ShanghaiRolloutSubject,
) -> str | None:
    """上海高中新推学科主记录资格检查：须为未合并的同科正式题，且主记录学段或年级不冲突。"""
    if getattr(question, "merged_into_id", None) is not None:
        return "question_merged"
    if normalized_text(question.subject) != subject:
        return f"subject_not_{subject}"
    if question.stage is not None:
        stage = normalized_text(question.stage)
        if stage is None or (stage and stage not in _EXPLICIT_HIGH_SCHOOL_STAGES):
            return "stage_not_high_school"
    if question.grade is not None:
        grade = normalized_text(question.grade)
        if grade is None or (grade and grade not in _HIGH_SCHOOL_GRADES):
            return "grade_not_high_school"
    if question.quality_status != "active":
        return "quality_not_active"
    if question.question_type not in _ENGLISH_QUESTION_TYPES:
        return "question_type_unsupported"
    return None


def english_question_exclusion_reason(question: Question) -> str | None:
    """英语主记录资格检查：须为未合并的英语正式题，且主记录学段或年级不冲突。"""
    return shanghai_question_exclusion_reason(question, subject="english")


def base_exclusion_reason(question: Question) -> str | None:
    """每题只记一个基础排除原因，便于不含题文的计数诊断。"""
    if normalized_text(question.subject) != "math":
        return "subject_not_math"
    if normalized_text(question.stage) not in _EXPLICIT_HIGH_SCHOOL_STAGES:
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
        file_record.mime_type not in IMAGE_SUFFIXES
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
    has_stem_figure = False
    async for reference, value in checked_figure_references(db, question, invalid=_invalid_figures):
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


__all__ = [
    "ENGLISH_GRADE_ALIASES",
    "english_question_exclusion_reason",
    "explicit_high_school_math",
    "is_eligible_english_source_paper",
    "is_eligible_shanghai_source_paper",
    "is_shanghai_region",
    "shanghai_question_exclusion_reason",
]
