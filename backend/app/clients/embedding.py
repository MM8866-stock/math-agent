"""硅基流动题目向量客户端。"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from app.clients.embedding_constants import EMBEDDING_DIMENSION, EMBEDDING_MODEL
from app.clients.embedding_validation import (
    is_degenerate_embedding_vector,
    is_valid_embedding_vector,
)
from app.clients.retry_policy import extract_retry_after_seconds
from app.services.settings.usage_accounting import ModelCallContext
from app.services.settings.model_providers import ModelProviderHttpGateway
from app.utils.errors import BusinessError

logger = logging.getLogger(__name__)

EMBEDDING_ENCODING_FORMAT = "float"
MAX_BATCH_SIZE = 64
RETRY_DELAYS_SECONDS = (1.0, 2.0, 4.0)
_MAX_RETRY_AFTER_SECONDS = 30.0
_DNS_VALIDATION_ERROR_MARKERS = (
    "hostname could not be resolved",
    "did not resolve to an address",
)


class EmbeddingError(RuntimeError):
    """向量请求错误：标记是否可重试，并携带稳定错误码。"""
    def __init__(
        self, message: str, *, retryable: bool, code: str = "EMBEDDING_REQUEST_FAILED"
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.code = code


@dataclass(frozen=True)
class EmbeddingClientConfig:
    """向量客户端配置：接口地址、密钥、token 预算，以及批次、并发、超时与重试上限。"""
    api_url: str
    api_key: str
    max_input_tokens: int
    batch_token_budget: int
    batch_size: int = 16
    max_concurrency: int = 4
    timeout_seconds: float = 30.0
    max_attempts: int = 3
    model_name: str = EMBEDDING_MODEL
    api_path: str = "/embeddings"
    provider_id: uuid.UUID | None = None
    binding_id: uuid.UUID | None = None
    revision_id: uuid.UUID | None = None


class EmbeddingClient:
    """题目向量客户端：按 token 预算分批并发请求，并做生命周期检查、重试与向量校验。"""
    def __init__(
        self,
        *,
        config: EmbeddingClientConfig,
        gateway: ModelProviderHttpGateway,
    ) -> None:
        self._config = config
        self._gateway = gateway

    async def embed(
        self,
        inputs: list[str],
        *,
        cancel_requested: Callable[[], bool] | None = None,
        heartbeat: Callable[[], bool] | None = None,
    ) -> list[list[float]]:
        """把输入文本分批并发向量化；任一分支失败即取消其余任务，成功后按原顺序拼回向量。"""
        self._validate_config()
        batches = self._batches(inputs)
        semaphore = asyncio.Semaphore(self._config.max_concurrency)

        async def request(batch: list[str]) -> list[list[float]]:
            self._check_lifecycle(cancel_requested, heartbeat)
            async with semaphore:
                payload = await self._request_batch(
                    batch,
                    cancel_requested,
                    heartbeat,
                )
            self._check_lifecycle(cancel_requested, heartbeat)
            return _validated_vectors(payload, expected_count=len(batch))

        tasks = [asyncio.create_task(request(batch)) for batch in batches]
        try:
            results = await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return [vector for result in results for vector in result]

    def _validate_config(self) -> None:
        # 模型名不再锁定为常量：同维度换模型由重建流程保证一致性，
        # 返回向量的维度仍由 _validated_vectors 按常量校验。
        if not self._config.model_name.strip():
            raise EmbeddingError("embedding model name is not configured", retryable=False)
        if not self._config.api_key.strip():
            raise EmbeddingError("embedding API key is not configured", retryable=False)
        if self._config.max_input_tokens <= 0 or self._config.batch_token_budget <= 0:
            raise EmbeddingError(
                "embedding token limits must be positive", retryable=False
            )
        if not 1 <= self._config.batch_size <= MAX_BATCH_SIZE:
            raise EmbeddingError("embedding batch size is invalid", retryable=False)
        if not 1 <= self._config.max_concurrency <= 8:
            raise EmbeddingError("embedding concurrency is invalid", retryable=False)
        if self._config.timeout_seconds <= 0:
            raise EmbeddingError("embedding timeout is invalid", retryable=False)
        if not 1 <= self._config.max_attempts <= 5:
            raise EmbeddingError("embedding attempts are invalid", retryable=False)

    def _batches(self, inputs: list[str]) -> list[list[str]]:
        if not inputs:
            raise EmbeddingError("embedding input is empty", retryable=False)
        batches: list[list[str]] = []
        batch: list[str] = []
        batch_tokens = 0
        for input_text in inputs:
            if not isinstance(input_text, str) or not input_text.strip():
                raise EmbeddingError("embedding input is empty", retryable=False)
            tokens = _estimated_tokens(input_text)
            if tokens > self._config.max_input_tokens:
                raise EmbeddingError("embedding input is too long", retryable=False)
            if batch and (
                len(batch) >= self._config.batch_size
                or batch_tokens + tokens > self._config.batch_token_budget
            ):
                batches.append(batch)
                batch = []
                batch_tokens = 0
            if tokens > self._config.batch_token_budget:
                raise EmbeddingError(
                    "embedding input exceeds batch token budget", retryable=False
                )
            batch.append(input_text)
            batch_tokens += tokens
        if batch:
            batches.append(batch)
        return batches

    async def _request_batch(
        self,
        inputs: list[str],
        cancel_requested: Callable[[], bool] | None,
        heartbeat: Callable[[], bool] | None,
    ) -> Any:
        context = ModelCallContext(purpose="question_embedding", role="question_embedding",
                                   provider_id=self._config.provider_id, binding_id=self._config.binding_id,
                                   revision_id=self._config.revision_id)
        last_error: EmbeddingError | None = None
        for attempt in range(self._config.max_attempts):
            self._check_lifecycle(cancel_requested, heartbeat)
            try:
                return await _await_with_lifecycle_checks(
                    self._gateway.embed(
                        api_url=self._config.api_url,
                        api_key=self._config.api_key,
                        model=self._config.model_name,
                        input_texts=inputs, context=context,
                        dimensions=EMBEDDING_DIMENSION,
                        encoding_format=EMBEDDING_ENCODING_FORMAT,
                        api_path=self._config.api_path,
                        timeout_seconds=self._config.timeout_seconds,
                    ),
                    cancel_requested,
                    heartbeat,
                )
            except EmbeddingError:
                raise
            except Exception as exc:
                last_error = _request_error(exc)
                logger.warning(
                    "embedding batch attempt %d/%d failed: %s (retryable=%s)",
                    attempt + 1,
                    self._config.max_attempts,
                    type(exc).__name__,
                    last_error.retryable,
                )
                if not last_error.retryable or attempt == self._config.max_attempts - 1:
                    raise last_error from exc
                await asyncio.sleep(_retry_delay(attempt, exc))
        assert last_error is not None
        raise last_error

    @staticmethod
    def _check_lifecycle(
        cancel_requested: Callable[[], bool] | None,
        heartbeat: Callable[[], bool] | None,
    ) -> None:
        if cancel_requested is not None and cancel_requested():
            raise EmbeddingError(
                "embedding request cancelled",
                retryable=False,
                code="EMBEDDING_CANCELLED",
            )
        if heartbeat is not None and not heartbeat():
            if cancel_requested is not None and cancel_requested():
                raise EmbeddingError(
                    "embedding request cancelled",
                    retryable=False,
                    code="EMBEDDING_CANCELLED",
                )
            raise EmbeddingError(
                "embedding attempt is stale",
                retryable=False,
                code="EMBEDDING_ATTEMPT_STALE",
            )


async def _await_with_lifecycle_checks(
    request: Any,
    cancel_requested: Callable[[], bool] | None,
    heartbeat: Callable[[], bool] | None,
) -> Any:
    task = asyncio.create_task(request)
    try:
        while not task.done():
            done, _pending = await asyncio.wait({task}, timeout=1.0)
            if task in done:
                break
            EmbeddingClient._check_lifecycle(cancel_requested, heartbeat)
        return await task
    except BaseException:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        raise


def _estimated_tokens(input_text: str) -> int:
    """字节数是 tokenizer token 数的保守上界，避免批量预算被低估。"""

    return len(input_text.encode("utf-8"))


def _retry_delay(attempt: int, error: Exception | None = None) -> float:
    if isinstance(error, httpx.HTTPStatusError):
        retry_after = extract_retry_after_seconds(error)
        if retry_after is not None:
            return min(retry_after, _MAX_RETRY_AFTER_SECONDS)
    if attempt < len(RETRY_DELAYS_SECONDS):
        return RETRY_DELAYS_SECONDS[attempt]
    return RETRY_DELAYS_SECONDS[-1] * (2 ** (attempt - len(RETRY_DELAYS_SECONDS) + 1))


def _is_transient_dns_validation_error(error: BusinessError) -> bool:
    if isinstance(error.__cause__, OSError):
        return True
    lowered = str(error).lower()
    return any(marker in lowered for marker in _DNS_VALIDATION_ERROR_MARKERS)


def _request_error(error: Exception) -> EmbeddingError:
    if isinstance(error, httpx.HTTPStatusError):
        status_code = error.response.status_code
        retryable = status_code in {408, 425, 429} or status_code >= 500
        return EmbeddingError(f"embedding HTTP {status_code}", retryable=retryable)
    if isinstance(
        error,
        (
            httpx.NetworkError,
            httpx.TimeoutException,
            httpx.ProtocolError,
            httpx.ProxyError,
            TimeoutError,
            OSError,
            json.JSONDecodeError,
        ),
    ):
        return EmbeddingError("embedding network request failed", retryable=True)
    if isinstance(error, BusinessError) and _is_transient_dns_validation_error(error):
        return EmbeddingError("embedding DNS resolution failed", retryable=True)
    return EmbeddingError("embedding request failed", retryable=False)


def _validated_vectors(payload: Any, *, expected_count: int) -> list[list[float]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise EmbeddingError("invalid embedding response", retryable=False)
    data = payload["data"]
    if len(data) != expected_count:
        raise EmbeddingError("invalid embedding response", retryable=False)
    vectors: list[list[float]] = []
    for expected_index, item in enumerate(data):
        if not isinstance(item, dict) or item.get("index") != expected_index:
            raise EmbeddingError("invalid embedding response", retryable=False)
        raw_vector = item.get("embedding")
        if not isinstance(raw_vector, list) or len(raw_vector) != EMBEDDING_DIMENSION:
            raise EmbeddingError("invalid embedding response", retryable=False)
        if not is_valid_embedding_vector(raw_vector, dimension=EMBEDDING_DIMENSION):
            if is_degenerate_embedding_vector(
                raw_vector,
                dimension=EMBEDDING_DIMENSION,
            ):
                raise EmbeddingError(
                    "embedding vector norm is too small",
                    retryable=False,
                )
            raise EmbeddingError("invalid embedding response", retryable=False)
        vector = [float(value) for value in raw_vector]
        vectors.append(vector)
    return vectors
