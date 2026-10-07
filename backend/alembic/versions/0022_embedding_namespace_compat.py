"""repair databases that already applied the legacy 0020 migration

Revision ID: 0022_embedding_namespace_compat
Revises: 0021_question_figure_refs
Create Date: 2026-07-23
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0022_embedding_namespace_compat"
down_revision = "0021_question_figure_refs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """修复已应用旧版 0020 的库：按需补 model_bindings 的命名空间列/约束、修复不完整命名空间数据并补齐 embedding_refresh_failures 表。"""
    connection = op.get_bind()
    legacy_0020_applied = not _has_column(
        connection,
        "model_bindings",
        "embedding_namespace_state",
    )

    if legacy_0020_applied:
        op.add_column(
            "model_bindings",
            sa.Column(
                "embedding_namespace_state",
                sa.String(16),
                nullable=False,
                server_default=sa.text("'trusted'"),
            ),
        )

    if not _has_check_constraint(
        connection,
        "model_bindings",
        "ck_model_bindings_embedding_namespace_state",
    ):
        op.create_check_constraint(
            "ck_model_bindings_embedding_namespace_state",
            "model_bindings",
            "embedding_namespace_state IN ('trusted', 'quarantined')",
        )

    if legacy_0020_applied:
        _repair_incomplete_legacy_namespaces(connection)

    # Legacy 0020 deleted every formal-question vector in the active legacy
    # namespace before resetting rebuild jobs. Its historical job states do not
    # prove contamination, so complete active coverage stays trusted and keeps
    # its ``binding:<uuid>`` namespaces. Deployments must stop legacy workers
    # while migrating; concurrent writes cannot be inferred from persisted state.
    op.alter_column(
        "model_bindings",
        "embedding_version",
        existing_type=sa.String(256),
        existing_nullable=False,
        server_default=sa.text("'question-v1:binding:' || gen_random_uuid()::text"),
    )

    if not _has_table(connection, "embedding_refresh_failures"):
        _create_embedding_refresh_failures()


def _repair_incomplete_legacy_namespaces(connection) -> None:
    connection.execute(
        sa.text(
            """
            DO $$
            DECLARE
                active_binding RECORD;
                selected_rebuild_id uuid;
                selected_target_id uuid;
                repair_binding_id uuid;
                repair_rebuild_id uuid;
                repair_config_version integer;
                question_total integer;
            BEGIN
                SELECT COUNT(*) INTO question_total FROM questions;

                FOR active_binding IN
                    SELECT binding.*
                    FROM model_bindings AS binding
                    WHERE binding.purpose = 'question_embedding'
                      AND binding.status = 'active'
                LOOP
                    IF NOT EXISTS (
                        SELECT 1
                        FROM questions AS question
                        WHERE NOT EXISTS (
                            SELECT 1
                            FROM question_embeddings AS embedding
                            WHERE embedding.question_id = question.id
                              AND embedding.embedding_version =
                                  active_binding.embedding_version
                        )
                    ) THEN
                        CONTINUE;
                    END IF;

                    UPDATE model_bindings
                    SET embedding_namespace_state = 'quarantined'
                    WHERE id = active_binding.id;

                    selected_rebuild_id := NULL;
                    selected_target_id := NULL;
                    repair_rebuild_id := NULL;
                    SELECT rebuild.id, rebuild.new_binding_id
                    INTO selected_rebuild_id, selected_target_id
                    FROM embedding_rebuild_jobs AS rebuild
                    WHERE rebuild.old_binding_id = active_binding.id
                      AND rebuild.status IN (
                          'queued', 'running', 'ready_to_switch'
                      )
                      AND rebuild.cancel_requested IS FALSE
                    ORDER BY rebuild.created_at DESC, rebuild.id DESC
                    LIMIT 1;

                    IF selected_rebuild_id IS NULL THEN
                        repair_binding_id := gen_random_uuid();
                        repair_rebuild_id := gen_random_uuid();
                        SELECT COALESCE(MAX(config_version), 0) + 1
                        INTO repair_config_version
                        FROM model_bindings
                        WHERE purpose = active_binding.purpose;

                        INSERT INTO model_bindings (
                            id,
                            purpose,
                            provider_id,
                            model_name,
                            parameters,
                            embedding_version,
                            embedding_namespace_state,
                            config_version,
                            is_enabled,
                            status,
                            created_by,
                            updated_by
                        ) VALUES (
                            repair_binding_id,
                            active_binding.purpose,
                            active_binding.provider_id,
                            active_binding.model_name,
                            active_binding.parameters,
                            COALESCE(
                                NULLIF(
                                    active_binding.parameters->>
                                        'vector_text_version',
                                    ''
                                ),
                                'question-v1'
                            ) || ':binding:' || repair_binding_id::text,
                            'trusted',
                            repair_config_version,
                            active_binding.is_enabled,
                            'rebuilding',
                            active_binding.created_by,
                            active_binding.updated_by
                        );

                        INSERT INTO embedding_rebuild_jobs (
                            id,
                            old_binding_id,
                            new_binding_id,
                            status,
                            total_count,
                            created_by
                        ) VALUES (
                            repair_rebuild_id,
                            active_binding.id,
                            repair_binding_id,
                            'queued',
                            question_total,
                            active_binding.updated_by
                        );
                        selected_rebuild_id := repair_rebuild_id;
                        selected_target_id := repair_binding_id;
                    ELSE
                        UPDATE model_bindings
                        SET status = 'rebuilding'
                        WHERE id = selected_target_id;
                        UPDATE embedding_rebuild_jobs
                        SET status = 'queued',
                            processed_count = 0,
                            failed_count = 0,
                            progress = 0,
                            current_error = NULL,
                            cancel_requested = FALSE,
                            retry_count = 0,
                            started_at = NULL,
                            completed_at = NULL
                        WHERE id = selected_rebuild_id;
                    END IF;

                    UPDATE embedding_rebuild_jobs
                    SET status = 'failed',
                        failed_count = GREATEST(failed_count, 1),
                        current_error =
                            'embedding rebuild superseded by incomplete namespace repair',
                        cancel_requested = FALSE,
                        completed_at = now()
                    WHERE old_binding_id = active_binding.id
                      AND id <> selected_rebuild_id
                      AND status IN ('queued', 'running', 'ready_to_switch');

                    UPDATE model_bindings AS binding
                    SET status = 'failed'
                    FROM embedding_rebuild_jobs AS rebuild
                    WHERE rebuild.old_binding_id = active_binding.id
                      AND rebuild.id <> selected_rebuild_id
                      AND rebuild.new_binding_id = binding.id
                      AND rebuild.status = 'failed'
                      AND binding.status <> 'active';

                    INSERT INTO audit_events (
                        id,
                        entity_type,
                        entity_id,
                        action,
                        actor_role,
                        evidence,
                        embedding_model,
                        embedding_version
                    ) VALUES (
                        gen_random_uuid(),
                        'model_binding',
                        active_binding.id,
                        'embedding_namespace.quarantined',
                        'system',
                        jsonb_build_object(
                            'reason',
                                'legacy 0020 removed active vectors; coverage incomplete',
                            'repair_rebuild_id', selected_rebuild_id,
                            'repair_binding_id', selected_target_id
                        ),
                        active_binding.model_name,
                        active_binding.embedding_version
                    );

                    IF repair_rebuild_id IS NOT NULL THEN
                        INSERT INTO audit_events (
                            id,
                            entity_type,
                            entity_id,
                            action,
                            actor_role,
                            evidence,
                            embedding_model,
                            embedding_version
                        ) VALUES (
                            gen_random_uuid(),
                            'model_binding',
                            selected_target_id,
                            'embedding_namespace.repair_created',
                            'system',
                            jsonb_build_object(
                                'source_binding_id', active_binding.id,
                                'migration_revision',
                                    '0022_embedding_namespace_compat'
                            ),
                            active_binding.model_name,
                            (
                                SELECT embedding_version
                                FROM model_bindings
                                WHERE id = selected_target_id
                            )
                        );
                    END IF;
                END LOOP;
            END
            $$;
            """
        )
    )


def _create_embedding_refresh_failures() -> None:
    op.create_table(
        "embedding_refresh_failures",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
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
        sa.Column(
            "binding_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("model_bindings.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "provider_revision_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("model_provider_revisions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("content_fingerprint", sa.String(64), nullable=False),
        sa.Column("embedding_version", sa.String(256), nullable=False),
        sa.Column("error_code", sa.String(64), nullable=False),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column(
            "failed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(question_id IS NOT NULL) <> (candidate_id IS NOT NULL)",
            name="ck_embedding_refresh_failures_exactly_one_owner",
        ),
    )
    op.create_index(
        "uq_embedding_refresh_failures_question_scope",
        "embedding_refresh_failures",
        [
            "question_id",
            "binding_id",
            "provider_revision_id",
            "content_fingerprint",
            "embedding_version",
        ],
        unique=True,
        postgresql_where=sa.text("question_id IS NOT NULL AND resolved_at IS NULL"),
    )
    op.create_index(
        "uq_embedding_refresh_failures_candidate_scope",
        "embedding_refresh_failures",
        [
            "candidate_id",
            "binding_id",
            "provider_revision_id",
            "content_fingerprint",
            "embedding_version",
        ],
        unique=True,
        postgresql_where=sa.text("candidate_id IS NOT NULL AND resolved_at IS NULL"),
    )


def _has_table(connection, table_name: str) -> bool:
    return sa.inspect(connection).has_table(table_name)


def _has_column(connection, table_name: str, column_name: str) -> bool:
    return any(
        column["name"] == column_name
        for column in sa.inspect(connection).get_columns(table_name)
    )


def _has_check_constraint(
    connection,
    table_name: str,
    constraint_name: str,
) -> bool:
    return any(
        constraint["name"] == constraint_name
        for constraint in sa.inspect(connection).get_check_constraints(table_name)
    )


def downgrade() -> None:
    # This compatibility revision makes a legacy 0020 database match the schema
    # currently defined by 0020. Keep those objects until 0020's own downgrade.
    """空操作：本兼容迁移只补齐旧库结构，相关对象留待 0020 自身回退时删除。"""
    pass
