"""Isolated real-tracer probe; SQL, publication and malformed signal inputs are fixtures.

The target coordinator methods are never replaced or redefined. Normal cases use
its actual registered receiver. Malformed cases alter only the signal input seam
or a constructed committed baseline, then call the same bound receiver.
"""
from __future__ import annotations

import contextlib
from dataclasses import replace
import importlib.util
import io
import json
import logging
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
from types import SimpleNamespace


def _parse_argv(argv: list[str]) -> tuple[str, Path, Path, Path, list[str]]:
    if len(argv) >= 6 and argv[1] == '--batch':
        return (
            'batch',
            Path(argv[2]).resolve(strict=True),
            Path(argv[3]).resolve(strict=True),
            Path(argv[4]).resolve(strict=True),
            list(argv[5:]),
        )
    if len(argv) == 7 and argv[1] == '--verify-isolation':
        return (
            'verify_isolation',
            Path(argv[2]).resolve(strict=True),
            Path(argv[3]).resolve(strict=True),
            Path(argv[4]).resolve(strict=True),
            [argv[5], argv[6]],
        )
    if len(argv) == 5:
        return (
            'single',
            Path(argv[1]).resolve(strict=True),
            Path(argv[2]).resolve(strict=True),
            Path(argv[4]).resolve(strict=True),
            [argv[3]],
        )
    raise AssertionError('unexpected probe arguments')


MODE, REPO, SOURCE, ROOT_FIXTURE, SCENARIOS = _parse_argv(sys.argv)
assert ROOT_FIXTURE.is_dir() and stat.S_IMODE(ROOT_FIXTURE.stat().st_mode) == 0o700
assert SOURCE.name == 'e2e_import_takeover.py'
sys.path[:0] = [str(REPO / 'backend'), str(REPO / 'scripts'), str(REPO / 'backend' / 'tests')]

_ALLOWED_ROOT = ROOT_FIXTURE


def own_path(value):
    if not isinstance(value, (str, bytes, os.PathLike)):
        return False
    try:
        path = Path(os.fsdecode(value)).absolute().resolve()
        return path == _ALLOWED_ROOT or _ALLOWED_ROOT in path.parents
    except (OSError, TypeError, ValueError):
        return False


def deny_external_io(event, args):
    if event in ('socket.connect', 'socket.bind', 'socket.getaddrinfo',
                 'subprocess.Popen', 'os.system', 'os.fork', 'os.exec'):
        raise AssertionError('operational_io_forbidden')
    if event == 'open':
        mode, flags = args[1], args[2]
        writing = ((isinstance(mode, str) and any(value in mode for value in 'wax+'))
                   or (isinstance(flags, int) and flags & (
                       os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)))
        if writing and not own_path(args[0]):
            raise AssertionError('external_filesystem_write_forbidden')
    if event in ('os.mkdir', 'os.remove', 'os.rmdir', 'os.chmod', 'os.truncate', 'os.unlink'):
        if not own_path(args[0]):
            raise AssertionError('external_filesystem_mutation_forbidden')
    if event in ('os.rename', 'os.link', 'os.symlink'):
        if not all(own_path(value) for value in args[:2]):
            raise AssertionError('external_filesystem_mutation_forbidden')


sys.addaudithook(deny_external_io)
import test_e2e_import_takeover_offline as suite  # noqa: E402

spec = importlib.util.spec_from_file_location('e2e_import_takeover', SOURCE)
target_module = importlib.util.module_from_spec(spec)
sys.modules['e2e_import_takeover'] = target_module
spec.loader.exec_module(target_module)
# The shared fixture normally runs after its subprocess prelude, which imports json.
fixture_scope = {'__name__': __name__, 'json': json}
exec(suite._SIMULATED, fixture_scope)  # fixed SQL/session/report/lease/context fixtures only
# Explicit aliases keep fixture reuse visible to static tooling; no target method is replaced.
copy = fixture_scope['copy']
uuid = fixture_scope['uuid']
datetime = fixture_scope['datetime']
timedelta = fixture_scope['timedelta']
timezone = fixture_scope['timezone']
backend = fixture_scope['backend']
GRANT = fixture_scope['GRANT']
fake_model = fixture_scope['fake_model']
e2e_control = fixture_scope['e2e_control']
parse = fixture_scope['parse']
embed = fixture_scope['embed']
Harness = fixture_scope['Harness']
CandidateStatus = fixture_scope['CandidateStatus']
ImportJob = fixture_scope['ImportJob']
ImportJobStage = fixture_scope['ImportJobStage']
ImportJobStatus = fixture_scope['ImportJobStatus']
PaperQuestion = fixture_scope['PaperQuestion']
Question = fixture_scope['Question']
QuestionCandidate = fixture_scope['QuestionCandidate']
QuestionEmbedding = fixture_scope['QuestionEmbedding']
QuestionType = fixture_scope['QuestionType']

import celery  # noqa: E402
from celery.app.trace import build_tracer  # noqa: E402
from celery.signals import task_postrun  # noqa: E402
from celery.utils.dispatch import signal as signal_module  # noqa: E402
from app.tasks.celery_app import TraceTask  # noqa: E402

# No formatted Celery output is retained. The real signal logger gets the real
# bounded metadata handler below; task-run failure logging is outside this unit.
for _logger_name in ('celery.app.trace', 'app.tasks.celery_app'):
    _selected = logging.getLogger(_logger_name)
    _selected.handlers.clear()
    _selected.propagate = False
    _selected.disabled = True
signal_logger = signal_module.logger
signal_logger.handlers.clear()
signal_logger.propagate = False
signal_logger.disabled = False
signal_logger.setLevel(logging.ERROR)

SECRET = 'STUB_PRIVATE_VALUE_password_do_not_serialize'
_BASE_ENV = dict(os.environ)
_REAL_RECORDER = backend._record_failure_evidence
_TASK = parse.dispatch_import_job._get_current_object()
assert isinstance(_TASK, TraceTask)
_ORIGINAL_TASK_RUN = _TASK.run

PRE_DISPATCH_GATE_SCENARIOS = {'gate_token', 'gate_recorder_missing',
                               'gate_recorder_exception', 'gate_recorder_baseexception'}
GATE_SCENARIOS = PRE_DISPATCH_GATE_SCENARIOS | {'gate_commit'}
RECORDER_FAILURE_SCENARIOS = {'recorder_missing', 'recorder_exception', 'recorder_baseexception',
                              'gate_recorder_missing', 'gate_recorder_exception',
                              'gate_recorder_baseexception'}
NATIVE_SCENARIOS = {'happy', 'state_failure', 'identity_thread_hop', 'candidate_version',
                    'formal_same', 'formal_rollback', 'report_secret', 'report_baseexception'} | GATE_SCENARIOS


def frames_of(error):
    frames, frame = [], error.__traceback__
    while frame is not None:
        frames.append({'file': Path(frame.tb_frame.f_code.co_filename).name,
                       'function': frame.tb_frame.f_code.co_name, 'line': frame.tb_lineno})
        frame = frame.tb_next
    return frames


def run_scenario(scenario: str, fixture: Path, *, before_run=None, after_run=None) -> dict:
    global _ALLOWED_ROOT
    assert fixture.is_dir() and stat.S_IMODE(fixture.stat().st_mode) == 0o700
    previous_allowed = _ALLOWED_ROOT
    _ALLOWED_ROOT = fixture

    os.environ.clear()
    os.environ.update(_BASE_ENV)
    os.environ['HOME'] = str(fixture)
    os.environ['TMPDIR'] = str(fixture)
    os.environ['POSTRUN_STUB_SECRET'] = SECRET
    os.chdir(fixture)

    stderr_buffer = io.StringIO()
    harness = None
    signal_summary = None
    signal_input_seam = None
    try:
        with contextlib.redirect_stderr(stderr_buffer):
            if before_run is not None:
                before_run(fixture)

            job_id, paper_id = str(uuid.uuid4()), str(uuid.uuid4())
            a_task, b_task = str(uuid.uuid4()), str(uuid.uuid4())
            a_token, b_token, owner = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
            now = datetime.now(timezone.utc)
            binding = {'batch_size': 16, 'max_concurrency': 1, 'timeout_seconds': 30, 'max_attempts': 1,
                       'api_path': '/embeddings', 'model_name': fake_model.EMBEDDING_MODEL,
                       'embedding_version': 'question-v1:binding:' + str(uuid.uuid4())}
            qtype = QuestionType.choice
            candidates = [SimpleNamespace(
                id=uuid.uuid4(), import_job_id=uuid.UUID(job_id), source_order=index + 1, version=1,
                content_fingerprint=str(index + 1) * 64, question_type=qtype,
                stem_text=('first stem', 'second stem')[index],
                options_json={'A': ('one', 'two')[index]}, formulas={}, status=CandidateStatus.approved,
            ) for index in range(2)]
            texts = [embed.build_embedding_text(embed._vector_content(row)) for row in candidates]
            body = {'model': fake_model.EMBEDDING_MODEL, 'input': texts}
            payload = fake_model._embedding_request(body)
            hashes = [embed.embedding_content_hash(embed._vector_content(row)) for row in candidates]

            def later_rows(version):
                return [SimpleNamespace(**{**vars(row), 'version': version}) for row in candidates]

            def vector_row(candidate, index, question_id=None):
                return SimpleNamespace(
                    id=uuid.uuid4(), question_id=question_id,
                    candidate_id=None if question_id else candidate.id,
                    embedding_model=fake_model.EMBEDDING_MODEL, embedding_dimension=1024,
                    output_dtype='float', embedding_version=binding['embedding_version'],
                    content_hash=hashes[index], embedding=payload['data'][index]['embedding'][:-1] + [0.5],
                )

            def job(status, token, succeeded=False):
                return SimpleNamespace(
                    id=uuid.UUID(job_id), paper_id=uuid.UUID(paper_id), cancel_requested=False,
                    error_code=None, error_detail=None, retry_count=0, status=status,
                    current_stage=ImportJobStage.embedding, updated_at=now - timedelta(seconds=60),
                    stage_states={'embedding': {
                        'status': 'succeeded' if succeeded else 'running', 'attempt_token': token,
                        'attempt_owner': owner, 'attempt_expires_at': (now - timedelta(seconds=5)).isoformat(),
                        'binding_snapshot': dict(binding),
                    }, 'ai_review': {'status': 'succeeded'},
                        **({'routing': {'status': 'succeeded'}} if succeeded else {})},
                    stage_outputs={'question_review': {'status': 'pending'}} if succeeded else {},
                )

            vectors = [vector_row(candidate, index) for index, candidate in enumerate(candidates)]
            questions = [SimpleNamespace(
                id=uuid.uuid4(), created_by_job_id=uuid.UUID(job_id), question_type=qtype,
                stem_text=candidate.stem_text, options_json=candidate.options_json, formulas=candidate.formulas,
            ) for candidate in candidates]
            relations = [SimpleNamespace(
                id=uuid.uuid4(), paper_id=uuid.UUID(paper_id), linked_by_job_id=uuid.UUID(job_id),
                candidate_id=candidate.id, question_id=question.id, source_order=candidate.source_order,
            ) for candidate, question in zip(candidates, questions)]
            formal_vectors = [vector_row(candidate, index, question_id=questions[index].id)
                              for index, candidate in enumerate(candidates)]

            def snapshot_plan(version=2, *, formal=False):
                plan = [(ImportJob, job(ImportJobStatus.succeeded, b_token, True)),
                        (QuestionCandidate, later_rows(version)), (QuestionEmbedding, vectors)]
                if formal:
                    plan += [(Question, questions), (PaperQuestion, relations), (QuestionEmbedding, formal_vectors)]
                return plan

            postrun_version = 3 if scenario == 'candidate_version' else 2
            formal_version = 1 if scenario == 'formal_rollback' else (2 if scenario == 'formal_same' else 3)
            # Gate-failure scenarios alter only the plan the real gate observes; _gate and
            # _b_commit themselves still reject, and no target method is replaced.
            gate_plan_token = b_token if scenario in PRE_DISPATCH_GATE_SCENARIOS else a_token
            plans = [
                [(ImportJob, job(ImportJobStatus.running, a_token)), (QuestionCandidate, candidates), (QuestionEmbedding, [])],
                [(ImportJob, job(ImportJobStatus.running, gate_plan_token)), (QuestionCandidate, candidates),
                 (QuestionEmbedding, []), (ImportJob, [job(ImportJobStatus.running, a_token)])],
                [],
                [(ImportJob, job(ImportJobStatus.running, b_token)), (QuestionCandidate, candidates), (QuestionEmbedding, [])],
                ([(ImportJob, job(ImportJobStatus.succeeded, b_token, True)), (QuestionCandidate, later_rows(2)),
                  (QuestionEmbedding, [])] if scenario == 'gate_commit' else snapshot_plan()),
                snapshot_plan(postrun_version), snapshot_plan(formal_version, formal=True),
            ]
            harness = Harness(plans)
            harness.owner = owner
            task = _TASK
            out = {'scenario': scenario, 'signals': [], 'run_trace_flags': [], 'recorded': [],
                   'abort_records': [], 'proof_phases': [], 'input_seam': False}

            root = fixture / ('math-agent-e2e-' + GRANT['run_id'])
            root.mkdir(mode=0o700)
            storage = root / 'storage'
            storage.mkdir(mode=0o700)
            backend._CONTEXT = {'run_id': GRANT['run_id'], 'root': str(root), 'storage': str(storage)}
            evidence_path = storage / 'backend-worker-failure.json'
            error_objects, evidence_history = [], []

            def recording(error):
                error_objects.append(error)
                out['recorded'].append({'error_type': type(error).__name__, 'frames': frames_of(error)})
                if scenario.endswith('recorder_exception'):
                    raise OSError(SECRET)
                if scenario.endswith('recorder_baseexception'):
                    raise KeyboardInterrupt(SECRET)
                _REAL_RECORDER(error)
                if evidence_path.exists():
                    evidence_history.append(evidence_path.read_bytes())

            class SafeSignalCapture(logging.Handler):
                def emit(self, record):
                    if isinstance(record.exc_info, tuple) and isinstance(record.exc_info[1], BaseException):
                        error = record.exc_info[1]
                        out['abort_records'].append({
                            'error_type': type(error).__name__,
                            'frames': frames_of(error),
                            'same_as_first': bool(error_objects and error is error_objects[0]),
                        })

            signal_logger.handlers.clear()
            signal_logger.addHandler(SafeSignalCapture())
            if scenario not in RECORDER_FAILURE_SCENARIOS:
                signal_logger.addHandler(backend._FailureMetadataHandler(level=logging.ERROR))
            backend._record_failure_evidence = recording

            def _signal_summary(sender=None, task_id=None, task=None, **_named):
                request = task.request
                out['signals'].append({'is_a': task_id == a_task, 'sender_is_task': sender is task,
                                       'is_real_current': celery.current_task._get_current_object() is task,
                                       'called_directly': request.called_directly, 'is_eager': request.is_eager,
                                       'request_id_equal': request.id == task_id,
                                       'args_are_bound': request.args == [job_id],
                                       'thread': threading.get_ident()})

            signal_summary = _signal_summary
            task_postrun.connect(signal_summary, weak=False, dispatch_uid='postrun-evidence-summary')

            def transport_a():
                coordinator_ref = harness.coordinator
                if scenario == 'identity_thread_hop':
                    shared = {}

                    def hop():
                        task.push_request(id=a_task, args=[job_id], kwargs={}, called_directly=False, is_eager=False)
                        celery._state.push_current_task(task)
                        try:
                            response = coordinator_ref.embedding_response(
                                Harness.request(body), harness.response(body), copy.deepcopy(payload))
                            shared['tail'] = response.json()['data'][0]['embedding'][-1]
                        except BaseException as error:
                            shared['error_type'] = type(error).__name__
                        finally:
                            celery._state.pop_current_task()
                            task.pop_request()

                    hop_thread = threading.Thread(target=hop, name='postrun-evidence-transport-hop')
                    hop_thread.start()
                    hop_thread.join(15)
                    assert not hop_thread.is_alive(), 'bounded_transport_fixture_did_not_finish'
                    assert 'error_type' not in shared, 'transport_fixture_failed'
                    return shared['tail']
                response = coordinator_ref.embedding_response(
                    Harness.request(body), harness.response(body), copy.deepcopy(payload))
                return response.json()['data'][0]['embedding'][-1]

            def dispatch_body(*_ignored):
                out['run_trace_flags'].append({
                    'is_a': task.request.id == a_task,
                    'active': getattr(task.request, '_dsh_trace_call_active', False) is True,
                    'protected': task.request._protected is True,
                })
                coordinator_ref = harness.coordinator
                if task.request.id == a_task:
                    out['a_tail'] = transport_a()
                    if scenario == 'state_failure':
                        raise RuntimeError(SECRET)
                else:
                    response = coordinator_ref.embedding_response(
                        Harness.request(body), harness.response(body), copy.deepcopy(payload))
                    out['b_tail'] = response.json()['data'][0]['embedding'][-1]
                    coordinator_ref._wake.set()
                return None

            task.run = dispatch_body  # sole SQL/model fixture task body, installed before the target pins it
            coordinator = harness.install()
            if scenario.endswith('recorder_missing'):
                del backend._record_failure_evidence

            def report_secret(_proof):
                local_value = SECRET
                try:
                    raise ValueError(local_value)
                except ValueError as cause:
                    raise ConnectionRefusedError(local_value) from cause

            if scenario == 'report_secret':
                e2e_control.report_import_takeover = report_secret
            elif scenario == 'report_baseexception':
                def report_fatal(_proof):
                    raise KeyboardInterrupt(SECRET)
                e2e_control.report_import_takeover = report_fatal

            candidate_baseline_changes = {
                'candidate_id': ('id', str(uuid.uuid4())),
                'candidate_order': ('order', 99),
                'candidate_fingerprint': ('fingerprint', 'e' * 64),
                'candidate_content_hash': ('content_hash', 'e' * 64),
            }
            vector_changes = {
                'vector_id': ('id', str(uuid.uuid4())),
                'vector_candidate_id': ('candidate_id', str(uuid.uuid4())),
                'vector_question_id': ('question_id', str(uuid.uuid4())),
                'vector_model': ('model', 'fixture-other-model'),
                'vector_dimension': ('dimension', 2048),
                'vector_dtype': ('dtype', 'fixture-other-dtype'),
                'vector_version': ('version', 'fixture-other-version'),
                'vector_content_hash': ('content_hash', 'e' * 64),
                'vector_digest': ('digest', 'e' * 64),
            }

            def _signal_input_seam(sender=None, task_id=None, task=None, args=None, kwargs=None, state=None, **extra):
                if task_id != a_task:
                    return coordinator._receiver(sender=sender, task_id=task_id, task=task,
                                                 args=args, kwargs=kwargs, state=state, **extra)
                # Boundary-only injection: do not replace _request/_postrun/_snapshot/_unchanged.
                if scenario in ('sender', 'shortcircuit_sender'):
                    sender = object()
                if scenario == 'shortcircuit_sender':
                    state, args, kwargs = 'FAILURE', None, ['malformed']
                if scenario == 'identity_job':
                    task.request.args = [str(uuid.uuid4())]
                if scenario == 'identity_task':
                    task.request.id = str(uuid.uuid4())
                if scenario == 'identity_thread':
                    coordinator._origin = replace(coordinator._origin, request=replace(
                        coordinator._origin.request, thread_id=coordinator._origin.request.thread_id + 1))
                if scenario == 'observing':
                    coordinator._observing = True
                if scenario == 'returned':
                    coordinator._transport_returned = False
                if scenario == 'committed':
                    coordinator._committed = None
                if scenario == 'replacement':
                    coordinator._replacement = None
                if scenario in ('args_type', 'shortcircuit_args'):
                    args = None
                if scenario == 'shortcircuit_args':
                    kwargs = {'fixture': True}
                if scenario == 'args_value':
                    args = [str(uuid.uuid4())]
                if scenario == 'args_tuple':
                    args = tuple(args)
                if scenario == 'kwargs_type':
                    kwargs = []
                if scenario == 'kwargs_value':
                    kwargs = {'fixture': True}
                if scenario == 'request_task':
                    task = object()
                if scenario == 'request_called_directly':
                    task.request.called_directly = True
                if scenario == 'request_eager':
                    task.request.is_eager = True
                if scenario == 'request_args':
                    task.request.args = []
                if scenario == 'request_kwargs':
                    task.request.kwargs = {'fixture': True}
                if scenario in ('recorder_missing', 'recorder_exception', 'recorder_baseexception'):
                    kwargs = {'fixture': True}
                if scenario in candidate_baseline_changes or scenario == 'shortcircuit_candidate':
                    field, value = candidate_baseline_changes.get(scenario, ('id', str(uuid.uuid4())))
                    before = replace(coordinator._committed.candidates[0], **{field: value})
                    if scenario == 'shortcircuit_candidate':
                        before = replace(before, version=99)
                    coordinator._committed = replace(
                        coordinator._committed,
                        candidates=(before, coordinator._committed.candidates[1]),
                    )
                if scenario in vector_changes:
                    field, value = vector_changes[scenario]
                    before = replace(coordinator._committed.vectors[0], **{field: value})
                    coordinator._committed = replace(
                        coordinator._committed,
                        vectors=(before, coordinator._committed.vectors[1]),
                    )
                return coordinator._receiver(sender=sender, task_id=task_id, task=task,
                                             args=args, kwargs=kwargs, state=state, **extra)

            signal_input_seam = _signal_input_seam
            if scenario not in NATIVE_SCENARIOS:
                out['input_seam'] = True
                task_postrun.disconnect(coordinator._receiver, sender=task, dispatch_uid=coordinator._signal_uid)
                task_postrun.connect(signal_input_seam, sender=task, weak=False, dispatch_uid='postrun-evidence-input')

            app = task.app
            app.conf.update(result_backend=None, task_always_eager=False)
            app.__dict__.pop('backend', None)

            def tracer():
                return build_tracer(task.name, task, app=app, store_errors=False, eager=False)

            def request_for(task_id):
                return {'id': task_id, 'task': task.name, 'args': [job_id], 'kwargs': {},
                        'is_eager': False, 'hostname': 'offline-postrun-fixture', 'retries': 0}

            def run_a():
                try:
                    tracer()(a_task, [job_id], {}, request=request_for(a_task))
                except BaseException as error:
                    out['a_tracer_error_type'] = type(error).__name__

            thread_a = threading.Thread(target=run_a, name='postrun-evidence-tracer-a')
            thread_a.start()
            if scenario in PRE_DISPATCH_GATE_SCENARIOS:
                # The real gate rejects before dispatch, so A fails alone and no reconciler,
                # B transport or second signal may be invented for this scenario.
                thread_a.join(15)
                assert not thread_a.is_alive(), 'bounded_gate_fixture_did_not_finish'
                assert harness.reconcile_calls == [], 'pre_dispatch_gate_reconciled'
                assert [row['is_a'] for row in out['signals']] == [True], 'only_A_may_reach_postrun'
                assert 'a_tail' not in out and 'b_tail' not in out, 'failed_transport_returned_a_vector'
                assert len(out['run_trace_flags']) == 1 and all(
                    row['active'] and row['protected'] for row in out['run_trace_flags']
                ), 'real_TraceTask_call_was_not_used'
            else:
                assert harness.reconcile_event.wait(10), 'bounded_reconcile_fixture_was_not_called'
                try:
                    tracer()(b_task, [job_id], {}, request=request_for(b_task))
                except BaseException as error:
                    out['b_tracer_error_type'] = type(error).__name__
                thread_a.join(15)
                assert not thread_a.is_alive(), 'bounded_tracer_fixture_did_not_finish'
                assert 'b_tracer_error_type' not in out, 'b_tracer_fixture_failed'
                assert harness.reconcile_calls == [(0, 1)], 'reconcile_contract_changed'
                assert out['b_tail'] == 0.5, 'fixture_vector_variants_changed'
                if scenario == 'gate_commit':
                    assert 'a_tail' not in out, 'failed_transport_returned_a_vector'
                else:
                    assert out['a_tail'] == -0.5, 'fixture_vector_variants_changed'
                assert len(out['run_trace_flags']) == 2 and all(
                    row['active'] and row['protected'] for row in out['run_trace_flags']
                ), 'real_TraceTask_call_was_not_used'
                assert len(out['signals']) == 2 and all(
                    row['is_real_current'] and row['sender_is_task']
                    and row['called_directly'] is False and row['is_eager'] is False
                    and row['request_id_equal'] and row['args_are_bound']
                    for row in out['signals']
                ), 'real_tracer_signal_boundary_changed'
                assert len({row['thread'] for row in out['signals']}) == 2, 'two_fixture_task_threads_required'
            out['proof_phases'] = [proof['phase'] for proof in harness.reports]
            if harness.reports:
                proof = harness.reports[0]
                assert proof['job_id'] == job_id and proof['task_ids'] == [a_task, b_task]
                assert proof['candidate_ids'] == [str(row.id) for row in candidates]
                assert all(proof[key] is True for key in (
                    'lease_expired', 'broker_dispatched', 'attempt_replaced',
                    'b_vectors_committed', 'a_run_returned', 'candidate_vectors_unchanged',
                ))
                if len(harness.reports) == 2:
                    formal = harness.reports[1]
                    assert formal['question_ids'] == [str(row.id) for row in questions]
                    assert formal['paper_question_ids'] == [str(row.id) for row in relations]
                    assert formal['formal_vectors_match_b'] is True
            out['reads'] = len(harness.reads)
            out['reconcile_calls'] = harness.reconcile_calls
            out['failed'] = coordinator._failed
            out['wake_set'] = coordinator._wake.event.is_set()
            out['observing'] = coordinator._observing
            out['a_thread_equal_origin'] = (
                next(row['thread'] for row in out['signals'] if row['is_a'])
                == coordinator._origin.request.thread_id
            )
            out['evidence_exists'] = evidence_path.exists()
            out['original_preserved'] = bool(out['recorded'] and not any(
                frame['function'] == '_abort' for frame in out['recorded'][0]['frames']))
            out['first_bytes_unchanged'] = bool(
                evidence_history and all(value == evidence_history[0] for value in evidence_history))
            if evidence_path.exists():
                encoded = evidence_path.read_bytes()
                evidence = json.loads(encoded)
                info = evidence_path.lstat()
                assert stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
                assert info.st_uid == os.getuid() and len(encoded) <= 8192
                assert set(evidence) == {'protocol', 'run_id', 'purpose', 'error_type', 'frames'}
                assert evidence['protocol'] == 1 and evidence['run_id'] == GRANT['run_id'] and evidence['purpose'] == 'worker'
                assert 0 < len(evidence['frames']) <= 12
                assert all(set(frame) == {'file', 'function', 'line'} and '/' not in frame['file']
                           and type(frame['line']) is int and frame['line'] > 0 for frame in evidence['frames'])
                assert SECRET.encode() not in encoded and str(fixture).encode() not in encoded and str(SOURCE).encode() not in encoded
                out['evidence'] = evidence
                out['evidence_bytes'] = len(encoded)
                out['evidence_private_bounded'] = True
                # A second real write cannot overwrite the first, regardless of logger order.
                _REAL_RECORDER(ValueError(SECRET))
                assert evidence_path.read_bytes() == encoded, 'first_evidence_was_overwritten'

            if out['abort_records'] and error_objects:
                out['abort_is_distinct_original'] = not out['abort_records'][0]['same_as_first']
            if after_run is not None:
                after_run(fixture)
    finally:
        if signal_summary is not None:
            task_postrun.disconnect(signal_summary, dispatch_uid='postrun-evidence-summary')
        if signal_input_seam is not None:
            task_postrun.disconnect(signal_input_seam, sender=_TASK, dispatch_uid='postrun-evidence-input')
        if harness is not None:
            harness.close()
        _TASK.run = _ORIGINAL_TASK_RUN
        backend._record_failure_evidence = _REAL_RECORDER
        backend._CONTEXT = None
        signal_logger.handlers.clear()
        os.environ.clear()
        os.environ.update(_BASE_ENV)
        os.chdir(ROOT_FIXTURE)
        _ALLOWED_ROOT = previous_allowed

    assert embed.ATTEMPT_LEASE_SECONDS == 300
    assert target_module._coordinator is None
    assert stderr_buffer.getvalue() == '', 'unexpected formatted child output'
    return out


def run_batch(scenarios: list[str]) -> dict:
    results: dict[str, dict] = {}
    roots: dict[str, str] = {}
    for scenario in scenarios:
        with tempfile.TemporaryDirectory(prefix='mathagent-postrun-' + scenario + '-', dir=ROOT_FIXTURE) as directory:
            scenario_fixture = Path(directory).resolve(strict=True)
            roots[scenario] = str(scenario_fixture)
            results[scenario] = run_scenario(scenario, scenario_fixture)
    return {'batch': True, 'results': results, 'roots': roots}


def run_isolation_verification(first_scenario: str, second_scenario: str) -> dict:
    sentinel_name = '.postrun-isolation-sentinel'
    sentinel_env = 'POSTRUN_ISOLATION_SENTINEL'
    state: dict[str, object] = {}

    def plant_sentinel(fixture: Path) -> None:
        (fixture / sentinel_name).write_text('first-run-sentinel', encoding='utf-8')
        os.environ[sentinel_env] = 'leaked-from-first'
        state['first_root'] = fixture

    def check_sentinel(fixture: Path) -> None:
        first_root = state['first_root']
        state['second_root'] = fixture
        state['second_saw_sentinel'] = bool(
            (fixture / sentinel_name).exists()
            or first_root.exists()
            or sentinel_env in os.environ
        )
        state['second_cwd_matches'] = Path.cwd().resolve(strict=True) == fixture

    with tempfile.TemporaryDirectory(prefix='mathagent-postrun-' + first_scenario + '-', dir=ROOT_FIXTURE) as first_dir:
        first_fixture = Path(first_dir).resolve(strict=True)
        first_value = run_scenario(first_scenario, first_fixture, after_run=plant_sentinel)

    with tempfile.TemporaryDirectory(prefix='mathagent-postrun-' + second_scenario + '-', dir=ROOT_FIXTURE) as second_dir:
        second_fixture = Path(second_dir).resolve(strict=True)
        second_value = run_scenario(second_scenario, second_fixture, before_run=check_sentinel)

    return {
        'first_root': str(state['first_root']),
        'second_root': str(state['second_root']),
        'second_saw_sentinel': bool(state['second_saw_sentinel']),
        'second_cwd_matches': bool(state['second_cwd_matches']),
        'first': first_value,
        'second': second_value,
    }


def main() -> int:
    if MODE == 'batch':
        output = run_batch(SCENARIOS)
    elif MODE == 'verify_isolation':
        output = run_isolation_verification(SCENARIOS[0], SCENARIOS[1])
    else:
        output = run_scenario(SCENARIOS[0], ROOT_FIXTURE)
    sys.stdout.write(json.dumps(output, sort_keys=True) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
