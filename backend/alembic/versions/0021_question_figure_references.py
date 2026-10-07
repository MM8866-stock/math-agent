"""normalize formal-question image artifact references

Revision ID: 0021_question_figure_refs
Revises: 0020_binding_versions
Create Date: 2026-07-22
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0021_question_figure_refs"
down_revision = "0020_binding_versions"
branch_labels = None
depends_on = None

_UUID_PATTERN = (
    r"^("
    r"[0-9A-Fa-f]{32}"
    r"|[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}"
    r"|\{[0-9A-Fa-f]{32}\}"
    r"|\{[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\}"
    r")$"
)


def upgrade() -> None:
    """新建 question_figure_references 表，并把 questions.figures 里的图片引用规范化迁移进该表。"""
    op.create_table(
        "question_figure_references",
        sa.Column(
            "question_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column(
            "artifact_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column("path", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "position >= 0",
            name="ck_question_figure_references_position_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["questions.id"],
            name="fk_question_figure_references_question",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["artifact_id"],
            ["processing_artifacts.id"],
            name="fk_question_figure_references_artifact",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint(
            "question_id",
            "position",
            name="pk_question_figure_references",
        ),
    )
    op.create_index(
        "idx_question_figure_references_artifact",
        "question_figure_references",
        ["artifact_id"],
    )
    _validate_existing_figures()
    op.execute(
        """
        INSERT INTO question_figure_references (
            question_id,
            position,
            artifact_id,
            path
        )
        SELECT
            question.id,
            figure.ordinality - 1,
            (figure.value ->> 'artifact_id')::uuid,
            btrim(figure.value ->> 'path')
        FROM questions AS question
        CROSS JOIN LATERAL jsonb_array_elements(
            CASE
                WHEN jsonb_typeof(question.figures) = 'array' THEN question.figures
                ELSE '[]'::jsonb
            END
        ) WITH ORDINALITY AS figure(value, ordinality)
        ORDER BY question.id, figure.ordinality
        """
    )
    _normalize_json_mirror()


def downgrade() -> None:
    """把图片引用回写回 questions.figures 镜像，再删除 question_figure_references 表及其索引。"""
    _normalize_json_mirror()
    op.drop_index(
        "idx_question_figure_references_artifact",
        table_name="question_figure_references",
    )
    op.drop_table("question_figure_references")


def _validate_existing_figures() -> None:
    connection = op.get_bind()
    invalid_top_level = connection.execute(
        sa.text(
            """
            SELECT EXISTS (
                SELECT 1
                FROM questions
                WHERE figures IS NOT NULL
                  AND COALESCE(jsonb_typeof(figures), 'null') NOT IN ('array', 'null')
            )
            """
        )
    ).scalar_one()
    invalid_reference = connection.execute(
        sa.text(
            """
            SELECT EXISTS (
                SELECT 1
                FROM questions AS question
                CROSS JOIN LATERAL jsonb_array_elements(
                    CASE
                        WHEN jsonb_typeof(question.figures) = 'array'
                            THEN question.figures
                        ELSE '[]'::jsonb
                    END
                ) AS figure(value)
                LEFT JOIN LATERAL (
                    SELECT CASE
                        WHEN jsonb_typeof(figure.value) = 'object'
                         AND jsonb_typeof(figure.value -> 'artifact_id') = 'string'
                         AND COALESCE(figure.value ->> 'artifact_id', '')
                             ~ :uuid_pattern
                            THEN (figure.value ->> 'artifact_id')::uuid
                        ELSE NULL
                    END AS artifact_id
                ) AS parsed ON TRUE
                LEFT JOIN processing_artifacts AS artifact
                  ON artifact.id = parsed.artifact_id
                LEFT JOIN files AS file_record ON file_record.id = artifact.file_id
                WHERE jsonb_typeof(figure.value) <> 'object'
                   OR jsonb_typeof(figure.value -> 'artifact_id')
                      IS DISTINCT FROM 'string'
                   OR jsonb_typeof(figure.value -> 'path')
                      IS DISTINCT FROM 'string'
                   OR (
                       jsonb_typeof(figure.value) = 'object'
                       AND figure.value - 'artifact_id' - 'path' <> '{}'::jsonb
                   )
                   OR parsed.artifact_id IS NULL
                   OR NULLIF(btrim(figure.value ->> 'path'), '') IS NULL
                   OR char_length(btrim(figure.value ->> 'path')) > 2048
                   OR artifact.id IS NULL
                   OR artifact.artifact_type <> 'mineru_image'
                   OR file_record.mime_type NOT LIKE 'image/%'
            )
            """
        ),
        {"uuid_pattern": _UUID_PATTERN},
    ).scalar_one()
    invalid_candidate_top_level = connection.execute(
        sa.text(
            """
            SELECT EXISTS (
                SELECT 1
                FROM question_candidates
                WHERE figures IS NOT NULL
                  AND COALESCE(jsonb_typeof(figures), 'null') NOT IN ('array', 'null')
            )
            """
        )
    ).scalar_one()
    invalid_candidate_reference = connection.execute(
        sa.text(
            """
            SELECT EXISTS (
                SELECT 1
                FROM question_candidates AS candidate
                CROSS JOIN LATERAL jsonb_array_elements(
                    CASE
                        WHEN jsonb_typeof(candidate.figures) = 'array'
                            THEN candidate.figures
                        ELSE '[]'::jsonb
                    END
                ) AS figure(value)
                LEFT JOIN LATERAL (
                    SELECT CASE
                        WHEN jsonb_typeof(figure.value) = 'object'
                         AND jsonb_typeof(figure.value -> 'artifact_id') = 'string'
                         AND COALESCE(figure.value ->> 'artifact_id', '')
                             ~ :uuid_pattern
                            THEN (figure.value ->> 'artifact_id')::uuid
                        ELSE NULL
                    END AS artifact_id
                ) AS parsed ON TRUE
                LEFT JOIN processing_artifacts AS artifact
                  ON artifact.id = parsed.artifact_id
                LEFT JOIN files AS file_record ON file_record.id = artifact.file_id
                WHERE jsonb_typeof(figure.value) <> 'object'
                   OR jsonb_typeof(figure.value -> 'artifact_id')
                      IS DISTINCT FROM 'string'
                   OR jsonb_typeof(figure.value -> 'path')
                      IS DISTINCT FROM 'string'
                   OR (
                       jsonb_typeof(figure.value) = 'object'
                       AND figure.value - 'artifact_id' - 'path' <> '{}'::jsonb
                   )
                   OR parsed.artifact_id IS NULL
                   OR NULLIF(btrim(figure.value ->> 'path'), '') IS NULL
                   OR char_length(btrim(figure.value ->> 'path')) > 2048
                   OR artifact.id IS NULL
                   OR artifact.import_job_id <> candidate.import_job_id
                   OR artifact.artifact_type <> 'mineru_image'
                   OR file_record.mime_type NOT LIKE 'image/%'
            )
            """
        ),
        {"uuid_pattern": _UUID_PATTERN},
    ).scalar_one()
    if (
        invalid_top_level
        or invalid_reference
        or invalid_candidate_top_level
        or invalid_candidate_reference
    ):
        raise RuntimeError(
            "Question figures contain invalid or missing image artifact references"
        )


def _normalize_json_mirror() -> None:
    op.execute(
        """
        UPDATE questions AS question
        SET figures = normalized.figures
        FROM (
            SELECT
                reference.question_id,
                jsonb_agg(
                    jsonb_build_object(
                        'artifact_id', reference.artifact_id::text,
                        'path', reference.path
                    )
                    ORDER BY reference.position
                ) AS figures
            FROM question_figure_references AS reference
            GROUP BY reference.question_id
        ) AS normalized
        WHERE question.id = normalized.question_id
        """
    )
    op.execute(
        """
        UPDATE question_candidates AS candidate
        SET figures = normalized.figures
        FROM (
            SELECT
                source.id AS candidate_id,
                jsonb_agg(
                    jsonb_build_object(
                        'artifact_id',
                        (figure.value ->> 'artifact_id')::uuid::text,
                        'path', btrim(figure.value ->> 'path')
                    )
                    ORDER BY figure.ordinality
                ) AS figures
            FROM question_candidates AS source
            CROSS JOIN LATERAL jsonb_array_elements(
                CASE
                    WHEN jsonb_typeof(source.figures) = 'array'
                        THEN source.figures
                    ELSE '[]'::jsonb
                END
            ) WITH ORDINALITY AS figure(value, ordinality)
            GROUP BY source.id
        ) AS normalized
        WHERE candidate.id = normalized.candidate_id
        """
    )
    op.execute(
        """
        UPDATE question_candidates AS candidate
        SET figures = NULL
        WHERE candidate.figures IS NOT NULL
          AND NOT EXISTS (
              SELECT 1
              FROM jsonb_array_elements(
                  CASE
                      WHEN jsonb_typeof(candidate.figures) = 'array'
                          THEN candidate.figures
                      ELSE '[]'::jsonb
                  END
              )
          )
        """
    )
    op.execute(
        """
        UPDATE questions AS question
        SET figures = NULL
        WHERE question.figures IS NOT NULL
          AND NOT EXISTS (
              SELECT 1
              FROM question_figure_references AS reference
              WHERE reference.question_id = question.id
          )
        """
    )
