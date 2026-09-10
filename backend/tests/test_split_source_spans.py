from __future__ import annotations

import pytest

from app.llm.contracts import ProductionSplitDocument
from app.services.imports.source_spans import (
    SourceManifest,
    SourceSpanValidationError,
    SourceUnit,
    build_source_units,
    reconstruct_questions,
    validate_split_spans,
)


def _range(
    start_unit: str, start: int, end_unit: str | None = None, end: int | None = None
) -> dict:
    return {
        "start_unit_id": start_unit,
        "start_offset": start,
        "end_unit_id": end_unit or start_unit,
        "end_offset": end if end is not None else start,
    }


def _payload(
    *,
    questions: list[dict],
    shared: list[dict] | None = None,
    excluded: list[dict] | None = None,
    unmatched: list[dict] | None = None,
) -> ProductionSplitDocument:
    return ProductionSplitDocument.model_validate(
        {
            "schema_version": "production-split-v1",
            "questions": questions,
            "shared_contexts": shared or [],
            "excluded_ranges": excluded or [],
            "unmatched_answer_ranges": unmatched or [],
        }
    )


def _question(
    identifier: str,
    start: int,
    end: int,
    *,
    number: str | None = None,
    shared: list[str] | None = None,
) -> dict:
    return {
        "id": identifier,
        "question_no": number,
        "stem_range": _range("u000001", start, end=end),
        "answer_range": None,
        "solution_range": None,
        "shared_context_ids": shared or [],
        "complete": True,
    }


def test_two_questions_on_one_line():
    manifest = build_source_units("1.A 2.B")
    spans = validate_split_spans(
        manifest, _payload(questions=[_question("q1", 0, 3), _question("q2", 4, 7)])
    )
    assert [item["stem"] for item in reconstruct_questions(manifest, spans)] == [
        "A",
        "B",
    ]
    assert [spans.question_ranges[key]["stem"].text for key in ("q1", "q2")] == [
        "1.A",
        "2.B",
    ]


def test_unicode_codepoint_offsets():
    manifest = build_source_units("😀x")
    spans = validate_split_spans(manifest, _payload(questions=[_question("q", 0, 2)]))
    assert spans.question_ranges["q"]["stem"].text == "😀x"
    with pytest.raises(SourceSpanValidationError, match="SPLIT_SOURCE_INVALID"):
        validate_split_spans(manifest, _payload(questions=[_question("q", 0, 3)]))


def test_crlf_offsets_preserve_source():
    manifest = build_source_units(
        "1.A\r\n2.B",
        [
            {"text": "1.A\r\n", "page_idx": 0, "id": "a"},
            {"text": "2.B", "page_idx": 0, "id": "b"},
        ],
    )
    assert [unit.absolute_start for unit in manifest.units] == [0, 5]
    payload = _payload(
        questions=[
            {**_question("q1", 0, 5), "stem_range": _range("u000001", 0, end=5)},
            {**_question("q2", 0, 3), "stem_range": _range("u000002", 0, end=3)},
        ]
    )
    assert [
        item["stem"]
        for item in reconstruct_questions(
            manifest, validate_split_spans(manifest, payload)
        )
    ] == ["A", "B"]


def test_unknown_and_crossing_ranges_fail():
    manifest = build_source_units("ABCDEFG")
    unknown = _question("q", 0, 7)
    unknown["stem_range"] = _range("u999999", 0, end=7)
    with pytest.raises(SourceSpanValidationError, match="SPLIT_SOURCE_INVALID"):
        validate_split_spans(manifest, _payload(questions=[unknown]))
    with pytest.raises(SourceSpanValidationError, match="OVERLAPPING_RANGES"):
        validate_split_spans(
            manifest, _payload(questions=[_question("q1", 0, 5), _question("q2", 4, 7)])
        )


def test_non_whitespace_gap_is_reported():
    with pytest.raises(SourceSpanValidationError, match="SPLIT_COVERAGE_GAP"):
        validate_split_spans(
            build_source_units("ABC DEF"), _payload(questions=[_question("q", 0, 3)])
        )


def test_shared_context_is_counted_once():
    manifest = build_source_units("CTX Q1 Q2")
    payload = _payload(
        shared=[{"id": "c", "range": _range("u000001", 0, end=3)}],
        questions=[
            _question("q1", 4, 6, shared=["c"]),
            _question("q2", 7, 9, shared=["c"]),
        ],
    )
    preview = reconstruct_questions(manifest, validate_split_spans(manifest, payload))
    assert [item["shared_context"] for item in preview] == [["CTX"], ["CTX"]]


def test_duplicate_question_numbers_keep_unmatched_answers():
    manifest = build_source_units("1.A 1.B Ans1")
    payload = _payload(
        questions=[_question("a", 0, 3, number="1"), _question("b", 4, 7, number="1")],
        unmatched=[{"range": _range("u000001", 8, end=12), "question_no": "1"}],
    )
    spans = validate_split_spans(manifest, payload)
    preview = reconstruct_questions(manifest, spans)
    assert [item["answer"] for item in preview] == [None, None]
    assert [item.text for item in spans.unmatched_answer_ranges] == ["Ans1"]


def test_figures_require_local_artifact():
    manifest = build_source_units("1. ![](images/a.png)")
    spans = validate_split_spans(
        manifest, _payload(questions=[_question("q", 0, len("1. ![](images/a.png)"))])
    )
    preview = reconstruct_questions(manifest, spans)[0]
    assert preview["requires_manual_review"] is True
    assert preview["source_quality_issues"] == ["missing_local_image_artifact"]


def test_cross_artifact_ranges_fail():
    manifest = SourceManifest(
        None,
        "x",
        "source-units-v1",
        (
            SourceUnit("u000001", 0, "A", artifact_id="one"),
            SourceUnit("u000002", 1, "B", artifact_id="two"),
        ),
    )
    question = _question("q", 0, 1)
    question["stem_range"] = _range("u000001", 0, "u000002", 1)
    with pytest.raises(SourceSpanValidationError, match="SPLIT_SOURCE_INVALID"):
        validate_split_spans(manifest, _payload(questions=[question]))


def test_plain_markdown_units_preserve_line_offsets_and_canonical_version():
    manifest = build_source_units("1.A\r\n2.B\n")
    assert manifest.unit_version == "source-unit-v1"
    assert [
        (unit.unit_id, unit.absolute_start, unit.raw_text) for unit in manifest.units
    ] == [
        ("u000001", 0, "1.A\r\n"),
        ("u000002", 5, "2.B\n"),
    ]


@pytest.mark.parametrize("metadata", [{}, {"page_idx": True}, {"page_no": -1}])
def test_missing_or_invalid_page_metadata_is_not_guessed(metadata):
    manifest = build_source_units("1.A", [{"text": "1.A", **metadata}])
    assert manifest.units[0].verified_page_ids == ()
    preview = reconstruct_questions(
        manifest,
        validate_split_spans(manifest, _payload(questions=[_question("q", 0, 3)])),
    )[0]
    assert preview["source_page_ids"] == preview["source_block_ids"] == []


def test_verified_page_and_block_metadata_reaches_preview():
    manifest = build_source_units(
        "1.A", [{"text": "1.A", "page_idx": 2, "block_id": "b3"}]
    )
    preview = reconstruct_questions(
        manifest,
        validate_split_spans(manifest, _payload(questions=[_question("q", 0, 3)])),
    )[0]
    assert preview["source_page_ids"] == [3]
    assert preview["source_block_ids"] == ["b3"]


def test_unique_question_number_associates_one_separated_answer():
    manifest = build_source_units("1.A Ans1")
    payload = _payload(
        questions=[_question("q", 0, 3, number="1")],
        unmatched=[{"range": _range("u000001", 4, end=8), "question_no": "1"}],
    )
    spans = validate_split_spans(manifest, payload)
    preview = reconstruct_questions(manifest, spans)[0]
    assert preview["answer"] == "Ans1"
    assert preview["source_ranges"]["answer"]["start"] == 4
    assert preview["markdown_span"] == {"start": 0, "end": 3}
    assert spans.unmatched_answer_ranges == ()


def test_ambiguous_separated_answers_remain_unmatched():
    manifest = build_source_units("1.A X Y")
    payload = _payload(
        questions=[_question("q", 0, 3, number="1")],
        unmatched=[
            {"range": _range("u000001", 4, end=5), "question_no": "1"},
            {"range": _range("u000001", 6, end=7), "question_no": "1"},
        ],
    )
    spans = validate_split_spans(manifest, payload)
    assert reconstruct_questions(manifest, spans)[0]["answer"] is None
    assert [item.text for item in spans.unmatched_answer_ranges] == ["X", "Y"]


def test_range_cannot_jump_over_another_artifact():
    manifest = SourceManifest(
        None,
        "x",
        "source-unit-v1",
        (
            SourceUnit("u000001", 0, "A", artifact_id="one"),
            SourceUnit("u000002", 1, "B", artifact_id="two"),
            SourceUnit("u000003", 2, "C", artifact_id="one"),
        ),
    )
    question = _question("q", 0, 1)
    question["stem_range"] = _range("u000001", 0, "u000003", 1)
    with pytest.raises(SourceSpanValidationError, match="SPLIT_SOURCE_INVALID"):
        validate_split_spans(manifest, _payload(questions=[question]))


def test_a_question_that_normalizes_to_empty_is_not_a_valid_preview():
    manifest = build_source_units("1. ")
    spans = validate_split_spans(manifest, _payload(questions=[_question("q", 0, 3)]))
    with pytest.raises(SourceSpanValidationError, match="SPLIT_SOURCE_INVALID"):
        reconstruct_questions(manifest, spans)


def test_shared_material_images_participate_in_source_quality():
    source = "![](images/a.png) Q"
    manifest = build_source_units(source)
    payload = _payload(
        shared=[{"id": "c", "range": _range("u000001", 0, end=17)}],
        questions=[_question("q", 18, 19, shared=["c"])],
    )
    preview = reconstruct_questions(manifest, validate_split_spans(manifest, payload))[
        0
    ]
    assert preview["requires_manual_review"] is True
    assert preview["source_quality_issues"] == ["missing_local_image_artifact"]


def test_remote_image_cannot_be_declared_a_verified_local_artifact():
    source = "Q ![](https://untrusted.example/a.png)"
    manifest = build_source_units(
        source, image_artifacts={"https://untrusted.example/a.png": "figure-1"}
    )
    preview = reconstruct_questions(
        manifest,
        validate_split_spans(
            manifest, _payload(questions=[_question("q", 0, len(source))])
        ),
    )[0]
    assert manifest.units[0].verified_figure_artifact_ids == ()
    assert preview["source_quality_issues"] == ["missing_local_image_artifact"]


def test_reconstructed_questions_follow_source_order_not_response_order():
    manifest = build_source_units("1.A 2.B")
    spans = validate_split_spans(
        manifest, _payload(questions=[_question("q2", 4, 7), _question("q1", 0, 3)])
    )
    assert [item["id"] for item in reconstruct_questions(manifest, spans)] == [
        "q1",
        "q2",
    ]


def test_schema_failure_does_not_use_or_chain_provider_error_text():
    payload = _payload(questions=[_question("q", 0, 3)]).model_dump()
    payload["unexpected"] = "exceeds secret-body-canary"
    with pytest.raises(SourceSpanValidationError) as caught:
        validate_split_spans(build_source_units("1.A"), payload)
    assert caught.value.code == "SPLIT_SCHEMA_INVALID"
    assert caught.value.__cause__ is None
    assert "secret-body-canary" not in str(caught.value)


@pytest.mark.parametrize(
    "owner,expected", [("source-a", ["figure-a"]), ("source-b", [])]
)
def test_local_image_artifact_requires_matching_source_ownership(owner, expected):
    source = "Q ![](images/a.png)"
    manifest = build_source_units(
        source,
        artifact_id="source-a",
        image_artifacts={
            "images/a.png": {"artifact_id": "figure-a", "source_artifact_id": owner},
        },
    )
    assert manifest.artifact_id == "source-a"
    assert manifest.units[0].artifact_id == "source-a"
    preview = reconstruct_questions(
        manifest,
        validate_split_spans(
            manifest, _payload(questions=[_question("q", 0, len(source))])
        ),
    )[0]
    assert preview["figure_artifact_ids"] == expected
    assert preview["source_quality_issues"] == (
        [] if expected else ["missing_local_image_artifact"]
    )


def test_orphan_shared_context_cannot_hide_covered_source():
    manifest = build_source_units("1.A 2.B")
    payload = _payload(
        questions=[_question("q2", 4, 7)],
        shared=[{"id": "c", "range": _range("u000001", 0, end=3)}],
    )
    with pytest.raises(SourceSpanValidationError, match="SPLIT_SOURCE_INVALID"):
        validate_split_spans(manifest, payload)


def test_direct_answer_cannot_bypass_duplicate_source_numbers():
    manifest = build_source_units("1.A 1.B Ans1")
    first = _question("q1", 0, 3, number="1")
    first["answer_range"] = _range("u000001", 8, end=12)
    spans = validate_split_spans(
        manifest, _payload(questions=[first, _question("q2", 4, 7, number="1")])
    )
    assert [item["answer"] for item in reconstruct_questions(manifest, spans)] == [
        None,
        None,
    ]
    assert [item.text for item in spans.unmatched_answer_ranges] == ["Ans1"]


def test_model_question_numbers_do_not_override_source_numbers():
    manifest = build_source_units("1.A 2.B Ans2")
    payload = _payload(
        questions=[
            _question("q1", 0, 3, number="2"),
            _question("q2", 4, 7, number="1"),
        ],
        unmatched=[{"range": _range("u000001", 8, end=12), "question_no": "2"}],
    )
    spans = validate_split_spans(manifest, payload)
    preview = reconstruct_questions(manifest, spans)
    assert [item["number"] for item in preview] == ["1", "2"]
    assert [item["answer"] for item in preview] == [None, "Ans2"]


def test_direct_and_unmatched_answers_share_one_uniqueness_check():
    manifest = build_source_units("1.Q 1.B 1.C")
    question = _question("q", 0, 3, number="1")
    question["answer_range"] = _range("u000001", 4, end=7)
    payload = _payload(
        questions=[question],
        unmatched=[
            {"range": _range("u000001", 8, end=11), "question_no": "1"},
        ],
    )
    spans = validate_split_spans(manifest, payload)
    assert reconstruct_questions(manifest, spans)[0]["answer"] is None
    assert [item.text for item in spans.unmatched_answer_ranges] == ["1.B", "1.C"]


def test_unique_direct_answer_still_has_verified_source_evidence():
    manifest = build_source_units("1.A Ans1")
    question = _question("q", 0, 3, number="1")
    question["answer_range"] = _range("u000001", 4, end=8)
    spans = validate_split_spans(manifest, _payload(questions=[question]))
    assert reconstruct_questions(manifest, spans)[0]["answer"] == "Ans1"
    assert spans.unmatched_answer_ranges == ()


def test_unverifiable_question_numbers_leave_answers_unmatched():
    manifest = build_source_units("A B Ans1")
    spans = validate_split_spans(
        manifest,
        _payload(
            questions=[
                _question("q1", 0, 1, number="1"),
                _question("q2", 2, 3, number="2"),
            ],
            unmatched=[{"range": _range("u000001", 4, end=8), "question_no": "1"}],
        ),
    )
    preview = reconstruct_questions(manifest, spans)
    assert [item["number"] for item in preview] == [None, None]
    assert [item["answer"] for item in preview] == [None, None]
    assert [item.text for item in spans.unmatched_answer_ranges] == ["Ans1"]


def test_model_answer_number_does_not_override_source_number():
    manifest = build_source_units("1.A Ans2")
    spans = validate_split_spans(
        manifest,
        _payload(
            questions=[_question("q", 0, 3, number="1")],
            unmatched=[{"range": _range("u000001", 4, end=8), "question_no": "1"}],
        ),
    )
    assert reconstruct_questions(manifest, spans)[0]["answer"] is None
    assert spans.unmatched_answer_question_numbers == ("2",)


def test_misassigned_direct_answer_is_retained_for_human_association():
    manifest = build_source_units("1.A 2.B Ans2")
    first = _question("q1", 0, 3, number="1")
    first["answer_range"] = _range("u000001", 8, end=12)
    spans = validate_split_spans(
        manifest, _payload(questions=[first, _question("q2", 4, 7, number="2")])
    )
    assert [item["answer"] for item in reconstruct_questions(manifest, spans)] == [
        None,
        None,
    ]
    assert [item.text for item in spans.unmatched_answer_ranges] == ["Ans2"]


def test_duplicate_source_numbers_cannot_be_disambiguated_by_model_labels():
    manifest = build_source_units("1.A 1.B Ans1")
    spans = validate_split_spans(
        manifest,
        _payload(
            questions=[
                _question("q1", 0, 3, number="1"),
                _question("q2", 4, 7, number="2"),
            ],
            unmatched=[{"range": _range("u000001", 8, end=12), "question_no": "1"}],
        ),
    )
    assert [item["answer"] for item in reconstruct_questions(manifest, spans)] == [
        None,
        None,
    ]
    assert [item.text for item in spans.unmatched_answer_ranges] == ["Ans1"]


@pytest.mark.parametrize("answer", ["1", "1.5", "1:2", "答案：1", "Ans1.5"])
def test_numeric_answer_values_are_not_question_number_evidence(answer):
    source = "1.A " + answer
    spans = validate_split_spans(
        build_source_units(source),
        _payload(
            questions=[_question("q", 0, 3, number="1")],
            unmatched=[
                {"range": _range("u000001", 4, end=len(source)), "question_no": "1"}
            ],
        ),
    )
    assert spans.question_ranges["q"]["answer"] is None
    assert spans.unmatched_answer_question_numbers == (None,)


@pytest.mark.parametrize(
    "source,stem_end,total,number",
    [
        ("１．A Ans1", 3, 8, "1"),
        ("第1题A Ans1", 4, 9, "1"),
        ("(1)A Ans1", 4, 9, "1"),
        ("一、A 一、B", 3, 7, "一"),
    ],
)
def test_explicit_source_labels_are_canonicalized_without_changing_offsets(
    source, stem_end, total, number
):
    manifest = build_source_units(source)
    spans = validate_split_spans(
        manifest,
        _payload(
            questions=[_question("q", 0, stem_end, number="999")],
            unmatched=[
                {
                    "range": _range("u000001", stem_end + 1, end=total),
                    "question_no": "999",
                }
            ],
        ),
    )
    assert reconstruct_questions(manifest, spans)[0]["number"] == number
    assert spans.question_ranges["q"]["answer"] is not None
    assert spans.question_ranges["q"]["stem"].end == stem_end
    assert "".join(unit.raw_text for unit in manifest.units) == source
