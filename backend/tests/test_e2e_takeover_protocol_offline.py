"""Offline contracts for the two-phase read-only takeover evidence channel.

Boundaries are explicit, not implied by mocks:

* ``e2e_takeover_protocol`` is exercised as a real, cold, stdlib-only module.
* ``e2e_control._Supervisor._authorize`` and ``_request`` are the real decision
  and wire-shaping code; only the durable lease, owned paths, listener identity,
  live authority and transport endpoints are replaced.
* One test drives the real ``_serve`` loop and real ``_request`` client over an
  anonymous ``socketpair`` (no application port, no ``SOCKET_PATH`` bind).
* No PostgreSQL/Redis/Docker/network, no browser/build/controller, no old
  audit/operator/once/recover/adopt command is started. The DTO remains the
  authenticated worker's statement, not database proof; mocked liveness is not
  an OS sandbox.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import traceback
import unittest
from unittest.mock import MagicMock, patch

SCRIPTS = Path(__file__).resolve().parents[2] / 'scripts'
MODULE_PATH = SCRIPTS / 'e2e_takeover_protocol.py'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import e2e_capability as capability  # noqa: E402
import e2e_control as control  # noqa: E402
import e2e_infra_docker as docker  # noqa: E402
import e2e_takeover_protocol as takeover  # noqa: E402
from tests.test_e2e_infra_docker_offline import FakeEngine, MemoryJournal, intent  # noqa: E402

TAKEOVER_PHASE = 'takeover_complete'
FORMAL_PHASE = 'formal_complete'
CLIENT_RUN_ID = hashlib.sha256(b'offline-takeover-client').hexdigest()[:32]
EVIDENCE_ERROR = 'E2E_CONTROL: invalid takeover evidence'
RESPONSE_ERROR = 'E2E_CONTROL: invalid takeover response'
REQUEST_ERROR = 'E2E_CONTROL: invalid takeover request'

COLD_IMPORT = '''\
import importlib.util
import json
import os
import sys

sys.path.insert(0, {scripts!r})
seen = []


def hook(event, args):
    seen.append((event, args[0] if args else None))


sys.addaudithook(hook)
spec = importlib.util.spec_from_file_location('cold_takeover', {module!r})
module = importlib.util.module_from_spec(spec)
source = spec.loader.get_source(spec.name)
exec(compile(source, spec.origin, 'exec'), module.__dict__)
result = {{
    'events': sorted({{event for event, _ in seen}}),
    'opens': [arg for event, arg in seen if event == 'open'],
    'cwd': os.getcwd(),
    'modules': sorted(sys.modules),
    'names': sorted(module.__dict__),
}}
print(json.dumps(result))
'''


def uuid4(number: int) -> str:
    return f'{number:08x}-0000-4000-8000-{number:012x}'


def takeover_proof(**overrides) -> dict:
    value = {
        'phase': TAKEOVER_PHASE,
        'job_id': uuid4(1),
        'candidate_ids': [uuid4(2), uuid4(3)],
        'task_ids': [uuid4(4), uuid4(5)],
        'candidate_count': 2,
        'candidate_vector_count': 2,
        'lease_expired': True,
        'broker_dispatched': True,
        'attempt_replaced': True,
        'b_vectors_committed': True,
        'a_run_returned': True,
        'candidate_vectors_unchanged': True,
    }
    value.update(overrides)
    return value


def formal_proof(**overrides) -> dict:
    value = takeover_proof(
        phase=FORMAL_PHASE,
        question_ids=[uuid4(6), uuid4(7)],
        paper_question_ids=[uuid4(8), uuid4(9)],
        formal_question_count=2,
        paper_question_count=2,
        formal_vector_count=2,
        formal_vectors_match_b=True,
    )
    value.update(overrides)
    return value


class ColdModuleOfflineTests(unittest.TestCase):
    def test_module_imports_without_io_network_threads_or_test_registration(self):
        with tempfile.TemporaryDirectory(prefix='takeover-cold-') as directory:
            probe = Path(directory) / 'probe.py'
            probe.write_text(COLD_IMPORT.format(scripts=str(SCRIPTS), module=str(MODULE_PATH)),
                             encoding='utf-8')
            completed = subprocess.run(
                [sys.executable, '-I', '-B', str(probe)],
                cwd=directory, capture_output=True, text=True, timeout=60, check=True,
            )
            result = json.loads(completed.stdout)
            self.assertEqual(os.listdir(directory), ['probe.py'])
        self.assertEqual(Path(result['cwd']).resolve(), Path(directory).resolve())
        self.assertIn('TAKEOVER_CASE', result['names'])
        self.assertIn('TAKEOVER_REPORT_ACTION', result['names'])
        self.assertIn('TAKEOVER_READ_ACTION', result['names'])
        self.assertIn('TakeoverEvidenceCache', result['names'])
        self.assertIn('validate_takeover_proof', result['names'])
        self.assertFalse([name for name in result['names'] if name.startswith('test')])
        forbidden_events = {
            'socket.__new__', 'socket.bind', 'socket.connect', 'socket.getaddrinfo',
            'socket.gethostbyname', 'socket.sendto', 'subprocess.Popen', 'os.system',
            'os.exec', 'os.fork', 'os.spawn', 'os.posix_spawn', 'os.remove', 'os.rename',
            'os.mkdir', 'os.rmdir', 'os.chdir', 'os.chmod', 'os.chown', 'os.link',
            'os.symlink', 'shutil.copyfile', 'shutil.move', 'shutil.rmtree',
            'sqlite3.connect', 'urllib.Request', 'http.client.connect',
            'threading.start_new_thread', '_thread.start_new_thread',
        }
        self.assertEqual(set(result['events']) & forbidden_events, set())
        for module_name in ('socket', 'ssl', 'threading', 'subprocess', 'sqlite3',
                            'http', 'http.client', 'urllib.request', 'asyncio',
                            'multiprocessing', 'e2e_control', 'e2e_capability'):
            self.assertNotIn(module_name, result['modules'])
        for opened in result['opens']:
            self.assertFalse(opened.startswith(directory), opened)
        self.assertTrue(any(opened.endswith('e2e_takeover_protocol.py') for opened in result['opens']))
        self.assertTrue(any(opened.endswith('__future__.py') or
                            '__future__.cpython-' in opened for opened in result['opens']))

    def test_public_surface_is_three_names_without_private_imports(self):
        self.assertEqual(takeover.TAKEOVER_CASE, 'import_worker_takeover')
        self.assertEqual(takeover.TAKEOVER_REPORT_ACTION, 'worker-takeover-report')
        self.assertEqual(takeover.TAKEOVER_READ_ACTION, 'frontend-takeover-read')
        self.assertTrue(callable(takeover.validate_takeover_proof))
        self.assertTrue(callable(takeover.TakeoverEvidenceCache))
        self.assertEqual(list(inspect.signature(takeover.validate_takeover_proof).parameters), ['value'])


class TakeoverProofOfflineTests(unittest.TestCase):
    def assert_invalid(self, value):
        with self.assertRaises(RuntimeError) as caught:
            takeover.validate_takeover_proof(value)
        self.assertEqual(str(caught.exception), EVIDENCE_ERROR)
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(caught.exception.__suppress_context__)

    def test_exact_takeover_and_formal_dtos_round_trip_with_fresh_lists(self):
        for source in (takeover_proof(), formal_proof()):
            with self.subTest(phase=source['phase']):
                result = takeover.validate_takeover_proof(source)
                self.assertEqual(result, source)
                self.assertIs(type(result), dict)
                self.assertIsNot(result, source)
                self.assertEqual(set(result), set(source))
                for key, value in result.items():
                    if key == 'phase' or key == 'job_id':
                        self.assertIs(type(value), str)
                    elif key.endswith('_ids'):
                        self.assertIs(type(value), list)
                        self.assertEqual(len(value), 2)
                        self.assertTrue(all(type(item) is str for item in value))
                        self.assertIsNot(value, source[key])
                    elif key.endswith('count') or key.endswith('_count'):
                        self.assertIs(type(value), int)
                        self.assertEqual(value, 2)
                    else:
                        self.assertIs(type(value), bool)
                        self.assertIs(value, True)
                source['candidate_ids'][0] = uuid4(99)
                self.assertEqual(result['candidate_ids'][0], uuid4(2))
                result['task_ids'].append(uuid4(99))
                self.assertEqual(len(takeover.validate_takeover_proof(source)['task_ids']), 2)

    def test_unknown_shape_types_and_private_values_are_rejected(self):
        valid = takeover_proof()
        formal = formal_proof()

        class _Dict(dict):
            pass

        class _List(list):
            pass

        class _Str(str):
            pass

        cases = {
            'none': None,
            'list': [],
            'string': 'takeover',
            'dict-subclass': _Dict(valid),
            'unknown-phase': takeover_proof(phase='complete'),
            'formal-missing-key': {key: value for key, value in formal.items() if key != 'question_ids'},
            'takeover-with-formal-key': dict(valid, question_ids=[uuid4(6), uuid4(7)]),
            'private-extra-key': {**{key: value for key, value in valid.items() if key != 'lease_expired'},
                                  'capability': {'run_id': CLIENT_RUN_ID}},
            'non-string-key': {**{key: value for key, value in valid.items() if key != 'lease_expired'},
                               True: True},
            'job-uuid1': takeover_proof(job_id='11111111-1111-1111-8111-111111111111'),
            'job-uuid3': takeover_proof(job_id='11111111-1111-3111-8111-111111111111'),
            'job-nil': takeover_proof(job_id='00000000-0000-0000-0000-000000000000'),
            'job-uppercase': takeover_proof(job_id='AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA'),
            'job-braces': takeover_proof(job_id='{' + uuid4(1) + '}'),
            'job-urn': takeover_proof(job_id='urn:uuid:' + uuid4(1)),
            'job-no-dashes': takeover_proof(job_id=uuid4(1).replace('-', '')),
            'job-trailing-space': takeover_proof(job_id=uuid4(1) + ' '),
            'job-str-subclass': takeover_proof(job_id=_Str(uuid4(1))),
            'ids-tuple': takeover_proof(candidate_ids=(uuid4(2), uuid4(3))),
            'ids-list-subclass': takeover_proof(candidate_ids=_List([uuid4(2), uuid4(3)])),
            'ids-one': takeover_proof(candidate_ids=[uuid4(2)]),
            'ids-three': takeover_proof(candidate_ids=[uuid4(2), uuid4(3), uuid4(4)]),
            'ids-duplicate': takeover_proof(candidate_ids=[uuid4(2), uuid4(2)]),
            'ids-invalid': takeover_proof(candidate_ids=[uuid4(2), 'x']),
            'count-true': takeover_proof(candidate_count=True),
            'count-float': takeover_proof(candidate_count=2.0),
            'count-string': takeover_proof(candidate_vector_count='2'),
            'count-wrong': takeover_proof(candidate_count=3),
            'flag-int': takeover_proof(lease_expired=1),
            'flag-zero': takeover_proof(broker_dispatched=0),
            'flag-false': takeover_proof(attempt_replaced=False),
            'flag-none': takeover_proof(b_vectors_committed=None),
            'flag-string': takeover_proof(a_run_returned='true'),
            'formal-count-true': formal_proof(formal_question_count=True),
            'formal-flag-int': formal_proof(formal_vectors_match_b=1),
            'formal-ids-duplicate': formal_proof(paper_question_ids=[uuid4(8), uuid4(8)]),
        }
        for kind, value in cases.items():
            with self.subTest(kind=kind):
                self.assert_invalid(value)

    def test_sparse_colliding_dict_keys_are_checked_before_any_copy_callback(self):
        state = {'armed': False, 'eq_calls': 0}

        class _SparseKey:
            __slots__ = ('name',)

            def __init__(self, name):
                self.name = name

            def __hash__(self):
                return 1

            def __eq__(self, other):
                state['eq_calls'] += 1
                if state['armed']:
                    raise RuntimeError('private-sentinel')
                return self is other

            def __repr__(self):
                return f'_SparseKey({self.name!r})'

        keys = [_SparseKey(index) for index in range(64)]
        value = {key: index for index, key in enumerate(keys)}
        for key in keys[12:]:
            del value[key]
        self.assertEqual(len(value), 12)
        state['armed'] = True
        before = state['eq_calls']
        with self.assertRaises(RuntimeError) as caught:
            takeover.validate_takeover_proof(value)
        error = caught.exception
        self.assertEqual(str(error), EVIDENCE_ERROR)
        self.assertIsNone(error.__cause__)
        self.assertTrue(error.__suppress_context__)
        self.assertEqual(state['eq_calls'] - before, 0)

    def test_failure_is_fixed_value_free_and_never_reflects_input(self):
        sentinel = 'SENTINEL-takeover-private-value'
        value = takeover_proof(lease_expired=sentinel)
        with self.assertRaises(RuntimeError) as caught:
            takeover.validate_takeover_proof(value)
        error = caught.exception
        self.assertEqual(str(error), EVIDENCE_ERROR)
        self.assertIsNone(error.__cause__)
        self.assertTrue(error.__suppress_context__)
        rendered = ''.join(traceback.format_exception(error))
        self.assertNotIn(sentinel, rendered)
        self.assertNotIn(sentinel, repr(error))


class TakeoverEvidenceCacheOfflineTests(unittest.TestCase):
    def assert_invalid(self, fn, *args):
        with self.assertRaises(RuntimeError) as caught:
            fn(*args)
        self.assertEqual(str(caught.exception), EVIDENCE_ERROR)
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(caught.exception.__suppress_context__)

    def test_run_identity_is_strict_lowercase_nonzero_32_hex(self):
        for invalid in (None, '', 'A' * 32, '0' * 32, 'a' * 31, 'a' * 33, 'g' * 32,
                        b'a' * 32, 32):
            with self.subTest(run_id=invalid):
                self.assert_invalid(takeover.TakeoverEvidenceCache, invalid)
        cache = takeover.TakeoverEvidenceCache(CLIENT_RUN_ID)
        self.assertIsNone(cache.snapshot())

    def test_none_takeover_formal_sequence_is_monotone_and_idempotent(self):
        cache = takeover.TakeoverEvidenceCache(CLIENT_RUN_ID)
        self.assertIsNone(cache.snapshot())
        takeover_value = takeover_proof()
        formal_value = formal_proof()
        accepted = cache.accept(takeover_value)
        self.assertEqual(accepted, takeover_value)
        self.assertIsNot(accepted, takeover_value)
        self.assertEqual(cache.snapshot(), takeover_value)
        self.assertEqual(cache.accept(takeover_value), takeover_value)
        self.assertEqual(cache.accept(formal_value), formal_value)
        self.assertEqual(cache.snapshot(), formal_value)
        self.assertEqual(cache.accept(formal_value), formal_value)

    def test_formal_requires_prior_takeover_and_equal_non_phase_baseline(self):
        formal_value = formal_proof()
        fresh = takeover.TakeoverEvidenceCache(CLIENT_RUN_ID)
        self.assert_invalid(fresh.accept, formal_value)
        self.assertIsNone(fresh.snapshot())

        cache = takeover.TakeoverEvidenceCache(CLIENT_RUN_ID)
        cache.accept(takeover_proof())
        for key, wrong in (
            ('job_id', uuid4(50)),
            ('candidate_ids', [uuid4(2), uuid4(51)]),
            ('candidate_ids', [uuid4(3), uuid4(2)]),
            ('task_ids', [uuid4(4), uuid4(52)]),
            ('candidate_count', 3),
            ('candidate_vector_count', 1),
            ('lease_expired', False),
            ('broker_dispatched', False),
            ('attempt_replaced', False),
            ('b_vectors_committed', False),
            ('a_run_returned', False),
            ('candidate_vectors_unchanged', False),
        ):
            with self.subTest(key=key, wrong=wrong):
                self.assert_invalid(cache.accept, formal_proof(**{key: wrong}))
                self.assertEqual(cache.snapshot(), takeover_proof())

    def test_replays_and_fallbacks_after_acceptance_are_rejected(self):
        cache = takeover.TakeoverEvidenceCache(CLIENT_RUN_ID)
        cache.accept(takeover_proof())
        self.assert_invalid(cache.accept, takeover_proof(job_id=uuid4(60)))
        self.assert_invalid(cache.accept, formal_proof(candidate_ids=[uuid4(2), uuid4(61)]))
        cache.accept(formal_proof())
        self.assert_invalid(cache.accept, takeover_proof())
        self.assert_invalid(cache.accept, formal_proof(job_id=uuid4(62)))
        self.assertEqual(cache.snapshot(), formal_proof())

    def test_caller_aliases_cannot_mutate_cached_or_returned_values(self):
        cache = takeover.TakeoverEvidenceCache(CLIENT_RUN_ID)
        source = takeover_proof()
        accepted = cache.accept(source)
        source['candidate_ids'][0] = uuid4(70)
        source['phase'] = FORMAL_PHASE
        self.assertEqual(accepted['candidate_ids'][0], uuid4(2))
        self.assertEqual(cache.snapshot(), takeover_proof())
        accepted['task_ids'][0] = uuid4(71)
        self.assertEqual(cache.snapshot()['task_ids'][0], uuid4(4))
        snapshot = cache.snapshot()
        snapshot['candidate_ids'].append(uuid4(72))
        snapshot['job_id'] = uuid4(73)
        self.assertEqual(cache.snapshot(), takeover_proof())
        self.assertIsNot(cache.snapshot(), cache.snapshot())


class _SupervisorFixture(unittest.TestCase):
    def setUp(self):
        self.engine = FakeEngine(intent())
        self.adapter = docker.DockerInfraAdapter(self.engine, MemoryJournal(), sleep=lambda _: None)
        self.owned = self.adapter.create(intent())
        self.authority = capability.LiveInfraAuthority(self.adapter, self.owned)
        self.tokens = control._new_tokens()
        self.run_id = self.owned.record.intent.run_id
        self.record = {
            'protocol': 2,
            'run_id': self.run_id,
            'repo': str(control.REPO),
            'token_hashes': control._token_hashes(self.tokens),
        }
        self.context = {
            'repo': str(control.REPO),
            'root': '/not-used/owned-root',
            'storage': '/not-used/owned-root/storage',
            'queue': 'owned-takeover-fixture',
            'auth_bypass': '0',
            'metadata': False,
            'fake_url': 'http://127.0.0.1:28600/v1',
            'fake_port': 28600,
            'fake_cases': takeover.TAKEOVER_CASE,
            'python': '/not-used/python',
            'node': '/not-used/node',
        }
        self.listener = object()
        self.identity = {'device': 42, 'inode': 43}
        self.server = MagicMock(name='unbound-in-memory-server')
        self.paths_mock = patch.object(control, 'validate_owned_paths').start()
        self.lease_mock = patch.object(
            control, '_read_record', side_effect=lambda: dict(self.record)).start()
        self.listener_mock = patch.object(
            control, '_api_listener_identity', return_value=dict(self.identity)).start()
        self.addCleanup(patch.stopall)
        with patch.object(control.socket, 'socket', return_value=self.server):
            self.supervisor = control._Supervisor(
                self.context, self.tokens, self.listener, authority=self.authority)
        self.addCleanup(self.supervisor.close)

    def make_supervisor(self, **overrides):
        context = dict(self.context, **overrides)
        with patch.object(control.socket, 'socket', return_value=self.server):
            supervisor = control._Supervisor(
                context, self.tokens, self.listener, authority=self.authority)
        self.addCleanup(supervisor.close)
        return supervisor

    def request(self, supervisor, purpose, action, **fields):
        return supervisor._authorize(
            {'protocol': 2, 'token': self.tokens[purpose], 'action': action, **fields})

    def make_ready(self, supervisor):
        ack = self.request(supervisor, 'setup', 'claim-setup')
        self.request(supervisor, 'setup', 'finish-setup', ticket=ack['setup_ticket'])

    def claim_worker(self, supervisor):
        self.request(supervisor, 'worker', 'claim-worker')

    def ready_worker(self, supervisor):
        self.make_ready(supervisor)
        self.claim_worker(supervisor)

    def assert_error(self, expected, fn, *args, **kwargs):
        with self.assertRaises(RuntimeError) as caught:
            fn(*args, **kwargs)
        self.assertEqual(str(caught.exception), expected)
        self.assertIsNone(caught.exception.__cause__)
        return caught.exception


class SupervisorTakeoverChannelOfflineTests(_SupervisorFixture):
    def setUp(self):
        self.network = patch(
            'socket.socket', side_effect=AssertionError('socket creation forbidden')).start()
        super().setUp()

    def test_inspect_and_frontend_context_keep_their_original_contracts(self):
        before = len(self.engine.calls)
        for purpose in self.tokens:
            with self.subTest(purpose=purpose):
                self.assertEqual(
                    self.request(self.supervisor, purpose, 'inspect'),
                    {'protocol': 2, 'run_id': self.run_id, 'active': True})
        self.make_ready(self.supervisor)
        context = self.request(self.supervisor, 'frontend', 'frontend-context')
        self.assertEqual(
            set(context),
            set(self.context) | {'protocol', 'run_id', 'active', 'authorized_action'})
        self.assertEqual(len(context), 15)
        self.assertEqual(context['authorized_action'], 'frontend-context')
        context['queue'] = 'caller-mutated'
        self.assertEqual(
            self.request(self.supervisor, 'frontend', 'frontend-context')['queue'],
            self.context['queue'])
        self.assertEqual(len(self.engine.calls), before)

    def test_channel_requires_ready_phase_and_worker_claim(self):
        proof = takeover_proof()
        self.assert_error(REQUEST_ERROR, self.request, self.supervisor, 'worker',
                          takeover.TAKEOVER_REPORT_ACTION, proof=proof)
        self.assert_error(REQUEST_ERROR, self.request, self.supervisor, 'frontend',
                          takeover.TAKEOVER_READ_ACTION)
        self.make_ready(self.supervisor)
        self.assert_error(REQUEST_ERROR, self.request, self.supervisor, 'worker',
                          takeover.TAKEOVER_REPORT_ACTION, proof=proof)
        self.assert_error(REQUEST_ERROR, self.request, self.supervisor, 'frontend',
                          takeover.TAKEOVER_READ_ACTION)
        self.claim_worker(self.supervisor)
        self.assertIsNone(self.request(self.supervisor, 'frontend',
                                       takeover.TAKEOVER_READ_ACTION)['proof'])
        self.assertEqual(self.supervisor.phase, 'ready')
        self.assertEqual(self.supervisor.claimed, {'setup', 'worker'})

    def test_pending_takeover_formal_acks_are_exact_and_never_private(self):
        self.ready_worker(self.supervisor)
        before = len(self.engine.calls)
        public = {'protocol': 2, 'run_id': self.run_id, 'active': True}
        pending = self.request(self.supervisor, 'frontend', takeover.TAKEOVER_READ_ACTION)
        self.assertEqual(pending, dict(
            public, authorized_action=takeover.TAKEOVER_READ_ACTION,
            case=takeover.TAKEOVER_CASE, proof=None))

        takeover_value = takeover_proof()
        ack = self.request(self.supervisor, 'worker', takeover.TAKEOVER_REPORT_ACTION,
                           proof=takeover_value)
        self.assertEqual(ack, dict(
            public, authorized_action=takeover.TAKEOVER_REPORT_ACTION,
            case=takeover.TAKEOVER_CASE, phase=TAKEOVER_PHASE,
            job_id=takeover_value['job_id']))
        self.assertEqual(len(ack), 7)
        self.assertEqual(ack, self.request(
            self.supervisor, 'worker', takeover.TAKEOVER_REPORT_ACTION, proof=takeover_value))
        self.assertEqual(self.request(self.supervisor, 'frontend',
                                      takeover.TAKEOVER_READ_ACTION)['proof'], takeover_value)

        formal_value = formal_proof()
        formal_ack = self.request(self.supervisor, 'worker',
                                  takeover.TAKEOVER_REPORT_ACTION, proof=formal_value)
        self.assertEqual(formal_ack, dict(
            public, authorized_action=takeover.TAKEOVER_REPORT_ACTION,
            case=takeover.TAKEOVER_CASE, phase=FORMAL_PHASE,
            job_id=formal_value['job_id']))
        self.assertEqual(formal_ack, self.request(
            self.supervisor, 'worker', takeover.TAKEOVER_REPORT_ACTION, proof=formal_value))
        read = self.request(self.supervisor, 'frontend', takeover.TAKEOVER_READ_ACTION)
        self.assertEqual(len(read), 6)
        self.assertEqual(read['proof'], formal_value)

        encoded = json.dumps([pending, ack, formal_ack, read])
        for secret in (*self.tokens.values(), self.owned.credentials.postgres_password,
                       self.owned.credentials.redis_password,
                       self.owned.record.intent.ownership_nonce):
            self.assertNotIn(secret, encoded)
        for private_key in ('repo', 'root', 'storage', 'queue', 'purpose', 'capability',
                            'ownership_nonce', 'setup_ticket', 'api_listener', 'sql',
                            'path', 'ttl', 'now', 'token_hash'):
            self.assertNotIn(private_key, read)
            self.assertNotIn(private_key, ack)
        self.assertEqual(len(self.engine.calls), before)
        self.assertIs(self.authority.public_snapshot().to_wire()['active'], True)

    def test_wrong_roles_and_malformed_messages_are_refused(self):
        self.ready_worker(self.supervisor)
        proof = takeover_proof()
        for purpose in ('setup', 'api', 'frontend'):
            with self.subTest(report_role=purpose):
                self.assert_error(REQUEST_ERROR, self.request, self.supervisor, purpose,
                                  takeover.TAKEOVER_REPORT_ACTION, proof=proof)
        for purpose in ('setup', 'api', 'worker'):
            with self.subTest(read_role=purpose):
                self.assert_error(REQUEST_ERROR, self.request, self.supervisor, purpose,
                                  takeover.TAKEOVER_READ_ACTION)
        self.assert_error('E2E_CONTROL: unexpected protocol proof fields', self.request,
                          self.supervisor, 'worker', takeover.TAKEOVER_REPORT_ACTION)
        self.assert_error('E2E_CONTROL: unexpected protocol proof fields', self.request,
                          self.supervisor, 'frontend', takeover.TAKEOVER_READ_ACTION,
                          proof=proof)
        for extra in ({'job_id': uuid4(80)}, {'purpose': 'worker'}, {'capability': {}},
                      {'root': '/tmp/x'}, {'sql': 'SELECT 1'}, {'path': '/tmp/x'},
                      {'ttl': 1}, {'token_hash': 'a' * 64}, {'now': 0}):
            with self.subTest(extra=set(extra)):
                message = {'protocol': 2, 'token': self.tokens['frontend'],
                           'action': takeover.TAKEOVER_READ_ACTION, **extra}
                self.assert_error('E2E_CONTROL: unexpected protocol proof fields',
                                  self.supervisor._authorize, message)
        self.assert_error(EVIDENCE_ERROR, self.request, self.supervisor, 'worker',
                          takeover.TAKEOVER_REPORT_ACTION, proof=None)
        self.assert_error(EVIDENCE_ERROR, self.request, self.supervisor, 'worker',
                          takeover.TAKEOVER_REPORT_ACTION,
                          proof=dict(proof, capability={'run_id': CLIENT_RUN_ID}))
        for message in (
            {'protocol': 1, 'token': self.tokens['frontend'],
             'action': takeover.TAKEOVER_READ_ACTION},
            {'protocol': True, 'token': self.tokens['frontend'],
             'action': takeover.TAKEOVER_READ_ACTION},
            {'protocol': 2, 'token': 'unknown', 'action': takeover.TAKEOVER_READ_ACTION},
            {'protocol': 2, 'token': self.tokens['frontend'][:63],
             'action': takeover.TAKEOVER_READ_ACTION},
            {'protocol': 2, 'token': self.tokens['frontend'], 'action': ['read']},
        ):
            with self.subTest(message=set(message)):
                self.assert_error('E2E_CONTROL: invalid or obsolete supervisor request',
                                  self.supervisor._authorize, message)
        self.assert_error('E2E_CONTROL: purpose capability was refused',
                          self.supervisor._authorize,
                          {'protocol': 2, 'token': 'a' * 64,
                           'action': takeover.TAKEOVER_READ_ACTION})
        self.assertIsNone(self.request(self.supervisor, 'frontend',
                                       takeover.TAKEOVER_READ_ACTION)['proof'])
        self.assertEqual(self.supervisor.claimed, {'setup', 'worker'})

    def test_exact_case_and_runtime_flags_gate_only_the_new_channel(self):
        for fake_cases in ('plain_with_source_tag', 'import_worker_takeover_v2',
                           'import_worker_takeover,plain_with_source_tag',
                           'import_worker_takeover_extra'):
            with self.subTest(fake_cases=fake_cases):
                supervisor = self.make_supervisor(fake_cases=fake_cases)
                self.ready_worker(supervisor)
                self.assert_error(REQUEST_ERROR, self.request, supervisor, 'worker',
                                  takeover.TAKEOVER_REPORT_ACTION, proof=takeover_proof())
                self.assert_error(REQUEST_ERROR, self.request, supervisor, 'frontend',
                                  takeover.TAKEOVER_READ_ACTION)
                self.assertEqual(self.request(supervisor, 'frontend', 'inspect')['active'], True)
        for overrides in ({'metadata': True}, {'auth_bypass': '1'}):
            with self.subTest(overrides=overrides):
                supervisor = self.make_supervisor(**overrides)
                self.ready_worker(supervisor)
                self.assert_error(REQUEST_ERROR, self.request, supervisor, 'worker',
                                  takeover.TAKEOVER_REPORT_ACTION, proof=takeover_proof())
                self.assert_error(REQUEST_ERROR, self.request, supervisor, 'frontend',
                                  takeover.TAKEOVER_READ_ACTION)
                self.assertEqual(self.request(supervisor, 'worker', 'inspect')['active'], True)

    def test_identity_liveness_and_custody_failures_precede_the_cache(self):
        self.ready_worker(self.supervisor)
        self.assert_error('E2E_CONTROL: purpose capability was refused',
                          self.supervisor._authorize,
                          {'protocol': 2, 'token': 'b' * 64,
                           'action': takeover.TAKEOVER_REPORT_ACTION,
                           'proof': takeover_proof()})
        self.assertIsNone(self.request(self.supervisor, 'frontend',
                                       takeover.TAKEOVER_READ_ACTION)['proof'])

        drift = dict(self.record, run_id='f' * 32)
        with patch.object(control, '_read_record', side_effect=lambda: dict(drift)):
            self.assert_error('E2E_CONTROL: live owner no longer matches the durable '
                              'purpose-separated lease', self.request, self.supervisor,
                              'worker', takeover.TAKEOVER_REPORT_ACTION,
                              proof=takeover_proof())
        self.assertIsNone(self.request(self.supervisor, 'frontend',
                                       takeover.TAKEOVER_READ_ACTION)['proof'])

        with patch.object(control, 'validate_owned_paths',
                          side_effect=RuntimeError('E2E_CONTROL: synthetic path loss')):
            self.assert_error('E2E_CONTROL: synthetic path loss', self.request,
                              self.supervisor, 'worker', takeover.TAKEOVER_REPORT_ACTION,
                              proof=takeover_proof())
        self.assertIsNone(self.request(self.supervisor, 'frontend',
                                       takeover.TAKEOVER_READ_ACTION)['proof'])

        with patch.object(control, '_api_listener_identity',
                          return_value={'device': 99, 'inode': 100}):
            self.assert_error('E2E_CONTROL: supervisor lost custody of the original '
                              'API listener', self.request, self.supervisor, 'worker',
                              takeover.TAKEOVER_REPORT_ACTION, proof=takeover_proof())
        self.assertIs(self.authority.public_snapshot().to_wire()['active'], False)

    def test_revoked_authority_refuses_both_actions_without_caching(self):
        self.ready_worker(self.supervisor)
        self.authority.revoke()
        self.assert_error('E2E_CONTROL: live authority was revoked', self.request,
                          self.supervisor, 'worker', takeover.TAKEOVER_REPORT_ACTION,
                          proof=takeover_proof())
        self.assert_error('E2E_CONTROL: live authority was revoked', self.request,
                          self.supervisor, 'frontend', takeover.TAKEOVER_READ_ACTION)

    def test_successful_channel_performs_no_engine_or_grant_work(self):
        self.ready_worker(self.supervisor)
        before = len(self.engine.calls)
        self.listener_mock.reset_mock()
        self.lease_mock.reset_mock()
        with patch.object(self.authority, 'backend_grant',
                          side_effect=AssertionError('backend grant forbidden')):
            self.request(self.supervisor, 'worker', takeover.TAKEOVER_REPORT_ACTION,
                         proof=takeover_proof())
            self.request(self.supervisor, 'frontend', takeover.TAKEOVER_READ_ACTION)
        self.assertEqual(len(self.engine.calls), before)
        self.assertEqual(self.lease_mock.call_count, 2)
        self.assertEqual(self.listener_mock.call_count, 2)
        self.assertIs(self.authority.public_snapshot().to_wire()['active'], True)
        self.assertEqual(self.supervisor.phase, 'ready')

    def test_cache_rejections_leave_prior_evidence_readable(self):
        self.ready_worker(self.supervisor)
        self.request(self.supervisor, 'worker', takeover.TAKEOVER_REPORT_ACTION,
                     proof=takeover_proof())
        self.assert_error(EVIDENCE_ERROR, self.request, self.supervisor, 'worker',
                          takeover.TAKEOVER_REPORT_ACTION,
                          proof=takeover_proof(job_id=uuid4(90)))
        self.assertEqual(self.request(self.supervisor, 'frontend',
                                      takeover.TAKEOVER_READ_ACTION)['proof'], takeover_proof())
        self.request(self.supervisor, 'worker', takeover.TAKEOVER_REPORT_ACTION,
                     proof=formal_proof())
        self.assert_error(EVIDENCE_ERROR, self.request, self.supervisor, 'worker',
                          takeover.TAKEOVER_REPORT_ACTION, proof=takeover_proof())
        self.assertEqual(self.request(self.supervisor, 'frontend',
                                      takeover.TAKEOVER_READ_ACTION)['proof'], formal_proof())


class _FakeClient:
    def __init__(self, chunks=()):
        self.sent = bytearray()
        self._chunks = list(chunks)
        self.recvmsg_calls = 0
        self.closed = False
        self.connected = None
        self.timeout = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def settimeout(self, value):
        self.timeout = value

    def connect(self, path):
        self.connected = path

    def sendall(self, data):
        self.sent.extend(data)

    def recv(self, size):
        return self._chunks.pop(0) if self._chunks else b''

    def recvmsg(self, *args, **kwargs):
        self.recvmsg_calls += 1
        raise AssertionError('takeover channel must never adopt descriptors')

    def close(self):
        self.closed = True


class ClientTakeoverChannelOfflineTests(unittest.TestCase):
    def setUp(self):
        self.tokens = control._new_tokens()
        self.record = {
            'protocol': 2,
            'run_id': CLIENT_RUN_ID,
            'repo': str(control.REPO),
            'token_hashes': control._token_hashes(self.tokens),
        }
        self.lease_mock = patch.object(
            control, '_read_record', side_effect=lambda: dict(self.record)).start()
        self.paths_mock = patch.object(control, 'validate_owned_paths').start()
        self.socket_mock = patch.object(control.socket, 'socket').start()
        self.addCleanup(patch.stopall)

    def respond(self, value):
        if isinstance(value, bytes):
            chunks = [value]
        else:
            chunks = [json.dumps(value).encode('ascii')]
        client = _FakeClient(chunks)
        self.socket_mock.side_effect = lambda *args, **kwargs: client
        return client

    def call(self, purpose, fn, *args):
        if purpose == 'frontend':
            env = {'E2E_FRONTEND_TOKEN': self.tokens['frontend']}
        else:
            env = {'E2E_BACKEND_TOKEN': self.tokens[purpose],
                   'E2E_BACKEND_PURPOSE': purpose}
        with patch.dict(os.environ, env, clear=True):
            return fn(*args)

    def assert_error(self, expected, fn, *args):
        with self.assertRaises(RuntimeError) as caught:
            fn(*args)
        self.assertEqual(str(caught.exception), expected)
        self.assertIsNone(caught.exception.__cause__)
        return caught.exception

    @staticmethod
    def read_response(proof=None, **overrides):
        value = {
            'protocol': 2, 'run_id': CLIENT_RUN_ID, 'active': True,
            'authorized_action': takeover.TAKEOVER_READ_ACTION,
            'case': takeover.TAKEOVER_CASE, 'proof': proof,
        }
        value.update(overrides)
        return value

    @staticmethod
    def report_response(proof, **overrides):
        value = {
            'protocol': 2, 'run_id': CLIENT_RUN_ID, 'active': True,
            'authorized_action': takeover.TAKEOVER_REPORT_ACTION,
            'case': takeover.TAKEOVER_CASE, 'phase': proof['phase'],
            'job_id': proof['job_id'],
        }
        value.update(overrides)
        return value

    def test_read_uses_frontend_token_and_exact_request_shape(self):
        client = self.respond(self.read_response())
        self.assertIsNone(self.call('frontend', control.read_import_takeover))
        self.assertEqual(
            json.loads(bytes(client.sent).decode('ascii')),
            {'protocol': 2, 'token': self.tokens['frontend'],
             'action': takeover.TAKEOVER_READ_ACTION})
        self.assertEqual(client.connected, str(control.SOCKET_PATH))
        self.assertEqual(client.timeout, 3)
        self.assertEqual(client.recvmsg_calls, 0)
        self.assertFalse(self.paths_mock.called)
        self.assertTrue(client.closed)

    def test_report_uses_worker_token_and_sends_only_the_validated_proof(self):
        proof = takeover_proof()
        client = self.respond(self.report_response(proof))
        self.assertIsNone(self.call('worker', control.report_import_takeover, proof))
        self.assertEqual(
            json.loads(bytes(client.sent).decode('ascii')),
            {'proof': proof, 'protocol': 2, 'token': self.tokens['worker'],
             'action': takeover.TAKEOVER_REPORT_ACTION})
        self.assertEqual(client.recvmsg_calls, 0)
        self.assertFalse(self.paths_mock.called)

    def test_read_returns_fresh_pending_and_accepted_values(self):
        self.respond(self.read_response())
        self.assertIsNone(self.call('frontend', control.read_import_takeover))
        for value in (takeover_proof(), formal_proof()):
            with self.subTest(phase=value['phase']):
                self.respond(self.read_response(value))
                first = self.call('frontend', control.read_import_takeover)
                self.respond(self.read_response(value))
                second = self.call('frontend', control.read_import_takeover)
                self.assertEqual(first, value)
                self.assertEqual(second, value)
                self.assertIsNot(first, second)
                self.assertIsNot(first['candidate_ids'], second['candidate_ids'])

    def test_read_rejects_every_non_contract_response(self):
        valid = self.read_response(takeover_proof())
        for kind, value in (
            ('extra-key', dict(valid, capability={})),
            ('missing-key', {key: item for key, item in valid.items() if key != 'case'}),
            ('protocol-one', dict(valid, protocol=1)),
            ('protocol-bool', dict(valid, protocol=True)),
            ('protocol-string', dict(valid, protocol='2')),
            ('active-false', dict(valid, active=False)),
            ('active-int', dict(valid, active=1)),
            ('wrong-run', dict(valid, run_id='f' * 32)),
            ('zero-run', dict(valid, run_id='0' * 32)),
            ('wrong-action', dict(valid, authorized_action='inspect')),
            ('wrong-case', dict(valid, case='plain_with_source_tag')),
            ('private-proof', dict(valid, proof=dict(takeover_proof(), capability={}))),
            ('non-dict-proof', dict(valid, proof=5)),
        ):
            with self.subTest(kind=kind):
                self.respond(value)
                expected = EVIDENCE_ERROR if kind in ('private-proof', 'non-dict-proof') \
                    else RESPONSE_ERROR
                self.assert_error(expected, self.call, 'frontend',
                                  control.read_import_takeover)
        for kind, payload in (
            ('invalid-json', b'{not json'),
            ('json-list', b'[]'),
            ('empty', b''),
            ('json-string', b'"x"'),
        ):
            with self.subTest(kind=kind):
                self.respond(payload)
                self.assert_error(RESPONSE_ERROR, self.call, 'frontend',
                                  control.read_import_takeover)

    def test_report_ack_must_match_the_validated_sent_proof(self):
        proof = takeover_proof()
        valid = self.report_response(proof)
        for kind, value in (
            ('wrong-phase', dict(valid, phase=FORMAL_PHASE)),
            ('wrong-job', dict(valid, job_id=uuid4(95))),
            ('missing-job', {key: item for key, item in valid.items() if key != 'job_id'}),
            ('read-shaped', self.read_response(proof)),
            ('private-extra', dict(valid, capability={})),
            ('protocol-bool', dict(valid, protocol=True)),
            ('active-false', dict(valid, active=False)),
            ('wrong-run', dict(valid, run_id='e' * 32)),
            ('wrong-action', dict(valid, authorized_action=takeover.TAKEOVER_READ_ACTION)),
            ('wrong-case', dict(valid, case='plain_with_source_tag')),
        ):
            with self.subTest(kind=kind):
                self.respond(value)
                self.assert_error(RESPONSE_ERROR, self.call, 'worker',
                                  control.report_import_takeover, proof)
        self.respond(b'{broken')
        self.assert_error(RESPONSE_ERROR, self.call, 'worker',
                          control.report_import_takeover, proof)

    def test_invalid_local_proof_fails_before_any_io(self):
        self.lease_mock.side_effect = AssertionError('lease must not be read')
        self.socket_mock.side_effect = AssertionError('socket must not be opened')
        for invalid in (None, {}, dict(takeover_proof(), capability={}),
                        takeover_proof(candidate_count=True)):
            with self.subTest(kind=type(invalid).__name__):
                self.assert_error(EVIDENCE_ERROR, self.call, 'worker',
                                  control.report_import_takeover, invalid)

    def test_purpose_mismatch_is_refused_before_the_durable_lease(self):
        self.lease_mock.side_effect = AssertionError('lease must not be read')
        self.assert_error('E2E_CONTROL: supervisor capability does not authorize '
                          'this purpose', self.call, 'frontend',
                          control.report_import_takeover, takeover_proof())
        self.assert_error('E2E_CONTROL: supervisor capability does not authorize '
                          'this purpose', self.call, 'worker',
                          control.read_import_takeover)

    def test_new_success_path_does_not_run_legacy_context_validation(self):
        with patch.object(control, 'validate_owned_paths',
                          side_effect=AssertionError('legacy path validation ran')):
            self.respond(self.read_response())
            self.assertIsNone(self.call('frontend', control.read_import_takeover))
            self.respond(self.report_response(takeover_proof()))
            self.assertIsNone(self.call('worker', control.report_import_takeover,
                                        takeover_proof()))
            self.respond({'protocol': 2, 'run_id': CLIENT_RUN_ID, 'active': True})
            self.assertEqual(self.call('frontend', control.require_controlled_runtime),
                             {'protocol': 2, 'run_id': CLIENT_RUN_ID, 'active': True})
            self.respond({'protocol': 2, 'run_id': CLIENT_RUN_ID, 'active': True,
                          'authorized_action': 'frontend-context',
                          'repo': str(control.REPO), 'root': '/not-used/owned-root'})
            with self.assertRaises(AssertionError) as caught:
                self.call('frontend', control.frontend_context)
            self.assertEqual(str(caught.exception), 'legacy path validation ran')

    def test_wrappers_expose_no_caller_target_parameters(self):
        self.assertEqual(list(inspect.signature(control.read_import_takeover).parameters), [])
        self.assertEqual(list(inspect.signature(control.report_import_takeover).parameters),
                         ['proof'])
        with self.assertRaises(TypeError):
            control.read_import_takeover('x')
        with self.assertRaises(TypeError):
            control.report_import_takeover(takeover_proof(), job_id=uuid4(96))
        with self.assertRaises(TypeError):
            control.report_import_takeover()


class SupervisorClientTransportOfflineTests(_SupervisorFixture):
    """Real `_serve` and real `_request` over an anonymous socketpair."""

    def setUp(self):
        super().setUp()
        self.pairs = [socket.socketpair() for _ in range(9)]
        self.addCleanup(self._close_pairs)
        self.client_ends = [pair[0] for pair in self.pairs]
        self.server_ends = [pair[1] for pair in self.pairs]

    def _close_pairs(self):
        self.supervisor.active = False
        server = getattr(self.supervisor, 'server', None)
        if server is not None and hasattr(server, 'accept'):
            server.accept.side_effect = OSError('stop')
        for pair in self.pairs:
            for end in pair:
                end.close()

    def test_two_phase_channel_over_real_transport(self):
        accept = MagicMock()
        accept.accept.side_effect = [(end, '') for end in self.server_ends]
        self.supervisor.server = accept
        self.supervisor.active = True
        thread = threading.Thread(target=self.supervisor._serve, daemon=True)
        thread.start()
        clients = []

        class _Client:
            def __init__(self, sock):
                self._sock = sock
                self.sent = bytearray()
                self.recvmsg_calls = 0

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.close()

            def settimeout(self, value):
                self._sock.settimeout(value)

            def connect(self, path):
                self.path = path

            def sendall(self, data):
                self.sent.extend(data)
                self._sock.sendall(data)

            def recv(self, size):
                return self._sock.recv(size)

            def recvmsg(self, *args, **kwargs):
                self.recvmsg_calls += 1
                raise AssertionError('takeover channel must not adopt descriptors')

            def close(self):
                self._sock.close()

        def factory(*args, **kwargs):
            client = _Client(self.client_ends.pop(0))
            clients.append(client)
            return client

        self.socket_mock = patch.object(control.socket, 'socket',
                                        side_effect=factory).start()

        def call(purpose, fn, *args):
            if purpose == 'frontend':
                env = {'E2E_FRONTEND_TOKEN': self.tokens['frontend']}
            else:
                env = {'E2E_BACKEND_TOKEN': self.tokens[purpose],
                       'E2E_BACKEND_PURPOSE': purpose}
            with patch.dict(os.environ, env, clear=True):
                return fn(*args)

        setup_ack = call('setup', control.claim_backend, 'setup')
        call('setup', control.finish_setup, setup_ack['setup_ticket'])
        call('worker', control.claim_backend, 'worker')
        self.assertIsNone(call('frontend', control.read_import_takeover))
        self.assertIsNone(call('worker', control.report_import_takeover, takeover_proof()))
        self.assertEqual(call('frontend', control.read_import_takeover), takeover_proof())
        self.assertIsNone(call('worker', control.report_import_takeover, formal_proof()))
        self.assertEqual(call('frontend', control.read_import_takeover), formal_proof())

        self.supervisor.active = False
        accept.accept.side_effect = OSError('stop')
        self.client_ends[0].close()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertTrue(all(client.recvmsg_calls == 0 for client in clients))
        self.assertTrue(all(client.sent.endswith(b'\n') for client in clients))


if __name__ == '__main__':
    unittest.main()
