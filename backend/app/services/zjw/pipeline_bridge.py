"""Synchronous bridge from the import pipeline into ZJW splitting."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
import json
from typing import Any, TYPE_CHECKING
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models.file import File
from app.pipeline.llm_splitter import split_pages_with_llm
from app.pipeline.markdown_splitter import QuestionCandidate
from app.services.zjw.paper_rule_splitter import RULE_VERSION, ZjwRuleSplitMatch
from app.services.zjw.split_strategy_router import ZjwSplitRequest, ZjwRoutedSplit, run_zjw_split
from app.services.zjw.storage_paths import ZjwArtifactPaths

if TYPE_CHECKING:
    from app.models.ocr_block import OcrBlock
    from app.models.parsed_page import ParsedPage
    from app.models.processing_task import ProcessingTask
    from app.models.question_draft import QuestionDraft
    from app.models.zjw_paper_render import ZjwPaperRender
    from app.models.zjw_question_draft_link import ZjwQuestionDraftLink
    from app.models.zjw_source_paper import ZjwSourcePaper
    from app.models.zjw_source_question import ZjwSourceQuestion
    from app.models.zjw_split_run import ZjwSplitRun
else:
    OcrBlock = ParsedPage = ProcessingTask = QuestionDraft = Any
    ZjwPaperRender = ZjwQuestionDraftLink = ZjwSourcePaper = Any
    ZjwSourceQuestion = ZjwSplitRun = Any


class ZjwPipelineContextAmbiguousError(RuntimeError):
    """Raised when a ZJW file/task cannot resolve one render version."""


@dataclass(frozen=True)
class ZjwPipelineSplitResult:
    """ZJW split-stage result returned to the existing import pipeline."""

    render_id: uuid.UUID
    split_run_id: uuid.UUID
    drafts: list[QuestionDraft] = field(default_factory=list)
    failed_link_ids: list[uuid.UUID] = field(default_factory=list)
    route: str = "paper_rule"


def has_zjw_render_context(session: Session, *, tenant_id: uuid.UUID, file_id: uuid.UUID) -> bool:
    """Return whether a file is associated with any rendered ZJW paper."""

    count = session.execute(
        select(func.count(ZjwPaperRender.id)).where(
            ZjwPaperRender.tenant_id == tenant_id,
            ZjwPaperRender.file_id == file_id,
            ZjwPaperRender.status == "rendered",
        )
    ).scalar_one()
    return bool(count)


def load_current_zjw_draft_ids(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    file_id: uuid.UUID,
    task_id: uuid.UUID,
) -> list[str]:
    """Load draft ids for the current ZJW split run, not every draft on the file."""

    split_run = _current_split_run_for_task(
        session,
        tenant_id=tenant_id,
        file_id=file_id,
        task_id=task_id,
    )
    if split_run is None:
        return []

    draft_ids = session.execute(
        select(ZjwQuestionDraftLink.draft_id)
        .join(
            ZjwSourceQuestion,
            ZjwSourceQuestion.id == ZjwQuestionDraftLink.source_question_id,
        )
        .where(
            ZjwQuestionDraftLink.tenant_id == tenant_id,
            ZjwQuestionDraftLink.split_run_id == split_run.id,
            ZjwQuestionDraftLink.status == "active",
            ZjwQuestionDraftLink.draft_id.is_not(None),
        )
        .order_by(ZjwSourceQuestion.source_order)
    ).scalars()
    return [str(draft_id) for draft_id in draft_ids]


def try_run_zjw_split_stage(
    session: Session,
    *,
    file: File,
    task: ProcessingTask,
) -> ZjwPipelineSplitResult | None:
    """Run ZJW split and draft build when the file belongs to a ZJW render."""

    render = _current_render_for_task(
        session,
        tenant_id=file.tenant_id,
        file_id=file.id,
        task_id=task.id,
    )
    if render is None:
        return None
    if render.processing_task_id is None:
        render.processing_task_id = task.id
        session.flush()

    paper = session.get(ZjwSourcePaper, render.paper_id)
    if paper is None or paper.tenant_id != file.tenant_id:
        raise ValueError("ZJW render source paper not found")

    source_questions = _source_questions_for_render(session, render=render)
    if not source_questions:
        raise ValueError("ZJW render has no source questions for split")

    full_markdown = _read_full_markdown(session, file.id)
    ocr_blocks = _ocr_blocks_for_file(session, file_id=file.id)
    routed = run_zjw_split(
        ZjwSplitRequest(
            document_type=paper.document_type,
            split_strategy=paper.split_strategy,
            source_questions=source_questions,
            full_markdown=full_markdown,
            ocr_blocks=ocr_blocks,
        ),
        handout_llm_splitter=lambda markdown: _split_handout_with_existing_llm(
            markdown,
            source_questions=source_questions,
            ocr_blocks=ocr_blocks,
        ),
    )
    split_run = _persist_routed_split_result(
        session,
        paper=paper,
        render=render,
        task=task,
        source_questions=source_questions,
        full_markdown=full_markdown,
        routed=routed,
    )
    draft_result = _build_question_drafts_for_split_run_sync(
        session,
        tenant_id=file.tenant_id,
        split_run_id=split_run.id,
    )
    return ZjwPipelineSplitResult(
        render_id=render.id,
        split_run_id=split_run.id,
        drafts=draft_result.drafts,
        failed_link_ids=draft_result.failed_link_ids,
        route=routed.route,
    )


def _build_question_drafts_for_split_run_sync(*args, **kwargs):
    from app.services.zjw.draft_builder import build_question_drafts_for_split_run_sync

    return build_question_drafts_for_split_run_sync(*args, **kwargs)


def _current_render_for_task(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    file_id: uuid.UUID,
    task_id: uuid.UUID,
) -> ZjwPaperRender | None:
    explicit = list(
        session.execute(
            select(ZjwPaperRender)
            .where(
                ZjwPaperRender.tenant_id == tenant_id,
                ZjwPaperRender.file_id == file_id,
                ZjwPaperRender.processing_task_id == task_id,
                ZjwPaperRender.status == "rendered",
            )
            .order_by(ZjwPaperRender.created_at.desc(), ZjwPaperRender.id.desc())
        ).scalars()
    )
    if len(explicit) > 1:
        raise ZjwPipelineContextAmbiguousError(
            "ZJW_CONTEXT_AMBIGUOUS: multiple rendered ZJW contexts are bound to this task"
        )
    if explicit:
        return explicit[0]

    candidates = list(
        session.execute(
            select(ZjwPaperRender)
            .where(
                ZjwPaperRender.tenant_id == tenant_id,
                ZjwPaperRender.file_id == file_id,
                ZjwPaperRender.status == "rendered",
            )
            .order_by(ZjwPaperRender.created_at.desc(), ZjwPaperRender.id.desc())
        ).scalars()
    )
    if not candidates:
        return None
    if len(candidates) > 1:
        raise ZjwPipelineContextAmbiguousError(
            "ZJW_CONTEXT_AMBIGUOUS: multiple rendered ZJW contexts share this file"
        )
    return candidates[0]


def _current_render_for_file(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    file_id: uuid.UUID,
) -> ZjwPaperRender | None:
    candidates = list(
        session.execute(
            select(ZjwPaperRender)
            .where(
                ZjwPaperRender.tenant_id == tenant_id,
                ZjwPaperRender.file_id == file_id,
                ZjwPaperRender.status == "rendered",
            )
            .order_by(ZjwPaperRender.created_at.desc(), ZjwPaperRender.id.desc())
        ).scalars()
    )
    if len(candidates) > 1:
        raise ZjwPipelineContextAmbiguousError(
            "ZJW_CONTEXT_AMBIGUOUS: multiple rendered ZJW contexts share this file"
        )
    return candidates[0] if candidates else None


def _current_split_run_for_task(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    file_id: uuid.UUID,
    task_id: uuid.UUID,
) -> ZjwSplitRun | None:
    return session.execute(
        select(ZjwSplitRun)
        .where(
            ZjwSplitRun.tenant_id == tenant_id,
            ZjwSplitRun.file_id == file_id,
            ZjwSplitRun.processing_task_id == task_id,
            ZjwSplitRun.status.in_(("succeeded", "partial", "running")),
        )
        .order_by(ZjwSplitRun.created_at.desc(), ZjwSplitRun.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def _source_questions_for_render(session: Session, *, render: ZjwPaperRender) -> list[ZjwSourceQuestion]:
    return list(
        session.execute(
            select(ZjwSourceQuestion)
            .where(
                ZjwSourceQuestion.tenant_id == render.tenant_id,
                ZjwSourceQuestion.paper_id == render.paper_id,
                ZjwSourceQuestion.source_version == render.source_version,
            )
            .order_by(ZjwSourceQuestion.source_order)
        ).scalars()
    )


def _ocr_blocks_for_file(session: Session, *, file_id: uuid.UUID) -> list[OcrBlock]:
    return list(
        session.execute(
            select(OcrBlock)
            .where(OcrBlock.file_id == file_id)
            .order_by(OcrBlock.page_no, OcrBlock.reading_order)
        ).scalars()
    )


def _read_full_markdown(session: Session, file_id: uuid.UUID) -> str:
    storage_root = settings.STORAGE_ROOT / str(file_id)
    for path in (
        storage_root / "mineru_output" / "full.md",
        storage_root / "mineru_output_pdf_fallback" / "full.md",
    ):
        if path.exists():
            return path.read_text(encoding="utf-8")

    pages = session.execute(
        select(ParsedPage).where(ParsedPage.file_id == file_id).order_by(ParsedPage.page_no)
    ).scalars()
    chunks: list[str] = []
    for page in pages:
        if page.raw_markdown:
            chunks.append(page.raw_markdown)
            continue
        if page.markdown_path:
            candidate = settings.STORAGE_ROOT / str(file_id) / page.markdown_path
            if candidate.exists():
                chunks.append(candidate.read_text(encoding="utf-8"))
                continue
            candidate = settings.STORAGE_ROOT / str(file_id) / "mineru_output" / page.markdown_path
            if candidate.exists():
                chunks.append(candidate.read_text(encoding="utf-8"))
                continue
            candidate = settings.STORAGE_ROOT / page.markdown_path
            if candidate.exists():
                chunks.append(candidate.read_text(encoding="utf-8"))
    if chunks:
        return "\n\n".join(chunks)
    raise FileNotFoundError(f"full.md not found for file {file_id}")


def _split_handout_with_existing_llm(
    markdown: str,
    *,
    source_questions: list[ZjwSourceQuestion],
    ocr_blocks: list[OcrBlock],
) -> list[ZjwRuleSplitMatch]:
    page_payloads = _page_payloads_for_handout(markdown=markdown, ocr_blocks=ocr_blocks)
    candidates = asyncio.run(split_pages_with_llm(page_payloads, markdown))
    return _handout_candidates_to_matches(
        candidates,
        source_questions=source_questions,
        full_markdown=markdown,
    )


def _page_payloads_for_handout(
    *,
    markdown: str,
    ocr_blocks: list[OcrBlock],
) -> list[tuple[int, str]]:
    if not ocr_blocks:
        return [(1, markdown)]
    grouped: dict[int, list[tuple[int, str]]] = {}
    for block in ocr_blocks:
        text = (block.markdown_text or block.text or "").strip()
        if not text:
            continue
        grouped.setdefault(block.page_no, []).append((block.reading_order, text))
    if not grouped:
        return [(1, markdown)]
    return [
        (page_no, "\n\n".join(text for _, text in sorted(items, key=lambda item: item[0])))
        for page_no, items in sorted(grouped.items())
    ]


def _handout_candidates_to_matches(
    candidates: list[QuestionCandidate],
    *,
    source_questions: list[ZjwSourceQuestion],
    full_markdown: str,
) -> list[ZjwRuleSplitMatch]:
    ordered_questions = sorted(source_questions, key=lambda question: question.source_order)
    used_question_ids: set[uuid.UUID] = set()
    matches: list[ZjwRuleSplitMatch] = []
    cursor = 0
    for candidate in candidates:
        source_question = _source_question_for_handout_candidate(
            candidate,
            ordered_questions=ordered_questions,
            used_question_ids=used_question_ids,
        )
        if source_question is None:
            continue
        used_question_ids.add(source_question.id)
        raw_markdown = (candidate.raw_markdown or candidate.stem_text or "").strip()
        start, end, stem_markdown = _candidate_markdown_span(
            full_markdown,
            raw_markdown=raw_markdown,
            cursor=cursor,
        )
        cursor = max(cursor, end)
        page_range = _candidate_page_range(candidate)
        matches.append(
            ZjwRuleSplitMatch(
                source_question=source_question,
                stem_markdown=stem_markdown,
                markdown_span={"start": start, "end": end},
                page_range=page_range,
                block_ids=[],
                confidence=Decimal("0.82") if raw_markdown else Decimal("0.72"),
                evidence={
                    "rule_version": "zjw-handout-llm-v1",
                    "strategy": "llm",
                    "question_no": candidate.question_no,
                    "source_order": source_question.source_order,
                    "question_type": candidate.question_type,
                },
                warnings=[] if raw_markdown else ["llm_candidate_missing_markdown"],
            )
        )
    return matches


def _source_question_for_handout_candidate(
    candidate: QuestionCandidate,
    *,
    ordered_questions: list[ZjwSourceQuestion],
    used_question_ids: set[uuid.UUID],
) -> ZjwSourceQuestion | None:
    if candidate.question_no is not None:
        for question in ordered_questions:
            if (
                question.id not in used_question_ids
                and question.question_no_norm == candidate.question_no
            ):
                return question
    unused = [question for question in ordered_questions if question.id not in used_question_ids]
    return unused[0] if unused else None


def _candidate_markdown_span(
    full_markdown: str,
    *,
    raw_markdown: str,
    cursor: int,
) -> tuple[int, int, str]:
    if raw_markdown:
        start = full_markdown.find(raw_markdown, cursor)
        if start < 0:
            start = full_markdown.find(raw_markdown)
        if start >= 0:
            end = start + len(raw_markdown)
            return start, end, raw_markdown
    start = max(0, min(cursor, len(full_markdown)))
    end = len(full_markdown)
    return start, end, full_markdown[start:end].strip()


def _candidate_page_range(candidate: QuestionCandidate) -> list[int]:
    if candidate.source_page_start is None and candidate.source_page_end is None:
        return []
    start = candidate.source_page_start or candidate.source_page_end or 1
    end = candidate.source_page_end or start
    return list(range(start, end + 1))


def _persist_routed_split_result(
    session: Session,
    *,
    paper: ZjwSourcePaper,
    render: ZjwPaperRender,
    task: ProcessingTask,
    source_questions: list[ZjwSourceQuestion],
    full_markdown: str,
    routed: ZjwRoutedSplit,
) -> ZjwSplitRun:
    if render.file_id is None:
        raise ValueError("render.file_id is required before persisting a split run")

    matched_ids = {match.source_question.id for match in routed.matches}
    unmatched_ids = [question.id for question in source_questions if question.id not in matched_ids]
    report = {
        **routed.report,
        "route": routed.route,
        "expected": len(source_questions),
        "matched": len(routed.matches),
        "unmatched": len(unmatched_ids),
    }
    status = _split_status(matched_count=len(routed.matches), unmatched_count=len(unmatched_ids))
    split_run = ZjwSplitRun(
        tenant_id=paper.tenant_id,
        paper_id=paper.id,
        import_batch_id=render.import_batch_id,
        origin_input_id=render.origin_input_id,
        source_version=render.source_version,
        render_id=render.id,
        file_id=render.file_id,
        processing_task_id=task.id,
        document_type=paper.document_type,
        split_strategy=paper.split_strategy,
        rule_version=RULE_VERSION if routed.route == "paper_rule" else "zjw-handout-llm-v1",
        mineru_markdown_hash=hashlib.sha256(full_markdown.encode("utf-8")).hexdigest(),
        question_count_expected=report["expected"],
        question_count_matched=report["matched"],
        low_confidence_count=sum(1 for match in routed.matches if match.warnings),
        split_report_json=report,
        status=status,
    )
    session.add(split_run)
    session.flush()

    report_path = ZjwArtifactPaths.from_settings().split_report_path(
        paper.tenant_id,
        paper.id,
        split_run.id,
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report = {**report, "split_report_path": str(report_path)}
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    split_run.split_report_json = report

    for match in routed.matches:
        _supersede_active_link(
            session,
            tenant_id=paper.tenant_id,
            source_question_id=match.source_question.id,
        )
        link = ZjwQuestionDraftLink(
            tenant_id=paper.tenant_id,
            source_question_id=match.source_question.id,
            split_run_id=split_run.id,
            file_id=render.file_id,
            processing_task_id=task.id,
            markdown_hash=match.markdown_hash,
            markdown_span_json=match.markdown_span,
            page_range_json=match.page_range,
            block_ids_json=match.block_ids,
            split_evidence_json={**match.evidence, "warnings": match.warnings},
            split_confidence=match.confidence,
            metadata_snapshot=_metadata_snapshot(match.source_question),
            status="active",
        )
        session.add(link)
        match.source_question.status = "matched"
        match.source_question.current_split_run_id = split_run.id

    for source_question in source_questions:
        if source_question.id in unmatched_ids:
            source_question.status = "failed"
            source_question.error_code = "ZJW_SPLIT_LOW_CONFIDENCE"
            source_question.error_message = "未在整卷 Markdown 中匹配到题号 anchor"

    session.flush()
    return split_run


def _split_status(*, matched_count: int, unmatched_count: int) -> str:
    if not matched_count:
        return "failed"
    if unmatched_count:
        return "partial"
    return "succeeded"


def _supersede_active_link(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    source_question_id: uuid.UUID,
) -> None:
    links = session.execute(
        select(ZjwQuestionDraftLink).where(
            ZjwQuestionDraftLink.tenant_id == tenant_id,
            ZjwQuestionDraftLink.source_question_id == source_question_id,
            ZjwQuestionDraftLink.status == "active",
        )
    ).scalars()
    for link in links:
        link.status = "superseded"


def _metadata_snapshot(question: ZjwSourceQuestion) -> dict:
    return {
        "source_question_id": str(question.id),
        "source_version": question.source_version,
        "question_no": question.question_no,
        "question_type_source": question.question_type_source,
        "question_type_norm": question.question_type_norm,
        "difficulty_coefficient": str(question.difficulty_coefficient)
        if question.difficulty_coefficient is not None
        else None,
        "difficulty_hint": question.difficulty_hint,
        "knowledge_points": question.knowledge_points_json,
        "quality_flags": question.quality_flags_json,
    }
