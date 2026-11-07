"""Real local flock checks in disposable subprocesses; no worker or database startup."""
import os
from pathlib import Path
import subprocess
import sys
import unittest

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
        result = subprocess.run(
            [sys.executable, '-c', program, str(ROOT / 'backend')],
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1', ENV='testing'),
            text=True, capture_output=True, timeout=30,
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
