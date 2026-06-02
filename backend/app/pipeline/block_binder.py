"""JSONBlockBinder — bind question candidates to OCR blocks using composite scoring.

Composite scoring formula:
  binding_score = 0.40 * text_similarity
               + 0.25 * token_overlap
               + 0.20 * reading_order_proximity
               + 0.15 * page_position_prior

Status thresholds:
  >= 0.85  → success
  0.60~0.85 → low_confidence
  < 0.60   → failed
"""

import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.pipeline.markdown_splitter import QuestionCandidate

logger = logging.getLogger(__name__)


@dataclass
class BindingResult:
    """Result of binding a question candidate to OCR blocks."""
    candidate_id: str
    source_block_ids: list[str] = field(default_factory=list)
    source_bbox: dict[str, Any] | None = None
    source_pages: list[dict[str, Any]] = field(default_factory=list)
    figures: list[str] = field(default_factory=list)
    formulas: list[dict[str, Any]] = field(default_factory=list)
    binding_score: float = 0.0
    binding_status: str = "failed"  # success / low_confidence / failed
    binding_detail: dict[str, Any] = field(default_factory=dict)


# ============================================================================
# Text similarity functions
# ============================================================================

def _normalize_text(text: str) -> str:
    """Normalize text for comparison: lowercase, strip whitespace and LaTeX."""
    text = re.sub(r"\$[^$]*\$", "", text)  # remove LaTeX
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text


def _tokenize(text: str) -> set[str]:
    """Simple character-level tokenization for CJK + word-level for latin."""
    normalized = _normalize_text(text)
    # Split on spaces and punctuation
    tokens = set(re.findall(r"[\u4e00-\u9fff]|[a-z0-9]+", normalized))
    return tokens


def _text_similarity(a: str, b: str) -> float:
    """Normalized text similarity (0~1) using character overlap."""
    na, nb = _normalize_text(a), _normalize_text(b)
    if not na or not nb:
        return 0.0
    # Use longest common subsequence ratio approximation
    shorter = min(len(na), len(nb))
    longer = max(len(na), len(nb))
    if longer == 0:
        return 0.0
    # Simple Jaccard on character bigrams
    def bigrams(s):
        return set(s[i:i+2] for i in range(len(s) - 1))
    bg_a, bg_b = bigrams(na), bigrams(nb)
    if not bg_a or not bg_b:
        return 0.0
    intersection = bg_a & bg_b
    union = bg_a | bg_b
    return len(intersection) / len(union) if union else 0.0


def _token_overlap(a: str, b: str) -> float:
    """Token overlap ratio (0~1)."""
    tokens_a = _tokenize(a)
    tokens_b = _tokenize(b)
    if not tokens_a or not tokens_b:
        return 0.0
    intersection = tokens_a & tokens_b
    return len(intersection) / max(len(tokens_a), len(tokens_b))


def _reading_order_proximity(
    candidate_lines: tuple[int, int],
    block_order: int,
    total_blocks: int,
) -> float:
    """Reading order proximity score (0~1).

    Higher when block's reading order is close to candidate's line range.
    """
    if total_blocks <= 0:
        return 0.5
    # Map candidate line range to approximate block order range
    mid_line = (candidate_lines[0] + candidate_lines[1]) / 2
    # Normalize both to [0, 1]
    norm_block = block_order / total_blocks if total_blocks > 1 else 0.5
    norm_line = mid_line / (candidate_lines[1] + 1) if candidate_lines[1] > 0 else 0.5
    # Score: 1 - abs difference (closer = higher)
    diff = abs(norm_block - norm_line)
    return max(0.0, 1.0 - diff * 2)


def _page_position_prior(page_no: int, total_pages: int) -> float:
    """Page position prior (0~1). Questions are more likely in the middle of docs."""
    if total_pages <= 1:
        return 1.0
    # Simple bell curve centered at 50% of the document
    normalized = page_no / total_pages
    return max(0.0, 1.0 - abs(normalized - 0.5) * 1.5)


# ============================================================================
# Main binder
# ============================================================================

def bind_questions(
    candidates: list[QuestionCandidate],
    ocr_blocks: list[dict[str, Any]],
    total_pages: int = 1,
) -> list[BindingResult]:
    """Bind question candidates to OCR blocks.

    Args:
        candidates: Questions from MarkdownQuestionSplitter.
        ocr_blocks: List of OCR block dicts with keys:
            id, page_no, text, markdown_text, bbox, reading_order, block_type,
            asset_path.
        total_pages: Total number of pages in the document.

    Returns:
        List of BindingResult, one per candidate.
    """
    if not ocr_blocks:
        # No blocks to bind to — return failed for all
        return [
            BindingResult(
                candidate_id=c.candidate_id,
                binding_status="failed",
                binding_score=0.0,
            )
            for c in candidates
        ]

    total_blocks = len(ocr_blocks)
    results: list[BindingResult] = []

    for candidate in candidates:
        result = _bind_single(candidate, ocr_blocks, total_blocks, total_pages)
        results.append(result)

    logger.info(
        "Bound %d candidates: %d success, %d low_confidence, %d failed",
        len(results),
        sum(1 for r in results if r.binding_status == "success"),
        sum(1 for r in results if r.binding_status == "low_confidence"),
        sum(1 for r in results if r.binding_status == "failed"),
    )
    return results


def _bind_single(
    candidate: QuestionCandidate,
    blocks: list[dict[str, Any]],
    total_blocks: int,
    total_pages: int,
) -> BindingResult:
    """Bind a single candidate to the best matching blocks."""
    candidate_text = candidate.raw_markdown
    candidate_lines = (candidate.source_line_start, candidate.source_line_end)

    best_score = 0.0
    best_block_ids: list[str] = []
    best_bboxes: list[dict] = []
    best_detail: dict[str, Any] = {}

    # Score each block against the candidate
    scored_blocks: list[tuple[float, dict]] = []
    for block in blocks:
        block_text = block.get("text", "") or block.get("markdown_text", "") or ""

        text_sim = _text_similarity(candidate_text, block_text)
        tok_overlap = _token_overlap(candidate_text, block_text)
        order_prox = _reading_order_proximity(
            candidate_lines,
            block.get("reading_order", 0),
            total_blocks,
        )
        pos_prior = _page_position_prior(block.get("page_no", 1), total_pages)

        composite = (
            0.40 * text_sim
            + 0.25 * tok_overlap
            + 0.20 * order_prox
            + 0.15 * pos_prior
        )
        scored_blocks.append((composite, block))

    # Sort by score descending
    scored_blocks.sort(key=lambda x: x[0], reverse=True)

    # Collect top blocks above threshold
    matching_blocks = []
    for score, block in scored_blocks:
        if score < 0.1:
            break
        matching_blocks.append((score, block))

    if not matching_blocks:
        return BindingResult(
            candidate_id=candidate.candidate_id,
            binding_status="failed",
            binding_score=0.0,
        )

    # Aggregate results from matching blocks
    block_ids = [str(b.get("id", "")) for _, b in matching_blocks[:5]]  # top 5
    bboxes = [b.get("bbox") for _, b in matching_blocks[:5] if b.get("bbox")]

    # Compute aggregated score (average of top blocks)
    top_scores = [s for s, _ in matching_blocks[:5]]
    avg_score = sum(top_scores) / len(top_scores) if top_scores else 0.0

    # Collect figures and formulas
    figures = []
    formulas = []
    for _, b in matching_blocks[:5]:
        bt = b.get("block_type", "")
        if bt == "image" and b.get("asset_path"):
            figures.append(b["asset_path"])
        elif bt == "formula":
            formulas.append({
                "block_id": str(b.get("id", "")),
                "text": b.get("text", ""),
                "asset_path": b.get("asset_path"),
            })

    # Aggregate bbox (use the first matching block's bbox)
    source_bbox = bboxes[0] if bboxes else None

    # Build source_pages
    pages_seen: dict[int, dict] = {}
    for _, b in matching_blocks[:5]:
        pn = b.get("page_no", 1)
        if pn not in pages_seen:
            pages_seen[pn] = {"page_no": pn, "bbox": b.get("bbox")}
    source_pages = list(pages_seen.values())

    # Detail for debugging
    detail = {
        "top_score": top_scores[0] if top_scores else 0.0,
        "avg_score": avg_score,
        "num_matching_blocks": len(matching_blocks),
        "text_similarity": _text_similarity(
            candidate_text, matching_blocks[0][1].get("text", "")
        ) if matching_blocks else 0.0,
        "token_overlap": _token_overlap(
            candidate_text, matching_blocks[0][1].get("text", "")
        ) if matching_blocks else 0.0,
    }

    # Determine status
    if avg_score >= 0.85:
        status = "success"
    elif avg_score >= 0.60:
        status = "low_confidence"
    else:
        status = "failed"

    return BindingResult(
        candidate_id=candidate.candidate_id,
        source_block_ids=block_ids,
        source_bbox=source_bbox,
        source_pages=source_pages,
        figures=figures,
        formulas=formulas,
        binding_score=round(avg_score, 4),
        binding_status=status,
        binding_detail=detail,
    )
