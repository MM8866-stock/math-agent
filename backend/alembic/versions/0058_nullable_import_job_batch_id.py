"""将 import_jobs.batch_id 改为可空且 ON DELETE SET NULL，解耦采集批次与导入任务。"""

from alembic import op
import sqlalchemy as sa

revision = "0058_nullable_job_batch_id"
down_revision = "0057_restore_model_calls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for fk in inspector.get_foreign_keys("import_jobs"):
        if fk.get("constrained_columns") == ["batch_id"] and fk.get("name"):
            op.drop_constraint(fk["name"], "import_jobs", type_="foreignkey")
    op.alter_column("import_jobs", "batch_id", nullable=True)
    op.create_foreign_key(
        "import_jobs_batch_id_fkey",
        "import_jobs",
        "import_batches",
        ["batch_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for fk in inspector.get_foreign_keys("import_jobs"):
        if fk.get("constrained_columns") == ["batch_id"] and fk.get("name"):
            op.drop_constraint(fk["name"], "import_jobs", type_="foreignkey")
    op.create_foreign_key(
        "import_jobs_batch_id_fkey",
        "import_jobs",
        "import_batches",
        ["batch_id"],
        ["id"],
        ondelete="CASCADE",
    )
    # 已有 batch_id IS NULL 的历史解耦任务不强制回填 NOT NULL，仅在全非空时恢复约束。
    null_count = bind.execute(
        sa.text("SELECT COUNT(*) FROM import_jobs WHERE batch_id IS NULL")
    ).scalar()
    if not null_count:
        op.alter_column("import_jobs", "batch_id", nullable=False)
