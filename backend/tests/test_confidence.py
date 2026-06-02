"""Unit tests for confidence scoring."""

import pytest
from app.pipeline.confidence import compute_confidence, should_trigger_llm


class TestComputeConfidence:
    def test_perfect_question(self):
        """All bonuses, no penalties → high confidence."""
        score = compute_confidence(
            question_no_detected=True,
            stem_text="已知集合 A={1,2,3}，B={2,3,4}，求 A∩B 的值",
            question_type="choice",
            options_json={"A": "{1}", "B": "{2,3}", "C": "{3,4}", "D": "{1,2,3,4}"},
            answer_text="B",
            solution_text="A∩B={2,3}",
            source_bbox={"x1": 100, "y1": 200, "x2": 900, "y2": 600},
        )
        assert score >= 0.85

    def test_minimal_question(self):
        """No bonuses except number → low confidence."""
        score = compute_confidence(
            question_no_detected=True,
            stem_text="x",  # too short
            question_type="unknown",
        )
        assert score < 0.50

    def test_empty_stem(self):
        score = compute_confidence(stem_text="")
        assert score == 0.0 or score < 0.3

    def test_clamp_low(self):
        """Score should not go below 0."""
        score = compute_confidence(
            question_no_continuous=False,
            stem_text="x",
            question_type="choice",
            options_json={"A": "", "B": "", "C": "", "D": ""},
        )
        assert score >= 0.0

    def test_clamp_high(self):
        """Score should not exceed 1.0."""
        score = compute_confidence(
            question_no_detected=True,
            stem_text="A" * 100,
            question_type="subjective",
            answer_text="yes",
            solution_text="because",
            source_bbox={"x1": 0, "y1": 0, "x2": 1, "y2": 1},
        )
        assert score <= 1.0

    def test_fill_blank_no_options(self):
        """Fill-in-blank gets full option bonus automatically."""
        score = compute_confidence(
            question_no_detected=True,
            stem_text="已知 sin α = 3/5，α∈(0, π/2)，则 cos α = ______",
            question_type="fill_blank",
            answer_text="4/5",
        )
        assert score > 0.5

    def test_discontinuous_penalty(self):
        score_cont = compute_confidence(
            question_no_detected=True,
            stem_text="A reasonable stem with enough content for testing",
            question_no_continuous=True,
        )
        score_disc = compute_confidence(
            question_no_detected=True,
            stem_text="A reasonable stem with enough content for testing",
            question_no_continuous=False,
        )
        assert score_cont > score_disc


class TestShouldTriggerLlm:
    def test_low_confidence_triggers(self):
        assert should_trigger_llm(0.5, "some stem", "choice", None, True)

    def test_high_confidence_no_trigger(self):
        assert not should_trigger_llm(0.9, "good stem", "subjective", None, True)

    def test_empty_stem_triggers(self):
        assert should_trigger_llm(0.9, "", "choice", None, True)

    def test_incomplete_options_triggers(self):
        assert should_trigger_llm(
            0.9, "stem", "choice",
            {"A": "a", "B": "b", "C": "", "D": "d"},
            True,
        )

    def test_discontinuous_triggers(self):
        assert should_trigger_llm(0.9, "good stem", "subjective", None, False)
