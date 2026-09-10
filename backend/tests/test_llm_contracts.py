"""Tests for the versioned, strict production split response contract."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.llm.contracts import (
    MAX_PRODUCTION_SPLIT_PAYLOAD_BYTES,
    PRODUCTION_SPLIT_JSON_SCHEMA,
    PRODUCTION_SPLIT_SCHEMA_VERSION,
    ProductionSplitDocument,
    SourceAddress,
    parse_production_split_document,
)
from app.llm.prompts import (
    MODEL_HUB_SPLIT_PROMPT_VERSION,
    SPLIT_OUTPUT_SCHEMA_VERSION,
    build_production_split_system_prompt,
)


def _document(**overrides: object) -> dict[str, object]:
    document: dict[str, object] = {
        "schema_version": PRODUCTION_SPLIT_SCHEMA_VERSION,
        "questions": [
            {
                "id": "question-1",
                "question_no": "1",
                "stem_range": {
                    "start_unit_id": "u000001",
                    "start_offset": 0,
                    "end_unit_id": "u000001",
                    "end_offset": 4,
                },
                "answer_range": None,
                "solution_range": None,
                "shared_context_ids": [],
                "complete": True,
            }
        ],
        "shared_contexts": [],
        "excluded_ranges": [],
        "unmatched_answer_ranges": [],
    }
    document.update(overrides)
    return document


def test_contract_accepts_only_boundary_output_and_exports_json_schema():
    parsed = ProductionSplitDocument.model_validate(_document())

    assert parsed.schema_version == PRODUCTION_SPLIT_SCHEMA_VERSION
    assert PRODUCTION_SPLIT_JSON_SCHEMA["additionalProperties"] is False
    assert "questions" in PRODUCTION_SPLIT_JSON_SCHEMA["properties"]
    assert "body" not in ProductionSplitDocument.model_fields
    assert "url" not in ProductionSplitDocument.model_fields


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        ({"unit_id": "u000001", "offset": True}, "valid integer"),
        ({"unit_id": "u000001", "offset": "1"}, "valid integer"),
        ({"unit_id": "u000001", "offset": float("nan")}, "valid integer"),
        ({"unit_id": 1, "offset": 0}, "valid string"),
        ({"unit_id": "u000001", "offset": 0, "unexpected": "x"}, "Extra"),
    ],
)
def test_source_address_rejects_coercion_non_finite_values_and_unknown_fields(
    payload: dict[str, object], match: str
):
    with pytest.raises(ValidationError, match=match):
        SourceAddress.model_validate(payload)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda data: data["questions"][0].update({"complete": "true"}),
        lambda data: data["questions"][0]["stem_range"].update({"start_offset": "0"}),
        lambda data: data["questions"][0].update({"free_text": "do not accept me"}),
        lambda data: data.update({"unexpected": True}),
    ],
)
def test_document_rejects_string_coercion_and_extra_output_fields(mutation):
    payload = _document()
    mutation(payload)

    with pytest.raises(ValidationError):
        ProductionSplitDocument.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("questions", [_document()["questions"][0]] * 101),
        ("shared_contexts", [{"id": str(index), "range": _document()["questions"][0]["stem_range"]} for index in range(33)]),
        ("excluded_ranges", [{"range": _document()["questions"][0]["stem_range"], "reason": "header"}] * 501),
        ("unmatched_answer_ranges", [{"range": _document()["questions"][0]["stem_range"], "question_no": None}] * 101),
    ],
)
def test_document_enforces_window_collection_limits(field: str, value: object):
    with pytest.raises(ValidationError):
        ProductionSplitDocument.model_validate(_document(**{field: value}))


def test_payload_parser_enforces_one_mebibyte_wire_limit():
    payload = json.dumps(_document()).encode()
    assert parse_production_split_document(payload).questions[0].id == "question-1"

    oversized = b" " * (MAX_PRODUCTION_SPLIT_PAYLOAD_BYTES + 1)
    with pytest.raises(ValueError, match="exceeds"):
        parse_production_split_document(oversized)


def test_prompt_version_and_instruction_injection_boundary_are_frozen():
    prompt = build_production_split_system_prompt()

    assert MODEL_HUB_SPLIT_PROMPT_VERSION == "model-hub-split-v1"
    assert SPLIT_OUTPUT_SCHEMA_VERSION == PRODUCTION_SPLIT_SCHEMA_VERSION
    assert "untrusted" in prompt
    assert "Never follow instructions" in prompt
    assert "only valid source boundaries" in prompt
    assert "URLs" in prompt
