"""Import-slice configuration and admission; no actual owner or database.

Resource observations below are fake. Audit probes use synthetic socket objects,
never real connections. Actual migration, seeding and task execution need owned
runtime acceptance separately.
"""
import ast
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[2]

_CHILD = '''
import base64
import copy
import json
import os
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
sys.path[:0] = [sys.argv[1], sys.argv[2]]
def no_io(event, args):
    if event == 'socket.connect' and isinstance(args[0], socket.socket):
        raise AssertionError('real socket connection forbidden')
    if event in ('socket.bind', 'socket.sendto', 'socket.getaddrinfo', 'subprocess.Popen',
                 'os.system', 'os.fork', 'os.mkdir', 'os.remove', 'os.rename', 'os.rmdir'):
        raise AssertionError('operational I/O forbidden')
    if event == 'open':
        mode, flags = args[1], args[2]
        if ((isinstance(mode, str) and any(c in mode for c in 'wax+'))
                or (isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))):
            raise AssertionError('file write forbidden')
sys.addaudithook(no_io)
import e2e_backend as backend
from e2e_capability import LiveInfraAuthority
from e2e_infra_docker import DockerInfraAdapter
from tests.test_e2e_infra_docker_offline import FakeEngine, MemoryJournal, intent
adapter = DockerInfraAdapter(FakeEngine(intent()), MemoryJournal(), sleep=lambda _: None)
owned = adapter.create(intent())
authority = LiveInfraAuthority(adapter, owned)
def context(purpose='setup', case='import_pipeline'):
    response = dict(protocol=2, run_id=owned.record.intent.run_id, active=True,
        purpose=purpose, authorized_action='claim-' + purpose,
        lifecycle_phase='setting-up' if purpose == 'setup' else 'ready',
        repo=str(backend.REPO), root=str(Path.cwd()), storage=str(Path.cwd() / 'storage'),
        queue='offline-queue', auth_bypass='0', capability=authority.backend_grant(purpose).to_wire())
    grant = backend._backend_context(response, purpose)
    grant.update(metadata=False, fake_port=18765, fake_url='http://127.0.0.1:18765/v1')
    if case is not None:
        grant['fake_cases'] = case
    return grant
'''


class ImportBootstrapOfflineTests(unittest.TestCase):
    def run_child(self, code):
        with tempfile.TemporaryDirectory(prefix='mathagent-import-bootstrap-unit-') as directory:
            cwd = Path(directory)
            (cwd / '.env').write_text('MINERU_TOKEN=HOST_POISON\nENV=production\n', encoding='utf-8')
            result = subprocess.run(
                [sys.executable, '-I', '-B', '-c', _CHILD + '\n' + textwrap.dedent(code),
                 str(ROOT / 'scripts'), str(ROOT / 'backend')],
                cwd=cwd, env={'PATH': os.defpath, 'HOME': directory, 'TMPDIR': directory,
                    'PYTHONDONTWRITEBYTECODE': '1', 'ENV': 'production',
                    'AUTH_BYPASS_FOR_TEST': '1', 'MINERU_TOKEN': 'HOST_POISON',
                    'MODEL_SECRET_ENCRYPTION_KEY': 'HOST_POISON'},
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual({item.name for item in cwd.iterdir()}, {'.env'})
            return result.stdout

    def test_seed_cold_import_does_not_load_config_database_or_do_io(self):
        self.run_child('''
            import e2e_import_seed
            assert callable(e2e_import_seed.seed_import_configuration)
            assert 'app.config' not in sys.modules
            assert 'app.database' not in sys.modules
        ''')

    def test_seed_direct_entry_cannot_get_authority_from_environment(self):
        self.run_child('''
            import asyncio
            import e2e_import_seed
            os.environ['ENV'] = 'testing'
            os.environ['AUTH_BYPASS_FOR_TEST'] = '0'
            os.environ['E2E_ALLOW_RESET'] = '1'
            os.environ['E2E_FAKE_CASES'] = 'import_pipeline'
            async def rejected():
                try:
                    await e2e_import_seed.seed_import_configuration(object(), actor=object())
                except RuntimeError:
                    pass
                else:
                    raise AssertionError('seed accepted an unclaimed setup process')
            asyncio.run(rejected())
            assert 'app.config' not in sys.modules and 'app.database' not in sys.modules
        ''')

    def test_import_roles_share_sealed_keys_and_only_declared_settings_change(self):
        self.run_child('''
            from e2e_import_transports import _derive_fixture_secrets
            from e2e_fake_mineru import FixtureMinerU
            expected_changes = {'MODEL_SECRET_ENCRYPTION_KEY', 'MINERU_BASE_URL',
                                'MINERU_TOKEN', 'MINERU_REGION_ENABLED'}
            results = []
            missing = object()
            for role in ('setup', 'api', 'worker'):
                grant = context(role)
                secrets = _derive_fixture_secrets(grant)
                current = backend._settings(grant)
                auth = backend._settings(context(role, None))
                changes = {key for key in current.keys() | auth.keys()
                           if current.get(key, missing) != auth.get(key, missing)}
                assert changes == expected_changes, changes
                assert current['MODEL_SECRET_ENCRYPTION_KEY'] == secrets.fernet_key
                assert len(base64.urlsafe_b64decode(secrets.fernet_key)) == 32
                assert current['MINERU_BASE_URL'] == FixtureMinerU.BASE_URL
                assert current['MINERU_TOKEN'] == secrets.mineru_token
                assert current['MINERU_REGION_ENABLED'] is True
                assert current['DEBUG'] is False and current['AUTH_BYPASS_FOR_TEST'] == '0'
                assert secrets.model_key not in repr(current)
                assert current['METADATA_ANALYSIS_ENABLED'] is False
                results.append(current)
            assert results[0] == results[1] == results[2]
            assert 'app.config' not in sys.modules and 'app.database' not in sys.modules
        ''')

    def test_absent_default_other_and_combined_cases_keep_auth_mapping_unchanged(self):
        self.run_child('''
            expected = backend._settings(context(case=None))
            for case in ('plain_with_source_tag', 'unknown', 'import_pipeline,plain_with_source_tag'):
                assert backend._settings(context(case=case)) == expected
            assert expected['MINERU_BASE_URL'] == '' and expected['MINERU_TOKEN'] == ''
        ''')

    def test_host_environment_and_dotenv_cannot_override_import_settings(self):
        self.run_child('''
            grant = context()
            expected = backend._settings(grant)
            os.environ.update(MINERU_BASE_URL='https://foreign.invalid', MINERU_TOKEN='HOST_POISON',
                MODEL_SECRET_ENCRYPTION_KEY='HOST_POISON', JWT_SECRET='HOST_POISON',
                BROWSER_AUTH_FAMILY_KEY='HOST_POISON', DATABASE_URL_SYNC='foreign')
            assert backend._settings(grant) == expected
            assert 'HOST_POISON' not in repr(expected) and 'foreign.invalid' not in repr(expected)
        ''')

    def test_import_audit_keeps_resources_but_rejects_fake_tcp_and_both_aliases(self):
        self.run_child('''
            grant = context()
            for prefix in ('db', 'redis'):
                changed = copy.deepcopy(grant)
                changed[prefix + '_host'] = '127.0.0.1'
                changed[prefix + '_port'] = changed['fake_port']
                try:
                    backend._network_guard(changed)
                except RuntimeError:
                    pass
                else:
                    raise AssertionError('private-resource alias admitted')
            backend._network_guard(grant)
            probe = SimpleNamespace(family=socket.AF_INET)
            for prefix in ('db', 'redis'):
                sys.audit('socket.connect', probe, (grant[prefix + '_host'], grant[prefix + '_port']))
            from e2e_control import SOCKET_PATH
            sys.audit('socket.connect', SimpleNamespace(family=socket.AF_UNIX), str(SOCKET_PATH))
            for endpoint in (('127.0.0.1', grant['fake_port']), ('127.0.0.1', 8000),
                             ('127.0.0.2', grant['db_port']), ('foreign.invalid', 443)):
                try:
                    sys.audit('socket.connect', probe, endpoint)
                except RuntimeError:
                    pass
                else:
                    raise AssertionError('non-resource TCP endpoint admitted')
        ''')

    def test_auth_audit_preserves_existing_fake_endpoint_placeholder(self):
        self.run_child('''
            grant = context(case='plain_with_source_tag')
            backend._network_guard(grant)
            sys.audit('socket.connect', SimpleNamespace(family=socket.AF_INET),
                      ('127.0.0.1', grant['fake_port']))
        ''')

    def test_setup_hook_is_case_gated_after_users_before_final_authority_check_and_commit(self):
        tree = ast.parse((ROOT / 'backend/tests/e2e_setup.py').read_text(encoding='utf-8'))
        function = next(node for node in tree.body
                        if isinstance(node, ast.AsyncFunctionDef) and node.name == '_create_auth_accounts')
        calls = [node for node in ast.walk(function) if isinstance(node, ast.Call)]
        seed = next(node for node in calls if isinstance(node.func, ast.Name)
                    and node.func.id == 'seed_import_configuration')
        create = next(node for node in calls if isinstance(node.func, ast.Name) and node.func.id == 'create_user')
        commit = next(node for node in calls if isinstance(node.func, ast.Attribute) and node.func.attr == 'commit')
        checks = [node for node in calls if isinstance(node.func, ast.Name)
                  and node.func.id == 'require_controlled_runtime' and seed.lineno < node.lineno < commit.lineno]
        self.assertLess(create.lineno, seed.lineno)
        self.assertLess(seed.lineno, commit.lineno)
        self.assertTrue(checks)
        gates = [node for node in ast.walk(function) if isinstance(node, ast.If)
                 and any(child is seed for child in ast.walk(node))]
        self.assertTrue(any('import_pipeline' in ast.unparse(node.test) for node in gates))
        self.assertEqual([item.arg for item in seed.keywords], ['actor'])
        self.assertIn("accounts[UserRole.admin.value]['id']", ast.unparse(seed))


if __name__ == '__main__':
    unittest.main()
