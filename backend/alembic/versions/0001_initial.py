"""initial schema — 7 tables for QuestionBank MVP

Revision ID: 0001_initial
Revises:
Create Date: 2025-01-01

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID, TSVECTOR


revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- Enable pg_trgm extension for fuzzy search ---
    """创建初始 schema：pg_trgm 扩展与 files、processing_tasks、parsed_pages、ocr_blocks、question_drafts、questions、question_lineage 七张表及其枚举。"""
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;")

    # =====================================================================
    # 1. files
    # =====================================================================
    op.create_table(
        "files",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", UUID(as_uuid=True), nullable=False),
        sa.Column("filename", sa.String(512), nullable=False),
        sa.Column(
            "file_type",
            sa.Enum("pdf", "docx", "png", "jpg", "jpeg", "webp", name="file_type_enum"),
            nullable=False,
        ),
        sa.Column("storage_path", sa.String(1024), nullable=False),
        sa.Column("subject", sa.String(64)),
        sa.Column("stage", sa.String(64)),
        sa.Column("grade", sa.String(64)),
        sa.Column("total_pages", sa.Integer),
        sa.Column(
            "parse_status",
            sa.Enum(
                "pending", "uploaded", "preprocessing", "parsing",
                "normalizing", "splitting", "llm_correcting",
                "review_pending", "published", "failed", "partially_failed",
                name="parse_status_enum",
            ),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("source_name", sa.String(256)),
        sa.Column("source_year", sa.SmallInteger),
        sa.Column("source_region", sa.String(64)),
        sa.Column(
            "license_type",
            sa.Enum("self", "adapted", "reference", name="license_type_enum"),
        ),
        sa.Column("error_code", sa.String(64)),
        sa.Column("error_message", sa.Text),
        sa.Column("failed_pages", JSONB),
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
    op.create_index("idx_files_tenant_status", "files", ["tenant_id", "parse_status"])
    op.create_index("idx_files_user", "files", ["user_id", "created_at"])

    # =====================================================================
    # 2. processing_tasks
    # =====================================================================
    op.create_table(
        "processing_tasks",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", UUID(as_uuid=True), nullable=False),
        sa.Column(
            "file_id",
            UUID(as_uuid=True),
            sa.ForeignKey("files.id"),
            nullable=False,
        ),
        sa.Column(
            "task_type",
            sa.Enum("parse_file", "retry_file", "llm_correct", name="task_type_enum"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "queued", "running", "succeeded", "failed", "canceled",
                name="task_status_enum",
            ),
            nullable=False,
            server_default="queued",
        ),
        sa.Column(
            "current_stage",
            sa.Enum(
                "preprocessing", "mineru_submitting", "mineru_polling",
                "normalizing", "splitting", "binding", "llm_correcting",
                name="task_stage_enum",
            ),
        ),
        sa.Column("progress", sa.Float, server_default="0.0"),
        sa.Column("retry_from", sa.String(64)),
        sa.Column("page_range", JSONB),
        sa.Column("error_code", sa.String(64)),
        sa.Column("error_message", sa.Text),
        sa.Column("celery_task_id", sa.String(256)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    # =====================================================================
    # 3. parsed_pages
    # =====================================================================
    op.create_table(
        "parsed_pages",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "file_id",
            UUID(as_uuid=True),
            sa.ForeignKey("files.id"),
            nullable=False,
        ),
        sa.Column("page_no", sa.Integer, nullable=False),
        sa.Column("page_image_path", sa.String(1024)),
        sa.Column("markdown_path", sa.String(1024)),
        sa.Column("json_path", sa.String(1024)),
        sa.Column("model_json_path", sa.String(1024)),
        sa.Column("raw_markdown", sa.Text),
        sa.Column("raw_json", JSONB),
        sa.UniqueConstraint("file_id", "page_no"),
    )

    # =====================================================================
    # 4. ocr_blocks
    # =====================================================================
    op.create_table(
        "ocr_blocks",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "file_id",
            UUID(as_uuid=True),
            sa.ForeignKey("files.id"),
            nullable=False,
        ),
        sa.Column("page_no", sa.Integer, nullable=False),
        sa.Column("source_block_id", sa.String(128)),
        sa.Column(
            "block_type",
            sa.Enum(
                "text", "formula", "image", "table",
                "title", "header", "footer", "unknown",
                name="block_type_enum",
            ),
            nullable=False,
        ),
        sa.Column("text", sa.Text),
        sa.Column("markdown_text", sa.Text),
        sa.Column("bbox", JSONB),
        sa.Column("reading_order", sa.Integer),
        sa.Column("confidence", sa.Float),
        sa.Column("asset_path", sa.String(1024)),
    )
    op.create_index(
        "idx_ocr_blocks_file_page", "ocr_blocks", ["file_id", "page_no", "reading_order"]
    )

    # =====================================================================
    # 5. question_drafts
    # =====================================================================
    op.create_table(
        "question_drafts",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "file_id",
            UUID(as_uuid=True),
            sa.ForeignKey("files.id"),
            nullable=False,
        ),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("question_no", sa.Integer),
        sa.Column("raw_markdown", sa.Text),
        sa.Column("stem_text", sa.Text),
        sa.Column("options_json", JSONB),
        sa.Column("answer_text", sa.Text),
        sa.Column("solution_text", sa.Text),
        sa.Column(
            "question_type",
            sa.Enum(
                "choice", "fill_blank", "subjective", "proof", "unknown",
                name="question_type_enum",
                create_type=False,
            ),
        ),
        sa.Column("source_pages", JSONB),
        sa.Column("source_bbox", JSONB),
        sa.Column("source_block_ids", JSONB),
        sa.Column("figures", JSONB),
        sa.Column("formulas", JSONB),
        sa.Column("confidence", sa.Float),
        sa.Column(
            "binding_status",
            sa.Enum(
                "success", "low_confidence", "failed",
                name="binding_status_enum",
            ),
            server_default="success",
        ),
        sa.Column("binding_score", sa.Float),
        sa.Column("binding_detail", JSONB),
        sa.Column("need_llm_correction", sa.Boolean, server_default="false"),
        sa.Column(
            "llm_status",
            sa.Enum(
                "pending", "correcting", "corrected", "failed", "skipped",
                name="llm_status_enum",
            ),
            server_default="pending",
        ),
        sa.Column("llm_suggestions", JSONB),
        sa.Column("human_edited_fields", JSONB),
        sa.Column("last_human_edited_at", sa.DateTime(timezone=True)),
        sa.Column(
            "review_status",
            sa.Enum(
                "pending", "corrected", "rejected", "published",
                "split", "merged", "deleted",
                name="review_status_enum",
            ),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("review_comment", sa.Text),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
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
    op.create_index("idx_drafts_file_status", "question_drafts", ["file_id", "review_status"])
    op.create_index("idx_drafts_tenant", "question_drafts", ["tenant_id", "created_at"])
    op.create_index("idx_drafts_confidence", "question_drafts", ["file_id", "confidence"])

    # =====================================================================
    # 6. questions (with tsvector generated column)
    # =====================================================================
    op.create_table(
        "questions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("subject", sa.String(64), nullable=False),
        sa.Column("stage", sa.String(64)),
        sa.Column("grade", sa.String(64)),
        sa.Column(
            "question_type",
            sa.Enum(
                "choice", "fill_blank", "subjective", "proof", "unknown",
                name="question_type_enum",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column("stem_text", sa.Text, nullable=False),
        sa.Column("options_json", JSONB),
        sa.Column("answer_text", sa.Text),
        sa.Column("solution_text", sa.Text),
        sa.Column(
            "source_file_id",
            UUID(as_uuid=True),
            sa.ForeignKey("files.id"),
        ),
        sa.Column("source_draft_id", UUID(as_uuid=True)),
        sa.Column("source_pages", JSONB),
        sa.Column("source_bbox", JSONB),
        sa.Column("figures", JSONB),
        sa.Column("formulas", JSONB),
        sa.Column(
            "quality_status",
            sa.Enum("published", "deleted", name="quality_status_enum"),
            nullable=False,
            server_default="published",
        ),
        sa.Column(
            "license_type",
            sa.Enum(
                "self", "adapted", "reference",
                name="license_type_enum",
                create_type=False,
            ),
        ),
        sa.Column("created_by", UUID(as_uuid=True)),
        sa.Column("approved_by", UUID(as_uuid=True)),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        # tsvector generated column for full-text search
        sa.Column(
            "stem_tsv",
            TSVECTOR,
            sa.Computed(
                "to_tsvector('simple', coalesce(stem_text, '')) || "
                "to_tsvector('simple', coalesce(answer_text, ''))",
                persisted=True,
            ),
        ),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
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
        "idx_questions_tenant_subject",
        "questions",
        ["tenant_id", "subject", "question_type"],
    )
    op.create_index(
        "idx_questions_stem_tsv",
        "questions",
        ["stem_tsv"],
        postgresql_using="gin",
    )
    # pg_trgm index for fuzzy LIKE '%keyword%' search
    op.execute(
        "CREATE INDEX idx_questions_trgm ON questions "
        "USING GIN (stem_text gin_trgm_ops);"
    )
    # Partial unique index: prevent duplicate publish of same draft
    op.execute(
        "CREATE UNIQUE INDEX uq_questions_source_draft "
        "ON questions(source_draft_id) "
        "WHERE quality_status != 'deleted';"
    )

    # =====================================================================
    # 7. question_lineage
    # =====================================================================
    op.create_table(
        "question_lineage",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "question_id",
            UUID(as_uuid=True),
            sa.ForeignKey("questions.id"),
            nullable=False,
        ),
        sa.Column("draft_id", UUID(as_uuid=True)),
        sa.Column(
            "action",
            sa.Enum(
                "created", "edited", "split_from", "merged_from", "deleted",
                name="lineage_action_enum",
            ),
            nullable=False,
        ),
        sa.Column("changed_by", UUID(as_uuid=True)),
        sa.Column("changes", JSONB),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "idx_lineage_question", "question_lineage", ["question_id", "created_at"]
    )


def downgrade() -> None:
    """逆序删除上述七张表，并清理本次新建的全部枚举类型。"""
    op.drop_table("question_lineage")
    op.drop_table("questions")
    op.drop_table("question_drafts")
    op.drop_table("ocr_blocks")
    op.drop_table("parsed_pages")
    op.drop_table("processing_tasks")
    op.drop_table("files")
    # Drop enums
    op.execute("DROP TYPE IF EXISTS lineage_action_enum")
    op.execute("DROP TYPE IF EXISTS quality_status_enum")
    op.execute("DROP TYPE IF EXISTS review_status_enum")
    op.execute("DROP TYPE IF EXISTS llm_status_enum")
    op.execute("DROP TYPE IF EXISTS binding_status_enum")
    op.execute("DROP TYPE IF EXISTS question_type_enum")
    op.execute("DROP TYPE IF EXISTS block_type_enum")
    op.execute("DROP TYPE IF EXISTS task_stage_enum")
    op.execute("DROP TYPE IF EXISTS task_status_enum")
    op.execute("DROP TYPE IF EXISTS task_type_enum")
    op.execute("DROP TYPE IF EXISTS license_type_enum")
    op.execute("DROP TYPE IF EXISTS parse_status_enum")
    op.execute("DROP TYPE IF EXISTS file_type_enum")
