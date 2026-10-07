"""现阶段收尾的隔离注册、构建输入与专用维护凭据守卫；不访问业务资源。"""
import ast
import json
from pathlib import Path
import re
import unittest
from unittest.mock import Mock

from tools.migration_parity.model import ToolError
from tools.migration_parity import test_build_identity as build
from tools.migration_parity import test_docker_environment as adapter
from tools.migration_parity import test_env_policy as policy
from tools.migration_parity.test_java_contract import CLASSES, RPC_METHODS

ROOT = Path(__file__).resolve().parents[3]


class CloseoutRegistrationTests(unittest.TestCase):
    def test_new_java_groups_use_their_own_fixtures(self):
        groups = {
            'ModelProviderSuccessIT,ModelBindingActivationIT': 'stage3-model-success-v1',
            'ModelUsageWindowsIT': 'stage3-usage-windows-v1',
        }
        for names, fixture in groups.items():
            with self.subTest(names=names):
                args = ['-Ppostgres-it', '-Dit.test=' + names, 'verify']
                self.assertEqual(policy.required_fixture('java-test', args), fixture)
                self.assertEqual(policy.check_fixture_profile(fixture, 'backend-tests'), fixture)
                with self.assertRaises(ToolError):
                    policy.check_fixture_profile(fixture, 'rpc-tests')
        self.assertEqual(policy.FIXTURES['ModelBindingIT'], 'stage2-models-v1')
        self.assertEqual(policy.FIXTURES['ModelUsageIT'], 'stage2-models-v1')

    def test_mixed_old_and_new_fixtures_stay_rejected(self):
        for names in ('ModelBindingIT,ModelBindingActivationIT',
                      'ModelProviderSuccessIT,ModelUsageWindowsIT'):
            with self.subTest(names=names), self.assertRaises(ToolError):
                policy.required_fixture('java-test',
                                        ['-Ppostgres-it', '-Dit.test=' + names, 'verify'])

    def test_rpc_classes_require_distinct_fixtures(self):
        for name, fixture in (('PythonCapabilitiesIT', 'stage3-rpc-batches-v1'),
                              ('RpcAuthIT', 'stage1-rpc-v1')):
            args = ['-Ppostgres-it,rpc-it', '-Dit.test=' + name, 'verify']
            self.assertEqual(policy.required_fixture('java-test', args), fixture)
            self.assertEqual(policy.check_fixture_profile(fixture, 'rpc-tests'), fixture)
        with self.assertRaises(ToolError):
            policy.required_fixture('java-test', ['-Ppostgres-it,rpc-it',
                                    '-Dit.test=PythonCapabilitiesIT,RpcAuthIT', 'verify'])

    def test_batch_fixture_preserves_every_legacy_fixture_value(self):
        folder = ROOT / 'tools/migration_parity/fixtures'
        legacy = json.loads((folder / 'stage1-rpc-v1.json').read_text())
        current = json.loads((folder / 'stage3-rpc-batches-v1.json').read_text())
        for key, value in legacy.items():
            with self.subTest(key=key):
                if key == 'fixture_set':
                    continue
                self.assertEqual(current[key][:3] if key == 'batches' else current[key], value)
        self.assertEqual(len(current['batches']), 7)
        self.assertEqual(len(current['batch_items']), 4)

    def test_batch_seed_and_probe_use_the_rpc_readback_signature(self):
        credentials = {'java': {'password': 'a' * 48}}
        state = {'bindings': {'java': {'id': 'owned-java-container'}}}
        profile = 'stage3-rpc-batches-v1'
        docker = Mock()
        docker.call.return_value = '{}'
        adapter.SEEDS[profile](docker, state, credentials)
        command, payload = docker.call.call_args.args
        ast.parse(command[-1])
        self.assertIn('rpc_batch_seed.readback(c,fixture)', command[-1])
        self.assertEqual(command[-1].count('psycopg2.connect('), 2)
        self.assertNotIn(credentials['java']['password'], str(command))
        self.assertEqual(json.loads(payload), credentials['java'])
        docker.call.return_value = json.dumps({'fixture_set': profile, 'match': True})
        self.assertTrue(adapter._probe_fixture(docker, state, credentials, profile))
        command, _ = docker.call.call_args.args
        ast.parse(command[-1])
        self.assertIn('module.readback(connection, module.fixture())', command[-1])

    def test_new_fixtures_are_curated_build_inputs(self):
        for name in ('stage3-model-success.json', 'stage3-usage-windows.json',
                     'stage3-rpc-batches-v1.json'):
            with self.subTest(name=name):
                relative = 'tools/migration_parity/fixtures/' + name
                self.assertIn(relative, build.FIXED)
                self.assertTrue(build.selected(relative))
                self.assertTrue((ROOT / relative).is_file())

    def test_report_counts_match_real_test_annotations(self):
        for name in ('ModelProviderSuccessIT', 'ModelBindingActivationIT',
                     'ModelUsageWindowsIT', 'PythonCapabilitiesIT', 'RpcAuthIT'):
            with self.subTest(name=name):
                qualified, expected = CLASSES[name]
                source = ROOT / 'backend-java/src/test/java' / (qualified.replace('.', '/') + '.java')
                self.assertEqual(len(re.findall(r'^\s*@Test\s*$', source.read_text(), re.M)), expected)

    def test_rpc_method_guard_matches_the_proto(self):
        source = (ROOT / 'contracts/python_capabilities/v1/python_capabilities.proto').read_text()
        methods = set(re.findall(r'^\s*rpc\s+(\w+)\s*\(', source, re.M))
        self.assertEqual(RPC_METHODS['python-capabilities'], methods)
        self.assertEqual(len(methods), 16)

    def test_python_selection_is_exact_and_maintenance_is_not_a_java_fixture(self):
        for name in (policy.METRICS_RETENTION_TEST, 'tests/test_rpc_batch_handlers.py',
                     'tests/test_rpc_batches.py'):
            with self.subTest(name=name):
                self.assertTrue(policy.checked_args('python-test', ['-q', name]))
                self.assertIsNone(policy.required_fixture('python-test', ['-q', name]))
        for args in (['tests/test_rpc_*.py'], [policy.METRICS_RETENTION_TEST] * 2,
                     [policy.METRICS_RETENTION_TEST, '--unsafe']):
            with self.subTest(args=args), self.assertRaises(ToolError):
                policy.checked_args('python-test', args)

    def test_closeout_seed_uses_separate_owner_connections_and_stdin_secret(self):
        credentials = {'java': {'password': 'a' * 48}}
        state = {'bindings': {'java': {'id': 'owned-java-container'}}}
        for profile, module in adapter.CLOSEOUT_FIXTURES.items():
            with self.subTest(profile=profile):
                docker = Mock()
                docker.call.return_value = '{}'
                self.assertEqual(adapter.FIXTURE_MODULES[profile], module)
                self.assertIn(profile, adapter.PROFILE_FIXTURES)
                adapter.SEEDS[profile](docker, state, credentials)
                command, payload = docker.call.call_args.args
                ast.parse(command[-1])
                self.assertIn('import ' + module + ' as module', command[-1])
                self.assertIn('module.fixture(%r)' % profile, command[-1])
                self.assertEqual(command[-1].count('psycopg2.connect('), 2)
                self.assertNotIn(credentials['java']['password'], str(command))
                self.assertEqual(json.loads(payload), credentials['java'])


class MaintenanceDispatchTests(unittest.TestCase):
    def setUp(self):
        self.state = {
            'run_id': 'owned-closeout', 'format_version': 4,
            'contract': {'databases': {'python_test': 'questionbank_test'}},
            'build_identity': {'example': 'identity'},
            'bindings': {'pg': {'id': 'owned-pg'}, 'python': {'id': 'owned-python'}},
        }
        self.credentials = {'python': {'run_id': 'owned-closeout', 'password': 'a' * 48}}
        self.docker = Mock()
        self.docker.call.return_value = '{"tests":5,"skipped":0}'

    def test_secret_is_stable_and_separated_by_run_and_owner(self):
        first = adapter._maintenance_password(self.state, self.credentials)
        self.assertRegex(first, r'^[a-f0-9]{64}$')
        self.assertEqual(first, adapter._maintenance_password(self.state, self.credentials))
        other_state = dict(self.state, run_id='another-closeout')
        other_credentials = {'python': dict(self.credentials['python'], run_id='another-closeout')}
        self.assertNotEqual(first, adapter._maintenance_password(other_state, other_credentials))
        self.assertNotEqual(first, adapter._maintenance_password(
            self.state, {'python': dict(self.credentials['python'], password='b' * 48)}))

    def test_wrong_owner_or_malformed_secret_is_rejected(self):
        for changes in ({'run_id': 'wrong-run'}, {'password': 'not-a-secret'}):
            with self.subTest(changes=changes), self.assertRaises(ToolError):
                adapter._maintenance_password(
                    self.state, {'python': dict(self.credentials['python'], **changes)})

    def test_only_retention_worker_provisions_role_and_receives_private_field(self):
        result = adapter._worker(self.docker, self.state, self.credentials, 'python-test',
                                 [policy.METRICS_RETENTION_TEST])
        self.assertEqual(result, {'tests': 5, 'skipped': 0})
        self.assertEqual(self.docker.call.call_count, 2)
        role_command, sql = self.docker.call.call_args_list[0].args
        worker_command, payload = self.docker.call.call_args_list[1].args
        secret = adapter._maintenance_password(self.state, self.credentials)
        self.assertIn(b'\\connect questionbank_test\n', sql)
        self.assertNotIn(b'\\connect questionbank_java_test', sql)
        self.assertNotIn(secret, str(role_command) + str(worker_command))
        request = json.loads(payload)
        self.assertEqual(request['maintenance_password'], secret)
        self.assertEqual(request['slot'], 'python')
        self.assertNotIn(secret, json.dumps(result))
        self.assertNotIn('maintenance_password', self.credentials['python'])

    def test_ordinary_worker_does_not_provision_or_receive_secret(self):
        adapter._worker(self.docker, self.state, self.credentials, 'preflight', [])
        self.assertEqual(self.docker.call.call_count, 1)
        _, payload = self.docker.call.call_args.args
        self.assertNotIn('maintenance_password', json.loads(payload))

    def test_retention_cannot_use_the_java_slot(self):
        self.credentials['java'] = {'run_id': 'owned-closeout', 'password': 'c' * 48}
        with self.assertRaises(ToolError):
            adapter._worker(self.docker, self.state, self.credentials, 'python-test',
                            [policy.METRICS_RETENTION_TEST], slot='java')
        self.docker.call.assert_not_called()
