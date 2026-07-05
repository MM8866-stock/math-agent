"""URL provenance persistence helpers for ZJW imports."""

from __future__ import annotations

from dataclasses import dataclass
import uuid

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.zjw_import_url_input import ZjwImportUrlInput
from app.models.zjw_source_paper import ZjwSourcePaper
from app.services.zjw.url_rules import (
    UrlClassification,
    classify_source_url,
    make_collector_detail_url,
)


@dataclass(frozen=True)
class SourcePaperResolution:
    """Result of linking a URL input to a source paper."""

    paper: ZjwSourcePaper
    created: bool
    skipped_duplicate: bool
    refreshed: bool


async def create_submitted_url_input(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    import_batch_id: uuid.UUID,
    submitted_url: str,
    input_mode: str,
    browser_payload: bool = False,
) -> ZjwImportUrlInput:
    """Classify and persist one user-submitted URL input row."""

    classification = classify_source_url(submitted_url, browser_payload=browser_payload)
    return await _persist_input(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        import_batch_id=import_batch_id,
        classification=classification,
        input_mode="browser_payload" if browser_payload else input_mode,
        parent_input_id=None,
        status="accepted" if classification.accepted else "rejected",
    )


async def create_collector_detail_input(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    import_batch_id: uuid.UUID,
    parent_input_id: uuid.UUID,
    discovered_url: str,
) -> ZjwImportUrlInput:
    """Persist one collector-discovered detail URL row."""

    classification = make_collector_detail_url(discovered_url)
    return await _persist_input(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        import_batch_id=import_batch_id,
        classification=classification,
        input_mode="collector",
        parent_input_id=parent_input_id,
        status="accepted",
    )


async def link_or_create_source_paper(
    db: AsyncSession,
    *,
    url_input: ZjwImportUrlInput,
    title: str | None = None,
    subject: str | None = None,
    stage: str | None = None,
    grade: str | None = None,
    document_type: str = "pure_paper",
    split_strategy: str = "rule",
    canonical_url: str | None = None,
    raw_html_path: str | None = None,
    raw_html_hash: str | None = None,
    parser_version: str | None = None,
    refresh: bool = False,
) -> SourcePaperResolution:
    """Create or reuse the canonical source-paper row for a detail URL input."""

    if url_input.page_type != "detail" or not url_input.normalized_url:
        raise ValueError("Only detail URL inputs can link to source papers")

    existing = await _find_existing_paper(
        db,
        tenant_id=url_input.tenant_id,
        source_site=url_input.source_site,
        normalized_url=url_input.normalized_url,
        canonical_url=canonical_url or url_input.canonical_url,
    )
    if existing and not refresh:
        url_input.status = "skipped"
        url_input.source_paper_id = existing.id
        await db.flush()
        return SourcePaperResolution(
            paper=existing,
            created=False,
            skipped_duplicate=True,
            refreshed=False,
        )
    if existing and refresh:
        _update_refreshable_paper_fields(
            existing,
            origin_input_id=url_input.id,
            title=title,
            subject=subject,
            stage=stage,
            grade=grade,
            document_type=document_type,
            split_strategy=split_strategy,
            canonical_url=canonical_url or url_input.canonical_url,
            raw_html_path=raw_html_path,
            raw_html_hash=raw_html_hash,
            parser_version=parser_version,
        )
        url_input.status = "linked"
        url_input.source_paper_id = existing.id
        await db.flush()
        return SourcePaperResolution(
            paper=existing,
            created=False,
            skipped_duplicate=False,
            refreshed=True,
        )

    paper = ZjwSourcePaper(
        tenant_id=url_input.tenant_id,
        user_id=url_input.user_id,
        import_batch_id=url_input.import_batch_id,
        origin_input_id=url_input.id,
        discovered_from_input_id=url_input.parent_input_id,
        source_site=url_input.source_site,
        url=url_input.normalized_url,
        canonical_url=canonical_url or url_input.canonical_url,
        title=title,
        subject=subject,
        stage=stage,
        grade=grade,
        document_type=document_type,
        split_strategy=split_strategy,
        raw_html_path=raw_html_path,
        raw_html_hash=raw_html_hash,
        parser_version=parser_version,
        status="pending",
    )
    db.add(paper)
    await db.flush()
    url_input.status = "linked"
    url_input.source_paper_id = paper.id
    await db.flush()
    return SourcePaperResolution(
        paper=paper,
        created=True,
        skipped_duplicate=False,
        refreshed=False,
    )


async def mark_url_input_blocked(
    db: AsyncSession,
    *,
    url_input: ZjwImportUrlInput,
    blocked_reason: str,
) -> None:
    """Mark an accepted URL input as blocked by access restrictions."""

    url_input.status = "blocked"
    url_input.error_code = "ZJW_BLOCKED"
    url_input.error_message = blocked_reason
    url_input.report_json = {**(url_input.report_json or {}), "blocked_reason": blocked_reason}
    await db.flush()


async def _persist_input(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    import_batch_id: uuid.UUID,
    classification: UrlClassification,
    input_mode: str,
    parent_input_id: uuid.UUID | None,
    status: str,
) -> ZjwImportUrlInput:
    row = ZjwImportUrlInput(
        tenant_id=tenant_id,
        user_id=user_id,
        import_batch_id=import_batch_id,
        parent_input_id=parent_input_id,
        source_site=classification.source_site,
        input_kind=classification.input_kind or "manual_detail_url",
        page_type=classification.page_type,
        input_mode=input_mode,
        submitted_url=classification.submitted_url,
        normalized_url=classification.normalized_url,
        status=status,
        error_code=classification.error_code,
        error_message=classification.error_message,
    )
    db.add(row)
    await db.flush()
    return row


async def _find_existing_paper(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    source_site: str,
    normalized_url: str,
    canonical_url: str | None,
) -> ZjwSourcePaper | None:
    filters = [
        ZjwSourcePaper.tenant_id == tenant_id,
        ZjwSourcePaper.source_site == source_site,
        ZjwSourcePaper.url == normalized_url,
    ]
    if canonical_url:
        result = await db.execute(
            select(ZjwSourcePaper)
            .where(
                ZjwSourcePaper.tenant_id == tenant_id,
                ZjwSourcePaper.source_site == source_site,
                or_(
                    ZjwSourcePaper.url == normalized_url,
                    ZjwSourcePaper.canonical_url == canonical_url,
                ),
            )
            .limit(1)
        )
        return result.scalar_one_or_none()
    result = await db.execute(select(ZjwSourcePaper).where(*filters).limit(1))
    return result.scalar_one_or_none()


def _update_refreshable_paper_fields(
    paper: ZjwSourcePaper,
    *,
    origin_input_id: uuid.UUID,
    title: str | None,
    subject: str | None,
    stage: str | None,
    grade: str | None,
    document_type: str,
    split_strategy: str,
    canonical_url: str | None,
    raw_html_path: str | None,
    raw_html_hash: str | None,
    parser_version: str | None,
) -> None:
    paper.origin_input_id = origin_input_id
    paper.title = title or paper.title
    paper.subject = subject or paper.subject
    paper.stage = stage or paper.stage
    paper.grade = grade or paper.grade
    paper.document_type = document_type
    paper.split_strategy = split_strategy
    paper.canonical_url = canonical_url or paper.canonical_url
    paper.raw_html_path = raw_html_path or paper.raw_html_path
    paper.raw_html_hash = raw_html_hash or paper.raw_html_hash
    paper.parser_version = parser_version or paper.parser_version
    paper.status = "downloaded"
