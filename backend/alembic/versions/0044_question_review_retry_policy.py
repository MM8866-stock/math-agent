"""逐题审核新策略最多五次、失败间隔十秒；保留历史参数、绑定和任务。"""

import uuid
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0044_question_review_retry_policy"
down_revision = "0043_question_review_policy"
branch_labels = None
depends_on = None


def upgrade():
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
    # 与正常策略编辑同一把事务锁。question_review 在 0043 发布时的用途序号为 9；
    # 迁移值固定在本文件，不从随应用演进的常量导入，不修改其他用途或任务快照。
    connection.execute(sa.select(sa.func.pg_advisory_xact_lock(6_210_040_009)))
    current = connection.execute(
        sa.select(policies).where(
            policies.c.purpose == "question_review", policies.c.is_current.is_(True)
        ).with_for_update()
    ).mappings().one()
    parameters = {**current["parameters"], "max_attempts": 5, "retry_delay_seconds": 10}
    next_version = connection.execute(sa.select(sa.func.max(policies.c.version)).where(
        policies.c.purpose == "question_review"
    )).scalar_one() + 1
    # 旧版本仅退役元数据变化，parameters/version 永不覆盖。
    connection.execute(policies.update().where(policies.c.id == current["id"]).values(
        is_current=False, retired_at=datetime.now(timezone.utc)
    ))
    connection.execute(policies.insert().values(
        id=uuid.uuid4(), purpose="question_review", version=next_version,
        parameters=parameters, is_current=True,
        initialization_source="approved-ai-review-retry-2026-10-15:5/10",
    ))


def downgrade():
    # 后续人工策略可能已基于此版本生成，不能误删历史或重新激活旧配置。
    raise NotImplementedError("Question-review retry policy version creation is irreversible")
