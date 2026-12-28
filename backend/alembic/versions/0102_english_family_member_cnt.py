"""词族逐题投影细化到原形粒度，支持按成员课标等级排除。

按现有 members 归属从出现记录回填，保持升级前的词族归属。
升级后执行 rebuild-english-rankings 应用新词表并生成 v3 排行快照。
"""

from alembic import op

revision = "0102_english_family_member_cnt"
down_revision = "0101_english_lexicon_overrides"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 阻止应用进程在备份与清空之间写入投影。
    op.execute("LOCK TABLE english_family_counts IN ACCESS EXCLUSIVE MODE")
    # 考查位置角色与迁移时的 TESTED_ROLES 一致。
    op.execute(
        """
        CREATE TEMP TABLE _family_backfill ON COMMIT DROP AS
        SELECT m.question_id, m.headword, w.lemma,
               count(*)::int AS total,
               (count(*) FILTER (WHERE w.segment_role IN ('option', 'word_bank', 'given_word')))::int AS tested,
               array_agg(DISTINCT w.pos) AS positions,
               array_agg(DISTINCT w.pos) FILTER (WHERE w.segment_role IN ('option', 'word_bank', 'given_word')) AS tested_positions
        FROM (
            SELECT question_id, headword, unnest(members) AS lemma
            FROM english_family_counts
        ) m
        JOIN english_word_occurrences w
          ON w.question_id = m.question_id AND w.lemma = m.lemma
        GROUP BY m.question_id, m.headword, w.lemma
        """
    )
    op.execute("TRUNCATE english_family_counts")
    op.execute(
        """
        ALTER TABLE english_family_counts
            DROP CONSTRAINT english_family_counts_pkey,
            DROP COLUMN members,
            DROP COLUMN tested_members,
            ADD COLUMN lemma text COLLATE "C" NOT NULL,
            ADD CONSTRAINT english_family_counts_pkey
                PRIMARY KEY (question_id, headword, lemma)
        """
    )
    op.execute(
        """
        INSERT INTO english_family_counts
            (question_id, headword, lemma, total, tested, positions, tested_positions)
        SELECT question_id, headword, lemma, total, tested, positions, tested_positions
        FROM _family_backfill
        """
    )
    op.execute("DELETE FROM english_rank_snapshot")


def downgrade() -> None:
    op.execute("LOCK TABLE english_family_counts IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """
        CREATE TEMP TABLE _family_restore ON COMMIT DROP AS
        WITH base AS (
            SELECT question_id, headword,
                   sum(total)::int AS total, sum(tested)::int AS tested,
                   array_agg(lemma) AS members,
                   array_agg(lemma) FILTER (WHERE tested > 0) AS tested_members
            FROM english_family_counts
            GROUP BY question_id, headword
        ), pos AS (
            SELECT question_id, headword, array_agg(DISTINCT p) AS positions
            FROM english_family_counts, unnest(positions) p
            GROUP BY question_id, headword
        ), tested_pos AS (
            SELECT question_id, headword, array_agg(DISTINCT p) AS tested_positions
            FROM english_family_counts, unnest(tested_positions) p
            GROUP BY question_id, headword
        )
        SELECT * FROM base
        JOIN pos USING (question_id, headword)
        LEFT JOIN tested_pos USING (question_id, headword)
        """
    )
    op.execute("TRUNCATE english_family_counts")
    op.execute(
        """
        ALTER TABLE english_family_counts
            DROP CONSTRAINT english_family_counts_pkey,
            DROP COLUMN lemma,
            ADD COLUMN members text[] NOT NULL,
            ADD COLUMN tested_members text[],
            ADD CONSTRAINT english_family_counts_pkey PRIMARY KEY (question_id, headword)
        """
    )
    op.execute(
        """
        INSERT INTO english_family_counts
            (question_id, headword, total, tested, members, tested_members,
             positions, tested_positions)
        SELECT question_id, headword, total, tested, members, tested_members,
               positions, tested_positions
        FROM _family_restore
        """
    )
    op.execute("DELETE FROM english_rank_snapshot")
