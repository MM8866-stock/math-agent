"""Tests for ZJW split strategy routing and pure-paper rule splitting."""

from pathlib import Path
import uuid

import pytest
from sqlalchemy import select

from app.models.file import File, FileType, LicenseType, ParseStatus
from app.models.import_batch import ImportBatch
from app.models.ocr_block import BlockType, OcrBlock
from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
from app.models.zjw_paper_render import ZjwPaperRender
from app.models.zjw_question_draft_link import ZjwQuestionDraftLink
from app.models.zjw_source_question import ZjwSourceQuestion
from app.services.zjw.paper_rule_splitter import persist_rule_split_result, split_pure_paper_questions
from app.services.zjw.parser import parse_zjw_html
from app.services.zjw.split_strategy_router import ZjwSplitRequest, run_zjw_split
from app.services.zjw.url_input_service import create_submitted_url_input, link_or_create_source_paper


TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
FIXTURE_DIR = Path(__file__).parent / "fixtures" / "zjw"


def test_pure_paper_rule_splitter_matches_generated_markdown_without_llm():
    parsed = parse_zjw_html(
        (FIXTURE_DIR / "paper_pure_001.html").read_text(encoding="utf-8"),
        source_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
    )
    source_questions = [_source_question_from_parsed(question) for question in parsed.questions]
    full_markdown = "\n\n".join(
        f"{question.question_no_norm}. {question.raw_text}" for question in source_questions
    )
    blocks = [
        OcrBlock(
            id=uuid.uuid4(),
            file_id=uuid.uuid4(),
            page_no=1,
            block_type=BlockType.text,
            text=f"{question.question_no_norm}. {question.raw_text}",
            markdown_text=f"{question.question_no_norm}. {question.raw_text}",
            reading_order=question.source_order,
        )
        for question in source_questions
    ]

    result = split_pure_paper_questions(
        source_questions=source_questions,
        full_markdown=full_markdown,
        ocr_blocks=blocks,
    )

    assert result.status == "succeeded"
    assert len(result.matches) == len(source_questions)
    assert result.report["strategy"] == "rule"
    assert all(match.block_ids for match in result.matches)


def test_pure_paper_rule_splitter_supports_common_anchor_variants():
    source_questions = [_minimal_source_question(1), _minimal_source_question(2)]
    full_markdown = "【题号】1 第一题题干\n\n（2）第二题题干"

    result = split_pure_paper_questions(
        source_questions=source_questions,
        full_markdown=full_markdown,
        ocr_blocks=[],
    )

    assert result.status == "succeeded"
    assert [match.markdown_span["start"] for match in result.matches] == [
        0,
        full_markdown.index("（2）"),
    ]


def test_split_strategy_router_keeps_zjw_pure_paper_off_llm():
    source_questions = [_minimal_source_question(1)]
    called = False

    def fail_if_called(_markdown):
        nonlocal called
        called = True
        raise AssertionError("pure_paper must not call LLM")

    routed = run_zjw_split(
        ZjwSplitRequest(
            document_type="pure_paper",
            split_strategy="rule",
            source_questions=source_questions,
            full_markdown="1. 题干",
            ocr_blocks=[],
        ),
        handout_llm_splitter=fail_if_called,
    )

    assert routed.route == "paper_rule"
    assert called is False
    assert len(routed.matches) == 1


def test_split_strategy_router_rejects_pure_paper_llm_strategy():
    with pytest.raises(ValueError, match="pure_paper"):
        run_zjw_split(
            ZjwSplitRequest(
                document_type="pure_paper",
                split_strategy="llm",
                source_questions=[_minimal_source_question(1)],
                full_markdown="1. 题干",
                ocr_blocks=[],
            ),
            handout_llm_splitter=lambda _markdown: [],
        )


def test_split_strategy_router_routes_handout_to_llm_mock():
    source_questions = [_minimal_source_question(1)]
    calls: list[str] = []

    routed = run_zjw_split(
        ZjwSplitRequest(
            document_type="handout",
            split_strategy="llm",
            source_questions=source_questions,
            full_markdown="知识点讲解\n例题 1：题干",
            ocr_blocks=[],
        ),
        handout_llm_splitter=lambda markdown: calls.append(markdown) or [],
    )

    assert routed.route == "handout_llm"
    assert calls == ["知识点讲解\n例题 1：题干"]


@pytest.mark.asyncio
async def test_persist_rule_split_result_writes_split_run_and_links(db_session, tmp_path):
    batch, url_input, paper = await _create_paper(db_session)
    file_rec = File(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        filename="zjw-paper.pdf",
        file_type=FileType.pdf,
        storage_path=str(tmp_path / "paper.pdf"),
        content_hash="p" * 64,
        parse_status=ParseStatus.uploaded,
        license_type=LicenseType.reference,
    )
    db_session.add(file_rec)
    await db_session.flush()
    task = ProcessingTask(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        file_id=file_rec.id,
        task_type=TaskType.parse_file,
        status=TaskStatus.queued,
    )
    db_session.add(task)
    await db_session.flush()
    render = ZjwPaperRender(
        tenant_id=TENANT_ID,
        paper_id=paper.id,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        source_version=1,
        file_id=file_rec.id,
        render_version="zjw-paper-render-v1",
        normalized_html_path=str(tmp_path / "normalized.html"),
        pdf_path=str(tmp_path / "paper.pdf"),
        render_hash="r" * 64,
        pdf_hash="p" * 64,
        page_count=1,
        viewport_json={},
        status="rendered",
    )
    db_session.add(render)
    parsed = parse_zjw_html(
        (FIXTURE_DIR / "paper_pure_001.html").read_text(encoding="utf-8"),
        source_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
    )
    questions = [
        _source_question_from_parsed(
            question,
            paper_id=paper.id,
            import_batch_id=batch.id,
            origin_input_id=url_input.id,
        )
        for question in parsed.questions
    ]
    db_session.add_all(questions)
    await db_session.flush()
    full_markdown = "\n\n".join(
        f"{question.question_no_norm}. {question.raw_text}" for question in questions
    )
    split_result = split_pure_paper_questions(
        source_questions=questions,
        full_markdown=full_markdown,
        ocr_blocks=[],
    )

    split_run = await persist_rule_split_result(
        db_session,
        tenant_id=TENANT_ID,
        paper_id=paper.id,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        source_version=1,
        render=render,
        processing_task_id=task.id,
        full_markdown=full_markdown,
        result=split_result,
        split_report_path=tmp_path / "split-report.json",
    )
    links = (
        await db_session.execute(
            select(ZjwQuestionDraftLink)
            .join(
                ZjwSourceQuestion,
                ZjwSourceQuestion.id == ZjwQuestionDraftLink.source_question_id,
            )
            .where(ZjwQuestionDraftLink.split_run_id == split_run.id)
            .order_by(ZjwSourceQuestion.source_order)
        )
    ).scalars().all()

    assert split_run.status == "succeeded"
    assert split_run.question_count_expected == len(questions)
    assert split_run.question_count_matched == len(questions)
    assert (tmp_path / "split-report.json").exists()
    assert len(links) == len(questions)
    assert links[0].status == "active"
    assert links[0].markdown_span_json["start"] == 0
    assert questions[0].current_split_run_id == split_run.id
    assert questions[0].status == "matched"


async def _create_paper(db_session):
    batch = ImportBatch(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        name="zjw-split",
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
    resolution = await link_or_create_source_paper(db_session, url_input=url_input, title="切题试卷")
    return batch, url_input, resolution.paper


def _source_question_from_parsed(
    question,
    *,
    paper_id: uuid.UUID | None = None,
    import_batch_id: uuid.UUID | None = None,
    origin_input_id: uuid.UUID | None = None,
) -> ZjwSourceQuestion:
    row = _minimal_source_question(
        question.question_no_norm or question.source_order,
        paper_id=paper_id,
        import_batch_id=import_batch_id,
        origin_input_id=origin_input_id,
    )
    row.source_order = question.source_order
    row.question_no = question.question_no
    row.question_no_norm = question.question_no_norm
    row.display_question_no = question.display_question_no
    row.question_type_source = question.question_type_source
    row.question_type_norm = question.question_type_norm
    row.raw_text = question.raw_text
    return row


def _minimal_source_question(
    number: int,
    *,
    paper_id: uuid.UUID | None = None,
    import_batch_id: uuid.UUID | None = None,
    origin_input_id: uuid.UUID | None = None,
) -> ZjwSourceQuestion:
    return ZjwSourceQuestion(
        id=uuid.uuid4(),
        tenant_id=TENANT_ID,
        paper_id=paper_id or uuid.uuid4(),
        import_batch_id=import_batch_id or uuid.uuid4(),
        origin_input_id=origin_input_id or uuid.uuid4(),
        source_site="zujuan.xkw.com",
        source_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        source_version=1,
        is_current=True,
        source_order=number,
        question_no=str(number),
        question_no_norm=number,
        display_question_no=str(number),
        question_type_source="单选题",
        question_type_norm="choice",
        raw_html_path="raw.html",
        raw_text=f"第 {number} 题题干",
        dom_hash=f"{number:064d}"[-64:],
        text_hash=f"{number:064d}"[-64:],
        status="parsed",
    )
