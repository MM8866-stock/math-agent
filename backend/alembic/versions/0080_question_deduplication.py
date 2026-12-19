"""Create automated question deduplication config, run ledger, verdict cache and review cases."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0080_question_deduplication"
down_revision = "0079_grading_receipts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "question_dedup_config",
        sa.Column("id", sa.SmallInteger(), nullable=False, server_default=sa.text("1")),
        sa.Column("patrol_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("llm_adjudication_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("allow_incomplete_answer_merge", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("auto_backfill_assessments", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("model_binding_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("daily_llm_limit", sa.Integer(), nullable=False, server_default=sa.text("200")),
        sa.Column("batch_group_limit", sa.Integer(), nullable=False, server_default=sa.text("500")),
        sa.Column("last_patrol_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["model_binding_id"], ["model_bindings.id"], ondelete="SET NULL"),
        sa.CheckConstraint("id = 1", name="ck_question_dedup_config_singleton"),
        sa.CheckConstraint(
            "daily_llm_limit >= 1 AND daily_llm_limit <= 5000",
            name="ck_question_dedup_config_daily_llm_limit",
        ),
        sa.CheckConstraint(
            "batch_group_limit >= 10 AND batch_group_limit <= 5000",
            name="ck_question_dedup_config_batch_group_limit",
        ),
    )

    op.create_table(
        "question_dedup_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'running'")),
        sa.Column("triggered_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("scanned_questions", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("candidate_groups", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("deterministic_merged_groups", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("llm_adjudicated_groups", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("llm_merged_groups", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("archived_questions", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("routed_to_review_groups", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("marked_distinct_groups", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("skipped_busy_groups", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("summary_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("mode IN ('preview', 'apply', 'patrol')", name="ck_question_dedup_runs_mode"),
        sa.CheckConstraint("status IN ('running', 'succeeded', 'failed')", name="ck_question_dedup_runs_status"),
    )
    op.create_index(
        "uq_question_dedup_runs_active",
        "question_dedup_runs",
        [sa.text("(1)")],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_index("idx_question_dedup_runs_started_at", "question_dedup_runs", [sa.text("started_at DESC")])

    op.create_table(
        "question_dedup_verdicts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("group_input_hash", sa.String(length=64), nullable=False),
        sa.Column("cluster_key", sa.String(length=64), nullable=False),
        sa.Column("member_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("stem_relation", sa.String(length=24), nullable=False),
        sa.Column("formula_status", sa.String(length=32), nullable=False),
        sa.Column("answer_relation", sa.String(length=32), nullable=False),
        sa.Column("final_decision", sa.String(length=24), nullable=False),
        sa.Column("preferred_question_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("model_name", sa.String(length=256), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("source IN ('llm', 'human')", name="ck_question_dedup_verdicts_source"),
        sa.CheckConstraint("stem_relation IN ('identical', 'variant', 'uncertain')", name="ck_question_dedup_verdicts_stem_relation"),
        sa.CheckConstraint(
            "formula_status IN ('compatible', 'extra_condition_or_conflict', 'uncertain')",
            name="ck_question_dedup_verdicts_formula_status",
        ),
        sa.CheckConstraint(
            "answer_relation IN ('equivalent', 'compatible_omission', 'conflict_or_error', 'no_dual_answers', 'uncertain')",
            name="ck_question_dedup_verdicts_answer_relation",
        ),
        sa.CheckConstraint(
            "final_decision IN ('auto_merge', 'distinct_variant', 'needs_human_review')",
            name="ck_question_dedup_verdicts_final_decision",
        ),
    )
    op.create_index("uq_question_dedup_verdict_hash", "question_dedup_verdicts", ["group_input_hash"], unique=True)
    op.create_index("idx_question_dedup_verdict_cluster", "question_dedup_verdicts", ["cluster_key"])
    op.create_index("idx_question_dedup_verdict_source_created", "question_dedup_verdicts", ["source", "created_at"])

    op.create_table(
        "question_dedup_cases",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("cluster_key", sa.String(length=64), nullable=False),
        sa.Column("group_input_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default=sa.text("'awaiting_review'")),
        sa.Column("conflict_type", sa.String(length=32), nullable=False),
        sa.Column("member_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("question_numbers", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("suggested_winner_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("ai_summary", sa.Text(), nullable=True),
        sa.Column("evidence_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("resolved_winner_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("resolved_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('awaiting_review', 'resolved_merged', 'resolved_distinct', 'stale')",
            name="ck_question_dedup_cases_status",
        ),
        sa.CheckConstraint(
            "conflict_type IN ('answer_conflict', 'formula_conflict', 'stem_ambiguous', 'multi_human_conflict')",
            name="ck_question_dedup_cases_conflict_type",
        ),
    )
    op.create_index("uq_question_dedup_case_input_hash", "question_dedup_cases", ["group_input_hash"], unique=True)
    op.create_index("idx_question_dedup_cases_status_created", "question_dedup_cases", ["status", sa.text("created_at DESC")])
    op.create_index("idx_question_dedup_cases_cluster", "question_dedup_cases", ["cluster_key"])

    op.execute("INSERT INTO question_dedup_config (id) VALUES (1) ON CONFLICT (id) DO NOTHING")


def downgrade() -> None:
    op.drop_table("question_dedup_cases")
    op.drop_table("question_dedup_verdicts")
    op.drop_table("question_dedup_runs")
    op.drop_table("question_dedup_config")
