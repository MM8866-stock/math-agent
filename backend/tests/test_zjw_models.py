"""Metadata tests for ZJW import ORM models."""

import uuid

import pytest
from sqlalchemy import select

import app.models  # noqa: F401 - register models on Base.metadata
from app.database import Base
from app.models.file import File, FileType, LicenseType, ParseStatus
from app.models.import_batch import ImportBatch
from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
from app.models.question import Question
from app.models.question_draft import QuestionDraft, QuestionType
from app.models.zjw_import_url_input import ZjwImportUrlInput
from app.models.zjw_paper_render import ZjwPaperRender
from app.models.zjw_question_draft_link import ZjwQuestionDraftLink
from app.models.zjw_source_paper import ZjwSourcePaper
from app.models.zjw_source_question import ZjwSourceQuestion
from app.models.zjw_split_run import ZjwSplitRun


TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


def test_zjw_tables_are_registered():
    table_names = set(Base.metadata.tables)

    assert {
        "zjw_import_url_inputs",
        "zjw_source_papers",
        "zjw_source_questions",
        "zjw_paper_renders",
        "zjw_split_runs",
        "zjw_question_draft_links",
    } <= table_names


def test_import_batches_have_source_type():
    table = Base.metadata.tables["import_batches"]

    assert "source_type" in table.c
    assert table.c.source_type.default.arg == "file_upload"
    assert table.c.source_type.server_default.arg == "file_upload"


def test_source_question_constraints_cover_nullable_question_no():
    table = Base.metadata.tables["zjw_source_questions"]
    index_names = {index.name for index in table.indexes}
    constraint_names = {constraint.name for constraint in table.constraints}
    order_constraint = next(
        constraint
        for constraint in table.constraints
        if constraint.name == "uq_zjw_source_questions_order"
    )

    assert "source_version" in table.c
    assert table.c.source_version.default.arg == 1
    assert table.c.source_version.server_default.arg == "1"
    assert "is_current" in table.c
    assert table.c.is_current.default.arg is True
    assert "import_batch_id" in table.c
    assert "origin_input_id" in table.c
    assert "uq_zjw_source_questions_order" in constraint_names
    assert {column.name for column in order_constraint.columns} == {
        "tenant_id",
        "paper_id",
        "source_version",
        "source_order",
    }
    assert "idx_zjw_source_questions_no_dom" in index_names
    assert "uq_zjw_source_questions_current_order" in index_names
    assert "idx_zjw_source_questions_current" in index_names
    assert "idx_zjw_source_questions_batch_version" in index_names
    assert "idx_zjw_source_questions_origin_input" in index_names


def test_source_question_versioned_uniqueness_allows_refresh_history():
    table = Base.metadata.tables["zjw_source_questions"]
    indexes = {index.name: index for index in table.indexes}

    external_index = indexes["idx_zjw_source_questions_external_id"]
    current_order_index = indexes["uq_zjw_source_questions_current_order"]
    no_dom_index = indexes["idx_zjw_source_questions_no_dom"]

    assert [column.name for column in external_index.columns] == [
        "tenant_id",
        "paper_id",
        "source_version",
        "external_question_id",
    ]
    assert external_index.unique is False
    assert str(external_index.dialect_options["postgresql"]["where"]) == (
        "external_question_id IS NOT NULL"
    )
    assert [column.name for column in current_order_index.columns] == [
        "tenant_id",
        "paper_id",
        "source_order",
    ]
    assert str(current_order_index.dialect_options["postgresql"]["where"]) == (
        "is_current = true"
    )
    assert "source_version" in {column.name for column in no_dom_index.columns}
    assert no_dom_index.unique is False


def test_question_draft_link_active_uniqueness_is_indexed():
    table = Base.metadata.tables["zjw_question_draft_links"]
    indexes = {index.name: index for index in table.indexes}

    active_index = indexes["uq_zjw_links_active_source"]
    question_index = indexes["idx_zjw_links_question"]
    assert active_index.unique is True
    assert str(active_index.dialect_options["postgresql"]["where"]) == "status = 'active'"
    assert question_index.unique is False
    assert str(question_index.dialect_options["postgresql"]["where"]) == (
        "question_id IS NOT NULL"
    )


def test_render_and_split_runs_keep_version_provenance_fields():
    render_table = Base.metadata.tables["zjw_paper_renders"]
    split_table = Base.metadata.tables["zjw_split_runs"]
    render_indexes = {index.name for index in render_table.indexes}
    split_indexes = {index.name for index in split_table.indexes}
    render_constraints = {constraint.name: constraint for constraint in render_table.constraints}

    for table in (render_table, split_table):
        assert "import_batch_id" in table.c
        assert "origin_input_id" in table.c
        assert "source_version" in table.c
        assert table.c.source_version.default.arg == 1
        assert table.c.source_version.server_default.arg == "1"

    assert "idx_zjw_renders_paper_version" in render_indexes
    assert "idx_zjw_renders_hash_lookup" in render_indexes
    assert "idx_zjw_renders_batch" in render_indexes
    assert "idx_zjw_renders_origin_input" in render_indexes
    assert "idx_zjw_split_runs_paper_version" in split_indexes
    assert "idx_zjw_split_runs_batch" in split_indexes
    assert "idx_zjw_split_runs_origin_input" in split_indexes
    assert [column.name for column in render_constraints["uq_zjw_renders_version_hash"].columns] == [
        "tenant_id",
        "paper_id",
        "source_version",
        "render_hash",
    ]


@pytest.mark.asyncio
async def test_source_questions_allow_duplicate_external_id_and_hash(db_session):
    batch, url_input, paper = await _create_zjw_paper(db_session)

    db_session.add_all(
        [
            _source_question(
                batch=batch,
                url_input=url_input,
                paper=paper,
                source_order=1,
                external_question_id="same-external-id",
                question_no=None,
                dom_hash="same-dom-hash",
            ),
            _source_question(
                batch=batch,
                url_input=url_input,
                paper=paper,
                source_order=2,
                external_question_id="same-external-id",
                question_no=None,
                dom_hash="same-dom-hash",
            ),
        ]
    )

    await db_session.flush()

    rows = (
        await db_session.execute(
            select(ZjwSourceQuestion)
            .where(ZjwSourceQuestion.paper_id == paper.id)
            .order_by(ZjwSourceQuestion.source_order)
        )
    ).scalars().all()
    assert [row.source_order for row in rows] == [1, 2]


@pytest.mark.asyncio
async def test_question_draft_links_allow_same_question_id_history(db_session):
    batch, url_input, paper = await _create_zjw_paper(db_session)
    file_rec = File(
        id=uuid.uuid4(),
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        filename="zjw-history.pdf",
        file_type=FileType.pdf,
        storage_path="/tmp/zjw-history.pdf",
        parse_status=ParseStatus.review_pending,
        license_type=LicenseType.reference,
    )
    db_session.add(file_rec)
    await db_session.flush()
    task = ProcessingTask(
        id=uuid.uuid4(),
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        file_id=file_rec.id,
        task_type=TaskType.parse_file,
        status=TaskStatus.succeeded,
        progress=1.0,
    )
    render = ZjwPaperRender(
        id=uuid.uuid4(),
        tenant_id=TENANT_ID,
        paper_id=paper.id,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        source_version=1,
        file_id=file_rec.id,
        processing_task_id=task.id,
        render_version="test-render",
        normalized_html_path="/tmp/normalized.html",
        pdf_path="/tmp/zjw-history.pdf",
        render_hash="render-hash-history",
        pdf_hash="pdf-hash-history",
        viewport_json={},
        status="rendered",
    )
    db_session.add_all([task, render])
    await db_session.flush()
    split_run = ZjwSplitRun(
        id=uuid.uuid4(),
        tenant_id=TENANT_ID,
        paper_id=paper.id,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        source_version=1,
        render_id=render.id,
        file_id=file_rec.id,
        processing_task_id=task.id,
        document_type="pure_paper",
        split_strategy="rule",
        rule_version="test-rule",
        question_count_expected=2,
        question_count_matched=2,
        split_report_json={},
        status="succeeded",
    )
    questions = [
        _source_question(batch=batch, url_input=url_input, paper=paper, source_order=1),
        _source_question(batch=batch, url_input=url_input, paper=paper, source_order=2),
    ]
    formal_question = Question(
        id=uuid.uuid4(),
        tenant_id=TENANT_ID,
        subject="math",
        question_type=QuestionType.choice,
        stem_text="正式题",
    )
    drafts = [
        QuestionDraft(
            id=uuid.uuid4(),
            tenant_id=TENANT_ID,
            file_id=file_rec.id,
            question_no=1,
            stem_text="版本 1",
            question_type=QuestionType.choice,
        ),
        QuestionDraft(
            id=uuid.uuid4(),
            tenant_id=TENANT_ID,
            file_id=file_rec.id,
            question_no=2,
            stem_text="版本 2",
            question_type=QuestionType.choice,
        ),
    ]
    db_session.add_all([split_run, formal_question, *questions, *drafts])
    await db_session.flush()
    db_session.add_all(
        [
            ZjwQuestionDraftLink(
                tenant_id=TENANT_ID,
                source_question_id=questions[0].id,
                split_run_id=split_run.id,
                file_id=file_rec.id,
                processing_task_id=task.id,
                draft_id=drafts[0].id,
                question_id=formal_question.id,
                markdown_span_json={"start": 0, "end": 10},
                page_range_json=[1],
                block_ids_json=[],
                split_evidence_json={},
                metadata_snapshot={},
                status="published",
            ),
            ZjwQuestionDraftLink(
                tenant_id=TENANT_ID,
                source_question_id=questions[1].id,
                split_run_id=split_run.id,
                file_id=file_rec.id,
                processing_task_id=task.id,
                draft_id=drafts[1].id,
                question_id=formal_question.id,
                markdown_span_json={"start": 10, "end": 20},
                page_range_json=[1],
                block_ids_json=[],
                split_evidence_json={},
                metadata_snapshot={},
                status="published",
            ),
        ]
    )

    await db_session.flush()

    link_count = (
        await db_session.execute(
            select(ZjwQuestionDraftLink).where(
                ZjwQuestionDraftLink.question_id == formal_question.id
            )
        )
    ).scalars().all()
    assert len(link_count) == 2


async def _create_zjw_paper(db_session):
    batch = ImportBatch(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        name=f"zjw-models-{uuid.uuid4()}",
        source_type="zjw",
    )
    db_session.add(batch)
    await db_session.flush()
    url_input = ZjwImportUrlInput(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        source_site="zujuan.xkw.com",
        input_kind="manual_detail_url",
        page_type="detail",
        input_mode="manual_single",
        submitted_url=f"https://zujuan.xkw.com/gzsx/shijuan/{uuid.uuid4().hex}p1.html",
        normalized_url=f"https://zujuan.xkw.com/gzsx/shijuan/{uuid.uuid4().hex}p1.html",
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
        url=url_input.normalized_url,
        title="模型约束测试卷",
        raw_html_path="/tmp/raw.html",
        raw_html_hash=uuid.uuid4().hex,
        status="parsed",
        question_count=0,
    )
    db_session.add(paper)
    await db_session.flush()
    url_input.source_paper_id = paper.id
    await db_session.flush()
    return batch, url_input, paper


def _source_question(
    *,
    batch: ImportBatch,
    url_input: ZjwImportUrlInput,
    paper: ZjwSourcePaper,
    source_order: int,
    external_question_id: str | None = None,
    question_no: str | None = None,
    dom_hash: str | None = None,
) -> ZjwSourceQuestion:
    return ZjwSourceQuestion(
        tenant_id=TENANT_ID,
        paper_id=paper.id,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        source_site="zujuan.xkw.com",
        source_url=paper.url,
        external_question_id=external_question_id,
        source_version=1,
        is_current=True,
        source_order=source_order,
        question_no=question_no,
        question_no_norm=source_order,
        display_question_no=str(source_order),
        question_type_source="选择题",
        question_type_norm="choice",
        raw_html_path=f"/tmp/q{source_order}.html",
        raw_text=f"题目 {source_order}",
        dom_hash=dom_hash or f"dom-hash-{source_order}",
        text_hash=f"text-hash-{source_order}",
        metadata_json={},
        quality_flags_json=[],
        status="parsed",
    )
