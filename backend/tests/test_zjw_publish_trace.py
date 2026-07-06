import uuid

import pytest
from sqlalchemy import select

from app.models.import_batch import ImportBatch
from app.models.question import Question
from app.models.question_draft import (
    ClassificationStatus,
    ContentStatus,
    MetadataStatus,
    QuestionDraft,
)
from app.models.zjw_import_url_input import ZjwImportUrlInput
from app.models.zjw_paper_render import ZjwPaperRender
from app.models.zjw_question_draft_link import ZjwQuestionDraftLink
from app.models.zjw_source_paper import ZjwSourcePaper
from app.models.zjw_source_question import ZjwSourceQuestion
from app.models.zjw_split_run import ZjwSplitRun
from tests.conftest import TENANT_ID, USER_ID


async def _create_zjw_link_for_draft(
    db_session,
    *,
    draft: QuestionDraft,
    source_version: int = 1,
) -> ZjwQuestionDraftLink:
    batch = ImportBatch(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        name=f"zjw-publish-{uuid.uuid4()}",
        source_type="zjw",
    )
    db_session.add(batch)
    await db_session.flush()

    url = f"https://zujuan.xkw.com/gzsx/shijuan/{uuid.uuid4().hex}p1.html"
    url_input = ZjwImportUrlInput(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        source_site="zujuan.xkw.com",
        input_kind="manual_detail_url",
        page_type="detail",
        input_mode="manual_single",
        submitted_url=url,
        normalized_url=url,
        status="linked",
    )
    db_session.add(url_input)
    await db_session.flush()

    paper = ZjwSourcePaper(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        source_site="zujuan.xkw.com",
        url=url,
        title="发布追溯测试卷",
        raw_html_path="/tmp/zjw-publish/raw.html",
        raw_html_hash=uuid.uuid4().hex,
        status="draft_created",
        question_count=1,
    )
    db_session.add(paper)
    await db_session.flush()
    url_input.source_paper_id = paper.id

    source_question = ZjwSourceQuestion(
        tenant_id=TENANT_ID,
        paper_id=paper.id,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        source_site="zujuan.xkw.com",
        source_url=url,
        source_version=source_version,
        is_current=True,
        source_order=1,
        question_no="1",
        question_no_norm=1,
        display_question_no="1",
        question_type_source="选择题",
        question_type_norm="choice",
        raw_html_path="/tmp/zjw-publish/q1.html",
        raw_text=draft.stem_text or "来源题",
        dom_hash=f"dom-{uuid.uuid4().hex}",
        text_hash=f"text-{uuid.uuid4().hex}",
        metadata_json={},
        quality_flags_json=[],
        status="draft_created",
    )
    db_session.add(source_question)
    await db_session.flush()

    render = ZjwPaperRender(
        tenant_id=TENANT_ID,
        paper_id=paper.id,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        source_version=source_version,
        file_id=draft.file_id,
        render_version="test-render",
        normalized_html_path="/tmp/zjw-publish/normalized.html",
        pdf_path="/tmp/zjw-publish/paper.pdf",
        render_hash=f"render-{uuid.uuid4().hex}",
        pdf_hash=f"pdf-{uuid.uuid4().hex}",
        viewport_json={},
        status="rendered",
    )
    db_session.add(render)
    await db_session.flush()

    split_run = ZjwSplitRun(
        tenant_id=TENANT_ID,
        paper_id=paper.id,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        source_version=source_version,
        render_id=render.id,
        file_id=draft.file_id,
        document_type="pure_paper",
        split_strategy="rule",
        rule_version="test-rule",
        question_count_expected=1,
        question_count_matched=1,
        split_report_json={},
        status="succeeded",
    )
    db_session.add(split_run)
    await db_session.flush()

    link = ZjwQuestionDraftLink(
        tenant_id=TENANT_ID,
        source_question_id=source_question.id,
        split_run_id=split_run.id,
        file_id=draft.file_id,
        draft_id=draft.id,
        markdown_span_json={"start": 0, "end": 10},
        page_range_json=[1],
        block_ids_json=[],
        split_evidence_json={"strategy": "rule"},
        metadata_snapshot={},
        status="active",
    )
    db_session.add(link)
    await db_session.flush()
    return link


@pytest.mark.asyncio
async def test_publish_draft_writes_zjw_question_link(client, db_session, seed_drafts):
    draft = await db_session.get(QuestionDraft, seed_drafts[0])
    link = await _create_zjw_link_for_draft(db_session, draft=draft)

    response = await client.post(
        f"/api/v1/question-drafts/{draft.id}/publish",
        json={"subject": "math"},
    )

    assert response.status_code == 201
    await db_session.refresh(link)
    assert str(link.question_id) == response.json()["question_id"]
    assert link.status == "published"
    source_question = await db_session.get(ZjwSourceQuestion, link.source_question_id)
    assert str(source_question.current_question_id) == response.json()["question_id"]
    assert source_question.status == "published"


@pytest.mark.asyncio
async def test_batch_publish_writes_zjw_question_link(client, db_session, seed_drafts):
    draft = await db_session.get(QuestionDraft, seed_drafts[1])
    draft.content_status = ContentStatus.ready
    draft.metadata_status = MetadataStatus.confirmed
    draft.classification_status = ClassificationStatus.confirmed
    link = await _create_zjw_link_for_draft(db_session, draft=draft)
    await db_session.flush()

    response = await client.post(
        "/api/v1/question-drafts/batch-publish",
        json={"draft_ids": [str(draft.id)], "subject": "math"},
    )

    assert response.status_code == 200
    assert response.json()["summary"]["success_count"] == 1
    await db_session.refresh(link)
    assert str(link.question_id) == response.json()["data"]["succeeded"][0]["question_id"]
    assert link.status == "published"


@pytest.mark.asyncio
async def test_publish_refresh_draft_updates_existing_question_and_keeps_history(
    client,
    db_session,
    seed_drafts,
):
    original_draft = await db_session.get(QuestionDraft, seed_drafts[0])
    original_link = await _create_zjw_link_for_draft(
        db_session,
        draft=original_draft,
        source_version=1,
    )
    first_publish = await client.post(
        f"/api/v1/question-drafts/{original_draft.id}/publish",
        json={"subject": "math"},
    )
    assert first_publish.status_code == 201
    question_id = first_publish.json()["question_id"]

    refresh_draft = await db_session.get(QuestionDraft, seed_drafts[2])
    refresh_link = await _create_zjw_link_for_draft(
        db_session,
        draft=refresh_draft,
        source_version=2,
    )
    formal_question = await db_session.get(Question, uuid.UUID(question_id))

    update_response = await client.post(
        f"/api/v1/question-drafts/{refresh_draft.id}/publish-to-question",
        json={
            "question_id": question_id,
            "version": formal_question.version,
            "mode": "normal",
        },
    )

    assert update_response.status_code == 200
    assert update_response.json()["question_id"] == question_id
    await db_session.refresh(original_link)
    await db_session.refresh(refresh_link)
    await db_session.refresh(formal_question)
    assert original_link.status == "published"
    assert refresh_link.status == "published"
    assert original_link.question_id == formal_question.id
    assert refresh_link.question_id == formal_question.id
    assert formal_question.source_draft_id == refresh_draft.id
    assert formal_question.stem_text == refresh_draft.stem_text

    linked_history = (
        await db_session.execute(
            select(ZjwQuestionDraftLink)
            .where(ZjwQuestionDraftLink.question_id == formal_question.id)
            .order_by(ZjwQuestionDraftLink.created_at)
        )
    ).scalars().all()
    assert [link.source_question_id for link in linked_history] == [
        original_link.source_question_id,
        refresh_link.source_question_id,
    ]
    refresh_source_question = await db_session.get(
        ZjwSourceQuestion,
        refresh_link.source_question_id,
    )
    assert refresh_source_question.source_version == 2
    assert refresh_source_question.current_question_id == formal_question.id

    history_response = await client.get(f"/api/v1/questions/{question_id}/zjw-source-history")
    assert history_response.status_code == 200
    history = history_response.json()
    assert history["question_id"] == question_id
    assert history["source_draft_id"] == str(refresh_draft.id)
    assert [item["source_version"] for item in history["items"]] == [1, 2]
    assert [item["source_question_id"] for item in history["items"]] == [
        str(original_link.source_question_id),
        str(refresh_link.source_question_id),
    ]
    assert [item["is_current_source"] for item in history["items"]] == [False, True]
    assert history["items"][1]["split_run_id"] == str(refresh_link.split_run_id)
    assert history["items"][1]["file_id"] == str(refresh_link.file_id)
