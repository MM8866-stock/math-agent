"""离线核对组卷网原解析来源。默认只读，仅 --apply 写入可验证的引用。"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import SyncSessionLocal  # noqa: E402
from app.services.questions.solution_sources import backfill_solution_sources  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--apply", action="store_true", help="明确写入缺失的原解析引用")
    args = parser.parse_args()
    with SyncSessionLocal() as db:
        if not args.apply:
            db.connection(execution_options={"postgresql_readonly": True})
        counts = backfill_solution_sources(db, apply=args.apply)
        if args.apply:
            db.commit()
        else:
            db.rollback()
    sys.stdout.write(json.dumps({"dry_run": not args.apply, **counts}, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
