"""不启动容器或数据库，只核实 cgroup 诊断的有界读与判定。"""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest

from tools.migration_parity.test_java_worker import _memory_events, _report_memory_events


class WorkerMemoryDiagnosticsTest(unittest.TestCase):
    def test_missing_file_is_not_an_oom_claim(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual({}, _memory_events(Path(directory) / 'missing'))

    def test_reads_only_nonnegative_oom_counters(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'events'
            path.write_text('low 10\nhigh 20\nmax 2\noom 3\noom_kill 1\noom_group_kill 0\n')
            self.assertEqual({'oom': 3, 'oom_kill': 1, 'oom_group_kill': 0}, _memory_events(path))
            for value in ('oom -1\n', 'oom not-a-number\n', 'broken-line\n', 'x' * 8193):
                path.write_text(value)
                self.assertEqual({}, _memory_events(path))

    def test_old_counter_without_increment_is_not_a_new_oom(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'events'
            path.write_text('oom 4\noom_kill 1\n')
            output = io.StringIO()
            with contextlib.redirect_stderr(output):
                _report_memory_events({'oom': 4, 'oom_kill': 1}, failed=True, path=path)
            self.assertIn('JAVA_IT_CGROUP_MEMORY ', output.getvalue())
            self.assertNotIn('JAVA_IT_CGROUP_OOM ', output.getvalue())

    def test_increment_is_reported_before_container_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'events'
            path.write_text('oom 5\noom_kill 2\n')
            output = io.StringIO()
            with contextlib.redirect_stderr(output):
                _report_memory_events({'oom': 4, 'oom_kill': 1}, path=path)
            self.assertIn('JAVA_IT_CGROUP_OOM ', output.getvalue())
            self.assertIn('"delta": {"oom": 1, "oom_kill": 1}', output.getvalue())

    def test_counter_reset_is_not_a_new_oom(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'events'
            path.write_text('oom 0\noom_kill 0\n')
            output = io.StringIO()
            with contextlib.redirect_stderr(output):
                _report_memory_events({'oom': 4, 'oom_kill': 1}, failed=True, path=path)
            self.assertNotIn('JAVA_IT_CGROUP_OOM ', output.getvalue())
