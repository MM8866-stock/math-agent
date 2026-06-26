"""分类服务的元数据建议生命周期操作。"""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.question_draft import ClassificationStatus, MetadataStatus, QuestionDraft
from app.models.question_metadata_suggestion import (
    MetadataSuggestionStatus,
    QuestionMetadataSuggestion,
)

DEFAULT_PROMPT_VERSION = "classification-v1"


def supersede_active_suggestions(session: Session, draft_id: uuid.UUID) -> None:
    """废弃某个草稿当前活跃的元数据建议。

    参数:
        session: 同步数据库会话。
        draft_id: 草稿编号。
    """

    active_suggestions = session.execute(
        select(QuestionMetadataSuggestion).where(
            QuestionMetadataSuggestion.draft_id == draft_id,
            QuestionMetadataSuggestion.status == MetadataSuggestionStatus.active,
        )
    ).scalars()
    for suggestion in active_suggestions:
        suggestion.status = MetadataSuggestionStatus.superseded


def create_metadata_suggestion(
    session: Session,
    draft: QuestionDraft,
    *,
    source: str = "llm",
    model: str | None = None,
    prompt_version: str | None = DEFAULT_PROMPT_VERSION,
    raw_output: dict[str, Any] | None,
    primary_topic_id: uuid.UUID | None = None,
    knowledge_points: list[dict[str, Any]] | None = None,
    scored: dict[str, Any] | None = None,
    confidence: float | None = None,
    error_message: str | None = None,
    status: MetadataSuggestionStatus = MetadataSuggestionStatus.active,
) -> QuestionMetadataSuggestion:
    """创建草稿元数据建议记录。

    参数:
        session: 同步数据库会话。
        draft: 待写建议的草稿。
        source: 建议来源，如 llm 或 source_label。
        model: 生成建议的大模型名称。
        prompt_version: 提示词或规则版本。
        raw_output: 原始分类输出。
        primary_topic_id: 主知识点编号。
        knowledge_points: 规范化后的知识点列表。
        scored: 难度评分结果。
        confidence: 分类置信度。
        error_message: 失败建议的错误信息。
        status: 建议状态。

    返回:
        新建但尚未提交的元数据建议对象。
    """

    # 每次生成新建议前先废弃旧 active 建议，审核页始终只有一个“当前建议”。
    supersede_active_suggestions(session, draft.id)
    suggestion = QuestionMetadataSuggestion(
        draft_id=draft.id,
        source=source,
        model=model,
        prompt_version=prompt_version,
        primary_topic_id=primary_topic_id,
        knowledge_points=knowledge_points,
        difficulty=scored["difficulty"] if scored else None,
        difficulty_score=scored["score"] if scored else None,
        difficulty_label=scored["fine_label"] if scored else None,
        difficulty_meta=scored,
        difficulty_rubric_id=uuid.UUID(scored["rubric_id"]) if scored else None,
        confidence=confidence,
        evidence=scored.get("evidence") if scored else None,
        raw_output=raw_output,
        error_message=error_message,
        status=status,
    )
    session.add(suggestion)
    return suggestion


def accept_metadata_for_draft(session: Session, draft: QuestionDraft) -> QuestionDraft:
    """人工确认草稿当前元数据。

    参数:
        session: 同步数据库会话。
        draft: 要确认元数据的草稿。

    返回:
        状态已更新为 confirmed 的草稿。
    """

    active = session.execute(
        select(QuestionMetadataSuggestion)
        .where(
            QuestionMetadataSuggestion.draft_id == draft.id,
            QuestionMetadataSuggestion.status == MetadataSuggestionStatus.active,
        )
        .order_by(QuestionMetadataSuggestion.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if active:
        active.status = MetadataSuggestionStatus.accepted
    draft.metadata_status = MetadataStatus.confirmed
    draft.classification_status = ClassificationStatus.confirmed
    draft.classification_error = None
    session.flush()
    return draft


def skip_metadata_for_draft(session: Session, draft: QuestionDraft) -> QuestionDraft:
    """人工决定跳过草稿元数据补全。

    参数:
        session: 同步数据库会话。
        draft: 要跳过元数据补全的草稿。

    返回:
        状态已更新为 skipped 的草稿。
    """

    active_suggestions = session.execute(
        select(QuestionMetadataSuggestion).where(
            QuestionMetadataSuggestion.draft_id == draft.id,
            QuestionMetadataSuggestion.status == MetadataSuggestionStatus.active,
        )
    ).scalars()
    for suggestion in active_suggestions:
        suggestion.status = MetadataSuggestionStatus.rejected
    draft.metadata_status = MetadataStatus.skipped
    draft.classification_status = ClassificationStatus.skipped
    draft.classification_error = None
    session.flush()
    return draft
