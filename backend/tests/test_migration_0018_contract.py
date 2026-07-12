import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError


EXPECTED_BUSINESS_TABLES = {
    "audit_events",
    "difficulty_dimensions",
    "difficulty_grade_mapping",
    "difficulty_levels",
    "difficulty_rubrics",
    "embedding_rebuild_jobs",
    "files",
    "import_batches",
    "import_jobs",
    "model_bindings",
    "model_providers",
    "paper_questions",
    "papers",
    "processing_artifacts",
    "question_candidates",
    "question_embeddings",
    "questions",
    "review_policies",
}
OBSOLETE_TABLES = {
    "llm_call_logs",
    "ocr_blocks",
    "parsed_pages",
    "processing_tasks",
    "question_drafts",
    "question_ingestion_issues",
    "question_lineage",
    "question_metadata_suggestions",
    "topics",
    "zjw_import_url_inputs",
    "zjw_paper_renders",
    "zjw_question_draft_links",
    "zjw_source_papers",
    "zjw_source_questions",
    "zjw_split_runs",
}


@pytest.fixture(scope="module")
def migrated_database():
    database_url = os.getenv("DATABASE_URL_SYNC")
    if not database_url:
        pytest.skip("DATABASE_URL_SYNC 未配置，跳过 PostgreSQL 迁移元数据契约测试")

    engine = create_engine(database_url, pool_pre_ping=True)
    if engine.dialect.name != "postgresql":
        engine.dispose()
        pytest.skip("迁移元数据契约测试仅支持 PostgreSQL")

    try:
        with engine.connect() as connection:
            yield connection
    except OperationalError as exc:
        pytest.skip(f"PostgreSQL 不可用，跳过迁移元数据契约测试: {exc}")
    finally:
        engine.dispose()


def test_0018_declares_one_way_shared_bank_cutover():
    migration = Path(
        "alembic/versions/0018_shared_question_bank_foundation.py"
    ).read_text()

    assert 'revision = "0018_shared_bank_foundation"' in migration
    assert 'down_revision = "0017_fix_zjw_render_hash"' in migration
    assert "CREATE EXTENSION IF NOT EXISTS vector" in migration


def test_0018_replaces_old_tables_and_removes_tenant_scope(migrated_database):
    revision = migrated_database.execute(
        text("SELECT version_num FROM alembic_version")
    ).scalar_one()
    tables = set(
        migrated_database.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ).scalars()
    )
    tenant_tables = set(
        migrated_database.execute(
            text(
                """
                SELECT table_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND column_name = 'tenant_id'
                """
            )
        ).scalars()
    )

    assert revision == "0018_shared_bank_foundation"
    assert EXPECTED_BUSINESS_TABLES <= tables
    assert not OBSOLETE_TABLES & tables
    assert not EXPECTED_BUSINESS_TABLES & tenant_tables


def test_0018_questions_use_identity_without_legacy_difficulty(migrated_database):
    question_columns = {
        row.column_name: row
        for row in migrated_database.execute(
            text(
                """
                SELECT column_name, data_type, is_identity, identity_generation
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'questions'
                """
            )
        )
    }
    question_number = question_columns["question_number"]

    assert question_number.data_type == "bigint"
    assert question_number.is_identity == "YES"
    assert question_number.identity_generation == "BY DEFAULT"
    assert "difficulty" not in question_columns
    assert {
        "difficulty_score",
        "difficulty_label",
        "difficulty_rubric_id",
        "current_difficulty_assessment_id",
    } <= question_columns.keys()


def test_0018_embeddings_use_vector_and_exactly_one_owner(migrated_database):
    embedding_type = migrated_database.execute(
        text(
            """
            SELECT format_type(attribute.atttypid, attribute.atttypmod)
            FROM pg_attribute AS attribute
            JOIN pg_class AS table_row ON table_row.oid = attribute.attrelid
            JOIN pg_namespace AS namespace ON namespace.oid = table_row.relnamespace
            WHERE namespace.nspname = 'public'
              AND table_row.relname = 'question_embeddings'
              AND attribute.attname = 'embedding'
              AND attribute.attnum > 0
            """
        )
    ).scalar_one()
    owner_check = migrated_database.execute(
        text(
            """
            SELECT pg_get_constraintdef(oid)
            FROM pg_constraint
            WHERE conname = 'ck_question_embeddings_exactly_one_owner'
            """
        )
    ).scalar_one()

    assert embedding_type == "vector(1024)"
    assert "question_id IS NOT NULL" in owner_check
    assert "candidate_id IS NOT NULL" in owner_check
    assert "<>" in owner_check


def test_0018_foreign_keys_follow_the_deletion_matrix(migrated_database):
    expected_delete_actions = {
        ("embedding_rebuild_jobs", "new_binding_id"): "RESTRICT",
        ("embedding_rebuild_jobs", "old_binding_id"): "RESTRICT",
        ("import_jobs", "batch_id"): "CASCADE",
        ("import_jobs", "paper_id"): "RESTRICT",
        ("model_bindings", "provider_id"): "RESTRICT",
        ("paper_questions", "candidate_id"): "SET NULL",
        ("paper_questions", "linked_by_job_id"): "SET NULL",
        ("paper_questions", "paper_id"): "CASCADE",
        ("paper_questions", "question_id"): "RESTRICT",
        ("papers", "created_by_job_id"): "SET NULL",
        ("papers", "current_result_job_id"): "SET NULL",
        ("papers", "standard_file_id"): "RESTRICT",
        ("processing_artifacts", "file_id"): "RESTRICT",
        ("processing_artifacts", "import_job_id"): "CASCADE",
        ("question_candidates", "import_job_id"): "CASCADE",
        ("question_embeddings", "candidate_id"): "CASCADE",
        ("question_embeddings", "question_id"): "CASCADE",
        ("questions", "created_by_job_id"): "SET NULL",
    }
    delete_actions = {
        (row.table_name, row.column_name): row.delete_action
        for row in migrated_database.execute(
            text(
                """
                SELECT source_table.relname AS table_name,
                       source_column.attname AS column_name,
                       CASE foreign_key.confdeltype
                           WHEN 'c' THEN 'CASCADE'
                           WHEN 'r' THEN 'RESTRICT'
                           WHEN 'n' THEN 'SET NULL'
                           WHEN 'd' THEN 'SET DEFAULT'
                           ELSE 'NO ACTION'
                       END AS delete_action
                FROM pg_constraint AS foreign_key
                JOIN pg_class AS source_table
                  ON source_table.oid = foreign_key.conrelid
                JOIN LATERAL unnest(foreign_key.conkey) WITH ORDINALITY
                  AS key_column(attnum, ordinality) ON true
                JOIN pg_attribute AS source_column
                  ON source_column.attrelid = source_table.oid
                 AND source_column.attnum = key_column.attnum
                WHERE foreign_key.contype = 'f'
                """
            )
        )
    }

    for foreign_key, delete_action in expected_delete_actions.items():
        assert delete_actions[foreign_key] == delete_action


def test_0018_creates_partial_uniqueness_and_hnsw_cosine_index(migrated_database):
    index_definitions = {
        row.indexname: " ".join(row.indexdef.lower().split())
        for row in migrated_database.execute(
            text(
                """
                SELECT indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = 'public'
                """
            )
        )
    }
    expected_partial_unique_indexes = {
        "uq_import_jobs_one_running_per_paper": "where",
        "uq_model_bindings_active_purpose": "where",
        "uq_papers_canonical_url": "where",
        "uq_papers_local_content_hash": "where",
        "uq_papers_source_external_id": "where",
        "uq_question_embeddings_candidate_version": "where",
        "uq_question_embeddings_question_version": "where",
        "uq_review_policies_current": "where",
    }

    for index_name, partial_marker in expected_partial_unique_indexes.items():
        index_definition = index_definitions[index_name]
        assert "create unique index" in index_definition
        assert partial_marker in index_definition

    hnsw_definition = index_definitions["idx_question_embeddings_question_hnsw"]
    assert "using hnsw" in hnsw_definition
    assert "vector_cosine_ops" in hnsw_definition
    assert "where (question_id is not null)" in hnsw_definition
