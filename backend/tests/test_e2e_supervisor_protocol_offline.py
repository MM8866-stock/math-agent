"""Protocol v2 decisions with a real authority over FakeEngine data.

No sockets are bound/connected, no durable lease is read/written and no children
are started. Listener/path/lease I/O is replaced explicitly: this does NOT prove
Unix transport identity, FD custody, real Docker ownership or lifecycle safety.
"""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import e2e_capability as capability  # noqa: E402
import e2e_control as control  # noqa: E402
import e2e_infra as infra  # noqa: E402
import e2e_infra_docker as docker  # noqa: E402
from tests.test_e2e_infra_docker_offline import FakeEngine, MemoryJournal, intent  # noqa: E402


class SupervisorProtocolOfflineTests(unittest.TestCase):
    def setUp(self):
        self.network = patch('socket.socket', side_effect=AssertionError('socket creation forbidden'))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.engine = FakeEngine(intent())
        self.adapter = docker.DockerInfraAdapter(self.engine, MemoryJournal(), sleep=lambda _: None)
        self.owned = self.adapter.create(intent())
        self.authority = capability.LiveInfraAuthority(self.adapter, self.owned)
        self.tokens = control._new_tokens()
        self.record = {'protocol': 2, 'run_id': self.owned.record.intent.run_id,
                       'repo': str(control.REPO), 'token_hashes': control._token_hashes(self.tokens)}
        self.context = {
            'repo': str(control.REPO), 'root': '/not-used/owned-root',
            'storage': '/not-used/owned-root/storage', 'queue': 'owned-protocol-fixture',
            'auth_bypass': '0', 'metadata': False, 'fake_url': 'http://127.0.0.1:28600/v1',
            'fake_port': 28600, 'fake_cases': 'plain_with_source_tag',
            'python': '/not-used/python', 'node': '/not-used/node',
        }
        self.listener = object()
        self.identity = {'device': 42, 'inode': 43}
        self.server = MagicMock(name='unbound-in-memory-server')
        self.paths = patch.object(control, 'validate_owned_paths')
        self.paths.start()
        self.addCleanup(self.paths.stop)
        self.lease = patch.object(control, '_read_record', side_effect=lambda: dict(self.record))
        self.lease.start()
        self.addCleanup(self.lease.stop)
        self.listener_check = patch.object(control, '_api_listener_identity', return_value=dict(self.identity))
        self.listener_mock = self.listener_check.start()
        self.addCleanup(self.listener_check.stop)
        with patch.object(control.socket, 'socket', return_value=self.server):
            self.supervisor = control._Supervisor(self.context, self.tokens, self.listener,
                                                  authority=self.authority)
        self.addCleanup(self.supervisor.close)

    def request(self, purpose, action, **fields):
        return self.supervisor._authorize({'protocol': 2, 'token': self.tokens[purpose],
                                           'action': action, **fields})

    def ready(self):
        response = self.request('setup', 'claim-setup')
        self.request('setup', 'finish-setup', ticket=response['setup_ticket'])

    def test_purpose_tokens_are_independent_and_only_hashes_form_durable_proof(self):
        self.assertEqual(set(self.tokens), {'frontend', 'setup', 'api', 'worker'})
        self.assertEqual(len(set(self.tokens.values())), 4)
        for purpose, token in self.tokens.items():
            self.assertRegex(token, r'^[0-9a-f]{64}$')
            self.assertEqual(self.record['token_hashes'][purpose], hashlib.sha256(token.encode()).hexdigest())
            self.assertNotIn(token, json.dumps(self.record))
        duplicate = dict(self.tokens, api=self.tokens['frontend'])
        for invalid in (duplicate, {'frontend': self.tokens['frontend']},
                        dict(self.tokens, extra='a' * 64), dict(self.tokens, worker='short')):
            with self.subTest(kind=set(invalid)), self.assertRaises(RuntimeError):
                control._token_hashes(invalid)

    def test_every_role_inspect_has_exact_public_keys_and_no_private_material(self):
        before = len(self.engine.calls)
        for purpose in self.tokens:
            public = self.request(purpose, 'inspect')
            self.assertEqual(public, {'protocol': 2, 'run_id': self.owned.record.intent.run_id, 'active': True})
            for secret in self.tokens.values():
                self.assertNotIn(secret, json.dumps(public))
            self.assertNotIn(self.owned.credentials.postgres_password, json.dumps(public))
            self.assertNotIn(self.owned.credentials.redis_password, json.dumps(public))
        self.assertEqual(len(self.engine.calls), before, 'inspect must not call the fake Engine')

    def test_frontend_context_is_explicit_non_private_and_not_a_backend_capability(self):
        response = self.request('frontend', 'frontend-context')
        self.assertEqual(set(response), set(self.context) | {'protocol', 'run_id', 'active', 'authorized_action'})
        self.assertEqual(response['authorized_action'], 'frontend-context')
        encoded = json.dumps(response)
        for value in (*self.tokens.values(), self.owned.credentials.postgres_password,
                      self.owned.credentials.redis_password, self.owned.record.intent.ownership_nonce):
            self.assertNotIn(value, encoded)
        response['queue'] = 'caller-mutated'
        self.assertEqual(self.request('frontend', 'frontend-context')['queue'], self.context['queue'])
        for action in ('claim-setup', 'claim-api', 'claim-worker', 'check-backend', 'finish-setup'):
            with self.subTest(action=action), self.assertRaises(RuntimeError):
                extra = {'ticket': 'a' * 64} if action == 'finish-setup' else {}
                self.request('frontend', action, **extra)
        self.assertEqual(self.supervisor.phase, 'allocated')
        self.assertEqual(self.supervisor.claimed, set())

    def test_obsolete_or_self_reported_purpose_proofs_are_rejected(self):
        valid = {'protocol': 2, 'token': self.tokens['frontend'], 'action': 'inspect'}
        invalid = [dict(valid, protocol=1), dict(valid, protocol=True),
                   dict(valid, token='unknown'), dict(valid, purpose='setup'),
                   dict(valid, token_hash='a' * 64), dict(valid, action=['inspect']),
                   dict(valid, ticket='unexpected')]
        for request in invalid:
            with self.subTest(keys=set(request)), self.assertRaises(RuntimeError):
                self.supervisor._authorize(request)
        self.assertEqual(self.supervisor.claimed, set())

    def test_setup_ticket_is_exact_single_use_and_phase_restricts_each_backend(self):
        for purpose in ('api', 'worker'):
            with self.subTest(purpose=purpose), self.assertRaises(RuntimeError):
                self.request(purpose, 'claim-' + purpose)
        setup = self.request('setup', 'claim-setup')
        self.assertEqual(setup['capability']['purpose'], 'setup')
        self.assertEqual(self.supervisor.phase, 'setting-up')
        self.assertEqual(self.request('setup', 'check-backend')['lifecycle_phase'], 'setting-up')
        with self.assertRaises(RuntimeError):
            self.request('setup', 'claim-setup')
        with self.assertRaises(RuntimeError):
            self.request('setup', 'finish-setup', ticket='wrong')
        with self.assertRaises(RuntimeError):
            self.request('api', 'finish-setup', ticket=setup['setup_ticket'])
        self.assertEqual(self.supervisor.phase, 'setting-up')
        finished = self.request('setup', 'finish-setup', ticket=setup['setup_ticket'])
        self.assertEqual(set(finished), {'protocol', 'run_id', 'active', 'authorized_action',
                                         'purpose', 'lifecycle_phase'})
        self.assertIsNone(self.supervisor.setup_ticket)
        for action, fields in [('finish-setup', {'ticket': setup['setup_ticket']}), ('check-backend', {})]:
            with self.subTest(action=action), self.assertRaises(RuntimeError):
                self.request('setup', action, **fields)

    def test_backend_tokens_cannot_claim_other_roles_and_private_wires_are_redacted(self):
        self.ready()
        for purpose, other in [('api', 'worker'), ('worker', 'api'), ('setup', 'api')]:
            with self.subTest(purpose=purpose), self.assertRaises(RuntimeError):
                self.request(purpose, 'claim-' + other)
        for purpose in ('api', 'worker'):
            response = self.request(purpose, 'claim-' + purpose)
            self.assertEqual(response['purpose'], purpose)
            private = response['capability']
            self.assertEqual(private['purpose'], purpose)
            self.assertEqual(private['postgres']['client']['host'], '127.0.0.1')
            self.assertNotEqual(private['postgres']['client']['port'], private['postgres']['server']['port'])
            self.assertEqual('api_listener' in response, purpose == 'api')
            if purpose == 'api':
                self.assertEqual(response['api_listener'], self.identity)
            for secret in (self.owned.credentials.postgres_password, self.owned.credentials.redis_password):
                self.assertIn(secret, json.dumps(response))
                for nested in (response, private, private['postgres'], private['redis']):
                    self.assertNotIn(secret, repr(nested))
            self.assertEqual(self.request(purpose, 'check-backend')['purpose'], purpose)
            with self.assertRaises(RuntimeError):
                self.request(purpose, 'claim-' + purpose)
        self.assertEqual(self.adapter.record.state, infra.ResourceState.VERIFIED)

    def test_checks_require_prior_role_claim(self):
        self.ready()
        for purpose in ('api', 'worker'):
            with self.subTest(purpose=purpose), self.assertRaises(RuntimeError):
                self.request(purpose, 'check-backend')
        for purpose in ('setup', 'api', 'worker'):
            with self.subTest(purpose=purpose), self.assertRaises(RuntimeError):
                self.request(purpose, 'frontend-context')

    def test_each_private_check_revalidates_live_original_owner(self):
        self.ready()
        self.request('worker', 'claim-worker')
        old = self.adapter.record
        self.adapter._record = replace(old)
        self.assertFalse(self.request('frontend', 'inspect')['active'])
        self.adapter._record = old
        self.assertFalse(self.request('api', 'inspect')['active'])
        with self.assertRaises(RuntimeError):
            self.request('worker', 'check-backend')
        with self.assertRaises(RuntimeError):
            self.request('frontend', 'frontend-context')

    def test_lease_drift_refuses_before_private_grant(self):
        self.ready()
        self.record['token_hashes'] = dict(self.record['token_hashes'], api='f' * 64)
        with patch.object(self.authority, 'backend_grant', wraps=self.authority.backend_grant) as grant:
            with self.assertRaises(RuntimeError):
                self.request('api', 'claim-api')
            grant.assert_not_called()
        self.assertNotIn('api', self.supervisor.claimed)

    def test_listener_identity_loss_revokes_authority_before_private_use(self):
        self.ready()
        self.listener_mock.return_value = dict(self.identity, inode=99)
        with self.assertRaises(RuntimeError):
            self.request('api', 'claim-api')
        self.assertFalse(self.authority.public_snapshot().active)
        self.assertFalse(self.request('frontend', 'inspect')['active'])

    def test_client_rejects_legacy_mixed_or_wrong_role_proof_before_lease_io(self):
        front, backend = self.tokens['frontend'], self.tokens['api']
        invalid = [
            {}, {'E2E_CONTROL_TOKEN': front},
            {'E2E_FRONTEND_TOKEN': front, 'E2E_CONTROL_TOKEN': backend},
            {'E2E_FRONTEND_TOKEN': front, 'E2E_BACKEND_TOKEN': backend, 'E2E_BACKEND_PURPOSE': 'api'},
            {'E2E_BACKEND_TOKEN': backend, 'E2E_BACKEND_PURPOSE': 'frontend'},
            {'E2E_BACKEND_TOKEN': backend}, {'E2E_FRONTEND_TOKEN': 'short'},
        ]
        for environment in invalid:
            with self.subTest(keys=set(environment)), \
                    patch.dict(control.os.environ, environment, clear=True), \
                    patch.object(control, '_read_record', side_effect=AssertionError('lease read unexpectedly')):
                with self.assertRaises(RuntimeError):
                    control.require_controlled_runtime()
        with patch.dict(control.os.environ, {'E2E_FRONTEND_TOKEN': front}, clear=True), \
                patch.object(control, '_read_record', side_effect=AssertionError('lease read unexpectedly')):
            with self.assertRaises(RuntimeError):
                control.claim_api_listener()

    def test_constructor_failures_close_only_control_socket_not_original_listener(self):
        # Retains the old protocol's four failure cases under the v2 constructor.
        for method in ('set_inheritable', 'bind', 'listen', 'settimeout'):
            server = MagicMock()
            getattr(server, method).side_effect = OSError('synthetic control error')
            listener = MagicMock()
            with self.subTest(method=method), \
                    patch.object(control.socket, 'socket', return_value=server):
                with self.assertRaisesRegex(OSError, 'synthetic control error'):
                    control._Supervisor(self.context, self.tokens, listener, authority=self.authority)
            server.close.assert_called_once()
            listener.close.assert_not_called()

    def test_child_environment_contains_only_its_role_token_and_no_inherited_secrets(self):
        hostile = {'E2E_CONTROL_TOKEN': 'old-shared', 'PGPASSWORD': 'foreign', 'OPENAI_API_KEY': 'foreign',
                   'E2E_BACKEND_TOKEN': 'foreign', 'NODE_OPTIONS': 'foreign'}
        with patch.dict(control.os.environ, hostile):
            for purpose, token in self.tokens.items():
                environment = control._environment(self.context, token, '/fixture/bin/node',
                                                   '/fixture/bin/python', purpose=purpose)
                present = {key for key in environment if key in control.CAPABILITY_KEYS}
                expected = {'E2E_FRONTEND_TOKEN'} if purpose == 'frontend' else {'E2E_BACKEND_TOKEN', 'E2E_BACKEND_PURPOSE'}
                self.assertEqual(present, expected)
                for key in ('E2E_CONTROL_TOKEN', 'PGPASSWORD', 'OPENAI_API_KEY', 'NODE_OPTIONS'):
                    self.assertNotIn(key, environment)
                for other, other_token in self.tokens.items():
                    if other != purpose:
                        self.assertNotIn(other_token, environment.values())


if __name__ == '__main__':
    unittest.main()
