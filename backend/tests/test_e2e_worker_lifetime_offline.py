"""Real local flock checks in disposable subprocesses; no worker or database startup."""
import os
from pathlib import Path
import unittest

from tests.offline_fork_runner import run_isolated_python

ROOT = Path(__file__).resolve().parents[2]
PRELUDE = r'''
import os
from pathlib import Path
import sys
import tempfile

def reject_network(event, args):
    if event in ('socket.connect', 'socket.bind', 'socket.getaddrinfo'):
        raise AssertionError('network prohibited in worker lifetime unit test')
sys.addaudithook(reject_network)
sys.path.insert(0, sys.argv[1])
from app.services.imports import worker_leases as leases

def expect_failure(call, types=(RuntimeError, OSError, SystemExit)):
    try:
        call()
    except types:
        return
    raise AssertionError('unsafe operation unexpectedly succeeded')

with tempfile.TemporaryDirectory(prefix='mathagent-worker-unit-') as temporary:
    root = Path(temporary).resolve()
    assert root.parent == Path(tempfile.gettempdir()).resolve()
    assert root.name.startswith('mathagent-worker-unit-')
    directory = root / 'leases'
    alive = [True]
    def validate():
        if not alive[0]:
            raise RuntimeError('test grant expired')
        return directory
    leases.arm_isolated_directory(directory, validate=validate)
'''


class WorkerLifetimeOfflineTests(unittest.TestCase):
    def run_case(self, body):
        program = PRELUDE + '\n'.join('    ' + line if line else '' for line in body.splitlines())
        result = run_isolated_python(
            program,
            cwd=str(ROOT / 'backend'),
            argv=[str(ROOT / 'backend')],
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1', ENV='testing'),
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_runtime_default_directory_and_real_lock_lifetime(self):
        self.run_case('''
leases.initialize_worker()
leases.require_isolated_worker_lifetime()
owner = leases.attempt_owner()
assert (directory / owner).is_file()
assert leases.dead_instances() == []
executor, fd = leases.register_ai_review_executor()
assert (directory / 'ai-review-executors' / executor).is_file()
assert leases.dead_ai_review_executors() == []
os.close(fd)
assert leases.dead_ai_review_executors() == [executor]
leases.initialize_worker()
assert leases.attempt_owner() == owner
expect_failure(lambda: leases.register_instance(root / 'outside'))
assert not (root / 'outside').exists()
expect_failure(lambda: leases.arm_isolated_directory(directory, validate=validate))
''')

    def test_revoked_grant_and_signal_failure_are_fatal(self):
        self.run_case('''
leases.initialize_worker()
alive[0] = False
expect_failure(leases.require_isolated_worker_lifetime, (RuntimeError,))
expect_failure(leases.initialize_worker, (SystemExit,))
expect_failure(leases.register_ai_review_executor, (RuntimeError,))
''')

    def test_reopened_same_inode_descriptor_cannot_replace_lifetime(self):
        self.run_case('''
leases.initialize_worker()
owner, fd, witness, identity = leases._isolated_lifetime
os.close(fd)
replacement = os.open(directory / owner, os.O_RDWR)
if replacement != fd:
    os.dup2(replacement, fd)
    os.close(replacement)
assert os.fstat(fd).st_ino == identity[1]
expect_failure(leases.require_isolated_worker_lifetime)
expect_failure(leases.initialize_worker, (SystemExit,))
assert os.fstat(witness).st_ino == identity[1]
''')

    def test_controlled_worker_disables_banner_without_allowing_platform_subprocesses(self):
        self.run_case('''
from types import SimpleNamespace
from unittest.mock import Mock, patch
from celery.apps.worker import Worker
from celery.bin.celery import celery as command
from celery import signals
sys.path.insert(0, str(Path(sys.argv[1]).parent / 'scripts'))
import e2e_backend as backend
grant = {'run_id': 'a' * 32, 'queue': 'e2e-unit-only'}
backend._PURPOSE = 'worker'
backend.require_backend_context = lambda: grant
observed = []
app = SimpleNamespace(Worker=Worker)
def capture(argv):
    observed.append(argv)
    with command.make_context('celery', list(argv), resilient_parsing=True) as context:
        worker = object.__new__(app.Worker)
        worker.app = SimpleNamespace(_config_source=None,
            conf=SimpleNamespace(maybe_warn_deprecated_settings=lambda: False))
        worker.pidfile = None
        worker.hostname = 'unit@localhost'
        worker.quiet = context.params['quiet']
        worker.purge = False
        worker._custom_logging = True
        worker.redirect_stdouts = False
        worker.emit_banner = Mock(side_effect=AssertionError('platform subprocess probe forbidden'))
        worker.set_process_status = Mock()
        worker.install_platform_tweaks = Mock()
        with patch.object(signals.celeryd_after_setup, 'send'):
            worker.on_start()
        worker.emit_banner.assert_not_called()
app.worker_main = capture
backend.run_worker(app, grant)
assert app.Worker is Worker
assert len(observed) == 1 and observed[0][:2] == ['--quiet', 'worker']
''')

    def test_ready_callback_emits_owned_marker_independent_of_trace_log_format(self):
        self.run_case('''
import io
import logging
from unittest.mock import Mock, patch
from celery import Celery, signals
from celery.utils.log import LoggingProxy
from celery.apps.worker import logger
from app.utils.tracing_logging import TraceFormatter
sys.path.insert(0, str(Path(sys.argv[1]).parent / 'scripts'))
import e2e_backend as backend
grant = {'run_id': 'a' * 32, 'queue': 'e2e-unit-only'}
backend._PURPOSE = 'worker'
backend.require_backend_context = lambda: grant
marker = 'e2e-' + grant['run_id'] + '@localhost ready.'
output, decorated = io.StringIO(), io.StringIO()
handler = logging.StreamHandler(decorated)
handler.setFormatter(TraceFormatter(logging.Formatter('%(message)s')))
app = Celery('isolated-marker-unit', set_as_current=False, broker='memory://', backend='cache+memory://')
redirected = logging.getLogger('celery.redirected')
def capture(argv):
    worker = object.__new__(app.Worker)
    worker.app = app
    worker.pidfile = None
    worker.hostname = 'e2e-' + grant['run_id'] + '@localhost'
    worker.quiet = True
    worker.purge = False
    worker._custom_logging = False
    worker.redirect_stdouts = True
    worker.redirect_stdouts_level = 'WARNING'
    worker.set_process_status = Mock()
    worker.install_platform_tweaks = Mock()
    with patch.object(signals.celeryd_after_setup, 'send'), patch.object(signals.worker_ready, 'send'):
        # Retain the PINNED real Worker.on_start -> app.log.redirect_stdouts
        # path, not a mock stream swap or an object-only ready callback.
        worker.on_start()
        assert isinstance(sys.stdout, LoggingProxy)
        worker.on_consumer_ready(object())
app.worker_main = capture
with (
    patch.object(sys, '__stdout__', output), patch.object(sys, 'stdout', output), patch.object(sys, 'stderr', output),
    patch.object(logger, 'handlers', [handler]), patch.object(logger, 'level', logging.INFO),
    patch.object(logger, 'propagate', False), patch.object(redirected, 'handlers', [handler]),
    patch.object(redirected, 'level', logging.WARNING), patch.object(redirected, 'propagate', False),
):
    backend.run_worker(app, grant)
assert marker + ' [trace=' in decorated.getvalue()
assert not decorated.getvalue().strip().endswith(marker)
assert output.getvalue() == marker + '\\n'
leases.require_isolated_worker_lifetime()
''')

    def test_changed_permissions_and_pid_are_rejected(self):
        self.run_case('''
leases.initialize_worker()
owner, fd, witness, identity = leases._isolated_lifetime
os.chmod(directory / owner, 0o644)
expect_failure(leases.require_isolated_worker_lifetime, (RuntimeError,))
os.chmod(directory / owner, 0o600)
leases.require_isolated_worker_lifetime()
os.ftruncate(fd, 0)
os.pwrite(fd, b'not-this-process', 0)
expect_failure(leases.require_isolated_worker_lifetime, (RuntimeError,))
expect_failure(leases.initialize_worker, (SystemExit,))
''')


if __name__ == '__main__':
    unittest.main()
