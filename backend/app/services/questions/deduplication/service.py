"""正式题自动查重归并编排服务：配置管理、扫描预演、自动归并、巡检与冲突裁决。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import uuid

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import Identity
from app.clients.split_constants import CHAT_MODEL_ROLES
from app.models import ModelBinding, ModelBindingStatus, ModelProvider, Paper, PaperQuestion, Question
from app.models.question_dedup import (
    QuestionDedupCase,
    QuestionDedupConfig,
    QuestionDedupRun,
    QuestionDedupVerdict,
)
from app.schemas.question_dedup import (
    DedupCaseItemResponse,
    DedupCaseListResponse,
    DedupCaseMemberResponse,
    DedupConfigResponse,
    DedupConfigUpdateRequest,
    DedupModelOptionResponse,
    DedupOverviewResponse,
    DedupRunResponse,
    LlmDedupVerdictPayload,
    ResolveDedupCaseRequest,
)
from app.services.questions.deduplication.adjudicator import (
    adjudicate_cluster_async,
    count_today_llm_calls,
    resolve_adjudication_target,
    save_verdict,
)
from app.services.questions.deduplication.clustering import (
    CandidateCluster,
    discover_clusters,
)
from app.services.questions.deduplication.merger import (
    choose_authoritative_winner,
    merge_group_atomic,
)
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import new_trace_id

logger = logging.getLogger(__name__)
RUN_LEASE = timedelta(minutes=20)
RULE_VERSION_AUTO = "auto-dedup-engine-v1"
RULE_VERSION_HUMAN = "dedup-human-review-v1"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def get_or_create_config(db: Session) -> QuestionDedupConfig:
    cfg = db.get(QuestionDedupConfig, 1, populate_existing=True)
    if cfg is None:
        db.execute(
            pg_insert(QuestionDedupConfig).values(id=1).on_conflict_do_nothing(index_elements=["id"])
        )
        db.flush()
        cfg = db.get(QuestionDedupConfig, 1, populate_existing=True)
    assert cfg is not None
    return cfg


def _serialize_config(db: Session, cfg: QuestionDedupConfig) -> DedupConfigResponse:
    return DedupConfigResponse(
        patrol_enabled=cfg.patrol_enabled,
        llm_adjudication_enabled=cfg.llm_adjudication_enabled,
        allow_incomplete_answer_merge=cfg.allow_incomplete_answer_merge,
        auto_backfill_assessments=cfg.auto_backfill_assessments,
        model_binding_id=cfg.model_binding_id,
        daily_llm_limit=cfg.daily_llm_limit,
        batch_group_limit=cfg.batch_group_limit,
        today_llm_calls=count_today_llm_calls(db),
        last_patrol_at=cfg.last_patrol_at,
        updated_at=cfg.updated_at,
    )


def _serialize_run(run: QuestionDedupRun) -> DedupRunResponse:
    return DedupRunResponse(
        id=run.id,
        mode=run.mode,
        status=run.status,
        scanned_questions=run.scanned_questions,
        candidate_groups=run.candidate_groups,
        deterministic_merged_groups=run.deterministic_merged_groups,
        llm_adjudicated_groups=run.llm_adjudicated_groups,
        llm_merged_groups=run.llm_merged_groups,
        archived_questions=run.archived_questions,
        routed_to_review_groups=run.routed_to_review_groups,
        marked_distinct_groups=run.marked_distinct_groups,
        skipped_busy_groups=run.skipped_busy_groups,
        summary_json=run.summary_json or {},
        error_message=run.error_message,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


def list_available_models(db: Session) -> list[DedupModelOptionResponse]:
    rows = db.execute(
        select(ModelBinding, ModelProvider.display_name)
        .outerjoin(ModelProvider, ModelProvider.id == ModelBinding.provider_id)
        .where(
            ModelBinding.status == ModelBindingStatus.active,
            ModelBinding.is_enabled.is_(True),
            ModelBinding.purpose.in_(CHAT_MODEL_ROLES),
        )
        .order_by(ModelBinding.purpose, ModelBinding.model_name)
    ).all()
    return [
        DedupModelOptionResponse(
            id=binding.id,
            purpose=binding.purpose,
            model_name=binding.model_name,
            provider_name=provider_name,
        )
        for binding, provider_name in rows
    ]


def reconcile_runs_and_stale_cases(db: Session) -> dict[str, int]:
    """回收超时运行租约，并自动将成员已被外部合并/编辑的待裁决冲突单标记为 stale。"""
    now = _now()
    expired = db.scalars(
        select(QuestionDedupRun).where(
            QuestionDedupRun.status == "running",
            QuestionDedupRun.lease_expires_at.is_not(None),
            QuestionDedupRun.lease_expires_at < now,
        )
    ).all()
    for run in expired:
        run.status = "failed"
        run.error_message = "后台任务租约已超时，已自动释放状态"
        run.finished_at = now

    open_cases = db.scalars(
        select(QuestionDedupCase).where(QuestionDedupCase.status == "awaiting_review").limit(200)
    ).all()
    staled = 0
    for case in open_cases:
        try:
            mids = [uuid.UUID(str(x)) for x in (case.member_ids or [])]
        except ValueError:
            case.status = "stale"
            case.updated_at = now
            staled += 1
            continue
        active_cnt = int(
            db.scalar(
                select(func.count(Question.id)).where(
                    Question.id.in_(mids),
                    Question.merged_into_id.is_(None),
                    Question.quality_status == "active",
                )
            )
            or 0
        )
        if active_cnt < 2:
            case.status = "stale"
            case.updated_at = now
            staled += 1

    db.flush()
    return {"expired_runs": len(expired), "staled_cases": staled}


def get_overview(db: Session) -> DedupOverviewResponse:
    reconcile_runs_and_stale_cases(db)
    cfg = get_or_create_config(db)
    active_math = int(
        db.scalar(
            text(
                "select count(*) from questions where merged_into_id is null "
                "and quality_status='active' and subject in ('math','数学')"
            )
        )
        or 0
    )
    awaiting = int(
        db.scalar(select(func.count(QuestionDedupCase.id)).where(QuestionDedupCase.status == "awaiting_review")) or 0
    )
    resolved_merged = int(
        db.scalar(select(func.count(QuestionDedupCase.id)).where(QuestionDedupCase.status == "resolved_merged")) or 0
    )
    resolved_distinct = int(
        db.scalar(select(func.count(QuestionDedupCase.id)).where(QuestionDedupCase.status == "resolved_distinct")) or 0
    )
    cached_verdicts = int(db.scalar(select(func.count(QuestionDedupVerdict.id))) or 0)

    active_run = db.scalar(select(QuestionDedupRun).where(QuestionDedupRun.status == "running"))
    recent_runs = db.scalars(
        select(QuestionDedupRun).order_by(QuestionDedupRun.started_at.desc()).limit(10)
    ).all()

    return DedupOverviewResponse(
        active_math_questions=active_math,
        awaiting_review_cases=awaiting,
        resolved_merged_cases=resolved_merged,
        resolved_distinct_cases=resolved_distinct,
        cached_verdicts=cached_verdicts,
        config=_serialize_config(db, cfg),
        available_models=list_available_models(db),
        active_run=_serialize_run(active_run) if active_run else None,
        recent_runs=[_serialize_run(r) for r in recent_runs],
    )


def update_config(db: Session, body: DedupConfigUpdateRequest) -> DedupConfigResponse:
    """严格局部更新：仅修改显式传入字段，无关开关与配额保持原值。"""
    cfg = get_or_create_config(db)
    updates = body.model_dump(exclude_unset=True)
    if "model_binding_id" in updates and updates["model_binding_id"] is not None:
        binding = db.get(ModelBinding, updates["model_binding_id"], populate_existing=True)
        if (
            binding is None
            or not binding.is_enabled
            or binding.status != ModelBindingStatus.active
            or binding.purpose not in CHAT_MODEL_ROLES
        ):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "所选模型绑定不可用或不是已启用的对话模型")
    effective_llm = updates.get("llm_adjudication_enabled", cfg.llm_adjudication_enabled)
    effective_binding = updates.get("model_binding_id", cfg.model_binding_id)
    if effective_llm and effective_binding is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "启用 AI 语义等价裁决前必须先选择可用的模型绑定")

    for field, value in updates.items():
        setattr(cfg, field, value)
    cfg.updated_at = _now()
    db.flush()
    return _serialize_config(db, cfg)


def start_run(
    db: Session,
    *,
    mode: str,
    triggered_by: uuid.UUID | None,
) -> QuestionDedupRun:
    """登记单活运行记录；若已有任务运行中则抛 VERSION_CONFLICT。"""
    reconcile_runs_and_stale_cases(db)
    run = QuestionDedupRun(
        id=uuid.uuid4(),
        mode=mode,
        status="running",
        triggered_by=triggered_by,
        started_at=_now(),
        lease_expires_at=_now() + RUN_LEASE,
    )
    db.add(run)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        if "uq_question_dedup_runs_active" in str(exc):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "当前已有查重归并任务正在执行，请等待本轮结束") from exc
        raise
    return run


def _upsert_review_case(
    db: Session,
    cluster: CandidateCluster,
    *,
    conflict_type: str,
    ai_summary: str,
    evidence: dict,
    suggested_winner_id: uuid.UUID | None,
) -> bool:
    existing = db.scalar(
        select(QuestionDedupCase).where(QuestionDedupCase.group_input_hash == cluster.group_input_hash)
    )
    if existing is not None:
        return False
    case = QuestionDedupCase(
        id=uuid.uuid4(),
        cluster_key=cluster.cluster_key,
        group_input_hash=cluster.group_input_hash,
        status="awaiting_review",
        conflict_type=conflict_type,
        member_ids=[str(r["id"]) for r in cluster.rows],
        question_numbers=[int(r["question_number"]) for r in cluster.rows],
        suggested_winner_id=suggested_winner_id,
        ai_summary=ai_summary,
        evidence_json=evidence,
    )
    db.add(case)
    db.flush()
    return True


def execute_run(
    db: Session,
    *,
    run_id: uuid.UUID,
    gateway=None,
    target_question_ids: set[uuid.UUID] | None = None,
) -> QuestionDedupRun:
    """执行单轮查重预演/自动归并/巡检。网络调用不在写事务锁内发生。"""
    run = db.get(QuestionDedupRun, run_id, populate_existing=True)
    if run is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "查重任务记录不存在")

    trace_id = new_trace_id()
    is_write = run.mode in ("apply", "patrol")
    cfg = get_or_create_config(db)
    allow_incomplete = cfg.allow_incomplete_answer_merge
    auto_backfill = cfg.auto_backfill_assessments
    llm_enabled = cfg.llm_adjudication_enabled
    daily_limit = cfg.daily_llm_limit
    batch_limit = cfg.batch_group_limit
    binding_id = cfg.model_binding_id

    try:
        scanned, clusters = discover_clusters(
            db,
            allow_incomplete_answer_merge=allow_incomplete,
            target_question_ids=target_question_ids,
        )
        run.scanned_questions = scanned
        run.candidate_groups = len(clusters)

        hashes = [c.group_input_hash for c in clusters]
        cached_verdicts = {
            v.group_input_hash: v
            for v in db.scalars(
                select(QuestionDedupVerdict).where(QuestionDedupVerdict.group_input_hash.in_(hashes))
            ).all()
        } if hashes else {}

        today_calls = count_today_llm_calls(db)
        target = resolve_adjudication_target(db, binding_id) if llm_enabled else None

        det_groups = 0
        llm_adj_groups = 0
        llm_merged_groups = 0
        archived_total = 0
        routed_review = 0
        marked_distinct = 0
        skipped_busy = 0
        pending_llm_groups = 0
        redirected_totals = {"papers": 0, "sources": 0, "candidates": 0, "aliases": 0}
        samples: list[dict] = []
        processed_merges = 0
        db.commit()

        for cluster in clusters:
            if cluster.kind == "busy":
                skipped_busy += 1
                continue
            if cluster.kind in ("unsafe", "skipped_incomplete"):
                continue

            if cluster.kind == "multi_human_conflict":
                winner = choose_authoritative_winner(cluster.rows)
                _upsert_review_case(
                    db,
                    cluster,
                    conflict_type="multi_human_conflict",
                    ai_summary=cluster.reason or "多条记录含人工修订且答案不一致",
                    evidence={"source": "rule", "reason": cluster.reason},
                    suggested_winner_id=winner["id"],
                )
                routed_review += 1
                db.commit()
                continue

            if cluster.kind == "deterministic_auto_merge":
                winner = choose_authoritative_winner(cluster.rows)
                group_ids = [r["id"] for r in cluster.rows]
                if is_write and processed_merges < batch_limit:
                    try:
                        res = merge_group_atomic(
                            db,
                            group_ids=group_ids,
                            winner_id=winner["id"],
                            rule_version=RULE_VERSION_AUTO,
                            trace_id=trace_id,
                            auto_backfill_assessments=auto_backfill,
                            member_meta={r["id"]: r for r in cluster.rows},
                        )
                        db.commit()
                        det_groups += 1
                        processed_merges += 1
                        archived_total += res["archived_count"]
                        redirected_totals["papers"] += res["redirected_papers"]
                        redirected_totals["sources"] += res["redirected_sources"]
                        redirected_totals["candidates"] += res["redirected_candidates"]
                        redirected_totals["aliases"] += res["redirected_aliases"]
                        if len(samples) < 25:
                            samples.append(
                                {
                                    "kind": "deterministic_merged",
                                    "winner_number": res["winner_number"],
                                    "archived_count": res["archived_count"],
                                    "question_numbers": [r["question_number"] for r in cluster.rows],
                                }
                            )
                    except BusinessError as exc:
                        db.rollback()
                        logger.info("skip deterministic merge cluster %s: %s", cluster.cluster_key, exc.message)
                        skipped_busy += 1
                elif not is_write:
                    det_groups += 1
                    archived_total += len(cluster.rows) - 1
                    if len(samples) < 25:
                        samples.append(
                            {
                                "kind": "deterministic_ready",
                                "winner_number": winner["question_number"],
                                "archived_count": len(cluster.rows) - 1,
                                "question_numbers": [r["question_number"] for r in cluster.rows],
                            }
                        )
                continue

            # cluster.kind == "needs_adjudication"
            verdict = cached_verdicts.get(cluster.group_input_hash)
            if verdict is None:
                if target is not None and today_calls < daily_limit:
                    payload = asyncio.run(adjudicate_cluster_async(target, cluster, gateway=gateway))
                    verdict = save_verdict(
                        db,
                        cluster_key=cluster.cluster_key,
                        group_input_hash=cluster.group_input_hash,
                        member_ids=[str(r["id"]) for r in cluster.rows],
                        source="llm",
                        payload=payload,
                        model_name=target.model_name,
                    )
                    db.commit()
                    cached_verdicts[cluster.group_input_hash] = verdict
                    today_calls += 1
                    llm_adj_groups += 1
                else:
                    pending_llm_groups += 1
                    continue

            if verdict.final_decision == "distinct_variant":
                marked_distinct += 1
                continue

            if verdict.final_decision == "needs_human_review":
                winner = choose_authoritative_winner(
                    cluster.rows, preferred_question_id=verdict.preferred_question_id
                )
                ctype = (
                    "formula_conflict"
                    if verdict.formula_status == "extra_condition_or_conflict"
                    else ("answer_conflict" if verdict.answer_relation == "conflict_or_error" else (cluster.conflict_type or "stem_ambiguous"))
                )
                _upsert_review_case(
                    db,
                    cluster,
                    conflict_type=ctype,
                    ai_summary=verdict.reason,
                    evidence={
                        "source": verdict.source,
                        "model_name": verdict.model_name,
                        "stem_relation": verdict.stem_relation,
                        "formula_status": verdict.formula_status,
                        "answer_relation": verdict.answer_relation,
                        "reason": verdict.reason,
                    },
                    suggested_winner_id=winner["id"],
                )
                db.commit()
                routed_review += 1
                continue

            # verdict.final_decision == "auto_merge"
            winner = choose_authoritative_winner(
                cluster.rows, preferred_question_id=verdict.preferred_question_id
            )
            if is_write and processed_merges < batch_limit:
                try:
                    res = merge_group_atomic(
                        db,
                        group_ids=[r["id"] for r in cluster.rows],
                        winner_id=winner["id"],
                        rule_version=RULE_VERSION_AUTO,
                        trace_id=trace_id,
                        auto_backfill_assessments=auto_backfill,
                        member_meta={r["id"]: r for r in cluster.rows},
                    )
                    db.commit()
                    llm_merged_groups += 1
                    processed_merges += 1
                    archived_total += res["archived_count"]
                    redirected_totals["papers"] += res["redirected_papers"]
                    redirected_totals["sources"] += res["redirected_sources"]
                    redirected_totals["candidates"] += res["redirected_candidates"]
                    redirected_totals["aliases"] += res["redirected_aliases"]
                    if len(samples) < 25:
                        samples.append(
                            {
                                "kind": "llm_merged",
                                "winner_number": res["winner_number"],
                                "archived_count": res["archived_count"],
                                "question_numbers": [r["question_number"] for r in cluster.rows],
                                "reason": verdict.reason,
                            }
                        )
                except BusinessError as exc:
                    db.rollback()
                    logger.info("skip llm merge cluster %s: %s", cluster.cluster_key, exc.message)
                    skipped_busy += 1
            elif not is_write:
                llm_merged_groups += 1
                archived_total += len(cluster.rows) - 1
                if len(samples) < 25:
                    samples.append(
                        {
                            "kind": "llm_ready",
                            "winner_number": winner["question_number"],
                            "archived_count": len(cluster.rows) - 1,
                            "question_numbers": [r["question_number"] for r in cluster.rows],
                            "reason": verdict.reason,
                        }
                    )

        run = db.get(QuestionDedupRun, run_id, populate_existing=True)
        assert run is not None
        run.status = "succeeded"
        run.deterministic_merged_groups = det_groups
        run.llm_adjudicated_groups = llm_adj_groups
        run.llm_merged_groups = llm_merged_groups
        run.archived_questions = archived_total
        run.routed_to_review_groups = routed_review
        run.marked_distinct_groups = marked_distinct
        run.skipped_busy_groups = skipped_busy
        run.summary_json = {
            "trace_id": trace_id,
            "pending_llm_groups": pending_llm_groups,
            "redirected": redirected_totals,
            "samples": samples,
        }
        run.finished_at = _now()
        run.lease_expires_at = None
        if run.mode == "patrol":
            cfg = get_or_create_config(db)
            cfg.last_patrol_at = run.finished_at
        db.commit()
        return run
    except Exception as exc:
        db.rollback()
        logger.exception("question dedup run %s failed", run_id)
        run = db.get(QuestionDedupRun, run_id, populate_existing=True)
        if run is not None:
            run.status = "failed"
            run.error_message = f"{type(exc).__name__}: {str(exc)[:500]}"
            run.finished_at = _now()
            run.lease_expires_at = None
            db.commit()
        raise


def _achievement_labels(q: Question) -> list[str]:
    labels: list[str] = []
    prov = q.content_provenance if isinstance(q.content_provenance, dict) else {}
    if q.updated_by is not None or any(
        isinstance(v, dict) and v.get("source") == "human" for v in prov.values()
    ):
        labels.append("人工编辑")
    if q.knowledge_review_status in ("confirmed", "skipped") or q.difficulty_review_status in ("confirmed", "skipped"):
        labels.append("人工确认")
    if isinstance(prov.get("answer"), dict) and prov["answer"].get("source") == "original":
        labels.append("原卷答案")
    elif q.answer_text and q.answer_text.strip():
        labels.append("答案")
    if isinstance(prov.get("solution"), dict) and prov["solution"].get("source") == "original":
        labels.append("原卷解析")
    elif q.solution_text and q.solution_text.strip():
        labels.append("解析")
    if q.knowledge_applicability == "current" and q.current_knowledge_assessment_id is not None:
        labels.append("知识点")
    if q.difficulty_applicability == "current" and q.current_difficulty_assessment_id is not None:
        labels.append(f"难度({q.difficulty_label or '已评'})")
    if q.notes_text and q.notes_text.strip():
        labels.append("教学备注")
    return labels or ["基础题面"]


def list_cases(
    db: Session,
    *,
    status: str = "awaiting_review",
    conflict_type: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> DedupCaseListResponse:
    reconcile_runs_and_stale_cases(db)
    query = select(QuestionDedupCase)
    count_q = select(func.count(QuestionDedupCase.id))
    if status != "all":
        query = query.where(QuestionDedupCase.status == status)
        count_q = count_q.where(QuestionDedupCase.status == status)
    if conflict_type:
        query = query.where(QuestionDedupCase.conflict_type == conflict_type)
        count_q = count_q.where(QuestionDedupCase.conflict_type == conflict_type)

    total = int(db.scalar(count_q) or 0)
    cases = db.scalars(
        query.order_by(QuestionDedupCase.created_at.desc()).limit(limit).offset(offset)
    ).all()

    all_mids: list[uuid.UUID] = []
    for c in cases:
        for mid in c.member_ids or []:
            try:
                all_mids.append(uuid.UUID(str(mid)))
            except ValueError:
                continue
    q_map = (
        {
            q.id: q
            for q in db.scalars(
                select(Question)
                .where(Question.id.in_(all_mids))
                .execution_options(include_merged_questions=True, populate_existing=True)
            ).all()
        }
        if all_mids
        else {}
    )
    papers_by_q: dict[uuid.UUID, list[str]] = {}
    if all_mids:
        for qid, title in db.execute(
            select(PaperQuestion.question_id, Paper.paper_title)
            .join(Paper, Paper.id == PaperQuestion.paper_id)
            .where(PaperQuestion.question_id.in_(all_mids))
        ).all():
            papers_by_q.setdefault(qid, [])
            if title and title not in papers_by_q[qid]:
                papers_by_q[qid].append(title)

    items: list[DedupCaseItemResponse] = []
    for c in cases:
        members: list[DedupCaseMemberResponse] = []
        for mid in c.member_ids or []:
            try:
                uid = uuid.UUID(str(mid))
            except ValueError:
                continue
            q = q_map.get(uid)
            if q is None:
                continue
            members.append(
                DedupCaseMemberResponse(
                    id=q.id,
                    question_number=q.question_number,
                    version=q.version,
                    question_type=getattr(q.question_type, "value", str(q.question_type)),
                    stage=q.stage,
                    grade=q.grade,
                    stem_text=q.stem_text or "",
                    options_json=q.options_json,
                    answer_text=q.answer_text,
                    solution_text=q.solution_text,
                    notes_text=q.notes_text,
                    formulas=q.formulas,
                    content_provenance=q.content_provenance,
                    paper_titles=papers_by_q.get(q.id, []),
                    achievements=_achievement_labels(q),
                    merged_into_id=q.merged_into_id,
                )
            )
        members.sort(key=lambda m: m.question_number)
        items.append(
            DedupCaseItemResponse(
                id=c.id,
                cluster_key=c.cluster_key,
                status=c.status,
                conflict_type=c.conflict_type,
                question_numbers=list(c.question_numbers or []),
                suggested_winner_id=c.suggested_winner_id,
                ai_summary=c.ai_summary,
                evidence_json=c.evidence_json or {},
                resolved_winner_id=c.resolved_winner_id,
                resolution_note=c.resolution_note,
                resolved_at=c.resolved_at,
                created_at=c.created_at,
                members=members,
            )
        )
    return DedupCaseListResponse(total=total, items=items)


def resolve_case(
    db: Session,
    *,
    case_id: uuid.UUID,
    body: ResolveDedupCaseRequest,
    identity: Identity,
) -> dict:
    case = db.scalar(select(QuestionDedupCase).where(QuestionDedupCase.id == case_id).with_for_update())
    if case is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "冲突裁决记录不存在")
    if case.status != "awaiting_review":
        raise BusinessError(ErrorCode.VERSION_CONFLICT, f"该冲突单当前状态为 {case.status}，不可重复裁决")

    member_uuids = [uuid.UUID(str(x)) for x in (case.member_ids or [])]
    now = _now()

    if body.action == "mark_distinct":
        payload = LlmDedupVerdictPayload(
            stem_relation="variant",
            formula_status="compatible",
            answer_relation="no_dual_answers",
            final_decision="distinct_variant",
            preferred_question_id=None,
            reason=(body.resolution_note or "管理员在冲突裁决台判定为不同题或变式，永久跳过").strip(),
        )
        # 人工判异覆盖同 hash 的旧 LLM 裁决，确保后台巡检永久不再提示
        existing_v = db.scalar(
            select(QuestionDedupVerdict).where(QuestionDedupVerdict.group_input_hash == case.group_input_hash)
        )
        if existing_v is not None:
            existing_v.source = "human"
            existing_v.stem_relation = payload.stem_relation
            existing_v.final_decision = "distinct_variant"
            existing_v.reason = payload.reason
        else:
            save_verdict(
                db,
                cluster_key=case.cluster_key,
                group_input_hash=case.group_input_hash,
                member_ids=[str(u) for u in member_uuids],
                source="human",
                payload=payload,
                model_name=None,
            )
        case.status = "resolved_distinct"
        case.resolved_by = identity.user_id
        case.resolution_note = body.resolution_note
        case.resolved_at = now
        case.updated_at = now
        db.flush()
        return {"case_id": str(case.id), "status": case.status}

    # body.action == "merge"
    if body.winner_question_id is None or body.winner_question_id not in member_uuids:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "合并裁决必须指定组内的保留主记录")

    cfg = get_or_create_config(db)
    inline_edits = {}
    if body.answer_text is not None:
        inline_edits["answer_text"] = body.answer_text
    if body.solution_text is not None:
        inline_edits["solution_text"] = body.solution_text
    if body.notes_text is not None:
        inline_edits["notes_text"] = body.notes_text

    res = merge_group_atomic(
        db,
        group_ids=member_uuids,
        winner_id=body.winner_question_id,
        rule_version=RULE_VERSION_HUMAN,
        trace_id=new_trace_id(),
        auto_backfill_assessments=cfg.auto_backfill_assessments,
        inline_edits=inline_edits or None,
        actor_identity=identity,
    )
    case.status = "resolved_merged"
    case.resolved_winner_id = body.winner_question_id
    case.resolved_by = identity.user_id
    case.resolution_note = body.resolution_note
    case.resolved_at = now
    case.updated_at = now
    db.flush()
    return {"case_id": str(case.id), "status": case.status, "merge": res}
