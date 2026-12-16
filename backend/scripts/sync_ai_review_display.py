"""从后端审核枚举生成前端运行时常量。backend/.venv/bin/python backend/scripts/sync_ai_review_display.py [--check]"""
import argparse
import json
import sys
from pathlib import Path
from typing import get_args

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
TARGET = BACKEND.parent / "frontend/src/lib/api/ai-review-display.generated.ts"


def render() -> str:
    from app.services.imports import ai_review_display as contract

    enums = {
        "statuses": contract.DisplayStatus,
        "fields": contract.DisplayField,
        "issues": contract.IssueType,
        "actions": contract.Action,
        "outcomes": contract.Outcome,
        "failureReasons": contract.FailureReason,
    }
    lines = ["// 由 backend/scripts/sync_ai_review_display.py 生成，请勿手工修改。"]
    for name, enum in enums.items():
        values = get_args(enum)
        if not values:
            raise ValueError(f"Empty Literal: {name}")
        lines.append(f"export const {name} = {json.dumps(values)} as const")
    lines.append("export const repairRules = {")
    for issue, rule in contract.REPAIR_RULES.items():
        lines.append(f"  {issue}: {json.dumps(rule)},")
    lines.append("} as const")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    content = render()
    if parser.parse_args().check:
        if not TARGET.is_file() or TARGET.read_text() != content:
            raise SystemExit(f"审核枚举不同步，请运行 {Path(__file__).name}")
    else:
        TARGET.write_text(content)


if __name__ == "__main__":
    main()
