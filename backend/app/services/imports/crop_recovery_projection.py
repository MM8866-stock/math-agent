"""Single-response recovery evidence; never accepted labels or semantic inference."""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
import re

from app.services.imports.layout_labels import LABEL_ROLES
from app.services.imports.layout_text_semantics import binding_text, segment_ranges

_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,23}$")


def _recover_ranges(text: str, segments: object) -> list[tuple[dict, int, int]]:
    """Validate each explicit range independently if whole-block coverage failed.

    A repeated source substring or overlapping claim is ambiguous: discard every
    affected segment, never select a winner or infer a field from nearby text.
    This weaker projection is used only by manual drafts, never accepted labels.
    """
    try:
        return segment_ranges(text, segments)
    except ValueError:
        pass
    if not isinstance(segments, list):
        return []
    ranges = []
    for segment in segments:
        if not isinstance(segment, dict) or not isinstance(segment.get("source_text"), str):
            continue
        source = segment["source_text"]
        try:
            segment_ranges(source, [segment])
        except ValueError:
            continue
        start = text.find(source)
        if start < 0 or text.find(source, start + 1) >= 0:
            continue
        ranges.append((segment, start, start + len(source)))
    return sorted((item for i, item in enumerate(ranges)
        if not any(i != j and max(item[1], other[1]) < min(item[2], other[2]) for j, other in enumerate(ranges))), key=lambda item: item[1])


def project_response(payload: object, blocks: list[dict]) -> dict:
    """Keep only explicit, unambiguous ownership; retain independently valid text ranges."""
    by_id = {b["id"]: b for b in blocks}
    result = {"questions": [], "shared_materials": [], "labels": {}, "issues": [], "suggestions": {}}
    labels = result["labels"]
    for key in by_id:
        labels[key] = {"owner_type": "unresolved", "owner_key": None, "role": "unknown",
                       "label_schema_version": "question-block-labels-v6", "text_segments": None}
    if not isinstance(payload, dict) or not isinstance(payload.get("schema_version"), str) or payload["schema_version"] not in {
        "question-block-labels-v4", "question-block-labels-v5", "question-block-labels-v6",
    }:
        return result
    claims = defaultdict(list)
    owners = []
    for field, kind, id_field in (("questions", "question", "question_key"), ("shared_materials", "shared_material", "material_key")):
        raw = payload.get(field)
        if not isinstance(raw, list):
            continue
        counts = Counter(row.get(id_field) for row in raw if isinstance(row, dict) and isinstance(row.get(id_field), str))
        for row in raw:
            if not isinstance(row, dict):
                continue
            key = row.get(id_field)
            valid = isinstance(key, str) and bool(_KEY.fullmatch(key)) and counts[key] == 1
            if not isinstance(key, str):
                key = None
            section = row.get("section_key")
            valid = valid and (section is None or isinstance(section, str) and bool(_KEY.fullmatch(section)))
            groups = row.get("blocks")
            if not isinstance(groups, dict):
                continue
            owned = []
            for role, ids in groups.items():
                role_valid = role in LABEL_ROLES and (kind != "question" or role not in {"page_furniture", "material"}) and (kind != "shared_material" or role != "question_start")
                if not role_valid:
                    valid = False
                if not isinstance(ids, list):
                    valid = False
                    continue
                for block_id in ids:
                    if isinstance(block_id, str) and block_id in by_id:
                        claims[block_id].append((kind, key, role, valid and role_valid))
                        owned.append(block_id)
                    else:
                        valid = False
            owners.append((kind, key, row, valid, owned))
    for field in ("excluded", "unresolved"):
        entries = payload.get(field)
        for row in entries if isinstance(entries, list) else []:
            if isinstance(row, dict) and isinstance(row.get("block_id"), str) and row["block_id"] in by_id:
                reason = row.get("reason")
                valid = isinstance(row.get("role"), str) and row["role"] in LABEL_ROLES and (field != "excluded" or isinstance(reason, str) and bool(reason.strip()))
                claims[row["block_id"]].append((field, None, row.get("role"), valid, reason))
    conflicts = {key for key, rows in claims.items() if len(rows) != 1}
    # A duplicate claim invalidates every involved owner, not a chosen winner.
    unsafe = {(row[0], row[1]) for key in conflicts for row in claims[key]}
    materials = {key for kind, key, _row, valid, ids in owners if kind == "shared_material" and valid and ids
        and (kind, key) not in unsafe and all(len(claims[bid]) == 1 and claims[bid][0][3] for bid in ids)}
    for kind, key, row, valid, ids in owners:
        refs = row.get("shared_material_keys", []) if kind == "question" else []
        if not isinstance(refs, list) or any(not isinstance(ref, str) or ref not in materials for ref in refs) or len(set(refs)) != len(refs):
            valid = False
        if not valid or (kind, key) in unsafe or not ids:
            continue
        if any(len(claims[bid]) != 1 or not claims[bid][0][3] for bid in ids):
            continue
        if kind == "question" and sum(claims[bid][0][2] == "question_start" for bid in ids) != 1:
            continue
        entry = {"question_key": key, "question_no": row.get("question_no") if isinstance(row.get("question_no"), str) and len(row["question_no"]) <= 32 else None,
                 "section_key": row.get("section_key"), "shared_material_keys": refs} if kind == "question" else {"material_key": key}
        result["questions" if kind == "question" else "shared_materials"].append(entry)
        bindings = row.get("text_bindings") or []
        bindings = bindings if isinstance(bindings, list) else []
        bindings_by_id = defaultdict(list)
        for item in bindings:
            if isinstance(item, dict) and isinstance(item.get("block_id"), str):
                bindings_by_id[item["block_id"]].append(item)
        suggestions = []
        for bid in ids:
            role = claims[bid][0][2]
            label = {**labels[bid], "owner_type": kind, "owner_key": key, "role": role}
            matches = bindings_by_id[bid]
            if len(matches) == 1 and set(matches[0]) == {"block_id", "segments"}:
                text = binding_text(by_id[bid])
                segments = matches[0]["segments"]
                ranges = _recover_ranges(text, segments)
                if kind == "shared_material":
                    ranges = [item for item in ranges if item[0]["field"] in {"stem", "unknown"}]
                label["text_segments"] = [deepcopy(segment) for segment, _start, _end in ranges] or None
                for segment, start, end in ranges:
                    suggestions.append({"block_id": bid, "start": start, "end": end, **deepcopy(segment)})
                try:
                    segment_ranges(text, segments)
                    if not isinstance(segments, list) or len(ranges) != len(segments):
                        raise ValueError("incomplete field binding")
                except ValueError:
                    result["issues"].append({"code": "text_binding_invalid", "severity": "warning", "block_id": bid, "question_keys": [key] if kind == "question" else []})
            labels[bid] = label
        result["suggestions"][key] = suggestions
    referenced = {key for q in result["questions"] for key in q["shared_material_keys"]}
    result["shared_materials"] = [m for m in result["shared_materials"] if m["material_key"] in referenced]
    for bid, rows in claims.items():
        if len(rows) == 1 and rows[0][0] == "excluded" and rows[0][3]:
            labels[bid].update(owner_type="excluded", role=rows[0][2], reason=rows[0][4])
        if labels[bid]["owner_type"] == "shared_material" and labels[bid]["owner_key"] not in referenced:
            labels[bid].update(owner_type="unresolved", owner_key=None, role="unknown", text_segments=None)
    result["conflicting_block_ids"] = sorted(conflicts)
    return result


def suggested_fields(manifest: dict, labels: dict, blocks: list[dict]) -> dict:
    """Faithfully prefill valid explicit segments only; no role/position/keyword parsing."""
    by_id = {b["id"]: b for b in blocks}
    result = {}
    for question in manifest["questions"]:
        fields = defaultdict(list)
        options = defaultdict(list)
        refs = []
        seen = set()
        for part in question["parts"]:
            for bid in part.get("block_ids") or []:
                if bid in seen or bid not in by_id:
                    continue
                seen.add(bid)
                label = labels.get(bid) or {}
                if label.get("owner_type") == "question" and label.get("owner_key") != question["question_key"]:
                    continue
                ranges = _recover_ranges(binding_text(by_id[bid]), label.get("text_segments"))
                for segment, start, end in ranges:
                    field = segment["field"]
                    text = segment["source_text"][len(segment.get("source_prefix", "")):]
                    refs.append({"block_id": bid, "part_id": part["part_id"], "start": start, "end": end, **segment})
                    if field == "option":
                        options[segment["option_label"]].append(text)
                    elif field != "unknown":
                        fields[field].append(text)
        # Repeated labels remain a conflict, not an arbitrary concatenation/winner.
        option_rows = [{"label": key, "text": values[0]} for key, values in options.items() if len(values) == 1]
        result[question["question_key"]] = {
            "stem_text": "\n".join(fields["stem"]), "answer_text": "\n".join(fields["answer"]) or None,
            "solution_text": "\n".join(fields["solution"]) or None, "notes_text": "\n".join(fields["notes"]) or None,
            "options_json": option_rows or None, "source_segments": refs,
        }
    return result
