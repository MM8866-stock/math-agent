"""Offline contracts for the fixed import-source supply, without live ownership.

The positive case deliberately uses the REAL fixture builder, the REAL sealed
settings object and REAL files in a 0700 temporary directory. Only the live
setup grant/live recheck and the derived settings dictionary are substituted:
that substitution is a test seam, not controller authority and not evidence
that a real owned browser E2E run was authorized. No database, Redis, browser,
container or network is used.

Every test runs the subject in an isolated child interpreter (``-I -B``) so a
partial write, a raised exception or a leaked descriptor cannot contaminate
this process. Each child reports filesystem facts and audit observations as
JSON on stdout.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

from tests.offline_fork_runner import ModuleChildPrefetcher, run_isolated_python

_PREFETCHER = ModuleChildPrefetcher(
    __file__,
    skip_methods=("test_module_has_no_write_path_when_executed_as_a_script",),
)
if "pytest" in sys.modules:
    _prefetch_source_children = _PREFETCHER.pytest_fixture()


REPO = Path(__file__).resolve().parents[2]
SOURCE_NAME = 'import-source.pdf'
MANIFEST_NAME = 'import-source.json'
RUN_ID = 'a' * 32
ERROR = 'E2E_IMPORT_SOURCE: invalid or changed owned source context'


# The prelude arms the REAL isolated settings and substitutes ONLY the live
# authorization seam. It records opens/closes/writes/fsyncs without replacing
# the subject or the fixture builder.
PRELUDE = r'''
import hashlib
import json
import os
import stat
import sys
import types
from pathlib import Path
from types import MappingProxyType

sys.path[:0] = [str(ROOT / 'backend'), str(ROOT / 'scripts')]
BASE = Path(os.environ['SOURCE_TEST_ROOT'])
STORAGE = BASE / 'storage'
STORAGE.mkdir(mode=0o700)
RUN = BASE / 'run'
RUN.mkdir(mode=0o700)
(RUN / 'tmp').mkdir(mode=0o700)
RUN_ID = 'a' * 32


def _deny_network(event, args):
    if event.startswith(('socket.', 'subprocess.', 'os.exec', 'os.spawn')):
        raise AssertionError('forbidden operation during source write: ' + event)
    if event in ('os.system', 'os.fork', 'os.forkpty', 'os.posix_spawn'):
        raise AssertionError('forbidden operation during source write: ' + event)


sys.addaudithook(_deny_network)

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

backend._PURPOSE = 'setup'
GRANT = {
    'run_id': RUN_ID,
    'storage': str(STORAGE),
    'fake_cases': 'import_pipeline',
    'metadata': False,
    'auth_bypass': '0',
    'lifecycle_phase': 'setting-up',
    'root': str(RUN),
    'fake_port': 18080,
    'fake_url': 'http://127.0.0.1:18080/v1',
}
backend.require_setup_context = lambda: dict(GRANT)
backend.require_backend_context = lambda: dict(GRANT)
backend._settings = lambda _grant: dict(VALUES)

ERROR = 'E2E_IMPORT_SOURCE: invalid or changed owned source context'
EVENTS = []
EXTRA = {}
OPEN_FDS = []
CLOSED = []

_REAL_OPEN = os.open
_REAL_CLOSE = os.close


def _tracked_open(path, flags, mode=0o777, *, dir_fd=None):
    fd = _REAL_OPEN(path, flags, mode, dir_fd=dir_fd)
    if dir_fd is not None or flags & (os.O_DIRECTORY | os.O_CREAT | os.O_WRONLY | os.O_RDWR):
        OPEN_FDS.append(fd)
        EVENTS.append({'open_ino': os.fstat(fd).st_ino})
    return fd


def _tracked_close(fd):
    _REAL_CLOSE(fd)
    CLOSED.append(fd)
    if fd in OPEN_FDS:
        OPEN_FDS.remove(fd)


os.open = _tracked_open
os.close = _tracked_close


def _name_of(fd):
    info = os.fstat(fd)
    for name in os.listdir(STORAGE):
        try:
            other = os.lstat(STORAGE / name)
        except FileNotFoundError:
            continue
        if (other.st_dev, other.st_ino) == (info.st_dev, info.st_ino):
            return name
    return None


def _sizes():
    return {name: os.lstat(STORAGE / name).st_size for name in sorted(os.listdir(STORAGE))}


def _snapshot(directory=None):
    directory = STORAGE if directory is None else Path(directory)
    files = {}
    try:
        names = sorted(os.listdir(directory))
    except FileNotFoundError:
        return files
    for name in names:
        path = directory / name
        info = os.lstat(path)
        entry = {
            'mode': stat.S_IMODE(info.st_mode),
            'uid': info.st_uid,
            'nlink': info.st_nlink,
            'size': info.st_size,
            'symlink': stat.S_ISLNK(info.st_mode),
            'directory': stat.S_ISDIR(info.st_mode),
        }
        if stat.S_ISREG(info.st_mode):
            entry['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
            entry['ino'] = info.st_ino
        files[name] = entry
    return files


def _fake_fixture(value=b'%PDF-1.7\n%%EOF\n', error=None):
    fake = types.ModuleType('e2e_import_fixture')
    fake.calls = []
    fake.value = value
    fake.error = error

    class Fixture:
        def __init__(self, pdf):
            self.pdf_bytes = pdf

    def build():
        fake.calls.append(True)
        if fake.error is not None:
            raise fake.error
        return Fixture(fake.value)

    fake.build_import_fixture = build
    sys.modules['e2e_import_fixture'] = fake
    return fake


def _run():
    import e2e_import_source
    try:
        e2e_import_source.write_import_source()
    except Exception as exc:
        return {'error': str(exc), 'error_type': type(exc).__name__}
    return {'ok': True}


def _report(result):
    result['files'] = _snapshot()
    result['events'] = EVENTS
    result['open_fds'] = list(OPEN_FDS)
    result['closed_count'] = len(CLOSED)
    result['extra'] = EXTRA
    print(json.dumps(result, sort_keys=True))
'''


def _execute_source_child(body: str, prelude: str, timeout: int):
    with tempfile.TemporaryDirectory(prefix='mathagent-source-offline-') as directory:
        root = Path(os.path.realpath(directory))
        os.chmod(root, 0o700)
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
            'SOURCE_TEST_ROOT': str(root),
        }
        return run_isolated_python(
            source,
            cwd=str(root),
            env=env,
            timeout=timeout,
        )


class ImportSourceOfflineTests(unittest.TestCase):
    def _run_child(self, body, *, prelude=PRELUDE, timeout=240):
        completed = _PREFETCHER.run_cached(
            (body, prelude, timeout),
            lambda: _execute_source_child(body, prelude, timeout),
        )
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

    # -- shared assertions -------------------------------------------------

    def assert_fixed_error(self, summary):
        self.assertEqual(summary.get('error_type'), 'RuntimeError', summary)
        self.assertEqual(summary.get('error'), ERROR, summary)
        self.assertEqual(summary.get('open_fds', []), [], 'descriptors leaked: {}'.format(summary))

    def assert_empty_storage(self, summary):
        self.assertEqual(summary.get('files'), {}, summary)

    def assert_private_file(self, entry):
        self.assertFalse(entry['symlink'], entry)
        self.assertFalse(entry['directory'], entry)
        self.assertEqual(entry['mode'], 0o600, entry)
        self.assertEqual(entry['uid'], os.getuid(), entry)
        self.assertEqual(entry['nlink'], 1, entry)

    def assert_complete_output(self, summary, *, pdf_size, pdf_sha256):
        files = summary['files']
        self.assertEqual(sorted(files), [MANIFEST_NAME, SOURCE_NAME])
        self.assert_private_file(files[SOURCE_NAME])
        self.assert_private_file(files[MANIFEST_NAME])
        self.assertEqual(files[SOURCE_NAME]['size'], pdf_size)
        self.assertEqual(files[SOURCE_NAME]['sha256'], pdf_sha256)
        self.assertLessEqual(files[MANIFEST_NAME]['size'], 1024)
        self.assertGreaterEqual(files[MANIFEST_NAME]['size'], 1)

    def assert_manifest(self, manifest, *, pdf_size, pdf_sha256):
        self.assertEqual(sorted(manifest), [
            'filename', 'media_type', 'protocol', 'run_id', 'sha256', 'size_bytes',
        ])
        self.assertEqual(manifest['protocol'], 1)
        self.assertIs(type(manifest['protocol']), int)
        self.assertEqual(manifest['run_id'], RUN_ID)
        self.assertEqual(manifest['filename'], SOURCE_NAME)
        self.assertEqual(manifest['media_type'], 'application/pdf')
        self.assertEqual(manifest['size_bytes'], pdf_size)
        self.assertIs(type(manifest['size_bytes']), int)
        self.assertEqual(manifest['sha256'], pdf_sha256)

    # -- import-time inertness --------------------------------------------

    def test_module_import_is_inert_and_accepts_no_arguments(self):
        prelude = r'''
import json
import os
import sys
from pathlib import Path

sys.path[:0] = [str(ROOT / 'backend'), str(ROOT / 'scripts')]
ROOT_DIR = Path(os.environ['SOURCE_TEST_ROOT'])
EVENTS = []


def deny(event, args):
    if event.startswith(('socket.', 'subprocess.', 'os.exec', 'os.spawn')):
        raise AssertionError('forbidden during import: ' + event)
    if event in ('os.system', 'os.fork', 'os.forkpty', 'os.posix_spawn'):
        raise AssertionError('forbidden during import: ' + event)
    if event == 'open':
        flags = args[2] if isinstance(args[2], int) else 0
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
            EVENTS.append(('write', os.fsdecode(args[0])))


sys.addaudithook(deny)
import e2e_import_source

result = {
    'config_loaded': 'app.config' in sys.modules,
    'database_loaded': 'app.database' in sys.modules,
    'files': sorted(os.listdir(ROOT_DIR)),
    'write_events': EVENTS,
}
try:
    e2e_import_source.write_import_source('unexpected')
except TypeError:
    result['argument_accepted'] = False
else:
    result['argument_accepted'] = True
print(json.dumps(result, sort_keys=True))
'''
        summary = self._run_child('', prelude=prelude)
        self.assertFalse(summary['config_loaded'], summary)
        self.assertFalse(summary['database_loaded'], summary)
        self.assertEqual(summary['files'], [], summary)
        self.assertEqual(summary['write_events'], [], summary)
        self.assertFalse(summary['argument_accepted'], summary)

    def test_module_has_no_write_path_when_executed_as_a_script(self):
        with tempfile.TemporaryDirectory(prefix='mathagent-source-cli-') as directory:
            root = Path(os.path.realpath(directory))
            os.chmod(root, 0o700)
            env = {
                'PATH': os.defpath,
                'HOME': str(root),
                'TMPDIR': str(root),
                'LANG': 'en_US.UTF-8',
                'PYTHONDONTWRITEBYTECODE': '1',
            }
            completed = subprocess.run(
                [sys.executable, '-B', '-m', 'e2e_import_source'],
                cwd=str(REPO / 'scripts'),
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(completed.stdout, '', completed.stdout)
            self.assertEqual(completed.stderr, '', completed.stderr)
            self.assertEqual(os.listdir(root), [], 'script mode wrote into HOME/TMPDIR')

    # -- real fixture, real files -----------------------------------------

    def test_success_writes_real_fixture_bytes_and_exact_manifest(self):
        body = r'''
from e2e_import_fixture import build_import_fixture

expected = build_import_fixture()
REAL_WRITE = os.write


def write(fd, data):
    if not any(event.get('first_write') for event in EVENTS):
        EVENTS.append({
            'first_write': True,
            'names': sorted(os.listdir(STORAGE)),
            'sizes': _sizes(),
        })
    name = _name_of(fd)
    count = REAL_WRITE(fd, memoryview(data))
    EVENTS.append({'write': count, 'name': name, 'sizes': _sizes()})
    return count


os.write = write
REAL_FSYNC = os.fsync


def fsync(fd):
    info = os.fstat(fd)
    kind = 'directory' if stat.S_ISDIR(info.st_mode) else _name_of(fd)
    result = REAL_FSYNC(fd)
    EVENTS.append({'fsync': kind, 'sizes': _sizes()})
    return result


os.fsync = fsync
result = _run()
result['expected'] = {
    'sha256': hashlib.sha256(expected.pdf_bytes).hexdigest(),
    'size': len(expected.pdf_bytes),
}
if (STORAGE / 'import-source.json').is_file():
    raw = (STORAGE / 'import-source.json').read_bytes()
    result['manifest_raw'] = raw.decode('utf-8')
    result['manifest'] = json.loads(raw)
    result['pdf_sha256'] = hashlib.sha256(
        (STORAGE / 'import-source.pdf').read_bytes()).hexdigest()
    result['manifest_has_storage_path'] = str(BASE) in result['manifest_raw']
    import pymupdf
    with pymupdf.open(stream=(STORAGE / 'import-source.pdf').read_bytes(),
                      filetype='pdf') as document:
        result['pdf_pages'] = len(document)
_report(result)
'''
        summary = self._run_child(body)
        self.assertTrue(summary.get('ok'), summary)
        expected = summary['expected']
        self.assert_complete_output(
            summary, pdf_size=expected['size'], pdf_sha256=expected['sha256'])
        self.assertEqual(summary['pdf_sha256'], expected['sha256'])
        self.assertEqual(summary['pdf_pages'], 1)
        manifest = summary['manifest']
        self.assert_manifest(
            manifest, pdf_size=expected['size'], pdf_sha256=expected['sha256'])
        # Canonical, sorted, whitespace-free, ASCII JSON, at most 1024 bytes.
        self.assertEqual(
            summary['manifest_raw'],
            json.dumps(manifest, sort_keys=True, separators=(',', ':'), ensure_ascii=True),
        )
        self.assertLessEqual(len(summary['manifest_raw'].encode('utf-8')), 1024)
        self.assertNotIn('unit-only', summary['manifest_raw'])
        self.assertFalse(summary['manifest_has_storage_path'], summary)
        # Both outputs were exclusively reserved before any content was written.
        first = next(event for event in summary['events'] if event.get('first_write'))
        self.assertEqual(first['names'], [MANIFEST_NAME, SOURCE_NAME])
        self.assertEqual(first['sizes'], {MANIFEST_NAME: 0, SOURCE_NAME: 0})
        # Every write targets one of the two files and stays within its length.
        for event in summary['events']:
            if 'write' in event:
                self.assertIn(event['name'], (MANIFEST_NAME, SOURCE_NAME))
                self.assertGreaterEqual(event['write'], 1)
        # Each file is fsynced only when its complete content is present, and a
        # directory fsync follows both.
        fsyncs = [event for event in summary['events'] if 'fsync' in event]
        self.assertGreaterEqual(len(fsyncs), 3)
        self.assertEqual(fsyncs[-1]['fsync'], 'directory')
        self.assertEqual(fsyncs[-1]['sizes'], {
            MANIFEST_NAME: summary['files'][MANIFEST_NAME]['size'],
            SOURCE_NAME: expected['size'],
        })
        for name in (SOURCE_NAME, MANIFEST_NAME):
            matching = [event for event in fsyncs if event['fsync'] == name]
            self.assertTrue(matching, 'no fsync for ' + name)
            self.assertEqual(matching[-1]['sizes'][name], summary['files'][name]['size'])
        self.assertEqual(summary['open_fds'], [])
        self.assertGreaterEqual(summary['closed_count'], 3)

    # -- authority and identity gates -------------------------------------

    def test_no_live_setup_claim_fails_before_the_builder(self):
        body = r'''
fake = _fake_fixture()


def denied():
    raise RuntimeError('E2E_CONTROL: no live setup grant')


backend.require_setup_context = denied
result = _run()
result['builder_calls'] = len(fake.calls)
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assert_empty_storage(summary)
        self.assertEqual(summary['builder_calls'], 0, summary)

    def test_wrong_purpose_case_metadata_or_run_id_is_rejected_before_builder(self):
        body = r'''
fake = _fake_fixture()
results = {}


def reset():
    backend._PURPOSE = 'setup'
    GRANT.update(run_id=RUN_ID, fake_cases='import_pipeline',
                 metadata=False, auth_bypass='0')


def attempt(label, mutate):
    reset()
    mutate()
    outcome = _run()
    outcome['builder_calls'] = len(fake.calls)
    outcome['files'] = _snapshot()
    results[label] = outcome


attempt('purpose', lambda: setattr(backend, '_PURPOSE', 'api'))
attempt('case', lambda: GRANT.update(fake_cases='other'))
attempt('metadata', lambda: GRANT.update(metadata=True))
attempt('bypass', lambda: GRANT.update(auth_bypass='1'))
attempt('run_id_upper', lambda: GRANT.update(run_id='A' * 32))
attempt('run_id_type', lambda: GRANT.update(run_id=123))
print(json.dumps(results, sort_keys=True))
'''
        summary = self._run_child(body)
        for label, outcome in summary.items():
            with self.subTest(label=label):
                self.assert_fixed_error(outcome)
                self.assertEqual(outcome['files'], {})
                self.assertEqual(outcome['builder_calls'], 0)

    def test_seal_must_be_the_mapping_proxy_of_the_derived_settings(self):
        body = r'''
fake = _fake_fixture()
real_current = _isolated_settings.current
sealed = real_current()
results = {}


def attempt(label, replacement):
    _isolated_settings.current = replacement
    outcome = _run()
    outcome['builder_calls'] = len(fake.calls)
    outcome['files'] = _snapshot()
    results[label] = outcome
    _isolated_settings.current = real_current


attempt('plain_dict', lambda: dict(VALUES))
attempt('changed_values', lambda: MappingProxyType(dict(VALUES, ENV='other')))
print(json.dumps(results, sort_keys=True))
'''
        summary = self._run_child(body)
        for label, outcome in summary.items():
            with self.subTest(label=label):
                self.assert_fixed_error(outcome)
                self.assert_empty_storage(outcome)
                self.assertEqual(outcome['builder_calls'], 0)

    def test_changed_scope_or_revoked_live_setup_is_rejected_before_builder(self):
        body = r'''
fake = _fake_fixture()
results = {}


def attempt(label, factory):
    backend.require_setup_context = factory()
    outcome = _run()
    outcome['builder_calls'] = len(fake.calls)
    outcome['files'] = _snapshot()
    results[label] = outcome
    backend.require_setup_context = lambda: dict(GRANT)


def changed_scope():
    state = {'calls': 0}

    def renewed():
        state['calls'] += 1
        if state['calls'] == 1:
            return dict(GRANT)
        return dict(GRANT, run_id='b' * 32)

    return renewed


def revoked_live():
    state = {'calls': 0}

    def renewed():
        state['calls'] += 1
        if state['calls'] == 1:
            return dict(GRANT)
        raise RuntimeError('E2E_CONTROL: live setup closed')

    return renewed


attempt('scope', changed_scope)
attempt('revoked', revoked_live)
print(json.dumps(results, sort_keys=True))
'''
        summary = self._run_child(body)
        for label, outcome in summary.items():
            with self.subTest(label=label):
                self.assert_fixed_error(outcome)
                self.assert_empty_storage(outcome)
                self.assertEqual(outcome['builder_calls'], 0)

    # -- generated bytes ---------------------------------------------------

    def test_invalid_oversized_or_failed_generation_is_rejected_before_reserving(self):
        body = r'''
fake = _fake_fixture()
results = {}
variants = {
    'empty': (b'', None),
    'not_bytes': ('pdf', None),
    'header_only': (b'%PDF-1.7\n', None),
    'eof_only': (b'%%EOF', None),
    'oversize': (b'%PDF-' + b'x' * (2 * 1024 * 1024), None),
    'builder_error': (b'', RuntimeError('private fixture detail')),
}
for label, (value, error) in variants.items():
    fake.value = value
    fake.error = error
    outcome = _run()
    outcome['builder_calls'] = len(fake.calls)
    outcome['files'] = _snapshot()
    results[label] = outcome
print(json.dumps(results, sort_keys=True))
'''
        summary = self._run_child(body)
        for label, outcome in summary.items():
            with self.subTest(label=label):
                self.assert_fixed_error(outcome)
                self.assert_empty_storage(outcome)
                self.assertGreaterEqual(outcome['builder_calls'], 1)
        self.assertNotIn('private fixture detail', summary['builder_error']['error'])

    def test_exact_two_mib_pdf_is_accepted(self):
        body = r'''
fake = _fake_fixture()
pdf = b'%PDF-' + b'x' * (2 * 1024 * 1024 - len(b'%PDF-') - len(b'%%EOF')) + b'%%EOF'
assert len(pdf) == 2 * 1024 * 1024
fake.value = pdf
fake.error = None
result = _run()
if (STORAGE / 'import-source.json').is_file():
    result['manifest'] = json.loads((STORAGE / 'import-source.json').read_text())
_report(result)
'''
        summary = self._run_child(body)
        self.assertTrue(summary.get('ok'), summary)
        self.assert_complete_output(
            summary,
            pdf_size=2 * 1024 * 1024,
            pdf_sha256=summary['files'][SOURCE_NAME]['sha256'],
        )
        self.assert_manifest(
            summary['manifest'],
            pdf_size=2 * 1024 * 1024,
            pdf_sha256=summary['files'][SOURCE_NAME]['sha256'],
        )
        self.assertEqual(summary['files'][MANIFEST_NAME]['size'], len(
            json.dumps(summary['manifest'], sort_keys=True, separators=(',', ':')).encode()))

    def test_ascii_whitespace_after_eof_marker_is_accepted(self):
        body = r'''
fake = _fake_fixture(b'%PDF-1.7\n%%EOF \r\n\t')
result = _run()
if (STORAGE / 'import-source.json').is_file():
    result['manifest'] = json.loads((STORAGE / 'import-source.json').read_text())
_report(result)
'''
        summary = self._run_child(body)
        self.assertTrue(summary.get('ok'), summary)
        pdf = b'%PDF-1.7\n%%EOF \r\n\t'
        self.assert_complete_output(
            summary,
            pdf_size=len(pdf),
            pdf_sha256=summary['files'][SOURCE_NAME]['sha256'],
        )
        self.assert_manifest(
            summary['manifest'],
            pdf_size=len(pdf),
            pdf_sha256=summary['files'][SOURCE_NAME]['sha256'],
        )

    # -- no overwrite / no unlink -----------------------------------------

    def test_existing_source_file_is_never_overwritten_or_removed(self):
        body = r'''
(STORAGE / 'import-source.pdf').write_bytes(b'EXISTING-PDF')
os.chmod(STORAGE / 'import-source.pdf', 0o600)
result = _run()
result['existing'] = (STORAGE / 'import-source.pdf').read_bytes().hex()
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assertEqual(summary['existing'], b'EXISTING-PDF'.hex())
        self.assertEqual(sorted(summary['files']), [SOURCE_NAME])
        self.assertEqual(summary['files'][SOURCE_NAME]['size'], len(b'EXISTING-PDF'))

    def test_existing_manifest_is_never_overwritten_or_removed(self):
        body = r'''
(STORAGE / 'import-source.json').write_bytes(b'{"existing":true}')
os.chmod(STORAGE / 'import-source.json', 0o600)
result = _run()
result['existing'] = (STORAGE / 'import-source.json').read_bytes().hex()
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assertEqual(summary['existing'], b'{"existing":true}'.hex())
        self.assertEqual(sorted(summary['files']), [MANIFEST_NAME, SOURCE_NAME])
        # The PDF was reserved first and is retained as partial evidence.
        self.assertEqual(summary['files'][SOURCE_NAME]['size'], 0)
        self.assertEqual(summary['files'][MANIFEST_NAME]['size'], len(b'{"existing":true}'))

    def test_symlinked_storage_is_rejected_without_writing_the_target(self):
        body = r'''
real = BASE / 'real-storage'
real.mkdir(mode=0o700)
os.rmdir(STORAGE)
os.symlink(real, STORAGE)
result = _run()
result['real_files'] = _snapshot(real)
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assert_empty_storage(summary)
        self.assertEqual(summary['real_files'], {})
        self.assertTrue(summary['files'] == {} or all(
            entry['symlink'] for entry in summary['files'].values()))

    def test_symlinked_source_or_manifest_is_rejected_and_retained(self):
        body = r'''
target = BASE / 'target.pdf'
target.write_bytes(b'%PDF-1.7\n%%EOF\n')
os.chmod(target, 0o600)
os.symlink(target, STORAGE / 'import-source.pdf')
result = _run()
result['target'] = target.read_bytes().hex()
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assertEqual(summary['target'], b'%PDF-1.7\n%%EOF\n'.hex())
        self.assertTrue(summary['files'][SOURCE_NAME]['symlink'], summary)
        self.assertEqual(summary['files'][SOURCE_NAME]['uid'], os.getuid())

        body = r'''
target = BASE / 'target.json'
target.write_bytes(b'{}')
os.chmod(target, 0o600)
os.symlink(target, STORAGE / 'import-source.json')
result = _run()
result['target'] = target.read_bytes().hex()
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assertEqual(summary['target'], b'{}'.hex())
        self.assertTrue(summary['files'][MANIFEST_NAME]['symlink'], summary)
        self.assertEqual(summary['files'][SOURCE_NAME]['size'], 0)

    # -- permissions, ownership, links ------------------------------------

    def test_storage_must_be_0700_and_owned(self):
        body = r'''
fake = _fake_fixture()
os.chmod(STORAGE, 0o755)
result = _run()
result['builder_calls'] = len(fake.calls)
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assert_empty_storage(summary)
        self.assertEqual(summary['builder_calls'], 1, summary)

        body = r'''
fake = _fake_fixture()
real_lstat = Path.lstat


def lstat(self):
    info = real_lstat(self)
    if self == STORAGE:
        values = list(info)
        values[4] = info.st_uid + 1
        return os.stat_result(values)
    return info


Path.lstat = lstat
result = _run()
result['builder_calls'] = len(fake.calls)
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assert_empty_storage(summary)

    def test_file_mode_is_rechecked_after_content_is_written(self):
        body = r'''
fake = _fake_fixture()
REAL_WRITE = os.write
state = {'done': False}


def write(fd, data):
    name = _name_of(fd)
    count = REAL_WRITE(fd, memoryview(data))
    if not state['done'] and name == 'import-source.pdf':
        state['done'] = True
        os.chmod(STORAGE / 'import-source.pdf', 0o644)
    return count


os.write = write
result = _run()
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assertEqual(summary['files'][SOURCE_NAME]['mode'], 0o644)
        self.assertGreater(summary['files'][SOURCE_NAME]['size'], 0)
        self.assertEqual(summary['files'][MANIFEST_NAME]['size'], 0)

    def test_hardlinked_output_is_rejected_and_both_names_retained(self):
        body = r'''
fake = _fake_fixture()
REAL_WRITE = os.write
state = {'done': False}


def write(fd, data):
    name = _name_of(fd)
    count = REAL_WRITE(fd, memoryview(data))
    if not state['done'] and name == 'import-source.pdf':
        state['done'] = True
        os.link(STORAGE / 'import-source.pdf', STORAGE / 'import-source.link')
    return count


os.write = write
result = _run()
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assertIn('import-source.link', summary['files'])
        self.assertEqual(summary['files'][SOURCE_NAME]['ino'],
                         summary['files']['import-source.link']['ino'])
        self.assertEqual(summary['files'][SOURCE_NAME]['nlink'], 2)
        self.assertGreater(summary['files'][SOURCE_NAME]['size'], 0)

    def test_synthetic_uid_mismatch_is_rejected(self):
        # A non-root process cannot create a foreign-owned file; the named stat
        # result is adjusted so the ownership branch itself is exercised.
        body = r'''
fake = _fake_fixture()
REAL_STAT = os.stat


def fake_stat(path, *, dir_fd=None, follow_symlinks=True):
    info = REAL_STAT(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
    if dir_fd is not None and path == 'import-source.pdf':
        values = list(info)
        values[4] = info.st_uid + 1
        return os.stat_result(values)
    return info


os.stat = fake_stat
result = _run()
result['synthetic_uid'] = True
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assertEqual(sorted(summary['files']), [SOURCE_NAME])
        self.assertEqual(summary['files'][SOURCE_NAME]['size'], 0)

    # -- inode / directory identity replacement ---------------------------

    def test_replaced_storage_directory_is_rejected_and_partial_output_kept(self):
        body = r'''
fake = _fake_fixture()
REAL_WRITE = os.write
moved = BASE / 'moved-storage'
state = {'done': False}


def write(fd, data):
    name = _name_of(fd)
    count = REAL_WRITE(fd, memoryview(data))
    if not state['done'] and name == 'import-source.pdf':
        state['done'] = True
        os.rename(STORAGE, moved)
        STORAGE.mkdir(mode=0o700)
    return count


os.write = write
result = _run()
EXTRA['moved'] = _snapshot(moved)
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assertEqual(summary['files'], {})
        moved = summary['extra']['moved']
        self.assertEqual(sorted(moved), [MANIFEST_NAME, SOURCE_NAME])
        self.assertGreater(moved[SOURCE_NAME]['size'], 0)
        self.assertEqual(moved[MANIFEST_NAME]['size'], 0)

    def test_replaced_source_inode_is_rejected_and_both_files_kept(self):
        body = r'''
fake = _fake_fixture()
REAL_WRITE = os.write
state = {'done': False}


def write(fd, data):
    name = _name_of(fd)
    count = REAL_WRITE(fd, memoryview(data))
    if not state['done'] and name == 'import-source.pdf':
        state['done'] = True
        os.rename(STORAGE / 'import-source.pdf', STORAGE / 'import-source.old')
        (STORAGE / 'import-source.pdf').write_bytes(b'REPLACED')
        os.chmod(STORAGE / 'import-source.pdf', 0o600)
    return count


os.write = write
result = _run()
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assertEqual(sorted(summary['files']),
                         ['import-source.json', 'import-source.old', 'import-source.pdf'])
        self.assertEqual(summary['files'][SOURCE_NAME]['sha256'],
                         hashlib.sha256(b'REPLACED').hexdigest())
        self.assertGreater(summary['files']['import-source.old']['size'], 0)
        self.assertNotEqual(summary['files'][SOURCE_NAME]['ino'],
                            summary['files']['import-source.old']['ino'])

    # -- short writes and sync ordering -----------------------------------

    def test_short_writes_are_completed_byte_for_byte(self):
        body = r'''
fake = _fake_fixture()
REAL_WRITE = os.write


def write(fd, data):
    count = REAL_WRITE(fd, memoryview(data)[:3])
    EVENTS.append({'write': count, 'name': _name_of(fd), 'sizes': _sizes()})
    return count


os.write = write
result = _run()
if (STORAGE / 'import-source.json').is_file():
    result['manifest'] = json.loads((STORAGE / 'import-source.json').read_text())
_report(result)
'''
        summary = self._run_child(body)
        self.assertTrue(summary.get('ok'), summary)
        expected = summary['files'][SOURCE_NAME]
        self.assert_complete_output(
            summary, pdf_size=expected['size'], pdf_sha256=expected['sha256'])
        self.assert_manifest(
            summary['manifest'],
            pdf_size=expected['size'],
            pdf_sha256=expected['sha256'],
        )
        self.assertGreaterEqual(
            len([event for event in summary['events'] if 'write' in event]), 3)

    def test_zero_write_count_is_rejected(self):
        body = r'''
fake = _fake_fixture()
REAL_WRITE = os.write


def zero(fd, data):
    return 0


os.write = zero
result = _run()
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assertEqual(sorted(summary['files']), [MANIFEST_NAME, SOURCE_NAME])
        self.assertEqual(summary['files'][SOURCE_NAME]['size'], 0)
        self.assertEqual(summary['files'][MANIFEST_NAME]['size'], 0)

    def test_over_reported_write_count_is_rejected(self):
        body = r'''
fake = _fake_fixture()
REAL_WRITE = os.write


def over(fd, data):
    return len(data) + 1


os.write = over
result = _run()
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assertEqual(sorted(summary['files']), [MANIFEST_NAME, SOURCE_NAME])
        self.assertEqual(summary['files'][SOURCE_NAME]['size'], 0)
        self.assertEqual(summary['files'][MANIFEST_NAME]['size'], 0)

    def test_revocation_after_a_partial_write_stops_and_retains_evidence(self):
        body = r'''
fake = _fake_fixture(b'%PDF-' + b'x' * 500 + b'%%EOF')
REVOKED = {'value': False}
REAL_WRITE = os.write


def renewed():
    if REVOKED['value']:
        raise RuntimeError('E2E_CONTROL: live setup closed')
    return dict(GRANT)


backend.require_setup_context = renewed


def write(fd, data):
    count = REAL_WRITE(fd, memoryview(data)[:100])
    REVOKED['value'] = True
    return count


os.write = write
result = _run()
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assertEqual(summary['files'][SOURCE_NAME]['size'], 100)
        self.assertEqual(summary['files'][MANIFEST_NAME]['size'], 0)
        self.assertEqual(summary['open_fds'], [])

    def test_seal_revocation_after_directory_sync_is_detected_before_return(self):
        body = r'''
fake = _fake_fixture()
SEALED = _isolated_settings.current()
FLIP = {'value': False}


def current():
    return MappingProxyType(dict(VALUES)) if FLIP['value'] else SEALED


_isolated_settings.current = current
REAL_FSYNC = os.fsync


def fsync(fd):
    result = REAL_FSYNC(fd)
    if stat.S_ISDIR(os.fstat(fd).st_mode):
        FLIP['value'] = True
    return result


os.fsync = fsync
result = _run()
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        files = summary['files']
        self.assertEqual(sorted(files), [MANIFEST_NAME, SOURCE_NAME])
        self.assertGreater(files[SOURCE_NAME]['size'], 0)
        self.assertGreater(files[MANIFEST_NAME]['size'], 0)
        self.assertEqual(summary['open_fds'], [])

    def test_file_identity_is_rechecked_after_the_final_directory_sync(self):
        # Regression: a source that changes after the directory fsync must not be
        # reported as a successful supply.
        body = r'''
fake = _fake_fixture()
REAL_FSYNC = os.fsync


def fsync(fd):
    result = REAL_FSYNC(fd)
    if stat.S_ISDIR(os.fstat(fd).st_mode):
        os.truncate(STORAGE / 'import-source.json', 0)
    return result


os.fsync = fsync
result = _run()
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assertEqual(summary['files'][MANIFEST_NAME]['size'], 0)
        self.assertGreater(summary['files'][SOURCE_NAME]['size'], 0)

    # -- real cooperative guard seam --------------------------------------

    def test_real_storage_guard_wraps_the_write_with_live_authority(self):
        body = r'''
fake = _fake_fixture()
calls = []


def require():
    calls.append(True)
    return dict(GRANT)


backend.require_backend_context = require
backend._storage_guard(GRANT)
result = _run()
result['guard_calls'] = len(calls)
if (STORAGE / 'import-source.json').is_file():
    result['manifest'] = json.loads((STORAGE / 'import-source.json').read_text())
_report(result)
'''
        summary = self._run_child(body)
        self.assertTrue(summary.get('ok'), summary)
        self.assertGreaterEqual(summary['guard_calls'], 4, summary)
        expected = summary['files'][SOURCE_NAME]
        self.assert_complete_output(
            summary, pdf_size=expected['size'], pdf_sha256=expected['sha256'])
        self.assert_manifest(
            summary['manifest'],
            pdf_size=expected['size'],
            pdf_sha256=expected['sha256'],
        )

    def test_real_storage_guard_denial_leaves_no_output(self):
        body = r'''
fake = _fake_fixture()
calls = []


def require():
    calls.append(True)
    if len(calls) > 1:
        raise RuntimeError('E2E_CONTROL: storage authority closed')
    return dict(GRANT)


backend.require_backend_context = require
backend._storage_guard(GRANT)
result = _run()
result['guard_calls'] = len(calls)
_report(result)
'''
        summary = self._run_child(body)
        self.assert_fixed_error(summary)
        self.assert_empty_storage(summary)
        self.assertEqual(summary['guard_calls'], 2, summary)
        self.assertEqual(summary['open_fds'], [])


if __name__ == '__main__':
    unittest.main()
