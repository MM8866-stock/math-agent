"""Version immutable embedding provider runtime credentials.

Revision ID: 0019_provider_revisions
Revises: 0018_shared_bank_foundation
"""

from __future__ import annotations

import re
import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0019_provider_revisions"
down_revision = "0018_shared_bank_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """新建 model_provider_revisions 表，并把现有 provider 运行时凭据固化为不可变版本记录。"""
    _require_pgvector_0_8(op.get_bind())
    op.create_table(
        "model_provider_revisions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "provider_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("model_providers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider_version", sa.Integer(), nullable=False),
        sa.Column("provider_type", sa.String(64), nullable=False),
        sa.Column("api_base_url", sa.String(2048), nullable=False),
        sa.Column("api_key_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("api_key_mask", sa.String(32), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("provider_id", "provider_version", name="uq_provider_revision_version"),
    )
    connection = op.get_bind()
    providers = connection.execute(
        sa.text(
            "SELECT id, version, provider_type, api_base_url, api_key_ciphertext, "
            "api_key_mask, updated_by FROM model_providers"
        )
    ).mappings()
    revision_table = sa.table(
        "model_provider_revisions",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("provider_id", postgresql.UUID(as_uuid=True)),
        sa.column("provider_version", sa.Integer()),
        sa.column("provider_type", sa.String()),
        sa.column("api_base_url", sa.String()),
        sa.column("api_key_ciphertext", sa.LargeBinary()),
        sa.column("api_key_mask", sa.String()),
        sa.column("created_by", postgresql.UUID(as_uuid=True)),
    )
    for provider in providers:
        connection.execute(
            sa.insert(revision_table).values(
                id=uuid.uuid4(),
                provider_id=provider["id"],
                provider_version=provider["version"],
                provider_type=provider["provider_type"],
                api_base_url=provider["api_base_url"],
                api_key_ciphertext=provider["api_key_ciphertext"],
                api_key_mask=provider["api_key_mask"],
                created_by=provider["updated_by"],
            )
        )


def _require_pgvector_0_8(connection) -> None:
    version = connection.execute(
        sa.text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
    ).scalar_one_or_none()
    matched = re.fullmatch(r"(\d+)\.(\d+)(?:\.\d+)?", version or "")
    if matched is None or tuple(map(int, matched.groups())) < (0, 8):
        raise RuntimeError(
            "pgvector 0.8 or later is required; upgrade pgvector before applying "
            "the provider revisions migration"
        )


def downgrade() -> None:
    """若 import_jobs 快照仍引用 provider_revision_id 则报错拒绝，否则删除 model_provider_revisions 表。"""
    connection = op.get_bind()
    has_snapshot_reference = connection.execute(
        sa.text(
            """
            SELECT EXISTS (
                SELECT 1
                FROM import_jobs
                WHERE stage_inputs ? 'embedding_binding_snapshot'
                  AND stage_inputs->'embedding_binding_snapshot' ? 'provider_revision_id'
            )
            """
        )
    ).scalar()
    if has_snapshot_reference:
        raise RuntimeError(
            "Cannot downgrade provider revisions while import job snapshots reference them"
        )
    op.drop_table("model_provider_revisions")
