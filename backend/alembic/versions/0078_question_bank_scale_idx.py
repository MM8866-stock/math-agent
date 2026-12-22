"""Add scale indexes and STORED search/filter projections across core question bank tables."""

from alembic import op

revision = "0078_question_bank_scale_idx"
down_revision = "0077_learning_grading"
branch_labels = None
depends_on = None

# Must stay character-for-character identical to _TEXT_WHITESPACE in app/services/questions/queries.py.
_TEXT_WHITESPACE_SQL = (
    r"E'\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f "
    r"\u0085\u00a0\u1680"
    r"\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    r"\u2028\u2029\u202f\u205f\u3000'"
)


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION question_options_search_text(options_json jsonb)
        RETURNS text
        LANGUAGE sql
        IMMUTABLE
        PARALLEL SAFE
        AS $$
            SELECT CASE
                WHEN options_json IS NULL THEN NULL
                ELSE (
                    SELECT string_agg(
                        CASE
                            WHEN jsonb_typeof(elem) = 'object' THEN elem ->> 'text'
                            WHEN jsonb_typeof(elem) = 'string' THEN elem #>> '{}'
                        END,
                        chr(31)
                    )
                    FROM jsonb_array_elements(
                        CASE
                            WHEN jsonb_typeof(options_json) = 'object'
                                 AND jsonb_typeof(options_json -> 'options') = 'array'
                                THEN options_json -> 'options'
                            WHEN jsonb_typeof(options_json) = 'array'
                                THEN options_json
                            ELSE '[]'::jsonb
                        END
                    ) AS elem
                )
            END
        $$
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION cjk_bigrams(src text)
        RETURNS text[]
        LANGUAGE sql
        IMMUTABLE
        PARALLEL SAFE
        AS $$
            SELECT CASE
                WHEN src IS NULL THEN '{}'::text[]
                ELSE COALESCE(
                    (
                        SELECT array_agg(DISTINCT substr(m[1], i, 2))
                        FROM regexp_matches(src, '[一-鿿]{2,}', 'g') AS m,
                             generate_series(1, length(m[1]) - 1) AS i
                    ),
                    '{}'::text[]
                )
            END
        $$
        """
    )

    op.execute(
        f"""
        ALTER TABLE questions
            ADD COLUMN has_answer_text BOOLEAN
                GENERATED ALWAYS AS (
                    COALESCE(length(btrim(answer_text, {_TEXT_WHITESPACE_SQL})), 0) > 0
                ) STORED NOT NULL,
            ADD COLUMN has_solution_text BOOLEAN
                GENERATED ALWAYS AS (
                    COALESCE(length(btrim(solution_text, {_TEXT_WHITESPACE_SQL})), 0) > 0
                ) STORED NOT NULL,
            ADD COLUMN options_search_text TEXT
                GENERATED ALWAYS AS (question_options_search_text(options_json)) STORED
        """
    )

    op.execute(
        """
        ALTER TABLE question_processing_runs
            ADD COLUMN schema_version TEXT
                GENERATED ALWAYS AS (input_snapshot ->> 'schema_version') STORED,
            ADD COLUMN is_published_run BOOLEAN
                GENERATED ALWAYS AS (
                    ((config_snapshot ->> 'preview_version') IS NULL) OR (status = 'ready')
                ) STORED NOT NULL
        """
    )

    # 1. 题目库有效题默认排序与高频筛选索引
    op.execute(
        """
        CREATE INDEX idx_questions_active_created
            ON questions (created_at DESC, id DESC)
            WHERE merged_into_id IS NULL
        """
    )
    op.execute(
        """
        CREATE INDEX idx_questions_active_subject_type_created
            ON questions (subject, question_type, created_at DESC, id DESC)
            WHERE merged_into_id IS NULL
        """
    )
    op.execute(
        """
        CREATE INDEX idx_questions_active_text_flags
            ON questions (has_answer_text, has_solution_text, created_at DESC, id DESC)
            WHERE merged_into_id IS NULL
        """
    )
    op.execute(
        """
        CREATE INDEX idx_questions_active_knowledge_state
            ON questions (knowledge_applicability, knowledge_review_status, created_at DESC, id DESC)
            WHERE merged_into_id IS NULL
        """
    )
    op.execute(
        """
        CREATE INDEX idx_questions_active_difficulty_state
            ON questions (difficulty_applicability, difficulty_review_status, created_at DESC, id DESC)
            WHERE merged_into_id IS NULL
        """
    )

    # 2. 试卷库与试卷关键词检索索引
    op.execute(
        """
        CREATE INDEX idx_papers_published_created
            ON papers (created_at DESC, id DESC)
            WHERE current_result_job_id IS NOT NULL
        """
    )
    op.execute(
        """
        CREATE INDEX idx_papers_source_title_trgm
            ON papers USING gin (source_title gin_trgm_ops)
            WHERE source_title IS NOT NULL
        """
    )
    op.execute(
        """
        CREATE INDEX idx_papers_filename_trgm
            ON papers USING gin (original_filename gin_trgm_ops)
            WHERE original_filename IS NOT NULL
        """
    )

    # 3. 审计留痕试卷/题目部分索引
    op.execute(
        """
        CREATE INDEX idx_audit_events_paper_created
            ON audit_events (paper_id, created_at DESC, id DESC)
            WHERE paper_id IS NOT NULL
        """
    )
    op.execute(
        """
        CREATE INDEX idx_audit_events_question_created
            ON audit_events (question_id, created_at DESC, id DESC)
            WHERE question_id IS NOT NULL
        """
    )

    # 4. 教材当前修订按目录与状态直查索引
    op.execute(
        """
        CREATE INDEX ix_question_textbook_current_state
            ON question_textbook_revisions (textbook_key, state, catalog_version, question_id)
            WHERE is_current
        """
    )

    # 5. 选项三元组索引 + 初加工运行发布态索引 + 初加工结果 run_id 索引
    op.execute(
        """
        CREATE INDEX idx_questions_options_trgm
            ON questions USING gin (options_search_text gin_trgm_ops)
            WHERE options_search_text IS NOT NULL
        """
    )
    op.execute(
        """
        CREATE INDEX ix_processing_published_latest
            ON question_processing_runs (question_id, created_at DESC, id DESC)
            WHERE is_published_run
        """
    )
    op.execute(
        """
        CREATE INDEX ix_processing_results_run_id
            ON question_processing_results (run_id)
        """
    )

    # 6. 新版初加工结果表 HNSW 向量近邻索引
    # 默认 Docker 容器 /dev/shm 仅 64 MiB，并行建 HNSW 索引会申请 ~64 MiB 共享内存触发 DiskFull；
    # 事务内关闭并行维护进程可避免占用 /dev/shm，保证所有容器环境稳定迁移。
    op.execute("SET LOCAL max_parallel_maintenance_workers = 0")
    op.execute(
        """
        CREATE INDEX ix_processing_embedding_hnsw
            ON question_processing_results USING hnsw (embedding vector_cosine_ops)
            WHERE valid AND embedding IS NOT NULL
        """
    )

    # 7. 中文双字词元 GIN 函数索引（补齐 pg_trgm 对 2 字中文词如“函数”“重心”“导数”的索引盲区）
    op.execute(
        """
        CREATE INDEX idx_questions_cjk_bigrams
            ON questions USING gin (
                cjk_bigrams(
                    COALESCE(stem_text, '')
                    || chr(31)
                    || COALESCE(answer_text, '')
                    || chr(31)
                    || COALESCE(options_search_text, '')
                )
            )
            WHERE merged_into_id IS NULL
        """
    )
    op.execute(
        """
        CREATE INDEX ix_processing_cjk_bigrams
            ON question_processing_results USING gin (cjk_bigrams(search_text))
            WHERE valid
        """
    )


def downgrade() -> None:
    op.drop_index("ix_processing_cjk_bigrams", table_name="question_processing_results", if_exists=True)
    op.drop_index("idx_questions_cjk_bigrams", table_name="questions", if_exists=True)
    op.drop_index("ix_processing_embedding_hnsw", table_name="question_processing_results")
    op.drop_index("ix_processing_results_run_id", table_name="question_processing_results")
    op.drop_index("ix_processing_published_latest", table_name="question_processing_runs")
    op.drop_index("idx_questions_options_trgm", table_name="questions")
    op.drop_index("ix_question_textbook_current_state", table_name="question_textbook_revisions")
    op.drop_index("idx_audit_events_question_created", table_name="audit_events")
    op.drop_index("idx_audit_events_paper_created", table_name="audit_events")
    op.drop_index("idx_papers_filename_trgm", table_name="papers")
    op.drop_index("idx_papers_source_title_trgm", table_name="papers")
    op.drop_index("idx_papers_published_created", table_name="papers")
    op.drop_index("idx_questions_active_difficulty_state", table_name="questions")
    op.drop_index("idx_questions_active_knowledge_state", table_name="questions")
    op.drop_index("idx_questions_active_text_flags", table_name="questions")
    op.drop_index("idx_questions_active_subject_type_created", table_name="questions")
    op.drop_index("idx_questions_active_created", table_name="questions")

    op.execute(
        """
        ALTER TABLE question_processing_runs
            DROP COLUMN is_published_run,
            DROP COLUMN schema_version
        """
    )
    op.execute(
        """
        ALTER TABLE questions
            DROP COLUMN options_search_text,
            DROP COLUMN has_solution_text,
            DROP COLUMN has_answer_text
        """
    )
    op.execute("DROP FUNCTION IF EXISTS cjk_bigrams(text)")
    op.execute("DROP FUNCTION IF EXISTS question_options_search_text(jsonb)")
