"""Resolve a named model role into a concrete ModelConfig.

Fallback rule (important for configuration):
  - If a role defines its own ``LLM_<ROLE>_API_URL``, the whole role uses its
    own credentials/model. It never borrows the default API key, so the
    analyzer's deepseek key is never sent to the auditor's local proxy.
  - If the role has no API_URL, it falls back entirely to the shared
    ``LLM_*`` settings. This lets a single-model setup work with zero
    role-specific config — every role just uses LLM_API_URL.

Numeric overrides use None as "unset" so an explicit 0 (e.g. temperature=0.0)
is not mistaken for "fall back to default".
"""

from __future__ import annotations

from app.config import settings
from app.llm.models import ANALYZER, AUDITOR, DEFAULT, ModelConfig

_ROLE_PREFIXES = {
    ANALYZER: "LLM_ANALYZER_",
    AUDITOR: "LLM_AUDITOR_",
}


def _coalesce(value, default):
    # 数值配置允许 0 作为有效值，只有 None 才回退到默认配置。
    return value if value is not None else default


def resolve_model_config(role: str = DEFAULT) -> ModelConfig:
    """Build the ModelConfig for a role from settings."""
    role = (role or DEFAULT).lower()
    prefix = _ROLE_PREFIXES.get(role)

    # 未知角色或 default 角色统一使用共享 LLM_* 配置。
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

    # 角色有独立 endpoint 时，密钥也必须来自该角色；只允许非敏感数值参数回退。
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
    """Cheap sanity checks for common .env mistakes. Raises on invalid config."""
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
