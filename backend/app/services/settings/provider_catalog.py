"""部署登记与公网预设目录。读取模板不会连接网络，也不会取得数据库会话。"""

from app.clients.provider_targets import deployment_targets
from app.schemas.model_hub import ModelProviderPresetDto

_PUBLIC_PRESETS = (
    ("siliconflow", "硅基流动", "https://api.siliconflow.cn/v1", ["models", "embedding", "chat"]),
    ("deepseek", "DeepSeek", "https://api.deepseek.com/v1", ["models", "chat"]),
    ("dashscope", "阿里云百炼", "https://dashscope.aliyuncs.com/compatible-mode/v1", ["models", "embedding", "chat"]),
    ("openai", "OpenAI", "https://api.openai.com/v1", ["models", "embedding", "chat"]),
)

# 静态列表只用于发现不可用时的手填辅助，绝不代表模型能力或连接健康。
_PRESET_MODEL_IDS: dict[str, tuple[str, ...]] = {
    "siliconflow": (
        "BAAI/bge-m3",
        "Qwen/Qwen3-Embedding-8B",
        "deepseek-ai/DeepSeek-V3",
    ),
    "deepseek": ("deepseek-chat", "deepseek-reasoner"),
    "dashscope": ("text-embedding-v4", "qwen-plus"),
    "openai": ("text-embedding-3-large", "gpt-4.1"),
}


def list_provider_presets() -> list[ModelProviderPresetDto]:
    """返回公开预设与部署目标合并后的提供方预设列表。"""
    public = [ModelProviderPresetDto(
        id=key, display_name=name, provider_type=key, api_url=url, allowed_operations=operations,
    ) for key, name, url, operations in _PUBLIC_PRESETS]
    local = [ModelProviderPresetDto(
        id=f"target:{target.target_id}", display_name=target.display_name or target.target_id,
        provider_type="openai_compatible", target_id=target.target_id,
        auth_mode=target.auth_mode, allowed_operations=target.allowed_operations,
    ) for target in deployment_targets().values()]
    return public + local


def list_provider_preset_model_ids(provider_type: str) -> list[str]:
    """返回可展示的静态提示，未知服务商明确得到空列表。"""

    return list(_PRESET_MODEL_IDS.get(provider_type, ()))
