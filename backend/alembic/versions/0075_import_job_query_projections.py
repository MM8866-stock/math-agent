"""Add STORED generated projection columns on import_jobs and targeted indexes."""

from alembic import op

revision = "0075_import_job_projections"
down_revision = "0074_import_identity"
branch_labels = None
depends_on = None

_AI_REVIEW_RECOVERY_ACTIVE_EXPR = (
    "COALESCE("
    "(stage_states -> 'ai_review_recovery' ->> 'mode') = 'current_model_review_only' "
    "AND (stage_states -> 'ai_review_recovery' ->> 'status') IN ('pending', 'running') "
    "AND (stage_states -> 'ai_review_recovery' -> 'original_job' ->> 'status') = 'succeeded' "
    "AND (stage_states -> 'ai_review_recovery' ->> 'pipeline_finished_at') IS NULL, "
    "false)"
)

_CROP_RECOVERY_DRAFT_SELF_READY_EXPR = (
    "COALESCE("
    "(stage_inputs ->> 'pipeline_version') = 'mineru-region-v1' "
    "AND status = 'awaiting_region_review'::import_job_status_enum "
    "AND current_stage = 'awaiting_region_review'::import_job_stage_enum "
    "AND cancel_requested IS FALSE "
    "AND (stage_outputs -> 'regions' -> 'recovery' ->> 'schema_version') = 'crop-review-draft-v1' "
    "AND (stage_outputs -> 'regions' -> 'recovery' ->> 'policy') = 'pdf-draft-v1' "
    "AND (stage_outputs -> 'regions' -> 'recovery' -> 'authority' ->> 'schema_version') = 'crop-recovery-authority-v1' "
    "AND (stage_outputs -> 'regions' -> 'recovery' -> 'authority' ->> 'operation_id') = (stage_outputs -> 'regions' -> 'recovery' ->> 'operation_id') "
    "AND (stage_outputs -> 'regions' -> 'recovery' -> 'authority' ->> 'operation_id') IS NOT NULL "
    "AND (stage_outputs -> 'regions' -> 'recovery' -> 'authority') ? 'paper_result_job_id', "
    "false)"
)

_MANUAL_REVIEW_SELF_READY_EXPR = (
    "COALESCE("
    "(stage_inputs ->> 'pipeline_version') = 'mineru-region-v1' "
    "AND status = 'awaiting_region_review'::import_job_status_enum "
    "AND current_stage = 'awaiting_region_review'::import_job_stage_enum "
    "AND cancel_requested IS FALSE "
    "AND (stage_outputs -> 'regions' -> 'recovery' ->> 'schema_version') = 'crop-review-draft-v1' "
    "AND (stage_outputs -> 'regions' -> 'recovery' ->> 'policy') = 'pdf-draft-v1' "
    "AND (stage_outputs -> 'regions' -> 'recovery' -> 'authority' ->> 'schema_version') = 'crop-recovery-authority-v1' "
    "AND (stage_outputs -> 'regions' -> 'recovery' -> 'authority' ->> 'operation_id') = (stage_outputs -> 'regions' -> 'recovery' ->> 'operation_id') "
    "AND (stage_outputs -> 'regions' -> 'recovery' -> 'authority' ->> 'operation_id') IS NOT NULL "
    "AND (stage_outputs -> 'regions' -> 'recovery' -> 'authority') ? 'paper_result_job_id' "
    "AND (stage_outputs -> 'regions' -> 'manual_bundles' ->> 'active') = 'true' "
    "AND (stage_outputs -> 'regions' ->> 'confirmed_revision') = (stage_outputs -> 'regions' ->> 'revision') "
    "AND (stage_outputs -> 'workflow' ->> 'phase') = 'manual_content_required' "
    "AND (stage_outputs -> 'question_review' ->> 'status') = 'pending', "
    "false)"
)


def upgrade() -> None:
    op.execute(
        f"""
        ALTER TABLE import_jobs
            ADD COLUMN pipeline_version TEXT
                GENERATED ALWAYS AS (stage_inputs ->> 'pipeline_version') STORED,
            ADD COLUMN has_recognition_review_input BOOLEAN
                GENERATED ALWAYS AS (COALESCE(stage_inputs ? 'recognition_review', false)) STORED NOT NULL,
            ADD COLUMN has_ai_review_input BOOLEAN
                GENERATED ALWAYS AS (COALESCE(stage_inputs ? 'ai_review', false)) STORED NOT NULL,
            ADD COLUMN question_review_state_status TEXT
                GENERATED ALWAYS AS (stage_states -> 'question_review' ->> 'status') STORED,
            ADD COLUMN routing_state_status TEXT
                GENERATED ALWAYS AS (stage_states -> 'routing' ->> 'status') STORED,
            ADD COLUMN extracting_state_status TEXT
                GENERATED ALWAYS AS (stage_states -> 'extracting_questions' ->> 'status') STORED,
            ADD COLUMN question_review_output_status TEXT
                GENERATED ALWAYS AS (stage_outputs -> 'question_review' ->> 'status') STORED,
            ADD COLUMN ai_review_recovery_active BOOLEAN
                GENERATED ALWAYS AS ({_AI_REVIEW_RECOVERY_ACTIVE_EXPR}) STORED NOT NULL,
            ADD COLUMN crop_recovery_draft_self_ready BOOLEAN
                GENERATED ALWAYS AS ({_CROP_RECOVERY_DRAFT_SELF_READY_EXPR}) STORED NOT NULL,
            ADD COLUMN manual_review_self_ready BOOLEAN
                GENERATED ALWAYS AS ({_MANUAL_REVIEW_SELF_READY_EXPR}) STORED NOT NULL
        """
    )
    op.execute(
        """
        CREATE INDEX idx_import_jobs_paper_review_order
            ON import_jobs (paper_id, manual_review_self_ready DESC, created_at DESC, id DESC)
        """
    )
    op.execute(
        """
        CREATE INDEX idx_questions_provisional
            ON questions (id)
            WHERE quality_status = 'provisional'
        """
    )


def downgrade() -> None:
    op.drop_index("idx_questions_provisional", table_name="questions")
    op.drop_index("idx_import_jobs_paper_review_order", table_name="import_jobs")
    op.execute(
        """
        ALTER TABLE import_jobs
            DROP COLUMN manual_review_self_ready,
            DROP COLUMN crop_recovery_draft_self_ready,
            DROP COLUMN ai_review_recovery_active,
            DROP COLUMN question_review_output_status,
            DROP COLUMN extracting_state_status,
            DROP COLUMN routing_state_status,
            DROP COLUMN question_review_state_status,
            DROP COLUMN has_ai_review_input,
            DROP COLUMN has_recognition_review_input,
            DROP COLUMN pipeline_version
        """
    )
