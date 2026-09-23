"""题目区域清单校验。

坐标使用渲染页面宽高归一化到 0..1000。校验失败的题目保留在清单中，
但不能进入裁剪；低置信只产生警告，不阻止保存，人工核对过的题不再要求二次确认。
"""

from __future__ import annotations

from typing import Any

SCHEMA_VERSION = "question-regions-v1"
MAX_QUESTIONS = 80
MAX_PARTS = 6
LOW_CONFIDENCE = 0.8
MIN_AREA = 400.0
OVERLAP_RATIO = 0.35
_ROLES = {"question", "continuation", "answer", "solution", "figure"}


class RegionManifestError(ValueError):
    """整份清单无法解析，而不是单个题目的几何问题。"""


def parse_region_manifest(payload: object, *, page_count: int) -> dict[str, Any]:
    """返回规范化清单。单题错误写在题目上，不生成裁剪资格。"""

    if not isinstance(payload, dict):
        raise RegionManifestError("区域清单必须是对象")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise RegionManifestError("区域清单版本不受支持")
    if not isinstance(page_count, int) or page_count < 1 or page_count > 40:
        raise RegionManifestError("PDF 页数超出可校对范围")
    raw_questions = payload.get("questions")
    if not isinstance(raw_questions, list):
        raise RegionManifestError("区域清单缺少题目数组")
    if len(raw_questions) > MAX_QUESTIONS:
        raise RegionManifestError("题目数量超出上限")

    questions: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    seen_orders: set[int] = set()
    for raw in raw_questions:
        questions.append(_normalize_question(raw, page_count, seen_keys, seen_orders))
    _mark_overlaps(questions)
    questions.sort(key=lambda item: (item["source_order"], item["question_key"]))
    return {"schema_version": SCHEMA_VERSION, "questions": questions}


def manifest_errors(manifest: dict[str, Any]) -> list[dict[str, str]]:
    """收集阻止确认的单题错误。"""

    errors: list[dict[str, str]] = []
    for question in manifest.get("questions") or []:
        for code in question.get("errors") or []:
            errors.append({"question_key": question["question_key"], "code": code})
    return errors


def low_confidence_tokens(manifest: dict[str, Any]) -> list[str]:
    """返回必须被人工明确接受的低置信标记。

    人工已经核对过的题（reviewed）不再要求确认，否则保存一次就会被重新要求一次，
    确认按钮永远点不动。
    """

    tokens: list[str] = []
    for question in manifest.get("questions") or []:
        if question.get("reviewed") is True:
            continue
        if "low_confidence" in (question.get("warnings") or []):
            tokens.append(f"{question['question_key']}:low_confidence")
    return tokens


def question_geometry(question: dict[str, Any]) -> tuple:
    """用于判断保存时一道题的区域是否改变。"""

    return tuple(
        (part["page_no"], tuple(part["rect"]), part["role"])
        for part in question.get("parts") or []
    )


def _normalize_question(
    raw: object,
    page_count: int,
    seen_keys: set[str],
    seen_orders: set[int],
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(raw, dict):
        return _invalid_question("invalid", 10**9, ["invalid_question"])
    key = raw.get("question_key")
    if not isinstance(key, str) or not _valid_key(key) or key in seen_keys:
        errors.append("duplicate_question_key" if isinstance(key, str) and key in seen_keys else "invalid_question_key")
        key = key if isinstance(key, str) and _valid_key(key) else f"invalid-{len(seen_keys) + 1}"
    seen_keys.add(key)
    order = raw.get("source_order")
    if not isinstance(order, int) or isinstance(order, bool) or order < 1 or order in seen_orders:
        errors.append("duplicate_source_order" if isinstance(order, int) and order in seen_orders else "invalid_source_order")
        order = 10**9
    else:
        seen_orders.add(order)
    number = raw.get("question_no")
    if number is not None and (not isinstance(number, str) or len(number) > 32):
        errors.append("invalid_question_no")
        number = None
    confidence = raw.get("confidence", 1)
    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= float(confidence) <= 1:
        errors.append("invalid_confidence")
        confidence = 0
    elif float(confidence) < LOW_CONFIDENCE:
        warnings.append("low_confidence")
    parts, part_errors = _normalize_parts(raw.get("parts"), page_count)
    errors.extend(part_errors)
    return {
        "question_key": key,
        "source_order": order,
        "question_no": number,
        "parts": parts,
        "confidence": round(float(confidence), 4),
        "errors": errors,
        "warnings": warnings,
        "reviewed": raw.get("reviewed") is True,
        "valid": not errors,
    }


def _normalize_parts(raw: object, page_count: int) -> tuple[list[dict[str, Any]], list[str]]:
    if not isinstance(raw, list) or not raw or len(raw) > MAX_PARTS:
        return [], ["invalid_parts"]
    parts: list[dict[str, Any]] = []
    errors: list[str] = []
    for item in raw:
        if not isinstance(item, dict):
            errors.append("invalid_rect")
            continue
        page_no = item.get("page_no")
        rect = item.get("rect")
        role = item.get("role") or "question"
        if not isinstance(page_no, int) or isinstance(page_no, bool) or not 1 <= page_no <= page_count:
            errors.append("invalid_page")
            continue
        parsed = _rect(rect)
        if parsed is None:
            errors.append("invalid_rect")
            continue
        if role not in _ROLES:
            errors.append("invalid_role")
            continue
        parts.append({"page_no": page_no, "rect": parsed, "role": role})
    if not parts:
        errors.append("invalid_parts")
    return parts, list(dict.fromkeys(errors))


def _rect(value: object) -> list[float] | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    try:
        numbers = [float(item) for item in value]
    except (TypeError, ValueError):
        return None
    x0, y0, x1, y1 = numbers
    if not all(0 <= item <= 1000 for item in numbers):
        return None
    if x1 - x0 <= 0 or y1 - y0 <= 0 or (x1 - x0) * (y1 - y0) < MIN_AREA:
        return None
    return [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]


def _mark_overlaps(questions: list[dict[str, Any]]) -> None:
    placed: list[tuple[int, list[float], dict[str, Any]]] = []
    for question in questions:
        if not question["valid"]:
            continue
        conflict = False
        for part in question["parts"]:
            for page_no, rect, other in placed:
                if page_no == part["page_no"] and _overlap_ratio(rect, part["rect"]) > OVERLAP_RATIO:
                    conflict = True
                    if "overlap" not in other["errors"]:
                        other["errors"].append("overlap")
                        other["valid"] = False
            placed.append((part["page_no"], part["rect"], question))
        if conflict and "overlap" not in question["errors"]:
            question["errors"].append("overlap")
            question["valid"] = False


def _overlap_ratio(left: list[float], right: list[float]) -> float:
    x0 = max(left[0], right[0])
    y0 = max(left[1], right[1])
    x1 = min(left[2], right[2])
    y1 = min(left[3], right[3])
    if x1 <= x0 or y1 <= y0:
        return 0
    intersection = (x1 - x0) * (y1 - y0)
    return intersection / min(_area(left), _area(right))


def _area(rect: list[float]) -> float:
    return max((rect[2] - rect[0]) * (rect[3] - rect[1]), 1)


def _valid_key(value: str) -> bool:
    if not 1 <= len(value) <= 24:
        return False
    return all(character.isalnum() or character in {"_", "-"} for character in value)


def _invalid_question(key: str, order: int, errors: list[str]) -> dict[str, Any]:
    return {
        "question_key": key,
        "source_order": order,
        "question_no": None,
        "parts": [],
        "confidence": 0,
        "errors": errors,
        "warnings": [],
        "reviewed": False,
        "valid": False,
    }
