"""在现行调用明细表上验证普通应用连接无法清理审计记录。"""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError


def test_call_history_rejects_application_delete(sync_session_factory):
    attempt = uuid.uuid4()
    with sync_session_factory() as db:
        db.execute(text("""
            INSERT INTO model_call_attempts
                (attempt_id, logical_call_id, purpose, model, operation, status, duration_ms)
            VALUES (:id, :logical, 'question_review', 'fixture', 'production_chat', 'succeeded', 1)
        """), {"id": attempt, "logical": uuid.uuid4()})
        with pytest.raises(DBAPIError, match="append-only"), db.begin_nested():
            db.execute(text("DELETE FROM model_call_attempts WHERE attempt_id=:id"), {"id": attempt})
        assert db.scalar(text("SELECT attempt_id FROM model_call_attempts WHERE attempt_id=:id"),
                         {"id": attempt}) == attempt
