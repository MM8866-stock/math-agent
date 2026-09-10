"""Contract tests for the LLM fallback persistence migration."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.models import ModelBinding, ModelBindingFallback
from tests.model_hub_support import (
    ACTOR_ID,
    current_revision,
    migration_engine,
    migration_sync_url,
    reset_to_0024,
    upgrade_migration_database,
)


_PRE_FALLBACK_REVISION = "0030_diagnostic_reserved_lease"
_FALLBACK_REVISION = "0031_llm_binding_fallbacks"


def _insert_legacy_binding_rows(
    connection,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    provider_id = uuid.uuid4()
    revision_id = uuid.uuid4()
    connection.execute(
        text(
            """
            INSERT INTO model_providers (
                id, display_name, provider_type, api_base_url, api_key_ciphertext,
                api_key_mask, is_enabled, version, created_by, updated_by
            ) VALUES (
                :id, 'llm-fallback-migration-provider', 'openai_compatible',
                'https://llm.invalid/v1', :ciphertext, '****test', true, 1,
                :actor, :actor
            )
            """
        ),
        {"id": provider_id, "ciphertext": b"test-ciphertext", "actor": ACTOR_ID},
    )
    connection.execute(
        text(
            """
            INSERT INTO model_provider_revisions (
                id, provider_id, provider_version, provider_type, api_base_url,
                api_key_ciphertext, api_key_mask, created_by
            ) VALUES (
                :id, :provider_id, 1, 'openai_compatible',
                'https://llm.invalid/v1', :ciphertext, '****test', :actor
            )
            """
        ),
        {
            "id": revision_id,
            "provider_id": provider_id,
            "ciphertext": b"test-ciphertext",
            "actor": ACTOR_ID,
        },
    )
    binding_ids = tuple(uuid.uuid4() for _ in range(4))
    for binding_id, purpose in zip(
        binding_ids,
        ("llm_analyzer", "llm_auditor", "mineru_ocr", "custom_legacy"),
        strict=True,
    ):
        connection.execute(
            text(
                """
                INSERT INTO model_bindings (
                    id, purpose, provider_id, provider_revision_id, model_name,
                    parameters, embedding_version, embedding_namespace_state,
                    config_version, is_enabled, status, created_by, updated_by
                ) VALUES (
                    :id, :purpose, :provider_id, :revision_id, 'model-before-0031',
                    CAST(:parameters AS jsonb), :embedding_version, 'trusted', 1,
                    true, 'draft', :actor, :actor
                )
                """
            ),
            {
                "id": binding_id,
                "purpose": purpose,
                "provider_id": provider_id,
                "revision_id": revision_id,
                "parameters": json.dumps({"schema_version": 1}),
                "embedding_version": f"question-v1:binding:{binding_id}",
                "actor": ACTOR_ID,
            },
        )
    return binding_ids[0], binding_ids[1], binding_ids[2], binding_ids[3], revision_id


def test_0031_preserves_custom_purposes_and_converts_only_known_non_vector_rows():
    reset_to_0024()
    upgrade_migration_database(_PRE_FALLBACK_REVISION)
    engine = migration_engine()
    try:
        with engine.begin() as connection:
            analyzer_id, auditor_id, mineru_id, custom_id, revision_id = (
                _insert_legacy_binding_rows(connection)
            )
    finally:
        engine.dispose()

    upgrade_migration_database(_FALLBACK_REVISION)
    assert current_revision(migration_sync_url()) == _FALLBACK_REVISION

    engine = migration_engine()
    try:
        with engine.begin() as connection:
            namespaces = {
                row["purpose"]: row["embedding_version"]
                for row in connection.execute(
                    text(
                        """
                        SELECT purpose, embedding_version FROM model_bindings
                        WHERE id IN (:analyzer_id, :auditor_id, :mineru_id, :custom_id)
                        """
                    ),
                    {
                        "analyzer_id": analyzer_id,
                        "auditor_id": auditor_id,
                        "mineru_id": mineru_id,
                        "custom_id": custom_id,
                    },
                ).mappings()
            }
            constraints = {
                row["conname"]: row["confdeltype"]
                for row in connection.execute(
                    text(
                        """
                        SELECT conname, confdeltype
                        FROM pg_constraint
                        WHERE conname IN (
                            'fk_model_binding_fallbacks_binding',
                            'fk_model_binding_fallbacks_revision'
                        )
                        """
                    )
                ).mappings()
            }
            fallback_id = uuid.uuid4()
            connection.execute(
                text(
                    """
                    INSERT INTO model_binding_fallbacks (
                        id, binding_id, provider_revision_id, model_name, parameters,
                        prompt_version, output_schema_version, approved_by, approved_at
                    ) VALUES (
                        :id, :binding_id, :revision_id, 'fallback-model',
                        CAST(:parameters AS jsonb), 'split-v1', 'question-split-v1',
                        :actor, now()
                    )
                    """
                ),
                {
                    "id": fallback_id,
                    "binding_id": analyzer_id,
                    "revision_id": revision_id,
                    "parameters": json.dumps({"schema_version": 1, "max_tokens": 512}),
                    "actor": ACTOR_ID,
                },
            )
            with pytest.raises(IntegrityError):
                with connection.begin_nested():
                    connection.execute(
                        text(
                            """
                            INSERT INTO model_binding_fallbacks (
                                id, binding_id, provider_revision_id, model_name,
                                parameters, prompt_version, output_schema_version,
                                approved_by, approved_at
                            ) VALUES (
                                :id, :binding_id, :revision_id, 'duplicate-fallback',
                                '{}'::jsonb, 'split-v1', 'question-split-v1', :actor, now()
                            )
                            """
                        ),
                        {
                            "id": uuid.uuid4(),
                            "binding_id": analyzer_id,
                            "revision_id": revision_id,
                            "actor": ACTOR_ID,
                        },
                    )
    finally:
        engine.dispose()

    assert namespaces == {
        "llm_analyzer": f"none:llm_analyzer:{analyzer_id}",
        "llm_auditor": f"none:llm_auditor:{auditor_id}",
        "mineru_ocr": f"none:mineru_ocr:{mineru_id}",
        "custom_legacy": f"question-v1:binding:{custom_id}",
    }
    assert constraints == {
        "fk_model_binding_fallbacks_binding": "r",
        "fk_model_binding_fallbacks_revision": "r",
    }

    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", migration_sync_url())
    command.downgrade(config, _PRE_FALLBACK_REVISION)
    assert current_revision(migration_sync_url()) == _PRE_FALLBACK_REVISION
    engine = migration_engine()
    try:
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT to_regclass('model_binding_fallbacks')")
            ).scalar() is None
            assert connection.execute(
                text(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conname = 'ck_model_bindings_non_vector_namespace'
                    )
                    """
                )
            ).scalar() is False
    finally:
        engine.dispose()


def test_models_expose_non_recursive_fallback_contract():
    assert "ck_model_bindings_non_vector_namespace" in {
        constraint.name for constraint in ModelBinding.__table__.constraints
    }
    constraints = {constraint.name for constraint in ModelBindingFallback.__table__.constraints}
    assert "uq_model_binding_fallbacks_binding" in constraints
    assert "ck_model_binding_fallbacks_parameters_object" in constraints
    fallback_foreign_keys = {
        foreign_key.target_fullname for foreign_key in ModelBindingFallback.__table__.foreign_keys
    }
    assert fallback_foreign_keys == {
        "model_bindings.id",
        "model_provider_revisions.id",
    }
