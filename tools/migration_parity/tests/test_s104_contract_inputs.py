"""S1-05 adds the two RPC IT classes, their real profile and one resource-free unit file."""
import unittest

from tools.migration_parity import test_build_identity as build
from tools.migration_parity.test_env_policy import checked_args, check_profile
from tools.migration_parity.model import ToolError


class RpcInputsTests(unittest.TestCase):
    """S1-05 新增 RPC 契约输入的准入集合回归。"""
    def test_two_resource_free_rpc_files_are_admitted(self):
        """两个无资源的 RPC 单测文件可以被 python-test 选中。"""
        checked_args('python-test', ['tests/test_rpc_contract.py', 'tests/test_rpc_auth.py',
                                     'tests/test_api_auth.py', '-q'])

    def test_real_rpc_profile_and_it_group_are_admitted(self):
        """rpc-tests profile 与 postgres-it,rpc-it 的 IT 组可以被准入。"""
        self.assertEqual(check_profile('rpc-tests'), 'rpc-tests')
        checked_args('java-test', ['-Ppostgres-it,rpc-it', '-Dit.test=RpcAuthIT', 'verify'])
        checked_args('java-test',
                     ['-Ppostgres-it,rpc-it', '-Dit.test=PythonCapabilitiesIT,RpcAuthIT', 'verify'])
        checked_args('python-test', ['tests/test_rpc_import_queries.py', '-q'])

    def test_rpc_it_without_postgres_it_and_unknown_profile_stay_closed(self):
        """缺少 postgres-it 的 RPC IT 与未知 profile 一律拒绝。"""
        with self.assertRaises(ToolError):
            check_profile('rpc-it')
        with self.assertRaises(ToolError):
            checked_args('java-test', ['-Prpc-it', '-Dit.test=RpcAuthIT', 'verify'])
        with self.assertRaises(ToolError):
            checked_args('java-test', ['-Ppostgres-it', '-Dit.test=RpcAuthIT', 'verify'])

    def test_contract_and_fixture_are_curated_without_broad_json_admission(self):
        """proto 与夹具属于白名单化的构建输入，不泛化接纳任意 JSON。"""
        for name in ('contracts/python_capabilities/v1/python_capabilities.proto',
                     'backend/tests/rpc_fixtures/stage1_presence.json',
                     'backend/python_capabilities/v1/python_capabilities_pb2.py',
                     'backend/python_capabilities/v1/python_capabilities_pb2_grpc.py'):
            self.assertTrue(build.selected(name), name)
        for name in ('backend/.env', 'contracts/secret.json', 'backend/tests/rpc_fixtures/secret.json'):
            self.assertFalse(build.selected(name), name)
