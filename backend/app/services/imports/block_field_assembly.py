"""确认块角色的确定性字段组装。只移动原文片段，不解题、不补文、不调用模型。"""
from __future__ import annotations

import re

from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION

_STEM_ROLES = {"question_start", "question_body", "subquestion", "material"}
_OPTION = re.compile(r"(?<!\S)(?:([A-H])[.．、:：)）]|[（(]([A-H])[)）])")
_BOUNDARY = re.compile(r"【(答案|解析|解答|备注|标注)】")
_PROTECTED = re.compile(
    r"<table\b[^>]*>.*?</table\s*>|\$\$.*?\$\$|(?<!\\)\$(?:\\.|[^$])*?(?<!\\)\$|"
    r"\\\(.*?\\\)|\\\[.*?\\\]|```.*?```|!\[[^\]]*\]\([^)]+\)", re.S | re.I,
)


def _mask(block):
    text = block["markdown"]
    chars = list(text)
    ranges = [(m.start(), m.end()) for m in _PROTECTED.finditer(text)]
    ranges += [(s["start"], s["end"]) for s in block.get("spans") or []
               if s.get("type") in {"inline_equation", "interline_equation", "table"} or s.get("figure_id")]
    for start, end in ranges:
        # A closed math/image span is also a textual boundary: $x$B. must not
        # suppress a real B label, while the A/B inside math remains invisible.
        chars[start:end] = " " * (end - start)
    return "".join(chars)


def _slice(block, start=0, end=None):
    return {"block": block, "start": start, "end": len(block["markdown"]) if end is None else end}


def _spans(piece):
    return [s for s in piece["block"].get("spans") or []
            if s["end"] > piece["start"] and s["start"] < piece["end"]]


def _text(piece, *, omit_images=False):
    block, start, end = piece["block"], piece["start"], piece["end"]
    if not omit_images:
        return block["markdown"][start:end]
    chunks = []
    cursor = start
    for span in _spans(piece):
        if span.get("figure_id"):
            chunks.append(block["markdown"][cursor:max(cursor, span["start"])])
            cursor = max(cursor, min(end, span["end"]))
    chunks.append(block["markdown"][cursor:end])
    return "".join(chunks)


def _join(pieces, *, omit_images=False):
    return "\n".join(_text(p, omit_images=omit_images) for p in pieces)


def _initial_field(block):
    role = block["role"]
    if role in _STEM_ROLES:
        return "stem_markdown"
    if role == "option":
        return "options"
    if role in {"answer", "solution"}:
        return role
    if role in {"figure", "table"}:
        return block["part_role"] if block.get("part_role") in {"answer", "solution"} else "stem_markdown"
    return None


def _segments(content):
    segments = []
    answer_continuation = False
    notes_continuation = None
    for block in content.get("blocks") or []:
        initial, start = _initial_field(block), 0
        # Explicit notes headings own their following content, even when a
        # heading-only block/page break changes the coarse answer/solution role.
        # Structural starts/options and unresolved roles remain real boundaries.
        field = "solution" if initial == "answer" and answer_continuation else initial
        notes_role = "solution" if initial in {"answer", "solution"} else "stem"
        if notes_continuation is not None and block["role"] in {"question_body", "answer", "solution", "figure", "table"}:
            field = "notes_text"
            if notes_role != "solution":
                notes_role = notes_continuation

        def append_segment(end):
            piece = _slice(block, start, end)
            if field == "notes_text":
                piece["notes_role"] = notes_role
            segments.append((field, piece))

        for marker in _BOUNDARY.finditer(_mask(block)):
            annotation = marker.group(1) in {"备注", "标注"}
            if marker.start() > start:
                append_segment(marker.start())
            if annotation and field != "notes_text":
                notes_role = "solution" if field in {"answer", "solution"} else "stem"
            field = "notes_text" if annotation else "answer" if marker.group(1) == "答案" else "solution"
            # Keep the original notes label, unlike pure answer/solution labels.
            start = marker.start() if annotation else marker.end()
        if start < len(block["markdown"]):
            append_segment(len(block["markdown"]))
        answer_continuation = initial == "answer" and field == "solution"
        notes_continuation = notes_role if field == "notes_text" else None
    return segments


def _mixed_option_segments(segments, problems):
    """MinerU 可把题面和整组选项合为一块；仅按连续显式标签切原字符范围。"""
    candidates, labels = {}, []
    for index, (field, piece) in enumerate(segments):
        block = piece["block"]
        mixed = field == "stem_markdown" and block["role"] in {"question_start", "question_body"} and not block.get("role_locked")
        if field != "options" and not mixed:
            continue
        markers = list(_OPTION.finditer(_mask(block)[piece["start"]:piece["end"]]))
        labels.extend(marker.group(1) or marker.group(2) for marker in markers)
        if mixed and markers:
            candidates[index] = markers[0].start() + piece["start"]
    if not candidates:
        return segments
    # 不猜缺项、不重排重复标签；不可靠的混排原文继续留在原字段供审核。
    if len(labels) < 2 or labels != [chr(ord("A") + index) for index in range(len(labels))]:
        problems.append("option_labels_unresolved")
        return segments
    result, started = [], False
    for index, (field, piece) in enumerate(segments):
        if index not in candidates:
            result.append((field, piece))
            started = started or field == "options"
            continue
        boundary = candidates[index]
        if boundary > piece["start"]:
            prefix_field = "options" if started and piece["block"].get("part_role") == "continuation" else field
            result.append((prefix_field, _slice(piece["block"], piece["start"], boundary)))
        result.append(("options", _slice(piece["block"], boundary, piece["end"])))
        started = True
    return result


def _graphic_is_adjacent(anchor, graphic):
    """以标签行高限定邻接距离；同片段/同页本身不能证明图属于该选项。"""
    previous, block = anchor["block"], graphic["block"]
    if previous["part_id"] != block["part_id"] or previous["page_no"] != block["page_no"]:
        return False
    label_spans, graphic_spans = _spans(anchor), _spans(graphic)
    if not label_spans or not graphic_spans:
        return False
    a = label_spans[-1]["rect"]
    height, width = a[3] - a[1], a[2] - a[0]
    if height <= 0 or width <= 0:
        return False
    for span in graphic_spans:
        b = span["rect"]
        if b[3] <= b[1] or b[2] <= b[0]:
            return False
        overlap_y = min(a[3], b[3]) - max(a[1], b[1])
        overlap_x = min(a[2], b[2]) - max(a[0], b[0])
        beside = overlap_y >= min(height, b[3] - b[1]) / 2 and -height / 4 <= b[0] - a[2] <= 2 * height
        below = overlap_x >= min(width, b[2] - b[0]) / 2 and -height / 4 <= b[1] - a[3] <= 2 * height
        if not (beside or below):
            return False
    return True


def _graphic_option_segments(segments, problems):
    """只有独立原文标签与紧随图形的有界、唯一邻接关系才能补入选项流。"""
    labels = [piece for field, piece in segments if field == "options" and _OPTION.fullmatch(_text(piece).strip())]
    graphics = [piece for field, piece in segments if field == "stem_markdown" and piece["block"]["role"] in {"figure", "table"}]
    result, anchor = [], None
    for field, piece in segments:
        if field == "options":
            anchor = piece if _OPTION.fullmatch(_text(piece).strip()) else None
        elif field == "stem_markdown" and piece["block"]["role"] in {"figure", "table"} and anchor:
            matching_labels = [label for label in labels if _graphic_is_adjacent(label, piece)]
            matching_graphics = [graphic for graphic in graphics if _graphic_is_adjacent(anchor, graphic)]
            if len(matching_labels) == 1 and matching_labels[0] is anchor and len(matching_graphics) == 1:
                field = "options"
            else:
                # 保持原图可读，但不把距离不明或多重候选关系伪装成已确认选项。
                problems.append("figure_binding_unresolved")
            anchor = None
        else:
            anchor = None
        result.append((field, piece))
    return result


def _split_options(stream, problems, unassigned):
    text = _join(stream)
    masked = "\n".join(_mask(p["block"])[p["start"]:p["end"]] for p in stream)
    markers = list(_OPTION.finditer(masked))
    labels = [m.group(1) or m.group(2) for m in markers]
    if not stream:
        return {}, {}
    if not markers or labels != sorted(set(labels)):
        unassigned.extend(stream)
        problems.append("option_labels_unresolved")
        return {}, {}
    if labels[0] != "A" or any(ord(b) != ord(a) + 1 for a, b in zip(labels, labels[1:])):
        problems.append("option_labels_incomplete")
    offsets, cursor = [], 0
    for piece in stream:
        size = piece["end"] - piece["start"]
        offsets.append((cursor, cursor + size, piece))
        cursor += size + 1

    def between(start, end):
        return [_slice(p["block"], p["start"] + max(start, left) - left, p["start"] + min(end, right) - left)
                for left, right, p in offsets if start < right and end > left]

    if text[:markers[0].start()].strip():
        unassigned.extend(between(0, markers[0].start()))
        problems.append("option_prefix_unresolved")
    choices, anchors = {}, {}
    for index, marker in enumerate(markers):
        label = labels[index]
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        choices[label] = between(marker.end(), end)
        anchors[label] = between(marker.start(), marker.end())
    return choices, anchors


def _asset_rows(bundle, asset, content):
    part_id, figure_id = asset["source_part_id"], asset["figure_id"]
    keys = set(asset.get("block_ids") or [])
    keys.update(item["block_id"] for item in content.get("figure_sources") or []
                if item["figure_id"] == figure_id and item["part_id"] == part_id)
    keys.update(block["block_id"] for block in content.get("blocks") or [] if block["part_id"] == part_id
                and any(s.get("figure_id") == figure_id for s in block.get("spans") or []))
    # The extracted block carries its effective role too; the sealed bundle is
    # authoritative when the block was not rendered (deduplication or an issue).
    available = {(r["part_id"], r["block_id"]): r for r in [*(content.get("blocks") or []), *(bundle.get("block_roles") or [])]}
    rows = [available[(part_id, key)] for key in sorted(keys) if (part_id, key) in available]
    return rows, bool(keys) and len(rows) == len(keys)


def assemble_fields(bundle: dict, content: dict, *, source_edition=None) -> dict:
    fields = {key: [] for key in ("stem_markdown", "answer", "solution", "notes_text")}
    option_stream, unassigned, problems = [], [], []
    mappings, figure_targets, hidden_figures = [], {}, set()
    student = source_edition == "student"
    segments = _graphic_option_segments(_mixed_option_segments(_segments(content), problems), problems)
    visible = []
    for issue in content.get("issues") or []:
        problems.append("source_crop_incomplete" if issue.get("recrop") else "source_content_unavailable")
    for field, piece in segments:
        if student and (field in {"answer", "solution"} or field == "notes_text" and piece["notes_role"] == "solution"):
            hidden_figures.update(s["figure_id"] for s in _spans(piece) if s.get("figure_id"))
            continue
        visible.append(piece)
        if field == "options":
            option_stream.append(piece)
        elif field is None:
            unassigned.append(piece)
            problems.append("block_role_unresolved")
        else:
            fields[field].append(piece)
    choices, anchors = _split_options(option_stream, problems, unassigned)
    source_refs = {key: [] for key in ("stem_markdown", "options", "answer", "solution", "formulas")}
    notes_source_refs = []
    assets = bundle.get("figure_assets") or []

    def record(pieces, field, option_label=None, *, is_label=False):
        for piece in pieces:
            block, part_id = piece["block"], piece["block"]["part_id"]
            if field in source_refs and part_id not in source_refs[field]:
                source_refs[field].append(part_id)
            if field == "notes_text" and part_id not in notes_source_refs:
                notes_source_refs.append(part_id)
            spans = _spans(piece)
            for span in spans:
                ids = [span["figure_id"]] if span.get("figure_id") else []
                if span.get("type") == "table":
                    ids += [a["figure_id"] for a in assets if a["source_part_id"] == part_id and block["block_id"] in (a.get("block_ids") or [])]
                for figure_id in ids:
                    role = piece["notes_role"] if field == "notes_text" else "solution" if field in {"answer", "solution"} else "stem"
                    figure_targets.setdefault(figure_id, set()).add((role, option_label))
            mappings.append({"field": field, "option_label": option_label, "part_id": part_id,
                             "block_id": block["block_id"], "source_atoms": [s["source_atom"] for s in spans],
                             "start": piece["start"], "end": piece["end"], **({"is_label": True} if is_label else {}),
                             **({"notes_role": piece["notes_role"]} if field == "notes_text" else {})})

    for field, pieces in fields.items():
        record(pieces, field)
    for label, pieces in choices.items():
        record(anchors[label], "options", label, is_label=True)
        record(pieces, "options", label)
    record(unassigned, "unassigned")

    # Formula ordering follows confirmed source occurrences, never output-field
    # iteration or textual equality. Two identical formulas at different locations
    # remain two entries, including those kept in unassigned readable source.
    selected_atoms = {s["source_atom"] for piece in visible for s in _spans(piece)}
    formulas, seen_formulas = [], set()
    for block in content.get("blocks") or []:
        for span in block.get("spans") or []:
            atom = span["source_atom"]
            if "latex" not in span or atom not in selected_atoms or atom in seen_formulas:
                continue
            formulas.append(span["latex"])
            seen_formulas.add(atom)
            if block["part_id"] not in source_refs["formulas"]:
                source_refs["formulas"].append(block["part_id"])

    unassigned_content = [{"part_id": p["block"]["part_id"], "block_id": p["block"]["block_id"],
                           "role": p["block"]["role"], "markdown": _text(p),
                           "source_atoms": [s["source_atom"] for s in _spans(p)]}
                          for p in unassigned if _text(p).strip()]
    figure_atoms, atom_order = {}, {}
    for item in content.get("figure_sources") or []:
        atom = item["source_atom"]
        atom_order.setdefault(atom, len(atom_order))
        figure_atoms.setdefault(item["figure_id"], set()).add(atom)
    hidden_atoms = {atom for figure_id in hidden_figures for atom in figure_atoms.get(figure_id, ())}
    # Prefer the figure actually reached from the source text when several
    # confirmed crops alias one occurrence. Equal bytes from distinct occurrences
    # remain separate; neither asset order nor image count decides option labels.
    ordered_assets = sorted(assets, key=lambda a: (
        min((atom_order[atom] for atom in figure_atoms.get(a["figure_id"], ())), default=len(atom_order)),
        not bool(figure_targets.get(a["figure_id"])),
    ))
    refs, unassigned_figures, deduplicated_figures = [], [], []
    represented_figures = {}
    parts = {p["part_id"]: p for p in bundle["parts"]}
    for asset in ordered_assets:
        figure_id, part = asset["figure_id"], parts[asset["source_part_id"]]
        rows, covered = _asset_rows(bundle, asset, content)
        source_identity = frozenset(figure_atoms.get(figure_id, ()))
        if student and (figure_id in hidden_figures or bool(source_identity & hidden_atoms)
                        or part["role"] in {"answer", "solution"} or any(r["role"] in {"answer", "solution"} for r in rows)):
            continue
        if not covered:
            # A retained crop may enclose a figure whose block was not selected
            # for this question. Keep it in source materials, not candidate fields.
            unassigned_figures.append({"figure_id": figure_id, "source_part_id": part["part_id"], "reason": "source_block_unverified"})
            problems.append("figure_binding_unresolved")
            continue
        targets = figure_targets.get(figure_id) or set()
        if any(issue.get("code") == "REUSE_OWNER_CONFLICT" and issue.get("part_id") == part["part_id"]
               and (not issue.get("block_id") or not asset.get("block_ids") or issue["block_id"] in asset["block_ids"])
               for issue in content.get("issues") or []):
            # A controlled crop can still contain contested source content. The
            # source preview stays available, but do not reintroduce a rejected
            # image through the generic unbound-asset fallback below.
            unassigned_figures.append({"figure_id": figure_id, "source_part_id": part["part_id"], "reason": "source_owner_conflict"})
            problems.append("figure_binding_unresolved")
            continue
        if rows:
            from app.services.imports.mineru_reuse_content import contains
            allowed_shared = {ref["material_key"] for ref in bundle.get("shared_material_refs") or [] if part["part_id"] in ref["part_ids"]}
            bad_owner = any(
                not (r["owner_type"] == "question" and r["owner_key"] == bundle["question_key"] and part["role"] != "shared")
                and not (r["owner_type"] == "shared_material" and r["owner_key"] in allowed_shared and part["role"] == "shared")
                for r in rows
            )
            # An asset itself, not only its inner OCR span, must fit the final
            # block selection. A wider retained crop is not permission to expose it.
            if bad_owner or any("selection_rect" in r and not contains(r["selection_rect"], asset.get("rect")) for r in rows):
                unassigned_figures.append({"figure_id": figure_id, "source_part_id": part["part_id"], "reason": "outside_effective_selection"})
                problems.append("figure_binding_unresolved")
                continue
        source_roles = {"solution" if r["role"] in {"answer", "solution"} else "stem" for r in rows}
        if len(source_roles) > 1:
            unassigned_figures.append({"figure_id": figure_id, "source_part_id": part["part_id"], "reason": "source_role_conflict"})
            problems.append("figure_binding_unresolved")
            continue
        if source_identity and source_identity in represented_figures:
            deduplicated_figures.append({"figure_id": figure_id, "kept_figure_id": represented_figures[source_identity],
                                         "source_atoms": sorted(source_identity)})
            continue
        default_role = next(iter(source_roles)) if len(source_roles) == 1 else "solution" if part["role"] in {"answer", "solution"} else "stem"
        role, label = next(iter(targets)) if len(targets) == 1 else (default_role, None)
        if len(targets) != 1:
            unassigned_figures.append({"figure_id": figure_id, "source_part_id": part["part_id"], "reason": "field_or_label_unresolved"})
            problems.append("figure_binding_unresolved")
            if len({target[0] for target in targets}) > 1:
                # One source image contains conflicting fields. Keep its asset in
                # confirmed materials instead of displaying answers in the stem.
                continue
        refs.append({"figure_id": figure_id, "source_part_id": part["part_id"], "role": role,
                     **({"option_label": label} if label else {})})
        if source_identity:
            represented_figures[source_identity] = figure_id

    stem = _join(fields["stem_markdown"], omit_images=True).strip()
    if not stem:
        stem = "（题干见确认配图）" if any(ref["role"] == "stem" and not ref.get("option_label") for ref in refs) else "（题干未识别）"
        problems.append("missing_stem")
    review_note = ""
    if unassigned_content:
        # The existing review UI displays reuse.reason. Expose readable source
        # there as well as evidence; do not misclassify known options into stem,
        # invent a label, or hide already recovered text behind a placeholder.
        review_note = "以下原文未能可靠分入字段，请对照确认裁片人工处理：\n" + "\n\n".join(
            f"[{p['role']} · {p['part_id']} / {p['block_id']}]\n{p['markdown']}" for p in unassigned_content
        )
    return {
        "stem_markdown": stem,
        "options": [{"label": label, "text": _join(pieces, omit_images=True).strip()} for label, pieces in choices.items()],
        "answer": _join(fields["answer"], omit_images=True).strip(),
        "solution": _join(fields["solution"], omit_images=True).strip(),
        "notes_text": _join(fields["notes_text"], omit_images=True).strip(),
        "formulas": formulas, "figure_refs": refs, "source_refs": source_refs,
        "problems": list(dict.fromkeys(problems)),
        "assembly": {"version": BLOCK_FIELDS_VERSION, "method": "deterministic_block_roles", "model_calls": 0,
                     "field_sources": mappings, "notes_source_refs": notes_source_refs, "unassigned_content": unassigned_content,
                     "figure_sources": content.get("figure_sources") or [], "deduplicated_figures": deduplicated_figures,
                     "unassigned_figures": unassigned_figures, "review_note": review_note, "issues": content.get("issues") or []},
    }


def assembled_source_states(bundle, assembly, source_refs):
    """解析明确跨字段边界的来源状态，不改写原材料的粗片段状态。"""
    states = {field: bundle.get(f"{field}_state") for field in ("answer", "solution")}
    if (bundle.get("block_role_version") != BLOCK_FIELDS_VERSION or not isinstance(assembly, dict)
            or assembly.get("version") != BLOCK_FIELDS_VERSION
            or assembly.get("method") != "deterministic_block_roles" or not isinstance(source_refs, dict)):
        return states
    mappings = assembly.get("field_sources")
    if not isinstance(mappings, list) or not all(isinstance(row, dict) for row in mappings):
        return states
    parts = {p["part_id"]: p for p in bundle.get("parts") or []}
    roles = {(r["part_id"], r["block_id"]): r for r in bundle.get("block_roles") or []}
    for field in states:
        opposite = "solution" if field == "answer" else "answer"
        # not_selected is an explicit exclusion, never a coarse-label inference.
        if states[field] != "source_absent" or bundle.get(f"{opposite}_state") != "selected":
            continue
        rows = [row for row in mappings if row.get("field") == field]
        refs = source_refs.get(field)
        if not rows or not isinstance(refs, list) or not refs or not all(isinstance(ref, str) for ref in refs):
            continue
        selected = set()
        for row in rows:
            part_id, block_id = row.get("part_id"), row.get("block_id")
            if not isinstance(part_id, str) or not isinstance(block_id, str):
                break
            part, role = parts.get(part_id, {}), roles.get((part_id, block_id), {})
            atoms = row.get("source_atoms")
            if (part.get("role") != opposite or block_id not in (part.get("block_ids") or [])
                    or role.get("role") != opposite or role.get("owner_type") != "question"
                    or role.get("owner_key") != bundle.get("question_key")
                    or not isinstance(atoms, list) or not atoms or not all(isinstance(atom, str) and atom for atom in atoms)
                    or type(row.get("start")) is not int or type(row.get("end")) is not int
                    or not 0 <= row["start"] < row["end"]):
                break
            selected.add(part_id)
        else:
            if selected == set(refs):
                states[field] = "selected"
    return states
