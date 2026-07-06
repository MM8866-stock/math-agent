"""Tests for ZJW split-link draft construction."""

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
from app.models.question_draft import QuestionDraft
from app.models.zjw_paper_render import ZjwPaperRender
from app.models.zjw_question_draft_link import ZjwQuestionDraftLink
from app.models.zjw_source_question import ZjwSourceQuestion
from app.services.zjw.draft_builder import build_question_drafts_for_split_run
from app.services.zjw.paper_rule_splitter import persist_rule_split_result, split_pure_paper_questions
from app.services.zjw.parser import parse_zjw_html
from app.services.zjw.source_label_provider import source_label_context_for_draft
from app.services.zjw.url_input_service import create_submitted_url_input, link_or_create_source_paper


TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
FIXTURE_DIR = Path(__file__).parent / "fixtures" / "zjw"


@pytest.mark.asyncio
async def test_build_drafts_from_zjw_split_links_and_safe_source_labels(
    db_session,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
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
    original_hashes = {
        row.source_question_id: row.markdown_hash
        for row in (
            await db_session.execute(
                select(ZjwQuestionDraftLink).where(ZjwQuestionDraftLink.split_run_id == split_run.id)
            )
        ).scalars()
    }
    first_link = (
        await db_session.execute(
            select(ZjwQuestionDraftLink)
            .where(ZjwQuestionDraftLink.split_run_id == split_run.id)
            .order_by(ZjwQuestionDraftLink.created_at)
        )
    ).scalars().first()
    assert first_link.source_question_id in original_hashes

    result = await build_question_drafts_for_split_run(
        db_session,
        tenant_id=TENANT_ID,
        split_run_id=split_run.id,
    )

    assert len(result.drafts) == 20
    assert {draft.file_id for draft in result.drafts} == {file_rec.id}
    assert result.failed_link_ids == []
    assert paper.status == "draft_created"
    assert paper.draft_count == 20
    first_draft = result.drafts[0]
    assert first_draft.answer_text == "来源答案 A"
    assert first_draft.solution_text == "来源解析：由定义可得。"
    assert "【知识点】函数概念与定义域" in (first_draft.raw_markdown or "")
    assert "【难度】基础" in (first_draft.raw_markdown or "")
    assert "【难度系数】" not in (first_draft.raw_markdown or "")
    assert "0.85" not in (first_draft.raw_markdown or "")
    assert "0.85" not in (first_draft.stem_text or "")
    assert "0.85" not in (first_draft.solution_text or "")

    linked = (
        await db_session.execute(
            select(ZjwQuestionDraftLink, ZjwSourceQuestion)
            .join(ZjwSourceQuestion, ZjwSourceQuestion.id == ZjwQuestionDraftLink.source_question_id)
            .where(ZjwQuestionDraftLink.draft_id == first_draft.id)
        )
    ).one()
    link, source_question = linked
    assert link.split_run_id == split_run.id
    assert link.file_id == file_rec.id
    assert link.processing_task_id == task.id
    assert link.markdown_hash == original_hashes[link.source_question_id]
    assert link.metadata_snapshot["difficulty_coefficient"] == "0.8500"
    assert source_question.preview_png_path.endswith("preview.png")
    assert source_question.current_draft_id == first_draft.id

    label_context = await source_label_context_for_draft(
        db_session,
        tenant_id=TENANT_ID,
        draft_id=first_draft.id,
    )
    assert label_context is not None
    assert label_context.markdown == "【知识点】函数概念与定义域\n【难度】基础"
    assert "0.85" not in label_context.markdown

    rerun = await build_question_drafts_for_split_run(
        db_session,
        tenant_id=TENANT_ID,
        split_run_id=split_run.id,
    )
    draft_count = (
        await db_session.execute(select(QuestionDraft).where(QuestionDraft.file_id == file_rec.id))
    ).scalars().all()
    link_count = (
        await db_session.execute(
            select(ZjwQuestionDraftLink).where(ZjwQuestionDraftLink.split_run_id == split_run.id)
        )
    ).scalars().all()
    assert len(rerun.reused_draft_ids) == 20
    assert len(draft_count) == 20
    assert len(link_count) == 20


async def _create_paper(db_session):
    batch = ImportBatch(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        name="zjw-draft-builder",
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
    resolution = await link_or_create_source_paper(db_session, url_input=url_input, title="草稿卷")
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
