"""Route ZJW documents to the correct split strategy."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.models.ocr_block import OcrBlock
from app.models.zjw_source_question import ZjwSourceQuestion
from app.services.zjw.handout_llm_splitter import (
    HandoutLlmSplitCall,
    HandoutSplitRequest,
    split_handout_with_llm,
)
from app.services.zjw.paper_rule_splitter import ZjwRuleSplitMatch, split_pure_paper_questions


SplitRoute = Literal["paper_rule", "handout_llm"]


@dataclass(frozen=True)
class ZjwSplitRequest:
    """Input for strategy routing."""

    document_type: str
    split_strategy: str
    source_questions: list[ZjwSourceQuestion]
    full_markdown: str
    ocr_blocks: list[OcrBlock]


@dataclass(frozen=True)
class ZjwRoutedSplit:
    """Output of one routed split attempt."""

    route: SplitRoute
    matches: list[ZjwRuleSplitMatch]
    report: dict


def choose_zjw_split_route(document_type: str, split_strategy: str) -> SplitRoute:
    """Choose the ZJW split route from document type and requested strategy."""

    if document_type == "handout":
        return "handout_llm"
    if document_type == "pure_paper" and split_strategy == "rule":
        return "paper_rule"
    if document_type == "pure_paper" and split_strategy in {"llm", "hybrid"}:
        raise ValueError("ZJW pure_paper does not allow default LLM splitting")
    return "paper_rule"


def run_zjw_split(
    request: ZjwSplitRequest,
    *,
    handout_llm_splitter: HandoutLlmSplitCall | None = None,
) -> ZjwRoutedSplit:
    """Run the selected ZJW split strategy."""

    route = choose_zjw_split_route(request.document_type, request.split_strategy)
    if route == "paper_rule":
        result = split_pure_paper_questions(
            source_questions=request.source_questions,
            full_markdown=request.full_markdown,
            ocr_blocks=request.ocr_blocks,
        )
        return ZjwRoutedSplit(route=route, matches=result.matches, report=result.report)

    matches = split_handout_with_llm(
        HandoutSplitRequest(markdown=request.full_markdown),
        llm_splitter=handout_llm_splitter,
    )
    return ZjwRoutedSplit(
        route=route,
        matches=matches,
        report={"strategy": "llm", "expected": len(request.source_questions), "matched": len(matches)},
    )
