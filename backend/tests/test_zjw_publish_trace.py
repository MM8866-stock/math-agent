import uuid

import pytest

from app.models.import_batch import ImportBatch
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


async def _create_zjw_link_for_draft(db_session, *, draft: QuestionDraft) -> ZjwQuestionDraftLink:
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
        source_version=1,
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
        source_version=1,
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
        source_version=1,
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
