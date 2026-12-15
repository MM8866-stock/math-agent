"""Seed the optional solution generation role process policy without mutating bindings."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0068_solution_generation_role"
down_revision = "0067_zjw_import_concurrency_cfg"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            INSERT INTO process_policies (id, purpose, version, parameters, initialization_source)
            VALUES (
                '4d8a19c2-7f31-4b5e-9a04-1c2e3f4a5b6c',
                'question_solution_generation',
                1,
                '{"thinking_level":"inherit"}',
                'purpose-default:0068_solution_generation_role'
            )
            ON CONFLICT (purpose) DO NOTHING
            """
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            """
            DELETE FROM process_policies
            WHERE purpose = 'question_solution_generation'
              AND id = '4d8a19c2-7f31-4b5e-9a04-1c2e3f4a5b6c'
            """
        )
    )
