"""Concurrent source deletion and preview saving must share one lock order.

The preview save path locks source questions first and the source paper second;
the production paper-deletion path locks the paper first and the question later.
With a preview whose only source is one question on one paper, running both
transactions concurrently against the real test database exposes the lock
inversion as PostgreSQL SQLSTATE 40P01 (deadlock detected).  The delete path
must commit, and the save path must either observe the changed source or return
the already saved paper, without any transaction deadlocking.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from sqlalchemy import select, text

from app.auth.identity import Identity, UserRole
from app.models import (
    ComposedPaper,
    ComposedPaperItem,
    ComposerSnapshot,
    Paper,
    PaperQuestion,
    Question,
)
from app.schemas.paper_composer import PaperView, SaveInput
from app.services.imports.deletion import delete_papers
from app.services.paper_composer.papers import save_preview
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TestSessionLocal, USER_ID
from tests.paper_composer_support import build_body, seed_question


def _sqlstate(error: BaseException) -> str | None:
    pending: list[BaseException] = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        for attribute in ("sqlstate", "pgcode"):
            value = getattr(current, attribute, None)
            if isinstance(value, str) and value:
                return value
        for nested in (
            getattr(current, "orig", None),
            current.__cause__,
            current.__context__,
        ):
            if isinstance(nested, BaseException):
                pending.append(nested)
    return None


async def _seed_source_paper(question_id: uuid.UUID) -> uuid.UUID:
    """Attach the generated question to exactly one paper via one PaperQuestion row."""

    async with TestSessionLocal() as db:
        paper = Paper(
            paper_title="2026 上海高考数学模拟卷（删除死锁窄测）",
            source_provider="local_upload",
            subject="math",
            stage="high_school",
            grade="grade_10",
        )
        db.add(paper)
        await db.flush()
        db.add(
            PaperQuestion(
                paper_id=paper.id,
                question_id=question_id,
                source_order=1,
            )
        )
        await db.commit()
        return paper.id


def _instrument_delete_session(
    db: Any,
    *,
    question_id: uuid.UUID,
    paused: asyncio.Event,
    release: asyncio.Event,
) -> None:
    """Pause the delete path after it locked the paper and deleted its link.

    ``_delete_paper_locked`` deletes ``paper_questions`` and only then calls
    ``_delete_unreferenced_questions``, which locks ``questions`` through
    ``db.get(Question, ...)``.  Intercepting exactly that call gives a
    deterministic point where D holds P (and the deleted R) but not Q yet.
    """

    original_get = db.get
    triggered = False

    async def paused_get(entity: Any, ident: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal triggered
        if entity is Question and ident == question_id and not triggered:
            triggered = True
            paused.set()
            await release.wait()
        return await original_get(entity, ident, *args, **kwargs)

    db.get = paused_get


def _instrument_save_session(
    db: Any,
    *,
    paper_attempt: asyncio.Event,
) -> None:
    """Signal the moment the save path issues its ``papers ... FOR UPDATE``."""

    original_scalars = db.scalars
    triggered = False

    async def observed_scalars(statement: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal triggered
        sql = str(statement)
        if not triggered and "FROM papers" in sql and "FOR UPDATE" in sql:
            triggered = True
            paper_attempt.set()
        return await original_scalars(statement, *args, **kwargs)

    db.scalars = observed_scalars


async def _run_delete(
    paper_id: uuid.UUID,
    *,
    question_id: uuid.UUID,
    paused: asyncio.Event,
    release: asyncio.Event,
) -> Any:
    admin = Identity(user_id=USER_ID, role=UserRole.admin)
    async with TestSessionLocal() as db:
        # The delete transaction must be the deadlock victim deterministically:
        # PostgreSQL aborts the waiter that reaches deadlock_timeout first.
        await db.execute(text("SET deadlock_timeout = '100ms'"))
        _instrument_delete_session(
            db, question_id=question_id, paused=paused, release=release
        )
        try:
            return await delete_papers(db, [paper_id], actor=admin)
        except BaseException as error:  # noqa: BLE001 - re-raised by the test
            await db.rollback()
            return error


async def _run_save(
    paper_id: uuid.UUID,
    *,
    preview_hash: str,
    storage_root: Any,
    paper_attempt: asyncio.Event,
) -> Any:
    user = Identity(user_id=USER_ID, role=UserRole.user)
    async with TestSessionLocal() as db:
        _instrument_save_session(db, paper_attempt=paper_attempt)
        try:
            return await save_preview(
                db,
                actor=user,
                paper_id=paper_id,
                body=SaveInput(title="测试保存卷", preview_hash=preview_hash),
                storage_root=storage_root,
            )
        except BaseException as error:  # noqa: BLE001 - returned as observable result
            await db.rollback()
            return error


async def _wait(event: asyncio.Event, label: str) -> None:
    try:
        await asyncio.wait_for(event.wait(), timeout=10)
    except TimeoutError as error:
        raise AssertionError(f"timed out waiting for {label}") from error


async def _paper_exists(paper_id: uuid.UUID) -> bool:
    async with TestSessionLocal() as db:
        return await db.get(Paper, paper_id) is not None


async def _question_exists(question_id: uuid.UUID) -> bool:
    async with TestSessionLocal() as db:
        return await db.get(Question, question_id) is not None


@pytest.mark.asyncio
async def test_delete_paper_and_save_preview_do_not_deadlock_on_shared_source(
    generate_in_test_db: Callable[..., Awaitable[dict[str, Any]]],
    composer_storage_root: Any,
) -> None:
    question_id = await seed_question()
    paper_id = await _seed_source_paper(question_id)

    generated = await generate_in_test_db(build_body(choice=1))
    preview = generated["preview"]
    assert preview is not None
    preview_paper_id = uuid.UUID(preview["id"])
    assert preview_paper_id != paper_id
    assert len(preview["items"]) == 1
    assert preview["items"][0]["source_question_id"] == str(question_id)
    preview_hash = preview["preview_hash"]

    async with TestSessionLocal() as db:
        stored = await db.get(ComposedPaper, preview_paper_id)
        assert stored is not None
        assert stored.state == "preview"

    paused = asyncio.Event()
    release = asyncio.Event()
    paper_attempt = asyncio.Event()

    delete_task = asyncio.create_task(
        _run_delete(
            paper_id,
            question_id=question_id,
            paused=paused,
            release=release,
        )
    )
    save_task: asyncio.Task[Any] | None = None
    try:
        await _wait(paused, "delete to lock paper and delete its PaperQuestion")
        save_task = asyncio.create_task(
            _run_save(
                preview_paper_id,
                preview_hash=preview_hash,
                storage_root=composer_storage_root,
                paper_attempt=paper_attempt,
            )
        )
        await _wait(paper_attempt, "save to attempt the papers FOR UPDATE")
        # Save now holds Q (old code) or is blocked before Q (fixed code).
        release.set()
        delete_result, save_result = await asyncio.wait_for(
            asyncio.gather(delete_task, save_task), timeout=20
        )
    finally:
        release.set()
        for task in (delete_task, save_task):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(
            *(task for task in (delete_task, save_task) if task is not None),
            return_exceptions=True,
        )

    if isinstance(delete_result, BaseException):
        sqlstate = _sqlstate(delete_result)
        raise AssertionError(
            "delete_papers must commit even when a preview save runs concurrently; "
            f"got {type(delete_result).__name__} sqlstate={sqlstate}; "
            f"save_result={type(save_result).__name__}: {save_result}"
        ) from delete_result

    assert isinstance(delete_result, list)
    assert delete_result and delete_result[0]["status"] == "deleted"
    assert not await _paper_exists(paper_id)
    assert not await _question_exists(question_id)

    # The save either observed the source change (explicit 409 BusinessError) or
    # completed as a real PaperView; a deadlock or an unhandled 500 is not allowed.
    if isinstance(save_result, BusinessError):
        assert save_result.code is ErrorCode.VERSION_CONFLICT
        assert save_result.message == "原题或题图发生变化，未保存不完整试卷"
        async with TestSessionLocal() as db:
            row = await db.get(ComposedPaper, preview_paper_id)
            assert row is not None
            assert row.state == "preview"
    else:
        assert isinstance(save_result, PaperView)
        assert save_result.id == preview_paper_id
        assert save_result.state == "saved"
        async with TestSessionLocal() as db:
            row = await db.get(ComposedPaper, preview_paper_id)
            assert row is not None
            assert row.state == "saved"
            items = (
                await db.scalars(
                    select(ComposedPaperItem).where(
                        ComposedPaperItem.paper_id == preview_paper_id
                    )
                )
            ).all()
            assert items
            for item in items:
                snapshot = await db.get(ComposerSnapshot, item.snapshot_id)
                assert snapshot is not None
                assert snapshot.source_question_id == question_id
