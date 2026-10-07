"""add zjw version provenance fields

Revision ID: 0014_zjw_version_provenance
Revises: 0013_zjw_question_versions
Create Date: 2026-07-06
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0014_zjw_version_provenance"
down_revision = "0013_zjw_question_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """给 zjw_source_questions、zjw_paper_renders、zjw_split_runs 补回批次/来源输入列并回填、加外键与索引，同时把渲染哈希唯一约束改为含 source_version。"""
    _add_source_question_columns()
    _add_paper_render_columns()
    _add_split_run_columns()


def downgrade() -> None:
    """删除上述三表新增的批次/来源/版本列、外键与索引，并恢复原渲染哈希唯一约束。"""
    _drop_split_run_columns()
    _drop_paper_render_columns()
    _drop_source_question_columns()


def _add_source_question_columns() -> None:
    op.add_column(
        "zjw_source_questions",
        sa.Column("import_batch_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "zjw_source_questions",
        sa.Column("origin_input_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.execute(
        """
        UPDATE zjw_source_questions AS q
        SET
          import_batch_id = p.import_batch_id,
          origin_input_id = p.origin_input_id
        FROM zjw_source_papers AS p
        WHERE q.paper_id = p.id
        """
    )
    op.alter_column("zjw_source_questions", "import_batch_id", nullable=False)
    op.alter_column("zjw_source_questions", "origin_input_id", nullable=False)
    op.create_foreign_key(
        "fk_zjw_source_questions_import_batch_id",
        "zjw_source_questions",
        "import_batches",
        ["import_batch_id"],
        ["id"],
    )
    op.create_foreign_key(
        "fk_zjw_source_questions_origin_input_id",
        "zjw_source_questions",
        "zjw_import_url_inputs",
        ["origin_input_id"],
        ["id"],
    )
    op.create_index(
        "idx_zjw_source_questions_batch_version",
        "zjw_source_questions",
        ["tenant_id", "import_batch_id", "source_version"],
    )
    op.create_index(
        "idx_zjw_source_questions_origin_input",
        "zjw_source_questions",
        ["tenant_id", "origin_input_id"],
    )


def _add_paper_render_columns() -> None:
    op.add_column(
        "zjw_paper_renders",
        sa.Column("import_batch_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "zjw_paper_renders",
        sa.Column("origin_input_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "zjw_paper_renders",
        sa.Column("source_version", sa.Integer(), server_default="1", nullable=False),
    )
    op.execute(
        """
        UPDATE zjw_paper_renders AS r
        SET
          import_batch_id = p.import_batch_id,
          origin_input_id = p.origin_input_id
        FROM zjw_source_papers AS p
        WHERE r.paper_id = p.id
        """
    )
    op.alter_column("zjw_paper_renders", "import_batch_id", nullable=False)
    op.alter_column("zjw_paper_renders", "origin_input_id", nullable=False)
    op.drop_constraint("uq_zjw_renders_hash", "zjw_paper_renders", type_="unique")
    op.create_unique_constraint(
        "uq_zjw_renders_version_hash",
        "zjw_paper_renders",
        ["tenant_id", "paper_id", "source_version", "render_hash"],
    )
    op.create_foreign_key(
        "fk_zjw_renders_import_batch_id",
        "zjw_paper_renders",
        "import_batches",
        ["import_batch_id"],
        ["id"],
    )
    op.create_foreign_key(
        "fk_zjw_renders_origin_input_id",
        "zjw_paper_renders",
        "zjw_import_url_inputs",
        ["origin_input_id"],
        ["id"],
    )
    op.create_index(
        "idx_zjw_renders_paper_version",
        "zjw_paper_renders",
        ["tenant_id", "paper_id", "source_version"],
    )
    op.create_index(
        "idx_zjw_renders_hash_lookup",
        "zjw_paper_renders",
        ["tenant_id", "paper_id", "render_hash"],
    )
    op.create_index(
        "idx_zjw_renders_batch",
        "zjw_paper_renders",
        ["tenant_id", "import_batch_id"],
    )
    op.create_index(
        "idx_zjw_renders_origin_input",
        "zjw_paper_renders",
        ["tenant_id", "origin_input_id"],
    )


def _add_split_run_columns() -> None:
    op.add_column(
        "zjw_split_runs",
        sa.Column("import_batch_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "zjw_split_runs",
        sa.Column("origin_input_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "zjw_split_runs",
        sa.Column("source_version", sa.Integer(), server_default="1", nullable=False),
    )
    op.execute(
        """
        UPDATE zjw_split_runs AS s
        SET
          import_batch_id = p.import_batch_id,
          origin_input_id = p.origin_input_id
        FROM zjw_source_papers AS p
        WHERE s.paper_id = p.id
        """
    )
    op.alter_column("zjw_split_runs", "import_batch_id", nullable=False)
    op.alter_column("zjw_split_runs", "origin_input_id", nullable=False)
    op.create_foreign_key(
        "fk_zjw_split_runs_import_batch_id",
        "zjw_split_runs",
        "import_batches",
        ["import_batch_id"],
        ["id"],
    )
    op.create_foreign_key(
        "fk_zjw_split_runs_origin_input_id",
        "zjw_split_runs",
        "zjw_import_url_inputs",
        ["origin_input_id"],
        ["id"],
    )
    op.create_index(
        "idx_zjw_split_runs_paper_version",
        "zjw_split_runs",
        ["tenant_id", "paper_id", "source_version"],
    )
    op.create_index(
        "idx_zjw_split_runs_batch",
        "zjw_split_runs",
        ["tenant_id", "import_batch_id"],
    )
    op.create_index(
        "idx_zjw_split_runs_origin_input",
        "zjw_split_runs",
        ["tenant_id", "origin_input_id"],
    )


def _drop_source_question_columns() -> None:
    op.drop_index("idx_zjw_source_questions_origin_input", table_name="zjw_source_questions")
    op.drop_index("idx_zjw_source_questions_batch_version", table_name="zjw_source_questions")
    op.drop_constraint(
        "fk_zjw_source_questions_origin_input_id",
        "zjw_source_questions",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_zjw_source_questions_import_batch_id",
        "zjw_source_questions",
        type_="foreignkey",
    )
    op.drop_column("zjw_source_questions", "origin_input_id")
    op.drop_column("zjw_source_questions", "import_batch_id")


def _drop_paper_render_columns() -> None:
    op.drop_index("idx_zjw_renders_origin_input", table_name="zjw_paper_renders")
    op.drop_index("idx_zjw_renders_batch", table_name="zjw_paper_renders")
    op.drop_index("idx_zjw_renders_hash_lookup", table_name="zjw_paper_renders")
    op.drop_index("idx_zjw_renders_paper_version", table_name="zjw_paper_renders")
    op.drop_constraint("uq_zjw_renders_version_hash", "zjw_paper_renders", type_="unique")
    op.create_unique_constraint(
        "uq_zjw_renders_hash",
        "zjw_paper_renders",
        ["tenant_id", "paper_id", "render_hash"],
    )
    op.drop_constraint("fk_zjw_renders_origin_input_id", "zjw_paper_renders", type_="foreignkey")
    op.drop_constraint("fk_zjw_renders_import_batch_id", "zjw_paper_renders", type_="foreignkey")
    op.drop_column("zjw_paper_renders", "source_version")
    op.drop_column("zjw_paper_renders", "origin_input_id")
    op.drop_column("zjw_paper_renders", "import_batch_id")


def _drop_split_run_columns() -> None:
    op.drop_index("idx_zjw_split_runs_origin_input", table_name="zjw_split_runs")
    op.drop_index("idx_zjw_split_runs_batch", table_name="zjw_split_runs")
    op.drop_index("idx_zjw_split_runs_paper_version", table_name="zjw_split_runs")
    op.drop_constraint("fk_zjw_split_runs_origin_input_id", "zjw_split_runs", type_="foreignkey")
    op.drop_constraint("fk_zjw_split_runs_import_batch_id", "zjw_split_runs", type_="foreignkey")
    op.drop_column("zjw_split_runs", "source_version")
    op.drop_column("zjw_split_runs", "origin_input_id")
    op.drop_column("zjw_split_runs", "import_batch_id")
