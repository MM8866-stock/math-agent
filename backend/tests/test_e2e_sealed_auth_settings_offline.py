"""Pure private-grant -> auth settings checks; no app config or network loaded.

Fake Docker observations do NOT prove real resource ownership. These tests only
verify the backend's closed configuration transform and signing-key domains.
"""
import base64
import copy
import os
from pathlib import Path
import socket
import sys
import textwrap
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import e2e_backend as backend  # noqa: E402
import e2e_capability as capability  # noqa: E402
import e2e_infra_docker as docker  # noqa: E402
from tests.test_e2e_infra_docker_offline import FakeEngine, MemoryJournal, intent  # noqa: E402


class SealedAuthSettingsOfflineTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.object(socket, 'socket', side_effect=AssertionError('socket creation forbidden')).start()
        self.adapter = docker.DockerInfraAdapter(FakeEngine(intent()), MemoryJournal(), sleep=lambda _: None)
        self.owned = self.adapter.create(intent())
        self.authority = capability.LiveInfraAuthority(self.adapter, self.owned)

    def context(self, purpose='api', *, changed_credentials=False):
        wire = self.authority.backend_grant(purpose).to_wire()
        if changed_credentials:
            wire = copy.deepcopy(wire)
            wire['postgres']['password'] = 'c' * 64
            wire['redis']['password'] = 'd' * 64
        response = {
            'protocol': 2, 'run_id': self.owned.record.intent.run_id, 'active': True,
            'purpose': purpose, 'authorized_action': 'claim-' + purpose,
            'lifecycle_phase': 'setting-up' if purpose == 'setup' else 'ready',
            'repo': str(backend.REPO), 'root': '/offline/root', 'storage': '/offline/root/storage',
            'queue': 'offline-queue', 'auth_bypass': '0', 'capability': wire,
        }
        context = backend._backend_context(response, purpose)
        context.update(metadata=False, fake_port=18765)
        return context

    def test_settings_use_numeric_loopback_origin_and_independent_valid_family_key(self):
        settings = backend._settings(self.context())
        self.assertEqual(settings['BROWSER_AUTH_ORIGIN'], 'http://127.0.0.1:3000')
        self.assertIs(settings['BROWSER_AUTH_ALLOW_LOCAL_HTTP'], True)
        self.assertEqual(settings['ENV'], 'testing')
        self.assertEqual(settings['AUTH_BYPASS_FOR_TEST'], '0')
        key = settings['BROWSER_AUTH_FAMILY_KEY']
        self.assertIs(type(key), str)
        decoded = base64.urlsafe_b64decode(key + '=')
        self.assertEqual(len(decoded), 32)
        self.assertEqual(base64.urlsafe_b64encode(decoded).decode().rstrip('='), key)
        jwt = settings['JWT_SECRET']
        self.assertIs(type(jwt), str)
        self.assertGreaterEqual(len(jwt.encode()), 32)
        self.assertNotEqual(jwt, 'e2e-only-signing-secret-not-a-host-credential')
        self.assertNotEqual(jwt, key)

    def test_all_backend_roles_derive_same_run_keys_but_other_credentials_do_not(self):
        settings = [backend._settings(self.context(purpose)) for purpose in ('setup', 'api', 'worker')]
        for field in ('JWT_SECRET', 'BROWSER_AUTH_FAMILY_KEY'):
            self.assertEqual(len({item[field] for item in settings}), 1)
            changed = backend._settings(self.context(changed_credentials=True))
            self.assertNotEqual(settings[0][field], changed[field])

    def test_hostile_host_environment_cannot_change_closed_settings_or_secrets(self):
        grant = self.context()
        expected = backend._settings(grant)
        poison = {
            'ENV': 'production', 'AUTH_BYPASS_FOR_TEST': '1', 'JWT_SECRET': 'HOST_SECRET',
            'BROWSER_AUTH_FAMILY_KEY': 'HOST_SECRET', 'BROWSER_AUTH_ORIGIN': 'https://foreign.invalid',
            'DATABASE_URL_SYNC': 'postgresql://foreign.invalid/main', 'REDIS_URL': 'redis://foreign.invalid/0',
            'LLM_API_KEY': 'HOST_SECRET', 'SILICONFLOW_API_KEY': 'HOST_SECRET',
            'MODEL_HUB_TEST_REDIS_URL': 'redis://foreign.invalid/1',
            'MODEL_HUB_DIAGNOSTIC_REDIS_URL': 'redis://foreign.invalid/2',
            'MODEL_HUB_SPLIT_REDIS_URL': 'redis://foreign.invalid/3',
            'MODEL_METRICS_MAINTENANCE_DATABASE_URL': 'postgresql://foreign.invalid/main',
            'HTTPS_PROXY': 'https://foreign.invalid', 'PGHOSTADDR': 'foreign.invalid',
        }
        with patch.dict(os.environ, poison, clear=True):
            actual = backend._settings(grant)
        self.assertEqual(actual, expected)
        self.assertNotIn('HOST_SECRET', repr(actual))
        self.assertNotIn('foreign.invalid', repr(actual))
        self.assertNotIn('MODEL_METRICS_MAINTENANCE_DATABASE_URL', actual)
        for field in ('MODEL_HUB_TEST_REDIS_URL', 'MODEL_HUB_DIAGNOSTIC_REDIS_URL',
                      'MODEL_HUB_SPLIT_REDIS_URL',
                      'LLM_API_URL', 'LLM_API_KEY', 'SILICONFLOW_API_KEY', 'SILICONFLOW_API_URL',
                      'MINERU_BASE_URL', 'MINERU_TOKEN', 'ZJW_COOKIE_FILE', 'ZJW_COOKIE_OWNER_ID'):
            self.assertEqual(actual[field], '', field)
        self.assertIs(actual['METADATA_ANALYSIS_ENABLED'], False)
        self.assertEqual(actual['MATH_AGENT_INTRANET_ALLOWLIST'], [])

    def test_each_settings_result_has_independent_mutable_containers(self):
        grant = self.context()
        first, second = backend._settings(grant), backend._settings(grant)
        first['MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS'].append('TEST_POISON')
        first['MATH_AGENT_INTRANET_ALLOWLIST'].append({'target_id': 'TEST_POISON'})
        self.assertEqual(second['MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS'], [])
        self.assertEqual(second['MATH_AGENT_INTRANET_ALLOWLIST'], [])
        third = backend._settings(grant)
        self.assertNotIn('TEST_POISON', repr(third))


class RealSealedAppImportOfflineTests(unittest.TestCase):
    def test_real_settings_and_app_engine_import_use_closed_non_echo_contract(self):
        # A fresh interpreter is essential: arming Settings and installing the
        # constructor guards are intentionally irreversible process-local seams.
        # Fake ownership/context is explicit; this does NOT verify an owner or
        # connect either application engine to any PostgreSQL instance.
        program = textwrap.dedent('''
            import sys
            from pathlib import Path
            sys.path[:0] = [sys.argv[1], str(Path(sys.argv[1]).parent / 'backend')]
            import e2e_backend as backend
            from e2e_capability import LiveInfraAuthority
            from e2e_infra_docker import DockerInfraAdapter
            from tests.test_e2e_infra_docker_offline import FakeEngine, MemoryJournal, intent
            def audit(name, args):
                if name in ('socket.connect', 'socket.bind', 'socket.sendto', 'socket.getaddrinfo'):
                    raise AssertionError('network I/O forbidden')
            sys.addaudithook(audit)
            adapter = DockerInfraAdapter(FakeEngine(intent()), MemoryJournal(), sleep=lambda _: None)
            owned = adapter.create(intent())
            authority = LiveInfraAuthority(adapter, owned)
            response = {
                'protocol': 2, 'run_id': owned.record.intent.run_id, 'active': True,
                'purpose': 'setup', 'authorized_action': 'claim-setup',
                'lifecycle_phase': 'setting-up', 'repo': str(backend.REPO),
                'root': '/offline/root', 'storage': '/offline/root/storage',
                'queue': 'offline-queue', 'auth_bypass': '0',
                'capability': authority.backend_grant('setup').to_wire(),
            }
            grant = backend._backend_context(response, 'setup')
            grant.update(metadata=False, fake_port=18765)
            backend.require_backend_context = lambda: grant
            assert 'app.config' not in sys.modules and 'app.database' not in sys.modules
            from app._isolated_settings import arm_e2e
            arm_e2e(backend._settings(grant))
            backend._database_guards(grant, 'setup')
            from app.config import settings
            from app import database
            assert settings.DEBUG is False
            assert settings.AUTH_BYPASS_FOR_TEST == '0'
            assert database.sync_engine.echo is False
            assert database.async_engine.sync_engine.echo is False
            assert database.sync_engine.hide_parameters is True
            assert database.async_engine.sync_engine.hide_parameters is True
            database.sync_engine.dispose()
            database.async_engine.sync_engine.dispose()
            print('real sealed Settings and app engines imported without network or SQL echo')
        ''')
        from tests.offline_fork_runner import run_isolated_python

        result = run_isolated_python(
            program,
            cwd=Path(__file__).resolve().parent,
            env={'PATH': os.defpath, 'PYTHONDONTWRITEBYTECODE': '1', 'DEBUG': 'true'},
            argv=[str(Path(__file__).resolve().parents[2] / 'scripts')],
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('real sealed Settings and app engines imported', result.stdout)


if __name__ == '__main__':
    unittest.main()
