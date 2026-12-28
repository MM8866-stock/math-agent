"""Compile reviewed family decisions and audited lemma corrections.

family_patches.csv 是受版本控制的归并补丁，覆盖本机复判表的词头值。
spelling_errors.json 固化审计 D01 判定的错拼清单，供详情页折叠展示。
"""
from __future__ import annotations
import argparse
import csv
import gzip
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / ".runtime/english-family-audit"
DATA = ROOT / "backend/app/data/english"
SPELLING_SOURCE = "词族审计清单 D01（AI 判断，未对照原卷扫描件）"

def read_rows(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))

def apply_patches(reviewed: dict[str, str], path: Path) -> None:
    """补丁只改词头值。增删原形键会改变分析器判定，须另行处理并递增分析版本。"""
    seen = set()
    for row in read_rows(path):
        lemma, head = row["lemma"].strip().lower(), row["head"].strip().lower()
        if lemma in seen:
            raise ValueError(f"duplicate family patch: {lemma}")
        unknown = [w for w in (lemma, head) if w not in reviewed]
        if unknown:
            raise ValueError(f"family patch refers to unreviewed words: {unknown}")
        seen.add(lemma)
        reviewed[lemma] = head


def dump(path: Path, value: object):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    with path.open("wb") as output:
        with gzip.GzipFile(fileobj=output, mode="wb", compresslevel=9, mtime=0) as stream:
            stream.write(raw)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--audit", type=Path, default=AUDIT)
    p.add_argument("--output", type=Path, default=DATA)
    p.add_argument("--patches", type=Path, default=DATA / "family_patches.csv")
    a = p.parse_args()
    reviewed = {}
    for row in read_rows(a.audit / "reviewed_families.csv"):
        reviewed[row["lemma"].strip().lower()] = row["head"].strip().lower()
    apply_patches(reviewed, a.patches)
    # A reviewed head is authoritative and cannot point through another reviewed head.
    for lemma in reviewed:
        seen = {lemma}
        head = reviewed[lemma]
        while head in reviewed and reviewed[head] != head:
            if head in seen:
                raise ValueError(f"reviewed family cycle: {lemma}")
            seen.add(head)
            head = reviewed[head]
        reviewed[lemma] = head
    fixes = {}
    d01 = {r["lemma"].strip().lower(): r for r in read_rows(a.audit / "out/D01.csv")}
    misspellings = {
        lemma: {"correct_form": row["correct_form"].strip(), "reason": row["reason"].strip()}
        for lemma, row in d01.items()
        if row["category"] == "拼写错误"
    }
    for row in read_rows(a.audit / "lemma_fixes.csv"):
        wrong = row["wrong_lemma"].strip().lower()
        correct = row["correct_lemma"].strip().lower()
        if d01.get(wrong, {}).get("category") == "拼写错误":
            continue
        if not re.fullmatch(r"[a-z]+(-[a-z]+)*", correct):
            continue
        fixes[wrong] = correct
    a.output.mkdir(parents=True, exist_ok=True)
    dump(a.output / "reviewed_families.json.gz", reviewed)
    dump(a.output / "english_audit_lemma_fixes.json.gz", fixes)
    spelling = {"source": SPELLING_SOURCE, "entries": misspellings}
    (a.output / "spelling_errors.json").write_text(
        json.dumps(spelling, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    counts = {"reviewed": len(reviewed), "lemma_fixes": len(fixes), "spelling_errors": len(misspellings)}
    print(json.dumps(counts, ensure_ascii=False))  # noqa: T201

if __name__ == "__main__":
    main()
