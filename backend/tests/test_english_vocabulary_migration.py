"""0084 与 0085 英语正式题分词句子与逐次出现表迁移契约测试（独立临时库演练）。"""

from __future__ import annotations

from pathlib import Path
import uuid

from alembic import command
import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from tests.migration_support import temporary_migration_database

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REV_0084 = "0084_english_word_occurrences"
REV_0085 = "0085_english_token_occurrences"
REV_0086 = "0086_english_collocations"
PARENT_0083 = "0083_reviewed_figure_pair_proofs"


def test_0084_0085_and_0086_declare_expected_revision_chain() -> None:
    mig_0084 = (
        BACKEND_ROOT / "alembic/versions/0084_english_word_occurrences.py"
    ).read_text(encoding="utf-8")
    assert f'revision = "{REV_0084}"' in mig_0084
    assert len(REV_0084) <= 32
    assert f'down_revision = "{PARENT_0083}"' in mig_0084

    mig_0085 = (
        BACKEND_ROOT / "alembic/versions/0085_english_token_occurrences.py"
    ).read_text(encoding="utf-8")
    assert f'revision = "{REV_0085}"' in mig_0085
    assert len(REV_0085) <= 32
    assert f'down_revision = "{REV_0084}"' in mig_0085

    mig_0086 = (
        BACKEND_ROOT / "alembic/versions/0086_english_collocations.py"
    ).read_text(encoding="utf-8")
    assert f'revision = "{REV_0086}"' in mig_0086
    assert len(REV_0086) <= 32
    assert f'down_revision = "{REV_0085}"' in mig_0086


def test_0085_upgrade_constraints_cascade_and_downgrade() -> None:
    with temporary_migration_database(
        "english_vocab_0085",
        target_revision=REV_0084,
        unavailable_message="PostgreSQL 不可连接，跳过 0085 迁移契约测试",
    ) as (config, database_engine):
        command.upgrade(config, REV_0085)

        inspector = inspect(database_engine)
        tables = set(inspector.get_table_names())
        assert "english_question_sentences" in tables
        assert "english_word_occurrences" in tables
        assert "english_question_vocabulary_states" in tables

        occ_columns = {
            col["name"] for col in inspector.get_columns("english_word_occurrences")
        }
        assert occ_columns == {
            "question_id",
            "sentence_index",
            "char_start",
            "char_end",
            "lemma",
            "pos",
            "surface",
            "segment_role",
            "glossed",
            "gloss_text",
        }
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
                        :qid, 'subjective', 'She rescued a hare(野兔).',
                        'english', 'summary_writing', :fp, 'active'
                    )
                """),
                {"qid": question_id, "fp": "b" * 64},
            )
            conn.execute(
                text("""
                    INSERT INTO english_question_sentences (
                        question_id, sentence_index, segment_role, text
                    ) VALUES (
                        :qid, 0, 'passage', 'She rescued a hare.'
                    )
                """),
                {"qid": question_id},
            )
            conn.execute(
                text("""
                    INSERT INTO english_word_occurrences (
                        question_id, sentence_index, char_start, char_end,
                        lemma, pos, surface, segment_role, glossed, gloss_text
                    ) VALUES (
                        :qid, 0, 14, 18,
                        'hare', 'NOUN', 'hare', 'passage', true, '野兔'
                    )
                """),
                {"qid": question_id},
            )
            conn.execute(
                text("""
                    INSERT INTO english_question_vocabulary_states (
                        question_id, text_hash, analyzer_version
                    ) VALUES (
                        :qid, :th, 2
                    )
                """),
                {"qid": question_id, "th": valid_hash},
            )

            invalid_cases = [
                # 重复 (question_id, sentence_index, char_start)
                (0, 14, 18, "hare", "NOUN", "hare", "passage", False, None),
                # 不存在的句子外键
                (9, 0, 4, "hare", "NOUN", "hare", "passage", False, None),
                # 非法偏移 char_end <= char_start
                (0, 4, 4, "rescue", "VERB", "rescued", "passage", False, None),
                # 非小写 surface
                (0, 4, 11, "rescue", "VERB", "Rescued", "passage", False, None),
                # 非法 segment_role
                (0, 4, 11, "rescue", "VERB", "rescued", "header", False, None),
                # glossed=true 但 gloss_text 为空
                (0, 4, 11, "rescue", "VERB", "rescued", "passage", True, None),
                # glossed=false 但 gloss_text 非空
                (0, 4, 11, "rescue", "VERB", "rescued", "passage", False, "拯救"),
            ]
            for (
                s_idx,
                c_start,
                c_end,
                lemma,
                pos,
                surface,
                role,
                glossed,
                gloss_text,
            ) in invalid_cases:
                with pytest.raises(IntegrityError):
                    with conn.begin_nested():
                        conn.execute(
                            text("""
                                INSERT INTO english_word_occurrences (
                                    question_id, sentence_index, char_start, char_end,
                                    lemma, pos, surface, segment_role, glossed, gloss_text
                                ) VALUES (
                                    :qid, :s_idx, :c_start, :c_end,
                                    :lemma, :pos, :surface, :role, :glossed, :gloss_text
                                )
                            """),
                            {
                                "qid": question_id,
                                "s_idx": s_idx,
                                "c_start": c_start,
                                "c_end": c_end,
                                "lemma": lemma,
                                "pos": pos,
                                "surface": surface,
                                "role": role,
                                "glossed": glossed,
                                "gloss_text": gloss_text,
                            },
                        )

            # 删除正式题级联清空句子表、单词出现表与状态表
            conn.execute(
                text("DELETE FROM questions WHERE id = :qid"),
                {"qid": question_id},
            )
            for table in (
                "english_question_sentences",
                "english_word_occurrences",
                "english_question_vocabulary_states",
            ):
                assert (
                    conn.execute(
                        text(f"SELECT count(*) FROM {table}")  # noqa: S608
                    ).scalar_one()
                    == 0
                )

        # 回退至 0084 后恢复旧汇总表结构，重升 0085 恢复逐次结构
        command.downgrade(config, REV_0084)
        downgraded_tables = set(inspect(database_engine).get_table_names())
        assert "english_question_sentences" not in downgraded_tables
        assert "english_word_occurrences" in downgraded_tables
        old_cols = {
            col["name"]
            for col in inspect(database_engine).get_columns(
                "english_word_occurrences"
            )
        }
        assert "surface_forms" in old_cols

        command.upgrade(config, REV_0085)
        reupgraded_tables = set(inspect(database_engine).get_table_names())
        assert "english_question_sentences" in reupgraded_tables
        assert "english_word_occurrences" in reupgraded_tables

        # 继续升级至 0086_english_collocations 并核验固定搭配表约束与级联删除
        command.upgrade(config, REV_0086)
        tables_0086 = set(inspect(database_engine).get_table_names())
        assert "english_collocation_occurrences" in tables_0086

        colloc_indexes = {
            idx["name"]
            for idx in inspect(database_engine).get_indexes(
                "english_collocation_occurrences"
            )
        }
        assert "idx_english_collocation_occurrences_key" in colloc_indexes
        assert "idx_english_collocation_occurrences_category" in colloc_indexes

        q_colloc_id = uuid.uuid4()
        with database_engine.begin() as conn:
            conn.execute(
                text("""
                    INSERT INTO questions (
                        id, question_type, stem_text, subject,
                        english_question_kind, content_fingerprint, quality_status
                    ) VALUES (
                        :qid, 'subjective', 'She picked it up in advance.',
                        'english', 'summary_writing', :fp, 'active'
                    )
                """),
                {"qid": q_colloc_id, "fp": "c" * 64},
            )
            conn.execute(
                text("""
                    INSERT INTO english_question_sentences (
                        question_id, sentence_index, segment_role, text
                    ) VALUES (
                        :qid, 0, 'passage', 'She picked it up in advance.'
                    )
                """),
                {"qid": q_colloc_id},
            )
            conn.execute(
                text("""
                    INSERT INTO english_collocation_occurrences (
                        question_id, collocation_key, display, category, sources,
                        sentence_index, char_start, char_end, matched_text, segment_role
                    ) VALUES (
                        :qid, 'pick up', 'pick up', 'phrasal_verb',
                        ARRAY['ecdict', 'wiktionary'], 0, 4, 16, 'picked it up', 'passage'
                    )
                """),
                {"qid": q_colloc_id},
            )

            invalid_colloc_cases = [
                # 非法 category
                ("in advance", "in advance", "idiom", ["wiktionary"], 0, 17, 27, "in advance", "passage"),
                # 空 sources 数组
                ("in advance", "in advance", "prep_phrase", [], 0, 17, 27, "in advance", "passage"),
                # 非法偏移
                ("in advance", "in advance", "prep_phrase", ["wiktionary"], 0, 20, 20, "in advance", "passage"),
                # 不存在的句子外键
                ("in advance", "in advance", "prep_phrase", ["wiktionary"], 5, 17, 27, "in advance", "passage"),
            ]
            for c_key, disp, cat, srcs, s_idx, c_s, c_e, m_txt, role in invalid_colloc_cases:
                with pytest.raises(IntegrityError):
                    with conn.begin_nested():
                        conn.execute(
                            text("""
                                INSERT INTO english_collocation_occurrences (
                                    question_id, collocation_key, display, category, sources,
                                    sentence_index, char_start, char_end, matched_text, segment_role
                                ) VALUES (
                                    :qid, :c_key, :disp, :cat, :srcs,
                                    :s_idx, :c_s, :c_e, :m_txt, :role
                                )
                            """),
                            {
                                "qid": q_colloc_id,
                                "c_key": c_key,
                                "disp": disp,
                                "cat": cat,
                                "srcs": srcs,
                                "s_idx": s_idx,
                                "c_s": c_s,
                                "c_e": c_e,
                                "m_txt": m_txt,
                                "role": role,
                            },
                        )

            conn.execute(
                text("DELETE FROM questions WHERE id = :qid"),
                {"qid": q_colloc_id},
            )
            assert (
                conn.execute(
                    text("SELECT count(*) FROM english_collocation_occurrences")
                ).scalar_one()
                == 0
            )

        command.downgrade(config, REV_0085)
        assert "english_collocation_occurrences" not in set(
            inspect(database_engine).get_table_names()
        )
        command.upgrade(config, REV_0086)
        assert "english_collocation_occurrences" in set(
            inspect(database_engine).get_table_names()
        )


def test_context_categories_round_trip():
    with temporary_migration_database(
        "english_context", target_revision="0087_student_portal",
        unavailable_message="PostgreSQL 不可连接",
    ) as (config, engine):
        for revision, expanded in [("0088_english_categories", True), ("0087_student_portal", False)]:
            (command.upgrade if expanded else command.downgrade)(config, revision)
            checks = inspect(engine).get_check_constraints("english_collocation_occurrences")
            constraint = next(c for c in checks if c["name"].endswith("_category"))
            for label in ("quantity_time", "comparison"):
                assert (label in constraint["sqltext"]) is expanded


def test_grade_cache_round_trip():
    with temporary_migration_database(
        "english_grades", target_revision="0088_english_categories",
        unavailable_message="PostgreSQL 不可连接",
    ) as (config, engine):
        command.upgrade(config, "0089_english_grades")
        table = "english_collocation_grades"
        assert inspect(engine).get_pk_constraint(table)["constrained_columns"] == ["collocation_key"]
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT count(*) FROM process_policies "
                                    "WHERE purpose='english_collocation_grading'")) == 1
            with pytest.raises(IntegrityError):
                conn.execute(text("INSERT INTO english_collocation_grades "
                                  "(collocation_key, verdict, model, prompt_version) "
                                  "VALUES ('x', 'invalid', 'test', 'v')"))
        command.downgrade(config, "0088_english_categories")
        assert table not in inspect(engine).get_table_names()
        command.upgrade(config, "0089_english_grades")


def test_english_syntax_categories_round_trip():
    from app.models.english_vocabulary import ENGLISH_COLLOCATION_CATEGORIES
    from app.services.questions.english_collocations import COLLOCATION_CATEGORIES

    assert COLLOCATION_CATEGORIES == ENGLISH_COLLOCATION_CATEGORIES
    with temporary_migration_database(
        "english_syntax", target_revision="0089_english_grades",
        unavailable_message="PostgreSQL 不可连接",
    ) as (config, engine):
        for expanded in (True, False, True):
            if expanded:
                command.upgrade(config, "0090_english_syntax_categories")
            else:
                command.downgrade(config, "0089_english_grades")
            checks = inspect(engine).get_check_constraints("english_collocation_occurrences")
            check = next(c for c in checks if c["name"].endswith("_category"))
            for label in COLLOCATION_CATEGORIES:
                assert (f"'{label}'" in check["sqltext"]) == (expanded or label not in {"noun_prep", "verb_adj"})


def test_0094_lookup_prefix_indexes() -> None:
    parent = "0093_learning_mistake_marks"
    with temporary_migration_database(
        "english_lookup_0094", target_revision=parent,
        unavailable_message="PostgreSQL 不可连接，跳过 0094 迁移契约测试",
    ) as (config, engine):
        def indexes():
            return {i["name"] for i in inspect(engine).get_indexes("english_word_occurrences")}

        before = indexes()
        command.upgrade(config, "0094_english_lookup_indexes")
        assert indexes() - before == {"idx_english_word_lemma_prefix", "idx_english_word_surface_prefix"}
        command.downgrade(config, parent)
        assert indexes() == before
