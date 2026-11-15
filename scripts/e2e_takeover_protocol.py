"""Strict, cold DTOs for the one controlled import-worker takeover case.

These values are statements from the authenticated, trusted worker, not proof
of PostgreSQL/Celery facts or an authority of their own. A same-UID worker can
forge them. The supervisor owns identity checks; the future worker observer
owns the fixed database checks. This module performs no I/O or coordination.
"""
from __future__ import annotations

import re

TAKEOVER_CASE = 'import_worker_takeover'
TAKEOVER_REPORT_ACTION = 'worker-takeover-report'
TAKEOVER_READ_ACTION = 'frontend-takeover-read'

_TAKEOVER_PHASE = 'takeover_complete'
_FORMAL_PHASE = 'formal_complete'
_ID_LISTS = ('candidate_ids', 'task_ids')
_COUNTS = ('candidate_count', 'candidate_vector_count')
_FLAGS = ('lease_expired', 'broker_dispatched', 'attempt_replaced',
          'b_vectors_committed', 'a_run_returned', 'candidate_vectors_unchanged')
_FORMAL_ID_LISTS = ('question_ids', 'paper_question_ids')
_FORMAL_COUNTS = ('formal_question_count', 'paper_question_count', 'formal_vector_count')
_FORMAL_FLAGS = ('formal_vectors_match_b',)
_TAKEOVER_KEYS = frozenset(('phase', 'job_id', *_ID_LISTS, *_COUNTS, *_FLAGS))
_FORMAL_KEYS = _TAKEOVER_KEYS | frozenset((*_FORMAL_ID_LISTS, *_FORMAL_COUNTS, *_FORMAL_FLAGS))
_UUID4 = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}')
_RUN_ID = re.compile(r'[0-9a-f]{32}')


def _invalid() -> None:
    raise RuntimeError('E2E_CONTROL: invalid takeover evidence') from None


def _uuid4(value: object) -> str:
    if type(value) is not str or len(value) != 36 or _UUID4.fullmatch(value) is None:
        _invalid()
    return value


def _id_pair(value: object) -> list[str]:
    if type(value) is not list or len(value) != 2:
        _invalid()
    # Read only the two primitives, rather than invoking deepcopy on an
    # untrusted value or retaining the caller's mutable list.
    try:
        first, second = value
    except ValueError:
        _invalid()
    first, second = _uuid4(first), _uuid4(second)
    if first == second:
        _invalid()
    return [first, second]


def _copy_proof(value: dict) -> dict:
    # Internal values have only exact dict/list/str/int/bool types. Copy every
    # mutable component without callbacks, arbitrary nested payloads or aliases.
    return {key: item.copy() if type(item) is list else item for key, item in value.items()}


def validate_takeover_proof(value: object) -> dict:
    """Return a fresh exact two-stage DTO, or the fixed value-free error."""
    # Sparse dict.copy() can compare colliding keys while rebuilding its table.
    # Reject non-exact strings before copying, without invoking their callbacks.
    if (type(value) is not dict or len(value) not in (len(_TAKEOVER_KEYS), len(_FORMAL_KEYS))
            or any(type(key) is not str for key in value)):
        _invalid()
    value = value.copy()
    if (len(value) not in (len(_TAKEOVER_KEYS), len(_FORMAL_KEYS))
            or any(type(key) is not str for key in value)):
        _invalid()
    phase = value.get('phase')
    if type(phase) is not str or phase not in (_TAKEOVER_PHASE, _FORMAL_PHASE):
        _invalid()
    formal = phase == _FORMAL_PHASE
    if set(value) != (_FORMAL_KEYS if formal else _TAKEOVER_KEYS):
        _invalid()
    result = {'phase': phase, 'job_id': _uuid4(value['job_id'])}
    for key in _ID_LISTS + (_FORMAL_ID_LISTS if formal else ()):
        result[key] = _id_pair(value[key])
    for key in _COUNTS + (_FORMAL_COUNTS if formal else ()):
        if type(value[key]) is not int or value[key] != 2:
            _invalid()
        result[key] = value[key]
    for key in _FLAGS + (_FORMAL_FLAGS if formal else ()):
        if type(value[key]) is not bool or value[key] is not True:
            _invalid()
        result[key] = True
    return result


class TakeoverEvidenceCache:
    """Single-run, single-job monotone cache; callers own serialization."""

    __slots__ = ('_run_id', '_takeover', '_formal')

    def __init__(self, run_id: str):
        if (type(run_id) is not str or len(run_id) != 32
                or _RUN_ID.fullmatch(run_id) is None or run_id == '0' * 32):
            _invalid()
        self._run_id = run_id
        self._takeover: dict | None = None
        self._formal: dict | None = None

    def accept(self, proof: object) -> dict:
        """Accept only None→takeover→formal and exact current-phase retries."""
        accepted = validate_takeover_proof(proof)
        if self._formal is not None:
            if accepted != self._formal:
                _invalid()
            return _copy_proof(self._formal)
        if self._takeover is None:
            if accepted['phase'] != _TAKEOVER_PHASE:
                _invalid()
            self._takeover = accepted
            return _copy_proof(accepted)
        if accepted['phase'] == _TAKEOVER_PHASE:
            if accepted != self._takeover:
                _invalid()
            return _copy_proof(self._takeover)
        if any(accepted[key] != self._takeover[key] for key in _TAKEOVER_KEYS - {'phase'}):
            _invalid()
        self._formal = accepted
        return _copy_proof(accepted)

    def snapshot(self) -> dict | None:
        """Pending is None, never implicit success; returned lists are fresh."""
        current = self._formal if self._formal is not None else self._takeover
        return None if current is None else _copy_proof(current)
