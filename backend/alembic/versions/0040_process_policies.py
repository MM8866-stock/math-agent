"""独立用途流程策略；一次性保留旧实际值，定位使用已批准预算。

旧绑定、任务、预算均不改写。downgrade 仅删除新设置及其历史，不能恢复删除的设置。
"""

import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0040_process_policies"
down_revision = "0039_merge_batch_metadata"
branch_labels = None
depends_on = None

PURPOSES = (
    "question_split",
    "question_layout",
    "question_extract_vision",
    "question_extract_text",
    "question_recognize_independent",
    "question_recognition_compare",
    "question_recognition_recheck",
    "metadata_analyze",
    "metadata_review",
)
REVIEWS = PURPOSES[4:7]


def seed_values(purpose, bindings):
    """Migration-local historical semantics: do not import mutable runtime defaults."""
    metadata = purpose.startswith("metadata_")
    region = purpose not in ("question_split", "metadata_analyze", "metadata_review")
    values = dict(
        temperature=0.0,
        top_p=1.0,
        max_output_tokens=4096,
        timeout_seconds=120,
        max_attempts=1 if region else 2,
        max_input_chars=64000 if metadata else 24000,
        response_format="json_object",
        prompt_version="metadata-v1"
        if metadata
        else "pipeline-defined"
        if region
        else "split-v3",
    )
    if purpose == "question_layout":
        values.update(
            max_input_chars=200000, timeout_seconds=600, max_output_tokens=32768
        )
        return values, "approved-layout-2026-10-10:200000/600/32768"
    binding = bindings.get(purpose)
    # Review purposes inherit the effective vision purpose, which historically
    # skipped disabled vision bindings before falling back to split. An explicit
    # disabled review binding, however, blocked inheritance.
    if binding is None and purpose in REVIEWS:
        binding = bindings.get("question_extract_vision")
        if binding is not None and binding.get("is_enabled") is False:
            binding = None
    elif (
        region
        and purpose not in REVIEWS
        and binding is not None
        and binding.get("is_enabled") is False
    ):
        binding = None
    if binding is None and region:
        binding = bindings.get("question_split")
    if (
        binding is None
        or binding.get("is_enabled") is False
        or binding.get("available") is False
    ):
        return values, "purpose-default:no-effective-binding"
    old = binding["parameters"] or {}
    # Runtime loaders used these sparse defaults, not the UI's purpose defaults.
    values["max_input_chars"] = old.get("max_input_chars") or 24000
    values["max_output_tokens"] = old.get("max_output_tokens") or 4096
    values["timeout_seconds"] = old.get("timeout_seconds") or 120
    if not region:
        for key in ("temperature", "top_p", "max_attempts"):
            values[key] = old.get(key, values[key])
        if metadata and "max_attempts" not in old:
            values["max_attempts"] = 1
    reasoning = old.get("supports_reasoning") is True and not metadata
    if reasoning:
        values["max_output_tokens"] = 32768
    source = f"legacy-effective:binding:{binding['id']}:v{binding['config_version']}"
    if reasoning:
        source += ":reasoning-runtime-32768"
    return values, source


def seed(connection, table):
    rows = connection.execute(
        sa.text("""
        SELECT b.id,b.purpose,b.config_version,b.parameters,b.is_enabled,
               COALESCE((p.is_enabled AND r.revoked_at IS NULL AND r.api_key_ciphertext IS NOT NULL
                AND r.api_base_url IS NOT NULL), false) AS available
        FROM model_bindings b JOIN model_providers p ON p.id=b.provider_id
        LEFT JOIN model_provider_revisions r ON r.provider_id=p.id AND r.provider_version=p.version
        WHERE b.status='active'
    """)
    ).mappings()
    # Disabled/unavailable explicit bindings are not an invitation to invent fallback intent.
    bindings = {row["purpose"]: dict(row) for row in rows}
    for purpose in PURPOSES:
        parameters, source = seed_values(purpose, bindings)
        connection.execute(
            table.insert().values(
                id=uuid.uuid4(),
                purpose=purpose,
                version=1,
                parameters=parameters,
                initialization_source=source,
            )
        )


def upgrade():
    table = op.create_table(
        "process_policies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("purpose", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("parameters", postgresql.JSONB(), nullable=False),
        sa.Column(
            "is_current", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
        sa.Column("initialization_source", sa.Text(), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "purpose", "version", name="uq_process_policies_purpose_version"
        ),
        sa.CheckConstraint("version > 0", name="ck_process_policies_version"),
    )
    op.create_index(
        "uq_process_policies_current",
        "process_policies",
        ["purpose"],
        unique=True,
        postgresql_where=sa.text("is_current = true"),
    )
    seed(op.get_bind(), table)


def downgrade():
    op.drop_index("uq_process_policies_current", table_name="process_policies")
    op.drop_table("process_policies")
