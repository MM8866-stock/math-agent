"""Celery polls the durable queue; no classifying inside the publisher transaction."""

import asyncio

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.services.textbooks.classifier import run_tick
from app.tasks.celery_app import celery_app


async def _tick():
    engine = create_async_engine(settings.DATABASE_URL_ASYNC, poolclass=NullPool)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            return await run_tick(session)
    finally:
        await engine.dispose()


@celery_app.task(name="app.tasks.tick_textbook_classification", acks_late=False, ignore_result=True)
def tick_textbook_classification():
    return asyncio.run(_tick())
