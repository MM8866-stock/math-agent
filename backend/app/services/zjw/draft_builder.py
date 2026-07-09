"""Build QuestionDraft rows from ZJW split evidence."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
import uuid

from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import settings
from app.models.file import File
from app.models.parsed_page import ParsedPage
from app.models.question_draft import BindingStatus, QuestionDraft, QuestionType
from app.models.zjw_question_draft_link import ZjwQuestionDraftLink
from app.models.zjw_source_paper import ZjwSourcePaper
from app.models.zjw_source_question import ZjwSourceQuestion
from app.models.zjw_split_run import ZjwSplitRun
from app.pipeline.markdown_splitter import QuestionCandidate, split_markdown
from app.services.content_hash import question_content_hash, question_stem_hash
from app.services.files.storage import resolve_storage_path
from app.services.ingestion_quality import apply_content_quality
from app.services.zjw.source_label_provider import safe_source_label_markdown


# -----------------------------------------------------------------------------
# Markdown slice failure exception hierarchy.
#
# ZjwMarkdownSliceError 继承 ValueError 以保持向后兼容：既有 except Exception
# 和 except ValueError 仍能兜住；同时让 _classify_draft_failure 用 isinstance
# 归类 error_code，不依赖异常 message 字符串匹配。
# -----------------------------------------------------------------------------
class ZjwMarkdownSliceError(ValueError):
    """Base class for _markdown_slice failures."""


class ZjwMissingSpanError(ZjwMarkdownSliceError):
    """Span object is missing or not a dict."""


class ZjwInvalidSpanError(ZjwMarkdownSliceError):
    """Span coordinates are out of bounds or start > end."""


class ZjwEmptySliceError(ZjwMarkdownSliceError):
    """Span sliced to an empty / whitespace-only text."""


@dataclass(frozen=True)
class ZjwDraftBuildResult:
    """Result of building drafts for one split run."""

    split_run_id: uuid.UUID
    drafts: list[QuestionDraft] = field(default_factory=list)
    reused_draft_ids: list[uuid.UUID] = field(default_factory=list)
    failed_link_ids: list[uuid.UUID] = field(default_factory=list)


async def build_question_drafts_for_split_run(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    split_run_id: uuid.UUID,
) -> ZjwDraftBuildResult:
    """Create or reuse ZJW QuestionDraft rows for active split links."""

    split_run = await _load_split_run(db, tenant_id=tenant_id, split_run_id=split_run_id)
    file_rec = await _load_file(db, tenant_id=tenant_id, file_id=split_run.file_id)
    full_markdown = await _read_full_markdown(db, file_id=split_run.file_id)
    rows = await _load_active_links(db, tenant_id=tenant_id, split_run_id=split_run_id)

    drafts: list[QuestionDraft] = []
    reused: list[uuid.UUID] = []
    failed: list[uuid.UUID] = []
    for link, source_question in rows:
        if link.draft_id:
            existing = await db.get(QuestionDraft, link.draft_id)
            if existing is not None:
                drafts.append(existing)
                reused.append(existing.id)
                continue

        try:
            draft = _build_draft(
                file_rec=file_rec,
                link=link,
                source_question=source_question,
                full_markdown=full_markdown,
            )
        except Exception as exc:
            error_code = _classify_draft_failure(exc)
            link.status = "failed"
            link.error_code = error_code
            link.error_message = str(exc) or type(exc).__name__
            source_question.status = "failed"
            source_question.error_code = error_code
            source_question.error_message = link.error_message
            failed.append(link.id)
            continue

        db.add(draft)
        await db.flush()
        _attach_draft(link=link, source_question=source_question, draft=draft)
        drafts.append(draft)

    if failed:
        split_run.status = "partial" if drafts else "failed"
    elif split_run.question_count_matched < split_run.question_count_expected:
        split_run.status = "partial"
    else:
        split_run.status = "succeeded"
    await _update_paper_counts(db, split_run=split_run)
    await db.flush()
    return ZjwDraftBuildResult(
        split_run_id=split_run.id,
        drafts=drafts,
        reused_draft_ids=reused,
        failed_link_ids=failed,
    )


def build_question_drafts_for_split_run_sync(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    split_run_id: uuid.UUID,
) -> ZjwDraftBuildResult:
    """Synchronous variant used by Celery import pipeline stages."""

    split_run = _load_split_run_sync(session, tenant_id=tenant_id, split_run_id=split_run_id)
    file_rec = _load_file_sync(session, tenant_id=tenant_id, file_id=split_run.file_id)
    full_markdown = _read_full_markdown_sync(session, file_id=split_run.file_id)
    rows = _load_active_links_sync(session, tenant_id=tenant_id, split_run_id=split_run_id)

    drafts: list[QuestionDraft] = []
    reused: list[uuid.UUID] = []
    failed: list[uuid.UUID] = []
    for link, source_question in rows:
        if link.draft_id:
            existing = session.get(QuestionDraft, link.draft_id)
            if existing is not None:
                drafts.append(existing)
                reused.append(existing.id)
                continue

        try:
            draft = _build_draft(
                file_rec=file_rec,
                link=link,
                source_question=source_question,
                full_markdown=full_markdown,
            )
        except Exception as exc:
            error_code = _classify_draft_failure(exc)
            link.status = "failed"
            link.error_code = error_code
            link.error_message = str(exc) or type(exc).__name__
            source_question.status = "failed"
            source_question.error_code = error_code
            source_question.error_message = link.error_message
            failed.append(link.id)
            continue

        session.add(draft)
        session.flush()
        _attach_draft(link=link, source_question=source_question, draft=draft)
        drafts.append(draft)

    if failed:
        split_run.status = "partial" if drafts else "failed"
    elif split_run.question_count_matched < split_run.question_count_expected:
        split_run.status = "partial"
    else:
        split_run.status = "succeeded"
    _update_paper_counts_sync(session, split_run=split_run)
    session.flush()
    return ZjwDraftBuildResult(
        split_run_id=split_run.id,
        drafts=drafts,
        reused_draft_ids=reused,
        failed_link_ids=failed,
    )


async def _load_split_run(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    split_run_id: uuid.UUID,
) -> ZjwSplitRun:
    result = await db.execute(
        select(ZjwSplitRun).where(
            ZjwSplitRun.tenant_id == tenant_id,
            ZjwSplitRun.id == split_run_id,
        )
    )
    split_run = result.scalar_one_or_none()
    if split_run is None:
        raise ValueError("ZJW split run not found")
    return split_run


def _load_split_run_sync(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    split_run_id: uuid.UUID,
) -> ZjwSplitRun:
    split_run = session.execute(
        select(ZjwSplitRun).where(
            ZjwSplitRun.tenant_id == tenant_id,
            ZjwSplitRun.id == split_run_id,
        )
    ).scalar_one_or_none()
    if split_run is None:
        raise ValueError("ZJW split run not found")
    return split_run


async def _load_file(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    file_id: uuid.UUID,
) -> File:
    result = await db.execute(select(File).where(File.tenant_id == tenant_id, File.id == file_id))
    file_rec = result.scalar_one_or_none()
    if file_rec is None:
        raise ValueError("ZJW split run file not found")
    return file_rec


def _load_file_sync(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    file_id: uuid.UUID,
) -> File:
    file_rec = session.execute(
        select(File).where(File.tenant_id == tenant_id, File.id == file_id)
    ).scalar_one_or_none()
    if file_rec is None:
        raise ValueError("ZJW split run file not found")
    return file_rec


async def _load_active_links(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    split_run_id: uuid.UUID,
) -> list[tuple[ZjwQuestionDraftLink, ZjwSourceQuestion]]:
    result = await db.execute(
        select(ZjwQuestionDraftLink, ZjwSourceQuestion)
        .join(
            ZjwSourceQuestion,
            ZjwSourceQuestion.id == ZjwQuestionDraftLink.source_question_id,
        )
        .where(
            ZjwQuestionDraftLink.tenant_id == tenant_id,
            ZjwQuestionDraftLink.split_run_id == split_run_id,
            ZjwQuestionDraftLink.status == "active",
        )
        .order_by(ZjwSourceQuestion.source_order)
    )
    return list(result.all())


def _load_active_links_sync(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    split_run_id: uuid.UUID,
) -> list[tuple[ZjwQuestionDraftLink, ZjwSourceQuestion]]:
    result = session.execute(
        select(ZjwQuestionDraftLink, ZjwSourceQuestion)
        .join(
            ZjwSourceQuestion,
            ZjwSourceQuestion.id == ZjwQuestionDraftLink.source_question_id,
        )
        .where(
            ZjwQuestionDraftLink.tenant_id == tenant_id,
            ZjwQuestionDraftLink.split_run_id == split_run_id,
            ZjwQuestionDraftLink.status == "active",
        )
        .order_by(ZjwSourceQuestion.source_order)
    )
    return list(result.all())


async def _read_full_markdown(
    db: AsyncSession,
    *,
    file_id: uuid.UUID,
) -> str:
    storage_root = settings.STORAGE_ROOT / str(file_id)
    for path in (
        storage_root / "mineru_output" / "full.md",
        storage_root / "mineru_output_pdf_fallback" / "full.md",
    ):
        if path.exists():
            return path.read_text(encoding="utf-8")

    result = await db.execute(
        select(ParsedPage).where(ParsedPage.file_id == file_id).order_by(ParsedPage.page_no)
    )
    for page in result.scalars():
        if page.raw_markdown:
            return page.raw_markdown
        if page.markdown_path:
            candidate = Path(page.markdown_path)
            if candidate.exists():
                return candidate.read_text(encoding="utf-8")
    raise FileNotFoundError(f"full.md not found for file {file_id}")


def _read_full_markdown_sync(
    session: Session,
    *,
    file_id: uuid.UUID,
) -> str:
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
    for page in pages:
        if page.raw_markdown:
            return page.raw_markdown
        if page.markdown_path:
            candidate = Path(page.markdown_path)
            if candidate.exists():
                return candidate.read_text(encoding="utf-8")
    raise FileNotFoundError(f"full.md not found for file {file_id}")


def _build_draft(
    *,
    file_rec: File,
    link: ZjwQuestionDraftLink,
    source_question: ZjwSourceQuestion,
    full_markdown: str,
) -> QuestionDraft:
    stem_markdown = _markdown_slice(full_markdown, link.markdown_span_json)
    candidate = _candidate_from_markdown(stem_markdown, source_question)
    q_type = _question_type(source_question.question_type_norm or candidate.question_type)
    answer_text = _source_html_text(source_question.answer_html_path) or candidate.answer_text
    solution_text = _source_html_text(source_question.solution_html_path) or candidate.solution_text
    label_markdown = safe_source_label_markdown(source_question)
    raw_markdown = _with_source_labels(stem_markdown, label_markdown)
    confidence = _confidence(link.split_confidence)

    draft = QuestionDraft(
        file_id=file_rec.id,
        tenant_id=file_rec.tenant_id,
        question_no=source_question.question_no_norm or candidate.question_no,
        raw_markdown=raw_markdown,
        stem_text=candidate.stem_text or stem_markdown,
        options_json=candidate.options_json,
        answer_text=answer_text,
        solution_text=solution_text,
        question_type=q_type,
        stem_hash=question_stem_hash(candidate.stem_text or stem_markdown),
        content_hash=question_content_hash(
            stem_text=candidate.stem_text or stem_markdown,
            options_json=candidate.options_json,
            answer_text=answer_text,
            question_type=q_type.value,
        ),
        source_pages=_source_pages(link.page_range_json),
        source_block_ids=link.block_ids_json or None,
        confidence=confidence,
        binding_status=BindingStatus.success if link.block_ids_json else BindingStatus.low_confidence,
        binding_score=confidence,
        binding_detail={
            "source": "zjw_rule_split",
            "split_run_id": str(link.split_run_id),
            "source_question_id": str(source_question.id),
            "page_constrained": bool(link.page_range_json),
        },
    )
    apply_content_quality(draft)
    return draft


def _attach_draft(
    *,
    link: ZjwQuestionDraftLink,
    source_question: ZjwSourceQuestion,
    draft: QuestionDraft,
) -> None:
    link.draft_id = draft.id
    link.metadata_snapshot = {
        **(link.metadata_snapshot or {}),
        "draft_id": str(draft.id),
        "source_question_id": str(source_question.id),
        "source_version": source_question.source_version,
        "question_no": source_question.question_no,
        "question_type_source": source_question.question_type_source,
        "question_type_norm": source_question.question_type_norm,
        "difficulty_coefficient": str(source_question.difficulty_coefficient)
        if source_question.difficulty_coefficient is not None
        else None,
        "difficulty_hint": source_question.difficulty_hint,
        "knowledge_points": source_question.knowledge_points_json,
    }
    source_question.current_draft_id = draft.id
    source_question.status = "draft_created"


async def _update_paper_counts(db: AsyncSession, *, split_run: ZjwSplitRun) -> None:
    result = await db.execute(
        select(ZjwSourcePaper).where(
            ZjwSourcePaper.tenant_id == split_run.tenant_id,
            ZjwSourcePaper.id == split_run.paper_id,
        )
    )
    paper = result.scalar_one_or_none()
    if paper is None:
        return
    count_result = await db.execute(
        select(ZjwQuestionDraftLink).where(
            ZjwQuestionDraftLink.tenant_id == split_run.tenant_id,
            ZjwQuestionDraftLink.split_run_id == split_run.id,
            ZjwQuestionDraftLink.draft_id.is_not(None),
        )
    )
    paper.draft_count = len(count_result.scalars().all())
    paper.status = "draft_created" if paper.draft_count else "failed"


def _update_paper_counts_sync(session: Session, *, split_run: ZjwSplitRun) -> None:
    paper = session.execute(
        select(ZjwSourcePaper).where(
            ZjwSourcePaper.tenant_id == split_run.tenant_id,
            ZjwSourcePaper.id == split_run.paper_id,
        )
    ).scalar_one_or_none()
    if paper is None:
        return
    draft_ids = session.execute(
        select(ZjwQuestionDraftLink.draft_id).where(
            ZjwQuestionDraftLink.tenant_id == split_run.tenant_id,
            ZjwQuestionDraftLink.split_run_id == split_run.id,
            ZjwQuestionDraftLink.draft_id.is_not(None),
        )
    ).scalars().all()
    paper.draft_count = len(draft_ids)
    paper.status = "draft_created" if paper.draft_count else "failed"


def _markdown_slice(full_markdown: str, span: object) -> str:
    if not isinstance(span, dict):
        raise ZjwMissingSpanError("missing markdown span")
    start = int(span.get("start", 0))
    end = int(span.get("end", len(full_markdown)))
    if start < 0 or end < start or end > len(full_markdown):
        raise ZjwInvalidSpanError("invalid markdown span")
    text = full_markdown[start:end].strip()
    if not text:
        raise ZjwEmptySliceError("empty markdown slice")
    return text


def _classify_draft_failure(exc: Exception) -> str:
    """按异常类型归类失败 error_code，不依赖 message 字符串匹配。"""

    if isinstance(exc, ZjwEmptySliceError):
        return "ZJW_DRAFT_EMPTY_SLICE"
    if isinstance(exc, (ZjwInvalidSpanError, ZjwMissingSpanError)):
        return "ZJW_DRAFT_INVALID_SPAN"
    return "ZJW_DRAFT_BUILD_FAILED"


def _candidate_from_markdown(
    stem_markdown: str,
    source_question: ZjwSourceQuestion,
) -> QuestionCandidate:
    candidates = split_markdown(stem_markdown)
    if candidates:
        candidate = candidates[0]
        if candidate.question_no is None:
            candidate.question_no = source_question.question_no_norm
        return candidate
    return QuestionCandidate(
        question_no=source_question.question_no_norm,
        raw_markdown=stem_markdown,
        stem_text=stem_markdown,
        question_type=source_question.question_type_norm or "unknown",
    )


def _question_type(value: str | None) -> QuestionType:
    try:
        return QuestionType(value or "unknown")
    except ValueError:
        return QuestionType.unknown


def _source_html_text(path_value: str | None) -> str | None:
    if not path_value:
        return None
    path = resolve_storage_path(path_value)
    if not path.exists():
        return None
    html = path.read_text(encoding="utf-8")
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    return text or None


def _with_source_labels(stem_markdown: str, label_markdown: str) -> str:
    if not label_markdown:
        return stem_markdown
    return f"{stem_markdown.rstrip()}\n\n{label_markdown}"


def _source_pages(page_range: object) -> list[dict[str, int]] | None:
    if not isinstance(page_range, list):
        return None
    pages: list[dict[str, int]] = []
    for page in page_range:
        try:
            pages.append({"page_no": int(page)})
        except (TypeError, ValueError):
            continue
    return pages or None


def _confidence(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    return float(value)
