"""候选题置信度评分规则。

评分包含 7 个加分项和 5 个扣分项，最终分数会限制在 0 到 1 之间。
该分数用于审核排序和是否建议大模型纠错，不等同于模型概率。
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
    """计算候选题的业务置信度。

    参数:
    question_no_detected: 是否识别到题号。
    question_no_continuous: 题号是否连续。
    stem_text: 题干文本。
    question_type: 题型。
    options_json: 选择题选项。
    answer_text: 答案文本。
    solution_text: 解析文本。
    source_bbox: 绑定到的原文区域。
    is_complete: 大模型判断的题目完整性。
    llm_called: 是否已经调用过大模型。
    cross_page: 是否跨页。

    返回:
    0 到 1 之间的置信度分数。
    """
    # 置信度不是模型概率，而是给审核排序用的业务评分：题号、结构完整度和溯源都会影响分数。
    score = 0.0

    # 加分项 1：识别到题号。
    if question_no_detected:
        score += 0.20

    # 加分项 2：题干长度在常见范围内。
    stem_len = len(stem_text.strip())
    if 20 <= stem_len <= 500:
        score += 0.20

    # 加分项 3：选择题选项完整；非选择题默认通过该项。
    if question_type == "choice":
        if options_json and all(
            options_json.get(k, "").strip() for k in ("A", "B", "C", "D")
        ):
            score += 0.15
    else:
        score += 0.15  # 非选择题没有选项完整性要求。

    # 加分项 4：识别到答案字段。
    if answer_text and answer_text.strip():
        score += 0.15

    # 加分项 5：识别到解析字段。
    if solution_text and solution_text.strip():
        score += 0.10

    # 加分项 6：成功绑定到原文区域。
    if source_bbox:
        score += 0.10

    # 加分项 7：大模型认为题目完整；未调用时不扣该项。
    if not llm_called:
        score += 0.10
    elif is_complete:
        score += 0.10

    # 扣分项 1：题号不连续。
    if not question_no_continuous:
        score -= 0.15

    # 扣分项 2：跨页题更容易切分不完整。
    if cross_page:
        score -= 0.05

    # 扣分项 3：未能绑定原文区域。
    if not source_bbox:
        score -= 0.10

    # 扣分项 4：题干过短或过长。
    if stem_len < 10 or stem_len > 1000:
        score -= 0.10

    # 扣分项 5：选择题选项为空或重复。
    if question_type == "choice" and options_json:
        values = [v.strip() for v in options_json.values() if v]
        if any(not v for v in values) or len(values) != len(set(values)):
            score -= 0.10

    # 分数最终限制在 0 到 1，避免加减项叠加后越界。
    return max(0.0, min(1.0, score))


def should_trigger_llm(
    confidence: float,
    stem_text: str,
    question_type: str,
    options_json: dict[str, str] | None,
    question_no_continuous: bool,
) -> bool:
    """判断候选题是否建议进入大模型纠错。

    参数:
    confidence: 候选题业务置信度。
    stem_text: 题干文本。
    question_type: 题型。
    options_json: 选择题选项。
    question_no_continuous: 题号是否连续。

    返回:
    True 表示建议触发纠错，False 表示可以先进入普通人工审核。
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
