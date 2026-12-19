"""权威选主、互补成果收敛与组级行锁原子归并执行器。"""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
import logging
from statistics import median
import uuid

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.api.dependencies import Identity
from app.models import ImportJob, Paper, Question, QuestionCandidate, QuestionSolutionSource
from app.services.paper_composer.eligibility import explicit_high_school_math
from app.services.question_processing import jobs as qp_jobs
from app.services.questions.content_provenance import mark_human_content_provenance
from app.services.questions.deduplication.clustering import BUSY_IDS_SQL
from app.services.questions.publication import bump_question_corpus_revision
from app.services.questions.solution_sources import annotated_job_clause, published_target_clause
from app.services.textbooks import jobs as tb_jobs
from app.utils.errors import BusinessError, ErrorCode

logger = logging.getLogger(__name__)
_LEVEL_ORDER = {"简单": 1, "中等": 2, "较难": 3, "极难": 4}


def choose_authoritative_winner(
    group: list[dict],
    *,
    preferred_question_id: uuid.UUID | None = None,
) -> dict:
    """按权威内容优先选主：显式指定 > 人工修订/确认 > 原卷标答与解析图 > 完整答解 > 评估完整度 > 较小题号。"""
    levels = [r["level"] for r in group if r.get("level") in _LEVEL_ORDER]
    counts = Counter(levels)
    center = median(_LEVEL_ORDER[label] for label in levels) if levels else 0

    def rank(r: dict) -> tuple:
        has_original_asset = bool(r.get("original") or r.get("original_solution") or r.get("solution_images"))
        has_human_asset = bool(r.get("human_content") or r.get("manual"))
        return (
            preferred_question_id is not None and r["id"] == preferred_question_id,
            has_human_asset,
            has_original_asset,
            bool(r.get("has_answer") and r.get("has_solution")),
            bool(r.get("has_answer")),
            bool(r.get("composer_eligible")),
            bool(r.get("ready")),
            bool(r.get("assessed")),
            bool(r.get("difficulty")),
            bool(r.get("knowledge")),
            bool(r.get("linked")),
            bool(r.get("edited")),
            bool(r.get("has_notes")),
            counts[r.get("level")],
            -abs(_LEVEL_ORDER.get(r.get("level"), 0) - center),
            bool(r.get("difficulty_label")),
            -int(r["question_number"]),
        )

    return max(group, key=rank)


def visible_sources_for(db: Session, ids: set[uuid.UUID]) -> set[uuid.UUID]:
    if not ids:
        return set()
    return set(
        db.scalars(
            select(QuestionSolutionSource.id)
            .select_from(QuestionSolutionSource)
            .join(QuestionCandidate, QuestionCandidate.id == QuestionSolutionSource.candidate_id)
            .join(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
            .join(Paper, Paper.id == ImportJob.paper_id)
            .join(Question, Question.id == QuestionSolutionSource.question_id)
            .where(
                QuestionSolutionSource.question_id.in_(ids),
                annotated_job_clause(),
                published_target_clause(),
            )
        )
    )


def _group_advisory_key(ids: list[uuid.UUID]) -> int:
    payload = "question-dedup-group:" + ",".join(sorted(str(x) for x in ids))
    return int.from_bytes(sha256(payload.encode("utf-8")).digest()[:8], byteorder="big", signed=True)


def merge_group_atomic(
    db: Session,
    *,
    group_ids: list[uuid.UUID],
    winner_id: uuid.UUID,
    rule_version: str,
    trace_id: str,
    auto_backfill_assessments: bool = True,
    inline_edits: dict[str, str] | None = None,
    actor_identity: Identity | None = None,
    member_meta: dict[uuid.UUID, dict] | None = None,
) -> dict:
    """在单组事务锁内执行无损归并、互补字段收敛、引用重定向、可见原解析核验与审计记录。"""
    unique_ids = sorted(set(group_ids))
    if len(unique_ids) < 2 or winner_id not in unique_ids:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "归并组至少需要两道题且保留题必须在组内")
    loser_ids = [qid for qid in unique_ids if qid != winner_id]

    db.execute(text("SET LOCAL lock_timeout = '5000ms'"))
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _group_advisory_key(unique_ids)})

    locked = {
        q.id: q
        for q in db.scalars(
            select(Question)
            .where((Question.id.in_(unique_ids)) | (Question.merged_into_id.in_(unique_ids)))
            .order_by(Question.id)
            .with_for_update()
            .execution_options(include_merged_questions=True, populate_existing=True)
        ).all()
    }
    winner = locked.get(winner_id)
    if (
        winner is None
        or winner.merged_into_id is not None
        or getattr(winner.quality_status, "value", winner.quality_status) != "active"
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "保留主记录已失效或已被归并")
    losers: list[Question] = []
    for lid in loser_ids:
        q = locked.get(lid)
        if (
            q is None
            or q.merged_into_id is not None
            or getattr(q.quality_status, "value", q.quality_status) != "active"
        ):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "待归档题目已失效或已被归并")
        losers.append(q)

    all_locked_ids = set(locked.keys())
    busy = set(db.scalars(text(BUSY_IDS_SQL)))
    if all_locked_ids & busy:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "组内题目存在在途任务，暂不可归并")

    visible_before = visible_sources_for(db, set(unique_ids))

    # 1. 互补字段无损收敛到保留主记录（不覆盖已有非空正文）
    winner_dirty = False
    if not explicit_high_school_math(winner):
        for loser in losers:
            if explicit_high_school_math(loser):
                if not (winner.stage or "").strip() and loser.stage:
                    winner.stage = loser.stage
                    winner_dirty = True
                if not (winner.grade or "").strip() and loser.grade:
                    winner.grade = loser.grade
                    winner_dirty = True
                if explicit_high_school_math(winner):
                    break

    for field in ("notes_text", "analysis_text", "key_point_text"):
        if not (getattr(winner, field) or "").strip():
            for loser in losers:
                val = getattr(loser, field)
                if val and str(val).strip():
                    setattr(winner, field, val)
                    winner_dirty = True
                    break

    # 2. 人工冲突裁决台的可选在线修订（答案/解析/备注）
    if inline_edits:
        changed_fields: dict[str, dict] = {}
        for field in ("answer_text", "solution_text", "notes_text"):
            if field in inline_edits and inline_edits[field] is not None:
                old_val = getattr(winner, field)
                new_val = inline_edits[field]
                if old_val != new_val:
                    changed_fields[field] = {"old": old_val, "new": new_val}
                    setattr(winner, field, new_val)
                    winner_dirty = True
        if changed_fields:
            if actor_identity is not None:
                winner.updated_by = actor_identity.user_id
            mark_human_content_provenance(winner, changed_fields)
            db.execute(
                text(
                    """insert into audit_events(id, entity_type, entity_id, action, actor_user_id, question_id, trace_id, changes, rule_version)
                    values (gen_random_uuid(), 'question', :eid, 'question.updated', :actor, :qid, :trace, cast(:changes as jsonb), :rule)"""
                ),
                {
                    "eid": winner.id,
                    "actor": actor_identity.user_id if actor_identity else None,
                    "qid": winner.id,
                    "trace": trace_id,
                    "changes": json.dumps(changed_fields, ensure_ascii=False),
                    "rule": rule_version,
                },
            )

    if winner_dirty:
        db.flush()

    # 3. 重定向原卷题次、原解析来源、候选重复引用、历史归并别名
    papers_res = db.execute(
        text("update paper_questions set question_id = :wid where question_id = any(:lids)"),
        {"wid": winner_id, "lids": loser_ids},
    )
    sources_res = db.execute(
        text("update question_solution_sources set question_id = :wid where question_id = any(:lids)"),
        {"wid": winner_id, "lids": loser_ids},
    )
    cands_res = db.execute(
        text("update question_candidates set duplicate_of_question_id = :wid where duplicate_of_question_id = any(:lids)"),
        {"wid": winner_id, "lids": loser_ids},
    )
    aliases_res = db.execute(
        text("update questions set merged_into_id = :wid where merged_into_id = any(:lids)"),
        {"wid": winner_id, "lids": loser_ids},
    )

    # 4. 归档重复主记录
    archived_res = db.execute(
        text(
            "update questions set merged_into_id = :wid, version = version + 1 "
            "where id = any(:lids) and merged_into_id is null"
        ),
        {"wid": winner_id, "lids": loser_ids},
    )
    if archived_res.rowcount != len(loser_ids):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "归档数量与预期不符，已回滚本组")

    # 5. 锁内双硬校验：零多级归并链 + 可见原解析集合零损失
    has_chain = db.scalar(
        text(
            "select exists("
            "  select 1 from questions q join questions a on q.merged_into_id = a.id "
            "  where (q.id = any(:all_ids) or q.merged_into_id = :wid) and a.merged_into_id is not null"
            ")"
        ),
        {"all_ids": list(all_locked_ids), "wid": winner_id},
    )
    if has_chain:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "检测到多级归并链，已回滚本组")

    visible_after = visible_sources_for(db, set(unique_ids))
    if visible_after != visible_before:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "归并后可见原解析集合发生变化，已回滚本组")

    # 6. 写入归并审计与刷新题库语料版本
    for lid in loser_ids:
        db.execute(
            text(
                """insert into audit_events(id, entity_type, entity_id, action, actor_user_id, question_id, trace_id, changes, rule_version)
                values (gen_random_uuid(), 'question', :lid, 'question.merged', :actor, :wid, :trace,
                        jsonb_build_object('target', cast(:wid as text), 'merged_into_id', cast(:wid as text)), :rule)"""
            ),
            {
                "lid": lid,
                "actor": actor_identity.user_id if actor_identity else None,
                "wid": winner_id,
                "trace": trace_id,
                "rule": rule_version,
            },
        )
    bump_question_corpus_revision(db)

    # 7. 若归档侧持有 AI 评估或教材关联而主记录缺失，按配置自动入队后台补跑
    backfilled_processing = False
    backfilled_textbook = False
    if auto_backfill_assessments and member_meta:
        w_meta = member_meta.get(winner_id) or {}
        loser_metas = [member_meta.get(lid) or {} for lid in loser_ids]
        loser_has_meta = any(m.get("ready") or m.get("knowledge") or m.get("difficulty") for m in loser_metas)
        winner_has_meta = bool(w_meta.get("ready") or (w_meta.get("knowledge") and w_meta.get("difficulty")))
        if loser_has_meta and not winner_has_meta:
            try:
                enqueued = qp_jobs.enqueue_sync(
                    db,
                    winner,
                    idempotency_key=f"dedup-enrich:{winner.id}:{winner.version}",
                    automatic=True,
                    mode="full",
                )
                backfilled_processing = enqueued is not None
            except BusinessError as exc:
                logger.info("skip auto processing backfill on %s: %s", winner.id, exc.message)

        loser_has_textbook = any(m.get("linked") for m in loser_metas)
        winner_has_textbook = bool(w_meta.get("linked"))
        if loser_has_textbook and not winner_has_textbook:
            try:
                tb_jobs.enqueue_on_publish_sync(db, winner)
                backfilled_textbook = True
            except BusinessError as exc:
                logger.info("skip auto textbook backfill on %s: %s", winner.id, exc.message)

    return {
        "winner_id": str(winner_id),
        "winner_number": winner.question_number,
        "archived_ids": [str(lid) for lid in loser_ids],
        "archived_count": len(loser_ids),
        "redirected_papers": int(papers_res.rowcount or 0),
        "redirected_sources": int(sources_res.rowcount or 0),
        "redirected_candidates": int(cands_res.rowcount or 0),
        "redirected_aliases": int(aliases_res.rowcount or 0),
        "visible_sources_preserved": len(visible_after),
        "backfilled_processing": backfilled_processing,
        "backfilled_textbook": backfilled_textbook,
    }
