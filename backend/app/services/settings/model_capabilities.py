"""模型能力只来自不可变 provider revision；不混入流程预算。"""

from sqlalchemy import select
from app.models import ModelProvider, ModelProviderRevision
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
    return (
        {key: record[key] for key in CAPABILITY_FIELDS if key in record}
        if record
        else {}
    )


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
    return revision_capabilities(revision, binding.model_name)


def check_output_budget(parameters, capabilities):
    limit = capabilities.get("max_output_tokens")
    if isinstance(limit, int) and parameters["max_output_tokens"] > limit:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "流程输出预算超过所选模型能力，请显式修改流程设置或选择兼容模型",
        )
