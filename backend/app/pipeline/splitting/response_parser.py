"""切题模型响应解析和字段容错修复。"""

import re
from typing import Any

from app.pipeline.markdown_splitter import (
    QuestionCandidate,
    _infer_question_type,
    _normalize_display_text,
    _normalize_options,
)
from app.pipeline.splitting.types import SplitRouteDecision


def _coerce_question_no(value: Any) -> int | None:
    """把模型输出的题号转换成整数。

    参数:
    value: 题号字段原始值。

    返回:
    可用题号；无法提取数字时返回 None。
    """
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        match = re.search(r"\d{1,3}", str(value))
        return int(match.group(0)) if match else None


def _coerce_options(value: Any) -> dict[str, str] | None:
    """规范化模型输出的选择题选项。

    参数:
    value: 选项字段原始值。

    返回:
    至少包含两个有效选项的字典；不足时返回 None。
    """
    if not isinstance(value, dict):
        return None
    options = {
        str(key).strip().upper(): str(item).strip()
        for key, item in value.items()
        if str(key).strip().upper() in {"A", "B", "C", "D", "E", "F"}
        and str(item).strip()
    }
    return _normalize_options(options if len(options) >= 2 else None)


def _text_or_none(value: Any) -> str | None:
    """把任意值转换成规范化文本。

    参数:
    value: 模型输出或规则切题得到的字段值。

    返回:
    去空白后的文本；空文本返回 None。
    """
    if value is None:
        return None
    text = _normalize_display_text(str(value).strip())
    return text or None


_INLINE_ANSWER_PATTERN = re.compile(
    r"(?:【\s*(?:参考答案|答案)\s*】|(?:参考答案|答案)\s*[:：])\s*(?P<answer>.*?)(?=(?:\n\s*(?:【\s*(?:解析|标注|知识点)\s*】|解析\s*[:：]))|\Z)",
    re.S,
)
_INLINE_SOLUTION_PATTERN = re.compile(
    r"(?:【\s*解析\s*】|解析\s*[:：])\s*(?P<solution>.*?)(?=(?:\n\s*【\s*(?:标注|知识点)\s*】)|\Z)",
    re.S,
)


def _clean_extracted_section(text: str | None) -> str | None:
    """清理从题干中拆出的答案或解析片段。

    参数:
    text: 正则匹配到的答案或解析文本。

    返回:
    去掉后续标注块后的文本；无有效内容时返回 None。
    """
    if not text:
        return None
    cleaned = re.sub(r"\n\s*#?\s*【\s*(?:标注|知识点)\s*】.*\Z", "", text, flags=re.S)
    return _text_or_none(cleaned)


def _repair_answer_solution_fields(
    *,
    raw_markdown: str,
    stem_text: str,
    answer_text: str | None,
    solution_text: str | None,
) -> tuple[str, str | None, str | None]:
    """把教师版内嵌答案和解析从题干中拆出。

    参数:
    raw_markdown: 原始题目 Markdown。
    stem_text: 当前题干文本。
    answer_text: 当前答案文本。
    solution_text: 当前解析文本。

    返回:
    修复后的题干、答案和解析。
    """
    repaired_stem = stem_text
    repaired_answer = answer_text
    repaired_solution = solution_text
    sources = [stem_text]
    if raw_markdown and raw_markdown != stem_text:
        sources.append(raw_markdown)

    if not repaired_answer:
        for source in sources:
            answer_match = _INLINE_ANSWER_PATTERN.search(source)
            if answer_match:
                repaired_answer = _clean_extracted_section(answer_match.group("answer"))
                if repaired_answer:
                    break

    if not repaired_solution:
        for source in sources:
            solution_match = _INLINE_SOLUTION_PATTERN.search(source)
            if solution_match:
                repaired_solution = _clean_extracted_section(solution_match.group("solution"))
                if repaired_solution:
                    break

    # 只从展示题干中移除答案/解析块，raw_markdown 继续保留完整溯源文本。
    repaired_stem = _INLINE_SOLUTION_PATTERN.sub("", repaired_stem)
    repaired_stem = _INLINE_ANSWER_PATTERN.sub("", repaired_stem)
    repaired_stem = _text_or_none(repaired_stem) or stem_text
    return repaired_stem, repaired_answer, repaired_solution


def _first_present(item: dict[str, Any], keys: tuple[str, ...]) -> Any:
    """按候选字段名顺序返回第一个非空值。

    参数:
    item: 模型输出的单题对象。
    keys: 兼容的字段名列表。

    返回:
    第一个不是 None 的字段值；都不存在时返回 None。
    """
    for key in keys:
        value = item.get(key)
        if value is not None:
            return value
    return None


def _candidate_from_item(item: dict[str, Any], index: int, line_cursor: int) -> QuestionCandidate | None:
    """把模型输出的单题对象转换成候选题。

    参数:
    item: 模型输出的题目字典。
    index: 当前题目在输出数组中的序号。
    line_cursor: 当前题目在合并 Markdown 中的起始行估计。

    返回:
    可进入后续绑定和入库流程的候选题；字段不足时返回 None。
    """
    raw_markdown = _text_or_none(
        _first_present(item, ("raw_markdown", "rawMarkdown", "markdown", "raw", "content"))
    )
    stem_text = _text_or_none(
        _first_present(item, ("stem_text", "stemText", "stem", "question", "question_text", "questionText"))
    ) or raw_markdown
    if not stem_text:
        return None

    options = _coerce_options(_first_present(item, ("options_json", "optionsJson", "options", "choices")))
    answer_text = _text_or_none(_first_present(item, ("answer_text", "answerText", "answer")))
    solution_text = _text_or_none(
        _first_present(item, ("solution_text", "solutionText", "solution", "analysis", "explanation"))
    )
    question_type = str(_first_present(item, ("question_type", "questionType", "type")) or "").strip()
    if question_type not in {"choice", "fill_blank", "subjective", "proof", "unknown"}:
        question_type = _infer_question_type(options, stem_text)

    raw_markdown = raw_markdown or stem_text
    stem_text, answer_text, solution_text = _repair_answer_solution_fields(
        raw_markdown=raw_markdown,
        stem_text=stem_text,
        answer_text=answer_text,
        solution_text=solution_text,
    )
    line_count = max(1, raw_markdown.count("\n") + 1)
    return QuestionCandidate(
        question_no=_coerce_question_no(_first_present(item, ("question_no", "questionNo", "no", "number"))) or index,
        raw_markdown=raw_markdown,
        stem_text=stem_text,
        options_json=options,
        answer_text=answer_text,
        solution_text=solution_text,
        question_type=question_type,
        source_line_start=line_cursor,
        source_line_end=line_cursor + line_count - 1,
    )


def _parse_llm_questions(data: Any, *, allow_empty: bool = False) -> list[QuestionCandidate]:
    """解析大模型切题 JSON 为候选题列表。

    参数:
    data: 大模型返回的 JSON 数据。
    allow_empty: 是否允许没有可用题目。

    返回:
    候选题列表。

    异常:
    ValueError: 输出结构缺少题目数组，或不允许为空却没有可用题目。
    """
    items = None
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in ("questions", "items", "data", "results"):
            if isinstance(data.get(key), list):
                items = data.get(key)
                break
    if not isinstance(items, list):
        raise ValueError("LLM split output missing questions array")

    candidates: list[QuestionCandidate] = []
    line_cursor = 0
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        candidate = _candidate_from_item(item, index, line_cursor)
        if candidate is None:
            continue
        candidates.append(candidate)
        line_cursor = candidate.source_line_end + 1

    if not candidates and not allow_empty:
        raise ValueError("LLM split output contains no usable questions")
    return candidates


def _parse_route_decision(data: Any, *, page_no: int) -> SplitRouteDecision:
    """解析页面路由模型输出。

    参数:
    data: 大模型返回的路由 JSON。
    page_no: 当前页码。

    返回:
    规范化后的页面路由决策。

    异常:
    ValueError: 输出不是对象。
    """
    if not isinstance(data, dict):
        raise ValueError("LLM route output must be an object")
    risk = str(data.get("risk_level") or "high").strip().lower()
    if risk not in {"low", "high"}:
        risk = "high"
    return SplitRouteDecision(
        page_no=page_no,
        has_questions=bool(data.get("has_questions")),
        risk_level=risk,
        likely_cross_page=bool(data.get("likely_cross_page")),
        image_dense=bool(data.get("image_dense")),
        reason=str(data.get("reason") or "").strip(),
    )

