"""英语正式题固定搭配识别离线评估（4 篇人工标准答案）与全库只读运行统计脚本。

用法示例：
    cd backend && .venv/bin/python scripts/evaluate_english_collocations.py
    cd backend && .venv/bin/python scripts/evaluate_english_collocations.py --full-corpus-stats
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import resource
import sys
import time
from typing import Any

from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.database import SyncSessionLocal  # noqa: E402
from app.services.questions.english_vocabulary import (  # noqa: E402
    ANALYZER_VERSION,
    EXCLUDED_ENGLISH_VOCABULARY_KINDS,
    analyze_english_question_content,
)

# 4 篇人工逐句标注标准答案（共 65 条固定搭配，题号对应主库 questions.question_number）：
# - 139107: grammar_fill（18 条）
# - 139110: reading_comprehension（23 条）
# - 139109: cloze（14 条）
# - 142613: summary_writing（10 条）
GOLD_COLLOCATIONS: dict[int, dict[str, list[str]]] = {
    139107: {
        "think nothing of": ["think nothing of", "think nothing of it"],
        "come upon": ["come upon"],
        "pick up": ["pick up"],
        "end up": ["end up"],
        "at a crossroads": ["at a crossroads", "at the crossroads"],
        "do more harm than good": ["do more harm than good"],
        "lead to": ["lead to"],
        "tend to": ["tend to"],
        "be meant to": ["be meant to", "meant to", "mean to", "be mean to"],
        "force sb to do": ["force sb to do"],
        "let go": ["let go", "let it go", "let someone go"],
        "keep doing": ["keep doing", "keep on"],
        "come back": ["come back"],
        "come and go": ["come and go"],
        "give birth (to)": ["give birth", "give birth to"],
        "allow sb to do": ["allow sb to do"],
        "in conflict with": ["in conflict with", "in conflict"],
        "for instance": ["for instance"],
    },
    139110: {
        "sit down": ["sit down"],
        "attract attention": ["attract attention"],
        "have no intention of": ["have no intention of", "no intention of"],
        "talk about": ["talk about"],
        "a kind of": ["a kind of", "kind of"],
        "the other way around": ["the other way around", "other way around"],
        "be part of": ["be part of", "part of"],
        "listen to": ["listen to"],
        "around the world": ["around the world"],
        "control for": ["control for"],
        "find oneself doing": ["find oneself", "find oneself doing"],
        "raise one's hand": [
            "raise one's hand",
            "raise one's hands",
            "raise hand",
        ],
        "more or less": ["more or less"],
        "at the end of": ["at the end of", "at the end", "end of"],
        "ask sb to do": ["ask sb to do"],
        "stay behind": ["stay behind"],
        "help sb with": ["help with", "help someone with", "help sb with"],
        "team up": ["team up"],
        "drop in (at)": ["drop in", "drop in at"],
        "benefit from": ["benefit from"],
        "have a preference for": ["have a preference for", "preference for"],
        "refer to": ["refer to"],
        "start doing": ["start doing"],
    },
    139109: {
        "raise one's voice": ["raise one's voice"],
        "come together": ["come together"],
        "play one's part": ["play one's part", "play a part", "play its part"],
        "bring together": ["bring together"],
        "for example": ["for example"],
        "look at": ["look at"],
        "bring in": ["bring in"],
        "come from": ["come from"],
        "be passionate about": ["be passionate about", "passionate about"],
        "combine with": ["combine with"],
        "in time": ["in time"],
        "under discussion": ["under discussion"],
        "for good": ["for good"],
        "in isolation": ["in isolation"],
    },
    142613: {
        "define A as B": ["define as"],
        "be associated with": [
            "be associated with",
            "associate with",
            "associated with",
        ],
        "look like": ["look like"],
        "make up": ["make up"],
        "be able to": ["be able to", "able to"],
        "in advance": ["in advance"],
        "help sb do": ["help sb do"],
        "prevent sth from doing": [
            "prevent sth from doing",
            "prevent from",
            "prevent someone from",
            "prevent something from",
        ],
        "be ready to": ["be ready to", "ready to"],
        "associate A with B": ["associate with"],
    },
}


def _peak_rss_mb() -> float:
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return round(raw / (1024 * 1024), 1)
    return round(raw / 1024, 1)


def evaluate_gold_questions(*, graded: bool = False) -> dict[str, Any]:
    question_numbers = tuple(sorted(GOLD_COLLOCATIONS))
    verdicts: dict[str, str] = {}
    with SyncSessionLocal() as session:
        session.connection(execution_options={"postgresql_readonly": True})
        rows = (
            session.execute(
                text("""
                    SELECT question_number, english_question_kind, stem_text, options_json
                    FROM questions
                    WHERE question_number IN :qnos
                    ORDER BY question_number
                """),
                {"qnos": question_numbers},
            )
            .mappings()
            .all()
        )
        if graded:
            from app.clients.split_constants import ENGLISH_GRADING_VERSION

            verdicts = dict(session.execute(text("""
                SELECT g.collocation_key, g.verdict
                FROM english_collocation_grades g
                WHERE g.prompt_version=:version AND EXISTS (
                    SELECT 1 FROM english_collocation_occurrences o
                    WHERE o.collocation_key = g.collocation_key
                )
            """), {"version": ENGLISH_GRADING_VERSION}).all())
        session.rollback()

    by_qno = {int(row["question_number"]): row for row in rows}
    missing_qnos = [qno for qno in question_numbers if qno not in by_qno]
    if missing_qnos:
        raise RuntimeError(f"主库缺少评估基准题号: {missing_qnos}")

    variants = {
        "wiktionary_plus_structure": lambda srcs: (
            "wiktionary" in srcs or "structure" in srcs
        ),
        "ecdict_plus_structure": lambda srcs: (
            "ecdict" in srcs or "structure" in srcs
        ),
        "combined": lambda _srcs: True,
    }

    analyzed_by_qno: dict[int, Any] = {}
    for qno in question_numbers:
        row = by_qno[qno]
        analyzed_by_qno[qno] = analyze_english_question_content(
            row["stem_text"],
            row["options_json"],
            english_question_kind=row["english_question_kind"],
        )

    if graded:
        variants["gaokao"] = variants["combined"]
    false_rare = []
    variant_reports: dict[str, Any] = {}
    for variant_name, pred_fn in variants.items():
        hit_total = 0
        gold_total = 0
        match_count = 0
        correct_predictions = predicted = 0
        misses: list[dict[str, Any]] = []
        for qno, gold_map in GOLD_COLLOCATIONS.items():
            collocs = [
                c
                for c in analyzed_by_qno[qno].collocation_occurrences
                if pred_fn(c.sources)
                and (variant_name != "gaokao" or verdicts.get(c.collocation_key) == "gaokao")
            ]
            match_count += len(collocs)
            accepted = {word for labels in gold_map.values() for word in labels}
            predicted += len({c.collocation_key for c in collocs})
            correct_predictions += len({c.collocation_key for c in collocs
                                        if {c.collocation_key, c.display} & accepted})
            if graded and variant_name == "combined":
                false_rare.extend({"question_number": qno, "key": key} for key in sorted({
                    c.collocation_key for c in collocs
                    if verdicts.get(c.collocation_key) == "rare" and {c.collocation_key, c.display} & accepted
                }))
            recognized = {c.collocation_key for c in collocs} | {
                c.display for c in collocs
            }
            for label, accepts in gold_map.items():
                gold_total += 1
                if any(cand in recognized for cand in accepts):
                    hit_total += 1
                else:
                    misses.append({"question_number": qno, "gold_label": label})
        variant_reports[variant_name] = {
            "gold_total": gold_total,
            "predicted_question_keys": predicted,
            "correct_question_keys": correct_predictions,
            "precision": round(correct_predictions / predicted, 4) if predicted else None,
            "hits": hit_total,
            "recall": round(hit_total / gold_total, 4),
            "total_matches_in_4_questions": match_count,
            "misses": misses,
        }

    per_question_matches: dict[str, list[dict[str, Any]]] = {}
    for qno in question_numbers:
        per_question_matches[str(qno)] = [
            {
                "display": c.display,
                "key": c.collocation_key,
                "category": c.category,
                "sources": list(c.sources),
                "matched_text": c.matched_text,
                "segment_role": c.segment_role,
            }
            for c in analyzed_by_qno[qno].collocation_occurrences
        ]

    return {
        "analyzer_version": ANALYZER_VERSION,
        "peak_rss_mb": _peak_rss_mb(),
        "variants": variant_reports,
        "grading": {
            "counts": dict(Counter(verdicts.values())),
            "rare_examples": sorted(k for k, v in verdicts.items() if v == "rare")[:50],
            "gold_rejected_as_rare": false_rare,
            "ungraded_in_sample": sorted({c.collocation_key for res in analyzed_by_qno.values()
                                          for c in res.collocation_occurrences if c.collocation_key not in verdicts}),
        } if graded else None,
        "per_question_matches": per_question_matches,
    }


def run_full_corpus_readonly_benchmark(*, top_n: int = 30) -> dict[str, Any]:
    rss_before_mb = _peak_rss_mb()
    t0 = time.monotonic()

    with SyncSessionLocal() as session:
        session.connection(execution_options={"postgresql_readonly": True})
        q_rows = (
            session.execute(
                text("""
                    SELECT q.id, q.question_number, q.english_question_kind, q.stem_text, q.options_json
                    FROM questions q
                    WHERE q.subject = 'english'
                      AND q.merged_into_id IS NULL
                      AND (
                          q.english_question_kind IS NULL
                          OR q.english_question_kind NOT IN :excluded_kinds
                      )
                    ORDER BY q.question_number, q.id
                """),
                {"excluded_kinds": tuple(EXCLUDED_ENGLISH_VOCABULARY_KINDS)},
            )
            .mappings()
            .all()
        )
        pq_rows = (
            session.execute(
                text("""
                    SELECT pq.question_id, pq.paper_id
                    FROM paper_questions pq
                    JOIN questions q ON q.id = pq.question_id
                    WHERE q.subject = 'english'
                      AND q.merged_into_id IS NULL
                """)
            )
            .mappings()
            .all()
        )
        session.rollback()

    papers_by_qid: dict[Any, set[Any]] = defaultdict(set)
    for pq in pq_rows:
        papers_by_qid[pq["question_id"]].add(pq["paper_id"])

    t_analysis_start = time.monotonic()
    total_sentences = 0
    total_words = 0
    total_glossed_words = 0
    total_collocations = 0
    questions_with_collocations = 0
    word_role_counts: Counter[str] = Counter()
    colloc_category_counts: Counter[str] = Counter()

    pair = tuple[str, str]
    colloc_occ_counts: Counter[pair] = Counter()
    colloc_qids: dict[pair, set[Any]] = defaultdict(set)
    colloc_papers: dict[pair, set[Any]] = defaultdict(set)
    displays: dict[pair, Counter[str]] = defaultdict(Counter)

    for row in q_rows:
        qid = row["id"]
        res = analyze_english_question_content(
            row["stem_text"],
            row["options_json"],
            english_question_kind=row["english_question_kind"],
        )
        total_sentences += len(res.sentences)
        total_words += len(res.word_occurrences)
        for w in res.word_occurrences:
            word_role_counts[w.segment_role] += 1
            if w.glossed:
                total_glossed_words += 1

        if res.collocation_occurrences:
            questions_with_collocations += 1
        total_collocations += len(res.collocation_occurrences)
        linked_papers = papers_by_qid.get(qid, set())
        for c in res.collocation_occurrences:
            colloc_category_counts[c.category] += 1
            k = (c.collocation_key, c.category)
            colloc_occ_counts[k] += 1
            colloc_qids[k].add(qid)
            colloc_papers[k].update(linked_papers)
            surface = c.display != c.collocation_key or re.search(
                r"\b(sb|sth|oneself|one's|doing|do)\b", c.display
            )
            displays[k][c.matched_text.lower() if surface else c.display] += 1

    names = {k: min(freq, key=lambda name: (-freq[name], name)) for k, freq in displays.items()}
    elapsed_total = round(time.monotonic() - t0, 2)
    elapsed_analysis = round(time.monotonic() - t_analysis_start, 2)
    rss_after_mb = _peak_rss_mb()

    ranked_keys = sorted(
        colloc_occ_counts,
        key=lambda k: (
            -len(colloc_qids[k]),
            -len(colloc_papers[k]),
            -colloc_occ_counts[k],
            names[k],
            k,
        ),
    )
    top_items = [
        {
            "rank": idx,
            "collocation_key": k[0],
            "display": names[k],
            "category": k[1],
            "paper_count": len(colloc_papers[k]),
            "question_count": len(colloc_qids[k]),
            "total_count": colloc_occ_counts[k],
        }
        for idx, k in enumerate(ranked_keys, start=1)
    ]

    return {
        "eligible_questions": len(q_rows),
        "questions_with_collocations": questions_with_collocations,
        "total_sentence_rows": total_sentences,
        "total_word_occurrence_rows": total_words,
        "total_glossed_word_rows": total_glossed_words,
        "total_collocation_occurrence_rows": total_collocations,
        "distinct_collocation_keys": len({k[0] for k in colloc_occ_counts}),
        "word_occurrences_by_segment_role": dict(sorted(word_role_counts.items())),
        "collocations_by_category": dict(sorted(colloc_category_counts.items())),
        "elapsed_total_seconds": elapsed_total,
        "elapsed_analysis_seconds": elapsed_analysis,
        "peak_rss_before_mb": rss_before_mb,
        "peak_rss_after_mb": rss_after_mb,
        "top_collocations_by_questions": top_items[:top_n],
        "top_other": [i for i in top_items if i["category"] == "other"][:top_n],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="运行 4 篇人工标注英语题固定搭配离线评估与全库只读基准统计。"
    )
    parser.add_argument(
        "--full-corpus-stats",
        action="store_true",
        help="同时在主库只读连接上对全部符合统计范围的英语正式题执行全量离线测算。",
    )
    parser.add_argument(
        "--top-n",
        type=int,
        default=30,
        help="全库统计输出的高频固定搭配前 N 条（默认 30）。",
    )
    parser.add_argument("--graded", action="store_true", help="读取当前版本分级缓存，对照四篇金标并列出 rare 样例")
    args = parser.parse_args(argv)

    payload: dict[str, Any] = {
        "gold_evaluation": evaluate_gold_questions(graded=args.graded),
    }
    if args.full_corpus_stats:
        payload["full_corpus_benchmark"] = run_full_corpus_readonly_benchmark(
            top_n=args.top_n
        )

    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
