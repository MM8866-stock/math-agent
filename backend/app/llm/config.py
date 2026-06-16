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
    return value if value is not None else default


def resolve_model_config(role: str = DEFAULT) -> ModelConfig:
    """Build the ModelConfig for a role from settings."""
    role = (role or DEFAULT).lower()
    prefix = _ROLE_PREFIXES.get(role)

    # Unknown role or the explicit default → shared LLM_* config.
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
        # Role not configured — fall back to the shared default entirely.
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

    # Role has its own endpoint: use its own credentials, fall back only on
    # the non-secret numeric knobs.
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
            f"LLM configuration invalid:\n  " + "\n  ".join(problems)
        )
