"""Question knowledge-point classification and difficulty scoring."""

import json
import logging
import os
import re
import time
import uuid
from hashlib import sha256
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models.difficulty import (
    DifficultyDimension,
    DifficultyGradeMapping,
    DifficultyLevel,
    DifficultyRubric,
)
from app.models.llm_call_log import LlmCallLog
from app.models.question_draft import ClassificationStatus, MetadataStatus, QuestionDraft
from app.models.question_metadata_suggestion import (
    MetadataSuggestionStatus,
    QuestionMetadataSuggestion,
)
from app.models.topic import Topic
from app.services.classification_seed import DEFAULT_DIFFICULTY_RUBRIC, TOPIC_SEED

logger = logging.getLogger(__name__)

PROMPT_VERSION = "classification-v1"
CANDIDATE_TOPIC_LIMIT = 20


class ClassificationError(ValueError):
    pass


def ensure_default_taxonomy(session: Session) -> None:
    """Seed math topics and the default difficulty rubric if absent."""
    existing_topics = session.execute(
        select(Topic).where(Topic.subject == "math").limit(1)
    ).scalar_one_or_none()
    if existing_topics is None:
        for chapter, name, sort_order in TOPIC_SEED:
            session.add(
                Topic(
                    subject="math",
                    chapter=chapter,
                    name=name,
                    sort_order=sort_order,
                    is_active=True,
                )
            )

    existing_rubric = session.execute(
        select(DifficultyRubric).where(
            DifficultyRubric.subject == "math",
            DifficultyRubric.version == DEFAULT_DIFFICULTY_RUBRIC["version"],
        )
    ).scalar_one_or_none()
    if existing_rubric is None:
        session.execute(
            select(DifficultyRubric).where(DifficultyRubric.subject == "math")
        )
        rubric = DifficultyRubric(
            subject="math",
            name=DEFAULT_DIFFICULTY_RUBRIC["name"],
            version=DEFAULT_DIFFICULTY_RUBRIC["version"],
            description=DEFAULT_DIFFICULTY_RUBRIC["description"],
            total_score=DEFAULT_DIFFICULTY_RUBRIC["total_score"],
            is_active=True,
        )
        session.add(rubric)
        session.flush()

        for dim_index, dimension in enumerate(DEFAULT_DIFFICULTY_RUBRIC["dimensions"], start=1):
            dim = DifficultyDimension(
                rubric_id=rubric.id,
                key=dimension["key"],
                name=dimension["name"],
                description=dimension["description"],
                max_score=dimension["max_score"],
                weight=float(dimension["max_score"]),
                sort_order=dim_index,
            )
            session.add(dim)
            session.flush()
            for value, label, description, score, sort_order in dimension["levels"]:
                session.add(
                    DifficultyLevel(
                        dimension_id=dim.id,
                        value=value,
                        label=label,
                        description=description,
                        score=score,
                        sort_order=sort_order,
                    )
                )

        for min_score, max_score, difficulty, label, fine_label, sort_order in DEFAULT_DIFFICULTY_RUBRIC[
            "grade_mapping"
        ]:
            session.add(
                DifficultyGradeMapping(
                    rubric_id=rubric.id,
                    min_score=min_score,
                    max_score=max_score,
                    difficulty=difficulty,
                    label=label,
                    fine_label=fine_label,
                    sort_order=sort_order,
                )
            )
    session.commit()


def load_topics(session: Session, subject: str = "math") -> list[Topic]:
    ensure_default_taxonomy(session)
    return list(
        session.execute(
            select(Topic)
            .where(Topic.subject == subject, Topic.is_active.is_(True))
            .order_by(Topic.sort_order)
        ).scalars()
    )


def load_active_rubric(session: Session, subject: str = "math") -> dict[str, Any]:
    ensure_default_taxonomy(session)
    rubric = session.execute(
        select(DifficultyRubric)
        .where(DifficultyRubric.subject == subject, DifficultyRubric.is_active.is_(True))
        .order_by(DifficultyRubric.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if rubric is None:
        raise ClassificationError("No active difficulty rubric")

    dimensions = list(
        session.execute(
            select(DifficultyDimension)
            .where(DifficultyDimension.rubric_id == rubric.id)
            .order_by(DifficultyDimension.sort_order)
        ).scalars()
    )
    dimension_items: list[dict[str, Any]] = []
    for dimension in dimensions:
        levels = list(
            session.execute(
                select(DifficultyLevel)
                .where(DifficultyLevel.dimension_id == dimension.id)
                .order_by(DifficultyLevel.sort_order)
            ).scalars()
        )
        dimension_items.append(
            {
                "id": dimension.id,
                "key": dimension.key,
                "name": dimension.name,
                "description": dimension.description,
                "max_score": dimension.max_score,
                "levels": [
                    {
                        "value": level.value,
                        "label": level.label,
                        "description": level.description,
                        "score": level.score,
                    }
                    for level in levels
                ],
            }
        )

    mappings = list(
        session.execute(
            select(DifficultyGradeMapping)
            .where(DifficultyGradeMapping.rubric_id == rubric.id)
            .order_by(DifficultyGradeMapping.sort_order)
        ).scalars()
    )
    return {
        "id": rubric.id,
        "name": rubric.name,
        "version": rubric.version,
        "description": rubric.description,
        "total_score": rubric.total_score,
        "dimensions": dimension_items,
        "grade_mapping": [
            {
                "min_score": item.min_score,
                "max_score": item.max_score,
                "difficulty": item.difficulty,
                "label": item.label,
                "fine_label": item.fine_label,
            }
            for item in mappings
        ],
    }


def _rubric_for_prompt(rubric: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "key": dimension["key"],
            "name": dimension["name"],
            "description": dimension["description"],
            "allowed_values": [
                {
                    "value": level["value"],
                    "label": level["label"],
                    "description": level["description"],
                }
                for level in dimension["levels"]
            ],
        }
        for dimension in rubric["dimensions"]
    ]


def build_classification_prompt(
    draft: QuestionDraft,
    topics: list[Topic],
    rubric: dict[str, Any],
) -> str:
    selected_example = {dimension["key"]: "<allowed_value>" for dimension in rubric["dimensions"]}
    evidence_example = {dimension["key"]: "<一句话题干依据>" for dimension in rubric["dimensions"]}
    topic_names = [topic.name for topic in topics]
    return f"""你是高中数学题目知识点与难度特征提取器。

任务：
1. 从给定知识点列表中选择最相关的 1-3 个知识点，必须使用原列表名称。
2. 从每个难度维度的 allowed_values 中选择一个 value。
3. 不要直接给分，难度分由后端计算。
4. 只输出 JSON，不要 Markdown。

题目信息：
- 题型：{draft.question_type.value if draft.question_type else "unknown"}
- 题干：{draft.stem_text or ""}
- 选项：{json.dumps(draft.options_json, ensure_ascii=False) if draft.options_json else ""}
- 答案：{draft.answer_text or ""}
- 解析：{draft.solution_text or ""}

可选知识点：
{json.dumps(topic_names, ensure_ascii=False)}

难度规则枚举：
{json.dumps(_rubric_for_prompt(rubric), ensure_ascii=False)}

必须输出严格 JSON：
{json.dumps({
    "primary_topic": "<知识点名称>",
    "knowledge_points": [{"name": "<知识点名称>", "role": "primary|secondary", "confidence": 0.0}],
    "selected_levels": selected_example,
    "evidence": evidence_example,
    "classification_confidence": 0.0,
}, ensure_ascii=False)}"""


def select_candidate_topics(
    draft: QuestionDraft,
    topics: list[Topic],
    *,
    limit: int = CANDIDATE_TOPIC_LIMIT,
) -> list[Topic]:
    """Recall a compact candidate topic list before asking the LLM to choose."""
    text = "\n".join(
        str(part or "")
        for part in (
            draft.stem_text,
            json.dumps(draft.options_json, ensure_ascii=False) if draft.options_json else "",
            draft.answer_text,
            draft.solution_text,
        )
    ).lower()
    scored: list[tuple[int, int, Topic]] = []
    for topic in topics:
        score = 0
        name = topic.name.lower()
        chapter = topic.chapter.lower()
        if name and name in text:
            score += 10
        for token in re.split(r"[、，,/\s（）()]+", name):
            if len(token) >= 2 and token in text:
                score += 3
        if chapter and chapter in text:
            score += 2
        if score > 0:
            scored.append((score, -topic.sort_order, topic))

    if scored:
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        candidates = [item[2] for item in scored[:limit]]
        if len(candidates) < min(limit, len(topics)):
            existing = {topic.id for topic in candidates}
            candidates.extend(
                topic for topic in topics if topic.id not in existing
            )
        return candidates[:limit]
    return topics[:limit]


def _parse_json_object(raw: str) -> dict[str, Any]:
    cleaned = re.sub(r"```json\s*", "", raw)
    cleaned = re.sub(r"```\s*", "", cleaned).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.S)
        if not match:
            raise
        return json.loads(match.group(0))


def _call_llm(prompt: str, *, file_id: uuid.UUID | None, task_id: uuid.UUID | None, session: Session) -> dict[str, Any]:
    if os.environ.get("E2E_TEST") or not settings.LLM_API_URL:
        raise ClassificationError("LLM classification is not configured")

    payload = {
        "model": settings.LLM_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": min(settings.LLM_MAX_TOKENS, 3000),
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.LLM_API_KEY}",
    }
    started_at = time.perf_counter()
    status_code = None
    body: dict[str, Any] | None = None
    error_message = None
    try:
        with httpx.Client(timeout=settings.LLM_TIMEOUT) as client:
            resp = client.post(settings.LLM_API_URL, headers=headers, json=payload)
            status_code = resp.status_code
            resp.raise_for_status()
            body = resp.json()
        content = body["choices"][0]["message"]["content"]
        return _parse_json_object(content)
    except Exception as exc:
        error_message = str(exc)
        raise ClassificationError(error_message) from exc
    finally:
        usage = body.get("usage") if isinstance(body, dict) else None
        usage_json = usage if isinstance(usage, dict) else None
        details = usage_json.get("prompt_tokens_details") if usage_json else None
        session.add(
            LlmCallLog(
                file_id=file_id,
                task_id=task_id,
                stage="classification",
                model=settings.LLM_MODEL,
                prompt_version=PROMPT_VERSION,
                provider_request_id=(body or {}).get("id"),
                prompt_hash=sha256(prompt.encode("utf-8")).hexdigest(),
                prompt_chars=len(prompt),
                status_code=status_code,
                duration_ms=(time.perf_counter() - started_at) * 1000,
                prompt_tokens=usage_json.get("prompt_tokens") if usage_json else None,
                completion_tokens=usage_json.get("completion_tokens") if usage_json else None,
                total_tokens=usage_json.get("total_tokens") if usage_json else None,
                cached_tokens=details.get("cached_tokens") if isinstance(details, dict) else None,
                usage_json=usage_json,
                error_message=error_message,
            )
        )
        session.flush()


def score_difficulty(features: dict[str, Any], rubric: dict[str, Any]) -> dict[str, Any]:
    selected = features.get("selected_levels")
    evidence = features.get("evidence") or {}
    if not isinstance(selected, dict):
        raise ClassificationError("classification output missing selected_levels")

    selected_levels: dict[str, str] = {}
    dimension_scores: dict[str, int] = {}
    dimension_labels: dict[str, str] = {}
    total_score = 0
    for dimension in rubric["dimensions"]:
        key = dimension["key"]
        value = selected.get(key)
        by_value = {level["value"]: level for level in dimension["levels"]}
        if value not in by_value:
            raise ClassificationError(f"{key} has invalid level {value}")
        level = by_value[value]
        selected_levels[key] = value
        dimension_scores[key] = int(level["score"])
        dimension_labels[key] = level["label"]
        total_score += int(level["score"])

    mapping = next(
        (
            item
            for item in rubric["grade_mapping"]
            if item["min_score"] <= total_score <= item["max_score"]
        ),
        None,
    )
    if mapping is None:
        raise ClassificationError(f"difficulty score {total_score} missed grade mapping")

    return {
        "rubric_id": str(rubric["id"]),
        "rubric_version": rubric["version"],
        "score": total_score,
        "difficulty": int(mapping["difficulty"]),
        "label": mapping["label"],
        "fine_label": mapping["fine_label"],
        "selected_levels": selected_levels,
        "dimension_scores": dimension_scores,
        "dimension_labels": dimension_labels,
        "evidence": {dimension["key"]: str(evidence.get(dimension["key"], "")) for dimension in rubric["dimensions"]},
    }


def _supersede_active_suggestions(session: Session, draft_id: uuid.UUID) -> None:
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
    raw_output: dict[str, Any] | None,
    primary_topic_id: uuid.UUID | None = None,
    knowledge_points: list[dict[str, Any]] | None = None,
    scored: dict[str, Any] | None = None,
    confidence: float | None = None,
    error_message: str | None = None,
    status: MetadataSuggestionStatus = MetadataSuggestionStatus.active,
) -> QuestionMetadataSuggestion:
    _supersede_active_suggestions(session, draft.id)
    suggestion = QuestionMetadataSuggestion(
        draft_id=draft.id,
        source="llm",
        model=settings.LLM_MODEL,
        prompt_version=PROMPT_VERSION,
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
    """Mark the draft's current metadata as human-confirmed."""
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
    """Allow publishing without topic/difficulty metadata after human decision."""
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


def apply_classification_to_draft(
    session: Session,
    draft: QuestionDraft,
    *,
    file_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    force_llm: bool = False,
) -> QuestionDraft:
    topics = load_topics(session, "math")
    rubric = load_active_rubric(session, "math")
    candidate_topics = select_candidate_topics(draft, topics)
    topic_by_name = {topic.name: topic for topic in candidate_topics}
    try:
        prompt = build_classification_prompt(draft, candidate_topics, rubric)
        features = _call_llm(prompt, file_id=file_id, task_id=task_id, session=session)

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

        scored = score_difficulty(features, rubric)
        raw_output = {
            **features,
            "candidate_topics": [
                {"topic_id": str(topic.id), "name": topic.name, "chapter": topic.chapter}
                for topic in candidate_topics
            ],
        }
        _create_metadata_suggestion(
            session,
            draft,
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
    except Exception as exc:
        _create_metadata_suggestion(
            session,
            draft,
            raw_output=None,
            error_message=str(exc),
            status=MetadataSuggestionStatus.rejected,
        )
        draft.classification_status = ClassificationStatus.failed
        draft.metadata_status = MetadataStatus.failed
        draft.classification_error = str(exc)
        logger.warning("Classification failed for draft %s: %s", draft.id, exc)
    session.flush()
    return draft
