"""Confidence scoring algorithm for question candidates.

Based on implementation spec § 7:
  - 7 bonus items (+)
  - 5 penalty items (-)
  - Final score clamped to [0, 1]
"""

import logging

logger = logging.getLogger(__name__)


def compute_confidence(
    *,
    question_no_detected: bool = False,
    question_no_continuous: bool = True,
    stem_text: str = "",
    question_type: str = "unknown",
    options_json: dict[str, str] | None = None,
    answer_text: str | None = None,
    solution_text: str | None = None,
    source_bbox: dict | None = None,
    is_complete: bool = True,  # from LLM, or True if LLM not called
    llm_called: bool = False,
    cross_page: bool = False,
) -> float:
    """Compute confidence score for a question candidate.

    Returns:
        Confidence score in [0.0, 1.0].
    """
    # 置信度不是模型概率，而是给审核排序用的业务评分：题号、结构完整度和溯源都会影响分数。
    score = 0.0

    # --- Bonuses ---

    # 1. Question number detected (+0.20)
    if question_no_detected:
        score += 0.20

    # 2. Stem length reasonable (+0.20): 20~500 chars
    stem_len = len(stem_text.strip())
    if 20 <= stem_len <= 500:
        score += 0.20

    # 3. Choice options complete (+0.15) or non-choice (auto full)
    if question_type == "choice":
        if options_json and all(
            options_json.get(k, "").strip() for k in ("A", "B", "C", "D")
        ):
            score += 0.15
    else:
        score += 0.15  # non-choice gets full points here

    # 4. Answer field present (+0.15)
    if answer_text and answer_text.strip():
        score += 0.15

    # 5. Solution field present (+0.10)
    if solution_text and solution_text.strip():
        score += 0.10

    # 6. Bbox binding success (+0.10)
    if source_bbox:
        score += 0.10

    # 7. LLM complete (+0.10) or LLM not called (auto full)
    if not llm_called:
        score += 0.10
    elif is_complete:
        score += 0.10

    # --- Penalties ---

    # 1. Question number discontinuous (-0.15)
    if not question_no_continuous:
        score -= 0.15

    # 2. Cross-page question (-0.05)
    if cross_page:
        score -= 0.05

    # 3. Bbox binding failed (-0.10)
    if not source_bbox:
        score -= 0.10

    # 4. Stem too short or too long (-0.10)
    if stem_len < 10 or stem_len > 1000:
        score -= 0.10

    # 5. Options have duplicates or empty values (-0.10)
    if question_type == "choice" and options_json:
        values = [v.strip() for v in options_json.values() if v]
        if any(not v for v in values) or len(values) != len(set(values)):
            score -= 0.10

    # Clamp to [0, 1]
    return max(0.0, min(1.0, score))


def should_trigger_llm(
    confidence: float,
    stem_text: str,
    question_type: str,
    options_json: dict[str, str] | None,
    question_no_continuous: bool,
) -> bool:
    """Determine if LLM correction should be auto-triggered.

    Based on spec § 7.5.
    """
    # 当前字段只作为“建议校正”标记；真正是否调用单题校正由后续审核/任务入口决定。
    if confidence < 0.65:
        return True
    if not stem_text or not stem_text.strip():
        return True
    if question_type == "choice" and options_json:
        if any(not options_json.get(k, "").strip() for k in ("A", "B", "C", "D")):
            return True
    if not question_no_continuous:
        return True
    return False
