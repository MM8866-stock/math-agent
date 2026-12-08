"""为逐题审核启用默认关闭思考的新策略版本，保留旧策略和任务快照。"""

import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0053_review_thinking_off"
down_revision = "0052_review_dup_toggle"
branch_labels = None
depends_on = None

_PURPOSE = "question_review"


def _active_review_model(connection):
    return connection.execute(
        sa.text("""
            SELECT b.model_name, r.api_style, m.thinking_levels
            FROM model_bindings b
            JOIN model_providers p ON p.id = b.provider_id
            LEFT JOIN model_provider_revisions r
              ON r.provider_id = p.id AND r.provider_version = p.version
            LEFT JOIN model_provider_models m
              ON m.provider_id = p.id AND m.model_id = b.model_name
            WHERE b.purpose = :purpose AND b.status = 'active'
        """),
        {"purpose": _PURPOSE},
    ).mappings().one_or_none()


def _forbids_off(binding) -> bool:
    levels = binding["thinking_levels"]
    model = binding["model_name"].strip().lower().rsplit("/", 1)[-1]
    return bool(levels and "off" not in levels) or (
        binding["api_style"] == "google_generative_ai"
        and model.startswith(("gemini-2.5-pro", "gemini-3-pro"))
    )


def upgrade() -> None:
    policies = sa.table(
        "process_policies",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("purpose", sa.String(64)),
        sa.column("version", sa.Integer()),
        sa.column("parameters", postgresql.JSONB()),
        sa.column("is_current", sa.Boolean()),
        sa.column("retired_at", sa.DateTime(timezone=True)),
        sa.column("initialization_source", sa.Text()),
    )
    connection = op.get_bind()
    # 与策略编辑使用同一把事务锁，序号沿用 0044。
    connection.execute(sa.select(sa.func.pg_advisory_xact_lock(6_210_040_009)))
    purpose_filter = policies.c.purpose == _PURPOSE
    current = connection.execute(
        sa.select(policies)
        .where(purpose_filter, policies.c.is_current.is_(True))
        .with_for_update()
    ).mappings().one_or_none()
    if current is None:
        return
    parameters = current["parameters"]
    previous_level = parameters.get("thinking_level")
    if previous_level not in (None, "low"):
        return

    binding = _active_review_model(connection)
    if previous_level == "low" and binding is not None and _forbids_off(binding):
        return
    # 已绑定的缺省策略原来继承提供方默认；新库的未绑定种子采用新默认。
    level = "inherit" if previous_level is None and binding is not None else "off"

    next_version = connection.execute(
        sa.select(sa.func.max(policies.c.version)).where(purpose_filter)
    ).scalar_one() + 1
    connection.execute(
        policies.update()
        .where(policies.c.id == current["id"])
        .values(is_current=False, retired_at=sa.func.now())
    )
    connection.execute(
        policies.insert().values(
            id=uuid.uuid4(),
            purpose=_PURPOSE,
            version=next_version,
            parameters={**parameters, "thinking_level": level},
            is_current=True,
            initialization_source=f"ai-review-thinking-2026-12-07:{level}",
        )
    )


def downgrade() -> None:
    # 后续编辑可能从新版本派生，保留已生效的配置历史。
    raise NotImplementedError("Question-review thinking policy version creation is irreversible")
