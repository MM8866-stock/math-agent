"""分类服务的原文标签识别和难度评分规则。"""

import json
import re
from typing import Any

from app.models.question_draft import QuestionDraft
from app.models.topic import Topic
from app.services.classification.errors import ClassificationError
from app.services.classification.topic_matching import (
    match_topics_from_labels,
    normalize_label_text,
)


def extract_tag_value(text: str, tag_names: tuple[str, ...]) -> str | None:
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


def explicit_difficulty_label(text: str) -> str | None:
    """从原文难度标签中提取粗粒度难度。

    参数:
        text: 草稿原文、题干和解析拼接文本。

    返回:
        hard、medium、basic 之一；没有明确标签时返回 None。
    """

    value = extract_tag_value(text, ("难度", "难度等级", "难度系数"))
    if not value:
        return None
    compact = normalize_label_text(value)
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


def level_value(rubric: dict[str, Any], dimension_key: str, fallback: str) -> str:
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


def infer_rule_levels(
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
            "knowledge_span": level_value(rubric, "knowledge_span", "two_core"),
            "step_depth": level_value(rubric, "step_depth", "multi_stage"),
            "method_entry": level_value(rubric, "method_entry", "constructive"),
            "condition_transform": level_value(rubric, "condition_transform", "multi_step"),
            "calculation_load": level_value(rubric, "calculation_load", "long_error_prone"),
            "case_parameter": level_value(rubric, "case_parameter", "parameter_interval"),
            "representation_integration": level_value(rubric, "representation_integration", "two_forms"),
            "exam_position": level_value(rubric, "exam_position", "middle_late"),
        }
    if explicit_difficulty == "basic":
        return {
            dimension["key"]: dimension["levels"][0]["value"]
            for dimension in rubric["dimensions"]
        }

    return {
        "knowledge_span": level_value(
            rubric,
            "knowledge_span",
            "three_or_more" if topic_count >= 3 else "main_plus_auxiliary" if topic_count == 2 else "single_direct",
        ),
        "step_depth": level_value(
            rubric,
            "step_depth",
            "five_to_seven" if step_markers >= 5 else "three_to_four" if step_markers >= 3 else "two_steps",
        ),
        "method_entry": level_value(
            rubric,
            "method_entry",
            "choose_optimal" if has_parameter else "common_choice" if q_type in {"subjective", "proof"} else "formula_apply",
        ),
        "condition_transform": level_value(
            rubric,
            "condition_transform",
            "multi_step" if has_parameter else "text_to_relation" if q_type in {"subjective", "proof"} else "simple_substitute",
        ),
        "calculation_load": level_value(
            rubric,
            "calculation_load",
            "long_error_prone" if latex_count >= 10 else "medium" if latex_count >= 5 else "normal_algebra" if latex_count >= 2 else "simple",
        ),
        "case_parameter": level_value(
            rubric,
            "case_parameter",
            "parameter_interval" if has_parameter else "none",
        ),
        "representation_integration": level_value(
            rubric,
            "representation_integration",
            "two_forms" if has_geometry and q_type in {"subjective", "proof"} else "same_module" if has_geometry else "single_form",
        ),
        "exam_position": level_value(
            rubric,
            "exam_position",
            "middle" if q_type in {"subjective", "proof"} or explicit_difficulty == "medium" else "regular_small",
        ),
    }


def extract_source_label_features(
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
    topic_label = extract_tag_value(text, ("知识点", "考点", "知识标签"))
    matched_topics = match_topics_from_labels(topic_label, topics)
    if not matched_topics:
        return None

    explicit = explicit_difficulty_label(text)
    selected_levels = infer_rule_levels(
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


def question_text_for_calibration(draft: QuestionDraft | None) -> str:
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


def calibration_signal_counts(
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

    text = question_text_for_calibration(draft)
    if re.search(r"恒成立|存在|任意|参数|范围|最值|证明|分类讨论|临界|切线|零点", text):
        hard_count += 1
    if len(re.findall(r"\\frac|\\sqrt|\\begin|=|>|<|\\le|\\ge", text)) >= 8:
        hard_count += 1
    if draft and draft.question_type and draft.question_type.value in {"proof", "subjective"}:
        hard_count += 1
    return hard_count, easy_count


def calibrate_difficulty_score(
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
    hard_count, easy_count = calibration_signal_counts(selected_levels, draft)
    text = question_text_for_calibration(draft)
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


def grade_mapping_for_score(score: int, rubric: dict[str, Any]) -> dict[str, Any]:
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

    calibrated_score, calibration_reasons = calibrate_difficulty_score(
        total_score,
        selected_levels=selected_levels,
        dimension_scores=dimension_scores,
        draft=draft,
    )
    mapping = grade_mapping_for_score(calibrated_score, rubric)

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
