"""Shared normalization and source-only construction of review-gated candidates."""

from decimal import Decimal

from app.models import CandidateStatus, QuestionCandidate
from app.services.imports.source_spans import reconstruct_questions
from app.services.questions.fingerprint import question_fingerprint
from app.services.questions.normalization import (
    extract_formulas,
    extract_options,
    normalize_question,
    strip_original_question_no,
)


def normalize_candidate_content(body, question_no=None):
    """对候选题面做规范化，返回规范化结果、选项与公式。"""
    options, formulas = extract_options(body), extract_formulas(body)
    normalized = normalize_question(
        {"stem": strip_original_question_no(body, question_no), "options": options, "formulas": formulas},
        strip_leading_number=False,
    )
    return normalized, options, formulas


def build_split_candidates(
    manifest, validated_spans, artifact_snapshot, split_config, *, plan_hash
):
    """No model-authored prose or locations reach the candidate record."""
    rows = []
    excluded = [
        {"start": r.start, "end": r.end, "reason": item.reason}
        for item, r in zip(
            validated_spans.document.excluded_ranges,
            validated_spans.excluded_ranges,
            strict=True,
        )
    ]
    unmatched = [
        {"start": r.start, "end": r.end, "question_no": number}
        for r, number in zip(
            validated_spans.unmatched_answer_ranges,
            validated_spans.unmatched_answer_question_numbers,
            strict=True,
        )
    ]
    paths = {value: key for key, value in manifest.image_artifacts.items()}
    for order, preview in enumerate(
        reconstruct_questions(manifest, validated_spans), 1
    ):
        content = "\n\n".join([
            *preview["shared_context"],
            strip_original_question_no(preview["stem"], preview["number"]),
        ])
        normalized, options, formulas = normalize_candidate_content(content)
        reasons = sorted(
            {"llm_split_requires_review", *preview["source_quality_issues"]}
        )
        payload = {
            "question_type": normalized.question_type.value,
            "stem": normalized.stem,
            "options": options,
            "formulas": formulas,
        }
        rows.append(
            QuestionCandidate(
                import_job_id=artifact_snapshot.job_id,
                source_order=order,
                question_no=preview["number"],
                page_range=preview["source_page_ids"],
                block_ids=preview["source_block_ids"],
                markdown_span=preview["markdown_span"],
                split_evidence={
                    "strategy": "llm",
                    "content_markdown": "\n\n".join(
                        [
                            *preview["shared_context"],
                            validated_spans.question_ranges[preview["id"]]["stem"].text,
                        ]
                    ),
                    "source_ranges": preview["source_ranges"],
                    "source_artifact_id": manifest.artifact_id,
                    "source_sha256": manifest.source_sha256,
                    "hard_gate_reasons": reasons,
                    "excluded_ranges": excluded,
                    "unmatched_answer_ranges": unmatched,
                    "page_evidence": preview["source_page_ids"],
                    "block_ids": preview["source_block_ids"],
                },
                question_type=normalized.question_type,
                stem_text=normalized.stem,
                options_json=list(options) or None,
                formulas=list(formulas) or None,
                answer_text=preview["answer"],
                solution_text=preview["explanation"],
                figures=[
                    {"path": paths[identity], "artifact_id": identity}
                    for identity in preview["figure_artifact_ids"]
                ]
                or None,
                content_fingerprint=question_fingerprint(payload),
                mineru_metrics=artifact_snapshot.mineru_quality,
                splitting_metrics={
                    "strategy": "llm",
                    "plan_hash": plan_hash,
                    "source_unit_version": split_config.source_unit_version,
                    "chunker_version": split_config.chunker_version,
                    "config_version": split_config.llm_snapshot.config_version,
                },
                completeness_metrics={
                    "stem_chars": len(normalized.stem),
                    "option_count": len(options),
                    "formula_count": len(formulas),
                    "has_page_evidence": bool(preview["source_page_ids"]),
                    "has_block_evidence": bool(preview["source_block_ids"]),
                },
                confidence=Decimal("0.5000"),
                hard_gate_failed=True,
                status=CandidateStatus.review_required,
            )
        )
    return rows
