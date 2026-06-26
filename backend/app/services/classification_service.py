"""题目知识点分类、难度特征提取和元数据建议落库服务。"""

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
from app.models.llm_call_log import LlmCallLog
from app.models.question_draft import ClassificationStatus, MetadataStatus, QuestionDraft
from app.models.question_metadata_suggestion import (
    MetadataSuggestionStatus,
    QuestionMetadataSuggestion,
)
from app.models.topic import Topic
from app.services.classification.errors import ClassificationError
from app.services.classification.prompts import (
    build_batch_classification_prompt,
    build_classification_prompt,
)
from app.services.classification.response_parsing import (
    parse_batch_features as _parse_batch_features,
    parse_json_object as _parse_json_object,
)
from app.services.classification.taxonomy import (
    ensure_default_taxonomy,
    load_active_rubric,
    load_topics,
)
from app.services.classification.topic_matching import (
    match_topics_from_labels as _match_topics_from_labels,
    normalize_label_text as _normalize_label_text,
    select_candidate_topics,
)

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
LLM_MAX_ATTEMPTS = 3
LLM_RETRY_DELAYS_SECONDS = (4.0, 12.0)
LLM_RETRY_STATUS_CODES = {403, 408, 429, 500, 502, 503, 504}
LLM_FAST_FAIL_STATUS_CODES = {429}


def _extract_tag_value(text: str, tag_names: tuple[str, ...]) -> str | None:
    """从教师版原文中提取指定标签内容。

    参数:
    text: 草稿原文、题干和解析拼接文本。
    tag_names: 可识别的标签名称，如知识点、考点、难度。

    返回:
    标签内容文本；没有命中时返回 None。
    """
    tag_pattern = "|".join(re.escape(name) for name in tag_names)
    pattern = re.compile(
        rf"(?:【\s*(?:标注|标签)\s*】\s*)?【\s*(?:{tag_pattern})\s*】\s*"
        rf"(?P<value>.*?)(?=(?:【\s*[\u4e00-\u9fffA-Za-z0-9_ -]+\s*】)|$)",
        re.S,
    )
    matches = [match.group("value").strip() for match in pattern.finditer(text or "")]
    return "\n".join(match for match in matches if match) or None


def _explicit_difficulty_label(text: str) -> str | None:
    """从原文难度标签中提取粗粒度难度。

    参数:
    text: 草稿原文、题干和解析拼接文本。

    返回:
    hard、medium、basic 之一；没有明确标签时返回 None。
    """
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
    """按维度返回合法的难度等级值。

    参数:
    rubric: 当前启用的难度规则。
    dimension_key: 难度维度 key。
    fallback: 规则推断出的兜底等级值。

    返回:
    兜底等级值合法时返回它，否则返回该维度第一个等级值。
    """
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
    """根据题目文本规则推断各难度维度等级。

    参数:
    draft: 待分类草稿。
    topic_count: 已命中的知识点数量。
    explicit_difficulty: 原文难度标签推断值。
    rubric: 当前启用的难度规则。

    返回:
    以难度维度 key 为键、等级 value 为值的字典。
    """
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
    """从教师版原文标签中提取分类特征。

    参数:
    draft: 待分类草稿。
    topics: 学科全部启用知识点。
    rubric: 当前启用的难度规则。

    返回:
    可直接进入落库流程的分类特征；原文无可匹配标签时返回 None。
    """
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


def _response_error_message(resp: httpx.Response, body: dict[str, Any] | None) -> str:
    """整理大模型分类接口错误信息。

    参数:
    resp: 大模型接口响应。
    body: 已解析的响应体，解析失败时为 None。

    返回:
    包含状态码和错误正文的文本。
    """
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("code") or resp.text
            return f"{resp.status_code} {message}"
    return f"{resp.status_code} {resp.text[:1000]}"


def _should_retry_llm_status(status_code: int) -> bool:
    """判断分类接口状态码是否应该重试。

    参数:
    status_code: HTTP 状态码。

    返回:
    True 表示可重试，False 表示应快速失败。
    """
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
    """调用分类大模型并记录调用日志。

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

    异常:
    ClassificationError: 未配置接口、请求失败、响应结构错误或 JSON 解析失败。
    """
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
    """拼接用于难度校准的题目文本。

    参数:
    draft: 待校准草稿；为空时表示没有题目上下文。

    返回:
    题干、选项、答案和解析拼接后的文本。
    """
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
    """统计难度校准需要的偏难和偏易信号数量。

    参数:
    selected_levels: 各难度维度已选等级。
    draft: 待校准草稿。

    返回:
    偏难信号数量和偏易信号数量。
    """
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
    """按题型和文本信号校准原始难度分。

    参数:
    raw_score: 按 rubric 直接相加得到的原始分。
    selected_levels: 各难度维度已选等级。
    dimension_scores: 各难度维度分数。
    draft: 待校准草稿。

    返回:
    校准后的 0 到 100 分，以及触发校准的原因列表。
    """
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
    """按总分查找难度等级映射。

    参数:
    score: 校准后的难度分。
    rubric: 当前启用的难度规则。

    返回:
    分数所在区间对应的难度等级、标签和细分标签。

    异常:
    ClassificationError: 分数没有命中任何等级区间。
    """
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
    """用固定难度规则计算草稿难度分和等级。

    参数:
    features: 大模型或规则提取的难度维度选择。
    rubric: 当前启用的难度规则。
    draft: 可选的草稿上下文，用于校准分数。

    返回:
    包含总分、原始分、等级、维度分、证据和校准原因的难度元数据。

    异常:
    ClassificationError: 特征缺少维度选择或包含非法等级值。
    """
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
