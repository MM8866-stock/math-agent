"""组卷网「先导原题 → 后台按日配额自动慢补解析」核心服务。

遵循全局单并发、防风控熔断优先、原题零改动保护与单题独立 AI 审核：
- 仅在总开关开启且熔断器关闭/冷却到期、距上次拉取超出安全间隔且当日配额未用尽时执行；
- 优先补全风控受损或解析版空解析候选题（含误通过空题），其次补全学生版纯原题；
- 补解析全程严禁改写已有题干、选项、题型及非解析配图。
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import logging
from pathlib import Path
import random
from tempfile import TemporaryDirectory
from typing import Any
import uuid
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import and_, case, delete, exists, func, literal, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.clients.split_constants import VISION_PURPOSE
from app.models import (
    CandidateStatus,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionSolutionSource,
    ZjwSolutionBackfillConfig,
    ZjwSolutionBackfillRun,
)
from app.pipeline.mineru_client import MinerUClient, MinerUError
from app.services.imports.ai_review import review_backfilled_candidate
from app.services.imports.ai_review_config import ZJW_SOLUTION_LOCATOR
from app.services.imports.ai_review_contract import canonical_hash
from app.services.imports.artifacts import find_artifact, get_or_create_artifact
from app.services.imports.limits import MAX_ASSET_BYTES, MAX_QUESTION_IMAGE_BYTES
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION, load_frozen_model, resolve_binding_sync
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.questions.content_provenance import candidate_content_provenance, field_content_hash
from app.services.questions.embeddings import mark_embedding_content_changed
from app.services.questions.figure_duplicates import effective_figures
from app.services.questions.figure_references import (
    replace_question_figure_references_sync,
    validate_question_figures_sync,
)
from app.services.questions.figure_roles import figures_with_source_roles
from app.services.questions.option_figures import require_option_figure_binding
from app.services.questions.publishing import options_for_question
from app.services.questions.solution_figures import (
    crop_solution_part,
    persist_solution_crop,
)
from app.services.questions.source_review import (
    SUPERSEDED_SOURCE_ORDER_BASE,
    approval_blockers,
    content_hash_of,
)
from app.services.questions.visual_reparse import validate_math_structure
from app.services.settings.model_providers import get_model_http_gateway
from app.services.settings.usage_accounting import ModelCallContext
from app.services.subjects import is_english_subject
from app.services.zjw import source_gate
from app.services.zjw.cookie_session import get_cookie_session
from app.services.zjw.question_cookie import (
    PAGE_HOST,
    ZjwCookieError,
    configured_cookie_owner,
    load_cookie_jar,
)
from app.services.zjw.question_fetch import QuestionFetcher, ZjwQuestionFetchError
from app.services.zjw.question_llm import (
    StoredUpload,
    _ensure_not_restricted,
    _persist_png,
    _questions as parse_paper_html_questions,
    _read_verified_html_bytes,
    _set_source_html_pointer,
    _source_html_pointer,
    _source_html_version,
    _unlink_upload_names,
    normalize_png,
    read_zjw_part_bytes,
    store_binary_asset,
    zjw_bundle_hash,
)
from app.services.zjw.question_response import parse_question_response
from app.services.zjw.restrictions import KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256
from app.services.zjw.solution_figure_detection import (
    SOLUTION_FIGURE_FIELD,
    SOLUTION_FIGURE_REVIEW_REASON,
    ZJW_SOLUTION_CROP,
    uncertain_solution_figures,
    validate_solution_figure_detection,
)
from app.services.zjw.solution_mineru import SolutionPage, parse_batch, write_batch
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import get_trace_id, new_trace_id

logger = logging.getLogger(__name__)

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_LEASE_MINUTES = 5
_DEAD_LETTER_FAILED_LIMIT = 3
_DETAIL_URL_NOT_FOUND = "DETAIL_URL_NOT_FOUND"
_RECENT_RUNS_LIMIT = 20
_CONFIG_FIELDS = frozenset({
    "enabled",
    "daily_limit",
    "min_interval_seconds",
    "max_interval_seconds",
    "cooldown_hours",
})
_STALE_PROBLEM_CODES = frozenset({
    "zjw_answer_rate_limited",
    "missing_annotated_solution",
    "missing_answer",
    "missing_solution",
    SOLUTION_FIGURE_REVIEW_REASON,
})
_BACKFILL_VISION_PROMPT = """你是严谨的数学题目答案与解析原图转写助手。你将收到一道题的已知题干上下文（仅供参考，禁止改写原题）以及一张组卷网答案解析原图。
请严格遵循以下规则：
1. 若答案解析图片内容仅显示“访问过于频繁”“请稍后再试”等限流提示，必须返回：
   {"source_blocked":"rate_limited","answer":null,"analysis":"","solution":"","key_point":"","notes_text":"","solution_figure_detection":{"status":"none","regions":[]}}
2. 若答案解析图片内容显示“请先登录”“验证码”“权限不足”等受限提示，必须返回：
   {"source_blocked":"auth_required","answer":null,"analysis":"","solution":"","key_point":"","notes_text":"","solution_figure_detection":{"status":"none","regions":[]}}
3. 若图片为正常答案解析，source_blocked 必须为 null，并按原图实际栏目严格分栏转写（公式统一使用 $...$，不能解题或编造图片中不存在的步骤）：
   - answer: 【答案】栏完整答案原文；若原图无单独答案或仅在详解结尾给出且无法明确区分时才填空或如实提取，不要简单写“见解析”；
   - analysis: 【分析】栏思路分析文本，原图无此栏则填空字符串 ""；
   - solution: 【详解】或【解析】栏详细解答过程，不要把【分析】【点睛】【备注】内容混入 solution；原图无详解则填空字符串 ""；
   - key_point: 【点睛】栏方法总结文本，原图无此栏则填空字符串 ""；
   - notes_text: 独立备注/讲评/标注文本，无则填空字符串 ""；
   - solution_figure_detection: 判断答案解析原图中是否包含几何图形、函数图像、坐标系、统计图、示意图等需要裁切的解析配图：
     - 有独立配图时 status="found"，regions 为归一化坐标列表 [{"source_part_id":"answer","rect":[x0,y0,x1,y1]}]（0<=x0<x1<=1，0<=y0<y1<=1）；
     - 确无独立配图时 status="none"，regions=[]；
     - 无法确认时 status="uncertain"，regions=[]。
只返回严格 JSON 对象，不要代码围栏或额外说明。"""


def _clean_text(value: object, field: str, *, allow_none: bool = False) -> str | None:
    if value is None:
        return None if allow_none else ""
    if not isinstance(value, str):
        raise ImportStageError("QUESTION_EXTRACT_INVALID", f"{field} 必须是字符串", retryable=True)
    if any(ord(ch) < 32 and ch not in "\n\t\r" for ch in value):
        raise ImportStageError("QUESTION_EXTRACT_INVALID", f"{field} 包含非法控制字符", retryable=True)
    stripped = value.strip()
    if not stripped:
        return None if allow_none else ""
    return stripped


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def current_quota_date(now: datetime | None = None) -> date:
    """返回北京时间当前自然日，用作单日补解析配额口径。"""
    ts = now or _utcnow()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(_SHANGHAI_TZ).date()


def _run_async_blocking(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    raise RuntimeError("zjw_solution_backfill cannot run blocking async inside an active event loop")


def get_backfill_config(db: Session, *, for_update: bool = False) -> ZjwSolutionBackfillConfig:
    """获取全局唯一的慢补解析配置行，缺失时幂等初始化为安全默认关闭状态。"""
    stmt = select(ZjwSolutionBackfillConfig).where(ZjwSolutionBackfillConfig.id == 1)
    if for_update:
        stmt = stmt.with_for_update()
    cfg = db.scalar(stmt)
    if cfg is not None:
        return cfg
    try:
        with db.begin_nested():
            created = ZjwSolutionBackfillConfig(id=1, enabled=False)
            db.add(created)
            db.flush()
    except IntegrityError:
        pass
    cfg = db.scalar(stmt)
    assert cfg is not None
    return cfg


def update_backfill_config(db: Session, patch: dict[str, Any]) -> ZjwSolutionBackfillConfig:
    """按显式提交字段局部更新慢补配置，绝不覆盖未提供的字段或熔断状态。"""
    unknown = set(patch) - _CONFIG_FIELDS
    if unknown:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, f"不支持的配置字段：{', '.join(sorted(unknown))}")
    cfg = get_backfill_config(db, for_update=True)
    new_daily = patch["daily_limit"] if "daily_limit" in patch else cfg.daily_limit
    new_min = patch["min_interval_seconds"] if "min_interval_seconds" in patch else cfg.min_interval_seconds
    new_max = patch["max_interval_seconds"] if "max_interval_seconds" in patch else cfg.max_interval_seconds
    new_cooldown = patch["cooldown_hours"] if "cooldown_hours" in patch else cfg.cooldown_hours

    if not 1 <= int(new_daily) <= 1000:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "每日补解析上限必须在 1 到 1000 之间")
    if not 5 <= int(new_min) <= 600:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "最小请求间隔必须在 5 到 600 秒之间")
    if not int(new_min) <= int(new_max) <= 900:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "最大请求间隔必须不小于最小间隔且不超过 900 秒")
    if not 1 <= int(new_cooldown) <= 72:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "风控冷却时间必须在 1 到 72 小时之间")

    if "enabled" in patch:
        cfg.enabled = bool(patch["enabled"])
    if "daily_limit" in patch:
        cfg.daily_limit = int(new_daily)
    if "min_interval_seconds" in patch:
        cfg.min_interval_seconds = int(new_min)
    if "max_interval_seconds" in patch:
        cfg.max_interval_seconds = int(new_max)
    if "cooldown_hours" in patch:
        cfg.cooldown_hours = int(new_cooldown)
    cfg.updated_at = _utcnow()
    db.flush()
    return cfg


def reset_backfill_circuit(db: Session) -> ZjwSolutionBackfillConfig:
    """手动关闭熔断器，允许下一次调度或试跑再次探测组卷网解析接口。"""
    cfg = get_backfill_config(db, for_update=True)
    cfg.circuit_state = "closed"
    cfg.circuit_opened_at = None
    cfg.circuit_until = None
    cfg.circuit_reason = None
    cfg.updated_at = _utcnow()
    db.flush()
    return cfg


def _empty_solution_clause():
    empty_json_array = text("'[]'::jsonb")
    no_solution_figure = ~func.coalesce(QuestionCandidate.figures, empty_json_array).contains([{"role": "solution"}])
    return and_(
        or_(QuestionCandidate.answer_text.is_(None), func.btrim(QuestionCandidate.answer_text) == ""),
        or_(QuestionCandidate.analysis_text.is_(None), func.btrim(QuestionCandidate.analysis_text) == ""),
        or_(QuestionCandidate.solution_text.is_(None), func.btrim(QuestionCandidate.solution_text) == ""),
        or_(QuestionCandidate.key_point_text.is_(None), func.btrim(QuestionCandidate.key_point_text) == ""),
        no_solution_figure,
    )


def _rate_limited_candidate_clause():
    materials_sol = QuestionCandidate.split_evidence["materials"]["solution_image_sha256"].astext.in_(
        tuple(KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256),
    )
    materials_imgs = or_(
        *[
            QuestionCandidate.split_evidence["materials"]["image_sha256"].contains([sha])
            for sha in sorted(KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256)
        ]
    )
    # 缺省 materials/solution_image_sha256/image_sha256 时 SQL 比较返回 NULL；统一收敛为布尔值，
    # 避免后续 ~is_rate_or_ann 在三值逻辑下变成 NULL 误丢学生版待补题。
    return func.coalesce(or_(materials_sol, materials_imgs), False)


def _annotated_empty_clause():
    return and_(
        func.coalesce(QuestionCandidate.split_evidence["answer_state"].astext == "selected", False),
        _empty_solution_clause(),
    )


def _student_empty_clause():
    return and_(
        or_(
            QuestionCandidate.split_evidence["answer_state"].astext.in_(("not_selected", "source_absent")),
            QuestionCandidate.split_evidence["answer_state"].is_(None),
        ),
        _empty_solution_clause(),
    )


def _candidate_ineligible_runs_clause():
    running_exists = exists(
        select(literal(1)).where(
            ZjwSolutionBackfillRun.candidate_id == QuestionCandidate.id,
            ZjwSolutionBackfillRun.status == "running",
        )
    )
    detail_missing_exists = exists(
        select(literal(1)).where(
            ZjwSolutionBackfillRun.candidate_id == QuestionCandidate.id,
            ZjwSolutionBackfillRun.status == "skipped",
            ZjwSolutionBackfillRun.error_code == _DETAIL_URL_NOT_FOUND,
        )
    )
    failed_count = (
        select(func.count())
        .select_from(ZjwSolutionBackfillRun)
        .where(
            ZjwSolutionBackfillRun.candidate_id == QuestionCandidate.id,
            ZjwSolutionBackfillRun.status == "failed",
        )
        .scalar_subquery()
    )
    return or_(running_exists, detail_missing_exists, failed_count >= _DEAD_LETTER_FAILED_LIMIT)


def _eligible_backlog_where():
    # 原地慢补会改写题面及清空有效结果，不能让某一卷的候选覆盖所有共享题次。
    archived = Question.__table__.alias("archived_source")
    shared = QuestionCandidate.id.in_(select(PaperQuestion.candidate_id).join(
        archived, archived.c.merged_into_id == PaperQuestion.question_id,
    ).where(PaperQuestion.candidate_id.is_not(None)))
    rate_or_annotated = or_(_rate_limited_candidate_clause(), _annotated_empty_clause())
    student_empty = _student_empty_clause()
    return and_(
        ~shared,
        Paper.source_provider == "zjw",
        ImportJob.status == ImportJobStatus.succeeded,
        QuestionCandidate.status.notin_(
            (CandidateStatus.rejected, CandidateStatus.duplicate, CandidateStatus.superseded),
        ),
        QuestionCandidate.source_order > 0,
        QuestionCandidate.source_order < SUPERSEDED_SOURCE_ORDER_BASE,
        QuestionCandidate.split_evidence["source_type"].astext == "zjw_question",
        or_(rate_or_annotated, student_empty),
        ~_candidate_ineligible_runs_clause(),
    )


def find_next_backfill_candidate(db: Session) -> tuple[QuestionCandidate, ImportJob, Paper] | None:
    """按风控受损/空解析版优先、其次学生版的顺序选取下一道待补解析候选题。"""
    priority_expr = case((or_(_rate_limited_candidate_clause(), _annotated_empty_clause()), 0), else_=1)
    stmt = (
        select(QuestionCandidate, ImportJob, Paper)
        .join(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .where(_eligible_backlog_where())
        .order_by(
            priority_expr.asc(),
            ImportJob.created_at.asc(),
            QuestionCandidate.source_order.asc(),
            QuestionCandidate.id.asc(),
        )
        .limit(1)
    )
    row = db.execute(stmt).first()
    if row is None:
        return None
    return row[0], row[1], row[2]


def count_backfill_backlog(db: Session) -> dict[str, int]:
    """统计待补解析总量及按类型拆分的待补题数。"""
    is_rate_or_ann = func.coalesce(
        or_(_rate_limited_candidate_clause(), _annotated_empty_clause()),
        False,
    )
    stmt = (
        select(
            func.count(QuestionCandidate.id).label("total_questions"),
            func.count(func.distinct(Paper.id)).label("total_papers"),
            func.count(QuestionCandidate.id).filter(is_rate_or_ann).label("rate_limited_questions"),
            func.count(QuestionCandidate.id).filter(~is_rate_or_ann).label("student_questions"),
        )
        .select_from(QuestionCandidate)
        .join(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .where(_eligible_backlog_where())
    )
    row = db.execute(stmt).one()
    return {
        "total_questions": int(row.total_questions or 0),
        "total_papers": int(row.total_papers or 0),
        "rate_limited_questions": int(row.rate_limited_questions or 0),
        "student_questions": int(row.student_questions or 0),
    }


def _today_quota_stats(db: Session, quota_date: date) -> dict[str, int]:
    stmt = select(
        func.count(ZjwSolutionBackfillRun.id)
        .filter(
            ZjwSolutionBackfillRun.counted_against_quota.is_(True),
            ZjwSolutionBackfillRun.status != "skipped",
        )
        .label("used"),
        func.count(ZjwSolutionBackfillRun.id)
        .filter(ZjwSolutionBackfillRun.status == "succeeded")
        .label("succeeded"),
        func.count(ZjwSolutionBackfillRun.id)
        .filter(ZjwSolutionBackfillRun.status.in_(("failed", "rate_limited", "auth_required")))
        .label("failed"),
    ).where(ZjwSolutionBackfillRun.quota_date == quota_date)
    row = db.execute(stmt).one()
    return {
        "used": int(row.used or 0),
        "succeeded": int(row.succeeded or 0),
        "failed": int(row.failed or 0),
    }


def get_backfill_status(db: Session) -> dict[str, Any]:
    """汇总慢补解析开关、配额、熔断状态、待补统计与最近执行流水。"""
    cfg = get_backfill_config(db)
    today = current_quota_date()
    quota = _today_quota_stats(db, today)
    backlog = count_backfill_backlog(db)
    recent_rows = db.execute(
        select(ZjwSolutionBackfillRun, QuestionCandidate.question_no, Paper.paper_title)
        .join(QuestionCandidate, QuestionCandidate.id == ZjwSolutionBackfillRun.candidate_id)
        .join(ImportJob, ImportJob.id == ZjwSolutionBackfillRun.import_job_id)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .order_by(ZjwSolutionBackfillRun.started_at.desc())
        .limit(_RECENT_RUNS_LIMIT)
    ).all()
    recent_runs = [
        {
            "id": str(run.id),
            "candidate_id": str(run.candidate_id),
            "import_job_id": str(run.import_job_id),
            "paper_title": paper_title,
            "question_no": question_no,
            "question_key": run.question_key,
            "status": run.status,
            "error_code": run.error_code,
            "error_message": run.error_message,
            "counted_against_quota": run.counted_against_quota,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        }
        for run, question_no, paper_title in recent_rows
    ]
    return {
        "enabled": cfg.enabled,
        "daily_limit": cfg.daily_limit,
        "min_interval_seconds": cfg.min_interval_seconds,
        "max_interval_seconds": cfg.max_interval_seconds,
        "cooldown_hours": cfg.cooldown_hours,
        "circuit_state": cfg.circuit_state,
        "circuit_opened_at": cfg.circuit_opened_at.isoformat() if cfg.circuit_opened_at else None,
        "circuit_until": cfg.circuit_until.isoformat() if cfg.circuit_until else None,
        "circuit_reason": cfg.circuit_reason,
        "last_fetch_at": cfg.last_fetch_at.isoformat() if cfg.last_fetch_at else None,
        "updated_at": cfg.updated_at.isoformat() if cfg.updated_at else None,
        "today_quota_date": today.isoformat(),
        "today_used": quota["used"],
        "today_succeeded": quota["succeeded"],
        "today_failed": quota["failed"],
        "backlog": backlog,
        "recent_runs": recent_runs,
    }


def _reclaim_expired_running_runs(db: Session, now: datetime) -> None:
    expired = db.scalars(
        select(ZjwSolutionBackfillRun)
        .where(
            ZjwSolutionBackfillRun.status == "running",
            or_(
                ZjwSolutionBackfillRun.lease_expires_at.is_(None),
                ZjwSolutionBackfillRun.lease_expires_at < now,
            ),
        )
        .with_for_update()
    ).all()
    for row in expired:
        row.status = "failed"
        row.error_code = "BACKFILL_LEASE_EXPIRED"
        row.error_message = "上次补解析执行超时中断，已自动回收租约"
        row.finished_at = now
    if expired:
        db.flush()


def _open_circuit(cfg: ZjwSolutionBackfillConfig, *, state: str, reason: str, now: datetime) -> None:
    cfg.circuit_state = state
    cfg.circuit_opened_at = now
    cfg.circuit_reason = reason
    cfg.circuit_until = (
        now + timedelta(hours=int(cfg.cooldown_hours))
        if state == "open_rate_limited"
        else None
    )
    cfg.updated_at = now


def _load_or_fetch_paper_html(
    db: Session,
    job: ImportJob,
    *,
    fetcher: QuestionFetcher,
) -> str | None:
    """优先离线读取已保存的 zjw_source_html；历史缺失时仅对公开试卷页拉取并缓存一次。"""
    candidate_artifacts: list[ProcessingArtifact] = []
    pointer_id = _source_html_pointer(job)
    if pointer_id is not None:
        pointed = db.get(ProcessingArtifact, pointer_id)
        if pointed is not None and pointed.import_job_id == job.id and pointed.artifact_type == "zjw_source_html":
            candidate_artifacts.append(pointed)
    others = db.scalars(
        select(ProcessingArtifact)
        .where(
            ProcessingArtifact.import_job_id == job.id,
            ProcessingArtifact.artifact_type == "zjw_source_html",
        )
        .order_by(ProcessingArtifact.created_at.desc())
    ).all()
    for art in others:
        if all(existing.id != art.id for existing in candidate_artifacts):
            candidate_artifacts.append(art)

    for artifact in candidate_artifacts:
        metadata = artifact.artifact_metadata or {}
        content_sha = metadata.get("content_sha256") or artifact.checksum
        if isinstance(content_sha, str) and content_sha:
            raw = _read_verified_html_bytes(db, artifact, content_sha)
            if raw is not None:
                return raw.decode("utf-8", errors="replace")

    source_url = getattr(job, "source_url", None)
    if not isinstance(source_url, str) or not source_url.strip():
        return None
    html = fetcher.fetch_html(source_url, None)
    _ensure_not_restricted(html)
    raw = html.encode("utf-8")
    content_sha = hashlib.sha256(raw).hexdigest()
    url_sha = hashlib.sha256(source_url.encode("utf-8")).hexdigest()
    version = _source_html_version(source_url, content_sha)
    edition = (job.stage_inputs or {}).get("source_edition") or "student"
    existing = find_artifact(db, job.id, "zjw_source_html", version)
    if existing is None:
        stored = store_binary_asset(
            raw,
            suffix=".html",
            filename=f"{version}.html",
            mime_type="text/html; charset=utf-8",
            max_bytes=MAX_ASSET_BYTES * 8,
        )
        file_rec = File(
            storage_key=stored.storage_key,
            original_filename=stored.original_filename,
            mime_type="text/html; charset=utf-8",
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            file_type="source_html",
        )
        db.add(file_rec)
        db.flush()
        artifact = get_or_create_artifact(
            db,
            job.id,
            "zjw_source_html",
            version,
            file_id=file_rec.id,
            stage=ImportJobStage.extracting_questions,
            checksum=stored.sha256,
            artifact_metadata={
                "source_url_sha256": url_sha,
                "source_edition": edition,
                "content_sha256": content_sha,
            },
        )
    else:
        artifact = existing
    _set_source_html_pointer(job, artifact.id)
    db.flush()
    return html


def _resolve_question_detail_url(
    db: Session,
    job: ImportJob,
    candidate: QuestionCandidate,
    *,
    fetcher: QuestionFetcher,
) -> str | None:
    html = _load_or_fetch_paper_html(db, job, fetcher=fetcher)
    if not html or not isinstance(job.source_url, str):
        return None
    try:
        parsed_questions = parse_paper_html_questions(html, job.source_url)
    except ImportStageError:
        return None
    qkey = (candidate.split_evidence or {}).get("question_key")
    for item in parsed_questions:
        if (qkey and item.get("question_key") == qkey) or item.get("source_order") == candidate.source_order:
            detail = item.get("detail_url")
            return detail if isinstance(detail, str) and detail.strip() else None
    return None


def _cookie_header_for_backfill(db: Session, job: ImportJob) -> str | None:
    owner = configured_cookie_owner()
    if owner is None and job.batch_id is not None:
        batch = db.get(ImportBatch, job.batch_id)
        owner = getattr(batch, "created_by", None)
    if owner is None:
        owner = getattr(job, "detached_batch_creator_id", None)
    session_view = get_cookie_session(owner)
    if session_view.status in {"unconfigured", "expired", "invalid"}:
        raise ZjwQuestionFetchError("source_restricted", request_kind="session")
    try:
        jar = load_cookie_jar(owner)
    except ZjwCookieError as exc:
        raise ZjwQuestionFetchError("source_restricted", request_kind="session") from exc
    header = jar.header_for(PAGE_HOST)
    if not header:
        raise ZjwQuestionFetchError("source_restricted", request_kind="session")
    return header


def _extract_solution_fields(
    db: Session,
    job: ImportJob,
    candidate: QuestionCandidate,
    answer_png: bytes,
    *,
    gateway=None,
) -> dict[str, Any]:
    binding, reason = resolve_binding_sync(db, VISION_PURPOSE, images=True)
    if binding is None:
        raise ImportStageError("RECOGNITION_MODEL_UNAVAILABLE", reason or "视觉提取模型不可用", retryable=True)
    model = load_frozen_model(db, binding, purpose=VISION_PURPOSE, images=True)
    bundle = {"parts": [{"part_id": "answer", "role": "answer_solution"}]}
    context_payload = {
        "question_key": (candidate.split_evidence or {}).get("question_key") or f"q{candidate.source_order:04d}",
        "question_no": candidate.question_no,
        "stem_text": candidate.stem_text,
        "options_json": candidate.options_json,
    }
    user_text = _BACKFILL_VISION_PROMPT + "\n\n已知原题上下文（仅供参考）：\n" + json.dumps(
        context_payload, ensure_ascii=False, separators=(",", ":"),
    )
    b64_img = base64.b64encode(answer_png).decode("ascii")
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": user_text},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_img}"}},
        ],
    }]
    active_gateway = gateway or get_model_http_gateway()
    call_kwargs = {
        "api_url": model.api_url,
        "api_key": model.api_key,
        "model": model.model_name,
        "messages": messages,
        "temperature": 0,
        "top_p": 1,
        "max_output_tokens": model.max_output_tokens,
        "response_format": "json_object",
        "api_path": model.api_path,
        "timeout_seconds": max(120.0, float(model.timeout_seconds)),
        "api_style": model.api_style,
        "custom_headers": model.custom_headers,
        **({"thinking_level": model.thinking_level} if getattr(model, "thinking_level", None) else {}),
        "context": ModelCallContext(
            role=VISION_PURPOSE,
            purpose=VISION_PURPOSE,
            provider_id=model.provider_id,
            binding_id=model.binding_id,
            revision_id=model.revision_id,
            task_id=job.id,
        ),
    }
    try:
        payload = _run_async_blocking(active_gateway.chat(**call_kwargs))
    except (httpx.HTTPError, TimeoutError, OSError) as exc:
        raise ImportStageError("BACKFILL_VISION_FAILED", f"解析识别请求失败：{type(exc).__name__}", retryable=True) from exc

    parsed = parse_question_response(payload)
    source_blocked = parsed.get("source_blocked")
    if source_blocked in {"rate_limited", "auth_required"}:
        return {"source_blocked": source_blocked}

    answer = _clean_text(parsed.get("answer"), "answer", allow_none=True)
    analysis = _clean_text(parsed.get("analysis"), "analysis") or ""
    solution = _clean_text(parsed.get("solution"), "solution") or ""
    key_point = _clean_text(parsed.get("key_point"), "key_point") or ""
    notes_text = _clean_text(parsed.get("notes_text"), "notes_text") or ""
    for text_val in (answer, analysis, solution, key_point, notes_text):
        if text_val:
            validate_math_structure(text_val)
    raw_detection = parsed.get(SOLUTION_FIGURE_FIELD)
    detection = validate_solution_figure_detection(bundle, raw_detection)
    return {
        "source_blocked": None,
        "answer_text": answer,
        "analysis_text": analysis or None,
        "solution_text": solution or None,
        "key_point_text": key_point or None,
        "notes_text": notes_text or None,
        "solution_figure_detection": detection,
    }


def _locate_solution_figures_for_backfill(
    page: SolutionPage,
    answer_png: bytes,
    vision_detection: dict,
    *,
    mineru_locator: Callable[[SolutionPage, bytes], dict] | None = None,
) -> dict:
    bundle = {"parts": [{"part_id": "answer", "role": "answer_solution"}]}
    if mineru_locator is not None:
        raw = mineru_locator(page, answer_png)
        return validate_solution_figure_detection(bundle, raw)

    client = MinerUClient(model_version="vlm", request_attempts=1)
    try:
        client._require_configured()
    except MinerUError:
        return validate_solution_figure_detection(bundle, vision_detection)

    try:
        with TemporaryDirectory(prefix="zjw-backfill-mineru-") as tmpdir:
            pdf_path = Path(tmpdir) / "solution.pdf"
            write_batch((page,), lambda _p: answer_png, pdf_path)
            batch_id = _run_async_blocking(client.submit_file(pdf_path))
            result = _run_async_blocking(client.poll_result(batch_id, Path(tmpdir) / "result"))
            detections = parse_batch((page,), result)
            return detections.get(page.question_key) or uncertain_solution_figures("missing_detection")
    except Exception:
        logger.warning("ZJW backfill MinerU locator fallback to vision detection for %s", page.question_key)
        if vision_detection.get("status") == "found":
            return validate_solution_figure_detection(bundle, vision_detection)
        return uncertain_solution_figures("mineru_unavailable")


def _build_updated_bundle(
    job: ImportJob,
    candidate: QuestionCandidate,
    question_key: str,
    answer_artifact: ProcessingArtifact,
    answer_sha256: str,
) -> dict:
    outputs = dict(job.stage_outputs or {})
    zjw_store = dict(outputs.get("zjw_questions") or {})
    questions_map = dict(zjw_store.get("questions") or {})
    entry = dict(questions_map.get(question_key) or {})
    old_bundle = deepcopy(entry.get("bundle") or {})
    old_parts = list(old_bundle.get("parts") or [])
    non_answer_parts = [deepcopy(part) for part in old_parts if isinstance(part, dict) and part.get("part_id") != "answer"]
    answer_part = {
        "part_id": "answer",
        "role": "answer_solution",
        "page_no": None,
        "rect": None,
        "image_sha256": answer_sha256,
        "kind": "answer_render",
        "image_artifact_id": str(answer_artifact.id),
    }
    raw_assets = [
        deepcopy(asset)
        for asset in (old_bundle.get("figure_assets") or [])
        if isinstance(asset, dict) and asset.get("kind") != ZJW_SOLUTION_CROP
    ]
    new_bundle: dict[str, Any] = {
        "source_type": "zjw_question",
        "question_key": question_key,
        "question_no": old_bundle.get("question_no") or candidate.question_no,
        "parts": [*non_answer_parts, answer_part],
        "figure_assets": raw_assets,
        "answer_state": "selected",
        "solution_state": "selected",
    }
    if old_bundle.get("figure_contract"):
        new_bundle["figure_contract"] = deepcopy(old_bundle["figure_contract"])
    new_bundle["bundle_hash"] = zjw_bundle_hash(new_bundle)
    return new_bundle


def _sync_bundle_artifact_hashes(db: Session, job: ImportJob, bundle: dict) -> None:
    """将题干片段与保留题干配图的 bundle_hash 元数据同步为新题包摘要，保持来源读取校验一致。"""
    new_hash = bundle["bundle_hash"]
    for part in bundle.get("parts") or []:
        if not isinstance(part, dict) or not part.get("image_artifact_id"):
            continue
        artifact = db.get(ProcessingArtifact, uuid.UUID(str(part["image_artifact_id"])))
        if artifact is not None and artifact.import_job_id == job.id:
            artifact.artifact_metadata = {**dict(artifact.artifact_metadata or {}), "bundle_hash": new_hash}
    for asset in bundle.get("figure_assets") or []:
        if not isinstance(asset, dict) or not asset.get("artifact_id"):
            continue
        artifact = db.get(ProcessingArtifact, uuid.UUID(str(asset["artifact_id"])))
        if artifact is not None and artifact.import_job_id == job.id:
            artifact.artifact_metadata = {**dict(artifact.artifact_metadata or {}), "bundle_hash": new_hash}
    db.flush()


def _read_existing_stem_bytes(db: Session, job: ImportJob, bundle: dict) -> int:
    total = 0
    for part in bundle.get("parts") or []:
        if part.get("part_id") == "answer":
            continue
        try:
            total += len(read_zjw_part_bytes(db, job, bundle, part["part_id"]))
        except Exception:
            continue
    for asset in bundle.get("figure_assets") or []:
        try:
            total += len(read_zjw_part_bytes(db, job, bundle, asset["figure_id"], figure=True))
        except Exception:
            continue
    return total


def _materialize_crops_for_backfill(
    db: Session,
    job: ImportJob,
    candidate: QuestionCandidate,
    bundle: dict,
    answer_png: bytes,
    detection: dict,
    *,
    created_uploads: list[StoredUpload],
) -> tuple[dict, list[dict], list[dict]]:
    if detection.get("status") != "found" or not detection.get("regions"):
        return detection, [], []
    try:
        answer_part = next(part for part in bundle["parts"] if part["part_id"] == "answer")
        stem_bytes = _read_existing_stem_bytes(db, job, bundle)
        total_source = stem_bytes + len(answer_png)
        if total_source >= MAX_QUESTION_IMAGE_BYTES:
            return uncertain_solution_figures("review_image_budget"), [], []
        rects = [region["rect"] for region in detection["regions"]]
        cropped_items = crop_solution_part(answer_png, rects, max_bytes=MAX_QUESTION_IMAGE_BYTES - total_source)
        refs: list[dict] = []
        figures: list[dict] = []
        for region, (_rect, cropped) in zip(detection["regions"], cropped_items, strict=True):
            ref, figure = persist_solution_crop(
                db, job, candidate, bundle, answer_part, region["rect"], cropped, created_uploads=created_uploads,
            )
            refs.append(ref)
            figures.append(figure)
        return detection, refs, figures
    except Exception:
        return uncertain_solution_figures("crop_unavailable"), [], []


def _backfill_content_changed(question: Question, candidate: QuestionCandidate, *, next_options, figures) -> bool:
    return any((
        question.question_type != candidate.question_type,
        question.stem_text != candidate.stem_text,
        question.options_json != next_options,
        question.answer_text != candidate.answer_text,
        question.analysis_text != candidate.analysis_text,
        question.solution_text != candidate.solution_text,
        question.key_point_text != candidate.key_point_text,
        question.notes_text != candidate.notes_text,
        question.formulas != candidate.formulas,
        question.figures != figures,
    ))


def sync_backfilled_published_question(
    db: Session,
    job: ImportJob,
    candidate: QuestionCandidate,
    *,
    actor_user_id: uuid.UUID | None = None,
) -> tuple[Question | None, bool]:
    """将已完成慢补解析（且已审核通过）的候选题原地同步至正式题表与解析来源表。"""
    evidence = dict(candidate.split_evidence or {})
    pq = db.scalar(select(PaperQuestion).where(PaperQuestion.candidate_id == candidate.id).with_for_update())
    target_question_id = pq.question_id if pq is not None else None
    if target_question_id is None and evidence.get("published_question_id"):
        try:
            target_question_id = uuid.UUID(str(evidence["published_question_id"]))
        except (TypeError, ValueError):
            target_question_id = None
    if target_question_id is None:
        return None, False

    question = db.get(Question, target_question_id, with_for_update=True, populate_existing=True)
    if question is None:
        return None, False
    if db.scalar(Question.has_merged_sources(question.id)) is not None:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "该题已由多份试卷共享，不能用单卷补解析覆盖")

    figures = validate_question_figures_sync(
        db,
        effective_figures(figures_with_source_roles(candidate.figures, evidence)),
        import_job_id=candidate.import_job_id,
    )
    require_option_figure_binding(candidate.options_json, figures)
    next_options = options_for_question(candidate, figures)
    changed = _backfill_content_changed(question, candidate, next_options=next_options, figures=figures)

    question.question_type = candidate.question_type
    question.stem_text = candidate.stem_text
    question.options_json = next_options
    question.answer_text = candidate.answer_text
    question.analysis_text = getattr(candidate, "analysis_text", None)
    question.solution_text = candidate.solution_text
    question.key_point_text = getattr(candidate, "key_point_text", None)
    question.notes_text = getattr(candidate, "notes_text", None)
    question.formulas = candidate.formulas
    if getattr(candidate, "content_fingerprint", None):
        question.content_fingerprint = candidate.content_fingerprint
    question.content_provenance = candidate_content_provenance(candidate)
    question.figures = figures
    replace_question_figure_references_sync(db, question_id=question.id, figures=figures)

    if pq is not None:
        pq.source_evidence = {
            **dict(pq.source_evidence or {}),
            "bundle_hash": evidence.get("bundle_hash"),
            "content_hash": evidence.get("content_hash"),
        }

    if changed:
        mark_embedding_content_changed(question)
        db.execute(delete(QuestionEmbedding).where(QuestionEmbedding.question_id == question.id))
        if is_english_subject(question.subject):
            from app.services.questions.english_vocabulary_store import (
                queue_english_vocabulary_refresh_on_commit,
            )

            queue_english_vocabulary_refresh_on_commit(
                db,
                question.id,
                trace_id=question.embedding_trace_id,
            )

    if actor_user_id is not None:
        now = _utcnow()
        question.reviewed_by = actor_user_id
        question.reviewed_at = now
        question.updated_by = actor_user_id

    meta = evidence.get("zjw_solution_backfill")
    if isinstance(meta, dict) and meta.get("answer_artifact_id"):
        try:
            artifact_uuid = uuid.UUID(str(meta["answer_artifact_id"]))
        except (TypeError, ValueError) as exc:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "补解析来源产物标识无效") from exc
        answer_artifact = db.get(ProcessingArtifact, artifact_uuid)
        if answer_artifact is None or answer_artifact.import_job_id != job.id:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "补解析来源产物归属不一致")
        question_key = str(meta.get("question_key") or evidence.get("question_key") or f"q{candidate.source_order:04d}")
        bundle_hash = str(meta.get("bundle_hash") or evidence.get("bundle_hash") or "")
        answer_sha256 = str(meta.get("answer_sha256") or "")
        existing_source = db.scalar(
            select(QuestionSolutionSource)
            .where(QuestionSolutionSource.candidate_id == candidate.id)
            .with_for_update()
        )
        if existing_source is not None:
            existing_source.question_id = question.id
            existing_source.artifact_id = answer_artifact.id
            existing_source.question_key = question_key
            existing_source.bundle_hash = bundle_hash
            existing_source.image_sha256 = answer_sha256
        else:
            db.add(
                QuestionSolutionSource(
                    question_id=question.id,
                    candidate_id=candidate.id,
                    artifact_id=answer_artifact.id,
                    question_key=question_key,
                    bundle_hash=bundle_hash,
                    image_sha256=answer_sha256,
                )
            )
    db.flush()
    return question, changed


def _dispatch_question_embedding(question_id: uuid.UUID | None) -> None:
    if question_id is None:
        return
    try:
        from app.tasks.question_embedding_tasks import (
            dispatch_question_embedding_refresh,
            try_dispatch_embedding_refresh,
        )

        try_dispatch_embedding_refresh(
            question_id,
            dispatcher=dispatch_question_embedding_refresh.delay,
            trace_id=get_trace_id() or new_trace_id(),
        )
    except Exception:
        logger.warning("Failed to dispatch embedding refresh for backfilled question %s", question_id)


def _finalize_run_failure(
    db: Session,
    run_id: uuid.UUID,
    *,
    status: str,
    error_code: str,
    error_message: str,
    counted_against_quota: bool,
    circuit_state: str | None = None,
    touched_fetch: bool = False,
) -> dict[str, Any]:
    now = _utcnow()
    run = db.get(ZjwSolutionBackfillRun, run_id, with_for_update=True)
    cfg = get_backfill_config(db, for_update=True)
    if touched_fetch:
        cfg.last_fetch_at = now
    if circuit_state is not None:
        _open_circuit(cfg, state=circuit_state, reason=error_message, now=now)
    if run is not None:
        run.status = status
        run.error_code = error_code[:64]
        run.error_message = error_message
        run.counted_against_quota = counted_against_quota
        run.finished_at = now
    db.commit()
    return {
        "executed": False,
        "status": status,
        "reason": error_code,
        "message": error_message,
        "run_id": str(run_id),
    }


def run_backfill_tick(
    db: Session,
    *,
    force_once: bool = False,
    fetcher: QuestionFetcher | None = None,
    gateway=None,
    mineru_locator: Callable[[SolutionPage, bytes], dict] | None = None,
    reviewer=None,
    post_repair_verifier=None,
    review_binding: dict | None = None,
    secondary_binding: dict | None = None,
    secondary_skip_reason: str | None = None,
    cookie_header_override: str | None = None,
) -> dict[str, Any]:
    """执行一次严格单并发的组卷网慢补解析周期；满足条件时拉取并核对 1 道题。"""
    now = _utcnow()
    today = current_quota_date(now)

    # 阶段 1：短事务校验配置、熔断器、配额并抢占全局唯一 running 槽位
    cfg = get_backfill_config(db, for_update=True)
    _reclaim_expired_running_runs(db, now)

    if not force_once and not cfg.enabled:
        db.commit()
        return {"executed": False, "status": "skipped", "reason": "disabled"}

    # 先显式检查未过期的在途 running 记录，避免唯一待补题正在执行时被候选筛选排除而误报 no_backlog。
    if db.scalar(
        select(ZjwSolutionBackfillRun.id)
        .where(ZjwSolutionBackfillRun.status == "running")
        .limit(1)
    ) is not None:
        db.commit()
        return {"executed": False, "status": "skipped", "reason": "already_running"}

    # 新一轮补解析一定要访问来源。暂停期间不占用额度，也不改变独立熔断状态。
    if source_gate.paused():
        db.commit()
        return {"executed": False, "status": "skipped", "reason": "ZJW_SOURCE_PAUSED"}

    if cfg.circuit_state == "open_auth_required" and not force_once:
        db.commit()
        return {"executed": False, "status": "skipped", "reason": "open_auth_required"}
    if cfg.circuit_state == "open_rate_limited":
        if not force_once and cfg.circuit_until is not None and now < cfg.circuit_until:
            db.commit()
            return {"executed": False, "status": "skipped", "reason": "open_rate_limited"}
        # 冷却结束（或管理员强制试跑），重置熔断为闭合试探态
        cfg.circuit_state = "closed"
        cfg.circuit_opened_at = None
        cfg.circuit_until = None
        cfg.circuit_reason = None
        cfg.updated_at = now

    if not force_once and cfg.last_fetch_at is not None:
        last_ts = cfg.last_fetch_at if cfg.last_fetch_at.tzinfo else cfg.last_fetch_at.replace(tzinfo=timezone.utc)
        elapsed = (now - last_ts).total_seconds()
        required_gap = (
            cfg.min_interval_seconds
            if cfg.min_interval_seconds == cfg.max_interval_seconds
            else random.randint(cfg.min_interval_seconds, cfg.max_interval_seconds)
        )
        if elapsed < required_gap:
            db.commit()
            return {"executed": False, "status": "skipped", "reason": "interval_cooldown"}

    quota = _today_quota_stats(db, today)
    if quota["used"] >= cfg.daily_limit:
        db.commit()
        return {"executed": False, "status": "skipped", "reason": "daily_limit_reached"}

    target = find_next_backfill_candidate(db)
    if target is None:
        db.commit()
        return {"executed": False, "status": "idle", "reason": "no_backlog"}
    candidate, job, paper = target
    question_key = (candidate.split_evidence or {}).get("question_key") or f"q{candidate.source_order:04d}"

    run = ZjwSolutionBackfillRun(
        id=uuid.uuid4(),
        candidate_id=candidate.id,
        import_job_id=job.id,
        question_id=None,
        question_key=question_key,
        quota_date=today,
        counted_against_quota=True,
        status="running",
        started_at=now,
        lease_expires_at=now + timedelta(minutes=_LEASE_MINUTES),
    )
    db.add(run)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"executed": False, "status": "skipped", "reason": "already_running"}

    run_id = run.id
    candidate_id = candidate.id
    job_id = job.id
    active_fetcher = fetcher or QuestionFetcher()

    # 阶段 2：在未持全局配置锁的情况下解析题目链接、校验登录态、抓取单题答案并识别配图
    try:
        job_obj = db.get(ImportJob, job_id)
        cand_obj = db.get(QuestionCandidate, candidate_id)
        if job_obj is None or cand_obj is None:
            return _finalize_run_failure(
                db, run_id, status="skipped", error_code="TARGET_MISSING",
                error_message="目标任务或候选题已不存在", counted_against_quota=False,
            )

        try:
            detail_url = _resolve_question_detail_url(db, job_obj, cand_obj, fetcher=active_fetcher)
        except source_gate.SourcePaused:
            # 领取后、原卷页面排队期间才暂停，归还额度并保留候选。
            return _finalize_run_failure(
                db, run_id, status="skipped", error_code="ZJW_SOURCE_PAUSED",
                error_message="组卷网采集已全局暂停，恢复后再补解析", counted_against_quota=False,
            )
        except ZjwQuestionFetchError as exc:
            if exc.code == "source_restricted":
                return _finalize_run_failure(
                    db, run_id, status="auth_required", error_code="ZJW_SOURCE_RESTRICTED",
                    error_message="读取组卷网试卷页需要有效登录态，已打开认证熔断",
                    counted_against_quota=False, circuit_state="open_auth_required",
                )
            return _finalize_run_failure(
                db, run_id, status="failed", error_code="ZJW_HTML_FETCH_FAILED",
                error_message="获取组卷网试卷页面失败", counted_against_quota=False,
            )

        if not detail_url:
            db.commit()
            return _finalize_run_failure(
                db, run_id, status="skipped", error_code=_DETAIL_URL_NOT_FOUND,
                error_message="历史原卷页面中未找到该题的单题链接，已跳过后续扫描",
                counted_against_quota=False,
            )
        db.commit()

        try:
            cookie_header = (
                cookie_header_override
                if cookie_header_override is not None
                else _cookie_header_for_backfill(db, job_obj)
            )
        except ZjwQuestionFetchError:
            return _finalize_run_failure(
                db, run_id, status="auth_required", error_code="ZJW_COOKIE_EXPIRED",
                error_message="组卷网 Cookie 缺失或已失效，已打开认证熔断，请重新登录后解除",
                counted_against_quota=False, circuit_state="open_auth_required",
            )

        try:
            raw_answer_bytes = active_fetcher.fetch_answer(detail_url, "", cookie_header)
            answer_png = normalize_png(raw_answer_bytes)
        except ZjwQuestionFetchError as exc:
            if exc.code == "rate_limited":
                return _finalize_run_failure(
                    db, run_id, status="rate_limited", error_code="ZJW_RATE_LIMITED",
                    error_message="组卷网解析接口返回“访问过于频繁”，已自动熔断冷却",
                    counted_against_quota=True, circuit_state="open_rate_limited", touched_fetch=True,
                )
            if exc.code == "source_restricted":
                return _finalize_run_failure(
                    db, run_id, status="auth_required", error_code="ZJW_SOURCE_RESTRICTED",
                    error_message="组卷网解析接口拒绝访问（登录失效或权限不足），已打开认证熔断",
                    counted_against_quota=False, circuit_state="open_auth_required", touched_fetch=True,
                )
            return _finalize_run_failure(
                db, run_id, status="failed", error_code="ZJW_ANSWER_FETCH_FAILED",
                error_message=f"拉取答案图失败：{exc.code}", counted_against_quota=True, touched_fetch=True,
            )
        except ImportStageError as exc:
            return _finalize_run_failure(
                db, run_id, status="failed", error_code=exc.code,
                error_message=exc.safe_message, counted_against_quota=True, touched_fetch=True,
            )

        cfg_touch = get_backfill_config(db, for_update=True)
        cfg_touch.last_fetch_at = _utcnow()
        db.commit()

        try:
            extracted = _extract_solution_fields(db, job_obj, cand_obj, answer_png, gateway=gateway)
        except ImportStageError as exc:
            return _finalize_run_failure(
                db, run_id, status="failed", error_code=exc.code,
                error_message=exc.safe_message, counted_against_quota=True,
            )

        if extracted.get("source_blocked") == "rate_limited":
            return _finalize_run_failure(
                db, run_id, status="rate_limited", error_code="ZJW_RATE_LIMITED",
                error_message="视觉识别判定解析图为风控限制提示，已自动熔断冷却",
                counted_against_quota=True, circuit_state="open_rate_limited",
            )
        if extracted.get("source_blocked") == "auth_required":
            return _finalize_run_failure(
                db, run_id, status="auth_required", error_code="ZJW_SOURCE_RESTRICTED",
                error_message="视觉识别判定解析图需要登录或权限，已打开认证熔断",
                counted_against_quota=True, circuit_state="open_auth_required",
            )

        answer_sha256 = hashlib.sha256(answer_png).hexdigest()
        page_stub = SolutionPage(
            question_key=question_key,
            source_order=int(cand_obj.source_order),
            bundle_hash="0" * 64,
            image_sha256=answer_sha256,
        )
        located_detection = _locate_solution_figures_for_backfill(
            page_stub, answer_png, extracted["solution_figure_detection"], mineru_locator=mineru_locator,
        )

        # 阶段 3：严格在锁内持久化新解析产物、保留原题更新候选并运行单题 AI 审核
        created_uploads: list[StoredUpload] = []
        synced_question_id: uuid.UUID | None = None
        try:
            job_locked = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
            cand_locked = db.get(QuestionCandidate, candidate_id, with_for_update=True, populate_existing=True)
            run_locked = db.get(ZjwSolutionBackfillRun, run_id, with_for_update=True, populate_existing=True)
            if job_locked is None or cand_locked is None or run_locked is None:
                raise ImportStageError("BACKFILL_TARGET_GONE", "补解析提交时目标记录已消失", retryable=False)

            answer_version = f"zjw-{question_key}-answer-{answer_sha256[:16]}"
            existing_answer_art = find_artifact(db, job_locked.id, "zjw_question_image", answer_version)
            if existing_answer_art is not None:
                answer_artifact = existing_answer_art
            else:
                answer_artifact = _persist_png(
                    db,
                    job_locked,
                    answer_png,
                    version=answer_version,
                    metadata={
                        "question_key": question_key,
                        "part_id": "answer",
                        "kind": "answer_render",
                        "backfill_run_id": str(run_id),
                    },
                )

            new_bundle = _build_updated_bundle(
                job_locked, cand_locked, question_key, answer_artifact, answer_sha256,
            )
            _sync_bundle_artifact_hashes(db, job_locked, new_bundle)

            final_detection, crop_refs, crop_figures = _materialize_crops_for_backfill(
                db, job_locked, cand_locked, new_bundle, answer_png, located_detection,
                created_uploads=created_uploads,
            )

            outputs = deepcopy(dict(job_locked.stage_outputs or {}))
            zjw_store = dict(outputs.get("zjw_questions") or {})
            questions_map = dict(zjw_store.get("questions") or {})
            q_entry = dict(questions_map.get(question_key) or {})
            q_entry["bundle"] = new_bundle
            questions_map[question_key] = q_entry
            zjw_store["schema"] = zjw_store.get("schema") or PIPELINE_ZJW_QUESTION
            zjw_store["questions"] = questions_map
            outputs["zjw_questions"] = zjw_store
            job_locked.stage_outputs = outputs

            # 原题零改动保护：绝不碰 stem_text、options_json、question_type 和非 solution 配图
            cand_locked.answer_text = extracted["answer_text"]
            cand_locked.analysis_text = extracted["analysis_text"]
            cand_locked.solution_text = extracted["solution_text"]
            cand_locked.key_point_text = extracted["key_point_text"]
            if extracted["notes_text"] is not None:
                cand_locked.notes_text = extracted["notes_text"]

            non_solution_figures = [
                deepcopy(item)
                for item in (cand_locked.figures or [])
                if isinstance(item, dict) and item.get("role") != "solution"
            ]
            cand_locked.figures = [*non_solution_figures, *crop_figures] or None

            evidence = deepcopy(dict(cand_locked.split_evidence or {}))
            non_solution_refs = [
                deepcopy(ref)
                for ref in (evidence.get("figure_refs") or [])
                if isinstance(ref, dict) and ref.get("kind") != ZJW_SOLUTION_CROP and ref.get("role") != "solution"
            ]
            evidence["figure_refs"] = [*non_solution_refs, *crop_refs]
            evidence["bundle_hash"] = new_bundle["bundle_hash"]
            evidence["answer_state"] = "selected"
            evidence["solution_state"] = "selected"
            evidence["part_refs"] = [
                {"part_id": part["part_id"], "role": part["role"], "page_no": None}
                for part in new_bundle["parts"]
            ]
            stem_bytes = _read_existing_stem_bytes(db, job_locked, new_bundle)
            evidence["materials"] = {
                **dict(evidence.get("materials") or {}),
                "crop_pdf_sha256": None,
                "image_artifact_ids": [part["image_artifact_id"] for part in new_bundle["parts"]],
                "image_sha256": [part["image_sha256"] for part in new_bundle["parts"]],
                "solution_image_sha256": answer_sha256,
                "solution_locator": ZJW_SOLUTION_LOCATOR,
                "solution_detection_hash": canonical_hash(final_detection),
                "source_image_bytes": stem_bytes + len(answer_png),
            }
            evidence[SOLUTION_FIGURE_FIELD] = final_detection
            cleaned_problems = [
                item for item in (evidence.get("problems") or [])
                if (item.get("code") if isinstance(item, dict) else item) not in _STALE_PROBLEM_CODES
            ]
            if final_detection.get("status") == "uncertain":
                cleaned_problems.append(SOLUTION_FIGURE_REVIEW_REASON)
            evidence["problems"] = cleaned_problems
            evidence["requires_human_review"] = False if "figure_uncertainty" not in evidence else bool(
                evidence.get("requires_human_review")
            )
            evidence.pop("system_approval", None)

            provenance = deepcopy(dict(evidence.get("content_provenance") or {}))
            for col, prov_key in (
                ("answer_text", "answer"),
                ("analysis_text", "analysis"),
                ("solution_text", "solution"),
                ("key_point_text", "key_point"),
                ("notes_text", "notes"),
            ):
                val = getattr(cand_locked, col, None)
                if isinstance(val, str) and val.strip():
                    provenance[prov_key] = {"source": "original", "content_hash": field_content_hash(val)}
                else:
                    provenance.pop(prov_key, None)
            evidence["content_provenance"] = provenance
            evidence["content_hash"] = content_hash_of(cand_locked)
            evidence["zjw_solution_backfill"] = {
                "run_id": str(run_id),
                "question_key": question_key,
                "bundle_hash": new_bundle["bundle_hash"],
                "answer_artifact_id": str(answer_artifact.id),
                "answer_sha256": answer_sha256,
                "backfilled_at": _utcnow().isoformat(),
            }
            cand_locked.split_evidence = evidence
            cand_locked.hard_gate_failed = bool(cleaned_problems)
            cand_locked.status = CandidateStatus.review_required
            db.flush()

            ai_status = review_backfilled_candidate(
                db,
                job_locked,
                cand_locked,
                reviewer=reviewer,
                post_repair_verifier=post_repair_verifier,
                review_binding=review_binding,
                secondary_binding=secondary_binding,
                secondary_skip_reason=secondary_skip_reason,
            )

            blockers = approval_blockers(cand_locked)
            if ai_status == "passed" and not blockers:
                cand_locked.status = CandidateStatus.approved
                approved_ev = deepcopy(dict(cand_locked.split_evidence or {}))
                approved_ev["system_approval"] = {
                    "mode": "automatic",
                    "source": "zjw_solution_backfill",
                    "backfill_run_id": str(run_id),
                    "approved_at": _utcnow().isoformat(),
                }
                cand_locked.split_evidence = approved_ev
                synced_question, _ = sync_backfilled_published_question(
                    db,
                    job_locked,
                    cand_locked,
                )
                synced_question_id = synced_question.id if synced_question is not None else None
            else:
                cand_locked.status = CandidateStatus.review_required

            run_locked.status = "succeeded"
            run_locked.question_id = synced_question_id
            run_locked.finished_at = _utcnow()
            db.commit()
        except Exception:
            db.rollback()
            if created_uploads:
                try:
                    _unlink_upload_names(
                        tuple(name for up in created_uploads for name in (up.staging_name, up.final_name))
                    )
                except OSError:
                    logger.warning("Could not clean up uncommitted ZJW backfill crops")
            raise

        _dispatch_question_embedding(synced_question_id)
        return {
            "executed": True,
            "status": "succeeded",
            "run_id": str(run_id),
            "candidate_id": str(candidate_id),
            "paper_title": paper.paper_title,
            "question_no": cand_locked.question_no,
            "question_key": question_key,
            "ai_review_status": ai_status,
            "candidate_status": cand_locked.status.value,
            "synced_question_id": str(synced_question_id) if synced_question_id else None,
        }
    except ImportStageError as exc:
        db.rollback()
        return _finalize_run_failure(
            db, run_id, status="failed", error_code=exc.code,
            error_message=exc.safe_message, counted_against_quota=True,
        )
    except Exception as exc:
        db.rollback()
        logger.exception("Unexpected error in ZJW solution backfill run %s", run_id)
        return _finalize_run_failure(
            db, run_id, status="failed", error_code="ZJW_BACKFILL_ERROR",
            error_message=f"补解析执行失败：{type(exc).__name__}", counted_against_quota=True,
        )
