"""题目知识点分类、难度特征提取和元数据建议落库服务。"""

import json
import logging
import uuid
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models.question_draft import ClassificationStatus, MetadataStatus, QuestionDraft
from app.models.question_metadata_suggestion import (
    MetadataSuggestionStatus,
    QuestionMetadataSuggestion,
)
from app.models.topic import Topic
from app.services.classification import llm_gateway
from app.services.classification.difficulty import (
    extract_source_label_features as _extract_source_label_features,
    score_difficulty,
)
from app.services.classification.errors import ClassificationError
from app.services.classification.prompts import (
    build_batch_classification_prompt,
    build_classification_prompt,
)
from app.services.classification.response_parsing import (
    parse_batch_features as _parse_batch_features,
)
from app.services.classification.taxonomy import (
    ensure_default_taxonomy,
    load_active_rubric,
    load_topics,
)
from app.services.classification.topic_matching import select_candidate_topics

logger = logging.getLogger(__name__)

__all__ = [
    "ClassificationError",
    "accept_metadata_for_draft",
    "apply_classification_batch",
    "apply_classification_to_draft",
    "build_batch_classification_prompt",
    "build_classification_prompt",
    "ensure_default_taxonomy",
    "load_active_rubric",
    "load_topics",
    "score_difficulty",
    "select_candidate_topics",
    "skip_metadata_for_draft",
]

PROMPT_VERSION = "classification-v1"
BATCH_PROMPT_VERSION = "classification-batch-v1"
LABEL_SOURCE_VERSION = "source-label-v1"
LLM_MAX_ATTEMPTS = llm_gateway.LLM_MAX_ATTEMPTS
LLM_RETRY_DELAYS_SECONDS = llm_gateway.LLM_RETRY_DELAYS_SECONDS
LLM_RETRY_STATUS_CODES = llm_gateway.LLM_RETRY_STATUS_CODES
LLM_FAST_FAIL_STATUS_CODES = llm_gateway.LLM_FAST_FAIL_STATUS_CODES


def _supersede_active_suggestions(session: Session, draft_id: uuid.UUID) -> None:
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


def _create_metadata_suggestion(
    session: Session,
    draft: QuestionDraft,
    *,
    source: str = "llm",
    model: str | None = None,
    prompt_version: str | None = PROMPT_VERSION,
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
    _supersede_active_suggestions(session, draft.id)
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


def _call_classification_llm(
    prompt: str,
    *,
    file_id: uuid.UUID | None,
    task_id: uuid.UUID | None,
    session: Session,
    model: str | None,
    prompt_version: str,
    usage_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """调用分类 LLM，并兼容旧测试桩函数签名。

    参数:
    prompt: 分类提示词。
    file_id: 来源文件编号。
    task_id: 处理任务编号。
    session: 同步数据库会话。
    model: 调用模型名。
    prompt_version: 提示词版本。
    usage_extra: 额外用量上下文。

    返回:
    解析后的分类 JSON。
    """
    try:
        return _call_llm(
            prompt,
            file_id=file_id,
            task_id=task_id,
            session=session,
            model=model,
            prompt_version=prompt_version,
            usage_extra=usage_extra,
        )
    except TypeError as exc:
        if "unexpected keyword" not in str(exc):
            raise
        return _call_llm(prompt, file_id=file_id, task_id=task_id, session=session)


def _call_llm(
    prompt: str,
    *,
    file_id: uuid.UUID | None,
    task_id: uuid.UUID | None,
    session: Session,
    model: str | None = None,
    prompt_version: str = PROMPT_VERSION,
    usage_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """兼容旧模块入口并转发到分类 LLM 网关。

    参数:
        prompt: 分类提示词。
        file_id: 来源文件编号，用于日志关联。
        task_id: 处理任务编号，用于日志关联。
        session: 同步数据库会话。
        model: 可选的覆盖模型名。
        prompt_version: 提示词版本。
        usage_extra: 写入 usage_json 的额外业务上下文。

    返回:
        解析后的分类 JSON 对象。
    """

    llm_gateway.LLM_MAX_ATTEMPTS = LLM_MAX_ATTEMPTS
    llm_gateway.LLM_RETRY_DELAYS_SECONDS = LLM_RETRY_DELAYS_SECONDS
    llm_gateway.LLM_RETRY_STATUS_CODES = LLM_RETRY_STATUS_CODES
    llm_gateway.LLM_FAST_FAIL_STATUS_CODES = LLM_FAST_FAIL_STATUS_CODES
    llm_gateway.httpx = httpx
    return llm_gateway.call_llm(
        prompt,
        file_id=file_id,
        task_id=task_id,
        session=session,
        model=model,
        prompt_version=prompt_version,
        usage_extra=usage_extra,
    )


def _apply_features_to_draft(
    session: Session,
    draft: QuestionDraft,
    *,
    features: dict[str, Any],
    topics: list[Topic],
    candidate_topics: list[Topic],
    rubric: dict[str, Any],
    source: str,
    model: str | None,
    prompt_version: str,
) -> QuestionDraft:
    """把分类特征应用到草稿并创建元数据建议。

    参数:
    session: 同步数据库会话。
    draft: 待更新草稿。
    features: 规则或 LLM 输出的分类特征。
    topics: 学科全部启用知识点。
    candidate_topics: 本题进入提示词的候选知识点。
    rubric: 当前启用的难度规则。
    source: 特征来源。
    model: 模型名称。
    prompt_version: 提示词或规则版本。

    返回:
    已写入分类字段和难度字段的草稿。

    异常:
    ClassificationError: 主知识点或知识点名称不在数据库白名单内。
    """
    # 将 LLM/规则输出落到草稿前，先用数据库里的知识点名称做白名单校验。
    # 任何不存在的知识点都会失败，避免模型凭空造标签进入题库。
    topic_by_name = {topic.name: topic for topic in topics}
    primary_name = str(features.get("primary_topic") or "").strip()
    primary_topic = topic_by_name.get(primary_name)
    if primary_topic is None:
        raise ClassificationError(f"unknown primary topic: {primary_name}")

    knowledge_points = []
    for item in features.get("knowledge_points") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        topic = topic_by_name.get(name)
        if topic is None:
            raise ClassificationError(f"unknown topic: {name}")
        knowledge_points.append(
            {
                "topic_id": str(topic.id),
                "name": topic.name,
                "chapter": topic.chapter,
                "role": item.get("role") or ("primary" if topic.id == primary_topic.id else "secondary"),
                "confidence": item.get("confidence"),
            }
        )
    if not knowledge_points:
        knowledge_points = [
            {
                "topic_id": str(primary_topic.id),
                "name": primary_topic.name,
                "chapter": primary_topic.chapter,
                "role": "primary",
                "confidence": features.get("classification_confidence"),
            }
        ]

    scored = score_difficulty(features, rubric, draft=draft)
    raw_output = {
        **features,
        "candidate_topics": [
            {"topic_id": str(topic.id), "name": topic.name, "chapter": topic.chapter}
            for topic in (topics if source == "source_label" else candidate_topics)
        ],
    }
    _create_metadata_suggestion(
        session,
        draft,
        source=source,
        model=model,
        prompt_version=prompt_version,
        raw_output=raw_output,
        primary_topic_id=primary_topic.id,
        knowledge_points=knowledge_points,
        scored=scored,
        confidence=features.get("classification_confidence"),
    )
    draft.primary_topic_id = primary_topic.id
    draft.knowledge_points = knowledge_points
    draft.difficulty = scored["difficulty"]
    draft.difficulty_score = scored["score"]
    draft.difficulty_label = scored["fine_label"]
    draft.difficulty_meta = scored
    draft.difficulty_rubric_id = rubric["id"]
    draft.classification_status = ClassificationStatus.suggested
    draft.metadata_status = MetadataStatus.suggested
    draft.classification_confidence = features.get("classification_confidence")
    draft.classification_error = None
    return draft


def _mark_classification_failed(
    session: Session,
    draft: QuestionDraft,
    error_message: str,
) -> None:
    """把草稿标记为分类失败并记录失败建议。

    参数:
    session: 同步数据库会话。
    draft: 分类失败的草稿。
    error_message: 失败原因。
    """
    _create_metadata_suggestion(
        session,
        draft,
        raw_output=None,
        error_message=error_message,
        status=MetadataSuggestionStatus.rejected,
    )
    draft.classification_status = ClassificationStatus.failed
    draft.metadata_status = MetadataStatus.failed
    draft.classification_error = error_message


def _dynamic_classification_batches(drafts: list[QuestionDraft]) -> list[list[QuestionDraft]]:
    """按题数和提示词长度拆分分类批次。

    参数:
    drafts: 待分类草稿列表。

    返回:
    多个适合单次 LLM 请求的草稿批次。
    """
    # 批量分类同时受“题数”和“prompt 字符数”限制，防止长解析题把一次请求撑爆。
    max_batch_size = max(1, min(5, settings.LLM_CLASSIFICATION_BATCH_SIZE or 4))
    max_chars = max(6000, settings.LLM_CLASSIFICATION_BATCH_MAX_PROMPT_CHARS)
    batches: list[list[QuestionDraft]] = []
    current: list[QuestionDraft] = []
    current_chars = 0
    for draft in drafts:
        text_chars = len(
            "\n".join(
                str(part or "")
                for part in (
                    draft.stem_text,
                    json.dumps(draft.options_json, ensure_ascii=False) if draft.options_json else "",
                    draft.answer_text,
                    draft.solution_text,
                )
            )
        )
        if current and (len(current) >= max_batch_size or current_chars + text_chars > max_chars):
            batches.append(current)
            current = []
            current_chars = 0
        current.append(draft)
        current_chars += text_chars
    if current:
        batches.append(current)
    return batches


def apply_classification_batch(
    session: Session,
    drafts: list[QuestionDraft],
    *,
    file_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    force_llm: bool = False,
) -> tuple[int, list[tuple[uuid.UUID, str]]]:
    """批量应用知识点分类和难度评分。

    参数:
    session: 同步数据库会话。
    drafts: 待分类草稿列表。
    file_id: 来源文件编号，用于 LLM 日志关联。
    task_id: 处理任务编号，用于 LLM 日志关联。
    force_llm: 是否跳过原文标签规则，强制使用 LLM。

    返回:
    成功数量，以及失败草稿编号和错误消息列表。
    """
    if not drafts:
        return 0, []
    topics = load_topics(session, "math")
    rubric = load_active_rubric(session, "math")
    candidate_topics_by_id = {draft.id: select_candidate_topics(draft, topics) for draft in drafts}
    succeeded = 0
    failed: list[tuple[uuid.UUID, str]] = []
    llm_drafts: list[QuestionDraft] = []
    llm_features_by_id: dict[str, dict[str, Any]] = {}

    for draft in drafts:
        # 第一优先级：信任原文标签；没有标签或规则无法匹配时再进入 LLM 批量分类。
        features = None if force_llm else _extract_source_label_features(draft, topics, rubric)
        if features is None:
            llm_drafts.append(draft)
            continue
        try:
            _apply_features_to_draft(
                session,
                draft,
                features=features,
                topics=topics,
                candidate_topics=candidate_topics_by_id[draft.id],
                rubric=rubric,
                source="source_label",
                model=None,
                prompt_version=LABEL_SOURCE_VERSION,
            )
            succeeded += 1
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            _mark_classification_failed(session, draft, message)
            failed.append((draft.id, message))

    for batch in _dynamic_classification_batches(llm_drafts):
        expected_ids = {str(draft.id) for draft in batch}
        try:
            prompt = build_batch_classification_prompt(batch, candidate_topics_by_id, rubric)
            features_data = _call_classification_llm(
                prompt,
                file_id=file_id,
                task_id=task_id,
                session=session,
                model=settings.LLM_CLASSIFICATION_MODEL or settings.LLM_MODEL,
                prompt_version=BATCH_PROMPT_VERSION,
                usage_extra={
                    "batch_size": len(batch),
                    "draft_ids": [str(draft.id) for draft in batch],
                },
            )
            llm_features_by_id = _parse_batch_features(features_data, expected_ids)
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            for draft in batch:
                _mark_classification_failed(session, draft, message)
                failed.append((draft.id, message))
            continue

        for draft in batch:
            try:
                _apply_features_to_draft(
                    session,
                    draft,
                    features=llm_features_by_id[str(draft.id)],
                    topics=topics,
                    candidate_topics=candidate_topics_by_id[draft.id],
                    rubric=rubric,
                    source="llm",
                    model=settings.LLM_CLASSIFICATION_MODEL or settings.LLM_MODEL,
                    prompt_version=BATCH_PROMPT_VERSION,
                )
                succeeded += 1
            except Exception as exc:
                message = str(exc) or type(exc).__name__
                _mark_classification_failed(session, draft, message)
                failed.append((draft.id, message))
    session.flush()
    return succeeded, failed


def apply_classification_to_draft(
    session: Session,
    draft: QuestionDraft,
    *,
    file_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    force_llm: bool = False,
) -> QuestionDraft:
    """对单个草稿应用知识点分类和难度评分。

    参数:
    session: 同步数据库会话。
    draft: 待分类草稿。
    file_id: 来源文件编号，用于 LLM 日志关联。
    task_id: 处理任务编号，用于 LLM 日志关联。
    force_llm: 是否跳过原文标签规则，强制使用 LLM。

    返回:
    分类后的草稿。

    异常:
    ClassificationError: 单题分类失败或没有更新草稿。
    """
    succeeded, failed = apply_classification_batch(
        session,
        [draft],
        file_id=file_id,
        task_id=task_id,
        force_llm=force_llm,
    )
    if failed:
        message = failed[0][1]
        logger.warning("Classification failed for draft %s: %s", draft.id, message)
        raise ClassificationError(message)
    if succeeded != 1:
        raise ClassificationError("classification did not update draft")
    session.flush()
    return draft
