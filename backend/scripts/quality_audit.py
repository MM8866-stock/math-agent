"""自动通过题的事后抽检：导出待核对清单、导入核对结果、查看实测错误率。

用法（在 backend 目录）：
    .venv/bin/python scripts/quality_audit.py export --limit 50 --out audit.csv
    # 对照原图填写 verdict（correct/error）、error_fields（逗号分隔）、note 后：
    .venv/bin/python scripts/quality_audit.py import audit.csv --reviewer 姓名
    .venv/bin/python scripts/quality_audit.py report --days 30
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import SyncSessionLocal  # noqa: E402
from app.services.questions.quality_audit import (  # noqa: E402
    ERROR_FIELDS, audit_report, format_audit_report, pending_samples, record_result,
)

_COLUMNS = [
    "candidate_id", "question_id", "paper_title", "source_order", "pipeline", "edition", "model", "corrected_fields",
    "stem", "options", "answer", "solution", "verdict", "error_fields", "note",
]
_TEXT_LIMIT = 2000


def _since(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


def _export(args) -> int:
    with SyncSessionLocal() as db:
        rows = pending_samples(db, limit=args.limit, since=_since(args.days))
    with open(args.out, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=_COLUMNS)
        writer.writeheader()
        for row in rows:
            evidence = row["evidence"] or {}
            writer.writerow({
                "candidate_id": row["candidate_id"], "question_id": row["question_id"] or "",
                "paper_title": row["paper_title"] or "", "source_order": row["source_order"],
                "pipeline": evidence.get("pipeline_version") or "", "edition": evidence.get("source_edition") or "",
                "model": evidence.get("model") or "", "corrected_fields": ",".join(evidence.get("corrected_fields") or []),
                "stem": (row["stem_text"] or "")[:_TEXT_LIMIT], "options": str(row["options_json"] or "")[:_TEXT_LIMIT],
                "answer": (row["answer_text"] or "")[:_TEXT_LIMIT], "solution": (row["solution_text"] or "")[:_TEXT_LIMIT],
                "verdict": "", "error_fields": "", "note": "",
            })
    sys.stdout.write(f"已导出 {len(rows)} 题到 {args.out}。可选出错字段：{','.join(ERROR_FIELDS)}\n")
    return 0


def _import(args) -> int:
    saved = skipped = 0
    with open(args.file, newline="", encoding="utf-8-sig") as handle, SyncSessionLocal() as db:
        for number, row in enumerate(csv.DictReader(handle), 2):
            verdict = (row.get("verdict") or "").strip()
            if not verdict:
                skipped += 1
                continue
            fields = [item.strip() for item in (row.get("error_fields") or "").split(",") if item.strip()]
            try:
                if record_result(db, uuid.UUID(row["candidate_id"]), verdict=verdict, fields=fields,
                                 note=row.get("note") or "", reviewer=args.reviewer):
                    saved += 1
                else:
                    skipped += 1
            except ValueError as exc:
                db.rollback()
                sys.stderr.write(f"第 {number} 行未写入：{exc}\n")
                return 1
        db.commit()
    sys.stdout.write(f"已写入 {saved} 条核对结论，跳过 {skipped} 条（未填写或已有结论）。\n")
    return 0


def _report(args) -> int:
    with SyncSessionLocal() as db:
        rows = audit_report(db, since=_since(args.days))
    sys.stdout.write(format_audit_report(rows) + "\n")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="自动通过题事后抽检")
    sub = parser.add_subparsers(dest="command", required=True)
    export = sub.add_parser("export", help="导出待核对清单 CSV")
    export.add_argument("--limit", type=int, default=50)
    export.add_argument("--days", type=int, default=30)
    export.add_argument("--out", required=True)
    export.set_defaults(run=_export)
    load = sub.add_parser("import", help="导入已填写的核对结果")
    load.add_argument("file")
    load.add_argument("--reviewer", required=True)
    load.set_defaults(run=_import)
    report = sub.add_parser("report", help="按来源、版本、模型汇总实测错误率")
    report.add_argument("--days", type=int, default=30)
    report.set_defaults(run=_report)
    args = parser.parse_args()
    return args.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
