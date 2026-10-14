"""初始化独立逐题 AI 审核流程策略，不修改既有用途、绑定或任务。"""

import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0043_question_review_policy"
down_revision = "0042_question_content_provenance"
branch_labels = None
depends_on = None


def upgrade():
    # Migration-local values: output capacity remains provider-model hot-read data,
    # not a process-policy budget. Never inherit or rewrite another purpose here.
    policies = sa.table(
        "process_policies",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("purpose", sa.String(64)),
        sa.column("version", sa.Integer()),
        sa.column("parameters", postgresql.JSONB()),
        sa.column("initialization_source", sa.Text()),
    )
    op.get_bind().execute(
        policies.insert().values(
            id=uuid.uuid4(),
            purpose="question_review",
            version=1,
            parameters={
                "temperature": 0.0,
                "top_p": 1.0,
                "timeout_seconds": 120,
                "max_attempts": 1,
                "max_input_chars": 64000,
                "response_format": "json_object",
                "prompt_version": "question-ai-review-v1",
            },
            initialization_source="approved-ai-review-2026-10-15:64000/120/1",
        )
    )


def downgrade():
    op.get_bind().execute(
        sa.text("DELETE FROM process_policies WHERE purpose = :purpose"),
        {"purpose": "question_review"},
    )
