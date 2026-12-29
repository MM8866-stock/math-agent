"""定位标签的有界安全诊断：只保留受信输入 ID、固定路径、计数和错误码。"""
from __future__ import annotations

from app.services.imports.layout_labels import EXCLUDED_ONLY_ROLES, SHARED_MATERIAL_ROLES
from app.services.imports.layout_text_semantics import (
    SegmentValidationError, binding_text, expand_text_binding, segment_ranges,
)

_MAX_EXAMPLES = 8
OWNER_ROLE_ERRORS = {
    "EXCLUDED_ROLE_IN_OWNER": "题目和共享材料不能包含 structure 或 page_furniture；请将块移至 excluded 并填写 reason",
    "SHARED_MATERIAL_ROLE_INVALID": "共享材料只能使用 material、figure 或 table；请按该块是否为作答前提重新标注",
}
_SAFE_ROLES = {
    "question_start", "question_body", "option", "subquestion", "figure", "table",
    "answer", "solution", "material", "structure", "page_furniture", "unknown",
}


def owner_role_issues(payload: object, blocks: list[dict]) -> list[dict]:
    """报告违反新契约的角色分组，附受信块 ID 与固定路径。"""
    if not isinstance(payload, dict):
        return []
    expected = {block["id"] for block in blocks if block.get("label_input", True)}
    issues = {code: {"code": code, "count": 0, "examples": []} for code in OWNER_ROLE_ERRORS}
    for collection in ("questions", "shared_materials"):
        owners = payload.get(collection)
        if not isinstance(owners, list):
            continue
        for index, owner in enumerate(owners):
            groups = owner.get("blocks") if isinstance(owner, dict) else None
            if not isinstance(groups, dict):
                continue
            for role, ids in groups.items():
                # 空的排除角色占位不声明归属，实际块仍须逐一核验。
                if role in EXCLUDED_ONLY_ROLES and ids == []:
                    continue
                if role in EXCLUDED_ONLY_ROLES:
                    code = "EXCLUDED_ROLE_IN_OWNER"
                elif collection == "shared_materials" and role in _SAFE_ROLES and role not in SHARED_MATERIAL_ROLES:
                    code = "SHARED_MATERIAL_ROLE_INVALID"
                else:
                    continue
                issues[code]["count"] += 1
                examples = issues[code]["examples"]
                if len(examples) < _MAX_EXAMPLES:
                    examples.append({
                        "path": f"$.{collection}[{index}].blocks.{role}",
                        "block_ids": [key for key in ids if isinstance(key, str) and key in expected][:_MAX_EXAMPLES]
                        if isinstance(ids, list) else [],
                    })
    return [issue for issue in issues.values() if issue["count"]]


def label_result_diagnostics(
    payload: object, blocks: list[dict], *, valid: bool,
    check_owner_roles: bool = False, require_notes_headings: bool = False,
) -> dict:
    """诊断不做语义归属、不修改返回值；无论成功失败都统计来源覆盖与显式未知。"""
    by_id = {block["id"]: block for block in blocks if block.get("label_input", True)}
    occurrences: dict[str, str] = {}
    duplicates, nulls, coverage_errors = [], [], []
    duplicate_count = coverage_error_count = 0
    expected_text, covered, available, unavailable = set(), set(), set(), set()
    bound, null_available, null_unavailable = set(), set(), set()
    unknown_segments = known_segments = 0

    def occurrence(key, path):
        nonlocal duplicate_count
        # 模型自行生成的未知 ID 不进入可见诊断或后续提示。
        if not isinstance(key, str) or key not in by_id:
            return
        if key in occurrences:
            duplicate_count += 1
            if len(duplicates) < _MAX_EXAMPLES:
                duplicates.append({"block_id": key, "paths": [occurrences[key], path]})
        else:
            occurrences[key] = path

    if isinstance(payload, dict):
        for collection in ("questions", "shared_materials"):
            owners = payload.get(collection)
            if not isinstance(owners, list):
                continue
            for owner_index, owner in enumerate(owners):
                if not isinstance(owner, dict):
                    continue
                base = f"$.{collection}[{owner_index}]"
                groups = owner.get("blocks")
                if isinstance(groups, dict):
                    for role, ids in groups.items():
                        if role not in _SAFE_ROLES or not isinstance(ids, list):
                            continue
                        for index, key in enumerate(ids):
                            occurrence(key, f"{base}.blocks.{role}[{index}]")
                            if isinstance(key, str) and key in by_id and role not in {"figure", "table"} and by_id[key].get("kind") not in {"figure", "table"}:
                                expected_text.add(key)
                bindings = owner.get("text_bindings")
                if not isinstance(bindings, list):
                    continue
                for index, item in enumerate(bindings):
                    if not isinstance(item, dict):
                        continue
                    key = item.get("block_id")
                    if not isinstance(key, str) or key not in by_id:
                        continue
                    text = binding_text(by_id[key])
                    has_source = bool(text.strip())
                    (available if has_source else unavailable).add(key)
                    bound.add(key)
                    path = f"{base}.text_bindings[{index}].segments"
                    ok, segments, _expand_err = expand_text_binding(text, item)
                    if not ok:
                        coverage_error_count += 1
                        if len(coverage_errors) < _MAX_EXAMPLES:
                            coverage_errors.append({"block_id": key, "path": path, "reason": "invalid_binding_fields"})
                        continue
                    if segments is None:
                        (null_available if has_source else null_unavailable).add(key)
                        if has_source and len(nulls) < _MAX_EXAMPLES:
                            nulls.append({"block_id": key, "path": path})
                        continue
                    try:
                        ranges = segment_ranges(
                            text, segments, require_notes_headings=require_notes_headings and collection == "questions",
                        )
                    except ValueError as exc:
                        coverage_error_count += 1
                        reason = exc.code if isinstance(exc, SegmentValidationError) else "invalid_segments"
                        if len(coverage_errors) < _MAX_EXAMPLES:
                            coverage_errors.append({"block_id": key, "path": path, "reason": reason})
                        continue
                    covered.add(key)
                    unknown_segments += sum(segment["field"] == "unknown" for segment, _, _ in ranges)
                    known_segments += sum(segment["field"] != "unknown" for segment, _, _ in ranges)
        for collection in ("excluded", "unresolved"):
            entries = payload.get(collection)
            if isinstance(entries, list):
                for index, entry in enumerate(entries):
                    if isinstance(entry, dict):
                        occurrence(entry.get("block_id"), f"$.{collection}[{index}].block_id")
    missing = expected_text - bound
    issues = owner_role_issues(payload, blocks) if not valid and check_owner_roles else []
    if duplicate_count:
        issues.append({"code": "DUPLICATE_BLOCK_ID", "count": duplicate_count, "examples": duplicates})
    if null_available:
        issues.append({"code": "NONEMPTY_SOURCE_NULL", "count": len(null_available), "examples": nulls})
    if missing:
        issues.append({"code": "TEXT_BINDING_MISSING", "count": len(missing), "block_ids": sorted(missing)[:_MAX_EXAMPLES]})
    if coverage_errors:
        issues.append({"code": "TEXT_SOURCE_COVERAGE_INVALID", "count": coverage_error_count, "examples": coverage_errors})
    return {
        "code": "LABELS_ACCEPTED" if valid else "LABELS_INVALID",
        "issues": issues,
        "coverage": {
            "expected_text_blocks": len(expected_text), "bound_text_blocks": len(bound),
            "source_available_blocks": len(available), "source_unavailable_blocks": len(unavailable),
            "source_covered_blocks": len(covered), "nonempty_source_null_blocks": len(null_available),
            "source_unavailable_null_blocks": len(null_unavailable),
            "unknown_segments": unknown_segments, "known_field_segments": known_segments,
        },
    }


def correction_feedback(diagnostic: dict) -> dict:
    """只传本次受限诊断，不带模型正文、原始报错或历史响应。"""
    return {"code": diagnostic["code"], "issues": diagnostic.get("issues", [])}
