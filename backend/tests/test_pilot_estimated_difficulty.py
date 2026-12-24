"""Difficulty-only pilot: strict I/O boundary, one-shot invocation, and CLI isolation.

All model calls are fakes; every database test uses the guarded questionbank_test
schema. The CLI's production-database guard is exercised without connecting, and
its dry-run path is driven through a fake read-only session.
"""

from __future__ import annotations

import copy
import json
import logging
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.engine import URL

from app.config import settings
from app.llm.models import ANALYZER, ModelConfig
from app.models import (
    MetadataCallReservation,
    Question,
    QuestionMetadataAssessment,
    QuestionMetadataRun,
    QuestionType,
)
from app.services.metadata.budget import budget_state
from app.services.metadata import difficulty_pilot
from app.services.metadata.catalog import load_rubric_seed
from app.services.metadata.publishing import publish_rubric_seed
from app.services.metadata.snapshot import build_question_snapshot, resolve_course_scope
from app.services.paper_composer.estimated_difficulty import (
    estimated_difficulty_basis,
    estimated_rubric,
)
from scripts import pilot_estimated_difficulty as pilot
from tests.conftest import TestSessionLocal
from tests.test_question_metadata_concurrency import enable_metadata, make_question


def _payload(**overrides):
    payload = {
        "figures": [],
        "stem_text": "求 f(1)。",
        "options_json": None,
        "answer_text": "1",
        "solution_text": "代入即可。",
        "formulas": None,
        "question_type": "subjective",
        "course_scope": pilot.DEFAULT_SCOPE,
    }
    payload.update(overrides)
    return payload


def _levels(seed, indexes=(0, 0, 0, 0, 3, 4, 4, 4)):
    return {
        dimension.key: {
            "level": f"L{index}",
            "evidence_type": "source",
            "evidence_ref": "stem",
            "note": "题干直接给出",
            "uncertain": False,
        }
        for dimension, index in zip(seed.dimensions, indexes, strict=True)
    }


class FakeClient:
    """Fake completion with an explicit ticket budget; never performs I/O."""

    def __init__(self, data, *, tickets=1, on_call=None):
        self.config = SimpleNamespace(model="pilot-test-model")
        self.data = data
        self.tickets = tickets
        self.calls = []
        self.on_call = on_call

    async def complete_json(self, messages, **kwargs):
        if self.tickets <= 0:
            raise AssertionError("fake completion ticket budget exhausted")
        self.tickets -= 1
        self.calls.append({"messages": messages, **kwargs})
        if self.on_call is not None:
            await self.on_call()
        return SimpleNamespace(
            data=self.data,
            metrics=SimpleNamespace(prompt_tokens=11, completion_tokens=7),
        )


async def _seed_question(db, *, question_type=QuestionType.subjective, **values):
    question = await make_question(db, stage="high_school", grade="grade_10", **values)
    question.question_type = question_type
    await db.flush()
    return question


async def _publish(db, seed):
    published = await db.run_sync(
        lambda session: publish_rubric_seed(
            session, version_key=seed.version_key, seed=seed
        )
    )
    await db.commit()
    return published


async def _target_for(db, question):
    scope = await resolve_course_scope(db, question.id) or pilot.DEFAULT_SCOPE
    snapshot = await build_question_snapshot(db, question, course_scope=scope)
    return pilot.Target(
        question.id, question.version, snapshot.input_hash, scope, question.question_type.value
    )


def test_pilot_messages_builds_bounded_json_without_outside_fields():
    seed = load_rubric_seed()
    payload = _payload(question_type="choice", options_json={"A": "1"})

    messages = pilot.pilot_messages(payload, seed)

    assert messages is not None and len(messages) == 2
    system = messages[0]["content"]
    user = json.loads(messages[1]["content"])
    assert set(user) == {
        "stem_text",
        "options_json",
        "answer_text",
        "solution_text",
        "formulas",
    }
    assert "figures" not in user and "question_type" not in user
    assert "course_scope" not in user
    assert "课程口径：必修与选择性必修" in system
    assert all(dimension.key in system for dimension in seed.dimensions)
    assert "uncertain" in system and "只返回 JSON 对象" in system


@pytest.mark.parametrize(
    "overrides",
    [
        {"figures": [{"path": "question.png"}]},
        {"stem_text": ""},
        {"solution_text": "   "},
        {"question_type": "choice", "options_json": None},
        {"question_type": "choice", "options_json": {}},
    ],
)
def test_pilot_messages_skips_images_incomplete_and_choice_without_options(overrides):
    seed = load_rubric_seed()
    assert pilot.pilot_messages(_payload(**overrides), seed) is None


def test_pilot_messages_never_truncates_at_input_limit():
    seed = load_rubric_seed()
    payload = _payload()
    content = {key: payload.get(key) for key in difficulty_pilot._CONTENT_KEYS}
    base_length = len(json.dumps(content, ensure_ascii=False)) - len(payload["stem_text"])
    payload["stem_text"] = "x" * (difficulty_pilot.MAX_INPUT_CHARS - base_length)

    assert len(json.dumps(
        {key: payload.get(key) for key in difficulty_pilot._CONTENT_KEYS}, ensure_ascii=False
    )) == difficulty_pilot.MAX_INPUT_CHARS
    assert pilot.pilot_messages(payload, seed) is not None

    payload["stem_text"] += "x"
    assert pilot.pilot_messages(payload, seed) is None


def test_validate_pilot_levels_accepts_exactly_eight_complete_dimensions():
    seed = load_rubric_seed()
    entries = _levels(seed)

    assert pilot.validate_pilot_levels({"dimensions": entries}, payload=_payload(), seed=seed) == entries


def test_validate_pilot_levels_rejects_uncertain_and_outside_fields():
    seed = load_rubric_seed()
    entries = _levels(seed)

    uncertain = copy.deepcopy(entries)
    next(iter(uncertain.values()))["uncertain"] = True
    with pytest.raises(ValueError, match="uncertain_dimension"):
        pilot.validate_pilot_levels({"dimensions": uncertain}, payload=_payload(), seed=seed)

    with pytest.raises(ValueError, match="invalid_dimensions_envelope"):
        pilot.validate_pilot_levels(
            {"dimensions": entries, "total_score": 33}, payload=_payload(), seed=seed
        )

    missing = copy.deepcopy(entries)
    missing.pop(next(iter(missing)))
    with pytest.raises(ValueError, match="invalid_dimension_keys"):
        pilot.validate_pilot_levels({"dimensions": missing}, payload=_payload(), seed=seed)

    outside = copy.deepcopy(entries)
    next(iter(outside.values()))["score"] = 4
    with pytest.raises(ValueError, match="invalid_dimension_shape"):
        pilot.validate_pilot_levels({"dimensions": outside}, payload=_payload(), seed=seed)


def test_validate_pilot_levels_rejects_bad_values_and_evidence_references():
    seed = load_rubric_seed()
    entries = _levels(seed)

    bad_level = copy.deepcopy(entries)
    next(iter(bad_level.values()))["level"] = "L9"
    with pytest.raises(ValueError, match="invalid_dimension_value"):
        pilot.validate_pilot_levels({"dimensions": bad_level}, payload=_payload(), seed=seed)

    bad_type = copy.deepcopy(entries)
    next(iter(bad_type.values()))["evidence_type"] = "guess"
    with pytest.raises(ValueError, match="invalid_dimension_value"):
        pilot.validate_pilot_levels({"dimensions": bad_type}, payload=_payload(), seed=seed)

    no_answer = copy.deepcopy(entries)
    next(iter(no_answer.values()))["evidence_ref"] = "answer"
    with pytest.raises(ValueError, match="invalid_evidence_reference"):
        pilot.validate_pilot_levels(
            {"dimensions": no_answer}, payload=_payload(answer_text=None), seed=seed
        )


@pytest.mark.parametrize("note", ["", "   ", "x" * 81])
def test_validate_pilot_levels_enforces_note_length(note):
    seed = load_rubric_seed()
    entries = _levels(seed)
    next(iter(entries.values()))["note"] = note
    with pytest.raises(ValueError, match="invalid_dimension_note"):
        pilot.validate_pilot_levels({"dimensions": entries}, payload=_payload(), seed=seed)


def _candidate_question(**overrides):
    values = {
        "subject": "math",
        "stage": "high_school",
        "grade": "grade_10",
        "quality_status": "active",
        "question_type": "choice",
        "current_difficulty_assessment_id": None,
        "difficulty_review_status": None,
        "difficulty_score": None,
        "difficulty_label": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_candidate_excludes_proof_and_already_estimated_questions():
    assert pilot.candidate(_candidate_question())
    assert not pilot.candidate(_candidate_question(question_type="proof"))
    assert not pilot.candidate(
        _candidate_question(current_difficulty_assessment_id=uuid.uuid4())
    )
    assert not pilot.candidate(_candidate_question(difficulty_review_status="suggested"))
    assert not pilot.candidate(_candidate_question(difficulty_score=50))
    assert not pilot.candidate(_candidate_question(difficulty_label="中等"))


async def test_plan_excludes_proof_and_keeps_eligible_choice(
    clean_business_tables, db_session
):
    seed = load_rubric_seed()
    await _seed_question(db_session, question_type=QuestionType.proof)
    choice = await _seed_question(
        db_session, question_type=QuestionType.choice, options_json={"A": "1"}
    )
    await db_session.commit()

    targets = await pilot.plan(db_session, seed, 2)

    assert [target.question_id for target in targets] == [choice.id]


async def test_plan_keeps_single_type_candidates_and_odd_limit(
    clean_business_tables, db_session
):
    seed = load_rubric_seed()
    first = await _seed_question(db_session)
    second = await _seed_question(db_session)
    await db_session.commit()

    targets = await pilot.plan(db_session, seed, 3)

    assert {target.question_id for target in targets} == {first.id, second.id}
    assert all(target.question_type == QuestionType.subjective for target in targets)


async def test_invoke_one_success_persists_verified_estimate_and_official_state(
    clean_business_tables, db_session, monkeypatch
):
    enable_metadata(monkeypatch)
    seed = load_rubric_seed()
    published = await _publish(db_session, seed)
    question = await _seed_question(
        db_session,
        knowledge_points={"stable_id": "hs.function.definition"},
        knowledge_review_status="suggested",
        knowledge_applicability="current",
    )
    await db_session.commit()
    target = await _target_for(db_session, question)
    monkeypatch.setattr(pilot, "AsyncSessionLocal", TestSessionLocal)
    client = FakeClient({"dimensions": _levels(seed)})

    outcome, prompt_tokens, completion_tokens = await pilot.invoke_one(
        target, client, seed, rubric_id=published.id, timeout=10
    )

    assert outcome == "estimated_easy"
    assert (prompt_tokens, completion_tokens) == (11, 7)
    assert len(client.calls) == 1
    async with TestSessionLocal() as check:
        runs = (await check.scalars(select(QuestionMetadataRun))).all()
        reservations = (await check.scalars(select(MetadataCallReservation))).all()
        assessments = (await check.scalars(select(QuestionMetadataAssessment))).all()
        stored = await check.get(Question, question.id)
        assert len(runs) == len(reservations) == len(assessments) == 1
        run, reservation, assessment = runs[0], reservations[0], assessments[0]

        assert run.status == "succeeded"
        assert run.generation == 1
        assert run.lease_owner is None and run.finished_at is not None
        assert run.input_hash == target.input_hash
        assert run.question_version == target.version
        assert run.course_scope == target.scope
        assert run.config_snapshot["pilot"] == pilot.PILOT
        assert run.config_snapshot["prompt_version"] == pilot.PROMPT_VERSION
        assert run.config_snapshot["model"]["model_name"] == "pilot-test-model"
        assert run.config_snapshot["rubric"]["version_key"] == seed.version_key
        assert run.config_snapshot["rubric"]["content_hash"] == seed.content_hash

        assert reservation.status == "consumed"
        assert reservation.kind == "analyze"
        assert reservation.call_no == 1
        assert reservation.generation == 1
        assert reservation.settled_at is not None
        assert (await budget_state(check, run.id)).used_calls == 1

        assert assessment.source == "model"
        assert assessment.rubric_version_id == published.id
        assert assessment.difficulty_final_score == 33
        assert assessment.difficulty_total_score == Decimal("32.5")
        assert assessment.model_snapshot["rubric_version_key"] == seed.version_key

        assert stored.current_difficulty_assessment_id == assessment.id
        assert stored.difficulty_review_status == "suggested"
        assert stored.difficulty_applicability == "current"
        assert stored.difficulty_score == assessment.difficulty_final_score == 33
        assert stored.difficulty_label is None
        assert stored.knowledge_points == {"stable_id": "hs.function.definition"}
        assert stored.knowledge_review_status == "suggested"
        assert stored.knowledge_applicability == "current"
        assert stored.current_knowledge_assessment_id is None

        rubric_row, rubric_seed = await estimated_rubric(check)
        basis, reason = await estimated_difficulty_basis(
            check, stored, requested="estimated_easy", rubric=(rubric_row, rubric_seed)
        )
        assert reason is None and basis is not None
        assert basis["score"] == 33 and basis["band"] == "estimated_easy"
        assert basis["source"] == "model"
        assert basis["assessment_id"] == assessment.id
        assert basis["rubric_version_id"] == rubric_row.id
        assert basis["run"]["rubric_version_key"] == seed.version_key


@pytest.mark.parametrize("kind", ["uncertain", "empty", "outside"])
async def test_invoke_one_invalid_response_settles_without_estimate(
    clean_business_tables, db_session, monkeypatch, kind
):
    enable_metadata(monkeypatch)
    seed = load_rubric_seed()
    published = await _publish(db_session, seed)
    question = await _seed_question(db_session)
    await db_session.commit()
    target = await _target_for(db_session, question)
    monkeypatch.setattr(pilot, "AsyncSessionLocal", TestSessionLocal)
    data = {"dimensions": _levels(seed)}
    if kind == "uncertain":
        next(iter(data["dimensions"].values()))["uncertain"] = True
    elif kind == "empty":
        data = {"dimensions": {}}
    else:
        data["total_score"] = 33
    client = FakeClient(data)

    outcome, prompt_tokens, completion_tokens = await pilot.invoke_one(
        target, client, seed, rubric_id=published.id, timeout=10
    )

    assert outcome == "invalid_or_uncertain_response"
    assert (prompt_tokens, completion_tokens) == (11, 7)
    assert len(client.calls) == 1
    async with TestSessionLocal() as check:
        runs = (await check.scalars(select(QuestionMetadataRun))).all()
        reservations = (await check.scalars(select(MetadataCallReservation))).all()
        assessments = (await check.scalars(select(QuestionMetadataAssessment))).all()
        stored = await check.get(Question, question.id)
        assert len(runs) == len(reservations) == 1 and not assessments
        assert runs[0].status == "failed"
        assert runs[0].error_code == "invalid_or_uncertain_response"
        assert reservations[0].status == "consumed"
        assert stored.current_difficulty_assessment_id is None
        assert stored.difficulty_review_status is None
        assert stored.difficulty_applicability is None


async def test_invoke_one_reuses_existing_run_without_second_outbound(
    clean_business_tables, db_session, monkeypatch
):
    enable_metadata(monkeypatch)
    seed = load_rubric_seed()
    published = await _publish(db_session, seed)
    question = await _seed_question(db_session)
    await db_session.commit()
    target = await _target_for(db_session, question)
    monkeypatch.setattr(pilot, "AsyncSessionLocal", TestSessionLocal)
    client = FakeClient({"dimensions": {}}, tickets=2)

    first = await pilot.invoke_one(
        target, client, seed, rubric_id=published.id, timeout=10
    )
    client.data = {"dimensions": _levels(seed)}
    second = await pilot.invoke_one(
        target, client, seed, rubric_id=published.id, timeout=10
    )

    assert first[0] == "invalid_or_uncertain_response"
    assert second == ("already_exists", 0, 0)
    assert len(client.calls) == 1
    async with TestSessionLocal() as check:
        assert len((await check.scalars(select(QuestionMetadataRun))).all()) == 1
        assert len((await check.scalars(select(MetadataCallReservation))).all()) == 1
        assert not (await check.scalars(select(QuestionMetadataAssessment))).all()


async def test_invoke_one_does_not_repeat_a_successful_question(
    clean_business_tables, db_session, monkeypatch
):
    enable_metadata(monkeypatch)
    seed = load_rubric_seed()
    published = await _publish(db_session, seed)
    question = await _seed_question(db_session)
    await db_session.commit()
    target = await _target_for(db_session, question)
    monkeypatch.setattr(pilot, "AsyncSessionLocal", TestSessionLocal)
    client = FakeClient({"dimensions": _levels(seed)}, tickets=2)

    first = await pilot.invoke_one(
        target, client, seed, rubric_id=published.id, timeout=10
    )
    second = await pilot.invoke_one(
        target, client, seed, rubric_id=published.id, timeout=10
    )

    assert first[0] == "estimated_easy"
    assert second == ("source_changed", 0, 0)
    assert len(client.calls) == 1
    async with TestSessionLocal() as check:
        assert len((await check.scalars(select(QuestionMetadataRun))).all()) == 1
        assert len((await check.scalars(select(MetadataCallReservation))).all()) == 1


async def test_invoke_one_refuses_stale_source_before_outbound(
    clean_business_tables, db_session, monkeypatch
):
    enable_metadata(monkeypatch)
    seed = load_rubric_seed()
    published = await _publish(db_session, seed)
    question = await _seed_question(db_session)
    await db_session.commit()
    target = await _target_for(db_session, question)
    question.stem_text = "改过的题干"
    await db_session.commit()
    monkeypatch.setattr(pilot, "AsyncSessionLocal", TestSessionLocal)
    client = FakeClient({"dimensions": _levels(seed)})

    outcome, prompt_tokens, completion_tokens = await pilot.invoke_one(
        target, client, seed, rubric_id=published.id, timeout=10
    )

    assert outcome == "source_changed"
    assert (prompt_tokens, completion_tokens) == (0, 0)
    assert not client.calls
    async with TestSessionLocal() as check:
        assert not (await check.scalars(select(QuestionMetadataRun))).all()
        assert not (await check.scalars(select(MetadataCallReservation))).all()


async def test_invoke_one_rolls_back_when_source_changes_during_call(
    clean_business_tables, db_session, monkeypatch
):
    enable_metadata(monkeypatch)
    seed = load_rubric_seed()
    published = await _publish(db_session, seed)
    question = await _seed_question(db_session)
    await db_session.commit()
    target = await _target_for(db_session, question)
    monkeypatch.setattr(pilot, "AsyncSessionLocal", TestSessionLocal)

    async def mutate_source():
        async with TestSessionLocal() as other:
            stored = await other.get(Question, question.id)
            stored.stem_text = stored.stem_text + "（改动）"
            await other.commit()

    client = FakeClient({"dimensions": _levels(seed)}, on_call=mutate_source)

    outcome, _, _ = await pilot.invoke_one(
        target, client, seed, rubric_id=published.id, timeout=10
    )

    assert outcome == "source_changed"
    assert len(client.calls) == 1
    async with TestSessionLocal() as check:
        runs = (await check.scalars(select(QuestionMetadataRun))).all()
        reservations = (await check.scalars(select(MetadataCallReservation))).all()
        stored = await check.get(Question, question.id)
        assert len(runs) == len(reservations) == 1
        assert runs[0].status == "failed"
        assert runs[0].error_code == "source_changed"
        assert reservations[0].status == "consumed"
        assert not (await check.scalars(select(QuestionMetadataAssessment))).all()
        assert stored.current_difficulty_assessment_id is None


async def test_invoke_one_rolls_back_assessment_when_post_save_verification_fails(
    clean_business_tables, db_session, monkeypatch
):
    enable_metadata(monkeypatch)
    seed = load_rubric_seed()
    published = await _publish(db_session, seed)
    question = await _seed_question(db_session)
    await db_session.commit()
    target = await _target_for(db_session, question)
    monkeypatch.setattr(pilot, "AsyncSessionLocal", TestSessionLocal)

    async def unusable(db, question, *, requested, rubric):
        return None, "forced_unusable"

    monkeypatch.setattr(pilot, "estimated_difficulty_basis", unusable)
    client = FakeClient({"dimensions": _levels(seed)})

    with pytest.raises(RuntimeError, match="estimate_unusable"):
        await pilot.invoke_one(
            target, client, seed, rubric_id=published.id, timeout=10
        )

    async with TestSessionLocal() as check:
        runs = (await check.scalars(select(QuestionMetadataRun))).all()
        reservations = (await check.scalars(select(MetadataCallReservation))).all()
        stored = await check.get(Question, question.id)
        assert len(runs) == len(reservations) == 1
        assert runs[0].status == "failed"
        assert runs[0].error_code == "source_changed"
        assert reservations[0].status == "consumed"
        assert not (await check.scalars(select(QuestionMetadataAssessment))).all()
        assert stored.current_difficulty_assessment_id is None
        assert stored.difficulty_review_status is None


async def test_main_refuses_test_database_before_connecting(monkeypatch):
    monkeypatch.setattr(settings, "METADATA_ANALYSIS_ENABLED", False)
    monkeypatch.setattr(
        pilot,
        "async_engine",
        SimpleNamespace(
            url=URL.create(
                "postgresql+asyncpg",
                username="tester",
                password="db-secret",
                host="127.0.0.1",
                database="questionbank_test",
            )
        ),
    )

    with pytest.raises(
        RuntimeError, match="unexpected_database_or_global_analysis_enabled"
    ):
        await pilot.main(SimpleNamespace(limit=2, apply=None))


async def test_main_apply_checks_main_tree_gate_before_any_connection(monkeypatch):
    called = False

    def gate():
        nonlocal called
        called = True
        raise RuntimeError("expected_main_backend_workdir")

    monkeypatch.setattr(pilot, "main_runtime", gate)

    with pytest.raises(RuntimeError, match="expected_main_backend_workdir"):
        await pilot.main(SimpleNamespace(limit=2, apply="sha256-plan"))

    assert called


async def test_main_config_failure_does_not_log_credentials(monkeypatch, caplog):
    fake_engine = SimpleNamespace(
        url=URL.create(
            "postgresql+asyncpg",
            username="tester",
            password="db-secret",
            host="127.0.0.1",
            database="questionbank",
        )
    )
    monkeypatch.setattr(pilot, "async_engine", fake_engine)
    monkeypatch.setattr(settings, "METADATA_ANALYSIS_ENABLED", False)
    secret = "sk-pilot-secret"
    config = ModelConfig(
        role=ANALYZER,
        api_url="https://user:pass@example.com/v1",
        api_key=secret,
        model="pilot-model",
        temperature=0,
        max_tokens=10,
        timeout=10,
        max_attempts=1,
    )
    monkeypatch.setattr(pilot, "resolve_model_config", lambda role: config)

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(RuntimeError, match="configured_analyzer_unavailable"):
            await pilot.main(SimpleNamespace(limit=2, apply=None))

    assert secret not in caplog.text
    assert "user:pass" not in caplog.text


class _FakeTransaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False


class _FakeSession:
    def __init__(self):
        self.statements = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    def begin(self):
        return _FakeTransaction()

    async def execute(self, statement):
        self.statements.append(str(statement))

    async def scalar(self, statement):
        assert "current_database" in str(statement)
        return "questionbank"


async def test_main_dry_run_prints_plan_without_credentials(
    monkeypatch, capsys
):
    fake_engine = SimpleNamespace(
        url=URL.create(
            "postgresql+asyncpg",
            username="tester",
            password="db-secret",
            host="127.0.0.1",
            database="questionbank",
        )
    )
    monkeypatch.setattr(pilot, "async_engine", fake_engine)
    monkeypatch.setattr(settings, "METADATA_ANALYSIS_ENABLED", False)
    monkeypatch.setattr(pilot, "AsyncSessionLocal", _FakeSession)
    target = pilot.Target(
        uuid.uuid4(), 1, "a" * 64, pilot.DEFAULT_SCOPE, "subjective"
    )

    async def fake_plan(db, seed, limit):
        return [target]

    monkeypatch.setattr(pilot, "plan", fake_plan)
    secret = "sk-pilot-secret"
    config = ModelConfig(
        role=ANALYZER,
        api_url="http://127.0.0.1:8000/v1/chat/completions",
        api_key=secret,
        model="pilot-model",
        temperature=0,
        max_tokens=10,
        timeout=10,
        max_attempts=1,
    )
    monkeypatch.setattr(pilot, "resolve_model_config", lambda role: config)

    await pilot.main(SimpleNamespace(limit=2, apply=None))

    output = capsys.readouterr().out
    summary = json.loads(output.strip().splitlines()[-1])
    assert summary["mode"] == "dry-run"
    assert summary["planned"] == 1
    assert summary["max_calls"] == 1
    assert summary["by_type"] == {"subjective": 1}
    assert len(summary["plan_sha256"]) == 64
    assert secret not in output
