"""Fail-closed local browser-E2E supervisor (stdlib only).

A durable host-wide lease is acquired BEFORE allocating output, copying sources
or spawning Playwright. It is NEVER automatically released, even on exit 0:
PID/process-group disappearance cannot prove escaped descendants are gone.
Recovery is an explicit operator assertion, not a stale-PID heuristic.
"""
from __future__ import annotations

import argparse
import array
from contextlib import contextmanager
import fcntl
import errno
import hmac
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import sys
import threading
from types import MappingProxyType
from urllib.parse import unquote, urlsplit, urlunsplit

from e2e_capability import CAPABILITY_PROTOCOL, LiveInfraAuthority

REPO = Path(__file__).resolve().parents[1]
TEMP_ROOT = Path('/tmp').resolve()
LEASE_ROOT = TEMP_ROOT / 'math-agent-e2e-resource.lock'
SOCKET_PATH = LEASE_ROOT / 'control.sock'
# Supervisor transport v2 is deliberately incompatible with the former shared
# token protocol. The independent authority DTO retains its own version 1.
PROTOCOL = 2
RUNTIME_READY = False
FAKE_KEY = 'e2e-placeholder-key'
FERNET_KEY = 'MNLwmhLx5-s7kItK60wnwDi1PQMyMhX3PPhz4wbI4ZU='
CAPABILITY_KEYS = ('E2E_FRONTEND_TOKEN', 'E2E_BACKEND_TOKEN', 'E2E_BACKEND_PURPOSE')
_PURPOSES = ('frontend', 'setup', 'api', 'worker')
_CONTEXT_KEYS = frozenset(('repo', 'root', 'storage', 'queue', 'auth_bypass', 'metadata',
                           'fake_url', 'fake_port', 'fake_cases', 'python', 'node'))
_PUBLIC_KEYS = frozenset(('protocol', 'run_id', 'active'))


class _PrivateResponse(dict):
    """Private explicit wire data, never suitable for logs or durable storage."""

    def __repr__(self):
        return '<private E2E response: redacted>'

    __str__ = __repr__


def _private_response(value):
    if type(value) is dict:
        return _PrivateResponse({key: _private_response(item) for key, item in value.items()})
    return value


def _new_tokens() -> dict[str, str]:
    return {purpose: secrets.token_hex(32) for purpose in _PURPOSES}


def _token_hashes(tokens: dict) -> dict[str, str]:
    if (type(tokens) is not dict or set(tokens) != set(_PURPOSES)
            or any(type(token) is not str or re.fullmatch(r'[0-9a-f]{64}', token) is None
                   for token in tokens.values()) or len(set(tokens.values())) != len(_PURPOSES)):
        _fail('independent purpose capabilities are required')
    return {purpose: hashlib.sha256(tokens[purpose].encode('ascii')).hexdigest() for purpose in _PURPOSES}


def _fail(message: str):
    raise RuntimeError('E2E_CONTROL: ' + message)


def _owned_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        _fail('directory must be a real, current-user-owned 0700 directory')


def _read_record() -> dict:
    _owned_directory(LEASE_ROOT)
    path = LEASE_ROOT / 'lease.json'
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600):
        _fail('invalid lease record; inspect manually without deleting resources')
    return json.loads(path.read_text(encoding='utf-8'))


def _api_listener_identity(listener: socket.socket) -> dict:
    """Validate custody of the exact listening endpoint, never a bind precheck."""
    info = os.fstat(listener.fileno())
    if (not stat.S_ISSOCK(info.st_mode) or listener.family != socket.AF_INET
            or listener.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM
            or listener.getsockname() != ('127.0.0.1', 8000)
            or listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) != 1):
        _fail('API descriptor is not the exact owned IPv4 listener')
    return {'device': info.st_dev, 'inode': info.st_ino}


@contextmanager
def _owned_api_listener():
    # Only the supervisor binds. Keep this original descriptor open until all
    # controlled teardown has run; SCM_RIGHTS gives the API another reference to
    # the SAME kernel socket, not permission to close and bind a replacement.
    if not all(hasattr(socket, name) for name in ('SCM_RIGHTS', 'CMSG_SPACE')) or not all(
            hasattr(socket.socket, name) for name in ('sendmsg', 'recvmsg')):
        _fail('this platform cannot transfer listener custody safely')
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        # No SO_REUSEADDR/SO_REUSEPORT: conflicting existing owners must refuse
        # before setup has any opportunity to DROP the fixed E2E schema.
        listener.set_inheritable(False)
        listener.bind(('127.0.0.1', 8000))
        listener.listen(128)
        _api_listener_identity(listener)
        yield listener


def require_controlled_runtime() -> dict:
    """Return only protocol/run_id/active, never a runtime or private grant."""
    return _request()


def frontend_context() -> dict:
    return _request('frontend-context', _purpose='frontend')


def _client_credentials(purpose=None) -> tuple[str, str]:
    if os.environ.get('E2E_CONTROL_TOKEN'):
        _fail('obsolete shared supervisor capability is not accepted')
    frontend = os.environ.get('E2E_FRONTEND_TOKEN', '')
    backend = os.environ.get('E2E_BACKEND_TOKEN', '')
    backend_purpose = os.environ.get('E2E_BACKEND_PURPOSE', '')
    if frontend and not backend and not backend_purpose:
        actual, token = 'frontend', frontend
    elif not frontend and backend and backend_purpose in ('setup', 'api', 'worker'):
        actual, token = backend_purpose, backend
    else:
        _fail('exactly one purpose-specific supervisor capability is required')
    if (purpose is not None and purpose != actual) or re.fullmatch(r'[0-9a-f]{64}', token) is None:
        _fail('supervisor capability does not authorize this purpose')
    return actual, token


def _request(action='inspect', *, _purpose=None, _receive_api_listener=False, **proof):
    if _receive_api_listener != (action == 'claim-api'):
        _fail('API lifecycle claim requires descriptor custody')
    purpose, token = _client_credentials(_purpose)
    record = _read_record()
    hashes = record.get('token_hashes')
    if (record.get('protocol') != PROTOCOL or record.get('repo') != str(REPO) or 'token_hash' in record
            or type(hashes) is not dict or set(hashes) != set(_PURPOSES)
            or hashes.get(purpose) != hashlib.sha256(token.encode('ascii')).hexdigest()):
        _fail('capability does not own this versioned durable lease')
    descriptors = []
    listener = None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(3)
            client.connect(str(SOCKET_PATH))
            message = json.dumps(dict(proof, protocol=PROTOCOL, token=token, action=action))
            client.sendall((message + '\n').encode('ascii'))
            chunks = bytearray()
            while len(chunks) <= 65536:
                if _receive_api_listener:
                    block, ancillary, flags, _ = client.recvmsg(8192, socket.CMSG_SPACE(array.array('i').itemsize * 4))
                    invalid_ancillary = False
                    for level, kind, data in ancillary:
                        if (level, kind) != (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                            invalid_ancillary = True
                            continue
                        received = array.array('i')
                        aligned = len(data) - len(data) % received.itemsize
                        received.frombytes(data[:aligned])
                        # Own ALL received fds from ALL ancillary records
                        # before setting flags can raise on any one of them.
                        descriptors.extend(received)
                        invalid_ancillary |= aligned != len(data)
                    for fd in descriptors:
                        os.set_inheritable(fd, False)
                    if invalid_ancillary or flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC):
                        _fail('invalid or truncated listener descriptor response')
                else:
                    block = client.recv(8192)
                if not block:
                    break
                chunks.extend(block)
        if len(chunks) > 65536:
            _fail('oversized supervisor response')
        grant = json.loads(chunks)
        if (type(grant) is not dict or type(grant.get('protocol')) is not int
                or grant.get('protocol') != PROTOCOL or grant.get('run_id') != record.get('run_id')
                or type(grant.get('active')) is not bool):
            _fail('supervisor response does not match this version and lease')
        if action == 'inspect':
            if set(grant) != _PUBLIC_KEYS:
                _fail('public inspection returned a non-public field')
        else:
            if grant.get('active') is not True or grant.get('authorized_action') != action:
                _fail('supervisor refused purpose-authorized operation')
            if action == 'finish-setup':
                if (set(grant) != _PUBLIC_KEYS | {'authorized_action', 'purpose', 'lifecycle_phase'}
                        or grant.get('purpose') != 'setup' or grant.get('lifecycle_phase') != 'ready'):
                    _fail('setup completion acknowledgement is invalid')
                return grant
            if grant.get('repo') != str(REPO):
                _fail('runtime context does not match this checkout')
            validate_owned_paths(grant)
            if action == 'frontend-context':
                if set(grant) != _PUBLIC_KEYS | _CONTEXT_KEYS | {'authorized_action'}:
                    _fail('frontend context returned a non-public field')
            elif (grant.get('purpose') != purpose or type(grant.get('capability')) is not dict
                  or type(grant['capability'].get('protocol')) is not int
                  or grant['capability'].get('protocol') != CAPABILITY_PROTOCOL
                  or grant['capability'].get('run_id') != grant['run_id']
                  or grant['capability'].get('purpose') != purpose
                  or grant['capability'].get('active') is not True):
                _fail('private capability does not match the authenticated purpose')
            else:
                grant = _private_response(grant)
        if _receive_api_listener:
            if len(descriptors) != 1:
                _fail('API claim did not transfer exactly one listener descriptor')
            listener = socket.socket(fileno=descriptors[0])
            descriptors.clear()  # Ownership moved to the socket object.
            if _api_listener_identity(listener) != grant.get('api_listener'):
                _fail('transferred API listener differs from supervisor custody')
            return grant, listener
        return grant
    except BaseException:
        if listener is not None:
            listener.close()
        raise
    finally:
        for fd in descriptors:
            os.close(fd)


def claim_backend(purpose: str) -> dict:
    # The API claim is deliberately NOT available as a grant-only operation.
    if purpose not in ('setup', 'worker'):
        _fail('API claim must adopt the supervisor listener')
    return _request('claim-' + purpose, _purpose=purpose)


def claim_api_listener() -> tuple[dict, socket.socket]:
    return _request('claim-api', _purpose='api', _receive_api_listener=True)


def check_backend(purpose: str) -> dict:
    if purpose not in ('setup', 'api', 'worker'):
        _fail('unsupported backend purpose')
    return _request('check-backend', _purpose=purpose)


def finish_setup(ticket: str) -> None:
    _request('finish-setup', _purpose='setup', ticket=ticket)


def validate_owned_paths(grant: dict) -> None:
    run_id = grant.get('run_id', '')
    if not re.fullmatch(r'[0-9a-f]{32}', run_id):
        _fail('invalid run identity')
    root = TEMP_ROOT / ('math-agent-e2e-' + run_id)
    if grant.get('root') != str(root) or grant.get('storage') != str(root / 'storage'):
        _fail('storage is not owned by this exact run')
    for directory in (root, root / 'storage', root / 'home', root / 'tmp', root / 'frontend'):
        _owned_directory(directory)
    marker = root / 'owner.json'
    info = marker.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600):
        _fail('invalid storage ownership marker')
    if json.loads(marker.read_text()) != {'protocol': PROTOCOL, 'run_id': run_id, 'repo': str(REPO)}:
        _fail('storage ownership mismatch')
    if grant.get('queue') != 'metadata-analysis-e2e-' + run_id:
        _fail('queue is not owned by this exact run')


def _database_url(value: str, driver: str) -> tuple[str, tuple]:
    # No query at all: psycopg dialect merges query into connect kwargs and can
    # override host/dbname. No libpq service, hostaddr, options or multi-host URL.
    if not value or any(c in value for c in ('?', '#', '\\', '\n', '\r', '\x00')):
        _fail('database URL must be explicit and have no query/fragment')
    parsed = urlsplit(value)
    if (parsed.scheme != 'postgresql+' + driver or parsed.hostname not in ('127.0.0.1', 'localhost', '::1')
            or unquote(parsed.path) != '/questionbank_e2e' or not parsed.username
            or not parsed.port or parsed.port < 1024):
        _fail('database URL must target an explicit loopback port and questionbank_e2e with the required driver')
    # Pin localhost to a numeric address; no DNS rebinding or ambient resolution.
    host = '::1' if parsed.hostname == '::1' else '127.0.0.1'
    user, password = unquote(parsed.username), unquote(parsed.password or '')
    if any(ord(c) < 32 or ord(c) == 127 for c in user + password):
        _fail('invalid database credential syntax')
    authority = parsed.netloc.rsplit('@', 1)[0] + '@' + (f'[{host}]' if ':' in host else host) + ':' + str(parsed.port)
    return urlunsplit((parsed.scheme, authority, '/questionbank_e2e', '', '')), (host, parsed.port, user, password)


def _configuration(args) -> dict:
    async_url, async_target = _database_url(args.database_async, 'asyncpg')
    sync_url, sync_target = _database_url(args.database_sync, 'psycopg2')
    if async_target != sync_target:
        _fail('async and sync database targets/credentials must match')
    raw = args.redis
    if not raw or any(c in raw for c in ('?', '#', '\\', '\n', '\r', '\x00')):
        _fail('Redis URL must have no query or fragment')
    redis = urlsplit(raw)
    if (redis.scheme != 'redis' or redis.hostname not in ('127.0.0.1', 'localhost', '::1')
            or redis.path != '/15' or not redis.port or redis.port < 1024):
        _fail('Redis must target an explicit loopback redis:// port and DB 15')
    redis_host = '::1' if redis.hostname == '::1' else '127.0.0.1'
    redis_auth = redis.netloc.rsplit('@', 1)[0] + '@' if '@' in redis.netloc else ''
    redis_url = f'redis://{redis_auth}{"[::1]" if redis_host == "::1" else redis_host}:{redis.port}/15'
    if args.fake_port in (3000, 8000, async_target[1], redis.port) or not 1024 <= args.fake_port <= 65535:
        _fail('fake-model port must be distinct from other controlled endpoints')
    return {'database_async': async_url, 'database_sync': sync_url,
            'db_host': sync_target[0], 'db_port': sync_target[1], 'db_user': sync_target[2],
            'redis': redis_url, 'redis_host': redis_host, 'redis_port': redis.port,
            'auth_bypass': args.auth_bypass, 'metadata': args.metadata,
            'fake_url': f'http://127.0.0.1:{args.fake_port}/v1', 'fake_port': args.fake_port,
            'fake_cases': args.fake_cases}


def _write_new(path: Path, value: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())


def _copy_frontend(destination: Path) -> None:
    source = REPO / 'frontend'
    excluded = {'node_modules', '.git', '.next', 'out', 'test-results', 'playwright-report', '.DS_Store'}
    def ignore(directory, names):
        return [name for name in names if name in excluded or name.startswith('.env')]
    # Do not follow source symlinks into host files/secrets. Only the separately
    # checked dependency tree below is shared, and its contents are not modified.
    for directory, directories, files in os.walk(source, followlinks=False):
        directories[:] = [name for name in directories if name not in excluded and not name.startswith('.env')]
        for name in directories + [name for name in files if name not in excluded and not name.startswith('.env')]:
            if (Path(directory) / name).is_symlink():
                _fail('frontend source symlinks are not allowed in a controlled copy')
    shutil.copytree(source, destination, ignore=ignore, dirs_exist_ok=True)
    # copytree copies source directory metadata too; the run boundary stays0700.
    destination.chmod(0o700)
    dependencies = source / 'node_modules'
    if not dependencies.is_dir():
        _fail('install frontend dependencies before controlled E2E; no fallback to another checkout')
    (destination / 'node_modules').symlink_to(dependencies.resolve(), target_is_directory=True)


class _Supervisor:
    """Purpose-separated transport for the SAME live, in-memory owner.

    Construction requires a pre-acquired durable v2 lease and its exact hashes.
    This does not provision infrastructure or launch backend processes (U3c).
    No record/JSON/dict can substitute for LiveInfraAuthority.
    """

    def __init__(self, context: dict, tokens: dict, api_listener: socket.socket,
                 *, authority: LiveInfraAuthority):
        if type(authority) is not LiveInfraAuthority:
            _fail('supervisor requires the original live infrastructure authority')
        self._authority = authority
        self._state_lock = threading.RLock()
        self._hashes = _token_hashes(tokens)
        self._tokens = MappingProxyType(dict(tokens))
        public = authority.public_snapshot().to_wire()
        if public.get('active') is not True:
            _fail('infrastructure owner is not live')
        self.run_id = public['run_id']
        if (type(context) is not dict or set(context) != _CONTEXT_KEYS
                or any(type(context[key]) is not str for key in _CONTEXT_KEYS - {'metadata', 'fake_port'})
                or context.get('repo') != str(REPO)
                or context.get('auth_bypass') not in ('0', '1')
                or type(context.get('metadata')) is not bool
                or type(context.get('fake_port')) is not int
                or not 1024 <= context['fake_port'] <= 65535 or context['fake_port'] in (3000, 8000)
                or context.get('fake_url') != f'http://127.0.0.1:{context["fake_port"]}/v1'
                or re.fullmatch(r'[a-z][a-z0-9_]*(?:,[a-z][a-z0-9_]*)*', context['fake_cases']) is None
                or not all(Path(context[key]).is_absolute() for key in ('python', 'node'))):
            _fail('invalid non-private runtime context')
        self._context = MappingProxyType(dict(context))
        validate_owned_paths(dict(self._context, run_id=self.run_id))
        self._check_lease()
        self.api_listener = api_listener
        self.api_identity = _api_listener_identity(api_listener)
        self.phase = 'allocated'
        self.setup_ticket = None
        self.claimed = set()
        self.active = False
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.server.set_inheritable(False)
            self.server.bind(str(SOCKET_PATH))
            self.server.listen(16)
            self.server.settimeout(0.25)
            self.active = True
        except BaseException:
            self.server.close()
            raise

    def _check_lease(self):
        record = _read_record()
        if (record.get('protocol') != PROTOCOL or record.get('run_id') != self.run_id
                or record.get('repo') != str(REPO) or record.get('token_hashes') != self._hashes
                or 'token_hash' in record):
            _fail('live owner no longer matches the durable purpose-separated lease')

    def _authorize(self, message: dict) -> dict:
        """Pure protocol decision except existing lease/listener custody checks.

        A caller-supplied purpose is never an authorization input. Only matching
        one independent token selects a purpose; the action must then match it.
        """
        with self._state_lock:
            if (not self.active or type(message) is not dict
                    or type(message.get('protocol')) is not int or message['protocol'] != PROTOCOL
                    or type(message.get('token')) is not str
                    or re.fullmatch(r'[0-9a-f]{64}', message['token']) is None
                    or type(message.get('action')) is not str):
                _fail('invalid or obsolete supervisor request')
            token = message['token']
            purpose = next((purpose for purpose, expected in self._tokens.items()
                            if hmac.compare_digest(token, expected)), None)
            if purpose is None:
                _fail('purpose capability was refused')
            action = message['action']
            expected_keys = {'protocol', 'token', 'action'} | ({'ticket'} if action == 'finish-setup' else set())
            if set(message) != expected_keys:
                _fail('unexpected protocol proof fields')
            self._check_lease()
            validate_owned_paths(dict(self._context, run_id=self.run_id))
            public = self._authority.public_snapshot().to_wire()
            if (public.get('protocol') != CAPABILITY_PROTOCOL or public.get('run_id') != self.run_id
                    or set(public) != _PUBLIC_KEYS):
                _fail('live authority identity changed')
            response = dict(public, protocol=PROTOCOL)
            if public['active'] is not True:
                if action == 'inspect':
                    return response
                _fail('live authority was revoked')
            if _api_listener_identity(self.api_listener) != self.api_identity:
                self._authority.revoke()
                _fail('supervisor lost custody of the original API listener')
            if action == 'inspect':
                return response  # EXACTLY three public keys, including for backend tokens.
            if action == 'frontend-context' and purpose == 'frontend':
                return dict(response, **self._context, authorized_action=action)
            if purpose == 'frontend':
                _fail('frontend capability cannot authorize a backend action')
            if action == 'finish-setup':
                ticket = message.get('ticket')
                if (purpose != 'setup' or self.phase != 'setting-up' or type(ticket) is not str
                        or re.fullmatch(r'[0-9a-f]{64}', ticket) is None
                        or not hmac.compare_digest(ticket, self.setup_ticket)):
                    _fail('setup completion was refused')
                self.setup_ticket = None  # Consume exactly once, including delivery failure.
                self.phase = 'ready'
                return dict(response, authorized_action=action, purpose=purpose, lifecycle_phase=self.phase)
            if action == 'check-backend':
                if (purpose not in self.claimed or (purpose == 'setup' and self.phase != 'setting-up')
                        or (purpose != 'setup' and self.phase != 'ready')):
                    _fail('backend capability is not currently claimed')
            elif (action != 'claim-' + purpose or purpose in self.claimed
                  or self.phase != ('allocated' if purpose == 'setup' else 'ready')):
                _fail('backend lifecycle claim was refused')
            private = self._authority.backend_grant(purpose).to_wire()
            if (private['protocol'] != CAPABILITY_PROTOCOL or private['run_id'] != self.run_id
                    or private['purpose'] != purpose or private['active'] is not True):
                _fail('live private authority identity changed')
            if action != 'check-backend':
                self.claimed.add(purpose)
                if purpose == 'setup':
                    self.phase = 'setting-up'
                    self.setup_ticket = secrets.token_hex(32)
            response.update(self._context)
            response.update(authorized_action=action, purpose=purpose, lifecycle_phase=self.phase,
                            capability=private)
            if action == 'claim-setup':
                response['setup_ticket'] = self.setup_ticket
            if purpose == 'api':
                response['api_listener'] = dict(self.api_identity)
            return _private_response(response)

    def _serve(self):
        while self.active:
            try:
                connection, _ = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with connection:
                connection.settimeout(2)
                try:
                    request = bytearray()
                    while self.active and b'\n' not in request and len(request) <= 4096:
                        block = connection.recv(4096)
                        if not block:
                            break
                        request.extend(block)
                    if len(request) > 4096 or not request.endswith(b'\n'):
                        continue
                    message = json.loads(request.decode('ascii'))
                    with self._state_lock:
                        response = self._authorize(message)
                        payload = json.dumps(response).encode('ascii')
                        if message['action'] == 'claim-api':
                            # A delivery failure still consumes the claim. Never
                            # retry, rebind or offer an inheritable-fd fallback.
                            sent = connection.sendmsg([payload], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                                                  array.array('i', [self.api_listener.fileno()]))])
                            if sent <= 0:
                                _fail('API listener transfer did not deliver a response')
                            if sent < len(payload):
                                connection.sendall(payload[sent:])
                        else:
                            connection.sendall(payload)
                except (OSError, RuntimeError, UnicodeError, ValueError, TypeError):
                    pass  # Never reflect request tokens/private values or exception text.

    def close(self):
        with self._state_lock:
            self.active = False
            # Revoke first and permanently; container cleanup belongs to U3c.
            self._authority.revoke()
        try:
            self.server.close()
        finally:
            if self.thread.ident is not None:
                self.thread.join()
        # Retain original API listener custody, lease and socket evidence until
        # their owner unwinds. Process disappearance never releases the lease.


def _environment(grant: dict, token: str, node: str, python: str, *, purpose: str) -> dict:
    # Explicit allowlist, NOT os.environ.copy(). No PG*, PYTHON*, NODE_OPTIONS,
    # proxies, alternate Redis, real model credentials, dotenv or host HOME.
    if purpose not in _PURPOSES or type(token) is not str or re.fullmatch(r'[0-9a-f]{64}', token) is None:
        _fail('sealed child environment requires one explicit purpose capability')
    capability = ({'E2E_FRONTEND_TOKEN': token} if purpose == 'frontend' else
                  {'E2E_BACKEND_TOKEN': token, 'E2E_BACKEND_PURPOSE': purpose})
    root = Path(grant['root'])
    return {'PATH': os.pathsep.join(dict.fromkeys([str(Path(node).parent), str(Path(python).parent), '/usr/bin', '/bin'])),
            'HOME': str(root / 'home'), 'TMPDIR': str(root / 'tmp'), 'LANG': 'en_US.UTF-8',
            'NODE_ENV': 'test', 'NEXT_TELEMETRY_DISABLED': '1', 'PYTHONDONTWRITEBYTECODE': '1',
            **capability, 'E2E_CONTROL_PYTHON': python,
            'E2E_CONTROL_SCRIPT': str(Path(__file__).resolve()), 'E2E_BACKEND_ROOT': str(REPO / 'backend'),
            'E2E_FRONTEND_ROOT': str(root / 'frontend'), 'E2E_START_BACKEND': '1',
            'ENV': 'testing', 'E2E_ALLOW_RESET': '1', 'AUTH_BYPASS_FOR_TEST': grant['auth_bypass'],
            'E2E_METADATA_ANALYSIS': '1' if grant['metadata'] else '0',
            'E2E_METADATA_QUEUE': grant['queue'], 'E2E_STORAGE_ROOT': grant['storage'],
            'E2E_METADATA_FAKE_MODEL_BASE_URL': grant['fake_url'],
            'E2E_METADATA_FAKE_MODEL_API_KEY': FAKE_KEY, 'E2E_METADATA_FAKE_CASES': grant['fake_cases'],
            'BACKEND_INTERNAL_URL': 'http://127.0.0.1:8000',
            'PWTEST_CACHE_DIR': str(root / 'tmp' / 'playwright-transform'),
            'PLAYWRIGHT_BROWSERS_PATH': str(REPO / 'frontend' / 'node_modules' / '.cache' / 'ms-playwright')}


@contextmanager
def _ipv6_loopback_fence():
    # Browser origin and legacy specs use localhost while Next/API bind IPv4.
    # Refuse existing IPv6 listeners, and reserve those IPv6 endpoints without
    # listening so localhost can never silently fall through to a host service.
    sockets = []
    try:
        for port in (3000, 8000):
            listener = None
            try:
                listener = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
                listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                listener.bind(('::1', port))
            except OSError as error:
                if listener is not None:
                    listener.close()
                if error.errno not in (errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL):
                    raise
            else:
                sockets.append(listener)
        yield
    finally:
        for listener in sockets:
            listener.close()


@contextmanager
def _lifecycle_gate():
    # Kernel lock serializes acquisition/recovery themselves and prevents an
    # unresponsive-but-live supervisor from being manually released underneath.
    path = TEMP_ROOT / 'math-agent-e2e-resource.guard'
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            _fail('invalid lifecycle serialization guard')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            _fail('another supervisor or recovery operation still owns the lifecycle gate')
        yield
    finally:
        os.close(fd)


def _run(args) -> int:
    with _lifecycle_gate():
        # The fence is installed inside _run_owned after durable acquisition.
        return _run_owned(args)


def _run_owned(args) -> int:
    if not RUNTIME_READY:
        _fail('controlled runtime is not enabled until all boundaries are wired')
    # Even changing the gate cannot resurrect the former host-URL/shared-token
    # launcher. U3c must acquire the durable lease BEFORE effects, create the
    # dedicated resources, retain their SAME live owner and privately spawn each
    # backend purpose. CLI URLs and snapshots cannot establish that authority.
    _fail('dedicated live-owner acquisition and Python child lifecycle are not wired')


def _launch_round(context, args, tokens, api_listener: socket.socket, *,
                  authority: LiveInfraAuthority) -> int:
    # Deliberately sealed until U3c owns setup/API/worker spawn and teardown.
    # In particular, Playwright/Next must never inherit the backend token map.
    _fail('Python-owned backend lifecycle is not wired; legacy Playwright spawn is closed')


def _recover(args) -> int:
    with _lifecycle_gate():
        return _recover_owned(args)


def _recover_owned(args) -> int:
    record = _read_record()
    if args.run_id != record.get('run_id') or args.assertion != 'I_HAVE_VERIFIED_ALL_E2E_PROCESSES_AND_RESOURCES_ARE_IDLE':
        _fail('recovery requires the exact run-id and explicit resource-idle assertion')
    # A responding supervisor is an unconditional refusal; failure to respond is
    # NOT proof of safety. Only the operator assertion above authorizes removal.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(1)
        try:
            client.connect(str(SOCKET_PATH))
        except OSError:
            pass
        else:
            _fail('supervisor socket is reachable; stop and audit the round before recovery')
    if set(item.name for item in LEASE_ROOT.iterdir()) - {'lease.json', 'control.sock'}:
        _fail('unexpected lease content; inspect manually')
    # Exact fixed targets, no computed recursive delete. Artifacts/storage/DB/
    # Redis are intentionally untouched, including after failed runs.
    if os.path.lexists(SOCKET_PATH):
        if not stat.S_ISSOCK(SOCKET_PATH.lstat().st_mode):
            _fail('invalid socket evidence; inspect manually')
        SOCKET_PATH.unlink()
    (LEASE_ROOT / 'lease.json').unlink()
    LEASE_ROOT.rmdir()
    print('Explicit manual recovery released the lease only; no resources were reset or cleaned.')
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('run')
    run.add_argument('--database-async', default=os.environ.get('E2E_DATABASE_URL_ASYNC', ''))
    run.add_argument('--database-sync', default=os.environ.get('E2E_DATABASE_URL_SYNC', ''))
    run.add_argument('--redis', default=os.environ.get('E2E_REDIS_URL', ''))
    run.add_argument('--python', required=True)
    run.add_argument('--node', required=True)
    run.add_argument('--auth-bypass', choices=('0', '1'), default='0')
    run.add_argument('--metadata', action='store_true')
    run.add_argument('--fake-port', type=int, default=19090)
    run.add_argument('--fake-cases', default='plain_with_source_tag')
    commands.add_parser('status')
    commands.add_parser('verify')
    recover = commands.add_parser('recover')
    recover.add_argument('--run-id', required=True)
    recover.add_argument('--assertion', required=True)
    args = parser.parse_args()
    if args.command == 'run':
        return _run(args)
    if args.command == 'recover':
        return _recover(args)
    if args.command == 'verify':
        print(json.dumps(require_controlled_runtime()))
        return 0
    print(json.dumps({'protocol': PROTOCOL, 'runtime_ready': RUNTIME_READY, 'lease_path': str(LEASE_ROOT),
                      'lease_present': os.path.lexists(LEASE_ROOT)}))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (RuntimeError, ValueError, OSError) as error:
        # Do not echo input URLs/credentials, SQLAlchemy errors or child env.
        print('E2E_CONTROL refused operation (' + type(error).__name__ + '); inspect the guarded inputs and lease status.', file=sys.stderr)
        raise SystemExit(2)
