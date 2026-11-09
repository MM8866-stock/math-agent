"""Task 4: real-connection concurrency, serialization retry and idempotency races."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError, OperationalError

from app.auth.identity import Identity, UserRole
from app.schemas.paper_composer import GenerateInput
from app.services.paper_composer.previews import generate_preview
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import USER_ID, TestSessionLocal
from tests.paper_composer_support import (
    build_body,
    composer_state,
    fetch_paper,
    fetch_receipt,
    patch_eligible_candidates,
    repeatable_read_session,
    seed_questions,
    question_spec,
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
