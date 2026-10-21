"""人工修订后的有效区域。

审核保存调用 ``recompute_effective_regions``。``previous_manifest`` 可省略；省略时仍保留
manifest 里带来源和理由的 ``manual_override`` / ``manual_region``。返回：

- ``manifest``：question-regions-v2。``valid`` 为 False 时整份不能确认。
- ``hard_errors``：与 ``manifest["errors"]`` 同一批硬错误，C 组用二者之一判断即可。
- ``evidence`` / ``part_evidence`` / ``diagnostics`` / ``labels``：最终片段和块追溯。

手工框可以属于题目或共享材料。共享框只保留一份 canonical，再抄给全部引用题。
``reviewed`` 和把独占块改成 ``material`` 都不能绕过独占污染。
"""

from __future__ import annotations

from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6

from app.services.imports.layout_geometry import build_question_regions, contains, content_diagnostics, intersects
from app.services.imports.question_regions import parse_region_manifest

_OWNER_TYPES = {"question", "shared_material", "excluded", "unresolved"}
_MANUAL_SOURCES = {"manual_override", "manual_region"}
_ANSWER_STATES = {"linked", "source_absent", "not_selected", "unresolved"}
_STATUS_FIELDS = (("answer_status", "answer"), ("solution_status", "solution"))


def recompute_effective_regions(
    manifest: dict,
    blocks: list[dict],
    labels: dict[str, dict],
    *,
    page_count: int,
    previous_manifest: dict | None = None,
) -> dict:
    """按当前覆盖重算清单。有理由的手改框和顺序不会被 OCR 几何重置。"""

    questions = _question_rows(manifest)
    question_keys = {item["question_key"] for item in questions}
    referenced = {key for item in questions for key in item["shared_material_keys"]}
    leaves, effective_labels, diagnostics = _effective_inputs(
        blocks, labels, manifest, question_keys, referenced,
    )
    _ownership_issues(leaves, effective_labels, question_keys, referenced, diagnostics)
    shared = [{"material_key": key} for key in sorted(referenced)]
    built, extras = build_question_regions(questions, shared, effective_labels, leaves)
    # 几何构造可能以唯一包含规则补归属；返回其实际用于裁剪的标签，而不是规则前副本。
    effective_labels = extras["labels"]
    built["block_overrides"] = [dict(item) for item in manifest.get("block_overrides") or [] if isinstance(item, dict)]
    built["manual_regions"] = [dict(item) for item in manifest.get("manual_regions") or [] if isinstance(item, dict)]
    # Work on a copy so sanitizing client evidence cannot mutate the trusted previous revision.
    revised = {**manifest, **{
        field: [{**owner, "parts": [dict(part) for part in owner.get("parts") or []]}
                for owner in manifest.get(field) or []]
        for field in ("questions", "shared_materials")
    }}
    _retain_manual_roles(revised, previous_manifest, effective_labels)
    replaced_ids = _apply_user_geometry(built, revised, previous_manifest, diagnostics)
    _retain_manual_roles(built, revised, effective_labels, derive_changes=False)
    _exclusive_pollution(leaves, labels, effective_labels, replaced_ids, diagnostics)
    _apply_explicit_statuses(built, manifest)
    _keep_review_marks(built, manifest)
    _reuse_part_ids(built, manifest)
    _check_replaced_coverage(built, leaves, replaced_ids, diagnostics)
    normalized = parse_region_manifest(built, page_count=page_count)
    visible_evidence = _visible_evidence(extras["evidence"], normalized, replaced_ids)
    geometry = content_diagnostics(normalized, visible_evidence, manual=True)
    all_diagnostics = [*diagnostics, *extras["diagnostics"], *geometry]
    _finalize(normalized, all_diagnostics)
    return {
        "manifest": normalized,
        "evidence": extras["evidence"],
        "part_evidence": _align_part_evidence(normalized, extras["part_evidence"]),
        "diagnostics": all_diagnostics,
        "hard_errors": _hard_errors(normalized, all_diagnostics),
        "labels": effective_labels,
    }


def _question_rows(manifest: dict) -> list[dict]:
    rows = []
    for question in manifest.get("questions") or []:
        if not isinstance(question, dict) or not isinstance(question.get("question_key"), str):
            continue
        shared_keys = question.get("shared_material_keys") or []
        rows.append({
            "question_key": question["question_key"],
            "question_no": question.get("question_no") if isinstance(question.get("question_no"), str) else None,
            "section_key": question.get("section_key") if isinstance(question.get("section_key"), str) else None,
            "shared_material_keys": [key for key in shared_keys if isinstance(key, str)],
        })
    return rows


def _question_index(manifest: dict | None) -> dict[str, dict]:
    if not isinstance(manifest, dict):
        return {}
    return {
        question["question_key"]: question
        for question in manifest.get("questions") or []
        if isinstance(question, dict) and isinstance(question.get("question_key"), str)
    }


def _effective_inputs(blocks, labels, manifest, question_keys, referenced):
    diagnostics = []
    leaves = []
    effective = {}
    by_id = {}
    for block in blocks:
        if not isinstance(block, dict) or not block.get("label_input", True) or not isinstance(block.get("id"), str):
            continue
        label = labels.get(block["id"])
        if not isinstance(label, dict):
            diagnostics.append(_issue("missing_block_label", "error", block))
            continue
        copied = dict(block)
        leaves.append(copied)
        by_id[copied["id"]] = copied
        effective[copied["id"]] = dict(label)
    for override in manifest.get("block_overrides") or []:
        if not isinstance(override, dict):
            continue
        block = by_id.get(override.get("block_id"))
        label = effective.get(override.get("block_id"))
        if block is None or label is None:
            diagnostics.append({
                "code": "unknown_block_override",
                "severity": "error",
                "block_id": str(override.get("block_id") or "override"),
                "page_no": None,
                "question_keys": [],
            })
            continue
        from app.services.imports.layout_graphic_semantics import revise_manual_graphic_binding
        previous = dict(label)
        if override.get("suppressed") is True:
            label.update(owner_type="excluded", owner_key=None, role="page_furniture", reason=override.get("reason"))
            label["assignment_source"] = "manual_revision"
            revise_manual_graphic_binding(label, previous, graphic=block.get("kind") in {"figure", "table"})
            continue
        if isinstance(override.get("rect"), list):
            block["rect"] = list(override["rect"])
        owner_type = override.get("owner_type", label.get("owner_type"))
        owner_key = override.get("owner_key", label.get("owner_key"))
        if owner_type not in _OWNER_TYPES:
            diagnostics.append(_issue("dangling_block_owner", "error", block, question_keys=[str(owner_key or "")]))
            continue
        if owner_type == "question" and owner_key not in question_keys:
            keys = [owner_key] if isinstance(owner_key, str) else []
            diagnostics.append(_issue("dangling_block_owner", "error", block, question_keys=keys))
            continue
        if owner_type == "shared_material" and owner_key not in referenced:
            keys = [owner_key] if isinstance(owner_key, str) else []
            diagnostics.append(_issue("dangling_block_owner", "error", block, question_keys=keys))
            continue
        if owner_type in {"excluded", "unresolved"}:
            owner_key = None
        label.update(
            owner_type=owner_type,
            owner_key=owner_key,
            role=override.get("role", label.get("role")),
            reason=override.get("reason", label.get("reason")),
            assignment_source="manual_revision",
        )
        revise_manual_graphic_binding(label, previous, graphic=block.get("kind") in {"figure", "table"})
    return leaves, effective, diagnostics


def _ownership_issues(leaves, effective, question_keys, referenced, diagnostics):
    for block in leaves:
        label = effective.get(block["id"]) or {}
        owner_type = label.get("owner_type")
        owner_key = label.get("owner_key")
        if owner_type == "question" and owner_key not in question_keys:
            keys = [owner_key] if isinstance(owner_key, str) else []
            diagnostics.append(_issue("undisposed_block", "error", block, question_keys=keys))
        elif owner_type == "shared_material" and owner_key not in referenced:
            keys = [owner_key] if isinstance(owner_key, str) else []
            diagnostics.append(_issue("undisposed_block", "error", block, question_keys=keys))


def _retain_manual_roles(built, previous_manifest, labels, *, derive_changes=True):
    """片段级角色证据仅由可信前修订派生；不把分框角色写回全局块覆盖。"""
    from app.services.imports.layout_graphic_semantics import LABEL_SCHEMA_VERSION_V5

    previous_manifest = previous_manifest or {}
    for field, owner_key in (("questions", "question_key"), ("shared_materials", "material_key")):
        previous_owners = {owner[owner_key]: owner for owner in previous_manifest.get(field) or []}
        for owner in built.get(field) or []:
            previous_parts = (previous_owners.get(owner[owner_key]) or {}).get("parts") or []
            for part in owner.get("parts") or []:
                # Ignore any evidence copied from an untrusted requested part.
                part.pop("manual_role", None)
                if not any(
                    (labels.get(key) or {}).get("label_schema_version") in {LABEL_SCHEMA_VERSION_V5, LABEL_SCHEMA_VERSION_V6}
                    and ("graphic_field" in labels[key] or "text_segments" in labels[key])
                    for key in part.get("block_ids") or []
                ):
                    continue
                matches = [p for p in previous_parts if p.get("part_id") == part.get("part_id")
                           and p.get("block_ids") == part.get("block_ids")]
                if not matches and part.get("block_ids"):
                    matches = [p for p in previous_parts if p.get("block_ids") == part["block_ids"]]
                if len(matches) != 1:
                    continue
                previous = matches[0]
                if (
                    derive_changes and part.get("role") != previous.get("role")
                    or previous.get("manual_role") == part.get("role")
                ):
                    part["manual_role"] = part["role"]


def _exclusive_pollution(leaves, original_labels, effective, replaced_ids, diagnostics):
    for block in leaves:
        if block["id"] in replaced_ids:
            continue
        current = effective.get(block["id"]) or {}
        original = original_labels.get(block["id"]) if isinstance(original_labels, dict) else None
        if not isinstance(original, dict) or original.get("owner_type") != "question":
            continue
        if current.get("owner_type") != "shared_material" and current.get("role") != "material":
            continue
        for other in leaves:
            if other["id"] == block["id"] or other["id"] in replaced_ids:
                continue
            other_label = effective.get(other["id"]) or {}
            if other_label.get("owner_type") != "question" or other_label.get("owner_key") == original.get("owner_key"):
                continue
            if other.get("page_no") != block.get("page_no") or not intersects(block["rect"], other["rect"]):
                continue
            keys = [key for key in (original.get("owner_key"), other_label.get("owner_key")) if isinstance(key, str)]
            diagnostics.append(_issue("exclusive_pollution", "error", block, question_keys=keys))
            break


def _apply_user_geometry(built, manifest, previous_manifest, diagnostics) -> set[str]:
    regions = _regions_by_owner(built.get("manual_regions") or [])
    saved_questions = _question_index(manifest)
    previous_questions = _question_index(previous_manifest)
    saved_materials = {
        item["material_key"]: item
        for item in manifest.get("shared_materials") or []
        if isinstance(item, dict) and isinstance(item.get("material_key"), str)
    }
    replaced_ids = {
        block_id
        for grouped in regions.values()
        for items in grouped.values()
        for region in items
        for block_id in region.get("replaces_block_ids") or []
        if isinstance(block_id, str)
    }
    _apply_shared_regions(built, regions.get("shared_material") or {}, saved_materials, diagnostics, replaced_ids)
    for question in built["questions"]:
        _compose_question(
            question,
            saved_questions.get(question["question_key"]),
            previous_questions.get(question["question_key"]),
            (regions.get("question") or {}).get(question["question_key"]) or [],
            replaced_ids,
            diagnostics,
        )
    known_questions = {question["question_key"] for question in built["questions"]}
    known_materials = {item["material_key"] for item in built["shared_materials"]}
    for owner_type, grouped in regions.items():
        for owner_key, items in grouped.items():
            if owner_type == "question" and owner_key in known_questions:
                continue
            if owner_type == "shared_material" and owner_key in known_materials:
                continue
            for region in items:
                diagnostics.append({
                    "code": "manual_region_unassigned",
                    "severity": "error",
                    "block_id": region.get("manual_id") or "manual",
                    "page_no": region.get("page_no"),
                    "rect": region.get("rect"),
                    "question_keys": [owner_key] if isinstance(owner_key, str) else [],
                })
    _sync_shared_copies(built, manifest, diagnostics)
    built["shared_materials"] = [item for item in built["shared_materials"] if item.get("parts")]
    return replaced_ids


def _regions_by_owner(regions: list[dict]) -> dict[str, dict[str, list[dict]]]:
    grouped: dict[str, dict[str, list[dict]]] = {"question": {}, "shared_material": {}}
    for region in regions:
        owner_type = region.get("owner_type") or "question"
        owner_key = region.get("owner_key") or region.get("question_key")
        if owner_type not in grouped or not isinstance(owner_key, str):
            grouped.setdefault("invalid", {}).setdefault(str(owner_key), []).append(region)
            continue
        grouped[owner_type].setdefault(owner_key, []).append(region)
    return grouped


def _apply_shared_regions(built, regions, saved_materials, diagnostics, replaced_ids):
    for material in built["shared_materials"]:
        key = material["material_key"]
        manual = regions.get(key) or []
        saved = saved_materials.get(key) or {}
        saved_parts = [part for part in saved.get("parts") or [] if isinstance(part, dict)]
        if manual:
            if any(not _justified(region) for region in manual):
                _reason_issue(diagnostics, key)
            material["parts"] = [_part_from_region(region, role="material") for region in manual]
        elif any(_marked_manual(part) for part in saved_parts):
            if any(not _justified(part) for part in saved_parts):
                _reason_issue(diagnostics, key)
            material["parts"] = [_copy_part(part) for part in saved_parts]
        else:
            continue
        for part in material["parts"]:
            part["role"] = "material"
            replaced_ids.update(part.get("replaces_block_ids") or [])


def _compose_question(question, saved, previous, regions, replaced_ids, diagnostics):
    built_parts = [part for part in question["parts"] if not part.get("material_key")]
    saved_parts = [
        part for part in (saved or {}).get("parts") or []
        if isinstance(part, dict) and not part.get("material_key")
    ]
    previous_parts = [
        part for part in (previous or {}).get("parts") or []
        if isinstance(part, dict) and not part.get("material_key")
    ]
    order_changed = previous is not None and _order_changed(saved_parts, previous_parts)
    manual_ids = {region.get("manual_id") for region in regions}
    any_lock = bool(regions) or order_changed or any(
        _marked_manual(part) or _geometry_locked(part, _part_match(part, previous_parts), order_changed)
        for part in saved_parts
    )
    if not any_lock:
        question["parts"] = _drop_replaced(built_parts, replaced_ids)
        return
    used: set[int] = set()
    result = []
    seen_manual: set[str] = set()
    need_reason = False
    for part in saved_parts:
        previous_part = _part_match(part, previous_parts)
        locked = _geometry_locked(part, previous_part, order_changed) or part.get("part_id") in manual_ids
        if not locked and not order_changed:
            match = _part_match(part, built_parts)
            if match is not None and id(match) not in used:
                result.append(match)
                used.add(id(match))
            continue
        if part.get("part_id") in manual_ids:
            region = next(item for item in regions if item.get("manual_id") == part.get("part_id"))
            chosen = _part_from_region(region)
            if not _justified(region):
                need_reason = True
        elif _marked_manual(part) or (previous_part is not None and _geom_changed(part, previous_part)):
            chosen = _copy_part(part)
            if not _justified(part):
                need_reason = True
        else:
            match = _part_match(part, built_parts)
            chosen = match if match is not None else _copy_part(part)
            if order_changed and not any(_justified(item) for item in saved_parts):
                need_reason = True
        result.append(chosen)
        if isinstance(chosen.get("part_id"), str):
            seen_manual.add(chosen["part_id"])
        match = _part_match(part, built_parts)
        if match is not None:
            used.add(id(match))
    for region in regions:
        if region.get("manual_id") in seen_manual:
            continue
        result.append(_part_from_region(region))
        if not _justified(region):
            need_reason = True
    covered = {block_id for part in result for block_id in part.get("block_ids") or []}
    for part in built_parts:
        block_ids = set(part.get("block_ids") or [])
        if id(part) in used or (block_ids and block_ids <= covered):
            continue
        if replaced_ids.intersection(block_ids):
            continue
        result.append(part)
    if need_reason:
        _reason_issue(diagnostics, question["question_key"])
    question["parts"] = _drop_replaced(result, replaced_ids)


def _sync_shared_copies(built, manifest, diagnostics):
    materials = {item["material_key"]: item for item in built["shared_materials"]}
    saved = _question_index(manifest)
    for question in built["questions"]:
        copies = [
            _shared_copy(key, part)
            for key in question.get("shared_material_keys") or []
            for part in (materials.get(key) or {}).get("parts") or []
        ]
        conflicts = _conflicting_shared_copies(saved.get(question["question_key"]), materials)
        non_shared = [
            part for part in question["parts"]
            if not part.get("material_key")
        ]
        if conflicts:
            question["parts"] = [*[_copy_part(part) for part in conflicts], *non_shared]
            diagnostics.append({
                "code": "shared_material_mismatch",
                "severity": "error",
                "block_id": question["question_key"],
                "page_no": conflicts[0].get("page_no"),
                "question_keys": [question["question_key"]],
            })
            continue
        question["parts"] = [*copies, *non_shared]


def _conflicting_shared_copies(saved, materials):
    if not isinstance(saved, dict):
        return []
    conflicts = []
    for part in saved.get("parts") or []:
        if not isinstance(part, dict) or not part.get("material_key") or not _marked_manual(part):
            continue
        material = materials.get(part.get("material_key"))
        canonical = _canonical_for(part, material)
        if canonical is None or _geom_changed(part, canonical):
            conflicts.append(part)
    return conflicts


def _canonical_for(part, material):
    if not isinstance(material, dict):
        return None
    parts = material.get("parts") or []
    shared_id = part.get("shared_part_id") or part.get("part_id")
    for candidate in parts:
        if candidate.get("part_id") == shared_id:
            return candidate
    if len(parts) == 1:
        return parts[0]
    return None


def _shared_copy(material_key: str, part: dict) -> dict:
    copied = {
        "part_id": part["part_id"],
        "page_no": part["page_no"],
        "rect": list(part["rect"]),
        "role": "material",
        "block_ids": list(part.get("block_ids") or []),
        "source": "shared_material",
        "column": part.get("column", 0),
        "material_key": material_key,
        "shared_part_id": part["part_id"],
    }
    if part.get("replaces_block_ids"):
        copied["replaces_block_ids"] = list(part["replaces_block_ids"])
    if part.get("reason"):
        copied["reason"] = part["reason"]
    return copied


def _apply_explicit_statuses(built, manifest):
    saved = _question_index(manifest)
    for question in built["questions"]:
        source = saved.get(question["question_key"]) or {}
        for field, role in _STATUS_FIELDS:
            explicit = source.get(field)
            if explicit not in _ANSWER_STATES:
                explicit = None
            if explicit in {"source_absent", "not_selected"}:
                question["parts"] = [
                    part for part in question["parts"]
                    if part.get("role") != role or part.get("source") in _MANUAL_SOURCES or part.get("manual_role") is not None
                ]
            has_role = any(part.get("role") == role for part in question["parts"])
            question[field] = explicit if explicit is not None else ("linked" if has_role else "source_absent")


def _check_replaced_coverage(built, leaves, replaced_ids, diagnostics):
    if not replaced_ids:
        return
    by_id = {block["id"]: block for block in leaves}
    parts = [part for question in built["questions"] for part in question["parts"]]
    parts.extend(part for material in built["shared_materials"] for part in material["parts"])
    for block_id in sorted(replaced_ids):
        block = by_id.get(block_id)
        replacements = [part for part in parts if block_id in (part.get("replaces_block_ids") or [])]
        keys = sorted({
            question["question_key"]
            for question in built["questions"]
            for part in question["parts"]
            if block_id in (part.get("replaces_block_ids") or [])
        })
        if block is None:
            diagnostics.append({
                "code": "dangling_block_owner", "severity": "error", "block_id": block_id,
                "page_no": None, "question_keys": keys,
            })
            continue
        rects = [part["rect"] for part in replacements if part.get("page_no") == block.get("page_no")]
        if not rects or not _union_covers(block["rect"], rects):
            diagnostics.append(_issue("replaced_block_not_covered", "error", block, question_keys=keys))
            continue
        diagnostics.append(_issue("block_replaced", "info", block, question_keys=keys))


def _visible_evidence(evidence, manifest, replaced_ids):
    statuses = {
        question["question_key"]: question
        for question in manifest.get("questions") or []
        if isinstance(question, dict)
    }
    visible = []
    for item in evidence:
        if item.get("block_id") in replaced_ids:
            continue
        status = statuses.get(item.get("question_key")) or {}
        role = item.get("role")
        if role == "answer" and status.get("answer_status") in {"source_absent", "not_selected"}:
            continue
        if role == "solution" and status.get("solution_status") in {"source_absent", "not_selected"}:
            continue
        visible.append(item)
    return visible


def _align_part_evidence(manifest, built_evidence):
    by_key = {
        (item.get("question_key"), item.get("part_id")): item
        for item in built_evidence
        if isinstance(item, dict)
    }
    records = []
    for question in manifest.get("questions") or []:
        for part in question.get("parts") or []:
            previous = by_key.get((question["question_key"], part.get("part_id")))
            if previous and previous.get("rect") == part.get("rect") and previous.get("role") == part.get("role"):
                records.append(previous)
                continue
            rect = list(part["rect"])
            records.append({
                "part_id": part.get("part_id"),
                "question_key": question["question_key"],
                "page_no": part["page_no"],
                "role": part["role"],
                "content_rect": list(rect),
                "padded_rect": list(rect),
                "rect": rect,
                "block_ids": list(part.get("block_ids") or []),
                "shrink_reason": None,
            })
    return records


def _finalize(manifest, diagnostics):
    questions = manifest.get("questions") or []
    if not questions:
        codes = ["no_questions", *[issue["code"] for issue in diagnostics if issue.get("severity") == "error"]]
        manifest["errors"] = [{"question_key": "", "code": code} for code in dict.fromkeys(codes)]
        manifest["valid"] = False
        return
    by_key = {question["question_key"]: question for question in questions}
    for issue in diagnostics:
        if issue.get("severity") != "error":
            continue
        keys = [key for key in issue.get("question_keys") or [] if key in by_key]
        targets = [by_key[key] for key in keys] or questions
        for question in targets:
            if issue["code"] not in question["errors"]:
                question["errors"].append(issue["code"])
            question["valid"] = False
    for question in questions:
        if question.get("errors"):
            question["valid"] = False
    manifest["errors"] = [
        {"question_key": question["question_key"], "code": code}
        for question in questions
        for code in question.get("errors") or []
    ]
    manifest["valid"] = bool(questions) and not manifest["errors"]


def _hard_errors(manifest, diagnostics):
    hard = [dict(item) for item in diagnostics if item.get("severity") == "error"]
    for question in manifest.get("questions") or []:
        for code in question.get("errors") or []:
            if any(
                item.get("code") == code and question["question_key"] in (item.get("question_keys") or [])
                for item in hard
            ):
                continue
            hard.append({
                "code": code,
                "severity": "error",
                "block_id": None,
                "page_no": None,
                "question_keys": [question["question_key"]],
            })
    if not manifest.get("questions") and not any(item.get("code") == "no_questions" for item in hard):
        hard.append({
            "code": "no_questions", "severity": "error", "block_id": None, "page_no": None, "question_keys": [],
        })
    return hard


def _reuse_part_ids(built: dict, previous: dict) -> None:
    catalog = {}
    for question in previous.get("questions") or []:
        if not isinstance(question, dict):
            continue
        for part in question.get("parts") or []:
            if isinstance(part, dict) and isinstance(part.get("part_id"), str):
                catalog[(question.get("question_key"), part.get("role"), tuple(part.get("block_ids") or []))] = part["part_id"]
    for question in built["questions"]:
        reserved = set()
        reused = set()
        for part in question["parts"]:
            if part.get("source") in _MANUAL_SOURCES or part.get("source") == "shared_material":
                if isinstance(part.get("part_id"), str):
                    reserved.add(part["part_id"])
                continue
            found = catalog.get((question["question_key"], part.get("role"), tuple(part.get("block_ids") or [])))
            if found:
                part["part_id"] = found
                reserved.add(found)
                reused.add(id(part))
        next_number = 1
        for part in question["parts"]:
            if part.get("source") in _MANUAL_SOURCES or part.get("source") == "shared_material" or id(part) in reused:
                continue
            while f"{question['question_key']}p{next_number:02d}" in reserved:
                next_number += 1
            part["part_id"] = f"{question['question_key']}p{next_number:02d}"
            reserved.add(part["part_id"])
            next_number += 1

def _keep_review_marks(built: dict, previous: dict) -> None:
    old = _question_index(previous)
    for question in built["questions"]:
        source = old.get(question["question_key"]) or {}
        order = source.get("source_order")
        if isinstance(order, int) and not isinstance(order, bool) and order >= 1:
            question["source_order"] = order
        if "confidence" in source:
            question["confidence"] = source["confidence"]
        question["reviewed"] = source.get("reviewed") is True


def _drop_replaced(parts, replaced_ids):
    if not replaced_ids:
        return list(parts)
    kept = []
    for part in parts:
        if part.get("source") not in {None, "blocks"}:
            kept.append(part)
            continue
        if replaced_ids.intersection(part.get("block_ids") or []):
            continue
        kept.append(part)
    return kept


def _part_from_region(region: dict, *, role: str | None = None) -> dict:
    replaces = [block_id for block_id in region.get("replaces_block_ids") or [] if isinstance(block_id, str)]
    part = {
        "part_id": region.get("manual_id"),
        "page_no": region.get("page_no"),
        "rect": list(region.get("rect") or []),
        "role": role or region.get("role") or "question",
        "block_ids": list(replaces),
        "source": "manual_region",
        "column": 0,
        "reason": region.get("reason"),
    }
    if replaces:
        part["replaces_block_ids"] = list(replaces)
    return part


def _copy_part(part: dict) -> dict:
    copied = {
        "part_id": part.get("part_id"),
        "page_no": part.get("page_no"),
        "rect": list(part.get("rect") or []),
        "role": part.get("role") or "question",
        "block_ids": list(part.get("block_ids") or []),
        "source": part.get("source") or "manual_override",
        "column": part.get("column") if isinstance(part.get("column"), int) and not isinstance(part.get("column"), bool) else 0,
    }
    if isinstance(part.get("reason"), str) and part["reason"].strip():
        copied["reason"] = part["reason"].strip()
    elif _marked_manual(part):
        copied["reason"] = "人工调整裁剪片段"
    if part.get("replaces_block_ids"):
        copied["replaces_block_ids"] = list(part["replaces_block_ids"])
    for key in ("material_key", "shared_part_id", "manual_role"):
        if part.get(key):
            copied[key] = part[key]
    return copied


def _part_identity(part) -> tuple:
    """片段身份以块引用优先：跨修订时片段编号会因删除重排而变。"""

    block_ids = tuple(part.get("block_ids") or [])
    if block_ids:
        return (block_ids, part.get("role"))
    return ((part.get("part_id"),), part.get("role"))


def _part_match(part, candidates):
    identity = _part_identity(part)
    for candidate in candidates:
        if _part_identity(candidate) == identity:
            return candidate
    # 删除前序片段会让原续段变成新片段里的题面：同一批块仍要认作同一片段。
    block_ids = tuple(part.get("block_ids") or [])
    if block_ids:
        for candidate in candidates:
            if tuple(candidate.get("block_ids") or []) == block_ids:
                return candidate
        return None
    part_id = part.get("part_id")
    if isinstance(part_id, str):
        for candidate in candidates:
            if candidate.get("part_id") == part_id:
                return candidate
    return None


def _geometry_locked(part, previous_part, order_changed) -> bool:
    if _marked_manual(part):
        return True
    if previous_part is None:
        return False
    return _geom_changed(part, previous_part) or order_changed


def _marked_manual(part) -> bool:
    if not isinstance(part, dict):
        return False
    return part.get("source") in _MANUAL_SOURCES or bool(part.get("manual_id")) or part.get("manual_role") is not None


def _justified(part) -> bool:
    if not isinstance(part, dict):
        return False
    reason = part.get("reason")
    return _marked_manual(part) and (reason is None or isinstance(reason, str) and len(reason) <= 200)


def _geom_changed(left, right) -> bool:
    return (
        left.get("page_no") != right.get("page_no")
        or _rect_key(left.get("rect")) != _rect_key(right.get("rect"))
        or left.get("role") != right.get("role")
    )


def _rect_key(value):
    if not isinstance(value, list) or len(value) != 4:
        return None
    try:
        return tuple(round(float(item), 2) for item in value)
    except (TypeError, ValueError):
        return None


def _order_changed(saved_parts, previous_parts) -> bool:
    """只比较两次修订共同保留片段的相对次序；纯删除不算改顺序。"""

    common = {_part_identity(part) for part in previous_parts} & {_part_identity(part) for part in saved_parts}
    return (
        [identity for identity in (_part_identity(part) for part in saved_parts) if identity in common]
        != [identity for identity in (_part_identity(part) for part in previous_parts) if identity in common]
    )


def _reason_issue(diagnostics, owner_key):
    diagnostics.append({
        "code": "manual_reason_required",
        "severity": "error",
        "block_id": owner_key,
        "page_no": None,
        "question_keys": [owner_key] if isinstance(owner_key, str) else [],
    })


def _union_covers(target, rects, tolerance: float = 0.05) -> bool:
    if any(contains(rect, target, tolerance) for rect in rects):
        return True
    x0, y0, x1, y1 = target
    bands = sorted({y0, y1, *[rect[1] for rect in rects], *[rect[3] for rect in rects]})
    for top, bottom in zip(bands, bands[1:]):
        if bottom <= y0 or top >= y1 or bottom - top <= 1e-9:
            continue
        mid = (top + bottom) / 2
        intervals = [
            (rect[0] - tolerance, rect[2] + tolerance)
            for rect in rects
            if rect[1] - tolerance <= mid <= rect[3] + tolerance
        ]
        if not _covers_interval(intervals, x0, x1):
            return False
    return True


def _covers_interval(intervals, start, end) -> bool:
    cursor = start
    for left, right in sorted(intervals):
        if right < cursor:
            continue
        if left > cursor:
            return False
        cursor = max(cursor, right)
        if cursor >= end:
            return True
    return cursor >= end


def _issue(code: str, severity: str, block: dict, question_keys: list | None = None) -> dict:
    return {
        "code": code,
        "severity": severity,
        "block_id": block.get("id") or block.get("block_id"),
        "page_no": block.get("page_no"),
        "rect": block.get("rect"),
        "question_keys": list(question_keys or []),
    }
