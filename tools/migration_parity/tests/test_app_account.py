"""应用账号策略：可加锁但保持最小权限，且只读账号不被弱化。

全部为资源自由测试：Docker 交互是 Mock，不创建 journal 或容器。
"""
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from tools.migration_parity import test_docker_environment as adapter
from tools.migration_parity import test_docker_state as state
from tools.migration_parity import test_java_contract as java
from tools.migration_parity import test_java_database as database
from tools.migration_parity.model import ToolError
from tools.migration_parity.test_env_io import directory
from tools.migration_parity.tests.test_docker_safety import fixture

APP = 'test_java_app'
READ = 'test_java_read'


def _sql_calls(docker):
    return [call.args[1].decode() for call in docker.call.call_args_list if len(call.args) > 1]


class ProvisionPolicyTests(unittest.TestCase):
    """新建 runtime 时的角色/权限声明必须已经最小化。"""

    def setUp(self):
        """准备夹具、凭据与 Mock 的 docker 适配器。"""
        value, self.credentials = fixture()
        self.state = {'bindings': {'pg': {'id': 'p' * 64}, 'redis': {'id': 'r' * 64}},
                      'run_id': value['run_id']}
        self.docker = Mock()
        self.docker.call.return_value = ''

    def test_application_role_is_created_without_owner_or_ddl_powers(self):
        """建角色 SQL 不含任何写权限或 DDL，只给 SELECT 与连接权限。"""
        adapter._provision(self.docker, self.state, self.credentials)
        sql = _sql_calls(self.docker)[0]
        self.assertIn('CREATE ROLE test_java_app LOGIN PASSWORD', sql)
        self.assertIn('NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT', sql)
        self.assertIn('GRANT CONNECT ON DATABASE questionbank_java_test TO test_java_app;', sql)
        self.assertIn('GRANT USAGE ON SCHEMA public,extensions TO test_java_app;', sql)
        self.assertIn('ALTER ROLE test_java_app IN DATABASE questionbank_java_test '
                      'SET search_path=public,extensions;', sql)
        self.assertIn('ALTER DEFAULT PRIVILEGES FOR ROLE test_java IN SCHEMA public GRANT SELECT ON TABLES '
                      'TO test_java_app;', sql)
        # 预置阶段不得给出任何写权限或 DDL；UPDATE 只由迁移后的显式授权补。
        for forbidden in ('GRANT UPDATE', 'GRANT INSERT', 'GRANT DELETE', 'GRANT ALL',
                          'GRANT CREATE', 'OWNER test_java_app'):
            self.assertNotIn(forbidden, sql)
        self.assertIn(f"CREATE ROLE test_java_app LOGIN PASSWORD '{self.credentials['java_app']['password']}'", sql)

    def test_lock_grant_targets_exactly_the_lock_tables(self):
        """行锁授权只针对审核、题目读与编辑写路径真实加锁的那几张表。"""
        adapter._grant_application_lock(self.docker, self.state)
        sql = _sql_calls(self.docker)[0]
        self.assertEqual(
            sql.count('GRANT'),
            len(adapter.APPLICATION_LOCK_TABLES) + len(adapter.APPLICATION_INSERT_TABLES)
            + len(adapter.APPLICATION_DELETE_TABLES))
        for table in adapter.APPLICATION_LOCK_TABLES:
            self.assertIn(f'GRANT UPDATE ON TABLE public.{table} TO test_java_app;', sql)
        for table in adapter.APPLICATION_INSERT_TABLES:
            self.assertIn(f'GRANT INSERT ON TABLE public.{table} TO test_java_app;', sql)
        for table in adapter.APPLICATION_DELETE_TABLES:
            self.assertIn(f'GRANT DELETE ON TABLE public.{table} TO test_java_app;', sql)
        # TRUNCATE 与 DDL 一律不出现在增量授权里。
        self.assertNotIn('TRUNCATE', sql)
        self.assertNotIn('GRANT ALL', sql)
        self.assertIn('\\connect questionbank_java_test', sql)
        # 授权集合必须与独立读回侧的期望逐表一致，不一致时读回会失败而不是静默放宽。
        self.assertEqual(adapter.APPLICATION_LOCK_TABLES, database.LOCK_TABLES)
        self.assertEqual(adapter.APPLICATION_INSERT_TABLES, database.INSERT_TABLES)
        self.assertEqual(adapter.APPLICATION_DELETE_TABLES, database.DELETE_TABLES)

    def test_read_only_role_grants_stay_select_only(self):
        """只读角色的授权语句只含 SELECT 与连接类权限。"""
        adapter._provision(self.docker, self.state, self.credentials)
        sql = _sql_calls(self.docker)[0]
        self.assertIn('ALTER DEFAULT PRIVILEGES FOR ROLE test_java IN SCHEMA public GRANT SELECT ON TABLES '
                      'TO test_java_read;', sql)
        for line in sql.splitlines():
            if 'test_java_read' in line:
                self.assertTrue(line.startswith(('CREATE ROLE test_java_read', 'GRANT CONNECT ON DATABASE',
                                                 'GRANT USAGE ON SCHEMA', 'ALTER DEFAULT PRIVILEGES',
                                                 'ALTER ROLE test_java_read')), line)
                self.assertNotIn('UPDATE', line)


class CredentialShapeTests(unittest.TestCase):
    """凭据文件必须同时持有应用账号与只读账号，缺项即 fail-closed。"""

    def test_application_slot_is_required_and_closed(self):
        """v4 凭据必须含 java_app 槽位；缺失、多余、口令重复或长度不符都拒绝。"""
        value, credentials = fixture()
        state.credentials(credentials, value['run_id'], 4)
        for change in ('drop', 'extra', 'duplicate', 'short'):
            bad = {slot: dict(item) for slot, item in credentials.items()}
            if change == 'drop':
                del bad['java_app']
            elif change == 'extra':
                bad['java_owner'] = dict(credentials['java_app'])
            elif change == 'duplicate':
                bad['java_app']['password'] = bad['java_read']['password']
            else:
                bad['java_app']['password'] = 'd' * 48
            with self.subTest(change=change), self.assertRaises(ToolError):
                state.credentials(bad, value['run_id'], 4)

    def test_credentials_are_not_interchangeable(self):
        """只读与应用账号不可互换使用。"""
        value, credentials = fixture()
        with self.assertRaises(ToolError):
            java.application_credentials(credentials['java_read'], value['run_id'])
        with self.assertRaises(ToolError):
            java.read_credentials(credentials['java_app'], value['run_id'])
        self.assertEqual(java.application_credentials(credentials['java_app'], value['run_id']),
                         credentials['java_app'])


class PreflightGateTests(unittest.TestCase):
    """运行期必须同时看到只读与可加锁两项真实读回证据。"""

    def _run(self, java_preflight):
        value, credentials = fixture()
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
            state.write(fd, state.STATE, value)
            state.write(fd, state.CREDENTIALS, credentials)
            with patch.object(state, 'runtime_path', return_value=tmp), \
                 patch.object(adapter, 'Docker'), patch.object(adapter, '_worker'), \
                 patch.object(adapter, '_java_worker', return_value=java_preflight), \
                 patch.object(adapter, '_quiesce'), patch.object(adapter, 'ensure_fixture'):
                return adapter.run(tmp, 'python-lint', ['ruff', 'check', 'app/'])

    def test_missing_application_lock_evidence_is_refused(self):
        """缺少应用加锁证据的预检报告被拒绝。"""
        for report in ({'database': {'read_only': True}},
                       {'database': {'read_only': True, 'application_lock': False}},
                       {'database': {'application_lock': True}}):
            with self.subTest(report=report), self.assertRaises(ToolError):
                self._run(report)

    def test_both_evidences_allow_the_run(self):
        """两项证据齐全时允许运行。"""
        result = self._run({'database': {'read_only': True, 'application_lock': True}})
        self.assertIsNone(result['fixture'])


class JavaWorkerRequestTests(unittest.TestCase):
    """Java worker 请求内容的回归。"""
    def test_worker_request_carries_both_accounts_and_no_owner_password(self):
        """请求同时携带只读与应用账号，且不含 owner 口令。"""
        value, credentials = fixture()
        # 用与摘要重复字符不冲突的独立口令，避免子串误判。
        credentials['java']['password'] = '0123456789ab' * 4
        credentials['python']['password'] = 'abcdef012345' * 4
        docker = Mock()
        docker.call.return_value = '{}'
        adapter._java_worker(docker, value, credentials, 'preflight', [])
        raw = docker.call.call_args.args[1].decode()
        request = json.loads(raw)
        self.assertEqual(set(request), {'manifest', 'credentials', 'application_credentials',
                                        'runner', 'args', 'build_identity'})
        self.assertEqual(request['credentials']['username'], READ)
        self.assertEqual(request['application_credentials']['username'], APP)
        self.assertNotIn(credentials['java']['password'], raw)
        self.assertNotIn(credentials['python']['password'], raw)


if __name__ == '__main__':
    unittest.main()
