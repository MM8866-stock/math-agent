import pytest
from sqlalchemy import select

from app.models.question_draft import ClassificationStatus, QuestionDraft
from app.models.topic import Topic
from app.services.classification_service import (
    ensure_default_taxonomy,
    load_active_rubric,
    score_difficulty,
)


@pytest.mark.asyncio
async def test_topics_seed_has_101_items(client):
    res = await client.get("/api/v1/topics", params={"subject": "math"})
    assert res.status_code == 200
    chapters = res.json()["chapters"]
    assert sum(len(chapter["topics"]) for chapter in chapters) == 101


@pytest.mark.asyncio
async def test_difficulty_scoring_uses_backend_rubric(db_session):
    await db_session.run_sync(ensure_default_taxonomy)
    rubric = await db_session.run_sync(load_active_rubric)
    features = {
        "selected_levels": {
            dimension["key"]: dimension["levels"][0]["value"]
            for dimension in rubric["dimensions"]
        },
        "evidence": {},
    }
    result = score_difficulty(features, rubric)
    assert result["score"] == 0
    assert result["difficulty"] == 1
    assert result["fine_label"] == "入门"


@pytest.mark.asyncio
async def test_publish_preserves_classification_fields(client, db_session, seed_drafts):
    await db_session.run_sync(ensure_default_taxonomy)
    topic = (
        await db_session.execute(select(Topic).where(Topic.subject == "math").limit(1))
    ).scalar_one()
    draft = await db_session.get(QuestionDraft, seed_drafts[0])
    draft.primary_topic_id = topic.id
    draft.knowledge_points = [
        {
            "topic_id": str(topic.id),
            "name": topic.name,
            "chapter": topic.chapter,
            "role": "primary",
        }
    ]
    draft.difficulty = 2
    draft.difficulty_score = 55
    draft.difficulty_label = "中等"
    draft.classification_status = ClassificationStatus.confirmed
    await db_session.flush()

    res = await client.post(
        f"/api/v1/question-drafts/{seed_drafts[0]}/publish",
        json={"subject": "math"},
    )
    assert res.status_code == 201
    question_id = res.json()["question_id"]

    detail = await client.get(f"/api/v1/questions/{question_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["primary_topic_id"] == str(topic.id)
    assert body["knowledge_points"][0]["name"] == topic.name
    assert body["difficulty"] == 2
    assert body["difficulty_score"] == 55

    search = await client.get(
        "/api/v1/questions/search",
        params={"topic_id": str(topic.id), "difficulty": 2},
    )
    assert search.status_code == 200
    assert search.json()["total"] >= 1


@pytest.mark.asyncio
async def test_math_publish_requires_confirmed_or_skipped_classification(client, db_session, seed_drafts):
    draft = await db_session.get(QuestionDraft, seed_drafts[1])
    draft.classification_status = ClassificationStatus.suggested
    await db_session.flush()

    res = await client.post(
        f"/api/v1/question-drafts/{seed_drafts[1]}/publish",
        json={"subject": "math"},
    )
    assert res.status_code == 422
    assert "classification" in res.json()["error"]["message"]
