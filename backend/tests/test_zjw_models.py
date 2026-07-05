"""Metadata tests for ZJW import ORM models."""

import app.models  # noqa: F401 - register models on Base.metadata
from app.database import Base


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

    assert "uq_zjw_source_questions_order" in constraint_names
    assert "uq_zjw_source_questions_no_dom" in index_names


def test_question_draft_link_active_uniqueness_is_indexed():
    table = Base.metadata.tables["zjw_question_draft_links"]
    indexes = {index.name: index for index in table.indexes}

    active_index = indexes["uq_zjw_links_active_source"]
    assert active_index.unique is True
    assert str(active_index.dialect_options["postgresql"]["where"]) == "status = 'active'"
