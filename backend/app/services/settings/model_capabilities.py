"""连接与输入能力保留版本；模型容量及默认思考参数按调用热读取。"""

from sqlalchemy import select
from app.models import ModelProvider, ModelProviderModel, ModelProviderRevision
from app.utils.errors import BusinessError, ErrorCode

CAPABILITY_FIELDS = (
    "supports_chat",
    "supports_images",
    "supports_reasoning",
    "supports_temperature",
    "context_window",
    "max_output_tokens",
    "thinking_levels",
    "default_thinking_level",
)
RUNTIME_FIELDS = (
    "context_window", "max_output_tokens", "default_thinking_level",
    "thinking_levels", "supports_reasoning",
)


def _runtime_statement(provider_id, model_name, *, configured_only=False):
    statement = select(ModelProviderModel).where(
        ModelProviderModel.provider_id == provider_id,
        ModelProviderModel.model_id == model_name,
    )
    if configured_only:
        statement = statement.where(ModelProviderModel.is_configured.is_(True))
    # 已移除的模型保留容量记录，供沿历史连接版本执行的冻结任务读取；
    # 新任务的能力解析则必须显式限定当前配置，不能拼接旧模型与新端点。
    return statement.execution_options(populate_existing=True)


def _runtime_values(model):
    if model is None:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "模型配置不可用，请在服务商连接中配置该模型")
    return {key: getattr(model, key) for key in RUNTIME_FIELDS}


def runtime_capabilities_sync(db, provider_id, model_name, *, configured_only=False):
    return _runtime_values(db.scalar(
        _runtime_statement(provider_id, model_name, configured_only=configured_only)
    ))


async def runtime_capabilities(db, provider_id, model_name, *, configured_only=False):
    return _runtime_values(await db.scalar(
        _runtime_statement(provider_id, model_name, configured_only=configured_only)
    ))


def model_request_parameters(parameters, capabilities):
    """输出上限只有模型配置一个来源；旧流程预算与旧快照值不参与决策。"""
    limit = capabilities.get("max_output_tokens")
    if type(limit) is not int or limit < 1:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "请配置模型的真实最大输出 tokens")
    return {**parameters, **{key: capabilities[key] for key in RUNTIME_FIELDS if key in capabilities}}


def revision_capabilities(revision, model_name):
    configs = getattr(revision, "model_configs", None) or []
    record = next(
        (
            item
            for item in configs
            if isinstance(item, dict)
            and (item.get("id") or item.get("model_id")) == model_name
        ),
        None,
    )
    if not record:
        return {}
    result = {key: record[key] for key in CAPABILITY_FIELDS if key in record}
    declared = record.get("capabilities")
    if isinstance(declared, dict) and declared.get("supports_json_schema") is True:
        result["supports_json_schema"] = True
    return result


def _merge_capabilities(revision, model_name: str, model):
    return {**revision_capabilities(revision, model_name), **_runtime_values(model)}


def current_capabilities_sync(db, binding):
    provider = db.get(ModelProvider, binding.provider_id)
    if provider is None or not provider.is_enabled:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "模型服务商已停用")
    revision = db.scalar(
        select(ModelProviderRevision).where(
            ModelProviderRevision.provider_id == binding.provider_id,
            ModelProviderRevision.provider_version == provider.version,
        )
    )
    if revision is None or revision.revoked_at is not None:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "模型版本不可用或已吊销")
    model = db.scalar(
        _runtime_statement(binding.provider_id, binding.model_name, configured_only=True)
    )
    return _merge_capabilities(revision, binding.model_name, model)


async def current_capabilities(db, binding):
    provider = await db.get(ModelProvider, binding.provider_id)
    if provider is None or not provider.is_enabled:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "模型服务商已停用")
    revision = await db.scalar(
        select(ModelProviderRevision).where(
            ModelProviderRevision.provider_id == binding.provider_id,
            ModelProviderRevision.provider_version == provider.version,
        )
    )
    if revision is None or revision.revoked_at is not None:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "模型版本不可用或已吊销")
    model = await db.scalar(
        _runtime_statement(binding.provider_id, binding.model_name, configured_only=True)
    )
    return _merge_capabilities(revision, binding.model_name, model)
