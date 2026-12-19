"""Offline acceptance for the fixed worker-takeover observation module.

Every child process below runs with ``-I -B`` and an audit hook that forbids
sockets, subprocesses and filesystem writes, so nothing here can reach a real
database, broker, HTTP endpoint, browser or application port.

What is real: the frozen ``scripts/e2e_import_takeover.py`` implementation, the
real ``app`` models/enums/fixture builder, the real Celery task object and
request stack, real threads/locks/events and real ``httpx`` request/response
objects.

What is simulated: the worker backend grant/context supplier and settings seal
(the same generic test seal already used by the transport unit tests), the
database session factory (in-memory read plans instead of PostgreSQL), the
worker lease owner/lifetime probes, and the reconciler's dispatch side effect
(no broker publication). Consequently these tests prove the observation
contract, not PostgreSQL row locking, not broker delivery and not a live worker.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

from tests.offline_fork_runner import ModuleChildPrefetcher, run_isolated_python

_PREFETCHER = ModuleChildPrefetcher(
    __file__,
    skip_methods=("test_module_source_imports_only_the_standard_library",),
)
if "pytest" in sys.modules:
    _prefetch_takeover_children = _PREFETCHER.pytest_fixture()

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
SCRIPTS = REPO / "scripts"
TAKEOVER = SCRIPTS / "e2e_import_takeover.py"
CASE = "import_worker_takeover"

_PRELUDE = f"""
import json
import os
import socket
import sys
sys.path[:0] = [{str(BACKEND)!r}, {str(SCRIPTS)!r}, {str(BACKEND / 'tests')!r}]

def deny_mutation_and_network(event, args):
    if event in ('socket.connect', 'socket.bind', 'socket.getaddrinfo', 'subprocess.Popen',
                 'os.system', 'os.fork', 'os.mkdir', 'os.remove', 'os.rmdir', 'os.rename'):
        raise AssertionError('operational_io_forbidden')
    if event == 'open':
        mode, flags = args[1], args[2]
        if (isinstance(mode, str) and any(value in mode for value in 'wax+')) or (
            isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)):
            raise AssertionError('filesystem_write_forbidden')

sys.addaudithook(deny_mutation_and_network)
"""


def _execute_takeover_child(body: str, cold: bool) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory(prefix="mathagent-takeover-unit-") as directory:
        environment = {
            "PATH": "/usr/bin:/bin", "HOME": directory, "TMPDIR": directory,
            "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
            "ENV": "testing", "AUTH_BYPASS_FOR_TEST": "0", "E2E_FAKE_CASES": CASE,
        }
        source = textwrap.dedent(_PRELUDE) + "\n" + textwrap.dedent(body)
        if cold:
            return subprocess.run(
                [sys.executable, "-I", "-B", "-c", source],
                cwd=directory, env=environment, text=True, capture_output=True, timeout=60,
            )
        return run_isolated_python(
            source,
            cwd=directory, env=environment, timeout=60,
        )


def _child(body: str, *, cold: bool = False) -> dict:
    result = _PREFETCHER.run_cached((body, cold), lambda: _execute_takeover_child(body, cold))
    if result.returncode:
        raise AssertionError("Private unit child failed:\n" + result.stdout + result.stderr)
    return json.loads(result.stdout)


# Simulated layer: grant/context supplier, settings seal comparison, session
# factory, lease probes and the reconciler dispatch side effect only.
_SIMULATED = r'''
import copy
import threading
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx

from app import _isolated_settings as isolated

VALUES = {
    'POSTGRES_USER': 'unused', 'POSTGRES_PASSWORD': 'unused', 'POSTGRES_DB': 'questionbank',
    'DATABASE_URL_SYNC': 'postgresql+psycopg2://unused:unused@127.0.0.1:1/questionbank',
    'DATABASE_URL_ASYNC': 'postgresql+asyncpg://unused:unused@127.0.0.1:1/questionbank',
    'REDIS_URL': 'redis://127.0.0.1:1/15', 'STORAGE_ROOT': '/tmp/never-created-storage',
    'JWT_SECRET': 'unit-only-not-production-secret' * 2, 'AUTH_BYPASS_FOR_TEST': '0', 'ENV': 'test',
    'MODEL_HUB_SPLIT_REDIS_URL': 'redis://127.0.0.1:1/15',
    'MODEL_HUB_SPLIT_REDIS_PREFIX': 'unit-only-takeover',
}
isolated.arm(VALUES)

import e2e_backend as backend
backend._PURPOSE = 'worker'

GRANT = {
    'run_id': 'a' * 32,
    'capability': {'ownership_nonce': 'b' * 64, 'postgres': {'password': 'c' * 64},
                   'redis': {'password': 'd' * 64}},
    'fake_cases': 'import_worker_takeover', 'fake_port': 19090,
    'fake_url': 'http://127.0.0.1:19090/v1', 'metadata': False, 'auth_bypass': '0',
    'db_host': '127.0.0.1', 'db_port': 1, 'redis_host': '127.0.0.1', 'redis_port': 2,
}

import e2e_import_takeover as takeover
import e2e_fake_model_app as fake_model
import e2e_control
import app.database as database
import app.tasks.parse_tasks as parse
from app.services.imports import worker_leases
from app.services.imports.stages import embed
from app.tasks.import_pipeline import dispatcher as pipeline_dispatcher
from app.models import (CandidateStatus, ImportJob, ImportJobStage, ImportJobStatus, PaperQuestion,
                        Question, QuestionCandidate, QuestionEmbedding, QuestionType)


def rejected(call):
    try:
        call()
    except RuntimeError as exc:
        assert str(exc) == takeover._ERROR, str(exc)
        assert exc.__cause__ is None
        assert exc.__suppress_context__ is True
        return
    raise AssertionError('call did not raise the fixed observation error')


RECONCILE = (
    "def reconcile_import_jobs(db, *, dispatcher=None, now=None, minimum_age_seconds=60, limit=100):\n"
    "    _HARNESS_CALLS.append((minimum_age_seconds, limit))\n"
    "    _HARNESS_EVENT.set()\n"
    "    return {'scanned': 1, 'dispatched': 1, 'skipped_active': 0, 'failed': 0}\n"
)


class FakeDB:
    def __init__(self, plan):
        self.plan = plan
        self.connections = []
        self.rolled_back = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def connection(self, **kwargs):
        self.connections.append(kwargs)

    def rollback(self):
        self.rolled_back = True

    def _next(self, query):
        entity = query.column_descriptions[0]['entity']
        assert self.plan, 'read plan exhausted for %r' % (entity,)
        expected, value = self.plan.pop(0)
        assert expected is entity, (expected, entity)
        return value

    def scalar(self, query):
        return self._next(query)

    def scalars(self, query):
        value = self._next(query)
        return SimpleNamespace(all=lambda: list(value))


class Wake:
    def __init__(self):
        self.event = threading.Event()

    def wait(self, timeout):
        assert 0 <= timeout <= takeover.POLL_SECONDS, timeout
        return self.event.wait(10)

    def set(self):
        self.event.set()


class Harness:
    def __init__(self, plans=()):
        self.plans = deque(list(plan) for plan in plans)
        self.reads = []
        self.dbs = []
        self.reconcile_calls = []
        self.reconcile_event = threading.Event()
        self.reports = []
        self.owner = str(uuid.uuid4())
        self.coordinator = None
        self.original = {}

    def session_factory(self, **kwargs):
        assert self.plans, 'read plan exhausted'
        plan = list(self.plans.popleft())
        db = FakeDB(plan)
        self.dbs.append(db)
        self.reads.append((kwargs, plan))
        return db

    def prepare(self):
        self.original = {
            'database': database.SyncSessionLocal,
            'owner': worker_leases.attempt_owner,
            'lifetime': worker_leases.require_isolated_worker_lifetime,
            'reconcile': parse.reconcile_import_jobs,
            'report': e2e_control.report_import_takeover,
            'purpose': backend._PURPOSE,
            'context': backend.require_backend_context,
            'settings': backend._settings,
        }
        database.SyncSessionLocal = self.session_factory
        worker_leases.attempt_owner = lambda: self.owner
        worker_leases.require_isolated_worker_lifetime = lambda: None
        parse._HARNESS_CALLS = self.reconcile_calls
        parse._HARNESS_EVENT = self.reconcile_event
        exec(RECONCILE, vars(parse))
        e2e_control.report_import_takeover = (
            lambda proof: self.reports.append(copy.deepcopy(proof)))
        backend._PURPOSE = 'worker'
        backend.require_backend_context = lambda: copy.deepcopy(GRANT)
        backend._settings = lambda supplied: dict(VALUES)

    def install(self, live=None):
        self.prepare()
        self.coordinator = takeover.install_import_takeover(live=live or (lambda: None))
        self.coordinator._wake = Wake()
        return self.coordinator

    def close(self):
        if self.coordinator is not None:
            takeover.rollback_import_takeover(self.coordinator)
            self.coordinator = None
        database.SyncSessionLocal = self.original['database']
        worker_leases.attempt_owner = self.original['owner']
        worker_leases.require_isolated_worker_lifetime = self.original['lifetime']
        parse.reconcile_import_jobs = self.original['reconcile']
        e2e_control.report_import_takeover = self.original['report']
        backend._PURPOSE = self.original['purpose']
        backend.require_backend_context = self.original['context']
        backend._settings = self.original['settings']

    def push(self, task_id, job_id):
        import celery
        self.coordinator._task.push_request(
            id=task_id, args=[job_id], kwargs={}, called_directly=False, is_eager=False)
        celery._state.push_current_task(self.coordinator._task)

    def pop(self):
        import celery
        self.coordinator._task.pop_request()
        celery._state.pop_current_task()

    @staticmethod
    def request(body):
        return httpx.Request('POST', GRANT['fake_url'] + '/embeddings',
                             content=json.dumps(body).encode(),
                             headers={'content-type': 'application/json'})

    def response(self, body):
        request = self.request(body)
        return httpx.Response(200, headers={'content-type': 'application/json'},
                              content=json.dumps(fake_model._embedding_request(body)).encode(),
                              request=request)
'''


class ModuleBoundaryOfflineTests(unittest.TestCase):
    def test_module_source_imports_only_the_standard_library(self) -> None:
        tree = ast.parse(TAKEOVER.read_text(encoding="utf-8"))
        roots = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots.add(node.module.split(".")[0])
        # Only module scope decides cold import cost; application imports stay
        # inside the functions that run after the worker seams are live.
        self.assertEqual(roots, {
            "__future__", "contextlib", "dataclasses", "datetime", "hashlib", "json",
            "math", "re", "struct", "threading", "time", "uuid",
        })

    def test_cold_import_has_constants_and_no_application_modules(self) -> None:
        payload = _child("""
import json
import sys
import e2e_import_takeover as takeover

assert takeover.CASE == 'import_worker_takeover'
assert takeover.LEASE_SECONDS == 8
assert takeover.GATE_SECONDS == 20
assert takeover.FORMAL_SECONDS == 150
assert takeover.POLL_SECONDS == 0.250
assert takeover.DIMENSION == 1024
assert takeover._MAX_BODY == 524288
assert takeover._coordinator is None
for name in ('app', 'app.config', 'app.database', 'app.models', 'app.tasks.parse_tasks',
             'e2e_backend', 'e2e_control', 'httpx'):
    assert name not in sys.modules, name
print(json.dumps({'cold': True}))
""", cold=True)
        self.assertEqual(payload, {"cold": True})


class GuardContractOfflineTests(unittest.TestCase):
    def test_require_payload_and_rollback_reject_without_installation(self) -> None:
        payload = _child(_SIMULATED + """
rejected(takeover.require_import_takeover)
takeover.rollback_import_takeover(object())
assert takeover._coordinator is None
for value in (None, b'', b'[]', b'null', b'"text"', b'{"a":', b'x' * 524289,
              bytearray(b'{}'), '{}', 1):
    rejected(lambda value=value: takeover.embedding_payload(value))
assert takeover.embedding_payload(b'{"a": 1}') == {'a': 1}
print(json.dumps({'guards': True}))
""")
        self.assertEqual(payload, {"guards": True})

    def test_identifiers_digests_stamps_and_vector_payload_are_strict(self) -> None:
        payload = _child(_SIMULATED + """
import hashlib
import math
import struct

value = uuid.uuid4()
assert takeover._id(value) == str(value)
assert takeover._id(str(value)) == str(value)
for bad in (str(uuid.uuid1()), uuid.uuid1(), str(value).upper(), value.hex, 7, None,
            str(value) + ' '):
    rejected(lambda bad=bad: takeover._id(bad))

zeros = [0.0] * 1024
assert takeover._digest(zeros) == hashlib.sha256(struct.pack('<1024f', *zeros)).hexdigest()
assert takeover._digest([1.5] * 1024) == hashlib.sha256(
    struct.pack('<1024f', *([1.5] * 1024))).hexdigest()
for bad in (zeros[:-1], zeros + [0.0], [True] + zeros[1:], [math.inf] + zeros[1:],
            [math.nan] + zeros[1:], [object()] + zeros[1:]):
    rejected(lambda bad=bad: takeover._digest(bad))

stamp = takeover._stamp('2024-01-02T03:04:05+00:00')
assert stamp.tzinfo is not None and stamp.year == 2024
for bad in ('2024-01-02T03:04:05', 'not-a-stamp', 1700000000, None, ''):
    rejected(lambda bad=bad: takeover._stamp(bad))

vector = takeover._Vector('7' * 8 + '-0000-4000-8000-' + '7' * 12, None, None,
                          'model-x', 1024, 'float', 'version-x', 'a' * 64, 'b' * 64)
assert vector.payload() == ('model-x', 1024, 'float', 'version-x', 'a' * 64, 'b' * 64)
print(json.dumps({'strict': True}))
""")
        self.assertEqual(payload, {"strict": True})


class InstallationOfflineTests(unittest.TestCase):
    def test_installation_rejections_leave_no_lease_or_signal_residue(self) -> None:
        payload = _child(_SIMULATED + """
from celery.signals import task_postrun

harness = Harness()
harness.prepare()
base = copy.deepcopy(GRANT)
baseline = len(task_postrun.receivers)

def expect(purpose='worker', ttl=300):
    backend._PURPOSE = purpose
    embed.ATTEMPT_LEASE_SECONDS = ttl
    before = len(task_postrun.receivers)
    rejected(lambda: takeover.install_import_takeover(live=lambda: None))
    assert takeover._coordinator is None
    assert len(task_postrun.receivers) == before, 'signal leaked on rejection'
    assert embed.ATTEMPT_LEASE_SECONDS == ttl, 'lease constant mutated on rejection'
    backend._PURPOSE = 'worker'
    embed.ATTEMPT_LEASE_SECONDS = 300

def with_grant(**changes):
    GRANT.clear()
    GRANT.update(copy.deepcopy(base))
    GRANT.update(changes)
    expect()
    GRANT.clear()
    GRANT.update(copy.deepcopy(base))

for purpose in (None, 'api', 'setup', 'frontend', ''):
    expect(purpose=purpose)
expect(ttl=301)
with_grant(fake_cases='import_pipeline')
with_grant(fake_cases='import_worker_takeover_v2')
with_grant(fake_cases='import_worker_takeover,import_pipeline')
with_grant(fake_cases=['import_worker_takeover'])
with_grant(metadata=True)
with_grant(auth_bypass='1')
with_grant(auth_bypass=None)

original_settings = backend._settings
backend._settings = lambda supplied: dict(VALUES, ENV='different')
expect()
backend._settings = original_settings

original_current = isolated.current
isolated.current = lambda: None
expect()
isolated.current = original_current

assert len(task_postrun.receivers) == baseline
assert embed.ATTEMPT_LEASE_SECONDS == 300
harness.close()
print(json.dumps({'rejected': True, 'receivers': baseline}))
""")
        self.assertEqual(payload["rejected"], True)

    def test_installation_lifecycle_is_symmetric(self) -> None:
        payload = _child(_SIMULATED + """
from celery.signals import task_postrun

harness = Harness()
baseline = len(task_postrun.receivers)
coordinator = harness.install()
assert embed.ATTEMPT_LEASE_SECONDS == 8
assert len(task_postrun.receivers) == baseline + 1
assert takeover.require_import_takeover() is coordinator
assert takeover._coordinator is coordinator
harness.close()
assert embed.ATTEMPT_LEASE_SECONDS == 300
assert len(task_postrun.receivers) == baseline
assert takeover._coordinator is None
rejected(takeover.require_import_takeover)
print(json.dumps({'lifecycle': True}))
""")
        self.assertEqual(payload, {"lifecycle": True})

    def test_failed_install_rolls_back_before_raising(self) -> None:
        payload = _child(_SIMULATED + """
from celery.signals import task_postrun

harness = Harness()
harness.prepare()
baseline = len(task_postrun.receivers)

def failing_live():
    raise RuntimeError(takeover._ERROR)

rejected(lambda: takeover.install_import_takeover(live=failing_live))
assert takeover._coordinator is None
assert embed.ATTEMPT_LEASE_SECONDS == 300
assert len(task_postrun.receivers) == baseline
harness.close()
print(json.dumps({'residue': True}))
""")
        self.assertEqual(payload, {"residue": True})

    def test_every_live_check_is_revalidated_after_installation(self) -> None:
        payload = _child(_SIMULATED + """
from celery.signals import task_postrun

harness = Harness()
coordinator = harness.install()
assert takeover.require_import_takeover() is coordinator

def drift(attribute, value, restore):
    original = getattr(attribute[0], attribute[1])
    setattr(attribute[0], attribute[1], value)
    try:
        rejected(takeover.require_import_takeover)
    finally:
        setattr(attribute[0], attribute[1], restore)

drift((backend, '_PURPOSE'), 'api', 'worker')
original_context = backend.require_backend_context
backend.require_backend_context = lambda: dict(GRANT, fake_cases='import_pipeline')
rejected(takeover.require_import_takeover)
backend.require_backend_context = original_context
GRANT['metadata'] = True
rejected(takeover.require_import_takeover)
GRANT['metadata'] = False
GRANT['auth_bypass'] = '1'
rejected(takeover.require_import_takeover)
GRANT['auth_bypass'] = '0'
GRANT['run_id'] = 'e' * 32
rejected(takeover.require_import_takeover)
GRANT['run_id'] = 'a' * 32
drift((embed, 'ATTEMPT_LEASE_SECONDS'), 300, 8)
drift((embed, 'ATTEMPT_LEASE_SECONDS'), True, 8)

def replacement(*args, **kwargs):
    return None

drift((embed, 'run_embedding'), replacement, embed.run_embedding)
drift((embed, '_claim'), replacement, embed._claim)
drift((parse, '_job_requires_dispatch'), replacement, parse._job_requires_dispatch)
original_runner = pipeline_dispatcher._RUNNERS['embedding']
pipeline_dispatcher._RUNNERS['embedding'] = replacement
rejected(takeover.require_import_takeover)
pipeline_dispatcher._RUNNERS['embedding'] = original_runner
original_current = isolated.current
isolated.current = lambda: None
rejected(takeover.require_import_takeover)
isolated.current = original_current
original_settings = backend._settings
backend._settings = lambda supplied: dict(VALUES, ENV='different')
rejected(takeover.require_import_takeover)
backend._settings = original_settings
original_live = coordinator._transport_live
coordinator._transport_live = lambda: takeover._reject()
rejected(takeover.require_import_takeover)
coordinator._transport_live = original_live
original_task_run = coordinator._task_run
coordinator._task_run = object()
rejected(takeover.require_import_takeover)
coordinator._task_run = original_task_run
assert takeover.require_import_takeover() is coordinator
harness.close()
print(json.dumps({'drift': True}))
""")
        self.assertEqual(payload, {"drift": True})


class RequestBindingOfflineTests(unittest.TestCase):
    def test_only_the_real_broker_invocation_binds(self) -> None:
        payload = _child(_SIMULATED + """
import celery

harness = Harness()
coordinator = harness.install()
job_id = str(uuid.uuid4())
task_id = str(uuid.uuid4())

def expect_rejected(**request):
    coordinator._task.push_request(**{'id': task_id, 'args': [job_id], 'kwargs': {},
                                      'called_directly': False, 'is_eager': False, **request})
    celery._state.push_current_task(coordinator._task)
    try:
        rejected(lambda: coordinator._request())
    finally:
        coordinator._task.pop_request()
        celery._state.pop_current_task()

expect_rejected(called_directly=True)
expect_rejected(called_directly=None)
expect_rejected(is_eager=True)
expect_rejected(args=[])
expect_rejected(args=[job_id, job_id])
expect_rejected(args=job_id)
expect_rejected(args=None)
expect_rejected(kwargs={'job_id': job_id})
expect_rejected(args=['not-a-uuid'])
expect_rejected(id='not-a-uuid')
expect_rejected(id=str(uuid.uuid1()))

coordinator._task.push_request(id=task_id, args=[job_id], kwargs={},
                               called_directly=False, is_eager=False)
celery._state.push_current_task(coordinator._task)
try:
    request = coordinator._request()
    assert request.job_id == job_id
    assert request.task_id == task_id
    assert request.thread_id == threading.get_ident()
finally:
    coordinator._task.pop_request()
    celery._state.pop_current_task()

rejected(lambda: coordinator._request(object()))
harness.close()
print(json.dumps({'binding': True}))
""")
        self.assertEqual(payload, {"binding": True})


class ResponsePreconditionOfflineTests(unittest.TestCase):
    def test_an_unacceptable_response_never_reads_the_database(self) -> None:
        payload = _child(_SIMULATED + """
import celery

job_id = str(uuid.uuid4())
task_id = str(uuid.uuid4())
texts = ['first stem', 'second stem']
body = {'model': fake_model.EMBEDDING_MODEL, 'input': texts}
payload = fake_model._embedding_request(body)

def attempt(mutate):
    harness = Harness()
    coordinator = harness.install()
    coordinator._task.push_request(id=task_id, args=[job_id], kwargs={},
                                   called_directly=False, is_eager=False)
    celery._state.push_current_task(coordinator._task)
    try:
        request, response, supplied = mutate()
        rejected(lambda: coordinator.embedding_response(request, response, supplied))
        assert harness.reads == [], 'database was read before validation'
        assert coordinator._failed is True
    finally:
        coordinator._task.pop_request()
        celery._state.pop_current_task()
        harness.close()

def bad_status():
    request = Harness.request(body)
    return request, httpx.Response(500, content=b'{}', request=request), payload

def oversized():
    request = httpx.Request('POST', GRANT['fake_url'] + '/embeddings',
                            content=b'x' * 524289, headers={'content-type': 'application/json'})
    return request, httpx.Response(200, content=b'{}', request=request), payload

def not_a_dict():
    return Harness.request(body), Harness().response(body), []

def tampered():
    changed = copy.deepcopy(payload)
    changed['data'][0]['embedding'][0] = 9.0
    return Harness.request(body), Harness().response(body), changed

def wrong_arity():
    one = {'model': fake_model.EMBEDDING_MODEL, 'input': ['first stem']}
    return Harness.request(one), Harness().response(one), fake_model._embedding_request(one)

def not_json():
    request = httpx.Request('POST', GRANT['fake_url'] + '/embeddings',
                            content=b'{', headers={'content-type': 'application/json'})
    return request, httpx.Response(200, content=b'{}', request=request), payload

for mutate in (bad_status, oversized, not_a_dict, tampered, wrong_arity, not_json):
    attempt(mutate)
print(json.dumps({'preconditions': True}))
""")
        self.assertEqual(payload, {"preconditions": True})


class TakeoverFlowOfflineTests(unittest.TestCase):
    def test_lease_expiry_takeover_then_formal_completion(self) -> None:
        payload = _child(_SIMULATED + """
import celery

job_id = str(uuid.uuid4())
paper_id = str(uuid.uuid4())
A_task = str(uuid.uuid4())
B_task = str(uuid.uuid4())
A_token = str(uuid.uuid4())
B_token = str(uuid.uuid4())
owner = str(uuid.uuid4())
now = datetime.now(timezone.utc)
binding = {'batch_size': 16, 'max_concurrency': 1, 'timeout_seconds': 30, 'max_attempts': 1,
           'api_path': '/embeddings', 'model_name': fake_model.EMBEDDING_MODEL,
           'embedding_version': 'question-v1:binding:' + str(uuid.uuid4())}
qtype = QuestionType.choice
c1 = SimpleNamespace(id=uuid.uuid4(), import_job_id=uuid.UUID(job_id), source_order=1, version=1,
                     content_fingerprint='1' * 64, question_type=qtype, stem_text='first stem',
                     options_json={'A': 'one'}, formulas={}, status=CandidateStatus.approved)
c2 = SimpleNamespace(id=uuid.uuid4(), import_job_id=uuid.UUID(job_id), source_order=2, version=1,
                     content_fingerprint='2' * 64, question_type=qtype, stem_text='second stem',
                     options_json={'B': 'two'}, formulas={}, status=CandidateStatus.approved)
texts = [embed.build_embedding_text(embed._vector_content(row)) for row in (c1, c2)]
body = {'model': fake_model.EMBEDDING_MODEL, 'input': texts}
payload = fake_model._embedding_request(body)
hashes = [embed.embedding_content_hash(embed._vector_content(row)) for row in (c1, c2)]

def vector_row(candidate, index, question_id=None):
    return SimpleNamespace(
        id=uuid.uuid4(), question_id=question_id,
        candidate_id=None if question_id else candidate.id,
        embedding_model=fake_model.EMBEDDING_MODEL, embedding_dimension=1024,
        output_dtype='float', embedding_version=binding['embedding_version'],
        content_hash=hashes[index],
        embedding=payload['data'][index]['embedding'][:-1] + [0.5])

def state(token, status):
    return {'status': status, 'attempt_token': token, 'attempt_owner': owner,
            'attempt_expires_at': (now - timedelta(seconds=5)).isoformat(),
            'binding_snapshot': dict(binding)}

def job(status, token, succeeded=False):
    return SimpleNamespace(id=uuid.UUID(job_id), paper_id=uuid.UUID(paper_id),
                           cancel_requested=False, error_code=None, error_detail=None,
                           retry_count=0, status=status, current_stage=ImportJobStage.embedding,
                           updated_at=now - timedelta(seconds=60),
                           stage_states={'embedding': state(token, 'succeeded' if succeeded else 'running'),
                                         'ai_review': {'status': 'succeeded'},
                                         **({'routing': {'status': 'succeeded'}} if succeeded else {})},
                           stage_outputs=({'question_review': {'status': 'pending'}} if succeeded else {}))

v1, v2 = vector_row(c1, 0), vector_row(c2, 1)
q1 = SimpleNamespace(id=uuid.uuid4(), created_by_job_id=uuid.UUID(job_id), question_type=qtype,
                     stem_text=c1.stem_text, options_json=c1.options_json, formulas=c1.formulas)
q2 = SimpleNamespace(id=uuid.uuid4(), created_by_job_id=uuid.UUID(job_id), question_type=qtype,
                     stem_text=c2.stem_text, options_json=c2.options_json, formulas=c2.formulas)
r1 = SimpleNamespace(id=uuid.uuid4(), paper_id=uuid.UUID(paper_id), linked_by_job_id=uuid.UUID(job_id),
                     candidate_id=c1.id, question_id=q1.id, source_order=1)
r2 = SimpleNamespace(id=uuid.uuid4(), paper_id=uuid.UUID(paper_id), linked_by_job_id=uuid.UUID(job_id),
                     candidate_id=c2.id, question_id=q2.id, source_order=2)
fv1, fv2 = vector_row(c1, 0, question_id=q1.id), vector_row(c2, 1, question_id=q2.id)

harness = Harness([
    [(ImportJob, job(ImportJobStatus.running, A_token)), (QuestionCandidate, [c1, c2]),
     (QuestionEmbedding, [])],
    [(ImportJob, job(ImportJobStatus.running, A_token)), (QuestionCandidate, [c1, c2]),
     (QuestionEmbedding, []), (ImportJob, [job(ImportJobStatus.running, A_token)])],
    [],
    [(ImportJob, job(ImportJobStatus.running, B_token)), (QuestionCandidate, [c1, c2]),
     (QuestionEmbedding, [])],
    [(ImportJob, job(ImportJobStatus.succeeded, B_token, True)), (QuestionCandidate, [c1, c2]),
     (QuestionEmbedding, [v1, v2])],
    [(ImportJob, job(ImportJobStatus.succeeded, B_token, True)), (QuestionCandidate, [c1, c2]),
     (QuestionEmbedding, [v1, v2])],
    [(ImportJob, job(ImportJobStatus.succeeded, B_token, True)), (QuestionCandidate, [c1, c2]),
     (QuestionEmbedding, [v1, v2]), (Question, [q1, q2]), (PaperQuestion, [r1, r2]),
     (QuestionEmbedding, [fv1, fv2])],
])
harness.owner = owner
coordinator = harness.install()
results = {}

def worker_a():
    harness.push(A_task, job_id)
    try:
        response = coordinator.embedding_response(
            Harness.request(body), harness.response(body), copy.deepcopy(payload))
        results['a_tail'] = response.json()['data'][0]['embedding'][-1]
        results['a_status'] = response.status_code
        results['a_model'] = response.json()['model']
        results['a_same_prefix'] = (
            response.json()['data'][1]['embedding'][:-1]
            == payload['data'][1]['embedding'][:-1])
        coordinator._postrun(sender=coordinator._task, task_id=A_task, task=coordinator._task,
                             args=[job_id], kwargs={}, state='SUCCESS')
        results['postrun'] = True
    except BaseException as exc:
        results['error'] = repr(exc)
    finally:
        harness.pop()

thread = threading.Thread(target=worker_a, name='takeover-a')
thread.start()
assert harness.reconcile_event.wait(20), 'reconciler was never invoked'
assert thread.is_alive(), results

harness.push(B_task, job_id)
try:
    response_b = coordinator.embedding_response(
        Harness.request(body), harness.response(body), copy.deepcopy(payload))
    results['b_tail'] = response_b.json()['data'][0]['embedding'][-1]
finally:
    harness.pop()
coordinator._wake.set()
thread.join(20)
assert not thread.is_alive(), 'A did not finish'

assert 'error' not in results, results
assert results['a_tail'] == -0.5, results
assert results['b_tail'] == 0.5, results
assert results['a_status'] == 200, results
assert results['a_model'] == fake_model.EMBEDDING_MODEL, results
assert results['a_same_prefix'] is True, results
assert results['postrun'] is True
assert harness.reconcile_calls == [(0, 1)], harness.reconcile_calls
assert len(harness.reads) == 7, len(harness.reads)
assert [kwargs for kwargs, _plan in harness.reads] == (
    [{'autoflush': False}] * 2 + [{}] + [{'autoflush': False}] * 4), harness.reads
for index, db in enumerate(harness.dbs):
    if index == 2:  # the reconciler's own session, not a read snapshot
        assert db.connections == [] and db.rolled_back is False
        continue
    assert db.connections == [{'execution_options': {
        'isolation_level': 'REPEATABLE READ', 'postgresql_readonly': True}}], db.connections
    assert db.rolled_back is True

assert len(harness.reports) == 2, harness.reports
proof, formal = harness.reports
assert proof == {
    'phase': 'takeover_complete', 'job_id': job_id,
    'candidate_ids': [str(c1.id), str(c2.id)],
    'task_ids': [A_task, B_task],
    'candidate_count': 2, 'candidate_vector_count': 2,
    'lease_expired': True, 'broker_dispatched': True, 'attempt_replaced': True,
    'b_vectors_committed': True, 'a_run_returned': True,
    'candidate_vectors_unchanged': True}, proof
assert formal == {**proof, 'phase': 'formal_complete',
                  'question_ids': [str(q1.id), str(q2.id)],
                  'paper_question_ids': [str(r1.id), str(r2.id)],
                  'formal_question_count': 2, 'paper_question_count': 2,
                  'formal_vector_count': 2, 'formal_vectors_match_b': True}, formal

# A replayed signal for another task is ignored; replaying A's own completion is
# a fixed failure, never a second proof.
harness.push(A_task, job_id)
try:
    coordinator._postrun(sender=coordinator._task, task_id=str(uuid.uuid4()),
                         task=coordinator._task, args=[job_id], kwargs={}, state='SUCCESS')
    assert len(harness.reports) == 2
    rejected(lambda: coordinator._postrun(
        sender=coordinator._task, task_id=A_task, task=coordinator._task,
        args=[job_id], kwargs={}, state='SUCCESS'))
    assert coordinator._failed is True
finally:
    harness.pop()

harness.close()
assert embed.ATTEMPT_LEASE_SECONDS == 300
print(json.dumps({'flow': True, 'reads': 7, 'reports': [proof['phase'], formal['phase']]}))
""")
        self.assertEqual(payload["flow"], True)
        self.assertEqual(payload["reads"], 7)


class TransportWiringOfflineTests(unittest.TestCase):
    def test_worker_installation_wires_and_rolls_back_the_takeover(self) -> None:
        payload = _child(_SIMULATED + """
import e2e_import_transports as transports

harness = Harness()
harness.prepare()
transports.install_import_transports()
coordinator = takeover.require_import_takeover()
assert coordinator is takeover._coordinator
assert embed.ATTEMPT_LEASE_SECONDS == 8
takeover.rollback_import_takeover(coordinator)
assert embed.ATTEMPT_LEASE_SECONDS == 300
assert takeover._coordinator is None
harness.close()
print(json.dumps({'wired': True}))
""")
        self.assertEqual(payload, {"wired": True})

    def test_pipeline_worker_never_imports_the_takeover_module(self) -> None:
        payload = _child("""
import copy
import json
import sys
from app import _isolated_settings as isolated

VALUES = {
    'POSTGRES_USER': 'unused', 'POSTGRES_PASSWORD': 'unused', 'POSTGRES_DB': 'questionbank',
    'DATABASE_URL_SYNC': 'postgresql+psycopg2://unused:unused@127.0.0.1:1/questionbank',
    'DATABASE_URL_ASYNC': 'postgresql+asyncpg://unused:unused@127.0.0.1:1/questionbank',
    'REDIS_URL': 'redis://127.0.0.1:1/15', 'STORAGE_ROOT': '/tmp/never-created-storage',
    'JWT_SECRET': 'unit-only-not-production-secret' * 2, 'AUTH_BYPASS_FOR_TEST': '0', 'ENV': 'test',
    'MODEL_HUB_SPLIT_REDIS_URL': 'redis://127.0.0.1:1/15',
    'MODEL_HUB_SPLIT_REDIS_PREFIX': 'unit-only-takeover',
}
isolated.arm(VALUES)
import e2e_backend as backend
backend._PURPOSE = 'worker'
GRANT = {'run_id': 'a' * 32,
         'capability': {'ownership_nonce': 'b' * 64, 'postgres': {'password': 'c' * 64},
                        'redis': {'password': 'd' * 64}},
         'fake_cases': 'import_pipeline', 'fake_port': 19090,
         'fake_url': 'http://127.0.0.1:19090/v1', 'metadata': False, 'auth_bypass': '0',
         'db_host': '127.0.0.1', 'db_port': 1, 'redis_host': '127.0.0.1', 'redis_port': 2}
backend.require_backend_context = lambda: copy.deepcopy(GRANT)
backend._settings = lambda supplied: dict(VALUES)

import e2e_import_transports as transports
from app.services.imports.stages import embed

transports.install_import_transports()
assert 'e2e_import_takeover' not in sys.modules
assert embed.ATTEMPT_LEASE_SECONDS == 300
print(json.dumps({'isolated': True}))
""")
        self.assertEqual(payload, {"isolated": True})


class SetupGateOfflineTests(unittest.TestCase):
    def test_setup_seeds_configuration_and_source_only_for_the_two_owned_cases(self) -> None:
        payload = _child("""
import asyncio
import io
import os
import sys
import uuid
from contextlib import redirect_stdout
from enum import Enum
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from sqlalchemy.engine import make_url

import e2e_setup

ASYNC_URL = 'postgresql+asyncpg://e2e_user:not-an-actual-password@127.0.0.1:15432/questionbank_e2e'
SYNC_URL = 'postgresql+psycopg2://e2e_user:not-an-actual-password@127.0.0.1:15432/questionbank_e2e'
RUN_ID = '7' * 32
USER_ID = uuid.UUID('12345678-1234-4234-8234-123456789abc')
ROLES = Enum('UserRole', {'admin': 'admin', 'user': 'user'})

def modules(seed):
    identity = ModuleType('app.auth.identity')
    identity.UserRole = ROLES
    identity.Identity = lambda **kwargs: SimpleNamespace(**kwargs)
    store = ModuleType('app.auth.store')
    store.create_user = AsyncMock(return_value=USER_ID)
    seed_module = ModuleType('e2e_import_seed')
    seed_module.seed_import_configuration = seed
    return {'app.auth.identity': identity, 'app.auth.store': store,
            'e2e_import_seed': seed_module}

def create(case):
    seed = AsyncMock()
    session = AsyncMock()
    session.__aenter__.return_value = session
    engine = Mock()
    engine.dispose = AsyncMock()
    grant = {'run_id': RUN_ID, 'fake_cases': case,
             'database_async': ASYNC_URL, 'database_sync': SYNC_URL}
    environment = {'DATABASE_URL_ASYNC': ASYNC_URL, 'DATABASE_URL_SYNC': SYNC_URL}
    with patch.object(e2e_setup, 'require_controlled_runtime', lambda: grant), \
         patch.dict(os.environ, environment), \
         patch('sqlalchemy.ext.asyncio.create_async_engine', Mock(return_value=engine)), \
         patch('sqlalchemy.ext.asyncio.AsyncSession', Mock(return_value=session)), \
         patch.dict(sys.modules, modules(seed)):
        asyncio.run(e2e_setup._create_auth_accounts(make_url(ASYNC_URL), RUN_ID))
    return seed, session

for case in ('import_pipeline', 'import_worker_takeover'):
    seed, session = create(case)
    assert seed.await_count == 1, case
    assert seed.await_args.args[0] is session
    actor = seed.await_args.kwargs['actor']
    assert actor.user_id == USER_ID and actor.role is ROLES.admin

for case in (None, '', 'import', 'IMPORT_WORKER_TAKEOVER', 'import_worker_takeover ',
             'import_worker_takeover_v2', ['import_worker_takeover']):
    seed, _session = create(case)
    assert seed.await_count == 0, case

def main_calls(case):
    calls = []
    source = ModuleType('e2e_import_source')
    source.write_import_source = lambda: calls.append('source')
    grant = {'fake_cases': case}
    with patch.object(e2e_setup, '_require_testing_environment',
                      lambda: (make_url(ASYNC_URL), make_url(SYNC_URL))), \
         patch.object(e2e_setup, '_upgrade_e2e_database', lambda url: calls.append('upgrade')), \
         patch.object(e2e_setup, '_seed_auth_accounts', lambda url: calls.append('seed')), \
         patch.object(e2e_setup, 'require_controlled_runtime', lambda: grant), \
         patch.dict(sys.modules, {'e2e_import_source': source}):
        with redirect_stdout(io.StringIO()):
            e2e_setup.main()
    return calls

for case in ('import_pipeline', 'import_worker_takeover'):
    assert main_calls(case) == ['upgrade', 'seed', 'source'], case
for case in (None, '', 'import_worker_takeover ', 'IMPORT_WORKER_TAKEOVER',
             'import_worker_takeover_v2'):
    assert main_calls(case) == ['upgrade', 'seed'], case
print(json.dumps({'setup': True}))
""")
        self.assertEqual(payload, {"setup": True})


if __name__ == "__main__":
    unittest.main()
