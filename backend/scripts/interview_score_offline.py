#!/usr/bin/env python3
"""Offline aggregation of human-reviewed recognition results; never calls a model.

Usage: python interview_score_offline.py --manifest MANIFEST --expected EXPECTED
       --review REVIEW --output NEW_FILE

All inputs are local UTF-8 JSON objects with version 1. The manifest and
expected use the interview fixture shape: each has a samples array with unique
nonempty id; expected questions and recognition IDs are globally unique.
Manifest question_count, when present, must equal the number in expected.
Question fields are stem, options, answer, explanation and figures: missing,
null, empty string or empty list means absent in the source (not applicable),
except for fields explicitly listed in the optional per-question
unassessed_source_fields array. Those fields must not have populated expected
values, accept only unknown judgments and count separately as source_unassessed.

Review schema::

  {"version": 1, "samples": [
    {"id": "sample-id", "reviewed": true, "recognition_observed": true,
     "duration_seconds": null, "cost_cny": null,
     "recognized": [
       {"id": "recognition-id", "question_id": "expected-id-or-null",
        "fields": {"stem": "correct", "options": "unknown",
                   "answer": "incorrect", "explanation": "unknown",
                   "figures": "unknown"}}
     ]}
  ]}

Every manifest sample must appear exactly once in expected and review, even
when it produced no recognized questions. Each recognition is manually mapped
one-to-one to a question in the same sample, or question_id is null for a
human-confirmed false positive. Every mapped recognition has all five field
judgments: correct, incorrect or unknown. For a source-absent field the only
permitted judgment is unknown, and the aggregate records not_applicable. A
false positive must have an empty fields object. Unmatched expected questions
are false negatives only for samples with observed recognition output; their
present fields are unknown, never automatically incorrect. Set the optional
recognition_observed boolean to false when output was not observed (e.g. not
run or missing evidence), and supply an empty recognized array. Such samples
have null per-sample segmentation counts and are tracked separately in
recognition_coverage. Their field unknowns and cost/time observations remain.
Omission means true for compatibility; observed empty output still counts
unmatched questions as false negatives. Resolve ambiguous mappings manually
before using this tool. The
reviewed boolean records whether the sample entered human review; mappings and
judgments are nevertheless always supplied by a person. Optional nonnegative
finite duration_seconds and cost_cny within float range are independent
observations; omit or use null for unknown, not zero. Duration is the explicitly supplied total and must
not be interpreted as model time; costs must include failures/retries if known.

Invalid JSON, duplicate object keys/IDs, absent or extra sample IDs, invalid
references, many-to-one mappings, unsupported judgments, invalid numbers,
inconsistent question_count, or an existing output path are fatal errors;
no output is written on validation failure. Output is created exclusively.
Inputs' SHA-256 hashes, per-sample decisions and metric definitions are retained.
No input is certified as real or authorized, and no model-quality conclusion
is made; synthetic fixtures are functional examples only. The tool does not
verify PDF bytes, provenance, model calls, performance or costs.
"""

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

FIELDS = ("stem", "options", "answer", "explanation", "figures")
JUDGMENTS = ("correct", "incorrect", "unknown")


def fail(message):
    raise ValueError(message)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            fail(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load(path):
    raw = Path(path).read_bytes()
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                      parse_constant=lambda value: fail(f"invalid JSON number: {value}"))
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        fail(f"{path}: expected object with version 1")
    return data, hashlib.sha256(raw).hexdigest()


def items_by_id(items, where):
    if not isinstance(items, list):
        fail(f"{where}: expected array")
    result = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"].strip():
            fail(f"{where}: expected object with nonempty string id")
        key = item["id"]
        if key in result:
            fail(f"{where}: duplicate id {key!r}")
        result[key] = item
    return result


def measurement(sample, key):
    value = sample.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= sys.float_info.max:
        fail(f"{sample['id']}: {key} must be a nonnegative finite number within float range or null")
    return value


def source_present(question, field):
    value = question.get(field)
    return value is not None and value != "" and value != []


def unassessed_fields(question, where):
    names = question.get("unassessed_source_fields", [])
    if not isinstance(names, list) or any(not isinstance(name, str) or name not in FIELDS for name in names):
        fail(f"{where}: unassessed_source_fields must be an array of known field names")
    if len(set(names)) != len(names) or any(source_present(question, name) for name in names):
        fail(f"{where}: unassessed_source_fields must be unique and unpopulated")
    return set(names)


def summarize_values(values):
    known = [v for v in values if v is not None]
    ordered = sorted(known)
    median = None
    if ordered:
        middle, odd = divmod(len(ordered), 2)
        median = ordered[middle]
        if not odd:
            low, high = ordered[middle - 1], ordered[middle]
            median = (low + high) / 2
            if not math.isfinite(median):
                # Nonnegative inputs are bounded; each half and their sum fit.
                median = low / 2 + high / 2
    return {"values": values, "known_count": len(known), "unknown_count": len(values) - len(known),
            "median": median,
            "min": min(known) if known else None, "max": max(known) if known else None,
            "p95": ordered[math.ceil(0.95 * len(ordered)) - 1] if len(ordered) >= 20 else None}


def aggregate(manifest, expected, review, hashes):
    manifests = items_by_id(manifest.get("samples"), "manifest.samples")
    expecteds = items_by_id(expected.get("samples"), "expected.samples")
    reviews = items_by_id(review.get("samples"), "review.samples")
    if manifests.keys() != expecteds.keys() or manifests.keys() != reviews.keys():
        fail("manifest, expected and review sample IDs must match exactly")
    fields = {field: {state: 0 for state in (*JUDGMENTS, "not_applicable", "source_unassessed")} for field in FIELDS}
    total_tp = total_fp = total_fn = reviewed_count = 0
    observed_samples = observed_questions = unobserved_questions = 0
    durations, costs, details = [], [], []
    recognition_ids = set()
    question_ids = set()
    for sample_id, entry in manifests.items():
        questions = items_by_id(expecteds[sample_id].get("questions"), f"{sample_id}.questions")
        if question_ids.intersection(questions):
            fail(f"{sample_id}: duplicate question ID across samples")
        question_ids.update(questions)
        unassessed = {qid: unassessed_fields(question, f"{sample_id}/{qid}")
                      for qid, question in questions.items()}
        count = entry.get("question_count")
        if count is not None and (type(count) is not int or count != len(questions)):
            fail(f"{sample_id}: question_count does not match expected")
        sample = reviews[sample_id]
        if type(sample.get("reviewed")) is not bool:
            fail(f"{sample_id}: reviewed must be boolean")
        reviewed_count += sample["reviewed"]
        duration, cost = measurement(sample, "duration_seconds"), measurement(sample, "cost_cny")
        durations.append(duration)
        costs.append(cost)
        observed = sample.get("recognition_observed", True)
        if type(observed) is not bool:
            fail(f"{sample_id}: recognition_observed must be boolean")
        recognized = items_by_id(sample.get("recognized"), f"{sample_id}.recognized")
        if not observed and recognized:
            fail(f"{sample_id}: recognition_observed=false requires an empty recognized array")
        matched = {}
        for rid, result in recognized.items():
            if rid in recognition_ids:
                fail(f"duplicate recognition id across samples: {rid!r}")
            recognition_ids.add(rid)
            if "question_id" not in result:
                fail(f"{sample_id}/{rid}: question_id is required")
            qid = result["question_id"]
            judgments = result.get("fields")
            if not isinstance(judgments, dict):
                fail(f"{sample_id}/{rid}: fields must be an object")
            if qid is None:
                if judgments:
                    fail(f"{sample_id}/{rid}: false positive fields must be empty")
                continue
            if not isinstance(qid, str) or qid not in questions:
                fail(f"{sample_id}/{rid}: nonexistent question_id {qid!r}")
            if qid in matched:
                fail(f"{sample_id}: question {qid!r} mapped more than once")
            if set(judgments) != set(FIELDS):
                fail(f"{sample_id}/{rid}: all five field judgments are required")
            for field in FIELDS:
                judgment = judgments[field]
                if judgment not in JUDGMENTS:
                    fail(f"{sample_id}/{rid}: invalid {field} judgment")
                if judgment != "unknown":
                    if field in unassessed[qid]:
                        fail(f"{sample_id}/{rid}: source-unassessed {field} must be unknown")
                    if not source_present(questions[qid], field):
                        fail(f"{sample_id}/{rid}: source-absent {field} must be unknown")
            matched[qid] = (rid, judgments)
        question_details = []
        for qid, question in questions.items():
            match = matched.get(qid)
            decisions = {}
            for field in FIELDS:
                if field in unassessed[qid]:
                    state = "source_unassessed"
                elif not source_present(question, field):
                    state = "not_applicable"
                else:
                    state = match[1][field] if match else "unknown"
                fields[field][state] += 1
                decisions[field] = state
            question_details.append({"question_id": qid, "recognition_id": match[0] if match else None,
                                     "fields": decisions})
        if observed:
            tp = len(matched)
            fp = len(recognized) - tp
            fn = len(questions) - tp
            total_tp += tp
            total_fp += fp
            total_fn += fn
            observed_samples += 1
            observed_questions += len(questions)
        else:
            tp = fp = fn = None
            unobserved_questions += len(questions)
        details.append({"sample_id": sample_id, "reviewed": sample["reviewed"],
                        "recognition_observed": observed,
                        "tp": tp, "fp": fp, "fn": fn, "questions": question_details,
                        "false_positive_ids": [rid for rid, item in recognized.items() if item["question_id"] is None],
                        "duration_seconds": duration, "cost_cny": cost})
    return {
        "version": 1, "input_sha256": hashes,
        "methodology": {
            "scope": "Offline aggregation of human decisions; not a model quality conclusion. Synthetic data is not a real-world quality benchmark.",
            "matching": "Manually confirmed one-to-one mappings; unmatched recognized=FP, unmatched expected=FN for observed samples only; unobserved samples are excluded and reported separately. Resolve ambiguous mappings before scoring.",
            "fields": "Human judgments only; absent source=not_applicable; explicitly unassessed source=source_unassessed; unmatched expected present fields=unknown; no string similarity.",
            "review": "reviewed counts samples entering human review, not number of edits or review accuracy.",
            "measurements": "Caller-supplied sample total duration and cost; unknown is null; no inference of model time or completeness. P95 is nearest rank only with at least 20 known values.",
        },
        "samples_count": len(manifests), "human_reviewed_samples": reviewed_count,
        "recognition_coverage": {"observed_samples": observed_samples,
                                 "unobserved_samples": len(manifests) - observed_samples,
                                 "observed_questions": observed_questions,
                                 "unobserved_questions": unobserved_questions},
        "segmentation": {"tp": total_tp, "fp": total_fp, "fn": total_fn,
                         "precision": total_tp / (total_tp + total_fp) if total_tp + total_fp else None,
                         "recall": total_tp / (total_tp + total_fn) if total_tp + total_fn else None},
        "fields": fields, "duration_seconds": summarize_values(durations), "cost_cny": summarize_values(costs),
        "samples": details,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("manifest", "expected", "review", "output"):
        parser.add_argument(f"--{name}", required=True)
    args = parser.parse_args()
    try:
        manifest, mh = load(args.manifest)
        expected, eh = load(args.expected)
        review, rh = load(args.review)
        result = aggregate(manifest, expected, review, {"manifest": mh, "expected": eh, "review": rh})
        serialized = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        with open(args.output, "x", encoding="utf-8") as output:
            output.write(serialized)
    except (ValueError, OSError, UnicodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
