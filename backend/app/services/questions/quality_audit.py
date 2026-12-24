"""自动通过题的事后抽检：只记录与统计，不阻塞发布，不改变题目内容。

AI 自动通过的题没有人看过，系统因此不知道自己错了多少。这里按冻结策略的抽样率
确定性地抽出一部分，写入 `quality_audit.sampled` 审计事件；人工核对原图后写入
`quality_audit.result`。统计只读这两类事件，得到按来源、版本、审核模型分组的实测错误率，
用来调整自动放行门槛，而不是凭感觉。

抽检发生在发布之后，不会让整卷等待人工核对，也就不会与整卷定稿门禁互锁。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import math
import uuid

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import AuditEvent, ImportJob, QuestionCandidate
from app.services.questions.quality_router import is_sampled

SAMPLED = "quality_audit.sampled"
RESULT = "quality_audit.result"
ENTITY = "question_candidate"
VERDICTS = ("correct", "error")
# 核对时可指出的出错字段；other 用于不属于以下任一字段的问题。
ERROR_FIELDS = ("stem", "options", "answer", "solution", "figures", "notes", "formulas", "other")


def record_sample(db: Session, job: ImportJob, candidate: QuestionCandidate, rate: Decimal) -> bool:
    """若该题被抽中且尚未登记，写入抽检事件。返回本次是否新登记。"""
    if not is_sampled(candidate, rate):
        return False
    exists = db.scalar(
        select(AuditEvent.id).where(
            AuditEvent.entity_type == ENTITY, AuditEvent.entity_id == candidate.id, AuditEvent.action == SAMPLED,
        ).limit(1)
    )
    if exists is not None:
        return False
    inputs = job.stage_inputs or {}
    review = (candidate.split_evidence or {}).get("ai_review") or {}
    corrections = ((review.get("result") or {}).get("applied_corrections")) or []
    db.add(AuditEvent(
        entity_type=ENTITY, entity_id=candidate.id, action=SAMPLED, actor_role="system",
        import_job_id=job.id, paper_id=job.paper_id,
        evidence={
            "pipeline_version": inputs.get("pipeline_version"),
            "source_edition": inputs.get("source_edition"),
            "subject": inputs.get("subject", "math"),
            "source_order": candidate.source_order,
            "model": (review.get("model") or {}).get("model_name"),
            "corrected_fields": sorted({c.get("field") for c in corrections if isinstance(c, dict) and c.get("field")}),
            "content_hash": (candidate.split_evidence or {}).get("content_hash"),
            "sample_rate": str(rate),
        },
    ))
    return True


def record_result(
    db: Session, candidate_id: uuid.UUID, *, verdict: str, fields: list[str], note: str, reviewer: str,
) -> bool:
    """记录一次人工核对结论。同一题只记第一次结论，重复导入同一文件不会重复计数。"""
    if verdict not in VERDICTS:
        raise ValueError(f"verdict 只能是 {VERDICTS}")
    unknown = [item for item in fields if item not in ERROR_FIELDS]
    if unknown:
        raise ValueError(f"未知出错字段：{unknown}")
    if verdict == "error" and not fields:
        raise ValueError("verdict=error 必须指出出错字段")
    if verdict == "correct" and fields:
        raise ValueError("verdict=correct 不应带出错字段")
    sampled = db.scalar(select(AuditEvent.id).where(
        AuditEvent.entity_type == ENTITY, AuditEvent.entity_id == candidate_id, AuditEvent.action == SAMPLED).limit(1))
    if sampled is None:
        raise ValueError("该题不在抽检名单中")
    done = db.scalar(select(AuditEvent.id).where(
        AuditEvent.entity_type == ENTITY, AuditEvent.entity_id == candidate_id, AuditEvent.action == RESULT).limit(1))
    if done is not None:
        return False
    db.add(AuditEvent(
        entity_type=ENTITY, entity_id=candidate_id, action=RESULT, actor_role="user",
        evidence={"verdict": verdict, "fields": fields, "note": note[:500], "reviewer": reviewer},
    ))
    return True


_PENDING_SQL = text("""
SELECT s.entity_id AS candidate_id, s.created_at, s.evidence,
       c.source_order, c.stem_text, c.options_json, c.answer_text, c.solution_text,
       c.split_evidence->>'published_question_id' AS question_id, p.paper_title
FROM audit_events s
JOIN question_candidates c ON c.id = s.entity_id
LEFT JOIN import_jobs j ON j.id = s.import_job_id
LEFT JOIN papers p ON p.id = j.paper_id
WHERE s.action = :sampled AND s.created_at >= :since
  AND NOT EXISTS (SELECT 1 FROM audit_events r WHERE r.action = :result AND r.entity_id = s.entity_id)
ORDER BY s.created_at, s.entity_id
LIMIT :limit
""")


def pending_samples(db: Session, *, limit: int = 100, since: datetime | None = None) -> list[dict]:
    """尚无核对结论的抽检题，按抽中时间先后返回。"""
    start = since or datetime.now(timezone.utc) - timedelta(days=30)
    rows = db.execute(_PENDING_SQL, {"sampled": SAMPLED, "result": RESULT, "since": start, "limit": limit}).mappings()
    return [dict(row) for row in rows]


_REPORT_SQL = text("""
SELECT COALESCE(s.evidence->>'pipeline_version', '') AS pipeline,
       COALESCE(s.evidence->>'source_edition', '') AS edition,
       COALESCE(s.evidence->>'model', '') AS model,
       count(*) AS sampled,
       count(r.id) AS audited,
       count(r.id) FILTER (WHERE r.evidence->>'verdict' = 'error') AS errors
FROM audit_events s
LEFT JOIN LATERAL (
  SELECT id, evidence FROM audit_events
  WHERE action = :result AND entity_id = s.entity_id ORDER BY created_at LIMIT 1
) r ON true
WHERE s.action = :sampled AND s.created_at >= :since
GROUP BY 1, 2, 3
ORDER BY sampled DESC
""")

_FIELD_SQL = text("""
SELECT COALESCE(s.evidence->>'pipeline_version', '') AS pipeline,
       COALESCE(s.evidence->>'source_edition', '') AS edition,
       f AS field, count(*) AS count
FROM audit_events s
JOIN audit_events r ON r.action = :result AND r.entity_id = s.entity_id AND r.evidence->>'verdict' = 'error'
CROSS JOIN LATERAL jsonb_array_elements_text(r.evidence->'fields') AS f
WHERE s.action = :sampled AND s.created_at >= :since
GROUP BY 1, 2, 3
""")


@dataclass(frozen=True)
class AuditRow:
    """一个分组的抽检结果。"""

    pipeline: str
    edition: str
    model: str
    sampled: int
    audited: int
    errors: int
    fields: dict[str, int]

    @property
    def error_rate(self) -> float | None:
        """已核对题中的错误比例；尚无核对时为 None。"""
        return self.errors / self.audited if self.audited else None

    @property
    def upper_bound(self) -> float | None:
        """错误率的 95% Wilson 区间上界。样本少时区间很宽，避免把小样本的 0% 当成「没有错误」。"""
        if not self.audited:
            return None
        n, z = self.audited, 1.96
        p = self.errors / n
        centre = p + z * z / (2 * n)
        margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
        return (centre + margin) / (1 + z * z / n)


def audit_report(db: Session, *, since: datetime | None = None) -> list[AuditRow]:
    """按（流水线、原卷版本、审核模型）汇总抽检的实测错误率。"""
    start = since or datetime.now(timezone.utc) - timedelta(days=30)
    params = {"sampled": SAMPLED, "result": RESULT, "since": start}
    fields: dict[tuple[str, str], dict[str, int]] = {}
    for pipeline, edition, field, count in db.execute(_FIELD_SQL, params):
        fields.setdefault((pipeline, edition), {})[field] = int(count)
    return [
        AuditRow(pipeline, edition, model, int(sampled), int(audited), int(errors), dict(fields.get((pipeline, edition), {})))
        for pipeline, edition, model, sampled, audited, errors in db.execute(_REPORT_SQL, params)
    ]


def format_audit_report(rows: list[AuditRow]) -> str:
    """纯文本报告；错误字段按流水线与版本汇总，不拆到模型。"""

    def pct(value: float | None) -> str:
        return "-" if value is None else f"{value * 100:.1f}%"

    lines = ["流水线 | 版本 | 模型 | 抽中 | 已核对 | 错误 | 错误率 | 95%上界"]
    for row in rows:
        lines.append(" | ".join([
            row.pipeline or "-", row.edition or "-", row.model or "-", str(row.sampled), str(row.audited),
            str(row.errors), pct(row.error_rate), pct(row.upper_bound),
        ]))
        if row.fields:
            lines.append("    出错字段：" + "，".join(f"{k}×{v}" for k, v in sorted(row.fields.items(), key=lambda kv: -kv[1])))
    return "\n".join(lines)
