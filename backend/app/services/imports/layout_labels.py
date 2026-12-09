"""question-block-labels-v4：只接受归属，不接受模型坐标。

分组响应按显式块 ID 展开成逐块归属后，交给与线协议无关的公共逐块语义校验核心
（全量覆盖、引用存在、唯一题面起点、角色与理由、共享材料一致性）。旧逐块 v3 线协议已退役，
不再有提示词、解码器或执行分派；历史任务只读取已验证的逐块 labels。
"""

from __future__ import annotations

import re
from typing import Any

from app.services.imports.layout_geometry import build_question_regions

LABEL_SCHEMA_VERSION_V4 = "question-block-labels-v4"
LABEL_ROLES = (
    "question_start", "question_body", "option", "subquestion", "figure", "table",
    "answer", "solution", "material", "structure", "page_furniture", "unknown",
)
OWNER_TYPES = ("question", "shared_material", "excluded", "unresolved")
EXCLUDED_ONLY_ROLES = ("structure", "page_furniture")
SHARED_MATERIAL_ROLES = ("material", "figure", "table")
_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,23}$")
_FORBIDDEN = {
    "rect", "bbox", "parts", "x", "y", "width", "height", "polygon", "points",
    "path", "file", "url", "image_path", "asset_ref", "storage_key", "coordinates",
    "page_no", "coordinate_space",
}
# 按题目/材料再按角色分组；角色仍用完整名称，输入块清单与公共校验口径不变。
V4_INSTRUCTION = (
    "你是试卷块归题器。输入 blocks 的 id、页码、kind、参考文字、阅读顺序和已有坐标只用于判断归属。"
    "每个输入 id 恰好出现一次：先按题目分组、再按角色分组，显式列出全部块 id，不要缩写、不要写区间、不要漏块。"
    "questions 每条含 question_key、question_no、section_key、shared_material_keys 和 blocks；"
    "blocks 是角色到块 id 数组的映射，角色只能是："
    + "、".join(LABEL_ROLES)
    + "。shared_materials 每条含 material_key 和同样的 blocks 角色分组；共享材料必须同时给出材料对象和题目引用。"
    "excluded 和 unresolved 是逐块条目，只允许 block_id、role、reason：排除项必须写 reason，未解决项可以不写。"
    "每道自动题恰好一个 question_start。答案区重复题号、小问 (1)(2) 和选项都不是新的题面起点。"
    "不同章节可以出现相同 question_no，不要按数字把它们并成一题。"
    "禁止输出 rect、bbox、parts、坐标、路径或题干转写；不知道归属就写进 unresolved/unknown，不能省略。"
    '只输出 {"schema_version":"question-block-labels-v4","questions":[{"question_key":"q0001","question_no":"1","section_key":"s1","shared_material_keys":["m0001"],"blocks":{"question_start":["p1b0000"],"question_body":["p1b0001"]}}],"shared_materials":[{"material_key":"m0001","blocks":{"material":["p1b0002"]}}],"excluded":[{"block_id":"p1b0003","role":"structure","reason":"章节标题"}],"unresolved":[{"block_id":"p1b0004","role":"unknown"}]}。'
)


def manifest_from_block_labels(
    payload: object, blocks: list[dict], stats: dict | None = None, *,
    label_schema_version: str = LABEL_SCHEMA_VERSION_V4, label_contract_version: str | None = None,
    replay_verified_artifact: bool = False,
):
    """按任务冻结的 v4/v5/v6 与定位契约校验，失败时不返回半份区域。

    只执行调用方明确冻结的版本；旧逐块响应不会被转义成新协议。
    响应里的 schema_version 只用于匹配，不用于选择协议。
    """

    stats = stats if stats is not None else {}
    from app.services.imports.layout_graphic_semantics import LABEL_SCHEMA_VERSION_V5

    from app.services.imports.layout_text_semantics import (
        LABEL_CONTRACT_SOURCE_COMPLETE, LABEL_SCHEMA_VERSION_V6, label_contract_supported,
    )
    from app.services.imports.layout_label_diagnostics import label_result_diagnostics

    if not label_contract_supported(label_schema_version, label_contract_version):
        stats["invalid_reason"] = "任务冻结的定位契约不受支持"
        return None, {"invalid_reason": stats["invalid_reason"], "stats": stats}
    if label_schema_version == LABEL_SCHEMA_VERSION_V6:
        from app.services.imports.layout_labels_v6 import validate_block_labels_v6
        labels, questions, shared, error = validate_block_labels_v6(
            payload, blocks, label_contract_version=label_contract_version,
            replay_verified_artifact=replay_verified_artifact,
        )
    elif label_schema_version == LABEL_SCHEMA_VERSION_V5:
        from app.services.imports.layout_labels_v5 import validate_block_labels_v5
        labels, questions, shared, error = validate_block_labels_v5(payload, blocks)
    elif label_schema_version == LABEL_SCHEMA_VERSION_V4:
        labels, questions, shared, error = validate_block_labels_v4(payload, blocks)
    else:
        labels, questions, shared, error = None, None, None, "任务冻结的标签协议不受支持"
    diagnostic = label_result_diagnostics(
        payload, blocks, valid=labels is not None,
        check_owner_roles=label_contract_version is not None and not replay_verified_artifact,
        require_notes_headings=label_contract_version == LABEL_CONTRACT_SOURCE_COMPLETE,
    )
    stats["label_diagnostic"] = diagnostic
    if label_schema_version == LABEL_SCHEMA_VERSION_V6:
        stats["text_binding_coverage"] = diagnostic["coverage"]
    if labels is None:
        stats["invalid_reason"] = error
        return None, {"invalid_reason": error, "stats": stats}
    manifest, extras = build_question_regions(questions, shared, labels, blocks)
    extras["stats"] = {**stats, **extras.get("stats", {})}
    return manifest, extras


def validate_label_assignments(question_rows: object, material_rows: object, rows: object, blocks: list[dict]):
    """公共逐块语义校验核心，与线协议无关；返回 (labels, questions, shared_materials, error)，始终校验整卷。

    question_rows 每条只含 question_key / question_no / section_key / shared_material_keys；
    material_rows 每条只含 material_key；rows 为逐块归属 block_id / owner_type / owner_key / role [/ reason]。
    """

    questions, question_error = _questions(question_rows)
    if question_error:
        return None, None, None, question_error
    shared, shared_error = _shared(material_rows, questions)
    if shared_error:
        return None, None, None, shared_error
    labels, label_error = _blocks(rows, blocks, questions, shared)
    if label_error:
        return None, None, None, label_error
    return labels, questions, shared, None


def _questions(rows) -> tuple[list[dict] | None, str | None]:
    if not isinstance(rows, list) or not rows:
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


def _shared(rows, questions: list[dict]) -> tuple[list[dict] | None, str | None]:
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
    if seen != referenced:
        return None, "共享材料必须被题目引用，且不能有悬空材料"
    return shared, None


def _blocks(rows, blocks: list[dict], questions: list[dict], shared: list[dict]):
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
        if owner_type not in OWNER_TYPES or role not in LABEL_ROLES:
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
    if any(starts.get(key, 0) != 1 for key in question_keys):
        return None, "每道题必须且只能有一个题面起点"
    if material_blocks != material_keys:
        return None, "共享材料没有对应内容块"
    unresolved = [row for row in labels.values() if row["owner_type"] in {"unresolved", "excluded"}]
    if len(unresolved) == len(labels):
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


# --- question-block-labels-v4：按题目/材料与角色分组，展开为逐块归属后交公共校验核心 ---

_V4_ROOT_KEYS = {"schema_version", "questions", "shared_materials", "excluded", "unresolved"}
_V4_QUESTION_KEYS = {"question_key", "question_no", "section_key", "shared_material_keys", "blocks"}
_V4_MATERIAL_KEYS = {"material_key", "blocks"}
_V4_ENTRY_KEYS = {"block_id", "role", "reason"}


def validate_block_labels_v4(payload: object, blocks: list[dict]):
    """返回 (labels, questions, shared_materials, error)；分组只按显式块 ID 展开。"""

    if not isinstance(payload, dict) or payload.get("schema_version") != LABEL_SCHEMA_VERSION_V4:
        return None, None, None, "标签协议版本不受支持"
    if set(payload) != _V4_ROOT_KEYS:
        return None, None, None, "分组标签只能包含题目、共享材料、排除与未解决清单"
    if _forbidden_key(payload):
        return None, None, None, "标签包含坐标、路径或其他禁止字段"
    questions, error = _v4_questions(payload.get("questions"))
    if error:
        return None, None, None, error
    shared, error = _v4_shared(payload.get("shared_materials"))
    if error:
        return None, None, None, error
    excluded, error = _v4_entries(payload.get("excluded"), "excluded")
    if error:
        return None, None, None, error
    unresolved, error = _v4_entries(payload.get("unresolved"), "unresolved")
    if error:
        return None, None, None, error
    rows, error = _v4_rows(questions, shared, excluded, unresolved, blocks)
    if error:
        return None, None, None, error
    # 展开后直接交给公共逐块校验核心：覆盖、唯一起点、角色限制与共享引用一致性沿用同一套规则。
    return validate_label_assignments(
        [{key: value for key, value in question.items() if key != "blocks"} for question in questions],
        [{"material_key": item["material_key"]} for item in shared],
        rows,
        blocks,
    )


def _v4_questions(rows):
    """题目记录必须显式带 blocks 角色分组，其余字段交给公共校验核心。"""

    if not isinstance(rows, list) or not rows:
        return None, "没有可接受的题目"
    questions = []
    for row in rows:
        if not isinstance(row, dict) or set(row) - _V4_QUESTION_KEYS or "blocks" not in row:
            return None, "题目记录包含非法字段或缺少块分组"
        groups, error = _v4_role_groups(row.get("blocks"))
        if error:
            return None, error
        questions.append({**row, "blocks": groups})
    return questions, None


def _v4_shared(rows):
    """共享材料记录只有材料标识和同样的角色分组。"""

    if not isinstance(rows, list):
        return None, "共享材料清单无效"
    shared = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != _V4_MATERIAL_KEYS:
            return None, "共享材料记录只能包含材料标识和块分组"
        groups, error = _v4_role_groups(row.get("blocks"))
        if error:
            return None, error
        shared.append({"material_key": row.get("material_key"), "blocks": groups})
    return shared, None


def _v4_role_groups(value):
    """校验角色到块 ID 数组的映射；不去重、不补缺、不做区间推断。"""

    if not isinstance(value, dict):
        return None, "角色分组必须是角色到块编号数组的映射"
    groups: dict[str, list[str]] = {}
    for role, ids in value.items():
        if not isinstance(role, str) or role not in LABEL_ROLES:
            return None, "角色分组角色无效"
        if not isinstance(ids, list):
            return None, "角色分组必须是角色到块编号数组的映射"
        if any(not isinstance(block_id, str) or not block_id for block_id in ids):
            return None, "角色分组里的块编号必须是文本"
        groups[role] = list(ids)
    return groups, None


def _v4_entries(rows, owner_type: str):
    """逐块排除/未解决条目：排除理由必填，未解决理由可选。"""

    if not isinstance(rows, list):
        return None, "排除或未解决清单必须是逐块条目"
    entries = []
    for row in rows:
        if not isinstance(row, dict) or set(row) - _V4_ENTRY_KEYS or not {"block_id", "role"} <= set(row):
            return None, "排除或未解决条目只能包含块编号、角色和理由"
        block_id, role, reason = row["block_id"], row["role"], row.get("reason")
        if not isinstance(block_id, str) or not block_id or not isinstance(role, str) or not role:
            return None, "排除或未解决条目的块编号或角色无效"
        if reason is not None and (not isinstance(reason, str) or not reason.strip()):
            return None, "归属理由无效"
        if owner_type == "excluded" and not reason:
            return None, "排除项必须写理由"
        entries.append({"block_id": block_id, "role": role, "reason": reason})
    return entries, None


def _v4_rows(questions, shared, excluded, unresolved, blocks):
    """把分组展开成逐块行；未知与重复块编号在这里就拒绝，不静默去重或覆盖。"""

    expected = {block["id"] for block in blocks if block.get("label_input", True)}
    rows: list[dict] = []
    seen: set[str] = set()

    def add(block_id: str, owner_type: str, owner_key: str | None, role: str, reason: str | None = None) -> str | None:
        if block_id not in expected:
            return "块编号未知"
        if block_id in seen:
            return "块编号重复"
        seen.add(block_id)
        row = {"block_id": block_id, "owner_type": owner_type, "owner_key": owner_key, "role": role}
        if reason is not None:
            row["reason"] = reason
        rows.append(row)
        return None

    for question in questions:
        for role, ids in question["blocks"].items():
            for block_id in ids:
                error = add(block_id, "question", question.get("question_key"), role)
                if error:
                    return None, error
    for item in shared:
        for role, ids in item["blocks"].items():
            for block_id in ids:
                error = add(block_id, "shared_material", item.get("material_key"), role)
                if error:
                    return None, error
    for entry in excluded:
        error = add(entry["block_id"], "excluded", None, entry["role"], entry["reason"])
        if error:
            return None, error
    for entry in unresolved:
        error = add(entry["block_id"], "unresolved", None, entry["role"], entry["reason"])
        if error:
            return None, error
    if seen != expected:
        return None, "输入块未全部返回标签"
    return rows, None
