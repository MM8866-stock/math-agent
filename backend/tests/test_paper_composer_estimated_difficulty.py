"""组卷按估计难度筛选：分档边界、缺估计排除、部分/空结果与保存时重核冻结依据。

真实元数据管线（假网关）产出评估与运行快照，避免手写与生产不一致的评估行。
"""

from __future__ import annotations

import copy
import uuid
import pytest

from app.models import Question, QuestionMetadataAssessment, QuestionMetadataRun
from app.schemas.paper_composer import ComposerConditions
from app.services.metadata.catalog import load_rubric_seed
from app.services.metadata.snapshot import current_snapshot_hash
from app.services.metadata.scoring import (
    ScoreSummary,
    serialize_dimension_scores,
    summarize_scores,
)
from app.services.paper_composer.repository import eligible_candidates
from tests.conftest import TEST_DATABASE_NAME
from tests.paper_composer_api_support import (
    error_code,
    generate,
    save,
)
from tests.paper_composer_support import build_body
from tests.test_question_metadata_pipeline import (
    CASES,
    FakeGateway,
    _prepare,
    _run_pipeline,
)
from tests.test_question_metadata_concurrency import make_question, start_run
from tests.conftest import TestSessionLocal

pytestmark = pytest.mark.usefixtures("clean_business_tables")

EASY = (0, 0, 0, 0, 3, 4, 4, 4)  # 32.5 -> 33，易档上界
MEDIUM_LOW = (0, 0, 0, 0, 4, 4, 4, 3)  # 33.75 -> 34，中档下界
MEDIUM_HIGH = (0, 0, 4, 4, 4, 4, 4, 4)  # 65.0 -> 65
MEDIUM_ROUND_DOWN = (0, 1, 3, 4, 4, 4, 4, 4)  # 66.25 -> 66，仍属中档
HARD = (0, 1, 4, 4, 3, 4, 4, 4)  # 67.5 -> 68，难档可达下界
ZERO = (0, 0, 0, 0, 0, 0, 0, 0)
FULL = (4, 4, 4, 4, 4, 4, 4, 4)


@pytest.fixture(scope="module", autouse=True)
def _guard_test_database() -> None:
    """只允许隔离库；生产库名不进入本模块任何 SQL 目标。"""

    assert TEST_DATABASE_NAME == "questionbank_test"


async def _prepare_environment(db, monkeypatch) -> None:
    await _prepare(db, monkeypatch)


def _levels(combo: tuple[int, ...]) -> dict[str, dict]:
    seed = load_rubric_seed()
    return {
        dimension.key: {
            "level": f"L{combo[index]}",
            "uncertain": False,
            "evidence_type": "derived",
            "evidence_ref": "stem",
            "note": None,
        }
        for index, dimension in enumerate(seed.dimensions)
    }


async def _create_estimated_question(db, combo: tuple[int, ...], *, review_status: str = "suggested"):
    question = await make_question(db, stage="high_school", grade="grade_10")
    run = await start_run(db, question)
    payload = copy.deepcopy(CASES["plain_with_source_tag"])
    payload["difficulty"] = {
        dimension.key: {
            "level": f"L{combo[index]}",
            "evidence_type": "derived",
            "evidence_refs": ["stem"],
            "note": None,
        }
        for index, dimension in enumerate(load_rubric_seed().dimensions)
    }
    result = await _run_pipeline(db, run, FakeGateway(payload))
    assert result.status == "succeeded", getattr(result, "error_message", None)
    await db.refresh(question)
    question.difficulty_review_status = review_status
    await db.commit()
    return question


async def _seed_questions(monkeypatch, combos: list[tuple[int, ...]]) -> list[uuid.UUID]:
    async with TestSessionLocal() as db:
        await _prepare_environment(db, monkeypatch)
        ids = []
        for combo in combos:
            question = await _create_estimated_question(db, combo)
            ids.append(question.id)
        return ids


async def _plain_question(db) -> Question:
    question = await make_question(db, stage="high_school", grade="grade_10")
    await db.commit()
    return question


async def _rewrite_assessment(db, assessment_id, combo: tuple[int, ...]) -> ScoreSummary:
    """模拟复核后评估正文变化：只改评估行，不触碰题目版本。"""

    summary = summarize_scores(load_rubric_seed(), _levels(combo))
    dimensions = serialize_dimension_scores(summary)
    assessment = await db.get(QuestionMetadataAssessment, assessment_id)
    assert assessment is not None
    assessment.difficulty_result = {"dimensions": dimensions}
    assessment.difficulty_total_score = summary.total_score
    assessment.difficulty_final_score = summary.rounded_total
    assessment.difficulty_label = summary.label
    computed = dict(assessment.computed_result)
    computed["difficulty"] = {
        "dimensions": dimensions,
        "uncertain_dimensions": [],
    }
    assessment.computed_result = computed
    return summary


# --- 分档边界（服务层） ---------------------------------------------------


@pytest.mark.parametrize(
    ("combo", "expected_band", "expected_score"),
    [
        (ZERO, "estimated_easy", 0),
        (EASY, "estimated_easy", 33),
        (MEDIUM_LOW, "estimated_medium", 34),
        (MEDIUM_HIGH, "estimated_medium", 65),
        (MEDIUM_ROUND_DOWN, "estimated_medium", 66),
        (HARD, "estimated_hard", 68),
        (FULL, "estimated_hard", 100),
    ],
)
async def test_estimated_band_uses_rounded_score_bounds(
    db_session, monkeypatch, combo, expected_band, expected_score
) -> None:
    await _prepare_environment(db_session, monkeypatch)
    question = await _create_estimated_question(db_session, combo)

    pool = await eligible_candidates(
        db_session, ComposerConditions(difficulty=expected_band, counts={"subjective": 1})
    )

    assert [candidate.question_id for candidate in pool.candidates] == [question.id]
    basis = pool.matching_basis_by_question[question.id]["estimated_difficulty"]
    assert basis["band"] == expected_band
    assert basis["score"] == expected_score
    assert basis["score_range"] == {
        "min": 0 if expected_band == "estimated_easy" else (34 if expected_band == "estimated_medium" else 67),
        "max": 33 if expected_band == "estimated_easy" else (66 if expected_band == "estimated_medium" else 100),
    }
    assert basis["rounding"] == "ROUND_HALF_UP"
    assert len(basis["dimensions"]) == 8
    assert basis["source"] == "model"
    assert basis["run"]["rubric_version_key"] == "hs_math_rubric_v1"


# --- 缺估计排除 -----------------------------------------------------------


async def test_question_without_estimate_is_excluded_with_reason(db_session, monkeypatch) -> None:
    await _prepare_environment(db_session, monkeypatch)
    question = await _plain_question(db_session)

    pool = await eligible_candidates(
        db_session, ComposerConditions(difficulty="estimated_easy", counts={"subjective": 1})
    )

    assert pool.candidates == ()
    assert pool.diagnostics["estimated_difficulty_not_reviewed"] == 1
    assert question.id not in pool.matching_basis_by_question


async def test_any_does_not_read_or_require_estimates(db_session, monkeypatch) -> None:
    await _prepare_environment(db_session, monkeypatch)
    estimated = await _create_estimated_question(db_session, EASY)
    plain = await _plain_question(db_session)

    pool = await eligible_candidates(
        db_session, ComposerConditions(difficulty="any", counts={"subjective": 2})
    )

    assert {candidate.question_id for candidate in pool.candidates} == {estimated.id, plain.id}
    assert "estimated_difficulty" not in pool.matching_basis_by_question[estimated.id]
    assert "estimated_difficulty" not in pool.matching_basis_by_question[plain.id]
    assert pool.diagnostics == {}


# --- 部分与空结果 ---------------------------------------------------------


async def test_selection_is_partial_or_empty_by_estimated_band(db_session, monkeypatch) -> None:
    await _prepare_environment(db_session, monkeypatch)
    easy = await _create_estimated_question(db_session, EASY)
    hard = await _create_estimated_question(db_session, HARD)

    easy_pool = await eligible_candidates(
        db_session, ComposerConditions(difficulty="estimated_easy", counts={"subjective": 2})
    )
    assert [candidate.question_id for candidate in easy_pool.candidates] == [easy.id]
    assert easy_pool.diagnostics["estimated_difficulty_not_matched"] == 1

    medium_pool = await eligible_candidates(
        db_session, ComposerConditions(difficulty="estimated_medium", counts={"subjective": 1})
    )
    assert medium_pool.candidates == ()
    assert medium_pool.diagnostics["estimated_difficulty_not_matched"] == 2
    assert hard.id not in medium_pool.matching_basis_by_question


async def test_api_returns_partial_and_empty_without_relaxing_band(
    composer_client, monkeypatch
) -> None:
    await _seed_questions(monkeypatch, [EASY, HARD])

    partial_body = build_body(subjective=2)
    partial_body["conditions"]["difficulty"] = "estimated_easy"
    partial = await generate(composer_client, partial_body)
    assert partial.status_code == 200, partial.text
    partial_payload = partial.json()
    assert partial_payload["result_status"] == "partial"
    subjective_counts = partial_payload["counts"]["subjective"]
    assert subjective_counts["requested"] == 2
    assert subjective_counts["actual"] == 1
    assert subjective_counts["shortfall"] == 1
    assert len(partial_payload["preview"]["items"]) == 1

    empty_body = build_body(subjective=1)
    empty_body["conditions"]["difficulty"] = "estimated_medium"
    empty = await generate(composer_client, empty_body)
    assert empty.status_code == 200, empty.text
    empty_payload = empty.json()
    assert empty_payload["result_status"] == "empty"
    assert empty_payload["preview"] is None


# --- 保存时重核冻结依据 ---------------------------------------------------


async def test_save_rejects_when_estimated_basis_changed_after_preview(
    composer_client, monkeypatch
) -> None:
    [question_id] = await _seed_questions(monkeypatch, [EASY])

    body = build_body(subjective=1)
    body["conditions"]["difficulty"] = "estimated_easy"
    generated = await generate(composer_client, body)
    assert generated.status_code == 200, generated.text
    preview = generated.json()["preview"]
    item = preview["items"][0]
    frozen = item["snapshot"]["matching_basis"]["estimated_difficulty"]
    assert frozen["band"] == "estimated_easy"
    assert frozen["score"] == 33

    async with TestSessionLocal() as db:
        before = (await db.get(Question, question_id)).version
        hard_summary = await _rewrite_assessment(db, frozen["assessment_id"], HARD)
        await db.commit()
    assert hard_summary.rounded_total == 68

    async with TestSessionLocal() as db:
        question = await db.get(Question, question_id)
        after = question.version
        assert after == before, "本用例只改评估行，不应触发题目版本变化"
        # 题面与元数据未变：输入哈希仍与冻结依据一致，冲突只能来自难度分档变化。
        assert (
            await current_snapshot_hash(
                db, question, course_scope=frozen["course_scope"]
            )
            == frozen["input_hash"]
        )
        easy_pool = await eligible_candidates(
            db, ComposerConditions(difficulty="estimated_easy", counts={"subjective": 1})
        )
        assert easy_pool.candidates == ()
        assert easy_pool.diagnostics["estimated_difficulty_not_matched"] == 1
        hard_pool = await eligible_candidates(
            db, ComposerConditions(difficulty="estimated_hard", counts={"subjective": 1})
        )
        assert [candidate.question_id for candidate in hard_pool.candidates] == [question_id]
        assert hard_pool.matching_basis_by_question[question_id]["estimated_difficulty"]["score"] == 68

    response = await save(composer_client, preview["id"], preview["preview_hash"])
    assert response.status_code == 409, response.text
    assert error_code(response) == "VERSION_CONFLICT"


async def test_save_keeps_preview_when_estimated_basis_unchanged(
    composer_client, monkeypatch
) -> None:
    await _seed_questions(monkeypatch, [EASY])

    body = build_body(subjective=1)
    body["conditions"]["difficulty"] = "estimated_easy"
    generated = await generate(composer_client, body)
    assert generated.status_code == 200, generated.text
    preview = generated.json()["preview"]

    response = await save(composer_client, preview["id"], preview["preview_hash"])
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "saved"

async def test_save_rejects_when_same_band_basis_details_changed(
    composer_client, monkeypatch
) -> None:
    [question_id] = await _seed_questions(monkeypatch, [EASY])

    body = build_body(subjective=1)
    body["conditions"]["difficulty"] = "estimated_easy"
    generated = await generate(composer_client, body)
    assert generated.status_code == 200, generated.text
    preview = generated.json()["preview"]
    frozen = preview["items"][0]["snapshot"]["matching_basis"]["estimated_difficulty"]
    assert frozen["score"] == 33

    async with TestSessionLocal() as db:
        before = (await db.get(Question, question_id)).version
        summary = await _rewrite_assessment(db, frozen["assessment_id"], ZERO)
        await db.commit()
    assert summary.rounded_total == 0

    async with TestSessionLocal() as db:
        question = await db.get(Question, question_id)
        assert question.version == before
        assert (
            await current_snapshot_hash(db, question, course_scope=frozen["course_scope"])
            == frozen["input_hash"]
        )
        pool = await eligible_candidates(
            db, ComposerConditions(difficulty="estimated_easy", counts={"subjective": 1})
        )
        assert [candidate.question_id for candidate in pool.candidates] == [question_id]
        assert pool.matching_basis_by_question[question_id]["estimated_difficulty"]["score"] == 0

    response = await save(composer_client, preview["id"], preview["preview_hash"])
    assert response.status_code == 409, response.text
    assert error_code(response) == "VERSION_CONFLICT"

async def test_forged_run_rubric_provenance_is_excluded(db_session, monkeypatch) -> None:
    await _prepare_environment(db_session, monkeypatch)
    question = await _create_estimated_question(db_session, EASY)
    assessment = await db_session.get(
        QuestionMetadataAssessment, question.current_difficulty_assessment_id
    )
    run = await db_session.get(QuestionMetadataRun, assessment.run_id)
    config = dict(run.config_snapshot)
    config["rubric"] = {**config["rubric"], "version_key": "forged_rubric"}
    run.config_snapshot = config
    await db_session.commit()

    pool = await eligible_candidates(
        db_session, ComposerConditions(difficulty="estimated_easy", counts={"subjective": 1})
    )

    assert pool.candidates == ()
    assert pool.diagnostics["estimated_difficulty_run_untrusted"] == 1
