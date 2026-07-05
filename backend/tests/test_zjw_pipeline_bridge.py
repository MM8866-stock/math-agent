"""Tests for ZJW split-stage integration with the existing import pipeline."""

import asyncio
from pathlib import Path
import uuid

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.models.file import File, FileType, LicenseType, ParseStatus
from app.models.import_batch import ImportBatch
from app.models.ocr_block import BlockType, OcrBlock
from app.models.parsed_page import ParsedPage
from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
from app.models.question_draft import QuestionDraft
from app.models.zjw_paper_render import ZjwPaperRender
from app.models.zjw_question_draft_link import ZjwQuestionDraftLink
from app.models.zjw_source_question import ZjwSourceQuestion
from app.models.zjw_split_run import ZjwSplitRun
from app.pipeline.markdown_splitter import QuestionCandidate
from app.services.zjw.parser import parse_zjw_html
from app.services.zjw.url_input_service import create_submitted_url_input, link_or_create_source_paper
from app.tasks.import_pipeline import split_stage
from app.tasks.import_pipeline.dispatcher import load_classification_draft_ids
from app.tasks.import_pipeline.stage_state import init_stages
from tests.conftest import TENANT_ID, USER_ID


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "zjw"


@pytest.fixture
def sync_test_session_factory():
    sync_test_url = settings.DATABASE_URL_SYNC.replace("/questionbank", "/questionbank_test")
    engine = create_engine(sync_test_url)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_zjw_split_stage_uses_pipeline_bridge_without_generic_llm(
    db_session,
    tmp_path,
    monkeypatch,
    sync_test_session_factory,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    context = await _create_zjw_context(db_session, tmp_path)
    await db_session.commit()

    async def fail_generic_llm(*_args, **_kwargs):
        raise AssertionError("ZJW pure paper must not use generic LLM splitter")

    monkeypatch.setattr(split_stage, "split_pages_with_llm", fail_generic_llm)
    await asyncio.to_thread(_run_split_stage, sync_test_session_factory, context.file_id, context.task_id)

    draft_count = await _count_drafts_for_file(db_session, context.file_id)
    split_runs = (
        await db_session.execute(select(ZjwSplitRun).where(ZjwSplitRun.file_id == context.file_id))
    ).scalars().all()
    links = (
        await db_session.execute(
            select(ZjwQuestionDraftLink).where(ZjwQuestionDraftLink.split_run_id == split_runs[0].id)
        )
    ).scalars().all()

    assert draft_count == 3
    assert len(split_runs) == 1
    assert split_runs[0].render_id == context.render_id
    assert split_runs[0].source_version == 1
    assert len(links) == 3


@pytest.mark.asyncio
async def test_zjw_handout_split_stage_uses_handout_llm_boundary(
    db_session,
    tmp_path,
    monkeypatch,
    sync_test_session_factory,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    context = await _create_zjw_context(
        db_session,
        tmp_path,
        document_type="handout",
        split_strategy="llm",
        question_count=1,
    )
    await db_session.commit()
    calls: list[str] = []

    async def fake_handout_llm(_pages, markdown, **_kwargs):
        calls.append(markdown)
        return [
            QuestionCandidate(
                question_no=1,
                raw_markdown=markdown,
                stem_text="讲义例题题干",
                answer_text="A",
                solution_text="解析",
                question_type="choice",
                source_page_start=1,
                source_page_end=1,
            )
        ]

    monkeypatch.setattr("app.services.zjw.pipeline_bridge.split_pages_with_llm", fake_handout_llm)
    monkeypatch.setattr(
        split_stage,
        "split_pages_with_llm",
        lambda *_args, **_kwargs: pytest.fail("generic split stage LLM must not be used"),
    )

    await asyncio.to_thread(_run_split_stage, sync_test_session_factory, context.file_id, context.task_id)

    split_run = (
        await db_session.execute(select(ZjwSplitRun).where(ZjwSplitRun.file_id == context.file_id))
    ).scalar_one()
    assert calls
    assert split_run.document_type == "handout"
    assert split_run.split_strategy == "llm"
    assert split_run.rule_version == "zjw-handout-llm-v1"


@pytest.mark.asyncio
async def test_plain_pdf_split_stage_still_uses_generic_llm(
    db_session,
    tmp_path,
    monkeypatch,
    sync_test_session_factory,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    file_rec, task = await _create_plain_file_context(db_session, tmp_path)
    await db_session.commit()
    calls: list[str] = []

    async def fake_generic_llm(_pages, full_markdown, **_kwargs):
        calls.append(full_markdown)
        return [
            QuestionCandidate(
                question_no=1,
                raw_markdown=full_markdown,
                stem_text="普通 PDF 题干",
                answer_text="A",
                solution_text="解析",
                question_type="choice",
                source_page_start=1,
                source_page_end=1,
            )
        ]

    monkeypatch.setattr(split_stage, "split_pages_with_llm", fake_generic_llm)
    await asyncio.to_thread(_run_split_stage, sync_test_session_factory, file_rec.id, task.id)

    assert calls == ["1. 普通 PDF 题干\nA. 选项"]
    assert await _count_drafts_for_file(db_session, file_rec.id) == 1


@pytest.mark.asyncio
async def test_refresh_reusing_file_keeps_old_zjw_drafts_and_classifies_current_split_run(
    db_session,
    tmp_path,
    monkeypatch,
    sync_test_session_factory,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    v1 = await _create_zjw_context(db_session, tmp_path)
    await db_session.commit()
    await asyncio.to_thread(_run_split_stage, sync_test_session_factory, v1.file_id, v1.task_id)

    v1_draft_ids = await _draft_ids_for_task(db_session, v1.task_id)
    await _mark_source_questions_not_current(db_session, v1.paper_id)
    v2 = await _create_zjw_context(
        db_session,
        tmp_path,
        paper_id=v1.paper_id,
        file_id=v1.file_id,
        source_version=2,
        url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        render_hash="v2" * 32,
    )
    await db_session.commit()
    await asyncio.to_thread(_run_split_stage, sync_test_session_factory, v2.file_id, v2.task_id)

    all_draft_count = await _count_drafts_for_file(db_session, v1.file_id)
    v2_draft_ids = await _draft_ids_for_task(db_session, v2.task_id)

    def load_current(sync_session):
        task = sync_session.get(ProcessingTask, v2.task_id)
        return load_classification_draft_ids(sync_session, task=task, file_uuid=v2.file_id)

    with sync_test_session_factory() as sync_session:
        classification_ids = load_current(sync_session)

    assert len(v1_draft_ids) == 3
    assert len(v2_draft_ids) == 3
    assert all_draft_count == 6
    assert set(classification_ids) == {str(draft_id) for draft_id in v2_draft_ids}
    assert not set(classification_ids).intersection(str(draft_id) for draft_id in v1_draft_ids)


@pytest.mark.asyncio
async def test_zjw_split_stage_fails_when_render_context_is_ambiguous(
    db_session,
    tmp_path,
    monkeypatch,
    sync_test_session_factory,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    context = await _create_zjw_context(db_session, tmp_path, bind_task=False)
    await _create_zjw_render_for_same_file(
        db_session,
        tmp_path,
        paper_id=context.paper_id,
        batch_id=context.batch_id,
        origin_input_id=context.origin_input_id,
        file_id=context.file_id,
        source_version=2,
        render_hash="ambiguous"[:8] * 8,
    )
    await db_session.commit()

    await asyncio.to_thread(_run_split_stage, sync_test_session_factory, context.file_id, context.task_id)

    task = await db_session.get(ProcessingTask, context.task_id)
    file_rec = await db_session.get(File, context.file_id)
    assert task.status == TaskStatus.failed
    assert task.error_code == "ZJW_CONTEXT_AMBIGUOUS"
    assert file_rec.error_code == "ZJW_CONTEXT_AMBIGUOUS"


class ZjwContext:
    def __init__(
        self,
        *,
        batch_id: uuid.UUID,
        origin_input_id: uuid.UUID,
        paper_id: uuid.UUID,
        file_id: uuid.UUID,
        task_id: uuid.UUID,
        render_id: uuid.UUID,
    ):
        self.batch_id = batch_id
        self.origin_input_id = origin_input_id
        self.paper_id = paper_id
        self.file_id = file_id
        self.task_id = task_id
        self.render_id = render_id


async def _create_zjw_context(
    db_session,
    tmp_path: Path,
    *,
    document_type: str = "pure_paper",
    split_strategy: str = "rule",
    question_count: int = 3,
    source_version: int = 1,
    paper_id: uuid.UUID | None = None,
    file_id: uuid.UUID | None = None,
    url: str | None = None,
    render_hash: str | None = None,
    bind_task: bool = True,
) -> ZjwContext:
    batch = ImportBatch(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        name=f"zjw-pipeline-v{source_version}",
        source_type="zjw",
    )
    db_session.add(batch)
    await db_session.flush()
    unique_no = uuid.uuid4().int % 1_000_000_000
    url = url or f"https://zujuan.xkw.com/gzsx/shijuan/{unique_no}p1.html"
    render_hash = render_hash or (uuid.uuid4().hex * 2)
    url_input = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        submitted_url=url,
        input_mode="manual_single",
    )
    if paper_id is None:
        resolution = await link_or_create_source_paper(
            db_session,
            url_input=url_input,
            title="主流程试卷",
            document_type=document_type,
            split_strategy=split_strategy,
        )
        paper_id = resolution.paper.id
    else:
        url_input.status = "linked"
        url_input.source_paper_id = paper_id

    file_rec = await _get_or_create_file(db_session, tmp_path, batch_id=batch.id, file_id=file_id)
    task = ProcessingTask(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        file_id=file_rec.id,
        task_type=TaskType.parse_file,
        status=TaskStatus.queued,
        retry_from="split",
        stages=init_stages(),
    )
    task.stages["mineru"]["status"] = TaskStatus.succeeded.value
    task.stages["mineru"]["progress"] = 1.0
    db_session.add(task)
    await db_session.flush()
    render = await _create_zjw_render_for_same_file(
        db_session,
        tmp_path,
        paper_id=paper_id,
        batch_id=batch.id,
        origin_input_id=url_input.id,
        file_id=file_rec.id,
        source_version=source_version,
        render_hash=render_hash,
        processing_task_id=task.id if bind_task else None,
    )
    questions = await _create_source_questions(
        db_session,
        tmp_path,
        paper_id=paper_id,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        source_version=source_version,
        count=question_count,
    )
    full_markdown = "\n\n".join(
        f"{question.question_no_norm}. {question.raw_text}\nA. 选项" for question in questions
    )
    mineru_dir = settings.STORAGE_ROOT / str(file_rec.id) / "mineru_output"
    mineru_dir.mkdir(parents=True, exist_ok=True)
    (mineru_dir / "full.md").write_text(full_markdown, encoding="utf-8")
    db_session.add(
        ParsedPage(
            file_id=file_rec.id,
            page_no=source_version,
            raw_markdown=full_markdown,
        )
    )
    db_session.add_all(
        [
            OcrBlock(
                file_id=file_rec.id,
                page_no=source_version,
                block_type=BlockType.text,
                text=f"{question.question_no_norm}. {question.raw_text}",
                markdown_text=f"{question.question_no_norm}. {question.raw_text}",
                reading_order=question.source_order,
            )
            for question in questions
        ]
    )
    await db_session.flush()
    return ZjwContext(
        batch_id=batch.id,
        origin_input_id=url_input.id,
        paper_id=paper_id,
        file_id=file_rec.id,
        task_id=task.id,
        render_id=render.id,
    )


async def _get_or_create_file(
    db_session,
    tmp_path: Path,
    *,
    batch_id: uuid.UUID,
    file_id: uuid.UUID | None,
) -> File:
    if file_id is not None:
        file_rec = await db_session.get(File, file_id)
        if file_rec is None:
            raise AssertionError("test file not found")
        return file_rec
    file_rec = File(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch_id,
        filename="zjw-pipeline.pdf",
        file_type=FileType.pdf,
        storage_path=str(tmp_path / "zjw-pipeline.pdf"),
        content_hash=str(uuid.uuid4()).replace("-", "")[:64].ljust(64, "0"),
        parse_status=ParseStatus.uploaded,
        license_type=LicenseType.reference,
        total_pages=1,
    )
    db_session.add(file_rec)
    await db_session.flush()
    return file_rec


async def _create_zjw_render_for_same_file(
    db_session,
    tmp_path: Path,
    *,
    paper_id: uuid.UUID,
    batch_id: uuid.UUID,
    origin_input_id: uuid.UUID,
    file_id: uuid.UUID,
    source_version: int,
    render_hash: str,
    processing_task_id: uuid.UUID | None = None,
) -> ZjwPaperRender:
    render = ZjwPaperRender(
        tenant_id=TENANT_ID,
        paper_id=paper_id,
        import_batch_id=batch_id,
        origin_input_id=origin_input_id,
        source_version=source_version,
        file_id=file_id,
        processing_task_id=processing_task_id,
        render_version="zjw-paper-render-v1",
        normalized_html_path=str(tmp_path / f"normalized-{source_version}.html"),
        pdf_path=str(tmp_path / f"paper-{source_version}.pdf"),
        render_hash=render_hash,
        pdf_hash="p" * 64,
        page_count=1,
        viewport_json={},
        status="rendered",
    )
    db_session.add(render)
    await db_session.flush()
    return render


async def _create_source_questions(
    db_session,
    tmp_path: Path,
    *,
    paper_id: uuid.UUID,
    import_batch_id: uuid.UUID,
    origin_input_id: uuid.UUID,
    source_version: int,
    count: int,
) -> list[ZjwSourceQuestion]:
    parsed = parse_zjw_html(
        (FIXTURE_DIR / "paper_pure_001.html").read_text(encoding="utf-8"),
        source_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
    )
    questions: list[ZjwSourceQuestion] = []
    for parsed_question in parsed.questions[:count]:
        answer_path = tmp_path / f"answer-v{source_version}-{parsed_question.source_order}.html"
        solution_path = tmp_path / f"solution-v{source_version}-{parsed_question.source_order}.html"
        answer_path.write_text("<div>来源答案 A</div>", encoding="utf-8")
        solution_path.write_text("<div>来源解析</div>", encoding="utf-8")
        questions.append(
            ZjwSourceQuestion(
                tenant_id=TENANT_ID,
                paper_id=paper_id,
                import_batch_id=import_batch_id,
                origin_input_id=origin_input_id,
                source_site="zujuan.xkw.com",
                source_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
                source_version=source_version,
                is_current=True,
                source_order=parsed_question.source_order,
                question_no=parsed_question.question_no,
                question_no_norm=parsed_question.question_no_norm,
                display_question_no=parsed_question.display_question_no,
                section_title=parsed_question.section_title,
                question_type_source=parsed_question.question_type_source,
                question_type_norm=parsed_question.question_type_norm,
                knowledge_points_json=["函数概念"],
                raw_html_path=str(tmp_path / f"raw-{parsed_question.source_order}.html"),
                answer_html_path=str(answer_path),
                solution_html_path=str(solution_path),
                raw_text=parsed_question.raw_text,
                dom_hash=f"{source_version}{parsed_question.source_order:063d}"[-64:],
                text_hash=f"{source_version}{parsed_question.source_order:063d}"[-64:],
                status="parsed",
            )
        )
    db_session.add_all(questions)
    await db_session.flush()
    return questions


async def _create_plain_file_context(db_session, tmp_path: Path) -> tuple[File, ProcessingTask]:
    file_rec = File(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        filename="plain.pdf",
        file_type=FileType.pdf,
        storage_path=str(tmp_path / "plain.pdf"),
        content_hash="plain".ljust(64, "0"),
        parse_status=ParseStatus.uploaded,
        license_type=LicenseType.reference,
        total_pages=1,
    )
    db_session.add(file_rec)
    await db_session.flush()
    task = ProcessingTask(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        file_id=file_rec.id,
        task_type=TaskType.parse_file,
        status=TaskStatus.queued,
        retry_from="split",
        stages=init_stages(),
    )
    task.stages["mineru"]["status"] = TaskStatus.succeeded.value
    task.stages["mineru"]["progress"] = 1.0
    db_session.add(task)
    full_markdown = "1. 普通 PDF 题干\nA. 选项"
    mineru_dir = settings.STORAGE_ROOT / str(file_rec.id) / "mineru_output"
    mineru_dir.mkdir(parents=True, exist_ok=True)
    (mineru_dir / "full.md").write_text(full_markdown, encoding="utf-8")
    db_session.add(
        ParsedPage(
            file_id=file_rec.id,
            page_no=1,
            raw_markdown=full_markdown,
        )
    )
    db_session.add(
        OcrBlock(
            file_id=file_rec.id,
            page_no=1,
            block_type=BlockType.text,
            text=full_markdown,
            markdown_text=full_markdown,
            reading_order=1,
        )
    )
    await db_session.flush()
    return file_rec, task


async def _mark_source_questions_not_current(db_session, paper_id: uuid.UUID) -> None:
    questions = (
        await db_session.execute(
            select(ZjwSourceQuestion).where(ZjwSourceQuestion.paper_id == paper_id)
        )
    ).scalars()
    for question in questions:
        question.is_current = False
    await db_session.flush()


async def _draft_ids_for_task(db_session, task_id: uuid.UUID) -> list[uuid.UUID]:
    rows = (
        await db_session.execute(
            select(ZjwQuestionDraftLink.draft_id)
            .where(
                ZjwQuestionDraftLink.processing_task_id == task_id,
                ZjwQuestionDraftLink.draft_id.is_not(None),
            )
            .order_by(ZjwQuestionDraftLink.created_at)
        )
    ).scalars()
    return list(rows)


async def _count_drafts_for_file(db_session, file_id: uuid.UUID) -> int:
    return (
        await db_session.execute(select(func.count(QuestionDraft.id)).where(QuestionDraft.file_id == file_id))
    ).scalar_one()


def _run_split_stage(sync_factory, file_id: uuid.UUID, task_id: uuid.UUID) -> None:
    with sync_factory() as session:
        file_rec = session.get(File, file_id)
        task = session.get(ProcessingTask, task_id)
        split_stage.run_split_stage(
            session,
            file_uuid=file_id,
            task_uuid=task_id,
            task=task,
            file=file_rec,
        )
