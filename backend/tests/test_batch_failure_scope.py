"""批量导入失败分类：来源级失败暂停整批，试卷级失败只标记该条目，同码连续失败仍暂停。"""

from types import SimpleNamespace

import pytest

from app.models import ImportBatchItemStatus as S
from app.services.imports import batch_execution as be


class Session:
    """只回放最近的终态条目，验证连续失败判定。"""

    def __init__(self, recent):
        self.recent = recent

    def scalars(self, _statement):
        return SimpleNamespace(all=lambda: self.recent)


def _item(status, code=None):
    return SimpleNamespace(status=status, error_code=code)


@pytest.mark.parametrize("code", sorted(be.PAUSING_FAILURES))
def test_pausing_codes_always_pause(code):
    assert be.failure_scope(code) == "batch"
    assert be._failure_pauses_batch(Session([]), SimpleNamespace(id=1), _item(S.failed, code)) is True


@pytest.mark.parametrize("code", ["AI_REVIEW_FAILED", "ZJW_ASSET_UNAVAILABLE", "QUESTION_EXTRACT_EMPTY", "PAPER_SUBJECT_CONFLICT", None])
def test_paper_level_failure_does_not_pause_a_single_time(code):
    current = _item(S.failed, code)
    # 最近三条里只有当前这条失败，其余为已通过审核的条目。
    session = Session([current, _item(S.awaiting_review), _item(S.awaiting_review)])
    assert be.failure_scope(code) == "item"
    assert be._failure_pauses_batch(session, SimpleNamespace(id=1), current) is False


def test_internal_consistency_errors_pause_on_both_advance_and_reconcile_paths():
    # 对账任务直接暂停这两类；准入路径按分类判断，两边必须一致。
    assert {"BATCH_ITEM_ORPHANED", "BATCH_ITEM_UNEXPECTED_JOB_STATUS"} <= be.PAUSING_FAILURES


def test_same_code_three_in_a_row_is_treated_as_systemic():
    current = _item(S.failed, "AI_REVIEW_FAILED")
    session = Session([current, _item(S.failed, "AI_REVIEW_FAILED"), _item(S.failed, "AI_REVIEW_FAILED")])
    assert be._failure_pauses_batch(session, SimpleNamespace(id=1), current) is True


def test_different_codes_or_a_success_in_between_break_the_streak():
    current = _item(S.failed, "AI_REVIEW_FAILED")
    mixed_codes = Session([current, _item(S.failed, "ZJW_ASSET_UNAVAILABLE"), _item(S.failed, "AI_REVIEW_FAILED")])
    with_success = Session([current, _item(S.awaiting_review), _item(S.failed, "AI_REVIEW_FAILED")])
    assert be._failure_pauses_batch(mixed_codes, SimpleNamespace(id=1), current) is False
    assert be._failure_pauses_batch(with_success, SimpleNamespace(id=1), current) is False


def test_fewer_than_limit_terminal_items_never_trip_the_streak():
    current = _item(S.failed, "AI_REVIEW_FAILED")
    assert be._failure_pauses_batch(Session([current, _item(S.failed, "AI_REVIEW_FAILED")]), SimpleNamespace(id=1), current) is False
