"""Owned import configuration seed; importing this module has no side effects.

The setup caller owns the AsyncSession, transaction and final authorization check.
This creates configuration only, not import results or successful probe evidence.
"""
from __future__ import annotations


async def seed_import_configuration(db, *, actor) -> None:
    """Seed the fixed provider and three active bindings in the caller's transaction."""
    import uuid
    from datetime import datetime, timezone
    from types import MappingProxyType

    import e2e_backend as backend
    from e2e_import_transports import _derive_fixture_secrets, _scope_digest

    def reject():
        raise RuntimeError('E2E_IMPORT_SEED: unauthorized or changed setup context') from None

    grant = backend.require_setup_context()
    if (backend._PURPOSE != 'setup' or grant.get('fake_cases') not in ('import_pipeline', 'import_worker_takeover')
            or grant.get('metadata') is not False or grant.get('auth_bypass') != '0'):
        reject()
    from app import _isolated_settings
    sealed = _isolated_settings.current()
    if type(sealed) is not MappingProxyType or sealed != backend._settings(grant):
        reject()
    scope = _scope_digest(grant)

    def live():
        renewed = backend.require_setup_context()
        if (backend._PURPOSE != 'setup' or _scope_digest(renewed) != scope
                or _isolated_settings.current() is not sealed
                or sealed != backend._settings(renewed)):
            reject()

    from sqlalchemy import select
    from app.auth.identity import Identity, UserRole
    from app.clients.embedding_constants import EMBEDDING_DIMENSION, QUESTION_EMBEDDING_PURPOSE
    from app.clients.split_constants import LAYOUT_PURPOSE, REVIEW_PURPOSE
    from app.models import ModelBinding, ModelBindingStatus, ModelProviderModel, ModelProviderRevision
    from app.models.browser_auth import User
    from app.schemas.model_hub import ModelPriceUpdate
    from app.schemas.process_policy import ProcessPolicyPatch
    from app.schemas.settings import ModelProviderCreate, ModelProviderModelInput
    from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot
    from app.services.imports.recognition import PIPELINE_MINERU_REGION, _freeze_binding
    from app.services.settings.model_providers import create_model_provider, get_model_http_gateway
    from app.services.settings.model_usage import update_model_price
    from app.services.settings.process_policies import current_policy, patch_policy
    from e2e_fake_model_app import CHAT_MODEL, EMBEDDING_MODEL

    if type(actor) is not Identity or actor.role is not UserRole.admin or not isinstance(actor.user_id, uuid.UUID):
        reject()
    user = await db.get(User, actor.user_id)
    live()
    if user is None or user.role != UserRole.admin.value or not user.enabled:
        reject()

    secrets = _derive_fixture_secrets(grant)
    provider = await create_model_provider(
        db,
        body=ModelProviderCreate(
            name='E2E import fixture', provider_type='custom', api_url=grant['fake_url'],
            api_key=secrets.model_key, api_style='chat_completions',
            models=[
                ModelProviderModelInput(id=CHAT_MODEL, supports_chat=True, supports_images=True,
                                        context_window=32768, max_output_tokens=8192),
                ModelProviderModelInput(id=EMBEDDING_MODEL, supports_chat=False, supports_embeddings=True,
                                        supports_images=False, context_window=8192, max_output_tokens=4096),
            ],
        ),
        actor=actor, gateway=get_model_http_gateway(),
    )
    live()
    revision = await db.scalar(select(ModelProviderRevision).where(
        ModelProviderRevision.provider_id == provider.id,
        ModelProviderRevision.provider_version == provider.version,
    ))
    if revision is None:
        raise RuntimeError('E2E_IMPORT_SEED: provider revision missing')
    rows = (await db.scalars(select(ModelProviderModel).where(
        ModelProviderModel.provider_id == provider.id,
        ModelProviderModel.model_id.in_((CHAT_MODEL, EMBEDDING_MODEL)),
    ))).all()
    if {row.model_id for row in rows} != {CHAT_MODEL, EMBEDDING_MODEL} or len(rows) != 2:
        raise RuntimeError('E2E_IMPORT_SEED: provider models missing')
    for row in rows:
        live()
        await update_model_price(db, provider_model_id=row.id,
                                 body=ModelPriceUpdate(input_price='0', output_price='0',
                                                       backfill_unpriced=False), actor=actor)

    now = datetime.now(timezone.utc)
    for purpose in (LAYOUT_PURPOSE, REVIEW_PURPOSE, QUESTION_EMBEDDING_PURPOSE):
        binding_id = uuid.uuid4()
        is_embedding = purpose == QUESTION_EMBEDDING_PURPOSE
        parameters = ({'dimension': EMBEDDING_DIMENSION, 'encoding_format': 'float',
                       'vector_text_version': 'question-v1', 'api_path': '/embeddings',
                       'max_input_tokens': 8192, 'batch_token_budget': 16384,
                       'batch_size': 16, 'max_concurrency': 1, 'timeout_seconds': 30,
                       'max_attempts': 1} if is_embedding else {'api_path': '/chat/completions'})
        namespace = (f'question-v1:binding:{binding_id}' if is_embedding
                     else f'none:{purpose}:{binding_id}')
        db.add(ModelBinding(id=binding_id, purpose=purpose, provider_id=provider.id,
                            provider_revision_id=revision.id, model_name=EMBEDDING_MODEL if is_embedding else CHAT_MODEL,
                            parameters=parameters, embedding_version=namespace,
                            embedding_namespace_state='trusted', vector_storage_state='available',
                            config_version=1, is_enabled=True, status=ModelBindingStatus.active,
                            effective_at=now, created_by=actor.user_id, updated_by=actor.user_id))
    await db.flush()
    live()
    # 此替身为非推理模型，在隔离库里显式选择它支持的 PDF 审核档位。
    policy = await current_policy(db, REVIEW_PURPOSE)
    live()
    await patch_policy(
        db, REVIEW_PURPOSE, ProcessPolicyPatch(version=policy.version, parameters={"pdf_thinking_level": "off"}), actor,
    )
    live()
    await _freeze_binding(db, LAYOUT_PURPOSE, images=False)
    await _freeze_binding(db, REVIEW_PURPOSE, images=True, review_pipeline=PIPELINE_MINERU_REGION)
    await freeze_embedding_binding_snapshot(db)
    live()
