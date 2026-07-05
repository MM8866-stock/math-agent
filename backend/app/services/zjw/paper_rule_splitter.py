"""Rule-based splitting for ZJW pure-paper imports."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
import json
import re
from pathlib import Path
from typing import Iterable
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ocr_block import OcrBlock
from app.models.zjw_paper_render import ZjwPaperRender
from app.models.zjw_question_draft_link import ZjwQuestionDraftLink
from app.models.zjw_source_question import ZjwSourceQuestion
from app.models.zjw_split_run import ZjwSplitRun


RULE_VERSION = "zjw-paper-rules-v1"


@dataclass(frozen=True)
class ZjwRuleSplitMatch:
    """One source question matched to a Markdown span."""

    source_question: ZjwSourceQuestion
    stem_markdown: str
    markdown_span: dict[str, int]
    page_range: list[int]
    block_ids: list[str]
    confidence: Decimal
    evidence: dict
    warnings: list[str] = field(default_factory=list)

    @property
    def markdown_hash(self) -> str:
        return hashlib.sha256(self.stem_markdown.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ZjwRuleSplitResult:
    """Result of one pure-paper rule split."""

    matches: list[ZjwRuleSplitMatch]
    unmatched_source_question_ids: list[uuid.UUID]
    report: dict

    @property
    def status(self) -> str:
        if not self.matches:
            return "failed"
        if self.unmatched_source_question_ids:
            return "partial"
        return "succeeded"


def split_pure_paper_questions(
    *,
    source_questions: Iterable[ZjwSourceQuestion],
    full_markdown: str,
    ocr_blocks: Iterable[OcrBlock] = (),
) -> ZjwRuleSplitResult:
    """Split a ZJW pure paper by source question order and Markdown anchors."""

    ordered_questions = sorted(source_questions, key=lambda question: question.source_order)
    anchors = _find_question_anchors(full_markdown, ordered_questions)
    blocks = list(ocr_blocks)
    matches: list[ZjwRuleSplitMatch] = []
    unmatched: list[uuid.UUID] = []

    for index, question in enumerate(ordered_questions):
        start = anchors.get(question.id)
        if start is None:
            question.status = "failed"
            question.error_code = "ZJW_SPLIT_LOW_CONFIDENCE"
            question.error_message = "未在整卷 Markdown 中匹配到题号 anchor"
            unmatched.append(question.id)
            continue
        next_start = _next_anchor_position(anchors, ordered_questions[index + 1 :])
        end = next_start if next_start is not None else len(full_markdown)
        stem_markdown = full_markdown[start:end].strip()
        page_range, block_ids = _locate_blocks(question, blocks)
        confidence = _confidence_for(question, stem_markdown, page_range)
        warnings = [] if confidence >= Decimal("0.80") else ["low_confidence"]
        matches.append(
            ZjwRuleSplitMatch(
                source_question=question,
                stem_markdown=stem_markdown,
                markdown_span={"start": start, "end": end},
                page_range=page_range,
                block_ids=block_ids,
                confidence=confidence,
                evidence={
                    "rule_version": RULE_VERSION,
                    "anchor": question.question_no,
                    "source_order": question.source_order,
                    "section_title": question.section_title,
                    "question_type": question.question_type_norm,
                    "answer_html_available": bool(question.answer_html_path),
                    "solution_html_available": bool(question.solution_html_path),
                },
                warnings=warnings,
            )
        )

    return ZjwRuleSplitResult(
        matches=matches,
        unmatched_source_question_ids=unmatched,
        report={
            "rule_version": RULE_VERSION,
            "expected": len(ordered_questions),
            "matched": len(matches),
            "unmatched": len(unmatched),
            "strategy": "rule",
        },
    )


async def persist_rule_split_result(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    paper_id: uuid.UUID,
    import_batch_id: uuid.UUID,
    origin_input_id: uuid.UUID,
    source_version: int,
    render: ZjwPaperRender,
    processing_task_id: uuid.UUID | None,
    full_markdown: str,
    result: ZjwRuleSplitResult,
    split_report_path: Path | None = None,
) -> ZjwSplitRun:
    """Persist split run and source-question link evidence."""

    if render.file_id is None:
        raise ValueError("render.file_id is required before persisting a split run")
    report = dict(result.report)
    if split_report_path is not None:
        split_report_path.parent.mkdir(parents=True, exist_ok=True)
        split_report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        report["split_report_path"] = str(split_report_path)

    split_run = ZjwSplitRun(
        tenant_id=tenant_id,
        paper_id=paper_id,
        import_batch_id=import_batch_id,
        origin_input_id=origin_input_id,
        source_version=source_version,
        render_id=render.id,
        file_id=render.file_id,
        processing_task_id=processing_task_id,
        document_type="pure_paper",
        split_strategy="rule",
        rule_version=RULE_VERSION,
        mineru_markdown_hash=hashlib.sha256(full_markdown.encode("utf-8")).hexdigest(),
        question_count_expected=report["expected"],
        question_count_matched=report["matched"],
        low_confidence_count=sum(1 for match in result.matches if match.warnings),
        split_report_json=report,
        status=result.status,
    )
    db.add(split_run)
    await db.flush()

    for match in result.matches:
        await _supersede_active_link(db, tenant_id=tenant_id, source_question_id=match.source_question.id)
        link = ZjwQuestionDraftLink(
            tenant_id=tenant_id,
            source_question_id=match.source_question.id,
            split_run_id=split_run.id,
            file_id=render.file_id,
            processing_task_id=processing_task_id,
            markdown_hash=match.markdown_hash,
            markdown_span_json=match.markdown_span,
            page_range_json=match.page_range,
            block_ids_json=match.block_ids,
            split_evidence_json={**match.evidence, "warnings": match.warnings},
            split_confidence=match.confidence,
            metadata_snapshot=_metadata_snapshot(match.source_question),
            status="active",
        )
        db.add(link)
        match.source_question.status = "matched"
        match.source_question.current_split_run_id = split_run.id

    await db.flush()
    return split_run


def _find_question_anchors(
    full_markdown: str,
    questions: list[ZjwSourceQuestion],
) -> dict[uuid.UUID, int]:
    anchors: dict[uuid.UUID, int] = {}
    for question in questions:
        if question.question_no_norm is None:
            continue
        question_no = re.escape(str(question.question_no_norm))
        pattern = re.compile(
            rf"(?m)^[^\S\n]*(?:(?:第[^\S\n]*)?{question_no}[^\S\n]*[\.．、)]|"
            rf"[（(][^\S\n]*{question_no}[^\S\n]*[）)]|"
            rf"【题号】[^\S\n]*{question_no})[^\S\n]*"
        )
        match = pattern.search(full_markdown)
        if match:
            anchors[question.id] = match.start()
    return anchors


def _next_anchor_position(
    anchors: dict[uuid.UUID, int],
    later_questions: list[ZjwSourceQuestion],
) -> int | None:
    for question in later_questions:
        if question.id in anchors:
            return anchors[question.id]
    return None


def _locate_blocks(question: ZjwSourceQuestion, blocks: list[OcrBlock]) -> tuple[list[int], list[str]]:
    if not blocks:
        return [], []
    needles = [str(question.question_no_norm or ""), question.raw_text or ""]
    matched_blocks: list[OcrBlock] = []
    for block in blocks:
        text = block.markdown_text or block.text or ""
        if any(needle and needle in text for needle in needles):
            matched_blocks.append(block)
    page_range = sorted({block.page_no for block in matched_blocks})
    block_ids = [str(block.id) for block in matched_blocks]
    return page_range, block_ids


def _confidence_for(
    question: ZjwSourceQuestion,
    stem_markdown: str,
    page_range: list[int],
) -> Decimal:
    score = Decimal("0.72")
    if question.question_no_norm is not None:
        score += Decimal("0.12")
    if question.question_type_norm and question.question_type_norm != "unknown":
        score += Decimal("0.06")
    if page_range:
        score += Decimal("0.06")
    if 8 <= len(stem_markdown) <= 4000:
        score += Decimal("0.04")
    return min(score, Decimal("0.99"))


async def _supersede_active_link(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    source_question_id: uuid.UUID,
) -> None:
    result = await db.execute(
        select(ZjwQuestionDraftLink).where(
            ZjwQuestionDraftLink.tenant_id == tenant_id,
            ZjwQuestionDraftLink.source_question_id == source_question_id,
            ZjwQuestionDraftLink.status == "active",
        )
    )
    for link in result.scalars():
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
