"""question-block-labels-v3：只接受归属，不接受模型坐标。"""

from __future__ import annotations

import re
from typing import Any

from app.services.imports.layout_geometry import build_question_regions

LABEL_SCHEMA_VERSION = "question-block-labels-v3"
LABEL_ROLES_V3 = (
    "question_start", "question_body", "option", "subquestion", "figure", "table",
    "answer", "solution", "material", "structure", "page_furniture", "unknown",
)
OWNER_TYPES = ("question", "shared_material", "excluded", "unresolved")
_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,23}$")
_FORBIDDEN = {
    "rect", "bbox", "parts", "x", "y", "width", "height", "polygon", "points",
    "path", "file", "url", "image_path", "asset_ref", "storage_key", "coordinates",
    "page_no", "coordinate_space",
}
V3_INSTRUCTION = (
    "你是试卷块归题器。输入 blocks 的 id、页码、kind、参考文字、阅读顺序和已有坐标只用于判断归属。"
    "每个输入 id 恰好一条标签。owner_type 只能是 question、shared_material、excluded、unresolved。"
    "question 的 owner_key 必须是 questions 里的 question_key；shared_material 的 owner_key 必须是材料 key；"
    "excluded 和 unresolved 的 owner_key 必须为 null。role 只能是："
    + "、".join(LABEL_ROLES_V3)
    + "。每道自动题恰好一个 question_start。答案区重复题号、小问 (1)(2) 和选项都不是新的题面起点。"
    "不同章节可以出现相同 question_no，不要按数字把它们并成一题。共享材料必须同时给出材料对象和题目引用。"
    "排除项必须写 reason。不知道归属就用 unresolved/unknown，不能省略。"
    "禁止输出 rect、bbox、parts、坐标、路径或题干转写。"
    '只输出 {"schema_version":"question-block-labels-v3","questions":[{"question_key":"q0001","question_no":"1","section_key":"s1","shared_material_keys":["m0001"]}],"shared_materials":[{"material_key":"m0001"}],"blocks":[{"block_id":"p1b0000","owner_type":"question","owner_key":"q0001","role":"question_start"}]}。'
)


def manifest_from_block_labels(payload: object, blocks: list[dict], stats: dict | None = None):
    """校验 v3 标签并生成 question-regions-v2。失败时不返回半份区域。"""

    stats = stats if stats is not None else {}
    labels, questions, shared, error = validate_block_labels(payload, blocks)
    if labels is None:
        stats["invalid_reason"] = error
        return None, {"invalid_reason": error, "stats": stats}
    manifest, extras = build_question_regions(questions, shared, labels, blocks)
    extras["stats"] = {**stats, **extras.get("stats", {})}
    return manifest, extras


def validate_block_labels(payload: object, blocks: list[dict], *, partial: bool = False):
    """返回 (labels, questions, shared_materials, error)；分批时只延后全卷约束。"""

    if not isinstance(payload, dict) or payload.get("schema_version") != LABEL_SCHEMA_VERSION:
        return None, None, None, "标签协议版本不受支持"
    if set(payload) != {"schema_version", "questions", "shared_materials", "blocks"}:
        return None, None, None, "标签只能包含题目、共享材料和块归属"
    forbidden = _forbidden_key(payload)
    if forbidden:
        return None, None, None, "标签包含坐标、路径或其他禁止字段"
    questions, question_error = _questions(payload.get("questions"), partial=partial)
    if question_error:
        return None, None, None, question_error
    shared, shared_error = _shared(payload.get("shared_materials"), questions, partial=partial)
    if shared_error:
        return None, None, None, shared_error
    labels, label_error = _blocks(payload.get("blocks"), blocks, questions, shared, partial=partial)
    if label_error:
        return None, None, None, label_error
    return labels, questions, shared, None


def _questions(rows, *, partial: bool = False) -> tuple[list[dict] | None, str | None]:
    if not isinstance(rows, list) or (not rows and not partial):
        return None, "没有可接受的题目"
    questions = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"question_key", "question_no", "section_key", "shared_material_keys"}:
            return None, "题目记录包含非法字段"
        key = row.get("question_key")
        if not isinstance(key, str) or not _KEY.fullmatch(key) or key in seen:
            return None, "题目标识无效或重复"
        seen.add(key)
        number = row.get("question_no")
        if number is not None and (not isinstance(number, str) or not number.strip() or len(number) > 32):
            return None, "卷面题号无效"
        section = row.get("section_key")
        if section is not None and (not isinstance(section, str) or not _KEY.fullmatch(section)):
            return None, "章节标识无效"
        shared_keys = row.get("shared_material_keys", [])
        if not isinstance(shared_keys, list) or any(not isinstance(item, str) or not _KEY.fullmatch(item) for item in shared_keys):
            return None, "共享材料引用无效"
        if len(set(shared_keys)) != len(shared_keys):
            return None, "共享材料引用重复"
        questions.append({
            "question_key": key,
            "question_no": number.strip() if isinstance(number, str) else None,
            "section_key": section,
            "shared_material_keys": list(shared_keys),
        })
    return questions, None


def _shared(rows, questions: list[dict], *, partial: bool = False) -> tuple[list[dict] | None, str | None]:
    if not isinstance(rows, list):
        return None, "共享材料清单无效"
    shared = []
    seen = set()
    referenced = {key for question in questions for key in question["shared_material_keys"]}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"material_key"}:
            return None, "共享材料记录包含非法字段"
        key = row.get("material_key")
        if not isinstance(key, str) or not _KEY.fullmatch(key) or key in seen:
            return None, "共享材料标识无效或重复"
        seen.add(key)
        shared.append({"material_key": key})
    if not (referenced <= seen if partial else seen == referenced):
        return None, "共享材料必须被题目引用，且不能有悬空材料"
    return shared, None


def _blocks(rows, blocks: list[dict], questions: list[dict], shared: list[dict], *, partial: bool = False):
    if not isinstance(rows, list):
        return None, "块标签无效"
    expected = {block["id"] for block in blocks if block.get("label_input", True)}
    question_keys = {question["question_key"] for question in questions}
    material_keys = {item["material_key"] for item in shared}
    labels: dict[str, dict] = {}
    starts: dict[str, int] = {}
    material_blocks: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"block_id", "owner_type", "owner_key", "role", "reason"}:
            return None, "块标签包含非法字段"
        block_id = row.get("block_id")
        if not isinstance(block_id, str) or block_id not in expected or block_id in labels:
            return None, "块编号缺失、未知或重复"
        owner_type = row.get("owner_type")
        role = row.get("role")
        owner_key = row.get("owner_key")
        reason = row.get("reason")
        if owner_type not in OWNER_TYPES or role not in LABEL_ROLES_V3:
            return None, "块归属或角色无效"
        if reason is not None and (not isinstance(reason, str) or not reason.strip() or len(reason) > 80):
            return None, "归属理由无效"
        if owner_type == "question":
            if owner_key not in question_keys:
                return None, "题目归属指向不存在的题"
            if role in {"page_furniture", "material"}:
                return None, "题目块不能标成页眉或共享材料"
        elif owner_type == "shared_material":
            if owner_key not in material_keys or role == "question_start":
                return None, "共享材料归属无效"
            material_blocks.add(owner_key)
        elif owner_key is not None or (owner_type == "excluded" and not reason):
            return None, "排除或未解决块的归属无效"
        if role == "question_start":
            if owner_type != "question":
                return None, "题目起点必须属于题目"
            starts[owner_key] = starts.get(owner_key, 0) + 1
        labels[block_id] = {
            "block_id": block_id,
            "owner_type": owner_type,
            "owner_key": owner_key,
            "role": role,
            "reason": reason,
            "assignment_source": "model_label",
        }
    if set(labels) != expected:
        return None, "输入块未全部返回标签"
    if any(starts.get(key, 0) > 1 if partial else starts.get(key, 0) != 1 for key in question_keys):
        return None, "每道题必须且只能有一个题面起点"
    if not partial and material_blocks != material_keys:
        return None, "共享材料没有对应内容块"
    unresolved = [row for row in labels.values() if row["owner_type"] in {"unresolved", "excluded"}]
    if not partial and len(unresolved) == len(labels):
        return None, "全部块都未归入题目"
    return labels, None


def _forbidden_key(value: Any) -> str | None:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in _FORBIDDEN:
                return str(key)
            found = _forbidden_key(item)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _forbidden_key(item)
            if found:
                return found
    return None
