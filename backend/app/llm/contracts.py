"""Versioned, untrusted-output contracts for production LLM splitting.

These models deliberately describe source *boundaries* only.  They do not
contain fields for model-authored question text, page numbers, HTML, images or
URLs: those values must be reconstructed from the verified source manifest by
the import service.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr


PRODUCTION_SPLIT_SCHEMA_VERSION = "production-split-v1"
"""The immutable response-schema version for production LLM splitting."""

MAX_PRODUCTION_SPLIT_PAYLOAD_BYTES = 1024 * 1024

_UnitId = Annotated[StrictStr, Field(min_length=1, max_length=128)]
_LocalId = Annotated[StrictStr, Field(min_length=1, max_length=64)]
_QuestionId = Annotated[StrictStr, Field(min_length=1, max_length=128)]
_QuestionNo = Annotated[StrictStr, Field(min_length=1, max_length=64)]
_Offset = Annotated[StrictInt, Field(ge=0)]


class _StrictSplitContract(BaseModel):
    """Base model which refuses coercion and unknown LLM response fields."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class SourceAddress(_StrictSplitContract):
    """A Unicode-code-point offset within a source unit.

    Membership in the current source manifest and the upper offset bound are
    deliberately checked by B3's source-span validator, not by this DTO.
    """

    unit_id: _UnitId
    offset: _Offset


class SourceRange(_StrictSplitContract):
    """A half-open range expressed in immutable source-unit coordinates."""

    start_unit_id: _UnitId
    start_offset: _Offset
    end_unit_id: _UnitId
    end_offset: _Offset


class SharedContext(_StrictSplitContract):
    """Source material shared by one or more questions in a window."""

    id: _LocalId
    range: SourceRange


class SplitQuestion(_StrictSplitContract):
    """One question represented exclusively by verified source ranges."""

    id: _QuestionId
    question_no: _QuestionNo | None
    stem_range: SourceRange
    answer_range: SourceRange | None
    solution_range: SourceRange | None
    shared_context_ids: Annotated[
        list[_LocalId], Field(max_length=8, strict=True)
    ]
    complete: StrictBool


class ExcludedRange(_StrictSplitContract):
    """A non-question source range with an explicitly enumerated reason."""

    range: SourceRange
    reason: Literal["header", "footer", "instruction", "unclassified"]


class UnmatchedAnswerRange(_StrictSplitContract):
    """An answer range retained for human association rather than guessed."""

    range: SourceRange
    question_no: _QuestionNo | None


class ProductionSplitDocument(_StrictSplitContract):
    """The complete, versioned LLM response for one production split window."""

    schema_version: Literal["production-split-v1"]
    questions: Annotated[list[SplitQuestion], Field(max_length=100, strict=True)]
    shared_contexts: Annotated[list[SharedContext], Field(max_length=32, strict=True)]
    excluded_ranges: Annotated[list[ExcludedRange], Field(max_length=500, strict=True)]
    unmatched_answer_ranges: Annotated[
        list[UnmatchedAnswerRange], Field(max_length=100, strict=True)
    ]


def parse_production_split_document(payload: str | bytes | bytearray) -> ProductionSplitDocument:
    """Parse one bounded LLM JSON payload without accepting an oversized body.

    The wire-size check belongs next to JSON parsing so callers cannot bypass
    the one-MiB response contract by using Pydantic directly on decoded data.
    Source ownership, range ordering and coverage are intentionally left to
    ``source_spans`` in B3.
    """

    encoded = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    if len(encoded) > MAX_PRODUCTION_SPLIT_PAYLOAD_BYTES:
        raise ValueError(
            "production split payload exceeds "
            f"{MAX_PRODUCTION_SPLIT_PAYLOAD_BYTES} bytes"
        )
    return ProductionSplitDocument.model_validate_json(encoded)


PRODUCTION_SPLIT_JSON_SCHEMA = ProductionSplitDocument.model_json_schema()
"""JSON Schema used for provider capability probes and structured responses."""
