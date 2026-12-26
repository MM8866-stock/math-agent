"""只读验收：回填后的词汇索引是否符合复判表与词族规则。硬性项不通过时退出码为 1。"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
from pathlib import Path

from sqlalchemy import func, select, text

from app.database import SyncSessionLocal
from app.models.english_vocabulary import (
    EnglishQuestionVocabularyState as State,
    EnglishWordOccurrence as Word,
)
from app.services.questions.english_families import family_index
from app.services.questions.english_vocabulary import ANALYZER_VERSION

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / ".runtime/english-family-audit"
DATA = ROOT / "backend/app/data/english"

# 这些前缀构成的词单独成词（用户确认的规则）。
RESTRICTED = ("super", "trans", "de", "sub", "semi", "mid", "post", "fore", "counter", "up")
SPELLINGS = (("our", "or"), ("ise", "ize"), ("isa", "iza"), ("yse", "yze"), ("tre", "ter"), ("ence", "ense"))


def load(name: str):
    with gzip.open(DATA / name, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    table = load("reviewed_families.json.gz")
    fixes = load("english_audit_lemma_fixes.json.gz")
    heads = family_index()[0].heads

    def head(word: str) -> str:
        return heads.get(word, word)

    with SyncSessionLocal() as db:
        db.execute(text("set transaction read only"))
        stale = db.scalar(
            select(func.count()).select_from(State).where(State.analyzer_version < ANALYZER_VERSION)
        )
        observed = {
            lemma: (count, surfaces)
            for lemma, count, surfaces in db.execute(
                select(Word.lemma, func.count(), func.array_agg(func.distinct(Word.surface))).group_by(Word.lemma)
            )
        }
        # 紧挨连字符出现的原形，即仍被切开的连字符词碎片。
        adjacent = set(
            db.scalars(
                text(
                    "select distinct w.lemma from english_word_occurrences w "
                    "join english_question_sentences s on s.question_id = w.question_id "
                    "and s.sentence_index = w.sentence_index "
                    "where (substr(s.text, w.char_end + 1, 1) = '-' "
                    "and substr(s.text, w.char_end + 2, 1) ~ '[a-zA-Z]') "
                    "or (w.char_start > 1 and substr(s.text, w.char_start, 1) = '-' "
                    "and substr(s.text, w.char_start - 1, 1) ~ '[a-zA-Z]')"
                )
            )
        )
        questions, occurrences = db.execute(
            select(func.count(func.distinct(Word.question_id)), func.count())
        ).one()

    known = set(observed) | set(table)
    restricted = sorted(
        word
        for word in observed
        for prefix in RESTRICTED
        if word.startswith(prefix)
        and head(word) != word
        and len(rest := word[len(prefix) :].lstrip("-")) >= 3
        and rest in known
        and head(rest) == head(word)
    )
    spelling = sorted(
        {
            (word, other)
            for word in observed
            for british, american in SPELLINGS
            if (at := word.find(british)) > 1
            and (other := word[:at] + american + word[at + len(british) :]) in observed
            and head(word) != head(other)
        }
    )
    hyphen_split = sorted(
        word
        for word in observed
        if "-" in word and (plain := word.replace("-", "")) in known and head(word) != head(plain)
    )
    hard = {
        "stale_questions": stale,
        "table_mismatch": sorted(w for w, h in table.items() if head(w) != h),
        "restricted_prefix_violations": restricted,
        "lemma_fix_still_present": sorted(set(fixes) & set(observed)),
    }
    result = {
        "analyzer_version": ANALYZER_VERSION,
        "questions": questions,
        "occurrences": occurrences,
        "lemmas": len(observed),
        "families": len({head(w) for w in observed}),
        **hard,
        "spelling_pairs_split": spelling,
        "hyphen_variants_split": hyphen_split,
        "hyphen_adjacent_lemmas": sorted(adjacent & set(observed)),
        "heads_never_observed": sorted({head(w) for w in observed} - set(observed)),
        "unlisted_lemmas": len(set(observed) - set(table)),
    }
    with (AUDIT / "unlisted_lemmas.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("lemma", "frequency", "runtime_headword", "surface_forms"))
        for lemma in sorted(set(observed) - set(table)):
            count, surfaces = observed[lemma]
            writer.writerow((lemma, count, head(lemma), ", ".join(sorted(surfaces))))
    output = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    print(output)  # noqa: T201
    if any(hard.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
