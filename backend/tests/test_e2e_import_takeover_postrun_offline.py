"""Portable offline postrun evidence regression against this repository's implementation.

Real: target source, build_tracer, TraceTask.__call__, Signal.send, distinct
threads and private EXCL/NOFOLLOW/fsync evidence files. Simulated: SQL plans,
reconciler publication, grant/lease/settings seams and malformed signal inputs.
No broker, real database, worker_main, control socket or old run is involved.
"""
from __future__ import annotations

import ast
import copy
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

import pytest

ROOT = Path(__file__).resolve().parent
REPO = Path(__file__).resolve().parents[2]
TAKEOVER = REPO / 'scripts/e2e_import_takeover.py'
PROBE = ROOT / 'import_takeover_postrun_probe.py'

OLD_POSTRUN = """            if (sender is not self._task or state != 'SUCCESS' or identity != origin.request
                    or observing or not returned or committed is None or replacement is None
                    or type(args) not in (tuple, list) or list(args) != [origin.request.job_id]
                    or type(kwargs) is not dict or kwargs):
                _reject()
"""
NEW_POSTRUN = """            if sender is not self._task:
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
"""
OLD_CANDIDATE = """            if (current.id != before.id or current.order != before.order
                    or current.fingerprint != before.fingerprint or current.content_hash != before.content_hash
                    or (current.version < before.version if formal else current.version != before.version)):
                _reject()
"""
NEW_CANDIDATE = """            if current.id != before.id:
                _reject()
            if current.order != before.order:
                _reject()
            if current.fingerprint != before.fingerprint:
                _reject()
            if current.content_hash != before.content_hash:
                _reject()
            if (current.version < before.version if formal else current.version != before.version):
                _reject()
"""
OLD_HANDLER = """        except Exception:
            # Celery swallows ordinary signal exceptions. Fixed failure + no
            # proof is observable to the frontend; never fall back to success.
            self._abort()
"""
NEW_HANDLER = """        except Exception as error:
            # Celery swallows ordinary signal exceptions. Fixed failure + no
            # proof is observable to the frontend; never fall back to success.
            try:
                self._backend._record_failure_evidence(error)
            except BaseException:
                pass
            self._abort()
"""
OLD_TRANSPORT_HANDLER = """        except Exception:
            self._abort()
"""
NEW_TRANSPORT_HANDLER = """        except Exception as error:
            # Preserve the transport failure before postrun observes that A did not return.
            try:
                self._backend._record_failure_evidence(error)
            except BaseException:
                pass
            self._abort()
"""

PRE_DISPATCH_GATE_SCENARIOS = {'gate_token', 'gate_recorder_missing',
                               'gate_recorder_exception', 'gate_recorder_baseexception'}
GATE_SCENARIOS = PRE_DISPATCH_GATE_SCENARIOS | {'gate_commit'}

CURRENT_BATCH_SCENARIOS = (
    'happy', 'formal_same', 'args_tuple',
    'sender', 'state_failure', 'identity_job', 'identity_task', 'identity_thread',
    'identity_thread_hop', 'observing', 'returned', 'committed', 'replacement',
    'args_type', 'args_value', 'kwargs_type', 'kwargs_value',
    'shortcircuit_sender', 'shortcircuit_args',
    'request_task', 'request_called_directly', 'request_eager', 'request_args', 'request_kwargs',
    'candidate_id', 'candidate_order', 'candidate_fingerprint', 'candidate_content_hash',
    'candidate_version', 'shortcircuit_candidate', 'formal_rollback',
    'vector_id', 'vector_candidate_id', 'vector_question_id', 'vector_model',
    'vector_dimension', 'vector_dtype', 'vector_version', 'vector_content_hash', 'vector_digest',
    'report_secret', 'recorder_missing', 'recorder_exception', 'recorder_baseexception',
    'report_baseexception',
    'gate_token', 'gate_commit',
    'gate_recorder_missing', 'gate_recorder_exception', 'gate_recorder_baseexception',
)
ORIGINAL_BATCH_SCENARIOS = (
    'state_failure', 'candidate_version', 'report_secret', 'gate_token', 'gate_commit',
)
_BATCH_CACHE: dict[bool, dict[str, dict]] = {}


def method(name, source=TAKEOVER):
    tree = ast.parse(source.read_text(encoding='utf-8'))
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == '_Coordinator')
    return next(node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name == name)


def reject_line(name, condition):
    expected = ast.dump(ast.parse(condition, mode='eval').body, include_attributes=False)
    matches = [node for node in ast.walk(method(name)) if isinstance(node, ast.If)
               and ast.dump(node.test, include_attributes=False) == expected]
    assert len(matches) == 1, (name, condition)
    node = matches[0].body[0]
    assert isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
    assert isinstance(node.value.func, ast.Name) and node.value.func.id == '_reject'
    return node.lineno


def original_source():
    """Reconstruct only the four pre-evidence blocks, never read a git/scratch baseline."""
    content = TAKEOVER.read_text(encoding='utf-8')
    for new, old in ((NEW_POSTRUN, OLD_POSTRUN), (NEW_CANDIDATE, OLD_CANDIDATE),
                     (NEW_HANDLER, OLD_HANDLER), (NEW_TRANSPORT_HANDLER, OLD_TRANSPORT_HANDLER)):
        assert content.count(new) == 1
        content = content.replace(new, old, 1)
    return content


def _probe_env(fixture: Path) -> dict[str, str]:
    return {
        'PATH': '/usr/bin:/bin', 'HOME': str(fixture), 'TMPDIR': str(fixture),
        'LANG': 'en_US.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1',
        'ENV': 'testing', 'AUTH_BYPASS_FOR_TEST': '0',
        'E2E_FAKE_CASES': 'import_worker_takeover',
    }


def _materialize_source(fixture: Path, *, original: bool) -> Path:
    if not original:
        return TAKEOVER
    baseline = fixture / 'original'
    baseline.mkdir(mode=0o700)
    source = baseline / 'e2e_import_takeover.py'
    fd = os.open(source, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        stream.write(original_source())
    return source


def _validate_probe_value(scenario: str, value: dict) -> dict:
    assert value['scenario'] == scenario
    if scenario in PRE_DISPATCH_GATE_SCENARIOS:
        # A transport failure before dispatch: no reconciler, no B task, no
        # second signal and no vector may be fabricated for the fixture.
        assert value['reconcile_calls'] == []
        assert [row['is_a'] for row in value['signals']] == [True]
        assert 'a_tail' not in value and 'b_tail' not in value
        assert len(value['run_trace_flags']) == 1
    elif scenario == 'gate_commit':
        # The gate dispatched and observed B, then refused to commit A.
        assert value['reconcile_calls'] == [[0, 1]]
        assert len(value['signals']) == 2 and {row['is_a'] for row in value['signals']} == {True, False}
        assert 'a_tail' not in value and value['b_tail'] == 0.5
        assert len(value['run_trace_flags']) == 2
    else:
        assert value['reconcile_calls'] == [[0, 1]]
        # The B completion must be ignored; only A may enter the observer.
        assert len(value['signals']) == 2 and {row['is_a'] for row in value['signals']} == {True, False}
        assert value['a_tail'] == -0.5 and value['b_tail'] == 0.5
        assert len(value['run_trace_flags']) == 2
    assert all(row['active'] and row['protected'] for row in value['run_trace_flags'])
    return value


_MAX_WORKERS = min(4, max(1, os.cpu_count() or 1))
_PROBE_BOOTSTRAP = (
    "import pathlib, sys\n"
    "_probe = pathlib.Path(sys.argv[1]).resolve(strict=True)\n"
    "sys.argv = [str(_probe), *sys.argv[2:]]\n"
    "exec(compile(_probe.read_bytes(), str(_probe), 'exec'), "
    "{'__name__': '__main__', '__file__': str(_probe)})\n"
)


def _run_probe_subprocess(argv: list[str], fixture: Path, *, timeout: int = 45) -> dict:
    if str(ROOT.parent) not in sys.path:
        sys.path.insert(0, str(ROOT.parent))
    from tests.offline_fork_runner import run_isolated_python

    result = run_isolated_python(
        _PROBE_BOOTSTRAP,
        cwd=fixture,
        env=_probe_env(fixture),
        argv=[str(PROBE), *argv],
        timeout=timeout,
    )
    if result.returncode:
        safe_error = result.stderr.replace('STUB_PRIVATE_VALUE_password_do_not_serialize', '[fixture-value]')
        raise AssertionError(f'isolated postrun probe exit {result.returncode}:\n{safe_error[-5000:]}')
    assert result.stderr == '', 'unexpected formatted child output'
    return json.loads(result.stdout)


def _run_probe_single(scenario: str, *, original: bool = False) -> tuple[Path, dict]:
    assert ROOT.is_absolute() and ROOT.resolve(strict=True) == ROOT
    with tempfile.TemporaryDirectory(prefix='mathagent-postrun-' + scenario + '-') as directory:
        fixture = Path(directory).resolve(strict=True)
        assert stat.S_IMODE(fixture.stat().st_mode) == 0o700
        source = _materialize_source(fixture, original=original)
        value = _run_probe_subprocess([str(REPO), str(source), scenario, str(fixture)], fixture, timeout=45)
        return fixture, _validate_probe_value(scenario, value)


def _run_probe_batch(scenarios: tuple[str, ...], *, original: bool = False) -> dict[str, dict]:
    assert ROOT.is_absolute() and ROOT.resolve(strict=True) == ROOT
    prefix = 'mathagent-postrun-orig-batch-' if original else 'mathagent-postrun-batch-'
    with tempfile.TemporaryDirectory(prefix=prefix) as directory:
        fixture = Path(directory).resolve(strict=True)
        assert stat.S_IMODE(fixture.stat().st_mode) == 0o700
        source = _materialize_source(fixture, original=original)
        payload = _run_probe_subprocess(
            ['--batch', str(REPO), str(source), str(fixture), *scenarios],
            fixture,
            timeout=120,
        )
        assert payload.get('batch') is True
        results = payload['results']
        roots = payload['roots']
        assert set(results) == set(scenarios)
        assert len(set(roots.values())) == len(scenarios)
        return {name: _validate_probe_value(name, results[name]) for name in scenarios}


@pytest.fixture(scope='module', autouse=True)
def _prefetch_selected_postrun_batches(request):
    from concurrent.futures import ThreadPoolExecutor

    this_file = Path(__file__).resolve()
    selected = {
        item.originalname
        for item in request.session.items
        if Path(item.path).resolve() == this_file
    }
    need_original = bool(selected & {
        'test_real_red_green_original_loses_site_repository_preserves_it',
        'test_gate_failure_red_on_original_source_green_on_repository',
    })
    need_current = len(selected) > 1
    tasks: list[tuple[bool, tuple[str, ...]]] = []
    if need_current and False not in _BATCH_CACHE:
        tasks.append((False, CURRENT_BATCH_SCENARIOS))
    if need_original and True not in _BATCH_CACHE:
        tasks.append((True, ORIGINAL_BATCH_SCENARIOS))
    if len(tasks) > 1:
        with ThreadPoolExecutor(max_workers=min(len(tasks), _MAX_WORKERS)) as pool:
            futures = [
                (orig, pool.submit(_run_probe_batch, scenarios, original=orig))
                for orig, scenarios in tasks
            ]
            for orig, future in futures:
                _BATCH_CACHE[orig] = future.result()
    try:
        yield
    finally:
        _BATCH_CACHE.clear()


def probe(scenario, *, original=False):
    known = ORIGINAL_BATCH_SCENARIOS if original else CURRENT_BATCH_SCENARIOS
    if scenario not in known:
        _fixture, value = _run_probe_single(scenario, original=original)
        return value
    cached = _BATCH_CACHE.get(original)
    if cached is None:
        cached = _run_probe_batch(known, original=original)
        _BATCH_CACHE[original] = cached
    return copy.deepcopy(cached[scenario])


def assert_rejected(value, function, line, *, reads=5, phases=()):
    assert value['failed'] is True and value['wake_set'] is True and value['observing'] is True
    assert value['proof_phases'] == list(phases)
    assert value['reads'] == reads
    assert 'a_tracer_error_type' not in value, 'ordinary errors must be handled by the real signal sender'
    assert value['evidence_exists'] and value['evidence_private_bounded']
    evidence = value['evidence']
    assert evidence['error_type'] == 'RuntimeError'
    assert any(frame['function'] == function and frame['line'] == line for frame in evidence['frames'])
    assert not any(frame['function'] == '_abort' for frame in evidence['frames'])
    assert value['original_preserved'] and value['first_bytes_unchanged']
    assert value['abort_is_distinct_original']
    assert len(value['abort_records']) == 1
    assert any(frame['function'] == '_abort' for frame in value['abort_records'][0]['frames'])


def test_repository_module_and_probe_are_local_regular_files():
    assert TAKEOVER.resolve(strict=True).parent == REPO / 'scripts'
    assert PROBE.resolve(strict=True).parent == ROOT
    for path in (TAKEOVER, PROBE):
        assert stat.S_ISREG(path.lstat().st_mode)
    assert '/Users/' not in PROBE.read_text(encoding='utf-8')
    assert 'postrun-evidence-candidate' not in PROBE.read_text(encoding='utf-8')


def test_reconstructed_original_retains_combined_guards_and_plain_abort():
    tree = ast.parse(original_source())
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == '_Coordinator')
    postrun = next(node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name == '_postrun')
    handler = postrun.body[1].handlers[0]
    assert ast.unparse(handler.type) == 'Exception' and handler.name is None
    assert len(handler.body) == 1 and ast.unparse(handler.body[0]) == 'self._abort()'
    guards = [node for node in postrun.body[1].body if isinstance(node, ast.If)]
    assert len(guards) == 1 and isinstance(guards[0].test, ast.BoolOp)
    assert len(guards[0].test.values) == 11
    unchanged = next(node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name == '_unchanged')
    loop = next(node for node in unchanged.body if isinstance(node, ast.For))
    assert len(loop.body) == 1 and isinstance(loop.body[0].test, ast.BoolOp)
    assert len(loop.body[0].test.values) == 5
    transport = next(node for node in owner.body if isinstance(node, ast.FunctionDef)
                     and node.name == 'embedding_response')
    transport_handler = next(node for node in transport.body if isinstance(node, ast.Try)).handlers[0]
    assert ast.unparse(transport_handler.type) == 'Exception' and transport_handler.name is None
    assert len(transport_handler.body) == 1 and ast.unparse(transport_handler.body[0]) == 'self._abort()'


def test_transport_handler_records_original_failure_before_plain_abort():
    handler = next(node for node in method('embedding_response').body if isinstance(node, ast.Try)).handlers[0]
    assert ast.unparse(handler.type) == 'Exception' and handler.name == 'error'
    assert ast.unparse(handler.body[0].body[0]) == 'self._backend._record_failure_evidence(error)'
    assert ast.unparse(handler.body[0].handlers[0].type) == 'BaseException'
    assert ast.unparse(handler.body[-1]) == 'self._abort()'


def test_ordered_conditions_preserve_whole_identity_and_candidate_versions():
    ordered = [ast.unparse(node.test) for node in method('_postrun').body[1].body
               if isinstance(node, ast.If)]
    assert ordered == [
        'sender is not self._task', "state != 'SUCCESS'", 'identity != origin.request',
        'observing', 'not returned', 'committed is None', 'replacement is None',
        'type(args) not in (tuple, list)', 'list(args) != [origin.request.job_id]',
        'type(kwargs) is not dict', 'kwargs',
    ]
    loop = next(node for node in method('_unchanged').body if isinstance(node, ast.For))
    assert [ast.unparse(node.test) for node in loop.body] == [
        'current.id != before.id', 'current.order != before.order',
        'current.fingerprint != before.fingerprint', 'current.content_hash != before.content_hash',
        'current.version < before.version if formal else current.version != before.version',
    ]
    handler = method('_postrun').body[1].handlers[0]
    assert ast.unparse(handler.type) == 'Exception' and handler.name == 'error'
    assert ast.unparse(handler.body[0].body[0]) == 'self._backend._record_failure_evidence(error)'
    assert ast.unparse(handler.body[0].handlers[0].type) == 'BaseException'
    assert ast.unparse(handler.body[-1]) == 'self._abort()'


@pytest.mark.parametrize('scenario', ['happy', 'formal_same', 'args_tuple'])
def test_real_tracer_happy_two_proofs_and_non_a_is_ignored(scenario):
    value = probe(scenario)
    assert value['proof_phases'] == ['takeover_complete', 'formal_complete']
    assert value['reads'] == 7 and value['failed'] is False
    assert value['evidence_exists'] is False and value['recorded'] == [] and value['abort_records'] == []
    assert value['a_thread_equal_origin']
    assert value['input_seam'] is (scenario == 'args_tuple')


POSTRUN_CASES = [
    ('sender', 'sender is not self._task'),
    ('state_failure', "state != 'SUCCESS'"),
    ('identity_job', 'identity != origin.request'),
    ('identity_task', 'identity != origin.request'),
    ('identity_thread', 'identity != origin.request'),
    ('identity_thread_hop', 'identity != origin.request'),
    ('observing', 'observing'), ('returned', 'not returned'),
    ('committed', 'committed is None'), ('replacement', 'replacement is None'),
    ('args_type', 'type(args) not in (tuple, list)'),
    ('args_value', 'list(args) != [origin.request.job_id]'),
    ('kwargs_type', 'type(kwargs) is not dict'), ('kwargs_value', 'kwargs'),
    ('shortcircuit_sender', 'sender is not self._task'),
    ('shortcircuit_args', 'type(args) not in (tuple, list)'),
]


@pytest.mark.parametrize('scenario,condition', POSTRUN_CASES)
def test_eleven_independent_postrun_guards_real_signal_and_boundary_seams(scenario, condition):
    value = probe(scenario)
    assert_rejected(value, '_postrun', reject_line('_postrun', condition))
    assert value['input_seam'] is (scenario not in ('state_failure', 'identity_thread_hop'))
    if scenario == 'identity_thread_hop':
        assert value['a_thread_equal_origin'] is False


@pytest.mark.parametrize('scenario,condition', [
    ('request_task', "task is not self._task or task.name != 'app.tasks.dispatch_import_job'"),
    ('request_called_directly', 'request.called_directly is not False or request.is_eager is not False or type(request.args) not in (list, tuple) or len(request.args) != 1 or type(request.kwargs) is not dict or request.kwargs'),
    ('request_eager', 'request.called_directly is not False or request.is_eager is not False or type(request.args) not in (list, tuple) or len(request.args) != 1 or type(request.kwargs) is not dict or request.kwargs'),
    ('request_args', 'request.called_directly is not False or request.is_eager is not False or type(request.args) not in (list, tuple) or len(request.args) != 1 or type(request.kwargs) is not dict or request.kwargs'),
    ('request_kwargs', 'request.called_directly is not False or request.is_eager is not False or type(request.args) not in (list, tuple) or len(request.args) != 1 or type(request.kwargs) is not dict or request.kwargs'),
])
def test_request_boundary_still_rejects_before_postrun_snapshot(scenario, condition):
    value = probe(scenario)
    assert_rejected(value, '_request', reject_line('_request', condition))
    assert value['input_seam'] is True


@pytest.mark.parametrize('scenario,condition', [
    ('candidate_id', 'current.id != before.id'),
    ('candidate_order', 'current.order != before.order'),
    ('candidate_fingerprint', 'current.fingerprint != before.fingerprint'),
    ('candidate_content_hash', 'current.content_hash != before.content_hash'),
    ('candidate_version', 'current.version < before.version if formal else current.version != before.version'),
    ('shortcircuit_candidate', 'current.id != before.id'),
])
def test_five_candidate_guards_and_shortcircuit_keep_b_baseline(scenario, condition):
    value = probe(scenario)
    assert_rejected(value, '_unchanged', reject_line('_unchanged', condition), reads=6)
    assert value['input_seam'] is (scenario != 'candidate_version')


def test_formal_version_rollback_rejects_after_takeover_proof():
    value = probe('formal_rollback')
    line = reject_line('_unchanged', 'current.version < before.version if formal else current.version != before.version')
    assert_rejected(value, '_unchanged', line, reads=7, phases=('takeover_complete',))
    assert value['input_seam'] is False


@pytest.mark.parametrize('scenario', [
    'vector_id', 'vector_candidate_id', 'vector_question_id', 'vector_model',
    'vector_dimension', 'vector_dtype', 'vector_version', 'vector_content_hash', 'vector_digest',
])
def test_every_vector_tuple_field_is_conserved_not_just_count(scenario):
    value = probe(scenario)
    assert_rejected(value, '_unchanged', reject_line('_unchanged', 'snapshot.vectors != committed.vectors'), reads=6)
    assert value['input_seam'] is True


def test_report_exception_keeps_original_safe_metadata_before_signal_abort():
    value = probe('report_secret')
    assert value['failed'] and value['wake_set'] and value['proof_phases'] == [] and value['reads'] == 6
    assert value['evidence']['error_type'] == 'ConnectionRefusedError'
    assert any(frame['function'] == 'report_secret' for frame in value['evidence']['frames'])
    assert any(frame['function'] == '_postrun' for frame in value['evidence']['frames'])
    assert not any(frame['function'] == '_abort' for frame in value['evidence']['frames'])
    assert value['original_preserved'] and value['first_bytes_unchanged'] and value['evidence_private_bounded']
    assert value['abort_records'][0]['error_type'] == 'RuntimeError' and value['abort_is_distinct_original']
    assert value['recorded'][0]['error_type'] == 'ConnectionRefusedError'
    assert value['recorded'][1]['error_type'] == 'RuntimeError'
    assert 'a_tracer_error_type' not in value


@pytest.mark.parametrize('scenario', ['recorder_missing', 'recorder_exception', 'recorder_baseexception'])
def test_missing_or_failing_recorder_never_skips_original_abort(scenario):
    value = probe(scenario)
    assert value['failed'] and value['wake_set'] and value['observing']
    assert value['proof_phases'] == [] and value['reads'] == 5 and not value['evidence_exists']
    assert 'a_tracer_error_type' not in value
    assert len(value['abort_records']) == 1 and value['abort_records'][0]['error_type'] == 'RuntimeError'
    assert any(frame['function'] == '_abort' for frame in value['abort_records'][0]['frames'])
    if scenario == 'recorder_missing':
        assert value['recorded'] == []
    else:
        assert value['recorded'][0]['error_type'] == 'RuntimeError' and value['original_preserved']
        assert any(frame['function'] == '_postrun' and frame['line'] == reject_line('_postrun', 'kwargs')
                   for frame in value['recorded'][0]['frames'])


def test_outer_handler_still_does_not_catch_baseexception():
    value = probe('report_baseexception')
    assert value['a_tracer_error_type'] == 'KeyboardInterrupt'
    assert value['failed'] is False and value['proof_phases'] == [] and value['reads'] == 6
    assert value['recorded'] == [] and value['abort_records'] == [] and not value['evidence_exists']


@pytest.mark.parametrize('scenario', ['state_failure', 'candidate_version', 'report_secret'])
def test_real_red_green_original_loses_site_repository_preserves_it(scenario):
    original = probe(scenario, original=True)
    improved = probe(scenario)
    assert original['failed'] and improved['failed']
    assert original['proof_phases'] == improved['proof_phases'] == []
    assert original['reads'] == improved['reads']
    assert original['evidence']['error_type'] == 'RuntimeError'
    assert any(frame['function'] == '_abort' for frame in original['evidence']['frames'])
    assert original['original_preserved'] is False
    assert improved['original_preserved'] and improved['first_bytes_unchanged']
    assert not any(frame['function'] == '_abort' for frame in improved['evidence']['frames'])
    if scenario == 'report_secret':
        assert improved['evidence']['error_type'] == 'ConnectionRefusedError'
        assert any(frame['function'] == 'report_secret' for frame in improved['evidence']['frames'])
    else:
        condition = "state != 'SUCCESS'" if scenario == 'state_failure' else 'current.version < before.version if formal else current.version != before.version'
        name = '_postrun' if scenario == 'state_failure' else '_unchanged'
        assert any(frame['function'] == name and frame['line'] == reject_line(name, condition)
                   for frame in improved['evidence']['frames'])


TRANSPORT_GATE_CASES = [
    ('gate_token', '_gate', 'snapshot.token != origin.token or snapshot.expiry != origin.expiry', 2),
    ('gate_commit', '_b_commit', "snapshot.token != replacement.token or snapshot.embedding_status != 'succeeded' "
     'or len(snapshot.vectors) != 2', 5),
]


@pytest.mark.parametrize('scenario,function,condition,reads', TRANSPORT_GATE_CASES)
def test_transport_gate_failure_recorded_before_postrun_cannot_overwrite(scenario, function, condition, reads):
    value = probe(scenario)
    line = reject_line(function, condition)
    assert_rejected(value, function, line, reads=reads)
    # The transport's own error is the first thing the real recorder sees.
    first = value['recorded'][0]
    assert first['error_type'] == 'RuntimeError'
    assert any(frame['function'] == function and frame['line'] == line for frame in first['frames'])
    assert not any(frame['function'] == '_abort' for frame in first['frames'])
    # Postrun then observes that A did not return, fails on its own guard and
    # records that second error - but the write-once file keeps the gate error.
    assert len(value['recorded']) == 3
    assert value['recorded'][1]['error_type'] == 'RuntimeError'
    assert any(frame['function'] == '_postrun' for frame in value['recorded'][1]['frames'])
    assert any(frame['function'] == '_abort' for frame in value['recorded'][2]['frames'])
    assert value['evidence']['frames'] == first['frames'][-12:]
    assert value['evidence']['frames'] != value['recorded'][1]['frames'][-12:]
    assert value['first_bytes_unchanged']


@pytest.mark.parametrize('scenario', ['gate_recorder_missing', 'gate_recorder_exception',
                                       'gate_recorder_baseexception'])
def test_gate_recorder_failure_still_aborts_without_evidence(scenario):
    value = probe(scenario)
    assert value['failed'] and value['wake_set'] and value['observing']
    assert value['proof_phases'] == [] and value['reads'] == 2
    assert 'a_tracer_error_type' not in value
    assert value['evidence_exists'] is False
    assert len(value['abort_records']) == 1 and value['abort_records'][0]['error_type'] == 'RuntimeError'
    assert any(frame['function'] == '_abort' for frame in value['abort_records'][0]['frames'])
    line = reject_line('_gate', 'snapshot.token != origin.token or snapshot.expiry != origin.expiry')
    if scenario == 'gate_recorder_missing':
        assert value['recorded'] == []
    else:
        assert value['recorded'][0]['error_type'] == 'RuntimeError'
        assert any(frame['function'] == '_gate' and frame['line'] == line
                   for frame in value['recorded'][0]['frames'])


@pytest.mark.parametrize('scenario,function', [('gate_token', '_gate'), ('gate_commit', '_b_commit')])
def test_gate_failure_red_on_original_source_green_on_repository(scenario, function):
    original = probe(scenario, original=True)
    improved = probe(scenario)
    assert original['failed'] and improved['failed']
    assert original['proof_phases'] == improved['proof_phases'] == []
    assert original['reads'] == improved['reads']
    # Original transport handler: the gate error is replaced by the plain abort.
    assert original['evidence']['error_type'] == 'RuntimeError'
    assert any(frame['function'] == '_abort' for frame in original['evidence']['frames'])
    assert not any(frame['function'] == function for frame in original['evidence']['frames'])
    assert original['original_preserved'] is False
    # Repository handler: the gate site itself is preserved.
    assert improved['evidence']['error_type'] == 'RuntimeError'
    assert any(frame['function'] == function for frame in improved['evidence']['frames'])
    assert not any(frame['function'] == '_abort' for frame in improved['evidence']['frames'])
    assert improved['original_preserved'] and improved['first_bytes_unchanged']


def test_probe_isolation_between_scenarios():
    scenario = 'formal_same'
    with tempfile.TemporaryDirectory(prefix='mathagent-postrun-iso-') as directory:
        fixture = Path(directory).resolve(strict=True)
        assert stat.S_IMODE(fixture.stat().st_mode) == 0o700
        payload = _run_probe_subprocess(
            ['--verify-isolation', str(REPO), str(TAKEOVER), str(fixture), 'happy', scenario],
            fixture,
            timeout=45,
        )
    first_root = payload['first_root']
    second_root = payload['second_root']
    second_saw_sentinel = payload['second_saw_sentinel']
    value = _validate_probe_value(scenario, payload['second'])
    _validate_probe_value('happy', payload['first'])
    assert payload['second_cwd_matches'] is True
    assert first_root != second_root
    assert not second_saw_sentinel
    assert value['scenario'] == scenario

    # Also verify two completely independent single-scenario -I -B subprocesses.
    sentinel_name = '.postrun-single-sentinel'
    with tempfile.TemporaryDirectory(prefix='mathagent-postrun-happy-') as dir_one:
        root_one = Path(dir_one).resolve(strict=True)
        assert stat.S_IMODE(root_one.stat().st_mode) == 0o700
        (root_one / sentinel_name).write_text('first-only', encoding='utf-8')
        first_single = _validate_probe_value(
            'happy',
            _run_probe_subprocess([str(REPO), str(TAKEOVER), 'happy', str(root_one)], root_one),
        )
    with tempfile.TemporaryDirectory(prefix='mathagent-postrun-' + scenario + '-') as dir_two:
        root_two = Path(dir_two).resolve(strict=True)
        assert stat.S_IMODE(root_two.stat().st_mode) == 0o700
        second_single_saw_sentinel = (root_two / sentinel_name).exists() or root_one.exists()
        second_single = _validate_probe_value(
            scenario,
            _run_probe_subprocess([str(REPO), str(TAKEOVER), scenario, str(root_two)], root_two),
        )
    assert root_one != root_two
    assert not second_single_saw_sentinel
    assert first_single['scenario'] == 'happy'
    assert second_single['scenario'] == scenario
