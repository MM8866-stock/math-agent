"""Composer requests own a repeatable-read transaction and its commit boundary."""

from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import AsyncSessionLocal


async def begin_composer_transaction(db: AsyncSession) -> None:
    """Start each attempt before business SQL, including after a failed commit."""
    if not db.in_transaction():
        await db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    # A fixed statement also makes the isolation boundary observable to SQL traces.
    await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))


async def get_composer_session() -> AsyncIterator[AsyncSession]:
    """Never defer a successful write's commit until after its response is returned."""
    async with AsyncSessionLocal(autoflush=False) as db:
        await db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        try:
            yield db
        finally:
            if db.in_transaction():
                await db.rollback()
