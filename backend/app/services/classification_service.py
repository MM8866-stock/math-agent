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
BATCH_PROMPT_VERSION = "classification-batch-v1"
CANDIDATE_TOPIC_LIMIT = 20
LABEL_SOURCE_VERSION = "source-label-v1"
LLM_MAX_ATTEMPTS = 3
LLM_RETRY_DELAYS_SECONDS = (4.0, 12.0)
LLM_RETRY_STATUS_CODES = {403, 408, 429, 500, 502, 503, 504}
LLM_FAST_FAIL_STATUS_CODES = {429}
TOPIC_ALIAS_KEYWORDS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("零向量", "单位向量", "相等向量", "相反向量", "向量概念", "平面向量概念"), ("向量概念与线性运算",)),
    (("向量加法", "向量减法", "数乘向量", "数乘运算", "线性运算", "运算律", "运算规则"), ("向量概念与线性运算",)),
    (("共线向量", "平行向量", "平面表示", "基本定理"), ("向量共线与平面表示",)),
    (("向量坐标", "坐标运算"), ("向量坐标运算",)),
    (("数量积", "夹角", "垂直"), ("数量积定义与几何意义", "向量夹角与垂直")),
    (("投影", "最值"), ("向量投影与最值",)),
)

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
5. 如果“命题”“判断正确个数”等只是题目问法，应按题干实际数学内容选知识点，不要误选逻辑章节。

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
    # 先用规则召回候选知识点，既能缩短 prompt，也能约束 LLM 只在合法知识点里选择。
    text = "\n".join(
        str(part or "")
        for part in (
            draft.raw_markdown,
            draft.stem_text,
            json.dumps(draft.options_json, ensure_ascii=False) if draft.options_json else "",
            draft.answer_text,
            draft.solution_text,
        )
    ).lower()
    normalized_text = _normalize_label_text(text)
    alias_topic_names: list[str] = []
    for aliases, target_names in TOPIC_ALIAS_KEYWORDS:
        if any(_normalize_label_text(alias) in normalized_text for alias in aliases):
            alias_topic_names.extend(target_names)

    scored: list[tuple[int, int, Topic]] = []
    for topic in topics:
        score = 0
        name = topic.name.lower()
        chapter = topic.chapter.lower()
        if topic.name in alias_topic_names:
            score += 18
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


def _normalize_label_text(value: str) -> str:
    return re.sub(r"[\s　:：;；,，、/（）()\[\]【】《》<>]+", "", value).lower()


def _extract_tag_value(text: str, tag_names: tuple[str, ...]) -> str | None:
    tag_pattern = "|".join(re.escape(name) for name in tag_names)
    pattern = re.compile(
        rf"(?:【\s*(?:标注|标签)\s*】\s*)?【\s*(?:{tag_pattern})\s*】\s*"
        rf"(?P<value>.*?)(?=(?:【\s*[\u4e00-\u9fffA-Za-z0-9_ -]+\s*】)|$)",
        re.S,
    )
    matches = [match.group("value").strip() for match in pattern.finditer(text or "")]
    return "\n".join(match for match in matches if match) or None


def _split_label_items(value: str) -> list[str]:
    parts = re.split(r"[;；\n\r]+", value)
    items: list[str] = []
    for part in parts:
        cleaned = part.strip(" ：:,，、\t")
        if cleaned:
            items.append(cleaned)
    return items


def _match_topics_from_labels(label_value: str | None, topics: list[Topic]) -> list[Topic]:
    if not label_value:
        return []
    by_id: dict[uuid.UUID, Topic] = {}
    topic_labels = [
        (_normalize_label_text(topic.name), _normalize_label_text(topic.chapter), topic)
        for topic in topics
    ]
    for item in _split_label_items(label_value):
        normalized = _normalize_label_text(item)
        if not normalized:
            continue
        exact_matches = [
            topic
            for topic_name, _chapter_name, topic in topic_labels
            if normalized == topic_name
        ]
        fuzzy_matches = [
            topic
            for topic_name, _chapter_name, topic in topic_labels
            if topic_name and (topic_name in normalized or normalized in topic_name)
        ]
        for topic in exact_matches or sorted(fuzzy_matches, key=lambda item: len(item.name), reverse=True):
            by_id.setdefault(topic.id, topic)
            if len(by_id) >= 3:
                break
        if exact_matches or fuzzy_matches:
            continue
        for aliases, target_names in TOPIC_ALIAS_KEYWORDS:
            if any(_normalize_label_text(alias) in normalized for alias in aliases):
                for target_name in target_names:
                    topic = next((topic for topic in topics if topic.name == target_name), None)
                    if topic is not None:
                        by_id.setdefault(topic.id, topic)
                break
    return list(by_id.values())


def _explicit_difficulty_label(text: str) -> str | None:
    value = _extract_tag_value(text, ("难度", "难度等级", "难度系数"))
    if not value:
        return None
    compact = _normalize_label_text(value)
    if any(token in compact for token in ("压轴", "拔高", "困难", "较难", "难")):
        return "hard"
    if any(token in compact for token in ("中等", "中档", "一般")):
        return "medium"
    if any(token in compact for token in ("基础", "简单", "容易", "入门")):
        return "basic"
    match = re.search(r"\d+(?:\.\d+)?", compact)
    if match:
        number = float(match.group(0))
        if number >= 0.75 or number >= 75:
            return "hard"
        if number >= 0.45 or number >= 45:
            return "medium"
        return "basic"
    return None


def _level_value(rubric: dict[str, Any], dimension_key: str, fallback: str) -> str:
    dimension = next(item for item in rubric["dimensions"] if item["key"] == dimension_key)
    allowed = {level["value"] for level in dimension["levels"]}
    return fallback if fallback in allowed else dimension["levels"][0]["value"]


def _infer_rule_levels(
    draft: QuestionDraft,
    *,
    topic_count: int,
    explicit_difficulty: str | None,
    rubric: dict[str, Any],
) -> dict[str, str]:
    text = "\n".join(
        part
        for part in (
            draft.stem_text or "",
            json.dumps(draft.options_json, ensure_ascii=False) if draft.options_json else "",
            draft.answer_text or "",
            draft.solution_text or "",
        )
        if part
    )
    solution = draft.solution_text or ""
    latex_count = len(re.findall(r"\\frac|\\sqrt|\$|\\begin|\\overrightarrow|\\vec|=", text))
    step_markers = len(re.findall(r"(?:^|\n)\s*(?:\(?\d+\)?|[①②③④⑤⑥⑦⑧⑨]|则|故|所以|因为)", solution))
    has_parameter = bool(re.search(r"参数|分类|讨论|范围|恒成立|存在|任意|临界|[a-zA-Z]\s*[∈=<>]", text))
    has_geometry = bool(re.search(r"向量|圆|三角形|几何|坐标|图像|函数|解析式", text))
    q_type = draft.question_type.value if draft.question_type else "unknown"

    if explicit_difficulty == "hard":
        return {
            "knowledge_span": _level_value(rubric, "knowledge_span", "two_core"),
            "step_depth": _level_value(rubric, "step_depth", "multi_stage"),
            "method_entry": _level_value(rubric, "method_entry", "constructive"),
            "condition_transform": _level_value(rubric, "condition_transform", "multi_step"),
            "calculation_load": _level_value(rubric, "calculation_load", "long_error_prone"),
            "case_parameter": _level_value(rubric, "case_parameter", "parameter_interval"),
            "representation_integration": _level_value(rubric, "representation_integration", "two_forms"),
            "exam_position": _level_value(rubric, "exam_position", "middle_late"),
        }
    if explicit_difficulty == "basic":
        return {
            dimension["key"]: dimension["levels"][0]["value"]
            for dimension in rubric["dimensions"]
        }

    return {
        "knowledge_span": _level_value(
            rubric,
            "knowledge_span",
            "three_or_more" if topic_count >= 3 else "main_plus_auxiliary" if topic_count == 2 else "single_direct",
        ),
        "step_depth": _level_value(
            rubric,
            "step_depth",
            "five_to_seven" if step_markers >= 5 else "three_to_four" if step_markers >= 3 else "two_steps",
        ),
        "method_entry": _level_value(
            rubric,
            "method_entry",
            "choose_optimal" if has_parameter else "common_choice" if q_type in {"subjective", "proof"} else "formula_apply",
        ),
        "condition_transform": _level_value(
            rubric,
            "condition_transform",
            "multi_step" if has_parameter else "text_to_relation" if q_type in {"subjective", "proof"} else "simple_substitute",
        ),
        "calculation_load": _level_value(
            rubric,
            "calculation_load",
            "long_error_prone" if latex_count >= 10 else "medium" if latex_count >= 5 else "normal_algebra" if latex_count >= 2 else "simple",
        ),
        "case_parameter": _level_value(
            rubric,
            "case_parameter",
            "parameter_interval" if has_parameter else "none",
        ),
        "representation_integration": _level_value(
            rubric,
            "representation_integration",
            "two_forms" if has_geometry and q_type in {"subjective", "proof"} else "same_module" if has_geometry else "single_form",
        ),
        "exam_position": _level_value(
            rubric,
            "exam_position",
            "middle" if q_type in {"subjective", "proof"} or explicit_difficulty == "medium" else "regular_small",
        ),
    }


def _extract_source_label_features(
    draft: QuestionDraft,
    topics: list[Topic],
    rubric: dict[str, Any],
) -> dict[str, Any] | None:
    # 教师版资料常带“知识点/考点/难度”标签；命中时直接走规则分类，
    # 比 LLM 更稳定，也能节省批量导入时的调用成本。
    text = "\n".join(
        part
        for part in (draft.raw_markdown or "", draft.stem_text or "", draft.solution_text or "")
        if part
    )
    topic_label = _extract_tag_value(text, ("知识点", "考点", "知识标签"))
    matched_topics = _match_topics_from_labels(topic_label, topics)
    if not matched_topics:
        return None

    explicit = _explicit_difficulty_label(text)
    selected_levels = _infer_rule_levels(
        draft,
        topic_count=len(matched_topics),
        explicit_difficulty=explicit,
        rubric=rubric,
    )
    primary = matched_topics[0]
    return {
        "primary_topic": primary.name,
        "knowledge_points": [
            {
                "name": topic.name,
                "role": "primary" if topic.id == primary.id else "secondary",
                "confidence": 0.95 if topic.id == primary.id else 0.82,
            }
            for topic in matched_topics
        ],
        "selected_levels": selected_levels,
        "evidence": {
            dimension["key"]: "教师版原文知识点标注 + 后端规则推断"
            for dimension in rubric["dimensions"]
        },
        "classification_confidence": 0.9,
        "source_label": topic_label,
        "source_difficulty_label": explicit,
    }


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


def _response_error_message(resp: httpx.Response, body: dict[str, Any] | None) -> str:
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("code") or resp.text
            return f"{resp.status_code} {message}"
    return f"{resp.status_code} {resp.text[:1000]}"


def _should_retry_llm_status(status_code: int) -> bool:
    if status_code in LLM_FAST_FAIL_STATUS_CODES:
        return False
    return status_code in LLM_RETRY_STATUS_CODES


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
    if os.environ.get("E2E_TEST") or not settings.LLM_API_URL:
        raise ClassificationError("LLM classification is not configured")

    resolved_model = model or settings.LLM_CLASSIFICATION_MODEL or settings.LLM_MODEL
    payload = {
        "model": resolved_model,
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
    attempt_errors: list[str] = []
    try:
        with httpx.Client(timeout=settings.LLM_TIMEOUT) as client:
            for attempt in range(1, LLM_MAX_ATTEMPTS + 1):
                if attempt > 1:
                    time.sleep(LLM_RETRY_DELAYS_SECONDS[min(attempt - 2, len(LLM_RETRY_DELAYS_SECONDS) - 1)])
                try:
                    resp = client.post(settings.LLM_API_URL, headers=headers, json=payload)
                    status_code = resp.status_code
                    try:
                        body = resp.json()
                    except json.JSONDecodeError:
                        body = None
                    if resp.status_code >= 400:
                        error_message = _response_error_message(resp, body)
                        attempt_errors.append(f"attempt {attempt}: {error_message}")
                        if _should_retry_llm_status(resp.status_code) and attempt < LLM_MAX_ATTEMPTS:
                            continue
                        raise ClassificationError("; ".join(attempt_errors))
                    error_message = None
                    break
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    error_message = str(exc)
                    attempt_errors.append(f"attempt {attempt}: {error_message}")
                    if attempt < LLM_MAX_ATTEMPTS:
                        continue
                    raise ClassificationError("; ".join(attempt_errors)) from exc
        if body is None:
            raise ClassificationError("; ".join(attempt_errors) or "LLM response body is empty")
        content = body["choices"][0]["message"]["content"]
        return _parse_json_object(content)
    except ClassificationError as exc:
        error_message = str(exc)
        raise
    except Exception as exc:
        error_message = str(exc)
        raise ClassificationError(error_message) from exc
    finally:
        usage = body.get("usage") if isinstance(body, dict) else None
        usage_json = dict(usage) if isinstance(usage, dict) else None
        if usage_extra:
            usage_json = usage_json or {}
            usage_json.update(usage_extra)
        details = usage_json.get("prompt_tokens_details") if usage_json else None
        session.add(
            LlmCallLog(
                file_id=file_id,
                task_id=task_id,
                stage="classification",
                model=resolved_model,
                prompt_version=prompt_version,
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


def _question_text_for_calibration(draft: QuestionDraft | None) -> str:
    if draft is None:
        return ""
    return "\n".join(
        str(part or "")
        for part in (
            draft.stem_text,
            json.dumps(draft.options_json, ensure_ascii=False) if draft.options_json else "",
            draft.answer_text,
            draft.solution_text,
        )
    )


def _calibration_signal_counts(
    selected_levels: dict[str, str],
    draft: QuestionDraft | None,
) -> tuple[int, int]:
    hard_values = {
        "two_core",
        "three_or_more",
        "cross_module",
        "five_to_seven",
        "multi_stage",
        "long_chain",
        "choose_optimal",
        "constructive",
        "hidden_entry",
        "multi_step",
        "hidden_key",
        "long_error_prone",
        "heavy_symbolic",
        "parameter_interval",
        "multiple_critical",
        "hidden_cases",
        "two_forms",
        "multi_switch",
        "complex_interlocked",
        "middle_late",
        "last_parts",
        "final_challenge",
    }
    easy_values = {
        "single_direct",
        "one_step",
        "direct_hint",
        "formula_apply",
        "direct_use",
        "simple_substitute",
        "none",
        "simple",
        "single_form",
        "textbook_basic",
        "regular_small",
    }
    hard_count = sum(1 for value in selected_levels.values() if value in hard_values)
    easy_count = sum(1 for value in selected_levels.values() if value in easy_values)

    text = _question_text_for_calibration(draft)
    if re.search(r"恒成立|存在|任意|参数|范围|最值|证明|分类讨论|临界|切线|零点", text):
        hard_count += 1
    if len(re.findall(r"\\frac|\\sqrt|\\begin|=|>|<|\\le|\\ge", text)) >= 8:
        hard_count += 1
    if draft and draft.question_type and draft.question_type.value in {"proof", "subjective"}:
        hard_count += 1
    return hard_count, easy_count


def _calibrate_difficulty_score(
    raw_score: int,
    *,
    selected_levels: dict[str, str],
    dimension_scores: dict[str, int],
    draft: QuestionDraft | None = None,
) -> tuple[int, list[str]]:
    if draft is None:
        return raw_score, []

    score = raw_score
    reasons: list[str] = []
    hard_count, easy_count = _calibration_signal_counts(selected_levels, draft)
    text = _question_text_for_calibration(draft)
    q_type = draft.question_type.value if draft.question_type else "unknown"
    formula_count = len(re.findall(r"\\frac|\\sqrt|\\begin|\\overrightarrow|\\vec|\$|=|>|<", text))
    has_answer_or_solution = bool((draft.answer_text or "").strip() or (draft.solution_text or "").strip())
    is_small_routine = q_type in {"choice", "fill_blank"} and hard_count <= 1

    if score < 20 and has_answer_or_solution and (formula_count >= 2 or q_type in {"choice", "fill_blank"}):
        score = 22 if easy_count >= 6 else 26
        reasons.append("routine_small_question_floor")

    if is_small_routine and score > 58:
        score = 58
        reasons.append("routine_small_question_cap")

    if score >= 75 and hard_count < 4:
        score = 64 if hard_count >= 2 else 56
        reasons.append("high_score_requires_multiple_hard_signals")
    elif score >= 65 and hard_count < 3:
        score = 58
        reasons.append("medium_high_requires_hard_signals")

    if score <= 34 and hard_count >= 3:
        score = 45
        reasons.append("hard_signals_lift_low_score")

    if selected_levels.get("exam_position") == "textbook_basic" and hard_count <= 1:
        score = min(score, 34)
        reasons.append("textbook_basic_cap")

    if dimension_scores.get("case_parameter", 0) >= 6 and dimension_scores.get("condition_transform", 0) >= 9:
        score = max(score, 65)
        reasons.append("parameter_transform_floor")

    return max(0, min(100, score)), reasons


def _grade_mapping_for_score(score: int, rubric: dict[str, Any]) -> dict[str, Any]:
    mapping = next(
        (
            item
            for item in rubric["grade_mapping"]
            if item["min_score"] <= score <= item["max_score"]
        ),
        None,
    )
    if mapping is None:
        raise ClassificationError(f"difficulty score {score} missed grade mapping")
    return mapping


def score_difficulty(
    features: dict[str, Any],
    rubric: dict[str, Any],
    *,
    draft: QuestionDraft | None = None,
) -> dict[str, Any]:
    # LLM 只负责选择各维度枚举，真正的 0-100 分和等级映射由后端固定 rubric 计算。
    # 这样同一道题在不同模型/不同时间下仍能保持可解释、可复核的难度口径。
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

    calibrated_score, calibration_reasons = _calibrate_difficulty_score(
        total_score,
        selected_levels=selected_levels,
        dimension_scores=dimension_scores,
        draft=draft,
    )
    mapping = _grade_mapping_for_score(calibrated_score, rubric)

    result = {
        "rubric_id": str(rubric["id"]),
        "rubric_version": rubric["version"],
        "score": calibrated_score,
        "raw_score": total_score,
        "calibrated_score": calibrated_score,
        "calibration_reasons": calibration_reasons,
        "difficulty": int(mapping["difficulty"]),
        "label": mapping["label"],
        "fine_label": mapping["fine_label"],
        "selected_levels": selected_levels,
        "dimension_scores": dimension_scores,
        "dimension_labels": dimension_labels,
        "evidence": {dimension["key"]: str(evidence.get(dimension["key"], "")) for dimension in rubric["dimensions"]},
    }
    return result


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


def build_batch_classification_prompt(
    drafts: list[QuestionDraft],
    topics_by_draft_id: dict[uuid.UUID, list[Topic]],
    rubric: dict[str, Any],
) -> str:
    items = []
    for draft in drafts:
        items.append(
            {
                "draft_id": str(draft.id),
                "question_type": draft.question_type.value if draft.question_type else "unknown",
                "stem": draft.stem_text or "",
                "options": draft.options_json or {},
                "answer": draft.answer_text or "",
                "solution": draft.solution_text or "",
                "candidate_topics": [topic.name for topic in topics_by_draft_id[draft.id]],
            }
        )
    selected_example = {dimension["key"]: "<allowed_value>" for dimension in rubric["dimensions"]}
    evidence_example = {dimension["key"]: "<一句话题干依据>" for dimension in rubric["dimensions"]}
    return f"""你是高中数学题目知识点与难度特征提取器。请对多道题分别分类。

任务：
1. 每道题从该题 candidate_topics 中选择最相关的 1-3 个知识点，必须使用原列表名称。
2. 每道题从每个难度维度 allowed_values 中选择一个 value。
3. 不要直接给分，难度分由后端计算。
4. 输出必须包含每个输入 draft_id，不能遗漏、不能新增。
5. 只输出 JSON，不要 Markdown。

题目数组：
{json.dumps(items, ensure_ascii=False)}

难度规则枚举：
{json.dumps(_rubric_for_prompt(rubric), ensure_ascii=False)}

必须输出严格 JSON：
{json.dumps({
    "items": [
        {
            "draft_id": "<原 draft_id>",
            "primary_topic": "<知识点名称>",
            "knowledge_points": [{"name": "<知识点名称>", "role": "primary|secondary", "confidence": 0.0}],
            "selected_levels": selected_example,
            "evidence": evidence_example,
            "classification_confidence": 0.0,
        }
    ]
}, ensure_ascii=False)}"""


def _parse_batch_features(data: Any, expected_ids: set[str]) -> dict[str, dict[str, Any]]:
    if len(expected_ids) == 1 and isinstance(data, dict) and "primary_topic" in data:
        draft_id = next(iter(expected_ids))
        return {draft_id: {**data, "draft_id": draft_id}}
    items = None
    if isinstance(data, dict):
        for key in ("items", "results", "data"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
    elif isinstance(data, list):
        items = data
    if not isinstance(items, list):
        raise ClassificationError("batch classification output missing items array")
    by_id: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        draft_id = str(item.get("draft_id") or "").strip()
        if draft_id not in expected_ids:
            raise ClassificationError(f"batch classification returned unknown draft_id: {draft_id}")
        if draft_id in by_id:
            raise ClassificationError(f"batch classification returned duplicate draft_id: {draft_id}")
        by_id[draft_id] = item
    missing = expected_ids - set(by_id)
    if missing:
        raise ClassificationError(f"batch classification missing draft_id: {', '.join(sorted(missing))}")
    return by_id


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
