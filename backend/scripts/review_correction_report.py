"""输出 AI 审核修正率报告（只读）。

用法：
    cd backend && .venv/bin/python scripts/review_correction_report.py --days 7
    .venv/bin/python scripts/review_correction_report.py --since 2026-12-20 --until 2026-12-24
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import SyncSessionLocal  # noqa: E402
from app.services.imports.review_signal import correction_signal, format_report  # noqa: E402


def _day(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def main() -> int:
    parser = argparse.ArgumentParser(description="AI 审核修正率报告（只读）")
    parser.add_argument("--days", type=int, default=7, help="最近多少天，未给 --since 时生效")
    parser.add_argument("--since", type=_day, help="起始日期 YYYY-MM-DD（UTC）")
    parser.add_argument("--until", type=_day, help="截止日期 YYYY-MM-DD（UTC，不含）")
    args = parser.parse_args()
    with SyncSessionLocal() as db:
        rows = correction_signal(db, since=args.since, until=args.until, days=args.days)
    sys.stdout.write(format_report(rows) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
