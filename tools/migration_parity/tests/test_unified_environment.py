"""Unified CLI dispatch never treats logical v1 manifests as Docker journals."""
import io
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

from tools.migration_parity import test_environment as cli
from tools.migration_parity import test_docker_environment as docker


class UnifiedTests(unittest.TestCase):
    """统一 CLI 只走 Docker 日志，不把 v1 清单当日志读取。"""
    def invoke(self, args):
        """在重定向 stdout/stderr 下调用 cli.main 并返回退出码。"""
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return cli.main(args)

    def test_create_dispatches_explicit_profile(self):
        """create 把显式 profile 原样交给 docker 适配器。"""
        with patch.object(docker, 'create', return_value={}) as create:
            self.assertEqual(self.invoke(['create', '--runtime', 'NEW', '--profile', 'backend-tests']), 0)
            create.assert_called_once_with('NEW', 'backend-tests')

    def test_run_destroy_recover_do_not_read_core_manifest(self):
        """run/destroy/recover 只走 Docker 日志，不读 v1 清单。"""
        for command, tail, method, expected in [
            ('run', ['--', 'python-alembic', 'heads'], 'run', ('NEW', 'python-alembic', ['heads'])),
            ('destroy', [], 'destroy', ('NEW',)), ('recover', [], 'recover', ('NEW',)),
        ]:
            with patch.object(docker, method, return_value={}) as action, \
                    patch.object(cli, 'read_manifest', side_effect=AssertionError('v1 read')):
                self.assertEqual(self.invoke([command, '--runtime', 'NEW', *tail]), 0)
                action.assert_called_once_with(*expected)

    def test_invalid_arguments_never_reach_adapter(self):
        """非法参数返回 2，且完全不接触 Docker 适配器。"""
        invalid = [
            ['create', '--runtime', 'SECRET', '--profile', 's1-05'],
            ['create', '--runtime', 'SECRET'],
            ['destroy', '--runtime', 'SECRET', '--profile', 'backend-tests'],
            ['run', '--runtime', 'SECRET', '--', 'python-test', '--help'],
            ['run', '--runtime', 'SECRET', '--', 'shell', 'SECRET'],
            ['run', '--runtime', 'SECRET', '--', 'python-test', 'tests/test_api_auth.py', '--env=x'],
            ['run', '--runtime', 'SECRET', '--', 'java-test', '-Ppostgres-it', '-Dit.test=PaperMappingIT', 'verify'],
        ]
        with patch.object(docker, 'Docker') as daemon:
            for args in invalid:
                self.assertEqual(self.invoke(args), 2, args)
            daemon.assert_not_called()

    def test_adapter_unexpected_error_is_redacted(self):
        """适配器异常被脱敏，不把原文写进 stderr。"""
        with patch.object(docker, 'destroy', side_effect=RuntimeError('SECRET')), \
                redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(cli.main(['destroy', '--runtime', 'NEW']), 2)
        self.assertNotIn('SECRET', errors.getvalue())

    def test_v1_runtime_cannot_be_adopted_by_cli(self):
        """v1 runtime 目录不能被 CLI 采纳，且清单保持不变。"""
        import tempfile
        from tools.migration_parity.tests.test_test_environment import manifest
        with tempfile.TemporaryDirectory() as tmp:
            runtime = tmp + '/runtime'
            cli.write_manifest(runtime, manifest())
            with patch.object(docker.state_io, 'runtime_path', return_value=runtime), \
                    patch.object(docker, 'Docker') as daemon:
                for command in ('destroy', 'recover'):
                    self.assertEqual(self.invoke([command, '--runtime', runtime]), 2)
                self.assertEqual(self.invoke(['run', '--runtime', runtime, '--', 'python-alembic', 'heads']), 2)
                daemon.assert_not_called()
            self.assertEqual(cli.validate_runtime(runtime), manifest())
