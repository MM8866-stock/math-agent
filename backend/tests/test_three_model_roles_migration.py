"""在独立 PostgreSQL 库验证角色切换、模型历史清理及业务记录隔离。"""
import uuid

from alembic import command
import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.clients.split_constants import MODEL_SERVICE_ROLES
from app.models import AuditEvent, ModelBinding, ModelBindingStatus, ModelProvider, ModelProviderRevision
from app.models.question_processing import QuestionProcessingResult, QuestionProcessingRun
from app.schemas.settings import ModelProviderModelInput
from app.services.question_processing.jobs import retrieval_space
from tests.test_metadata_migration import _temporary_database


def test_restore_attempt_store_for_databases_already_on_original_0056():
    """已部署 0056 的库没有明细关系；正向补建后可写入且仍不可篡改。"""
    with _temporary_database("restore_calls", upgrade_to="0056_three_model_roles") as (config, engine):
        with engine.begin() as db:
            db.execute(text("DROP TABLE model_call_attempts"))
            db.execute(text("DROP FUNCTION model_call_attempts_guard_price_backfill()"))
        command.upgrade(config, "head")
        with engine.begin() as db:
            db.execute(text("""
                INSERT INTO model_call_attempts (attempt_id, logical_call_id, purpose, model, operation, status, duration_ms)
                VALUES (gen_random_uuid(), gen_random_uuid(), 'question_layout', 'fixture', 'production_chat', 'succeeded', 10)
            """))
        with pytest.raises(DBAPIError, match="append-only"), engine.begin() as db:
            db.execute(text("DELETE FROM model_call_attempts"))
        with engine.connect() as db:
            assert db.scalar(text("SELECT count(*) FROM model_call_attempts")) == 1


def test_cutover_preserves_core_bindings_business_events_and_provider_credentials():
    with _temporary_database("roles", upgrade_to="0055_binding_probe_token") as (config, engine):
        actor = uuid.uuid4()
        with Session(engine, expire_on_commit=False) as session:
            provider = ModelProvider(display_name="fixture", provider_type="custom",
                api_base_url="https://example.invalid", api_key_ciphertext=b"fixture", api_key_mask="****",
                created_by=actor, updated_by=actor)
            session.add(provider)
            session.flush()
            revision = ModelProviderRevision(provider_id=provider.id, provider_version=1, provider_type="custom",
                api_base_url=provider.api_base_url, api_key_ciphertext=provider.api_key_ciphertext, api_key_mask="****",
                model_configs=[{"id": "z", "input_price": "2", "output_price": "8"},
                               {"id": "a", "supports_images": False, "price_updated_at": None}], created_by=actor)
            session.add(revision)
            session.flush()
            session.execute(text("""
                INSERT INTO model_provider_models (
                    id, provider_id, model_id, display_name, input_price_per_mtok_micros,
                    output_price_per_mtok_micros, price_updated_at
                ) VALUES (:id, :provider, 'z', 'fixture', 2000000, 8000000, '2026-01-10T00:00:00Z')
            """), {"id": uuid.uuid4(), "provider": provider.id})
            bindings = [
                ModelBinding(purpose=role, provider_id=provider.id, provider_revision_id=revision.id,
                             model_name="fixture", parameters={}, config_version=index, created_by=actor,
                             updated_by=actor, status=ModelBindingStatus.active)
                for index, role in enumerate((*MODEL_SERVICE_ROLES, "question_split"), 1)
            ]
            legacy = bindings[-1]
            legacy.status = ModelBindingStatus.testing
            session.add_all(bindings)
            session.flush()
            shared_id = bindings[0].id
            kept = AuditEvent(entity_type="question", entity_id=shared_id, action="question.reviewed",
                              actor_role="admin", evidence={"model": "fixture"})
            session.add_all([kept, AuditEvent(entity_type="model_binding", entity_id=shared_id,
                                              action="model_binding.activated", actor_role="admin")])
            # 0055 的表尚无 0064 引入的分析和点睛字段。
            question_id = session.scalar(text("""
                INSERT INTO questions (id, question_type, stem_text, content_fingerprint)
                VALUES (gen_random_uuid(), 'subjective', '向量重建题 1', :fingerprint) RETURNING id
            """), {"fingerprint": "1".ljust(64, "0")})
            vector_role = next(binding for binding in bindings if binding.purpose == "question_embedding")
            target_space = retrieval_space(vector_role, revision)
            # 0055 不含 0078 的生成列，避免 ORM 自动 RETURNING 新列。
            run_id = uuid.uuid4()
            session.execute(QuestionProcessingRun.__table__.insert().inline().values(
                id=run_id,
                question_id=question_id, idempotency_key="roles-test", trace_id="0" * 32,
                input_hash="a" * 64, input_snapshot={}, config_snapshot={}, status="ready",
            ))
            session.add(QuestionProcessingResult(
                question_id=question_id, run_id=run_id, valid=True, input_hash="a" * 64,
                search_text="函数", content_hash="b" * 64, embedding=[1.0] * 1024,
                embedding_space=f"retrieval-v1:binding:{legacy.id}",
            ))
            call_id = session.scalar(text("""
                INSERT INTO model_call_attempts (attempt_id, logical_call_id, purpose, model, operation, status,
                                                 duration_ms, input_tokens, output_tokens, cost_micros)
                VALUES (gen_random_uuid(), gen_random_uuid(), 'question_review', 'gpt-6.2-astra', 'production_chat',
                        'succeeded', 10, 120, 32, 137) RETURNING attempt_id
            """))
            session.commit()
            expected = [(binding.id, binding.purpose, binding.config_version) for binding in bindings if binding is not legacy]

        with pytest.raises(RuntimeError, match="排空"):
            command.upgrade(config, "head")
        with engine.begin() as db:
            assert db.scalar(text("SELECT version_num FROM alembic_version")) == "0055_binding_probe_token"
            assert db.scalar(text("SELECT count(*) FROM model_call_attempts")) == 1
            assert db.scalar(select(ModelBinding.id).where(ModelBinding.id == legacy.id)) == legacy.id
            db.execute(text("UPDATE model_bindings SET status='active' WHERE id=:id"), {"id": legacy.id})

        with pytest.raises(RuntimeError, match="显式重建"):
            command.upgrade(config, "head")
        with engine.begin() as db:
            db.execute(text("UPDATE question_processing_results SET embedding_space=:space WHERE question_id=:id"),
                       {"space": target_space, "id": question_id})
        command.upgrade(config, "0059_model_usage_rates")
        with engine.connect() as db:
            assert tuple(db.execute(text("""
                SELECT input_micros, output_micros FROM model_usage_rates
                WHERE provider_id=:provider AND model_id='z'
            """), {"provider": provider.id}).one()) == (2000000, 8000000)
        command.upgrade(config, "head")
        command.upgrade(config, "head")
        with engine.connect() as db:
            assert list(db.execute(select(ModelBinding.id, ModelBinding.purpose, ModelBinding.config_version)
                                   .where(ModelBinding.status == ModelBindingStatus.active).order_by(ModelBinding.config_version))) == expected
            assert db.execute(text("SELECT id, evidence FROM audit_events WHERE entity_id=:id"), {"id": shared_id}).one() == (kept.id, kept.evidence)
            assert db.scalar(text("SELECT id FROM questions WHERE id=:id"), {"id": question_id}) == question_id
            key_bytes, model_configs = db.execute(text("SELECT api_key_ciphertext,model_configs FROM model_provider_revisions WHERE id=:id"),
                              {"id": revision.id}).one()
            assert bytes(key_bytes) == b"fixture"
            assert "model_usage_rates" not in inspect(db).get_table_names()
            assert tuple(db.execute(text("""
                SELECT attempt_id, input_tokens, output_tokens, cost_micros, cost_catalog_date
                FROM model_call_attempts
            """)).one()) == (call_id, 120, 32, 137, None)
            assert model_configs == [{"id": "z", "input_price": "2", "output_price": "8"},
                                     {"id": "a", "supports_images": False, "price_updated_at": None}]
            assert {row.purpose: set(row.parameters) for row in db.execute(text("SELECT purpose,parameters FROM process_policies"))} == {
                "question_review": {"pdf_thinking_level", "zjw_thinking_level"},
                "question_extract_vision": {"thinking_level"},
                "question_secondary_review": {"thinking_level"},
                "question_solution_generation": {"thinking_level"},
                "english_collocation_grading": {"thinking_level"},
            }
            assert db.scalar(text("SELECT count(*) FROM model_call_attempts")) == 1
            assert not {"model_call_outcomes", "model_metric_daily"} & set(inspect(db).get_table_names())
            assert not any("price" in col["name"] for col in inspect(db).get_columns("model_provider_models"))
            assert db.scalar(text("SELECT tgenabled FROM pg_trigger WHERE tgname='trg_audit_events_append_only'")) == "O"


@pytest.mark.parametrize("name,context,output,images,embedding", [
    ("gpt-6.2-astra", 1000000, 128000, True, False),
    ("claude-fable-5", 1000000, 128000, True, False),
    ("gemini-3-pro", 1000000, 65536, True, False),
    ("gemini-4-live", 128000, 65536, True, False),
    ("global:deepseek-flash", 1000000, 393216, True, False),
    ("deepseek-v4-pro", 1000000, 393216, False, False),
    ("Qwen/qwen4", 1000000, 262144, True, False),
    ("BAAI/bge-m3", 8192, 4096, False, True),
    ("my-custom", 1000000, 128000, True, False),
])
def test_direct_creation_fills_only_missing_model_specs(name, context, output, images, embedding):
    model = ModelProviderModelInput(id=name)
    assert (model.context_window, model.max_output_tokens, model.supports_images, model.supports_embeddings) == (context, output, images, embedding)
    explicit = ModelProviderModelInput(id=name, context_window=512, max_output_tokens=12, supports_images=False)
    assert (explicit.context_window, explicit.max_output_tokens, explicit.supports_images) == (512, 12, False)


@pytest.mark.parametrize("preconfigured", [False, True])
def test_optional_review_seed_is_idempotent_and_never_enables_or_replaces_a_binding(preconfigured):
    with _temporary_database("secondary_seed", upgrade_to="0060_default_api_prices") as (config, engine):
        role = "question_secondary_review"
        custom_id = uuid.uuid4()
        with engine.begin() as db:
            if preconfigured:
                db.execute(text("""
                    INSERT INTO process_policies(id,purpose,version,parameters,initialization_source)
                    VALUES (:id,:role,8,'{"thinking_level":"off"}','test:explicit')
                """), {"id": custom_id, "role": role})
            assert db.scalar(text("SELECT count(*) FROM model_bindings WHERE purpose=:p"), {"p": role}) == 0
        command.upgrade(config, "0061_secondary_review_role")
        command.upgrade(config, "0061_secondary_review_role")
        with engine.connect() as db:
            row = db.execute(text("""
                SELECT id,version,parameters,initialization_source FROM process_policies WHERE purpose=:p
            """), {"p": role}).one()
            if preconfigured:
                assert tuple(row) == (custom_id, 8, {"thinking_level": "off"}, "test:explicit")
            else:
                assert row.version == 1 and row.parameters == {"thinking_level": "inherit"}
                assert row.initialization_source == "purpose-default:0061_secondary_review_role"
            assert db.scalar(text("SELECT count(*) FROM model_bindings WHERE purpose=:p"), {"p": role}) == 0
