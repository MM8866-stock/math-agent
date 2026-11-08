"""Hourly composer GC with a separate, disposable database session."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.services.paper_composer.cleanup import cleanup_expired
from app.tasks.celery_app import celery_app


async def _cleanup_in_session() -> dict[str, int]:
    engine = create_async_engine(settings.DATABASE_URL_ASYNC, poolclass=NullPool)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    try:
        async with factory() as session:
            try:
                return await cleanup_expired(
                    session, now=datetime.now(timezone.utc), storage_root=settings.STORAGE_ROOT,
                )
            finally:
                if session.in_transaction():
                    await session.rollback()
    finally:
        await engine.dispose()


@celery_app.task(name="app.tasks.paper_composer_tasks.cleanup_expired_previews", acks_late=False)
def cleanup_expired_previews() -> dict[str, int]:
    # The collector commits its own two phases. There is no implicit third
    # commit, model call, or transaction borrowed from another Celery task.
    return asyncio.run(_cleanup_in_session())
