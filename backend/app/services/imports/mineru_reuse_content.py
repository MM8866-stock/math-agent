"""同源 MinerU 内容提取。只接受确认块/裁框，不用题号切 Markdown 或全卷搜索。"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re

from app.services.imports import mineru_layout_adapter as adapter
from app.services.imports.layout_labels import EXCLUDED_ONLY_ROLES, SHARED_MATERIAL_ROLES
from app.services.imports.stages.prepare_pdf import ImportStageError


class ReuseUnavailable(ImportStageError):
    def __init__(self, code: str, message: str, *, recrop: bool = False):
        super().__init__(code, message, retryable=False)
        self.recrop = recrop


def contains(outer, inner):
    # Only absorb coordinate rounding, never a text-line sized margin.
    return bool(inner) and all((inner[i] >= outer[i] - .03 if i < 2 else inner[i] <= outer[i] + .03) for i in range(4))


def overlaps(a, b):
    return bool(b) and min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _rows(html):
    return re.findall(r"<tr\b[^>]*>.*?</tr>", html or "", re.DOTALL | re.IGNORECASE)


def prepare_layout(layout: dict, pdf: bytes) -> dict:
    """使用归题的同一坐标适配；保留原合并表，但要求所有物理页片段均已选择。"""
    adapted = adapter.adapt_mineru_layout(layout, pdf)
    if not adapted.get("ok"):
        raise ReuseUnavailable("REUSE_LAYOUT_INVALID", "整卷版面无法可靠映射")
    by_id = {b["block_id"]: b for b in adapted["blocks"] if b.get("label_input")}
    pre = deepcopy(layout)
    for page in pre["pdf_info"]:
        page["para_blocks"] = page.get("preproc_blocks") or page["para_blocks"]
    physical = adapter.adapt_mineru_layout(pre, pdf)
    physical_by = {b["block_id"]: b for b in physical["blocks"] if b.get("label_input")}
    for key, block in by_id.items():
        table_spans = [s for s in block["content_spans"] if s.get("type") == "table"]
        if not table_spans:
            continue
        origin = physical_by.get(key)
        physical_html = "".join(s.get("html") or "" for s in (origin or {}).get("content_spans", []))
        merged_html = "".join(s.get("html") or "" for s in table_spans)
        if merged_html == physical_html:
            continue
        combined = _rows(physical_html)
        required = [key]
        # MinerU's own lines_deleted/cell_merge continuation; verify exact original
        # row identity instead of heuristically merging tables by nearby text.
        for page_idx in range(block["page_no"], len(layout["pdf_info"])):
            candidates = []
            for ordinal, raw in enumerate(layout["pdf_info"][page_idx]["para_blocks"]):
                for child_idx, child in enumerate(raw.get("blocks") or []):
                    if child.get("type") == "table_body" and child.get("lines_deleted") and "cell_merge" in child:
                        next_key = f"p{page_idx + 1}b{ordinal:04d}c{child_idx:02d}"
                        candidate = physical_by.get(next_key)
                        if candidate:
                            candidates.append((next_key, candidate))
            if len(candidates) != 1:
                break
            next_key, candidate = candidates[0]
            html = "".join(s.get("html") or "" for s in candidate.get("content_spans", []))
            combined.extend(_rows(html))
            required.append(next_key)
            if combined == _rows(merged_html):
                break
        if len(required) < 2 or not combined or combined != _rows(merged_html):
            block["reuse_unmapped"] = True
            continue
        block["required_block_ids"] = required
        for next_key in required[1:]:
            if next_key in by_id:
                by_id[next_key]["merged_into"] = key
    return {**adapted, "by_id": by_id}


def _selected(bundle, by_id):
    selected = {}
    for part in bundle["parts"]:
        ids = part.get("block_ids") or []
        if not ids:
            raise ReuseUnavailable("REUSE_BLOCK_MISSING", "确认片段没有原始块引用，需单题重解析")
        for key in ids:
            block = by_id.get(key)
            if not block:
                raise ReuseUnavailable("REUSE_BLOCK_MISSING", "确认块不在同源整卷版面中")
            if block["page_no"] != part["page_no"]:
                raise ReuseUnavailable("REUSE_PAGE_CONFLICT", "确认块与片段页码冲突")
            selected.setdefault(key, []).append(part)
    return selected


def _span_identity(span):
    source = span.get("source_locator")
    if not isinstance(source, str) or not source:
        raise ReuseUnavailable("REUSE_SPAN_UNMAPPED", "原始内容没有可靠来源位置")
    # 来源路径在适配器迁移/拆行前固定；内容、坐标、输出块和片段不参与身份。
    return hashlib.sha256(json.dumps(["mineru-source-span-v1", source], ensure_ascii=False).encode()).hexdigest()


def _source_keys(by_id):
    aliases = {}
    for key, block in by_id.items():
        for span in block.get("content_spans") or []:
            source = span.get("source_locator")
            if isinstance(source, str) and source:
                aliases.setdefault(source, set()).add(key)
    return aliases


def _check_ownership(part, rect, keys, selected, other_selected):
    # 检查所有源位置别名，不能在 seen 命中后跳过角色/跨题约束。
    for key in keys:
        for other_part in selected.get(key, []):
            if other_part["page_no"] == part["page_no"] and other_part["role"] != part["role"] and contains(other_part["rect"], rect):
                raise ReuseUnavailable("REUSE_OWNER_CONFLICT", "同一源内容的角色归属冲突")
        for other_part in other_selected.get(key, []):
            if other_part["page_no"] == part["page_no"] and overlaps(other_part["rect"], rect):
                if part["role"] != "shared" or other_part["role"] != "shared":
                    raise ReuseUnavailable("REUSE_OWNER_CONFLICT", "确认内容同时归属多题且未声明共享材料")


def extract_content(bundle: dict, prepared: dict, *, other_bundles=(), block_roles=None) -> dict:
    """旧快照保持片段原文；新快照显式携带已核验的本题有效细角色。"""
    from app.services.imports.explicit_graphic_semantics import graphic_channel

    graphic_channel(bundle)
    if block_roles is not None:
        return _extract_role_content(bundle, prepared, other_bundles, block_roles)
    if "block_role_version" in bundle:
        raise ReuseUnavailable("REUSE_LABEL_MISSING", "组装缺少核验后的有效块角色，请重新确认裁剪", recrop=True)
    return _extract_legacy_content(bundle, prepared, other_bundles=other_bundles)


def _extract_legacy_content(bundle: dict, prepared: dict, *, other_bundles=()) -> dict:
    """根据最终矩形逐 span 选择。整块部分入框时不能夹带框外 span。"""
    by_id = prepared["by_id"]
    selected = _selected(bundle, by_id)
    source_keys = _source_keys(by_id)
    other_selected = {}
    for other in other_bundles:
        if other["question_key"] != bundle["question_key"]:
            for other_part in other["parts"]:
                for key in other_part.get("block_ids") or []:
                    other_selected.setdefault(key, []).append(other_part)
    seen = set()
    claimed = []
    result_parts = []
    for part in bundle["parts"]:
        chunks = []
        matched = False
        for key in part.get("block_ids") or []:
            block = by_id[key]
            if block.get("reuse_unmapped"):
                raise ReuseUnavailable("REUSE_CONTENT_UNMAPPED", "原始块内容无法可靠对应确认材料")
            if block.get("merged_into"):
                if block["merged_into"] not in selected:
                    raise ReuseUnavailable("REUSE_TABLE_INCOMPLETE", "跨页表的前段未确认，请退回裁剪", recrop=True)
                if not contains(part["rect"], block["rect"]):
                    raise ReuseUnavailable("REUSE_TABLE_INCOMPLETE", "跨页表片段裁框不完整，请退回裁剪", recrop=True)
                _check_ownership(part, block["rect"], {key}, selected, other_selected)
                matched = True
                continue
            block_chunks = []
            required = block.get("required_block_ids") or []
            for required_id in required:
                physical = by_id.get(required_id)
                matching = [p for p in selected.get(required_id, []) if physical and p["role"] == part["role"] and contains(p["rect"], physical["rect"])]
                if not matching:
                    raise ReuseUnavailable("REUSE_TABLE_INCOMPLETE", "原合并表包含未选中或裁漏的跨页片段，请退回裁剪", recrop=True)
                # 续表的 para spans 可能已被 MinerU 删除，仍须检查物理页所有权。
                _check_ownership(matching[0], physical["rect"], {required_id}, selected, other_selected)
            spans = block.get("content_spans") or []
            if not spans:
                raise ReuseUnavailable("REUSE_CONTENT_MISSING", "确认块缺少原始内容，需单题重解析")
            for span in spans:
                rect = span.get("rect")
                if rect is None:
                    raise ReuseUnavailable("REUSE_SPAN_UNMAPPED", "原始内容没有可靠坐标")
                if not contains(part["rect"], rect):
                    if overlaps(part["rect"], rect):
                        raise ReuseUnavailable("REUSE_CROP_CUT", "裁框切断了源内容，请退回裁剪；重解析无法找回框外内容", recrop=True)
                    continue
                matched = True
                identity = _span_identity(span)
                _check_ownership(part, rect, source_keys[span["source_locator"]], selected, other_selected)
                if identity in seen:
                    continue
                seen.add(identity)
                claimed.append(identity)
                content = span.get("html") if span.get("type") == "table" else span.get("content")
                if isinstance(content, str) and content:
                    if span.get("type") in {"inline_equation", "interline_equation"}:
                        # Preserve internal LaTeX verbatim, including whitespace.
                        delimiter = "$$" if span["type"] == "interline_equation" else "$"
                        content = delimiter + content + delimiter
                    if block_chunks and block_chunks[-1].endswith("$") and content.startswith("$"):
                        block_chunks.append(" ")
                    block_chunks.append(content)
                elif span.get("image_path"):
                    assets = [a for a in bundle.get("figure_assets") or [] if a["source_part_id"] == part["part_id"] and (key in (a.get("block_ids") or []) or contains(a.get("rect") or part["rect"], rect))]
                    if len(assets) != 1 or not assets[0].get("artifact_id") or not assets[0].get("sha256"):
                        raise ReuseUnavailable("REUSE_RESOURCE_MISSING", "确认配图资源缺失或归属不唯一")
                    block_chunks.append(f"![{assets[0]['figure_id']}]({assets[0]['path']})")
                else:
                    raise ReuseUnavailable("REUSE_CONTENT_MISSING", "确认块没有可复用内容")
            if block_chunks:
                if chunks and chunks[-1] != "\n":
                    chunks.append("\n")
                chunks.extend(block_chunks)
        if not matched:
            raise ReuseUnavailable("REUSE_CONTENT_MISSING", "确认片段在框内没有对应内容，需单题重解析")
        result_parts.append({"part_id": part["part_id"], "role": part["role"], "markdown": "".join(chunks)})
    if not any(p["markdown"].strip() for p in result_parts):
        raise ReuseUnavailable("REUSE_CONTENT_MISSING", "确认框内没有可可靠对应的整卷内容")
    return {"parts": result_parts, "source_atoms": claimed}


def _extract_role_content(bundle, prepared, other_bundles, block_roles):
    from app.services.imports.mineru_reuse_labels import validate_block_roles
    from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION
    from app.services.imports.explicit_graphic_semantics import GRAPHIC_SEMANTICS_VERSION, graphic_channel

    explicit = graphic_channel(bundle)
    normalized = validate_block_roles(block_roles, bundle["parts"])
    if bundle.get("block_role_version") != BLOCK_FIELDS_VERSION or normalized != validate_block_roles(bundle.get("block_roles"), bundle["parts"]):
        raise ReuseUnavailable("REUSE_LABEL_INVALID", "组装角色与确认材料不一致", recrop=True)
    roles = {(r["part_id"], r["block_id"]): r for r in normalized}
    by_id = prepared["by_id"]
    aliases = _source_keys(by_id)
    selected = {}
    claims = {}
    for current in [bundle, *(b for b in other_bundles if b["question_key"] != bundle["question_key"])]:
        current_roles = roles if current is bundle else {
            (r["part_id"], r["block_id"]): r for r in current.get("block_roles") or []
        }
        for part in current["parts"]:
            for key in part.get("block_ids") or []:
                if current is bundle:
                    selected.setdefault(key, []).append(part)
                claims.setdefault(key, []).append((current["question_key"], part, current_roles.get((part["part_id"], key))))
    seen = set()
    blocks, parts, issues, figure_sources = [], [], [], []

    def problem(exc, part, key=None):
        issues.append({"code": exc.code, "message": exc.safe_message, "recrop": exc.recrop,
                       "part_id": part["part_id"], "block_id": key})

    for part in bundle["parts"]:
        chunks = []
        keys = part.get("block_ids") or []
        if not keys:
            problem(ReuseUnavailable("REUSE_BLOCK_MISSING", "确认片段没有原始块引用，请重新裁剪或人工处理", recrop=True), part)
        # Part order is confirmed by the user; inside a merged part use original
        # reading order, not the lexically sorted block IDs of the bundle schema.
        keys = sorted(keys, key=lambda key: (by_id.get(key, {}).get("reading_order", 0), key))
        for key in keys:
            rendered, spans = [], []
            row = roles[(part["part_id"], key)]
            try:
                block = by_id.get(key)
                if block is None or block["page_no"] != part["page_no"]:
                    raise ReuseUnavailable("REUSE_BLOCK_MISSING", "确认块不在同源页版面中", recrop=True)
                _require_role_owner(bundle, part, row)
                if block.get("reuse_unmapped"):
                    raise ReuseUnavailable("REUSE_CONTENT_UNMAPPED", "原始块内容无法可靠对应确认材料", recrop=True)
                if part["role"] == "shared" and row["role"] in EXCLUDED_ONLY_ROLES:
                    _reject_structure_in_owner(part, row, block, aliases, claims, bundle["question_key"])
                required = block.get("required_block_ids") or []
                if block.get("merged_into"):
                    required = [block["merged_into"], key]
                for required_id in required:
                    physical = by_id.get(required_id)
                    matching = [p for p in selected.get(required_id, [])
                                if physical and physical["page_no"] == p["page_no"]
                                and _same_role(row, roles.get((p["part_id"], required_id)))
                                and all(contains(bound, physical["rect"]) for bound in _selection_bounds(p, roles[(p["part_id"], required_id)]))]
                    if not matching:
                        raise ReuseUnavailable("REUSE_TABLE_INCOMPLETE", "跨页表有未确认、裁漏或角色冲突的片段，请退回裁剪", recrop=True)
                    _check_role_claims(matching[0], row, physical["rect"], {required_id}, claims, bundle["question_key"])
                if block.get("merged_into"):
                    continue
                original_spans = block.get("content_spans") or []
                rescued_asset = (
                    _rescued_figure_asset(bundle, part, key, row)
                    if row.get("role") == "figure"
                    and not any(s.get("image_path") or s.get("type") == "table" for s in original_spans)
                    else None
                )
                if rescued_asset is not None:
                    # 定位阶段救回的配图块（例如 MinerU 误判为页眉/文本块并产出拒答文字的图）：
                    # 只要裁剪阶段已产出经核验的 figure_asset，就按受控配图而非误识文本组装，
                    # 防止英文图像描述污染题干并保持确定性 source_atom 与配图绑定。
                    bounds = _selection_bounds(part, row)
                    matched_spans = []
                    for span in original_spans:
                        rect = span.get("rect")
                        if rect is None:
                            raise ReuseUnavailable("REUSE_SPAN_UNMAPPED", "原始内容没有可靠坐标", recrop=True)
                        if not all(contains(bound, rect) for bound in bounds):
                            if all(overlaps(bound, rect) for bound in bounds):
                                raise ReuseUnavailable("REUSE_CROP_CUT", "确认范围切断了源内容，请退回裁剪", recrop=True)
                            continue
                        source = span["source_locator"]
                        _check_role_claims(part, row, rect, aliases[source], claims, bundle["question_key"])
                        matched_spans.append(span)
                    if matched_spans:
                        source = matched_spans[0]["source_locator"]
                        identity = _span_identity(matched_spans[0])
                    else:
                        source = block.get("source_locator")
                        if not isinstance(source, str) or not source:
                            raise ReuseUnavailable("REUSE_SPAN_UNMAPPED", "原始内容没有可靠来源位置")
                        _check_role_claims(part, row, rescued_asset["rect"], {key}, claims, bundle["question_key"])
                        identity = _span_identity({"source_locator": source})
                    figure_sources.append({
                        "figure_id": rescued_asset["figure_id"],
                        "source_atom": identity,
                        "part_id": part["part_id"],
                        "block_id": key,
                    })
                    if identity not in seen:
                        text = f"![{rescued_asset['figure_id']}]({rescued_asset['path']})"
                        rendered.append(text)
                        spans.append({
                            "source_atom": identity,
                            "source_locator": source,
                            "type": "image",
                            "rect": rescued_asset["rect"],
                            "start": 0,
                            "end": len(text),
                            "figure_id": rescued_asset["figure_id"],
                        })
                        seen.add(identity)
                    matched = True
                else:
                    if not original_spans:
                        raise ReuseUnavailable("REUSE_CONTENT_MISSING", "确认块缺少原始内容，请人工处理")
                    matched = False
                    previous_line = None
                    position = 0
                    for span in original_spans:
                        try:
                            rect = span.get("rect")
                            if rect is None:
                                raise ReuseUnavailable("REUSE_SPAN_UNMAPPED", "原始内容没有可靠坐标", recrop=True)
                            bounds = _selection_bounds(part, row)
                            if not all(contains(bound, rect) for bound in bounds):
                                if all(overlaps(bound, rect) for bound in bounds):
                                    raise ReuseUnavailable("REUSE_CROP_CUT", "确认范围切断了源内容，请退回裁剪", recrop=True)
                                continue
                            matched = True
                            identity = _span_identity(span)
                            source = span["source_locator"]
                            _check_role_claims(part, row, rect, aliases[source], claims, bundle["question_key"])
                            if span.get("image_path") or span.get("type") == "table":
                                # Preserve alias-to-source identity before deduplication;
                                # otherwise a second crop of this source image could be
                                # reintroduced later as an apparently unbound figure.
                                figure_sources.extend(
                                    {"figure_id": a["figure_id"], "source_atom": identity,
                                     "part_id": part["part_id"], "block_id": key}
                                    for a in _span_assets(span, bundle, part, key)
                                )
                            if identity in seen:
                                continue
                            text, figure_id = _render_source_span(span, bundle, part, key)
                            line = source.rsplit(".spans[", 1)[0]
                            if rendered and line != previous_line:
                                rendered.append("\n")
                                position += 1
                            elif rendered and rendered[-1].endswith("$") and text.startswith("$"):
                                rendered.append(" ")
                                position += 1
                            start = position
                            rendered.append(text)
                            position += len(text)
                            spans.append({"source_atom": identity, "source_locator": source, "type": span.get("type"),
                                          "rect": rect, "start": start, "end": start + len(text), "figure_id": figure_id,
                                          **({"latex": span["content"]} if span.get("type") in {"inline_equation", "interline_equation"} else {})})
                            previous_line = line
                            seen.add(identity)
                        except ReuseUnavailable as exc:
                            problem(exc, part, key)
                if not matched:
                    raise ReuseUnavailable("REUSE_CONTENT_MISSING", "确认块在范围内没有可对应内容", recrop=True)
            except ReuseUnavailable as exc:
                problem(exc, part, key)
            if rendered:
                markdown = "".join(rendered)
                chunks.append(markdown)
                blocks.append({**row, "page_no": part["page_no"], "part_role": part["role"], "markdown": markdown, "spans": spans})
        parts.append({"part_id": part["part_id"], "role": part["role"], "markdown": "\n".join(chunks)})
    return {"version": BLOCK_FIELDS_VERSION, "bundle_hash": bundle["bundle_hash"], "parts": parts, "blocks": blocks,
            **({"graphic_semantics_version": GRAPHIC_SEMANTICS_VERSION} if explicit else {}),
            "source_atoms": [s["source_atom"] for b in blocks for s in b["spans"]], "figure_sources": figure_sources, "issues": issues}


def _same_role(left, right):
    return isinstance(right, dict) and all(left.get(key) == right.get(key) for key in (
        "role", "owner_type", "owner_key", "graphic_field", "option_label", "label_schema_version", "text_segments"))


def _selection_bounds(part, row):
    return [part["rect"], *([row["selection_rect"]] if row and "selection_rect" in row else [])]


def _check_role_claims(part, row, rect, keys, claims, question_key):
    # Check every alias before deduplication. Use the final selection, including
    # manual sub-block bounds, rather than a containing crop's coarse role.
    for key in keys:
        for owner, other_part, other_row in claims.get(key, []):
            if other_part["page_no"] != part["page_no"]:
                continue
            if not all(overlaps(bound, rect) for bound in _selection_bounds(other_part, other_row)):
                continue
            shared = part["role"] == other_part["role"] == "shared" and row["owner_type"] == "shared_material"
            if not _same_role(row, other_row) or (owner != question_key and not shared):
                raise ReuseUnavailable("REUSE_OWNER_CONFLICT", "同一源内容的有效角色或题目归属冲突", recrop=True)


def _require_role_owner(bundle, part, row):
    if part["role"] == "shared":
        allowed = [r["material_key"] for r in bundle.get("shared_material_refs") or [] if part["part_id"] in r["part_ids"]]
        valid = (row["owner_type"] == "shared_material" and row["owner_key"] in allowed
                 and row["role"] in (*SHARED_MATERIAL_ROLES, *EXCLUDED_ONLY_ROLES))
    else:
        valid = row["owner_type"] == "question" and row["owner_key"] == bundle["question_key"]
    if not valid:
        raise ReuseUnavailable("REUSE_OWNER_CONFLICT", "有效块标签与确认题目/共享材料归属冲突", recrop=True)


def _reject_structure_in_owner(part, row, block, aliases, claims, question_key):
    """只有完整、无其他归属争议的纯文本排除块才属于多选内容。"""
    if (block.get("kind") != "text" or "graphic_field" in row or row.get("role_locked")
            or block.get("required_block_ids") or block.get("merged_into")):
        raise ReuseUnavailable("REUSE_OWNER_CONFLICT", "有效块标签与确认题目/共享材料归属冲突", recrop=True)
    spans = block.get("content_spans") or []
    if not spans:
        raise ReuseUnavailable("REUSE_CONTENT_MISSING", "确认块缺少原始内容，请人工处理", recrop=True)
    bounds = _selection_bounds(part, row)
    for span in spans:
        rect, source = span.get("rect"), span.get("source_locator")
        if not rect or not source or source not in aliases:
            raise ReuseUnavailable("REUSE_SPAN_UNMAPPED", "原始内容没有可靠来源位置", recrop=True)
        if not all(contains(bound, rect) for bound in bounds):
            raise ReuseUnavailable("REUSE_CROP_CUT", "确认范围无法覆盖完整原文，请退回裁剪", recrop=True)
        if span.get("image_path") or span.get("type") == "table" or not isinstance(span.get("content"), str) or not span["content"].strip():
            raise ReuseUnavailable("REUSE_CONTENT_UNMAPPED", "排除角色不能解释确认块的可用来源，请退回裁剪", recrop=True)
        _check_role_claims(part, row, rect, aliases[source], claims, question_key)
    raise ReuseUnavailable("REUSE_STRUCTURE_IN_OWNER", "题目或共享材料选入了明确标为结构或页边信息的完整文本块")


def _span_assets(span, bundle, part, key):
    return [a for a in bundle.get("figure_assets") or [] if a["source_part_id"] == part["part_id"]
            and contains(a.get("rect") or part["rect"], span["rect"])
            and (not a.get("block_ids") or key in a["block_ids"])]


def _rescued_figure_asset(bundle, part, key, row):
    """为上游定位标为 figure、但 MinerU 未产出 image span 的受控块查找唯一已核验资产。"""
    bounds = _selection_bounds(part, row)
    candidates = []
    for asset in bundle.get("figure_assets") or []:
        if asset.get("source_part_id") != part["part_id"]:
            continue
        if key not in (asset.get("block_ids") or []):
            continue
        rect = asset.get("rect")
        path = asset.get("path")
        if (
            not isinstance(rect, list)
            or len(rect) != 4
            or not all(isinstance(v, (int, float)) for v in rect)
            or rect[2] <= rect[0]
            or rect[3] <= rect[1]
            or not all(contains(bound, rect) for bound in bounds)
            or not asset.get("artifact_id")
            or not asset.get("sha256")
            or not isinstance(path, str)
            or not path.startswith("/api/v1/")
            or any(x in path for x in ("..", "\\", "://"))
            or ("page_no" in asset and asset["page_no"] != part.get("page_no"))
        ):
            continue
        candidates.append(asset)
    return candidates[0] if len(candidates) == 1 else None


def _render_source_span(span, bundle, part, key):
    has_formula_text = span.get("type") in {"inline_equation", "interline_equation"} and isinstance(span.get("content"), str) and bool(span["content"])
    if span.get("image_path") and span.get("type") != "table" and not has_formula_text:
        assets = _span_assets(span, bundle, part, key)
        if len(assets) != 1:
            raise ReuseUnavailable("REUSE_RESOURCE_MISSING", "确认配图资源缺失或来源位置不唯一")
        asset = assets[0]
        path = asset.get("path")
        if not asset.get("artifact_id") or not asset.get("sha256") or not isinstance(path, str) or not path.startswith("/api/v1/") or any(x in path for x in ("..", "\\", "://")):
            raise ReuseUnavailable("REUSE_RESOURCE_MISSING", "确认配图资源未经核验")
        return f"![{asset['figure_id']}]({path})", asset["figure_id"]
    text = span.get("html") if span.get("type") == "table" else span.get("content")
    if not isinstance(text, str) or not text:
        raise ReuseUnavailable("REUSE_CONTENT_MISSING", "确认块没有可复用内容")
    if span.get("type") in {"inline_equation", "interline_equation"}:
        delimiter = "$$" if span["type"] == "interline_equation" else "$"
        text = delimiter + text + delimiter
    return text, None
