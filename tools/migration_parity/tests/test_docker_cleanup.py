"""Cleanup authorization and crash-before-rename regressions; no real resources."""
import copy
from datetime import datetime, timedelta, timezone
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tools.migration_parity import test_docker_environment as adapter
from tools.migration_parity import test_docker_state as state
from tools.migration_parity.model import ToolError
from tools.migration_parity.test_env_io import directory
from tools.migration_parity.tests.test_docker_safety import fixture


def expired(value):
    """把夹具合同的创建与过期时间改成已过期。"""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    value['contract']['created_at'] = (now - timedelta(days=2)).isoformat()
    value['contract']['expires_at'] = (now - timedelta(days=1)).isoformat()
    return value


class CleanupTests(unittest.TestCase):
    """过期合同下清理与销毁路径的授权与读回回归。"""
    def test_worker_releases_readback_connection_before_next_stage(self):
        """事务正常或异常退出后都应物理关闭；不让预检连接占用独占测试槽。"""
        from tools.migration_parity.test_docker_worker import _readback_cursor

        for fail in (False, True):
            with self.subTest(fail=fail):
                conn = MagicMock()
                events = []
                conn.cursor.return_value.__exit__.side_effect = lambda *_: events.append('cursor')
                conn.__exit__.side_effect = lambda kind, *_: events.append(kind)
                conn.close.side_effect = lambda: events.append('closed')
                try:
                    with _readback_cursor(conn) as cursor:
                        self.assertIs(cursor, conn.cursor.return_value.__enter__.return_value)
                        conn.close.assert_not_called()
                        if fail:
                            raise ValueError('bad identity')
                except ValueError as exc:
                    self.assertTrue(fail)
                    self.assertEqual(str(exc), 'bad identity')
                else:
                    self.assertFalse(fail)
                self.assertEqual(events, ['cursor', ValueError if fail else None, 'closed'])

    def test_expired_ready_destroy_readbacks_without_renewal(self):
        """过期合同仍可销毁：只做 cleanup-preflight 读回，不续期也不跑执行。"""
        value, credentials = fixture()
        expired(value)
        original = copy.deepcopy(value['contract'])
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
            state.write(fd, state.STATE, value)
            state.write(fd, state.CREDENTIALS, credentials)
            with patch.object(state, 'runtime_path', return_value=tmp), \
                 patch.object(adapter, 'Docker') as docker, \
                 patch.object(adapter, '_worker', return_value={}) as worker, \
                 patch.object(adapter, '_java_worker', return_value={}) as java_worker, \
                 patch.object(adapter, '_quiesce') as fence, \
                 patch.object(state, 'assert_inspect'):
                with self.assertRaises(ToolError):
                    adapter.run(tmp, 'python-lint', ['ruff', 'check', 'app/'])
                docker.assert_not_called()
                result = adapter.destroy(tmp)
                self.assertEqual(result['phase'], 'destroyed')
                self.assertEqual([call.args[3:] for call in worker.call_args_list],
                                 [('cleanup-preflight', [], 'python'), ('cleanup-preflight', [], 'java')])
                self.assertEqual(java_worker.call_args.args[3:], ('cleanup-preflight', []))
                fence.assert_called_once()
                self.assertEqual(state.read(fd, state.STATE)['contract'], original)

    def test_cleanup_keeps_structural_time_and_identity_checks(self):
        """cleanup 模式仍校验时间与身份等结构字段。"""
        value, _ = fixture()
        expired(value)
        state.validate(value, cleanup=True)
        for key, bad in [('expires_at', None), ('expires_at', '2000-01-01T00:00:00Z'),
                         ('created_at', '2999-01-01T00:00:00Z'), ('head', 'b' * 40)]:
            changed = copy.deepcopy(value)
            changed['contract'][key] = bad
            with self.subTest(key=key), self.assertRaises(ToolError):
                state.validate(changed, cleanup=True)

    def test_cleanup_worker_has_no_settings_or_execution_grant(self):
        """cleanup-preflight 不装配后端配置，也不接受执行类参数。"""
        from tools.migration_parity.test_docker_worker import prepare_request
        value, credentials = fixture()
        expired(value)
        request = dict(manifest=value['contract'], credentials=credentials['python'],
                       slot='python', runner='cleanup-preflight', args=[], build_identity=value['build_identity'])
        with patch('backend.tests.isolated_bootstrap.settings_values', side_effect=AssertionError('must not arm')):
            self.assertIsNone(prepare_request(request))
        for change in ({'args': ['upgrade', 'head']}, {'runner': 'python-lint'},
                       {'cleanup': True}, {'slot': 'other'}):
            bad = dict(request, **change)
            with self.subTest(change=change), self.assertRaises(ToolError):
                prepare_request(bad)

    def test_expired_cleanup_rejects_bad_credentials_and_failed_readback(self):
        """凭据摘要不符或读回失败时拒绝销毁，并保留 ready 状态。"""
        for bad_hash in (True, False):
            with self.subTest(bad_hash=bad_hash), tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
                value, credentials = fixture()
                expired(value)
                if bad_hash:
                    value['contract']['credential_file_sha256'] = 'f' * 64
                state.write(fd, state.STATE, value)
                state.write(fd, state.CREDENTIALS, credentials)
                with patch.object(state, 'runtime_path', return_value=tmp), \
                     patch.object(adapter, 'Docker') as docker, \
                     patch.object(adapter, '_worker', side_effect=ToolError('bad identity')) as worker, \
                     patch.object(adapter, '_quiesce'):
                    with self.assertRaises(ToolError):
                        adapter.destroy(tmp)
                    docker.return_value.call.assert_not_called()
                    if bad_hash:
                        worker.assert_not_called()
                    self.assertEqual(state.read(fd, state.STATE)['phase'], 'ready')
