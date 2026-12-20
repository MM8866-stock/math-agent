"""确认块角色的确定性字段组装。只移动原文片段，不解题、不补文、不调用模型。"""
from __future__ import annotations

import math
import re

from app.services.imports.english_recognition import (
    ENGLISH_SUBJECT,
    GROUP_OR_NON_TOP_OPTION_KINDS,
    bundle_english_meta,
)
from app.services.imports.physics_recognition import (
    GROUP_OR_NON_TOP_OPTION_PHYSICS_KINDS,
    PHYSICS_SUBJECT,
    bundle_physics_meta,
)
from app.services.imports.layout_text_semantics import PROTECTED_MARKDOWN
from app.services.imports.option_prefixes import (
    OPTION_MARKER_PATTERN, PREFIX_PROBLEM, leading_markers, prefix_conflicts, source_body_markers,
)
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION

_STEM_ROLES = {"question_start", "question_body", "subquestion", "material"}
_OPTION = re.compile(r"(?<!\S)" + OPTION_MARKER_PATTERN)
_EXTENDED_OPTION = re.compile(
    r"(?<!\S)(?:[([（]\s*([I-Z])\s*[)）]|[([（]?\b([I-Z])\s*[.．、)）])"
)
_BOUNDARY = re.compile(r"【(答案|解析|解答|备注|标注)】")


def _mask(block):
    text = block["markdown"]
    chars = list(text)
    ranges = [(m.start(), m.end()) for m in PROTECTED_MARKDOWN.finditer(text)]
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


def _is_graphic_block(block):
    return "graphic_field" in block or block.get("role") in {"figure", "table"}


def _segments(content, *, explicit_graphics=False):
    segments = []
    answer_continuation = False
    notes_continuation = None
    for block in content.get("blocks") or []:
        if explicit_graphics and _is_graphic_block(block):
            # 图片字段只由封存绑定决定，不消费标题、邻接或前块的延续状态。
            continue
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


def _mixed_option_segments(segments, problems, *, allow_extended_bank_guard=False):
    """MinerU 可把题面和整组选项合为一块；仅按连续显式标签切原字符范围。"""
    candidates, labels = {}, []
    has_extended_bank_label = False
    for index, (field, piece) in enumerate(segments):
        block = piece["block"]
        mixed = field == "stem_markdown" and block["role"] in {"question_start", "question_body"} and not block.get("role_locked")
        if field != "options" and not mixed:
            continue
        masked_slice = _mask(block)[piece["start"]:piece["end"]]
        markers = list(_OPTION.finditer(masked_slice))
        labels.extend(marker.group(1) or marker.group(2) for marker in markers)
        if allow_extended_bank_guard and _EXTENDED_OPTION.search(masked_slice):
            has_extended_bank_label = True
        if mixed and markers:
            candidates[index] = markers[0].start() + piece["start"]
    if not candidates:
        return segments
    if has_extended_bank_label:
        # 英语共享词库（如 A—K）含超出 H 的标签，必须保留在题干原文，严禁按顶层 A—H 拆分截断。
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
    return all(_adjacent_rects(a, span["rect"]) for span in graphic_spans)


def _adjacent_rects(a, b):
    """旧通道与补充通道共用同一方向、距离和重叠阈值。"""
    height, width = a[3] - a[1], a[2] - a[0]
    if height <= 0 or width <= 0 or b[3] <= b[1] or b[2] <= b[0]:
        return False
    overlap_y = min(a[3], b[3]) - max(a[1], b[1])
    overlap_x = min(a[2], b[2]) - max(a[0], b[0])
    beside = overlap_y >= min(height, b[3] - b[1]) / 2 and -height / 4 <= b[0] - a[2] <= 2 * height
    below = overlap_x >= min(width, b[2] - b[0]) / 2 and -height / 4 <= b[1] - a[3] <= 2 * height
    return beside or below


def _graphic_option_segments(segments, problems, *, unresolved=None):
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
                if unresolved is not None:
                    unresolved.append(piece)
            anchor = None
        else:
            anchor = None
        result.append((field, piece))
    return result


def _split_options(stream, problems, unassigned, *, forbid_extended_bank=False):
    text = _join(stream)
    masked = "\n".join(_mask(p["block"])[p["start"]:p["end"]] for p in stream)
    markers = list(_OPTION.finditer(masked))
    labels = [m.group(1) or m.group(2) for m in markers]
    if not stream:
        return {}, {}
    if not markers or labels != sorted(set(labels)) or (forbid_extended_bank and _EXTENDED_OPTION.search(masked)):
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
        problems.append(PREFIX_PROBLEM)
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


def _binding_rect(rect):
    return (isinstance(rect, (list, tuple)) and len(rect) == 4
            and all(type(x) in {int, float} and 0 <= x <= 1000 and math.isfinite(x) for x in rect)
            and rect[0] < rect[2] and rect[1] < rect[3])


def _solution_graphic_segments(bundle, content, segments, *, bound_pieces=()):
    """只认同源连续三段、同栏几何双边夹住的解析图；不沿裁片列表继承字段。"""
    if (bundle.get("block_role_version") != BLOCK_FIELDS_VERSION or content.get("version") != BLOCK_FIELDS_VERSION
            or not bundle.get("bundle_hash") or content.get("bundle_hash") != bundle["bundle_hash"]
            or content.get("issues")):
        return segments
    from app.services.imports.mineru_reuse_content import contains

    blocks, parts_list, rows = content.get("blocks") or [], bundle.get("parts") or [], bundle.get("block_roles") or []
    parts = {p["part_id"]: p for p in parts_list}
    sealed = {(r["part_id"], r["block_id"]): r for r in rows}
    expected = {(p["part_id"], key) for p in parts_list for key in p.get("block_ids") or []}
    if (not rows or len(parts) != len(parts_list) or len(sealed) != len(rows)
            or set(sealed) != expected or {(b["part_id"], b["block_id"]) for b in blocks} != expected
            or len(blocks) != len(expected)):
        return segments
    # 只接受提取器已核验的完整本题来源；坏证据不能被滤掉后制造一个假边界。
    source = re.compile(r"pdf_info\[(\d+)\]\.para_blocks\[(\d+)\](?:\.blocks\[\d+\])*"
                        r"\.lines\[\d+\]\.spans\[\d+\](?:\.rows\[\d+\])?")
    nodes, atoms, locators = {}, set(), set()
    for block in blocks:
        part, row = parts[block["part_id"]], sealed[(block["part_id"], block["block_id"])]
        spans = block.get("spans") or []
        if (block.get("role") not in _STEM_ROLES | {"option", "answer", "solution", "figure", "table"}
                or part.get("role") not in {"question", "continuation", "answer", "solution", "figure", "table"}
                or row.get("owner_type") != "question" or row.get("owner_key") != bundle.get("question_key")
                or any(block.get(key) != row.get(key) for key in
                       ("role", "owner_type", "owner_key", "role_locked", "selection_rect"))
                or block.get("part_role") != part["role"] or block.get("page_no") != part.get("page_no")
                or type(part.get("page_no")) is not int or part["page_no"] < 1
                or not _binding_rect(part.get("rect")) or not spans
                or "selection_rect" in row and not _binding_rect(row["selection_rect"])):
            return segments
        origins = set()
        for span in spans:
            locator, atom = span.get("source_locator"), span.get("source_atom")
            match = source.fullmatch(locator) if isinstance(locator, str) else None
            if (not match or int(match[1]) + 1 != part["page_no"]
                    or not isinstance(atom, str) or not atom or atom in atoms or locator in locators
                    or not _binding_rect(span.get("rect")) or not contains(part["rect"], span["rect"])
                    or "selection_rect" in row and not contains(row["selection_rect"], span["rect"])):
                return segments
            atoms.add(atom)
            locators.add(locator)
            origins.add((part["page_no"], int(match[2])))
        if len(origins) != 1:
            return segments
        rect = [min(s["rect"][0] for s in spans), min(s["rect"][1] for s in spans),
                max(s["rect"][2] for s in spans), max(s["rect"][3] for s in spans)]
        local = _segments({"blocks": [block]})
        solution = (block["role"] not in {"figure", "table"} and bool(local)
                    and all(field == "solution" for field, _ in local))
        nodes.setdefault(next(iter(origins)), []).append((block, rect, solution))

    confirmed = set()
    for (page, ordinal), group in nodes.items():
        before, after = nodes.get((page, ordinal - 1), []), nodes.get((page, ordinal + 1), [])
        if len(group) != 1 or len(before) != 1 or len(after) != 1:
            continue
        block, rect, _ = group[0]
        if (block["role"] not in {"figure", "table"} or block.get("role_locked")
                or block["part_role"] in {"answer", "solution"} or _mask(block).strip()
                or any(not s.get("figure_id") and s.get("type") != "table" for s in block["spans"])
                or not before[0][2] or not after[0][2]):
            continue
        a, b = before[0][1], after[0][1]
        # 同时满足源段序和几何，不跨栏、页或题；仅吸收既有坐标舍入容差。
        if (a[3] <= rect[1] + .03 and rect[3] <= b[1] + .03
                and max(a[0], b[0]) <= rect[0] + .03 and rect[2] <= min(a[2], b[2]) + .03):
            confirmed.add(id(block))
    # 此处只改无自带语义的完整图段；列表前一块遗留的备注状态也不能覆盖页源证据。
    return [("solution" if id(piece["block"]) in confirmed and field != "options" and id(piece) not in bound_pieces
             else field, piece) for field, piece in segments]


def _cross_part_graphic_bindings(bundle, content, segments, choices, anchors):
    """只补已验证、跨片、双向唯一的纯图关系；不改变原文选项流。"""
    if (not anchors or not bundle.get("block_roles") or not content.get("figure_sources")
            or content.get("issues")
            or any(field is None or piece["block"].get("part_role") == "shared"
                   for field, piece in segments)):
        return []
    from app.services.imports.mineru_reuse_content import contains

    parts = {p["part_id"]: p for p in bundle.get("parts") or []}
    sealed = {}
    for row in bundle.get("block_roles") or []:
        sealed.setdefault((row["part_id"], row["block_id"]), []).append(row)
    issues = content.get("issues") or []

    def verified_row(row, part):
        matches = sealed.get((part["part_id"], row["block_id"]), [])
        if (len(matches) != 1 or row["block_id"] not in (part.get("block_ids") or [])
                or part.get("role") not in {"question", "continuation", "figure", "table"}
                or not _binding_rect(part.get("rect")) or type(part.get("page_no")) is not int
                or part["page_no"] < 1):
            return False
        confirmed = matches[0]
        if (any(row.get(key) != confirmed.get(key) for key in ("role", "owner_type", "owner_key"))
                or confirmed.get("owner_type") != "question" or confirmed.get("owner_key") != bundle.get("question_key")
                or confirmed.get("role") not in _STEM_ROLES | {"option", "figure", "table"}
                or any(issue.get("part_id") == part["part_id"]
                       and (not issue.get("block_id") or issue["block_id"] == row["block_id"]) for issue in issues)):
            return False
        return "selection_rect" not in confirmed or _binding_rect(confirmed["selection_rect"])

    def verified_span(span, part, row):
        locator = span.get("source_locator")
        source_page = re.match(r"^pdf_info\[(\d+)\]\.", locator) if isinstance(locator, str) else None
        bounds = [part["rect"], *([row["selection_rect"]] if "selection_rect" in row else [])]
        return (isinstance(span.get("source_atom"), str) and bool(span["source_atom"])
                and source_page is not None and int(source_page.group(1)) + 1 == part["page_no"]
                and _binding_rect(span.get("rect")) and all(contains(bound, span["rect"]) for bound in bounds))

    labels, independent = {}, set()
    for label, pieces in anchors.items():
        if len(pieces) != 1:
            return []
        piece = pieces[0]
        block, spans = piece["block"], _spans(piece)
        part = parts.get(block["part_id"])
        if (not part or block.get("page_no") != part.get("page_no") or not verified_row(block, part)
                or not spans or any(s.get("figure_id") for s in spans)):
            return []
        row = sealed[(part["part_id"], block["block_id"])][0]
        if not all(verified_span(s, part, row) for s in spans):
            return []
        labels[label] = piece
        if block["role"] == "option" and _OPTION.fullmatch(block["markdown"].strip()):
            independent.add(label)
    if not independent:
        return []

    source_spans, source_parts = {}, {}
    assets = bundle.get("figure_assets") or []
    asset_parts = {asset["figure_id"]: asset["source_part_id"] for asset in assets}
    asset_ids = set(asset_parts)
    if len(asset_ids) != len(assets):
        return []
    for field, piece in segments:
        for span in _spans(piece):
            if span.get("figure_id") and (span["figure_id"] not in asset_ids or field not in {"stem_markdown", "options"}):
                return []
    for block in content.get("blocks") or []:
        for span in block.get("spans") or []:
            source_spans.setdefault(span["source_atom"], []).append((span, block))
    figure_atoms = {}
    for item in content.get("figure_sources") or []:
        figure_atoms.setdefault(item["figure_id"], set()).add(item["source_atom"])
        source_parts.setdefault(item["figure_id"], []).append(item)
    claimed = {}
    for label, pieces in choices.items():
        for piece in pieces:
            for span in _spans(piece):
                ids = [span["figure_id"]] if span.get("figure_id") else []
                if span.get("type") == "table":
                    ids += [a["figure_id"] for a in assets if a["source_part_id"] == piece["block"]["part_id"]
                            and piece["block"]["block_id"] in (a.get("block_ids") or [])]
                for figure_id in ids:
                    claimed.setdefault(figure_id, set()).add(label)

    figures = {}
    for asset in bundle.get("figure_assets") or []:
        figure_id = asset["figure_id"]
        atoms = frozenset(figure_atoms.get(figure_id, ()))
        part = parts.get(asset["source_part_id"])
        rows, covered = _asset_rows(bundle, asset, content)
        path = asset.get("path")
        valid = (bool(atoms) and part is not None and covered and bool(rows)
                 and _binding_rect(asset.get("rect")) and bool(asset.get("artifact_id")) and bool(asset.get("sha256"))
                 and isinstance(path, str) and path.startswith("/api/v1/") and not any(x in path for x in ("..", "\\", "://"))
                 and ("page_no" not in asset or asset["page_no"] == part["page_no"]))
        rects = []
        if valid:
            valid = all(verified_row(row, part) and contains(part["rect"], asset["rect"])
                        and ("selection_rect" not in row or contains(row["selection_rect"], asset["rect"])) for row in rows)
        if valid:
            row_keys = {row["block_id"] for row in rows}
            valid = all(item["part_id"] == part["part_id"] and item["block_id"] in row_keys
                        for item in source_parts[figure_id])
        if valid:
            for atom in atoms:
                occurrences = source_spans.get(atom, [])
                if len(occurrences) != 1:
                    valid = False
                    break
                for span, block in occurrences:
                    source_part = parts.get(block["part_id"])
                    if (not source_part or not verified_row(block, source_part) or block.get("page_no") != part["page_no"]
                            or not verified_span(span, source_part, sealed[(block["part_id"], block["block_id"])][0])
                            or not contains(asset["rect"], span["rect"])):
                        valid = False
                        break
                    rects.append(span["rect"])
        if not valid:
            # 不把证据不足的竞争源过滤成“唯一”；仅关闭补充通道，旧结果不变。
            return []
        node = figures.setdefault(atoms, {"ids": set(), "page_no": part["page_no"], "rects": [], "claimed": set()})
        node["ids"].add(figure_id)
        node["rects"].extend(rects)
        node["claimed"].update(claimed.get(figure_id, ()))

    if any(left != right and left & right for left in figures for right in figures):
        return []
    # 不能先滤掉已绑定或同片候选再判唯一；原有明确关系也作为冲突边。
    label_edges = {label: set() for label in labels}
    figure_edges = {identity: set() for identity in figures}
    for label, piece in labels.items():
        a = _spans(piece)[-1]["rect"]
        for identity, node in figures.items():
            if (label in node["claimed"] or node["page_no"] == piece["block"]["page_no"]
                    and all(_adjacent_rects(a, rect) for rect in node["rects"])):
                label_edges[label].add(identity)
                figure_edges[identity].add(label)

    result = []
    for field, piece in segments:
        block, spans = piece["block"], _spans(piece)
        ids = {s["figure_id"] for s in spans if s.get("figure_id")}
        if (field != "stem_markdown" or block["role"] != "figure" or len(ids) != 1
                or not spans or any(not s.get("figure_id") for s in spans) or _text(piece, omit_images=True).strip()):
            continue
        figure_id = next(iter(ids))
        identity = frozenset(figure_atoms.get(figure_id, ()))
        node = figures.get(identity)
        if (not node or node["claimed"] or len(figure_edges[identity]) != 1
                or asset_parts.get(figure_id) != block["part_id"]
                or {s["source_atom"] for s in spans} != identity):
            continue
        label = next(iter(figure_edges[identity]))
        if (label not in independent or len(label_edges[label]) != 1 or labels[label]["block"]["part_id"] == block["part_id"]
                or _join(choices[label], omit_images=True).strip()
                or any(s.get("figure_id") or s.get("type") == "table" for p in choices[label] for s in _spans(p))):
            continue
        # 只移动完整、单一纯图源块；相同源的别名仍交给原有 source_atoms 去重。
        if (piece["start"] == 0 and piece["end"] == len(block["markdown"])
                and verified_row(block, parts[block["part_id"]]) and figure_id in node["ids"]):
            result.append((label, piece))
    return result


def _explicit_graphic_segments(bundle, content):
    """直接消费绑定，仅校验身份、源与有效选择；坐标从不决定所属字段。"""
    from app.services.imports.explicit_graphic_semantics import graphic_binding
    from app.services.imports.mineru_reuse_content import contains

    parts = {p["part_id"]: p for p in bundle.get("parts") or []}
    sealed = {}
    for row in bundle.get("block_roles") or []:
        sealed.setdefault((row["part_id"], row["block_id"]), []).append(row)
    result = []
    for block in content.get("blocks") or []:
        if not _is_graphic_block(block):
            continue
        piece = _slice(block)
        rows = sealed.get((block["part_id"], block["block_id"]), [])
        part = parts.get(block["part_id"])
        row = rows[0] if len(rows) == 1 else {}
        binding = graphic_binding(row)
        spans = _spans(piece)
        source_atoms = {span.get("source_atom") for span in spans}
        alias_rows = [match for item in content.get("figure_sources") or [] if item["source_atom"] in source_atoms
                      for match in sealed.get((item["part_id"], item["block_id"]), [])]
        piece["source_solution"] = (block.get("part_role") in {"answer", "solution"}
                                    or any(r.get("role") in {"answer", "solution"} or r.get("graphic_field") == "solution"
                                           for r in [row, *alias_rows]))
        allowed_shared = {r["material_key"] for r in bundle.get("shared_material_refs") or []
                          if block["part_id"] in r["part_ids"]}
        owner_valid = (row.get("owner_type") == "question" and row.get("owner_key") == bundle.get("question_key")
                       and part is not None and part.get("role") != "shared") or (
                           row.get("owner_type") == "shared_material" and row.get("owner_key") in allowed_shared
                           and part is not None and part.get("role") == "shared")
        valid = (binding is not None and part is not None and owner_valid and spans
                 and block["block_id"] in (part.get("block_ids") or [])
                 and all(block.get(key) == row.get(key) for key in (
                     "role", "owner_type", "owner_key", "role_locked", "selection_rect", "graphic_field", "option_label"))
                 and block.get("page_no") == part.get("page_no") and block.get("part_role") == part.get("role")
                 and _binding_rect(part.get("rect"))
                 and ("selection_rect" not in row or _binding_rect(row["selection_rect"]))
                 and not any(issue.get("part_id") == block["part_id"]
                             and (not issue.get("block_id") or issue["block_id"] == block["block_id"])
                             for issue in content.get("issues") or []))
        if valid:
            aliases = [sealed.get((item["part_id"], item["block_id"]), [])
                       for item in content.get("figure_sources") or [] if item["source_atom"] in source_atoms]
            valid = all(len(matches) == 1 and graphic_binding(matches[0]) == binding
                        and all(matches[0].get(k) == row.get(k) for k in ("role", "owner_type", "owner_key"))
                        for matches in aliases)
        if valid:
            for span in spans:
                locator = span.get("source_locator")
                page = re.match(r"^pdf_info\[(\d+)\]\.", locator) if isinstance(locator, str) else None
                if (not isinstance(span.get("source_atom"), str) or not span["source_atom"]
                        or not page or int(page[1]) + 1 != part["page_no"] or not _binding_rect(span.get("rect"))
                        or not contains(part["rect"], span["rect"])
                        or "selection_rect" in row and not contains(row["selection_rect"], span["rect"])):
                    valid = False
                    break
        field, label = binding if valid else (None, None)
        piece["graphic_binding"] = binding if valid else None
        result.append(({"stem": "stem_markdown", "option": "options", "solution": "solution"}.get(field), piece))
    return result


def _explicit_asset_binding(bundle, content, asset, rows, covered, source_identity):
    from app.services.imports.explicit_graphic_semantics import graphic_binding

    if not covered or not rows:
        return None
    bindings = [graphic_binding(row) for row in rows]
    sealed = {(r["part_id"], r["block_id"]): r for r in bundle.get("block_roles") or []}
    # 全部同源别名共同约束关系；不能先去重后让第一个资产的标签胜出。
    for item in content.get("figure_sources") or []:
        if item["source_atom"] in source_identity:
            bindings.append(graphic_binding(sealed.get((item["part_id"], item["block_id"]), {})))
    return bindings[0] if bindings[0] is not None and all(b == bindings[0] for b in bindings) else None


def _explicit_text_segments(bundle, content, problems, *, skip):
    """v6 直接消费封存原文绑定；失配保留未分配原文，不回退关键词/正则猜测。"""
    from app.services.imports.layout_text_semantics import segment_ranges

    sealed = {(r["part_id"], r["block_id"]): r for r in bundle.get("block_roles") or []}
    result, choices, anchors = [], {}, {}
    for block in content.get("blocks") or []:
        if _is_graphic_block(block):
            continue
        row = sealed.get((block["part_id"], block["block_id"]))
        segments = block.get("text_segments")
        valid = (row is not None and all(block.get(k) == row.get(k) for k in (
            "role", "owner_type", "owner_key", "role_locked", "selection_rect", "text_segments", "label_schema_version"
        )) and segments is not None and not any(
            i.get("part_id") == block["part_id"] and (not i.get("block_id") or i["block_id"] == block["block_id"])
            for i in content.get("issues") or []
        ))
        try:
            ranges = segment_ranges(block["markdown"], segments) if valid else None
        except ValueError:
            ranges = None
        if ranges is None:
            result.append((None, _slice(block)))
            problems.append("text_binding_unresolved")
            continue
        for index, (segment, start, end) in enumerate(ranges):
            if (block["part_id"], block["block_id"], index) in skip:
                continue
            field = {"stem": "stem_markdown", "option": "options", "notes": "notes_text"}.get(segment["field"], segment["field"])
            field = None if field == "unknown" else field
            prefix_end = start + len(segment.get("source_prefix", ""))
            piece = _slice(block, prefix_end, end)
            piece["source_solution"] = block.get("part_role") in {"answer", "solution"}
            if field == "notes_text":
                piece["notes_role"] = segment["notes_role"]
            if field == "options":
                label = segment["option_label"]
                if label not in choices and prefix_end > start and leading_markers(_text(piece)):
                    # 同一首片中序号后仍像序号：保留原文，交图文审核确认。
                    problems.append(PREFIX_PROBLEM)
                choices.setdefault(label, []).append(piece)
                anchors.setdefault(label, [])
                if prefix_end > start:
                    anchors[label].append(_slice(block, start, prefix_end))
            result.append((field, piece))
    return result, choices, anchors


def assemble_fields(bundle: dict, content: dict, *, source_edition=None, subject: str | None = None) -> dict:
    from app.services.imports.explicit_graphic_semantics import GRAPHIC_SEMANTICS_VERSION, graphic_channel

    english_meta = bundle_english_meta(bundle)
    physics_meta = bundle_physics_meta(bundle)
    is_english = subject == ENGLISH_SUBJECT or english_meta is not None
    is_physics = subject == PHYSICS_SUBJECT or physics_meta is not None
    english_kind = english_meta.get("english_question_kind") if english_meta else None
    physics_kind = physics_meta.get("physics_question_kind") if physics_meta else None
    non_top_option_group = (
        (is_english and english_kind in GROUP_OR_NON_TOP_OPTION_KINDS)
        or (is_physics and physics_kind in GROUP_OR_NON_TOP_OPTION_PHYSICS_KINDS)
    )

    explicit = graphic_channel(bundle, content)
    fields = {key: [] for key in ("stem_markdown", "answer", "solution", "notes_text")}
    unassigned, problems = [], []
    if english_meta:
        problems.extend(english_meta.get("english_problems") or [])
    if physics_meta:
        problems.extend(physics_meta.get("physics_problems") or [])
    mappings, figure_targets, hidden_figures = [], {}, set()
    student = source_edition == "student"
    graphic_problems, unresolved_graphics = [], []
    from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6, TEXT_SEMANTICS_VERSION
    text_explicit = any(r.get("label_schema_version") == LABEL_SCHEMA_VERSION_V6 for r in bundle.get("block_roles") or [])
    option_problems, option_unassigned = [], []
    reprints = []
    if text_explicit:
        from app.services.imports.reprint_review import assembly_decisions
        reprints, skip = assembly_decisions(bundle, content, student=student)
        segments, choices, anchors = _explicit_text_segments(bundle, content, problems, skip=skip)
    elif non_top_option_group:
        # 英语题组/填空/主观题（含共享词库 A—K 与多小题选项）整体保留在题干，严禁切入顶层 options。
        raw_segments = _segments(content, explicit_graphics=explicit)
        segments = []
        for seg_field, piece in raw_segments:
            if seg_field == "options":
                option_unassigned.append(piece)
                option_problems.append("option_labels_unresolved")
            else:
                segments.append((seg_field, piece))
        choices, anchors = {}, {}
    else:
        # 冻结 v4/v5 数据仍保留原行为；v6 绝不进入文字归属推断。
        mixed_kwargs = {"allow_extended_bank_guard": True} if is_english else {}
        segments = _mixed_option_segments(
            _segments(content, explicit_graphics=explicit),
            problems,
            **mixed_kwargs,
        )
        if not explicit:
            segments = _graphic_option_segments(segments, graphic_problems, unresolved=unresolved_graphics)
        option_stream = [piece for field, piece in segments if field == "options"]
        split_kwargs = {"forbid_extended_bank": True} if is_english else {}
        choices, anchors = _split_options(
            option_stream,
            option_problems,
            option_unassigned,
            **split_kwargs,
        )
    graphic_problem_offset = len(problems)
    problems.extend(graphic_problems)
    if explicit:
        graphics = _explicit_graphic_segments(bundle, content)
        direct_bindings = [(piece["graphic_binding"][1], piece) for field, piece in graphics if field == "options"]
        for label, piece in direct_bindings:
            choices.setdefault(label, []).append(piece)
            anchors.setdefault(label, [])
        choices = dict(sorted(choices.items()))
        labels = list(choices)
        if labels and labels != [chr(ord("A") + index) for index in range(len(labels))]:
            option_problems.append("option_labels_incomplete")
        segments.extend(graphics)
        bound_pieces = set()
    else:
        # 旧材料保留完整旧图语义；新 marker 绝不进入这三个猜测 helper。
        direct_bindings = _cross_part_graphic_bindings(bundle, content, segments, choices, anchors)
        bound_pieces = {id(piece) for _, piece in direct_bindings}
        segments = _solution_graphic_segments(bundle, content, segments, bound_pieces=bound_pieces)
    visible = []
    for issue in content.get("issues") or []:
        if issue.get("code") == "REUSE_STRUCTURE_IN_OWNER":
            problems.append("source_structure_conflict")
        else:
            problems.append("source_crop_incomplete" if issue.get("recrop") else "source_content_unavailable")
    for field, piece in segments:
        if student and (field in {"answer", "solution"} or field == "notes_text" and piece["notes_role"] == "solution"
                        or explicit and piece.get("source_solution")):
            hidden_figures.update(s["figure_id"] for s in _spans(piece) if s.get("figure_id"))
            if any(s.get("type") == "table" for s in _spans(piece)):
                hidden_figures.update(a["figure_id"] for a in bundle.get("figure_assets") or []
                                      if a["source_part_id"] == piece["block"]["part_id"]
                                      and piece["block"]["block_id"] in (a.get("block_ids") or []))
            continue
        visible.append(piece)
        if field == "options":
            continue
        if field is None:
            unassigned.append(piece)
            problems.append("block_role_unresolved")
            if explicit and _is_graphic_block(piece["block"]):
                problems.append("figure_binding_unresolved")
        else:
            fields[field].append(piece)
    if explicit and student:
        choices = {label: [piece for piece in pieces if not piece.get("source_solution")]
                   for label, pieces in choices.items()}
    problems.extend(option_problems)
    unassigned.extend(option_unassigned)
    if bound_pieces:
        fields["stem_markdown"] = [piece for piece in fields["stem_markdown"] if id(piece) not in bound_pieces]
        # 只消解本次确证图的旧邻接告警；后续资产安全检查仍可产生自己的门禁。
        problems[graphic_problem_offset:graphic_problem_offset + len(graphic_problems)] = [
            "figure_binding_unresolved" for piece in unresolved_graphics if id(piece) not in bound_pieces
        ]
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
                    if explicit and field == "unassigned":
                        continue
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
    if not explicit:
        for label, piece in direct_bindings:
            record([piece], "options", label)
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
    if explicit and student:
        # 即使同源去重未渲染该块，封存 solution 及其别名仍不可进入学生题面。
        for asset in assets:
            rows, _ = _asset_rows(bundle, asset, content)
            if any(r.get("graphic_field") == "solution" or r.get("role") in {"answer", "solution"} for r in rows):
                hidden_figures.add(asset["figure_id"])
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
        if any(issue.get("code") in {"REUSE_OWNER_CONFLICT", "REUSE_STRUCTURE_IN_OWNER"}
               and issue.get("part_id") == part["part_id"]
               and (not issue.get("block_id") or not asset.get("block_ids") or issue["block_id"] in asset["block_ids"])
               for issue in content.get("issues") or []):
            # A controlled crop can still contain contested source content. The
            # source preview stays available, but do not reintroduce a rejected
            # image through the generic unbound-asset fallback below.
            unassigned_figures.append({"figure_id": figure_id, "source_part_id": part["part_id"], "reason": "source_owner_conflict"})
            problems.append("figure_binding_unresolved")
            continue
        if explicit:
            from app.services.imports.mineru_reuse_content import contains
            path = asset.get("path")
            safe_asset = (source_identity and _binding_rect(asset.get("rect"))
                          and _binding_rect(part.get("rect")) and contains(part["rect"], asset["rect"])
                          and asset.get("artifact_id") and asset.get("sha256")
                          and isinstance(path, str) and path.startswith("/api/v1/")
                          and not any(x in path for x in ("..", "\\", "://"))
                          and ("page_no" not in asset or asset["page_no"] == part.get("page_no")))
            if not safe_asset:
                unassigned_figures.append({"figure_id": figure_id, "source_part_id": part["part_id"], "reason": "source_asset_unverified"})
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
        if explicit:
            binding = _explicit_asset_binding(bundle, content, asset, rows, covered, source_identity)
            expected = (("solution" if binding[0] == "solution" else "stem"), binding[1]) if binding else None
            targets = {target for source_id, atoms in figure_atoms.items() if source_identity & atoms
                       for target in figure_targets.get(source_id, ())}
            if expected is None or targets != {expected}:
                unassigned_figures.append({"figure_id": figure_id, "source_part_id": part["part_id"], "reason": "field_or_label_unresolved"})
                problems.append("figure_binding_unresolved")
                continue
            role, label = expected
        else:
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
        if source_identity and source_identity in represented_figures:
            deduplicated_figures.append({"figure_id": figure_id, "kept_figure_id": represented_figures[source_identity],
                                         "source_atoms": sorted(source_identity)})
            continue
        refs.append({"figure_id": figure_id, "source_part_id": part["part_id"], "role": role,
                     **({"option_label": label} if label else {})})
        if source_identity:
            represented_figures[source_identity] = figure_id

    # 复印判断不删除任何候选图片。仅向后续独立审核交付仍然拥有两个有效引用的配对。
    visible_ids = {ref["figure_id"] for ref in refs}
    for item in reprints:
        if item["kind"] == "figure" and item["status"] == "duplicate" and not {
            item["figure_id"], item["kept_figure_id"]
        } <= visible_ids:
            for key in list(item):
                if key.startswith("kept_"):
                    del item[key]
            item.update(status="uncertain", reason="无法同时核验两张候选图片")
        if item["status"] == "uncertain":
            problems.append("reprint_unresolved")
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
    options = [{"label": label, "text": _join(pieces, omit_images=True).strip()} for label, pieces in choices.items()]
    if text_explicit and prefix_conflicts(options, source_body_markers(bundle, student=student)):
        problems.append(PREFIX_PROBLEM)
    return {
        "stem_markdown": stem,
        "options": options,
        "answer": _join(fields["answer"], omit_images=True).strip(),
        "solution": _join(fields["solution"], omit_images=True).strip(),
        "notes_text": _join(fields["notes_text"], omit_images=True).strip(),
        "formulas": formulas, "figure_refs": refs, "source_refs": source_refs,
        "problems": list(dict.fromkeys(problems)),
        "assembly": {"version": BLOCK_FIELDS_VERSION, "method": "deterministic_block_roles", "model_calls": 0,
                     **({"text_semantics_version": TEXT_SEMANTICS_VERSION} if text_explicit else {}),
                     **({"graphic_semantics_version": GRAPHIC_SEMANTICS_VERSION, "bundle_hash": bundle["bundle_hash"]} if explicit else {}),
                     **({"reprint_review": reprints} if reprints else {}),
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
    from app.services.imports.explicit_graphic_semantics import GRAPHIC_SEMANTICS_VERSION, graphic_binding, graphic_channel

    if (graphic_channel(bundle) and assembly.get("graphic_semantics_version") == GRAPHIC_SEMANTICS_VERSION
            and assembly.get("bundle_hash") == bundle.get("bundle_hash")
            and states["solution"] in {"source_absent", "unknown"}):
        # 粗 figure part 不代表解析缺失；只提升有封存 solution 图及完整来源映射的状态。
        rows = [row for row in mappings if row.get("field") == "solution"]
        refs = source_refs.get("solution")
        verified, has_graphic = set(), False
        for row in rows:
            part_id, block_id = row.get("part_id"), row.get("block_id")
            role, part = roles.get((part_id, block_id), {}), parts.get(part_id, {})
            atoms = row.get("source_atoms")
            if (block_id not in (part.get("block_ids") or []) or role.get("owner_type") != "question"
                    or role.get("owner_key") != bundle.get("question_key")
                    or not isinstance(atoms, list) or not atoms or not all(isinstance(a, str) and a for a in atoms)
                    or type(row.get("start")) is not int or type(row.get("end")) is not int
                    or not 0 <= row["start"] < row["end"]):
                break
            verified.add(part_id)
            has_graphic = has_graphic or graphic_binding(role) == ("solution", None)
        else:
            if has_graphic and isinstance(refs, list) and verified == set(refs):
                states["solution"] = "selected"
    for field in states:
        opposite = "solution" if field == "answer" else "answer"
        # not_selected is an explicit exclusion, never a coarse-label inference.
        if states[field] != "source_absent":
            continue
        rows = [row for row in mappings if row.get("field") == field]
        refs = source_refs.get(field)
        if not rows or not isinstance(refs, list) or not refs or not all(isinstance(ref, str) for ref in refs):
            continue
        allow_opposite = bundle.get(f"{opposite}_state") == "selected"
        selected = set()
        for row in rows:
            part_id, block_id = row.get("part_id"), row.get("block_id")
            if not isinstance(part_id, str) or not isinstance(block_id, str):
                break
            part, role = parts.get(part_id, {}), roles.get((part_id, block_id), {})
            atoms = row.get("source_atoms")
            if (block_id not in (part.get("block_ids") or [])
                    or role.get("owner_type") != "question"
                    or role.get("owner_key") != bundle.get("question_key")
                    or not isinstance(atoms, list) or not atoms or not all(isinstance(atom, str) and atom for atom in atoms)
                    or type(row.get("start")) is not int or type(row.get("end")) is not int
                    or not 0 <= row["start"] < row["end"]):
                break
            in_opposite = allow_opposite and part.get("role") == opposite and role.get("role") == opposite
            # MinerU 常把短题的题干、答案、解析合在一个 question 块内；当有效块组装
            # 已从本题 question/continuation 块中按已验 source_atoms 切出答案或解析时，
            # 粗片段角色不应被误判为 source_absent 冲突。
            in_question_block = (
                part.get("role") in {"question", "continuation"}
                and role.get("role") in {"question_start", "question_body"}
            )
            if not (in_opposite or in_question_block):
                break
            selected.add(part_id)
        else:
            if selected == set(refs):
                states[field] = "selected"
    return states
