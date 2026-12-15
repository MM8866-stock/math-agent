"""保留期维护接线的纯守卫：无 Docker、无数据库、无第三方包（`-S` 下运行）。

覆盖三件事，全部只做纯判定：
1. ``metrics_retention_seed`` 在 ``-S`` 下可导入，且纯策略函数（``role_statements``/
   ``maintenance_dsn``）只接受 64 位小写十六进制口令与闭包内库名 —— 任意口令或任意
   标识符的 SQL 插值一律拒绝，建角色 SQL 幂等且保持最小权限。
2. ``test_docker_worker`` 的维护口令字段是**精确执行授权**：只有 python-test 且精确
   选择保留期测试文件时才存在，其他 runner、其他槽位、错误口令形状全部拒绝；口令
   不进入返回的引导配置，也不回传。
3. 普通 runner 不带该字段仍照常工作。
"""
import subprocess
import sys
import unittest
from pathlib import Path

from tools.migration_parity import metrics_retention_seed as seed
from tools.migration_parity.model import ToolError
from tools.migration_parity.test_docker_worker import (
    apply_retention_environment, prepare_request, retention_runner,
)
from tools.migration_parity.tests.test_docker_safety import fixture

ROOT = Path(__file__).resolve().parents[3]
RETENTION_FILE = 'tests/test_model_metrics_retention_closeout.py'
OTHER_FILE = 'tests/test_paper_api.py'
# 与夹具自带的 48/64 位口令不重合，避免「秘密出现在引导配置里」的断言被误命中。
SECRET = '0123456789abcdef' * 4


def _request(*, runner='python-test', args=None, slot='python', password=None):
    """构造一个字段闭包的保留期请求；默认就是合法形状。"""
    value, credentials = fixture()
    request = dict(manifest=value['contract'], credentials=credentials['python'],
                   runner=runner, args=[RETENTION_FILE] if args is None else args,
                   slot=slot, build_identity=value['build_identity'])
    if password is not None:
        request['maintenance_password'] = password
    return request


class SeedImportabilityTests(unittest.TestCase):
    """``-S`` 下模块可导入，且顶层不拉进 SQLAlchemy。"""

    def _run(self, code):
        return subprocess.run([sys.executable, '-S', '-c', code],
                              capture_output=True, text=True, timeout=60)

    def test_seed_module_imports_without_site_packages(self):
        code = (f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
                "import tools.migration_parity.metrics_retention_seed as m; "
                "assert 'sqlalchemy' not in sys.modules, 'sqlalchemy pulled in at import'; "
                "assert m.role_statements('questionbank_test', 'a' * 64); "
                "print('OK')")
        done = self._run(code)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), 'OK')

    def test_schema_regrant_reuses_the_provision_privilege_set(self):
        grants = seed.schema_grants()
        provision = seed.role_statements('questionbank_test', SECRET)
        self.assertEqual(seed.READ_TABLES, ('model_call_attempts', 'audit_events'))
        self.assertEqual(len(grants), 9)
        for statement in grants:
            self.assertEqual(provision.count(statement), 1)
            self.assertNotIn(SECRET, statement)
            self.assertFalse(any(word in statement for word in
                                 ('CREATE ROLE', 'ALTER ROLE', 'PASSWORD', 'GRANT CREATE')))
        self.assertEqual(sum('GRANT DELETE' in statement for statement in grants), 2)
        self.assertEqual(sum('REVOKE TRUNCATE' in statement for statement in grants), 2)

    def test_worker_module_imports_without_site_packages(self):
        code = (f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
                "import tools.migration_parity.test_docker_worker as w; "
                "assert w.retention_runner({'runner': 'python-test', "
                f"'args': [{RETENTION_FILE!r}]}}); "
                "print('OK')")
        done = self._run(code)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), 'OK')


class RetentionRunnerTests(unittest.TestCase):
    """``retention_runner`` 只在 python-test 精确选择保留期文件时为真。"""

    def test_only_the_retention_file_under_python_test(self):
        self.assertTrue(retention_runner({'runner': 'python-test', 'args': [RETENTION_FILE]}))
        self.assertTrue(retention_runner(
            {'runner': 'python-test', 'args': ['-q', RETENTION_FILE]}))
        # 多选里只要含保留期文件就仍算保留期请求：维护口令是该文件运行的执行前提，
        # 缺了它该文件必然失败，因此「选择」按集合包含判定，与 checked_args 一致。
        self.assertTrue(retention_runner(
            {'runner': 'python-test', 'args': [RETENTION_FILE, OTHER_FILE]}))
        for request in (
            {'runner': 'python-test', 'args': [OTHER_FILE]},
            {'runner': 'python-lint', 'args': ['ruff', 'check', 'app/']},
            {'runner': 'python-alembic', 'args': ['upgrade', 'head']},
            {'runner': 'preflight', 'args': []},
            {'runner': 'cleanup-preflight', 'args': []},
            {'runner': 'java-test', 'args': ['-Ppostgres-it', '-Dit.test=PaperMappingIT', 'verify']},
        ):
            with self.subTest(request=request):
                self.assertFalse(retention_runner(request))

    def test_unknown_runner_shapes_are_not_retention(self):
        for request in ({}, {'runner': 'python-test'}, {'runner': 'python-test', 'args': 'x'},
                        {'runner': 'python-test', 'args': None}):
            with self.subTest(request=request):
                self.assertFalse(retention_runner(request))


class WorkerFieldClosureTests(unittest.TestCase):
    """维护口令字段的准入与拒绝。"""

    def test_retention_request_requires_the_password_field(self):
        """强制多一个字段：缺了它，保留期请求在字段闭包处就失败。"""
        with self.assertRaises(ToolError):
            prepare_request(_request())

    def test_retention_request_with_valid_shape_is_accepted(self):
        values = prepare_request(_request(password=SECRET))
        # 返回的是引导配置；维护口令不在其中（键集闭合）。
        self.assertNotIn('METRICS_MAINTENANCE_PASSWORD', values)
        self.assertNotIn(SECRET, values.values())
        self.assertNotIn(SECRET, str(values))

    def test_unknown_field_is_rejected_for_every_other_runner(self):
        """其他 runner 带此字段一律拒绝 —— 不是忽略。"""
        for runner, args in (('python-lint', ['ruff', 'check', 'app/']),
                             ('python-alembic', ['upgrade', 'head']),
                             ('preflight', []),
                             ('cleanup-preflight', []),
                             ('python-test', [OTHER_FILE])):
            with self.subTest(runner=runner):
                request = _request(runner=runner, args=args, password=SECRET)
                with self.assertRaises(ToolError):
                    prepare_request(request)

    def test_cross_slot_retention_request_is_rejected(self):
        """维护角色只存在于 python 槽位；java 槽位即使选择该文件也拒绝。"""
        with self.assertRaises(ToolError):
            prepare_request(_request(slot='java', password=SECRET))

    def test_weak_or_injected_password_shapes_are_rejected(self):
        for password in ('', 'a' * 63, 'a' * 65, 'A' * 64, 'g' * 64,
                         "' OR 1=1 --", 'a' * 63 + ';', SECRET + '\n',
                         "'; ALTER ROLE math_agent_audit_maintenance SUPERUSER; --"):
            with self.subTest(password=password):
                with self.assertRaises(ToolError):
                    prepare_request(_request(password=password))

    def test_non_string_password_is_rejected(self):
        for password in (None, 1234, ['a' * 64], {'a': 1}, True):
            with self.subTest(password=password):
                with self.assertRaises(ToolError):
                    prepare_request(_request(password=password))


class OrdinaryRunnerCompatibilityTests(unittest.TestCase):
    """不带维护口令的普通请求照常工作。"""

    def test_ordinary_python_test_request_still_passes(self):
        values = prepare_request(_request(args=[OTHER_FILE]))
        self.assertIn('DATABASE_URL_SYNC', values)

    def test_cleanup_preflight_still_passes(self):
        value, credentials = fixture()
        request = dict(manifest=value['contract'], credentials=credentials['python'],
                       slot='python', runner='cleanup-preflight', args=[],
                       build_identity=value['build_identity'])
        self.assertIsNone(prepare_request(request))


class SecretInjectionTests(unittest.TestCase):
    """维护口令只进本进程环境，绝不回传。"""

    def test_apply_sets_environment_only_for_retention(self):
        import os
        saved = os.environ.pop('METRICS_MAINTENANCE_PASSWORD', None)
        try:
            self.assertIsNone(apply_retention_environment(_request(args=[OTHER_FILE])))
            self.assertNotIn('METRICS_MAINTENANCE_PASSWORD', os.environ)
            self.assertIsNone(apply_retention_environment(_request(password=SECRET)))
            self.assertEqual(os.environ.get('METRICS_MAINTENANCE_PASSWORD'), SECRET)
        finally:
            os.environ.pop('METRICS_MAINTENANCE_PASSWORD', None)
            if saved is not None:
                os.environ['METRICS_MAINTENANCE_PASSWORD'] = saved

    def test_apply_never_returns_the_secret(self):
        import os
        try:
            self.assertIsNone(apply_retention_environment(_request(password=SECRET)))
        finally:
            os.environ.pop('METRICS_MAINTENANCE_PASSWORD', None)


class RoleStatementsTests(unittest.TestCase):
    """建角色 SQL 幂等、最小权限，且拒绝任意口令/标识符插值。"""

    def test_statements_are_deterministic_and_idempotent(self):
        first = seed.role_statements('questionbank_test', SECRET)
        second = seed.role_statements('questionbank_test', SECRET)
        self.assertEqual(first, second)
        # 幂等：建角色包在 IF EXISTS 守卫里，唯一一次 CREATE ROLE 在 ELSE 分支。
        self.assertIn('DO $retention$', first)
        self.assertIn('IF EXISTS', first)
        self.assertIn('ALTER ROLE', first)
        self.assertEqual(first.count('CREATE ROLE'), 1)
        self.assertLess(first.index('IF EXISTS'), first.index('CREATE ROLE'))

    def test_statements_keep_minimal_privileges(self):
        sql = seed.role_statements('questionbank_test', SECRET)
        for table in seed.DELETE_TABLES:
            self.assertIn(f'GRANT DELETE ON TABLE public.{table}', sql)
        for table in seed.READ_TABLES:
            self.assertIn(f'GRANT SELECT ON TABLE public.{table}', sql)
            self.assertIn(f'REVOKE TRUNCATE, REFERENCES, TRIGGER ON TABLE public.{table}', sql)
        self.assertNotIn('SUPERUSER ', sql.replace('NOSUPERUSER', ''))
        self.assertIn('NOSUPERUSER', sql)
        self.assertIn('NOCREATEDB', sql)
        self.assertIn('NOCREATEROLE', sql)
        self.assertNotIn('ALL PRIVILEGES', sql)
        self.assertNotIn('GRANT ALL', sql)
        self.assertNotIn('OWNER', sql)

    def test_arbitrary_password_is_rejected(self):
        for secret in ("' OR 1=1 --", "'; DROP DATABASE questionbank; --", 'a' * 63,
                       'A' * 64, '', 'a' * 63 + ';', SECRET + "'"):
            with self.subTest(secret=secret):
                with self.assertRaises(ToolError):
                    seed.role_statements('questionbank_test', secret)

    def test_non_string_password_is_rejected(self):
        for secret in (None, 64, ['a' * 64], {'a': 1}, True):
            with self.subTest(secret=secret):
                with self.assertRaises(ToolError):
                    seed.role_statements('questionbank_test', secret)

    def test_arbitrary_database_identifier_is_rejected(self):
        for database in ('questionbank; DROP DATABASE questionbank; --', 'questionbank',
                         'pg_catalog', '', 'questionbank_test ', SECRET):
            with self.subTest(database=database):
                with self.assertRaises(ToolError):
                    seed.role_statements(database, SECRET)

    def test_accepted_databases_are_the_closed_set(self):
        for database in seed.IDENTITIES:
            with self.subTest(database=database):
                self.assertIn(f'\\connect {database}', seed.role_statements(database, SECRET))


class MaintenanceDsnTests(unittest.TestCase):
    """维护 DSN 只接受闭包内库名与合规口令，形状与业务 DSN 一致。"""

    def test_dsn_targets_the_maintenance_role(self):
        dsn = seed.maintenance_dsn('pg', 5432, 'questionbank_test', SECRET)
        self.assertEqual(
            dsn, f'postgresql+psycopg2://{seed.MAINTENANCE_ROLE}:{SECRET}@pg:5432/questionbank_test')

    def test_bad_password_or_database_is_rejected(self):
        for secret in ("' OR 1=1 --", 'a' * 63, ''):
            with self.subTest(secret=secret):
                with self.assertRaises(ToolError):
                    seed.maintenance_dsn('pg', 5432, 'questionbank_test', secret)
        for database in ('questionbank', 'questionbank_test; DROP DATABASE x'):
            with self.subTest(database=database):
                with self.assertRaises(ToolError):
                    seed.maintenance_dsn('pg', 5432, database, SECRET)


class ClosedTableSetsTests(unittest.TestCase):
    """表集合闭合：写权限只覆盖维护任务真正需要的表。"""

    def test_write_tables_are_a_subset_of_read_and_delete(self):
        self.assertLessEqual(set(seed.WRITE_TABLES), set(seed.READ_TABLES))
        self.assertLessEqual(set(seed.WRITE_TABLES), set(seed.DELETE_TABLES))
        # 题库审计可读可删但绝不写 —— 维护任务只删模型配置审计。
        self.assertNotIn('audit_events', seed.WRITE_TABLES)
        self.assertIn('audit_events', seed.DELETE_TABLES)

    def test_audit_events_gets_only_a_column_level_row_lock_grant(self):
        """审计表行锁只靠列级 UPDATE(id)：够 ``SELECT … FOR UPDATE``，不给整表写。

        现行 append-only 触发器放行维护身份，不能用它代替列级权限屏障；
        这里要求 audit_events 的 UPDATE 权限恰好是列级 ``UPDATE (id)``。
        """
        self.assertEqual(seed.LOCK_COLUMNS, {'audit_events': ('id',)})
        grants = seed.schema_grants()
        self.assertIn('GRANT UPDATE (id) ON TABLE public.audit_events '
                      f'TO {seed.MAINTENANCE_ROLE};', grants)
        # 绝不出现针对审计表的整表 UPDATE。
        self.assertFalse(any(statement.startswith('GRANT UPDATE ON TABLE public.audit_events')
                             for statement in grants))
        # 建角色路径复用同一句，不留下路径差异。
        self.assertIn('GRANT UPDATE (id) ON TABLE public.audit_events '
                      f'TO {seed.MAINTENANCE_ROLE};',
                      seed.role_statements('questionbank_test', SECRET))


class SeedRowShapeTests(unittest.TestCase):
    """种入函数在没有 SQLAlchemy 时不会被顶层导入拖累；这里只验证其可调用契约。"""

    def test_seed_rows_and_unaggregated_are_callable(self):
        self.assertTrue(callable(seed.seed_rows))
        self.assertTrue(callable(seed.seed_unaggregated))
        # 冻结 now 只影响时间戳，不读系统时钟。
        closed = seed._closed_before(seed.datetime(2026, 10, 8, 23, 30, tzinfo=seed.timezone.utc))
        self.assertEqual(closed, seed.datetime(2026, 10, 8, 0, 0, tzinfo=seed.timezone.utc))


if __name__ == '__main__':
    unittest.main()
