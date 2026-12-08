"""导入任务与候选题状态的单一事实源（SSOT）及穷尽分类契约。

所有状态分类均使用穷尽 ``match`` 编写，并由 ``pyrightconfig.json`` 中的
``reportMatchNotExhaustive = "error"`` 强制校验：
未来向 ``ImportJobStatus`` 或 ``CandidateStatus`` 新增任何枚举成员时，
静态类型门禁（basedpyright）会立即强制显式归类，避免边缘状态被隐式吞掉或误判。
"""
from __future__ import annotations

from typing import Literal

from app.models.import_job import ImportJobStatus
from app.models.question_candidate import CandidateStatus

SourceStateValue = Literal["selected", "source_absent", "not_selected", "unknown"]


def is_superseding_import_job_status(status: ImportJobStatus) -> bool:
    """判断同试卷较新的导入任务状态是否可取代较早任务的首次终审定稿。

    ``skipped_duplicate`` 只是重复上传占位记录，不会产生新结果，不得取代仍在执行的原任务。
    """
    match status:
        case (
            ImportJobStatus.queued
            | ImportJobStatus.running
            | ImportJobStatus.awaiting_region_review
            | ImportJobStatus.succeeded
            | ImportJobStatus.failed
            | ImportJobStatus.cancelled
            | ImportJobStatus.result_deleted
        ):
            return True
        case ImportJobStatus.skipped_duplicate:
            return False


def is_active_import_job_status(status: ImportJobStatus) -> bool:
    """判断导入任务是否处于未结束的活跃状态（与数据库部分唯一索引保持一致）。"""
    match status:
        case (
            ImportJobStatus.queued
            | ImportJobStatus.running
            | ImportJobStatus.awaiting_region_review
        ):
            return True
        case (
            ImportJobStatus.succeeded
            | ImportJobStatus.failed
            | ImportJobStatus.cancelled
            | ImportJobStatus.skipped_duplicate
            | ImportJobStatus.result_deleted
        ):
            return False


def is_terminal_candidate_status(status: CandidateStatus) -> bool:
    """判断候选题是否已进入终态（不再处于处理中或待审核）。"""
    match status:
        case (
            CandidateStatus.approved
            | CandidateStatus.duplicate
            | CandidateStatus.rejected
            | CandidateStatus.superseded
        ):
            return True
        case CandidateStatus.processing | CandidateStatus.review_required:
            return False


def is_review_decided_candidate_status(status: CandidateStatus) -> bool:
    """判断活跃候选题是否已作出审核终决（通过/重复/拒绝，不含 superseded）。"""
    match status:
        case (
            CandidateStatus.approved
            | CandidateStatus.duplicate
            | CandidateStatus.rejected
        ):
            return True
        case (
            CandidateStatus.processing
            | CandidateStatus.review_required
            | CandidateStatus.superseded
        ):
            return False


SUPERSEDING_IMPORT_JOB_STATUSES: frozenset[ImportJobStatus] = frozenset(
    status for status in ImportJobStatus if is_superseding_import_job_status(status)
)
ACTIVE_IMPORT_JOB_STATUSES: frozenset[ImportJobStatus] = frozenset(
    status for status in ImportJobStatus if is_active_import_job_status(status)
)
TERMINAL_IMPORT_JOB_STATUSES: frozenset[ImportJobStatus] = frozenset(
    status for status in ImportJobStatus if not is_active_import_job_status(status)
)

TERMINAL_CANDIDATE_STATUSES: frozenset[CandidateStatus] = frozenset(
    status for status in CandidateStatus if is_terminal_candidate_status(status)
)
REVIEW_DECIDED_CANDIDATE_STATUSES: frozenset[CandidateStatus] = frozenset(
    status for status in CandidateStatus if is_review_decided_candidate_status(status)
)
NON_SUPERSEDED_CANDIDATE_STATUSES: frozenset[CandidateStatus] = frozenset(
    status for status in CandidateStatus if status is not CandidateStatus.superseded
)
