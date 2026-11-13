"""Independent repeatable-read sessions and narrowly classified database retries."""

from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import AsyncSessionLocal


async def begin_reference_transaction(db: AsyncSession) -> None:
    """Each attempt starts clean; successful writes commit inside their service."""
    if db.in_transaction():
        await db.rollback()
    await db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))


async def get_reference_session() -> AsyncIterator[AsyncSession]:
    async with AsyncSessionLocal(autoflush=False) as db:
        await begin_reference_transaction(db)
        try:
            yield db
        finally:
            if db.in_transaction():
                await db.rollback()


def database_error_details(exc: BaseException) -> tuple[set[str], set[str]]:
    """Inspect wrapped DB diagnostics, not message substrings or error class guesses."""
    states: set[str] = set()
    constraints: set[str] = set()
    pending = [exc]
    visited: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in visited:
            continue
        visited.add(id(current))
        for key in ("sqlstate", "pgcode"):
            value = getattr(current, key, None)
            if isinstance(value, str):
                states.add(value)
        for owner in (current, getattr(current, "diag", None)):
            value = getattr(owner, "constraint_name", None)
            if isinstance(value, str):
                constraints.add(value)
        for key in ("orig", "__cause__", "__context__"):
            nested = getattr(current, key, None)
            if isinstance(nested, BaseException):
                pending.append(nested)
    return states, constraints
