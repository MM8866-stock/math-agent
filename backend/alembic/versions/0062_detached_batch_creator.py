"""解绑时保留原采集批次创建者，不推断历史孤立任务归属。"""

from alembic import op
import sqlalchemy as sa

revision = "0062_detached_batch_creator"
down_revision = "0061_secondary_review_role"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 与 import_batches.created_by 一致，身份也可能来自独立于本机 users 的 JWT。
    op.add_column("import_jobs", sa.Column("detached_batch_creator_id", sa.Uuid(), nullable=True))
    op.create_check_constraint(
        "ck_import_jobs_detached_creator", "import_jobs",
        "detached_batch_creator_id IS NULL OR (batch_id IS NULL AND job_type = 'initial_import')",
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT 1 FROM import_jobs WHERE detached_batch_creator_id IS NOT NULL)"
    )):
        raise RuntimeError("Cannot drop recorded ownership of detached import jobs")
    op.drop_constraint("ck_import_jobs_detached_creator", "import_jobs", type_="check")
    op.drop_column("import_jobs", "detached_batch_creator_id")
