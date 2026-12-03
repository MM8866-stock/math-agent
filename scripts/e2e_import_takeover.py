"""One trusted worker's fixed, cooperative PG/Celery takeover observation.

Cold import is stdlib-only. The sole coordinating write is the real reconciler;
all evidence queries use fresh PostgreSQL REPEATABLE READ, READ ONLY sessions.
The DTO is an authenticated worker statement, not an independent PG authority.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import re
import struct
import threading
import time
import uuid

CASE = 'import_worker_takeover'
LEASE_SECONDS = 8
GATE_SECONDS = 20
FORMAL_SECONDS = 150
POLL_SECONDS = 0.250
DIMENSION = 1024
_MAX_BODY = 524288
_UUID4 = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}')
_ERROR = 'E2E_IMPORT_TAKEOVER: invalid or changed controlled observation'
_coordinator = None


def _reject() -> None:
    raise RuntimeError(_ERROR) from None


def _id(value: object) -> str:
    if type(value) is uuid.UUID:
        value = str(value)
    if type(value) is not str or _UUID4.fullmatch(value) is None:
        _reject()
    return value


def _digest(vector) -> str:
    if len(vector) != DIMENSION:
        _reject()
    try:
        if any(isinstance(value, bool) for value in vector):
            _reject()
        values = tuple(float(value) for value in vector)
        if any(not math.isfinite(value) for value in values):
            _reject()
        encoded = struct.pack('<1024f', *values)
    except (TypeError, ValueError, OverflowError, struct.error):
        _reject()
    return hashlib.sha256(encoded).hexdigest()


def _stamp(value: object) -> datetime:
    try:
        if type(value) is not str:
            _reject()
        result = datetime.fromisoformat(value)
        if result.tzinfo is None:
            _reject()
        return result
    except ValueError:
        _reject()


@dataclass(frozen=True)
class _Candidate:
    id: str
    order: int
    version: int
    fingerprint: str
    content_hash: str


@dataclass(frozen=True)
class _Vector:
    id: str
    candidate_id: str | None
    question_id: str | None
    model: str
    dimension: int
    dtype: str
    version: str
    content_hash: str
    digest: str

    def payload(self) -> tuple:
        return (self.model, self.dimension, self.dtype, self.version,
                self.content_hash, self.digest)


@dataclass(frozen=True)
class _Request:
    job_id: str
    task_id: str
    thread_id: int


@dataclass(frozen=True)
class _Origin:
    request: _Request
    paper_id: str
    token: str
    owner: str
    expiry: datetime
    binding: str
    model: str
    version: str
    candidates: tuple[_Candidate, ...]
    b_digests: tuple[str, ...]


@dataclass(frozen=True)
class _Replacement:
    request: _Request
    token: str


@dataclass(frozen=True)
class _Snapshot:
    job_id: str
    paper_id: str
    token: str
    owner: str
    expiry: datetime
    binding: str
    model: str
    version: str
    embedding_status: str
    ready_for_review: bool
    candidates: tuple[_Candidate, ...]
    candidate_statuses: tuple[str, ...]
    vectors: tuple[_Vector, ...]
    questions: tuple[tuple, ...]
    relations: tuple[tuple, ...]
    formal_vectors: tuple[_Vector, ...]
    eligible: bool


class _Coordinator:
    def __init__(self, live):
        import e2e_backend as backend
        from app import _isolated_settings
        from app.database import SyncSessionLocal
        from app.services.imports import worker_leases
        from app.services.imports.stages import embed
        from app.tasks import parse_tasks
        from app.tasks.import_pipeline import dispatcher
        from e2e_import_transports import _scope_digest
        from e2e_fake_model_app import _embedding_request

        grant = backend.require_backend_context()
        sealed = _isolated_settings.current()
        if (backend._PURPOSE != 'worker' or grant.get('fake_cases') != CASE
                or grant.get('metadata') is not False or grant.get('auth_bypass') != '0'
                or sealed != backend._settings(grant) or _coordinator is not None
                or type(embed.ATTEMPT_LEASE_SECONDS) is not int
                or embed.ATTEMPT_LEASE_SECONDS != 300):
            _reject()
        functions = (
            (embed, 'run_embedding'), (embed, '_claim'), (embed, '_publish'),
            (embed, '_throttled_lease_heartbeat'), (embed, '_cancel_requested'),
            (embed, '_vector_content'), (embed, 'build_embedding_text'),
            (embed, 'embedding_content_hash'), (parse_tasks, 'reconcile_import_jobs'),
            (parse_tasks, '_job_requires_dispatch'), (worker_leases, 'attempt_owner'),
            (worker_leases, 'require_isolated_worker_lifetime'),
        )
        self._functions = tuple((module, name, getattr(module, name)) for module, name in functions)
        for module, name, function in self._functions:
            if name in ('run_embedding', '_claim', '_publish', 'reconcile_import_jobs'):
                if (getattr(function, '__globals__', None) is not vars(module)
                        or getattr(function, '__qualname__', None) != name):
                    _reject()
        if dispatcher._RUNNERS.get('embedding') is not embed.run_embedding:
            _reject()
        self._backend, self._settings, self._sealed = backend, _isolated_settings, sealed
        self._scope_digest, self._scope = _scope_digest, _scope_digest(grant)
        self._session_factory, self._embed, self._leases = SyncSessionLocal, embed, worker_leases
        self._parse, self._dispatcher, self._fixture_embedding = parse_tasks, dispatcher, _embedding_request
        self._task = parse_tasks.dispatch_import_job._get_current_object()
        run = self._task.run
        self._task_run = getattr(run, '__func__', run)
        self._run_id, self._transport_live = grant['run_id'], live
        self._lock, self._wake = threading.Lock(), threading.Event()
        self._origin: _Origin | None = None
        self._replacement: _Replacement | None = None
        self._committed: _Snapshot | None = None
        self._dispatched = False
        self._transport_returned = False
        self._observing = False
        self._failed = False
        self._installed = False
        self._receiver = self._postrun
        self._signal_uid = 'e2e-import-takeover-' + self._run_id

    def install(self) -> None:
        from celery.signals import task_postrun
        try:
            self._embed.ATTEMPT_LEASE_SECONDS = LEASE_SECONDS
            task_postrun.connect(self._receiver, sender=self._task, weak=False,
                                 dispatch_uid=self._signal_uid)
            self._installed = True
            self.check_live(require_lifetime=False)
        except BaseException:
            self.rollback_installation()
            raise

    def rollback_installation(self) -> None:
        from celery.signals import task_postrun
        task_postrun.disconnect(self._receiver, sender=self._task, dispatch_uid=self._signal_uid)
        if type(self._embed.ATTEMPT_LEASE_SECONDS) is int and self._embed.ATTEMPT_LEASE_SECONDS == LEASE_SECONDS:
            self._embed.ATTEMPT_LEASE_SECONDS = 300
        self._installed = False

    def check_live(self, *, require_lifetime: bool = True) -> None:
        grant = self._backend.require_backend_context()
        run = self._task.run
        if (not self._installed or self._backend._PURPOSE != 'worker'
                or grant.get('fake_cases') != CASE or grant.get('metadata') is not False
                or grant.get('auth_bypass') != '0' or self._scope_digest(grant) != self._scope
                or self._settings.current() is not self._sealed
                or self._sealed != self._backend._settings(grant)
                or type(self._embed.ATTEMPT_LEASE_SECONDS) is not int
                or self._embed.ATTEMPT_LEASE_SECONDS != LEASE_SECONDS
                or any(getattr(module, name) is not function for module, name, function in self._functions)
                or self._dispatcher._RUNNERS.get('embedding') is not self._embed.run_embedding
                or getattr(run, '__func__', run) is not self._task_run):
            _reject()
        self._transport_live()
        if require_lifetime:
            self._leases.require_isolated_worker_lifetime()

    def _check(self, deadline: float) -> None:
        if time.monotonic() >= deadline:
            _reject()
        self.check_live()
        with self._lock:
            failed = self._failed
        if failed or time.monotonic() >= deadline:
            _reject()

    def _abort(self) -> None:
        with self._lock:
            self._failed = True
        self._wake.set()
        _reject()

    def _request(self, task=None) -> _Request:
        if task is None:
            from celery import current_task
            task = current_task._get_current_object()
        if task is not self._task or task.name != 'app.tasks.dispatch_import_job':
            _reject()
        request = task.request
        if (request.called_directly is not False or request.is_eager is not False
                or type(request.args) not in (list, tuple) or len(request.args) != 1
                or type(request.kwargs) is not dict or request.kwargs):
            _reject()
        return _Request(_id(request.args[0]), _id(request.id), threading.get_ident())

    @contextmanager
    def _read_session(self, deadline: float):
        self._check(deadline)
        with self._session_factory(autoflush=False) as db:
            db.connection(execution_options={'isolation_level': 'REPEATABLE READ',
                                             'postgresql_readonly': True})
            self._check(deadline)
            try:
                yield db
                self._check(deadline)
            finally:
                db.rollback()

    def _scalar(self, db, query, deadline: float):
        self._check(deadline)
        result = db.scalar(query)
        self._check(deadline)
        return result

    def _rows(self, db, query, deadline: float) -> list:
        self._check(deadline)
        result = list(db.scalars(query).all())
        self._check(deadline)
        return result

    def _candidate(self, row) -> _Candidate:
        if (type(row.source_order) is not int or row.source_order not in (1, 2)
                or type(row.version) is not int or row.version < 1
                or type(row.content_fingerprint) is not str
                or re.fullmatch(r'[0-9a-f]{64}', row.content_fingerprint) is None):
            _reject()
        return _Candidate(_id(row.id), row.source_order, row.version, row.content_fingerprint,
                          self._embed.embedding_content_hash(self._embed._vector_content(row)))

    def _vector(self, row) -> _Vector:
        if ((row.candidate_id is None) == (row.question_id is None)
                or type(row.embedding_dimension) is not int or row.embedding_dimension != DIMENSION
                or row.output_dtype != 'float' or type(row.embedding_model) is not str
                or not row.embedding_model or type(row.embedding_version) is not str
                or not row.embedding_version or type(row.content_hash) is not str
                or re.fullmatch(r'[0-9a-f]{64}', row.content_hash) is None):
            _reject()
        return _Vector(_id(row.id), None if row.candidate_id is None else _id(row.candidate_id),
                       None if row.question_id is None else _id(row.question_id), row.embedding_model,
                       row.embedding_dimension, row.output_dtype, row.embedding_version,
                       row.content_hash, _digest(row.embedding))

    def _snapshot(self, job_id: str, deadline: float, *, single_active: bool = False,
                  formal: bool = False, request_inputs: list[str] | None = None) -> _Snapshot:
        from sqlalchemy import or_, select
        from app.models import ImportJob, ImportJobStatus, PaperQuestion, Question, QuestionCandidate, QuestionEmbedding

        with self._read_session(deadline) as db:
            job = self._scalar(db, select(ImportJob).where(ImportJob.id == uuid.UUID(job_id)), deadline)
            if (job is None or _id(job.id) != job_id or job.cancel_requested
                    or job.error_code is not None or job.error_detail is not None or job.retry_count != 0
                    or job.status not in (ImportJobStatus.running, ImportJobStatus.succeeded)):
                _reject()
            states, outputs = job.stage_states or {}, job.stage_outputs or {}
            state, review = states.get('embedding'), states.get('ai_review')
            if (type(state) is not dict or type(review) is not dict or review.get('status') != 'succeeded'
                    or state.get('status') not in ('running', 'succeeded')):
                _reject()
            binding = state.get('binding_snapshot')
            if (type(binding) is not dict or binding.get('batch_size') != 16
                    or binding.get('max_concurrency') != 1 or binding.get('timeout_seconds') != 30
                    or binding.get('max_attempts') != 1 or binding.get('api_path') != '/embeddings'
                    or type(binding.get('model_name')) is not str
                    or type(binding.get('embedding_version')) is not str):
                _reject()
            candidates = self._rows(db, select(QuestionCandidate).where(
                QuestionCandidate.import_job_id == job.id).order_by(QuestionCandidate.source_order).limit(3), deadline)
            if len(candidates) != 2 or [row.source_order for row in candidates] != [1, 2]:
                _reject()
            candidate_records = tuple(self._candidate(row) for row in candidates)
            if len({row.id for row in candidate_records}) != 2:
                _reject()
            if request_inputs is not None:
                texts = [self._embed.build_embedding_text(self._embed._vector_content(row)) for row in candidates]
                if texts != request_inputs:
                    _reject()
            vectors = self._rows(db, select(QuestionEmbedding).where(
                QuestionEmbedding.candidate_id.in_([row.id for row in candidates])).order_by(
                QuestionEmbedding.candidate_id, QuestionEmbedding.id).limit(3), deadline)
            vector_records = tuple(self._vector(row) for row in vectors)
            by_candidate = {row.candidate_id: row for row in vector_records}
            if len(by_candidate) != len(vector_records):
                _reject()
            ordered_vectors = tuple(by_candidate[row.id] for row in candidate_records if row.id in by_candidate)
            eligible = False
            if single_active:
                active = self._rows(db, select(ImportJob).where(ImportJob.status.in_(
                    (ImportJobStatus.queued, ImportJobStatus.running))).limit(2), deadline)
                if len(active) != 1 or active[0].id != job.id:
                    _reject()
                now = datetime.now(timezone.utc)
                eligible = (active[0].updated_at <= now
                            and self._parse._job_requires_dispatch(active[0], now=now))
            questions, relations, formal_vectors = (), (), ()
            if formal:
                question_rows = self._rows(db, select(Question).where(
                    Question.created_by_job_id == job.id).order_by(Question.id).limit(3), deadline)
                questions = tuple((_id(row.id), self._embed.embedding_content_hash(
                    self._embed._vector_content(row))) for row in question_rows)
                relation_rows = self._rows(db, select(PaperQuestion).where(or_(
                    PaperQuestion.paper_id == job.paper_id, PaperQuestion.linked_by_job_id == job.id,
                    PaperQuestion.candidate_id.in_([row.id for row in candidates]))).order_by(
                    PaperQuestion.source_order, PaperQuestion.id).limit(3), deadline)
                relations = tuple((_id(row.id), _id(row.paper_id), _id(row.linked_by_job_id),
                                   _id(row.candidate_id), _id(row.question_id), row.source_order)
                                  for row in relation_rows)
                if question_rows:
                    formal_rows = self._rows(db, select(QuestionEmbedding).where(
                        QuestionEmbedding.question_id.in_([row.id for row in question_rows])).order_by(
                        QuestionEmbedding.question_id, QuestionEmbedding.id).limit(3), deadline)
                    formal_vectors = tuple(self._vector(row) for row in formal_rows)
            routing, question_review = states.get('routing'), outputs.get('question_review')
            ready = (job.status is ImportJobStatus.succeeded and type(routing) is dict
                     and routing.get('status') == 'succeeded' and type(question_review) is dict
                     and question_review.get('status') == 'pending')
            return _Snapshot(job_id, _id(job.paper_id), _id(state.get('attempt_token')),
                             _id(state.get('attempt_owner')), _stamp(state.get('attempt_expires_at')),
                             json.dumps(binding, sort_keys=True, separators=(',', ':'), allow_nan=False),
                             binding['model_name'], binding['embedding_version'], state['status'], ready,
                             candidate_records, tuple(row.status.value for row in candidates),
                             ordered_vectors, questions, relations, formal_vectors, eligible)

    def _same_origin(self, snapshot: _Snapshot, origin: _Origin, *, versions: bool = True) -> None:
        if (snapshot.job_id != origin.request.job_id or snapshot.paper_id != origin.paper_id
                or snapshot.owner != origin.owner or snapshot.binding != origin.binding):
            _reject()
        for current, before in zip(snapshot.candidates, origin.candidates):
            if (current.id != before.id or current.order != before.order
                    or current.fingerprint != before.fingerprint or current.content_hash != before.content_hash
                    or (current.version != before.version if versions else current.version < before.version)):
                _reject()

    def _b_commit(self, snapshot: _Snapshot, origin: _Origin, replacement: _Replacement) -> None:
        self._same_origin(snapshot, origin, versions=False)
        if (snapshot.token != replacement.token or snapshot.embedding_status != 'succeeded'
                or len(snapshot.vectors) != 2):
            _reject()
        for candidate, vector, expected in zip(origin.candidates, snapshot.vectors, origin.b_digests):
            if (vector.candidate_id != candidate.id or vector.question_id is not None
                    or vector.payload() != (origin.model, DIMENSION, 'float', origin.version,
                                            candidate.content_hash, expected)):
                _reject()

    def embedding_response(self, request, response, payload: dict):
        """Variant of an actual, fully read and validated in-memory HTTP 200 only.

        This method is synchronous: A deliberately stops its own asyncio loop,
        not B's thread, and never waits while holding a state lock/DB transaction.
        """
        import httpx
        try:
            self.check_live()
            identity = self._request()
            if (response.status_code != 200 or len(request.content) > _MAX_BODY
                    or type(payload) is not dict):
                _reject()
            body = json.loads(request.content)
            inputs = body.get('input') if type(body) is dict else None
            if (type(inputs) is not list or len(inputs) != 2
                    or any(type(value) is not str or not value or len(value) > 100000 for value in inputs)
                    or payload != self._fixture_embedding(body)):
                _reject()
            deadline = time.monotonic() + GATE_SECONDS
            snapshot = self._snapshot(identity.job_id, deadline, request_inputs=inputs)
            if (snapshot.embedding_status != 'running' or snapshot.vectors
                    or snapshot.owner != _id(self._leases.attempt_owner())
                    or body.get('model') != snapshot.model):
                _reject()
            b_digests = tuple(_digest(item['embedding'][:-1] + [0.5]) for item in payload['data'])
            with self._lock:
                if self._failed:
                    _reject()
                if self._origin is None:
                    origin = _Origin(identity, snapshot.paper_id, snapshot.token, snapshot.owner,
                                     snapshot.expiry, snapshot.binding, snapshot.model, snapshot.version,
                                     snapshot.candidates, b_digests)
                    self._origin = origin
                    first = True
                else:
                    origin = self._origin
                    if (self._replacement is not None or not self._dispatched
                            or identity.job_id != origin.request.job_id
                            or identity.task_id == origin.request.task_id
                            or identity.thread_id == origin.request.thread_id
                            or snapshot.token == origin.token or b_digests != origin.b_digests):
                        _reject()
                    self._replacement = _Replacement(identity, snapshot.token)
                    first = False
            self._same_origin(snapshot, origin)
            if first:
                self._gate(origin, deadline)
                tail = -0.5
            else:
                tail = 0.5
            for item in payload['data']:
                item['embedding'][-1] = tail
            encoded = json.dumps(payload, separators=(',', ':'), allow_nan=False).encode('utf-8')
            headers = [(key, value) for key, value in response.headers.multi_items()
                       if key.lower() != 'content-length']
            result = httpx.Response(200, headers=headers, content=encoded, request=request)
            self._check(deadline)
            if first:
                with self._lock:
                    self._transport_returned = True
            return result
        except Exception as error:
            # Preserve the transport failure before postrun observes that A did not return.
            try:
                self._backend._record_failure_evidence(error)
            except BaseException:
                pass
            self._abort()

    def _gate(self, origin: _Origin, deadline: float) -> None:
        while True:
            self._check(deadline)
            with self._lock:
                dispatched, replacement = self._dispatched, self._replacement
            if not dispatched:
                snapshot = self._snapshot(origin.request.job_id, deadline, single_active=True)
                self._same_origin(snapshot, origin)
                if snapshot.token != origin.token or snapshot.expiry != origin.expiry:
                    _reject()
                if snapshot.expiry <= datetime.now(timezone.utc) and snapshot.eligible:
                    with self._lock:
                        if self._dispatched:
                            _reject()
                        self._dispatched = True
                    self._check(deadline)
                    with self._session_factory() as db:
                        # No injected dispatcher/clock/target: this is the real
                        # reconciler, including real broker publication and locks.
                        stats = self._parse.reconcile_import_jobs(db, minimum_age_seconds=0, limit=1)
                    self._check(deadline)
                    if stats != {'scanned': 1, 'dispatched': 1, 'skipped_active': 0, 'failed': 0}:
                        _reject()
            elif replacement is not None:
                snapshot = self._snapshot(origin.request.job_id, deadline)
                self._same_origin(snapshot, origin, versions=False)
                if snapshot.token == replacement.token and snapshot.embedding_status == 'succeeded':
                    self._b_commit(snapshot, origin, replacement)
                    # Let B's ordinary dedup/routing finish before freezing
                    # candidate versions. UI is still gated by absent proof.
                    if snapshot.ready_for_review:
                        with self._lock:
                            self._committed = snapshot
                        return
            self._wake.wait(min(POLL_SECONDS, max(0.0, deadline - time.monotonic())))

    def _unchanged(self, snapshot: _Snapshot, committed: _Snapshot, origin: _Origin,
                   replacement: _Replacement, *, formal: bool = False) -> None:
        self._b_commit(snapshot, origin, replacement)
        if snapshot.vectors != committed.vectors:
            _reject()
        for current, before in zip(snapshot.candidates, committed.candidates):
            if current.id != before.id:
                _reject()
            if current.order != before.order:
                _reject()
            if current.fingerprint != before.fingerprint:
                _reject()
            if current.content_hash != before.content_hash:
                _reject()
            if (current.version < before.version if formal else current.version != before.version):
                _reject()

    def _formal(self, snapshot: _Snapshot, origin: _Origin) -> dict | None:
        if (len(snapshot.questions) > 2 or len(snapshot.relations) > 2
                or len(snapshot.formal_vectors) > 2):
            _reject()
        if len(snapshot.relations) != 2:
            return None
        if (len(snapshot.questions) != 2 or len(snapshot.formal_vectors) != 2
                or snapshot.candidate_statuses != ('approved', 'approved')):
            _reject()
        questions = dict(snapshot.questions)
        vectors = {row.question_id: row for row in snapshot.formal_vectors}
        if (len(questions) != 2 or len(vectors) != 2
                or len({row.id for row in snapshot.vectors + snapshot.formal_vectors}) != 4):
            _reject()
        question_ids, relation_ids = [], []
        for candidate, relation, source in zip(snapshot.candidates, snapshot.relations, snapshot.vectors):
            relation_id, paper_id, job_id, candidate_id, question_id, order = relation
            if (paper_id != origin.paper_id or job_id != origin.request.job_id
                    or candidate_id != candidate.id or order != candidate.order
                    or question_id not in questions or question_id not in vectors
                    or questions[question_id] != candidate.content_hash
                    or vectors[question_id].candidate_id is not None
                    or vectors[question_id].payload() != source.payload()):
                _reject()
            question_ids.append(question_id)
            relation_ids.append(relation_id)
        if len(set(question_ids)) != 2 or len(set(relation_ids)) != 2:
            _reject()
        return {'question_ids': question_ids, 'paper_question_ids': relation_ids,
                'formal_question_count': 2, 'paper_question_count': 2,
                'formal_vector_count': 2, 'formal_vectors_match_b': True}

    def _postrun(self, sender=None, task_id=None, task=None, args=None, kwargs=None,
                 state=None, **_ignored) -> None:
        with self._lock:
            origin = self._origin
            if origin is None or task_id != origin.request.task_id:
                return
            committed, replacement = self._committed, self._replacement
            returned, observing = self._transport_returned, self._observing
            self._observing = True
        try:
            identity = self._request(task)
            if sender is not self._task:
                _reject()
            if state != 'SUCCESS':
                _reject()
            if identity != origin.request:
                _reject()
            if observing:
                _reject()
            if not returned:
                _reject()
            if committed is None:
                _reject()
            if replacement is None:
                _reject()
            if type(args) not in (tuple, list):
                _reject()
            if list(args) != [origin.request.job_id]:
                _reject()
            if type(kwargs) is not dict:
                _reject()
            if kwargs:
                _reject()
            deadline = time.monotonic() + FORMAL_SECONDS
            snapshot = self._snapshot(origin.request.job_id, deadline)
            self._unchanged(snapshot, committed, origin, replacement)
            proof = {'phase': 'takeover_complete', 'job_id': origin.request.job_id,
                     'candidate_ids': [row.id for row in origin.candidates],
                     'task_ids': [origin.request.task_id, replacement.request.task_id],
                     'candidate_count': 2, 'candidate_vector_count': 2,
                     'lease_expired': True, 'broker_dispatched': True, 'attempt_replaced': True,
                     'b_vectors_committed': True, 'a_run_returned': True, 'candidate_vectors_unchanged': True}
            from e2e_control import report_import_takeover
            self._check(deadline)
            report_import_takeover(proof)
            self._check(deadline)
            while True:
                snapshot = self._snapshot(origin.request.job_id, deadline, formal=True)
                self._unchanged(snapshot, committed, origin, replacement, formal=True)
                formal = self._formal(snapshot, origin)
                if formal is not None:
                    self._check(deadline)
                    report_import_takeover({**proof, 'phase': 'formal_complete', **formal})
                    self._check(deadline)
                    return
                self._wake.wait(min(POLL_SECONDS, max(0.0, deadline - time.monotonic())))
        except Exception as error:
            # Celery swallows ordinary signal exceptions. Fixed failure + no
            # proof is observable to the frontend; never fall back to success.
            try:
                self._backend._record_failure_evidence(error)
            except BaseException:
                pass
            self._abort()


def install_import_takeover(*, live):
    """Install once, only after the two fixture seams are live in this worker."""
    global _coordinator
    if _coordinator is not None:
        _reject()
    candidate = _Coordinator(live)
    try:
        candidate.install()
    except Exception:
        _reject()
    _coordinator = candidate
    return candidate


def require_import_takeover():
    if _coordinator is None:
        _reject()
    _coordinator.check_live()
    return _coordinator


def rollback_import_takeover(candidate) -> None:
    global _coordinator
    if candidate is not None and _coordinator is candidate:
        candidate.rollback_installation()
        _coordinator = None


def embedding_payload(encoded: bytes) -> dict:
    """Bounded, value-free decoding of the actual fixture HTTP body."""
    try:
        if type(encoded) is not bytes or not encoded or len(encoded) > _MAX_BODY:
            _reject()
        value = json.loads(encoded)
        if type(value) is not dict:
            _reject()
        return value
    except Exception:
        _reject()
