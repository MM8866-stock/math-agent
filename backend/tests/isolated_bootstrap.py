"""S1-02b synchronous Python worker seam; no real resource adapter is installed.

Adapter API: run_python_tests(runtime, args, verify_resources=..., interpreter=...,
work_root=...). The mandatory callback runs under the runtime lease and returns
Credentials only AFTER fresh inspect/DB/schema/Redis/storage and credential-file
hash checks AND verifying this process's isolated execution namespace, backend
interpreter/locked dependencies and work_root ownership. A locally valid manifest
is NOT that proof. Never install a callback that merely returns credentials.

The worker command is private: <verified-python> -I -B -c <fixed bootstrap code>,
with one bounded JSON grant over stdin PIPE, no secrets in argv/env/logs. It is
not an authenticated service or a boundary against the same OS uid/arbitrary
Python code. There is intentionally no --manifest/DSN/public execution CLI.
All tests must keep descendants in their process group; escaped daemons require
adapter/container lifecycle enforcement, not this bootstrap's local process wait.
"""
import copy
from dataclasses import dataclass
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / 'backend'
# -I worker starts without the repository on sys.path; only fixed code roots.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools.migration_parity.model import ToolError  # noqa: E402
from tools.migration_parity.test_env_policy import checked_args, validate_manifest  # noqa: E402
from tools.migration_parity.test_environment import run_checked  # noqa: E402

MAX_GRANT = 65536
MAX_XML = 4 * 1024 * 1024
# No integration file is delivered/registered. Future registration must also
# extend core policy and the configuration slot; never infer from a glob.
INTEGRATION_TESTS = frozenset()


@dataclass(frozen=True, repr=False)
class Credentials:
    """隔离测试库的凭据：运行 ID、数据库账号密码与 JWT 密钥。"""
    run_id: str
    username: str
    password: str
    jwt_secret: str


def _require(value):
    if not value:
        raise ToolError('TEST_BOOTSTRAP_POLICY')


def settings_values(manifest, credentials):
    """校验 manifest 与凭据一致，并据此生成子进程使用的环境变量字典。"""
    validate_manifest(manifest)
    _require(type(credentials) is Credentials)
    _require(credentials.run_id == manifest['run_id'])
    _require(credentials.username in manifest['databases']['allowed_users'])
    for secret in (credentials.password, credentials.jwt_secret):
        _require(type(secret) is str and 1 <= len(secret) <= 4096 and
                 not any(ord(c) < 32 for c in secret))
    _require(len(credentials.jwt_secret.encode()) >= 32)
    db = manifest['databases']
    authority = (f'{quote(credentials.username, safe="")}:{quote(credentials.password, safe="")}@'
                 f'{db["host"]}:{db["port"]}/{db["base"]}')
    redis = manifest['redis']
    redis_url = f'redis://{redis["resource_id"]}:6379/{redis["db"]}'
    return dict(POSTGRES_USER=credentials.username, POSTGRES_PASSWORD=credentials.password,
                POSTGRES_DB=db['base'], DATABASE_URL_ASYNC='postgresql+asyncpg://' + authority,
                DATABASE_URL_SYNC='postgresql+psycopg2://' + authority,
                REDIS_URL=redis_url, STORAGE_ROOT=manifest['storage']['root'],
                JWT_SECRET=credentials.jwt_secret, AUTH_BYPASS_FOR_TEST='0', ENV='test',
                MODEL_HUB_SPLIT_REDIS_URL=redis_url,
                MODEL_HUB_SPLIT_REDIS_PREFIX=redis['prefix'])


def conftest_boundary(group):
    """Fixed future boundaries; this does not register/authorize integration files."""
    directories = {'ordinary': 'tests', 'integration': 'tests/integration',
                   'rpc-integration': 'tests/rpc/integration'}
    _require(group in directories)
    return BACKEND / directories[group]


def pytest_arguments(args, report):
    """在注册参数上做安全检查后，拼装隔离运行所需的 pytest 命令行参数。"""
    checked_args('python-test', args)
    # Current registered files are ordinary tests: load exactly their parent
    # conftest, whose base questionbank derives questionbank_test (never java).
    # Integration is deliberately closed until its files/slot are delivered.
    return ['-c', str(BACKEND / 'pytest.ini'), '--rootdir', str(BACKEND),
            '--confcutdir', str(conftest_boundary('ordinary')), '-p', 'pytest_asyncio.plugin',
            '-p', 'no:cacheprovider', '--junitxml', str(report), *args]


def check_report(path, returncode):
    """Validate both XML counters and actual testcase nodes; do not trust totals alone."""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(handle, 'rb') as stream:
            info = os.fstat(stream.fileno())
            _require(stat.S_ISREG(info.st_mode) and info.st_size <= MAX_XML)
            raw = stream.read(MAX_XML + 1)
        _require(len(raw) <= MAX_XML and b'<!DOCTYPE' not in raw and b'<!ENTITY' not in raw)
        root = ET.fromstring(raw)
        suites = [root] if root.tag == 'testsuite' else list(root)
        _require(root.tag in ('testsuite', 'testsuites') and bool(suites))
        total = 0
        for suite in suites:
            _require(suite.tag == 'testsuite')
            counts = {key: int(suite.attrib[key]) for key in ('tests', 'failures', 'errors', 'skipped')}
            cases = suite.findall('testcase')
            _require(counts['tests'] == len(cases) and len(cases) > 0)
            _require(all(counts[key] == 0 for key in ('failures', 'errors', 'skipped')))
            _require(not any(case.find(tag) is not None for case in cases
                             for tag in ('skipped', 'error', 'failure')))
            total += len(cases)
        _require(total > 0 and type(returncode) is int and returncode == 0)
        return 0
    except (OSError, ValueError, KeyError, ET.ParseError):
        raise ToolError('TEST_BOOTSTRAP_REPORT') from None


def _stop_group(process):
    # Reap our child and reject success while any same-group descendant remains.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()
    deadline = time.monotonic() + 2
    while True:
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            return
        if time.monotonic() >= deadline:
            raise ToolError('TEST_BOOTSTRAP_CHILDREN')
        time.sleep(0.02)


def _execute(manifest, args, credentials, interpreter, work_root, timeout):
    settings_values(manifest, credentials)
    _require(Path(interpreter).is_absolute() and Path(interpreter).is_file())
    work_root = Path(work_root)
    _require(work_root.is_absolute() and work_root.is_dir() and
             not any(p.is_symlink() for p in (work_root, *work_root.parents)))
    _require(work_root.stat().st_uid == os.getuid() and
             stat.S_IMODE(work_root.stat().st_mode) == 0o700)
    _require(type(timeout) in (int, float) and 0 < timeout <= 3600)
    with tempfile.TemporaryDirectory(prefix='pytest-worker-', dir=work_root) as directory:
        report = Path(directory) / 'results.xml'
        request = dict(parent_pid=os.getpid(), manifest=manifest, args=list(args),
                       credentials=credentials.__dict__, report=str(report))
        raw = json.dumps(request).encode()
        _require(len(raw) <= MAX_GRANT)
        process = subprocess.Popen(
            [str(interpreter), '-I', '-B', '-c',
             f'import sys; sys.path.insert(0, {str(ROOT)!r}); '
             'from backend.tests.isolated_bootstrap import _pipe_worker; '
             'raise SystemExit(_pipe_worker())'],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            cwd=BACKEND, env={}, start_new_session=True,
        )
        try:
            process.communicate(raw, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ToolError('TEST_BOOTSTRAP_TIMEOUT') from None
        finally:
            _stop_group(process)
        return check_report(report, process.returncode)


def run_python_tests(runtime, args, *, verify_resources=None, interpreter=None,
                     work_root=None, timeout=300):
    """Mandatory verifier(manifest)->Credentials; never selected by the public runner.

    Fresh verification and worker execution share core's runtime directory lease.
    interpreter/work_root must be explicitly approved by the verifier's adapter;
    there is no sys.executable/host-temp/credential default.
    """
    if verify_resources is None or interpreter is None or work_root is None:
        raise ToolError('TEST_BOOTSTRAP_ADAPTER')
    pytest_arguments(args, Path(work_root) / 'results.xml')

    def execute(runner, selected, manifest):
        credentials = verify_resources(copy.deepcopy(manifest))
        return _execute(manifest, selected, credentials, interpreter, work_root, timeout)

    return run_checked(runtime, 'python-test', args, verifier=lambda manifest: None,
                       executor=execute)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


def _worker(request):
    _require(type(request) is dict and set(request) ==
             {'parent_pid', 'manifest', 'args', 'credentials', 'report'})
    _require(type(request['parent_pid']) is int and request['parent_pid'] == os.getppid())
    _require('app.config' not in sys.modules and 'pytest' not in sys.modules)
    credentials = request['credentials']
    _require(type(credentials) is dict and set(credentials) ==
             {'run_id', 'username', 'password', 'jwt_secret'})
    values = settings_values(request['manifest'], Credentials(**credentials))
    report = Path(request['report'])
    _require(report.is_absolute() and not report.exists() and not report.is_symlink())
    _require(report.name == 'results.xml' and report.parent.is_dir() and
             not any(p.is_symlink() for p in report.parents) and
             report.parent.stat().st_uid == os.getuid() and
             stat.S_IMODE(report.parent.stat().st_mode) == 0o700)
    arguments = pytest_arguments(request['args'], report)
    os.environ.clear()
    os.umask(0o077)
    os.environ.update(values)
    os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] = '1'
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    os.environ['HOME'] = str(report.parent)
    os.environ['TMPDIR'] = str(report.parent)
    tempfile.tempdir = None
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(BACKEND))
    os.chdir(BACKEND)
    from app._isolated_settings import arm
    arm(values)
    # First config import is now protected even if pytest/plugins import it.
    import pytest
    result = int(pytest.main(arguments))
    return check_report(report, result)


def _pipe_worker():
    try:
        # A public invocation cannot provide a manifest filename or environment
        # switch. Only the trusted parent's private pipe protocol is supported.
        _require(sys.argv == ['-c'] and sys.flags.isolated and
                 stat.S_ISFIFO(os.fstat(0).st_mode))
        raw = sys.stdin.buffer.read(MAX_GRANT + 1)
        _require(len(raw) <= MAX_GRANT)
        return _worker(json.loads(raw, object_pairs_hook=_pairs))
    except Exception:
        print('TEST_BOOTSTRAP_REFUSED', file=sys.stderr)
        return 2


if __name__ == '__main__':
    # The public module/file entry deliberately cannot execute a supplied grant.
    print('TEST_BOOTSTRAP_REFUSED', file=sys.stderr)
    raise SystemExit(2)
