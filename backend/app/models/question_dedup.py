"""正式题自动化查重归并的配置、执行账本、语义裁决缓存与冲突队列模型。"""

from __future__ import annotations

from datetime import datetime
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

DEDUP_RUN_MODES = frozenset({"preview", "apply", "patrol"})
DEDUP_RUN_STATUSES = frozenset({"running", "succeeded", "failed"})
DEDUP_VERDICT_SOURCES = frozenset({"llm", "human"})
DEDUP_FINAL_DECISIONS = frozenset({"auto_merge", "distinct_variant", "needs_human_review"})
DEDUP_CASE_STATUSES = frozenset({"awaiting_review", "resolved_merged", "resolved_distinct", "stale"})
DEDUP_CONFLICT_TYPES = frozenset(
    {"answer_conflict", "formula_conflict", "stem_ambiguous", "multi_human_conflict"}
)


class QuestionDedupConfig(Base):
    """全局唯一的正式题自动查重归并策略与配额开关（职责解耦，支持局部更新）。"""

    __tablename__ = "question_dedup_config"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_question_dedup_config_singleton"),
        CheckConstraint(
            "daily_llm_limit >= 1 AND daily_llm_limit <= 5000",
            name="ck_question_dedup_config_daily_llm_limit",
        ),
        CheckConstraint(
            "batch_group_limit >= 10 AND batch_group_limit <= 5000",
            name="ck_question_dedup_config_batch_group_limit",
        ),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1, server_default=text("1"))
    patrol_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false"),
    )
    llm_adjudication_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false"),
    )
    allow_incomplete_answer_merge: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true"),
    )
    auto_backfill_assessments: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true"),
    )
    model_binding_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("model_bindings.id", ondelete="SET NULL"), nullable=True,
    )
    daily_llm_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=200, server_default=text("200"),
    )
    batch_group_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=500, server_default=text("500"),
    )
    last_patrol_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now(), server_default=func.now(),
    )


class QuestionDedupRun(Base):
    """每次扫描预演、手动归并或后台自动巡检的执行账本，部分唯一索引保证全局单活。"""

    __tablename__ = "question_dedup_runs"
    __table_args__ = (
        CheckConstraint(
            "mode IN ('preview', 'apply', 'patrol')",
            name="ck_question_dedup_runs_mode",
        ),
        CheckConstraint(
            "status IN ('running', 'succeeded', 'failed')",
            name="ck_question_dedup_runs_status",
        ),
        Index(
            "uq_question_dedup_runs_active",
            text("(1)"),
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
        Index("idx_question_dedup_runs_started_at", text("started_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running", server_default=text("'running'"))
    triggered_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    scanned_questions: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    candidate_groups: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    deterministic_merged_groups: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    llm_adjudicated_groups: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    llm_merged_groups: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    archived_questions: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    routed_to_review_groups: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    marked_distinct_groups: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    skipped_busy_groups: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    summary_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"),
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now(), server_default=func.now(),
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class QuestionDedupVerdict(Base):
    """按成员内容摘要幂等缓存的语义裁决与人工判异结果，避免重复付费调用或反复打扰。"""

    __tablename__ = "question_dedup_verdicts"
    __table_args__ = (
        CheckConstraint(
            "source IN ('llm', 'human')",
            name="ck_question_dedup_verdicts_source",
        ),
        CheckConstraint(
            "stem_relation IN ('identical', 'variant', 'uncertain')",
            name="ck_question_dedup_verdicts_stem_relation",
        ),
        CheckConstraint(
            "formula_status IN ('compatible', 'extra_condition_or_conflict', 'uncertain')",
            name="ck_question_dedup_verdicts_formula_status",
        ),
        CheckConstraint(
            "answer_relation IN ('equivalent', 'compatible_omission', 'conflict_or_error', 'no_dual_answers', 'uncertain')",
            name="ck_question_dedup_verdicts_answer_relation",
        ),
        CheckConstraint(
            "final_decision IN ('auto_merge', 'distinct_variant', 'needs_human_review')",
            name="ck_question_dedup_verdicts_final_decision",
        ),
        Index("uq_question_dedup_verdict_hash", "group_input_hash", unique=True),
        Index("idx_question_dedup_verdict_cluster", "cluster_key"),
        Index("idx_question_dedup_verdict_source_created", "source", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    group_input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    cluster_key: Mapped[str] = mapped_column(String(64), nullable=False)
    member_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    stem_relation: Mapped[str] = mapped_column(String(24), nullable=False)
    formula_status: Mapped[str] = mapped_column(String(32), nullable=False)
    answer_relation: Mapped[str] = mapped_column(String(32), nullable=False)
    final_decision: Mapped[str] = mapped_column(String(24), nullable=False)
    preferred_question_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default=text("''"))
    model_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now(), server_default=func.now(),
    )


class QuestionDedupCase(Base):
    """网页端冲突与疑难裁决队列，仅收录真实冲突、疑似错题或边界存疑组。"""

    __tablename__ = "question_dedup_cases"
    __table_args__ = (
        CheckConstraint(
            "status IN ('awaiting_review', 'resolved_merged', 'resolved_distinct', 'stale')",
            name="ck_question_dedup_cases_status",
        ),
        CheckConstraint(
            "conflict_type IN ('answer_conflict', 'formula_conflict', 'stem_ambiguous', 'multi_human_conflict')",
            name="ck_question_dedup_cases_conflict_type",
        ),
        Index("uq_question_dedup_case_input_hash", "group_input_hash", unique=True),
        Index("idx_question_dedup_cases_status_created", "status", text("created_at DESC")),
        Index("idx_question_dedup_cases_cluster", "cluster_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cluster_key: Mapped[str] = mapped_column(String(64), nullable=False)
    group_input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="awaiting_review", server_default=text("'awaiting_review'"),
    )
    conflict_type: Mapped[str] = mapped_column(String(32), nullable=False)
    member_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    question_numbers: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    suggested_winner_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    ai_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"),
    )
    resolved_winner_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now(), server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now(), server_default=func.now(),
    )
