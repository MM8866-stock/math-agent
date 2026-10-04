"""Formal Java boundary tests: no Docker, application imports, or network."""
import copy
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools.migration_parity import test_environment as cli
from tools.migration_parity import test_docker_environment as adapter
from tools.migration_parity import test_docker_state as state
from tools.migration_parity import test_java_contract as java
from tools.migration_parity.test_java_reference import values
from tools.migration_parity.test_env_policy import validate_manifest, validate_identity
from tools.migration_parity.model import ToolError
from tools.migration_parity.tests.test_docker_safety import fixture


class JavaExecutionTests(unittest.TestCase):
    """Java 边界的正式单测：不碰 Docker、应用导入或网络。"""
    def test_cli_dispatches_exact_java_command(self):
        """CLI 把 java-test 命令原样派发给适配器。"""
        args = ['-Ppostgres-it', '-Dit.test=PaperMappingIT,RequestContractIT', 'verify']
        with patch.object(adapter, 'run', return_value={}) as run, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(['run', '--runtime', 'new', '--', 'java-test', *args]), 0)
        run.assert_called_once_with('new', 'java-test', args)

    def test_invalid_commands_never_dispatch(self):
        """未登记的命令与参数组合一律不派发。"""
        for args in (['rpc-test'], ['java-test', 'verify'],
                     ['java-test', '-Ppostgres-it', '-Dit.test=OtherIT', 'verify'],
                     ['java-test', '-Ppostgres-it', '-Dit.test=PaperMappingIT', 'verify', '-DskipTests']):
            with self.subTest(args=args), patch.object(adapter, 'run') as run, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(['run', '--runtime', 'new', '--', *args]), 2)
                run.assert_not_called()

    def test_reference_database_uses_the_lockable_application_account_only(self):
        """参考进程只使用可加锁的应用账号，不借用只读或迁移账号。"""
        value, credentials = fixture()
        configured = values(value['contract'], credentials['java_app'])
        self.assertEqual(configured['POSTGRES_DB'], 'questionbank_java_test')
        self.assertEqual(configured['POSTGRES_USER'], 'test_java_app')
        for key in ('DATABASE_URL_ASYNC', 'DATABASE_URL_SYNC'):
            self.assertTrue(configured[key].endswith('@pg:5432/questionbank_java_test'))
        # 参考进程代表生产 app 行为，不能借用 IT 的只读账号或迁移 owner。
        for wrong in ('java_read', 'java'):
            with self.subTest(account=wrong), self.assertRaises(ToolError):
                values(value['contract'], credentials[wrong])

    def test_closed_execution_and_real_target(self):
        """执行契约字段闭合，且两个账号必须精确绑定不可互换。"""
        value, _ = fixture()
        for field, replacement in [('origin', 'http://python:8000'), ('role', 'reference'),
                                   ('auth_bypass', True), ('jar_sha256', None)]:
            bad = copy.deepcopy(value)
            bad['contract']['targets'][0][field] = replacement
            with self.subTest(field=field), self.assertRaises(ToolError):
                state.validate(bad)
        # 应用账号与只读账号必须在 manifest 里各自精确绑定，缺项/互换都拒绝。
        for key, replacement in [('read_user', 'test_java'), ('application_user', 'test_java_read'),
                                 ('application_user', 'test_java')]:
            bad = copy.deepcopy(value['contract'])
            bad['execution'][key] = replacement
            with self.subTest(key=key, replacement=replacement), self.assertRaises(ToolError):
                validate_manifest(bad)
        missing = copy.deepcopy(value['contract'])
        del missing['execution']['application_user']
        with self.assertRaises(ToolError):
            validate_manifest(missing)

    def test_identity_wrong_build_role_jar_refused(self):
        """构建版本、JAR、角色或绕过开关不符即拒绝身份。"""
        expected = dict(language='java', build_sha='a' * 40, jar_sha256='b' * 64,
                        schema_head='head', role='candidate', auth_bypass=False)
        for field, replacement in [('build_sha', 'c' * 40), ('jar_sha256', 'c' * 64),
                                   ('role', 'reference'), ('auth_bypass', True)]:
            with self.subTest(field=field), self.assertRaises(ToolError):
                validate_identity(expected, dict(expected, **{field: replacement}))

    def test_artifact_reads_real_zip_bytes(self):
        """制品校验读真实 zip 字节，并拒绝符号链接。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, 'service.jar')
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('BOOT-INF/classes/isolated-build.properties', 'build_sha=' + 'a' * 40)
            first = java.artifact(path)
            with zipfile.ZipFile(path, 'a') as archive:
                archive.writestr('changed', 'bytes')
            self.assertNotEqual(first['jar_sha256'], java.artifact(path)['jar_sha256'])
            link = Path(tmp, 'link.jar')
            link.symlink_to(path)
            with self.assertRaises(ToolError):
                java.artifact(link)

    def test_reports_selected_classes_exact_counts_and_no_stale_xml(self):
        """报告必须类名与用例数精确、零失败，且没有多余 XML。"""
        with tempfile.TemporaryDirectory() as tmp:
            name, count = java.CLASSES['PaperMappingIT']
            path = Path(tmp, 'TEST-' + name + '.xml')
            valid = (f'<testsuite name="{name}" tests="{count}" failures="0" errors="0" skipped="0">'
                     f'<testcase name="case" classname="{name}"/></testsuite>')
            args = ['-Ppostgres-it', '-Dit.test=PaperMappingIT', 'verify']
            path.write_text(valid)
            self.assertEqual(java.reports(tmp, args, 0)[name]['tests'], 1)
            for malformed in (valid.replace('skipped="0"', 'skipped="1"'),
                              valid.replace('classname="' + name, 'classname="wrong'),
                              valid.replace('tests="1"', 'tests="0"'),
                              valid.replace('/></testsuite>', '><failure/></testcase></testsuite>')):
                path.write_text(malformed)
                with self.assertRaises(ToolError):
                    java.reports(tmp, args, 0)
            path.write_text(valid)
            with self.assertRaises(ToolError):
                java.reports(tmp, args, 1)
            Path(tmp, 'TEST-stale.xml').write_text(valid)
            with self.assertRaises(ToolError):
                java.reports(tmp, args, 0)

    def test_v3_journal_cleanup_only(self):
        """v3 日志只允许清理路径，不做升级或执行。"""
        value, _ = fixture()
        value['format_version'] = 3
        del value['java_artifact']
        del value['bindings']['java']
        contract = value['contract']
        contract['format_version'] = 2
        del contract['execution']
        contract['resources'] = [r for r in contract['resources'] if r['id'] != 'java']
        contract['databases']['allowed_users'] = ['test_python', 'test_java']
        contract['targets'] = [dict(language='python', image_digest=value['bindings']['python']['image'],
                                    jar_sha256=None, origin='http://python:8000', role='reference', auth_bypass=False)]
        state.validate(value, cleanup=True)
        with self.assertRaises(ToolError):
            state.validate(value)
        self.assertEqual(value['format_version'], 3)

    def test_jar_or_database_refusal_precedes_any_service_reference_or_maven(self):
        """JAR 或数据库不符时，在任何服务引用或 Maven 调用之前就拒绝。"""
        from tools.migration_parity.test_java_worker import execute
        value, credentials = fixture()
        request = dict(manifest=value['contract'], credentials=credentials['java_read'],
                       application_credentials=credentials['java_app'],
                       runner='java-test', args=['-Ppostgres-it', '-Dit.test=PaperMappingIT', 'verify'],
                       build_identity=value['build_identity'])
        for invalid_jar in (True, False):
            actual = dict(value['java_artifact'])
            if invalid_jar:
                actual['jar_sha256'] = 'f' * 64
            with self.subTest(invalid_jar=invalid_jar), \
                 patch.object(Path, 'is_file', return_value=True), \
                 patch('tools.migration_parity.test_docker_worker.verify_build', return_value={}), \
                 patch.object(java, 'artifact', return_value=actual), \
                 patch('tools.migration_parity.test_java_database.verify', side_effect=ToolError('TEST_ENV_POLICY')) as db, \
                 patch('subprocess.Popen') as service, patch('subprocess.run') as maven:
                with self.assertRaises(ToolError):
                    execute(request)
                service.assert_not_called()
                maven.assert_not_called()
                self.assertEqual(db.call_count, 0 if invalid_jar else 1)

    def test_java_worker_receives_split_accounts_and_never_owner_credentials(self):
        """Java worker 收到拆分后的两个账号，且从不携带 owner 凭据。"""
        value, credentials = fixture()
        credentials['java']['password'] = '0123456789ab' * 4
        credentials['python']['password'] = 'abcdef012345' * 4
        from unittest.mock import Mock
        import json
        docker = Mock()
        docker.call.return_value = '{}'
        adapter._java_worker(docker, value, credentials, 'preflight', [])
        command, raw = docker.call.call_args.args
        self.assertEqual(command[2], value['bindings']['java']['id'])
        request = json.loads(raw)
        # 只读账号用于 IT 验证/零写读回；应用账号只用于应用与参考进程。
        self.assertEqual(request['credentials'], credentials['java_read'])
        self.assertEqual(request['application_credentials'], credentials['java_app'])
        self.assertNotIn(credentials['java']['password'], raw.decode())
        self.assertNotIn(credentials['python']['password'], raw.decode())

    def test_interrupted_creation_can_recover_without_promotion(self):
        """创建中断后可以恢复，但不会把未完成状态提升为 ready。"""
        from tools.migration_parity.test_env_io import directory
        value, credentials = fixture()
        value['phase'] = 'creating'
        value['active'] = 'a' * 32
        value['contract'] = None
        for fails in (True, False):
            with self.subTest(fails=fails), tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
                state.write(fd, state.STATE, value)
                state.write(fd, state.CREDENTIALS, credentials)
                with patch.object(state, 'runtime_path', return_value=tmp), patch.object(adapter, 'Docker'), \
                     patch.object(adapter, '_quiesce', side_effect=ToolError('TEST_ENV_POLICY') if fails else None):
                    if fails:
                        with self.assertRaises(ToolError):
                            adapter.recover(tmp)
                    else:
                        self.assertTrue(adapter.recover(tmp)['recovered'])
                after = state.read(fd, state.STATE)
                self.assertEqual(after['phase'], 'creating')
                self.assertEqual(after['active'], value['active'] if fails else None)


class JavaLogScanTests(unittest.TestCase):
    """日志泄漏扫描只回报计数：命中凭据、JWT 前缀或 Bearer 头即判不干净。"""

    def _scan(self, contents, extra=None):
        from tools.migration_parity.test_java_worker import log_scan
        credentials = [{'jwt_secret': 'a' * 64, 'password': 'b' * 64}]
        if extra is not None:
            credentials.append(extra)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index, text in enumerate(contents):
                (root / f'log-{index}.log').write_text(text)
            return log_scan(root, credentials)

    def test_clean_logs_report_zero_hits(self):
        """干净日志报告零命中且 clean 为真。"""
        result = self._scan(['INFO started\n', 'no secrets here\n'])
        self.assertEqual(result, {'files': 2, 'clean': True,
                                  'hits': {'jwt_secret': 0, 'password': 0, 'jwt_token': 0, 'bearer_header': 0}})

    def test_each_needle_is_counted_and_never_echoed(self):
        """每种密钥特征各计一次，且命中内容绝不回显。"""
        for needle, key in (('a' * 64, 'jwt_secret'), ('b' * 64, 'password'),
                            ('eyJhbGciOi', 'jwt_token'), ('Bearer abc', 'bearer_header')):
            with self.subTest(key=key):
                result = self._scan([f'value {needle}\n'])
                self.assertEqual(result['hits'][key], 1)
                self.assertFalse(result['clean'])
                self.assertNotIn(needle, str(result))

    def test_both_read_and_application_secrets_are_scanned(self):
        # 应用账号口令现在真的会进入服务进程环境；只扫只读账号会漏掉它。
        """只读与应用两类口令都必须被扫描到。"""
        application = {'jwt_secret': 'c' * 64, 'password': 'd' * 64}
        result = self._scan([f'leak {application["password"]}\n'], extra=application)
        self.assertEqual(result['hits']['password'], 1)
        self.assertFalse(result['clean'])
        self.assertNotIn(application['password'], str(result))
        self.assertEqual(result['files'], 1)

    def test_non_log_files_and_oversized_logs_are_skipped(self):
        """非日志文件与超大日志被跳过。"""
        from tools.migration_parity.test_java_worker import log_scan
        credentials = [{'jwt_secret': 'a' * 64, 'password': 'b' * 64}]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'secret.txt').write_text('a' * 64)
            (root / 'big.log').write_bytes(b'x' * (8 * 1024 * 1024 + 1))
            result = log_scan(root, credentials)
        self.assertEqual(result['files'], 0)
        self.assertTrue(result['clean'])
