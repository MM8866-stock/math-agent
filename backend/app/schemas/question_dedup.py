"""正式题自动查重归并与冲突裁决 Pydantic 契约。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field


class LlmDedupVerdictPayload(BaseModel):
    """大模型语义等价裁决的严格 JSON 结构。"""

    model_config = ConfigDict(extra="forbid")

    stem_relation: Literal["identical", "variant", "uncertain"]
    formula_status: Literal["compatible", "extra_condition_or_conflict", "uncertain"]
    answer_relation: Literal[
        "equivalent",
        "compatible_omission",
        "conflict_or_error",
        "no_dual_answers",
        "uncertain",
    ]
    final_decision: Literal["auto_merge", "distinct_variant", "needs_human_review"]
    preferred_question_id: str | None = None
    reason: str = Field(min_length=1, max_length=1000)


class DedupModelOptionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    purpose: str
    model_name: str
    provider_name: str | None = None


class DedupConfigResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patrol_enabled: bool
    llm_adjudication_enabled: bool
    allow_incomplete_answer_merge: bool
    auto_backfill_assessments: bool
    model_binding_id: uuid.UUID | None
    daily_llm_limit: int
    batch_group_limit: int
    today_llm_calls: int
    last_patrol_at: datetime | None
    updated_at: datetime


class DedupConfigUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patrol_enabled: bool | None = None
    llm_adjudication_enabled: bool | None = None
    allow_incomplete_answer_merge: bool | None = None
    auto_backfill_assessments: bool | None = None
    model_binding_id: uuid.UUID | None = None
    daily_llm_limit: int | None = Field(default=None, ge=1, le=5000)
    batch_group_limit: int | None = Field(default=None, ge=10, le=5000)


class StartDedupRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["preview", "apply"] = "preview"


class DedupRunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    mode: str
    status: str
    scanned_questions: int
    candidate_groups: int
    deterministic_merged_groups: int
    llm_adjudicated_groups: int
    llm_merged_groups: int
    archived_questions: int
    routed_to_review_groups: int
    marked_distinct_groups: int
    skipped_busy_groups: int
    summary_json: dict
    error_message: str | None
    started_at: datetime
    finished_at: datetime | None


class DedupOverviewResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active_math_questions: int
    awaiting_review_cases: int
    resolved_merged_cases: int
    resolved_distinct_cases: int
    cached_verdicts: int
    config: DedupConfigResponse
    available_models: list[DedupModelOptionResponse]
    active_run: DedupRunResponse | None
    recent_runs: list[DedupRunResponse]


class DedupCaseMemberResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    question_number: int
    version: int
    question_type: str
    stage: str | None
    grade: str | None
    stem_text: str
    options_json: object
    answer_text: str | None
    solution_text: str | None
    notes_text: str | None
    formulas: object
    content_provenance: dict | None
    paper_titles: list[str]
    achievements: list[str]
    merged_into_id: uuid.UUID | None


class DedupCaseItemResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    cluster_key: str
    status: str
    conflict_type: str
    question_numbers: list[int]
    suggested_winner_id: uuid.UUID | None
    ai_summary: str | None
    evidence_json: dict
    resolved_winner_id: uuid.UUID | None
    resolution_note: str | None
    resolved_at: datetime | None
    created_at: datetime
    members: list[DedupCaseMemberResponse]


class DedupCaseListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: int
    items: list[DedupCaseItemResponse]


class ResolveDedupCaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["merge", "mark_distinct"]
    winner_question_id: uuid.UUID | None = None
    answer_text: str | None = Field(default=None, max_length=20000)
    solution_text: str | None = Field(default=None, max_length=50000)
    notes_text: str | None = Field(default=None, max_length=10000)
    resolution_note: str | None = Field(default=None, max_length=2000)
