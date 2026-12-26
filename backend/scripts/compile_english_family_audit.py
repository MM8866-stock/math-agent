"""Compile reviewed family decisions and audited lemma corrections."""
from __future__ import annotations
import argparse
import csv
import gzip
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / ".runtime/english-family-audit"
DATA = ROOT / "backend/app/data/english"

def read_rows(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))

def dump(path: Path, value: object):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    with path.open("wb") as output:
        with gzip.GzipFile(fileobj=output, mode="wb", compresslevel=9, mtime=0) as stream:
            stream.write(raw)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--audit", type=Path, default=AUDIT)
    p.add_argument("--output", type=Path, default=DATA)
    a = p.parse_args()
    reviewed = {}
    for row in read_rows(a.audit / "reviewed_families.csv"):
        if row["reviewed"] == "1":
            lemma, head = row["lemma"].strip().lower(), row["head"].strip().lower()
            reviewed[lemma] = head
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
    for row in read_rows(a.audit / "lemma_fixes.csv"):
        wrong = row["wrong_lemma"].strip().lower()
        correct = row["correct_lemma"].strip().lower()
        if d01.get(wrong, {}).get("category") == "拼写错误":
            continue
        if not correct.isalpha():
            continue
        fixes[wrong] = correct
    a.output.mkdir(parents=True, exist_ok=True)
    dump(a.output / "reviewed_families.json.gz", reviewed)
    dump(a.output / "english_audit_lemma_fixes.json.gz", fixes)
    print(json.dumps({"reviewed": len(reviewed), "lemma_fixes": len(fixes)}, ensure_ascii=False))  # noqa: T201

if __name__ == "__main__":
    main()
