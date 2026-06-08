import pytest
from sqlalchemy import select

from app.models.question_draft import (
    ClassificationStatus,
    ContentStatus,
    MetadataStatus,
    QuestionDraft,
)
from app.models.question_metadata_suggestion import (
    MetadataSuggestionStatus,
    QuestionMetadataSuggestion,
)
from app.models.topic import Topic
from app.services import classification_service
from app.services.classification_service import (
    apply_classification_to_draft,
    ensure_default_taxonomy,
    load_active_rubric,
    score_difficulty,
    select_candidate_topics,
)
from app.services.ingestion_quality import evaluate_content_quality


def _fake_classification_output(prompt, *, file_id=None, task_id=None, session):
    topics = classification_service.load_topics(session, "math")
    rubric = classification_service.load_active_rubric(session, "math")
    topic = topics[0]
    return {
        "primary_topic": topic.name,
        "knowledge_points": [
            {"name": topic.name, "role": "primary", "confidence": 0.91},
        ],
        "selected_levels": {
            dimension["key"]: dimension["levels"][0]["value"]
            for dimension in rubric["dimensions"]
        },
        "evidence": {
            dimension["key"]: "题干特征匹配"
            for dimension in rubric["dimensions"]
        },
        "classification_confidence": 0.91,
    }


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
    draft.metadata_status = MetadataStatus.confirmed
    draft.content_status = ContentStatus.ready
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
    assert body["metadata_status"] == "confirmed"
    assert body["content_status"] == "published"

    search = await client.get(
        "/api/v1/questions/search",
        params={"topic_id": str(topic.id), "difficulty": 2},
    )
    assert search.status_code == 200
    assert search.json()["total"] >= 1


@pytest.mark.asyncio
async def test_math_publish_keeps_unconfirmed_classification_status(client, db_session, seed_drafts):
    draft = await db_session.get(QuestionDraft, seed_drafts[1])
    draft.classification_status = ClassificationStatus.suggested
    draft.metadata_status = MetadataStatus.suggested
    draft.content_status = ContentStatus.ready
    await db_session.flush()

    res = await client.post(
        f"/api/v1/question-drafts/{seed_drafts[1]}/publish",
        json={"subject": "math"},
    )
    assert res.status_code == 201
    detail = await client.get(f"/api/v1/questions/{res.json()['question_id']}")
    assert detail.status_code == 200
    assert detail.json()["classification_status"] == "suggested"
    assert detail.json()["metadata_status"] == "suggested"


@pytest.mark.asyncio
async def test_classification_without_llm_does_not_write_fake_topic(db_session, seed_drafts, monkeypatch):
    await db_session.run_sync(ensure_default_taxonomy)
    draft = await db_session.get(QuestionDraft, seed_drafts[2])

    def run(sync_session):
        sync_draft = sync_session.get(QuestionDraft, draft.id)
        from app.services import classification_service

        monkeypatch.setattr(classification_service.settings, "LLM_API_URL", "")
        apply_classification_to_draft(sync_session, sync_draft)
        return {
            "status": sync_draft.classification_status.value,
            "primary_topic_id": sync_draft.primary_topic_id,
            "knowledge_points": sync_draft.knowledge_points,
        }

    result = await db_session.run_sync(run)
    assert result["status"] == "failed"
    assert result["primary_topic_id"] is None
    assert result["knowledge_points"] is None


@pytest.mark.asyncio
async def test_classification_creates_metadata_suggestion(db_session, seed_drafts, monkeypatch):
    await db_session.run_sync(ensure_default_taxonomy)
    draft = await db_session.get(QuestionDraft, seed_drafts[0])
    monkeypatch.setattr(classification_service, "_call_llm", _fake_classification_output)

    def run(sync_session):
        sync_draft = sync_session.get(QuestionDraft, draft.id)
        apply_classification_to_draft(sync_session, sync_draft)
        suggestion = sync_session.execute(
            select(QuestionMetadataSuggestion).where(
                QuestionMetadataSuggestion.draft_id == draft.id,
                QuestionMetadataSuggestion.status == MetadataSuggestionStatus.active,
            )
        ).scalar_one()
        return {
            "classification_status": sync_draft.classification_status.value,
            "metadata_status": sync_draft.metadata_status.value,
            "suggestion_status": suggestion.status.value,
            "suggestion_score": suggestion.difficulty_score,
        }

    result = await db_session.run_sync(run)
    assert result["classification_status"] == "suggested"
    assert result["metadata_status"] == "suggested"
    assert result["suggestion_status"] == "active"
    assert result["suggestion_score"] == 0


@pytest.mark.asyncio
async def test_reclassify_supersedes_previous_active_suggestion(db_session, seed_drafts, monkeypatch):
    await db_session.run_sync(ensure_default_taxonomy)
    draft = await db_session.get(QuestionDraft, seed_drafts[0])
    monkeypatch.setattr(classification_service, "_call_llm", _fake_classification_output)

    def run(sync_session):
        sync_draft = sync_session.get(QuestionDraft, draft.id)
        apply_classification_to_draft(sync_session, sync_draft)
        apply_classification_to_draft(sync_session, sync_draft)
        suggestions = sync_session.execute(
            select(QuestionMetadataSuggestion).where(
                QuestionMetadataSuggestion.draft_id == draft.id,
            )
        ).scalars().all()
        return [suggestion.status.value for suggestion in suggestions]

    statuses = await db_session.run_sync(run)
    assert statuses.count("active") == 1
    assert statuses.count("superseded") == 1


@pytest.mark.asyncio
async def test_strict_publish_requires_confirmed_metadata(client, db_session, seed_drafts):
    draft = await db_session.get(QuestionDraft, seed_drafts[0])
    draft.content_status = ContentStatus.ready
    draft.metadata_status = MetadataStatus.suggested
    draft.classification_status = ClassificationStatus.suggested
    await db_session.flush()

    res = await client.post(
        f"/api/v1/question-drafts/{seed_drafts[0]}/publish",
        json={"subject": "math", "mode": "strict"},
    )
    assert res.status_code == 422
    assert "metadata_status=confirmed" in res.json()["error"]["message"]


@pytest.mark.asyncio
async def test_normal_publish_allows_failed_metadata(client, db_session, seed_drafts):
    draft = await db_session.get(QuestionDraft, seed_drafts[2])
    draft.content_status = ContentStatus.ready
    draft.metadata_status = MetadataStatus.failed
    draft.classification_status = ClassificationStatus.failed
    await db_session.flush()

    res = await client.post(
        f"/api/v1/question-drafts/{seed_drafts[2]}/publish",
        json={"subject": "math", "mode": "normal"},
    )
    assert res.status_code == 201
    detail = await client.get(f"/api/v1/questions/{res.json()['question_id']}")
    assert detail.status_code == 200
    assert detail.json()["metadata_status"] == "failed"
    assert "metadata_status=failed" in res.json()["warnings"]


@pytest.mark.asyncio
async def test_content_quality_flags_incomplete_choice(db_session, seed_drafts):
    draft = await db_session.get(QuestionDraft, seed_drafts[0])
    draft.options_json = {"A": "1"}
    status, issues = evaluate_content_quality(draft)
    assert status == ContentStatus.needs_review
    assert any(item["issue_type"] == "choice_options_missing" for item in issues)


@pytest.mark.asyncio
async def test_candidate_topic_recall_uses_question_text(db_session, seed_drafts):
    await db_session.run_sync(ensure_default_taxonomy)
    draft = await db_session.get(QuestionDraft, seed_drafts[0])

    def run(sync_session):
        sync_draft = sync_session.get(QuestionDraft, draft.id)
        topics = classification_service.load_topics(sync_session, "math")
        return [topic.name for topic in select_candidate_topics(sync_draft, topics, limit=10)]

    names = await db_session.run_sync(run)
    assert any("集合" in name for name in names)


@pytest.mark.asyncio
async def test_accept_suggestion_and_publish_links_suggestion(client, db_session, seed_drafts):
    await db_session.run_sync(ensure_default_taxonomy)
    topic = (
        await db_session.execute(select(Topic).where(Topic.subject == "math").limit(1))
    ).scalar_one()
    suggestion = QuestionMetadataSuggestion(
        draft_id=seed_drafts[0],
        source="llm",
        model="test-model",
        prompt_version="test",
        primary_topic_id=topic.id,
        knowledge_points=[
            {
                "topic_id": str(topic.id),
                "name": topic.name,
                "chapter": topic.chapter,
                "role": "primary",
            }
        ],
        difficulty=1,
        difficulty_score=10,
        difficulty_label="入门",
        confidence=0.88,
        status=MetadataSuggestionStatus.active,
    )
    db_session.add(suggestion)
    await db_session.flush()

    accepted = await client.post(
        f"/api/v1/question-drafts/{seed_drafts[0]}/metadata-suggestions/{suggestion.id}/accept"
    )
    assert accepted.status_code == 200
    assert accepted.json()["metadata_status"] == "confirmed"

    published = await client.post(
        f"/api/v1/question-drafts/{seed_drafts[0]}/publish",
        json={"subject": "math", "mode": "strict"},
    )
    assert published.status_code == 201
    question_id = published.json()["question_id"]
    await db_session.refresh(suggestion)
    assert str(suggestion.question_id) == question_id
