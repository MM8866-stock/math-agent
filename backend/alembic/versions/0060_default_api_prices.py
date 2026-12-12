"""以系统发布的公开 API 价目替换用户费率；只补算历史空金额。"""
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0060_default_api_prices"
down_revision = "0059_model_usage_rates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_call_attempts", sa.Column("cost_catalog_date", sa.Date()))
    op.create_check_constraint(
        "ck_model_call_attempts_cost_catalog",
        "model_call_attempts", "cost_catalog_date IS NULL OR cost_micros IS NOT NULL",
    )
    sql = Path(__file__).resolve().parents[1] / "sql" / "0060_model_api_defaults.sql"
    op.get_bind().exec_driver_sql(sql.read_text(encoding="utf-8"))
    op.drop_table("model_usage_rates")
    op.execute("""
        WITH calculated AS MATERIALIZED (
            SELECT a.attempt_id, estimate_model_call_cost(a) AS micros
            FROM model_call_attempts a
            WHERE a.cost_micros IS NULL AND
                  (a.input_tokens IS NOT NULL OR a.output_tokens IS NOT NULL OR a.token_usage IS NOT NULL)
        )
        UPDATE model_call_attempts a SET cost_micros = c.micros, cost_catalog_date = model_api_catalog_date()
        FROM calculated c WHERE a.attempt_id = c.attempt_id AND a.cost_micros IS NULL AND c.micros IS NOT NULL
    """)


def downgrade() -> None:
    raise NotImplementedError("原自定义费率已退役；恢复旧版需要该实例的切换前备份")
