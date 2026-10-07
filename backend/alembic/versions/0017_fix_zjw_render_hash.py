"""fix zjw render hash uniqueness scope

Revision ID: 0017_fix_zjw_render_hash
Revises: 0016_zjw_relax_uniqueness
Create Date: 2026-07-06
"""

from alembic import op


revision = "0017_fix_zjw_render_hash"
down_revision = "0016_zjw_relax_uniqueness"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """把 zjw_paper_renders 的渲染哈希唯一约束由 (tenant, paper, hash) 改为含 source_version 的 uq_zjw_renders_version_hash。"""
    op.execute("ALTER TABLE zjw_paper_renders DROP CONSTRAINT IF EXISTS uq_zjw_renders_hash")
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = 'uq_zjw_renders_version_hash'
                  AND conrelid = 'zjw_paper_renders'::regclass
            ) THEN
                ALTER TABLE zjw_paper_renders
                ADD CONSTRAINT uq_zjw_renders_version_hash
                UNIQUE (tenant_id, paper_id, source_version, render_hash);
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    """恢复原 (tenant_id, paper_id, render_hash) 唯一约束。"""
    op.execute(
        "ALTER TABLE zjw_paper_renders DROP CONSTRAINT IF EXISTS uq_zjw_renders_version_hash"
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = 'uq_zjw_renders_hash'
                  AND conrelid = 'zjw_paper_renders'::regclass
            ) THEN
                ALTER TABLE zjw_paper_renders
                ADD CONSTRAINT uq_zjw_renders_hash
                UNIQUE (tenant_id, paper_id, render_hash);
            END IF;
        END $$;
        """
    )
