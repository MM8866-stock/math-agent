"""大模型调用层统一出口。

公开用法:
    从这里导入大模型客户端、同步客户端、模型角色和异常类型。
"""

from typing import TYPE_CHECKING

from app.llm.client import LlmClient, SyncLlmClient
from app.llm.config import import_split_enabled, resolve_model_config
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

if TYPE_CHECKING:
    from app.llm.execution import (
        DatabaseLlmDiagnosticAdmission,
        DatabaseLlmExecutionAdmission,
        LlmCallContext,
        LlmDiagnosticAdmission,
        LlmExecutor,
        execute_llm,
        execute_llm_async,
        execute_llm_diagnostic,
        execute_llm_sync,
    )


_EXECUTION_EXPORTS = frozenset({
    "LlmExecutor",
    "LlmCallContext",
    "LlmDiagnosticAdmission",
    "DatabaseLlmExecutionAdmission",
    "DatabaseLlmDiagnosticAdmission",
    "execute_llm",
    "execute_llm_async",
    "execute_llm_diagnostic",
    "execute_llm_sync",
})


def __getattr__(name: str):
    """Avoid importing snapshot-dependent execution while schemas initialize."""

    if name in _EXECUTION_EXPORTS:
        from app.llm import execution

        return getattr(execution, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "LlmClient",
    "SyncLlmClient",
    "LlmExecutor",
    "LlmCallContext",
    "LlmDiagnosticAdmission",
    "DatabaseLlmExecutionAdmission",
    "DatabaseLlmDiagnosticAdmission",
    "execute_llm",
    "execute_llm_async",
    "execute_llm_diagnostic",
    "execute_llm_sync",
    "resolve_model_config",
    "import_split_enabled",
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
