"""Tests for persisting parsed ZJW source questions."""

import uuid

import pytest

from app.models.import_batch import ImportBatch
from app.services.zjw.parser import parse_zjw_html
from app.services.zjw.source_question_records import (
    SourceQuestionArtifactPaths,
    persist_parsed_source_questions,
)
from app.services.zjw.url_input_service import create_submitted_url_input, link_or_create_source_paper


TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


@pytest.mark.asyncio
async def test_persist_parsed_source_questions_keeps_version_provenance(db_session):
    batch = ImportBatch(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        name="zjw-records",
        source_type="zjw",
    )
    db_session.add(batch)
    await db_session.flush()
    url_input = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        submitted_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        input_mode="manual_single",
    )
    resolution = await link_or_create_source_paper(db_session, url_input=url_input)
    parsed = parse_zjw_html(
        """
        <main class="zjw-paper">
          <article class="zjw-question" data-no="1" data-type="单选题">
            <p>1. 题干</p>
            <div class="answer">A</div>
            <div class="solution">解析</div>
          </article>
        </main>
        """,
        source_url=resolution.paper.url,
        source_version=2,
    )

    rows = await persist_parsed_source_questions(
        db_session,
        tenant_id=TENANT_ID,
        paper_id=resolution.paper.id,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        parsed_paper=parsed,
        artifact_paths_by_order={
            1: SourceQuestionArtifactPaths(
                raw_html_path="storage/zjw/papers/p1/versions/2/questions/q1/raw.html",
                answer_html_path="storage/zjw/papers/p1/versions/2/questions/q1/answer.html",
                solution_html_path="storage/zjw/papers/p1/versions/2/questions/q1/solution.html",
            )
        },
    )

    assert len(rows) == 1
    assert rows[0].import_batch_id == batch.id
    assert rows[0].origin_input_id == url_input.id
    assert rows[0].source_version == 2
    assert rows[0].raw_html_path.endswith("/versions/2/questions/q1/raw.html")
    assert rows[0].difficulty_hint is None
