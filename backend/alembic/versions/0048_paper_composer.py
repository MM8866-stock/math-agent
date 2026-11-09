"""Independent composer text and image snapshots; no backfill or model calls."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "0048_paper_composer"
down_revision = "0047_question_processing"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "composer_snapshots",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("source_question_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("source_version", sa.Integer(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("payload", pg.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("source_version > 0", name="ck_composer_snapshots_source_version"),
        sa.CheckConstraint("schema_version > 0", name="ck_composer_snapshots_schema_version"),
    )
    op.create_index("idx_composer_snapshots_source", "composer_snapshots", ["source_question_id"])
    op.create_table(
        "composer_resources",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("mime_type", sa.String(128), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("storage_key", name="uq_composer_resources_storage_key"),
        sa.CheckConstraint("size_bytes >= 0", name="ck_composer_resources_size_nonnegative"),
    )
    op.create_table(
        "composer_snapshot_figures",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("snapshot_id", pg.UUID(as_uuid=True), sa.ForeignKey("composer_snapshots.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("resource_id", pg.UUID(as_uuid=True), sa.ForeignKey("composer_resources.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("role", sa.Text()),
        sa.Column("option_label", sa.Text()),
        sa.UniqueConstraint("snapshot_id", "position", name="uq_composer_snapshot_figures_position"),
        sa.CheckConstraint("position >= 0", name="ck_composer_snapshot_figures_position_nonnegative"),
        sa.CheckConstraint("role IS NULL OR role IN ('stem', 'solution')", name="ck_composer_snapshot_figures_role"),
        sa.CheckConstraint("option_label IS NULL OR option_label IN ('A','B','C','D','E','F','G','H')", name="ck_composer_snapshot_figures_option_label"),
        sa.CheckConstraint("option_label IS NULL OR (role IS NOT NULL AND role = 'stem')", name="ck_composer_snapshot_figures_option_label_stem"),
    )
    op.create_index("idx_composer_snapshot_figures_resource", "composer_snapshot_figures", ["resource_id"])


def downgrade():
    op.drop_table("composer_snapshot_figures")
    op.drop_table("composer_resources")
    op.drop_table("composer_snapshots")
