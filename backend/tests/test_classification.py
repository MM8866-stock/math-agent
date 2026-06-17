import pytest
from sqlalchemy import select

from app.models.llm_call_log import LlmCallLog
from app.models.file import File, ParseStatus
from app.models.question_draft import (
    ClassificationStatus,
    ContentStatus,
    MetadataStatus,
    QuestionDraft,
    QuestionType,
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
from app.services.content_hash import question_content_hash, question_stem_hash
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
    assert result["raw_score"] == 0
    assert result["difficulty"] == 1
    assert result["fine_label"] == "入门"


@pytest.mark.asyncio
async def test_difficulty_scoring_calibrates_routine_vector_question(db_session, seed_drafts):
    await db_session.run_sync(ensure_default_taxonomy)
    rubric = await db_session.run_sync(load_active_rubric)
    draft = await db_session.get(QuestionDraft, seed_drafts[0])
    draft.question_type = QuestionType.choice
    draft.stem_text = (
        "已知向量 $\\overrightarrow{a}$ 与 $\\overrightarrow{b}$ 的夹角为 "
        "$60^{\\circ}$，$|\\overrightarrow{a}|=2$，$|\\overrightarrow{b}|=5$，"
        "则 $2\\overrightarrow{a}-\\overrightarrow{b}$ 在 $\\overrightarrow{a}$ 方向上的投影为（）。"
    )
    draft.answer_text = "A"
    draft.solution_text = "利用投影公式直接计算。"
    features = {
        "selected_levels": {
            dimension["key"]: dimension["levels"][0]["value"]
            for dimension in rubric["dimensions"]
        },
        "evidence": {},
    }

    result = score_difficulty(features, rubric, draft=draft)

    assert result["raw_score"] == 0
    assert 20 <= result["score"] <= 34
    assert result["difficulty"] == 1
    assert "routine_small_question_floor" in result["calibration_reasons"]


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
async def test_batch_publish_marks_source_file_published(client, db_session, seed_file, seed_drafts):
    for draft_id in seed_drafts:
        draft = await db_session.get(QuestionDraft, draft_id)
        draft.content_status = ContentStatus.ready
        draft.metadata_status = MetadataStatus.confirmed
        draft.classification_status = ClassificationStatus.confirmed
    await db_session.flush()

    res = await client.post(
        "/api/v1/question-drafts/batch-publish",
        json={"draft_ids": [str(draft_id) for draft_id in seed_drafts], "subject": "math"},
    )

    assert res.status_code == 200
    assert res.json()["summary"]["success_count"] == len(seed_drafts)
    file_rec = await db_session.get(File, seed_file)
    assert file_rec.parse_status == ParseStatus.published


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
async def test_classification_without_llm_fails(db_session, seed_drafts, monkeypatch):
    await db_session.run_sync(ensure_default_taxonomy)
    draft = await db_session.get(QuestionDraft, seed_drafts[2])

    def run(sync_session):
        sync_draft = sync_session.get(QuestionDraft, draft.id)
        from app.services import classification_service

        monkeypatch.setattr(classification_service.settings, "LLM_API_URL", "")
        with pytest.raises(classification_service.ClassificationError):
            apply_classification_to_draft(sync_session, sync_draft)
        return {
            "status": sync_draft.classification_status.value,
            "metadata_status": sync_draft.metadata_status.value,
            "classification_error": sync_draft.classification_error,
        }

    result = await db_session.run_sync(run)
    assert result["status"] == "failed"
    assert result["metadata_status"] == "failed"
    assert "LLM classification is not configured" in result["classification_error"]


@pytest.mark.asyncio
async def test_llm_failure_fails_classification(db_session, seed_drafts, monkeypatch):
    await db_session.run_sync(ensure_default_taxonomy)
    draft = await db_session.get(QuestionDraft, seed_drafts[2])
    draft.stem_text = "已知向量 $\\vec a$ 与 $\\vec b$ 的夹角为 $60^\\circ$，求数量积。"
    await db_session.flush()

    def fail_llm(*args, **kwargs):
        raise classification_service.ClassificationError("502 Bad Gateway")

    monkeypatch.setattr(classification_service, "_call_llm", fail_llm)

    def run(sync_session):
        sync_draft = sync_session.get(QuestionDraft, draft.id)
        with pytest.raises(classification_service.ClassificationError):
            apply_classification_to_draft(sync_session, sync_draft)
        suggestion = sync_session.execute(
            select(QuestionMetadataSuggestion).where(
                QuestionMetadataSuggestion.draft_id == draft.id,
                QuestionMetadataSuggestion.status == MetadataSuggestionStatus.rejected,
            )
        ).scalar_one()
        return {
            "classification_status": sync_draft.classification_status.value,
            "metadata_status": sync_draft.metadata_status.value,
            "source": suggestion.source,
            "error_message": suggestion.error_message,
            "classification_error": sync_draft.classification_error,
        }

    result = await db_session.run_sync(run)
    assert result["classification_status"] == "failed"
    assert result["metadata_status"] == "failed"
    assert result["source"] == "llm"
    assert "502 Bad Gateway" in result["error_message"]
    assert "502 Bad Gateway" in result["classification_error"]


@pytest.mark.asyncio
async def test_source_label_classification_does_not_require_llm(db_session, seed_drafts, monkeypatch):
    await db_session.run_sync(ensure_default_taxonomy)
    topic = (
        await db_session.execute(select(Topic).where(Topic.subject == "math").limit(1))
    ).scalar_one()
    draft = await db_session.get(QuestionDraft, seed_drafts[0])
    draft.raw_markdown = f"已知集合 A。\\n【标注】【知识点】{topic.name}\\n【难度】中等"
    draft.solution_text = "因为条件可直接代入，所以得到答案。"
    await db_session.flush()

    def fail_llm(*args, **kwargs):
        raise AssertionError("LLM should not be called for source labels")

    monkeypatch.setattr(classification_service, "_call_llm", fail_llm)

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
            "topic_id": sync_draft.primary_topic_id,
            "difficulty": sync_draft.difficulty,
            "difficulty_score": sync_draft.difficulty_score,
            "suggestion_source": suggestion.source,
        }

    result = await db_session.run_sync(run)
    assert result["classification_status"] == "suggested"
    assert result["metadata_status"] == "suggested"
    assert result["topic_id"] == topic.id
    assert result["difficulty"] in {1, 2, 3}
    assert result["difficulty_score"] is not None
    assert result["suggestion_source"] == "source_label"


@pytest.mark.asyncio
async def test_source_label_alias_maps_short_topic_label(db_session, seed_drafts, monkeypatch):
    await db_session.run_sync(ensure_default_taxonomy)
    draft = await db_session.get(QuestionDraft, seed_drafts[1])
    draft.raw_markdown = "选择题。\\n【知识点】零向量"
    await db_session.flush()

    def fail_llm(*args, **kwargs):
        raise AssertionError("LLM should not be called for source label aliases")

    monkeypatch.setattr(classification_service, "_call_llm", fail_llm)

    def run(sync_session):
        sync_draft = sync_session.get(QuestionDraft, draft.id)
        apply_classification_to_draft(sync_session, sync_draft)
        return {
            "status": sync_draft.classification_status.value,
            "knowledge_points": sync_draft.knowledge_points,
        }

    result = await db_session.run_sync(run)
    assert result["status"] == "suggested"
    assert result["knowledge_points"][0]["name"] == "向量概念与线性运算"


@pytest.mark.asyncio
async def test_source_label_alias_does_not_match_chapter_only(db_session, seed_drafts, monkeypatch):
    await db_session.run_sync(ensure_default_taxonomy)
    draft = await db_session.get(QuestionDraft, seed_drafts[2])
    draft.raw_markdown = "选择题。\\n【标注】【知识点】平面向量概念辨析问题"
    await db_session.flush()

    def fail_llm(*args, **kwargs):
        raise AssertionError("LLM should not be called for source label aliases")

    monkeypatch.setattr(classification_service, "_call_llm", fail_llm)

    def run(sync_session):
        sync_draft = sync_session.get(QuestionDraft, draft.id)
        apply_classification_to_draft(sync_session, sync_draft)
        return sync_draft.knowledge_points

    knowledge_points = await db_session.run_sync(run)
    assert knowledge_points[0]["name"] == "向量概念与线性运算"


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
            "raw_score": suggestion.difficulty_meta["raw_score"],
            "calibration_reasons": suggestion.difficulty_meta["calibration_reasons"],
        }

    result = await db_session.run_sync(run)
    assert result["classification_status"] == "suggested"
    assert result["metadata_status"] == "suggested"
    assert result["suggestion_status"] == "active"
    assert result["raw_score"] == 0
    assert result["suggestion_score"] == 22
    assert "routine_small_question_floor" in result["calibration_reasons"]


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
async def test_batch_publish_blocks_low_confidence_metadata(client, db_session, seed_drafts):
    draft = await db_session.get(QuestionDraft, seed_drafts[0])
    draft.content_status = ContentStatus.ready
    draft.metadata_status = MetadataStatus.suggested
    draft.classification_status = ClassificationStatus.suggested
    draft.classification_confidence = 0.58
    await db_session.flush()

    res = await client.post(
        "/api/v1/question-drafts/batch-publish",
        json={"draft_ids": [str(seed_drafts[0])], "subject": "math"},
    )

    assert res.status_code == 200
    body = res.json()
    assert body["summary"]["success_count"] == 0
    assert body["summary"]["failed_count"] == 1
    failed = body["data"]["failed"][0]
    assert failed["error_code"] == "DRAFT_NOT_PUBLISHABLE"
    assert "classification_confidence>=0.7" in failed["message"]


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
async def test_candidate_topic_recall_uses_source_knowledge_label(db_session, seed_drafts):
    await db_session.run_sync(ensure_default_taxonomy)
    draft = await db_session.get(QuestionDraft, seed_drafts[0])
    draft.stem_text = "下列命题中正确的个数是（）"
    draft.raw_markdown = "【标注】【知识点】平面向量概念辨析问题"
    await db_session.flush()

    def run(sync_session):
        sync_draft = sync_session.get(QuestionDraft, draft.id)
        topics = classification_service.load_topics(sync_session, "math")
        return [topic.name for topic in select_candidate_topics(sync_draft, topics, limit=5)]

    names = await db_session.run_sync(run)
    assert names[0] == "向量概念与线性运算"
    assert "命题真假与否定" not in names[:3]


@pytest.mark.asyncio
async def test_call_llm_retries_transient_proxy_error(db_session, monkeypatch):
    await db_session.run_sync(ensure_default_taxonomy)
    monkeypatch.setattr(classification_service.settings, "LLM_API_URL", "http://test.local/v1/chat/completions")
    monkeypatch.setattr(classification_service.settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(classification_service.settings, "LLM_TIMEOUT", 1)
    monkeypatch.setattr(classification_service, "LLM_RETRY_DELAYS_SECONDS", (0.0, 0.0))

    calls = {"count": 0}

    class FakeResponse:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.text = classification_service.json.dumps(payload)

        def json(self):
            return self._payload

    class FakeClient:
        def __init__(self, timeout):
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def post(self, *args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                return FakeResponse(502, {"error": {"message": "auth_unavailable"}})
            return FakeResponse(
                200,
                {
                    "id": "resp_test",
                    "choices": [{"message": {"content": '{"ok": true}'}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
                },
            )

    monkeypatch.setattr(classification_service.httpx, "Client", FakeClient)

    def run(sync_session):
        result = classification_service._call_llm(
            "prompt",
            file_id=None,
            task_id=None,
            session=sync_session,
        )
        log = sync_session.execute(select(LlmCallLog).order_by(LlmCallLog.created_at.desc())).scalar()
        return result, log.status_code, log.total_tokens, log.error_message

    result, status_code, total_tokens, error_message = await db_session.run_sync(run)
    assert result == {"ok": True}
    assert calls["count"] == 2
    assert status_code == 200
    assert total_tokens == 3
    assert error_message is None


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


@pytest.mark.asyncio
async def test_publish_blocks_exact_duplicate_hashed_question(client, db_session, seed_drafts):
    first = await db_session.get(QuestionDraft, seed_drafts[0])
    second = await db_session.get(QuestionDraft, seed_drafts[1])
    for draft in (first, second):
        draft.stem_text = "已知集合 $A=\\{1,2,3\\}$，求集合 A 的元素个数。"
        draft.options_json = {"A": "1", "B": "2", "C": "3", "D": "4"}
        draft.answer_text = "C"
        draft.question_type = QuestionType.choice
        draft.content_status = ContentStatus.ready
        draft.metadata_status = MetadataStatus.confirmed
        draft.classification_status = ClassificationStatus.confirmed
        draft.stem_hash = question_stem_hash(draft.stem_text)
        draft.content_hash = question_content_hash(
            stem_text=draft.stem_text,
            options_json=draft.options_json,
            answer_text=draft.answer_text,
            question_type=draft.question_type.value,
        )
    await db_session.flush()

    first_res = await client.post(
        f"/api/v1/question-drafts/{first.id}/publish",
        json={"subject": "math", "mode": "strict"},
    )
    assert first_res.status_code == 201

    duplicate_res = await client.post(
        f"/api/v1/question-drafts/{second.id}/publish",
        json={"subject": "math", "mode": "strict"},
    )
    assert duplicate_res.status_code == 409
    assert "完全一致" in duplicate_res.json()["error"]["message"]
