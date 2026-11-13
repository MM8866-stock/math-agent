"""Private development references and human review receipts; no source backfill."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "0050_difficulty_reference_sets"
down_revision = "0049_composed_papers"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "difficulty_reference_requests",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("request_key", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("seed", sa.String(64), nullable=False),
        sa.Column("result_status", sa.String(16), nullable=False),
        sa.Column("set_id", pg.UUID(as_uuid=True)),
        sa.Column("result_json", pg.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("owner_id", "request_key", name="uq_difficulty_reference_requests_owner_key"),
        sa.CheckConstraint("input_hash ~ '^[0-9a-f]{64}$'", name="ck_difficulty_reference_requests_input_hash"),
        sa.CheckConstraint("seed ~ '^[0-9a-f]{64}$'", name="ck_difficulty_reference_requests_seed"),
        sa.CheckConstraint("result_status IN ('complete', 'partial', 'empty')", name="ck_difficulty_reference_requests_status"),
        sa.CheckConstraint(
            "(result_status = 'empty' AND set_id IS NULL) OR "
            "(result_status IN ('complete', 'partial') AND set_id IS NOT NULL)",
            name="ck_difficulty_reference_requests_result",
        ),
        sa.CheckConstraint("jsonb_typeof(result_json) = 'object'", name="ck_difficulty_reference_requests_result_json"),
    )
    op.create_index("idx_difficulty_reference_requests_set", "difficulty_reference_requests", ["set_id"])

    op.create_table(
        "difficulty_reference_sets",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("course_scope", sa.String(32), nullable=False),
        sa.Column("purpose", sa.String(16), nullable=False),
        sa.Column("sampling_version", sa.String(32), nullable=False),
        sa.Column("seed", sa.String(64), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("requested_count", sa.Integer(), nullable=False),
        sa.Column("available_count", sa.Integer(), nullable=False),
        sa.Column("actual_count", sa.Integer(), nullable=False),
        sa.Column("shortfall_count", sa.Integer(), nullable=False),
        sa.Column("private_coverage", pg.JSONB(), nullable=False),
        sa.Column("public_coverage", pg.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("course_scope IN ('hs_required', 'hs_required_plus_selective')", name="ck_difficulty_reference_sets_course"),
        sa.CheckConstraint("purpose = 'development'", name="ck_difficulty_reference_sets_purpose"),
        sa.CheckConstraint("sampling_version = 'reference-v1'", name="ck_difficulty_reference_sets_sampling_version"),
        sa.CheckConstraint("seed ~ '^[0-9a-f]{64}$'", name="ck_difficulty_reference_sets_seed"),
        sa.CheckConstraint("content_hash ~ '^[0-9a-f]{64}$'", name="ck_difficulty_reference_sets_content_hash"),
        sa.CheckConstraint("requested_count = 20", name="ck_difficulty_reference_sets_requested_count"),
        sa.CheckConstraint("actual_count BETWEEN 1 AND 20", name="ck_difficulty_reference_sets_actual_count"),
        sa.CheckConstraint("available_count >= actual_count", name="ck_difficulty_reference_sets_available_count"),
        sa.CheckConstraint("shortfall_count = 20 - actual_count", name="ck_difficulty_reference_sets_shortfall_count"),
        sa.CheckConstraint("jsonb_typeof(private_coverage) = 'object'", name="ck_difficulty_reference_sets_private_coverage"),
        sa.CheckConstraint("jsonb_typeof(public_coverage) = 'array'", name="ck_difficulty_reference_sets_public_coverage"),
    )
    op.create_index(
        "idx_difficulty_reference_sets_owner_created", "difficulty_reference_sets",
        ["owner_id", "created_at", "id"],
    )

    op.create_table(
        "difficulty_reference_entries",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("set_id", pg.UUID(as_uuid=True), sa.ForeignKey("difficulty_reference_sets.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("snapshot_id", pg.UUID(as_uuid=True), sa.ForeignKey("composer_snapshots.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("source_question_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("content_fingerprint", sa.Text()),
        sa.Column("label_version", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.UniqueConstraint("set_id", "position", name="uq_difficulty_reference_entries_position"),
        sa.UniqueConstraint("set_id", "source_question_id", name="uq_difficulty_reference_entries_source"),
        sa.UniqueConstraint("set_id", "id", name="uq_difficulty_reference_entries_set_id"),
        sa.CheckConstraint("position >= 1", name="ck_difficulty_reference_entries_position"),
        sa.CheckConstraint("label_version >= 0", name="ck_difficulty_reference_entries_label_version"),
        sa.CheckConstraint("content_fingerprint IS NULL OR length(content_fingerprint) > 0", name="ck_difficulty_reference_entries_fingerprint"),
    )
    op.create_index(
        "uq_difficulty_reference_entries_fingerprint", "difficulty_reference_entries",
        ["set_id", "content_fingerprint"], unique=True,
        postgresql_where=sa.text("content_fingerprint IS NOT NULL"),
    )
    op.create_index("idx_difficulty_reference_entries_snapshot", "difficulty_reference_entries", ["snapshot_id"])

    op.create_table(
        "difficulty_reference_labels",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("set_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("request_key", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("entry_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("phase", sa.String(16), nullable=False),
        sa.Column("grade", sa.String(16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("contaminated", sa.Boolean(), nullable=False),
        sa.Column("content_error", sa.Boolean(), nullable=False),
        sa.Column("solution_conflict", sa.Boolean(), nullable=False),
        sa.Column("exclusion_reasons", pg.JSONB(), nullable=False),
        sa.Column("disposition", sa.String(32), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("result_json", pg.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["set_id", "entry_id"],
            ["difficulty_reference_entries.set_id", "difficulty_reference_entries.id"],
            name="fk_difficulty_reference_labels_set_entry", ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("entry_id", "version", name="uq_difficulty_reference_labels_version"),
        sa.UniqueConstraint("set_id", "request_key", name="uq_difficulty_reference_labels_set_key"),
        sa.CheckConstraint("version >= 1", name="ck_difficulty_reference_labels_version"),
        sa.CheckConstraint("phase = 'blind'", name="ck_difficulty_reference_labels_phase"),
        sa.CheckConstraint("grade IN ('easy', 'medium', 'hard', 'uncertain')", name="ck_difficulty_reference_labels_grade"),
        sa.CheckConstraint("length(reason) <= 600", name="ck_difficulty_reference_labels_reason"),
        sa.CheckConstraint("jsonb_typeof(exclusion_reasons) = 'array'", name="ck_difficulty_reference_labels_exclusion_reasons"),
        sa.CheckConstraint("disposition IN ('usable_development', 'review_required')", name="ck_difficulty_reference_labels_disposition"),
        sa.CheckConstraint("input_hash ~ '^[0-9a-f]{64}$'", name="ck_difficulty_reference_labels_input_hash"),
        sa.CheckConstraint("jsonb_typeof(result_json) = 'object'", name="ck_difficulty_reference_labels_result_json"),
    )


def downgrade():
    op.drop_table("difficulty_reference_labels")
    op.drop_table("difficulty_reference_entries")
    op.drop_table("difficulty_reference_sets")
    op.drop_table("difficulty_reference_requests")
