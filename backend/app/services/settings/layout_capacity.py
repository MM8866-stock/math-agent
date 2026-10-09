"""管理员仅扩大本地定位容量的不可变配置版本；不发出连接探测。"""

from copy import deepcopy

from sqlalchemy import func, select

from app.api.dependencies import UserRole
from app.clients.split_constants import LAYOUT_PURPOSE
from app.models import AuditEvent, ModelBinding, ModelBindingStatus, ModelProvider, ModelProviderRevision
from app.schemas.settings import LayoutCapacityVersionRequest
from app.services.audit import append_audit_event
from app.services.imports.limits import MAX_LAYOUT_INPUT_CHARS
from app.services.settings.model_bindings import _chat_version_lock, to_binding_response
from app.utils.errors import BusinessError, ErrorCode

CAPACITY_VERSION_KIND = "layout-capacity-only-v1"


def require_capacity_admin(actor):
    if actor.role is not UserRole.admin:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Only administrators may recover layout capacity")


async def create_layout_capacity_version(db, *, binding_id, body: LayoutCapacityVersionRequest, actor):
    """克隆为 ready，随后仍须调用标准 activate；只继承同版本真实连接验证。"""
    require_capacity_admin(actor)
    await db.execute(select(func.pg_advisory_xact_lock(_chat_version_lock(LAYOUT_PURPOSE))))
    request = {"binding_id": str(binding_id), **body.model_dump(mode="json")}
    previous_event = await db.scalar(select(AuditEvent).where(
        AuditEvent.entity_type == "model_binding",
        AuditEvent.action == "model_binding.layout_capacity_cloned",
        AuditEvent.evidence["operation_id"].astext == str(body.operation_id),
    ))
    if previous_event is not None:
        if (previous_event.evidence or {}).get("request") != request:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Capacity operation ID was already used")
        previous = await db.get(ModelBinding, previous_event.entity_id)
        if previous is None:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Capacity version was deleted; operation cannot be replayed")
        await db.commit()
        return to_binding_response(previous)
    source = await db.scalar(select(ModelBinding).where(
        ModelBinding.id == binding_id,
    ).with_for_update().execution_options(populate_existing=True))
    if source is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    if (
        source.purpose != LAYOUT_PURPOSE
        or source.status is not ModelBindingStatus.active
        or not source.is_enabled
        or source.config_version != body.version
        or (source.parameters or {}).get("max_input_chars") != body.expected_max_input_chars
        or body.expected_max_input_chars >= MAX_LAYOUT_INPUT_CHARS
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Dedicated active layout binding or capacity changed")
    provider = await db.scalar(select(ModelProvider).where(
        ModelProvider.id == source.provider_id,
    ).with_for_update().execution_options(populate_existing=True))
    revision = await db.get(ModelProviderRevision, source.provider_revision_id)
    if (
        provider is None or not provider.is_enabled or revision is None
        or revision.provider_id != provider.id or revision.provider_version != provider.version
        or revision.provider_type != provider.provider_type
        or revision.api_base_url != provider.api_base_url
        or revision.api_key_ciphertext != provider.api_key_ciphertext
        or revision.headers_ciphertext != provider.headers_ciphertext
        or revision.api_style != provider.api_style
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Provider revision changed; connection verification cannot be inherited")
    # 历史测试审计未存 provider_version；不可变绑定 + 同一 revision + 测试时间覆盖
    # revision 生命周期才可证明同一连接，缺证据时失败，不虚构 test_succeeded。
    tested = await db.scalar(select(AuditEvent).where(
        AuditEvent.entity_type == "model_binding", AuditEvent.entity_id == source.id,
        AuditEvent.action == "model_binding.test_succeeded",
        AuditEvent.created_at >= revision.created_at,
    ).order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(1))
    evidence = (tested.evidence or {}) if tested else {}
    started = await db.scalar(select(AuditEvent).where(
        AuditEvent.entity_type == "model_binding", AuditEvent.entity_id == source.id,
        AuditEvent.action == "model_binding.test_started",
        AuditEvent.created_at >= revision.created_at,
        AuditEvent.created_at <= tested.created_at,
    ).order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(1)) if tested else None
    started_evidence = (started.evidence or {}) if started else {}
    if (
        tested is None or started is None or evidence.get("status") != "ready"
        or evidence.get("provider_id") != str(source.provider_id)
        or evidence.get("model_name") != source.model_name
        or evidence.get("purpose") != LAYOUT_PURPOSE
        or started_evidence.get("status") != "testing"
        or started_evidence.get("provider_id") != str(source.provider_id)
        or started_evidence.get("model_name") != source.model_name
        or started_evidence.get("purpose") != LAYOUT_PURPOSE
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "No same-revision successful layout connection test evidence")
    parameters = deepcopy(source.parameters)
    parameters["max_input_chars"] = MAX_LAYOUT_INPUT_CHARS
    provenance = {
        "kind": CAPACITY_VERSION_KIND, "operation_id": str(body.operation_id), "request": request,
        "source_binding_id": str(source.id), "source_config_version": source.config_version,
        "source_test_event_id": str(tested.id), "source_test_started_event_id": str(started.id),
        "provider_revision_id": str(revision.id), "provider_version": revision.provider_version,
        "validation_basis": "inherited-same-revision-connection-test",
        "old_max_input_chars": body.expected_max_input_chars, "new_max_input_chars": MAX_LAYOUT_INPUT_CHARS,
    }
    latest = await db.scalar(select(func.max(ModelBinding.config_version)).where(
        ModelBinding.purpose == LAYOUT_PURPOSE,
    ))
    clone = ModelBinding(
        purpose=LAYOUT_PURPOSE, provider_id=source.provider_id,
        provider_revision_id=source.provider_revision_id, model_name=source.model_name,
        parameters=parameters, config_version=(latest or 0) + 1,
        status=ModelBindingStatus.ready, is_enabled=True, migration_evidence=provenance,
        created_by=actor.user_id, updated_by=actor.user_id,
    )
    db.add(clone)
    await db.flush()
    await append_audit_event(
        db, entity_type="model_binding", entity_id=clone.id,
        action="model_binding.layout_capacity_cloned", actor=actor,
        changes={"max_input_chars": {"old": body.expected_max_input_chars, "new": MAX_LAYOUT_INPUT_CHARS}},
        evidence=provenance,
    )
    await db.commit()
    await db.refresh(clone)
    return to_binding_response(clone)


async def validate_layout_capacity_activation(db, binding):
    """仅对容量克隆收紧启用：创建后服务商连接改变，不继承旧验证。"""
    provenance = binding.migration_evidence or {}
    if provenance.get("kind") != CAPACITY_VERSION_KIND:
        return
    provider = await db.scalar(select(ModelProvider).where(
        ModelProvider.id == binding.provider_id,
    ).with_for_update().execution_options(populate_existing=True))
    revision = await db.get(ModelProviderRevision, binding.provider_revision_id)
    if (
        provider is None or not provider.is_enabled or revision is None
        or revision.provider_id != provider.id or revision.provider_version != provider.version
        or revision.provider_type != provider.provider_type
        or revision.id != binding.provider_revision_id
        or revision.provider_version != provenance.get("provider_version")
        or revision.api_base_url != provider.api_base_url
        or revision.api_key_ciphertext != provider.api_key_ciphertext
        or revision.headers_ciphertext != provider.headers_ciphertext
        or revision.api_style != provider.api_style
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Capacity-only connection verification is stale")
