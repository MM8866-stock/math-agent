import json
from unittest.mock import MagicMock
import uuid

import pytest

from app.services.questions import english_grading

from app.services.questions.english_grading import validated_grades


def test_unrequested_invalid_duplicate_missing_and_malformed(caplog):
    rows = [{"key": "a", "verdict": "gaokao"}, {"key": "b", "verdict": "rare"},
            {"key": "c", "verdict": "maybe"}, {"key": "d", "verdict": "rare"},
            {"key": "d", "verdict": "gaokao"}, {"key": "f", "verdict": "rare", "extra": 1},
            {"key": "other", "verdict": "gaokao"}, None]
    result = validated_grades(json.dumps({"items": rows}), set("abcdef"))
    assert [(g.key, g.verdict) for g in result] == [("a", "gaokao"), ("b", "rare")]
    assert "缺失" in caplog.text
    assert validated_grades("not JSON", {"x"}) == []


def test_grading_uses_only_lightweight_glosses(monkeypatch):
    from app.services.questions import english_collocations, english_dictionary

    monkeypatch.setattr(english_collocations, "_get_collocation_index",
                        lambda: pytest.fail("不应加载完整匹配索引"))
    assert english_grading.collocation_gloss is english_dictionary.collocation_gloss
    assert english_dictionary.collocation_gloss("depend on")
    assert english_dictionary.collocation_gloss("social media") == "社交媒体"
    assert english_dictionary.collocation_gloss("unknown-fixture-key") == ""


def test_nonblocking_grading_skips_busy_lock():
    db = MagicMock()
    db.scalar.return_value = 102
    lock = db.get_bind.return_value.engine.connect.return_value.__enter__.return_value
    lock.scalar.return_value = False
    assert english_grading.grade_collocations(db, blocking=False) == {
        "status": "locked", "pending": 102, "estimated_calls": 2, "calls": 0, "written": 0, "invalid": 0,
    }
    assert "pg_try_advisory_lock" in str(lock.scalar.call_args.args[0])
    lock.scalar.assert_called_once()
    db.scalars.assert_not_called()


def test_grading_rolls_back_before_unlock_on_request_failure(monkeypatch):
    db = MagicMock()
    db.scalar.return_value = 1
    db.scalars.return_value = ["depend on"]
    db.execute.return_value = [("depend on", "depend on", ["verb_prep"])]
    lock = db.get_bind.return_value.engine.connect.return_value.__enter__.return_value
    events = []
    db.rollback.side_effect = lambda: events.append("rollback")
    lock.scalar.side_effect = lambda query: events.append(str(query)) or True
    lock.commit.side_effect = lambda: events.append("commit")

    def fail(session, entries):
        assert session.commit.call_count == 2
        assert entries[0]["key"] == "depend on"
        raise RuntimeError("offline")

    monkeypatch.setattr(english_grading, "_request", fail)
    monkeypatch.setattr(
        english_grading,
        "_batch_context",
        lambda _db, keys: {k: {"paper_count": 1, "question_count": 1, "top_forms": [k], "examples": []} for k in keys},
    )
    with pytest.raises(RuntimeError, match="offline"):
        english_grading.grade_collocations(db)
    assert "pg_advisory_lock" in str(lock.execute.call_args.args[0])
    assert events[0:2] == ["commit", "rollback"]
    assert "pg_advisory_unlock" in events[2]
    assert events[3:] == ["commit"]


def test_grading_resolves_credentials_before_http(monkeypatch):
    from app.services.imports import llm_question_split
    from app.services.settings import model_providers

    resolver = MagicMock()
    resolver.__enter__.return_value = resolver
    monkeypatch.setattr(english_grading, "SyncSessionLocal", lambda: resolver)
    config = {
        "binding_id": str(uuid.uuid4()), "model_name": "fixture",
        "parameters": {"api_path": "/chat", "max_output_tokens": 32, "response_format": "json",
                       "timeout_seconds": 1, "thinking_level": "inherit"},
    }
    revision = MagicMock(id=uuid.uuid4(), provider_id=uuid.uuid4())
    monkeypatch.setattr(english_grading, "_grading_binding", lambda db: (config, revision))
    monkeypatch.setattr(llm_question_split, "_decrypt_text", lambda _: "fixture")
    monkeypatch.setattr(llm_question_split, "_decrypt_headers", lambda _: {})

    async def chat(**kwargs):
        resolver.rollback.assert_called_once()
        resolver.__exit__.assert_called_once()
        return {"choices": [{"message": {"content": "fixture-response"}}]}

    gateway = MagicMock()
    gateway.chat = chat
    monkeypatch.setattr(model_providers, "get_model_http_gateway", lambda: gateway)
    assert english_grading._request(MagicMock(), []) == ("fixture", "fixture-response")


def test_regrade_rare_with_regrade_before_skips_already_regraded_items():
    from datetime import datetime, timezone

    cutoff = datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc)
    sql = str(english_grading.pending_statement(regrade_rare=True, regrade_before=cutoff).compile())
    assert "graded_at >=" in sql
    assert "verdict !=" in sql
    assert "source =" in sql
