"""Composer requests own a repeatable-read transaction and its commit boundary."""

from collections.abc import AsyncIterator, Iterator

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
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


def database_error_chain(exc: BaseException) -> Iterator[tuple[BaseException, str | None]]:
    """Inspect SQLAlchemy's wrapped driver errors without matching error messages."""
    if not isinstance(exc, DBAPIError):
        return
    pending: list[BaseException] = [exc]
    visited: set[int] = set()
    while pending:
        error = pending.pop()
        if id(error) in visited:
            continue
        visited.add(id(error))
        state = getattr(error, "sqlstate", None) or getattr(error, "pgcode", None)
        yield error, state if isinstance(state, str) else None
        for nested in (getattr(error, "orig", None), error.__cause__, error.__context__):
            if isinstance(nested, BaseException):
                pending.append(nested)
