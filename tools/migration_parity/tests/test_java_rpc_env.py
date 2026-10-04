"""python-rpc 只读服务环境面校验：镜像 ENV 可存在，compose 注入面必须精确且无禁止项。

api 容器用可加锁的应用角色，python-rpc 仍用只读角色；两者口令来自 runtime.env 且必须独立，
所以这里把“只读口令”与“应用口令”分开断言，避免只读服务复用可锁凭据。
"""
import unittest

from tools.migration_parity.java_environment import (FORBIDDEN_RPC_ENV_KEYS, IMAGE_ENV_KEYS, RPC_ENV_KEYS,
                                                     validate_rpc_env)
from tools.migration_parity.model import ToolError

READ_PASSWORD = 'a' * 64
APP_PASSWORD = 'b' * 64
SECRET = 'c' * 64
SETTINGS = {'JAVA_DATABASE_PASSWORD': APP_PASSWORD, 'PARITY_READ_PASSWORD': READ_PASSWORD, 'JWT_SECRET': SECRET}
CREDENTIALS = {'PARITY_READ_PASSWORD': READ_PASSWORD, 'PARITY_APP_PASSWORD': APP_PASSWORD, 'PARITY_JWT_SECRET': SECRET}
IMAGE = {'PATH': '/usr/local/bin', 'JAVA_HOME': '/opt/java/openjdk', 'PYTHON_VERSION': '3.14.8',
         'PYTHON_SHA256': 'deadbeef', 'PYTHONDONTWRITEBYTECODE': '1'}


def settings_for(**overrides):
    """构造合法的 python-rpc compose 注入环境变量，可按需覆盖。"""
    values = {
        'ENV': 'development',
        'AUTH_BYPASS_FOR_TEST': '0',
        'JWT_ALGORITHM': 'HS256',
        'JWT_SECRET': SECRET,
        'DATABASE_URL_ASYNC': 'postgresql+asyncpg://parity_java_read:' + READ_PASSWORD
                              + '@db:5432/questionbank_parity',
        'DATABASE_URL_SYNC': 'postgresql+psycopg2://parity_java_read:' + READ_PASSWORD
                             + '@db:5432/questionbank_parity',
        'PYTHONPATH': '/workspace:/workspace/backend',
    }
    values.update(overrides)
    return values


class RpcEnvTests(unittest.TestCase):
    """python-rpc 服务环境面的准入与拒绝回归。"""

    def test_image_env_plus_exact_compose_keys_passes(self):
        """镜像 ENV 加精确的 compose 注入键时通过。"""
        merged = {**IMAGE, **settings_for()}
        self.assertEqual(validate_rpc_env(merged, SETTINGS, CREDENTIALS), merged)
        self.assertEqual(set(merged) - IMAGE_ENV_KEYS, RPC_ENV_KEYS)

    def test_missing_compose_key_fails(self):
        """缺少任一 compose 注入键即失败。"""
        merged = {**IMAGE, **settings_for()}
        del merged['PYTHONPATH']
        with self.assertRaises(ToolError):
            validate_rpc_env(merged, SETTINGS, CREDENTIALS)

    def test_extra_compose_key_fails(self):
        """多注入一个 compose 键（如 REDIS_URL）即失败。"""
        merged = {**IMAGE, **settings_for(), 'REDIS_URL': 'redis://redis:6379/0'}
        with self.assertRaises(ToolError):
            validate_rpc_env(merged, SETTINGS, CREDENTIALS)

    def test_forbidden_owner_credential_fails(self):
        """注入 owner 凭据等禁止键即失败。"""
        merged = {**IMAGE, **settings_for(), 'PGPASSWORD': 'owner-secret'}
        self.assertIn('PGPASSWORD', FORBIDDEN_RPC_ENV_KEYS)
        with self.assertRaises(ToolError):
            validate_rpc_env(merged, SETTINGS, CREDENTIALS)

    def test_forbidden_application_password_fails(self):
        """只读服务不得收到应用角色的独立口令变量。"""
        merged = {**IMAGE, **settings_for(), 'PARITY_APP_PASSWORD': APP_PASSWORD}
        self.assertIn('PARITY_APP_PASSWORD', FORBIDDEN_RPC_ENV_KEYS)
        with self.assertRaises(ToolError):
            validate_rpc_env(merged, SETTINGS, CREDENTIALS)

    def test_non_read_only_role_fails(self):
        """数据库账号不是只读角色即失败。"""
        for role in ('postgres', 'parity_java_app'):
            with self.subTest(role=role):
                merged = {**IMAGE, **settings_for(
                    DATABASE_URL_ASYNC='postgresql+asyncpg://' + role + ':' + READ_PASSWORD
                                       + '@db:5432/questionbank_parity')}
                with self.assertRaises(ToolError):
                    validate_rpc_env(merged, SETTINGS, CREDENTIALS)

    def test_application_password_on_the_read_role_fails(self):
        """只读角色配上应用口令即失败：口令不得跨角色复用。"""
        merged = {**IMAGE, **settings_for(
            DATABASE_URL_SYNC='postgresql+psycopg2://parity_java_read:' + APP_PASSWORD
                              + '@db:5432/questionbank_parity')}
        with self.assertRaises(ToolError):
            validate_rpc_env(merged, SETTINGS, CREDENTIALS)

    def test_different_jwt_secret_fails(self):
        """JWT 密钥与 api 容器不一致即失败。"""
        merged = {**IMAGE, **settings_for(JWT_SECRET='another-secret')}
        with self.assertRaises(ToolError):
            validate_rpc_env(merged, SETTINGS, CREDENTIALS)

    def test_auth_bypass_enabled_fails(self):
        """开启认证绕过即失败。"""
        merged = {**IMAGE, **settings_for(AUTH_BYPASS_FOR_TEST='1')}
        with self.assertRaises(ToolError):
            validate_rpc_env(merged, SETTINGS, CREDENTIALS)


if __name__ == '__main__':
    unittest.main()
