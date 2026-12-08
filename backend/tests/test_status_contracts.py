"""状态枚举穷尽分类契约（status_contracts）单元测试。"""
from __future__ import annotations

from app.models.import_job import ImportJob, ImportJobStatus
from app.models.question_candidate import CandidateStatus
from app.services.imports.status_contracts import (
    ACTIVE_IMPORT_JOB_STATUSES,
    NON_SUPERSEDED_CANDIDATE_STATUSES,
    REVIEW_DECIDED_CANDIDATE_STATUSES,
    SUPERSEDING_IMPORT_JOB_STATUSES,
    TERMINAL_CANDIDATE_STATUSES,
    TERMINAL_IMPORT_JOB_STATUSES,
    is_active_import_job_status,
    is_review_decided_candidate_status,
    is_superseding_import_job_status,
    is_terminal_candidate_status,
)


def test_import_job_status_partitions_are_exhaustive_and_disjoint():
    all_statuses = frozenset(ImportJobStatus)
    assert ACTIVE_IMPORT_JOB_STATUSES == frozenset({
        ImportJobStatus.queued,
        ImportJobStatus.running,
        ImportJobStatus.awaiting_region_review,
    })
    assert ACTIVE_IMPORT_JOB_STATUSES | TERMINAL_IMPORT_JOB_STATUSES == all_statuses
    assert ACTIVE_IMPORT_JOB_STATUSES.isdisjoint(TERMINAL_IMPORT_JOB_STATUSES)
    for status in ImportJobStatus:
        assert is_active_import_job_status(status) is (status in ACTIVE_IMPORT_JOB_STATUSES)
        assert is_superseding_import_job_status(status) is (status in SUPERSEDING_IMPORT_JOB_STATUSES)


def test_active_import_job_statuses_match_partial_unique_index():
    idx = next(
        item for item in ImportJob.__table__.indexes
        if item.name == "uq_import_jobs_one_running_per_paper"
    )
    where_clause = str(idx.dialect_options["postgresql"]["where"])
    for status in ACTIVE_IMPORT_JOB_STATUSES:
        assert f"'{status.value}'" in where_clause
    for status in TERMINAL_IMPORT_JOB_STATUSES:
        assert f"'{status.value}'" not in where_clause


def test_skipped_duplicate_never_supersedes_active_import_job():
    assert ImportJobStatus.skipped_duplicate not in SUPERSEDING_IMPORT_JOB_STATUSES
    assert not is_superseding_import_job_status(ImportJobStatus.skipped_duplicate)
    for status in (
        ImportJobStatus.queued,
        ImportJobStatus.running,
        ImportJobStatus.awaiting_region_review,
        ImportJobStatus.succeeded,
        ImportJobStatus.failed,
        ImportJobStatus.cancelled,
        ImportJobStatus.result_deleted,
    ):
        assert status in SUPERSEDING_IMPORT_JOB_STATUSES


def test_candidate_status_partitions_are_exhaustive():
    for status in CandidateStatus:
        assert is_terminal_candidate_status(status) is (status in TERMINAL_CANDIDATE_STATUSES)
        assert is_review_decided_candidate_status(status) is (status in REVIEW_DECIDED_CANDIDATE_STATUSES)
    assert REVIEW_DECIDED_CANDIDATE_STATUSES == frozenset({
        CandidateStatus.approved,
        CandidateStatus.duplicate,
        CandidateStatus.rejected,
    })
    assert CandidateStatus.superseded in TERMINAL_CANDIDATE_STATUSES
    assert CandidateStatus.superseded not in REVIEW_DECIDED_CANDIDATE_STATUSES
    assert CandidateStatus.superseded not in NON_SUPERSEDED_CANDIDATE_STATUSES
