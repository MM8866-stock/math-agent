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
    assert "uq_zjw_source_questions_order" in constraint_names
    assert {column.name for column in order_constraint.columns} == {
        "tenant_id",
        "paper_id",
        "source_version",
        "source_order",
    }
    assert "uq_zjw_source_questions_no_dom" in index_names
    assert "uq_zjw_source_questions_current_order" in index_names
    assert "idx_zjw_source_questions_current" in index_names


def test_source_question_versioned_uniqueness_allows_refresh_history():
    table = Base.metadata.tables["zjw_source_questions"]
    indexes = {index.name: index for index in table.indexes}

    external_index = indexes["uq_zjw_source_questions_external_id"]
    current_order_index = indexes["uq_zjw_source_questions_current_order"]
    no_dom_index = indexes["uq_zjw_source_questions_no_dom"]

    assert [column.name for column in external_index.columns] == [
        "tenant_id",
        "paper_id",
        "source_version",
        "external_question_id",
    ]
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


def test_question_draft_link_active_uniqueness_is_indexed():
    table = Base.metadata.tables["zjw_question_draft_links"]
    indexes = {index.name: index for index in table.indexes}

    active_index = indexes["uq_zjw_links_active_source"]
    assert active_index.unique is True
    assert str(active_index.dialect_options["postgresql"]["where"]) == "status = 'active'"
