"""Persist parsed ZJW source questions with version provenance."""

from __future__ import annotations

from dataclasses import dataclass
import uuid
from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.zjw_source_question import ZjwSourceQuestion
from app.services.zjw.parser import ParsedPaper, ParsedSourceQuestion


@dataclass(frozen=True)
class SourceQuestionArtifactPaths:
    """Storage paths for one parsed source question."""

    raw_html_path: str
    answer_html_path: str | None = None
    solution_html_path: str | None = None
    preview_html_path: str | None = None
    preview_png_path: str | None = None


async def persist_parsed_source_questions(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    paper_id: uuid.UUID,
    import_batch_id: uuid.UUID,
    origin_input_id: uuid.UUID,
    parsed_paper: ParsedPaper,
    artifact_paths_by_order: Mapping[int, SourceQuestionArtifactPaths],
) -> list[ZjwSourceQuestion]:
    """Create source-question rows for one parsed paper version."""

    rows = [
        build_source_question_record(
            tenant_id=tenant_id,
            paper_id=paper_id,
            import_batch_id=import_batch_id,
            origin_input_id=origin_input_id,
            source_site=parsed_paper.source_site,
            question=question,
            artifact_paths=artifact_paths_by_order[question.source_order],
        )
        for question in parsed_paper.questions
    ]
    db.add_all(rows)
    await db.flush()
    return rows


def build_source_question_record(
    *,
    tenant_id: uuid.UUID,
    paper_id: uuid.UUID,
    import_batch_id: uuid.UUID,
    origin_input_id: uuid.UUID,
    source_site: str,
    question: ParsedSourceQuestion,
    artifact_paths: SourceQuestionArtifactPaths,
) -> ZjwSourceQuestion:
    """Build one ORM source-question row from parser output."""

    return ZjwSourceQuestion(
        tenant_id=tenant_id,
        paper_id=paper_id,
        import_batch_id=import_batch_id,
        origin_input_id=origin_input_id,
        source_site=source_site,
        source_url=question.source_url,
        external_question_id=question.external_question_id,
        source_version=question.source_version,
        is_current=question.is_current,
        source_order=question.source_order,
        question_no=question.question_no,
        question_no_norm=question.question_no_norm,
        display_question_no=question.display_question_no,
        section_title=question.section_title,
        question_type_source=question.question_type_source,
        question_type_norm=question.question_type_norm,
        difficulty_coefficient=question.difficulty_coefficient,
        difficulty_hint=question.difficulty_hint,
        knowledge_points_json=question.knowledge_points,
        remark=question.remark,
        raw_html_path=artifact_paths.raw_html_path,
        answer_html_path=artifact_paths.answer_html_path,
        solution_html_path=artifact_paths.solution_html_path,
        preview_html_path=artifact_paths.preview_html_path,
        preview_png_path=artifact_paths.preview_png_path,
        raw_text=question.raw_text,
        dom_hash=question.dom_hash,
        text_hash=question.text_hash,
        metadata_json=question.metadata,
        quality_flags_json=question.quality_flags,
        status="parsed",
    )
