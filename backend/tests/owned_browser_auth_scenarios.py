"""Real-store scenarios invoked ONLY by an explicitly owned-infrastructure runner.

No engine, environment lookup, schema reset, or default database is created here.
The caller must verify its dedicated PostgreSQL endpoint before supplying a
session factory, create the schema there, and dispose/clean up its own resources.
This is deliberately not auto-collected by pytest or the repository conftest.
Passing these cases does not verify HTTP cookies, Redis, or browser IndexedDB.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import secrets
import threading
import uuid
from unittest.mock import patch

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth import store
from app.auth.identity import UserRole
from app.models.browser_auth import BrowserSession


async def run_store_scenarios(factory: async_sessionmaker[AsyncSession]) -> list[str]:
    """Run bounded real SQL/Argon2 cases against a caller-owned, verified database."""
    completed: list[str] = []
    username = 'owned_' + uuid.uuid4().hex
    password = secrets.token_urlsafe(24)
    replacement_password = secrets.token_urlsafe(24)
    family = secrets.token_hex(32)
    other_family = secrets.token_hex(32)

    async def bootstrap(key: str) -> None:
        async with factory.begin() as session:
            await store.bootstrap_family(session, key)

    async def generation(key: str = family) -> int:
        async with factory() as session:
            value = await store.family_generation(session, key)
            assert value is not None
            return value

    async def login(key: str, expected: int, secret: str = password):
        async with factory.begin() as session:
            return await store.authenticate_and_create_session(session, username, secret, key, expected)

    async def authenticated(token: str, key: str = family):
        async with factory() as session:
            return await store.get_session_user(session, token, key)

    async with asyncio.timeout(45):
        # Two independently committed bootstrap requests cannot reset generation.
        await asyncio.gather(bootstrap(family), bootstrap(family), bootstrap(other_family))
        assert await generation() == 0
        async with factory.begin() as session:
            user_id = await store.create_user(session, username, 'Owned auth test', UserRole.admin, password)
            assert user_id is not None
        async with factory.begin() as session:
            assert await store.create_user(session, username.upper(), 'Duplicate', UserRole.user, password) is None
        completed.append('concurrent bootstrap and normalized account uniqueness')

        first = await login(family, 0)
        assert first is not None
        assert await authenticated(first.token) is not None
        assert await authenticated(first.token, other_family) is None
        async with factory() as session:
            saved = (await session.execute(select(BrowserSession).where(
                BrowserSession.token_digest == store.token_digest(first.token)
            ))).scalar_one()
            assert saved.token_digest != first.token
            assert saved.user_id == user_id and saved.generation == 1
            assert saved.expires_at - saved.created_at == timedelta(hours=12)
        completed.append('independent session digest, family binding and absolute lifetime')

        second = await login(family, 1)
        assert second is not None and second.token != first.token
        assert await authenticated(first.token) is None
        assert await authenticated(second.token) is not None
        assert await generation() == 2
        completed.append('session replacement invalidates old credentials')

        # Both requests carry exactly the same pre-click generation. One wins.
        expected = await generation()
        outcomes = await asyncio.gather(login(family, expected), login(family, expected), return_exceptions=True)
        winners = [result for result in outcomes if isinstance(result, store.IssuedSession)]
        conflicts = [result for result in outcomes if isinstance(result, store.FamilyConflict)]
        assert len(winners) == 1 and len(conflicts) == 1
        assert await generation() == expected + 1
        assert await authenticated(winners[0].token) is not None
        completed.append('concurrent stale-generation logins have exactly one winner')

        independent = await login(other_family, 0)
        assert independent is not None
        request_id = uuid.uuid4()
        old_generation = await generation()
        async with factory.begin() as session:
            assert await store.logout_family(session, family, request_id)
        assert await authenticated(winners[0].token) is None
        assert await authenticated(independent.token, other_family) is not None
        try:
            await login(family, old_generation)
        except store.FamilyConflict:
            pass
        else:
            raise AssertionError('Pre-logout login intent was accepted')
        completed.append('logout invalidates stale intent without affecting another browser family')

        newer = await login(family, await generation())
        assert newer is not None
        newer_generation = await generation()
        async with factory.begin() as session:
            assert await store.logout_family(session, family, request_id)
        assert await generation() == newer_generation
        assert await authenticated(newer.token) is not None
        completed.append('retrying old logout request cannot revoke a later login')

        async with factory() as session:
            abandoned = await store.authenticate_and_create_session(
                session, username, password, family, newer_generation
            )
            assert abandoned is not None
            await session.flush()
            await session.rollback()
        assert await generation() == newer_generation
        assert await authenticated(abandoned.token) is None
        assert await authenticated(newer.token) is not None
        completed.append('rolled-back login exposes neither generation nor usable token')

        # Pause real password verification, commit logout on a separate connection,
        # then finish verification. This exercises the user-lock -> family-CAS order.
        entered, release = threading.Event(), threading.Event()
        real_verify = store.verify_password

        def delayed_verify(secret: str, encoded: str | None) -> bool:
            entered.set()
            if not release.wait(10):
                raise AssertionError('Password verification barrier timed out')
            return real_verify(secret, encoded)

        with patch.object(store, 'verify_password', delayed_verify):
            pending = asyncio.create_task(login(family, await generation()))
            try:
                assert await asyncio.to_thread(entered.wait, 5)
                async with factory.begin() as session:
                    assert await store.logout_family(session, family, uuid.uuid4())
            finally:
                release.set()
                outcome = await asyncio.gather(pending, return_exceptions=True)
            assert len(outcome) == 1 and isinstance(outcome[0], store.FamilyConflict)
        completed.append('logout committed during password verification rejects late login')

        current = await login(family, await generation())
        assert current is not None
        async with factory.begin() as session:
            assert await store.set_role(session, username, UserRole.user)
        identity = await authenticated(current.token)
        assert identity is not None and identity[0].role == 'user'
        completed.append('browser identity reads current server role')

        async with factory.begin() as session:
            assert await store.set_password(session, username, replacement_password)
        assert await authenticated(current.token) is None
        assert await authenticated(independent.token, other_family) is None
        assert await login(family, await generation(), password) is None
        renewed = await login(family, await generation(), replacement_password)
        assert renewed is not None
        completed.append('password change revokes all browser sessions and old password')

        async with factory.begin() as session:
            await session.execute(update(BrowserSession).where(
                BrowserSession.token_digest == store.token_digest(renewed.token)
            ).values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
        assert await authenticated(renewed.token) is None
        completed.append('expired session is rejected')

        last = await login(family, await generation(), replacement_password)
        assert last is not None
        async with factory.begin() as session:
            assert await store.disable_user(session, username)
        assert await authenticated(last.token) is None
        assert await login(family, await generation(), replacement_password) is None
        completed.append('disabled account loses session and cannot log in')
    return completed
