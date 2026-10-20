"""题目区域清单校验。

坐标使用渲染页面宽高归一化到 0..1000。校验失败的题目保留在清单中，
但不能进入裁剪；低置信只产生警告，不阻止保存。人工核对过的题不再要求
二次确认低置信，但硬错误不能靠 reviewed 绕过。v2 另有 solution_status，
共享副本必须与 canonical 的页、范围、片段 ID 和角色一致。
"""

from __future__ import annotations

from typing import Any

from app.services.imports.limits import MAX_PDF_PAGES, MAX_QUESTIONS as MAX_QUESTIONS

SCHEMA_VERSION = "question-regions-v1"
SCHEMA_VERSION_V2 = "question-regions-v2"
LOW_CONFIDENCE = 0.8
MIN_AREA = 400.0
MIN_AREA_V2 = 1.0
OVERLAP_RATIO = 0.35
_ROLES = {"question", "continuation", "answer", "solution", "figure"}
_ROLES_V2 = _ROLES | {"table", "material"}
_V1_QUESTION_KEYS = {
    "question_key", "source_order", "question_no", "confidence", "parts",
    "reviewed", "errors", "warnings", "valid", "preview_urls",
}
_V1_PART_KEYS = {"page_no", "rect", "role"}
_V2_TOP_KEYS = {
    "schema_version", "questions", "shared_materials", "block_overrides",
    "manual_regions", "errors", "valid",
}
_V2_QUESTION_KEYS = _V1_QUESTION_KEYS | {
    "section_key", "shared_material_keys", "answer_status", "solution_status",
}
_V2_PART_KEYS = _V1_PART_KEYS | {
    "part_id", "block_ids", "source", "column", "material_key", "shared_part_id",
    "reason", "replaces_block_ids", "manual_role",
}
_ANSWER_STATES = {"linked", "source_absent", "not_selected", "unresolved"}
_PART_SOURCES = {"blocks", "manual_region", "manual_override", "shared_material"}
_OVERRIDE_KEYS = {
    "block_id", "rect", "owner_type", "owner_key", "role", "disposition", "reason", "suppressed",
}
_MANUAL_KEYS = {
    "manual_id", "page_no", "rect", "question_key", "role", "reason",
    "owner_type", "owner_key", "replaces_block_ids",
}
_MANUAL_OWNERS = {"question", "shared_material"}


class RegionManifestError(ValueError):
    """整份清单无法解析，而不是单个题目的几何问题。"""


def parse_region_manifest(payload: object, *, page_count: int) -> dict[str, Any]:
    """返回规范化清单。单题错误写在题目上，不生成裁剪资格。"""

    if not isinstance(payload, dict):
        raise RegionManifestError("区域清单必须是对象")
    version = payload.get("schema_version")
    if version == SCHEMA_VERSION:
        return _parse_v1(payload, page_count)
    if version == SCHEMA_VERSION_V2:
        return _parse_v2(payload, page_count)
    raise RegionManifestError("区域清单版本不受支持")


def _parse_v1(payload: dict[str, Any], page_count: int) -> dict[str, Any]:
    if set(payload) - {"schema_version", "questions"}:
        raise RegionManifestError("区域清单包含当前版本不认识的字段")
    if not isinstance(page_count, int) or isinstance(page_count, bool) or not 1 <= page_count <= MAX_PDF_PAGES:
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

    人工已经核对过的题（reviewed）不再要求确认低置信。硬错误仍看 errors，
    不因 reviewed 消失。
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
    if set(raw) - _V1_QUESTION_KEYS:
        raise RegionManifestError("区域清单包含当前版本不认识的字段")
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
    if not isinstance(raw, list) or not raw:
        return [], ["invalid_parts"]
    parts: list[dict[str, Any]] = []
    errors: list[str] = []
    for item in raw:
        if not isinstance(item, dict):
            errors.append("invalid_rect")
            continue
        if set(item) - _V1_PART_KEYS:
            raise RegionManifestError("区域清单包含当前版本不认识的字段")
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


def _rect(value: object, *, minimum: float = MIN_AREA) -> list[float] | None:
    if not isinstance(value, list) or len(value) != 4 or any(isinstance(item, bool) for item in value):
        return None
    try:
        numbers = [float(item) for item in value]
    except (TypeError, ValueError):
        return None
    x0, y0, x1, y1 = numbers
    if not all(number == number and abs(number) != float("inf") and 0 <= number <= 1000 for number in numbers):
        return None
    if x1 - x0 <= 0 or y1 - y0 <= 0 or (x1 - x0) * (y1 - y0) < minimum:
        return None
    return [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]


def _mark_overlaps(questions: list[dict[str, Any]], *, ignore_material: bool = False) -> None:
    placed: list[tuple[int, list[float], dict[str, Any]]] = []
    for question in questions:
        if not question["valid"]:
            continue
        conflict = False
        for part in question["parts"]:
            if ignore_material and (part.get("role") == "material" or part.get("source") == "shared_material"):
                continue
            for page_no, rect, other in placed:
                # 同一题的配图与选项交叠是正常版面，只有跨题交叠才是归属冲突。
                if other is not question and page_no == part["page_no"] and _overlap_ratio(rect, part["rect"]) > OVERLAP_RATIO:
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


def _parse_v2(payload: dict[str, Any], page_count: int) -> dict[str, Any]:
    if set(payload) - _V2_TOP_KEYS:
        raise RegionManifestError("区域清单包含当前版本不认识的字段")
    if "errors" in payload and not isinstance(payload["errors"], list):
        raise RegionManifestError("区域清单错误列表无效")
    if not isinstance(page_count, int) or isinstance(page_count, bool) or not 1 <= page_count <= MAX_PDF_PAGES:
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
        questions.append(_normalize_question_v2(raw, page_count, seen_keys, seen_orders))
    shared = _shared_materials(payload.get("shared_materials", []), questions, page_count)
    _bind_shared_parts(questions, shared)
    _mark_overlaps(questions, ignore_material=True)
    questions.sort(key=lambda item: (item["source_order"], item["question_key"]))
    manifest = {
        "schema_version": SCHEMA_VERSION_V2,
        "questions": questions,
        "shared_materials": shared,
        "block_overrides": _block_overrides(payload.get("block_overrides", [])),
        "manual_regions": _manual_regions(payload.get("manual_regions", []), page_count),
    }
    if questions:
        manifest["errors"] = manifest_errors(manifest)
    else:
        manifest["errors"] = [{"question_key": "", "code": "no_questions"}]
    manifest["valid"] = bool(questions) and not manifest["errors"]
    return manifest


def _normalize_question_v2(
    raw: object,
    page_count: int,
    seen_keys: set[str],
    seen_orders: set[int],
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return _invalid_question_v2("invalid", 10**9, ["invalid_question"])
    if set(raw) - _V2_QUESTION_KEYS:
        raise RegionManifestError("区域清单包含当前版本不认识的字段")
    base = _normalize_question(
        {key: value for key, value in raw.items() if key in _V1_QUESTION_KEYS and key != "parts"},
        page_count,
        seen_keys,
        seen_orders,
    )
    # v1 规范化会把缺片段当成错误；v2 片段另有字段，这里按 v2 重算。
    base["errors"] = [code for code in base["errors"] if code != "invalid_parts"]
    section = raw.get("section_key")
    if section is not None and (not isinstance(section, str) or not _valid_key(section)):
        base["errors"].append("invalid_section_key")
        section = None
    shared_keys = raw.get("shared_material_keys", [])
    if (
        not isinstance(shared_keys, list)
        or any(not isinstance(item, str) or not _valid_key(item) for item in shared_keys)
        or len(set(shared_keys)) != len(shared_keys)
    ):
        base["errors"].append("invalid_shared_material")
        shared_keys = []
    parts, part_errors = _normalize_parts_v2(raw.get("parts"), page_count, base["question_key"])
    base["parts"] = parts
    base["errors"] = list(dict.fromkeys([*base["errors"], *part_errors]))
    base["section_key"] = section
    base["shared_material_keys"] = list(shared_keys)
    base["answer_status"] = _choice(raw, "answer_status", "answer", parts, base["errors"])
    base["solution_status"] = _choice(raw, "solution_status", "solution", parts, base["errors"])
    base["errors"] = list(dict.fromkeys(base["errors"]))
    base["valid"] = not base["errors"]
    return base


def _invalid_question_v2(key: str, order: int, errors: list[str]) -> dict[str, Any]:
    question = _invalid_question(key, order, errors)
    question.update(
        section_key=None, shared_material_keys=[], answer_status="unresolved", solution_status="unresolved",
    )
    return question


def _choice(raw: dict[str, Any], field: str, role: str, parts: list[dict[str, Any]], errors: list[str]) -> str:
    has_role = any(part["role"] == role for part in parts)
    if field not in raw or raw.get(field) is None:
        return "linked" if has_role else "source_absent"
    value = raw.get(field)
    invalid_code = "invalid_answer_status" if field == "answer_status" else "invalid_solution_status"
    inconsistent = "answer_status_inconsistent" if field == "answer_status" else "solution_status_inconsistent"
    if value not in _ANSWER_STATES:
        errors.append(invalid_code)
        return "unresolved"
    allowed = value == "linked" and has_role or value in {"source_absent", "not_selected", "unresolved"} and not has_role
    if not allowed:
        errors.append(inconsistent)
    return value


def _normalize_parts_v2(
    raw: object,
    page_count: int,
    owner_key: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    if not isinstance(raw, list) or not raw:
        return [], ["invalid_parts"]
    errors: list[str] = []
    parts: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            errors.append("invalid_rect")
            continue
        if set(item) - _V2_PART_KEYS:
            raise RegionManifestError("区域清单包含当前版本不认识的字段")
        page_no = item.get("page_no")
        rect = _rect(item.get("rect"), minimum=MIN_AREA_V2)
        role = item.get("role") or "question"
        if not isinstance(page_no, int) or isinstance(page_no, bool) or not 1 <= page_no <= page_count:
            errors.append("invalid_page")
            continue
        if rect is None:
            errors.append("invalid_rect")
            continue
        if role not in _ROLES_V2:
            errors.append("invalid_role")
            continue
        if "manual_role" in item and item["manual_role"] != role:
            raise RegionManifestError("人工片段角色证据与当前角色不一致")
        part_id = item.get("part_id") or f"{owner_key}p{index:02d}"
        if not isinstance(part_id, str) or not _valid_key(part_id) or part_id in seen_ids:
            errors.append("invalid_part_id")
            continue
        seen_ids.add(part_id)
        source = item.get("source", "blocks")
        if source not in _PART_SOURCES:
            errors.append("invalid_part_source")
            continue
        block_ids = item.get("block_ids", [])
        if (
            not isinstance(block_ids, list)
            or any(not isinstance(block_id, str) or not block_id or len(block_id) > 64 for block_id in block_ids)
        ):
            errors.append("invalid_block_ids")
            continue
        column = item.get("column", 0)
        if not isinstance(column, int) or isinstance(column, bool):
            errors.append("invalid_column")
            continue
        part = {
            "part_id": part_id,
            "page_no": page_no,
            "rect": rect,
            "role": role,
            "block_ids": list(block_ids),
            "source": source,
            "column": column,
        }
        if "manual_role" in item:
            part["manual_role"] = role
        reason, replaces, extra_errors = _part_revision(item, source)
        errors.extend(extra_errors)
        if reason is not None:
            part["reason"] = reason
        if replaces is not None:
            part["replaces_block_ids"] = replaces
        for key in ("material_key", "shared_part_id"):
            if key not in item or item[key] is None:
                continue
            if not isinstance(item[key], str) or not _valid_key(item[key]):
                errors.append("invalid_shared_material")
                continue
            part[key] = item[key]
        parts.append(part)
    if not parts:
        errors.append("invalid_parts")
    return parts, list(dict.fromkeys(errors))


def _shared_materials(raw: object, questions: list[dict[str, Any]], page_count: int) -> list[dict[str, Any]]:
    if raw in (None, []):
        raw = []
    if not isinstance(raw, list):
        raise RegionManifestError("共享材料清单无效")
    referenced = {key for question in questions for key in question.get("shared_material_keys") or []}
    materials = []
    seen: set[str] = set()
    mismatched = False
    for item in raw:
        if not isinstance(item, dict) or set(item) - {"material_key", "question_keys", "parts"}:
            raise RegionManifestError("共享材料包含当前版本不认识的字段")
        key = item.get("material_key")
        if not isinstance(key, str) or not _valid_key(key) or key in seen:
            raise RegionManifestError("共享材料标识无效或重复")
        seen.add(key)
        expected = [question["question_key"] for question in questions if key in (question.get("shared_material_keys") or [])]
        declared = item.get("question_keys")
        if declared is not None and (
            not isinstance(declared, list) or any(not isinstance(value, str) for value in declared) or set(declared) != set(expected)
        ):
            mismatched = True
        parts, errors = _normalize_parts_v2(item.get("parts") or [{"page_no": 1, "rect": [0, 0, 1, 1]}], page_count, key)
        if "parts" not in item or not item.get("parts") or errors:
            raise RegionManifestError("共享材料片段无效")
        materials.append({"material_key": key, "question_keys": expected, "parts": parts})
    if seen != referenced or mismatched:
        orphan = bool(seen - referenced)
        for question in questions:
            missing = [key for key in question.get("shared_material_keys") or [] if key not in seen]
            if missing or orphan:
                if "dangling_shared_material" not in question["errors"]:
                    question["errors"].append("dangling_shared_material")
                question["valid"] = False
        if orphan and questions and all("dangling_shared_material" not in question["errors"] for question in questions):
            questions[0]["errors"].append("dangling_shared_material")
            questions[0]["valid"] = False
    return materials


def _block_overrides(raw: object) -> list[dict[str, Any]]:
    if raw in (None, []):
        return []
    if not isinstance(raw, list):
        raise RegionManifestError("块覆盖无效")
    overrides = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict) or set(item) - _OVERRIDE_KEYS or not isinstance(item.get("block_id"), str):
            raise RegionManifestError("块覆盖无效")
        if item["block_id"] in seen or len(item["block_id"]) > 64:
            raise RegionManifestError("块覆盖无效")
        seen.add(item["block_id"])
        override: dict[str, Any] = {"block_id": item["block_id"], "suppressed": item.get("suppressed") is True}
        if "rect" in item:
            rect = _rect(item["rect"], minimum=MIN_AREA_V2)
            if rect is None:
                raise RegionManifestError("块覆盖坐标无效")
            override["rect"] = rect
        for key in ("owner_type", "owner_key", "role", "disposition", "reason"):
            if key not in item:
                continue
            if item[key] is not None and not isinstance(item[key], str):
                raise RegionManifestError("块覆盖无效")
            if isinstance(item[key], str) and len(item[key]) > 80:
                raise RegionManifestError("块覆盖无效")
            override[key] = item[key]
        if override["suppressed"] and not (override.get("reason") or "").strip():
            override["reason"] = "人工排除识别块"
        overrides.append(override)
    return overrides


def _manual_regions(raw: object, page_count: int) -> list[dict[str, Any]]:
    if raw in (None, []):
        return []
    if not isinstance(raw, list):
        raise RegionManifestError("人工补框无效")
    regions = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict) or set(item) - _MANUAL_KEYS:
            raise RegionManifestError("人工补框无效")
        rect = _rect(item.get("rect"), minimum=MIN_AREA_V2)
        page_no = item.get("page_no")
        if rect is None or not isinstance(page_no, int) or isinstance(page_no, bool) or not 1 <= page_no <= page_count:
            raise RegionManifestError("人工补框坐标无效")
        manual_id = item.get("manual_id")
        reason = item.get("reason", "")
        owner_type = item.get("owner_type") or "question"
        owner_key = item.get("owner_key")
        question_key = item.get("question_key")
        role = item.get("role") or ("material" if owner_type == "shared_material" else "question")
        if owner_type not in _MANUAL_OWNERS or not isinstance(manual_id, str) or not _valid_key(manual_id) or manual_id in seen:
            raise RegionManifestError("人工补框无效")
        if not isinstance(reason, str) or len(reason) > 200:
            raise RegionManifestError("人工补框说明无效")
        reason = reason.strip() or "人工补充裁剪范围"
        if owner_type == "question":
            if owner_key is None:
                owner_key = question_key
            if question_key is None:
                question_key = owner_key
            if (
                not isinstance(owner_key, str) or not _valid_key(owner_key) or question_key != owner_key
                or role not in _ROLES_V2
            ):
                raise RegionManifestError("人工补框无效")
        else:
            if not isinstance(owner_key, str) or not _valid_key(owner_key) or role != "material":
                raise RegionManifestError("人工补框无效")
            if question_key is not None and (not isinstance(question_key, str) or not _valid_key(question_key)):
                raise RegionManifestError("人工补框无效")
        replaces = _manual_block_ids(item)
        seen.add(manual_id)
        region = {
            "manual_id": manual_id,
            "page_no": page_no,
            "rect": rect,
            "role": role,
            "reason": reason.strip(),
            "owner_type": owner_type,
            "owner_key": owner_key,
        }
        if isinstance(question_key, str):
            region["question_key"] = question_key
        if replaces is not None:
            region["replaces_block_ids"] = replaces
        regions.append(region)
    return regions


def _manual_block_ids(item: dict[str, Any]) -> list[str] | None:
    if "replaces_block_ids" not in item:
        return None
    raw_ids = item.get("replaces_block_ids")
    if (
        not isinstance(raw_ids, list) or len(raw_ids) > 40 or len(set(raw_ids)) != len(raw_ids)
        or any(not isinstance(block_id, str) or not block_id or len(block_id) > 64 for block_id in raw_ids)
    ):
        raise RegionManifestError("人工补框无效")
    return list(raw_ids)


def _part_revision(item: dict[str, Any], source: str) -> tuple[str | None, list[str] | None, list[str]]:
    errors: list[str] = []
    reason = None
    raw_reason = item.get("reason")
    if source in {"manual_override", "manual_region"}:
        if raw_reason is not None and (not isinstance(raw_reason, str) or len(raw_reason) > 200):
            errors.append("manual_reason_required")
        else:
            reason = (raw_reason or "").strip() or "人工调整裁剪片段"
    elif isinstance(raw_reason, str) and raw_reason.strip():
        if len(raw_reason) > 200:
            errors.append("manual_reason_required")
        else:
            reason = raw_reason.strip()
    replaces = None
    if "replaces_block_ids" in item and item.get("replaces_block_ids") is not None:
        raw_ids = item.get("replaces_block_ids")
        if (
            not isinstance(raw_ids, list) or len(raw_ids) > 40
            or any(not isinstance(block_id, str) or not block_id or len(block_id) > 64 for block_id in raw_ids)
        ):
            errors.append("invalid_block_ids")
        else:
            replaces = list(dict.fromkeys(raw_ids))
    return reason, replaces, errors


def _bind_shared_parts(questions: list[dict[str, Any]], materials: list[dict[str, Any]]) -> None:
    canonical: dict[tuple[str, str], dict[str, Any]] = {}
    for material in materials:
        for part in material["parts"]:
            canonical[(material["material_key"], part["part_id"])] = part
            if part["role"] == "material":
                continue
            for question in questions:
                if material["material_key"] in (question.get("shared_material_keys") or []):
                    _add_error(question, "shared_material_mismatch")
    for question in questions:
        for part in question["parts"]:
            if part.get("role") != "material" and not part.get("material_key") and part.get("source") != "shared_material":
                continue
            material_key = part.get("material_key")
            shared_id = part.get("shared_part_id")
            source = canonical.get((material_key, shared_id)) if isinstance(material_key, str) and isinstance(shared_id, str) else None
            mismatched = (
                part.get("role") != "material"
                or source is None
                or source["page_no"] != part["page_no"]
                or source["rect"] != part["rect"]
                or source["role"] != "material"
            )
            if mismatched:
                _add_error(question, "shared_material_mismatch" if material_key else "exclusive_as_material")
        question["valid"] = not question["errors"]


def _add_error(question: dict[str, Any], code: str) -> None:
    if code not in question["errors"]:
        question["errors"].append(code)
    question["valid"] = False
