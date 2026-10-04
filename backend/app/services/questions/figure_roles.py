"""Classify a figure *reference* from confirmed question-local provenance.

Never assign a role to the global image artifact. A part with ambiguous evidence
remains unclassified unless the extraction explicitly assigns it.
"""

from __future__ import annotations


def source_figure_role(
    source_part_id: object,
    part_refs: object,
    source_refs: object = None,
) -> str | None:
    """按已确认的来源归属判断配图属于题干还是解答，无法确定时返回 None。"""
    if not isinstance(source_part_id, str) or not isinstance(part_refs, list):
        return None
    parts = [part for part in part_refs if isinstance(part, dict) and part.get("part_id") == source_part_id]
    if len(parts) != 1:
        return None
    part_role = parts[0].get("role")
    if part_role in {"question", "stem"}:
        return "stem"
    if part_role in {"answer", "solution"}:
        return "solution"
    # Figure/table fragments do not by themselves say *which* section owns them.
    if not isinstance(source_refs, dict):
        return None
    stem = any(source_part_id in refs for key, refs in source_refs.items()
               if key in {"stem_markdown", "options"} and isinstance(refs, list))
    solution = any(source_part_id in refs for key, refs in source_refs.items()
                   if key in {"answer", "solution"} and isinstance(refs, list))
    if stem != solution:
        return "stem" if stem else "solution"
    return None


def figures_with_source_roles(figures: object, evidence: object) -> object:
    """Read-time projection for old confirmed candidates, never a silent DB backfill."""
    if not isinstance(figures, list) or not isinstance(evidence, dict):
        return figures
    if evidence.get("pipeline_version") != "mineru-region-v1":
        return figures
    refs = evidence.get("figure_refs")
    if not isinstance(refs, list):
        return figures
    projected = []
    for figure in figures:
        if not isinstance(figure, dict) or "role" in figure:
            projected.append(figure)
            continue
        matches = [ref for ref in refs if isinstance(ref, dict) and ref.get("artifact_id") == figure.get("artifact_id")]
        roles = {source_figure_role(ref.get("source_part_id"), evidence.get("part_refs"), evidence.get("source_refs")) for ref in matches}
        role = next(iter(roles)) if len(roles) == 1 else None
        projected.append({**figure, "role": role} if role else figure)
    return projected
