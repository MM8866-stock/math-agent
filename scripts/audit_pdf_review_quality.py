#!/usr/bin/env python3
"""只读离线审计脚本：统计本地 PostgreSQL 中 PDF 题目 AI 审核质量 KPI。

用法：
    backend/.venv/bin/python scripts/audit_pdf_review_quality.py
    backend/.venv/bin/python scripts/audit_pdf_review_quality.py --days 30
    backend/.venv/bin/python scripts/audit_pdf_review_quality.py --json
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import text  # noqa: E402

from app.database import sync_engine  # noqa: E402


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def collect_pdf_review_metrics(*, days: int | None = None) -> dict[str, Any]:
    """只读查询 active 非组卷网（PDF）候选题，聚合审核 KPI。"""
    params: dict[str, Any] = {}
    if days is not None:
        params["since"] = datetime.now(timezone.utc) - timedelta(days=days)
        sql = text(
            """
            SELECT
                c.id,
                c.status,
                c.created_at,
                c.split_evidence->'problems' AS problems,
                (c.split_evidence->>'human_content_edited') AS human_content_edited,
                c.split_evidence->'ai_review' AS ai_review
            FROM question_candidates c
            JOIN import_jobs j ON j.id = c.import_job_id
            WHERE c.status != 'superseded'
              AND COALESCE(j.stage_inputs->>'pipeline_version', '') != 'zjw-question-llm-v1'
              AND c.created_at >= :since
            """
        )
    else:
        sql = text(
            """
            SELECT
                c.id,
                c.status,
                c.created_at,
                c.split_evidence->'problems' AS problems,
                (c.split_evidence->>'human_content_edited') AS human_content_edited,
                c.split_evidence->'ai_review' AS ai_review
            FROM question_candidates c
            JOIN import_jobs j ON j.id = c.import_job_id
            WHERE c.status != 'superseded'
              AND COALESCE(j.stage_inputs->>'pipeline_version', '') != 'zjw-question-llm-v1'
            """
        )

    status_matrix: Counter[str] = Counter()
    ai_status_counts: Counter[str] = Counter()
    attempt_hist: Counter[int] = Counter()
    attempt_error_codes: Counter[str] = Counter()
    non_passed_problems: Counter[str] = Counter()
    non_passed_issue_codes: Counter[str] = Counter()
    applied_fields: Counter[str] = Counter()
    verify_reasons: Counter[str] = Counter()

    total_active = 0
    ai_reviewed = 0
    ai_passed = 0
    false_alarm_needs_review_approved_unedited = 0
    needs_review_approved_edited = 0
    false_negative_passed_human_edited = 0
    candidates_with_repairs = 0
    total_attempts = 0
    candidates_with_attempts = 0
    verify_triggered = 0
    verify_passed = 0
    verify_rejected = 0

    with sync_engine.connect() as conn:
        rows = conn.execute(sql, params).mappings().all()

    for row in rows:
        total_active += 1
        cand_status = str(row["status"])
        ai = _as_dict(row["ai_review"])
        ai_status = ai.get("status")
        ai_status_key = str(ai_status) if ai_status else "none"
        status_matrix[f"{cand_status} / {ai_status_key}"] += 1
        ai_status_counts[ai_status_key] += 1

        human_edited = str(row["human_content_edited"] or "").lower() == "true"

        if ai_status:
            ai_reviewed += 1
            if ai_status == "passed":
                ai_passed += 1
                if human_edited:
                    false_negative_passed_human_edited += 1
            elif ai_status == "needs_review" and cand_status == "approved":
                if human_edited:
                    needs_review_approved_edited += 1
                else:
                    false_alarm_needs_review_approved_unedited += 1

        attempts = _as_list(ai.get("_attempts"))
        if attempts:
            candidates_with_attempts += 1
            total_attempts += len(attempts)
            attempt_hist[len(attempts)] += 1
            for item in attempts:
                if isinstance(item, dict) and item.get("code"):
                    attempt_error_codes[str(item["code"])] += 1

        if ai_status and ai_status != "passed":
            for problem in _as_list(row["problems"]):
                code = problem.get("code") if isinstance(problem, dict) else problem
                if code:
                    non_passed_problems[str(code)] += 1
            for issue in _as_list(ai.get("issues")):
                if isinstance(issue, dict) and issue.get("code"):
                    non_passed_issue_codes[str(issue["code"])] += 1

        result = _as_dict(ai.get("result"))
        applied = _as_list(result.get("applied_corrections"))
        if applied:
            candidates_with_repairs += 1
            for item in applied:
                if isinstance(item, dict) and item.get("field"):
                    applied_fields[str(item["field"])] += 1

        verify = _as_dict(ai.get("post_repair_verification"))
        if verify.get("triggered"):
            verify_triggered += 1
            if verify.get("verified"):
                verify_passed += 1
            else:
                verify_rejected += 1
            for reason in _as_list(verify.get("reasons")):
                verify_reasons[str(reason)] += 1

    auto_pass_rate = round(ai_passed / ai_reviewed, 4) if ai_reviewed else 0.0
    avg_attempts = round(total_attempts / candidates_with_attempts, 2) if candidates_with_attempts else 0.0

    return {
        "scope": {"days": days, "pipeline": "pdf_non_zjw"},
        "totals": {
            "active_candidates": total_active,
            "ai_reviewed": ai_reviewed,
            "ai_passed": ai_passed,
            "auto_pass_rate": auto_pass_rate,
        },
        "status_matrix": dict(status_matrix.most_common()),
        "ai_status_counts": dict(ai_status_counts.most_common()),
        "quality_signals": {
            "false_alarm_needs_review_approved_unedited": false_alarm_needs_review_approved_unedited,
            "needs_review_approved_edited": needs_review_approved_edited,
            "false_negative_passed_human_edited": false_negative_passed_human_edited,
        },
        "repairs": {
            "candidates_with_applied_corrections": candidates_with_repairs,
            "applied_fields": dict(applied_fields.most_common()),
        },
        "post_repair_verification": {
            "triggered": verify_triggered,
            "verified": verify_passed,
            "rejected": verify_rejected,
            "top_reasons": dict(verify_reasons.most_common(10)),
        },
        "retries": {
            "candidates_with_attempts": candidates_with_attempts,
            "avg_attempts": avg_attempts,
            "attempt_count_histogram": {str(k): v for k, v in sorted(attempt_hist.items())},
            "top_attempt_error_codes": dict(attempt_error_codes.most_common(10)),
        },
        "non_passed_diagnostics": {
            "top_structural_problems": dict(non_passed_problems.most_common(10)),
            "top_ai_issue_codes": dict(non_passed_issue_codes.most_common(10)),
        },
    }


def _print_report(report: dict[str, Any]) -> None:
    totals = report["totals"]
    signals = report["quality_signals"]
    repairs = report["repairs"]
    verify = report["post_repair_verification"]
    retries = report["retries"]
    diag = report["non_passed_diagnostics"]

    window = f"最近 {report['scope']['days']} 天" if report["scope"]["days"] is not None else "全量历史"
    lines = [
        f"=== MathAgent PDF 审核质量离线审计 ({window}) ===",
        (
            f"活跃候选: {totals['active_candidates']} | 已 AI 审核: {totals['ai_reviewed']} "
            f"| 自动通过: {totals['ai_passed']} ({totals['auto_pass_rate'] * 100:.2f}%)"
        ),
        (
            f"误报 (needs_review -> 人工未改直接通过): {signals['false_alarm_needs_review_approved_unedited']} "
            f"| 有效拦截 (needs_review -> 人工改后通过): {signals['needs_review_approved_edited']} "
            f"| 漏报 (passed -> 人工后续编辑): {signals['false_negative_passed_human_edited']}"
        ),
        (
            f"自动修复命中题数: {repairs['candidates_with_applied_corrections']} "
            f"| 字段分布: {repairs['applied_fields'] or '{}'}"
        ),
        (
            f"高风险二轮复核: 触发 {verify['triggered']} | 通过 {verify['verified']} | 否决 {verify['rejected']} "
            f"| 触发原因: {verify['top_reasons'] or '{}'}"
        ),
        (
            f"调用尝试: 有记录 {retries['candidates_with_attempts']} 题 | 平均 {retries['avg_attempts']} 次 "
            f"| 次数分布: {retries['attempt_count_histogram'] or '{}'}"
        ),
        f"Top 重试错误码: {retries['top_attempt_error_codes'] or '{}'}",
        f"非通过题 Top 结构门禁: {diag['top_structural_problems'] or '{}'}",
        f"非通过题 Top AI 问题码: {diag['top_ai_issue_codes'] or '{}'}",
        f"状态分布 (candidate / ai_review): {report['status_matrix']}",
    ]
    sys.stdout.write("\n".join(lines) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="离线审计本地 MathAgent PDF 题目 AI 审核质量 KPI")
    parser.add_argument("--days", type=int, default=None, help="仅统计最近 N 天创建的候选题")
    parser.add_argument("--json", action="store_true", dest="as_json", help="以 JSON 格式输出完整报告")
    args = parser.parse_args()

    report = collect_pdf_review_metrics(days=args.days)
    if args.as_json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        _print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
