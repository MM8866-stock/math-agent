"""正式题初加工与独立派生检索空间；不回填、不调用模型。"""

import json
import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from pgvector.sqlalchemy import Vector

revision = "0047_question_processing"
down_revision = "0046_trace_context"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("question_processing_runs",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("question_id", pg.UUID(as_uuid=True), sa.ForeignKey("questions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("idempotency_key", sa.String(128), unique=True, nullable=False),
        sa.Column("trace_id", sa.String(32), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("input_snapshot", pg.JSONB(), nullable=False),
        sa.Column("config_snapshot", pg.JSONB(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(64)),
        sa.Column("error_message", sa.Text()),
        sa.Column("result", pg.JSONB()),
        sa.Column("requested_by", pg.UUID(as_uuid=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.create_index("ix_processing_dispatch", "question_processing_runs", ["status", "lease_expires_at"])
    op.create_index("ix_processing_question_created", "question_processing_runs", ["question_id", "created_at"])
    op.create_index("uq_processing_active", "question_processing_runs", ["question_id"], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'running')"))
    op.create_table("question_processing_idempotency_keys",
        sa.Column("idempotency_key", sa.String(128), primary_key=True),
        sa.Column("run_id", pg.UUID(as_uuid=True), sa.ForeignKey("question_processing_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.create_index("ix_question_processing_idempotency_keys_run_id", "question_processing_idempotency_keys", ["run_id"])
    op.create_table("question_processing_results",
        sa.Column("question_id", pg.UUID(as_uuid=True), sa.ForeignKey("questions.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("run_id", pg.UUID(as_uuid=True), sa.ForeignKey("question_processing_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("valid", sa.Boolean(), nullable=False),
        sa.Column("search_text", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("embedding_space", sa.String(256)),
        sa.Column("embedding", Vector(1024)),
        sa.Column("index_error", sa.Text()))
    op.create_index("ix_question_processing_results_embedding_space", "question_processing_results", ["embedding_space"])
    op.execute("CREATE INDEX ix_processing_search_trgm ON question_processing_results USING gin (search_text gin_trgm_ops) WHERE valid")
    # 新用途自己的策略，不读写任何旧用途或模型选择；无自动补跑。
    parameters = {"temperature": 0.0, "top_p": 1.0, "max_input_chars": 200000,
                  "timeout_seconds": 600, "max_attempts": 1,
                  "response_format": "json_object", "prompt_version": "question-enrichment-v1"}
    statement = sa.text("INSERT INTO process_policies (id,purpose,version,parameters,is_current,initialization_source) "
                        "VALUES (:id,'question_enrichment',1,CAST(:parameters AS jsonb),true,'new-purpose-default-v1')")
    op.get_bind().execute(statement, {"id": uuid.uuid4(), "parameters": json.dumps(parameters)})


def downgrade():
    op.execute("DELETE FROM process_policies WHERE purpose='question_enrichment'")
    op.drop_table("question_processing_results")
    op.drop_table("question_processing_idempotency_keys")
    op.drop_table("question_processing_runs")
