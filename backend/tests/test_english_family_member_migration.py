from alembic import command
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.english_vocabulary import EnglishQuestionSentence, EnglishWordOccurrence
from tests.migration_support import temporary_migration_database
from tests.test_english_vocabulary_persistence import _create_english_question


def test_family_member_grain_round_trip():
    previous = "0101_english_lexicon_overrides"
    target = "0102_english_family_member_cnt"
    with temporary_migration_database(
        "english_family_0102",
        target_revision=previous,
        unavailable_message="PostgreSQL 不可连接",
    ) as (config, engine):
        with Session(engine) as db:
            question = _create_english_question(db, stem_text="Be sure to ensure.")
            for n, (lemma, pos, role) in enumerate(
                [("sure", "ADJ", "passage"), ("ensure", "VERB", "option"), ("ensure", "VERB", "passage")]
            ):
                location = dict(question_id=question.id, sentence_index=n, segment_role=role)
                db.add(EnglishQuestionSentence(**location, text=lemma))
                db.flush()
                db.add(
                    EnglishWordOccurrence(
                        **location, char_start=0, char_end=len(lemma),
                        surface=lemma, lemma=lemma, pos=pos,
                    )
                )
            db.flush()
            db.execute(
                text(
                    "INSERT INTO english_family_counts VALUES "
                    "(:q, 'sure', 3, 1, '{ensure,sure}', '{ensure}', '{ADJ,VERB}', '{VERB}')"
                ),
                {"q": question.id},
            )
            db.commit()

        def rows(sql):
            with engine.connect() as connection:
                return [tuple(row) for row in connection.execute(text(sql))]

        command.upgrade(config, target)
        assert rows(
            "SELECT headword, lemma, total, tested, positions, tested_positions "
            "FROM english_family_counts ORDER BY lemma"
        ) == [
            ("sure", "ensure", 2, 1, ["VERB"], ["VERB"]),
            ("sure", "sure", 1, 0, ["ADJ"], None),
        ]
        command.downgrade(config, previous)
        ((head, total, tested, names, tested_names, positions, tested_positions),) = rows(
            "SELECT headword, total, tested, members, tested_members, positions, "
            "tested_positions FROM english_family_counts"
        )
        assert (head, total, tested) == ("sure", 3, 1)
        assert sorted(names) == ["ensure", "sure"] and tested_names == ["ensure"]
        assert sorted(positions) == ["ADJ", "VERB"] and tested_positions == ["VERB"]
