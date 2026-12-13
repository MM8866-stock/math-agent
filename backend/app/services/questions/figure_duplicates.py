"""候选图的重印关系；原始引用始终完整保留，只有正式展示按关系投影。"""
from __future__ import annotations

import re
from collections import Counter

from app.services.questions.option_figures import unbound_option_labels


RELATION_FIELDS = frozenset({"duplicate_of", "duplicate_reason", "duplicate_origin"})
_TEXT_FIELDS = ("stem_text", "answer_text", "solution_text", "notes_text", "formulas")
# 只检查显式的引用标识，不从“如图”、图号、页码或图片相似程度推断语义。
_FIGURE_TOKEN = re.compile(r"""(?:(?<![A-Za-z0-9_])figure(?:_id)?\s*['"]?\s*[:=]\s*['"]?|/figures/)([A-Za-z0-9_-]+)""")


def has_relations(figures) -> bool:
    return any(isinstance(row, dict) and any(row.get(key) is not None for key in RELATION_FIELDS)
               for row in figures or [])


def effective_figures(figures):
    """只用于正式展示或有效选项绑定；材料完整性校验和内容哈希仍读全量候选。"""
    if not isinstance(figures, list):
        return figures
    return [row for row in figures if not isinstance(row, dict) or not row.get("duplicate_of")] or None


def source_figures(figures):
    """摘掉仅候选审核使用的关系属性，不剔除任何资产。"""
    if not isinstance(figures, list):
        return figures
    return [{k: v for k, v in row.items() if k not in RELATION_FIELDS}
            if isinstance(row, dict) else row for row in figures]


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in {"figure_id", "figure_ids", "artifact_id"}:
                for ref in _strings(item):
                    yield f"figure:{ref}"
            else:
                yield from _strings(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            yield from _strings(item)


def explicit_figure_tokens(values) -> set[str]:
    """显式字段、figure:标记和受控图片 URL；“图1”“如图”本身不是图片身份。"""
    return {token for value in _strings(values) for token in _FIGURE_TOKEN.findall(value)}


def verified_figure_identities(refs) -> dict[str, tuple[str, str]]:
    """只认题内不可歧义的 (artifact_id, figure_id, source_part_id)，不按顺序匹配。"""
    records = [ref for ref in refs or [] if isinstance(ref, dict)]
    counts = Counter(str(ref.get("artifact_id")) for ref in records)
    ids = Counter(ref.get("figure_id") for ref in records if isinstance(ref.get("figure_id"), str))
    index = {}
    for ref in records:
        key = str(ref.get("artifact_id"))
        fid, part = ref.get("figure_id"), ref.get("source_part_id")
        if (ref.get("artifact_id") and counts[key] == 1 and isinstance(fid, str) and fid and ids[fid] == 1
                and isinstance(part, str) and part):
            index[key] = (fid, part)
    return index


def _identities(refs, required: set[str]):
    index = verified_figure_identities(refs)
    if not required <= index.keys():
        raise ValueError("重复图与保留图均须绑定唯一的本题来源")
    return {key: index[key] for key in required}


def _endpoints(figures):
    endpoints = set()
    for row in figures or []:
        if not isinstance(row, dict) or not row.get("duplicate_of"):
            continue
        if not row.get("artifact_id") or not isinstance(row["duplicate_of"], str):
            raise ValueError("重印关系中的配图身份无效")
        endpoints.update((str(row["artifact_id"]), row["duplicate_of"]))
    return endpoints


def validate_duplicate_relations(figures, *, options_json=None, text_fields=(), figure_refs=None) -> None:
    """在同一张最终图表上校验全部边；所有目标必须是保留节点，因而也拒绝链和环。"""
    if not has_relations(figures):
        return
    if not isinstance(figures, list) or any(not isinstance(row, dict) or not row.get("artifact_id")
                                            for row in figures):
        raise ValueError("重印关系中的配图身份无效")
    by_id = {str(row["artifact_id"]): row for row in figures}
    if len(by_id) != len(figures):
        raise ValueError("重复图与保留图必须能唯一绑定")
    excluded = set()
    for source, row in by_id.items():
        target = row.get("duplicate_of")
        reason, origin = row.get("duplicate_reason"), row.get("duplicate_origin")
        if target is None and reason is None and origin is None:
            continue
        if (not isinstance(target, str) or target not in by_id or target == source
                or by_id[target].get("duplicate_of") is not None
                or by_id[target].get("role") not in ("stem", "solution")):
            raise ValueError("保留图必须是本题另一张已分类的有效配图，不能串联或循环排除")
        if (not isinstance(reason, str) or not reason.strip() or len(reason) > 1000
                or origin not in ("ai", "manual")):
            raise ValueError("排除重复图须记录有效来源和理由")
        label = row.get("option_label")
        kept = by_id[target]
        if row.get("role") not in ("stem", "solution"):
            raise ValueError("请先确认待排除图片的归属")
        if row["role"] == "stem" and kept["role"] != "stem":
            raise ValueError("排除题干图时须在学生卷保留本题的题干图")
        if (kept.get("option_label") != label or
                (label is not None and (row["role"] != "stem" or kept["role"] != "stem"))):
            raise ValueError("选项重复图须保留本选项的有效配图")
        excluded.add(source)
    if unbound_option_labels(options_json, effective_figures(figures)):
        raise ValueError("排除后存在缺少有效配图的图片选项")
    identities = _identities(figure_refs, _endpoints(figures)) if figure_refs is not None else {}
    text = "\x00".join(_strings((text_fields, options_json)))
    tokens = explicit_figure_tokens(text)
    normalized_text = text.lower()
    for source in excluded:
        path = by_id[source].get("path")
        path_used = (isinstance(path, str) and path.startswith("/")
                     and re.search(re.escape(path) + r"(?![A-Za-z0-9_/-])", text))
        if (source in tokens or (len(source) == 36 and source.lower() in normalized_text) or path_used
                or (source in identities and identities[source][0] in tokens)):
            raise ValueError("正文、解析或选项仍直接引用待排除的图，请先更正引用")


def validate_candidate_relations(candidate, values: dict | None = None) -> None:
    """使用最终草稿校验，防止只改文字或选项绕开配图门禁。"""
    values = values or {}
    figures = values.get("figures", getattr(candidate, "figures", None))
    if not has_relations(figures):
        return
    evidence = candidate.split_evidence or {}
    if (evidence.get("pipeline_version") != "mineru-region-v1" or evidence.get("source_type") == "pdf_manual"
            or "recognition_review" in evidence):
        raise ValueError("仅已确认原始配图的 MinerU 试卷支持排除重复图")
    validate_duplicate_relations(
        figures, options_json=values.get("options_json", getattr(candidate, "options_json", None)),
        text_fields=[values.get(key, getattr(candidate, key, None)) for key in _TEXT_FIELDS],
        figure_refs=evidence.get("figure_refs") or [],
    )


def match_confirmed_sources(figures, evidence, bundle) -> None:
    """在已强读校验过的材料包中再次核对两端，拒绝伪造同卷其他题的图。"""
    endpoints = _endpoints(figures)
    if not endpoints:
        return
    if (_identities(evidence.get("figure_refs"), endpoints)
            != _identities(bundle.get("figure_assets"), endpoints)):
        raise ValueError("重复图与保留图的来源与当前确认材料不一致")


def manual_relations(previous, patches, normalized):
    """PATCH 缺省关系字段沿用旧决定；只有显式 null 才恢复，操作者不能伪造 AI 身份。"""
    old = {str(row["artifact_id"]): row for row in previous or []
           if isinstance(row, dict) and row.get("artifact_id")}
    rows = normalized or []
    if (len(old) != len(previous or []) or len(old) != len(rows) or len(rows) != len(patches or [])
            or {row["artifact_id"] for row in rows} != set(old)):
        raise ValueError("标记或恢复重复图时须精确保留本题全部原始配图")
    result = []
    for patch, row in zip(patches or [], rows):
        before = old[row["artifact_id"]]
        if before.get("path") != row["path"]:
            raise ValueError("标记或恢复重复图时不能替换原图路径")
        # 归属与排除是独立决策；缺省不应顺手抹掉历史归属/选项标签。
        row = {**{key: before[key] for key in ("role", "option_label") if key in before}, **row}
        if row.get("option_label") is not None and row.get("role") != "stem":
            raise ValueError("仅题干配图可以绑定选项")
        target = patch.get("duplicate_of", before.get("duplicate_of"))
        reason = patch.get("duplicate_reason", before.get("duplicate_reason"))
        if target is not None:
            target = str(target)
            same = target == before.get("duplicate_of") and reason == before.get("duplicate_reason")
            if not same and "duplicate_reason" not in patch:
                raise ValueError("请填写本次排除重复图的理由")
            row = {**row, "duplicate_of": target, "duplicate_reason": reason,
                   "duplicate_origin": before.get("duplicate_origin") if same else "manual"}
        elif patch.get("duplicate_reason") is not None:
            raise ValueError("没有指定保留图，不能单独提交排除理由")
        result.append(row)
    return result or None


def inherit_reparse_relations(previous, child) -> None:
    """同题单次重解析仅沿用同一封存材料的已确认关系；冲突交调用事务回滚，不悄悄恢复。"""
    if not has_relations(previous.figures):
        return
    from app.services.questions.source_review import content_hash_of

    validate_candidate_relations(previous)
    old, new = previous.split_evidence, child.split_evidence
    required = _endpoints(previous.figures)
    if (not old.get("bundle_hash") or old["bundle_hash"] != new.get("bundle_hash")
            or old.get("question_key") != new.get("question_key")
            or _identities(old.get("figure_refs"), required) != _identities(new.get("figure_refs"), required)):
        raise ValueError("重解析原始配图已变化，不能直接沿用排除决定")
    previous_by_id = {str(row["artifact_id"]): row for row in previous.figures}
    rows = [dict(row) for row in child.figures or []]
    if not required <= {str(row["artifact_id"]) for row in rows}:
        raise ValueError("重解析缺少已确认的重复图或保留图")
    for row in rows:
        original = previous_by_id.get(str(row["artifact_id"]))
        if original and original.get("duplicate_of"):
            row.update({key: original[key] for key in RELATION_FIELDS})
    validate_candidate_relations(child, {"figures": rows})
    child.figures = rows
    child.split_evidence = {**new, "content_hash": content_hash_of(child),
                            "duplicate_decisions_from": str(previous.id), "requires_human_review": True}
