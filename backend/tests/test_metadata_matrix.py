"""高中数学三维矩阵难度（hs_math_matrix_v2）与计分/发布/管线/接口测试。"""

from __future__ import annotations

import copy
from decimal import Decimal
import json

import pytest
from sqlalchemy import select

from app.models import DifficultyRubric
from app.models.question_metadata import QuestionMetadataAssessment
from app.services.metadata.catalog import LEVEL_ORDER, load_rubric_seed
from app.services.metadata.matrix import (
    MATRIX_KEYS,
    MATRIX_VERSION,
    load_matrix_seed,
    matrix_label,
)
from app.services.metadata.publishing import publish_rubric_seed
from app.services.metadata.scoring import serialize_dimension_scores, summarize_scores
from app.utils.errors import BusinessError

# 独立真值表：行 T（thinking: L0..L4），列 C（computation: L0..L4）-> 基础等级数字 0..3
_BASE_LEVEL_TABLE = (
    "00122",
    "00122",
    "11123",
    "22233",
    "33333",
)
# 行 基础等级（0..3），列 K（knowledge: L0..L4）-> 终评等级数字 0..3
_FINAL_LEVEL_TABLE = (
    "00012",
    "11122",
    "22223",
    "33333",
)
_DIGIT_TO_LABEL = {
    "0": "简单",
    "1": "中等",
    "2": "较难",
    "3": "极难",
}


def _expected_matrix_label(knowledge: str, computation: str, thinking: str) -> str:
    k_idx = LEVEL_ORDER.index(knowledge)
    c_idx = LEVEL_ORDER.index(computation)
    t_idx = LEVEL_ORDER.index(thinking)
    base_digit = int(_BASE_LEVEL_TABLE[t_idx][c_idx])
    final_digit = _FINAL_LEVEL_TABLE[base_digit][k_idx]
    return _DIGIT_TO_LABEL[final_digit]


def _matrix_levels(
    knowledge: str = "L1",
    computation: str = "L1",
    thinking: str = "L1",
    *,
    overrides: dict[str, dict] | None = None,
) -> dict[str, dict]:
    raw = {
        "knowledge": knowledge,
        "computation": computation,
        "thinking": thinking,
    }
    payload = {
        key: {
            "level": level,
            "uncertain": False,
            "evidence_type": "source",
            "evidence_ref": "stem",
            "note": f"{key} 依据",
        }
        for key, level in raw.items()
    }
    if overrides:
        payload.update(overrides)
    return payload


def test_matrix_constants_and_seed():
    assert MATRIX_VERSION == "hs_math_matrix_v2"
    assert tuple(MATRIX_KEYS) == ("knowledge", "computation", "thinking")

    seed = load_matrix_seed()
    assert seed.version_key == MATRIX_VERSION
    assert [dim.key for dim in seed.dimensions] == ["knowledge", "computation", "thinking"]
    for dim in seed.dimensions:
        assert tuple(lvl.value for lvl in dim.levels) == LEVEL_ORDER


@pytest.mark.parametrize(
    ("knowledge", "computation", "thinking"),
    [(k, c, t) for k in LEVEL_ORDER for c in LEVEL_ORDER for t in LEVEL_ORDER],
)
def test_matrix_label_exhaustive_125(knowledge: str, computation: str, thinking: str):
    expected = _expected_matrix_label(knowledge, computation, thinking)
    assert matrix_label(knowledge, computation, thinking) == expected


@pytest.mark.parametrize(
    ("knowledge", "computation", "thinking"),
    [
        ("L5", "L0", "L0"),
        ("L0", "L5", "L0"),
        ("L0", "L0", "L5"),
        ("", "L1", "L1"),
        ("L1", "invalid", "L1"),
    ],
)
def test_matrix_label_rejects_invalid_levels(knowledge: str, computation: str, thinking: str):
    with pytest.raises(BusinessError):
        matrix_label(knowledge, computation, thinking)


def test_summarize_scores_matrix_returns_null_scores_and_label():
    seed = load_matrix_seed()
    summary = summarize_scores(seed, _matrix_levels("L4", "L2", "L3"))

    assert summary.label == _expected_matrix_label("L4", "L2", "L3")
    assert summary.total_score is None
    assert summary.rounded_total is None
    assert summary.uncertain_dimensions == ()
    assert all(dim.score is None for dim in summary.dimensions)

    serialized = serialize_dimension_scores(summary)
    assert [item["key"] for item in serialized] == ["knowledge", "computation", "thinking"]
    assert all(item["score"] is None for item in serialized)


def test_summarize_scores_matrix_uncertain_returns_pending_label():
    seed = load_matrix_seed()
    levels = _matrix_levels(
        "L2",
        "L2",
        "L2",
        overrides={
            "thinking": {
                "level": None,
                "uncertain": True,
                "evidence_type": "derived",
                "evidence_ref": "step:1",
                "note": "条件不足以判定思维转化层级",
            }
        },
    )
    summary = summarize_scores(seed, levels)

    assert summary.label is None
    assert summary.total_score is None
    assert summary.rounded_total is None
    assert summary.scored is False
    assert summary.uncertain_dimensions == ("thinking",)


def test_summarize_scores_matrix_rejects_missing_extra_and_illegal():
    seed = load_matrix_seed()

    missing = _matrix_levels()
    missing.pop("thinking")
    with pytest.raises(BusinessError):
        summarize_scores(seed, missing)

    extra = _matrix_levels()
    extra["reasoning_depth"] = {
        "level": "L1",
        "uncertain": False,
        "evidence_type": "source",
        "evidence_ref": "stem",
    }
    with pytest.raises(BusinessError):
        summarize_scores(seed, extra)

    illegal_level = _matrix_levels()
    illegal_level["knowledge"]["level"] = "L9"
    with pytest.raises(BusinessError):
        summarize_scores(seed, illegal_level)

    uncertain_with_level = _matrix_levels()
    uncertain_with_level["computation"] = {
        "level": "L1",
        "uncertain": True,
        "evidence_type": "source",
        "evidence_ref": "stem",
    }
    with pytest.raises(BusinessError):
        summarize_scores(seed, uncertain_with_level)


def test_legacy_eight_dimension_scoring_unaffected():
    legacy = load_rubric_seed()
    levels = {
        dim.key: {"level": "L2", "evidence_type": "source", "evidence_ref": "stem"}
        for dim in legacy.dimensions
    }
    summary = summarize_scores(legacy, levels)
    assert len(summary.dimensions) == 8
    assert summary.total_score == Decimal("50.00")
    assert summary.rounded_total == 50
    assert summary.label is None


@pytest.mark.usefixtures("clean_business_tables")
async def test_matrix_publish_and_full_processing_pipeline(db_session):
    from tests.test_question_processing_pipeline import (
        FakeGateway,
        VALID_CARD,
        enqueue,
        make_question,
        run,
        seed_binding,
        seed_catalog,
        vector,
    )
    from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
    from app.clients.split_constants import SOLUTION_GENERATION_PURPOSE

    first = await db_session.run_sync(
        lambda sync: publish_rubric_seed(sync, version_key=MATRIX_VERSION)
    )
    second = await db_session.run_sync(
        lambda sync: publish_rubric_seed(sync, version_key=MATRIX_VERSION)
    )
    assert first.created is True
    assert second.created is False
    assert first.version_key == MATRIX_VERSION
    assert first.dimension_count == 3

    rubric = await db_session.scalar(
        select(DifficultyRubric).where(DifficultyRubric.version_key == MATRIX_VERSION)
    )
    assert rubric is not None
    assert rubric.is_published is True

    await seed_catalog(db_session)
    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE)
    await seed_binding(db_session, QUESTION_EMBEDDING_PURPOSE, model_name="embedding-model")
    question = await make_question(db_session)

    queued = await enqueue(db_session, question)
    assert queued.config_snapshot["rubric_version_key"] == MATRIX_VERSION

    card = copy.deepcopy(VALID_CARD)
    card["difficulty"] = _matrix_levels("L4", "L2", "L3")
    card["entry"] = "先观察两集合元素特征"
    card["verification"] = "代入元素验证交集定义"
    card["pitfall"] = "注意空集边界"

    gateway = FakeGateway(chat=[card], embed=[vector()])
    status = await run(db_session, queued.id, gateway)
    assert status == "ready"

    sent = json.loads(gateway.chat_calls[0]["messages"][1]["content"][0]["text"])
    assert set(sent["output_schema"]["properties"]["difficulty"]["required"]) == set(MATRIX_KEYS)

    await db_session.refresh(question)
    expected_label = _expected_matrix_label("L4", "L2", "L3")
    assert question.difficulty_score is None
    assert question.difficulty_label == expected_label
    assert question.difficulty_rubric_id == rubric.id

    assessment = await db_session.scalar(
        select(QuestionMetadataAssessment).where(
            QuestionMetadataAssessment.question_id == question.id,
        )
    )
    assert assessment is not None
    assert assessment.difficulty_total_score is None
    assert assessment.difficulty_final_score is None
    assert assessment.difficulty_label == expected_label


@pytest.mark.usefixtures("clean_business_tables")
async def test_matrix_api_returns_scheme_and_difficulty_label(client, db_session):
    from tests.test_question_processing_pipeline import (
        FakeGateway,
        VALID_CARD,
        enqueue,
        make_question,
        run,
        seed_binding,
        seed_catalog,
        vector,
    )
    from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
    from app.clients.split_constants import SOLUTION_GENERATION_PURPOSE

    await db_session.run_sync(
        lambda sync: publish_rubric_seed(sync, version_key=MATRIX_VERSION)
    )
    await seed_catalog(db_session)
    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE)
    await seed_binding(db_session, QUESTION_EMBEDDING_PURPOSE, model_name="embedding-model")
    question = await make_question(db_session)

    queued = await enqueue(db_session, question)
    card = copy.deepcopy(VALID_CARD)
    card["difficulty"] = _matrix_levels("L3", "L1", "L2")
    assert await run(db_session, queued.id, FakeGateway(chat=[card], embed=[vector()])) == "ready"

    expected_label = _expected_matrix_label("L3", "L1", "L2")
    metadata_res = await client.get(f"/api/v1/questions/{question.id}/metadata")
    assert metadata_res.status_code == 200
    metadata_body = metadata_res.json()
    difficulty_entry = metadata_body["dimensions"]["difficulty"]
    assert difficulty_entry["difficulty"]["scheme"] == "matrix_v2"
    assert difficulty_entry["difficulty"]["label"] == expected_label
    assert difficulty_entry["difficulty"]["total_score"] is None
    assert difficulty_entry["difficulty"]["final_score"] is None
    assert difficulty_entry["current_assessment"]["difficulty_scheme"] == "matrix_v2"
    assert difficulty_entry["current_assessment"]["difficulty_label"] == expected_label

    run_id = metadata_body["latest_run"]["id"]
    run_res = await client.get(f"/api/v1/questions/{question.id}/metadata-runs/{run_id}")
    assert run_res.status_code == 200
    run_assessment = run_res.json()["assessment"]
    assert run_assessment["difficulty_scheme"] == "matrix_v2"
    assert run_assessment["difficulty_label"] == expected_label
    assert run_assessment["difficulty_total_score"] is None
    assert run_assessment["difficulty_final_score"] is None
    assert len(run_assessment["difficulty_dimensions"]) == 3


@pytest.mark.usefixtures("clean_business_tables")
async def test_tampered_frozen_matrix_rubric_blocks_model_call(db_session):
    from tests.test_question_processing_pipeline import (
        FakeGateway,
        enqueue,
        make_question,
        run,
        seed_binding,
        seed_catalog,
    )
    from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
    from app.clients.split_constants import SOLUTION_GENERATION_PURPOSE
    from app.models.question_processing import QuestionProcessingRun

    await db_session.run_sync(
        lambda sync: publish_rubric_seed(sync, version_key=MATRIX_VERSION)
    )
    await seed_catalog(db_session)
    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE)
    await seed_binding(db_session, QUESTION_EMBEDDING_PURPOSE, model_name="embedding-model")
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)

    row = await db_session.get(QuestionProcessingRun, queued.id)
    tampered = copy.deepcopy(row.config_snapshot)
    tampered["rubric_hash"] = "tampered-hash"
    row.config_snapshot = tampered
    await db_session.commit()

    gateway = FakeGateway()
    status = await run(db_session, queued.id, gateway)
    assert status == "failed"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code == "rubric_unavailable"
    assert gateway.chat_calls == []
