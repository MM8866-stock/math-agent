"""Explicit, opt-in Docker ownership adapter; importing this module performs no I/O.

This is NOT wired to the E2E supervisor and cannot release its runtime gate.
Only an explicitly supplied local Unix Engine socket is supported. Every
mutation follows /info on one fixed, non-reconnecting session across the journal
write; a complete terminal response can close normally but seals the session.
Images must already exist under the requested digest; nothing pulls images.
The daemon, pinned images and same-UID callers are trusted, not sandboxed here.

Creation errors, cancellation, ambiguous responses and journal failures retain
resources in UNKNOWN. There is deliberately no adoption, automatic rollback,
restart recovery, discovery-by-label, prune, or foreign-resource cleanup. A
pending journal entry after a crash requires manual reconciliation, not replay.
Container-internal probes observe server identity, NOT a connection through the
host publication; a future runtime guard must independently check that route.
The dedicated bridge is not Docker Internal mode and is not an egress sandbox;
Internal mode can suppress the host publications this adapter requires.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
import http.client
from ipaddress import ip_address
import json
import math
import os
import re
import secrets
import socket
import stat
import struct
import threading
import time
from typing import Callable, ContextManager, Iterator, Protocol
from urllib.parse import quote

from e2e_infra import (
    ClientEndpoint, ImagePin, PostgresBinding,
    PostgresServerIdentity, RedisBinding, RedisServerIdentity, ResourceIds,
    ResourceIntent, ResourceRecord, ResourceState, Uncertainty, intent_to_dict,
    record_resources, transition,
)


API_VERSION = '1.47'
_LABEL = 'io.math-agent.e2e.'
_MAX_RESPONSE = 8 * 1024 * 1024


class InfraError(RuntimeError):
    """Redacted adapter failure. Inspect adapter.record, never a raw Engine error."""


class EngineError(InfraError):
    """No automatic retry is safe after a transport or protocol failure."""


class JournalError(InfraError):
    """A durable intent/result could not be recorded; resources must be retained."""


def _check(condition: bool, message: str = 'E2E infrastructure observation rejected') -> None:
    if not condition:
        raise InfraError(message)


def _full_id(value: object, *, image: bool = False) -> str:
    pattern = r'sha256:[0-9a-f]{64}' if image else r'[0-9a-f]{64}'
    _check(type(value) is str and re.fullmatch(pattern, value) is not None,
           'E2E infrastructure requires a full immutable resource identity')
    _check(value.removeprefix('sha256:') != '0' * 64)
    return value


def _object(value: object) -> dict:
    _check(type(value) is dict)
    return value


def _canonical_digest(value: object) -> str | None:
    """Normalize only Docker Hub's documented short repository spelling."""
    if type(value) is not str or value.count('@sha256:') != 1:
        return None
    repository, digest = value.split('@sha256:')
    if re.fullmatch(r'[0-9a-f]{64}', digest) is None or not repository:
        return None
    first = repository.split('/')[0]
    if '/' not in repository or ('.' not in first and ':' not in first and first != 'localhost'):
        repository = 'docker.io/' + repository
    if repository.startswith('docker.io/') and '/' not in repository[len('docker.io/'):]:
        repository = 'docker.io/library/' + repository[len('docker.io/'):]
    return repository + '@sha256:' + digest


def _json(data: bytes) -> object:
    def unique(pairs: list[tuple[str, object]]) -> dict:
        result = {}
        for key, value in pairs:
            _check(key not in result, 'Duplicate JSON fields are not accepted')
            result[key] = value
        return result
    try:
        return json.loads(data, object_pairs_hook=unique,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError):
        raise EngineError('Invalid infrastructure JSON response') from None


@dataclass(frozen=True, slots=True)
class EngineResponse:
    status: int
    body: object = field(repr=False)


class EngineSession(Protocol):
    def request(self, method: str, path: str, body: dict | None = None,
                *, terminal: bool = False) -> EngineResponse:
        """One fixed connection, never reconnect; terminal seals it before sending.

        A nonterminal response must leave that connection reusable. A terminal
        response may close normally only after a complete bounded HTTP response;
        no subsequent request is allowed, even if the peer kept it alive.
        """
        ...


class Engine(Protocol):
    def request(self, method: str, path: str, body: dict | None = None) -> EngineResponse:
        """One standalone terminal request, never an identity/mutation boundary."""
        ...

    def session(self) -> ContextManager[EngineSession]:
        """Pin one connection for /info, durable pending intent, then mutation."""
        ...


class Journal(Protocol):
    def append(self, entry: dict) -> None:
        """Durably store a secret-free snapshot, or raise before further mutation."""
        ...


class _UnixConnection(http.client.HTTPConnection):
    # http.client.send must never turn a missing socket into a fresh connection.
    auto_open = 0

    def __init__(self, path: str, timeout: float):
        super().__init__('localhost', timeout=timeout)
        self._socket_path = path
        self._connect_attempted = False

    def connect(self) -> None:
        _check(not self._connect_attempted, 'Engine session cannot reconnect')
        self._connect_attempted = True
        channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            channel.settimeout(self.timeout)
            channel.connect(self._socket_path)
            self.sock = channel
        except BaseException:
            channel.close()
            raise


class _UnixSession:
    """One explicitly opened connection, invalidated by every error or terminal call."""

    def __init__(self, connection: _UnixConnection):
        self._connection = connection
        self._socket = connection.sock
        self._active = True
        _check(self._socket is not None, 'Engine session is not connected')

    def close(self) -> None:
        self._active = False
        self._connection.close()

    @staticmethod
    def _body(response: http.client.HTTPResponse) -> bytes:
        # read(amt) does NOT raise for a short Content-Length body on CPython.
        # Verify its remaining length, not just the returned buffer size. Chunked
        # bodies must consume the final chunk; close-delimited bodies must hit EOF.
        data = response.read(_MAX_RESPONSE + 1)
        _check(len(data) <= _MAX_RESPONSE, 'Infrastructure response exceeds its bound')
        _check(response.length in (None, 0), 'Infrastructure response is truncated')
        if not response.chunked and response.length is None:
            _check(response.read(1) == b'', 'Infrastructure response exceeds its bound')
        _check(response.isclosed(), 'Infrastructure HTTP response is incomplete')
        return data

    def request(self, method: str, path: str, body: dict | None = None,
                *, terminal: bool = False) -> EngineResponse:
        response = None
        completed = False
        try:
            _check(self._active and self._connection.sock is self._socket
                   and self._socket.fileno() >= 0, 'Engine session closed or changed')
            _check(type(terminal) is bool and method in {'GET', 'POST', 'DELETE'}
                   and type(path) is str and path.startswith('/') and not path.startswith('//')
                   and not any(character in path for character in '\r\n\x00#'),
                   'Invalid Engine request')
            # Seal before writing: neither errors nor even a successful keepalive
            # terminal response can authorize another action on this session.
            if terminal:
                self._active = False
            payload = None if body is None else json.dumps(body, allow_nan=False).encode('utf-8')
            headers = {'Content-Type': 'application/json'} if payload is not None else {}
            self._connection.request(method, '/v' + API_VERSION + path, payload, headers)
            response = self._connection.getresponse()
            if not terminal:
                _check(response.will_close is False and self._connection.sock is self._socket,
                       'Engine closed the identity session before mutation')
            else:
                _check(self._connection.sock is self._socket
                       or (response.will_close is True and self._connection.sock is None),
                       'Engine session changed during mutation')
            data = self._body(response)
            if not terminal:
                _check(self._connection.sock is self._socket and self._socket.fileno() >= 0,
                       'Engine identity session did not remain connected')
            content_type = response.getheader('Content-Type', '').split(';', 1)[0]
            decoded = _json(data) if data and content_type == 'application/json' else data
            completed = True
            return EngineResponse(response.status, decoded)
        except InfraError:
            raise
        except (OSError, ValueError, TypeError, http.client.HTTPException):
            raise EngineError('Engine exchange failed; its outcome may be unknown') from None
        finally:
            if response is not None:
                response.close()
            if terminal or not completed:
                self.close()


class UnixDockerEngine:
    """Explicit Unix HTTP transport; construction has no I/O or context/env lookup.

    Each session explicitly opens only once. Nonterminal /info must keep that
    same socket alive through the pending journal write and mutation. A complete
    terminal response may close normally, but cannot be followed by any request.
    No credentials/raw daemon errors appear in exceptions; no exchange alone
    establishes resource ownership or the successful completion of an exec.
    """

    def __init__(self, socket_path: str, *, timeout: float = 10.0):
        _check(type(socket_path) is str and socket_path.startswith('/')
               and '\x00' not in socket_path, 'An explicit absolute Engine socket is required')
        _check(type(timeout) in {int, float} and math.isfinite(timeout) and 0 < timeout <= 60,
               'A bounded Engine timeout is required')
        self._path = socket_path
        self._timeout = timeout

    @contextmanager
    def session(self) -> Iterator[EngineSession]:
        connection = _UnixConnection(self._path, self._timeout)
        try:
            connection.connect()
        except (OSError, ValueError, TypeError, http.client.HTTPException):
            connection.close()
            raise EngineError('Cannot establish Engine session') from None
        session = _UnixSession(connection)
        try:
            yield session
        finally:
            session.close()

    def request(self, method: str, path: str, body: dict | None = None) -> EngineResponse:
        with self.session() as session:
            return session.request(method, path, body, terminal=True)


class FileJournal:
    """Exclusive, append-only, fsynced journal in a caller-created 0700 directory.

    No secrets are passed to append by this adapter. This writer will NOT reopen
    an existing journal, recover ownership, or remove its directory/file. A torn
    or pending last entry is an unknown outcome. Paths are never included in
    exceptions. The directory and its ancestry must be trusted by the caller.
    """

    def __init__(self, directory: str):
        self._fd = -1
        self._directory_fd = -1
        self._lock = threading.Lock()
        _check(type(directory) is str and directory.startswith('/') and '\x00' not in directory,
               'A private absolute journal directory is required')
        try:
            self._directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            info = os.fstat(self._directory_fd)
            _check(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                   and stat.S_IMODE(info.st_mode) == 0o700, 'Journal directory must be private and owned')
            self._fd = os.open('infra.jsonl', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                               0o600, dir_fd=self._directory_fd)
            info = os.fstat(self._fd)
            _check(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                   and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1,
                   'Journal file must be private and owned')
            os.fsync(self._fd)
            os.fsync(self._directory_fd)
        except BaseException as error:
            self.close()
            if isinstance(error, (KeyboardInterrupt, SystemExit)):
                raise
            raise JournalError('Cannot establish an exclusive private journal') from None

    def append(self, entry: dict) -> None:
        with self._lock:
            try:
                _check(self._fd >= 0 and type(entry) is dict, 'Journal is not writable')
                data = (json.dumps(entry, sort_keys=True, separators=(',', ':'),
                                   allow_nan=False) + '\n').encode('utf-8')
                _check(len(data) <= 65536, 'Journal entry exceeds its bound')
                view = memoryview(data)
                while view:
                    written = os.write(self._fd, view)
                    _check(written > 0, 'Journal write made no progress')
                    view = view[written:]
                os.fsync(self._fd)
            except (OSError, ValueError, TypeError, InfraError):
                raise JournalError('Cannot durably record infrastructure state') from None

    def close(self) -> None:
        for name in ('_fd', '_directory_fd'):
            descriptor = getattr(self, name, -1)
            if descriptor >= 0:
                setattr(self, name, -1)
                try:
                    os.close(descriptor)
                except OSError:
                    pass

    def __enter__(self) -> FileJournal:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


@dataclass(frozen=True, slots=True, repr=False)
class Credentials:
    """Ephemeral values kept out of repr/journals/errors; never inherited from env."""

    postgres_password: str
    redis_password: str

    def __post_init__(self) -> None:
        for value in (self.postgres_password, self.redis_password):
            _check(type(value) is str and re.fullmatch(r'[0-9a-f]{64}', value) is not None
                   and value != '0' * 64, 'Invalid generated infrastructure credentials')
        _check(self.postgres_password != self.redis_password,
               'Infrastructure credentials must be independent')

    def __repr__(self) -> str:
        return 'Credentials(<redacted>)'


@dataclass(frozen=True, slots=True)
class OwnedInfra:
    record: ResourceRecord
    credentials: Credentials = field(repr=False)


class DockerInfraAdapter:
    """Single-use owner for one intent; sequential calls only, no implicit cleanup.

    Engine/Journal plus clock/sleep are the offline fault-injection seams. Fake
    Engine responses can exercise every action without touching a real daemon.
    create returns VERIFIED container-side observations, not a supervisor grant.
    cleanup is only valid for this live owner's successful create; restart-time
    adoption/recovery and cleanup of UNKNOWN records are intentionally forbidden.
    """

    def __init__(self, engine: Engine, journal: Journal, *,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep,
                 readiness_timeout: float = 45.0):
        _check(type(readiness_timeout) in {int, float} and math.isfinite(readiness_timeout)
               and 0 < readiness_timeout <= 120, 'A bounded readiness timeout is required')
        self._engine = engine
        self._journal = journal
        self._clock = clock
        self._sleep = sleep
        self._timeout = readiness_timeout
        self._mutex = threading.Lock()
        self._record: ResourceRecord | None = None
        self._credentials: Credentials | None = None
        self._image_ids: dict[str, str] = {}
        self._specs: dict[str, dict] = {}
        self._sequence = 0
        self._removed: list[str] = []
        self._usable = False

    @property
    def record(self) -> ResourceRecord | None:
        return self._record

    def _save(self, event: str, *, pending: bool = False, operation_id: str | None = None) -> None:
        record = self._record
        _check(record is not None)
        self._sequence += 1
        entry = {
            'journal_version': 1, 'sequence': self._sequence, 'event': event, 'pending': pending,
            'intent': intent_to_dict(record.intent), 'state': record.state.value,
            'resources': asdict(record.resources) if record.resources is not None else None,
            'postgres': asdict(record.postgres) if record.postgres is not None else None,
            'redis': asdict(record.redis) if record.redis is not None else None,
            'uncertainty': record.uncertainty.value if record.uncertainty is not None else None,
            'image_ids': dict(self._image_ids), 'removed_ids': list(self._removed),
            'operation_id': operation_id,
        }
        self._journal.append(entry)

    def _set(self, record: ResourceRecord, event: str) -> None:
        previous = self._record
        self._record = record
        try:
            self._save(event)
        except BaseException:
            # Do not enter a terminal state if its durable result was not saved.
            # Creation IDs, however, remain in memory even if journaling fails.
            if record.state is ResourceState.REMOVED:
                self._record = previous
            raise

    def _unknown(self, reason: Uncertainty) -> None:
        self._usable = False
        if self._record is None or self._record.state in {
            ResourceState.UNKNOWN, ResourceState.QUARANTINED, ResourceState.REMOVED,
        }:
            return
        self._record = transition(self._record, ResourceState.UNKNOWN, uncertainty=reason)
        try:
            self._save('unknown-retain')
        except BaseException:
            # An earlier fsynced pending intent remains the recovery boundary.
            pass

    def _request(self, method: str, path: str, body: dict | None = None,
                 *, statuses: tuple[int, ...] = (200,), session: EngineSession | None = None,
                 terminal: bool = False) -> EngineResponse:
        response = (self._engine.request(method, path, body) if session is None
                    else session.request(method, path, body, terminal=terminal))
        _check(type(response) is EngineResponse and type(response.status) is int
               and response.status in statuses, 'Unexpected Engine response; resources retained')
        return response

    def _daemon(self, *, session: EngineSession | None = None) -> str:
        info = _object(self._request('GET', '/info', session=session).body)
        _check(info.get('OSType') == 'linux', 'Only an explicit Linux Engine is supported')
        daemon = info.get('ID')
        _check(self._record is not None)
        # ResourceIds validates the complete daemon identifier without coercion.
        ResourceIds(self._record.intent.run_id, self._record.intent.ownership_nonce, daemon)
        if self._record.resources is not None:
            _check(daemon == self._record.resources.daemon_id, 'Engine identity changed; resources retained')
        return daemon

    def _image(self, pin: ImagePin) -> str:
        data = _object(self._request('GET', '/images/' + quote(pin.reference, safe='') + '/json').body)
        _check(type(data.get('RepoDigests')) is list
               and pin.reference in {_canonical_digest(value) for value in data['RepoDigests']},
               'Requested image digest is not present locally; no pull is attempted')
        operating_system, architecture = pin.platform.value.split('/')
        _check(data.get('Os') == operating_system and data.get('Architecture') == architecture
               and data.get('Variant', '') in ('', 'v8')
               and (architecture == 'arm64' or data.get('Variant', '') == ''),
               'Local image does not match the explicit platform')
        return _full_id(data.get('Id'), image=True)

    def _labels(self, role: str) -> dict[str, str]:
        intent = self._record.intent
        return {_LABEL + 'version': str(intent.version), _LABEL + 'run': intent.run_id,
                _LABEL + 'nonce': intent.ownership_nonce, _LABEL + 'role': role}

    def _network(self, *, empty: bool = False) -> dict:
        resources = self._record.resources
        network_id = _full_id(resources.network_id)
        data = _object(self._request('GET', '/networks/' + network_id).body)
        _check(data.get('Id') == network_id and data.get('Driver') == 'bridge'
               and data.get('Scope') == 'local' and data.get('Internal') is False
               and data.get('Attachable') is False and data.get('Ingress') is False
               and data.get('EnableIPv6') is False)
        labels = _object(data.get('Labels'))
        _check(all(labels.get(key) == value for key, value in self._labels('network').items()),
               'Network ownership differs; resources retained')
        attached = _object(data.get('Containers'))
        expected = {value for value in (resources.postgres_container_id, resources.redis_container_id)
                    if value is not None and value not in self._removed}
        _check(set(attached) <= expected and (not empty or not attached),
               'Network has unexpected endpoints; no foreign resource will be touched')
        return data

    def _spec(self, role: str) -> dict:
        intent, credentials = self._record.intent, self._credentials
        postgres = role == 'postgres'
        port, data_path = ('5432', '/var/lib/postgresql/data') if postgres else ('6379', '/data')
        tmpfs = {data_path: 'rw,nosuid,nodev,noexec,size=1073741824,mode=0700' if postgres
                 else 'rw,nosuid,nodev,noexec,size=67108864,mode=0700',
                 '/tmp': 'rw,nosuid,nodev,noexec,size=67108864,mode=1777'}
        if postgres:
            tmpfs['/var/run/postgresql'] = 'rw,nosuid,nodev,noexec,size=16777216,mode=0777'
        environment = ['LANG=C.UTF-8']
        if postgres:
            environment += ['POSTGRES_DB=' + intent.database_name, 'POSTGRES_USER=' + intent.postgres_user,
                            'POSTGRES_PASSWORD=' + credentials.postgres_password,
                            'POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 --auth-local=trust']
            command = ['postgres', '-c', 'listen_addresses=*', '-c', 'e2e.run_nonce=' + intent.ownership_nonce]
        else:
            command = ['redis-server', '--bind', '0.0.0.0', '--protected-mode', 'yes',
                       '--requirepass', credentials.redis_password, '--save', '', '--appendonly', 'no',
                       '--databases', '16', '--maxmemory', '64mb', '--maxmemory-policy', 'noeviction']
        return {
            'Image': self._image_ids[role], 'Entrypoint': ['/usr/local/bin/docker-entrypoint.sh'],
            'Cmd': command, 'Env': environment, 'Labels': self._labels(role),
            'ExposedPorts': {port + '/tcp': {}}, 'Volumes': {},
            'HostConfig': {
                'NetworkMode': self._record.resources.network_id,
                'GroupAdd': [], 'CapAdd': [], 'CapDrop': [], 'Ulimits': [],
                'Sysctls': {}, 'CgroupnsMode': 'private',
                'PortBindings': {port + '/tcp': [{'HostIp': '127.0.0.1', 'HostPort': ''}]},
                'PublishAllPorts': False, 'Binds': [], 'Mounts': [], 'Tmpfs': tmpfs,
                'Privileged': False, 'ReadonlyRootfs': True, 'AutoRemove': False,
                'RestartPolicy': {'Name': 'no', 'MaximumRetryCount': 0},
                'PidMode': '', 'IpcMode': 'private', 'SecurityOpt': ['no-new-privileges:true'],
                'LogConfig': {'Type': 'none', 'Config': {}}, 'Init': False,
                'Memory': 1610612736 if postgres else 268435456, 'PidsLimit': 128,
                'ShmSize': 134217728 if postgres else 67108864,
            },
            'NetworkingConfig': {'EndpointsConfig': {self._record.resources.network_id: {}}},
        }

    def _container(self, role: str, *, running: bool = False) -> tuple[dict, ClientEndpoint | None, str]:
        resources = self._record.resources
        identifier = _full_id(getattr(resources, role + '_container_id'))
        data = _object(self._request('GET', '/containers/' + identifier + '/json').body)
        expected = self._specs[role]
        config, host = _object(data.get('Config')), _object(data.get('HostConfig'))
        _check(data.get('Id') == identifier and data.get('Image') == self._image_ids[role],
               'Container immutable identity differs; resources retained')
        _check(config.get('Image') == expected['Image'] and config.get('Entrypoint') == expected['Entrypoint']
               and config.get('Cmd') == expected['Cmd'])
        labels = _object(config.get('Labels'))
        _check(all(labels.get(key) == value for key, value in self._labels(role).items()),
               'Container ownership differs; resources retained')
        environment = config.get('Env')
        _check(type(environment) is list
               and all(value in environment for value in expected['Env']))
        for key in ('NetworkMode', 'PublishAllPorts', 'Privileged', 'ReadonlyRootfs', 'AutoRemove',
                    'RestartPolicy', 'PidMode', 'IpcMode', 'Tmpfs', 'LogConfig', 'SecurityOpt',
                    'Memory', 'PidsLimit', 'ShmSize', 'Init'):
            _check(host.get(key) == expected['HostConfig'][key],
                   'Container isolation configuration differs; resources retained')
        _check(not host.get('Binds') and not host.get('Mounts') and not host.get('VolumesFrom')
               and not host.get('Links') and not host.get('ExtraHosts')
               and not host.get('Devices') and not host.get('DeviceRequests')
               and not host.get('GroupAdd') and not host.get('CapAdd')
               and not host.get('Sysctls') and not host.get('UTSMode')
               and host.get('CgroupnsMode') == 'private')
        mounts = data.get('Mounts')
        _check(type(mounts) is list)
        for mount in mounts:
            mount = _object(mount)
            _check(mount.get('Type') == 'tmpfs'
                   and mount.get('Destination') in expected['HostConfig']['Tmpfs'],
                   'Persistent or host-mounted container data is forbidden')
        settings = _object(data.get('NetworkSettings'))
        networks = _object(settings.get('Networks'))
        _check(len(networks) == 1)
        attachment = _object(next(iter(networks.values())))
        # A created-but-not-started container may not yet have a network endpoint.
        _check(attachment.get('NetworkID') in (resources.network_id, '')
               and (not running or attachment.get('NetworkID') == resources.network_id),
               'Container attached to an unexpected network')
        requested_ports = _object(host.get('PortBindings'))
        port = '5432/tcp' if role == 'postgres' else '6379/tcp'
        _check(set(requested_ports) == {port} and type(requested_ports[port]) is list
               and len(requested_ports[port]) == 1)
        _check(_object(requested_ports[port][0]).get('HostIp') == '127.0.0.1',
               'Container port publication configuration differs')
        address = attachment.get('IPAddress')
        if not running:
            return data, None, address
        _check(_object(data.get('State')).get('Running') is True, 'Owned container is not running')
        _check(type(address) is str)
        try:
            numeric = ip_address(address)
        except ValueError:
            raise InfraError('Owned container has no numeric server address') from None
        _check(numeric.version == 4 and not numeric.is_loopback and not numeric.is_unspecified
               and not numeric.is_multicast and str(numeric) == address)
        port = '5432/tcp' if role == 'postgres' else '6379/tcp'
        published = _object(settings.get('Ports'))
        _check(set(published) == {port} and type(published[port]) is list and len(published[port]) == 1)
        binding = _object(published[port][0])
        host_port = binding.get('HostPort')
        _check(binding.get('HostIp') == '127.0.0.1' and type(host_port) is str
               and re.fullmatch(r'[1-9][0-9]{3,4}', host_port) is not None,
               'Container ports must be published only on IPv4 loopback')
        endpoint = ClientEndpoint('127.0.0.1', int(host_port))
        existing = self._record.postgres if role == 'postgres' else self._record.redis
        if existing is not None:
            _check(endpoint == existing.client and address == existing.server.address,
                   'Verified container route changed; resources retained')
        return data, endpoint, address

    def _mutation(self, event: str, method: str, path: str, body: dict | None = None,
                  *, statuses: tuple[int, ...], operation_id: str | None = None) -> EngineResponse:
        # No fallback to standalone request: identity and mutation must be on the
        # very same non-reconnecting connection, including across journal fsync.
        with self._engine.session() as session:
            self._daemon(session=session)
            self._save(event + '-pending', pending=True, operation_id=operation_id)
            return self._request(method, path, body, statuses=statuses, session=session, terminal=True)

    def _create_container(self, role: str) -> None:
        self._specs[role] = self._spec(role)
        name = 'math-agent-e2e-' + self._record.intent.run_id + '-' + role
        response = self._mutation('create-' + role, 'POST',
                                  '/containers/create?name=' + name + '&platform='
                                  + quote(self._record.intent.platform.value, safe=''),
                                  self._specs[role], statuses=(201,))
        data = _object(response.body)
        identifier = _full_id(data.get('Id'))
        resources = replace(self._record.resources, **{role + '_container_id': identifier})
        self._set(record_resources(self._record, resources), 'created-' + role)
        _check(not data.get('Warnings'), 'Container creation returned unreviewed warnings')
        self._container(role)
        self._network()

    @staticmethod
    def _stdout(data: object) -> bytes:
        _check(type(data) is bytes, 'Invalid non-TTY exec response')
        result = bytearray()
        position = 0
        while position < len(data):
            _check(len(data) - position >= 8, 'Truncated exec response')
            stream, zero, length = data[position], data[position + 1:position + 4], struct.unpack(
                '>I', data[position + 4:position + 8])[0]
            position += 8
            _check(stream in (1, 2) and zero == b'\x00\x00\x00' and length <= len(data) - position,
                   'Invalid exec frame')
            if stream == 1:
                result.extend(data[position:position + length])
            position += length
        return bytes(result)

    def _exec(self, role: str, command: list[str], environment: list[str]) -> tuple[int, bytes]:
        identifier = _full_id(getattr(self._record.resources, role + '_container_id'))
        response = self._mutation('probe-' + role + '-create', 'POST', '/containers/' + identifier + '/exec',
                                  {'AttachStdout': True, 'AttachStderr': True, 'Tty': False,
                                   'Cmd': command, 'Env': environment}, statuses=(201,))
        execution = _full_id(_object(response.body).get('Id'))
        self._save('probe-' + role + '-created', operation_id=execution)
        output = self._mutation('probe-' + role + '-start', 'POST', '/exec/' + execution + '/start',
                                {'Detach': False, 'Tty': False}, statuses=(200,),
                                operation_id=execution).body
        observation = _object(self._request('GET', '/exec/' + execution + '/json').body)
        _check(observation.get('ID') == execution and observation.get('ContainerID') == identifier
               and observation.get('Running') is False and type(observation.get('ExitCode')) is int,
               'Exec identity or completion is uncertain')
        self._save('probe-' + role + '-finished', operation_id=execution)
        return observation['ExitCode'], self._stdout(output)

    def _observe(self, postgres_endpoint: ClientEndpoint, postgres_address: str,
                 redis_endpoint: ClientEndpoint, redis_address: str) -> tuple[PostgresBinding, RedisBinding] | None:
        intent, credentials = self._record.intent, self._credentials
        query = (
            "SELECT json_build_object('address',host(inet_server_addr()),'port',inet_server_port(),"
            "'database',current_database(),'user',current_user,'nonce',current_setting('e2e.run_nonce'),"
            "'version',current_setting('server_version_num'),'vector',"
            "(SELECT default_version FROM pg_available_extensions WHERE name='vector'),"
            "'pg_trgm',EXISTS(SELECT 1 FROM pg_available_extensions WHERE name='pg_trgm'))::text"
        )
        code, output = self._exec('postgres', ['psql', '-X', '-w', '-h', postgres_address, '-p', '5432',
                                             '-U', intent.postgres_user, '-d', intent.database_name,
                                             '-A', '-t', '-v', 'ON_ERROR_STOP=1', '-c', query],
                                  ['PGPASSWORD=' + credentials.postgres_password, 'PGCONNECT_TIMEOUT=2'])
        if code != 0:
            return None
        data = _object(_json(output.strip()))
        _check(data.get('address') == postgres_address and data.get('port') == 5432
               and type(data.get('version')) is str and data['version'].isdigit()
               and 160000 <= int(data['version']) < 170000 and data.get('pg_trgm') is True,
               'PostgreSQL identity or required server version/extensions differ')
        vector = data.get('vector')
        _check(type(vector) is str and re.fullmatch(r'[0-9]+\.[0-9]+(?:\.[0-9]+)?', vector) is not None
               and tuple(int(part) for part in vector.split('.')) >= (0, 8),
               'PostgreSQL image must provide pgvector >= 0.8')
        postgres = PostgresBinding(postgres_endpoint, PostgresServerIdentity(
            data['address'], data['port'], data.get('database'), data.get('user'), data.get('nonce')))
        base = ['redis-cli', '--no-auth-warning', '--raw', '-h', redis_address, '-p', '6379', '-n', '15']
        environment = ['REDISCLI_AUTH=' + credentials.redis_password]
        code, output = self._exec('redis', base + ['INFO', 'server'], environment)
        if code != 0:
            return None
        try:
            fields = dict(line.split(':', 1) for line in output.decode('ascii').splitlines()
                          if line and not line.startswith('#') and ':' in line)
        except (UnicodeError, ValueError):
            raise InfraError('Invalid Redis identity observation') from None
        _check(re.fullmatch(r'7\.[0-9]+\.[0-9]+', fields.get('redis_version', '')) is not None,
               'Redis image must provide an explicit Redis 7 release')
        code, output = self._exec('redis', base + ['CLIENT', 'INFO'], environment)
        if code != 0:
            return None
        try:
            client = dict(item.split('=', 1) for item in output.decode('ascii').strip().split())
        except (UnicodeError, ValueError):
            raise InfraError('Invalid Redis client observation') from None
        _check(client.get('db') == '15', 'Redis actual selected database differs')
        redis = RedisBinding(redis_endpoint, RedisServerIdentity(redis_address, 6379, fields.get('run_id')), 15)
        return postgres, redis

    def create(self, intent: ResourceIntent) -> OwnedInfra:
        """Create once; any ambiguous outcome retains all resources in UNKNOWN.

        Explicit pins must already be cached. Credential values never enter the
        journal. No migration, schema reset, backend process or host DB connection
        occurs. Successful probes are executed only inside exact owned containers.
        """
        with self._mutex:
            _check(self._record is None and type(intent) is ResourceIntent,
                   'Adapter is single-use and requires a validated explicit intent')
            self._record = ResourceRecord(intent)
            try:
                self._save('prepared')
                daemon = self._daemon()
                self._image_ids = {'postgres': self._image(intent.postgres_image),
                                   'redis': self._image(intent.redis_image)}
                _check(self._image_ids['postgres'] != self._image_ids['redis'],
                       'Services must use distinct immutable images')
                self._credentials = Credentials(secrets.token_hex(32), secrets.token_hex(32))
                self._set(transition(self._record, ResourceState.CREATING), 'creating')
                self._set(record_resources(self._record, ResourceIds(intent.run_id, intent.ownership_nonce,
                                                                    daemon)), 'daemon-recorded')
                # Docker's Internal networks can suppress published ports. This
                # dedicated bridge is not an egress sandbox: host-side route
                # verification remains mandatory before future runtime grants.
                network = {'Name': 'math-agent-e2e-' + intent.run_id, 'CheckDuplicate': True,
                           'Driver': 'bridge', 'Internal': False, 'Attachable': False, 'Ingress': False,
                           'EnableIPv6': False, 'Labels': self._labels('network')}
                response = self._mutation('create-network', 'POST', '/networks/create', network, statuses=(201,))
                result = _object(response.body)
                network_id = _full_id(result.get('Id'))
                self._set(record_resources(self._record, replace(self._record.resources, network_id=network_id)),
                          'network-created')
                _check(not result.get('Warning'), 'Network creation returned unreviewed warnings')
                self._network()
                self._create_container('postgres')
                self._create_container('redis')
                self._set(transition(self._record, ResourceState.OWNED), 'owned')
                self._set(transition(self._record, ResourceState.STARTING), 'starting')
                for role in ('postgres', 'redis'):
                    identifier = _full_id(getattr(self._record.resources, role + '_container_id'))
                    self._mutation('start-' + role, 'POST', '/containers/' + identifier + '/start', statuses=(204,))
                    self._save('started-' + role)
                deadline = self._clock() + self._timeout
                for _ in range(1 + math.ceil(self._timeout / 0.25)):
                    self._daemon()
                    self._network()
                    _, postgres_endpoint, postgres_address = self._container('postgres', running=True)
                    _, redis_endpoint, redis_address = self._container('redis', running=True)
                    if self._record.postgres is None:
                        # The client endpoints and container-side server addresses
                        # are independently observed; equality is not required.
                        _check(postgres_endpoint.port != redis_endpoint.port)
                    bindings = self._observe(postgres_endpoint, postgres_address, redis_endpoint, redis_address)
                    if bindings is not None:
                        self._set(transition(self._record, ResourceState.VERIFIED,
                                             postgres=bindings[0], redis=bindings[1]), 'verified-container-side')
                        self._usable = True
                        return OwnedInfra(self._record, self._credentials)
                    if self._clock() >= deadline:
                        break
                    self._sleep(0.25)
                raise InfraError('Owned services did not become ready within the bounded probe window')
            except BaseException as error:
                reason = Uncertainty.INTERRUPTED if isinstance(error, (KeyboardInterrupt, SystemExit)) else (
                    Uncertainty.CREATE_OUTCOME_UNKNOWN if self._record.state is ResourceState.CREATING
                    else Uncertainty.OBSERVATION_INCOMPLETE)
                self._unknown(reason)
                if isinstance(error, (KeyboardInterrupt, SystemExit)):
                    raise
                raise InfraError('Infrastructure creation was not established; resources retained') from None

    def cleanup(self) -> ResourceRecord:
        """Remove only this live owner's verified full IDs; UNKNOWN is never cleaned.

        All three resources are inspected before any deletion; each delete gets a
        fresh daemon/identity/topology check and a durable pending entry. DELETE
        never requests volume removal or force-disconnection of a network peer.
        A failure stops cleanup immediately, retains the remainder, and marks
        UNKNOWN even if some prior exact-ID deletions were acknowledged.
        """
        with self._mutex:
            _check(self._usable and self._record is not None
                   and self._record.state is ResourceState.VERIFIED
                   and self._record.resources is not None and self._record.resources.complete,
                   'Only a successful live owner can clean its verified resource set')
            try:
                self._daemon()
                self._network()
                self._container('postgres', running=True)
                self._container('redis', running=True)
                self._set(transition(self._record, ResourceState.REVOKING), 'revoking')
                self._usable = False
                self._set(transition(self._record, ResourceState.REMOVING), 'removing')
                for role in ('redis', 'postgres'):
                    self._daemon()
                    self._container(role, running=True)
                    self._network()
                    identifier = _full_id(getattr(self._record.resources, role + '_container_id'))
                    self._mutation('remove-' + role, 'DELETE', '/containers/' + identifier + '?force=1&v=0',
                                   statuses=(204,))
                    self._removed.append(identifier)
                    self._save('removed-' + role)
                    self._daemon()
                    self._request('GET', '/containers/' + identifier + '/json', statuses=(404,))
                self._daemon()
                self._network(empty=True)
                network_id = _full_id(self._record.resources.network_id)
                self._mutation('remove-network', 'DELETE', '/networks/' + network_id, statuses=(204,))
                self._removed.append(network_id)
                self._save('removed-network')
                self._daemon()
                self._request('GET', '/networks/' + network_id, statuses=(404,))
                self._set(transition(self._record, ResourceState.REMOVED), 'removed')
                self._credentials = None
                return self._record
            except BaseException as error:
                self._unknown(Uncertainty.INTERRUPTED if isinstance(error, (KeyboardInterrupt, SystemExit))
                              else Uncertainty.OBSERVATION_INCOMPLETE)
                if isinstance(error, (KeyboardInterrupt, SystemExit)):
                    raise
                raise InfraError('Infrastructure cleanup is uncertain; remaining resources retained') from None
