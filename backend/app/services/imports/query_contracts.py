"""导入任务与候选题查询谓词的单一事实源（SSOT）。

将跨模块复用的 SQLAlchemy 查询条件与数据库约束常量收口到此处，避免各服务各自
拼写状态集合或边界阈值导致漂移（例如新增枚举成员后遗漏过滤条件）。
"""
from __future__ import annotations

from sqlalchemy import and_, or_
from sqlalchemy.sql.elements import ColumnElement

from app.models.import_job import ImportJob
from app.models.question_candidate import CandidateStatus, QuestionCandidate
from app.services.imports.status_contracts import (
    ACTIVE_IMPORT_JOB_STATUSES,
    SUPERSEDING_IMPORT_JOB_STATUSES,
)

# 被取代的历史候选题会将 source_order 迁移到该基数之上，释放原题序给新候选，
# 同时满足数据库唯一约束 uq_question_candidates_job_source_order 与 source_order > 0。
SUPERSEDED_SOURCE_ORDER_BASE = 1_000_000_000


def active_import_job_clause() -> ColumnElement[bool]:
    """未结束活跃导入任务的 SQL 谓词，与部分唯一索引 ``uq_import_jobs_one_running_per_paper`` 一致。"""
    return ImportJob.status.in_(ACTIVE_IMPORT_JOB_STATUSES)


def superseding_newer_import_job_clause(job: ImportJob) -> ColumnElement[bool]:
    """判断同试卷是否存在可取代 ``job`` 首次终审定稿的较新导入任务。

    仅纳入 ``SUPERSEDING_IMPORT_JOB_STATUSES``（显式排除 ``skipped_duplicate`` 重复占位任务），
    并以 ``(created_at, id)`` 全序打破相同时间戳平局。
    """
    return and_(
        ImportJob.paper_id == job.paper_id,
        ImportJob.status.in_(SUPERSEDING_IMPORT_JOB_STATUSES),
        or_(
            ImportJob.created_at > job.created_at,
            and_(ImportJob.created_at == job.created_at, ImportJob.id > job.id),
        ),
    )


def active_candidate_clause() -> ColumnElement[bool]:
    """当前有效（未被取代）候选题的 SQL 谓词，与 ``is_active_candidate`` 保持完全同构。"""
    return and_(
        QuestionCandidate.status != CandidateStatus.superseded,
        QuestionCandidate.source_order > 0,
        QuestionCandidate.source_order < SUPERSEDED_SOURCE_ORDER_BASE,
    )
