"""系统只读目录、峰谷边界、分档和 0059 旧费率退役的真实 PostgreSQL 回归。"""
from datetime import date, datetime
from decimal import Decimal
import uuid

from alembic import command
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.test_metadata_migration import _temporary_database


@pytest.mark.parametrize("model,tokens,local_time,currency,p_in,p_out", [
    ("codex-aeon/gpt-6.2-astra", 272000, "2026-12-10 05:00", "USD", "8", "40"),
    ("global:gpt-6.2-astra", 272001, "2026-12-10 05:00", "USD", "16", "60"),
    ("claude-haiku-5-5", 100000, "2026-12-10 05:00", "USD", "0.1", "0.5"),
    ("claude-haiku-5-5", 100001, "2026-12-10 05:00", "USD", "0.5", "2.5"),
    ("models/gemini-3.1-pro-preview", 200001, "2026-12-10 05:00", "USD", "4", "18"),
    ("gemini-3.8-flash", 200, "2026-12-30 15:00", "USD", "0.75", "3.75"),
    ("gemini-3.8-flash", 200, "2027-01-02 15:00", "USD", "1.5", "7.5"),
    ("qwen4-max", 128000, "2026-12-10 05:00", "CNY", "10", "30"),
    ("Qwen/Qwen3-Embedding-8B", 1, "2026-12-10 05:00", "CNY", "0.28", "0"),
    ("Qwen/Qwen3.6-35B-A3B", 500, "2026-12-10 05:00", "CNY", "1.6", "12.8"),
    ("global:deepseek-v4.1-flash-sg", 90, "2026-12-10 08:59", "CNY", "1", "4"),
    ("global:deepseek-v4.1-flash-sg", 90, "2026-12-10 09:00", "CNY", "2", "8"),
    ("deepseek-flash", 90, "2026-12-10 12:00", "CNY", "1", "4"),
    ("deepseek-flash", 90, "2026-12-10 14:00", "CNY", "2", "8"),
    ("deepseek-flash", 90, "2026-12-10 18:00", "CNY", "1", "4"),
    ("cline-pass/deepseek-v4.1-flash", 90, "2026-10-01 10:00", "CNY", "1", "4"),
    ("deepseek-v4-pro", 90, "2026-10-10 10:00", "CNY", "4.5", "13.5"),
])
def test_public_price_card(sync_session_factory, model, tokens, local_time, currency, p_in, p_out):
    with sync_session_factory() as db:
        card = db.execute(text("""
            SELECT currency, input_price, output_price, cny_per_unit FROM model_api_default_rate(:m, :n, :t)
        """), {"m": model, "n": tokens, "t": datetime.fromisoformat(local_time + "+08:00")}).one()
        assert card == (currency, Decimal(p_in), Decimal(p_out),
                        Decimal("6.674357") if currency == "USD" else Decimal(1))


@pytest.mark.migration
def test_upgrade_tags_only_new_estimates_and_drops_user_overrides():
    with _temporary_database("readonly_prices", upgrade_to="0059_model_usage_rates") as (config, engine):
        provider = uuid.uuid4()
        model = "codex-aeon/gpt-6.2-astra"
        statement = text("""
            INSERT INTO model_call_attempts (attempt_id,logical_call_id,provider_id,model,purpose,operation,
                                             status,duration_ms,input_tokens,output_tokens,cost_micros)
            VALUES (gen_random_uuid(),gen_random_uuid(),:provider,:model,'question_review','production_chat',
                    'succeeded',1,1000,500,:cost) RETURNING attempt_id
        """)
        with engine.begin() as db:
            known, zero, missing = [db.scalar(statement, {"provider": provider,"model": model,"cost": value})
                                    for value in (17, 0, None)]
            unknown = db.scalar(statement, {"provider": provider, "model": "private/new-model", "cost": None})
            db.execute(text("""
                INSERT INTO model_usage_rates(provider_id,model_id,effective_at,input_micros,output_micros)
                VALUES (:provider,:model,'2020-01-01',1,1)
            """), {"provider": provider, "model": model})
        command.upgrade(config, "0060_default_api_prices")
        with pytest.raises(NotImplementedError, match="切换前备份"):
            command.downgrade(config, "0059_model_usage_rates")
        with engine.connect() as db:
            assert db.scalar(text("SELECT version_num FROM alembic_version")) == "0060_default_api_prices"
            assert db.scalar(text("SELECT to_regclass('model_usage_rates')")) is None
            records = {i:(v,d) for i,v,d in db.execute(text(
                "SELECT attempt_id,cost_micros,cost_catalog_date FROM model_call_attempts"))}
            assert records == {known:(17,None), zero:(0,None), missing:(186882,date(2026,12,10)), unknown:(None,None)}
        with pytest.raises(DBAPIError, match="append-only"), engine.begin() as db:
            db.execute(text("UPDATE model_call_attempts SET cost_micros=42 WHERE attempt_id=:id"), {"id": missing})
        with pytest.raises(DBAPIError, match="append-only"), engine.begin() as db:
            db.execute(text("UPDATE model_call_attempts SET cost_micros=42,cost_catalog_date=model_api_catalog_date() WHERE attempt_id=:id"), {"id": unknown})
        with pytest.raises(DBAPIError, match="does not match the catalog"), engine.begin() as db:
            db.execute(text("""
                INSERT INTO model_call_attempts (attempt_id,logical_call_id,model,purpose,operation,status,
                                                 duration_ms,input_tokens,output_tokens,cost_micros,cost_catalog_date)
                VALUES (gen_random_uuid(),gen_random_uuid(),:model,'question_review','production_chat',
                        'succeeded',1,1000,500,999,model_api_catalog_date())
            """), {"model": model})
