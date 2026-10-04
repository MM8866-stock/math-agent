"""隔离 runtime 的锁、控制文件与执行期身份；不调用 Docker。"""
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.migration_parity.model import ToolError
from tools.migration_parity.runtime import (active_process_alive, ensure_inactive, process_identity,
                                             read_active, read_control, remove_control, runtime_lock,
                                             write_control)


class RuntimeTests(unittest.TestCase):
    """隔离 runtime 的锁、控制文件与执行期身份回归。"""
    def test_lock_is_exclusive_and_symlink_refused(self):
        """锁互斥，且拒绝符号链接的锁文件与 runtime 目录。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with runtime_lock(root):
                with self.assertRaisesRegex(ToolError, "RUNTIME_BUSY"):
                    with runtime_lock(root):
                        pass
            lock = root / ".runtime.lock"
            self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)
            lock.unlink()
            lock.symlink_to(root / "absent")
            with self.assertRaises(ToolError):
                with runtime_lock(root):
                    pass
            self.assertFalse((root / "absent").exists())
            other = root / "real"
            other.mkdir()
            alias = root / "alias"
            alias.symlink_to(other, target_is_directory=True)
            with self.assertRaises(ToolError):
                with runtime_lock(alias):
                    pass

    def test_control_is_strict_private_and_non_overwriting_when_exclusive(self):
        """控制文件严格私有、exclusive 时不覆盖，并拒绝越界路径与符号链接。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_control(root, "current-prepare.json", {"prepare_id": "first"}, exclusive=True)
            path = root / "current-prepare.json"
            self.assertEqual(read_control(root, path.name), {"prepare_id": "first"})
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            with self.assertRaisesRegex(ToolError, "OUTPUT_EXISTS"):
                write_control(root, path.name, {"prepare_id": "second"}, exclusive=True)
            write_control(root, path.name, {"prepare_id": "second"})
            self.assertEqual(read_control(root, path.name), {"prepare_id": "second"})
            with self.assertRaises(ToolError):
                write_control(root, "../outside", {})
            with self.assertRaises(ToolError):
                read_control(root, "../outside")
            remove_control(root, path.name)
            remove_control(root, path.name)
            self.assertFalse(path.exists())
            path.symlink_to(root / "victim")
            with self.assertRaises(ToolError):
                write_control(root, path.name, {"prepare_id": "third"})
            with self.assertRaises(ToolError):
                remove_control(root, path.name)
            self.assertFalse((root / "victim").exists())

    def test_active_requires_start_identity_and_never_auto_recovers(self):
        """.active 标记需要进程启动身份，且不会自动恢复。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertIsNone(read_active(root))
            active = {"schema_version": 1, "prepare_id": "unit-run", "ticket_file": "unit-env.json",
                      "pid": os.getpid(), "start_id": "synthetic-start"}
            write_control(root, ".active", active, exclusive=True)
            self.assertEqual(read_active(root), active)
            with self.assertRaisesRegex(ToolError, "CASE_ACTIVE"):
                ensure_inactive(root)
            with patch("tools.migration_parity.runtime.process_identity", return_value="synthetic-start"):
                self.assertTrue(active_process_alive(active))
            with patch("tools.migration_parity.runtime.process_identity", return_value="replacement"):
                self.assertFalse(active_process_alive(active))
            with patch("tools.migration_parity.runtime.process_identity", return_value=None):
                self.assertFalse(active_process_alive(active))
            remove_control(root, ".active")
            self.assertIsNone(read_active(root))
            write_control(root, ".active", dict(active, pid=True))
            with self.assertRaises(ToolError):
                read_active(root)

    def test_process_identity_only_records_current_pid_start(self):
        """process_identity 只记录当前 PID 的启动时刻，无效 PID 抛错。"""
        actual = process_identity(os.getpid())
        self.assertIsInstance(actual, str)
        self.assertTrue(actual)
        with patch("tools.migration_parity.runtime.subprocess.run", return_value=subprocess.CompletedProcess(
                [], 1, "", "")):
            self.assertIsNone(process_identity(99999999))
        with self.assertRaises(ToolError):
            process_identity(True)


if __name__ == "__main__":
    unittest.main()
