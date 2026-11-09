"""Private composed papers and permanent generation receipts; no source backfill."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "0049_composed_papers"
down_revision = "0048_paper_composer"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "composer_generation_requests",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("request_key", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("result_status", sa.String(16), nullable=False),
        sa.Column("counts", pg.JSONB(), nullable=False),
        sa.Column("paper_id", pg.UUID(as_uuid=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("owner_id", "request_key", name="uq_composer_generation_requests_owner_key"),
        sa.CheckConstraint("result_status IN ('complete', 'partial', 'empty')", name="ck_composer_generation_requests_status"),
        sa.CheckConstraint("payload_hash ~ '^[0-9a-f]{64}$'", name="ck_composer_generation_requests_hash"),
        sa.CheckConstraint(
            "(result_status = 'empty' AND paper_id IS NULL AND expires_at IS NULL) OR "
            "(result_status IN ('complete', 'partial') AND paper_id IS NOT NULL AND expires_at IS NOT NULL)",
            name="ck_composer_generation_requests_result",
        ),
    )
    op.create_index("idx_composer_generation_requests_paper", "composer_generation_requests", ["paper_id"])
    op.create_table(
        "composed_papers",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("result_status", sa.String(16), nullable=False),
        sa.Column("conditions", pg.JSONB(), nullable=False),
        sa.Column("expanded_scope", pg.JSONB(), nullable=False),
        sa.Column("seed", sa.String(128), nullable=False),
        sa.Column("algorithm_version", sa.String(32), nullable=False),
        sa.Column("counts", pg.JSONB(), nullable=False),
        sa.Column("preview_hash", sa.String(64), nullable=False),
        sa.Column("title", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("saved_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("state IN ('preview', 'saved')", name="ck_composed_papers_state"),
        sa.CheckConstraint("result_status IN ('complete', 'partial')", name="ck_composed_papers_result_status"),
        sa.CheckConstraint("preview_hash ~ '^[0-9a-f]{64}$'", name="ck_composed_papers_hash"),
        sa.CheckConstraint(
            "(state = 'preview' AND title IS NULL AND saved_at IS NULL AND expires_at IS NOT NULL) OR "
            "(state = 'saved' AND title IS NOT NULL AND title = btrim(title) "
            "AND length(title) BETWEEN 1 AND 120 AND saved_at IS NOT NULL)",
            name="ck_composed_papers_save_state",
        ),
    )
    op.create_index("idx_composed_papers_owner_saved", "composed_papers", ["owner_id", "saved_at", "id"])
    op.create_index("idx_composed_papers_expiry", "composed_papers", ["state", "expires_at"])
    op.create_table(
        "composed_paper_items",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("paper_id", pg.UUID(as_uuid=True), sa.ForeignKey("composed_papers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("snapshot_id", pg.UUID(as_uuid=True), sa.ForeignKey("composer_snapshots.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("source_question_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("content_fingerprint", sa.Text()),
        sa.UniqueConstraint("paper_id", "position", name="uq_composed_paper_items_position"),
        sa.UniqueConstraint("paper_id", "source_question_id", name="uq_composed_paper_items_source"),
        sa.CheckConstraint("position >= 1", name="ck_composed_paper_items_position"),
        sa.CheckConstraint("content_fingerprint IS NULL OR length(content_fingerprint) > 0", name="ck_composed_paper_items_fingerprint"),
    )
    op.create_index(
        "uq_composed_paper_items_fingerprint", "composed_paper_items", ["paper_id", "content_fingerprint"],
        unique=True, postgresql_where=sa.text("content_fingerprint IS NOT NULL"),
    )
    op.create_index("idx_composed_paper_items_snapshot", "composed_paper_items", ["snapshot_id"])


def downgrade():
    op.drop_table("composed_paper_items")
    op.drop_table("composed_papers")
    op.drop_table("composer_generation_requests")
