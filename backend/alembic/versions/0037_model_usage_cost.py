"""Store per-attempt token usage, cost and per-model prices.

Revision ID: 0037_model_usage_cost
Revises: 0036_question_figure_role
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0037_model_usage_cost"
down_revision = "0036_question_figure_role"
branch_labels = None
depends_on = None

_MAINTENANCE_ROLE = "math_agent_audit_maintenance"
_ATTEMPTS_TRIGGER = "trg_model_call_attempts_append_only"
_BACKFILL_GUARD_FUNCTION = "model_call_attempts_guard_price_backfill"
_MAX_PRICE_MICROS = 1_000_000_000
_PRICE_COLUMNS = ("input_price_per_mtok_micros", "output_price_per_mtok_micros")


def _price_range_clause() -> str:
    """两个单价列要么为空，要么都落在 0 到 1000 元之间。"""

    return " AND ".join(
        f"({column} IS NULL OR ({column} >= 0 AND {column} <= {_MAX_PRICE_MICROS}))"
        for column in _PRICE_COLUMNS
    )


def _replace_attempts_guard() -> None:
    """只额外放行「给尚未定价的调用补算费用」这一种更新。

    model_call_attempts 原本是 append-only：只有受控维护角色能改写。补算费用需要
    业务侧把历史行的 cost_micros 从空填成金额，所以这里换成一个更窄的守卫：
    维护角色语义不变；其他角色仅当「旧费用为空、新费用非空，且除 cost_micros 外
    其余列完全不变」时才放行。已有费用、token、状态、耗时仍然不可改写。
    """

    op.execute(
        f"""
        CREATE FUNCTION {_BACKFILL_GUARD_FUNCTION}()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF to_regrole('{_MAINTENANCE_ROLE}') IS NOT NULL
               AND current_user = '{_MAINTENANCE_ROLE}' THEN
                IF TG_OP = 'DELETE' THEN
                    RETURN OLD;
                END IF;
                RETURN NEW;
            END IF;
            IF TG_OP = 'UPDATE'
               AND OLD.cost_micros IS NULL
               AND NEW.cost_micros IS NOT NULL
               AND (to_jsonb(NEW) - 'cost_micros') = (to_jsonb(OLD) - 'cost_micros') THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'model audit records are append-only';
        END;
        $$;
        """
    )
    op.execute(f"DROP TRIGGER {_ATTEMPTS_TRIGGER} ON model_call_attempts")
    op.execute(
        f"CREATE TRIGGER {_ATTEMPTS_TRIGGER} BEFORE UPDATE OR DELETE ON model_call_attempts "
        f"FOR EACH ROW EXECUTE FUNCTION {_BACKFILL_GUARD_FUNCTION}()"
    )


def upgrade() -> None:
    """给调用明细加用量/费用/服务商列，给模型条目加单价列与补算守卫。"""

    op.add_column("model_call_attempts", sa.Column("input_tokens", sa.BigInteger()))
    op.add_column("model_call_attempts", sa.Column("output_tokens", sa.BigInteger()))
    op.add_column("model_call_attempts", sa.Column("provider_id", UUID(as_uuid=True)))
    op.add_column("model_call_attempts", sa.Column("cost_micros", sa.BigInteger()))
    for column in ("input_tokens", "output_tokens", "cost_micros"):
        op.create_check_constraint(
            f"ck_model_call_attempts_{column}",
            "model_call_attempts",
            f"{column} IS NULL OR {column} >= 0",
        )
    op.create_index(
        "ix_model_call_attempts_operation_created",
        "model_call_attempts",
        ["operation", "created_at"],
    )
    op.add_column(
        "model_provider_models", sa.Column("input_price_per_mtok_micros", sa.BigInteger())
    )
    op.add_column(
        "model_provider_models", sa.Column("output_price_per_mtok_micros", sa.BigInteger())
    )
    op.add_column(
        "model_provider_models", sa.Column("price_updated_at", sa.DateTime(timezone=True))
    )
    op.create_check_constraint(
        "ck_model_provider_models_price_pair",
        "model_provider_models",
        "(input_price_per_mtok_micros IS NULL) = (output_price_per_mtok_micros IS NULL)",
    )
    op.create_check_constraint(
        "ck_model_provider_models_price_range",
        "model_provider_models",
        _price_range_clause(),
    )
    _replace_attempts_guard()


def downgrade() -> None:
    """逆序删除单价列、索引、用量列并恢复原本的 append-only 守卫。"""

    op.drop_constraint(
        "ck_model_provider_models_price_range", "model_provider_models", type_="check"
    )
    op.drop_constraint(
        "ck_model_provider_models_price_pair", "model_provider_models", type_="check"
    )
    for column in ("price_updated_at", *_PRICE_COLUMNS):
        op.drop_column("model_provider_models", column)
    op.drop_index("ix_model_call_attempts_operation_created", table_name="model_call_attempts")
    for column in ("cost_micros", "output_tokens", "input_tokens"):
        op.drop_constraint(
            f"ck_model_call_attempts_{column}", "model_call_attempts", type_="check"
        )
    for column in ("cost_micros", "provider_id", "output_tokens", "input_tokens"):
        op.drop_column("model_call_attempts", column)
    op.execute(f"DROP TRIGGER {_ATTEMPTS_TRIGGER} ON model_call_attempts")
    op.execute(f"DROP FUNCTION {_BACKFILL_GUARD_FUNCTION}()")
    op.execute(
        "CREATE TRIGGER trg_model_call_attempts_append_only BEFORE UPDATE OR DELETE "
        "ON model_call_attempts FOR EACH ROW EXECUTE FUNCTION model_hub_guard_audit_mutation()"
    )
