"""保存任务与向量工作的 trace 上下文；不回填历史数据。"""

from alembic import op
import sqlalchemy as sa

revision = "0046_trace_context"
down_revision = "0045_question_notes"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("import_batches", sa.Column("trace_id", sa.String(32), nullable=True))
    op.add_column("import_jobs", sa.Column("trace_id", sa.String(32), nullable=True))
    op.add_column("question_metadata_runs", sa.Column("trace_id", sa.String(32), nullable=True))
    op.add_column("embedding_rebuild_jobs", sa.Column("trace_id", sa.String(32), nullable=True))
    op.add_column("model_call_attempts", sa.Column("trace_id", sa.String(32), nullable=True))
    op.add_column("questions", sa.Column("embedding_trace_id", sa.String(32), nullable=True))
    op.add_column("question_candidates", sa.Column("embedding_trace_id", sa.String(32), nullable=True))


def downgrade():
    op.drop_column("question_candidates", "embedding_trace_id")
    op.drop_column("questions", "embedding_trace_id")
    op.drop_column("model_call_attempts", "trace_id")
    op.drop_column("embedding_rebuild_jobs", "trace_id")
    op.drop_column("question_metadata_runs", "trace_id")
    op.drop_column("import_jobs", "trace_id")
    op.drop_column("import_batches", "trace_id")
