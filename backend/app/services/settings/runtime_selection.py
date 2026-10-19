"""短生命周期的用途选择缓存。

该缓存只避免每个新逻辑调用重复读取 ``model_purpose_controls``。它不是
授权缓存：真正发起出站请求前仍必须在主库调用 ``check_admission``。
Redis Pub/Sub 也只是让提交后的进程更快丢弃缓存；消息漏失时，至多两秒的
TTL 会强制重新读取主库。
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from contextvars import copy_context
from typing import Any, Protocol

from app.config import settings
from app.database import SyncSessionLocal
from app.services.settings.purpose_controls import PurposeSelection, resolve_purpose
from app.utils.errors import BusinessError, ErrorCode


logger = logging.getLogger(__name__)
MAX_SELECTION_TTL_SECONDS = 2.0
DEFAULT_DB_DEADLINE_SECONDS = 1.0
INVALIDATION_CHANNEL = "math-agent:model-purpose-invalidation"


class SelectionExecutor(Protocol):
    """用途选择的执行器接口：提交任务并返回选择结果。"""
    def submit(self, fn: Callable[..., PurposeSelection], /, *args: object) -> Any: ...


@dataclass(frozen=True)
class _CachedSelection:
    selection: PurposeSelection
    expires_at: float


def _load_selection_from_database(purpose: str) -> PurposeSelection:
    """Use a short-lived session so an abandoned timed-out caller owns no session."""

    with SyncSessionLocal() as db:
        return resolve_purpose(db, purpose)


class RuntimeSelectionCache:
    """进程内用途选择缓存及可选 Pub/Sub 失效监听器。"""

    def __init__(
        self,
        *,
        loader: Callable[[str], PurposeSelection] = _load_selection_from_database,
        ttl_seconds: float = MAX_SELECTION_TTL_SECONDS,
        db_deadline_seconds: float = DEFAULT_DB_DEADLINE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        executor: SelectionExecutor | None = None,
        redis_factory: Callable[[], Any] | None = None,
        stop_event_factory: Callable[[], Any] = threading.Event,
        channel: str = INVALIDATION_CHANNEL,
    ) -> None:
        if not 0 < ttl_seconds <= MAX_SELECTION_TTL_SECONDS:
            raise ValueError("selection cache TTL must be in (0, 2] seconds")
        if not 0 < db_deadline_seconds <= DEFAULT_DB_DEADLINE_SECONDS:
            raise ValueError("selection DB deadline must be in (0, 1] seconds")
        self._loader = loader
        self._ttl_seconds = ttl_seconds
        self._db_deadline_seconds = db_deadline_seconds
        self._clock = clock
        self._executor = executor or self._new_executor()
        self._owns_executor = executor is None
        self._executor_closed = False
        self._redis_factory = redis_factory
        self._channel = channel
        self._cache: dict[str, _CachedSelection] = {}
        self._lock = threading.Lock()
        self._stop_event = stop_event_factory()
        self._listener_thread: threading.Thread | None = None

    def get_cached_selection(self, purpose: str) -> PurposeSelection:
        """Resolve a current selection, failing closed after at most one DB second.

        ``started_at`` is deliberately captured before scheduling the DB read, so a
        queued or slow query can only shorten (never extend) the maximum stale age.
        """

        now = self._clock()
        with self._lock:
            cached = self._cache.get(purpose)
            if cached is not None and now < cached.expires_at:
                return cached.selection

        started_at = self._clock()
        try:
            self._ensure_executor()
            future = self._executor.submit(copy_context().run, self._loader, purpose)
            selection = future.result(timeout=self._db_deadline_seconds)
        except concurrent.futures.TimeoutError as exc:
            raise BusinessError(
                ErrorCode.CONFIG_UNAVAILABLE,
                "Model purpose configuration is unavailable",
            ) from exc
        except BusinessError:
            raise
        except Exception as exc:
            raise BusinessError(
                ErrorCode.CONFIG_UNAVAILABLE,
                "Model purpose configuration is unavailable",
            ) from exc

        expires_at = started_at + self._ttl_seconds
        # A query slower than TTL is valid for this caller, but must never seed a
        # fresh cache entry after its bounded validity window has already elapsed.
        if self._clock() < expires_at:
            with self._lock:
                self._cache[purpose] = _CachedSelection(selection, expires_at)
        return selection

    def invalidate(self, purpose: str, generation: int | None = None) -> None:
        """Drop an entry; an old generation cannot invalidate a newer cached one."""

        with self._lock:
            cached = self._cache.get(purpose)
            if cached is None:
                return
            if generation is None or cached.selection.generation <= generation:
                self._cache.pop(purpose, None)

    def handle_invalidation_message(self, message: object) -> None:
        """Consume one Redis message. Malformed and stale messages are harmless."""

        if isinstance(message, dict):
            message = message.get("data")
        if isinstance(message, bytes):
            message = message.decode("utf-8", "replace")
        if not isinstance(message, str):
            return
        try:
            payload = json.loads(message)
            purpose = payload["purpose"]
            generation = payload["generation"]
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return
        if not isinstance(purpose, str) or not isinstance(generation, int) or generation < 0:
            return
        self.invalidate(purpose, generation)

    def start(self) -> None:
        """Start best-effort Pub/Sub listening, without making import-time I/O."""

        with self._lock:
            if self._listener_thread is not None:
                return
            self._stop_event.clear()
            self._listener_thread = threading.Thread(
                target=self._listen_for_invalidations,
                name="model-selection-pubsub",
                daemon=True,
            )
            self._listener_thread.start()

    def close(self) -> None:
        """Stop the listener. The DB executor is shut down only at process exit."""

        self._stop_event.set()
        with self._lock:
            listener = self._listener_thread
            self._listener_thread = None
        if listener is not None:
            listener.join(timeout=1.0)
        if self._owns_executor:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor_closed = True

    def publish_invalidation(self, purpose: str, generation: int) -> None:
        """Best-effort broadcast after a committed control-row update.

        Publication failures intentionally do not change the committed result; TTL
        remains the reliable convergence mechanism.
        """

        if not isinstance(generation, int) or generation < 0:
            raise ValueError("generation must be a non-negative integer")
        client = None
        try:
            client = self._new_redis_client()
            client.publish(self._channel, json.dumps({"purpose": purpose, "generation": generation}))
        except Exception:  # noqa: BLE001 - Pub/Sub is not the correctness path.
            logger.warning("model selection invalidation publish failed", exc_info=True)
        finally:
            self._close_client(client)

    def _new_redis_client(self) -> Any:
        if self._redis_factory is not None:
            return self._redis_factory()
        # Import and client construction happen only after an explicit lifecycle
        # start/publish, so importing FastAPI/Celery never opens a Redis connection.
        import redis

        return redis.Redis.from_url(
            settings.REDIS_URL,
            socket_connect_timeout=1.0,
            socket_timeout=1.0,
            health_check_interval=0,
        )

    @staticmethod
    def _new_executor() -> concurrent.futures.ThreadPoolExecutor:
        return concurrent.futures.ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="model-selection-db"
        )

    def _ensure_executor(self) -> None:
        """Permit explicit lifespan close/start cycles in test and reload processes."""

        if self._owns_executor and self._executor_closed:
            with self._lock:
                if self._executor_closed:
                    self._executor = self._new_executor()
                    self._executor_closed = False

    def _listen_for_invalidations(self) -> None:
        client = None
        pubsub = None
        try:
            client = self._new_redis_client()
            pubsub = client.pubsub(ignore_subscribe_messages=True)
            pubsub.subscribe(self._channel)
            while not self._stop_event.is_set():
                message = pubsub.get_message(timeout=0.2)
                if message is not None:
                    self.handle_invalidation_message(message)
        except Exception:  # noqa: BLE001 - lost Pub/Sub must not prevent service start.
            logger.warning("model selection invalidation listener stopped", exc_info=True)
        finally:
            self._close_client(pubsub)
            self._close_client(client)

    @staticmethod
    def _close_client(client: Any) -> None:
        if client is None:
            return
        try:
            client.close()
        except Exception:  # noqa: BLE001 - shutdown must be best effort.
            logger.warning("model selection Redis cleanup failed", exc_info=True)


runtime_selection_cache = RuntimeSelectionCache()


def get_cached_selection(purpose: str) -> PurposeSelection:
    """Process-wide cache facade for new LLM call paths.

    Callers must still call :func:`check_admission` immediately before an actual
    outbound HTTP request; this helper intentionally does not replace admission.
    """

    return runtime_selection_cache.get_cached_selection(purpose)
