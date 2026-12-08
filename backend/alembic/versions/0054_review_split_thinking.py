"""按导入来源版本化审核思考策略，保留历史参数及冻结任务。"""

import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0054_review_split_thinking"
down_revision = "0053_review_thinking_off"
branch_labels = None
depends_on = None

_PURPOSE = "question_review"
_OFF_DEFAULT_SOURCE = "ai-review-thinking-2026-12-07:"
_SOURCE_DEFAULTS = {"pdf_thinking_level": "minimal", "zjw_thinking_level": "off"}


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


def _safe_default(binding, preferred, previous):
    if binding is None:
        return preferred
    declared_levels = binding["thinking_levels"]
    if declared_levels is not None and not isinstance(declared_levels, list):
        return "inherit"
    model = binding["model_name"].strip().lower().rsplit("/", 1)[-1]
    forbids_off = (
        binding["api_style"] == "google_generative_ai"
        and model.startswith(("gemini-2.5-pro", "gemini-3-pro"))
    )
    for level in (preferred, "low", previous):
        if level is None or (level == "off" and forbids_off):
            continue
        if declared_levels is None or level in declared_levels:
            return level
    return "inherit"


def _is_0053_default(connection, policies, current):
    source = current["initialization_source"]
    if not source.startswith(_OFF_DEFAULT_SOURCE):
        return False
    if current["created_by"] is None:
        return True
    # PATCH 会沿用初始化来源。只改预算时仍保留默认语义，切换档位后手动改回 off 则保留用户选择。
    earlier_level = policies.c.parameters["thinking_level"].astext
    seeded, unchanged = connection.execute(
        sa.select(
            sa.func.bool_or(sa.and_(policies.c.created_by.is_(None), earlier_level == "off")),
            sa.func.bool_and(earlier_level.is_not_distinct_from("off")),
        ).where(
            policies.c.purpose == _PURPOSE,
            policies.c.version < current["version"],
            policies.c.initialization_source == source,
        )
    ).one()
    return bool(seeded and unchanged)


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
        sa.column("created_by", postgresql.UUID(as_uuid=True)),
    )
    connection = op.get_bind()
    # 与策略编辑共用事务锁，保持当前版本的切换原子性。
    connection.execute(sa.select(sa.func.pg_advisory_xact_lock(6_210_040_009)))
    purpose_filter = policies.c.purpose == _PURPOSE
    current = connection.execute(
        sa.select(policies)
        .where(purpose_filter, policies.c.is_current.is_(True))
        .with_for_update()
    ).mappings().one_or_none()
    if current is None or _SOURCE_DEFAULTS.keys() <= current["parameters"].keys():
        return

    parameters = dict(current["parameters"])
    previous = parameters.pop("thinking_level", None)
    if previous is None or (previous == "off" and _is_0053_default(connection, policies, current)):
        binding = _active_review_model(connection)
        for field, default in _SOURCE_DEFAULTS.items():
            parameters.setdefault(field, _safe_default(binding, default, previous))
    else:
        for field in _SOURCE_DEFAULTS:
            parameters.setdefault(field, previous)

    version = connection.execute(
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
            version=version,
            parameters=parameters,
            is_current=True,
            initialization_source="ai-review-split-thinking-2026-12-08",
        )
    )


def downgrade() -> None:
    # 后续编辑可能依赖分来源档位，保留已生效的配置历史。
    raise NotImplementedError("Question-review split thinking policy version creation is irreversible")
