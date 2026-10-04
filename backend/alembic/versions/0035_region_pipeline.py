"""Add the crop-first import stages.

Revision ID: 0035_region_pipeline
Revises: 0034_model_metrics_indexes
"""

from alembic import op
import sqlalchemy as sa

revision = "0035_region_pipeline"
down_revision = "0034_model_metrics_indexes"
branch_labels = None
depends_on = None

_STAGE_VALUES = (
    "locating_questions",
    "cropping_questions",
    "awaiting_region_review",
    "extracting_questions",
)


def upgrade() -> None:
    """给 import_job_status_enum 增加 awaiting_region_review、给 import_job_stage_enum 增加裁剪流水线四个阶段取值，并把 import_jobs 运行中唯一索引扩展到该状态。"""
    with op.get_context().autocommit_block():
        op.execute(
            "ALTER TYPE import_job_status_enum "
            "ADD VALUE IF NOT EXISTS 'awaiting_region_review'"
        )
        for value in _STAGE_VALUES:
            op.execute(
                "ALTER TYPE import_job_stage_enum "
                f"ADD VALUE IF NOT EXISTS '{value}'"
            )
    op.drop_index(
        "uq_import_jobs_one_running_per_paper",
        table_name="import_jobs",
    )
    op.create_index(
        "uq_import_jobs_one_running_per_paper",
        "import_jobs",
        ["paper_id"],
        unique=True,
        postgresql_where=sa.text(
            "status IN ('queued', 'running', 'awaiting_region_review')"
        ),
    )


def downgrade() -> None:
    """恢复 import_jobs 运行中唯一索引只覆盖 queued/running。"""
    op.drop_index(
        "uq_import_jobs_one_running_per_paper",
        table_name="import_jobs",
    )
    op.create_index(
        "uq_import_jobs_one_running_per_paper",
        "import_jobs",
        ["paper_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
