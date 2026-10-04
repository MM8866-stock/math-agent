"""Separate embedding text format from binding storage namespaces.

Revision ID: 0020_binding_versions
Revises: 0019_provider_revisions
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0020_binding_versions"
down_revision = "0019_provider_revisions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """给 model_bindings 增加 embedding 命名空间/版本列与校验约束、回填历史绑定，并新建 embedding_refresh_failures 表。"""
    op.add_column(
        "model_bindings",
        sa.Column("embedding_version", sa.String(256), nullable=True),
    )
    op.add_column(
        "model_bindings",
        sa.Column(
            "embedding_namespace_state",
            sa.String(16),
            nullable=False,
            server_default=sa.text("'trusted'"),
        ),
    )
    op.create_check_constraint(
        "ck_model_bindings_embedding_namespace_state",
        "model_bindings",
        "embedding_namespace_state IN ('trusted', 'quarantined')",
    )

    connection = op.get_bind()
    connection.execute(
        sa.text(
            """
            UPDATE model_bindings
            SET embedding_version = CASE
                WHEN purpose = 'question_embedding' AND status = 'active'
                    THEN COALESCE(NULLIF(parameters->>'vector_text_version', ''),
                                  'question-v1')
                ELSE COALESCE(NULLIF(parameters->>'vector_text_version', ''),
                              'question-v1') || ':binding:' || id::text
            END
            """
        )
    )

    # The 0019 rebuild implementation wrote the target binding into the active
    # binding's legacy namespace. Preserve stable databases as-is, but quarantine
    # an active namespace whenever a historical job proves that it may be mixed.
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
                        FROM embedding_rebuild_jobs AS rebuild
                        WHERE rebuild.old_binding_id = active_binding.id
                          AND (
                              rebuild.status IN (
                                  'running',
                                  'failed',
                                  'ready_to_switch',
                                  'cancelled'
                              )
                              OR (
                                  rebuild.status = 'queued'
                                  AND (
                                      rebuild.processed_count > 0
                                      OR rebuild.retry_count > 0
                                      OR rebuild.started_at IS NOT NULL
                                      OR rebuild.current_error IS NOT NULL
                                  )
                              )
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
                                    active_binding.parameters->>'vector_text_version',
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
                            'embedding rebuild superseded by namespace repair',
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
                            'reason', 'legacy rebuild may have mixed vectors',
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
                                'migration_revision', '0020_binding_versions'
                            ),
                            active_binding.model_name,
                            (SELECT embedding_version
                             FROM model_bindings
                             WHERE id = selected_target_id)
                        );
                    END IF;
                END LOOP;
            END
            $$;
            """
        )
    )

    # Safe queued jobs and non-contaminating live jobs still need to restart in
    # their newly isolated target namespace.
    connection.execute(
        sa.text(
            """
            UPDATE embedding_rebuild_jobs AS rebuild
            SET status = 'queued',
                processed_count = 0,
                failed_count = 0,
                progress = 0,
                current_error = NULL,
                cancel_requested = rebuild.cancel_requested,
                retry_count = 0,
                started_at = NULL,
                completed_at = NULL
            FROM model_bindings AS active_binding
            WHERE rebuild.old_binding_id = active_binding.id
              AND active_binding.embedding_namespace_state = 'trusted'
              AND rebuild.status IN ('queued', 'running', 'ready_to_switch')
            """
        )
    )
    connection.execute(
        sa.text(
            """
            UPDATE model_bindings AS binding
            SET status = 'rebuilding'
            FROM embedding_rebuild_jobs AS rebuild
            JOIN model_bindings AS active_binding
              ON active_binding.id = rebuild.old_binding_id
            WHERE rebuild.new_binding_id = binding.id
              AND active_binding.embedding_namespace_state = 'trusted'
              AND rebuild.status = 'queued'
            """
        )
    )

    op.alter_column("model_bindings", "embedding_version", nullable=False)
    op.alter_column(
        "model_bindings",
        "embedding_version",
        server_default=sa.text("'question-v1:binding:' || gen_random_uuid()::text"),
    )
    op.create_unique_constraint(
        "uq_model_bindings_embedding_version",
        "model_bindings",
        ["embedding_version"],
    )
    _create_embedding_refresh_failures()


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
        postgresql_where=sa.text(
            "question_id IS NOT NULL AND resolved_at IS NULL"
        ),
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
        postgresql_where=sa.text(
            "candidate_id IS NOT NULL AND resolved_at IS NULL"
        ),
    )


def downgrade() -> None:
    """删除引用该版本的嵌入、重建任务与绑定行，撤销新增约束/列，并删除 embedding_refresh_failures 表。"""
    connection = op.get_bind()
    unresolved_current_failure = connection.execute(
        sa.text(
            """
            SELECT EXISTS (
                SELECT 1
                FROM embedding_refresh_failures AS failure
                JOIN questions AS question ON question.id = failure.question_id
                JOIN model_bindings AS binding ON binding.id = failure.binding_id
                JOIN model_providers AS provider ON provider.id = binding.provider_id
                JOIN model_provider_revisions AS revision
                  ON revision.id = failure.provider_revision_id
                WHERE failure.resolved_at IS NULL
                  AND failure.question_id IS NOT NULL
                  AND failure.content_fingerprint = question.content_fingerprint
                  AND failure.embedding_version = binding.embedding_version
                  AND binding.status = 'active'
                  AND revision.provider_id = provider.id
                  AND revision.provider_version = provider.version
                UNION ALL
                SELECT 1
                FROM embedding_refresh_failures AS failure
                JOIN question_candidates AS candidate
                  ON candidate.id = failure.candidate_id
                JOIN import_jobs AS job ON job.id = candidate.import_job_id
                WHERE failure.resolved_at IS NULL
                  AND failure.candidate_id IS NOT NULL
                  AND failure.content_fingerprint = candidate.content_fingerprint
                  AND failure.binding_id::text =
                      job.stage_inputs->'embedding_binding_snapshot'->>'binding_id'
                  AND failure.provider_revision_id::text =
                      job.stage_inputs->'embedding_binding_snapshot'->>
                          'provider_revision_id'
                  AND failure.embedding_version =
                      job.stage_inputs->'embedding_binding_snapshot'->>
                          'embedding_version'
            )
            """
        )
    ).scalar()
    if unresolved_current_failure:
        raise RuntimeError(
            "Cannot downgrade while current embedding refresh failures are unresolved"
        )
    unsafe_active = connection.execute(
        sa.text(
            """
            SELECT EXISTS (
                SELECT 1
                FROM model_bindings
                WHERE purpose = 'question_embedding'
                  AND status = 'active'
                  AND (
                      embedding_namespace_state = 'quarantined'
                      OR embedding_version <> COALESCE(
                          NULLIF(parameters->>'vector_text_version', ''),
                          'question-v1'
                      )
                  )
            )
            """
        )
    ).scalar()
    if unsafe_active:
        raise RuntimeError(
            "Cannot downgrade while the active embedding namespace is "
            "quarantined or binding-specific"
        )

    binding_specific_work = connection.execute(
        sa.text(
            """
            SELECT EXISTS (
                SELECT 1
                FROM embedding_rebuild_jobs AS rebuild
                JOIN model_bindings AS binding
                  ON binding.id = rebuild.new_binding_id
                WHERE rebuild.status IN (
                    'queued', 'running', 'failed', 'ready_to_switch'
                )
                  AND binding.embedding_version <> COALESCE(
                      NULLIF(binding.parameters->>'vector_text_version', ''),
                      'question-v1'
                  )
                UNION ALL
                SELECT 1
                FROM import_jobs AS job
                JOIN model_bindings AS binding
                  ON binding.id::text =
                     job.stage_inputs->'embedding_binding_snapshot'->>'binding_id'
                WHERE job.status IN ('queued', 'running', 'failed')
                  AND job.stage_inputs->'embedding_binding_snapshot'->>
                      'embedding_version' = binding.embedding_version
                  AND binding.embedding_version <> COALESCE(
                      NULLIF(binding.parameters->>'vector_text_version', ''),
                      'question-v1'
                  )
            )
            """
        )
    ).scalar()
    if binding_specific_work:
        raise RuntimeError(
            "Cannot downgrade while rebuild or import work references a "
            "binding-specific embedding namespace"
        )

    op.drop_table("embedding_refresh_failures")

    # Non-active isolated namespaces are unreadable by 0019. Migration-created
    # repair bindings are also removed in FK order when repair never switched.
    connection.execute(
        sa.text(
            """
            DELETE FROM question_embeddings AS embedding
            USING model_bindings AS binding
            WHERE binding.purpose = 'question_embedding'
              AND embedding.embedding_version = binding.embedding_version
              AND binding.embedding_version <> COALESCE(
                  NULLIF(binding.parameters->>'vector_text_version', ''),
                  'question-v1'
              )
            """
        )
    )
    connection.execute(
        sa.text(
            """
            DELETE FROM embedding_rebuild_jobs
            WHERE old_binding_id IN (
                      SELECT entity_id
                      FROM audit_events
                      WHERE entity_type = 'model_binding'
                        AND action = 'embedding_namespace.repair_created'
                  )
               OR new_binding_id IN (
                      SELECT entity_id
                      FROM audit_events
                      WHERE entity_type = 'model_binding'
                        AND action = 'embedding_namespace.repair_created'
                  )
            """
        )
    )
    connection.execute(
        sa.text(
            """
            DELETE FROM model_bindings
            WHERE id IN (
                      SELECT entity_id
                      FROM audit_events
                      WHERE entity_type = 'model_binding'
                        AND action = 'embedding_namespace.repair_created'
                  )
              AND status <> 'active'
            """
        )
    )
    op.drop_constraint(
        "uq_model_bindings_embedding_version",
        "model_bindings",
        type_="unique",
    )
    op.drop_constraint(
        "ck_model_bindings_embedding_namespace_state",
        "model_bindings",
        type_="check",
    )
    op.drop_column("model_bindings", "embedding_namespace_state")
    op.drop_column("model_bindings", "embedding_version")
