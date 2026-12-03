"""Private DTO parsing and per-operation scope checks with fake authority I/O.

No socket is created, container started, SQL executed, or Redis contacted. These
are parser/renewal contract checks, NOT actual lifecycle or ownership evidence.
"""
import copy
import os
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import e2e_backend as backend  # noqa: E402
import e2e_capability as capability  # noqa: E402
import e2e_infra_docker as docker  # noqa: E402
from tests.test_e2e_infra_docker_offline import FakeEngine, MemoryJournal, intent  # noqa: E402


class BackendContextOfflineTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.object(socket, 'socket', side_effect=AssertionError('network/socket creation forbidden')).start()
        self.adapter = docker.DockerInfraAdapter(FakeEngine(intent()), MemoryJournal(), sleep=lambda _: None)
        self.owned = self.adapter.create(intent())
        self.authority = capability.LiveInfraAuthority(self.adapter, self.owned)
        self.response = {
            'protocol': 2, 'run_id': self.owned.record.intent.run_id, 'active': True,
            'purpose': 'api', 'authorized_action': 'claim-api', 'lifecycle_phase': 'ready',
            'repo': str(backend.REPO), 'root': '/offline/root', 'storage': '/offline/root/storage',
            'queue': 'offline-queue', 'auth_bypass': '0',
            'capability': self.authority.backend_grant('api').to_wire(),
        }

    def test_private_parser_keeps_nat_server_separate_and_preserves_redis_credentials(self):
        context = backend._backend_context(self.response, 'api')
        wire = self.response['capability']
        self.assertEqual(context['db_host'], wire['postgres']['client']['host'])
        self.assertEqual(context['db_port'], wire['postgres']['client']['port'])
        self.assertNotEqual(context['db_port'], wire['postgres']['server']['port'])
        pg, redis = urlsplit(context['database_sync']), urlsplit(context['redis'])
        self.assertEqual(pg.hostname, '127.0.0.1')
        self.assertEqual(pg.password, self.owned.credentials.postgres_password)
        self.assertEqual(redis.username, 'default')
        self.assertEqual(redis.password, self.owned.credentials.redis_password)
        self.assertEqual(redis.path, '/15')
        self.assertNotIn(self.owned.credentials.postgres_password, repr(context))
        self.assertNotIn(self.owned.credentials.redis_password, repr(context))
        self.assertNotIn('database_sync', self.authority.public_snapshot().to_wire())

    def test_public_or_wrong_purpose_version_and_malformed_private_values_are_rejected(self):
        def modified(path, value):
            response = copy.deepcopy(self.response)
            item = response
            for part in path[:-1]:
                item = item[part]
            item[path[-1]] = value
            return response

        invalid = [
            self.authority.public_snapshot().to_wire(),
            modified(('protocol',), 1), modified(('active',), False),
            modified(('purpose',), 'worker'), modified(('authorized_action',), 'inspect'),
            modified(('capability', 'protocol'), 2), modified(('capability', 'protocol'), True),
            modified(('capability', 'protocol'), 1.0),
            modified(('capability', 'active'), False), modified(('capability', 'purpose'), 'worker'),
            modified(('capability', 'run_id'), 'c' * 32),
            modified(('capability', 'resources', 'postgres_container_id'), 'not-an-id'),
            modified(('capability', 'postgres', 'client', 'host'), '10.0.0.1'),
            modified(('capability', 'postgres', 'client', 'port'), True),
            modified(('capability', 'postgres', 'server', 'instance_nonce'), 'c' * 64),
            modified(('capability', 'postgres', 'password'), 'STUB_SECRET'),
            modified(('capability', 'redis', 'password'), 'STUB_SECRET'),
            modified(('capability', 'redis', 'selected_database'), 0),
            modified(('capability', 'redis', 'selected_database'), True),
            modified(('capability', 'redis', 'server', 'instance_id'), 'not-a-run-id'),
        ]
        for index, value in enumerate(invalid):
            with self.subTest(index=index):
                with self.assertRaisesRegex(RuntimeError, '^E2E_CONTROL: invalid private backend capability$') as raised:
                    backend._backend_context(value, 'api')
                self.assertNotIn('STUB_SECRET', str(raised.exception))
        forged = copy.deepcopy(self.response)
        forged.update(purpose='frontend', authorized_action='claim-frontend')
        forged['capability']['purpose'] = 'frontend'
        with self.assertRaises(RuntimeError):
            backend._backend_context(forged, 'frontend')

    def test_schema_additions_or_incomplete_resource_identity_are_not_ignored(self):
        for path in (('capability',), ('capability', 'postgres'), ('capability', 'redis'),
                     ('capability', 'postgres', 'client'), ('capability', 'redis', 'server')):
            value = copy.deepcopy(self.response)
            item = value
            for part in path:
                item = item[part]
            item['unexpected'] = 'STUB_SECRET'
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                backend._backend_context(value, 'api')
        value = copy.deepcopy(self.response)
        value['capability']['resources']['redis_container_id'] = None
        with self.assertRaises(RuntimeError):
            backend._backend_context(value, 'api')

    def test_every_operation_renews_and_pins_complete_scope_not_only_run_id(self):
        initial = backend._backend_context(self.response, 'api')
        checked = copy.deepcopy(self.response)
        checked['authorized_action'] = 'check-backend'
        with patch.object(backend, '_CONTEXT', initial), patch.object(backend, '_PURPOSE', 'api'), \
                patch.object(backend, 'validate_owned_paths') as paths, \
                patch.object(backend, 'check_backend', return_value=checked) as renew, \
                patch.dict(os.environ, {'ENV': 'testing', 'E2E_ALLOW_RESET': '1', 'AUTH_BYPASS_FOR_TEST': '0'}, clear=True):
            self.assertEqual(backend.require_backend_context(), backend._backend_context(checked, 'api'))
            renew.assert_called_once_with('api')
            paths.assert_called_once()
            for field in ('repo', 'root', 'storage', 'queue'):
                changed = copy.deepcopy(checked)
                changed[field] = 'changed-but-same-run-id'
                renew.return_value = changed
                with self.subTest(field=field), self.assertRaisesRegex(RuntimeError, 'private scope changed'):
                    backend.require_backend_context()
            changed = copy.deepcopy(checked)
            changed['capability']['postgres']['password'] = 'f' * 64
            renew.return_value = changed
            with self.assertRaisesRegex(RuntimeError, 'private scope changed'):
                backend.require_backend_context()
            renew.side_effect = RuntimeError('revoked by fake owner')
            with self.assertRaisesRegex(RuntimeError, 'revoked by fake owner'):
                backend.require_backend_context()

    def test_direct_context_reset_role_and_changed_environment_are_closed(self):
        with patch.object(backend, '_CONTEXT', None), patch.object(backend, '_PURPOSE', None), \
                patch.object(backend, 'check_backend', side_effect=AssertionError('unexpected renewal')):
            with self.assertRaisesRegex(RuntimeError, 'direct backend entry is closed'):
                backend.require_backend_context()
        with patch.object(backend, 'require_backend_context', return_value={'lifecycle_phase': 'setting-up'}), \
                patch.object(backend, '_PURPOSE', 'api'):
            with self.assertRaisesRegex(RuntimeError, 'single claimed setup process'):
                backend.require_setup_context()
        initial = backend._backend_context(self.response, 'api')
        with patch.object(backend, '_CONTEXT', initial), patch.object(backend, '_PURPOSE', 'api'), \
                patch.object(backend, 'validate_owned_paths'), \
                patch.object(backend, 'check_backend', return_value=self.response):
            for environment in ({}, {'ENV': 'testing', 'E2E_ALLOW_RESET': '0'},
                                {'ENV': 'testing', 'E2E_ALLOW_RESET': '1', 'AUTH_BYPASS_FOR_TEST': '1'}):
                with self.subTest(keys=set(environment)), patch.dict(os.environ, environment, clear=True):
                    with self.assertRaises(RuntimeError):
                        backend.require_backend_context()


if __name__ == '__main__':
    unittest.main()
