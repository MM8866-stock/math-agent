"""题目元数据分析持久化结构（B1）。

Revision ID: 0038_question_metadata
Revises: 0037_model_usage_cost

范围与约束：
- 只做结构变更与存量兼容，不调用模型、不重新分类、不覆盖 questions 上的
  knowledge_points／difficulty_score／difficulty_label。
- 既有 current_difficulty_assessment_id 全部指向当时并不存在的表，属于无法
  验证的悬空引用：迁移为每道相关题目写一条 source='legacy' 的评估记录，
  原 UUID 保留在该记录的 legacy_reference_id，再把题目指针改指这条新记录，
  最后建立外键。legacy 记录不写 calibration_status，也不标 confirmed。
- 有非空旧元数据的题目同样生成 legacy 记录：knowledge_points 原样存入
  knowledge_result，difficulty_score／label／rubric_id 原样存入难度列。
- downgrade 只供隔离测试库使用，不用于承载真实评估数据的业务库；它会先尽
  力把 legacy_reference_id 还原回题目指针，再删除新增结构。
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID

revision = "0038_question_metadata"
down_revision = "0037_model_usage_cost"
branch_labels = None
depends_on = None

_LEGACY_MAP_TABLE = "question_metadata_legacy_map"

# 旧知识点是自由 JSON：非空且不是 JSON null／空数组／空对象才算有历史结果。
_HAS_KNOWLEDGE = (
    "(q.knowledge_points IS NOT NULL"
    " AND jsonb_typeof(q.knowledge_points) <> 'null'"
    " AND q.knowledge_points NOT IN ('[]'::jsonb, '{}'::jsonb))"
)
# 旧难度字段或悬空评估指针任一存在，都说明这道题有需要保留的历史难度信息。
_HAS_DIFFICULTY = (
    "(q.difficulty_score IS NOT NULL"
    " OR q.difficulty_label IS NOT NULL"
    " OR q.difficulty_rubric_id IS NOT NULL"
    " OR q.current_difficulty_assessment_id IS NOT NULL)"
)

_CREATE_LEGACY_MAP = f"""
CREATE TEMP TABLE {_LEGACY_MAP_TABLE} AS
SELECT
    q.id AS question_id,
    gen_random_uuid() AS assessment_id,
    {_HAS_KNOWLEDGE} AS has_knowledge,
    {_HAS_DIFFICULTY} AS has_difficulty
FROM questions AS q
WHERE {_HAS_KNOWLEDGE} OR {_HAS_DIFFICULTY}
"""

_INSERT_LEGACY_ASSESSMENTS = f"""
INSERT INTO question_metadata_assessments (
    id,
    question_id,
    run_id,
    parent_assessment_id,
    source,
    question_version,
    input_hash,
    knowledge_result,
    difficulty_result,
    difficulty_total_score,
    difficulty_final_score,
    difficulty_label,
    computed_result,
    evidence,
    issues,
    review_result,
    model_snapshot,
    taxonomy_version_id,
    taxonomy_content_hash,
    rubric_version_id,
    rubric_content_hash,
    calibration_status,
    legacy_reference_id,
    created_by
)
SELECT
    legacy.assessment_id,
    q.id,
    NULL,
    NULL,
    'legacy',
    NULL,
    NULL,
    CASE WHEN legacy.has_knowledge THEN q.knowledge_points END,
    NULL,
    CASE
        WHEN legacy.has_difficulty THEN q.difficulty_score::numeric(8, 4)
    END,
    CASE WHEN legacy.has_difficulty THEN q.difficulty_score END,
    CASE WHEN legacy.has_difficulty THEN q.difficulty_label END,
    NULL,
    NULL,
    NULL,
    NULL,
    NULL,
    NULL,
    NULL,
    CASE WHEN legacy.has_difficulty THEN q.difficulty_rubric_id END,
    NULL,
    NULL,
    q.current_difficulty_assessment_id,
    NULL
FROM questions AS q
JOIN {_LEGACY_MAP_TABLE} AS legacy ON legacy.question_id = q.id
"""

_UPDATE_DIFFICULTY_POINTER = f"""
UPDATE questions AS q
SET current_difficulty_assessment_id = legacy.assessment_id
FROM {_LEGACY_MAP_TABLE} AS legacy
WHERE legacy.question_id = q.id AND legacy.has_difficulty
"""

_UPDATE_KNOWLEDGE_POINTER = f"""
UPDATE questions AS q
SET current_knowledge_assessment_id = legacy.assessment_id
FROM {_LEGACY_MAP_TABLE} AS legacy
WHERE legacy.question_id = q.id AND legacy.has_knowledge
"""

_RESTORE_DIFFICULTY_POINTER = """
UPDATE questions AS q
SET current_difficulty_assessment_id = legacy.legacy_reference_id
FROM question_metadata_assessments AS legacy
WHERE legacy.question_id = q.id
  AND legacy.source = 'legacy'
  AND legacy.legacy_reference_id IS NOT NULL
  AND q.current_difficulty_assessment_id = legacy.id
"""

_QUESTION_CHECK_CONSTRAINTS = (
    (
        "ck_questions_knowledge_review_status",
        "knowledge_review_status IS NULL OR knowledge_review_status IN "
        "('suggested', 'needs_review', 'confirmed', 'skipped')",
    ),
    (
        "ck_questions_knowledge_applicability",
        "knowledge_applicability IS NULL OR knowledge_applicability IN "
        "('current', 'stale')",
    ),
    (
        "ck_questions_difficulty_review_status",
        "difficulty_review_status IS NULL OR difficulty_review_status IN "
        "('suggested', 'needs_review', 'confirmed', 'skipped')",
    ),
    (
        "ck_questions_difficulty_applicability",
        "difficulty_applicability IS NULL OR difficulty_applicability IN "
        "('current', 'stale')",
    ),
)

_RUBRIC_COLUMNS = (
    sa.Column("version_key", sa.String(64), nullable=True),
    sa.Column("source_manifest", JSONB(), nullable=True),
    sa.Column("content_hash", sa.String(64), nullable=True),
    sa.Column("calibration_status", sa.String(24), nullable=True),
    sa.Column("grade_mapping_status", sa.String(24), nullable=True),
    sa.Column(
        "is_published", sa.Boolean(), nullable=False, server_default=sa.text("false")
    ),
    sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
)


def _upgrade_difficulty_rules() -> None:
    for column in _RUBRIC_COLUMNS:
        op.add_column("difficulty_rubrics", column)
    op.create_unique_constraint(
        "uq_difficulty_rubrics_version_key", "difficulty_rubrics", ["version_key"]
    )
    op.create_check_constraint(
        "ck_difficulty_rubrics_calibration_status",
        "difficulty_rubrics",
        "calibration_status IS NULL OR calibration_status IN "
        "('uncalibrated', 'calibrated')",
    )
    op.create_check_constraint(
        "ck_difficulty_rubrics_grade_mapping_status",
        "difficulty_rubrics",
        "grade_mapping_status IS NULL OR grade_mapping_status IN "
        "('uncalibrated', 'calibrated')",
    )
    op.create_check_constraint(
        "ck_difficulty_rubrics_published_at",
        "difficulty_rubrics",
        "(NOT is_published) OR (published_at IS NOT NULL)",
    )
    # 旧整数分值无损：整数到 numeric(8, 4) 是精度放宽的隐式转换。
    op.alter_column(
        "difficulty_levels",
        "score",
        type_=sa.Numeric(8, 4),
        existing_type=sa.Integer(),
        existing_nullable=False,
        existing_server_default=None,
    )


def _enable_question_projection_columns() -> None:
    op.add_column(
        "questions",
        sa.Column(
            "current_knowledge_assessment_id", UUID(as_uuid=True), nullable=True
        ),
    )
    for column_name in (
        "knowledge_review_status",
        "knowledge_applicability",
        "difficulty_review_status",
        "difficulty_applicability",
    ):
        op.add_column(
            "questions", sa.Column(column_name, sa.String(16), nullable=True)
        )
    for name, condition in _QUESTION_CHECK_CONSTRAINTS:
        op.create_check_constraint(name, "questions", condition)


def _create_metadata_tables() -> None:
    op.create_table(
        "metadata_taxonomy_versions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("version_key", sa.String(64), nullable=False),
        sa.Column("subject", sa.String(64), nullable=False),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.String(16),
            nullable=False,
            server_default=sa.text("'draft'"),
        ),
        sa.Column("course_scopes", JSONB(), nullable=False),
        sa.Column("source_manifest", JSONB(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint(
            "version_key", name="uq_metadata_taxonomy_versions_version_key"
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'published')",
            name="ck_metadata_taxonomy_versions_status",
        ),
        sa.CheckConstraint(
            "(status <> 'published') OR (published_at IS NOT NULL)",
            name="ck_metadata_taxonomy_versions_published_at",
        ),
    )
    op.create_index(
        "idx_metadata_taxonomy_versions_subject_status",
        "metadata_taxonomy_versions",
        ["subject", "status"],
    )

    op.create_table(
        "metadata_taxonomy_entries",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("taxonomy_version_id", UUID(as_uuid=True), nullable=False),
        sa.Column("stable_id", sa.String(128), nullable=False),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("category", sa.String(16), nullable=False),
        sa.Column("parent_stable_id", sa.String(128), nullable=True),
        sa.Column("course_scope", sa.String(32), nullable=False),
        sa.Column("aliases", JSONB(), nullable=False),
        sa.Column("source_refs", JSONB(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["taxonomy_version_id"],
            ["metadata_taxonomy_versions.id"],
            ondelete="CASCADE",
        ),
        # 父节点必须存在于同一版本；NO ACTION 让整版级联删除仍然可行。
        sa.ForeignKeyConstraint(
            ["taxonomy_version_id", "parent_stable_id"],
            [
                "metadata_taxonomy_entries.taxonomy_version_id",
                "metadata_taxonomy_entries.stable_id",
            ],
            name="fk_metadata_taxonomy_entries_parent_same_version",
        ),
        sa.UniqueConstraint(
            "taxonomy_version_id",
            "stable_id",
            name="uq_metadata_taxonomy_entries_version_stable_id",
        ),
        sa.CheckConstraint(
            "category IN ('knowledge', 'method', 'pitfall')",
            name="ck_metadata_taxonomy_entries_category",
        ),
        sa.CheckConstraint(
            "course_scope IN "
            "('hs_required', 'hs_required_plus_selective', 'tool_prerequisite')",
            name="ck_metadata_taxonomy_entries_course_scope",
        ),
        sa.CheckConstraint(
            "parent_stable_id IS NULL OR parent_stable_id <> stable_id",
            name="ck_metadata_taxonomy_entries_parent_not_self",
        ),
    )
    op.create_index(
        "idx_metadata_taxonomy_entries_parent",
        "metadata_taxonomy_entries",
        ["taxonomy_version_id", "parent_stable_id"],
    )
    op.create_index(
        "idx_metadata_taxonomy_entries_category",
        "metadata_taxonomy_entries",
        ["taxonomy_version_id", "category"],
    )

    op.create_table(
        "question_metadata_runs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("question_id", UUID(as_uuid=True), nullable=False),
        sa.Column("question_version", sa.Integer(), nullable=False),
        sa.Column("course_scope", sa.String(32), nullable=False),
        sa.Column("input_snapshot", JSONB(), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("config_snapshot", JSONB(), nullable=False),
        sa.Column(
            "status",
            sa.String(16),
            nullable=False,
            server_default=sa.text("'queued'"),
        ),
        sa.Column(
            "generation", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("requested_by", UUID(as_uuid=True), nullable=True),
        sa.Column("lease_owner", sa.String(128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "enqueued_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("first_claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("stop_reason", sa.String(64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["question_id"], ["questions.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "idempotency_key", name="uq_question_metadata_runs_idempotency_key"
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
            name="ck_question_metadata_runs_status",
        ),
        sa.CheckConstraint(
            "course_scope IN ('hs_required', 'hs_required_plus_selective')",
            name="ck_question_metadata_runs_course_scope",
        ),
        sa.CheckConstraint(
            "generation >= 0", name="ck_question_metadata_runs_generation"
        ),
    )
    op.create_index(
        "idx_question_metadata_runs_question",
        "question_metadata_runs",
        ["question_id", "created_at"],
    )
    op.create_index(
        "idx_question_metadata_runs_status",
        "question_metadata_runs",
        ["status", "lease_expires_at"],
    )

    op.create_table(
        "question_metadata_assessments",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("question_id", UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", UUID(as_uuid=True), nullable=True),
        sa.Column("parent_assessment_id", UUID(as_uuid=True), nullable=True),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("question_version", sa.Integer(), nullable=True),
        sa.Column("input_hash", sa.String(64), nullable=True),
        sa.Column("knowledge_result", JSONB(), nullable=True),
        sa.Column("difficulty_result", JSONB(), nullable=True),
        sa.Column("difficulty_total_score", sa.Numeric(8, 4), nullable=True),
        sa.Column("difficulty_final_score", sa.Integer(), nullable=True),
        sa.Column("difficulty_label", sa.String(64), nullable=True),
        sa.Column("computed_result", JSONB(), nullable=True),
        sa.Column("evidence", JSONB(), nullable=True),
        sa.Column("issues", JSONB(), nullable=True),
        sa.Column("review_result", JSONB(), nullable=True),
        sa.Column("model_snapshot", JSONB(), nullable=True),
        sa.Column("taxonomy_version_id", UUID(as_uuid=True), nullable=True),
        sa.Column("taxonomy_content_hash", sa.String(64), nullable=True),
        sa.Column("rubric_version_id", UUID(as_uuid=True), nullable=True),
        sa.Column("rubric_content_hash", sa.String(64), nullable=True),
        sa.Column("calibration_status", sa.String(24), nullable=True),
        sa.Column("legacy_reference_id", UUID(as_uuid=True), nullable=True),
        sa.Column("created_by", UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["question_id"], ["questions.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["question_metadata_runs.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["parent_assessment_id"],
            ["question_metadata_assessments.id"],
            name="fk_question_metadata_assessments_parent",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["taxonomy_version_id"],
            ["metadata_taxonomy_versions.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rubric_version_id"], ["difficulty_rubrics.id"], ondelete="RESTRICT"
        ),
        sa.CheckConstraint(
            "source IN ('model', 'manual', 'legacy')",
            name="ck_question_metadata_assessments_source",
        ),
        sa.CheckConstraint(
            "source <> 'model' OR run_id IS NOT NULL",
            name="ck_question_metadata_assessments_model_run",
        ),
        sa.CheckConstraint(
            "source <> 'legacy' OR run_id IS NULL",
            name="ck_question_metadata_assessments_legacy_run",
        ),
        sa.CheckConstraint(
            "calibration_status IS NULL OR calibration_status IN "
            "('uncalibrated', 'calibrated')",
            name="ck_question_metadata_assessments_calibration_status",
        ),
    )
    op.create_index(
        "idx_question_metadata_assessments_question",
        "question_metadata_assessments",
        ["question_id", "created_at"],
    )
    op.create_index(
        "idx_question_metadata_assessments_run",
        "question_metadata_assessments",
        ["run_id"],
    )
    op.create_index(
        "idx_question_metadata_assessments_parent",
        "question_metadata_assessments",
        ["parent_assessment_id"],
    )

    op.create_table(
        "metadata_call_reservations",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("run_id", UUID(as_uuid=True), nullable=False),
        sa.Column("call_no", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column(
            "generation", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "status",
            sa.String(16),
            nullable=False,
            server_default=sa.text("'reserved'"),
        ),
        sa.Column(
            "reserved_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["run_id"], ["question_metadata_runs.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "run_id", "call_no", name="uq_metadata_call_reservations_run_call_no"
        ),
        sa.CheckConstraint(
            "kind IN ('analyze', 'repair', 'review')",
            name="ck_metadata_call_reservations_kind",
        ),
        sa.CheckConstraint(
            "status IN ('reserved', 'released', 'consumed', 'unknown')",
            name="ck_metadata_call_reservations_status",
        ),
        sa.CheckConstraint(
            "call_no >= 1", name="ck_metadata_call_reservations_call_no"
        ),
        sa.CheckConstraint(
            "generation >= 0", name="ck_metadata_call_reservations_generation"
        ),
    )
    op.create_index(
        "idx_metadata_call_reservations_run",
        "metadata_call_reservations",
        ["run_id", "status"],
    )

    op.create_table(
        "question_metadata_decisions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("question_id", UUID(as_uuid=True), nullable=False),
        sa.Column("dimension", sa.String(16), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("assessment_id", UUID(as_uuid=True), nullable=True),
        sa.Column("operator_id", UUID(as_uuid=True), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("question_version", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["question_id"], ["questions.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["assessment_id"],
            ["question_metadata_assessments.id"],
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "dimension IN ('knowledge', 'difficulty')",
            name="ck_question_metadata_decisions_dimension",
        ),
        sa.CheckConstraint(
            "action IN ('confirm', 'replace', 'skip')",
            name="ck_question_metadata_decisions_action",
        ),
        sa.CheckConstraint(
            "action <> 'replace' OR (reason IS NOT NULL AND btrim(reason) <> '')",
            name="ck_question_metadata_decisions_replace_reason",
        ),
    )
    op.create_index(
        "idx_question_metadata_decisions_question",
        "question_metadata_decisions",
        ["question_id", "dimension", "created_at"],
    )
    op.create_index(
        "idx_question_metadata_decisions_assessment",
        "question_metadata_decisions",
        ["assessment_id"],
    )


def _backfill_legacy_assessments() -> None:
    op.execute(_CREATE_LEGACY_MAP)
    op.execute(_INSERT_LEGACY_ASSESSMENTS)
    op.execute(_UPDATE_DIFFICULTY_POINTER)
    op.execute(_UPDATE_KNOWLEDGE_POINTER)
    op.execute(f"DROP TABLE {_LEGACY_MAP_TABLE}")


def upgrade() -> None:
    _upgrade_difficulty_rules()
    _create_metadata_tables()
    _enable_question_projection_columns()
    _backfill_legacy_assessments()
    # 回填完成、指针已可解析，才建立外键（SET NULL 由题目删除触发解引用）。
    op.create_foreign_key(
        "fk_questions_current_knowledge_assessment",
        "questions",
        "question_metadata_assessments",
        ["current_knowledge_assessment_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_questions_current_difficulty_assessment",
        "questions",
        "question_metadata_assessments",
        ["current_difficulty_assessment_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_questions_current_knowledge_assessment", "questions", type_="foreignkey"
    )
    op.drop_constraint(
        "fk_questions_current_difficulty_assessment", "questions", type_="foreignkey"
    )
    # 尽力还原迁移前的悬空引用，避免降级把原值留在已删除的表里。
    op.execute(_RESTORE_DIFFICULTY_POINTER)
    for name, _ in _QUESTION_CHECK_CONSTRAINTS:
        op.drop_constraint(name, "questions", type_="check")
    op.drop_column("questions", "current_knowledge_assessment_id")
    for column in (
        "knowledge_review_status",
        "knowledge_applicability",
        "difficulty_review_status",
        "difficulty_applicability",
    ):
        op.drop_column("questions", column)

    op.drop_table("question_metadata_decisions")
    op.drop_table("metadata_call_reservations")
    op.drop_table("question_metadata_assessments")
    op.drop_table("question_metadata_runs")
    op.drop_table("metadata_taxonomy_entries")
    op.drop_table("metadata_taxonomy_versions")

    op.alter_column(
        "difficulty_levels",
        "score",
        type_=sa.Integer(),
        existing_type=sa.Numeric(8, 4),
        existing_nullable=False,
        postgresql_using="round(score)::integer",
    )
    op.drop_constraint(
        "ck_difficulty_rubrics_published_at", "difficulty_rubrics", type_="check"
    )
    op.drop_constraint(
        "ck_difficulty_rubrics_grade_mapping_status",
        "difficulty_rubrics",
        type_="check",
    )
    op.drop_constraint(
        "ck_difficulty_rubrics_calibration_status",
        "difficulty_rubrics",
        type_="check",
    )
    op.drop_constraint(
        "uq_difficulty_rubrics_version_key", "difficulty_rubrics", type_="unique"
    )
    for column in reversed(_RUBRIC_COLUMNS):
        op.drop_column("difficulty_rubrics", column.name)
