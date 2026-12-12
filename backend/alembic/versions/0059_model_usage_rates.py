"""按每次出站时生效的服务商模型单价保存 Token 费用。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0059_model_usage_rates"
down_revision = "0058_nullable_job_batch_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_usage_rates",
        sa.Column("provider_id", UUID(as_uuid=True), primary_key=True),
        sa.Column("model_id", sa.String(256), primary_key=True),
        sa.Column("effective_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("input_micros", sa.BigInteger()),
        sa.Column("output_micros", sa.BigInteger()),
        sa.CheckConstraint(
            "(input_micros IS NULL) = (output_micros IS NULL) "
            "AND input_micros BETWEEN 0 AND 1000000000 "
            "AND output_micros BETWEEN 0 AND 1000000000",
            name="ck_model_usage_rates_pair",
        ),
    )
    # 新升级的实例直接转存原单价；已执行过早期 0056 的实例只能从自己的备份恢复。
    columns = {col["name"] for col in sa.inspect(op.get_bind()).get_columns("model_provider_models")}
    if "input_price_per_mtok_micros" in columns:
        op.execute("""
            INSERT INTO model_usage_rates (provider_id, model_id, effective_at, input_micros, output_micros)
            SELECT provider_id, model_id, COALESCE(price_updated_at, transaction_timestamp()),
                   input_price_per_mtok_micros, output_price_per_mtok_micros
            FROM model_provider_models WHERE input_price_per_mtok_micros IS NOT NULL
        """)
        for column in ("input_price_per_mtok_micros", "output_price_per_mtok_micros", "price_updated_at"):
            op.drop_column("model_provider_models", column)

    op.execute("""
        CREATE FUNCTION estimate_model_call_cost(a model_call_attempts) RETURNS bigint
        LANGUAGE sql STABLE AS $$
            WITH rate AS (
                SELECT input_micros, output_micros
                FROM model_usage_rates
                WHERE provider_id = a.provider_id AND model_id = a.model AND effective_at <= a.created_at
                ORDER BY effective_at DESC LIMIT 1
            ), kind AS (
                SELECT a.operation = 'production_embedding' OR (
                    a.operation IN ('binding_test', 'provider_test') AND a.purpose = 'question_embedding'
                ) AS input_only
            ), units AS (
                SELECT CASE WHEN input_only AND COALESCE(a.output_tokens, 0) = 0
                            THEN COALESCE(a.input_tokens, a.token_usage) ELSE a.input_tokens END AS n_in,
                       CASE WHEN input_only THEN COALESCE(a.output_tokens, 0) ELSE a.output_tokens END AS n_out
                FROM kind
            ), amount AS (
                SELECT div(COALESCE(n_in, 0)::numeric * input_micros
                         + COALESCE(n_out, 0)::numeric * output_micros + 999999, 1000000) AS micros
                FROM units, rate
                WHERE input_micros IS NOT NULL AND output_micros IS NOT NULL
                  AND (n_in IS NOT NULL OR input_micros = 0)
                  AND (n_out IS NOT NULL OR output_micros = 0)
                  AND (a.input_tokens IS NOT NULL OR a.output_tokens IS NOT NULL OR a.token_usage IS NOT NULL)
            )
            SELECT micros::bigint FROM amount WHERE micros BETWEEN 0 AND 9223372036854775807
        $$
    """)
    # 采集进程可能跨版本运行。写入边界统一估算；已记录的金额（含 0）原样保留。
    op.execute("""
        CREATE FUNCTION set_model_call_cost_on_insert() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.cost_micros := estimate_model_call_cost(NEW);
            RETURN NEW;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER trg_model_call_estimate_cost BEFORE INSERT ON model_call_attempts
        FOR EACH ROW WHEN (NEW.cost_micros IS NULL) EXECUTE FUNCTION set_model_call_cost_on_insert()
    """)
    # 首次跨版本升级不按中间态的用户费率改写历史空金额。
    # 0060 会统一按发布的 API 价目补估；已实际记录的费用保持原值。


def downgrade() -> None:
    # 退回 0058 可保留现有明细金额，但会丢失计算依据，须显式恢复备份。
    raise NotImplementedError("退回此版本会丢失历史费率；请使用切换前备份")
