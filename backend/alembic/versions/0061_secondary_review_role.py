"""Seed the optional secondary review policy without changing bindings."""

import sqlalchemy as sa
from alembic import op

revision = "0061_secondary_review_role"
down_revision = "0060_default_api_prices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text("""
        INSERT INTO process_policies (id, purpose, version, parameters, initialization_source)
        VALUES ('9728fc1e-396a-46a2-a571-b6daa9188406', 'question_secondary_review', 1,
                '{"thinking_level":"inherit"}', 'purpose-default:0061_secondary_review_role')
        ON CONFLICT (purpose) DO NOTHING
    """))


def downgrade() -> None:
    op.execute(sa.text("""
        DELETE FROM process_policies
        WHERE purpose = 'question_secondary_review'
          AND id = '9728fc1e-396a-46a2-a571-b6daa9188406'
    """))
