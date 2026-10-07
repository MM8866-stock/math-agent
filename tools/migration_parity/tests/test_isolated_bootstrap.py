"""Resource-free bootstrap tests. Never import backend conftest or daily dotenv."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import json
import sys
from unittest.mock import Mock, patch

from backend.tests import isolated_bootstrap as boot
from tools.migration_parity.model import ToolError
from tools.migration_parity.test_environment import write_manifest
from tools.migration_parity.tests.test_test_environment import manifest

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / 'backend'
PYTHON = BACKEND / '.venv/bin/python'


class ConfigIsolationTests(unittest.TestCase):
    """配置隔离：首次导入与后续 settings 都不得读宿主 .env。"""
    def probe(self, body):
        """在临时 cwd 与投毒宿主环境下用 -I 子进程跑一段探针代码。"""
        # All config probes run in scratch with a poisoned host environment and
        # an in-memory dotenv spy. No daily .env is opened, even in red runs.
        with tempfile.TemporaryDirectory() as cwd:
            program = f"import sys; sys.path.insert(0, {str(BACKEND)!r})\n" + body
            return subprocess.run([str(PYTHON), '-I', '-B', '-c', program], cwd=cwd,
                                  env={'DATABASE_URL_SYNC': 'HOST_SECRET',
                                       'JWT_SECRET': 'HOST_SECRET'},
                                  text=True, capture_output=True, timeout=20)

    def test_first_import_and_subsequent_settings_disable_dotenv_and_host_env(self):
        """首次导入与后续 settings 都关闭 dotenv 与宿主环境变量。"""
        result = self.probe('''
from app import _isolated_settings as context
from pydantic_settings.sources import DotEnvSettingsSource
seen = []
original = DotEnvSettingsSource.__init__
def spy(self, *args, **kwargs):
    seen.append(kwargs.get('env_file', 'UNSET'))
    if kwargs.get('env_file', 'UNSET') is not None:
        raise RuntimeError('DOTENV_READ_ATTEMPT')
    original(self, *args, **kwargs)
DotEnvSettingsSource.__init__ = spy
values = dict(POSTGRES_USER='isolated', POSTGRES_PASSWORD='password',
 POSTGRES_DB='questionbank', DATABASE_URL_SYNC='postgresql+psycopg2://isolated:password@pg:5432/questionbank',
 DATABASE_URL_ASYNC='postgresql+asyncpg://isolated:password@pg:5432/questionbank',
 REDIS_URL='redis://redis:6379/1', STORAGE_ROOT='/private-storage', JWT_SECRET='a'*40,
 AUTH_BYPASS_FOR_TEST='0', ENV='test', MODEL_HUB_SPLIT_REDIS_URL='redis://redis:6379/1',
 MODEL_HUB_SPLIT_REDIS_PREFIX='run:')
context.arm(values)
from app.config import settings, Settings
assert settings.DATABASE_URL_SYNC == values['DATABASE_URL_SYNC']
assert settings.JWT_SECRET == values['JWT_SECRET']
assert Settings().DATABASE_URL_SYNC == values['DATABASE_URL_SYNC']
assert seen == [None, None]
try:
    Settings(DATABASE_URL_SYNC='HOST_SECRET')
except RuntimeError:
    pass
else:
    raise AssertionError('override accepted')
''')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_daily_default_still_selects_dotenv_source(self):
        """日常（非隔离）默认仍会选择 dotenv 源。"""
        result = self.probe('''
from pydantic_settings.sources import DotEnvSettingsSource
seen = []
def fake_read(self):
    seen.append(str(self.env_file))
    return {}
DotEnvSettingsSource._read_env_files = fake_read
from app.config import settings
assert seen == ['.env']
assert settings.JWT_SECRET == 'HOST_SECRET'
''')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_naked_environment_flag_cannot_arm_context(self):
        """只设置环境变量不足以武装隔离上下文。"""
        result = self.probe('''
import os
os.environ['MATH_AGENT_ISOLATED_TEST'] = '1'
from app import _isolated_settings as context
assert context.current() is None
''')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reference_bootstrap_requires_the_lockable_application_account(self):
        """参考进程引导只接受可加锁的应用账号。"""
        result = self.probe('''
from app import _isolated_settings as context
def values(user):
    authority = user + ':pw@pg:5432/questionbank_java_test'
    return dict(POSTGRES_USER=user, POSTGRES_PASSWORD='pw', POSTGRES_DB='questionbank_java_test',
        DATABASE_URL_SYNC='postgresql+psycopg2://' + authority,
        DATABASE_URL_ASYNC='postgresql+asyncpg://' + authority,
        REDIS_URL='redis://redis:6379/1', STORAGE_ROOT='/private-storage', JWT_SECRET='a'*40,
        AUTH_BYPASS_FOR_TEST='0', ENV='test', MODEL_HUB_SPLIT_REDIS_URL='redis://redis:6379/1',
        MODEL_HUB_SPLIT_REDIS_PREFIX='run:')
for refused in ('test_java_read', 'test_java'):
    try:
        context.arm(values(refused), reference=True)
    except RuntimeError:
        pass
    else:
        raise AssertionError('reference accepted ' + refused)
context.arm(values('test_java_app'), reference=True)
print('APPLICATION_REFERENCE_ARMED')
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('APPLICATION_REFERENCE_ARMED', result.stdout)

    def test_auth_remaining_assertions_under_isolated_settings_without_parent_conftest(self):
        """隔离设置下鉴权断言仍成立，且不加载父级 conftest。"""
        result = self.probe(f'import sys; sys.path.insert(0, {str(ROOT)!r})\n' + '''
import os, shutil, socket
from pathlib import Path
from backend.tests import isolated_bootstrap as boot
from tools.migration_parity.tests.test_test_environment import manifest
def forbidden(*args, **kwargs):
    raise AssertionError('NETWORK_FORBIDDEN')
socket.socket.connect = forbidden
socket.socket.connect_ex = forbidden
socket.create_connection = forbidden
import psycopg2
psycopg2.connect = forbidden
from pydantic_settings.sources import DotEnvSettingsSource
def no_dotenv(self):
    assert self.env_file is None
    return {}
DotEnvSettingsSource._read_env_files = no_dotenv
values = boot.settings_values(manifest(), boot.Credentials('test-run', 'test_user', 'p', 'j'*40))
values['STORAGE_ROOT'] = str(Path.cwd() / 'storage')
os.environ.clear()
os.environ.update(values)
os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] = '1'
from app._isolated_settings import arm
arm(values)
source = boot.BACKEND / 'tests/test_api_auth.py'
target = Path.cwd() / 'test_auth_copy.py'
shutil.copyfile(source, target)
import pytest
code = pytest.main(['-c', str(boot.BACKEND / 'pytest.ini'), '--rootdir', str(Path.cwd()),
 '--confcutdir', str(Path.cwd()), '-p', 'pytest_asyncio.plugin', '-p', 'no:cacheprovider',
 '--junitxml', str(Path.cwd() / 'results.xml'), str(target)])
assert 'tests.conftest' not in sys.modules
assert 'backend.tests.conftest' not in sys.modules
assert boot.check_report(Path.cwd() / 'results.xml', int(code)) == 0
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('24 passed', result.stdout)

    def test_native_configuration_ci_bridge(self):
        """原生配置的 CI 桥接路径可用。"""
        result = self.probe(f'import sys; sys.path.insert(0, {str(ROOT)!r})\n' + '''
import os
from pathlib import Path
os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] = '1'
os.environ['TMPDIR'] = str(Path.cwd())
import tempfile
tempfile.tempdir = None
from backend.tests import isolated_bootstrap as boot
import pytest
directory = boot.BACKEND / 'tests/unit'
code = pytest.main(['-c', str(boot.BACKEND / 'pytest.ini'), '--confcutdir', str(directory),
 '-p', 'no:cacheprovider', str(directory / 'test_native_settings.py')])
assert int(code) == 0
assert 'app.config' not in sys.modules
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('8 passed', result.stdout)

    def test_worker_clears_host_config_before_first_import(self):
        """worker 在首次导入前清空宿主配置。"""
        result = self.probe(f'import sys; sys.path.insert(0, {str(ROOT)!r})\n' + '''
import importlib.abc
import importlib.util
import os
import socket
from pathlib import Path
from backend.tests import isolated_bootstrap as boot
from tools.migration_parity.tests.test_test_environment import manifest
from pydantic_settings.sources import DotEnvSettingsSource
def forbidden(*args, **kwargs):
    raise AssertionError('EXTERNAL_IO_FORBIDDEN')
socket.socket.connect = forbidden
def no_dotenv(self):
    assert self.env_file is None
    return {}
DotEnvSettingsSource._read_env_files = no_dotenv
class FakePytest(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'pytest':
            return importlib.util.spec_from_loader(fullname, self)
    def create_module(self, spec):
        return None
    def exec_module(self, module):
        module.main = self.main
    def main(self, args):
        assert 'HOST_SECRET' not in os.environ.values()
        assert os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] == '1'
        from app.config import settings, Settings
        assert settings.POSTGRES_DB == 'questionbank'
        assert settings.DATABASE_URL_SYNC.endswith('@pg:5432/questionbank')
        from sqlalchemy.engine import make_url
        assert make_url(settings.DATABASE_URL_ASYNC).database + '_test' == 'questionbank_test'
        assert Settings().JWT_SECRET == 'j' * 40
        assert 'tests.conftest' not in sys.modules
        report = Path(args[args.index('--junitxml') + 1])
        report.write_text('<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase/></testsuite>')
        return 0
sys.meta_path.insert(0, FakePytest())
request = dict(parent_pid=os.getppid(), manifest=manifest(), args=['tests/test_paper_api.py'],
 credentials=dict(run_id='test-run', username='test_user', password='p', jwt_secret='j'*40),
 report=str(Path.cwd() / 'results.xml'))
assert boot._worker(request) == 0
try:
    boot._worker(request)
except Exception:
    pass
else:
    raise AssertionError('worker reuse accepted')
''')
        self.assertEqual(result.returncode, 0, result.stderr)


class BootstrapTests(unittest.TestCase):
    """隔离引导的无资源回归。"""
    def setUp(self):
        """准备临时 runtime 与私有清单。"""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.runtime = self.root / 'runtime'
        write_manifest(self.runtime, manifest())
        self.credentials = boot.Credentials('test-run', 'test_user', 'p:@/word', 'j' * 40)

    def test_missing_or_failed_verifier_never_launches(self):
        """缺少校验器或校验失败时不启动任何子进程。"""
        with patch.object(boot.subprocess, 'Popen') as launch:
            with self.assertRaises(ToolError):
                boot.run_python_tests(self.runtime, ['tests/test_paper_api.py'])
            with self.assertRaises(ToolError):
                boot.run_python_tests(self.runtime, ['tests/test_paper_api.py'],
                                      verify_resources=Mock(side_effect=RuntimeError('SECRET')),
                                      interpreter=PYTHON, work_root=self.root)
            launch.assert_not_called()

    def test_fixed_selection_and_unregistered_integration(self):
        """只接受固定的测试选择，未登记的 integration 路径被拒。"""
        result = boot.pytest_arguments(['tests/test_paper_api.py', '-q'], self.root / 'r.xml')
        self.assertEqual(result[result.index('--confcutdir') + 1], str(BACKEND / 'tests'))
        for args in (['tests/integration/test_future_it.py'], ['tests/rpc/integration/test_rpc_it.py'],
                     ['tests/test_paper_api.py', '--confcutdir', '/'],
                     ['tests/test_paper_api.py', '-p', 'evil']):
            with self.assertRaises(ToolError):
                boot.pytest_arguments(args, self.root / 'r.xml')
        self.assertNotIn('app.config', sys.modules)
        self.assertNotIn('backend.tests.conftest', sys.modules)

    def test_credentials_slots_and_whitelist(self):
        """凭据槽位、URL 编码与白名单字段精确。"""
        values = boot.settings_values(manifest(), self.credentials)
        self.assertEqual(values['POSTGRES_DB'], 'questionbank')
        self.assertTrue(values['DATABASE_URL_SYNC'].endswith('@pg:5432/questionbank'))
        self.assertIn('p%3A%40%2Fword', values['DATABASE_URL_SYNC'])
        self.assertEqual(values['REDIS_URL'], 'redis://redis:6379/1')
        self.assertEqual(values['AUTH_BYPASS_FOR_TEST'], '0')
        for credentials in (boot.Credentials('other', 'test_user', 'p', 'j'*40),
                            boot.Credentials('test-run', 'postgres', 'p', 'j'*40),
                            boot.Credentials('test-run', 'test_user', '', 'short')):
            with self.assertRaises(ToolError):
                boot.settings_values(manifest(), credentials)

    def test_xml_empty_skipped_errors_and_forged_totals_fail(self):
        """XML 报告为空、有跳过/错误或总数被伪造时失败。"""
        path = self.root / 'results.xml'
        good = '<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase name="x"/></testsuite>'
        path.write_text(good)
        self.assertEqual(boot.check_report(path, 0), 0)
        with self.assertRaises(ToolError):
            boot.check_report(path, 1)
        for bad in ('<testsuites/>', '<testsuite/>', good.replace('tests="1"', 'tests="2"'),
                    good.replace('skipped="0"', 'skipped="1"'),
                    good.replace('<testcase name="x"/>', '<testcase><skipped/></testcase>'),
                    good.replace('errors="0"', 'errors="1"'),
                    '<!DOCTYPE x>' + good, 'X' * (boot.MAX_XML + 1)):
            path.write_text(bad)
            with self.assertRaises(ToolError):
                boot.check_report(path, 0)

    def test_private_launch_environment_wait_and_report(self):
        """私有启动：清空环境、独立进程组、等待并校验报告。"""
        process = Mock(pid=12345, returncode=0)

        def communicate(raw, timeout):
            request = json.loads(raw)
            self.assertEqual(request['parent_pid'], os.getpid())
            self.assertEqual(request['credentials']['password'], 'p:@/word')
            Path(request['report']).write_text(
                '<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase/></testsuite>')

        process.communicate.side_effect = communicate
        verifier = Mock(return_value=self.credentials)
        with patch.object(boot.subprocess, 'Popen', return_value=process) as launch, \
                patch.object(boot.os, 'killpg', side_effect=ProcessLookupError):
            self.assertEqual(boot.run_python_tests(self.runtime, ['tests/test_paper_api.py'],
                                                   verify_resources=verifier, interpreter=PYTHON,
                                                   work_root=self.root), 0)
        process.wait.assert_called_once()
        self.assertEqual(launch.call_args.kwargs['env'], {})
        self.assertTrue(launch.call_args.kwargs['start_new_session'])
        self.assertNotIn('p:@/word', repr(launch.call_args))
        self.assertEqual(list(self.root.iterdir()), [self.runtime])

    def test_timeout_reaps_child(self):
        """超时后必须回收子进程。"""
        process = Mock(pid=12345, returncode=-9)
        process.communicate.side_effect = subprocess.TimeoutExpired('private', 1)
        with patch.object(boot.subprocess, 'Popen', return_value=process), \
                patch.object(boot.os, 'killpg', side_effect=ProcessLookupError):
            with self.assertRaises(ToolError):
                boot.run_python_tests(self.runtime, ['tests/test_paper_api.py'],
                                      verify_resources=lambda _: self.credentials,
                                      interpreter=PYTHON, work_root=self.root, timeout=1)
        process.wait.assert_called_once()

    def test_real_child_group_is_reaped(self):
        """真实的子进程组会被整体终止回收。"""
        process = subprocess.Popen([str(PYTHON), '-I', '-B', '-c', 'import time; time.sleep(30)'],
                                   env={}, start_new_session=True)
        try:
            boot._stop_group(process)
            self.assertIsNotNone(process.returncode)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()

    def test_cli_rejects_manifest_and_duplicate_grants(self):
        """CLI 拒绝 --manifest 与重复 JSON 键。"""
        for args, raw in ((['--manifest', 'SECRET'], '{}'),
                          (['--worker'], '{"parent_pid":1,"parent_pid":1}')):
            result = subprocess.run([str(PYTHON), '-I', '-B', str(BACKEND / 'tests/isolated_bootstrap.py'),
                                     *args], input=raw, text=True, capture_output=True,
                                    cwd=self.root, env={}, timeout=10)
            self.assertEqual((result.returncode, result.stdout, result.stderr),
                             (2, '', 'TEST_BOOTSTRAP_REFUSED\n'))

    def test_real_pytest_future_boundary_excludes_parent_conftest(self):
        # Synthetic fixtures exercise pytest semantics, not backend business tests.
        """真实 pytest 的 confcutdir 边界不加载父级 conftest。"""
        tests = self.root / 'tests'
        integration = tests / 'integration'
        integration.mkdir(parents=True)
        (tests / 'conftest.py').write_text('raise RuntimeError("PARENT_MUST_NOT_LOAD")')
        (integration / 'test_probe.py').write_text('def test_probe():\n    assert True\n')
        config = self.root / 'pytest.ini'
        config.write_text('[pytest]\n')
        with patch.object(boot, 'BACKEND', self.root):
            boundary = boot.conftest_boundary('integration')
        report = self.root / 'results.xml'
        result = subprocess.run([str(PYTHON), '-I', '-B', '-m', 'pytest', '-c', str(config),
                                 '--confcutdir', str(boundary), '-p', 'no:cacheprovider',
                                 '--junitxml', str(report), str(integration / 'test_probe.py')],
                                env={'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1'}, cwd=self.root,
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(boot.check_report(report, result.returncode), 0)
        # Counterexample: ordinary boundary MUST load the parent conftest.
        result = subprocess.run([str(PYTHON), '-I', '-B', '-m', 'pytest', '-c', str(config),
                                 '--confcutdir', str(tests), '-p', 'no:cacheprovider',
                                 str(integration / 'test_probe.py')],
                                env={'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1'}, cwd=self.root,
                                capture_output=True, text=True, timeout=20)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('PARENT_MUST_NOT_LOAD', result.stderr)

    def test_auth_and_paper_selection_restored_after_native_tests_split(self):
        """拆分原生测试后，鉴权与论文选择仍能恢复。"""
        args = ['tests/test_api_auth.py', 'tests/test_paper_api.py', '-q']
        selected = boot.pytest_arguments(args, self.root / 'results.xml')
        self.assertEqual(selected[-3:], args)
        with self.assertRaises(ToolError):
            boot.pytest_arguments(['tests/unit/test_native_settings.py'], self.root / 'r.xml')

    def test_duplicate_json_and_report_symlink_fail_closed(self):
        """重复 JSON 键与报告符号链接都 fail closed。"""
        with self.assertRaises(ToolError):
            boot._pairs([('manifest', {}), ('manifest', {})])
        target = self.root / 'private-fixture'
        target.write_text('not xml')
        link = self.root / 'report.xml'
        link.symlink_to(target)
        with self.assertRaises(ToolError):
            boot.check_report(link, 0)


if __name__ == '__main__':
    unittest.main()
