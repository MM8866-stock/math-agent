"""Versioned selector profiles for ZJW HTML parsing."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SelectorProfile:
    """CSS selectors used by one parser version."""

    version: str
    paper_selector: str
    question_selector: str
    section_selector: str
    answer_selector: str
    solution_selector: str
    detail_table_selector: str


DEFAULT_SELECTOR_PROFILE = SelectorProfile(
    version="zjw-html-v1",
    paper_selector=".zjw-paper, .zjw-handout, main, article",
    question_selector=".zjw-question",
    section_selector=".zjw-section",
    answer_selector=".answer",
    solution_selector=".solution",
    detail_table_selector=".zjw-detail-table",
)
