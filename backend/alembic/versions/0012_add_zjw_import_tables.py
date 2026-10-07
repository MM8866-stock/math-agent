"""add zjw import tables

Revision ID: 0012_zjw_import_tables
Revises: 0011_import_batches
Create Date: 2026-07-05
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0012_zjw_import_tables"
down_revision = "0011_import_batches"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """新建 zjw_import_url_inputs、zjw_source_papers/questions、zjw_paper_renders、zjw_split_runs、zjw_question_draft_links 六张表及其索引，并给 import_batches 增加列。"""
    op.add_column(
        "import_batches",
        sa.Column(
            "source_type",
            sa.String(length=32),
            server_default="file_upload",
            nullable=False,
        ),
    )

    op.create_table(
        "zjw_import_url_inputs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("import_batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("parent_input_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("source_paper_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "source_site",
            sa.String(length=64),
            server_default="zujuan.xkw.com",
            nullable=False,
        ),
        sa.Column("input_kind", sa.String(length=32), nullable=False),
        sa.Column("page_type", sa.String(length=16), nullable=False),
        sa.Column("input_mode", sa.String(length=32), nullable=True),
        sa.Column("submitted_url", sa.Text(), nullable=False),
        sa.Column("normalized_url", sa.String(length=1024), nullable=True),
        sa.Column("canonical_url", sa.String(length=1024), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "report_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["import_batch_id"], ["import_batches.id"]),
        sa.ForeignKeyConstraint(["parent_input_id"], ["zjw_import_url_inputs.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_zjw_url_inputs_batch_created",
        "zjw_import_url_inputs",
        ["tenant_id", "import_batch_id", "created_at"],
    )
    op.create_index(
        "idx_zjw_url_inputs_normalized",
        "zjw_import_url_inputs",
        ["tenant_id", "normalized_url"],
    )
    op.create_index(
        "idx_zjw_url_inputs_kind_status",
        "zjw_import_url_inputs",
        ["tenant_id", "input_kind", "status"],
    )
    op.create_index("idx_zjw_url_inputs_parent", "zjw_import_url_inputs", ["parent_input_id"])
    op.create_index(
        "idx_zjw_url_inputs_source_paper",
        "zjw_import_url_inputs",
        ["source_paper_id"],
    )

    op.create_table(
        "zjw_source_papers",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("import_batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("origin_input_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("discovered_from_input_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "source_site",
            sa.String(length=64),
            server_default="zujuan.xkw.com",
            nullable=False,
        ),
        sa.Column("url", sa.String(length=1024), nullable=False),
        sa.Column("canonical_url", sa.String(length=1024), nullable=True),
        sa.Column("title", sa.String(length=512), nullable=True),
        sa.Column("subject", sa.String(length=64), nullable=True),
        sa.Column("stage", sa.String(length=64), nullable=True),
        sa.Column("grade", sa.String(length=64), nullable=True),
        sa.Column("document_type", sa.String(length=32), server_default="pure_paper", nullable=False),
        sa.Column("split_strategy", sa.String(length=32), server_default="rule", nullable=False),
        sa.Column("raw_html_path", sa.String(length=1024), nullable=True),
        sa.Column("raw_html_hash", sa.String(length=64), nullable=True),
        sa.Column("parser_version", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("question_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("draft_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("skipped_question_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "report_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("last_downloaded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["discovered_from_input_id"], ["zjw_import_url_inputs.id"]),
        sa.ForeignKeyConstraint(["import_batch_id"], ["import_batches.id"]),
        sa.ForeignKeyConstraint(["origin_input_id"], ["zjw_import_url_inputs.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "source_site", "url", name="uq_zjw_source_papers_url"),
    )
    op.create_index(
        "uq_zjw_source_papers_canonical",
        "zjw_source_papers",
        ["tenant_id", "source_site", "canonical_url"],
        unique=True,
        postgresql_where=sa.text("canonical_url IS NOT NULL"),
    )
    op.create_index(
        "idx_zjw_source_papers_batch_updated",
        "zjw_source_papers",
        ["import_batch_id", "updated_at"],
    )
    op.create_index(
        "idx_zjw_source_papers_status_updated",
        "zjw_source_papers",
        ["tenant_id", "status", "updated_at"],
    )
    op.create_index(
        "idx_zjw_source_papers_doc_strategy",
        "zjw_source_papers",
        ["tenant_id", "document_type", "split_strategy"],
    )
    op.create_index(
        "idx_zjw_source_papers_raw_hash",
        "zjw_source_papers",
        ["tenant_id", "raw_html_hash"],
    )
    op.create_foreign_key(
        "fk_zjw_url_inputs_source_paper_id",
        "zjw_import_url_inputs",
        "zjw_source_papers",
        ["source_paper_id"],
        ["id"],
    )

    op.create_table(
        "zjw_source_questions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("paper_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "source_site",
            sa.String(length=64),
            server_default="zujuan.xkw.com",
            nullable=False,
        ),
        sa.Column("source_url", sa.String(length=1024), nullable=False),
        sa.Column("external_question_id", sa.String(length=128), nullable=True),
        sa.Column("source_order", sa.Integer(), nullable=False),
        sa.Column("question_no", sa.String(length=32), nullable=True),
        sa.Column("question_no_norm", sa.Integer(), nullable=True),
        sa.Column("display_question_no", sa.String(length=64), nullable=True),
        sa.Column("section_title", sa.String(length=128), nullable=True),
        sa.Column("question_type_source", sa.String(length=64), nullable=True),
        sa.Column("question_type_norm", sa.String(length=32), nullable=True),
        sa.Column("difficulty_coefficient", sa.Numeric(5, 4), nullable=True),
        sa.Column("difficulty_hint", sa.String(length=16), nullable=True),
        sa.Column(
            "knowledge_points_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("raw_html_path", sa.String(length=1024), nullable=False),
        sa.Column("answer_html_path", sa.String(length=1024), nullable=True),
        sa.Column("solution_html_path", sa.String(length=1024), nullable=True),
        sa.Column("preview_html_path", sa.String(length=1024), nullable=True),
        sa.Column("preview_png_path", sa.String(length=1024), nullable=True),
        sa.Column("raw_text", sa.Text(), nullable=True),
        sa.Column("dom_hash", sa.String(length=64), nullable=False),
        sa.Column("text_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "quality_flags_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=32), server_default="parsed", nullable=False),
        sa.Column("current_split_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("current_draft_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("current_question_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["current_draft_id"], ["question_drafts.id"]),
        sa.ForeignKeyConstraint(["current_question_id"], ["questions.id"]),
        sa.ForeignKeyConstraint(["paper_id"], ["zjw_source_papers.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "paper_id", "source_order", name="uq_zjw_source_questions_order"),
    )
    op.create_index(
        "uq_zjw_source_questions_external_id",
        "zjw_source_questions",
        ["tenant_id", "source_site", "external_question_id"],
        unique=True,
        postgresql_where=sa.text("external_question_id IS NOT NULL"),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_zjw_source_questions_no_dom "
        "ON zjw_source_questions (tenant_id, paper_id, COALESCE(question_no, ''), dom_hash)"
    )
    op.create_index(
        "idx_zjw_source_questions_no_norm",
        "zjw_source_questions",
        ["paper_id", "question_no_norm"],
    )
    op.create_index(
        "idx_zjw_source_questions_status_updated",
        "zjw_source_questions",
        ["tenant_id", "status", "updated_at"],
    )
    op.create_index(
        "idx_zjw_source_questions_current_draft",
        "zjw_source_questions",
        ["tenant_id", "current_draft_id"],
    )
    op.create_index(
        "idx_zjw_source_questions_current_question",
        "zjw_source_questions",
        ["tenant_id", "current_question_id"],
    )
    op.create_index(
        "idx_zjw_source_questions_hashes",
        "zjw_source_questions",
        ["tenant_id", "dom_hash", "text_hash"],
    )

    op.create_table(
        "zjw_paper_renders",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("paper_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("file_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("render_version", sa.String(length=64), nullable=False),
        sa.Column("normalized_html_path", sa.String(length=1024), nullable=False),
        sa.Column("asset_dir", sa.String(length=1024), nullable=True),
        sa.Column(
            "asset_manifest_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("pdf_path", sa.String(length=1024), nullable=True),
        sa.Column("render_hash", sa.String(length=64), nullable=False),
        sa.Column("pdf_hash", sa.String(length=64), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column(
            "viewport_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=32), server_default="rendered", nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["file_id"], ["files.id"]),
        sa.ForeignKeyConstraint(["paper_id"], ["zjw_source_papers.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "paper_id", "render_hash", name="uq_zjw_renders_hash"),
    )
    op.create_index("idx_zjw_renders_paper_created", "zjw_paper_renders", ["paper_id", "created_at"])
    op.create_index(
        "idx_zjw_renders_status_updated",
        "zjw_paper_renders",
        ["tenant_id", "status", "updated_at"],
    )
    op.create_index("idx_zjw_renders_pdf_hash", "zjw_paper_renders", ["tenant_id", "pdf_hash"])
    op.create_index("idx_zjw_renders_file", "zjw_paper_renders", ["tenant_id", "file_id"])

    op.create_table(
        "zjw_split_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("paper_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("render_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("file_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("processing_task_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("document_type", sa.String(length=32), nullable=False),
        sa.Column("split_strategy", sa.String(length=32), nullable=False),
        sa.Column("rule_version", sa.String(length=64), nullable=False),
        sa.Column("mineru_markdown_hash", sa.String(length=64), nullable=True),
        sa.Column("question_count_expected", sa.Integer(), nullable=False),
        sa.Column("question_count_matched", sa.Integer(), nullable=False),
        sa.Column("low_confidence_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "split_report_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=32), server_default="running", nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["file_id"], ["files.id"]),
        sa.ForeignKeyConstraint(["paper_id"], ["zjw_source_papers.id"]),
        sa.ForeignKeyConstraint(["processing_task_id"], ["processing_tasks.id"]),
        sa.ForeignKeyConstraint(["render_id"], ["zjw_paper_renders.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_zjw_split_runs_paper_created",
        "zjw_split_runs",
        ["tenant_id", "paper_id", "created_at"],
    )
    op.create_index("idx_zjw_split_runs_file", "zjw_split_runs", ["tenant_id", "file_id"])
    op.create_index(
        "idx_zjw_split_runs_task",
        "zjw_split_runs",
        ["tenant_id", "processing_task_id"],
    )
    op.create_index(
        "idx_zjw_split_runs_status_updated",
        "zjw_split_runs",
        ["tenant_id", "status", "updated_at"],
    )
    op.create_index(
        "idx_zjw_split_runs_doc_strategy",
        "zjw_split_runs",
        ["tenant_id", "document_type", "split_strategy"],
    )
    op.create_foreign_key(
        "fk_zjw_source_questions_current_split_run_id",
        "zjw_source_questions",
        "zjw_split_runs",
        ["current_split_run_id"],
        ["id"],
    )

    op.create_table(
        "zjw_question_draft_links",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_question_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("split_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("file_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("processing_task_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("draft_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("question_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("markdown_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "markdown_span_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "page_range_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "block_ids_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "split_evidence_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("split_confidence", sa.Numeric(5, 4), nullable=True),
        sa.Column(
            "metadata_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=32), server_default="active", nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["draft_id"], ["question_drafts.id"]),
        sa.ForeignKeyConstraint(["file_id"], ["files.id"]),
        sa.ForeignKeyConstraint(["processing_task_id"], ["processing_tasks.id"]),
        sa.ForeignKeyConstraint(["question_id"], ["questions.id"]),
        sa.ForeignKeyConstraint(["source_question_id"], ["zjw_source_questions.id"]),
        sa.ForeignKeyConstraint(["split_run_id"], ["zjw_split_runs.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_zjw_links_active_source",
        "zjw_question_draft_links",
        ["tenant_id", "source_question_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "uq_zjw_links_draft",
        "zjw_question_draft_links",
        ["tenant_id", "draft_id"],
        unique=True,
        postgresql_where=sa.text("draft_id IS NOT NULL"),
    )
    op.create_index(
        "uq_zjw_links_question",
        "zjw_question_draft_links",
        ["tenant_id", "question_id"],
        unique=True,
        postgresql_where=sa.text("question_id IS NOT NULL"),
    )
    op.create_index("idx_zjw_links_file", "zjw_question_draft_links", ["tenant_id", "file_id"])
    op.create_index(
        "idx_zjw_links_task",
        "zjw_question_draft_links",
        ["tenant_id", "processing_task_id"],
    )
    op.create_index(
        "idx_zjw_links_split_run",
        "zjw_question_draft_links",
        ["tenant_id", "split_run_id"],
    )
    op.create_index(
        "idx_zjw_links_status_updated",
        "zjw_question_draft_links",
        ["tenant_id", "status", "updated_at"],
    )
    op.create_index(
        "idx_zjw_links_markdown_hash",
        "zjw_question_draft_links",
        ["tenant_id", "markdown_hash"],
    )


def downgrade() -> None:
    """逆序删除上述 zjw 表、索引与外键，并移除 import_batches 新增列。"""
    op.drop_table("zjw_question_draft_links")
    op.drop_constraint(
        "fk_zjw_source_questions_current_split_run_id",
        "zjw_source_questions",
        type_="foreignkey",
    )
    op.drop_table("zjw_split_runs")
    op.drop_table("zjw_paper_renders")
    op.execute("DROP INDEX IF EXISTS uq_zjw_source_questions_no_dom")
    op.drop_table("zjw_source_questions")
    op.drop_constraint(
        "fk_zjw_url_inputs_source_paper_id",
        "zjw_import_url_inputs",
        type_="foreignkey",
    )
    op.drop_table("zjw_source_papers")
    op.drop_table("zjw_import_url_inputs")
    op.drop_column("import_batches", "source_type")
