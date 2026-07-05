"""LLM-assisted split boundary for handout-style ZJW documents."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from app.services.zjw.paper_rule_splitter import ZjwRuleSplitMatch


class ZjwHandoutSplitError(RuntimeError):
    """Raised when handout splitting is requested without an LLM boundary."""


HandoutLlmSplitCall = Callable[[str], list[ZjwRuleSplitMatch]]


@dataclass(frozen=True)
class HandoutSplitRequest:
    """Input needed by a handout LLM splitter."""

    markdown: str
    document_type: str = "handout"
    split_strategy: str = "llm"


def split_handout_with_llm(
    request: HandoutSplitRequest,
    *,
    llm_splitter: HandoutLlmSplitCall | None,
) -> list[ZjwRuleSplitMatch]:
    """Run the explicit handout LLM split boundary."""

    if llm_splitter is None:
        raise ZjwHandoutSplitError("handout split requires an explicit LLM splitter")
    return llm_splitter(request.markdown)
