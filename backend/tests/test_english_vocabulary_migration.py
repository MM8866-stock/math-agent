"""0084 英语正式题分词与词形还原表迁移契约测试（独立临时库演练）。"""

from __future__ import annotations

from pathlib import Path
import uuid

from alembic import command
import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from tests.migration_support import temporary_migration_database

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REVISION = "0084_english_word_occurrences"
PARENT = "0083_reviewed_figure_pair_proofs"


def test_0084_declares_expected_revision_chain() -> None:
    migration = (
        BACKEND_ROOT / "alembic/versions/0084_english_word_occurrences.py"
    ).read_text(encoding="utf-8")
    assert f'revision = "{REVISION}"' in migration
    assert len(REVISION) <= 32
    assert f'down_revision = "{PARENT}"' in migration


def test_0084_upgrade_constraints_cascade_and_downgrade() -> None:
    with temporary_migration_database(
        "english_vocab_0084",
        target_revision=PARENT,
        unavailable_message="PostgreSQL 不可连接，跳过 0084 迁移契约测试",
    ) as (config, database_engine):
        command.upgrade(config, REVISION)

        inspector = inspect(database_engine)
        tables = set(inspector.get_table_names())
        assert "english_word_occurrences" in tables
        assert "english_question_vocabulary_states" in tables

        indexes = {
            idx["name"]
            for idx in inspector.get_indexes("english_word_occurrences")
        }
        assert "idx_english_word_occurrences_lemma" in indexes

        question_id = uuid.uuid4()
        valid_hash = "a" * 64

        with database_engine.begin() as conn:
            conn.execute(
                text("""
                    INSERT INTO questions (
                        id, question_type, stem_text, subject,
                        english_question_kind, content_fingerprint, quality_status
                    ) VALUES (
                        :qid, 'subjective', 'Children are studying together.',
                        'english', 'reading_comprehension', :fp, 'active'
                    )
                """),
                {"qid": question_id, "fp": "b" * 64},
            )
            conn.execute(
                text("""
                    INSERT INTO english_word_occurrences (
                        question_id, lemma, pos, count, surface_forms
                    ) VALUES (
                        :qid, 'child', 'NOUN', 1, ARRAY['children']
                    )
                """),
                {"qid": question_id},
            )
            conn.execute(
                text("""
                    INSERT INTO english_question_vocabulary_states (
                        question_id, text_hash, analyzer_version
                    ) VALUES (
                        :qid, :th, 1
                    )
                """),
                {"qid": question_id, "th": valid_hash},
            )

            # 复合主键唯一性、小写 lemma、粗词性白名单、正整数计数、非空 surface_forms 与 64 位哈希约束
            invalid_occurrence_cases = [
                ("child", "NOUN", 2, ["children"]),  # duplicate (question_id, lemma, pos)
                ("Child", "NOUN", 1, ["children"]),  # non-lowercase lemma
                ("the", "DET", 1, ["the"]),  # disallowed POS
                ("study", "VERB", 0, ["studying"]),  # non-positive count
                ("study", "VERB", 1, []),  # empty surface_forms
            ]
            for lemma, pos, cnt, surfaces in invalid_occurrence_cases:
                with pytest.raises(IntegrityError):
                    with conn.begin_nested():
                        conn.execute(
                            text("""
                                INSERT INTO english_word_occurrences (
                                    question_id, lemma, pos, count, surface_forms
                                ) VALUES (
                                    :qid, :lemma, :pos, :cnt, :surfaces
                                )
                            """),
                            {
                                "qid": question_id,
                                "lemma": lemma,
                                "pos": pos,
                                "cnt": cnt,
                                "surfaces": surfaces,
                            },
                        )

            with pytest.raises(IntegrityError):
                with conn.begin_nested():
                    conn.execute(
                        text("""
                            UPDATE english_question_vocabulary_states
                            SET text_hash = 'short_hash'
                            WHERE question_id = :qid
                        """),
                        {"qid": question_id},
                    )

            # 删除正式题时级联清空两张派生表
            conn.execute(
                text("DELETE FROM questions WHERE id = :qid"),
                {"qid": question_id},
            )
            assert (
                conn.execute(
                    text("SELECT count(*) FROM english_word_occurrences")
                ).scalar_one()
                == 0
            )
            assert (
                conn.execute(
                    text("SELECT count(*) FROM english_question_vocabulary_states")
                ).scalar_one()
                == 0
            )

        command.downgrade(config, PARENT)
        downgraded_tables = set(inspect(database_engine).get_table_names())
        assert "english_word_occurrences" not in downgraded_tables
        assert "english_question_vocabulary_states" not in downgraded_tables

        command.upgrade(config, REVISION)
        reupgraded_tables = set(inspect(database_engine).get_table_names())
        assert "english_word_occurrences" in reupgraded_tables
        assert "english_question_vocabulary_states" in reupgraded_tables
