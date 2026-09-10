"""把模型角色解析为实际调用配置。

回退规则:
    角色如果配置了自己的调用地址，就必须使用自己的密钥和模型配置，
    不借用默认密钥，避免把 analyzer 的密钥发给 auditor 的本地代理。
    角色如果没有配置调用地址，就整体回退到共享配置。

数值配置用 None 表示未设置，因此显式配置 0 不会被误判为需要回退。
"""

from __future__ import annotations

from app.config import settings
from app.llm.models import ANALYZER, AUDITOR, DEFAULT, ModelConfig

_ROLE_PREFIXES = {
    ANALYZER: "LLM_ANALYZER_",
    AUDITOR: "LLM_AUDITOR_",
}

# 导入切题开关的新旧配置名。保留旧名读取能力，避免升级时静默改变已有部署。
IMPORT_SPLIT_SETTING = "LLM_IMPORT_SPLIT_ENABLED"
LEGACY_IMPORT_SPLIT_SETTING = "LLM_SPLIT_ROUTER_ENABLED"


def import_split_enabled() -> bool:
    """返回导入切题是否允许调用 LLM。

    新配置是默认关闭的 canonical 入口；仅当新配置未被显式提供时，才读取
    已弃用的 ``LLM_SPLIT_ROUTER_ENABLED``，以兼容旧环境变量。
    """

    new_value = getattr(settings, IMPORT_SPLIT_SETTING, False)
    # pydantic-settings 记录了由环境变量显式提供的字段，不能让旧开关覆盖它。
    explicitly_set = IMPORT_SPLIT_SETTING in getattr(
        settings, "model_fields_set", set()
    )
    if explicitly_set:
        return bool(new_value)
    return bool(getattr(settings, LEGACY_IMPORT_SPLIT_SETTING, False))


def _coalesce(value, default):
    """返回角色配置值或默认值。

    参数:
        value: 角色专属配置值；None 表示未配置。
        default: 共享 LLM 配置中的默认值。

    返回:
        value 不为 None 时返回 value，否则返回 default。
    """

    # 数值配置允许 0 作为有效值，只有 None 才回退到默认配置。
    return value if value is not None else default


def resolve_model_config(role: str = DEFAULT) -> ModelConfig:
    """从系统配置中解析指定模型角色。

    参数:
        role: 模型角色名称；为空时使用默认角色。

    返回:
        可供大模型客户端直接使用的模型配置。
    """
    role = (role or DEFAULT).lower()
    prefix = _ROLE_PREFIXES.get(role)

    # 未知角色或默认角色统一使用共享大模型配置。
    if prefix is None:
        return ModelConfig(
            role=role,
            api_url=settings.LLM_API_URL,
            api_key=settings.LLM_API_KEY,
            model=settings.LLM_MODEL,
            temperature=settings.LLM_TEMPERATURE,
            max_tokens=settings.LLM_MAX_TOKENS,
            timeout=settings.LLM_TIMEOUT,
            max_attempts=settings.LLM_MAX_ATTEMPTS,
        )

    role_url = getattr(settings, f"{prefix}API_URL", "") or ""
    if not role_url:
        # 角色未单独配置时整体回退到共享配置，避免混用某个角色的密钥。
        return ModelConfig(
            role=role,
            api_url=settings.LLM_API_URL,
            api_key=settings.LLM_API_KEY,
            model=settings.LLM_MODEL,
            temperature=settings.LLM_TEMPERATURE,
            max_tokens=settings.LLM_MAX_TOKENS,
            timeout=settings.LLM_TIMEOUT,
            max_attempts=settings.LLM_MAX_ATTEMPTS,
        )

    # 角色有独立地址时，密钥也必须来自该角色；只允许非敏感数值参数回退。
    return ModelConfig(
        role=role,
        api_url=role_url,
        api_key=getattr(settings, f"{prefix}API_KEY", "") or "",
        model=getattr(settings, f"{prefix}MODEL", "") or settings.LLM_MODEL,
        temperature=_coalesce(
            getattr(settings, f"{prefix}TEMPERATURE", None), settings.LLM_TEMPERATURE
        ),
        max_tokens=_coalesce(
            getattr(settings, f"{prefix}MAX_TOKENS", None), settings.LLM_MAX_TOKENS
        ),
        timeout=_coalesce(
            getattr(settings, f"{prefix}TIMEOUT", None), settings.LLM_TIMEOUT
        ),
        max_attempts=_coalesce(
            getattr(settings, f"{prefix}MAX_ATTEMPTS", None), settings.LLM_MAX_ATTEMPTS
        ),
    )


def validate_model_config(config: ModelConfig) -> None:
    """校验常见的大模型配置错误。

    参数:
        config: 待校验的模型配置。

    异常:
        ValueError: 地址和密钥疑似写反，或地址不是完整补全接口。
    """

    # 启动后首次调用就拦截 URL/key 写反这类配置错误，避免真实请求把密钥发到错误位置。
    problems: list[str] = []
    if config.api_url.startswith("sk-") or config.api_url.startswith("agt_"):
        problems.append(
            f"{config.role}: API_URL looks like an API key — url/key likely swapped"
        )
    if config.api_key.startswith(("http://", "https://")):
        problems.append(
            f"{config.role}: API_KEY looks like a URL — url/key likely swapped"
        )
    if config.api_url and "/chat/completions" not in config.api_url:
        problems.append(
            f"{config.role}: API_URL has no /chat/completions path — the client "
            f"posts to it as-is, you probably want the full endpoint"
        )
    if problems:
        raise ValueError(
            "LLM configuration invalid:\n  " + "\n  ".join(problems)
        )
