"""部署登记与公网预设目录。读取模板不会连接网络，也不会取得数据库会话。"""

from app.clients.provider_targets import deployment_targets
from app.schemas.model_hub import ModelProviderPresetDto

_PUBLIC_PRESETS = (
    ("siliconflow", "硅基流动", "https://api.siliconflow.cn/v1", ["models", "embedding", "chat"]),
    ("deepseek", "DeepSeek", "https://api.deepseek.com/v1", ["models", "chat"]),
    ("dashscope", "阿里云百炼", "https://dashscope.aliyuncs.com/compatible-mode/v1", ["models", "embedding", "chat"]),
    ("openai", "OpenAI", "https://api.openai.com/v1", ["models", "embedding", "chat"]),
)


def list_provider_presets() -> list[ModelProviderPresetDto]:
    public = [ModelProviderPresetDto(
        id=key, display_name=name, provider_type=key, api_url=url, allowed_operations=operations,
    ) for key, name, url, operations in _PUBLIC_PRESETS]
    local = [ModelProviderPresetDto(
        id=f"target:{target.target_id}", display_name=target.display_name or target.target_id,
        provider_type="openai_compatible", target_id=target.target_id,
        auth_mode=target.auth_mode, allowed_operations=target.allowed_operations,
    ) for target in deployment_targets().values()]
    return public + local
