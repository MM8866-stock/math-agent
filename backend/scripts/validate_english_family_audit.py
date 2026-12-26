"""Read-only offline validation of the reviewed family audit against current questions."""
from __future__ import annotations
import argparse
import csv
import gzip
import json
from collections import Counter
from pathlib import Path
from sqlalchemy import select
from app.database import SyncSessionLocal
from app.models import Question
from app.services.questions import english_vocabulary_store as store
from app.services.questions.english_families import family_index
from app.services.questions.english_vocabulary import analyze_english_question_content

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / ".runtime/english-family-audit"
DATA = ROOT / "backend/app/data/english"

def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    with gzip.open(DATA / "reviewed_families.json.gz", "rt", encoding="utf-8") as f:
        reviewed = json.load(f)
    links, _, _ = family_index()
    fixes = json.load(gzip.open(DATA / "english_audit_lemma_fixes.json.gz", "rt", encoding="utf-8"))
    restricted = ("super", "trans", "de", "sub", "semi", "mid", "post", "fore", "counter", "up")
    fragments = {r["lemma"] for r in rows(AUDIT / "out/E01.csv") if r["category"] == "碎片"}
    seen = Counter()
    reviewed_mismatch = []
    bad_restricted = []
    fix_seen = set()
    hyphen_fragments = set()
    surfaces = {}
    with SyncSessionLocal() as db:
        stmt = select(Question.stem_text, Question.options_json, Question.english_question_kind).where(*store._eligible_question_clause()).order_by(Question.id)
        questions = db.execute(stmt).all()
        for stem, options, kind in questions:
            result = analyze_english_question_content(stem, options_json=options, english_question_kind=kind)
            sentence_text = {item.sentence_index: item.text for item in result.sentences}
            for occ in result.word_occurrences:
                lemma = occ.lemma
                seen[lemma] += 1
                surfaces.setdefault(lemma, set()).add(occ.surface)
                head = links.heads.get(lemma, lemma)
                if lemma in reviewed and head != reviewed[lemma]:
                    reviewed_mismatch.append((lemma, head, reviewed[lemma]))
                if any(lemma.startswith(prefix + "-") or (lemma.startswith(prefix) and lemma[len(prefix):] == head) for prefix in restricted) and head != lemma:
                    bad_restricted.append(lemma)
                if lemma in fixes:
                    fix_seen.add(lemma)
                text = sentence_text.get(occ.sentence_index, "")
                if lemma in fragments and ((occ.char_start > 0 and text[occ.char_start - 1] == "-") or (occ.char_end < len(text) and text[occ.char_end] == "-")):
                    hyphen_fragments.add(lemma)
    observed_heads = {links.heads.get(lemma, lemma) for lemma in seen}
    zero_heads = sorted(head for head in observed_heads if head not in seen)
    spelling_pairs = (("neighbour", "neighbor"), ("programme", "program"), ("organise", "organize"), ("centre", "center"), ("defence", "defense"))
    spelling_mismatch = [pair for pair in spelling_pairs if all(word in links.heads or word in reviewed for word in pair) and len({links.heads.get(word, word) for word in pair}) != 1]
    unlisted_path = AUDIT / "unlisted_lemmas.csv"
    with unlisted_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("lemma", "frequency", "runtime_headword", "surface_forms"))
        for lemma in sorted(set(seen) - set(reviewed)):
            writer.writerow((lemma, seen[lemma], links.heads.get(lemma, lemma), ", ".join(sorted(surfaces[lemma]))))
    result = {
        "questions": len(questions),
        "occurrences": sum(seen.values()),
        "lemmas": len(seen),
        "reviewed_checked": sum(lemma in reviewed for lemma in seen),
        "reviewed_mismatch": sorted(set(reviewed_mismatch)),
        "restricted_prefix_violations": sorted(set(bad_restricted)),
        "anglo_american_pairs_checked": len(spelling_pairs),
        "anglo_american_mismatch": spelling_mismatch,
        "lemma_fix_count": len(fixes),
        "lemma_fix_still_present": sorted(fix_seen),
        "lemma_fix_missing_after_correction": sorted(wrong for wrong in fixes if wrong in seen),
        "hyphen_fragments_present": sorted(hyphen_fragments),
        "zero_frequency_heads": zero_heads,
        "multi_member_occurrence_ratio": round(sum(n for lemma, n in seen.items() if links.heads.get(lemma, lemma) != lemma) / sum(seen.values()), 6) if seen else 0,
    }
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)  # noqa: T201

if __name__ == "__main__":
    main()
