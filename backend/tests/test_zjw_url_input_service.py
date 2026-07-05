"""Tests for ZJW URL provenance persistence helpers."""

import uuid

import pytest

from app.models.import_batch import ImportBatch
from app.models.zjw_source_question import ZjwSourceQuestion
from app.services.zjw.source_question_versions import prepare_next_source_question_version
from app.services.zjw.url_input_service import (
    create_collector_detail_input,
    create_submitted_url_input,
    link_or_create_source_paper,
    mark_url_input_blocked,
)


TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


async def _create_batch(db_session, name: str = "zjw-test") -> ImportBatch:
    batch = ImportBatch(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        name=name,
        source_type="zjw",
    )
    db_session.add(batch)
    await db_session.flush()
    return batch


@pytest.mark.asyncio
async def test_url_input_service_records_manual_collector_and_browser_sources(db_session):
    batch = await _create_batch(db_session)
    manual_list = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        submitted_url="https://zujuan.xkw.com/gzsx/shijuan/",
        input_mode="manual_batch",
    )
    collector_detail = await create_collector_detail_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        parent_input_id=manual_list.id,
        discovered_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
    )
    resolution = await link_or_create_source_paper(
        db_session,
        url_input=collector_detail,
        title="来源试卷",
    )
    browser_source = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        submitted_url="https://zujuan.xkw.com/gzsx/shijuan/10002p1.html",
        input_mode="manual_single",
        browser_payload=True,
    )

    assert manual_list.input_kind == "manual_list_url"
    assert manual_list.page_type == "list"
    assert manual_list.status == "accepted"
    assert collector_detail.input_kind == "collector_detail_url"
    assert collector_detail.parent_input_id == manual_list.id
    assert collector_detail.status == "linked"
    assert resolution.created is True
    assert resolution.paper.origin_input_id == collector_detail.id
    assert resolution.paper.discovered_from_input_id == manual_list.id
    assert browser_source.input_kind == "browser_payload_source_url"
    assert browser_source.page_type == "detail"


@pytest.mark.asyncio
async def test_url_input_service_rejects_unsupported_and_marks_blocked(db_session):
    batch = await _create_batch(db_session, "zjw-rejected")
    rejected = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        submitted_url="函数试卷",
        input_mode="manual_single",
    )
    accepted = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        submitted_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        input_mode="manual_single",
    )
    await mark_url_input_blocked(db_session, url_input=accepted, blocked_reason="captcha_required")

    assert rejected.status == "rejected"
    assert rejected.error_code == "UNSUPPORTED_INPUT_URL_TYPE"
    assert accepted.status == "blocked"
    assert accepted.error_code == "ZJW_BLOCKED"
    assert accepted.report_json["blocked_reason"] == "captcha_required"


@pytest.mark.asyncio
async def test_link_or_create_source_paper_skips_duplicate_by_url_and_canonical(db_session):
    batch = await _create_batch(db_session, "zjw-duplicate")
    first_input = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        submitted_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        input_mode="manual_single",
    )
    first = await link_or_create_source_paper(
        db_session,
        url_input=first_input,
        canonical_url="https://zujuan.xkw.com/gzsx/shijuan/canonical10001p1.html",
    )
    duplicate_input = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        submitted_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html#again",
        input_mode="manual_single",
    )
    duplicate = await link_or_create_source_paper(db_session, url_input=duplicate_input)
    canonical_input = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        submitted_url="https://zujuan.xkw.com/gzsx/shijuan/99999p1.html",
        input_mode="manual_single",
    )
    canonical_duplicate = await link_or_create_source_paper(
        db_session,
        url_input=canonical_input,
        canonical_url="https://zujuan.xkw.com/gzsx/shijuan/canonical10001p1.html",
    )

    assert first.created is True
    assert duplicate.skipped_duplicate is True
    assert duplicate.paper.id == first.paper.id
    assert duplicate_input.status == "skipped"
    assert canonical_duplicate.skipped_duplicate is True
    assert canonical_duplicate.paper.id == first.paper.id


@pytest.mark.asyncio
async def test_link_or_create_source_paper_refresh_reuses_paper_without_changing_batch(db_session):
    first_batch = await _create_batch(db_session, "zjw-refresh-1")
    second_batch = await _create_batch(db_session, "zjw-refresh-2")
    first_input = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=first_batch.id,
        submitted_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        input_mode="manual_single",
    )
    first = await link_or_create_source_paper(
        db_session,
        url_input=first_input,
        raw_html_hash="old",
    )
    refresh_input = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=second_batch.id,
        submitted_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        input_mode="manual_single",
    )
    refreshed = await link_or_create_source_paper(
        db_session,
        url_input=refresh_input,
        raw_html_hash="new",
        parser_version="zjw-html-v1",
        refresh=True,
    )

    assert refreshed.refreshed is True
    assert refreshed.paper.id == first.paper.id
    assert refreshed.paper.import_batch_id == first_batch.id
    assert refreshed.paper.raw_html_hash == "new"
    assert refreshed.paper.status == "downloaded"
    assert refresh_input.status == "linked"


@pytest.mark.asyncio
async def test_prepare_next_source_question_version_keeps_old_evidence_rows(db_session):
    batch = await _create_batch(db_session, "zjw-question-refresh")
    url_input = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        submitted_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        input_mode="manual_single",
    )
    resolution = await link_or_create_source_paper(db_session, url_input=url_input)
    old_question = ZjwSourceQuestion(
        tenant_id=TENANT_ID,
        paper_id=resolution.paper.id,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        source_site="zujuan.xkw.com",
        source_url=resolution.paper.url,
        source_version=1,
        is_current=True,
        source_order=1,
        question_no="1",
        question_no_norm=1,
        raw_html_path="storage/zjw/old/q1.html",
        dom_hash="old-dom",
        status="published",
    )
    db_session.add(old_question)
    await db_session.flush()

    next_version = await prepare_next_source_question_version(
        db_session,
        tenant_id=TENANT_ID,
        paper_id=resolution.paper.id,
    )
    await db_session.refresh(old_question)

    assert next_version == 2
    assert old_question.is_current is False
    assert old_question.source_version == 1
    assert old_question.raw_html_path == "storage/zjw/old/q1.html"
    assert old_question.import_batch_id == batch.id
    assert old_question.origin_input_id == url_input.id


@pytest.mark.asyncio
async def test_refresh_source_question_versions_keep_per_version_batch_and_input(db_session):
    first_batch = await _create_batch(db_session, "zjw-question-v1")
    second_batch = await _create_batch(db_session, "zjw-question-v2")
    first_input = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=first_batch.id,
        submitted_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        input_mode="manual_single",
    )
    resolution = await link_or_create_source_paper(db_session, url_input=first_input)
    v1_question = ZjwSourceQuestion(
        tenant_id=TENANT_ID,
        paper_id=resolution.paper.id,
        import_batch_id=first_batch.id,
        origin_input_id=first_input.id,
        source_site="zujuan.xkw.com",
        source_url=resolution.paper.url,
        source_version=1,
        is_current=True,
        source_order=1,
        question_no="1",
        question_no_norm=1,
        raw_html_path="storage/zjw/v1/q1.html",
        dom_hash="v1-dom",
        status="published",
    )
    db_session.add(v1_question)
    await db_session.flush()

    refresh_input = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=second_batch.id,
        submitted_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        input_mode="manual_single",
    )
    await link_or_create_source_paper(db_session, url_input=refresh_input, refresh=True)
    next_version = await prepare_next_source_question_version(
        db_session,
        tenant_id=TENANT_ID,
        paper_id=resolution.paper.id,
    )
    v2_question = ZjwSourceQuestion(
        tenant_id=TENANT_ID,
        paper_id=resolution.paper.id,
        import_batch_id=second_batch.id,
        origin_input_id=refresh_input.id,
        source_site="zujuan.xkw.com",
        source_url=resolution.paper.url,
        source_version=next_version,
        is_current=True,
        source_order=1,
        question_no="1",
        question_no_norm=1,
        raw_html_path="storage/zjw/v2/q1.html",
        dom_hash="v2-dom",
        status="parsed",
    )
    db_session.add(v2_question)
    await db_session.flush()
    await db_session.refresh(v1_question)

    assert v1_question.is_current is False
    assert v1_question.import_batch_id == first_batch.id
    assert v1_question.origin_input_id == first_input.id
    assert v2_question.source_version == 2
    assert v2_question.import_batch_id == second_batch.id
    assert v2_question.origin_input_id == refresh_input.id
