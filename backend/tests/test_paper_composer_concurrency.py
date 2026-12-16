"""Task 4: real-connection concurrency, serialization retry and idempotency races."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError, OperationalError

from app.auth.identity import Identity, UserRole
from app.models import (
    ComposedPaper,
    ComposedPaperItem,
    ComposerSnapshot,
    Paper,
    PaperQuestion,
    Question,
)
from app.schemas.paper_composer import GenerateInput, PaperView, SaveInput
from app.services.imports.deletion import delete_papers
from app.services.paper_composer.papers import save_preview
from app.services.paper_composer.previews import generate_preview
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import USER_ID, TestSessionLocal
from tests.paper_composer_support import (
    build_body,
    composer_state,
    fetch_paper,
    fetch_receipt,
    patch_eligible_candidates,
    question_spec,
    repeatable_read_session,
    seed_question,
    seed_questions,
)


async def _generate_once(body: dict[str, Any], *, actor: Identity, storage_root) -> Any:
    async with repeatable_read_session() as db:
        return await generate_preview(
            db,
            actor=actor,
            body=GenerateInput.model_validate(body),
            storage_root=storage_root,
        )


async def test_concurrent_same_key_creates_single_paper_receipt_and_audit(
    clean_business_tables, composer_storage_root, monkeypatch
):
    from app.services.paper_composer import repository

    await seed_questions(
        [question_spec("choice"), question_spec("fill_blank"), question_spec("subjective")]
    )
    body = build_body(choice=1, fill_blank=1, subjective=1)
    actor = Identity(user_id=USER_ID, role=UserRole.user)
    barrier = asyncio.Barrier(2)
    real_eligible = repository.eligible_candidates
    waited = {"n": 0}

    async def gated_eligible(db, conditions):
        pool = await real_eligible(db, conditions)
        if waited["n"] < 2:
            waited["n"] += 1
            await asyncio.wait_for(barrier.wait(), timeout=15)
        return pool

    patch_eligible_candidates(monkeypatch, gated_eligible)

    first, second = await asyncio.gather(
        _generate_once(body, actor=actor, storage_root=composer_storage_root),
        _generate_once(body, actor=actor, storage_root=composer_storage_root),
    )

    assert first.result_status == "complete"
    assert second.result_status == "complete"
    assert first.preview is not None and second.preview is not None
    assert first.preview.id == second.preview.id
    assert first.preview.preview_hash == second.preview.preview_hash
    assert first.counts == second.counts

    state = await composer_state()
    assert state.papers == 1
    assert state.items == 3
    assert state.receipts == 1
    assert state.audits == 1


async def test_concurrent_same_key_other_owner_gets_own_paper(
    clean_business_tables, composer_storage_root
):
    await seed_questions([question_spec("choice")])
    body = build_body(choice=1)
    first_actor = Identity(user_id=USER_ID, role=UserRole.user)
    second_actor = Identity(user_id=uuid.uuid4(), role=UserRole.user)

    first, second = await asyncio.gather(
        _generate_once(body, actor=first_actor, storage_root=composer_storage_root),
        _generate_once(body, actor=second_actor, storage_root=composer_storage_root),
    )

    assert first.preview is not None and second.preview is not None
    assert first.preview.id != second.preview.id
    state = await composer_state()
    assert state.papers == 2
    assert state.receipts == 2
    assert state.audits == 2


async def test_serialization_failure_is_retried_and_commits_once(
    clean_business_tables, composer_storage_root
):
    from asyncpg.exceptions import SerializationError

    from tests.paper_composer_support import record_statements

    await seed_questions([question_spec("choice")])
    body = build_body(choice=1)
    actor = Identity(user_id=USER_ID, role=UserRole.user)
    calls = {"n": 0}

    async with record_statements() as statements:
        async with repeatable_read_session() as db:
            real_commit = db.commit

            async def flaky_commit():
                calls["n"] += 1
                if calls["n"] == 1:
                    raise OperationalError(
                        "COMMIT",
                        {},
                        SerializationError(
                            "could not serialize access due to concurrent update"
                        ),
                    )
                await real_commit()

            db.commit = flaky_commit  # type: ignore[method-assign]
            result = await generate_preview(
                db,
                actor=actor,
                body=GenerateInput.model_validate(body),
                storage_root=composer_storage_root,
            )

    assert calls["n"] >= 2
    assert result.result_status == "complete"
    assert (
        sum(1 for statement in statements if "REPEATABLE READ" in statement.upper()) >= 2
    )
    state = await composer_state()
    assert state.papers == 1
    assert state.items == 1
    assert state.receipts == 1
    assert state.audits == 1


async def test_unique_conflict_rolls_back_retries_and_returns_winner(
    generate_in_test_db, monkeypatch, composer_storage_root
):
    from app.models import ComposerGenerationRequest

    await seed_questions([question_spec("choice")])
    body = build_body(choice=1)
    actor = Identity(user_id=USER_ID, role=UserRole.user)
    request_key = uuid.UUID(body["request_key"])

    winner = await generate_in_test_db(body)
    winner_paper_id = winner["preview"]["id"]
    receipt = await fetch_receipt(USER_ID, request_key)
    assert receipt is not None
    payload_hash = receipt["payload_hash"]

    async with TestSessionLocal() as db:
        await db.execute(
            delete(ComposerGenerationRequest).where(
                ComposerGenerationRequest.owner_id == USER_ID,
                ComposerGenerationRequest.request_key == request_key,
            )
        )
        await db.commit()

    from app.services.paper_composer import repository

    real_eligible = repository.eligible_candidates
    winner_paper = await fetch_paper(winner_paper_id)
    winner_expires_at = winner_paper["expires_at"]

    async def inject_winner(db, conditions):
        pool = await real_eligible(db, conditions)
        async with TestSessionLocal() as other:
            other.add(
                ComposerGenerationRequest(
                    id=uuid.uuid4(),
                    owner_id=USER_ID,
                    request_key=request_key,
                    payload_hash=payload_hash,
                    result_status="complete",
                    counts=winner["counts"],
                    paper_id=uuid.UUID(winner_paper_id),
                    expires_at=winner_expires_at,
                )
            )
            await other.commit()
        return pool

    patch_eligible_candidates(monkeypatch, inject_winner)

    async with repeatable_read_session() as db:
        result = await generate_preview(
            db,
            actor=actor,
            body=GenerateInput.model_validate(body),
            storage_root=composer_storage_root,
        )

    assert result.preview is not None
    assert str(result.preview.id) == winner_paper_id
    assert result.preview.preview_hash == winner["preview"]["preview_hash"]

    state = await composer_state()
    assert state.papers == 1
    assert state.items == 1
    assert state.receipts == 1
    assert state.audits == 1


async def test_repeated_unique_conflict_surfaces_idempotency_conflict(
    clean_business_tables, composer_storage_root
):
    from asyncpg.exceptions import UniqueViolationError

    await seed_questions([question_spec("choice")])
    body = build_body(choice=1)
    actor = Identity(user_id=USER_ID, role=UserRole.user)

    calls = {"n": 0}

    async with repeatable_read_session() as db:
        async def always_unique():
            calls["n"] += 1
            raise IntegrityError(
                "COMMIT",
                {},
                UniqueViolationError("duplicate key value violates unique constraint"),
            )

        db.commit = always_unique  # type: ignore[method-assign]
        with pytest.raises(BusinessError) as raised:
            await generate_preview(
                db,
                actor=actor,
                body=GenerateInput.model_validate(body),
                storage_root=composer_storage_root,
            )

    assert raised.value.code is ErrorCode.IDEMPOTENCY_CONFLICT
    assert calls["n"] == 2
    assert (await composer_state()).papers == 0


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
    """并发删卷与保存预览须共享同一加锁顺序，不得触发 PostgreSQL 40P01 死锁。"""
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
