"""Offline contracts for the controlled storage guard around real upload promotion.

The subject is the REAL ``e2e_backend._storage_guard`` plus the REAL production
``app.services.imports.files._promote_staging_file`` / cleanup entry points, run
against REAL files in a private 0700 scratch directory. Only the live controller
seam (``require_backend_context``) is replaced by a simulated live grant; that is
a test seam, not controller authority and not evidence that an owned browser E2E
run was authorized. No database, Redis, browser, container or network is used.

Every case runs the subject in an isolated child interpreter (``-I -B``) so a
leaked descriptor, a partial write or an exception cannot contaminate this
process. Each child reports filesystem metadata and audit observations as JSON
on stdout.

Out-of-band mutations (third link, destination/source replacement, directory
replacement) are performed with ``ctypes`` libc calls so they bypass the Python
audit hooks exactly like an unrelated process would; they simulate an external
actor, they are not the subject.
"""
from concurrent.futures import ThreadPoolExecutor
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


REPO = Path(__file__).resolve().parents[2]
RUN_ID = 'a' * 32
UUID = '50ffdef9-171c-4286-81d8-a99bb66601e4'
OTHER_UUID = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
STAGING = '.' + UUID + '.staging'
FINAL = UUID + '.pdf'
OTHER_STAGING = '.' + OTHER_UUID + '.staging'
OTHER_FINAL = OTHER_UUID + '.pdf'
OUTSIDE_ERROR = 'E2E_CONTROL: storage mutation is outside owned storage/tmp'
COMPONENT_ERROR = 'E2E_CONTROL: storage target has unowned symlink/hardlink components'


# The prelude arms the REAL isolated settings, imports the REAL guard and the
# REAL production upload helpers, and substitutes ONLY the live authorization
# seam. It also tracks every descriptor the child opens or closes.
PRELUDE = r'''
import ctypes
import io
import json
import os
import stat
import sys
import threading
from pathlib import Path

sys.path[:0] = [str(ROOT / 'backend'), str(ROOT / 'scripts')]
BASE = Path(os.path.realpath(os.environ['GUARD_TEST_ROOT']))
STORAGE = BASE / 'storage'
STORAGE.mkdir(mode=0o700, exist_ok=True)
RUN = BASE / 'run'
RUN.mkdir(mode=0o700, exist_ok=True)
(RUN / 'tmp').mkdir(mode=0o700, exist_ok=True)
RUN_ID = 'a' * 32
UUID = '50ffdef9-171c-4286-81d8-a99bb66601e4'
OTHER_UUID = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
STAGING = '.' + UUID + '.staging'
FINAL = UUID + '.pdf'
OTHER_STAGING = '.' + OTHER_UUID + '.staging'
OTHER_FINAL = OTHER_UUID + '.pdf'
UPLOADS = STORAGE / 'uploads'


def _deny(event, args):
    if event.startswith(('socket.', 'subprocess.', 'os.exec', 'os.spawn')):
        raise AssertionError('forbidden operation during storage guard test: ' + event)
    if event in ('os.system', 'os.fork', 'os.forkpty', 'os.posix_spawn'):
        raise AssertionError('forbidden operation during storage guard test: ' + event)


sys.addaudithook(_deny)

from app import _isolated_settings

VALUES = {
    'POSTGRES_USER': 'e2e_user',
    'POSTGRES_PASSWORD': 'unit-only-value',
    'POSTGRES_DB': 'questionbank',
    'DATABASE_URL_ASYNC': 'postgresql+asyncpg://e2e_user:unit-only-value@127.0.0.1:15432/questionbank',
    'DATABASE_URL_SYNC': 'postgresql+psycopg2://e2e_user:unit-only-value@127.0.0.1:15432/questionbank',
    'REDIS_URL': 'redis://default:unit-only-value@127.0.0.1:16379/15',
    'STORAGE_ROOT': str(STORAGE),
    'JWT_SECRET': 'unit-only-secret-not-for-any-application-session',
    'AUTH_BYPASS_FOR_TEST': '0',
    'ENV': 'test',
    'MODEL_HUB_SPLIT_REDIS_URL': 'redis://127.0.0.1:16379/15',
    'MODEL_HUB_SPLIT_REDIS_PREFIX': 'unit:source:',
}
_isolated_settings.arm(VALUES)

import e2e_backend as backend
from app.services.imports import files as prod

backend._PURPOSE = 'api'
GRANT = {
    'run_id': RUN_ID,
    'purpose': 'api',
    'storage': str(STORAGE),
    'fake_cases': 'import_pipeline',
    'metadata': False,
    'auth_bypass': '0',
    'lifecycle_phase': 'running',
    'root': str(RUN),
    'fake_port': 18080,
    'fake_url': 'http://127.0.0.1:18080/v1',
}
CALLS = []


def live():
    CALLS.append(True)
    return dict(GRANT)


backend.require_backend_context = live
backend.require_setup_context = live

REAL_OPEN = os.open
REAL_CLOSE = os.close
REAL_DUP = os.dup
OPEN_FDS = []
CLOSED = []


def tracked_open(path, flags, mode=0o777, *, dir_fd=None):
    fd = REAL_OPEN(path, flags, mode, dir_fd=dir_fd)
    OPEN_FDS.append(fd)
    return fd


def tracked_close(fd):
    REAL_CLOSE(fd)
    CLOSED.append(fd)
    if fd in OPEN_FDS:
        OPEN_FDS.remove(fd)


def tracked_dup(fd):
    new_fd = REAL_DUP(fd)
    OPEN_FDS.append(new_fd)
    return new_fd


os.open = tracked_open
os.close = tracked_close
os.dup = tracked_dup

LIBC = ctypes.CDLL(None, use_errno=True)


def external(operation, *paths):
    """Mutate the filesystem outside the Python audit hooks (external actor)."""
    function = getattr(LIBC, operation)
    result = function(*[os.fsencode(path) for path in paths])
    if result != 0:
        raise OSError(ctypes.get_errno(), 'external ' + operation + ' failed')


def make_staging(name=None, data=b'%PDF-1.7\n%%EOF\n'):
    name = STAGING if name is None else name
    fd = prod._open_staging_file(name)
    prod._write_chunk(fd, data)
    prod._sync_and_close(fd)
    return len(data)


def entry(path):
    info = os.lstat(path)
    value = {
        'mode': stat.S_IMODE(info.st_mode),
        'uid': info.st_uid,
        'nlink': info.st_nlink,
        'size': info.st_size,
        'ino': info.st_ino,
        'dev': info.st_dev,
        'symlink': stat.S_ISLNK(info.st_mode),
        'directory': stat.S_ISDIR(info.st_mode),
    }
    if stat.S_ISREG(info.st_mode):
        value['sha256'] = __import__('hashlib').sha256(Path(path).read_bytes()).hexdigest()
    return value


def snapshot(directory=None):
    directory = UPLOADS if directory is None else Path(directory)
    result = {}
    try:
        names = sorted(os.listdir(directory))
    except FileNotFoundError:
        return result
    for name in names:
        result[name] = entry(directory / name)
    return result


def promote(staging=None, final=None):
    staging = STAGING if staging is None else staging
    final = FINAL if final is None else final
    result = {}
    try:
        prod._promote_staging_file(staging, final)
    except BaseException as exc:
        result['error_type'] = type(exc).__name__
        result['error'] = str(exc)
    else:
        result['ok'] = True
    return result


def cleanup(staging=None, final=None):
    staging = STAGING if staging is None else staging
    final = FINAL if final is None else final
    result = {}
    try:
        prod._unlink_upload_names((staging, final))
    except BaseException as exc:
        result['cleanup_error_type'] = type(exc).__name__
        result['cleanup_error'] = str(exc)
    else:
        result['cleanup_ok'] = True
    return result


def inject_after_link(action):
    """Run an external mutation after the real link, before the staging unlink."""
    real_link = os.link

    def link(src, dst, *, src_dir_fd=None, dst_dir_fd=None, follow_symlinks=True):
        real_link(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd,
                  follow_symlinks=follow_symlinks)
        action()

    os.link = link


def inject_after_unlink(name, action):
    """Run an external mutation after the first unlink of ``name`` returns.

    ``_unlink_upload_names`` unlinks the staging name and the final name with two
    separate ``os.unlink`` calls. The wrapper fires between those two real
    syscalls, which is the window a same-UID actor can use to replace the final
    name after the staging name is already gone.
    """
    real_unlink = os.unlink
    fired = []

    def unlink(value, *, dir_fd=None):
        try:
            result = real_unlink(value, dir_fd=dir_fd)
        except FileNotFoundError:
            if not fired and os.fsdecode(value) == name:
                fired.append(True)
                action()
            raise
        if not fired and os.fsdecode(value) == name:
            fired.append(True)
            action()
        return result

    os.unlink = unlink


def report(result):
    result['files'] = snapshot()
    result['open_fds'] = list(OPEN_FDS)
    result['closed_count'] = len(CLOSED)
    result['live_calls'] = len(CALLS)
    print(json.dumps(result, sort_keys=True))
'''


_MAX_WORKERS = min(4, max(1, os.cpu_count() or 1))
_SINGLE_SPECS: dict[str, str] = {}
_MULTI_SPECS: dict[str, list[tuple[str, str]]] = {}
_CUSTOM_RUNNERS: dict[str, object] = {}
_PREFETCHED: dict[tuple, object] = {}


def _with_child(body: str):
    def decorator(method):
        _SINGLE_SPECS[method.__name__] = body
        return method
    return decorator


def _with_multi_children(specs: list[tuple[str, str]]):
    def decorator(method):
        _MULTI_SPECS[method.__name__] = list(specs)
        return method
    return decorator


def _with_custom_runner(runner):
    def decorator(method):
        _CUSTOM_RUNNERS[method.__name__] = runner
        return method
    return decorator


def _execute_child_process(body, *, prelude=PRELUDE, timeout=240, root=None):
    temporary = None
    if root is None:
        temporary = tempfile.TemporaryDirectory(prefix='mathagent-guard-offline-')
        root = Path(os.path.realpath(temporary.name))
        os.chmod(root, 0o700)
    else:
        root = Path(os.path.realpath(root))
    try:
        source = (
            'import pathlib\nROOT = pathlib.Path({!r})\n'.format(str(REPO))
            + prelude
            + textwrap.dedent(body)
        )
        env = {
            'PATH': os.defpath,
            'HOME': str(root),
            'TMPDIR': str(root),
            'LANG': 'en_US.UTF-8',
            'LC_ALL': 'en_US.UTF-8',
            'PYTHONDONTWRITEBYTECODE': '1',
            'GUARD_TEST_ROOT': str(root),
        }
        return subprocess.run(
            [sys.executable, '-I', '-B', '-c', source],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    finally:
        if temporary is not None:
            temporary.cleanup()


def _run_worker_read_pair():
    with tempfile.TemporaryDirectory(prefix='mathagent-worker-read-') as directory:
        root = Path(os.path.realpath(directory))
        os.chmod(root, 0o700)
        api_completed = _execute_child_process(r'''
backend._storage_guard(GRANT)
make_staging(data=b'%PDF-1.7\nWORKER READ\n%%EOF\n')
result = {'promote': promote()}
result['final'] = entry(UPLOADS / FINAL)
report(result)
''', root=root)
        if api_completed.returncode != 0:
            return api_completed, None
        worker_completed = _execute_child_process(r'''
WORKER = dict(GRANT, purpose='worker', run_id='c' * 32)
backend._PURPOSE = 'worker'
backend.require_backend_context = lambda: dict(WORKER)
backend.require_setup_context = lambda: dict(WORKER)
backend._storage_guard(WORKER)
from app.models.file import File
from app.services.imports.stages import prepare_pdf
file_rec = File(
    storage_key='uploads/' + FINAL,
    original_filename='original.pdf',
    mime_type='application/pdf',
    size_bytes=30,
    sha256='0' * 64,
    file_type='standard_pdf',
)
trace = []
real_mkdir = os.mkdir


def mkdir(value, mode=0o777, *, dir_fd=None):
    trace.append(['mkdir', os.fsdecode(value)])
    return real_mkdir(value, mode, dir_fd=dir_fd)


os.mkdir = mkdir
real_open = os.open


def open_(value, flags, mode=0o777, *, dir_fd=None):
    trace.append(['open', os.fsdecode(value), flags])
    return real_open(value, flags, mode, dir_fd=dir_fd)


os.open = open_
result = {}
try:
    fd = prepare_pdf._open_file_record(file_rec)
except BaseException as exc:
    result['error_type'] = type(exc).__name__
    result['error_code'] = getattr(exc, 'code', None)
    result['error'] = str(exc)
else:
    data = b''
    try:
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            data += chunk
    finally:
        os.close(fd)
    result['read_size'] = len(data)
    result['read_sha256'] = __import__('hashlib').sha256(data).hexdigest()
result['trace'] = trace
report(result)
''', root=root)
        return api_completed, worker_completed


if 'pytest' in sys.modules:
    import pytest as _pytest

    @_pytest.fixture(scope='module', autouse=True)
    def _prefetch_selected_guard_children(request):
        this_file = Path(__file__).resolve()
        selected = {
            item.originalname
            for item in request.session.items
            if Path(item.path).resolve() == this_file
        }
        if len(selected) > 1:
            tasks: list[tuple[tuple, object]] = []
            for name in sorted(selected):
                if name in _SINGLE_SPECS:
                    body = _SINGLE_SPECS[name]
                    tasks.append(((name,), lambda body=body: _execute_child_process(body)))
                elif name in _MULTI_SPECS:
                    for label, body in _MULTI_SPECS[name]:
                        tasks.append(((name, label), lambda body=body: _execute_child_process(body)))
                elif name in _CUSTOM_RUNNERS:
                    tasks.append(((name,), _CUSTOM_RUNNERS[name]))
            if tasks:
                with ThreadPoolExecutor(max_workers=min(len(tasks), _MAX_WORKERS)) as pool:
                    futures = [(key, pool.submit(runner)) for key, runner in tasks]
                    for key, future in futures:
                        try:
                            _PREFETCHED[key] = (future.result(), None)
                        except Exception as exc:
                            _PREFETCHED[key] = (None, exc)
        try:
            yield
        finally:
            _PREFETCHED.clear()


class StorageGuardOfflineTests(unittest.TestCase):
    def _parse_completed(self, completed):
        self.assertEqual(
            completed.returncode,
            0,
            'child failed:\nstdout={}\nstderr={}'.format(completed.stdout, completed.stderr),
        )
        try:
            return json.loads(completed.stdout)
        except json.JSONDecodeError:
            self.fail('child produced no JSON:\nstdout={}\nstderr={}'.format(
                completed.stdout, completed.stderr))

    def _run_child(self, body, *, prelude=PRELUDE, timeout=240, root=None):
        completed = _execute_child_process(body, prelude=prelude, timeout=timeout, root=root)
        return self._parse_completed(completed)

    def _pop_prefetched(self, key):
        entry = _PREFETCHED.pop(key, None)
        if entry is None:
            return None
        value, error = entry
        if error is not None:
            raise error
        return value

    def _get_child(self):
        name = self._testMethodName
        completed = self._pop_prefetched((name,))
        if completed is None:
            completed = _execute_child_process(_SINGLE_SPECS[name])
        return self._parse_completed(completed)

    def _get_multi_children(self):
        name = self._testMethodName
        specs = _MULTI_SPECS[name]
        missing = [(label, body) for label, body in specs if (name, label) not in _PREFETCHED]
        if len(missing) > 1:
            with ThreadPoolExecutor(max_workers=min(len(missing), _MAX_WORKERS)) as pool:
                futures = [
                    (label, pool.submit(_execute_child_process, body))
                    for label, body in missing
                ]
                for label, future in futures:
                    try:
                        _PREFETCHED[(name, label)] = (future.result(), None)
                    except Exception as exc:
                        _PREFETCHED[(name, label)] = (None, exc)
        results = []
        for label, body in specs:
            completed = self._pop_prefetched((name, label))
            if completed is None:
                completed = _execute_child_process(body)
            results.append((label, self._parse_completed(completed)))
        return results

    # -- shared assertions -------------------------------------------------

    def assert_fixed_error(self, summary, text=COMPONENT_ERROR):
        self.assertEqual(summary.get('error_type'), 'RuntimeError', summary)
        self.assertEqual(summary.get('error'), text, summary)
        self.assertEqual(summary.get('open_fds', []), [], 'descriptors leaked: {}'.format(summary))

    def assert_guard_error(self, summary):
        self.assertEqual(summary.get('error_type'), 'RuntimeError', summary)
        error = summary.get('error') or ''
        self.assertTrue(error.startswith('E2E_CONTROL: '), summary)
        self.assertNotIn('mathagent-guard-offline', error, 'scratch path leaked: {}'.format(error))
        self.assertNotIn(UUID, error, 'file name leaked: {}'.format(error))
        self.assertEqual(summary.get('open_fds', []), [], 'descriptors leaked: {}'.format(summary))

    def assert_private_file(self, entry_value):
        self.assertFalse(entry_value['symlink'], entry_value)
        self.assertFalse(entry_value['directory'], entry_value)
        self.assertEqual(entry_value['mode'], 0o600, entry_value)
        self.assertEqual(entry_value['uid'], os.getuid(), entry_value)

    def assert_not_published_pair(self, summary, staging_name, final_name):
        files = summary['files']
        self.assertIsNot(summary.get('ok'), True, summary)
        self.assertIn(staging_name, files,
                      'staging was removed: {}'.format(json.dumps(files)))
        if final_name in files:
            self.assertEqual(files[final_name]['ino'], files[staging_name]['ino'], summary)
            self.assertGreaterEqual(files[staging_name]['nlink'], 2, summary)
        self.assert_guard_error(summary)

    def assert_not_published(self, summary):
        self.assert_not_published_pair(summary, STAGING, FINAL)

    # -- red / green: real production promotion under the real guard ------

    @_with_child(r'''
make_staging()
STAGING_INO = os.lstat(UPLOADS / STAGING).st_ino
backend._storage_guard(GRANT)
result = promote()
result['staging_ino'] = STAGING_INO
report(result)
''')
    def test_real_promotion_succeeds_under_the_real_storage_guard(self):
        summary = self._get_child()
        self.assertIsNone(
            summary.get('error'),
            'real production promotion failed under the guard: error={!r} files={}'.format(
                summary.get('error'), json.dumps(summary['files'], sort_keys=True)),
        )
        files = summary['files']
        self.assertEqual(sorted(files), [FINAL], summary)
        self.assert_private_file(files[FINAL])
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertEqual(files[FINAL]['ino'], summary['staging_ino'], summary)
        self.assertEqual(files[FINAL]['sha256'],
                         __import__('hashlib').sha256(b'%PDF-1.7\n%%EOF\n').hexdigest())
        self.assertEqual(summary['open_fds'], [], 'descriptors leaked: {}'.format(summary))

    @_with_child(r'''
make_staging()
backend._storage_guard(GRANT)
result = promote()
if result.get('ok'):
    result.update(cleanup())
result['uploads_exists'] = UPLOADS.exists()
result['storage_exists'] = STORAGE.exists()
report(result)
''')
    def test_successful_promotion_is_followed_by_the_real_cleanup_entry(self):
        summary = self._get_child()
        self.assertTrue(summary.get('ok'), summary)
        self.assertTrue(summary.get('cleanup_ok'), summary)
        self.assertEqual(summary['files'], {}, summary)
        self.assertFalse(summary['uploads_exists'], summary)
        self.assertEqual(summary['open_fds'], [], summary)

    # -- red: final replaced between the two cleanup unlinks ----------------

    @_with_child(r'''
make_staging()
make_staging(name='replacement', data=b'REPLACED')
backend._storage_guard(GRANT)
inject_after_unlink(STAGING, lambda: external('rename', UPLOADS / 'replacement', UPLOADS / FINAL))
result = cleanup()
if 'cleanup_error' in result:
    result['error_type'] = result['cleanup_error_type']
    result['error'] = result['cleanup_error']
result['uploads_exists'] = UPLOADS.exists()
result['storage_exists'] = STORAGE.exists()
report(result)
''')
    def test_cleanup_between_its_two_unlinks_rejects_replaced_final(self):
        summary = self._get_child()
        self.assertIsNot(summary.get('cleanup_ok'), True, summary)
        self.assert_guard_error(summary)
        files = summary['files']
        self.assertEqual(sorted(files), [FINAL], json.dumps(files, sort_keys=True))
        self.assert_private_file(files[FINAL])
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertEqual(files[FINAL]['sha256'],
                         __import__('hashlib').sha256(b'REPLACED').hexdigest())
        self.assertTrue(summary['uploads_exists'], summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
make_staging()
backend._storage_guard(GRANT)
result = promote()
if result.get('ok'):
    make_staging(name='replacement', data=b'REPLACED')
    inject_after_unlink(STAGING, lambda: external('rename', UPLOADS / 'replacement', UPLOADS / FINAL))
    result.update(cleanup())
    if 'cleanup_error' in result:
        result['error_type'] = result['cleanup_error_type']
        result['error'] = result['cleanup_error']
result['uploads_exists'] = UPLOADS.exists()
result['storage_exists'] = STORAGE.exists()
report(result)
''')
    def test_cleanup_after_successful_promotion_rejects_replaced_final(self):
        summary = self._get_child()
        self.assertTrue(summary.get('ok'), summary)
        self.assertIsNot(summary.get('cleanup_ok'), True, summary)
        self.assert_guard_error(summary)
        files = summary['files']
        self.assertEqual(sorted(files), [FINAL], json.dumps(files, sort_keys=True))
        self.assert_private_file(files[FINAL])
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertEqual(files[FINAL]['sha256'],
                         __import__('hashlib').sha256(b'REPLACED').hexdigest())
        self.assertTrue(summary['uploads_exists'], summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
make_staging()
make_staging(name=FINAL, data=b'EXISTING')
EXISTING_INO = os.lstat(UPLOADS / FINAL).st_ino
backend._storage_guard(GRANT)
result = promote()
result['promote_error_type'] = result.pop('error_type', None)
result['promote_error'] = result.pop('error', None)
result['existing_ino'] = EXISTING_INO
result.update(cleanup())
if 'cleanup_error' in result:
    result['error_type'] = result['cleanup_error_type']
    result['error'] = result['cleanup_error']
result['uploads_exists'] = UPLOADS.exists()
result['storage_exists'] = STORAGE.exists()
report(result)
''')
    def test_cleanup_after_failed_promotion_preserves_an_existing_final(self):
        summary = self._get_child()
        self.assertIsNot(summary.get('ok'), True, summary)
        self.assertEqual(summary.get('promote_error_type'), 'FileExistsError', summary)
        promote_error = summary.get('promote_error') or ''
        self.assertTrue(promote_error.startswith('[Errno 17] E2E_CONTROL: '), summary)
        self.assertNotIn('mathagent-guard-offline', promote_error,
                         'scratch path leaked: {}'.format(promote_error))
        self.assertNotIn(UUID, promote_error, 'file name leaked: {}'.format(promote_error))
        self.assertIsNot(summary.get('cleanup_ok'), True, summary)
        self.assert_guard_error(summary)
        files = summary['files']
        self.assertEqual(sorted(files), [FINAL], json.dumps(files, sort_keys=True))
        self.assert_private_file(files[FINAL])
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertEqual(files[FINAL]['ino'], summary['existing_ino'], summary)
        self.assertEqual(files[FINAL]['sha256'],
                         __import__('hashlib').sha256(b'EXISTING').hexdigest())
        self.assertTrue(summary['uploads_exists'], summary)
        self.assertEqual(summary['open_fds'], [], summary)

    # -- red: builtin write-open parked across the transient pair -----------

    @_with_child(r'''
make_staging()
ORIGINAL = (UPLOADS / STAGING).read_bytes()
backend._storage_guard(GRANT)

PAUSED = threading.Event()
RELEASE = threading.Event()
A_DONE = threading.Event()
LINKED = threading.Event()
B_DONE = threading.Event()
STATE = {'pair_pending': False, 'blocked_before_link': False}
OUTCOME = {}

def stale_hook(event, args):
    if event != 'open' or PAUSED.is_set():
        return
    if not isinstance(args[2], int) or not (args[2] & os.O_TRUNC):
        return
    if os.fsdecode(args[0]) != str(UPLOADS / STAGING):
        return
    PAUSED.set()
    RELEASE.wait(10)

def stale_writer():
    try:
        with open(UPLOADS / STAGING, 'wb') as handle:
            handle.write(b'STALE')
        OUTCOME['a_ok'] = True
        OUTCOME['truncated_while_pair_pending'] = STATE['pair_pending']
    except BaseException as exc:
        OUTCOME['a_error_type'] = type(exc).__name__
        OUTCOME['a_error'] = str(exc)
    finally:
        A_DONE.set()

def after_link():
    STATE['pair_pending'] = True
    LINKED.set()
    RELEASE.set()
    A_DONE.wait(10)

def run_promote():
    try:
        OUTCOME.update(promote())
    finally:
        B_DONE.set()

sys.addaudithook(stale_hook)
threading.Thread(target=stale_writer, daemon=True).start()
A_DONE.wait(5)
inject_after_link(after_link)
threading.Thread(target=run_promote, daemon=True).start()
try:
    if not LINKED.wait(3):
        STATE['blocked_before_link'] = True
        LINKED.wait(10)
finally:
    RELEASE.set()
A_DONE.wait(10)
B_DONE.wait(20)
OUTCOME['link_seen'] = LINKED.is_set()
OUTCOME['blocked_before_link'] = STATE['blocked_before_link']
OUTCOME['a_paused'] = PAUSED.is_set()
OUTCOME['original_sha256'] = __import__('hashlib').sha256(ORIGINAL).hexdigest()
report(OUTCOME)
''')
    def test_stale_builtin_write_open_cannot_land_between_link_and_unlink(self):
        summary = self._get_child()
        self.assertFalse(summary.get('truncated_while_pair_pending'), summary)
        self.assertEqual(summary.get('a_error_type'), 'RuntimeError', summary)
        a_error = summary.get('a_error') or ''
        self.assertTrue(a_error.startswith('E2E_CONTROL: '), summary)
        self.assertNotIn('mathagent-guard-offline', a_error,
                         'scratch path leaked: {}'.format(a_error))
        self.assertNotIn(UUID, a_error, 'file name leaked: {}'.format(a_error))
        self.assertTrue(summary.get('ok'), summary)
        files = summary['files']
        self.assertEqual(sorted(files), [FINAL], json.dumps(files, sort_keys=True))
        self.assert_private_file(files[FINAL])
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertEqual(files[FINAL]['sha256'], summary['original_sha256'])
        self.assertEqual(summary['open_fds'], [], summary)

    # -- real seams around the install point --------------------------------

    @_with_child(r'''
backend._storage_guard(GRANT)
make_staging()
result = promote()
if result.get('ok'):
    result.update(cleanup())
result['uploads_exists'] = UPLOADS.exists()
result['storage_exists'] = STORAGE.exists()
report(result)
''')
    def test_fresh_creation_after_guard_install_promotes_and_cleans_up(self):
        summary = self._get_child()
        self.assertTrue(summary.get('ok'), summary)
        self.assertTrue(summary.get('cleanup_ok'), summary)
        self.assertEqual(summary['files'], {}, summary)
        self.assertFalse(summary['uploads_exists'], summary)
        self.assertFalse(summary['storage_exists'], summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
make_staging()
ORIGINAL = (UPLOADS / STAGING).read_bytes()
backend._storage_guard(GRANT)
result = {}
try:
    handle = io.open(UPLOADS / STAGING, 'wb')
except BaseException as exc:
    result['error_type'] = type(exc).__name__
    result['error'] = str(exc)
else:
    handle.write(b'STALE')
    handle.close()
    result['ok'] = True
result['sha256'] = __import__('hashlib').sha256((UPLOADS / STAGING).read_bytes()).hexdigest()
result['original_sha256'] = __import__('hashlib').sha256(ORIGINAL).hexdigest()
report(result)
''')
    def test_io_open_on_an_existing_uploads_file_is_denied(self):
        summary = self._get_child()
        self.assertIsNot(summary.get('ok'), True, summary)
        self.assertEqual(summary.get('error_type'), 'RuntimeError', summary)
        error = summary.get('error') or ''
        self.assertTrue(error.startswith('E2E_CONTROL: '), summary)
        self.assertNotIn('mathagent-guard-offline', error, 'scratch path leaked: {}'.format(error))
        self.assertNotIn(UUID, error, 'file name leaked: {}'.format(error))
        self.assertEqual(summary['sha256'], summary['original_sha256'], summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
make_staging()
ORIGINAL = (UPLOADS / STAGING).read_bytes()
SAVED_OS_OPEN = os.open
SAVED_IO_OPEN = io.open
backend._storage_guard(GRANT)
RESULT = {}

def attempt(label, action):
    try:
        handle = action()
    except BaseException as exc:
        RESULT[label + '_error_type'] = type(exc).__name__
        RESULT[label + '_error'] = str(exc)
    else:
        if isinstance(handle, int):
            os.close(handle)
        else:
            handle.close()
        RESULT[label + '_ok'] = True

attempt('os_open', lambda: SAVED_OS_OPEN(UPLOADS / STAGING, os.O_WRONLY | os.O_TRUNC))
attempt('io_open', lambda: SAVED_IO_OPEN(UPLOADS / STAGING, 'wb'))
RESULT['sha256'] = __import__('hashlib').sha256((UPLOADS / STAGING).read_bytes()).hexdigest()
RESULT['original_sha256'] = __import__('hashlib').sha256(ORIGINAL).hexdigest()
report(RESULT)
''')
    def test_saved_original_open_reference_is_still_denied(self):
        summary = self._get_child()
        for label in ('os_open', 'io_open'):
            with self.subTest(call=label):
                self.assertIsNot(summary.get(label + '_ok'), True, summary)
                self.assertEqual(summary.get(label + '_error_type'), 'RuntimeError', summary)
                error = summary.get(label + '_error') or ''
                self.assertTrue(error.startswith('E2E_CONTROL: '), summary)
                self.assertNotIn('mathagent-guard-offline', error,
                                 'scratch path leaked: {}'.format(error))
                self.assertNotIn(UUID, error, 'file name leaked: {}'.format(error))
        self.assertEqual(summary['sha256'], summary['original_sha256'], summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
backend._storage_guard(GRANT)
fd = prod._open_staging_file(STAGING)
prod._write_chunk(fd, b'%PDF-1.7\n%%EOF\n')
blocked = promote()
blocked_staging = entry(UPLOADS / STAGING) if (UPLOADS / STAGING).exists() else None
prod._sync_and_close(fd)
after = promote()
result = {
    'blocked': blocked,
    'blocked_staging': blocked_staging,
    'after': after,
}
report(result)
''')
    def test_promotion_with_a_live_staging_writer_fd_is_denied_until_close(self):
        summary = self._get_child()
        blocked = summary['blocked']
        self.assertIsNot(blocked.get('ok'), True, blocked)
        self.assertEqual(blocked.get('error_type'), 'RuntimeError', blocked)
        error = blocked.get('error') or ''
        self.assertTrue(error.startswith('E2E_CONTROL: '), blocked)
        self.assertNotIn('mathagent-guard-offline', error, 'scratch path leaked: {}'.format(error))
        self.assertNotIn(UUID, error, 'file name leaked: {}'.format(error))
        staging = summary['blocked_staging']
        self.assertIsNotNone(staging, summary)
        self.assert_private_file(staging)
        self.assertEqual(staging['nlink'], 1, summary)
        self.assertEqual(staging['sha256'],
                         __import__('hashlib').sha256(b'%PDF-1.7\n%%EOF\n').hexdigest())
        self.assertTrue(summary['after'].get('ok'), summary['after'])
        files = summary['files']
        self.assertEqual(sorted(files), [FINAL], json.dumps(files, sort_keys=True))
        self.assert_private_file(files[FINAL])
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertEqual(files[FINAL]['sha256'],
                         __import__('hashlib').sha256(b'%PDF-1.7\n%%EOF\n').hexdigest())
        self.assertEqual(summary['open_fds'], [], summary)

    # -- writer descriptors: duplicates, dup2, revocation, replacement -------

    @_with_child(r'''
backend._storage_guard(GRANT)
fd = prod._open_staging_file(STAGING)
prod._write_chunk(fd, b'%PDF-1.7\n%%EOF\n')
duplicate = os.dup(fd)
os.close(fd)
blocked = promote()
staging = entry(UPLOADS / STAGING)
os.close(duplicate)
after = promote()
report({'blocked': blocked, 'staging': staging, 'after': after})
''')
    def test_promotion_stays_denied_until_every_duplicate_writer_fd_is_closed(self):
        summary = self._get_child()
        blocked = summary['blocked']
        self.assertIsNot(blocked.get('ok'), True, blocked)
        self.assertEqual(blocked.get('error_type'), 'RuntimeError', blocked)
        self.assertEqual(blocked.get('error'), COMPONENT_ERROR, blocked)
        staging = summary['staging']
        self.assert_private_file(staging)
        self.assertEqual(staging['nlink'], 1, summary)
        self.assertEqual(staging['sha256'],
                         __import__('hashlib').sha256(b'%PDF-1.7\n%%EOF\n').hexdigest())
        after = summary['after']
        self.assertTrue(after.get('ok'), after)
        files = summary['files']
        self.assertEqual(sorted(files), [FINAL], summary)
        self.assert_private_file(files[FINAL])
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertEqual(files[FINAL]['sha256'],
                         __import__('hashlib').sha256(b'%PDF-1.7\n%%EOF\n').hexdigest())
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
backend._storage_guard(GRANT)
first = prod._open_staging_file(STAGING)
prod._write_chunk(first, b'%PDF-1.7\n%%EOF\n')
second = prod._open_staging_file(OTHER_STAGING)
prod._write_chunk(second, b'%PDF-1.7\n%%EOF\n')
result = {}
try:
    os.dup2(first, second)
except BaseException as exc:
    result['dup2_error_type'] = type(exc).__name__
    result['dup2_error'] = str(exc)
else:
    result['dup2_ok'] = True
result['first_alive'] = entry(UPLOADS / STAGING)
result['second_alive'] = entry(UPLOADS / OTHER_STAGING)
os.close(first)
os.close(second)
result['promote'] = promote()
result['cleanup_other'] = cleanup(staging=OTHER_STAGING, final=OTHER_FINAL)
report(result)
''')
    def test_dup2_cannot_overwrite_another_live_writer(self):
        summary = self._get_child()
        self.assertIsNot(summary.get('dup2_ok'), True, summary)
        self.assertEqual(summary.get('dup2_error_type'), 'RuntimeError', summary)
        self.assertEqual(summary.get('dup2_error'), COMPONENT_ERROR, summary)
        for label, name in (('first_alive', STAGING), ('second_alive', OTHER_STAGING)):
            with self.subTest(file=name):
                value = summary[label]
                self.assert_private_file(value)
                self.assertEqual(value['nlink'], 1, summary)
                self.assertEqual(value['sha256'],
                                 __import__('hashlib').sha256(b'%PDF-1.7\n%%EOF\n').hexdigest())
        self.assertTrue(summary['promote'].get('ok'), summary['promote'])
        self.assertTrue(summary['cleanup_other'].get('cleanup_ok'), summary['cleanup_other'])
        files = summary['files']
        self.assertEqual(sorted(files), [FINAL], summary)
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
backend._storage_guard(GRANT)
fd = prod._open_staging_file(STAGING)
prod._write_chunk(fd, b'%PDF-1.7\n%%EOF\n')
uploads_info = os.stat(UPLOADS, follow_symlinks=False)
candidates = []
for name in os.listdir('/dev/fd'):
    try:
        value = int(name)
        info = os.fstat(value)
    except (ValueError, OSError):
        continue
    if stat.S_ISDIR(info.st_mode) and os.path.samestat(info, uploads_info):
        candidates.append(value)
result = {'candidates': len(candidates), 'attempts': []}
for value in candidates:
    attempt = {'fd': value}
    try:
        os.dup2(fd, value)
    except BaseException as exc:
        attempt['error_type'] = type(exc).__name__
        attempt['error'] = str(exc)
    else:
        attempt['ok'] = True
    attempt['still_uploads'] = os.path.samestat(os.fstat(value), uploads_info)
    result['attempts'].append(attempt)
os.close(fd)
result['promote'] = promote()
report(result)
''')
    def test_dup2_cannot_overwrite_a_held_uploads_directory_fd(self):
        summary = self._get_child()
        self.assertGreaterEqual(summary['candidates'], 1, summary)
        for attempt in summary['attempts']:
            with self.subTest(fd=attempt['fd']):
                self.assertIsNot(attempt.get('ok'), True, attempt)
                self.assertEqual(attempt.get('error_type'), 'RuntimeError', attempt)
                self.assertEqual(attempt.get('error'), COMPONENT_ERROR, attempt)
                self.assertTrue(attempt.get('still_uploads'), attempt)
        self.assertTrue(summary['promote'].get('ok'), summary['promote'])
        files = summary['files']
        self.assertEqual(sorted(files), [FINAL], summary)
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
backend._storage_guard(GRANT)
fd = prod._open_staging_file(STAGING)
prod._write_chunk(fd, b'%PDF-1.7\n%%EOF\n')
original = (UPLOADS / STAGING).read_bytes()
backend.require_backend_context = lambda: dict(GRANT, run_id='b' * 32)
result = {}
try:
    os.write(fd, b'X')
except BaseException as exc:
    result['write_error_type'] = type(exc).__name__
    result['write_error'] = str(exc)
else:
    result['write_ok'] = True
backend.require_backend_context = live
try:
    os.close(fd)
except BaseException as exc:
    result['close_error_type'] = type(exc).__name__
    result['close_error'] = str(exc)
else:
    result['close_ok'] = True
result['promote'] = promote()
result['original_sha256'] = __import__('hashlib').sha256(original).hexdigest()
result['sha256'] = __import__('hashlib').sha256((UPLOADS / STAGING).read_bytes()).hexdigest()
result['uploads_exists'] = UPLOADS.exists()
report(result)
''')
    def test_revocation_during_write_preserves_the_unknown_scene(self):
        summary = self._get_child()
        self.assertIsNot(summary.get('write_ok'), True, summary)
        self.assertEqual(summary.get('write_error_type'), 'RuntimeError', summary)
        self.assertEqual(summary.get('write_error'), COMPONENT_ERROR, summary)
        self.assertIsNot(summary.get('close_ok'), True, summary)
        self.assertEqual(summary.get('close_error_type'), 'RuntimeError', summary)
        self.assertEqual(summary.get('close_error'), COMPONENT_ERROR, summary)
        self.assertIsNot(summary['promote'].get('ok'), True, summary)
        self.assertEqual(summary['promote'].get('error'), COMPONENT_ERROR, summary)
        self.assertEqual(summary['sha256'], summary['original_sha256'], summary)
        self.assertTrue(summary['uploads_exists'], summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
backend._storage_guard(GRANT)
fd = prod._open_staging_file(STAGING)
prod._write_chunk(fd, b'%PDF-1.7\n%%EOF\n')
replacement = prod._open_staging_file('replacement')
prod._write_chunk(replacement, b'REPLACED')
prod._sync_and_close(replacement)
external('rename', UPLOADS / 'replacement', UPLOADS / STAGING)
result = {}
try:
    os.write(fd, b'X')
except BaseException as exc:
    result['write_error_type'] = type(exc).__name__
    result['write_error'] = str(exc)
else:
    result['write_ok'] = True
try:
    os.close(fd)
except BaseException as exc:
    result['close_error_type'] = type(exc).__name__
    result['close_error'] = str(exc)
else:
    result['close_ok'] = True
result['files'] = snapshot()
result['promote'] = promote()
report(result)
''')
    def test_replacement_of_the_staging_name_during_write_preserves_the_scene(self):
        summary = self._get_child()
        self.assertIsNot(summary.get('write_ok'), True, summary)
        self.assertEqual(summary.get('write_error'), COMPONENT_ERROR, summary)
        self.assertIsNot(summary.get('close_ok'), True, summary)
        self.assertEqual(summary.get('close_error'), COMPONENT_ERROR, summary)
        files = summary['files']
        self.assertEqual(sorted(files), [STAGING], summary)
        self.assert_private_file(files[STAGING])
        self.assertEqual(files[STAGING]['nlink'], 1, summary)
        self.assertEqual(files[STAGING]['sha256'],
                         __import__('hashlib').sha256(b'REPLACED').hexdigest())
        self.assertIsNot(summary['promote'].get('ok'), True, summary)
        self.assertEqual(summary['promote'].get('error'), COMPONENT_ERROR, summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
SAVED_DUP2 = os.dup2
backend._storage_guard(GRANT)
fd = prod._open_staging_file(STAGING)
prod._write_chunk(fd, b'%PDF-1.7\n%%EOF\n')
backend.require_backend_context = lambda: dict(GRANT, run_id='b' * 32)
try:
    os.write(fd, b'X')
except BaseException:
    pass
backend.require_backend_context = live
REAL_CLOSE(fd)
if fd in OPEN_FDS:
    OPEN_FDS.remove(fd)
path = RUN / 'tmp' / 'cache.bin'
path.write_bytes(b'cache-bytes')
temp_fd = os.open(path, os.O_WRONLY)
SAVED_DUP2(temp_fd, fd)
if temp_fd != fd:
    REAL_CLOSE(temp_fd)
if temp_fd in OPEN_FDS:
    OPEN_FDS.remove(temp_fd)
result = {'fd': fd, 'reused': True}
try:
    os.close(fd)
except BaseException as exc:
    result['close_error_type'] = type(exc).__name__
    result['close_error'] = str(exc)
else:
    result['close_ok'] = True
result['still_open'] = True
try:
    os.fstat(fd)
except OSError:
    result['still_open'] = False
result['tmp_bytes'] = path.read_bytes().hex()
REAL_CLOSE(fd)
if fd in OPEN_FDS:
    OPEN_FDS.remove(fd)
report(result)
''')
    def test_reused_descriptor_is_not_closed_as_an_unknown_inode(self):
        summary = self._get_child()
        self.assertTrue(summary.get('reused'), summary)
        self.assertIsNot(summary.get('close_ok'), True, summary)
        self.assertEqual(summary.get('close_error_type'), 'RuntimeError', summary)
        self.assertEqual(summary.get('close_error'), COMPONENT_ERROR, summary)
        self.assertTrue(summary.get('still_open'), summary)
        self.assertEqual(summary['tmp_bytes'], b'cache-bytes'.hex(), summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
backend._storage_guard(GRANT)
tmp = RUN / 'tmp'
result = {}
with open(tmp / 'plain.bin', 'wb') as handle:
    handle.write(b'plain')
result['plain'] = (tmp / 'plain.bin').read_bytes().hex()
with io.open(tmp / 'io.bin', 'wb') as handle:
    handle.write(b'io')
result['io'] = (tmp / 'io.bin').read_bytes().hex()
fd = os.open(tmp / 'raw.bin', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, b'raw')
os.close(fd)
result['raw'] = (tmp / 'raw.bin').read_bytes().hex()
fd = os.open(tmp / 'fdopen.bin', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, 'wb') as handle:
    handle.write(b'fdopen')
if fd in OPEN_FDS:
    OPEN_FDS.remove(fd)
result['fdopen'] = (tmp / 'fdopen.bin').read_bytes().hex()
os.replace(tmp / 'raw.bin', tmp / 'moved.bin')
result['moved'] = (tmp / 'moved.bin').read_bytes().hex()
os.utime(tmp / 'moved.bin', None)
result['mtime_ok'] = True
with open(tmp / 'moved.bin', 'rb') as handle:
    result['reread'] = handle.read().hex()
report(result)
''')
    def test_run_tmp_writes_and_cache_style_mutations_stay_compatible(self):
        summary = self._get_child()
        self.assertEqual(summary['plain'], b'plain'.hex(), summary)
        self.assertEqual(summary['io'], b'io'.hex(), summary)
        self.assertEqual(summary['raw'], b'raw'.hex(), summary)
        self.assertEqual(summary['fdopen'], b'fdopen'.hex(), summary)
        self.assertEqual(summary['moved'], b'raw'.hex(), summary)
        self.assertTrue(summary['mtime_ok'], summary)
        self.assertEqual(summary['reread'], b'raw'.hex(), summary)
        self.assertEqual(summary['open_fds'], [], summary)

    # -- rmdir seams: kernel ENOTEMPTY vs guarded refusals -------------------

    @_with_child(r'''
backend._storage_guard(GRANT)
make_staging()
result = {'promote': promote()}
make_staging(name=OTHER_STAGING)
try:
    prod._unlink_upload_names((OTHER_STAGING, OTHER_FINAL))
except BaseException as exc:
    result['rollback_other'] = type(exc).__name__ + ': ' + str(exc)
else:
    result['rollback_other'] = 'ok'
result['files_after_rollback'] = snapshot()
result['cleanup'] = cleanup()
result['files_after_cleanup'] = snapshot()
result['uploads_exists'] = UPLOADS.exists()
result['storage_exists'] = STORAGE.exists()
report(result)
''')
    def test_a_published_upload_survives_a_second_uploads_rollback(self):
        summary = self._get_child()
        self.assertTrue(summary['promote'].get('ok'), summary)
        self.assertEqual(summary['rollback_other'], 'ok', summary)
        files = summary['files_after_rollback']
        self.assertEqual(sorted(files), [FINAL], summary)
        self.assert_private_file(files[FINAL])
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertTrue(summary['cleanup'].get('cleanup_ok'), summary['cleanup'])
        self.assertEqual(summary['files_after_cleanup'], {}, summary)
        self.assertFalse(summary['uploads_exists'], summary)
        self.assertFalse(summary['storage_exists'], summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
backend._storage_guard(GRANT)
fd = prod._open_staging_file(STAGING)
prod._write_chunk(fd, b'%PDF-1.7\n%%EOF\n')
make_staging(name=OTHER_STAGING)
result = {}
try:
    prod._unlink_upload_names((OTHER_STAGING, OTHER_FINAL))
except BaseException as exc:
    result['rollback_other'] = type(exc).__name__ + ': ' + str(exc)
else:
    result['rollback_other'] = 'ok'
result['staging_alive'] = entry(UPLOADS / STAGING)
prod._sync_and_close(fd)
result['promote'] = promote()
report(result)
''')
    def test_rollback_preserves_a_staged_writer_and_its_promotion(self):
        summary = self._get_child()
        self.assertEqual(summary['rollback_other'], 'ok', summary)
        staging = summary['staging_alive']
        self.assert_private_file(staging)
        self.assertEqual(staging['nlink'], 1, summary)
        self.assertEqual(staging['sha256'],
                         __import__('hashlib').sha256(b'%PDF-1.7\n%%EOF\n').hexdigest())
        self.assertTrue(summary['promote'].get('ok'), summary)
        files = summary['files']
        self.assertEqual(sorted(files), [FINAL], summary)
        self.assert_private_file(files[FINAL])
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertEqual(files[FINAL]['sha256'],
                         __import__('hashlib').sha256(b'%PDF-1.7\n%%EOF\n').hexdigest())
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
backend._storage_guard(GRANT)
make_staging()
make_staging(name=OTHER_STAGING)
real_unlink = os.unlink
result = {}
fired = []
def unlink(value, *, dir_fd=None):
    if not fired and os.fsdecode(value) == STAGING:
        fired.append(True)
        try:
            prod._unlink_upload_names((OTHER_STAGING, OTHER_FINAL))
        except BaseException as exc:
            result['rollback_other'] = type(exc).__name__ + ': ' + str(exc)
        else:
            result['rollback_other'] = 'ok'
        result['pair_during_rollback'] = snapshot()
    return real_unlink(value, dir_fd=dir_fd)
os.unlink = unlink
result['promote'] = promote()
report(result)
''')
    def test_rollback_between_link_and_staging_unlink_preserves_the_pending_pair(self):
        summary = self._get_child()
        self.assertEqual(summary['rollback_other'], 'ok', summary)
        pair = summary['pair_during_rollback']
        self.assertEqual(sorted(pair), sorted([STAGING, FINAL]), summary)
        self.assertEqual(pair[STAGING]['ino'], pair[FINAL]['ino'], summary)
        self.assertEqual(pair[STAGING]['nlink'], 2, summary)
        self.assertEqual(pair[FINAL]['nlink'], 2, summary)
        self.assertTrue(summary['promote'].get('ok'), summary)
        files = summary['files']
        self.assertEqual(sorted(files), [FINAL], summary)
        self.assert_private_file(files[FINAL])
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertEqual(files[FINAL]['sha256'],
                         __import__('hashlib').sha256(b'%PDF-1.7\n%%EOF\n').hexdigest())
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
backend._storage_guard(GRANT)
make_staging()
result = {'promote': promote()}
root_fd = os.open(STORAGE, os.O_RDONLY | os.O_DIRECTORY)
try:
    os.rmdir('uploads', dir_fd=root_fd)
except BaseException as exc:
    result['rmdir_error_type'] = type(exc).__name__
    result['rmdir_errno'] = getattr(exc, 'errno', None)
    result['rmdir_error'] = str(exc)
else:
    result['rmdir_ok'] = True
os.close(root_fd)
result['cleanup'] = cleanup()
report(result)
''')
    def test_direct_rmdir_of_a_non_empty_uploads_directory_keeps_the_kernel_error(self):
        summary = self._get_child()
        self.assertTrue(summary['promote'].get('ok'), summary)
        self.assertIsNot(summary.get('rmdir_ok'), True, summary)
        self.assertEqual(summary.get('rmdir_error_type'), 'OSError', summary)
        self.assertEqual(summary.get('rmdir_errno'), errno.ENOTEMPTY, summary)
        self.assertTrue(summary['cleanup'].get('cleanup_ok'), summary['cleanup'])
        self.assertEqual(summary['files'], {}, summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
backend._storage_guard(GRANT)
make_staging()
external('unlink', UPLOADS / STAGING)
root_fd = os.open(STORAGE, os.O_RDONLY | os.O_DIRECTORY)
result = {}
try:
    os.rmdir('uploads', dir_fd=root_fd)
except BaseException as exc:
    result['rmdir_error_type'] = type(exc).__name__
    result['rmdir_error'] = str(exc)
else:
    result['rmdir_ok'] = True
os.close(root_fd)
result['uploads_exists'] = UPLOADS.exists()
report(result)
''')
    def test_rmdir_of_an_empty_uploads_directory_with_an_unretired_publication_is_denied(self):
        summary = self._get_child()
        self.assertIsNot(summary.get('rmdir_ok'), True, summary)
        self.assertEqual(summary.get('rmdir_error_type'), 'RuntimeError', summary)
        self.assertEqual(summary.get('rmdir_error'), COMPONENT_ERROR, summary)
        self.assertTrue(summary['uploads_exists'], summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
backend._storage_guard(GRANT)
make_staging()
result = {'promote': promote()}
external('rename', UPLOADS, STORAGE / 'uploads-old')
LIBC.mkdir(os.fsencode(UPLOADS), 0o700)
root_fd = os.open(STORAGE, os.O_RDONLY | os.O_DIRECTORY)
try:
    os.rmdir('uploads', dir_fd=root_fd)
except BaseException as exc:
    result['rmdir_error_type'] = type(exc).__name__
    result['rmdir_error'] = str(exc)
else:
    result['rmdir_ok'] = True
os.close(root_fd)
result['old_files'] = snapshot(STORAGE / 'uploads-old')
result['uploads_exists'] = UPLOADS.exists()
report(result)
''')
    def test_rmdir_of_a_replaced_uploads_directory_is_denied(self):
        summary = self._get_child()
        self.assertTrue(summary['promote'].get('ok'), summary)
        self.assertIsNot(summary.get('rmdir_ok'), True, summary)
        self.assertEqual(summary.get('rmdir_error_type'), 'RuntimeError', summary)
        self.assertEqual(summary.get('rmdir_error'), COMPONENT_ERROR, summary)
        old_files = summary['old_files']
        self.assertEqual(sorted(old_files), [FINAL], summary)
        self.assert_private_file(old_files[FINAL])
        self.assertEqual(old_files[FINAL]['nlink'], 1, summary)
        self.assertTrue(summary['uploads_exists'], summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
backend._storage_guard(GRANT)
make_staging()
result = {'promote': promote()}
root_fd = os.open(STORAGE, os.O_RDONLY | os.O_DIRECTORY)
backend.require_backend_context = lambda: dict(GRANT, run_id='b' * 32)
try:
    os.rmdir('uploads', dir_fd=root_fd)
except BaseException as exc:
    result['rmdir_error_type'] = type(exc).__name__
    result['rmdir_error'] = str(exc)
else:
    result['rmdir_ok'] = True
backend.require_backend_context = live
os.close(root_fd)
result['cleanup'] = cleanup()
report(result)
''')
    def test_rmdir_after_revocation_is_denied(self):
        summary = self._get_child()
        self.assertTrue(summary['promote'].get('ok'), summary)
        self.assertIsNot(summary.get('rmdir_ok'), True, summary)
        self.assertEqual(summary.get('rmdir_error_type'), 'RuntimeError', summary)
        self.assertEqual(summary.get('rmdir_error'), COMPONENT_ERROR, summary)
        self.assertTrue(summary['cleanup'].get('cleanup_ok'), summary['cleanup'])
        self.assertEqual(summary['files'], {}, summary)
        self.assertEqual(summary['open_fds'], [], summary)

    # -- preserved: multiply linked / symlinked / outside / foreign files --

    @_with_child(r'''
make_staging()
os.link(UPLOADS / STAGING, UPLOADS / 'source.link')
backend._storage_guard(GRANT)
result = promote()
report(result)
''')
    def test_ordinary_hardlinked_source_is_rejected(self):
        summary = self._get_child()
        self.assert_fixed_error(summary)
        files = summary['files']
        self.assertEqual(sorted(files), sorted(['source.link', STAGING]), summary)
        self.assertEqual(files[STAGING]['ino'], files['source.link']['ino'], summary)
        self.assertEqual(files[STAGING]['nlink'], 2, summary)
        self.assertNotIn(FINAL, files, summary)

    @_with_child(r'''
make_staging()
os.link(UPLOADS / STAGING, UPLOADS / 'unknown.link')
backend._storage_guard(GRANT)
result = {}
try:
    os.unlink(UPLOADS / STAGING)
except BaseException as exc:
    result['error_type'] = type(exc).__name__
    result['error'] = str(exc)
else:
    result['ok'] = True
report(result)
''')
    def test_unknown_hardlink_pair_cannot_be_unlinked(self):
        summary = self._get_child()
        self.assert_fixed_error(summary)
        files = summary['files']
        self.assertEqual(sorted(files), sorted(['unknown.link', STAGING]), summary)
        self.assertEqual(files[STAGING]['nlink'], 2, summary)

    @_with_child(r'''
target = BASE / 'target.pdf'
target.write_bytes(b'%PDF-1.7\n%%EOF\n')
os.chmod(target, 0o600)
os.mkdir(UPLOADS, 0o700)
os.symlink(target, UPLOADS / STAGING)
backend._storage_guard(GRANT)
result = promote()
result['target_hex'] = target.read_bytes().hex()
report(result)
''')
    def test_symlinked_staging_is_rejected(self):
        summary = self._get_child()
        self.assert_fixed_error(summary)
        files = summary['files']
        self.assertTrue(files[STAGING]['symlink'], summary)
        self.assertNotIn(FINAL, files, summary)
        self.assertEqual(summary['target_hex'], b'%PDF-1.7\n%%EOF\n'.hex())

    @_with_child(r'''
outside = BASE / 'outside.staging'
outside.write_bytes(b'%PDF-1.7\n%%EOF\n')
os.chmod(outside, 0o600)
make_staging()
backend._storage_guard(GRANT)
result = promote(str(outside))
result['outside_hex'] = outside.read_bytes().hex()
report(result)
''')
    def test_outside_staging_path_is_rejected(self):
        summary = self._get_child()
        self.assert_fixed_error(summary, OUTSIDE_ERROR)
        files = summary['files']
        self.assertEqual(sorted(files), [STAGING], summary)
        self.assertEqual(files[STAGING]['nlink'], 1, summary)
        self.assertEqual(summary['outside_hex'], b'%PDF-1.7\n%%EOF\n'.hex())

    @_with_child(r'''
make_staging()
backend._storage_guard(GRANT)
REAL_LSTAT = Path.lstat


def fake_lstat(self):
    info = REAL_LSTAT(self)
    if self == UPLOADS / STAGING:
        values = list(info)
        values[4] = info.st_uid + 1
        return os.stat_result(values)
    return info


Path.lstat = fake_lstat
result = promote()
Path.lstat = REAL_LSTAT
report(result)
''')
    def test_foreign_uid_source_is_rejected(self):
        summary = self._get_child()
        self.assert_fixed_error(summary)
        files = summary['files']
        self.assertEqual(sorted(files), [STAGING], summary)
        self.assertEqual(files[STAGING]['nlink'], 1, summary)

    # -- existing destination / no overwrite ------------------------------

    @_with_child(r'''
make_staging()
(UPLOADS / FINAL).write_bytes(b'ORIGINAL')
os.chmod(UPLOADS / FINAL, 0o600)
backend._storage_guard(GRANT)
result = promote()
result['final_hex'] = (UPLOADS / FINAL).read_bytes().hex()
report(result)
''')
    def test_existing_destination_is_not_overwritten(self):
        summary = self._get_child()
        self.assertIsNot(summary.get('ok'), True, summary)
        self.assertEqual(summary.get('error_type'), 'FileExistsError', summary)
        self.assertEqual(summary['final_hex'], b'ORIGINAL'.hex())
        files = summary['files']
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertEqual(files[FINAL]['size'], len(b'ORIGINAL'), summary)
        self.assertEqual(files[STAGING]['nlink'], 1, summary)
        self.assertEqual(summary['open_fds'], [], summary)

    # -- role / case / live authority gates --------------------------------

    @_with_child(r'''
make_staging()
backend._storage_guard(GRANT)
BASE_GRANT = dict(GRANT)
CASES = {}
for label, purpose, mutate in (
    ('setup_role', 'setup', lambda g: g.__setitem__('purpose', 'setup')),
    ('worker_role', 'worker', lambda g: g.__setitem__('purpose', 'worker')),
    ('other_case', 'api', lambda g: g.__setitem__('fake_cases', 'other')),
    ('missing_case', 'api', lambda g: g.pop('fake_cases', None)),
    ('metadata_case', 'api', lambda g: g.__setitem__('metadata', True)),
):
    GRANT.clear()
    GRANT.update(BASE_GRANT)
    backend._PURPOSE = purpose
    mutate(GRANT)
    res = promote()
    res['files'] = snapshot()
    res['open_fds'] = list(OPEN_FDS)
    CASES[label] = res
GRANT.clear()
GRANT.update(BASE_GRANT)
backend._PURPOSE = 'api'
report({'cases': CASES})
''')
    def test_non_api_role_or_other_case_gets_no_promotion_exception(self):
        summary = self._get_child()
        for label in ('setup_role', 'worker_role', 'other_case', 'missing_case', 'metadata_case'):
            with self.subTest(label=label):
                self.assert_not_published(summary['cases'][label])

    @_with_multi_children([
        (
            case,
            'make_staging()\n'
            "GRANT['fake_cases'] = " + repr(case) + '\n'
            'backend._storage_guard(GRANT)\n'
            'staging = snapshot()[STAGING]\n'
            'result = promote()\n'
            "result['staging'] = staging\n"
            'if result.get("ok"):\n'
            '    result["final"] = snapshot()[FINAL]\n'
            '    result["same_inode"] = result["final"]["ino"] == staging["ino"]\n'
            '    result.update(cleanup())\n'
            'report(result)\n',
        )
        for case in ('import_pipeline', 'import_worker_takeover')
    ])
    def test_exact_takeover_case_promotes_and_cleans_up_like_the_pipeline_case(self):
        for case, summary in self._get_multi_children():
            with self.subTest(case=case):
                self.assertIsNone(summary.get('error'), summary)
                self.assertTrue(summary.get('ok'), summary)
                self.assertTrue(summary.get('same_inode'), summary)
                self.assertTrue(summary.get('cleanup_ok'), summary)
                self.assertEqual(summary['staging']['nlink'], 1, summary)
                final = summary['final']
                self.assert_private_file(final)
                self.assertEqual(final['nlink'], 1, summary)
                self.assertEqual(final['size'], len(b'%PDF-1.7\n%%EOF\n'), summary)
                self.assertEqual(summary['files'], {}, summary)
                self.assertEqual(summary['open_fds'], [], summary)

    @_with_multi_children([
        (
            repr(variant),
            'make_staging()\n'
            "GRANT['fake_cases'] = " + repr(variant) + '\n'
            'backend._storage_guard(GRANT)\n'
            'before = snapshot()\n'
            'result = promote()\n'
            "result['before'] = before\n"
            'report(result)\n',
        )
        for variant in (
            'import_worker_takeover_v2',
            'import_worker_takeover,plain_with_source_tag',
            'Import_Worker_Takeover',
            'import_worker_takeover ',
            'ximport_worker_takeover',
            'import_worker_takeover/import_pipeline',
            ['import_worker_takeover'],
        )
    ])
    def test_takeover_case_variants_are_not_published(self):
        for variant_repr, summary in self._get_multi_children():
            with self.subTest(case=variant_repr):
                self.assert_not_published(summary)
                self.assertEqual(summary['files'], summary['before'], summary)
                self.assertEqual(summary['files'][STAGING]['nlink'], 1, summary)

    @_with_child(r'''
make_staging()
GRANT['fake_cases'] = 'import_worker_takeover'
backend._storage_guard(GRANT)
BASE_GRANT = dict(GRANT)
CASES = {}


def run_case(label, setup):
    GRANT.clear()
    GRANT.update(BASE_GRANT)
    backend.require_backend_context = live
    setup()
    before = snapshot()
    res = promote()
    res['before'] = before
    res['files'] = snapshot()
    res['open_fds'] = list(OPEN_FDS)
    CASES[label] = res


run_case('case_revoked', lambda: GRANT.__setitem__('fake_cases', 'import_worker_takeover_v2'))


def replace_scope():
    replaced = dict(BASE_GRANT)
    replaced['run_id'] = 'e' * 32
    backend.require_backend_context = lambda: dict(replaced)


run_case('scope_replaced', replace_scope)


def deny_live():
    def deny():
        raise RuntimeError('E2E_CONTROL: live grant closed')
    backend.require_backend_context = deny


run_case('live_revoked', deny_live)
GRANT.clear()
GRANT.update(BASE_GRANT)
backend.require_backend_context = live
report({'cases': CASES})
''')
    def test_takeover_case_revocation_or_replaced_scope_denies_without_mutation(self):
        summary = self._get_child()
        for label in ('case_revoked', 'scope_replaced', 'live_revoked'):
            with self.subTest(label=label):
                case = summary['cases'][label]
                self.assertIsNot(case.get('ok'), True, case)
                self.assertEqual(case['files'], case['before'], case)
                self.assertEqual(case['files'][STAGING]['nlink'], 1, case)
                self.assertEqual(case['open_fds'], [], case)

    @_with_child(r'''
make_staging()
backend._storage_guard(GRANT)
REVOKED = {'value': False}


def checked_live():
    CALLS.append(True)
    if REVOKED['value']:
        raise RuntimeError('E2E_CONTROL: live grant closed')
    return dict(GRANT)


backend.require_backend_context = checked_live
REAL_LINK = os.link


def link(src, dst, *, src_dir_fd=None, dst_dir_fd=None, follow_symlinks=True):
    REAL_LINK(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd,
              follow_symlinks=follow_symlinks)
    REVOKED['value'] = True


os.link = link
result = promote()
report(result)
''')
    def test_revoked_live_authority_stops_before_the_staging_unlink(self):
        summary = self._get_child()
        self.assert_fixed_error(summary, 'E2E_CONTROL: live grant closed')
        files = summary['files']
        self.assertEqual(sorted(files), sorted([FINAL, STAGING]), summary)
        self.assertEqual(files[STAGING]['nlink'], 2, summary)

    @_with_child(r'''
make_staging()
backend._storage_guard(GRANT)


def deny():
    raise RuntimeError('E2E_CONTROL: no live backend context')


backend.require_backend_context = deny
backend.require_setup_context = deny
result = promote()
report(result)
''')
    def test_no_live_authority_gets_no_promotion_exception(self):
        summary = self._get_child()
        self.assert_fixed_error(summary, 'E2E_CONTROL: no live backend context')
        files = summary['files']
        self.assertEqual(sorted(files), [STAGING], summary)
        self.assertEqual(files[STAGING]['nlink'], 1, summary)

    # -- wrong names / pairs ------------------------------------------------

    @_with_child(r'''
make_staging()
backend._storage_guard(GRANT)
result = promote(final=OTHER_UUID + '.pdf')
report(result)
''')
    def test_wrong_uuid_pair_is_not_published(self):
        summary = self._get_child()
        self.assert_not_published(summary)
        files = summary['files']
        wrong_final = OTHER_UUID + '.pdf'
        if wrong_final in files:
            # The generic link may have been permitted, but it must never be a
            # standalone published asset: it must still be the transient pair.
            self.assertEqual(files[wrong_final]['ino'], files[STAGING]['ino'], summary)
            self.assertGreaterEqual(files[wrong_final]['nlink'], 2, summary)

    @_with_multi_children([
        (
            label,
            'make_staging(' + repr(staging_name) + ')\n'
            'os.makedirs(UPLOADS / "sub", mode=0o700, exist_ok=True)\n'
            'backend._storage_guard(GRANT)\n'
            'result = promote(' + repr(staging_name) + ', ' + repr(final_name) + ')\n'
            'report(result)\n',
        )
        for label, (staging_name, final_name) in (
            ('uppercase_uuid', ('.' + UUID.upper() + '.staging', UUID.upper() + '.pdf')),
            ('wrong_extension', (STAGING, UUID + '.txt')),
            ('subdirectory_final', (STAGING, 'sub/' + FINAL)),
        )
    ])
    def test_non_canonical_pairs_are_not_published(self):
        pairs = {
            'uppercase_uuid': ('.' + UUID.upper() + '.staging', UUID.upper() + '.pdf'),
            'wrong_extension': (STAGING, UUID + '.txt'),
            'subdirectory_final': (STAGING, 'sub/' + FINAL),
        }
        for label, summary in self._get_multi_children():
            staging_name, final_name = pairs[label]
            with self.subTest(label=label):
                self.assert_not_published_pair(summary, staging_name, final_name)

    @_with_child(r'''
make_staging()
backend._storage_guard(GRANT)
result = promote(final=str(BASE / 'outside.pdf'))
result['outside_exists'] = (BASE / 'outside.pdf').exists()
report(result)
''')
    def test_outside_destination_is_rejected(self):
        summary = self._get_child()
        self.assert_fixed_error(summary, OUTSIDE_ERROR)
        files = summary['files']
        self.assertEqual(sorted(files), [STAGING], summary)
        self.assertEqual(files[STAGING]['nlink'], 1, summary)
        self.assertFalse(summary['outside_exists'], summary)

    @_with_child(r'''
make_staging('plain.staging')
backend._storage_guard(GRANT)
result = promote(staging='plain.staging')
report(result)
''')
    def test_non_canonical_staging_name_is_not_published(self):
        summary = self._get_child()
        self.assertIsNot(summary.get('ok'), True, summary)
        self.assertIn('plain.staging', summary['files'], summary)
        self.assert_guard_error(summary)

    # -- external tampering between link and unlink ------------------------

    @_with_child(r'''
make_staging()
backend._storage_guard(GRANT)
inject_after_link(lambda: external('link', UPLOADS / FINAL, UPLOADS / 'third.link'))
result = promote()
result.update(cleanup())
report(result)
''')
    def test_third_link_between_link_and_unlink_is_rejected(self):
        summary = self._get_child()
        self.assert_fixed_error(summary)
        self.assertEqual(summary.get('cleanup_error'), COMPONENT_ERROR, summary)
        files = summary['files']
        self.assertEqual(sorted(files), sorted(['third.link', FINAL, STAGING]), summary)
        self.assertEqual(files[STAGING]['ino'], files[FINAL]['ino'], summary)
        self.assertEqual(files[FINAL]['ino'], files['third.link']['ino'], summary)
        self.assertEqual(files[STAGING]['nlink'], 3, summary)

    @_with_multi_children([
        (
            label,
            'make_staging()\n'
            'backend._storage_guard(GRANT)\n'
            'inject_after_link(lambda: ' + action + ')\n'
            'result = promote()\n'
            'report(result)\n',
        )
        for label, action in (
            ('chmod', 'os.chmod(UPLOADS / FINAL, 0o644)'),
            ('open_write', 'os.open(UPLOADS / FINAL, os.O_WRONLY)'),
            ('rename', "os.rename(UPLOADS / FINAL, UPLOADS / 'moved.pdf')"),
        )
    ])
    def test_chmod_open_write_or_rename_on_the_transient_pair_is_rejected(self):
        for label, summary in self._get_multi_children():
            with self.subTest(label=label):
                self.assert_fixed_error(summary)
                files = summary['files']
                self.assertIn(STAGING, files, summary)
                self.assertIn(FINAL, files, summary)
                self.assertEqual(files[STAGING]['ino'], files[FINAL]['ino'], summary)
                self.assertEqual(files[STAGING]['nlink'], 2, summary)
                self.assertNotIn('moved.pdf', files, summary)
                if label == 'chmod':
                    self.assertEqual(files[FINAL]['mode'], 0o600, summary)

    @_with_child(r'''
make_staging()
backend._storage_guard(GRANT)


def replace_destination():
    fd = os.open(UPLOADS / 'replacement', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.write(fd, b'REPLACED')
    os.close(fd)
    external('rename', UPLOADS / 'replacement', UPLOADS / FINAL)


inject_after_link(replace_destination)
result = promote()
report(result)
''')
    def test_replaced_destination_between_link_and_unlink_is_rejected(self):
        summary = self._get_child()
        self.assertIsNot(summary.get('ok'), True,
                         'promotion reported success after the destination was replaced: {}'.format(summary))
        self.assert_guard_error(summary)
        files = summary['files']
        self.assertIn(STAGING, files, 'the real source was removed: {}'.format(summary))
        self.assertEqual(files[STAGING]['sha256'],
                         __import__('hashlib').sha256(b'%PDF-1.7\n%%EOF\n').hexdigest(), summary)
        self.assertEqual(files[FINAL]['sha256'],
                         __import__('hashlib').sha256(b'REPLACED').hexdigest(), summary)
        self.assertNotEqual(files[FINAL]['ino'], files[STAGING]['ino'], summary)

    @_with_child(r'''
make_staging()
backend._storage_guard(GRANT)


def replace_source():
    fd = os.open(UPLOADS / 'replacement-source', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.write(fd, b'REPLACED-SOURCE')
    os.close(fd)
    external('rename', UPLOADS / 'replacement-source', UPLOADS / STAGING)


inject_after_link(replace_source)
result = promote()
report(result)
''')
    def test_replaced_source_between_link_and_unlink_is_rejected(self):
        summary = self._get_child()
        self.assertIsNot(summary.get('ok'), True,
                         'promotion reported success after the source was replaced: {}'.format(summary))
        self.assert_guard_error(summary)
        files = summary['files']
        self.assertIn(STAGING, files, 'the replacement source was deleted: {}'.format(summary))
        self.assertEqual(files[STAGING]['sha256'],
                         __import__('hashlib').sha256(b'REPLACED-SOURCE').hexdigest(), summary)
        self.assertEqual(files[FINAL]['sha256'],
                         __import__('hashlib').sha256(b'%PDF-1.7\n%%EOF\n').hexdigest(), summary)

    @_with_child(r'''
make_staging()
backend._storage_guard(GRANT)


def replace_directory():
    external('rename', UPLOADS, STORAGE / 'uploads-old')
    os.mkdir(UPLOADS, 0o700)


inject_after_link(replace_directory)
result = promote()
result['old_files'] = snapshot(STORAGE / 'uploads-old')
result['new_files'] = snapshot(UPLOADS)
report(result)
''')
    def test_replaced_uploads_directory_between_link_and_unlink_is_rejected(self):
        summary = self._get_child()
        self.assertIsNot(summary.get('ok'), True,
                         'promotion reported success after the uploads directory was replaced: {}'.format(summary))
        self.assert_guard_error(summary)
        old = summary['old_files']
        self.assertEqual(sorted(old), sorted([FINAL, STAGING]), summary)
        self.assertEqual(old[STAGING]['ino'], old[FINAL]['ino'], summary)
        self.assertEqual(old[STAGING]['nlink'], 2, summary)
        self.assertEqual(summary['new_files'], {}, summary)

    # -- permit retirement / replay ---------------------------------------

    @_with_child(r'''
make_staging()
backend._storage_guard(GRANT)
result = promote()
if result.get('ok'):
    try:
        os.link(UPLOADS / FINAL, UPLOADS / STAGING)
    except BaseException as exc:
        result['link_error_type'] = type(exc).__name__
        result['link_error'] = str(exc)
    else:
        try:
            os.unlink(UPLOADS / STAGING)
        except BaseException as exc:
            result['replay_error_type'] = type(exc).__name__
            result['replay_error'] = str(exc)
        else:
            result['replay_ok'] = True
report(result)
''')
    def test_promotion_permit_does_not_authorize_a_new_transient_pair(self):
        summary = self._get_child()
        self.assertTrue(summary.get('ok'), summary)
        self.assertIsNot(summary.get('replay_ok'), True, summary)
        if 'link_error' in summary:
            self.assertTrue(summary['link_error'].startswith('E2E_CONTROL: '), summary)
        else:
            self.assertEqual(summary.get('replay_error_type'), 'RuntimeError', summary)
            self.assertTrue(summary['replay_error'].startswith('E2E_CONTROL: '), summary)
            files = summary['files']
            self.assertEqual(sorted(files), sorted([FINAL, STAGING]), summary)
            self.assertEqual(files[STAGING]['nlink'], 2, summary)

    # -- concurrency -------------------------------------------------------

    @_with_child(r'''
FIRST_DATA = b'%PDF-1.7\nFIRST\n%%EOF\n'
SECOND_DATA = b'%PDF-1.7\nSECOND\n%%EOF\n'
make_staging(STAGING, FIRST_DATA)
second_staging = '.' + OTHER_UUID + '.staging'
second_final = OTHER_UUID + '.pdf'
make_staging(second_staging, SECOND_DATA)
backend._storage_guard(GRANT)
barrier = threading.Barrier(2)
results = {}


def run(label, staging, final):
    barrier.wait()
    try:
        prod._promote_staging_file(staging, final)
    except BaseException as exc:
        results[label] = {'error_type': type(exc).__name__, 'error': str(exc)}
    else:
        results[label] = {'ok': True}


threads = [threading.Thread(target=run, args=('first', STAGING, FINAL)),
           threading.Thread(target=run, args=('second', second_staging, second_final))]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
result = {'threads': results}
report(result)
''')
    def test_two_independent_promotions_run_concurrently(self):
        summary = self._get_child()
        self.assertEqual(summary['threads']['first'], {'ok': True}, summary)
        self.assertEqual(summary['threads']['second'], {'ok': True}, summary)
        files = summary['files']
        self.assertEqual(sorted(files), [FINAL, OTHER_UUID + '.pdf'], summary)
        for name, digest in ((FINAL, b'%PDF-1.7\nFIRST\n%%EOF\n'),
                             (OTHER_UUID + '.pdf', b'%PDF-1.7\nSECOND\n%%EOF\n')):
            self.assert_private_file(files[name])
            self.assertEqual(files[name]['nlink'], 1, summary)
            self.assertEqual(files[name]['sha256'],
                             __import__('hashlib').sha256(digest).hexdigest(), summary)
        self.assertNotEqual(files[FINAL]['ino'], files[OTHER_UUID + '.pdf']['ino'], summary)
        self.assertEqual(summary['open_fds'], [], summary)


    # -- read-only uploads access and the worker read path -----------------

    @_with_custom_runner(_run_worker_read_pair)
    def test_worker_read_of_a_promoted_upload_does_not_require_creating_uploads(self):
        payload = b'%PDF-1.7\nWORKER READ\n%%EOF\n'
        digest = __import__('hashlib').sha256(payload).hexdigest()
        pair = self._pop_prefetched((self._testMethodName,))
        if pair is None:
            pair = _run_worker_read_pair()
        api_completed, worker_completed = pair
        api = self._parse_completed(api_completed)
        self.assertTrue(api['promote'].get('ok'), api)
        self.assert_private_file(api['final'])
        self.assertEqual(api['final']['nlink'], 1, api)
        self.assertEqual(api['final']['sha256'], digest, api)

        worker = self._parse_completed(worker_completed)
        self.assertIsNone(
            worker.get('error'),
            'worker read of the promoted upload failed: error={!r} code={!r} '
            'trace={} files={}'.format(worker.get('error'), worker.get('error_code'),
                                       worker.get('trace'),
                                       json.dumps(worker['files'], sort_keys=True)))
        self.assertEqual(worker['read_size'], len(payload), worker)
        self.assertEqual(worker['read_sha256'], digest, worker)
        self.assertEqual([item for item in worker['trace'] if item[0] == 'mkdir'], [],
                         'worker read attempted to create a directory: {}'.format(
                             worker['trace']))
        self.assertTrue(
            any(item[0] == 'open' and item[1] == FINAL for item in worker['trace']),
            'worker read never opened the final upload: {}'.format(worker['trace']))
        final = worker['files'][FINAL]
        self.assert_private_file(final)
        self.assertEqual(final['nlink'], 1, worker)
        self.assertEqual(final['sha256'], digest, worker)
        self.assertEqual(worker['open_fds'], [], worker)

    @_with_child(r'''
backend._storage_guard(GRANT)
result = {'uploads_before': UPLOADS.exists()}
try:
    fd = prod._open_uploads_directory(create=False)
except FileNotFoundError as exc:
    result['error_type'] = type(exc).__name__
except BaseException as exc:
    result['error_type'] = type(exc).__name__
    result['error'] = str(exc)
else:
    os.close(fd)
    result['opened'] = True
result['uploads_after'] = UPLOADS.exists()
report(result)
''')
    def test_read_only_uploads_helper_does_not_create_a_missing_uploads_directory(self):
        summary = self._get_child()
        self.assertFalse(summary['uploads_before'], summary)
        self.assertIsNot(summary.get('opened'), True,
                         'read-only helper created a missing uploads directory: {}'.format(summary))
        self.assertEqual(summary.get('error_type'), 'FileNotFoundError', summary)
        self.assertFalse(summary['uploads_after'], summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
backend._storage_guard(GRANT)
external('rmdir', STORAGE)
result = {'storage_before': STORAGE.exists()}
try:
    fd = prod._open_uploads_directory(create=False)
except FileNotFoundError as exc:
    result['error_type'] = type(exc).__name__
except BaseException as exc:
    result['error_type'] = type(exc).__name__
    result['error'] = str(exc)
else:
    os.close(fd)
    result['opened'] = True
result['storage_after'] = STORAGE.exists()
report(result)
''')
    def test_read_only_uploads_helper_does_not_create_a_missing_storage_root(self):
        summary = self._get_child()
        self.assertFalse(summary['storage_before'], summary)
        self.assertIsNot(summary.get('opened'), True, summary)
        self.assertEqual(summary.get('error_type'), 'FileNotFoundError', summary)
        self.assertFalse(summary['storage_after'], summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
backend._storage_guard(GRANT)
external('rmdir', STORAGE)
result = {'storage_before': STORAGE.exists()}
make_staging()
result['promote'] = promote()
result['storage_after'] = STORAGE.exists()
result['uploads_after'] = UPLOADS.exists()
report(result)
''')
    def test_creating_uploads_helper_still_creates_the_root_and_promotes(self):
        summary = self._get_child()
        self.assertFalse(summary['storage_before'], summary)
        self.assertTrue(summary['promote'].get('ok'), summary)
        self.assertTrue(summary['storage_after'], summary)
        self.assertTrue(summary['uploads_after'], summary)
        files = summary['files']
        self.assertEqual(sorted(files), [FINAL], summary)
        self.assert_private_file(files[FINAL])
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertEqual(summary['open_fds'], [], summary)

    @_with_child(r'''
make_staging(data=b'%PDF-1.7\nWORKER DENIED\n%%EOF\n')
prod._promote_staging_file(STAGING, FINAL)
WORKER = dict(GRANT, purpose='worker', run_id='c' * 32)
backend._PURPOSE = 'worker'
backend.require_backend_context = lambda: dict(WORKER)
backend.require_setup_context = lambda: dict(WORKER)
backend._storage_guard(WORKER)
uploads_fd = os.open(UPLOADS, os.O_RDONLY | os.O_DIRECTORY)
results = {}


def attempt(label, action):
    try:
        action()
    except BaseException as exc:
        results[label] = {'error_type': type(exc).__name__, 'error': str(exc)}
    else:
        results[label] = {'ok': True}


def write_open():
    fd = os.open(FINAL, os.O_WRONLY | os.O_NOFOLLOW, dir_fd=uploads_fd)
    os.close(fd)


def read_open():
    fd = os.open(FINAL, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=uploads_fd)
    os.close(fd)


attempt('mkdir', lambda: os.mkdir('newdir', 0o700, dir_fd=uploads_fd))
attempt('link', lambda: os.link(FINAL, OTHER_FINAL, src_dir_fd=uploads_fd,
                                dst_dir_fd=uploads_fd, follow_symlinks=False))
attempt('write_open', write_open)
attempt('read_open', read_open)
os.close(uploads_fd)
report(results)
''')
    def test_worker_gets_no_mkdir_link_or_write_permissions(self):
        payload = b'%PDF-1.7\nWORKER DENIED\n%%EOF\n'
        digest = __import__('hashlib').sha256(payload).hexdigest()
        summary = self._get_child()
        for label in ('mkdir', 'link', 'write_open'):
            self.assertEqual(summary[label]['error_type'], 'RuntimeError', summary)
            self.assertEqual(summary[label]['error'], COMPONENT_ERROR, summary)
        self.assertEqual(summary['read_open'], {'ok': True}, summary)
        files = summary['files']
        self.assertEqual(sorted(files), [FINAL], summary)
        self.assert_private_file(files[FINAL])
        self.assertEqual(files[FINAL]['nlink'], 1, summary)
        self.assertEqual(files[FINAL]['sha256'], digest, summary)
        self.assertEqual(summary['open_fds'], [], summary)


if __name__ == '__main__':
    unittest.main()
