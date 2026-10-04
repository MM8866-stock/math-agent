"""存量 legacy 自由 JSON 投影必须在详情接口下可读，而不是抛异常。

迁移会把迁移前的 knowledge_points 原样复制成 legacy 评估结果，它的类型是自由
JSON（可能是数组或字符串），不是新版的 `{"entries": [...]}` 结构。
"""

from app.models.question_metadata import QuestionMetadataAssessment
from app.services.metadata.application import (
    _APPLICABILITY_FIELD,
    _CURRENT_FIELD,
    _STATUS_FIELD,
)
from tests.test_question_metadata_concurrency import enable_metadata, make_question

LEGACY_KNOWLEDGE = ["函数", "定义域"]


async def test_legacy_free_json_projection_is_readable(client, db_session, monkeypatch):
    enable_metadata(monkeypatch)
    question = await make_question(
        db_session, knowledge_points=LEGACY_KNOWLEDGE, difficulty_score=70
    )
    legacy = QuestionMetadataAssessment(
        question_id=question.id,
        run_id=None,
        source="legacy",
        question_version=question.version,
        knowledge_result=question.knowledge_points,
        difficulty_final_score=question.difficulty_score,
        difficulty_label=question.difficulty_label,
    )
    db_session.add(legacy)
    await db_session.flush()
    for dimension in ("knowledge", "difficulty"):
        setattr(question, _CURRENT_FIELD[dimension], legacy.id)
        setattr(question, _STATUS_FIELD[dimension], "confirmed")
        setattr(question, _APPLICABILITY_FIELD[dimension], "current")
    await db_session.commit()

    response = await client.get(f"/api/v1/questions/{question.id}/metadata")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["legacy"] is True
    knowledge = body["dimensions"]["knowledge"]
    # 自由 JSON 没有新版条目结构：返回空而不是抛错。
    assert knowledge["entries"] is None
    assert knowledge["review_status"] == "confirmed"
    assert knowledge["current_source"] == "legacy"
    # 原始历史内容仍通过兼容投影可读，未被丢弃。
    assert body["projection"]["knowledge_points"] == LEGACY_KNOWLEDGE
    assert body["projection"]["difficulty_score"] == 70
    # 难度明细同样按结构缺失处理。
    assert body["dimensions"]["difficulty"]["difficulty"]["dimensions"] is None
    assert body["dimensions"]["difficulty"]["difficulty"]["final_score"] == 70
