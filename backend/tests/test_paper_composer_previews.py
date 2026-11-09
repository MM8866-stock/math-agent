"""Task 4: transactional previews, persistent idempotent receipts and generation audit."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import update

from app.auth.identity import Identity, UserRole
from app.schemas.paper_composer import GenerateInput
from app.services.composer_snapshots import capture as capture_module
from app.services.paper_composer.previews import generate_preview
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import USER_ID, TestSessionLocal
from tests.paper_composer_support import (
    ALGORITHM_VERSION,
    AUDIT_SUMMARY_KEYS,
    MAX_IMAGE_BYTES,
    MAX_PAPER_IMAGE_BYTES,
    PAYLOAD_KEYS,
    build_body,
    composer_state,
    delete_paper,
    delete_questions,
    fetch_audits,
    fetch_paper,
    fetch_receipt,
    mark_paper_expired,
    mark_paper_saved,
    model_call_count,
    patch_capture_question,
    question_spec,
    question_state,
    record_statements,
    repeatable_read_session,
    seed_question,
    seed_question_with_figures,
    seed_questions,
    seed_selected_scope,
)

WHITELIST = AUDIT_SUMMARY_KEYS


def _generation_audits(audits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in audits if row["entity_type"] == "composer_generation"]


def _assert_count(result: dict[str, Any], kind: str, **expected: int) -> None:
    assert result["counts"][kind] == {
        "requested": expected["requested"],
        "available": expected["available"],
        "actual": expected["actual"],
        "shortfall": expected["shortfall"],
    }


def _assert_payload_is_private(snapshot: dict[str, Any]) -> None:
    dumped = json.dumps(snapshot, ensure_ascii=False)
    assert "storage_key" not in dumped
    assert "composer/" not in dumped
    assert "/storage/" not in dumped
    assert set(snapshot) == PAYLOAD_KEYS


async def test_complete_preview_persists_receipt_items_and_single_audit(
    generate_in_test_db,
):
    ids = await seed_questions(
        [
            question_spec("choice"),
            question_spec("fill_blank"),
            question_spec("subjective"),
            question_spec("proof"),
        ]
    )
    before = await question_state(ids)
    body = build_body(choice=1, fill_blank=1, subjective=1, proof=1)
    result = await generate_in_test_db(body)

    assert result["result_status"] == "complete"
    for kind in ("choice", "fill_blank", "subjective", "proof"):
        _assert_count(result, kind, requested=1, available=1, actual=1, shortfall=0)

    preview = result["preview"]
    assert preview is not None
    assert preview["state"] == "preview"
    assert preview["result_status"] == "complete"
    assert len(preview["preview_hash"]) == 64
    assert preview["expires_at"] is not None
    assert preview["title"] is None
    assert preview["saved_at"] is None
    assert [item["position"] for item in preview["items"]] == [1, 2, 3, 4]
    assert {item["source_question_id"] for item in preview["items"]} == {str(i) for i in ids}
    assert all(item["source_available"] is True for item in preview["items"])
    for item in preview["items"]:
        _assert_payload_is_private(item["snapshot"])

    state = await composer_state()
    assert state.papers == 1
    assert state.items == 4
    assert state.receipts == 1
    assert state.audits == 1
    assert state.snapshots == 4

    paper = await fetch_paper(preview["id"])
    assert paper is not None
    assert paper["owner_id"] == str(USER_ID)
    assert paper["algorithm_version"] == ALGORITHM_VERSION
    assert paper["seed"]
    assert paper["conditions"]["knowledge_mode"] == "all"

    receipt = await fetch_receipt(USER_ID, uuid.UUID(body["request_key"]))
    assert receipt is not None
    assert receipt["result_status"] == "complete"
    assert receipt["paper_id"] == preview["id"]
    assert receipt["expires_at"] == paper["expires_at"]
    assert len(receipt["payload_hash"]) == 64

    audits = _generation_audits(await fetch_audits())
    assert len(audits) == 1
    audit = audits[0]
    assert audit["action"] == "generated"
    assert audit["entity_id"] == receipt["id"]
    assert audit["actor_user_id"] == str(USER_ID)
    assert audit["actor_role"] == "user"
    assert set(audit["summary"]) <= WHITELIST
    assert audit["summary"]["algorithm_version"] == ALGORITHM_VERSION
    assert audit["summary"]["result_status"] == "complete"
    assert audit["context"] == {"paper_id": preview["id"]}
    assert audit["changes"] is None
    assert audit["evidence"] is None
    dumped_audit = json.dumps(audit, ensure_ascii=False)
    assert "stem_text" not in dumped_audit
    assert "solution_text" not in dumped_audit

    assert await model_call_count() == 0
    assert await question_state(ids) == before


async def test_partial_preview_reports_exact_shortfall(generate_in_test_db):
    await seed_questions([question_spec("choice")])
    body = build_body(choice=2, proof=1)
    result = await generate_in_test_db(body)

    assert result["result_status"] == "partial"
    _assert_count(result, "choice", requested=2, available=1, actual=1, shortfall=1)
    _assert_count(result, "proof", requested=1, available=0, actual=0, shortfall=1)
    _assert_count(result, "fill_blank", requested=0, available=0, actual=0, shortfall=0)
    preview = result["preview"]
    assert preview is not None
    assert preview["result_status"] == "partial"
    assert len(preview["items"]) == 1
    assert [item["position"] for item in preview["items"]] == [1]
    assert (await composer_state()).papers == 1


async def test_empty_generation_writes_receipt_only_and_audits_without_paper(
    generate_in_test_db,
):
    body = build_body(proof=1)
    result = await generate_in_test_db(body)

    assert result == {
        "result_status": "empty",
        "counts": {
            "choice": {"requested": 0, "available": 0, "actual": 0, "shortfall": 0},
            "fill_blank": {"requested": 0, "available": 0, "actual": 0, "shortfall": 0},
            "subjective": {"requested": 0, "available": 0, "actual": 0, "shortfall": 0},
            "proof": {"requested": 1, "available": 0, "actual": 0, "shortfall": 1},
        },
        "preview": None,
    }
    state = await composer_state()
    assert state.papers == 0
    assert state.items == 0
    assert state.snapshots == 0
    assert state.receipts == 1

    receipt = await fetch_receipt(USER_ID, uuid.UUID(body["request_key"]))
    assert receipt is not None
    assert receipt["result_status"] == "empty"
    assert receipt["paper_id"] is None
    assert receipt["expires_at"] is None

    audits = _generation_audits(await fetch_audits())
    assert len(audits) == 1
    assert audits[0]["context"] == {}
    assert audits[0]["summary"]["result_status"] == "empty"
    assert "paper_id" not in audits[0]["summary"]


async def test_empty_receipt_replays_identically_after_new_candidates(generate_in_test_db):
    body = build_body(proof=1)
    first = await generate_in_test_db(body)
    assert first["result_status"] == "empty"

    await seed_questions([question_spec("proof")])
    replay = await generate_in_test_db(body)

    assert replay == first
    _assert_count(replay, "proof", requested=1, available=0, actual=0, shortfall=1)
    state = await composer_state()
    assert state.papers == 0
    assert state.receipts == 1
    assert state.audits == 1


async def test_nonempty_replay_returns_frozen_snapshot_after_source_edits(
    generate_in_test_db,
):
    question_id = await seed_question(question_type="subjective", stem="原始题干：求 f(1)。")
    body = build_body(subjective=1)
    first = await generate_in_test_db(body)
    frozen_stem = first["preview"]["items"][0]["snapshot"]["stem_text"]
    frozen_payload = first["preview"]["items"][0]["snapshot"]

    from app.models import Question

    async with TestSessionLocal() as db:
        await db.execute(
            update(Question)
            .where(Question.id == question_id)
            .values(stem_text="被改写后的题干", content_fingerprint="c" * 64)
        )
        await db.commit()
    await seed_questions([question_spec("subjective")])

    replay = await generate_in_test_db(body)
    assert replay["preview"]["id"] == first["preview"]["id"]
    assert replay["preview"]["preview_hash"] == first["preview"]["preview_hash"]
    assert replay["preview"]["items"][0]["snapshot"] == frozen_payload
    assert replay["preview"]["items"][0]["snapshot"]["stem_text"] == frozen_stem
    assert replay["counts"] == first["counts"]
    state = await composer_state()
    assert state.papers == 1
    assert state.audits == 1


async def test_replay_marks_deleted_source_as_unavailable_but_keeps_snapshot(
    generate_in_test_db,
):
    question_id = await seed_question(question_type="choice")
    body = build_body(choice=1)
    first = await generate_in_test_db(body)
    frozen = first["preview"]["items"][0]["snapshot"]

    await delete_questions([question_id])
    replay = await generate_in_test_db(body)

    assert replay["preview"]["id"] == first["preview"]["id"]
    assert replay["preview"]["items"][0]["snapshot"] == frozen
    assert replay["preview"]["items"][0]["source_available"] is False


async def test_saved_preview_replays_after_expiry_and_source_deletion(
    generate_in_test_db,
):
    question_id = await seed_question(question_type="choice")
    body = build_body(choice=1)
    first = await generate_in_test_db(body)
    paper_id = first["preview"]["id"]
    receipt_before = await fetch_receipt(USER_ID, uuid.UUID(body["request_key"]))
    assert receipt_before is not None

    await mark_paper_saved(
        paper_id,
        expires_at=datetime.now(timezone.utc) - timedelta(days=1),
    )
    receipt_after = await fetch_receipt(USER_ID, uuid.UUID(body["request_key"]))
    assert receipt_after is not None
    assert receipt_after["expires_at"] == receipt_before["expires_at"]
    await delete_questions([question_id])

    replay = await generate_in_test_db(body)
    assert replay["preview"]["id"] == paper_id
    assert replay["preview"]["state"] == "saved"
    assert replay["preview"]["title"] == "测试保存卷"
    assert replay["preview"]["saved_at"] is not None
    assert replay["preview"]["items"][0]["source_available"] is False
    assert replay["preview"]["items"][0]["snapshot"] == first["preview"]["items"][0]["snapshot"]


async def test_expired_preview_replay_returns_snapshot_expired(generate_in_test_db):
    await seed_question(question_type="choice")
    body = build_body(choice=1)
    first = await generate_in_test_db(body)
    await mark_paper_expired(first["preview"]["id"])

    with pytest.raises(BusinessError) as raised:
        await generate_in_test_db(body)
    assert raised.value.code is ErrorCode.SNAPSHOT_EXPIRED

    state = await composer_state()
    assert state.papers == 1
    assert state.receipts == 1
    assert state.audits == 1


async def test_cleaned_preview_replay_returns_snapshot_expired_not_empty(
    generate_in_test_db,
):
    await seed_question(question_type="choice")
    body = build_body(choice=1)
    first = await generate_in_test_db(body)
    await delete_paper(first["preview"]["id"])

    with pytest.raises(BusinessError) as raised:
        await generate_in_test_db(body)
    assert raised.value.code is ErrorCode.SNAPSHOT_EXPIRED

    state = await composer_state()
    assert state.papers == 0
    assert state.receipts == 1
    assert state.audits == 1


async def test_same_key_with_different_payload_returns_idempotency_conflict(
    generate_in_test_db,
):
    await seed_questions([question_spec("choice"), question_spec("choice")])
    body = build_body(choice=1)
    await generate_in_test_db(body)

    changed = dict(body)
    changed["conditions"] = {
        **body["conditions"],
        "counts": {"choice": 2, "fill_blank": 0, "subjective": 0, "proof": 0},
    }
    with pytest.raises(BusinessError) as raised:
        await generate_in_test_db(changed)
    assert raised.value.code is ErrorCode.IDEMPOTENCY_CONFLICT

    state = await composer_state()
    assert state.papers == 1
    assert state.receipts == 1
    assert state.audits == 1


async def test_equivalent_selected_knowledge_conditions_replay_same_paper(
    generate_in_test_db,
):
    version_id, _question_ids, stable_ids = await seed_selected_scope(
        ["kp-functions", "kp-derivative"]
    )
    body = build_body(
        choice=1,
        knowledge_mode="selected",
        taxonomy_version_id=version_id,
        knowledge_ids=[stable_ids[1], stable_ids[0]],
    )
    first = await generate_in_test_db(body)
    assert first["result_status"] == "complete"

    replay_body = build_body(
        choice=1,
        knowledge_mode="selected",
        taxonomy_version_id=version_id,
        knowledge_ids=[stable_ids[0], stable_ids[1], stable_ids[0]],
    )
    replay_body["request_key"] = body["request_key"]
    replay = await generate_in_test_db(replay_body)

    assert replay["preview"]["id"] == first["preview"]["id"]
    assert replay["preview"]["preview_hash"] == first["preview"]["preview_hash"]
    assert (await composer_state()).papers == 1


async def test_other_owner_with_same_key_gets_independent_paper(generate_in_test_db):
    await seed_questions([question_spec("choice"), question_spec("choice")])
    body = build_body(choice=1)
    first = await generate_in_test_db(body)
    other = Identity(user_id=uuid.uuid4(), role=UserRole.user)
    second = await generate_in_test_db(body, actor=other)

    assert first["preview"]["id"] != second["preview"]["id"]
    state = await composer_state()
    assert state.papers == 2
    assert state.receipts == 2
    assert state.audits == 2
    assert (await fetch_paper(second["preview"]["id"]))["owner_id"] == str(other.user_id)


async def test_duplicate_fingerprints_count_once_and_items_stay_unique(
    generate_in_test_db,
):
    duplicate_ids = await seed_questions(
        [
            question_spec("choice", fingerprint="a" * 64),
            question_spec("choice", fingerprint="a" * 64),
            question_spec("choice", fingerprint="b" * 64),
        ]
    )
    result = await generate_in_test_db(build_body(choice=2))

    _assert_count(result, "choice", requested=2, available=2, actual=2, shortfall=0)
    items = result["preview"]["items"]
    assert [item["position"] for item in items] == [1, 2]
    source_ids = {item["source_question_id"] for item in items}
    assert source_ids == {str(min(duplicate_ids[:2])), str(duplicate_ids[2])}
    paper = await fetch_paper(result["preview"]["id"])
    fingerprints = [item["content_fingerprint"] for item in paper["items"]]
    assert all(fingerprints)
    assert len(set(fingerprints)) == len(fingerprints)


async def test_whole_paper_image_budget_accumulates_across_questions(
    generate_in_test_db, composer_storage_root, monkeypatch
):
    # Two questions, 17 real persisted figures. Eight figures per question are
    # declared as the per-image cap; the 17th carries the extra byte, so the whole
    # paper lands on 128 MiB or 128 MiB + 1 while every figure stays <= 8 MiB.
    await seed_question_with_figures(8, root=composer_storage_root)
    await seed_question_with_figures(9, root=composer_storage_root)
    real_capture = capture_module.capture_question
    mode = {"extra": 0}

    async def capture_with_declared_sizes(db, question, *, matching_basis, storage_root):
        captured = await real_capture(
            db, question, matching_basis=matching_basis, storage_root=storage_root
        )
        figures = tuple(
            replace(
                figure,
                size_bytes=MAX_IMAGE_BYTES if figure.position < 8 else mode["extra"],
            )
            for figure in captured.figures
        )
        assert all(figure.size_bytes <= MAX_IMAGE_BYTES for figure in figures)
        return replace(captured, figures=figures)

    patch_capture_question(monkeypatch, capture_with_declared_sizes)

    accepted = await generate_in_test_db(build_body(choice=2))
    assert accepted["result_status"] == "complete"
    assert 16 * MAX_IMAGE_BYTES == MAX_PAPER_IMAGE_BYTES
    assert (await composer_state()).papers == 1

    mode["extra"] = 1
    with pytest.raises(BusinessError):
        await generate_in_test_db(build_body(choice=2))
    state = await composer_state()
    assert state.papers == 1
    assert state.receipts == 1
    assert state.audits == 1


async def test_capture_failure_rolls_back_everything_and_retry_succeeds(
    generate_in_test_db, monkeypatch
):
    await seed_question(question_type="choice")
    real_capture = capture_module.capture_question
    calls = {"n": 0}

    async def flaky_capture(db, question, *, matching_basis, storage_root):
        calls["n"] += 1
        if calls["n"] == 1:
            # A source/image business error is not retryable: it must surface after
            # exactly one capture attempt, leaving no half paper behind.
            raise BusinessError(
                ErrorCode.VERSION_CONFLICT, "无密图片/来源错误"
            )
        return await real_capture(
            db, question, matching_basis=matching_basis, storage_root=storage_root
        )

    patch_capture_question(monkeypatch, flaky_capture)

    body = build_body(choice=1)
    with pytest.raises(BusinessError):
        await generate_in_test_db(body)
    assert calls["n"] == 1
    state = await composer_state()
    assert state.papers == 0
    assert state.items == 0
    assert state.receipts == 0
    assert state.audits == 0

    retry = await generate_in_test_db(body)
    assert calls["n"] == 2
    assert retry["result_status"] == "complete"
    state = await composer_state()
    assert state.papers == 1
    assert state.receipts == 1
    assert state.audits == 1


async def test_commit_failure_leaves_no_visible_preview_and_retry_succeeds(
    clean_business_tables, composer_storage_root, monkeypatch
):
    question_id = await seed_question(question_type="choice")
    body = build_body(choice=1)
    actor = Identity(user_id=USER_ID, role=UserRole.user)

    async with repeatable_read_session() as db:
        async def failing_commit():
            raise RuntimeError("commit failed")

        monkeypatch.setattr(db, "commit", failing_commit)
        with pytest.raises(RuntimeError):
            await generate_preview(
                db,
                actor=actor,
                body=GenerateInput.model_validate(body),
                storage_root=composer_storage_root,
            )

    state = await composer_state()
    assert state.papers == 0
    assert state.receipts == 0
    assert state.audits == 0

    async with repeatable_read_session() as db:
        retry = await generate_preview(
            db,
            actor=actor,
            body=GenerateInput.model_validate(body),
            storage_root=composer_storage_root,
        )
    assert retry.result_status == "complete"
    assert (await composer_state()).papers == 1
    assert await fetch_paper(retry.preview.id) is not None
    assert question_id is not None


async def test_migration_0049_is_applied_to_the_test_database(clean_business_tables):
    from sqlalchemy import text

    async with TestSessionLocal() as db:
        version = await db.scalar(text("select version_num from alembic_version"))
        tables = set(
            (
                await db.scalars(
                    text(
                        "select tablename from pg_tables "
                        "where schemaname = 'public'"
                    )
                )
            ).all()
        )

    assert version == "0049_composed_papers"
    assert {
        "composer_generation_requests",
        "composed_papers",
        "composed_paper_items",
    } <= tables


async def test_generation_does_not_touch_source_rows_or_model_calls(generate_in_test_db):
    ids = await seed_questions([question_spec("choice"), question_spec("proof")])
    before = await question_state(ids)
    result = await generate_in_test_db(build_body(choice=1, proof=1))
    assert result["result_status"] == "complete"
    assert await question_state(ids) == before
    assert await model_call_count() == 0


async def test_success_commits_exactly_once_after_repeatable_read_start(
    clean_business_tables, composer_storage_root
):
    actor = Identity(user_id=USER_ID, role=UserRole.user)
    await seed_question(question_type="choice")
    body = build_body(choice=1)
    commits = {"n": 0}

    async with record_statements() as statements:
        async with repeatable_read_session() as db:
            real_commit = db.commit

            async def counting_commit():
                commits["n"] += 1
                await real_commit()

            db.commit = counting_commit  # type: ignore[method-assign]
            result = await generate_preview(
                db,
                actor=actor,
                body=GenerateInput.model_validate(body),
                storage_root=composer_storage_root,
            )

    assert result.result_status == "complete"
    assert commits["n"] == 1
    upper = [statement.upper() for statement in statements]
    repeatable_read = next(
        index for index, statement in enumerate(upper) if "REPEATABLE READ" in statement
    )
    first_composer_table = next(
        index for index, statement in enumerate(upper) if "COMPOSER_" in statement
    )
    assert repeatable_read < first_composer_table


async def test_failed_attempt_reopens_repeatable_read_and_retries(
    clean_business_tables, composer_storage_root, monkeypatch
):
    await seed_question(question_type="choice")
    body = build_body(choice=1)
    actor = Identity(user_id=USER_ID, role=UserRole.user)
    real_capture = capture_module.capture_question
    calls = {"n": 0}

    from asyncpg.exceptions import SerializationError
    from sqlalchemy.exc import OperationalError

    async def flaky_capture(db, question, *, matching_basis, storage_root):
        calls["n"] += 1
        if calls["n"] == 1:
            # Only a PostgreSQL serialization failure (SQLSTATE 40001) is retried.
            raise OperationalError(
                "capture",
                {},
                SerializationError(
                    "could not serialize access due to concurrent update"
                ),
            )
        return await real_capture(
            db, question, matching_basis=matching_basis, storage_root=storage_root
        )

    patch_capture_question(monkeypatch, flaky_capture)

    async with record_statements() as statements:
        async with repeatable_read_session() as db:
            result = await generate_preview(
                db,
                actor=actor,
                body=GenerateInput.model_validate(body),
                storage_root=composer_storage_root,
            )

    assert result.result_status == "complete"
    assert calls["n"] == 2
    upper = [statement.upper() for statement in statements]
    assert sum(1 for statement in upper if "REPEATABLE READ" in statement) >= 2


async def test_composer_db_constraints_reject_invalid_rows(generate_in_test_db):
    from sqlalchemy import delete, update
    from sqlalchemy.exc import IntegrityError

    from app.models import (
        ComposedPaper,
        ComposedPaperItem,
        ComposerGenerationRequest,
        ComposerSnapshot,
    )

    await seed_question(question_type="choice")
    body = build_body(choice=1)
    result = await generate_in_test_db(body)
    paper_id = uuid.UUID(result["preview"]["id"])
    receipt = await fetch_receipt(USER_ID, uuid.UUID(body["request_key"]))
    assert receipt is not None
    receipt_id = uuid.UUID(receipt["id"])
    paper = await fetch_paper(paper_id)
    assert paper is not None and len(paper["items"]) == 1
    item = paper["items"][0]

    async with TestSessionLocal() as db:
        with pytest.raises(IntegrityError):
            await db.execute(
                update(ComposerGenerationRequest)
                .where(ComposerGenerationRequest.id == receipt_id)
                .values(paper_id=None)
            )
            await db.commit()
        await db.rollback()

    async with TestSessionLocal() as db:
        with pytest.raises(IntegrityError):
            await db.execute(
                update(ComposerGenerationRequest)
                .where(ComposerGenerationRequest.id == receipt_id)
                .values(expires_at=None)
            )
            await db.commit()
        await db.rollback()

    async with TestSessionLocal() as db:
        db.add(
            ComposerGenerationRequest(
                id=uuid.uuid4(),
                owner_id=USER_ID,
                request_key=uuid.UUID(body["request_key"]),
                payload_hash=receipt["payload_hash"],
                result_status="complete",
                counts=receipt["counts"],
                paper_id=paper_id,
                expires_at=receipt["expires_at"],
            )
        )
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()

    async with TestSessionLocal() as db:
        with pytest.raises(IntegrityError):
            await db.execute(
                update(ComposedPaperItem)
                .where(ComposedPaperItem.id == uuid.UUID(item["id"]))
                .values(position=0)
            )
            await db.commit()
        await db.rollback()

    async with TestSessionLocal() as db:
        with pytest.raises(IntegrityError):
            await db.execute(
                delete(ComposerSnapshot).where(
                    ComposerSnapshot.id == uuid.UUID(item["snapshot_id"])
                )
            )
            await db.commit()
        await db.rollback()

    async with TestSessionLocal() as db:
        await db.execute(delete(ComposedPaper).where(ComposedPaper.id == paper_id))
        await db.commit()
    state = await composer_state()
    assert state.papers == 0
    assert state.items == 0
