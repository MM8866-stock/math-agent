"""同源 MinerU 内容提取。只接受确认块/裁框，不用题号切 Markdown 或全卷搜索。"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re

from app.services.imports import mineru_layout_adapter as adapter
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


def extract_content(bundle: dict, prepared: dict, *, other_bundles=()) -> dict:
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
