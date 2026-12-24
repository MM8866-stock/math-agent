"""按独立词头标注评估词族。只读标注，输出全部不一致项。"""

import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.questions.english_families import family_index


def evaluate_heads(rows, links):
    examples = {}
    for row in rows:
        word, expected, confidence = (
            row[k].strip() for k in ("lemma", "expected_headword", "confidence")
        )
        if not word or not expected or word in examples or not confidence:
            raise ValueError(f"缺失标注或重复原形 {word!r}")
        examples[word] = (
            expected,
            links.get(word, {}).get("head", word),
            confidence,
            row["note"],
        )

    def pairs(keys):
        return sum(n * (n - 1) // 2 for n in Counter(keys).values())

    def ratio(n, d):
        return n / d if d else None

    def score(sample):
        correct = sum(gold == pred for gold, pred, *_ in sample)
        tp = pairs((gold, pred) for gold, pred, *_ in sample)
        expected = pairs(row[0] for row in sample)
        predicted = pairs(row[1] for row in sample)
        return dict(
            total=len(sample),
            correct=correct,
            accuracy=ratio(correct, len(sample)),
            true_pairs=tp,
            expected_pairs=expected,
            predicted_pairs=predicted,
            pair_recall=ratio(tp, expected),
            pair_precision=ratio(tp, predicted),
        )

    return dict(
        all=score(list(examples.values())),
        high=score([r for r in examples.values() if r[2] == "high"]),
        errors=[
            dict(lemma=w, expected_headword=g, predicted=p, confidence=c, note=n)
            for w, (g, p, c, n) in examples.items()
            if g != p
        ],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold", required=True, type=Path)
    with parser.parse_args().gold.open(encoding="utf-8-sig", newline="") as stream:
        sys.stdout.write(
            json.dumps(
                evaluate_heads(csv.DictReader(stream), family_index()[0]),
                ensure_ascii=False,
                indent=2,
            )
        )
