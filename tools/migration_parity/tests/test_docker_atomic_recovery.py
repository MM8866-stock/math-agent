"""Real process exit after fsync, before rename: committed state stays authoritative."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.migration_parity import test_docker_environment as adapter
from tools.migration_parity import test_docker_state as state
from tools.migration_parity.model import ToolError
from tools.migration_parity.test_env_io import directory, lease
from tools.migration_parity.tests.test_docker_safety import fixture

CRASH_WRITE = '''
import os, sys
from unittest.mock import patch
from tools.migration_parity import test_docker_state as state
from tools.migration_parity.test_env_io import directory, lease
with directory(sys.argv[1]) as fd, lease(fd):
    with patch.object(state.os, 'rename', side_effect=lambda *a, **k: os._exit(73)):
        state.write(fd, sys.argv[2], {'uncommitted': True})
'''


def crash_write(runtime, name):
    """在子进程内写 .pending 后立刻 _exit(73)，模拟 fsync 之后、rename 之前的崩溃。"""
    result = subprocess.run([sys.executable, '-S', '-B', '-c', CRASH_WRITE, str(runtime), name],
                            capture_output=True, timeout=15)
    if result.returncode != 73:
        raise AssertionError(f'crash exit={result.returncode}')


class AtomicRecoveryTests(unittest.TestCase):
    """真实崩溃后 pending 与已提交状态关系的回归。"""
    def test_real_crash_pending_discarded_before_fencing_committed_active(self):
        """恢复时先丢弃 pending，再围栏并清除 active，且不采纳未提交内容。"""
        for name in (state.STATE, state.CREDENTIALS):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                value, credentials = fixture()
                value['active'] = 'c' * 32
                with directory(tmp) as fd:
                    state.write(fd, state.STATE, value)
                    state.write(fd, state.CREDENTIALS, credentials)
                crash_write(tmp, name)
                self.assertTrue(Path(tmp, name + '.pending').exists())
                def fence(docker, saved):
                    self.assertEqual(saved['active'], value['active'])
                    with directory(tmp) as fd:
                        self.assertEqual(state.read(fd, state.STATE), value)
                        self.assertEqual(state.read(fd, state.CREDENTIALS), credentials)
                with patch.object(state, 'runtime_path', return_value=tmp), \
                     patch.object(adapter, 'Docker'), patch.object(adapter, '_quiesce', side_effect=fence) as stop:
                    self.assertTrue(adapter.recover(tmp)['recovered'])
                    stop.assert_called_once()
                with directory(tmp) as fd:
                    self.assertIsNone(state.read(fd, state.STATE)['active'])
                self.assertFalse(Path(tmp, name + '.pending').exists())

    def test_real_crash_pending_allows_destroy(self):
        """残留 pending 不阻塞销毁流程。"""
        with tempfile.TemporaryDirectory() as tmp:
            value, credentials = fixture()
            with directory(tmp) as fd:
                state.write(fd, state.STATE, value)
                state.write(fd, state.CREDENTIALS, credentials)
            crash_write(tmp, state.STATE)
            with patch.object(state, 'runtime_path', return_value=tmp), \
                 patch.object(adapter, 'Docker'), patch.object(adapter, '_quiesce'), \
                 patch.object(adapter, '_java_worker'), \
                 patch.object(adapter, '_worker'), patch.object(state, 'assert_inspect'):
                self.assertEqual(adapter.destroy(tmp)['phase'], 'destroyed')

    def test_pending_wrong_type_permissions_links_size_and_owner_refused(self):
        """pending 的类型、权限、链接、大小与属主异常时一律拒绝清理。"""
        for kind in ('symlink', 'hardlink', 'directory', 'fifo', 'mode', 'oversize', 'owner', 'unknown'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
                state.write(fd, state.STATE, {'committed': True})
                pending = Path(tmp, state.STATE + '.pending')
                if kind == 'symlink':
                    pending.symlink_to(state.STATE)
                elif kind == 'hardlink':
                    os.link(Path(tmp, state.STATE), pending)
                elif kind == 'directory':
                    pending.mkdir(mode=0o700)
                elif kind == 'fifo':
                    os.mkfifo(pending, 0o600)
                else:
                    pending.write_bytes(b'x' * (65537 if kind == 'oversize' else 1))
                    pending.chmod(0o644 if kind == 'mode' else 0o600)
                if kind == 'unknown':
                    Path(tmp, 'unknown.pending').touch()
                with lease(fd), patch.object(state.os, 'getuid', return_value=(os.getuid() + 1 if kind == 'owner' else os.getuid())):
                    with self.assertRaises(ToolError):
                        state.discard_pending_writes(fd)
                self.assertTrue(pending.exists() or pending.is_symlink())

    def test_partial_pending_is_discarded_not_parsed_or_promoted(self):
        """残缺 pending 只被丢弃，不解析也不提升为已提交状态。"""
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd, lease(fd):
            state.write(fd, state.STATE, {'committed': True})
            pending = Path(tmp, state.STATE + '.pending')
            pending.write_bytes(b'{"unfinished":')
            pending.chmod(0o600)
            state.discard_pending_writes(fd)
            self.assertEqual(state.read(fd, state.STATE), {'committed': True})

    def test_crash_recovery_failed_fence_keeps_active(self):
        """围栏失败时保留 active，不做部分恢复。"""
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
            value, credentials = fixture()
            value['active'] = 'd' * 32
            state.write(fd, state.STATE, value)
            state.write(fd, state.CREDENTIALS, credentials)
            crash_write(tmp, state.STATE)
            with patch.object(state, 'runtime_path', return_value=tmp), \
                 patch.object(adapter, 'Docker'), \
                 patch.object(adapter, '_quiesce', side_effect=ToolError('fence failed')):
                with self.assertRaises(ToolError):
                    adapter.recover(tmp)
            self.assertEqual(state.read(fd, state.STATE)['active'], value['active'])

    def test_lock_blocks_pending_cleanup_and_missing_commit_is_not_adopted(self):
        """持锁时拒绝清理 pending；缺少已提交状态时不采纳 pending。"""
        with tempfile.TemporaryDirectory() as tmp, directory(tmp) as fd:
            crash_write(tmp, state.STATE)
            with lease(fd), patch.object(state, 'runtime_path', return_value=tmp):
                with self.assertRaises(ToolError):
                    adapter.destroy(tmp)
                self.assertTrue(Path(tmp, state.STATE + '.pending').exists())
            with patch.object(state, 'runtime_path', return_value=tmp), patch.object(adapter, 'Docker') as docker:
                with self.assertRaises(ToolError):
                    adapter.destroy(tmp)
                docker.assert_not_called()
            self.assertFalse(Path(tmp, state.STATE).exists())
