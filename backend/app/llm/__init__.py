"""LLM calling layer: role-based, OpenAI-compatible chat clients.

Public API:
    from app.llm import LlmClient, SyncLlmClient, ANALYZER, AUDITOR
    from app.llm import LlmCallError, LlmNotConfiguredError, LlmResponseError
"""

from app.llm.client import LlmClient, SyncLlmClient
from app.llm.config import resolve_model_config
from app.llm.models import (
    ANALYZER,
    AUDITOR,
    DEFAULT,
    LlmCallError,
    LlmCallMetrics,
    LlmCompletion,
    LlmError,
    LlmNotConfiguredError,
    LlmResponseError,
    Message,
    ModelConfig,
)

__all__ = [
    "LlmClient",
    "SyncLlmClient",
    "resolve_model_config",
    "ModelConfig",
    "LlmCompletion",
    "LlmCallMetrics",
    "Message",
    "DEFAULT",
    "ANALYZER",
    "AUDITOR",
    "LlmError",
    "LlmNotConfiguredError",
    "LlmCallError",
    "LlmResponseError",
]
