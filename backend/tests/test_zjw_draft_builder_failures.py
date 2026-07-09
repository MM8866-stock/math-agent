"""Tests for ZJW draft build failure branches."""

from decimal import Decimal
from pathlib import Path
import uuid

import pytest
from sqlalchemy import select

from app.config import settings
from app.models.file import File, FileType, LicenseType, ParseStatus
from app.models.import_batch import ImportBatch
from app.models.ocr_block import BlockType, OcrBlock
from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
from app.models.zjw_paper_render import ZjwPaperRender
from app.models.zjw_question_draft_link import ZjwQuestionDraftLink
from app.models.zjw_source_question import ZjwSourceQuestion
from app.services.zjw.draft_builder import (
    ZjwEmptySliceError,
    ZjwInvalidSpanError,
    ZjwMissingSpanError,
    _classify_draft_failure,
    _markdown_slice,
    build_question_drafts_for_split_run,
    build_question_drafts_for_split_run_sync,
)
from app.services.zjw.paper_rule_splitter import persist_rule_split_result, split_pure_paper_questions
from app.services.zjw.parser import parse_zjw_html
from app.services.zjw.url_input_service import create_submitted_url_input, link_or_create_source_paper


TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
FIXTURE_DIR = Path(__file__).parent / "fixtures" / "zjw"


@pytest.mark.asyncio
async def test_partial_when_one_link_has_empty_span(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    paper, split_run, links = await _prepare_split_run(db_session, tmp_path)
    links[0].markdown_span_json = {"start": 0, "end": 0}
    await db_session.flush()

    result = await build_question_drafts_for_split_run(
        db_session,
        tenant_id=TENANT_ID,
        split_run_id=split_run.id,
    )

    await db_session.refresh(split_run)
    await db_session.refresh(paper)
    await db_session.refresh(links[0])
    assert len(result.failed_link_ids) == 1
    assert len(result.drafts) == 19
    assert split_run.status == "partial"
    assert paper.draft_count == 19
    assert links[0].status == "failed"
    assert links[0].error_code == "ZJW_DRAFT_EMPTY_SLICE"
    assert links[0].draft_id is None


@pytest.mark.asyncio
async def test_failed_when_all_links_have_empty_span(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    paper, split_run, links = await _prepare_split_run(db_session, tmp_path)
    for link in links:
        link.markdown_span_json = {"start": 0, "end": 0}
    await db_session.flush()

    def run(sync_session):
        return build_question_drafts_for_split_run_sync(
            sync_session,
            tenant_id=TENANT_ID,
            split_run_id=split_run.id,
        )

    result = await db_session.run_sync(run)

    await db_session.refresh(split_run)
    await db_session.refresh(paper)
    failed_links = await _load_links(db_session, split_run.id)
    assert result.drafts == []
    assert split_run.status == "failed"
    assert paper.draft_count == 0
    assert all(link.status == "failed" for link in failed_links)
    assert all(link.error_code == "ZJW_DRAFT_EMPTY_SLICE" for link in failed_links)


@pytest.mark.asyncio
async def test_partial_sync_path_matches_async_behavior(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    paper, split_run, links = await _prepare_split_run(db_session, tmp_path)
    links[0].markdown_span_json = {"start": 0, "end": 0}
    await db_session.flush()

    def run(sync_session):
        return build_question_drafts_for_split_run_sync(
            sync_session,
            tenant_id=TENANT_ID,
            split_run_id=split_run.id,
        )

    result = await db_session.run_sync(run)

    await db_session.refresh(split_run)
    await db_session.refresh(paper)
    await db_session.refresh(links[0])
    assert len(result.failed_link_ids) == 1
    assert len(result.drafts) == 19
    assert split_run.status == "partial"
    assert paper.draft_count == 19
    assert links[0].status == "failed"
    assert links[0].error_code == "ZJW_DRAFT_EMPTY_SLICE"
    assert links[0].draft_id is None


def test_markdown_slice_raises_typed_subclasses():
    with pytest.raises(ZjwMissingSpanError) as missing:
        _markdown_slice("abcdef", None)
    with pytest.raises(ZjwEmptySliceError) as empty:
        _markdown_slice("abcdef", {"start": 5, "end": 5})
    with pytest.raises(ZjwInvalidSpanError) as invalid:
        _markdown_slice("abcdef", {"start": 0, "end": 99})

    assert isinstance(missing.value, ValueError)
    assert isinstance(empty.value, ValueError)
    assert isinstance(invalid.value, ValueError)


def test_classify_draft_failure_fallback_for_unknown_exception():
    assert _classify_draft_failure(RuntimeError("boom")) == "ZJW_DRAFT_BUILD_FAILED"


@pytest.mark.asyncio
async def test_error_message_preserves_original_text(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    _, split_run, links = await _prepare_split_run(db_session, tmp_path)
    links[0].markdown_span_json = {"start": 0, "end": 0}
    await db_session.flush()

    await build_question_drafts_for_split_run(
        db_session,
        tenant_id=TENANT_ID,
        split_run_id=split_run.id,
    )

    await db_session.refresh(links[0])
    source_question = await db_session.get(ZjwSourceQuestion, links[0].source_question_id)
    assert links[0].error_message == "empty markdown slice"
    assert source_question is not None
    assert source_question.error_message == "empty markdown slice"
    assert source_question.error_code == "ZJW_DRAFT_EMPTY_SLICE"


async def _prepare_split_run(db_session, tmp_path):
    batch, url_input, paper = await _create_paper(db_session)
    file_rec, task, render = await _create_file_task_render(
        db_session,
        tmp_path=tmp_path,
        batch=batch,
        url_input=url_input,
        paper_id=paper.id,
    )
    questions = await _create_source_questions(
        db_session,
        tmp_path=tmp_path,
        paper_id=paper.id,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
    )
    full_markdown = "\n\n".join(
        f"{question.question_no_norm}. {question.raw_text}\n"
        "A. 选项一\nB. 选项二\nC. 选项三\nD. 选项四"
        for question in questions
    )
    mineru_dir = settings.STORAGE_ROOT / str(file_rec.id) / "mineru_output"
    mineru_dir.mkdir(parents=True)
    (mineru_dir / "full.md").write_text(full_markdown, encoding="utf-8")
    blocks = [
        OcrBlock(
            file_id=file_rec.id,
            page_no=1,
            block_type=BlockType.text,
            text=f"{question.question_no_norm}. {question.raw_text}",
            markdown_text=f"{question.question_no_norm}. {question.raw_text}",
            reading_order=question.source_order,
        )
        for question in questions
    ]
    db_session.add_all(blocks)
    await db_session.flush()
    split_result = split_pure_paper_questions(
        source_questions=questions,
        full_markdown=full_markdown,
        ocr_blocks=blocks,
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
    links = await _load_links(db_session, split_run.id)
    assert len(links) == 20
    return paper, split_run, links


async def _load_links(db_session, split_run_id):
    return (
        await db_session.execute(
            select(ZjwQuestionDraftLink)
            .join(ZjwSourceQuestion, ZjwSourceQuestion.id == ZjwQuestionDraftLink.source_question_id)
            .where(ZjwQuestionDraftLink.split_run_id == split_run_id)
            .order_by(ZjwSourceQuestion.source_order)
        )
    ).scalars().all()


async def _create_paper(db_session):
    batch = ImportBatch(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        name="zjw-draft-builder-failures",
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
    resolution = await link_or_create_source_paper(db_session, url_input=url_input, title="草稿失败卷")
    return batch, url_input, resolution.paper


async def _create_file_task_render(db_session, *, tmp_path, batch, url_input, paper_id):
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
    render = ZjwPaperRender(
        tenant_id=TENANT_ID,
        paper_id=paper_id,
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
    await db_session.flush()
    return file_rec, task, render


async def _create_source_questions(
    db_session,
    *,
    tmp_path,
    paper_id,
    import_batch_id,
    origin_input_id,
) -> list[ZjwSourceQuestion]:
    parsed = parse_zjw_html(
        (FIXTURE_DIR / "paper_pure_001.html").read_text(encoding="utf-8"),
        source_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
    )
    questions: list[ZjwSourceQuestion] = []
    for parsed_question in parsed.questions:
        answer_path = tmp_path / f"answer-{parsed_question.source_order}.html"
        solution_path = tmp_path / f"solution-{parsed_question.source_order}.html"
        answer_path.write_text("<div>来源答案 A</div>", encoding="utf-8")
        solution_path.write_text("<div>来源解析：由定义可得。</div>", encoding="utf-8")
        row = ZjwSourceQuestion(
            tenant_id=TENANT_ID,
            paper_id=paper_id,
            import_batch_id=import_batch_id,
            origin_input_id=origin_input_id,
            source_site="zujuan.xkw.com",
            source_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
            source_version=1,
            is_current=True,
            source_order=parsed_question.source_order,
            question_no=parsed_question.question_no,
            question_no_norm=parsed_question.question_no_norm,
            display_question_no=parsed_question.display_question_no,
            section_title=parsed_question.section_title,
            question_type_source=parsed_question.question_type_source,
            question_type_norm=parsed_question.question_type_norm,
            difficulty_coefficient=Decimal("0.8500"),
            difficulty_hint="基础",
            knowledge_points_json=["函数概念与定义域"],
            raw_html_path=str(tmp_path / f"raw-{parsed_question.source_order}.html"),
            answer_html_path=str(answer_path),
            solution_html_path=str(solution_path),
            preview_html_path=str(tmp_path / f"preview-{parsed_question.source_order}.html"),
            preview_png_path=str(tmp_path / "preview.png"),
            raw_text=parsed_question.raw_text,
            dom_hash=f"{parsed_question.source_order:064d}"[-64:],
            text_hash=f"{parsed_question.source_order:064d}"[-64:],
            status="parsed",
        )
        questions.append(row)
    db_session.add_all(questions)
    await db_session.flush()
    return questions
