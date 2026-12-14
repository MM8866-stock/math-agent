"""Transactional local-account and browser-session primitives.

Callers own the transaction: commit before sending a session token to a client;
rollback on error. PostgreSQL row locks must be held through that commit.
"""

import asyncio
import hashlib
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import UserRole
from app.auth.passwords import hash_password, normalize_username, verify_password
from app.models.browser_auth import BrowserFamily, BrowserLogoutRequest, BrowserSession, User

SESSION_LIFETIME = timedelta(days=30)
SESSION_RENEW_INTERVAL = timedelta(hours=12)


@dataclass(frozen=True)
class IssuedSession:
    token: str = field(repr=False)
    user_id: uuid.UUID
    display_name: str
    role: str
    expires_at: datetime


def _now() -> datetime:
    return datetime.now(timezone.utc)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _safe_digest(token: str | None) -> str | None:
    if token is None or len(token) != 43:
        return None
    try:
        if not all(c.isascii() and (c.isalnum() or c in "-_") for c in token):
            return None
        return token_digest(token)
    except (UnicodeError, ValueError):
        return None


async def lock_user(session: AsyncSession, username: str) -> User | None:
    """Lock normalized username's row until transaction completion."""
    name = normalize_username(username)
    result = await session.execute(select(User).where(User.username == name).with_for_update())
    return result.scalar_one_or_none()


async def create_user(session: AsyncSession, username: str, display_name: str, role: UserRole, password: str) -> uuid.UUID | None:
    """Insert only; return None on duplicate, without changing the existing row."""
    name = normalize_username(username)
    if not display_name.strip() or len(display_name) > 128 or any(ord(c) < 32 or ord(c) == 127 for c in display_name):
        raise ValueError("invalid display name")
    role = UserRole(role)
    password_hash = await asyncio.to_thread(hash_password, password)
    user_id = uuid.uuid4()
    stmt = insert(User).values(id=user_id, username=name, display_name=display_name, role=role.value, password_hash=password_hash, enabled=True).on_conflict_do_nothing(index_elements=[User.username]).returning(User.id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def revoke_all_sessions(session: AsyncSession, user_id: uuid.UUID) -> None:
    await session.execute(update(BrowserSession).where(BrowserSession.user_id == user_id, BrowserSession.revoked_at.is_(None)).values(revoked_at=_now()))


async def set_password(session: AsyncSession, username: str, password: str) -> bool:
    password_hash = await asyncio.to_thread(hash_password, password)
    user = await lock_user(session, username)
    if user is None:
        return False
    user.password_hash = password_hash
    await revoke_all_sessions(session, user.id)
    return True


async def disable_user(session: AsyncSession, username: str) -> bool:
    user = await lock_user(session, username)
    if user is None:
        return False
    user.enabled = False
    await revoke_all_sessions(session, user.id)
    return True


async def set_role(session: AsyncSession, username: str, role: UserRole) -> bool:
    role = UserRole(role)
    user = await lock_user(session, username)
    if user is None:
        return False
    user.role = role.value
    return True


class FamilyConflict(Exception):
    """The user's login intent used a superseded family generation."""


async def bootstrap_family(session: AsyncSession, family_id: str) -> None:
    await session.execute(insert(BrowserFamily).values(id=family_id).on_conflict_do_nothing(index_elements=[BrowserFamily.id]))


async def family_generation(session: AsyncSession, family_id: str) -> int | None:
    return (await session.execute(select(BrowserFamily.generation).where(BrowserFamily.id == family_id))).scalar_one_or_none()


async def authenticate_and_create_session(
    session: AsyncSession, username: str, password: str, family_id: str, generation: int
) -> IssuedSession | None:
    """Lock user before family, then CAS intent generation; caller commits.

    User-first locking preserves CLI password/disable serialization. Logout never
    takes a user lock; it can advance the family while password verification runs.
    """
    try:
        user = await lock_user(session, username)
    except ValueError:
        user = None
    valid = await asyncio.to_thread(verify_password, password, user.password_hash if user else None)
    if user is None or not user.enabled or not valid:
        return None
    family = (await session.execute(select(BrowserFamily).where(BrowserFamily.id == family_id).with_for_update())).scalar_one_or_none()
    if family is None or family.generation != generation:
        raise FamilyConflict
    now = _now()
    # The family pointer and generation invalidate the old session atomically.
    # Do not lock its row: account-wide revocation locks user -> session while
    # login locks user -> family; locking session here could create a cycle.
    token = secrets.token_urlsafe(32)
    digest = token_digest(token)
    expires_at = now + SESSION_LIFETIME
    family.generation += 1
    family.current_session_digest = digest
    session.add(BrowserSession(token_digest=digest, user_id=user.id, family_id=family.id, generation=family.generation, created_at=now, expires_at=expires_at))
    return IssuedSession(token, user.id, user.display_name, user.role, expires_at)


async def get_session_user(session: AsyncSession, token: str, family_id: str) -> tuple[User, BrowserSession] | None:
    digest = _safe_digest(token)
    if digest is None:
        return None
    result = await session.execute(
        select(User, BrowserSession)
        .join(BrowserSession, BrowserSession.user_id == User.id)
        .join(BrowserFamily, BrowserFamily.id == BrowserSession.family_id)
        .where(BrowserSession.token_digest == digest, BrowserSession.family_id == family_id,
               BrowserFamily.current_session_digest == digest,
               BrowserSession.generation == BrowserFamily.generation,
               BrowserSession.revoked_at.is_(None), BrowserSession.expires_at > _now(),
               User.enabled.is_(True))
    )
    row = result.one_or_none()
    return (row[0], row[1]) if row else None


def should_renew_session(browser_session: BrowserSession, now: datetime) -> bool:
    """Return True when an active long-lived session is due for sliding renewal."""
    if (now + SESSION_LIFETIME) - browser_session.expires_at < SESSION_RENEW_INTERVAL:
        return False
    return browser_session.expires_at - browser_session.created_at >= SESSION_RENEW_INTERVAL


async def renew_session_if_needed(session: AsyncSession, browser_session: BrowserSession) -> datetime | None:
    """Extend expires_at atomically when the session is active and due for renewal."""
    now = _now()
    if not should_renew_session(browser_session, now):
        return None
    new_expires_at = now + SESSION_LIFETIME
    family_active = (
        select(1)
        .where(
            BrowserFamily.id == BrowserSession.family_id,
            BrowserFamily.current_session_digest == BrowserSession.token_digest,
            BrowserFamily.generation == BrowserSession.generation,
        )
        .exists()
    )
    user_active = (
        select(1)
        .where(
            User.id == BrowserSession.user_id,
            User.enabled.is_(True),
        )
        .exists()
    )
    stmt = (
        update(BrowserSession)
        .where(
            BrowserSession.token_digest == browser_session.token_digest,
            BrowserSession.family_id == browser_session.family_id,
            BrowserSession.generation == browser_session.generation,
            BrowserSession.revoked_at.is_(None),
            BrowserSession.expires_at > now,
            BrowserSession.expires_at < new_expires_at,
            family_active,
            user_active,
        )
        .values(expires_at=new_expires_at)
        .returning(BrowserSession.expires_at)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def logout_family(session: AsyncSession, family_id: str, request_id: uuid.UUID) -> bool:
    """Persist deduplication under the family lock forever; caller commits."""
    family = (await session.execute(select(BrowserFamily).where(BrowserFamily.id == family_id).with_for_update())).scalar_one_or_none()
    if family is None:
        return False
    existing = await session.get(BrowserLogoutRequest, (family_id, request_id))
    if existing is not None:
        return True
    # Clearing the pointer and advancing the generation revoke authentication
    # without taking a session-row lock or contending with account revocation.
    family.generation += 1
    family.current_session_digest = None
    session.add(BrowserLogoutRequest(family_id=family_id, request_id=request_id))
    return True
