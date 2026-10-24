"""Celery-backed, resumable ZJW URL discovery tasks."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from copy import deepcopy
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import random
import uuid

import httpx
from celery.signals import worker_ready
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import ImportBatch, ImportBatchDiscoveryStatus, ImportBatchExecutionStatus, ImportBatchItem, ImportBatchItemStatus
from app.services.audit import append_audit_event
from app.services.imports.manifest_reservations import release_unexecuted_cancelled_discovery_items
from app.services.settings.binding_references import lock_owner_configuration, release_owner_reference
from app.services.imports.submission import (
    ZjwBatchPolicy,
    persist_zjw_discovered_papers,
    restore_zjw_batch_policy,
)
from app.services.imports.zjw_discovery import (
    ClassifiedInput,
    DiscoveredPaper,
    FetchHtml,
    classify_submitted_urls,
)
from app.services.zjw.collector import (
    CollectorFetchError,
    SafeHtmlFetcher,
    UnsafeRedirect,
    parse_list_page,
)
from app.services.zjw.restrictions import RESTRICTED_STATUS_REASONS
from app.services.zjw.url_rules import extract_source_external_id
from app.services.imports.worker_leases import restore_import_trace
from app.utils.tracing import normalize_trace_id, trace_context
from app.tasks.celery_app import celery_app


logger = logging.getLogger(__name__)
ACTIVE_STATUSES = (
    ImportBatchDiscoveryStatus.pending,
    ImportBatchDiscoveryStatus.running,
    ImportBatchDiscoveryStatus.paused,
)
TERMINAL_STATUSES = (
    ImportBatchDiscoveryStatus.completed,
    ImportBatchDiscoveryStatus.failed,
    ImportBatchDiscoveryStatus.cancelled,
)
LEASE_SECONDS = 120


@dataclass(frozen=True)
class WorkerBatch:
    """一次采集执行拿到的输入、检查点和运行令牌。"""
    input_payload: dict
    checkpoint: dict
    run_token: uuid.UUID
    trace_id: str | None = None


class ZjwDiscoveryDispatcher:
    """发现任务必须等接口事务提交后再入队。"""

    async def dispatch(self, batch_id: uuid.UUID) -> str:
        """把组卷网批次发现送进 Celery，返回任务 id。"""
        result = discover_zjw_batch_task.delay(str(batch_id))
        return str(result.id)


def get_zjw_discovery_dispatcher() -> ZjwDiscoveryDispatcher:
    """返回当前进程使用的发现任务派发器。"""
    return ZjwDiscoveryDispatcher()


async def reconcile_discovery_batches(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    dispatcher: ZjwDiscoveryDispatcher,
) -> None:
    """收尾未领取/租约过期的取消请求，再恢复和派发未取消的待发现批次。"""
    now = datetime.now(timezone.utc)
    async with session_factory() as session, session.begin():
        cancelled_ids = list(
            await session.scalars(
                update(ImportBatch)
                .where(
                    ImportBatch.source == "zjw",
                    ImportBatch.cancel_requested.is_(True),
                    or_(
                        ImportBatch.discovery_status == ImportBatchDiscoveryStatus.pending,
                        (
                            ImportBatch.discovery_status == ImportBatchDiscoveryStatus.running
                        ) & (ImportBatch.discovery_lease_expires_at < now),
                    ),
                )
                .values(
                    discovery_status=ImportBatchDiscoveryStatus.cancelled,
                    discovery_run_token=None,
                    discovery_lease_expires_at=None,
                    error_summary={"reason": "cancel_requested"},
                    updated_at=now,
                    version=ImportBatch.version + 1,
                )
                .returning(ImportBatch.id)
            )
        )
        for batch_id in cancelled_ids:
            # The conditional UPDATE owns the batch lock and fences the old token
            # before release; running batches with a renewed/NULL lease never match.
            await session.run_sync(
                lambda db: release_unexecuted_cancelled_discovery_items(db, batch_id)
            )
            batch = await session.get(ImportBatch, batch_id)
            trace_id = await session.run_sync(lambda db: restore_import_trace(db, batch))
            with trace_context(trace_id):
                await append_audit_event(
                    session,
                    entity_type="import_batch",
                    entity_id=batch_id,
                    action="import.zjw_discovery_cancelled",
                    actor=None,
                    reason="cancel_requested",
                    evidence={"recovery": "unclaimed_or_expired_cancel_request"},
                )
        expired_ids = list(
            await session.scalars(
                update(ImportBatch)
                .where(
                    ImportBatch.discovery_status == ImportBatchDiscoveryStatus.running,
                    ImportBatch.discovery_lease_expires_at < now,
                    ImportBatch.cancel_requested.is_(False),
                )
                .values(
                    discovery_status=ImportBatchDiscoveryStatus.pending,
                    discovery_run_token=None,
                    discovery_lease_expires_at=None,
                    version=ImportBatch.version + 1,
                )
                .returning(ImportBatch.id)
            )
        )
        for batch_id in expired_ids:
            batch = await session.get(ImportBatch, batch_id)
            trace_id = await session.run_sync(lambda db: restore_import_trace(db, batch))
            with trace_context(trace_id):
                await append_audit_event(
                    session,
                    entity_type="import_batch",
                    entity_id=batch_id,
                    action="import.zjw_dispatch_recovered",
                    actor=None,
                    reason="discovery_lease_expired",
                )
        pending = list(
            await session.scalars(
                select(ImportBatch).where(
                    ImportBatch.discovery_status == ImportBatchDiscoveryStatus.pending,
                    ImportBatch.cancel_requested.is_(False),
                )
            )
        )
        ready = []
        for batch in pending:
            trace_id = await session.run_sync(lambda db: restore_import_trace(db, batch))
            ready.append((batch.id, trace_id))
    for batch_id, trace_id in ready:
        with trace_context(trace_id):
            try:
                await dispatcher.dispatch(batch_id)
                async with session_factory() as session, session.begin():
                    await append_audit_event(
                        session,
                        entity_type="import_batch",
                        entity_id=batch_id,
                        action="import.zjw_dispatch_recovered",
                        actor=None,
                        reason="pending_outbox_reconciled",
                    )
            except Exception:
                async with session_factory() as session, session.begin():
                    await append_audit_event(
                        session,
                        entity_type="import_batch",
                        entity_id=batch_id,
                        action="import.zjw_dispatch_failed",
                        actor=None,
                        evidence={"retryable": True},
                    )


@celery_app.task(bind=True, name="app.tasks.discover_zjw_batch")
def discover_zjw_batch_task(self, batch_id: str) -> None:
    """Celery wrapper around the async short-transaction worker."""

    async def run() -> None:
        engine = create_async_engine(settings.DATABASE_URL_ASYNC, poolclass=NullPool)
        session_factory = async_sessionmaker(
            bind=engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        try:
            await run_zjw_discovery_worker(
                uuid.UUID(batch_id),
                fetch=SafeHtmlFetcher(),
                session_factory=session_factory,
            )
        finally:
            await engine.dispose()

    asyncio.run(run())


@celery_app.task(name="app.tasks.reconcile_discovery_batches")
def reconcile_discovery_batches_task() -> None:
    """Celery 任务：对账全部发现批次并重新派发未完成的批次。"""
    async def run() -> None:
        engine = create_async_engine(settings.DATABASE_URL_ASYNC, poolclass=NullPool)
        factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
        try:
            await reconcile_discovery_batches(
                session_factory=factory,
                dispatcher=ZjwDiscoveryDispatcher(),
            )
        finally:
            await engine.dispose()

    asyncio.run(run())


@worker_ready.connect
def _reconcile_on_worker_ready(**kwargs) -> None:
    reconcile_discovery_batches_task.delay()


async def run_zjw_discovery_worker(
    batch_id: uuid.UUID,
    *,
    fetch: FetchHtml,
    session_factory: async_sessionmaker[AsyncSession],
    sleeper: Callable[[float], Awaitable[None] | None] = asyncio.sleep,
    random_wait: Callable[[], float] | None = None,
    dispatch: Callable[[tuple[uuid.UUID, ...]], None] | None = None,
) -> None:
    """Discover one batch with a fresh transaction for every control/page update."""

    del dispatch  # Legacy test/caller hook retained; discovery never dispatches recognition.

    with ExitStack() as trace_stack:
        trace_stack.enter_context(trace_context(batch_id.hex))
        try:
            # Read DB authority even when admission fails (cancelled/already running).
            # A legacy NULL only receives a value inside the original claim/update
            # transaction below, never through this preliminary read.
            async with session_factory() as session:
                persisted_trace = await session.scalar(
                    select(ImportBatch.trace_id).where(ImportBatch.id == batch_id)
                )
            trace_stack.enter_context(trace_context(normalize_trace_id(persisted_trace) or batch_id.hex))
            claimed = await claim_discovery_batch(batch_id, session_factory)
            if claimed is None:
                return
            trace_stack.enter_context(trace_context(claimed.trace_id or batch_id.hex))
            classified = classify_submitted_urls(claimed.input_payload["urls"])
            direct_papers = _direct_papers(classified)
            list_urls = [
                item.canonical_url
                for item in classified
                if item.category == "list" and item.canonical_url
            ]
            normalized_subject = str(
                claimed.input_payload.get("normalized_subject")
                or str(claimed.input_payload.get("subject") or "math").strip()
                or "math"
            )
            # 从不可变快照恢复策略；历史批次保留冻结预算，新批次可无限自然翻页。
            policy = restore_zjw_batch_policy(claimed.input_payload)
            checkpoint = _normalize_checkpoint(claimed.checkpoint, list_urls)

            if not direct_papers and not list_urls:
                await _mark_terminal(
                    batch_id,
                    ImportBatchDiscoveryStatus.failed,
                    "no_valid_urls",
                    session_factory,
                    run_token=claimed.run_token,
                    checkpoint=checkpoint,
                    audit_action="import.zjw_discovery_failed",
                )
                return

            if direct_papers:
                continued, _created_item_ids = await _persist_detail_batch(
                    batch_id,
                    direct_papers,
                    normalized_subject,
                    checkpoint,
                    session_factory,
                    claimed.run_token,
                    policy,
                )
                if not continued:
                    return

            wait_seconds = random_wait or (
                lambda: random.uniform(
                    float(policy.request_interval_min_seconds),
                    float(policy.request_interval_max_seconds),
                )
            )
            while checkpoint.get("next_url"):
                if not await _continue_or_cancel(batch_id, session_factory, claimed.run_token):
                    return
                if checkpoint.get("has_fetched"):
                    await _resolve(sleeper(wait_seconds()))
                    if not await _continue_or_cancel(batch_id, session_factory, claimed.run_token):
                        return

                current_url = str(checkpoint["next_url"])
                if current_url in checkpoint["visited_page_urls"]:
                    await _mark_terminal(
                        batch_id,
                        ImportBatchDiscoveryStatus.paused,
                        "page_url_cycle",
                        session_factory,
                        run_token=claimed.run_token,
                        checkpoint=checkpoint,
                        audit_action="import.zjw_discovery_paused",
                    )
                    return
                snapshot = await _read_batch(batch_id, session_factory, claimed.run_token)
                if snapshot is None or snapshot.discovery_status in TERMINAL_STATUSES:
                    return
                if policy.max_pages is not None and snapshot.pages_scanned >= policy.max_pages:
                    await _mark_terminal(
                        batch_id,
                        ImportBatchDiscoveryStatus.paused,
                        "page_limit_reached",
                        session_factory,
                        run_token=claimed.run_token,
                        checkpoint=checkpoint,
                        audit_action="import.zjw_discovery_paused",
                    )
                    return

                try:
                    fetched = await fetch(current_url)
                except httpx.HTTPStatusError as exc:
                    reason = _http_pause_reason(exc.response.status_code)
                    if reason:
                        checkpoint["has_fetched"] = True
                        await _pause_restricted(
                            batch_id,
                            reason,
                            checkpoint,
                            session_factory,
                            run_token=claimed.run_token,
                        )
                    else:
                        await _mark_terminal(
                            batch_id,
                            ImportBatchDiscoveryStatus.failed,
                            "fetch_failed",
                            session_factory,
                            run_token=claimed.run_token,
                            checkpoint=checkpoint,
                            audit_action="import.zjw_discovery_failed",
                        )
                    return
                except httpx.TimeoutException:
                    await _mark_terminal(
                        batch_id,
                        ImportBatchDiscoveryStatus.failed,
                        "fetch_timeout",
                        session_factory,
                        run_token=claimed.run_token,
                        checkpoint=checkpoint,
                        audit_action="import.zjw_discovery_failed",
                    )
                    return
                except (CollectorFetchError, httpx.HTTPError):
                    await _mark_terminal(
                        batch_id,
                        ImportBatchDiscoveryStatus.failed,
                        "fetch_failed",
                        session_factory,
                        run_token=claimed.run_token,
                        checkpoint=checkpoint,
                        audit_action="import.zjw_discovery_failed",
                    )
                    return

                try:
                    parsed = parse_list_page(fetched.html, fetched.url)
                except UnsafeRedirect:
                    await _mark_terminal(
                        batch_id,
                        ImportBatchDiscoveryStatus.failed,
                        "unsafe_redirect_or_next_link",
                        session_factory,
                        run_token=claimed.run_token,
                        checkpoint=checkpoint,
                        audit_action="import.zjw_discovery_failed",
                    )
                    return

                outcome, next_checkpoint, _page_item_ids = await _persist_page(
                    batch_id,
                    current_url=current_url,
                    parsed=parsed,
                    list_urls=list_urls,
                    checkpoint=checkpoint,
                    normalized_subject=normalized_subject,
                    auto_paginate=bool(claimed.input_payload.get("auto_paginate", True)),
                    session_factory=session_factory,
                    run_token=claimed.run_token,
                    policy=policy,
                )
                checkpoint = next_checkpoint
                if outcome != "continue":
                    return

            await _mark_terminal(
                batch_id,
                ImportBatchDiscoveryStatus.completed,
                None,
                session_factory,
                run_token=claimed.run_token,
                checkpoint=None,
            )
        except Exception as exc:
            logger.error("ZJW discovery worker failed for batch %s (%s)", batch_id, type(exc).__name__)
            await _mark_terminal(
                batch_id,
                ImportBatchDiscoveryStatus.failed,
                "worker_exception",
                session_factory,
                run_token=claimed.run_token if 'claimed' in locals() and claimed else uuid.UUID(int=0),
                checkpoint=None,
                audit_action="import.zjw_discovery_failed",
            )
        finally:
            # Release only the discovery owner's reference, after its final state
            # commits; child references (including retryable failures) remain intact.
            async with session_factory() as session, session.begin():
                await session.run_sync(lambda db: lock_owner_configuration(db, owner_type="import_batch", owner_id=batch_id))
                batch = await session.get(ImportBatch, batch_id, with_for_update=True)
                if batch is not None and batch.discovery_status in TERMINAL_STATUSES:
                    authority = await session.run_sync(lambda db: restore_import_trace(db, batch))
                    with trace_context(authority):
                        await session.run_sync(lambda db: release_owner_reference(db,
                            owner_type="import_batch", owner_id=batch_id, reason="discovery_finished"))


async def claim_discovery_batch(
    batch_id: uuid.UUID,
    session_factory: async_sessionmaker[AsyncSession],
) -> WorkerBatch | None:
    """抢占待发现或租约已过期的批次。抢不到时返回 None。"""
    now = datetime.now(timezone.utc)
    token = uuid.uuid4()
    lease = now + timedelta(seconds=LEASE_SECONDS)
    async with session_factory() as session, session.begin():
        row = (
            await session.execute(
                update(ImportBatch)
                .where(
                    ImportBatch.id == batch_id,
                    ImportBatch.cancel_requested.is_(False),
                    or_(
                        ImportBatch.discovery_status == ImportBatchDiscoveryStatus.pending,
                        (
                            ImportBatch.discovery_status == ImportBatchDiscoveryStatus.running
                        )
                        & (ImportBatch.discovery_lease_expires_at < now),
                    ),
                )
                .values(
                    discovery_status=ImportBatchDiscoveryStatus.running,
                    discovery_run_token=token,
                    discovery_lease_expires_at=lease,
                    version=ImportBatch.version + 1,
                )
                .returning(ImportBatch.input_payload, ImportBatch.error_summary)
            )
        ).one_or_none()
        if row is None:
            return None
        batch = await session.get(ImportBatch, batch_id)
        trace_id = await session.run_sync(lambda db: restore_import_trace(db, batch))
        checkpoint = (row.error_summary or {}).get("checkpoint") or {}
        return WorkerBatch(dict(row.input_payload), dict(checkpoint), token, trace_id)


async def _read_batch(
    batch_id: uuid.UUID,
    session_factory: async_sessionmaker[AsyncSession],
    run_token: uuid.UUID,
) -> ImportBatch | None:
    async with session_factory() as session:
        return await session.scalar(
            select(ImportBatch).where(
                ImportBatch.id == batch_id,
                ImportBatch.discovery_run_token == run_token,
            )
        )


async def _continue_or_cancel(
    batch_id: uuid.UUID,
    session_factory: async_sessionmaker[AsyncSession],
    run_token: uuid.UUID,
) -> bool:
    async with session_factory() as session:
        row = (
            await session.execute(
                select(
                    ImportBatch.cancel_requested,
                    ImportBatch.discovery_status,
                ).where(
                    ImportBatch.id == batch_id,
                    ImportBatch.discovery_run_token == run_token,
                )
            )
        ).one_or_none()
    if row is None or row.discovery_status in TERMINAL_STATUSES:
        return False
    if not row.cancel_requested:
        return row.discovery_status is ImportBatchDiscoveryStatus.running
    await _mark_terminal(
        batch_id,
        ImportBatchDiscoveryStatus.cancelled,
        "cancel_requested",
        session_factory,
        run_token=run_token,
        checkpoint=None,
        audit_action="import.zjw_discovery_cancelled",
    )
    return False


async def _persist_detail_batch(
    batch_id: uuid.UUID,
    papers: Sequence[DiscoveredPaper],
    normalized_subject: str,
    checkpoint: dict,
    session_factory: async_sessionmaker[AsyncSession],
    run_token: uuid.UUID,
    policy: ZjwBatchPolicy,
) -> tuple[bool, tuple[uuid.UUID, ...]]:
    async with session_factory() as session, session.begin():
        await session.run_sync(lambda db: lock_owner_configuration(db, owner_type="import_batch",
            owner_id=batch_id, extra_purposes=["question_embedding"]))
        batch = await session.scalar(
            select(ImportBatch).where(
                ImportBatch.id == batch_id,
                ImportBatch.discovery_run_token == run_token,
            ).with_for_update()
        )
        if batch is None or batch.discovery_status is not ImportBatchDiscoveryStatus.running:
            return False, ()
        if batch.cancel_requested:
            batch.discovery_status = ImportBatchDiscoveryStatus.cancelled
            batch.discovery_run_token = None
            batch.discovery_lease_expires_at = None
            batch.error_summary = {"reason": "cancel_requested"}
            await session.run_sync(
                lambda db: release_unexecuted_cancelled_discovery_items(db, batch_id)
            )
            return False, ()
        # 旧批次仍按冻结的新卷预算计；新批次不传预算。
        remaining = None if policy.max_new_papers is None else max(0, policy.max_new_papers - batch.created_count)
        unrecorded = await _unrecorded_papers(session, batch_id, papers)
        summary = await persist_zjw_discovered_papers(
            session,
            batch_id=batch_id,
            papers=unrecorded,
            normalized_subject=normalized_subject,
            identity=None,
            max_new_papers=remaining,
            source_request_policy=policy.payload_source_request_policy(),
        )
        batch.discovered_count += summary.created_count + summary.skipped_count
        batch.created_count += summary.created_count
        batch.duplicate_skipped_count += summary.skipped_count
        batch.error_summary = {"checkpoint": checkpoint}
        batch.discovery_lease_expires_at = datetime.now(timezone.utc) + timedelta(seconds=LEASE_SECONDS)
        if policy.max_new_papers is not None and batch.created_count >= policy.max_new_papers:
            batch.discovery_status = ImportBatchDiscoveryStatus.paused
            batch.error_summary = {"reason": "new_paper_limit_reached", "checkpoint": checkpoint}
            await _audit_pause(session, batch_id, "new_paper_limit_reached", batch)
            return False, summary.created_item_ids
        return True, summary.created_item_ids


async def _persist_page(
    batch_id: uuid.UUID,
    *,
    current_url: str,
    parsed,
    list_urls: list[str],
    checkpoint: dict,
    normalized_subject: str,
    auto_paginate: bool,
    session_factory: async_sessionmaker[AsyncSession],
    run_token: uuid.UUID,
    policy: ZjwBatchPolicy,
) -> tuple[str, dict, tuple[uuid.UUID, ...]]:
    next_checkpoint = deepcopy(checkpoint)
    next_checkpoint["has_fetched"] = True
    async with session_factory() as session, session.begin():
        await session.run_sync(lambda db: lock_owner_configuration(db, owner_type="import_batch",
            owner_id=batch_id, extra_purposes=["question_embedding"]))
        batch = await session.scalar(
            select(ImportBatch).where(
                ImportBatch.id == batch_id,
                ImportBatch.discovery_run_token == run_token,
            ).with_for_update()
        )
        if batch is None or batch.discovery_status is not ImportBatchDiscoveryStatus.running:
            return "stop", next_checkpoint, ()
        if batch.cancel_requested:
            batch.discovery_status = ImportBatchDiscoveryStatus.cancelled
            batch.discovery_run_token = None
            batch.discovery_lease_expires_at = None
            batch.error_summary = {"reason": "cancel_requested"}
            await session.run_sync(
                lambda db: release_unexecuted_cancelled_discovery_items(db, batch_id)
            )
            await append_audit_event(
                session,
                entity_type="import_batch",
                entity_id=batch_id,
                action="import.zjw_discovery_cancelled",
                actor=None,
                reason="cancel_requested",
            )
            return "stop", next_checkpoint, ()

        batch.pages_scanned += 1
        if parsed.restriction_reason:
            batch.restricted_count += 1
            batch.discovery_status = ImportBatchDiscoveryStatus.paused
            batch.discovery_run_token = None
            batch.discovery_lease_expires_at = None
            batch.error_summary = {
                "reason": parsed.restriction_reason,
                "checkpoint": next_checkpoint,
            }
            await _audit_pause(session, batch_id, parsed.restriction_reason, batch)
            return "paused", next_checkpoint, ()
        if parsed.fingerprint in next_checkpoint["page_fingerprints"]:
            batch.discovery_status = ImportBatchDiscoveryStatus.paused
            batch.discovery_run_token = None
            batch.discovery_lease_expires_at = None
            batch.error_summary = {
                "reason": "repeated_page_fingerprint",
                "checkpoint": next_checkpoint,
            }
            await _audit_pause(session, batch_id, "repeated_page_fingerprint", batch)
            return "paused", next_checkpoint, ()

        next_checkpoint["visited_page_urls"].append(current_url)
        next_checkpoint["page_fingerprints"].append(parsed.fingerprint)
        next_checkpoint["consecutive_empty_pages"] = (
            next_checkpoint["consecutive_empty_pages"] + 1 if not parsed.details else 0
        )

        # 旧批次仍按冻结的新卷预算计；新批次不传预算。
        remaining = None if policy.max_new_papers is None else max(0, policy.max_new_papers - batch.created_count)
        page_papers = [
            DiscoveredPaper(
                source_url=detail.source_url,
                canonical_url=detail.canonical_url,
                source_external_id=detail.source_external_id,
                source_title=detail.source_title,
                discovered_from_url=current_url,
            )
            for detail in parsed.details
        ]
        unrecorded = await _unrecorded_papers(session, batch_id, page_papers)
        summary = await persist_zjw_discovered_papers(
            session,
            batch_id=batch_id,
            papers=unrecorded,
            normalized_subject=normalized_subject,
            identity=None,
            max_new_papers=remaining,
            source_request_policy=policy.payload_source_request_policy(),
        )
        batch.discovered_count += summary.created_count + summary.skipped_count
        batch.created_count += summary.created_count
        batch.duplicate_skipped_count += summary.skipped_count
        page_item_ids = summary.created_item_ids
        if policy.max_new_papers is not None and batch.created_count >= policy.max_new_papers:
            batch.discovery_status = ImportBatchDiscoveryStatus.paused
            batch.discovery_run_token = None
            batch.discovery_lease_expires_at = None
            batch.error_summary = {
                "reason": "new_paper_limit_reached",
                "checkpoint": next_checkpoint,
            }
            await _audit_pause(session, batch_id, "new_paper_limit_reached", batch)
            return "paused", next_checkpoint, page_item_ids
        if next_checkpoint["consecutive_empty_pages"] >= 3:
            batch.discovery_status = ImportBatchDiscoveryStatus.paused
            batch.discovery_run_token = None
            batch.discovery_lease_expires_at = None
            batch.error_summary = {
                "reason": "consecutive_empty_pages",
                "checkpoint": next_checkpoint,
            }
            await _audit_pause(session, batch_id, "consecutive_empty_pages", batch)
            return "paused", next_checkpoint, page_item_ids

        _advance_checkpoint(next_checkpoint, list_urls, parsed.next_url, auto_paginate)
        batch.error_summary = {"checkpoint": next_checkpoint}
        batch.discovery_lease_expires_at = datetime.now(timezone.utc) + timedelta(seconds=LEASE_SECONDS)
        return "continue", next_checkpoint, page_item_ids


async def _pause_restricted(
    batch_id: uuid.UUID,
    reason: str,
    checkpoint: dict,
    session_factory: async_sessionmaker[AsyncSession],
    run_token: uuid.UUID,
) -> None:
    async with session_factory() as session, session.begin():
        batch = await session.scalar(
            select(ImportBatch).where(
                ImportBatch.id == batch_id,
                ImportBatch.discovery_run_token == run_token,
            ).with_for_update()
        )
        if batch is None or batch.discovery_status is not ImportBatchDiscoveryStatus.running:
            return
        if batch.cancel_requested:
            batch.discovery_status = ImportBatchDiscoveryStatus.cancelled
            batch.discovery_run_token = None
            batch.discovery_lease_expires_at = None
            batch.error_summary = {"reason": "cancel_requested"}
            await session.run_sync(
                lambda db: release_unexecuted_cancelled_discovery_items(db, batch_id)
            )
            return
        batch.discovery_status = ImportBatchDiscoveryStatus.paused
        batch.discovery_run_token = None
        batch.discovery_lease_expires_at = None
        batch.restricted_count += 1
        batch.error_summary = {"reason": reason, "checkpoint": checkpoint}
        await _audit_pause(session, batch_id, reason, batch)


async def _mark_terminal(
    batch_id: uuid.UUID,
    status: ImportBatchDiscoveryStatus,
    reason: str | None,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    run_token: uuid.UUID,
    checkpoint: dict | None,
    audit_action: str | None = None,
) -> bool:
    values = {
        "discovery_status": status,
        "version": ImportBatch.version + 1,
        "discovery_run_token": None,
        "discovery_lease_expires_at": None,
        "error_summary": (
            None
            if reason is None
            else {"reason": reason, **({"checkpoint": checkpoint} if checkpoint else {})}
        ),
    }
    async with session_factory() as session, session.begin():
        eligible_statuses = (
            (ImportBatchDiscoveryStatus.running,)
            if status in {
                ImportBatchDiscoveryStatus.completed,
                ImportBatchDiscoveryStatus.paused,
            }
            else ACTIVE_STATUSES
        )
        result = await session.execute(
            update(ImportBatch)
            .where(
                ImportBatch.id == batch_id,
                ImportBatch.discovery_run_token == run_token,
                ImportBatch.discovery_status.in_(eligible_statuses),
            )
            .values(**values)
        )
        if result.rowcount and status == ImportBatchDiscoveryStatus.cancelled:
            await session.run_sync(
                lambda db: release_unexecuted_cancelled_discovery_items(db, batch_id)
            )
        if result.rowcount and status == ImportBatchDiscoveryStatus.completed:
            await session.execute(update(ImportBatch).where(
                ImportBatch.id == batch_id,
                ImportBatch.execution_status == ImportBatchExecutionStatus.idle,
                ~select(ImportBatchItem.id).where(ImportBatchItem.batch_id == batch_id, ImportBatchItem.status == ImportBatchItemStatus.discovered).exists(),
            ).values(execution_status=ImportBatchExecutionStatus.completed, completed_at=datetime.now(timezone.utc), version=ImportBatch.version + 1))
        if result.rowcount and audit_action:
            await append_audit_event(
                session,
                entity_type="import_batch",
                entity_id=batch_id,
                action=audit_action,
                actor=None,
                reason=reason,
            )
        return bool(result.rowcount)


async def _audit_pause(
    session: AsyncSession,
    batch_id: uuid.UUID,
    reason: str,
    batch: ImportBatch,
) -> None:
    await append_audit_event(
        session,
        entity_type="import_batch",
        entity_id=batch_id,
        action="import.zjw_discovery_paused",
        actor=None,
        reason=reason,
        evidence={
            "pages_scanned": batch.pages_scanned,
            "discovered_count": batch.discovered_count,
            "restricted_count": batch.restricted_count,
        },
    )


async def _unrecorded_papers(
    session: AsyncSession,
    batch_id: uuid.UUID,
    papers: Sequence[DiscoveredPaper],
) -> list[DiscoveredPaper]:
    if not papers:
        return []
    source_urls = [paper.source_url for paper in papers]
    recorded = set(
        await session.scalars(
            select(ImportBatchItem.source_url).where(
                ImportBatchItem.batch_id == batch_id,
                ImportBatchItem.source_url.in_(source_urls),
            )
        )
    )
    return [paper for paper in papers if paper.source_url not in recorded]


def _direct_papers(classified: Sequence[ClassifiedInput]) -> list[DiscoveredPaper]:
    return [
        DiscoveredPaper(
            source_url=item.canonical_url,
            canonical_url=item.canonical_url,
            source_external_id=extract_source_external_id(item.canonical_url),
            source_title=None,
            discovered_from_url=None,
        )
        for item in classified
        if item.category == "detail" and item.canonical_url
    ]


def _normalize_checkpoint(checkpoint: dict, list_urls: list[str]) -> dict:
    value = {
        "list_index": 0,
        "next_url": list_urls[0] if list_urls else None,
        "visited_page_urls": [],
        "page_fingerprints": [],
        "consecutive_empty_pages": 0,
        "has_fetched": False,
    }
    value.update(checkpoint or {})
    return value


def _advance_checkpoint(
    checkpoint: dict,
    list_urls: list[str],
    next_url: str | None,
    auto_paginate: bool,
) -> None:
    if auto_paginate and next_url:
        checkpoint["next_url"] = next_url
        return
    checkpoint["list_index"] += 1
    index = checkpoint["list_index"]
    checkpoint["next_url"] = list_urls[index] if index < len(list_urls) else None
    checkpoint["consecutive_empty_pages"] = 0


def _http_pause_reason(status_code: int) -> str | None:
    return RESTRICTED_STATUS_REASONS.get(status_code)


async def _resolve(value):
    if isinstance(value, Awaitable):
        return await value
    return value
