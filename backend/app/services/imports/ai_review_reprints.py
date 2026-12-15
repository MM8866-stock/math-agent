"""MinerU 同题重印：归属修正与排除展示是两种互不替代的操作。"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import re

from pydantic import Field

from app.services.imports.ai_review_compact import Evidence
from app.services.imports.ai_review_contract import Decision, Identifier, ReviewFailure, _Strict
from app.services.imports.ai_review_figure_safety import bound_figures, complete_figure_assets
from app.services.questions.figure_duplicates import has_relations, source_figures, validate_duplicate_relations


REPRINT_TEXT_PROMPT = """
逐页对照本题原始题干、选项、公式与解析区重印。不得重复录入；解析补充的条件、图文和标注必须保留。
reprint_review 仅是核对线索，不是结论。即使没有提示也要逐图核对。多张不同题干图合法，解析可直接引用题干图。
"""

REPRINT_PROMPT = """
仅在两幅真实原图内容相同且没有新增辅助线、文字、坐标、符号或其他标注时，可另外提交顶层数组
figure_exclusions，每项 {"figure_id":"拟排除图ID","kept_figure_id":"有效保留图ID","has_additions":false,"reason":"重复理由","evidence":{"image_ids":["figure:拟排除图ID","figure:有效保留图ID"],"observation":"对照双方原图的具体依据"}}。
ID 只用本题已有 figure_id，优先保留题干原图。不得删图、冒用归属操作去重、排除有效引用或使选项缺图。
fields.figures 仍审核全部原图的归属，正确填 match，要改则单独给全量映射。已有排除也须重新举证。无排除填 []。
仅相似不足以排除。新增辅助线或标注的图独立保留；无法确认或缺图时保持原图并报 figures 问题。
"""

REPRINT_VERIFY_PROMPT = """
独立对照 original_candidate、repaired_candidate 和全部原始材料，检查遗漏条件、错删图文、重复录入及图文对应。
original_candidate.figures 和 repaired_candidate.figures 都是全量证据清单，不是展示列表；原件必须留存，图片在清单里不代表仍展示。
真正的修前和拟修后展示列表分别是 visible_before 和 visible_after。核对 visible_after 是否仍重复、是否误删了新增辅助信息。
figure_exclusions 是待核对的展示排除，不能视为结论。每对都须核对双方原图及来源页，确认保留图有效、
不损害选项与正文引用、被排除图没有新增辅助线、文字、坐标、符号或其他标注。解析可引用题干图，不强求另有解析图。
在上述 JSON 另加 confirmed_figure_exclusions 数组，每对恰给一项
{"figure_id":"被排除图ID","kept_figure_id":"保留图ID","has_additions":false,"evidence":{"image_ids":["figure:被排除图ID","figure:保留图ID"],"observation":"本轮独立对照两图的具体依据"}}。
仅将本轮独立核实确属完全重复、无新增信息且可安全排除的图对列入 confirmed_figure_exclusions；若某对图增加标注、仅相似、任一图不清或无法确认，不得列入 confirmed_figure_exclusions，verified 必须为 false 并在 issues 中以 field='figures' 列出问题。若仅因其他非配图字段（如 formulas 或正文）未过而判 verified=false，已独立确认可排除的图对仍应列入 confirmed_figure_exclusions。
"""


class FigureProof(_Strict):
    figure_id: Identifier
    kept_figure_id: Identifier
    has_additions: bool
    evidence: Evidence

    def proves_pair(self) -> bool:
        ids = self.evidence.image_ids
        return (
            not self.has_additions and self.figure_id != self.kept_figure_id and len(ids) == 2
            and set(ids) == {f"figure:{self.figure_id}", f"figure:{self.kept_figure_id}"}
        )


class FigureExclusion(FigureProof):
    reason: str = Field(min_length=1, max_length=1000, pattern=r"\S")


def review_hints(evidence: dict) -> list[dict]:
    """只投影定位线索，不透出原始引用、存储路径、模型调用等私有记录。"""
    hints = evidence.get("reprint_review") or []
    if not isinstance(hints, list):
        return [{"status": "uncertain"}]
    keys = (
        "kind", "status", "figure_id", "kept_figure_id", "block_id", "kept_block_id",
        "source_part_id", "kept_source_part_id", "reason",
    )
    result = []
    for row in hints:
        if not isinstance(row, dict) or row.get("kind") not in ("figure", "text") or row.get("status") not in (
                "duplicate", "distinct", "uncertain"):
            return [{"status": "uncertain"}]
        item = {key: row[key] for key in keys if isinstance(row.get(key), str)}
        for key in ("segment_index", "kept_segment_index"):
            if type(row.get(key)) is int:
                item[key] = row[key]
        if type(row.get("has_additions")) is bool:
            item["has_additions"] = row["has_additions"]
        result.append(item)
    return result


def requires_reprint_check(hints: list[dict]) -> bool:
    return any(row.get("status") == "uncertain" or (row.get("kind") == "figure" and row.get("status") == "duplicate")
               for row in hints)


def only_figure_relations_changed(original: dict, corrections: dict) -> bool:
    """单独排除不能被当成修过配图归属，尤其不能借此撤销缺图门禁。"""
    return (has_relations(corrections.get("figures"))
            and source_figures(corrections["figures"]) == source_figures(original.get("figures")))


def supports_exclusions(request: dict) -> bool:
    return (
        (request.get("source_context") or {}).get("pipeline_version") == "mineru-region-v1"
        and len((request.get("bundle") or {}).get("figure_assets") or []) >= 2
    )


def verified_pdf_figures(candidate: dict, request: dict) -> dict[str, dict]:
    """两端必须位于同一冻结包；全量候选、图和来源页与送审清单逐一核对。"""
    bundle, images = request["bundle"], request["images"]
    bindings = bound_figures(candidate, bundle, images)
    if ((request.get("source_context") or {}).get("pipeline_version") != "mineru-region-v1"
            or not complete_figure_assets(bindings, bundle, images, request["source_context"])
            or bundle.get("bundle_hash", request["bundle_hash"]) != request["bundle_hash"]
            or (request.get("question_key") and bundle.get("question_key", request["question_key"]) != request["question_key"])):
        raise ValueError("配图未完整绑定本题材料")
    parts = bundle.get("parts") or []
    part_ids = {part["part_id"] for part in parts}
    if not parts or len(part_ids) != len(parts) or any(not asset.get("source_part_id") or asset["source_part_id"] not in part_ids
                                         for _, asset in bindings):
        raise ValueError("配图来源不明")
    expected = {f"part:{part['part_id']}": (part["role"], part["image_sha256"]) for part in parts}
    expected.update({f"figure:{asset['figure_id']}": (f"figure:{asset['source_part_id']}", asset["sha256"])
                     for _, asset in bindings})
    if (len(images) != len(expected) or any(not re.fullmatch(r"[0-9a-f]{64}", sha) for _, sha in expected.values())
            or expected != {img["image_id"]: (img["role"], img["sha256"]) for img in images}):
        raise ValueError("原图或来源页证据不全")
    return {asset["figure_id"]: ref for ref, asset in bindings}


def exclusion_pairs(candidate: dict, request: dict) -> list[dict]:
    """从服务端引用反投影；初审与独立复核都只接收不含路径的题内身份。"""
    if not has_relations(candidate.get("figures")):
        return []
    try:
        refs = verified_pdf_figures(candidate, request)
        ids = {ref["artifact_id"]: fid for fid, ref in refs.items()}
        return [{"figure_id": fid, "kept_figure_id": ids[ref["duplicate_of"]]}
                for fid, ref in refs.items() if ref.get("duplicate_of")]
    except (KeyError, TypeError, ValueError) as exc:
        raise ReviewFailure("ai_review_source_invalid", "重复图证据不完整，请人工核对") from exc


def apply_figure_exclusions(request: dict, decision: Decision, operations: list[FigureExclusion], *,
                            blockers: list[str], figures_clear: bool) -> Decision:
    """仅产生待二审的完整引用副本；任一边无法确证则整组不应用，不能凭定位或模型单方隐藏。"""
    from app.services.imports.ai_review_config import pdf_consistency
    from app.services.imports.ai_review_transcription_v5 import _MATERIAL_BLOCKERS

    hints = review_hints(request["bundle"])
    final = {**request["candidate"], **decision.corrections}
    if (not operations and not has_relations(final.get("figures")) and "reprint_unresolved" not in blockers
            and not requires_reprint_check(hints)):
        return decision
    uncertain = [h for h in hints if h.get("status") == "uncertain"]
    # 已逐一核对的图片与未核清的文字不是同一项证据。文字仍挡住整题自动批准；
    # 只有每个图对都有完整上游证据才允许送独立二审，二审未过不写任何排除。
    text_pending = (pdf_consistency(request) and bool(uncertain)
                    and all(h.get("kind") == "text" and h.get("source_part_id") and h.get("block_id") for h in uncertain))
    if text_pending:
        issue = {"code": "reprint_unresolved", "message": "复印文字或公式与原件仍有差异，保留原始证据，请人工核实"}
        decision = replace(decision, status="needs_review", issues=[*decision.issues, issue])
        if not operations and not has_relations(final.get("figures")) and not any(
                h.get("kind") == "figure" and h.get("status") == "duplicate" for h in hints):
            return decision
    try:
        if (not operations or not figures_clear or _MATERIAL_BLOCKERS.intersection(blockers)
                or {"missing_figure", "figure_duplicate_invalid"}.intersection(blockers)
                or (not text_pending and ("reprint_unresolved" in blockers or uncertain))):
            raise ValueError("重印疑点未核清")
        figures = deepcopy(final["figures"])
        refs = verified_pdf_figures({**final, "figures": figures}, request)
        proposed = {op.figure_id: op.kept_figure_id for op in operations}
        if len(proposed) != len(operations):
            raise ValueError("同一图重复排除")
        for fid, ref in refs.items():
            if ref.get("duplicate_origin") == "manual" or (ref.get("duplicate_of")
                    and refs[proposed[fid]]["artifact_id"] != ref["duplicate_of"]):
                raise ValueError("已有关系不一致")
        sources = {item["figure_id"]: item["source_part_id"] for item in request["bundle"]["figure_assets"]}
        if text_pending:
            upstream = [(h.get("figure_id"), h.get("kept_figure_id")) for h in hints
                        if (h.get("kind") == "figure" and h.get("status") == "duplicate"
                            and h.get("has_additions") is False and h.get("source_part_id") and h.get("kept_source_part_id"))]
            if len(upstream) != len(proposed) or set(upstream) != set(proposed.items()):
                raise ValueError("文字待核实时每个图对必须有独立的上游核对记录")
        for hint in hints:
            if hint.get("kind") != "figure":
                continue
            fid, kept = hint.get("figure_id"), hint.get("kept_figure_id")
            if (hint.get("status") == "duplicate" and (
                    fid not in proposed or proposed[fid] != kept
                    or hint.get("source_part_id", sources[fid]) != sources[fid]
                    or hint.get("kept_source_part_id", sources[kept]) != sources[kept])
                    or hint.get("status") == "distinct" and fid in proposed
                    or hint.get("has_additions") and (fid in proposed or fid in proposed.values())):
                raise ValueError("原图核对结果与拟排除图不一致")
        for op in operations:
            if not op.proves_pair():
                raise ValueError("未举证或有新增标注")
            ref = refs[op.figure_id]
            if not ref.get("duplicate_of"):
                ref.update(duplicate_of=refs[op.kept_figure_id]["artifact_id"],
                           duplicate_reason=op.reason.strip(), duplicate_origin="ai")
        validate_duplicate_relations(
            figures, options_json=final.get("options_json"), figure_refs=request["bundle"]["figure_assets"],
            text_fields=[
                final.get(key)
                for key in ("stem_text", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text", "formulas")
            ],
        )
    except (KeyError, TypeError, ValueError):
        issue = {"code": "ai_review_figure_exclusion_unconfirmed", "message": "重印内容或配图排除未获完整证据，保留原图，请人工核对"}
        return replace(decision, status="needs_review", issues=[*decision.issues, issue])
    if figures == final["figures"]:
        return decision
    return replace(decision, corrections={**decision.corrections, "figures": figures})
