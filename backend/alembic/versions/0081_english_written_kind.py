"""保留正式英语题的笔试细类，仅回填来源一致的历史题。"""

from alembic import op
import sqlalchemy as sa

revision = "0081_english_written_kind"
down_revision = "0080_import_identity_bucket"
branch_labels = None
depends_on = None

_KINDS = (
    "grammar_fill", "vocabulary_bank", "cloze", "reading_comprehension",
    "sentence_restoration", "summary_writing", "translation", "guided_writing",
    "single_choice", "blank_filling", "other_subjective",
)


def upgrade() -> None:
    op.add_column("questions", sa.Column("english_question_kind", sa.String(40), nullable=True))
    op.create_check_constraint(
        "ck_questions_english_written_kind", "questions",
        sa.or_(
            sa.column("english_question_kind").is_(None),
            sa.and_(sa.column("subject") == "english", sa.column("english_question_kind").in_(_KINDS)),
        ),
    )
    # SQL 中只使用当前迁移固定的枚举常量。
    op.execute(sa.text("""
        WITH source_kinds AS (
            SELECT pq.question_id, c.split_evidence->>'english_question_kind' AS kind
            FROM paper_questions pq
            JOIN questions q ON q.id = pq.question_id AND q.subject = 'english'
            JOIN question_candidates c ON c.id = pq.candidate_id
            JOIN import_jobs j ON j.id = c.import_job_id AND j.paper_id = pq.paper_id
            WHERE j.stage_inputs->>'subject' = 'english'
        ), confirmed AS (
            SELECT question_id, min(kind) AS kind FROM source_kinds
            GROUP BY question_id
            HAVING count(*) = count(kind) AND count(DISTINCT kind) = 1 AND min(kind) IN :kinds
        )
        UPDATE questions q SET english_question_kind = confirmed.kind
        FROM confirmed WHERE q.id = confirmed.question_id
    """).bindparams(sa.bindparam("kinds", value=_KINDS, expanding=True)))


def downgrade() -> None:
    op.drop_constraint("ck_questions_english_written_kind", "questions", type_="check")
    op.drop_column("questions", "english_question_kind")
