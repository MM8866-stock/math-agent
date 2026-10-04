"""cut over to the shared question-bank foundation

Revision ID: 0018_shared_bank_foundation
Revises: 0017_fix_zjw_render_hash
Create Date: 2026-07-12
"""

from alembic import op
from pgvector.sqlalchemy import Vector
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0018_shared_bank_foundation"
down_revision = "0017_fix_zjw_render_hash"
branch_labels = None
depends_on = None


question_type_enum = postgresql.ENUM(
    "choice",
    "fill_blank",
    "subjective",
    "proof",
    "unknown",
    name="question_type_enum",
    create_type=False,
)
import_batch_discovery_status_enum = postgresql.ENUM(
    "pending",
    "running",
    "paused",
    "completed",
    "failed",
    "cancelled",
    name="import_batch_discovery_status_enum",
    create_type=False,
)
import_job_type_enum = postgresql.ENUM(
    "initial_import",
    "reparse",
    "resplit",
    name="import_job_type_enum",
    create_type=False,
)
import_job_status_enum = postgresql.ENUM(
    "queued",
    "running",
    "succeeded",
    "failed",
    "cancelled",
    "skipped_duplicate",
    "result_deleted",
    name="import_job_status_enum",
    create_type=False,
)
import_job_stage_enum = postgresql.ENUM(
    "preparing_pdf",
    "mineru",
    "splitting",
    "embedding",
    "deduplicating",
    "routing",
    name="import_job_stage_enum",
    create_type=False,
)
question_candidate_status_enum = postgresql.ENUM(
    "processing",
    "review_required",
    "duplicate",
    "approved",
    "rejected",
    "superseded",
    name="question_candidate_status_enum",
    create_type=False,
)
question_quality_status_enum = postgresql.ENUM(
    "active",
    "provisional",
    name="question_quality_status_enum",
    create_type=False,
)
model_binding_status_enum = postgresql.ENUM(
    "draft",
    "testing",
    "ready",
    "rebuilding",
    "switching",
    "active",
    "failed",
    "retired",
    name="model_binding_status_enum",
    create_type=False,
)
embedding_rebuild_status_enum = postgresql.ENUM(
    "queued",
    "running",
    "failed",
    "cancelled",
    "ready_to_switch",
    "completed",
    name="embedding_rebuild_status_enum",
    create_type=False,
)


def upgrade() -> None:
    """启用 pgvector，删除旧 zjw 表并重建共享题库基础结构（files、import_batches、papers、import_jobs、questions、question_candidates、question_embeddings、audit_events、model_bindings 等）。"""
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    _drop_obsolete_schema()
    _create_enums()
    _create_files()
    _create_import_batches()
    _create_papers()
    _create_import_jobs()
    _create_processing_artifacts()
    _create_questions()
    _create_question_candidates()
    _create_paper_questions()
    _create_question_embeddings()
    _create_audit_events()
    _create_review_policies()
    _create_model_providers()
    _create_model_bindings()
    _create_embedding_rebuild_jobs()


def downgrade() -> None:
    """不可逆：直接抛出 NotImplementedError，共享题库切换无法回退。"""
    raise NotImplementedError("Shared question-bank cutover is irreversible")


def _drop_obsolete_schema() -> None:
    op.drop_table("zjw_question_draft_links")
    op.drop_constraint(
        "fk_zjw_source_questions_current_split_run_id",
        "zjw_source_questions",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_zjw_url_inputs_source_paper_id",
        "zjw_import_url_inputs",
        type_="foreignkey",
    )
    op.drop_table("zjw_source_questions")
    op.drop_table("zjw_split_runs")
    op.drop_table("zjw_paper_renders")
    op.drop_table("zjw_source_papers")
    op.drop_table("zjw_import_url_inputs")
    op.drop_table("question_metadata_suggestions")
    op.drop_table("question_ingestion_issues")
    op.drop_table("question_lineage")
    op.drop_table("llm_call_logs")
    op.drop_table("ocr_blocks")
    op.drop_table("parsed_pages")
    op.drop_table("question_drafts")
    op.drop_table("questions")
    op.drop_table("processing_tasks")
    op.drop_table("files")
    op.drop_table("import_batches")
    op.drop_table("topics")

    for enum_name in (
        "binding_status_enum",
        "block_type_enum",
        "classification_status_enum",
        "content_status_enum",
        "file_type_enum",
        "ingestion_issue_severity_enum",
        "ingestion_issue_status_enum",
        "license_type_enum",
        "lineage_action_enum",
        "llm_status_enum",
        "metadata_status_enum",
        "metadata_suggestion_status_enum",
        "parse_status_enum",
        "quality_status_enum",
        "question_type_enum",
        "review_status_enum",
        "task_stage_enum",
        "task_status_enum",
        "task_type_enum",
    ):
        op.execute(f'DROP TYPE IF EXISTS "{enum_name}"')


def _create_enums() -> None:
    bind = op.get_bind()
    for enum_type in (
        question_type_enum,
        import_batch_discovery_status_enum,
        import_job_type_enum,
        import_job_status_enum,
        import_job_stage_enum,
        question_candidate_status_enum,
        question_quality_status_enum,
        model_binding_status_enum,
        embedding_rebuild_status_enum,
    ):
        enum_type.create(bind, checkfirst=True)


def _create_files() -> None:
    op.create_table(
        "files",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("storage_key", sa.String(1024), nullable=False, unique=True),
        sa.Column("original_filename", sa.String(512), nullable=False),
        sa.Column("mime_type", sa.String(255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("file_type", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("size_bytes >= 0", name="ck_files_size_bytes_nonnegative"),
    )
    op.create_index("idx_files_sha256", "files", ["sha256"])
    op.create_index("idx_files_type", "files", ["file_type"])
    op.create_index("idx_files_created_at", "files", ["created_at"])


def _create_import_batches() -> None:
    op.create_table(
        "import_batches",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("input_payload", postgresql.JSONB(), nullable=False),
        sa.Column(
            "discovery_status",
            import_batch_discovery_status_enum,
            nullable=False,
            server_default="pending",
        ),
        sa.Column("pages_scanned", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("discovered_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "duplicate_skipped_count", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("restricted_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("error_summary", postgresql.JSONB(), nullable=True),
        sa.Column("discovery_run_token", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("discovery_lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "pages_scanned >= 0 AND discovered_count >= 0 AND created_count >= 0 "
            "AND duplicate_skipped_count >= 0 AND restricted_count >= 0",
            name="ck_import_batches_counts_nonnegative",
        ),
    )
    op.create_index(
        "idx_import_batches_status_updated",
        "import_batches",
        ["discovery_status", "updated_at"],
    )
    op.create_index(
        "idx_import_batches_created_by_created",
        "import_batches",
        ["created_by", "created_at"],
    )
    op.create_index(
        "idx_import_batches_discovery_lease",
        "import_batches",
        ["discovery_status", "discovery_lease_expires_at"],
    )


def _create_papers() -> None:
    op.create_table("papers",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("paper_title", sa.String(512), nullable=False),
        sa.Column("source_provider", sa.String(64), nullable=False),
        sa.Column("source_external_id", sa.String(256), nullable=True),
        sa.Column("source_url", sa.String(2048), nullable=True),
        sa.Column("canonical_url", sa.String(2048), nullable=True),
        sa.Column("source_title", sa.String(512), nullable=True),
        sa.Column("original_filename", sa.String(512), nullable=True),
        sa.Column(
            "standard_file_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("files.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("content_hash", sa.String(64), nullable=True),
        sa.Column("subject", sa.String(64), nullable=False, server_default="math"),
        sa.Column("stage", sa.String(64), nullable=True),
        sa.Column("grade", sa.String(64), nullable=True),
        sa.Column("semester", sa.String(64), nullable=True),
        sa.Column("exam_year", sa.SmallInteger(), nullable=True),
        sa.Column("region", sa.String(128), nullable=True),
        sa.Column("exam_type", sa.String(128), nullable=True),
        sa.Column("current_result_job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_by_job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "uq_papers_source_external_id",
        "papers",
        ["source_provider", "source_external_id"],
        unique=True,
        postgresql_where=sa.text("source_external_id IS NOT NULL"),
    )
    op.create_index(
        "uq_papers_canonical_url",
        "papers",
        ["source_provider", "canonical_url"],
        unique=True,
        postgresql_where=sa.text("canonical_url IS NOT NULL"),
    )
    op.create_index(
        "uq_papers_local_content_hash",
        "papers",
        ["content_hash"],
        unique=True,
        postgresql_where=sa.text(
            "source_provider = 'local_upload' AND content_hash IS NOT NULL"
        ),
    )
    op.execute(
        "CREATE INDEX idx_papers_title_trgm ON papers "
        "USING GIN (paper_title gin_trgm_ops)"
    )
    op.create_index(
        "idx_papers_exam_filters",
        "papers",
        ["exam_year", "region", "exam_type"],
    )


def _create_import_jobs() -> None:
    op.create_table(
        "import_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "batch_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("import_batches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "paper_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("papers.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("job_type", import_job_type_enum, nullable=False),
        sa.Column(
            "parent_job_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("import_jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("source_url", sa.String(2048), nullable=True),
        sa.Column("discovered_from_url", sa.String(2048), nullable=True),
        sa.Column(
            "status",
            import_job_status_enum,
            nullable=False,
            server_default="queued",
        ),
        sa.Column("current_stage", import_job_stage_enum, nullable=True),
        sa.Column("progress", sa.Numeric(5, 4), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_detail", postgresql.JSONB(), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "stage_states",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "stage_inputs",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "stage_outputs",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("celery_task_id", sa.String(256), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "progress >= 0 AND progress <= 1", name="ck_import_jobs_progress_range"
        ),
        sa.CheckConstraint("retry_count >= 0", name="ck_import_jobs_retry_nonnegative"),
    )
    op.create_foreign_key(
        "fk_papers_current_result_job_id",
        "papers",
        "import_jobs",
        ["current_result_job_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_papers_created_by_job_id",
        "papers",
        "import_jobs",
        ["created_by_job_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "idx_import_jobs_batch_created", "import_jobs", ["batch_id", "created_at"]
    )
    op.create_index(
        "idx_import_jobs_paper_created", "import_jobs", ["paper_id", "created_at"]
    )
    op.create_index(
        "idx_import_jobs_status_updated", "import_jobs", ["status", "updated_at"]
    )
    op.create_index(
        "uq_import_jobs_one_running_per_paper",
        "import_jobs",
        ["paper_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )


def _create_processing_artifacts() -> None:
    op.create_table(
        "processing_artifacts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "import_job_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("import_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "file_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("files.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("stage", import_job_stage_enum, nullable=False),
        sa.Column("artifact_type", sa.String(64), nullable=False),
        sa.Column("artifact_version", sa.String(64), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=True),
        sa.Column("metadata", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "import_job_id",
            "artifact_type",
            "artifact_version",
            name="uq_processing_artifacts_job_type_version",
        ),
    )
    op.create_index(
        "idx_processing_artifacts_job_stage",
        "processing_artifacts",
        ["import_job_id", "stage"],
    )
    op.create_index(
        "idx_processing_artifacts_job_type",
        "processing_artifacts",
        ["import_job_id", "artifact_type"],
    )


def _create_questions() -> None:
    op.create_table(
        "questions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "question_number",
            sa.BigInteger(),
            sa.Identity(),
            nullable=False,
            unique=True,
        ),
        sa.Column("question_type", question_type_enum, nullable=False),
        sa.Column("stem_text", sa.Text(), nullable=False),
        sa.Column("options_json", postgresql.JSONB(), nullable=True),
        sa.Column("answer_text", sa.Text(), nullable=True),
        sa.Column("solution_text", sa.Text(), nullable=True),
        sa.Column("formulas", postgresql.JSONB(), nullable=True),
        sa.Column("figures", postgresql.JSONB(), nullable=True),
        sa.Column("content_fingerprint", sa.String(64), nullable=False),
        sa.Column("subject", sa.String(64), nullable=False, server_default="math"),
        sa.Column("stage", sa.String(64), nullable=True),
        sa.Column("grade", sa.String(64), nullable=True),
        sa.Column("knowledge_points", postgresql.JSONB(), nullable=True),
        sa.Column("difficulty_score", sa.Integer(), nullable=True),
        sa.Column("difficulty_label", sa.String(64), nullable=True),
        sa.Column(
            "difficulty_rubric_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("difficulty_rubrics.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "current_difficulty_assessment_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
        sa.Column(
            "quality_status",
            question_quality_status_enum,
            nullable=False,
            server_default="active",
        ),
        sa.Column(
            "created_by_job_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("import_jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reviewed_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "stem_tsv",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple', coalesce(stem_text, ''))", persisted=True),
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "idx_questions_content_fingerprint", "questions", ["content_fingerprint"]
    )
    op.create_index(
        "idx_questions_type_subject_grade",
        "questions",
        ["question_type", "subject", "grade"],
    )
    op.create_index(
        "idx_questions_stem_tsv",
        "questions",
        ["stem_tsv"],
        postgresql_using="gin",
    )


def _create_question_candidates() -> None:
    op.create_table(
        "question_candidates",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "import_job_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("import_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_order", sa.Integer(), nullable=False),
        sa.Column("question_no", sa.String(64), nullable=True),
        sa.Column("page_range", postgresql.JSONB(), nullable=True),
        sa.Column("markdown_span", postgresql.JSONB(), nullable=True),
        sa.Column("block_ids", postgresql.JSONB(), nullable=True),
        sa.Column("split_evidence", postgresql.JSONB(), nullable=True),
        sa.Column("question_type", question_type_enum, nullable=False),
        sa.Column("stem_text", sa.Text(), nullable=False),
        sa.Column("options_json", postgresql.JSONB(), nullable=True),
        sa.Column("answer_text", sa.Text(), nullable=True),
        sa.Column("solution_text", sa.Text(), nullable=True),
        sa.Column("formulas", postgresql.JSONB(), nullable=True),
        sa.Column("figures", postgresql.JSONB(), nullable=True),
        sa.Column("content_fingerprint", sa.String(64), nullable=False),
        sa.Column("mineru_metrics", postgresql.JSONB(), nullable=True),
        sa.Column("splitting_metrics", postgresql.JSONB(), nullable=True),
        sa.Column("completeness_metrics", postgresql.JSONB(), nullable=True),
        sa.Column("confidence", sa.Numeric(5, 4), nullable=True),
        sa.Column("hard_gate_failed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("embedding_status", sa.String(32), nullable=True),
        sa.Column(
            "status",
            question_candidate_status_enum,
            nullable=False,
            server_default="processing",
        ),
        sa.Column(
            "duplicate_of_question_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("questions.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("duplicate_similarity", sa.Numeric(6, 5), nullable=True),
        sa.Column("duplicate_evidence", postgresql.JSONB(), nullable=True),
        sa.Column("reviewed_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "import_job_id",
            "source_order",
            name="uq_question_candidates_job_source_order",
        ),
        sa.CheckConstraint(
            "source_order > 0", name="ck_question_candidates_source_order_positive"
        ),
        sa.CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name="ck_question_candidates_confidence_range",
        ),
    )
    op.create_index(
        "idx_question_candidates_status_created",
        "question_candidates",
        ["status", "created_at"],
    )
    op.create_index(
        "idx_question_candidates_fingerprint",
        "question_candidates",
        ["content_fingerprint"],
    )
    op.create_index(
        "idx_question_candidates_duplicate_target",
        "question_candidates",
        ["duplicate_of_question_id"],
    )


def _create_paper_questions() -> None:
    op.create_table(
        "paper_questions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "paper_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("papers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "question_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("questions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "candidate_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("question_candidates.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("source_order", sa.Integer(), nullable=False),
        sa.Column("question_no", sa.String(64), nullable=True),
        sa.Column("page_range", postgresql.JSONB(), nullable=True),
        sa.Column("markdown_span", postgresql.JSONB(), nullable=True),
        sa.Column("block_ids", postgresql.JSONB(), nullable=True),
        sa.Column("source_evidence", postgresql.JSONB(), nullable=True),
        sa.Column(
            "linked_by_job_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("import_jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "paper_id", "source_order", name="uq_paper_questions_paper_source_order"
        ),
        sa.CheckConstraint(
            "source_order > 0", name="ck_paper_questions_source_order_positive"
        ),
    )
    op.create_index("idx_paper_questions_question", "paper_questions", ["question_id"])
    op.create_index("idx_paper_questions_candidate", "paper_questions", ["candidate_id"])


def _create_question_embeddings() -> None:
    op.create_table(
        "question_embeddings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "question_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("questions.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "candidate_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("question_candidates.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("embedding_model", sa.String(256), nullable=False),
        sa.Column("embedding_dimension", sa.Integer(), nullable=False),
        sa.Column("output_dtype", sa.String(32), nullable=False),
        sa.Column("embedding_version", sa.String(256), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("embedding", Vector(1024), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "(question_id IS NOT NULL) <> (candidate_id IS NOT NULL)",
            name="ck_question_embeddings_exactly_one_owner",
        ),
        sa.CheckConstraint(
            "embedding_dimension = 1024",
            name="ck_question_embeddings_dimension_1024",
        ),
    )
    op.create_index(
        "uq_question_embeddings_question_version",
        "question_embeddings",
        ["question_id", "embedding_version"],
        unique=True,
        postgresql_where=sa.text("question_id IS NOT NULL"),
    )
    op.create_index(
        "uq_question_embeddings_candidate_version",
        "question_embeddings",
        ["candidate_id", "embedding_version"],
        unique=True,
        postgresql_where=sa.text("candidate_id IS NOT NULL"),
    )
    op.execute(
        "CREATE INDEX idx_question_embeddings_question_hnsw "
        "ON question_embeddings USING hnsw (embedding vector_cosine_ops) "
        "WHERE question_id IS NOT NULL"
    )


def _create_audit_events() -> None:
    op.create_table(
        "audit_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("entity_type", sa.String(64), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_role", sa.String(32), nullable=True),
        sa.Column("request_id", sa.String(128), nullable=True),
        sa.Column("trace_id", sa.String(128), nullable=True),
        sa.Column("changes", postgresql.JSONB(), nullable=True),
        sa.Column("identity_summary", postgresql.JSONB(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("evidence", postgresql.JSONB(), nullable=True),
        sa.Column("import_job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("candidate_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("question_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("paper_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("rule_version", sa.String(64), nullable=True),
        sa.Column("embedding_model", sa.String(256), nullable=True),
        sa.Column("embedding_version", sa.String(256), nullable=True),
        sa.Column("review_policy_version", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "idx_audit_events_entity_created",
        "audit_events",
        ["entity_type", "entity_id", "created_at"],
    )
    op.create_index(
        "idx_audit_events_actor_created",
        "audit_events",
        ["actor_user_id", "created_at"],
    )
    op.create_index(
        "idx_audit_events_action_created", "audit_events", ["action", "created_at"]
    )


def _create_review_policies() -> None:
    op.create_table(
        "review_policies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False, unique=True),
        sa.Column("auto_approve_enabled", sa.Boolean(), nullable=False),
        sa.Column("auto_approve_min_confidence", sa.Numeric(5, 4), nullable=False),
        sa.Column("provisional_min_confidence", sa.Numeric(5, 4), nullable=False),
        sa.Column("random_sample_rate", sa.Numeric(5, 4), nullable=False),
        sa.Column("similar_candidate_threshold", sa.Numeric(5, 4), nullable=False),
        sa.Column("auto_duplicate_threshold", sa.Numeric(5, 4), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "auto_approve_min_confidence > provisional_min_confidence",
            name="ck_review_policies_confidence_order",
        ),
        sa.CheckConstraint(
            "auto_duplicate_threshold > similar_candidate_threshold",
            name="ck_review_policies_duplicate_threshold_order",
        ),
        sa.CheckConstraint(
            "auto_approve_min_confidence BETWEEN 0 AND 1 "
            "AND provisional_min_confidence BETWEEN 0 AND 1 "
            "AND random_sample_rate BETWEEN 0 AND 1 "
            "AND similar_candidate_threshold BETWEEN 0 AND 1 "
            "AND auto_duplicate_threshold BETWEEN 0 AND 1",
            name="ck_review_policies_ratio_ranges",
        ),
    )
    op.create_index(
        "uq_review_policies_current",
        "review_policies",
        ["is_current"],
        unique=True,
        postgresql_where=sa.text("is_current = true"),
    )


def _create_model_providers() -> None:
    op.create_table(
        "model_providers",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("display_name", sa.String(128), nullable=False, unique=True),
        sa.Column("provider_type", sa.String(64), nullable=False),
        sa.Column("api_base_url", sa.String(2048), nullable=False),
        sa.Column("api_key_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("api_key_mask", sa.String(32), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("connection_status", sa.String(32), nullable=True),
        sa.Column("last_connection_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("idx_model_providers_enabled", "model_providers", ["is_enabled"])


def _create_model_bindings() -> None:
    op.create_table(
        "model_bindings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("purpose", sa.String(64), nullable=False),
        sa.Column(
            "provider_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("model_providers.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("model_name", sa.String(256), nullable=False),
        sa.Column("parameters", postgresql.JSONB(), nullable=False),
        sa.Column("config_version", sa.Integer(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "status",
            model_binding_status_enum,
            nullable=False,
            server_default="draft",
        ),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "purpose", "config_version", name="uq_model_bindings_purpose_version"
        ),
        sa.CheckConstraint(
            "config_version > 0", name="ck_model_bindings_config_version_positive"
        ),
    )
    op.create_index(
        "uq_model_bindings_active_purpose",
        "model_bindings",
        ["purpose"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )


def _create_embedding_rebuild_jobs() -> None:
    op.create_table(
        "embedding_rebuild_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "old_binding_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("model_bindings.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "new_binding_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("model_bindings.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "status",
            embedding_rebuild_status_enum,
            nullable=False,
            server_default="queued",
        ),
        sa.Column("total_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("processed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("progress", sa.Numeric(5, 4), nullable=False, server_default="0"),
        sa.Column("current_error", sa.Text(), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "total_count >= 0 AND processed_count >= 0 AND failed_count >= 0 "
            "AND retry_count >= 0",
            name="ck_embedding_rebuild_jobs_counts_nonnegative",
        ),
        sa.CheckConstraint(
            "progress >= 0 AND progress <= 1",
            name="ck_embedding_rebuild_jobs_progress_range",
        ),
        sa.CheckConstraint(
            "old_binding_id <> new_binding_id",
            name="ck_embedding_rebuild_jobs_distinct_bindings",
        ),
    )
    op.create_index(
        "idx_embedding_rebuild_jobs_status_updated",
        "embedding_rebuild_jobs",
        ["status", "updated_at"],
    )
    op.create_index(
        "idx_embedding_rebuild_jobs_new_binding",
        "embedding_rebuild_jobs",
        ["new_binding_id"],
    )
