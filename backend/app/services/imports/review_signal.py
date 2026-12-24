"""AI 审核修正率信号：只读统计，不写库、不调用模型。

审核对候选题做了多少实际修正，是上游识别质量的直接信号：同一来源的修正率偏高，
说明该类来源（例如公式密集的解析版 PDF）的识别环节需要改进，而不是审核环节在兜底。
本模块只汇总已保存的审核结果，口径固定如下：

- 只统计未被取代的候选题（status != superseded）。
- 「已审核」指候选题存有 AI 审核记录；「修正」指记录中有已应用的字段修正。
- 「触发二审」指记录含二次审核回执；「审核失败/待人工」按记录状态计。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

_BASE = """
WITH base AS (
  SELECT c.id,
         COALESCE(j.stage_inputs->>'pipeline_version', '') AS pipeline,
         COALESCE(j.stage_inputs->>'source_edition', '') AS edition,
         COALESCE(j.stage_inputs->>'subject', 'math') AS subject,
         COALESCE(c.split_evidence->'ai_review'->'model'->>'model_name', '') AS model,
         c.split_evidence->'ai_review' AS ar
  FROM question_candidates c
  JOIN import_jobs j ON j.id = c.import_job_id
  WHERE c.status <> 'superseded'
    AND c.created_at >= :since AND c.created_at < :until
)
"""

_GROUP_SQL = _BASE + """
SELECT pipeline, edition, subject, model,
       count(*) AS total,
       count(*) FILTER (WHERE ar IS NOT NULL) AS reviewed,
       count(*) FILTER (
         WHERE jsonb_typeof(ar->'result'->'applied_corrections') = 'array'
           AND jsonb_array_length(ar->'result'->'applied_corrections') > 0
       ) AS corrected,
       count(*) FILTER (WHERE ar ? 'post_repair_verification') AS secondary,
       count(*) FILTER (WHERE ar->>'status' = 'needs_review') AS needs_review,
       count(*) FILTER (WHERE ar->>'status' = 'failed') AS failed
FROM base
GROUP BY 1, 2, 3, 4
ORDER BY total DESC, pipeline, edition
"""

_FIELD_SQL = _BASE + """
SELECT pipeline, edition, subject, model, f->>'field' AS field, count(*) AS count
FROM base,
LATERAL jsonb_array_elements(
  CASE WHEN jsonb_typeof(ar->'result'->'applied_corrections') = 'array'
       THEN ar->'result'->'applied_corrections' ELSE '[]'::jsonb END
) AS f
GROUP BY 1, 2, 3, 4, 5
ORDER BY count DESC
"""


@dataclass(frozen=True)
class SignalRow:
    """一个来源分组的修正率统计。"""

    pipeline: str
    edition: str
    subject: str
    model: str
    total: int
    reviewed: int
    corrected: int
    secondary: int
    needs_review: int
    failed: int
    fields: dict[str, int]

    @property
    def correction_rate(self) -> float | None:
        """已审核题中发生实际修正的比例；无已审核题时为 None。"""
        return self.corrected / self.reviewed if self.reviewed else None

    @property
    def secondary_rate(self) -> float | None:
        """已审核题中触发独立二审的比例；无已审核题时为 None。"""
        return self.secondary / self.reviewed if self.reviewed else None


def correction_signal(
    db: Session, *, since: datetime | None = None, until: datetime | None = None, days: int = 7,
) -> list[SignalRow]:
    """按（流水线、原卷版本、学科、审核模型）汇总修正率。

    未给 since 时取最近 days 天；窗口按候选题创建时间计。
    """

    end = until or datetime.now(timezone.utc)
    start = since or end - timedelta(days=days)
    params = {"since": start, "until": end}
    fields: dict[tuple[str, str, str, str], dict[str, int]] = {}
    for pipeline, edition, subject, model, field, count in db.execute(text(_FIELD_SQL), params):
        fields.setdefault((pipeline, edition, subject, model), {})[field or ""] = int(count)
    rows = []
    for pipeline, edition, subject, model, total, reviewed, corrected, secondary, needs_review, failed in db.execute(
        text(_GROUP_SQL), params,
    ):
        rows.append(SignalRow(
            pipeline=pipeline, edition=edition, subject=subject, model=model,
            total=int(total), reviewed=int(reviewed), corrected=int(corrected), secondary=int(secondary),
            needs_review=int(needs_review), failed=int(failed),
            fields=dict(fields.get((pipeline, edition, subject, model), {})),
        ))
    return rows


def format_report(rows: list[SignalRow]) -> str:
    """生成纯文本报告。"""

    def pct(value: float | None) -> str:
        return "-" if value is None else f"{value * 100:.1f}%"

    lines = ["流水线 | 版本 | 学科 | 模型 | 题数 | 已审核 | 修正 | 修正率 | 二审率 | 待人工 | 失败"]
    for row in rows:
        lines.append(" | ".join([
            row.pipeline or "-", row.edition or "-", row.subject, row.model or "-",
            str(row.total), str(row.reviewed), str(row.corrected), pct(row.correction_rate),
            pct(row.secondary_rate), str(row.needs_review), str(row.failed),
        ]))
        if row.fields:
            top = "，".join(f"{field}×{count}" for field, count in sorted(row.fields.items(), key=lambda kv: -kv[1])[:6])
            lines.append(f"    修正字段：{top}")
    return "\n".join(lines)
