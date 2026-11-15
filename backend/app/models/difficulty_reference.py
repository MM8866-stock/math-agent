"""Owner-private development references and append-only human review receipts."""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index,
    Integer, String, Text, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class DifficultyReferenceRequest(Base):
    """Durable create results, including empty requests and historical set IDs."""

    __tablename__ = "difficulty_reference_requests"
    __table_args__ = (
        UniqueConstraint("owner_id", "request_key", name="uq_difficulty_reference_requests_owner_key"),
        CheckConstraint("input_hash ~ '^[0-9a-f]{64}$'", name="ck_difficulty_reference_requests_input_hash"),
        CheckConstraint("seed ~ '^[0-9a-f]{64}$'", name="ck_difficulty_reference_requests_seed"),
        CheckConstraint("result_status IN ('complete', 'partial', 'empty')", name="ck_difficulty_reference_requests_status"),
        CheckConstraint(
            "(result_status = 'empty' AND set_id IS NULL) OR "
            "(result_status IN ('complete', 'partial') AND set_id IS NOT NULL)",
            name="ck_difficulty_reference_requests_result",
        ),
        CheckConstraint("jsonb_typeof(result_json) = 'object'", name="ck_difficulty_reference_requests_result_json"),
        Index("idx_difficulty_reference_requests_set", "set_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    request_key: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    seed: Mapped[str] = mapped_column(String(64), nullable=False)
    result_status: Mapped[str] = mapped_column(String(16), nullable=False)
    # A historical receipt must not depend on a live reference-set row.
    set_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    result_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class DifficultyReferenceSet(Base):
    """Immutable development-purpose content owned only by its creator."""

    __tablename__ = "difficulty_reference_sets"
    __table_args__ = (
        CheckConstraint("course_scope IN ('hs_required', 'hs_required_plus_selective')", name="ck_difficulty_reference_sets_course"),
        CheckConstraint("purpose = 'development'", name="ck_difficulty_reference_sets_purpose"),
        CheckConstraint("sampling_version = 'reference-v1'", name="ck_difficulty_reference_sets_sampling_version"),
        CheckConstraint("seed ~ '^[0-9a-f]{64}$'", name="ck_difficulty_reference_sets_seed"),
        CheckConstraint("content_hash ~ '^[0-9a-f]{64}$'", name="ck_difficulty_reference_sets_content_hash"),
        CheckConstraint("requested_count = 20", name="ck_difficulty_reference_sets_requested_count"),
        CheckConstraint("actual_count BETWEEN 1 AND 20", name="ck_difficulty_reference_sets_actual_count"),
        CheckConstraint("available_count >= actual_count", name="ck_difficulty_reference_sets_available_count"),
        CheckConstraint("shortfall_count = 20 - actual_count", name="ck_difficulty_reference_sets_shortfall_count"),
        CheckConstraint("jsonb_typeof(private_coverage) = 'object'", name="ck_difficulty_reference_sets_private_coverage"),
        CheckConstraint("jsonb_typeof(public_coverage) = 'array'", name="ck_difficulty_reference_sets_public_coverage"),
        Index("idx_difficulty_reference_sets_owner_created", "owner_id", "created_at", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    course_scope: Mapped[str] = mapped_column(String(32), nullable=False)
    purpose: Mapped[str] = mapped_column(String(16), nullable=False)
    sampling_version: Mapped[str] = mapped_column(String(32), nullable=False)
    seed: Mapped[str] = mapped_column(String(64), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    requested_count: Mapped[int] = mapped_column(Integer, nullable=False)
    available_count: Mapped[int] = mapped_column(Integer, nullable=False)
    actual_count: Mapped[int] = mapped_column(Integer, nullable=False)
    shortfall_count: Mapped[int] = mapped_column(Integer, nullable=False)
    private_coverage: Mapped[dict] = mapped_column(JSONB, nullable=False)
    public_coverage: Mapped[list] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class DifficultyReferenceEntry(Base):
    """Ordered snapshot references; source IDs carry history, not live ownership."""

    __tablename__ = "difficulty_reference_entries"
    __table_args__ = (
        UniqueConstraint("set_id", "position", name="uq_difficulty_reference_entries_position"),
        UniqueConstraint("set_id", "source_question_id", name="uq_difficulty_reference_entries_source"),
        UniqueConstraint("set_id", "id", name="uq_difficulty_reference_entries_set_id"),
        CheckConstraint("position >= 1", name="ck_difficulty_reference_entries_position"),
        CheckConstraint("label_version >= 0", name="ck_difficulty_reference_entries_label_version"),
        CheckConstraint("content_fingerprint IS NULL OR length(content_fingerprint) > 0", name="ck_difficulty_reference_entries_fingerprint"),
        Index(
            "uq_difficulty_reference_entries_fingerprint", "set_id", "content_fingerprint",
            unique=True, postgresql_where=text("content_fingerprint IS NOT NULL"),
        ),
        Index("idx_difficulty_reference_entries_snapshot", "snapshot_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    set_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("difficulty_reference_sets.id", ondelete="RESTRICT"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("composer_snapshots.id", ondelete="RESTRICT"), nullable=False)
    source_question_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    content_fingerprint: Mapped[str | None] = mapped_column(Text)
    label_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))


class DifficultyReferenceLabel(Base):
    """Each human revision is also its exact committed request-key receipt."""

    __tablename__ = "difficulty_reference_labels"
    __table_args__ = (
        ForeignKeyConstraint(
            ["set_id", "entry_id"],
            ["difficulty_reference_entries.set_id", "difficulty_reference_entries.id"],
            name="fk_difficulty_reference_labels_set_entry", ondelete="RESTRICT",
        ),
        UniqueConstraint("entry_id", "version", name="uq_difficulty_reference_labels_version"),
        UniqueConstraint("set_id", "request_key", name="uq_difficulty_reference_labels_set_key"),
        CheckConstraint("version >= 1", name="ck_difficulty_reference_labels_version"),
        CheckConstraint("phase = 'blind'", name="ck_difficulty_reference_labels_phase"),
        CheckConstraint("grade IN ('easy', 'medium', 'hard', 'uncertain')", name="ck_difficulty_reference_labels_grade"),
        CheckConstraint("length(reason) <= 600", name="ck_difficulty_reference_labels_reason"),
        CheckConstraint("jsonb_typeof(exclusion_reasons) = 'array'", name="ck_difficulty_reference_labels_exclusion_reasons"),
        CheckConstraint("disposition IN ('usable_development', 'review_required')", name="ck_difficulty_reference_labels_disposition"),
        CheckConstraint("input_hash ~ '^[0-9a-f]{64}$'", name="ck_difficulty_reference_labels_input_hash"),
        CheckConstraint("jsonb_typeof(result_json) = 'object'", name="ck_difficulty_reference_labels_result_json"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    set_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    request_key: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    entry_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    phase: Mapped[str] = mapped_column(String(16), nullable=False)
    grade: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    contaminated: Mapped[bool] = mapped_column(Boolean, nullable=False)
    content_error: Mapped[bool] = mapped_column(Boolean, nullable=False)
    solution_conflict: Mapped[bool] = mapped_column(Boolean, nullable=False)
    exclusion_reasons: Mapped[list] = mapped_column(JSONB, nullable=False)
    disposition: Mapped[str] = mapped_column(String(32), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    result_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
