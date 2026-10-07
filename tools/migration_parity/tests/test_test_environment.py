"""Resource-free contract tests; fake adapters never contact services."""
import io
import json
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from tools.migration_parity import test_env_policy as policy

from tools.migration_parity import test_environment as env
from tools.migration_parity.model import ToolError


def manifest():
    """构造合法的 test_environment 清单。"""
    digest = 'a' * 64
    return dict(format_version=1, run_id='test-run', profile='backend-tests',
                created_at='2026-01-01T00:00:00+00:00',
                expires_at='2099-01-01T00:00:00+00:00', head='a' * 40,
                dirty_sha256=digest, compose_sha256=digest,
                resources=[dict(id='pg', type='container', runtime_id='test-run',
                                project_label='test-run', network_ids=['net'],
                                image_digest='sha256:' + digest, mounts=[]),
                           dict(id='redis', type='container', runtime_id='test-run',
                                project_label='test-run', network_ids=['net'],
                                image_digest='sha256:' + digest, mounts=[]),
                           dict(id='python', type='container', runtime_id='test-run',
                                project_label='test-run', network_ids=['net'],
                                image_digest='sha256:' + digest, mounts=[]),
                           dict(id='net', type='network', runtime_id='test-run',
                                project_label='test-run', network_ids=[],
                                image_digest=None, mounts=[]),
                           dict(id='vol', type='volume', runtime_id='test-run',
                                project_label='test-run', network_ids=[],
                                image_digest=None, mounts=[])],
                databases=dict(base='questionbank', python_test='questionbank_test',
                               java_test='questionbank_java_test', host='pg', port=5432,
                               allowed_users=['test_user'], schema_head='abc123'),
                redis=dict(resource_id='redis', db=1, prefix='test-run:'),
                storage=dict(volume_id='vol', root='/test-storage'),
                targets=[dict(language='python', image_digest='sha256:' + digest,
                              jar_sha256=None, origin='http://python:8000',
                              role='reference', auth_bypass=False)],
                credential_file_sha256=digest, active_lease_id=None)


class RunnerTests(unittest.TestCase):
    """统一 test_environment CLI 与清单策略的回归。"""
    def setUp(self):
        """准备临时 runtime 与合法清单。"""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.runtime = self.root / 'runtime'
        self.executor = Mock(return_value=0)

    def rejects(self, fn, *args, **kwargs):
        """断言给定调用被拒绝并返回稳定错误码。"""
        with self.assertRaises(ToolError) as error:
            fn(*args, **kwargs)
        self.assertRegex(str(error.exception), r'^[A-Z][A-Z0-9_]+$')
        self.executor.assert_not_called()

    def test_valid_manifest(self):
        """合法清单被接受。"""
        self.assertEqual(env.validate_manifest(manifest()), manifest())

    def test_closed_fields_and_types(self):
        """顶层字段闭合且类型精确。"""
        for key in manifest():
            with self.subTest(key=key):
                value = manifest()
                del value[key]
                self.rejects(env.validate_manifest, value)
                value = manifest()
                value[key] = True
                self.rejects(env.validate_manifest, value)
        value = manifest()
        value['extra'] = 'postgresql://user:secret@host/db'
        self.rejects(env.validate_manifest, value)

    def test_nested_closed_fields(self):
        """嵌套字段同样闭合。"""
        for section in ('databases', 'redis', 'storage', 'targets', 'resources'):
            base = manifest()[section]
            base = base[0] if isinstance(base, list) else base
            for key in base:
                with self.subTest(section=section, key=key):
                    value = manifest()
                    nested = value[section]
                    nested = nested[0] if isinstance(nested, list) else nested
                    del nested[key]
                    self.rejects(env.validate_manifest, value)

    def test_bad_manifest_values(self):
        """清单字段取值非法时拒绝。"""
        for key, value in [('profile', 'evil'), ('profile', 's1-05'),
                           ('expires_at', '2020-01-01T00:00:00Z'),
                           ('head', 'secret'), ('format_version', 2)]:
            data = manifest()
            data[key] = value
            self.rejects(env.validate_manifest, data)
        for section, key, bad in [('databases', 'host', 'localhost'),
                                   ('databases', 'base', 'questionbank_parity'),
                                   ('storage', 'root', '/host/../storage')]:
            data = manifest()
            data[section][key] = bad
            self.rejects(env.validate_manifest, data)
        for secret in ['postgresql://u:secret@pg/db', 'password=secret', 'Bearer secret']:
            data = manifest()
            data['databases']['schema_head'] = secret
            self.rejects(env.validate_manifest, data)

    def test_identity(self):
        """清单身份必须与运行标识绑定。"""
        identity = dict(language='python', build_sha='a' * 40, jar_sha256=None,
                        schema_head='abc', role='reference', auth_bypass=False)
        self.assertEqual(env.validate_identity(identity, identity), identity)
        for key, bad in [('language', 'java'), ('build_sha', 'b' * 40),
                         ('jar_sha256', 'a' * 64), ('schema_head', 'other'),
                         ('role', 'candidate'), ('auth_bypass', True)]:
            actual = dict(identity, **{key: bad})
            self.rejects(env.validate_identity, identity, actual)
        self.rejects(env.validate_identity, {}, {})
        self.rejects(env.validate_identity, dict(identity, auth_bypass=True),
                     dict(identity, auth_bypass=True))

    def test_allowlists(self):
        """runner 与参数白名单精确。"""
        for runner, args in [('python-test', ['tests/test_paper_api.py', '-q', '-k', 'paper and not delete']),
                             ('java-test', ['-Ppostgres-it', '-Dit.test=PaperMappingIT,RequestContractIT', 'verify']),
                             ('java-test', ['-Ppostgres-it', '-Dit.test=QuestionQueriesIT,QuestionReadIT', 'verify']),
                             ('java-test', ['-Ppostgres-it', '-Dit.test=QuestionQueriesIT', 'verify']),
                             ('python-test', ['tests/test_question_api.py', 'tests/test_paper_api.py',
                                              'tests/test_review_text.py',
                                              'tests/test_question_figure_references.py', '-q']),
                             ('python-alembic', ['heads']), ('python-alembic', ['upgrade', 'head']),
                             ('python-alembic', ['check']), ('python-lint', ['ruff', 'check', 'app/'])]:
            with self.subTest(runner=runner, args=args):
                self.assertTrue(env.checked_args(runner, args))

    def test_rejected_arguments(self):
        """越界参数一律拒绝。"""
        cases = [('shell', ['-c', 'rm -rf /']), ('java-test', ['-Pevil', 'verify']),
                 ('java-test', ['-Ppostgres-it', '-Dit.test=*', 'verify']),
                 ('java-test', ['-Ppostgres-it', '-Dit.test=PaperMappingIT', '-DskipTests', 'verify']),
                 ('java-test', ['-f', 'evil.xml', 'verify']),
                 ('python-test', ['../tests/test_paper_api.py']),
                 ('python-test', ['/tmp/evil.py']), ('python-test', ['tests/absent.py']),
                 ('python-test', ['tests/test_paper_api.py', '--confcutdir=/']),
                 ('python-test', ['tests/test_paper_api.py', '-k', 'x' * 257]),
                 ('python-test', ['tests/test_paper_api.py', '-k', '']),
                 ('python-alembic', ['downgrade', 'base']), ('python-lint', ['ruff', 'check', '.'])]
        # RPC IT 组只允许与 postgres-it 同启，且两组 IT 不可混选。
        cases += [('java-test', ['-Prpc-it', '-Dit.test=RpcAuthIT', 'verify']),
                  ('java-test', ['-Ppostgres-it', '-Dit.test=RpcAuthIT', 'verify']),
                  ('java-test', ['-Ppostgres-it,rpc-it', '-Dit.test=PaperQueriesIT', 'verify']),
                  ('java-test', ['-Ppostgres-it,rpc-it',
                                 '-Dit.test=RpcAuthIT,PythonCapabilitiesIT,PaperQueriesIT', 'verify']),
                  ('java-test', ['-Ppostgres-it,rpc-it', '-Dit.test=PythonCapabilitiesIT,', 'verify'])]
        # S2-01 题目读组：未知类、通配符与跨组混选一律拒绝，绝不“至少包含”。
        cases += [('java-test', ['-Ppostgres-it', '-Dit.test=QuestionQueriesIT,*', 'verify']),
                  ('java-test', ['-Ppostgres-it', '-Dit.test=QuestionReadIT,UnknownIT', 'verify']),
                  ('java-test', ['-Ppostgres-it', '-Dit.test=QuestionQueriesIT,QuestionReadIT,', 'verify']),
                  ('java-test', ['-Ppostgres-it,rpc-it', '-Dit.test=QuestionReadIT', 'verify']),
                  ('java-test', ['-Prpc-it', '-Dit.test=QuestionQueriesIT', 'verify'])]
        for runner, args in cases:
            with self.subTest(runner=runner, args=args):
                self.rejects(env.checked_args, runner, args)

    def test_rpc_group_requires_postgres_it(self):
        """rpc-it 组必须同时带 postgres-it。"""
        self.assertEqual(env.check_profile('rpc-tests'), 'rpc-tests')
        self.assertTrue(env.checked_args(
            'java-test', ['-Ppostgres-it,rpc-it', '-Dit.test=PythonCapabilitiesIT,RpcAuthIT', 'verify']))
        self.assertTrue(env.checked_args(
            'java-test', ['-Ppostgres-it,rpc-it', '-Dit.test=RpcAuthIT', 'verify']))
        self.rejects(env.check_profile, 'rpc-it')

    def test_private_roundtrip(self):
        """私有清单可写入并读回。"""
        env.write_manifest(self.runtime, manifest())
        self.assertEqual(env.validate_runtime(self.runtime), manifest())
        self.assertEqual(self.runtime.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.runtime / env.MANIFEST).stat().st_mode & 0o777, 0o600)

    def test_nonexclusive_directory(self):
        """非私有的 runtime 目录被拒绝。"""
        self.runtime.mkdir(mode=0o700)
        (self.runtime / 'unrelated').write_text('keep')
        self.rejects(env.write_manifest, self.runtime, manifest())
        self.assertEqual((self.runtime / 'unrelated').read_text(), 'keep')

    def test_permissions_symlinks_and_extra_files(self):
        """权限、符号链接与多余文件都被拒绝。"""
        env.write_manifest(self.runtime, manifest())
        self.runtime.chmod(0o755)
        self.rejects(env.validate_runtime, self.runtime)
        self.runtime.chmod(0o700)
        link = self.root / 'link'
        link.symlink_to(self.runtime, target_is_directory=True)
        self.rejects(env.validate_runtime, link)
        (self.runtime / 'extra').write_text('x')
        self.rejects(env.validate_runtime, self.runtime)
        (self.runtime / 'extra').unlink()
        path = self.runtime / env.MANIFEST
        saved = self.root / 'saved'
        path.rename(saved)
        path.symlink_to(saved)
        self.rejects(env.validate_runtime, self.runtime)

    def test_default_no_resource_adapter(self):
        """默认（无资源）不提供 Docker 适配器。"""
        self.rejects(env.create_runtime, 'backend-tests', self.runtime)
        self.assertFalse(self.runtime.exists())
        env.write_manifest(self.runtime, manifest())
        self.rejects(env.run_checked, self.runtime, 'python-alembic', ['heads'])
        self.rejects(env.destroy_runtime, self.runtime)
        self.assertTrue(self.runtime.exists())

    def test_cli_rejections_are_safe_and_have_no_effect(self):
        """CLI 拒绝时不产生任何副作用。"""
        for args in [['run', '--runtime', str(self.runtime), '--', 'shell', '-c', 'SECRET'],
                     ['run', '--runtime', str(self.runtime), '--', 'java-test', '-Pevil', 'verify'],
                     ['create', '--runtime', str(self.runtime), '--profile', 'mode-tests'],
                     ['create', '--profile', 'SECRET'], ['SECRET']]:
            with self.subTest(args=args), patch('subprocess.run', self.executor):
                stderr = io.StringIO()
                with redirect_stderr(stderr):
                    self.assertEqual(env.main(args), 2)
                self.assertRegex(stderr.getvalue(), r'^TEST_ENV_[A-Z_]+\n$')
                self.executor.assert_not_called()
                self.assertFalse(self.runtime.exists())

    def test_injected_run_preflight_and_failure(self):
        """注入的 run 预检与失败路径。"""
        env.write_manifest(self.runtime, manifest())
        verifier = Mock(return_value=None)
        self.executor.return_value = 7
        self.assertEqual(env.run_checked(self.runtime, 'python-lint', ['ruff', 'check', 'app/'],
                                         verifier=verifier, executor=self.executor), 7)
        verifier.assert_called_once()
        self.executor.assert_called_once()
        self.assertIsNone(env.validate_runtime(self.runtime)['active_lease_id'])

    def test_failed_verifier_never_executes(self):
        """校验失败时绝不执行。"""
        env.write_manifest(self.runtime, manifest())
        verifier = Mock(side_effect=ToolError('TEST_ENV_IDENTITY'))
        self.rejects(env.run_checked, self.runtime, 'python-alembic', ['heads'],
                     verifier=verifier, executor=self.executor)
        self.assertIsNone(env.validate_runtime(self.runtime)['active_lease_id'])

    def test_active_lease_refuses_run_destroy(self):
        """租约被占用时拒绝 run/destroy。"""
        data = manifest()
        data['active_lease_id'] = 'active'
        env.write_manifest(self.runtime, data)
        self.rejects(env.run_checked, self.runtime, 'python-alembic', ['heads'],
                     verifier=Mock(), executor=self.executor)
        self.rejects(env.destroy_runtime, self.runtime)

    def test_nested_invalid_types(self):
        """嵌套结构中的非法类型被拒绝。"""
        for section in ('databases', 'redis', 'storage', 'targets', 'resources'):
            original = manifest()[section]
            original = original[0] if isinstance(original, list) else original
            for key in original:
                for bad in (True, [], {}, 0, None):
                    if (type(bad) is type(original[key]) and bad == original[key]) or (
                            section == 'redis' and key == 'db' and type(bad) is int and bad == 0):
                        continue
                    value = manifest()
                    nested = value[section]
                    nested = nested[0] if isinstance(nested, list) else nested
                    nested[key] = bad
                    with self.subTest(section=section, key=key, bad=bad):
                        self.rejects(env.validate_manifest, value)

    def test_identity_equal_but_invalid(self):
        """身份相等但本身非法时也拒绝。"""
        base = dict(language='python', build_sha='a' * 40, jar_sha256=None,
                    schema_head='abc', role='reference', auth_bypass=False)
        for key in base:
            data = dict(base, **{key: True})
            self.rejects(env.validate_identity, data, data)

    def test_resource_relationships_not_host_literals(self):
        """资源关系按清单核对，而非宿主字面量。"""
        data = manifest()
        data['resources'][0]['id'] = 'isolated-db-42'
        data['databases']['host'] = 'isolated-db-42'
        data['storage']['root'] = '/opt/private-volume'
        self.assertEqual(env.validate_manifest(data), data)
        data['redis']['resource_id'] = 'isolated-db-42'
        self.rejects(env.validate_manifest, data)

    def test_symlink_test_file_and_ancestor(self):
        """测试文件及其祖先为符号链接时拒绝。"""
        backend = self.root / 'backend'
        backend.mkdir()
        (backend / 'tests').mkdir()
        target = self.root / 'outside.py'
        target.write_text('')
        (backend / 'tests/test_paper_api.py').symlink_to(target)
        with patch.object(policy, 'BACKEND_ROOT', backend):
            self.rejects(env.checked_args, 'python-test', ['tests/test_paper_api.py'])
        (backend / 'tests/test_paper_api.py').unlink()
        (backend / 'tests').rmdir()
        (backend / 'tests').symlink_to(self.root, target_is_directory=True)
        with patch.object(policy, 'BACKEND_ROOT', backend):
            self.rejects(env.checked_args, 'python-test', ['tests/test_paper_api.py'])

    def test_runtime_ancestor_symlink(self):
        """runtime 祖先目录为符号链接时拒绝。"""
        link = self.root / 'alias'
        link.symlink_to(self.root, target_is_directory=True)
        self.rejects(env.write_manifest, link / 'runtime', manifest())
        self.assertFalse(self.runtime.exists())
        env.write_manifest(self.runtime, manifest())
        self.rejects(env.validate_runtime, link / 'runtime')

    def test_manifest_bounds_duplicate_keys_and_invalid_encoding(self):
        """清单大小、重复键与非法编码都被拒绝。"""
        env.write_manifest(self.runtime, manifest())
        path = self.runtime / env.MANIFEST
        raw = json.dumps(manifest())
        for invalid in (b'x' * 65537, b'\xff', b'[' * 2000,
                        ('{"run_id":"other",' + raw[1:]).encode(),
                        raw.replace('"db": 1', '"db": 1, "db": 1').encode()):
            path.write_bytes(invalid)
            self.rejects(env.validate_runtime, self.runtime)

    def test_cli_help_not_command_escape(self):
        """CLI 的 help 不构成命令逃逸。"""
        env.write_manifest(self.runtime, manifest())
        for runner in ('shell', 'python-test', 'java-test', 'python-alembic'):
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(env.main(['run', '--runtime', str(self.runtime),
                                          '--', runner, '--help']), 2)
            self.assertRegex(stderr.getvalue(), r'^TEST_ENV_[A-Z_]+\n$')

    def test_concurrent_run_destroy_and_exception_release(self):
        """并发 run/destroy 与异常时释放租约。"""
        env.write_manifest(self.runtime, manifest())
        entered, release = Event(), Event()
        adapter = Mock()

        def blocked(*args):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('timeout')
            raise RuntimeError('SECRET credential path')

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(env.run_checked, self.runtime, 'python-alembic',
                                 ['heads'], Mock(), blocked)
            try:
                self.assertTrue(entered.wait(5))
                self.rejects(env.run_checked, self.runtime, 'python-alembic', ['heads'],
                             verifier=Mock(), executor=self.executor)
                self.rejects(env.destroy_runtime, self.runtime, adapter=adapter)
                adapter.destroy.assert_not_called()
            finally:
                release.set()
            with self.assertRaisesRegex(ToolError, '^TEST_ENV_EXECUTION$'):
                future.result(5)
        self.assertEqual(env.run_checked(self.runtime, 'python-alembic', ['heads'],
                                        Mock(), self.executor), 0)
        self.executor.assert_called_once_with('python-alembic', ('heads',), manifest())

    def test_io_errors_do_not_disclose_paths(self):
        """IO 错误不泄露路径。"""
        self.rejects(env.validate_runtime, self.root / 'SECRET')
        self.rejects(env.write_manifest, self.root / 'absent' / 'SECRET', manifest())
        with patch('os.open', side_effect=PermissionError('SECRET')):
            self.rejects(env.validate_runtime, self.runtime)


    def test_cross_process_lease_and_cli(self):
        """跨进程租约与 CLI 行为一致。"""
        env.write_manifest(self.runtime, manifest())
        command = [sys.executable, '-S', '-m', 'tools.migration_parity.test_environment']
        with env.directory(self.runtime) as fd, env.lease(fd):
            result = subprocess.run(command + ['destroy', '--runtime', str(self.runtime)],
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual((result.returncode, result.stdout, result.stderr),
                             (2, '', 'TEST_ENV_LEASE\n'))
        result = subprocess.run(command + ['--help'], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        self.assertIn('Isolated backend-tests Docker runtime', result.stdout)

    def test_executor_cannot_mutate_validated_arguments(self):
        """执行器无法改动已校验的参数。"""
        env.write_manifest(self.runtime, manifest())
        args = ['heads']

        def verifier(data):
            args[:] = ['downgrade', 'base']
            data['databases']['host'] = 'evil'

        self.assertEqual(env.run_checked(self.runtime, 'python-alembic', args,
                                        verifier, self.executor), 0)
        self.executor.assert_called_once_with('python-alembic', ('heads',), manifest())

    def test_resource_inventory_and_origin_closure(self):
        """资源清单与来源必须闭合。"""
        data = manifest()
        data['resources'].append(dict(data['resources'][-1], id='extra-volume'))
        self.rejects(env.validate_manifest, data)
        for origin in ('http://other:8000', 'http://localhost:8000',
                       'http://python:65536', 'http://u:SECRET@python:8000'):
            data = manifest()
            data['targets'][0]['origin'] = origin
            self.rejects(env.validate_manifest, data)
        data = manifest()
        data['targets'][0]['image_digest'] = 'sha256:' + 'b' * 64
        self.rejects(env.validate_manifest, data)

if __name__ == '__main__':
    unittest.main()
