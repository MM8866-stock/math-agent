"""题内显式定位和教学分类。只补充版面元数据，不根据图序或标题改写正文。"""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.services.imports.layout_text_semantics import PROTECTED_MARKDOWN
from app.services.questions.figure_duplicates import effective_figures

PDF_LINKS = "pdf-links-v1"
PDF_LINK_PROMPT = """
对【知识点】【考点】【方法总结】【点睛】【易错点】【拓展】【标注】【分析】等必须按上下文核对，标题不决定归属。
有效题面条件属 stem_text；推导、关键分析和解析步骤属 solution_text；题面注释、解答注释及独立教学材料保留原文和续文于 notes_text。
归属有误时按上面字段合同给出修正和完整证据，不能只加标签或把备注带入学生题面；无法确认用 problem。
可另给两个数组，均勿猜测。quote 是最终字段内逐字唯一的短句（含小问/步骤号，不含易被隐藏的原题总题号），不能切断公式、表格。
figure_anchors: [{"field":"stem_text","quote":"对应小问原句","mode":"place","figure_id":"题内保留图 ID","label":"图1","image_id":"part:本句所在送审图 ID"}]。
place 在该句后放图，每图至多一次；cite 只表明正文引用，可重复指向同图，解析可引用题干图但不能反向。答案/解析图分别用 answer_text/solution_text。
label 仅填正文可见的原图号，无则 null。选项图、排除图不要定位。原图位置不清则留空，绝不按图序补号或放图。
teaching_sections: [{"field":"notes_text","quote":"独立教学原文","kind":"teaching","image_id":"part:原文所在送审图 ID"}]。
stem_condition 限 stem_text，solution_step 限 solution_text，stem_note、solution_note、teaching 限 notes_text。无可靠关联用 []。
"""
_SECTIONS = {"stem_condition": "stem_text", "solution_step": "solution_text", "stem_note": "notes_text",
             "solution_note": "notes_text", "teaching": "notes_text"}
_NUMBER = re.compile(r"(?:图|圖)\s*[（(]?[零一二三四五六七八九十百0-9０-９A-Za-z甲乙丙丁Ⅰ-Ⅻ①-⑳]+(?:[.-]\d+)?[）)]?")


class _Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    quote: str = Field(min_length=1, max_length=400)


class _FigurePosition(_Observation):
    field: Literal["stem_text", "answer_text", "analysis_text", "solution_text", "key_point_text"]
    mode: Literal["place", "cite"]
    label: str | None = Field(max_length=32)


class FigureAnchor(_FigurePosition):
    image_id: str = Field(min_length=1, max_length=160)
    figure_id: str = Field(min_length=1, max_length=128)


class _StoredAnchor(_FigurePosition):
    artifact_id: str = Field(min_length=1, max_length=128)


class _StoredSection(_Observation):
    field: Literal["stem_text", "solution_text", "notes_text"]
    kind: Literal["stem_condition", "solution_step", "stem_note", "solution_note", "teaching"]


class TeachingSection(_StoredSection):
    image_id: str = Field(min_length=1, max_length=160)


def _safe_anchor(text, quote):
    if not isinstance(text, str) or not quote.strip():
        return False
    start = text.find(quote)
    if start < 0 or text.find(quote, start + 1) >= 0:
        return False
    end = start + len(quote)
    return not any(match.start() < edge < match.end()
                   for pattern in (PROTECTED_MARKDOWN, _NUMBER) for match in pattern.finditer(text) for edge in (start, end))


def _digest(subject, layout):
    from app.services.imports.ai_review_contract import canonical_hash

    fields = {row["field"] for row in layout["anchors"] + layout["sections"]}
    identity = sorted((str(row["artifact_id"]), row.get("role"), row.get("option_label"))
                      for row in effective_figures(getattr(subject, "figures", None)) or [])
    return canonical_hash([layout, {field: getattr(subject, field, None) for field in fields}, identity])


def _resolve(subject, request, wire):
    from app.services.imports.ai_review_reprints import verified_pdf_figures

    result = {"schema": PDF_LINKS, "anchors": [], "sections": []}
    manifest = {row["image_id"]: row["sha256"] for row in request["images"]}
    inspected = set(wire["inspected_image_ids"])
    matched = {f"part:{part['part_id']}" for part in request["bundle"]["parts"]
               if part.get("image_sha256") and manifest.get(f"part:{part['part_id']}") == part["image_sha256"]} & inspected

    evidence = getattr(subject, "split_evidence", None) or {}
    fields = evidence.get("source_refs") or {}
    refs_by_field = {
        "stem_text": fields.get("stem_markdown"), "answer_text": fields.get("answer"),
        "analysis_text": fields.get("analysis") or fields.get("solution"),
        "solution_text": fields.get("solution"),
        "key_point_text": fields.get("key_point") or fields.get("solution"),
        "notes_text": (evidence.get("assembly") or {}).get("notes_source_refs"),
    }

    def checked(row):
        # 同题并不等于同一正文裁片。已有显式来源不匹配时只退回分区，不按页码或角色猜测。
        declared = refs_by_field[row.field]
        if (row.image_id not in matched or not _safe_anchor(getattr(subject, row.field, None), row.quote)
                or (declared and (not isinstance(declared, list) or row.image_id.removeprefix("part:") not in declared))):
            raise ValueError("原文位置或证据不唯一")
        return row.model_dump(exclude={"image_id", "figure_id"})

    locations, labels, owners, citations = set(), {}, {}, set()
    if wire.get("figure_anchors"):
        refs = verified_pdf_figures({"figures": subject.figures}, request)
        for raw in wire["figure_anchors"]:
            anchor = FigureAnchor.model_validate(raw)
            item = checked(anchor)
            figure = refs[anchor.figure_id]
            role, image = figure.get("role"), str(figure["artifact_id"])
            if (f"figure:{anchor.figure_id}" not in inspected or figure.get("duplicate_of") or figure.get("option_label")
                    or role not in {"stem", "solution"} or (anchor.field == "stem_text" and role != "stem")
                    or (anchor.mode == "place" and ((anchor.field == "stem_text") != (role == "stem") or image in locations))):
                raise ValueError("定位图必须是本题有效图且不能跨越学生卷边界")
            if anchor.mode == "place":
                locations.add(image)
            if anchor.label is not None:
                label = anchor.label
                key = "".join(label.split())
                if (label not in {m.group() for m in _NUMBER.finditer(anchor.quote)}
                        or labels.setdefault(image, key) != key or owners.setdefault(key, image) != image):
                    raise ValueError("原图号须能核对且不能冲突")
            identity = (image, anchor.field, anchor.quote)
            if identity in citations:
                raise ValueError("重复定位")
            citations.add(identity)
            result["anchors"].append({**item, "artifact_id": image})
    for raw in wire.get("teaching_sections", []):
        section = TeachingSection.model_validate(raw)
        item = checked(section)
        if (_SECTIONS[section.kind] != section.field
                or any((prior["field"], prior["quote"]) == (section.field, section.quote) for prior in result["sections"])):
            raise ValueError("教学分类不能替代正文修正或造成重复")
        result["sections"].append(item)
    return {**result, "digest": _digest(subject, result)}


def resolve_presentation(subject, request, wire):
    """已校验的 V7 回执才可提供位置。任何歧义整组退回历史分区，原始声明仍保存在回执。"""
    if (not request or (request.get("source_context") or {}).get("presentation_policy") != PDF_LINKS
            or not isinstance(wire, dict) or not (wire.get("figure_anchors") or wire.get("teaching_sections"))):
        return None
    try:
        return _resolve(subject, request, wire)
    except (AttributeError, ValueError, TypeError, KeyError):
        return None


def current_presentation(subject, value):
    """即使是人工编辑或旧记录被重用，也不把旧位置重新签给新正文或其他图片。"""
    if not isinstance(value, dict) or value.get("schema") != PDF_LINKS:
        return None
    try:
        raw = {key: value[key] for key in ("schema", "anchors", "sections")}
        anchors, sections = raw["anchors"], raw["sections"]
        if not isinstance(anchors, list) or not isinstance(sections, list) or len(anchors) > 100 or len(sections) > 50:
            return None
        for item in anchors:
            anchor = _StoredAnchor.model_validate(item)
            if (not _safe_anchor(getattr(subject, anchor.field, None), anchor.quote)
                    or anchor.label is not None and anchor.label not in {m.group() for m in _NUMBER.finditer(anchor.quote)}):
                return None
        for item in sections:
            section = _StoredSection.model_validate(item)
            if (_SECTIONS[section.kind] != section.field
                    or not _safe_anchor(getattr(subject, section.field, None), section.quote)):
                return None
        if value.get("digest") == _digest(subject, raw):
            return deepcopy({**raw, "digest": value["digest"]})
    except (AttributeError, ValueError, TypeError, KeyError):
        pass
    return None


def remap_snapshot(provenance, resources):
    """组卷复制资源后替换真实身份，不把原试卷的图片 ID 或审核凭证发给快照消费者。"""
    if layout := provenance.pop("presentation", None):
        if all(row["artifact_id"] in resources for row in layout["anchors"]):
            provenance["presentation"] = {
                "schema": PDF_LINKS,
                "anchors": [{**row, "artifact_id": resources[row["artifact_id"]]} for row in layout["anchors"]],
                "sections": layout["sections"],
            }
