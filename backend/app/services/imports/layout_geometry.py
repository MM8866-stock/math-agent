"""块标签到裁剪几何的纯计算：坐标只能来自 PDF，留白不能挤掉内容。"""

from __future__ import annotations

import math

from app.services.imports.layout_blocks import is_text, reading_order
from app.services.imports.question_regions import MAX_PARTS, MAX_QUESTIONS, SCHEMA_VERSION

LABEL_ROLES = (
    "question_start", "question_body", "option", "subquestion", "figure", "table",
    "answer", "structure", "page_furniture", "unknown",
)
SKIP_ROLES = {"structure", "page_furniture"}
PADDING = (8.0, 8.0, 20.0, 24.0)  # 左、上、右、下，页面归一化坐标。
BAND_GAP = 4.0


def union_rect(blocks: list[dict]) -> list[float]:
    rects = [b["rect"] for b in blocks]
    return [min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects)]


def intersects(a: list[float], b: list[float]) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def contains(outer: list[float], inner: list[float], tolerance: float = 0.02) -> bool:
    return outer[0] <= inner[0] + tolerance and outer[1] <= inner[1] + tolerance and outer[2] >= inner[2] - tolerance and outer[3] >= inner[3] - tolerance


def validate_labels(payload: object, blocks: list[dict]) -> tuple[dict[str, dict] | None, str | None]:
    if not isinstance(payload, dict) or set(payload) - {"schema_version", "blocks"}:
        return None, "标签只能包含 blocks，不允许模型坐标或其他字段"
    if payload.get("schema_version") not in (None, "question-block-labels-v2"):
        return None, "标签协议版本不受支持"
    rows = payload.get("blocks")
    if not isinstance(rows, list) or not rows:
        return None, "标签缺少内容块"
    by_id = {block["id"]: block for block in blocks}
    labels: dict[str, dict] = {}
    starts: dict[int, int] = {}
    groups: set[int] = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"block_id", "question", "role", "question_no"}:
            return None, "块标签包含非法字段（禁止矩形或坐标）"
        block_id = row.get("block_id")
        if not isinstance(block_id, str) or block_id not in by_id:
            return None, "块编号不在输入清单中"
        if block_id in labels:
            return None, "同一块出现重复标签或多重归属"
        role = row.get("role")
        if role not in LABEL_ROLES or "question" not in row:
            return None, "块角色或题目归属缺失"
        number = row["question"]
        if number is not None and (not isinstance(number, int) or isinstance(number, bool) or number < 1):
            return None, "题目归属必须是正整数或 null"
        if role in SKIP_ROLES and number is not None:
            return None, "页眉页脚和结构标题不能属于题目"
        if role not in SKIP_ROLES | {"unknown"} and number is None:
            return None, "正文块缺少题目归属"
        question_no = row.get("question_no")
        if question_no is not None and (role != "question_start" or isinstance(question_no, bool) or not isinstance(question_no, (str, int)) or len(str(question_no)) > 32):
            return None, "卷面题号只允许出现在题目起点"
        if number is not None:
            groups.add(number)
        if role == "question_start":
            if not is_text(by_id[block_id]):
                return None, "有文本层路径的题目起点必须是文字块"
            starts[number] = starts.get(number, 0) + 1
        labels[block_id] = dict(row)
    if labels.keys() != by_id.keys():
        return None, "输入块未全部返回标签，不能发布不完整定位"
    if not groups or len(groups) > MAX_QUESTIONS or any(starts.get(number) != 1 for number in groups):
        return None, "每道题必须且只能有一个起点（单题 PDF 可以定位）"
    return labels, None


def _lane(block: dict) -> tuple:
    return block["page_no"], block.get("zone", 0), block.get("column", 0)


def _assign_unknown_elements(blocks: list[dict], labels: dict[str, dict]) -> set[str]:
    """只补唯一空间归属，判断基于固定的文字范围，不用图形扩框连锁吞题。"""
    assigned: set[str] = set()
    text_groups: dict[tuple, list[dict]] = {}
    starts = [b for b in blocks if labels[b["id"]]["role"] == "question_start"]
    for block in blocks:
        label = labels[block["id"]]
        if is_text(block) and label["question"] is not None and label["role"] != "unknown":
            text_groups.setdefault((_lane(block), label["question"]), []).append(block)
    for block in blocks:
        label = labels[block["id"]]
        if is_text(block) or label["role"] != "unknown" or label["question"] is not None:
            continue
        candidates: list[int] = []
        rect = block["rect"]
        for (lane, number), text in text_groups.items():
            if lane != _lane(block):
                continue
            outer = union_rect(text)
            next_top = min((s["rect"][1] for s in starts if _lane(s) == lane and s["rect"][1] > outer[1] and labels[s["id"]]["question"] != number), default=1000)
            if rect[1] < outer[1] - 8 or rect[3] > next_top:
                continue
            if min(rect[2], outer[2]) < max(rect[0], outer[0]) - 30:
                continue
            foreign = [b for b in blocks if b["page_no"] == block["page_no"] and labels[b["id"]]["question"] not in (None, number)]
            if any(intersects(rect, b["rect"]) for b in foreign):
                continue
            candidates.append(number)
        if len(candidates) == 1:
            label.update(question=candidates[0], role="figure")
            assigned.add(block["id"])
    return assigned


def _fragments(selected: list[dict], blocks: list[dict], labels: dict[str, dict], number: int) -> list[dict]:
    buckets: dict[tuple, list[dict]] = {}
    for block in selected:
        role = "answer" if labels[block["id"]]["role"] == "answer" else "question"
        buckets.setdefault((*_lane(block), role), []).append(block)
    fragments: list[dict] = []
    for (*lane, role), members in buckets.items():
        foreign = [b for b in blocks if b["page_no"] == lane[0] and labels[b["id"]]["question"] not in (None, number)]
        groups: list[list[dict]] = []
        for block in members:
            if groups and not any(intersects(union_rect([*groups[-1], block]), b["rect"]) for b in foreign):
                groups[-1].append(block)
            else:
                groups.append([block])
        for group in groups:
            outer = union_rect(group)
            fragments.append({
                "page_no": lane[0], "role": role, "content_rect": outer,
                "block_ids": [b["id"] for b in group], "order": min(b["reading_order"] for b in group),
                "rect": [max(0.0, outer[0] - PADDING[0]), max(0.0, outer[1] - PADDING[1]), min(1000.0, outer[2] + PADDING[2]), min(1000.0, outer[3] + PADDING[3])],
                "question": number,
            })
    return sorted(fragments, key=lambda part: part["order"])


def close_margins(parts: list[dict]) -> None:
    """仅收留白；横向不相交的两栏绝不互相截下沿。"""
    for i, first in enumerate(parts):
        for second in parts[i + 1:]:
            if first["page_no"] != second["page_no"] or first.get("question_key", first.get("question")) == second.get("question_key", second.get("question")):
                continue
            a, b = first["content_rect"], second["content_rect"]
            for axis, other in ((1, 0), (0, 1)):
                if min(a[other + 2], b[other + 2]) <= max(a[other], b[other]):
                    continue
                before, after = (first, second) if a[axis] <= b[axis] else (second, first)
                end, start = before["content_rect"][axis + 2], after["content_rect"][axis]
                if start < end:
                    continue  # 内容本来就交叠：交校对，不能靠截断消除证据。
                gap = min(BAND_GAP, start - end)
                if after["rect"][axis] - before["rect"][axis + 2] >= gap:
                    continue  # 已有足够空白，不为追求对称而缩框。
                middle = (end + start) / 2
                before["rect"][axis + 2] = min(before["rect"][axis + 2], middle - gap / 2)
                after["rect"][axis] = max(after["rect"][axis], middle + gap / 2)


def manifest_from_labels(payload: object, blocks: list[dict], stats: dict | None = None) -> dict | None:
    stats = stats if stats is not None else {}
    labels, error = validate_labels(payload, blocks)
    if labels is None:
        stats["invalid_reason"] = error
        return None
    ordered = reading_order(blocks, labels)
    rule_assigned = _assign_unknown_elements(ordered, labels)
    starts = [b for b in ordered if labels[b["id"]]["role"] == "question_start"]
    fragments: list[dict] = []
    questions: list[dict] = []
    key_by_number: dict[int, str] = {}
    for order, start in enumerate(starts, 1):
        label = labels[start["id"]]
        number = label["question"]
        selected = [b for b in ordered if labels[b["id"]]["question"] == number]
        parts = _fragments(selected, ordered, labels, number)
        fragments.extend(parts)
        key = f"q{order:04d}"
        key_by_number[number] = key
        raw_no = label.get("question_no")
        # 去分隔点但保留括号等卷面语义，例如 (3)、例3。
        question_no = str(raw_no).strip().rstrip(".。、．") if raw_no is not None else None
        uncertain = not question_no or any(labels[b["id"]]["role"] == "unknown" for b in selected)
        questions.append({
            "question_key": key, "source_order": order, "question_no": question_no or str(order),
            "confidence": 0.6 if uncertain else 0.95, "parts": parts,
        })
    close_margins(fragments)
    evidence: list[dict] = []
    unresolved = 0
    for block in ordered:
        label = labels[block["id"]]
        key = key_by_number.get(label["question"])
        disposition = "excluded" if label["role"] in SKIP_ROLES else ("assigned" if key else "unassigned")
        if disposition == "unassigned":
            unresolved += 1
        evidence.append({
            "block_id": block["id"], "page_no": block["page_no"], "rect": block["rect"],
            "kind": block.get("kind", "text" if is_text(block) else "image"),
            "question_key": key, "role": label["role"], "disposition": disposition,
            "assignment_source": "rule_unique" if block["id"] in rule_assigned else "model_label",
            "source_elements": block.get("source_elements", []),
        })
    for question in questions:
        if unresolved:
            question["confidence"] = min(question["confidence"], 0.6)
        first_body = True
        for part in question["parts"]:
            if part["role"] == "question":
                part["role"] = "question" if first_body else "continuation"
                first_body = False
        question["parts"] = [
            {"page_no": p["page_no"], "rect": [round(float(x), 2) for x in p["rect"]], "role": p["role"]}
            for p in question["parts"]
        ]
    stats.update(
        labelled_questions=len(questions), skipped_blocks=sum(x["disposition"] == "excluded" for x in evidence),
        questions_without_label=sum(not labels[b["id"]].get("question_no") for b in starts),
        unassigned_blocks=unresolved, rule_assigned_elements=len(rule_assigned),
        block_evidence=evidence,
    )
    return {"schema_version": SCHEMA_VERSION, "questions": questions}


def content_diagnostics(manifest: dict, evidence: list[dict], *, manual: bool = False) -> list[dict]:
    """已存清单的几何诊断。人工改框后按新覆盖关系判断，不被旧模型归属锁死。"""
    issues: list[dict] = []
    questions = manifest["questions"]
    for block in evidence:
        if block["disposition"] == "excluded" or block.get("disposition") == "container":
            continue
        covering = [q for q in questions if any(p["page_no"] == block["page_no"] and contains(p["rect"], block["rect"]) for p in q["parts"])]
        touching = [q for q in questions if any(p["page_no"] == block["page_no"] and intersects(p["rect"], block["rect"]) for p in q["parts"])]
        if block.get("disposition") == "shared":
            referenced = set(block.get("question_keys") or [])
            covering_keys = {item["question_key"] for item in covering}
            touching_keys = {item["question_key"] for item in touching}
            if referenced and referenced <= covering_keys and touching_keys <= referenced:
                continue
        intended = block.get("question_key")
        code = None
        if len(covering) > 1 or (len(covering) == 1 and any(q not in covering for q in touching)):
            code = "content_overlap"
        elif not covering:
            code = "content_cut" if touching else "unassigned_content"
        elif not manual and intended and covering[0]["question_key"] != intended:
            code = "wrong_content_owner"
        elif not manual and block["disposition"] == "unassigned":
            code = "unassigned_content"
        if code:
            keys = sorted({q["question_key"] for q in touching} | ({intended} if intended else set()))
            severity = "warning" if code == "unassigned_content" else "error"
            issues.append({"code": code, "severity": severity, "block_id": block["block_id"], "page_no": block["page_no"], "rect": block["rect"], "question_keys": keys})
            for question in questions:
                if question["question_key"] in keys or not keys:
                    question["confidence"] = min(question["confidence"], 0.6)
                    if severity == "error":
                        if code not in question["errors"]:
                            question["errors"].append(code)
                        question["valid"] = False
                    if "low_confidence" not in question["warnings"]:
                        question["warnings"].append("low_confidence")
    if manifest.get("schema_version") == "question-regions-v2":
        _refresh_region_validity(manifest)
    return issues


def _refresh_region_validity(manifest: dict) -> None:
    questions = manifest.get("questions") or []
    errors = [
        {"question_key": question["question_key"], "code": code}
        for question in questions
        for code in question.get("errors") or []
    ]
    if not questions:
        errors.append({"question_key": "", "code": "no_questions"})
    manifest["errors"] = errors
    manifest["valid"] = bool(questions) and not errors


def finite_rect(value: object) -> list[float] | None:
    if not isinstance(value, list) or len(value) != 4 or any(isinstance(x, bool) for x in value):
        return None
    try:
        rect = [float(x) for x in value]
    except (TypeError, ValueError, OverflowError):
        return None
    if not all(math.isfinite(x) and 0 <= x <= 1000 for x in rect) or rect[0] >= rect[2] or rect[1] >= rect[3]:
        return None
    return rect

REGION_SCHEMA_V2 = "question-regions-v2"
_BODY_ROLES = {"question_start", "question_body", "option", "subquestion"}
_GRAPHIC_ROLES = {"figure", "table"}
_PART_RANK = {"material": 0, "question": 1, "continuation": 2, "figure": 3, "table": 4, "answer": 5, "solution": 6}  # 旧调用方兼容


def build_question_regions(questions: list[dict], shared: list[dict], labels: dict[str, dict], blocks: list[dict]) -> tuple[dict, dict]:
    """由已校验的 v3 归属生成 v2 区域。共享材料单独成片段，远处图形不并进大框。"""

    leaves = [dict(block) for block in blocks if block.get("label_input", True)]
    labels = {key: dict(value) for key, value in labels.items()}
    _refresh_channels(leaves, labels)
    rule_assigned = _assign_unique_figures(leaves, labels)
    shared_parts = {
        item["material_key"]: _owner_parts(item["material_key"], "shared_material", "material", leaves, labels)
        for item in shared
    }
    for item in shared:
        for part_index, part in enumerate(shared_parts[item["material_key"]], 1):
            part["part_id"] = f"{item['material_key']}p{part_index:02d}"
            part["source"] = "shared_material"  # 共享材料不是独占块，重算出的副本同值
            part["question"] = item["material_key"]
            part["question_key"] = item["material_key"]
    question_parts: dict[str, list[dict]] = {}
    for question in questions:
        owned = _owner_parts(question["question_key"], "question", None, leaves, labels)
        copied = []
        for key in question["shared_material_keys"]:
            for part in shared_parts[key]:
                copied.append({
                    **part,
                    "rect": list(part["rect"]),
                    "padded_rect": list(part["padded_rect"]),
                    "content_rect": list(part["content_rect"]),
                    "role": "material",
                    "question": question["question_key"],
                    "question_key": question["question_key"],
                    "material_key": key,
                    "shared_part_id": part["part_id"],
                })
        question_parts[question["question_key"]] = [*copied, *owned]
    _mark_continuations(question_parts)
    unique = [part for parts in shared_parts.values() for part in parts]
    unique.extend(part for parts in question_parts.values() for part in parts if part["role"] != "material")
    close_margins(unique)
    for parts in question_parts.values():
        for part in parts:
            if part.get("role") != "material":
                continue
            source = next(
                item for item in shared_parts[part["material_key"]] if item["part_id"] == part["shared_part_id"]
            )
            part["rect"] = list(source["rect"])
            part["padded_rect"] = list(source["padded_rect"])
    manifest_questions = []
    part_evidence = []
    for order, question in enumerate(questions, 1):
        parts = _sort_parts(question_parts[question["question_key"]])
        local = 0
        for part in parts:
            if part["role"] != "material":
                local += 1
                part["part_id"] = f"{question['question_key']}p{local:02d}"
            part_evidence.append(_part_record(part))
        manifest_questions.append({
            "question_key": question["question_key"],
            "source_order": order,
            "question_no": question.get("question_no") or str(order),
            "section_key": question.get("section_key"),
            "shared_material_keys": list(question["shared_material_keys"]),
            "answer_status": _role_state(parts, "answer"),
            "solution_status": _role_state(parts, "solution"),
            "confidence": 0.95,
            "parts": [_public_part(part) for part in parts],
        })
    manifest = {
        "schema_version": REGION_SCHEMA_V2,
        "questions": manifest_questions,
        "shared_materials": [
            {
                "material_key": item["material_key"],
                "question_keys": [
                    question["question_key"] for question in questions if item["material_key"] in question["shared_material_keys"]
                ],
                "parts": [_public_part(part) for part in shared_parts[item["material_key"]]],
            }
            for item in shared
        ],
        "block_overrides": [],
        "manual_regions": [],
    }
    evidence = _block_evidence(leaves, labels, questions, rule_assigned)
    diagnostics = []
    for block in leaves:
        if block.get("reason_code") == "multi_question_atom":
            diagnostics.append({
                "code": "multi_question_atom", "severity": "warning", "block_id": block["id"],
                "page_no": block["page_no"], "rect": block["rect"],
                "question_keys": _block_questions(labels[block["id"]], questions),
            })
    for question in manifest_questions:
        if len(question["parts"]) > MAX_PARTS:
            diagnostics.append({
                "code": "too_many_parts", "severity": "error", "block_id": question["question_key"],
                "page_no": question["parts"][0]["page_no"], "question_keys": [question["question_key"]],
            })
    diagnostics.extend(_interleaved_questions(leaves, labels, questions))
    stats = {
        "labelled_questions": len(manifest_questions),
        "rule_assigned_elements": len(rule_assigned),
        "unassigned_blocks": sum(item["disposition"] == "unassigned" for item in evidence),
        "block_evidence": evidence,
        "part_evidence": part_evidence,
    }
    return manifest, {
        "evidence": evidence, "part_evidence": part_evidence, "diagnostics": diagnostics, "stats": stats, "labels": labels,
    }


def _assign_unique_figures(blocks: list[dict], labels: dict[str, dict]) -> set[str]:
    assigned: set[str] = set()
    text_groups: dict[tuple, list[dict]] = {}
    starts = [block for block in blocks if labels[block["id"]]["role"] == "question_start"]
    for block in blocks:
        label = labels[block["id"]]
        if label["owner_type"] == "question" and label["role"] in _BODY_ROLES:
            text_groups.setdefault((block["page_no"], block.get("column", 0), label["owner_key"]), []).append(block)
    for block in blocks:
        label = labels[block["id"]]
        graphic = block.get("kind") in {"figure", "table"} or label["role"] in _GRAPHIC_ROLES
        if not graphic or label["owner_type"] == "question":
            continue
        if label["owner_type"] != "unresolved" and label["role"] != "unknown":
            continue
        candidates = []
        rect = block["rect"]
        for (page, column, key), text in text_groups.items():
            if page != block["page_no"] or column != block.get("column", 0):
                continue
            outer = union_rect(text)
            next_top = min(
                (
                    item["rect"][1] for item in starts
                    if item["page_no"] == page and item.get("column", 0) == column and item["rect"][1] > outer[1]
                    and labels[item["id"]]["owner_key"] != key
                ),
                default=1000,
            )
            if rect[1] < outer[1] - 8 or rect[3] > next_top or min(rect[2], outer[2]) < max(rect[0], outer[0]) - 30:
                continue
            foreign = [
                item for item in blocks
                if item["page_no"] == page and labels[item["id"]].get("owner_type") == "question"
                and labels[item["id"]].get("owner_key") != key
            ]
            if any(intersects(rect, item["rect"]) for item in foreign):
                continue
            candidates.append(key)
        if len(set(candidates)) == 1:
            label.update(
                owner_type="question", owner_key=candidates[0],
                role="table" if block.get("kind") == "table" else "figure", assignment_source="rule_unique",
            )
            assigned.add(block["id"])
    return assigned

def _refresh_channels(blocks: list[dict], labels: dict[str, dict]) -> None:
    """用题面起点和通栏结构重算栏位；不改调用方传入的原块。"""

    indexed = {block["id"]: block for block in reading_order(blocks, labels)}
    for block in blocks:
        found = indexed[block["id"]]
        block["column"] = found.get("column", block.get("column", 0))
        block["zone"] = found.get("zone", block.get("zone", 0))
        block["reading_order"] = found.get("reading_order", block.get("reading_order", 0))


def _owner_parts(owner_key: str, owner_type: str, forced_role: str | None, blocks: list[dict], labels: dict[str, dict]) -> list[dict]:
    selected = [
        block for block in blocks
        if labels[block["id"]]["owner_type"] == owner_type and labels[block["id"]]["owner_key"] == owner_key
    ]
    # 别题块按页分组：归一化坐标在不同页会重合，跨页比较会误判成冲突。
    foreign: dict[int, list[dict]] = {}
    for block in blocks:
        if labels[block["id"]]["owner_type"] == "question" and labels[block["id"]]["owner_key"] != owner_key:
            foreign.setdefault(block["page_no"], []).append(block)
    if forced_role == "material":
        return [_fragment(group, "material", owner_key) for group in _cluster(selected, foreign)]
    body = [
        block for block in selected
        if labels[block["id"]]["role"] in _BODY_ROLES
        or labels[block["id"]]["role"] not in _BODY_ROLES | _GRAPHIC_ROLES | {"answer", "solution"}
    ]
    graphics = [block for block in selected if labels[block["id"]]["role"] in _GRAPHIC_ROLES]
    answers = [block for block in selected if labels[block["id"]]["role"] == "answer"]
    solutions = [block for block in selected if labels[block["id"]]["role"] == "solution"]
    groups = _cluster(body, foreign)
    absorbed = set()
    for graphic in graphics:
        hosts = []
        for group in groups:
            if not _same_channel(graphic, group[0]) or not intersects(graphic["rect"], union_rect(group)):
                continue
            merged = union_rect([*group, graphic])
            if any(intersects(merged, other["rect"]) for other in foreign.get(graphic["page_no"], [])):
                continue
            hosts.append(group)
        if len(hosts) == 1:
            hosts[0].append(graphic)
            absorbed.add(graphic["id"])
    parts = [_fragment(group, "question", owner_key) for group in groups]
    parts.extend(
        _fragment([block], "figure" if labels[block["id"]]["role"] == "figure" else "table", owner_key)
        for block in graphics if block["id"] not in absorbed
    )
    parts.extend(_fragment(group, "answer", owner_key) for group in _cluster(answers, foreign))
    parts.extend(_fragment(group, "solution", owner_key) for group in _cluster(solutions, foreign))
    return parts


def _cluster(members: list[dict], foreign: list[dict]) -> list[list[dict]]:
    groups: list[list[dict]] = []
    for block in sorted(members, key=lambda item: item.get("reading_order", 0)):
        if groups and _can_join(groups[-1], block, foreign):
            groups[-1].append(block)
        else:
            groups.append([block])
    return groups


def _can_join(group: list[dict], block: dict, foreign: dict[int, list[dict]]) -> bool:
    if not _same_channel(group[-1], block) or not _near(union_rect(group), block["rect"]):
        return False
    return not any(intersects(union_rect([*group, block]), other["rect"]) for other in foreign.get(block["page_no"], []))


def _same_channel(left: dict, right: dict) -> bool:
    if left["page_no"] != right["page_no"]:
        return False
    first, second = left.get("column", 0), right.get("column", 0)
    return first == second or first == -1 or second == -1


def _near(outer: list[float], rect: list[float]) -> bool:
    gap_x = max(0.0, max(outer[0], rect[0]) - min(outer[2], rect[2]))
    gap_y = max(0.0, max(outer[1], rect[1]) - min(outer[3], rect[3]))
    if gap_x <= 12 and gap_y <= 36:
        return True
    # 同一行的选项 A/B/C/D 横向间距大，但属于一行，合成一个片段。
    overlap = min(outer[3], rect[3]) - max(outer[1], rect[1])
    return overlap > 0.5 * min(outer[3] - outer[1], rect[3] - rect[1])


def _fragment(group: list[dict], role: str, owner_key: str) -> dict:
    content = [round(value, 4) for value in union_rect(group)]
    padded = [
        max(0.0, content[0] - PADDING[0]), max(0.0, content[1] - PADDING[1]),
        min(1000.0, content[2] + PADDING[2]), min(1000.0, content[3] + PADDING[3]),
    ]
    return {
        "page_no": group[0]["page_no"], "role": role, "content_rect": content, "padded_rect": padded,
        "rect": list(padded), "block_ids": [block["id"] for block in group],
        "order": min(block.get("reading_order", 0) for block in group),
        "question": owner_key, "question_key": owner_key, "column": group[0].get("column", 0), "source": "blocks",
    }


def _mark_continuations(question_parts: dict[str, list[dict]]) -> None:
    for parts in question_parts.values():
        bodies = [part for part in parts if part["role"] == "question"]
        for part in bodies[1:]:
            part["role"] = "continuation"


_PART_GROUP = {"material": 0, "answer": 2, "solution": 3}


def _sort_parts(parts: list[dict]) -> list[dict]:
    # 题面、续段和配图按页内阅读次序排列（裁剪与视觉识别都沿用此序）；
    # 共享材料在前，答案和解析另作语义分组放最后。
    return sorted(parts, key=lambda part: (_PART_GROUP.get(part["role"], 1), part["order"], part["page_no"]))


def _interleaved_questions(leaves: list[dict], labels: dict[str, dict], questions: list[dict]) -> list[dict]:
    """题面文字在阅读序上跨过了别题起点时，交人工核对。"""
    starts: dict[str, dict] = {}
    for block in leaves:
        label = labels[block["id"]]
        if (
            is_text(block)
            and label["owner_type"] == "question"
            and label["role"] == "question_start"
        ):
            starts.setdefault(label["owner_key"], block)
    issues = []
    for question in questions:
        key = question["question_key"]
        own = [
            block for block in leaves
            if is_text(block)
            and labels[block["id"]]["owner_type"] == "question"
            and labels[block["id"]]["owner_key"] == key
            and labels[block["id"]]["role"] in _BODY_ROLES
        ]
        if len(own) < 2:
            continue
        first = min(own, key=lambda block: block.get("reading_order", 0))
        last = max(block.get("reading_order", 0) for block in own)
        if any(
            other_key != key and first.get("reading_order", 0) < start.get("reading_order", 0) < last
            for other_key, start in starts.items()
        ):
            issues.append({
                "code": "question_interleaved", "severity": "warning", "block_id": first["id"],
                "page_no": first["page_no"], "rect": first["rect"], "question_keys": [key],
            })
    return issues


def _role_state(parts: list[dict], role: str) -> str:
    return "linked" if any(part["role"] == role for part in parts) else "source_absent"


def _public_part(part: dict) -> dict:
    public = {
        "part_id": part["part_id"], "page_no": part["page_no"],
        "rect": [round(float(value), 2) for value in part["rect"]], "role": part["role"],
        "block_ids": list(part["block_ids"]), "source": part.get("source", "blocks"), "column": part.get("column", 0),
    }
    if part.get("material_key"):
        public["material_key"] = part["material_key"]
    if part.get("shared_part_id"):
        public["shared_part_id"] = part["shared_part_id"]
    return public


def _part_record(part: dict) -> dict:
    final = [round(float(value), 2) for value in part["rect"]]
    padded = [round(float(value), 2) for value in part["padded_rect"]]
    return {
        "part_id": part.get("part_id"), "question_key": part.get("question_key"), "page_no": part["page_no"],
        "role": part["role"], "content_rect": [round(float(value), 2) for value in part["content_rect"]],
        "padded_rect": padded, "rect": final, "block_ids": list(part["block_ids"]),
        "shrink_reason": "band_gap" if final != padded else None,
    }


def _block_evidence(blocks: list[dict], labels: dict[str, dict], questions: list[dict], rule_assigned: set[str]) -> list[dict]:
    evidence = []
    for block in blocks:
        label = labels[block["id"]]
        question_keys = _block_questions(label, questions)
        if label["owner_type"] == "excluded":
            disposition = "excluded"
        elif label["owner_type"] == "shared_material":
            disposition = "shared"
        elif label["owner_type"] == "question":
            disposition = "assigned"
        else:
            disposition = "unassigned"
        evidence.append({
            "block_id": block["id"], "page_no": block["page_no"], "rect": block["rect"],
            "kind": block.get("kind", "text" if is_text(block) else "image"),
            "question_key": question_keys[0] if label["owner_type"] == "question" and question_keys else None,
            "question_keys": question_keys,
            "material_key": label["owner_key"] if label["owner_type"] == "shared_material" else None,
            "role": label["role"], "disposition": disposition,
            "assignment_source": "rule_unique" if block["id"] in rule_assigned else label.get("assignment_source", "model_label"),
            "owner_type": label["owner_type"], "owner_key": label["owner_key"], "reason_code": block.get("reason_code"),
        })
    return evidence


def _block_questions(label: dict, questions: list[dict]) -> list[str]:
    if label["owner_type"] == "question":
        return [label["owner_key"]]
    if label["owner_type"] == "shared_material":
        return [question["question_key"] for question in questions if label["owner_key"] in question["shared_material_keys"]]
    return []
