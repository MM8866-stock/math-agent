#!/usr/bin/env python3
"""只读审计本地 PostgreSQL 中的 PDF 候选。支持 --days 和 --json。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from typing import Any
from uuid import UUID

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import or_, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.models import (  # noqa: E402
    AuditEvent, CandidateStatus, ImportJob, PaperQuestion, Question, QuestionCandidate, QuestionQuality,
)
from app.services.imports.jsonb_contracts import parse_ai_review_record, parse_human_approval  # noqa: E402
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION  # noqa: E402
from app.services.questions.automatic_review import valid_system_decision  # noqa: E402
from app.services.questions.source_review import (  # noqa: E402
    SUPERSEDED_SOURCE_ORDER_BASE, candidate_content_hash, content_hash_of, structural_fields,
)
from app.utils.errors import BusinessError  # noqa: E402

_TERMINAL = {"passed", "needs_review", "failed"}


def _as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value: object) -> list:
    return value if isinstance(value, list) else []


def _review_status(record: dict) -> str | None:
    status = record.get("status")
    if status in _TERMINAL:
        return status
    # revoke_content_approval 只覆盖状态，保留服务端裁决载荷。有效协议裁决
    # 总有 checks/validated_response；有 issues 时为 needs_review。失败载荷
    # 由 failure_decision 写入，checks 为空且没有 validated_response。
    issues = record.get("issues")
    response = record.get("_validated_response")
    checks = record.get("checks")
    if (status == "stale" and record.get("stale_reason") == "content_changed"
            and isinstance(issues, list) and all(_as_dict(item).get("code") for item in issues)):
        if isinstance(response, dict) and response and isinstance(checks, dict) and checks:
            return "needs_review" if issues else "passed"
        if response is None and checks == {} and issues:
            return "failed"
    return None


def _review_time(record: dict) -> datetime | None:
    value = record.get("reviewed_at")
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
        except ValueError:
            return None
        if stamp.tzinfo is not None:
            return stamp
    return None


def _edit_input_hashes(candidate: QuestionCandidate, edits: list[AuditEvent]) -> set[str]:
    """沿审计差异逆推编辑前哈希。遇不连续或同刻不能排序的事件即停止。"""
    fields = structural_fields()
    snapshot = {field: getattr(candidate, field) for field in fields}
    content_hashes = set()
    timestamps = Counter(event.created_at for event in edits)
    for event in sorted(edits, key=lambda item: item.created_at, reverse=True):
        if timestamps[event.created_at] != 1:
            break
        changes = {field: event.changes[field] for field in fields.intersection(event.changes)}
        if any(
            not isinstance(change, dict) or "old" not in change or "new" not in change
            or change["new"] != getattr(snapshot[field], "value", snapshot[field])
            for field, change in changes.items()
        ):
            break
        snapshot.update({field: change["old"] for field, change in changes.items()})
        content_hashes.add(candidate_content_hash(**snapshot))
    return content_hashes


def _human_approved(candidate: QuestionCandidate, events: Iterable[AuditEvent], digest: str) -> bool:
    reviewer = candidate.reviewed_by
    if reviewer is None or candidate.reviewed_at is None:
        return False
    evidence = candidate.split_evidence or {}
    if "human_approval" in evidence:
        approval = parse_human_approval(evidence)
        return bool(
            approval is not None and approval.decision == "approve"
            and approval.actor_user_id == str(reviewer) and approval.content_hash == digest
            and approval.bundle_hash == evidence.get("bundle_hash")
        )
    # 旧批准路径只写 reviewed_by/reviewed_at 和真实的人工批准审计事件。
    return any(
        event.action == "review.approved" and event.actor_user_id == reviewer
        and event.actor_role != "system"
        and _as_dict(event.evidence).get("content_hash", digest) == digest
        for event in events
    )


def _quality_signals(candidate, records, events, *, human_approved, digest) -> set[str]:
    if not records:
        return set()
    evidence = candidate.split_evidence or {}
    edits = [
        event for event in events
        if event.action == "review.edited" and event.actor_user_id is not None
        and event.actor_role != "system" and structural_fields().intersection(event.changes or {})
    ]
    edited = bool(edits) or evidence.get("human_content_edited") is True
    if not (edited or human_approved):
        return set()
    edit_inputs = _edit_input_hashes(candidate, edits)
    edited_after = set()
    for record in records:
        status = _review_status(record)
        before = record.get("content_hash")
        if not isinstance(before, str) or status is None:
            continue
        if before in edit_inputs or (
            evidence.get("human_content_edited") is True
            and record.get("status") == "stale" and record.get("stale_reason") == "content_changed"
            and before != digest
        ):
            edited_after.add(status)

    signals = set()
    if "passed" in edited_after:
        signals.add("false_negative_passed_human_edited")
    if human_approved and "needs_review" in edited_after:
        signals.add("needs_review_approved_edited")
    latest = records[-1] if records else {}
    stamp = _review_time(latest)
    if (human_approved and not edited and _review_status(latest) == "needs_review"
            and latest.get("content_hash") == digest
            and stamp is not None and stamp <= candidate.reviewed_at):
        signals.add("false_alarm_needs_review_approved_unedited")
    # 缺少可绑定的审核前态时，保留未知。已确认的技术失败不属于这三类信号。
    if (edited and not edited_after) or (
        human_approved and not edited and (
            _review_status(latest) is None or (_review_status(latest) == "needs_review" and not signals)
        )
    ):
        signals.add("unknown_history")
    return signals


def _rate(count: int, total: int) -> float:
    return round(count / total, 4) if total else 0.0


def summarize_pdf_review_metrics(
    candidates: Iterable[QuestionCandidate],
    jobs: Mapping[UUID, ImportJob],
    events: Mapping[UUID, list[AuditEvent]],
    published_candidate_ids: set[UUID],
    *,
    days: int | None = None,
) -> dict[str, Any]:
    """聚合已物化的本地快照。无数据库、文件或模型调用。"""
    status_matrix: Counter[str] = Counter()
    ai_status_counts: Counter[str] = Counter()
    approvals: Counter[str] = Counter()
    quality: Counter[str] = Counter()
    pending_status: Counter[str] = Counter()
    pending_problems: Counter[str] = Counter()
    pending_errors: Counter[str] = Counter()
    pending_issues: Counter[str] = Counter()
    attempt_hist: Counter[int] = Counter()
    attempt_codes: Counter[str] = Counter()
    attempt_candidates: Counter[str] = Counter()
    attempt_pending: Counter[str] = Counter()
    applied_fields: Counter[str] = Counter()
    verification: Counter[str] = Counter()
    verify_reasons: Counter[str] = Counter()
    active = published = repaired = 0

    for candidate in candidates:
        active += 1
        published += candidate.id in published_candidate_ids
        evidence = candidate.split_evidence or {}
        raw = _as_dict(evidence.get("ai_review"))
        records = [item for item in _as_list(raw.get("_history")) if isinstance(item, dict)]
        records += [raw] if raw else []
        summary = parse_ai_review_record(raw)
        status = summary.status if summary and summary.status else "none"
        ai_status_counts[status] += 1
        status_matrix[f"{candidate.status.value} / {status}"] += 1

        candidate_events = events.get(candidate.id, [])
        digest = content_hash_of(candidate)
        human = False
        if candidate.status is CandidateStatus.approved:
            human = _human_approved(candidate, candidate_events, digest)
            system = False
            if "system_approval" in evidence:
                try:
                    system = valid_system_decision(candidate, jobs[candidate.import_job_id])
                except BusinessError:
                    # 无效的冻结策略会使系统凭证失效，保留为未知批准来源。
                    system = False
            approvals["human" if human else "system" if system else "unknown"] += 1
            if isinstance(evidence.get("system_approval"), dict) and not system:
                approvals["system_replay_failed"] += 1
        quality.update(_quality_signals(candidate, records, candidate_events, human_approved=human, digest=digest))

        pending = candidate.status is CandidateStatus.review_required
        if pending:
            pending_status[status] += 1
            codes = {item.get("code") if isinstance(item, dict) else item for item in _as_list(evidence.get("problems"))
                     if isinstance(item, (str, dict))}
            pending_problems.update({code for code in codes if isinstance(code, str) and code} or {"none"})
            issues = {issue.code for issue in summary.issues} if summary else set()
            pending_issues.update(issues)
            last = summary.attempts[-1] if summary and summary.attempts else None
            if last and last.code:
                pending_errors[last.code] += 1
            elif status == "failed":
                pending_errors[next(iter(issues)) if len(issues) == 1 else "unknown"] += 1
            else:
                pending_errors["none"] += 1

        attempts = {}
        for index, record in enumerate(records):
            parsed = parse_ai_review_record(record)
            if parsed is None:
                continue
            run = record.get("logical_call_id") or record.get("attempt_token") or index
            for offset, attempt in enumerate(parsed.attempts):
                attempts[(run, attempt.number if attempt.number is not None else -offset - 1)] = attempt
        if attempts:
            attempt_hist[len(attempts)] += 1
            errors = [attempt.code for attempt in attempts.values() if attempt.code]
            attempt_codes.update(errors)
            attempt_candidates.update(set(errors))
            if pending:
                attempt_pending.update(set(errors))

        if summary is not None:
            fields = summary.applied_correction_fields()
            if fields:
                repaired += 1
                applied_fields.update(fields)
            verify = summary.post_repair_verification
            if verify and verify.triggered:
                verification["verified" if verify.verified else "rejected"] += 1
                verify_reasons.update(verify.reasons)

    reviewed = active - ai_status_counts["none"]
    passed = ai_status_counts["passed"]
    with_attempts = sum(attempt_hist.values())
    return {
        "scope": {"days": days, "pipeline": "pdf_non_zjw"},
        "totals": {
            "active_candidates": active,
            "ai_reviewed": reviewed,
            "ai_passed": passed,
            "ai_pass_rate": _rate(passed, reviewed),
            "system_approved": approvals["system"],
            "system_approval_rate": _rate(approvals["system"], active),
            "human_approved": approvals["human"],
            "human_approval_rate": _rate(approvals["human"], active),
            "approved_origin_unknown": approvals["unknown"],
            "system_approval_replay_failed": approvals["system_replay_failed"],
            "published_candidates": published,
        },
        "status_matrix": dict(status_matrix.most_common()),
        "ai_status_counts": dict(ai_status_counts.most_common()),
        "quality_signals": {key: quality[key] for key in (
            "false_alarm_needs_review_approved_unedited", "needs_review_approved_edited",
            "false_negative_passed_human_edited", "unknown_history",
        )},
        "pending_review": {
            "total": sum(pending_status.values()),
            "ai_status_counts": dict(pending_status.most_common()),
            "last_error_codes": dict(pending_errors.most_common()),
            "structural_problems": dict(pending_problems.most_common()),
            "ai_issue_codes": dict(pending_issues.most_common()),
        },
        "repairs": {
            "candidates_with_applied_corrections": repaired,
            "applied_fields": dict(applied_fields.most_common()),
        },
        "post_repair_verification": {
            "triggered": verification.total(),
            "verified": verification["verified"],
            "rejected": verification["rejected"],
            "top_reasons": dict(verify_reasons.most_common(10)),
        },
        "retries": {
            "candidates_with_attempts": with_attempts,
            "total_attempts": sum(k * v for k, v in attempt_hist.items()),
            "avg_attempts": round(sum(k * v for k, v in attempt_hist.items()) / with_attempts, 2) if with_attempts else 0.0,
            "attempt_count_histogram": {str(k): v for k, v in sorted(attempt_hist.items())},
            "error_codes": {
                code: {
                    "attempts": count,
                    "candidates": attempt_candidates[code],
                    "currently_pending_candidates": attempt_pending[code],
                }
                for code, count in attempt_codes.most_common()
            },
        },
    }


def collect_pdf_review_metrics(*, days: int | None = None) -> dict[str, Any]:
    """在同一只读快照内读取候选、任务、审计与正式试卷关系。"""
    from app.database import sync_engine

    candidate = QuestionCandidate
    pipeline = ImportJob.stage_inputs["pipeline_version"].astext
    scope = select(candidate.id, candidate.import_job_id).join(
        ImportJob, ImportJob.id == candidate.import_job_id
    ).where(
        candidate.status != CandidateStatus.superseded,
        candidate.source_order > 0,
        candidate.source_order < SUPERSEDED_SOURCE_ORDER_BASE,
        or_(pipeline.is_(None), pipeline != PIPELINE_ZJW_QUESTION),
    )
    if days is not None:
        scope = scope.where(candidate.created_at >= datetime.now(timezone.utc) - timedelta(days=days))
    scope = scope.subquery()
    with sync_engine.connect() as connection:
        connection.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        with Session(connection) as db:
            candidates = db.scalars(select(candidate).join(scope, scope.c.id == candidate.id).order_by(candidate.id)).all()
            jobs = {job.id: job for job in db.scalars(select(ImportJob).where(
                ImportJob.id.in_(select(scope.c.import_job_id))
            ))}
            events = defaultdict(list)
            for event in db.scalars(select(AuditEvent).join(scope, scope.c.id == AuditEvent.entity_id).where(
                AuditEvent.entity_type == "question_candidate",
                AuditEvent.action.in_(("review.edited", "review.approved")),
            )):
                events[event.entity_id].append(event)
            published = set(db.scalars(
                select(PaperQuestion.candidate_id).join(scope, scope.c.id == PaperQuestion.candidate_id)
                .join(Question, Question.id == PaperQuestion.question_id)
                .where(Question.quality_status == QuestionQuality.active)
            ))
    return summarize_pdf_review_metrics(candidates, jobs, events, published, days=days)


def _print_report(report: dict[str, Any]) -> None:
    totals = report["totals"]
    signals = report["quality_signals"]
    repairs = report["repairs"]
    verify = report["post_repair_verification"]
    retries = report["retries"]
    pending = report["pending_review"]
    window = f"最近 {report['scope']['days']} 天" if report["scope"]["days"] is not None else "全量历史"
    lines = [
        f"=== MathAgent PDF 审核质量离线审计 ({window}) ===",
        f"活跃候选: {totals['active_candidates']} | 已 AI 审核: {totals['ai_reviewed']}",
        f"AI 判通过 / 已 AI 审核: {totals['ai_passed']} ({totals['ai_pass_rate']:.2%})",
        (
            f"系统自动批准 / 活跃候选: {totals['system_approved']} ({totals['system_approval_rate']:.2%}) "
            f"| 人工批准 / 活跃候选: {totals['human_approved']} ({totals['human_approval_rate']:.2%})"
        ),
        (
            f"批准来源未知: {totals['approved_origin_unknown']} "
            f"| 系统凭证重放未通过: {totals['system_approval_replay_failed']} "
            f"| 已关联正式题的候选: {totals['published_candidates']}"
        ),
        (
            f"误报: {signals['false_alarm_needs_review_approved_unedited']} "
            f"| 有效拦截: {signals['needs_review_approved_edited']} "
            f"| 漏报: {signals['false_negative_passed_human_edited']} "
            f"| 人工处置时的 AI 结论无法回溯: {signals['unknown_history']}"
        ),
        f"当前待审: {pending['total']} | AI 状态: {pending['ai_status_counts']}",
        f"当前待审末次错误码: {pending['last_error_codes']} | 结构门禁: {pending['structural_problems']}",
        f"当前待审 AI 问题码: {pending['ai_issue_codes']}",
        f"自动修复命中题数: {repairs['candidates_with_applied_corrections']} | 字段分布: {repairs['applied_fields']}",
        (
            f"高风险二轮复核: 触发 {verify['triggered']} | 通过 {verify['verified']} | 否决 {verify['rejected']} "
            f"| 触发原因: {verify['top_reasons']}"
        ),
        (
            f"调用尝试: 共 {retries['total_attempts']} 次 | 有记录 {retries['candidates_with_attempts']} 题 "
            f"| 平均 {retries['avg_attempts']} 次 | 次数分布: {retries['attempt_count_histogram']}"
        ),
        *(
            f"重试错误 {code}: 尝试次数 {counts['attempts']} | 涉及候选数 {counts['candidates']} "
            f"| 当前仍待审候选数 {counts['currently_pending_candidates']}"
            for code, counts in retries["error_codes"].items()
        ),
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
