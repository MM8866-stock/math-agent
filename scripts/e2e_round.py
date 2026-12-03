"""Python-owned E2E round lifecycle; importing this module allocates nothing.

The public CLI remains gated in e2e_control. These components do not recover an
owner from disk and never release a durable lease, remove a run tree, pull an
image or print child output. Process-group containment is cooperative, not an OS
sandbox: uncertain spawn/termination and UNKNOWN infrastructure are retained.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import secrets
import selectors
import signal
import socket
import stat
import subprocess
import threading
import time

from e2e_capability import LiveInfraAuthority
from e2e_infra import ImagePin, Platform, ResourceIntent, ResourceState
from e2e_infra_docker import DockerInfraAdapter, FileJournal, UnixDockerEngine
from e2e_takeover_protocol import TakeoverEvidenceCache

SETUP_TIMEOUT = 180.0
READINESS_TIMEOUT = 60.0
BUILD_TIMEOUT = 300.0
PLAYWRIGHT_TIMEOUT = 300.0
STOP_TIMEOUT = 5.0
CLEANUP_TIMEOUT = 60.0
_MAX_LINE = 8192
# Only these immutable categories may survive bounded child-output consumption.
# Neither the matching text nor an arbitrary child-provided value is retained.
_PLAYWRIGHT_FAILURES = (
    ('takeover-evidence-timeout', b'IMPORT_PIPELINE: takeover evidence did not reach the expected phase'),
    ('takeover-evidence-invalid', b'E2E_CONTROL: invalid takeover evidence'),
    ('control-refused', b'E2E_CONTROL:'),
    ('frontend-capability-rejected', b'live frontend capability was rejected'),
    ('frontend-context-mismatch', b'frontend process does not match the exact non-private context'),
    ('durable-lease-invalid', b'invalid durable lease'),
    ('module-not-found', b'Cannot find module'),
    ('module-not-found', b'ERR_MODULE_NOT_FOUND'),
    ('module-format', b'ERR_REQUIRE_ESM'),
    ('browser-not-installed', b"Executable doesn't exist"),
    ('webserver-start-failed', b'Process from config.webServer'),
)


_TAKEOVER_CHECKPOINTS = {
    b'OWNED_TAKEOVER_CHECKPOINT:' + phase.encode('ascii'): phase
    for phase in ('sign-in', 'upload', 'review-pending', 'takeover-proof',
                  'review-approval', 'formal-proof', 'formal-read')
}


def _observe_takeover_cache(supervisor) -> str:
    """Sample one fixed phase without waiting for a busy supervisor."""
    try:
        lock = supervisor._state_lock
        if not lock.acquire(blocking=False):
            return 'unavailable'
        try:
            cache = supervisor._takeover_evidence
            if supervisor.phase == 'ready' and type(cache) is TakeoverEvidenceCache:
                proof = cache.snapshot()
                if proof is None:
                    return 'pending'
                phase = proof.get('phase') if type(proof) is dict else None
                if type(phase) is not str:
                    return 'unavailable'
                if phase == 'takeover_complete':
                    return 'takeover-complete'
                if phase == 'formal_complete':
                    return 'formal-complete'
        finally:
            lock.release()
    except BaseException:
        # Observation must not replace the existing failure or skip teardown.
        pass
    return 'unavailable'


class RoundError(RuntimeError):
    """Only fixed messages may cross the owner diagnostic boundary."""


class _Interrupted(RoundError):
    def __init__(self, signum: int):
        self.signum = signum
        super().__init__('Controlled round interrupted')


@dataclass(frozen=True, slots=True)
class RoundOptions:
    docker_socket: str
    platform: Platform
    postgres_image: ImagePin
    redis_image: ImagePin
    python: str
    node: str
    auth_bypass: str
    fake_port: int
    fake_cases: str


def _require(condition: bool, message: str = 'Controlled round input rejected') -> None:
    if not condition:
        raise RoundError(message)


def _absolute(value: object) -> Path:
    _require(type(value) is str and value.startswith('/') and '\x00' not in value)
    path = Path(value)
    _require(str(path) == value and '..' not in path.parts)
    return path


def _executable(value: object) -> str:
    path = _absolute(value)
    _require(path.is_file() and os.access(path, os.X_OK), 'Explicit executable is not usable')
    # Do NOT resolve: a venv Python symlink must retain its pyvenv.cfg context.
    return str(path)


def validate_options(args, *, repo: Path) -> RoundOptions:
    """Read-only preflight, before gate/lease/ports/copy/Engine/process effects."""
    _require(args is not None and getattr(args, 'metadata', None) is False,
             'Metadata/fake-model lifecycle is not wired; only authentication is supported')
    _require(not any(getattr(args, key, None) for key in ('database_async', 'database_sync', 'redis')),
             'Caller-supplied database and Redis targets are not accepted')
    try:
        platform = Platform(args.platform)
        postgres = ImagePin(args.postgres_image, platform)
        redis = ImagePin(args.redis_image, platform)
        _require(postgres != redis)
        docker = _absolute(args.docker_socket)
        _require(stat.S_ISSOCK(docker.stat().st_mode), 'Explicit local Docker socket is not usable')
        python, node = _executable(args.python), _executable(args.node)
        _require(type(args.auth_bypass) is str and args.auth_bypass == '0',
                 'Authentication-only lifecycle requires authentication bypass to be disabled')
        _require(type(args.fake_port) is int and 1024 <= args.fake_port <= 65535
                 and args.fake_port not in (3000, 8000))
        _require(type(args.fake_cases) is str
                 and re.fullmatch(r'[a-z][a-z0-9_]*(?:,[a-z][a-z0-9_]*)*', args.fake_cases) is not None)
        dependencies = repo / 'frontend' / 'node_modules'
        _require(dependencies.is_dir() and not dependencies.is_symlink(),
                 'Frontend dependencies must belong to this checkout')
        for relative in ('@playwright/test/cli.js', 'next/dist/bin/next'):
            entry = dependencies / relative
            _require(entry.is_file() and dependencies.resolve() in entry.resolve().parents,
                     'Frontend executable dependency escapes this checkout')
        return RoundOptions(str(docker), platform, postgres, redis, python, node,
                            args.auth_bypass, args.fake_port, args.fake_cases)
    except (AttributeError, OSError, ValueError, TypeError):
        raise RoundError('Explicit round options could not be validated') from None


def _emit(stage: str, run_id: str, **public) -> None:
    # Call sites provide only fixed phases, run-id, owned paths and class names.
    try:
        print(json.dumps(dict(stage=stage, run_id=run_id, **public)), flush=True)
    except (OSError, ValueError):
        pass  # A closed diagnostic pipe must never interrupt revocation/cleanup.


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@contextmanager
def _signals():
    _require(threading.current_thread() is threading.main_thread(),
             'Round owner must install its main-thread signal boundary')
    previous = {}
    state = {'teardown': False}

    def interrupt(signum, _frame):
        if not state['teardown']:
            raise _Interrupted(signum)

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous[signum] = signal.signal(signum, interrupt)
        yield state
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


@contextmanager
def _cleanup_deadline():
    # Adapter calls are individually bounded too, but a complete exact-ID
    # cleanup must have a total bound. Interruption reaches adapter's UNKNOWN
    # path; never retry the partially attempted cleanup.
    _require(hasattr(signal, 'setitimer') and signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0),
             'An exclusive cleanup deadline could not be installed')
    previous = signal.getsignal(signal.SIGALRM)

    def expired(_signum, _frame):
        raise RoundError('Exact infrastructure cleanup deadline exceeded')

    signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, CLEANUP_TIMEOUT)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, previous)


@contextmanager
def _frontend_port():
    # Next cannot adopt this descriptor. Keep port 3000 reserved until immediately
    # before Playwright starts Next; its reuseExistingServer=False is still vital
    # for the unavoidable release-to-Next-bind race. Never kill a port owner.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
        reservation.set_inheritable(False)
        reservation.bind(('127.0.0.1', 3000))
        yield reservation


def run_owned(args, *, control) -> int:
    """Called only while the controller holds its lifecycle gate; lease persists."""
    options = validate_options(args, repo=control.REPO)
    _require(control.RUNTIME_READY is True, 'Controlled runtime gate is closed')
    run_id = secrets.token_hex(16)
    tokens = control._new_tokens()
    # Atomic mkdir is the durable host-wide exclusion, before ANY round effects.
    control.LEASE_ROOT.mkdir(mode=0o700)
    control._owned_directory(control.LEASE_ROOT)
    control._write_new(control.LEASE_ROOT / 'lease.json', {
        'protocol': control.PROTOCOL, 'run_id': run_id, 'repo': str(control.REPO),
        'token_hashes': control._token_hashes(tokens),
    })
    _fsync_directory(control.LEASE_ROOT)
    _fsync_directory(control.TEMP_ROOT)
    authority = None
    journal = None
    delegated_teardown = False
    stage = 'lease-acquired'
    result = 1
    with _signals() as signal_state, ExitStack() as stack:
        try:
            root = control.TEMP_ROOT / ('math-agent-e2e-' + run_id)
            root.mkdir(mode=0o700)
            for name in ('home', 'tmp', 'storage', 'frontend', 'output'):
                (root / name).mkdir(mode=0o700)
            control._write_new(root / 'owner.json', {
                'protocol': control.PROTOCOL, 'run_id': run_id, 'repo': str(control.REPO),
            })
            _fsync_directory(root)
            context = {
                'repo': str(control.REPO), 'root': str(root), 'storage': str(root / 'storage'),
                'queue': 'metadata-analysis-e2e-' + run_id, 'auth_bypass': options.auth_bypass,
                'metadata': False, 'fake_url': f'http://127.0.0.1:{options.fake_port}/v1',
                'fake_port': options.fake_port, 'fake_cases': options.fake_cases,
                'python': options.python, 'node': options.node,
            }
            control.validate_owned_paths(dict(context, run_id=run_id))
            stage = 'reserve-ipv6-loopback-endpoints'
            stack.enter_context(control._ipv6_loopback_fence())
            stage = 'reserve-api-listener'
            api_listener = stack.enter_context(control._owned_api_listener())
            stage = 'reserve-frontend-endpoint'
            frontend_reservation = stack.enter_context(_frontend_port())
            stage = 'copy-controlled-frontend'
            control._copy_frontend(root / 'frontend')
            journal_directory = control.LEASE_ROOT / 'infra'
            journal_directory.mkdir(mode=0o700)
            _fsync_directory(control.LEASE_ROOT)
            journal = FileJournal(str(journal_directory))
            adapter = DockerInfraAdapter(UnixDockerEngine(options.docker_socket), journal)
            intent = ResourceIntent(1, run_id, secrets.token_hex(32), options.platform,
                                    options.postgres_image, options.redis_image,
                                    'e2e_user', 'questionbank_e2e', 15)
            _emit('provisioning', run_id, root=str(root), journal_directory=str(journal_directory))
            stage = 'create-dedicated-infrastructure'
            owned = adapter.create(intent)
            authority = LiveInfraAuthority(adapter, owned)
            stage = 'python-owned-children'
            # launch_round owns revoke/stop/cleanup from this point, including
            # construction or first-spawn failure. No second cleanup attempt.
            delegated_teardown = True
            result = control._launch_round(context, args, tokens, api_listener,
                                           authority=authority,
                                           frontend_reservation=frontend_reservation)
        except BaseException as error:
            signal_state['teardown'] = True
            # launch construction may fail before installing its own finally.
            # Revoke here too, but never repeat a possibly attempted cleanup.
            if authority is not None:
                authority.revoke()
            diagnostics = ({'error_errno': error.errno}
                           if isinstance(error, OSError) and type(error.errno) is int else {})
            _emit('retained-after-failure', run_id, failed_stage=stage,
                  error_type=type(error).__name__, **diagnostics)
            result = 128 + error.signum if isinstance(error, _Interrupted) else 1
        finally:
            signal_state['teardown'] = True
            if authority is not None and not delegated_teardown:
                # No backend/Playwright was ever spawned in this branch.
                authority.revoke()
                try:
                    with _cleanup_deadline():
                        authority.revoke(cleanup=True)
                    _emit('exact-infrastructure-removed', run_id)
                except BaseException as error:
                    _emit('infrastructure-retained', run_id, error_type=type(error).__name__)
                    result = 1
            if journal is not None:
                journal.close()
    # Artifacts, the journal and lease are intentionally NEVER auto-deleted.
    _emit('lease-retained', run_id)
    return result


@dataclass(slots=True)
class _Child:
    label: str
    process: subprocess.Popen = field(repr=False)
    marker: bytes | None = field(default=None, repr=False)
    ready: bool = False
    eof: bool = False
    invalid_output: bool = False
    line: bytearray = field(default_factory=bytearray, repr=False)
    dropping: bool = False
    retired: bool = False
    group_absent: bool = False
    failures: set[str] = field(default_factory=set, repr=False)
    takeover_diagnostics: bool = False
    takeover_checkpoint: str | None = None


class _Children:
    """Bounded raw-output consumption; no log storage, forwarding or secret repr."""

    def __init__(self):
        self.children: list[_Child] = []
        self.selector = selectors.DefaultSelector()
        self.uncertain = False

    def spawn(self, label: str, argv: list[str], *, cwd: Path, env: dict,
              marker: bytes | None = None) -> _Child:
        try:
            process = subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       start_new_session=True, close_fds=True, bufsize=0)
        except BaseException:
            # Popen failure is not evidence that no process was created.
            self.uncertain = True
            raise
        try:
            child = _Child(label, process, marker)
            self.children.append(child)  # Track BEFORE any fallible pipe operation.
            _require(type(process.pid) is int and process.pid > 1
                     and os.getpgid(process.pid) == process.pid, 'Child session ownership was not established')
            _require(process.stdout is not None)
            os.set_blocking(process.stdout.fileno(), False)
            self.selector.register(process.stdout, selectors.EVENT_READ, child)
        except BaseException:
            self.uncertain = True
            raise
        return child

    def pump(self, timeout: float = 0.1) -> None:
        for key, _ in self.selector.select(timeout):
            child = key.data
            # Bound work even when a child continuously floods its pipe.
            for _ in range(16):
                try:
                    data = os.read(key.fd, 4096)
                except BlockingIOError:
                    break
                except OSError:
                    self.uncertain = True
                    self._eof(child)
                    break
                if not data:
                    self._eof(child)
                    break
                for part in data.splitlines(keepends=True):
                    if not child.dropping:
                        if len(child.line) + len(part) <= _MAX_LINE:
                            child.line.extend(part)
                        else:
                            child.line.clear()
                            child.dropping = True
                    if part.endswith(b'\n'):
                        if not child.dropping:
                            line = bytes(child.line).rstrip(b'\r\n')
                            if child.label == 'playwright':
                                child.failures.update(tag for tag, fragment in _PLAYWRIGHT_FAILURES if fragment in line)
                                if child.takeover_diagnostics:
                                    checkpoint = _TAKEOVER_CHECKPOINTS.get(bytes(child.line)[:-1])
                                    if checkpoint is not None:
                                        child.takeover_checkpoint = checkpoint
                            if child.marker is not None and (line == child.marker or line.endswith(b' ' + child.marker)):
                                child.ready = True
                            if child.label == 'node-version':
                                child.ready = re.fullmatch(rb'v(?:2[4-9]|[3-9][0-9]|[1-9][0-9]{2,})\.[0-9]+\.[0-9]+', line) is not None
                                child.invalid_output |= not child.ready
                        child.line.clear()
                        child.dropping = False

    def _eof(self, child: _Child) -> None:
        if child.eof:
            return
        child.eof = True
        try:
            self.selector.unregister(child.process.stdout)
        except (KeyError, OSError, ValueError):
            self.uncertain = True
        try:
            if child.process.stdout is not None:
                child.process.stdout.close()
        except (OSError, ValueError):
            self.uncertain = True
        child.line.clear()

    @staticmethod
    def _group_alive(child: _Child) -> bool:
        try:
            os.killpg(child.process.pid, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return True  # Permission/error is uncertainty, never absence proof.

    def poll(self, child: _Child) -> int | None:
        status = child.process.poll()
        if status is not None and not child.retired:
            # Once reaped, the PID/PGID can be reused. Retire its signaling
            # authority permanently. A surviving group is UNKNOWN, not a target
            # we may kill based on this stale numeric ID.
            child.retired = True
            child.group_absent = not self._group_alive(child)
            self.uncertain |= not child.group_absent
        return status

    def _signal(self, child: _Child, signum: int) -> None:
        if self.poll(child) is not None or child.retired:
            return
        try:
            # The still-unreaped direct child pins its PID. Never infer signal
            # authority from killpg(0) alone or from a changed process group.
            if os.getpgid(child.process.pid) != child.process.pid:
                self.uncertain = True
                return
            os.killpg(child.process.pid, signum)
        except ProcessLookupError:
            self.poll(child)
        except OSError:
            self.uncertain = True

    def stop(self) -> bool:
        """Signal only still-owned live groups; wait/reap, otherwise retain."""
        try:
            for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
                for child in reversed(self.children):
                    self._signal(child, signum)
                deadline = time.monotonic() + STOP_TIMEOUT
                while time.monotonic() < deadline:
                    self.pump(0.05)
                    if all(self.poll(child) is not None for child in self.children):
                        break
                if all(self.poll(child) is not None for child in self.children):
                    break
            for child in self.children:
                try:
                    child.process.wait(timeout=0.1)
                    self.poll(child)
                except (OSError, subprocess.TimeoutExpired):
                    self.uncertain = True
            # Escaped descendants holding stdout are another reason to retain.
            deadline = time.monotonic() + 1.0
            while any(not child.eof for child in self.children) and time.monotonic() < deadline:
                self.pump(0.05)
            return not self.uncertain and all(
                child.process.returncode is not None and child.eof and child.group_absent
                for child in self.children)
        except BaseException:
            self.uncertain = True
            return False
        finally:
            for child in self.children:
                if not child.eof:
                    try:
                        self._eof(child)
                    except OSError:
                        self.uncertain = True
            self.selector.close()


def _backend_argv(context: dict, purpose: str, *, repo: Path) -> list[str]:
    script = repo / 'scripts' / 'e2e_backend.py'
    # -I intentionally removes cwd/PYTHONPATH. The trusted absolute scripts path
    # is added explicitly; the selected venv executable itself is NOT resolved.
    bootstrap = ('import runpy,sys;sys.path.insert(0,' + repr(str(script.parent))
                 + ');sys.argv=[' + repr(str(script)) + ',' + repr(purpose)
                 + '];runpy.run_path(' + repr(str(script)) + ',run_name="__main__")')
    return [context['python'], '-I', '-B', '-c', bootstrap]


def _check_live(supervisor, authority, api_listener, api_identity, control) -> None:
    _require(authority.public_snapshot().active is True and supervisor.active
             and supervisor.thread.is_alive(), 'Round authorization is no longer live')
    supervisor._check_lease()
    _require(control._api_listener_identity(api_listener) == api_identity,
             'Original API listener custody changed')


def _running(owner: _Children, *children: _Child) -> None:
    _require(all(owner.poll(child) is None for child in children), 'A controlled child exited before the round ended')


def _wait(children: _Children, predicate, *, timeout: float, check) -> None:
    deadline = time.monotonic() + timeout
    while True:
        check()
        children.pump(0.05)
        if predicate():
            check()
            return
        _require(time.monotonic() < deadline, 'Controlled child readiness deadline exceeded')


def _api_health() -> bool:
    # Numeric host, no proxy/redirect/DNS. Both total time and bytes are bounded,
    # even for a peer that trickles an unterminated HTTP header/body.
    deadline = time.monotonic() + 0.75
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
        try:
            connection.settimeout(0.25)
            connection.connect(('127.0.0.1', 8000))
            connection.sendall(b'GET /api/v1/health HTTP/1.1\r\nHost: 127.0.0.1:8000\r\nConnection: close\r\n\r\n')
            data = bytearray()
            while len(data) <= 8192:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                connection.settimeout(remaining)
                block = connection.recv(min(4096, 8193 - len(data)))
                if not block:
                    break
                data.extend(block)
            if len(data) > 8192:
                return False
            headers, body = bytes(data).split(b'\r\n\r\n', 1)
            lines = headers.split(b'\r\n')
            if lines[0].split(b' ', 2)[:2] != [b'HTTP/1.1', b'200'] or len(body) > 256:
                return False
            fields = {}
            for line in lines[1:]:
                name, value = line.split(b':', 1)
                name = name.lower()
                if name in fields:
                    return False
                fields[name] = value.strip()
            return (b'transfer-encoding' not in fields
                    and fields.get(b'content-length') == str(len(body)).encode('ascii')
                    and json.loads(body) == {'status': 'ok'})
        except (OSError, ValueError):
            return False


def launch_round(context, args, tokens, api_listener, *, authority: LiveInfraAuthority,
                 frontend_reservation, control) -> int:
    """Keep original listener+owner through revoke, bounded child stop and cleanup.

    This component intentionally does not bypass the frontend globalSetup seal.
    Exact import_pipeline selects its fixed spec; every other case keeps auth.
    Both use the fixed Chromium project, with no extra caller CLI arguments.
    """
    children = None
    supervisor = None
    worker = frontend_build = playwright = None
    result = 1
    stage = 'supervisor'
    signal_state = {'teardown': False}
    run_id = authority.public_snapshot().run_id
    try:
        with _signals() as signal_state:
            try:
                _require(getattr(args, 'metadata', None) is False and context['metadata'] is False
                         and context['auth_bypass'] == '0')
                children = _Children()
                supervisor = control._Supervisor(context, tokens, api_listener, authority=authority)
                supervisor.thread.start()
                api_identity = control._api_listener_identity(api_listener)

                def live():
                    _require(not children.uncertain, 'Controlled process ownership became uncertain')
                    _check_live(supervisor, authority, api_listener, api_identity, control)

                def environment(purpose):
                    return control._environment(context, tokens[purpose], context['node'],
                                                context['python'], purpose=purpose)

                cwd = Path(context['root'])
                stage = 'node-version'
                node = children.spawn('node-version', [context['node'], '--version'], cwd=cwd,
                                      env=environment('frontend'))
                _wait(children, lambda: children.poll(node) is not None and node.eof,
                      timeout=10.0, check=live)
                _require(node.process.returncode == 0 and node.ready and not node.invalid_output,
                         'Node 24 or newer is required')
                stage = 'setup'
                setup = children.spawn('setup', _backend_argv(context, 'setup', repo=control.REPO),
                                       cwd=cwd, env=environment('setup'))
                _wait(children, lambda: children.poll(setup) is not None, timeout=SETUP_TIMEOUT, check=live)
                with supervisor._state_lock:
                    _require(setup.process.returncode == 0 and supervisor.phase == 'ready'
                             and supervisor.setup_ticket is None and 'setup' in supervisor.claimed,
                             'Setup did not finish the single live supervisor lifecycle')
                stage = 'worker'
                worker = children.spawn('worker', _backend_argv(context, 'worker', repo=control.REPO),
                                        cwd=cwd, env=environment('worker'),
                                        marker=('e2e-' + run_id + '@localhost ready.').encode('ascii'))

                def worker_check():
                    live()
                    _running(children, worker)

                def worker_ready():
                    with supervisor._state_lock:
                        return worker.ready and 'worker' in supervisor.claimed and supervisor.phase == 'ready'

                _wait(children, worker_ready, timeout=READINESS_TIMEOUT, check=worker_check)
                stage = 'api'
                api = children.spawn('api', _backend_argv(context, 'api', repo=control.REPO),
                                     cwd=cwd, env=environment('api'))

                def backend_check():
                    live()
                    _running(children, worker, api)

                def api_ready():
                    with supervisor._state_lock:
                        claimed = 'api' in supervisor.claimed and supervisor.phase == 'ready'
                    # The owned listener was already reserved before DB setup;
                    # a live claimed API is required BEFORE probing its response.
                    return claimed and _api_health()

                _wait(children, api_ready, timeout=READINESS_TIMEOUT, check=backend_check)
                frontend = Path(context['root']) / 'frontend'
                stage = 'frontend-build'
                frontend_build = children.spawn(
                    'frontend-build', [context['node'], str(frontend / 'scripts' / 'e2e-production.cjs'), 'build'],
                    cwd=frontend, env=environment('frontend'),
                    marker=('E2E_FRONTEND_PRODUCTION_BUILD_OK:' + run_id).encode('ascii'))
                _wait(children, lambda: children.poll(frontend_build) is not None and frontend_build.eof,
                      timeout=BUILD_TIMEOUT, check=backend_check)
                _require(frontend_build.process.returncode == 0 and frontend_build.ready is True,
                         'Controlled frontend production build refused or failed')
                stage = 'playwright'
                # Original API FD is NEVER closed/rebound. Port3000 alone has
                # the explicit narrow release window required by Next's launcher.
                _require(frontend_reservation.getsockname() == ('127.0.0.1', 3000))
                frontend_reservation.close()
                case = context.get('fake_cases')
                spec = 'browser-auth.spec.ts'
                if type(case) is str:
                    spec = {
                        'import_pipeline': 'import-pipeline.spec.ts',
                        'import_worker_takeover': 'import-worker-takeover.spec.ts',
                        'browser_session_expiry': 'browser-session-expiry.spec.ts',
                    }.get(case, spec)
                playwright = children.spawn(
                    'playwright', [context['node'], str(frontend / 'node_modules' / '@playwright/test/cli.js'),
                                   'test', spec, '--project=chromium'],
                    cwd=frontend, env=environment('frontend'))
                playwright.takeover_diagnostics = type(case) is str and case == 'import_worker_takeover'
                _wait(children, lambda: children.poll(playwright) is not None,
                      timeout=PLAYWRIGHT_TIMEOUT, check=backend_check)
                _require(playwright.process.returncode == 0, 'Controlled Playwright process refused or failed')
                result = 0
            except BaseException as error:
                facts = {}
                if stage == 'worker' and worker is not None:
                    try:
                        code = worker.process.returncode
                        facts = {'worker_exit_code': code if type(code) is int and -255 <= code <= 255 else None,
                                 'worker_ready_marker': worker.ready is True,
                                 'worker_stdout_closed': worker.eof is True,
                                 'worker_claimed': None, 'worker_supervisor_phase': 'unknown'}
                        # Evidence must never delay teardown or retain raw output.
                        if supervisor._state_lock.acquire(blocking=False):
                            try:
                                facts['worker_claimed'] = 'worker' in supervisor.claimed
                                phase = supervisor.phase
                                if type(phase) is str and phase in ('allocated', 'setting-up', 'ready'):
                                    facts['worker_supervisor_phase'] = phase
                            finally:
                                supervisor._state_lock.release()
                    except BaseException:
                        facts = {'worker_observation': 'unavailable'}
                if stage == 'frontend-build' and frontend_build is not None:
                    code = frontend_build.process.returncode
                    facts = {'frontend_build_exit_code': code if type(code) is int and -255 <= code <= 255 else None,
                             'frontend_build_ready_marker': frontend_build.ready is True,
                             'frontend_build_stdout_closed': frontend_build.eof is True}
                if stage == 'playwright' and playwright is not None:
                    code = playwright.process.returncode
                    observed = getattr(playwright, 'failures', set())
                    facts = {'playwright_exit_code': code if type(code) is int and -255 <= code <= 255 else None,
                             'playwright_failure_tags': sorted({tag for tag, _ in _PLAYWRIGHT_FAILURES
                                                               if type(observed) is set and tag in observed})}
                    checkpoint = getattr(playwright, 'takeover_checkpoint', None)
                    case = context.get('fake_cases')
                    if type(case) is str and case == 'import_worker_takeover':
                        if type(checkpoint) is str and checkpoint in _TAKEOVER_CHECKPOINTS.values():
                            facts['takeover_checkpoint'] = checkpoint
                        facts['takeover_cache_phase'] = _observe_takeover_cache(supervisor)
                _emit('round-failed', run_id, failed_stage=stage, error_type=type(error).__name__, **facts)
                result = 128 + error.signum if isinstance(error, _Interrupted) else 1
            finally:
                signal_state['teardown'] = True
                # Revoke FIRST. From this point all connection/statement/client
                # checks fail closed, before any process termination or deletion.
                authority.revoke()
                supervisor_stopped = True
                if supervisor is not None:
                    try:
                        supervisor.close()
                    except BaseException as error:
                        supervisor_stopped = False
                        _emit('supervisor-stop-uncertain', run_id, error_type=type(error).__name__)
                stopped = children is None or children.stop()
                if supervisor_stopped and stopped:
                    try:
                        with _cleanup_deadline():
                            record = authority.revoke(cleanup=True)
                        _require(record.state is ResourceState.REMOVED)
                        _emit('exact-infrastructure-removed', run_id)
                    except BaseException as error:
                        result = 1
                        _emit('infrastructure-retained', run_id, error_type=type(error).__name__)
                else:
                    result = 1
                    _emit('infrastructure-retained', run_id, reason='tracked-process-stop-uncertain')
    except BaseException as error:
        # E.g. unable to install signal handlers: no claim may remain active.
        authority.revoke()
        _emit('infrastructure-retained', run_id, error_type=type(error).__name__)
        result = 1
    return result
