"""In-memory, cooperative authority over one live dedicated-infrastructure owner.

This is NOT wired into e2e_control or its runtime gate. CAPABILITY_PROTOCOL is the
version of the DTOs in THIS module, not the legacy supervisor protocol. An active
snapshot means only that this authority still holds its original VERIFIED owner;
it does not prove host-publication connectivity, child lifetime or runtime safety.

Construction, checks and grant issuance perform no I/O. Only an explicit
``revoke(cleanup=True)`` may call the bound owner's cleanup, under the same lock.
The caller must hand this object exclusive responsibility for owner use/cleanup:
calling adapter.cleanup directly bypasses that serialization. The lock covers a
live check and creation of a DTO, NOT subsequent use of an issued DTO/connection.
Already issued copies cannot be remotely recalled. Future controllers must still
recheck the live capability before each connection/side effect and serialize any
longer-lived connection use against teardown themselves.

The adapter, journal, caller and same-UID Python code are trusted; this is not an
OS sandbox or a provenance proof against arbitrary in-process mutation. No journal
or wire decoder can construct an authority here. Secrets leave it only through an
explicit backend_grant for setup/api/worker and that DTO's explicit to_wire().
Never persist or log that private wire mapping, dataclass dumps or connection
errors. The intentionally tiny public DTO contains no ownership nonce, resource
bindings, authentication material or URLs.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import re
import threading
from typing import Callable, Literal

from e2e_infra import (
    ClientEndpoint, ImagePin, PostgresBinding, PostgresServerIdentity,
    RedisBinding, RedisServerIdentity, ResourceIds, ResourceIntent,
    ResourceRecord, ResourceState,
)
from e2e_infra_docker import Credentials, DockerInfraAdapter, OwnedInfra


CAPABILITY_PROTOCOL = 1
BackendPurpose = Literal['setup', 'api', 'worker']
_BACKEND_PURPOSES = frozenset({'setup', 'api', 'worker'})


class CapabilityError(RuntimeError):
    """A value-free ownership/authorization failure, never a driver error."""


class _PrivateWire(dict):
    """JSON-compatible, deliberately secret-bearing data with a redacted repr.

    This only prevents an accidental plain print/repr of a mapping. Explicit
    json.dumps, iteration, indexing and generic serializers still reveal values;
    they must be used only by the future authorized private transport.
    """

    def __repr__(self) -> str:
        return 'PrivateCapabilityWire(<redacted>)'

    def __str__(self) -> str:
        return self.__repr__()


def _private_wire(values: dict[str, object]) -> dict[str, object]:
    # A fresh wrapper at EVERY nesting level avoids a secret-bearing nested dict
    # escaping through an innocent repr of wire['postgres'] or wire['resources'].
    return _PrivateWire({key: _private_wire(value) if type(value) is dict else value
                         for key, value in values.items()})


def _require(condition: bool) -> None:
    if not condition:
        raise CapabilityError('Live infrastructure authority was not established')


@dataclass(frozen=True, slots=True)
class PublicGrant:
    """Public authority snapshot only; constructing a DTO grants no authority."""

    run_id: str
    active: bool
    protocol: int = field(default=CAPABILITY_PROTOCOL, init=False)

    def __post_init__(self) -> None:
        _require(type(self.run_id) is str
                 and re.fullmatch(r'[0-9a-f]{32}', self.run_id) is not None
                 and self.run_id != '0' * 32 and type(self.active) is bool)

    def to_wire(self) -> dict[str, object]:
        """Return a fresh, exact-key public mapping; safe for status/inspect."""
        return {'protocol': self.protocol, 'run_id': self.run_id, 'active': self.active}


@dataclass(frozen=True, slots=True, repr=False)
class BackendGrant:
    """An immutable private snapshot, NOT a renewed live authorization.

    Nested source values stay private and immutable; to_wire builds independent
    nested dictionaries on every call. Its intentionally secret-bearing result
    must travel only over the future live, purpose-authorized control channel.
    Do not use generic dataclass serialization or journal this DTO.
    """

    run_id: str
    purpose: BackendPurpose
    _record: ResourceRecord = field(repr=False)
    _credentials: Credentials = field(repr=False)
    protocol: int = field(default=CAPABILITY_PROTOCOL, init=False)

    def __post_init__(self) -> None:
        # A DTO is forgeable and never ownership evidence, but still reject an
        # invalid schema rather than accidentally serialize a partial snapshot.
        try:
            _require(type(self.run_id) is str and type(self.purpose) is str
                     and self.purpose in _BACKEND_PURPOSES)
            record, credentials = _validated_copy(OwnedInfra(self._record, self._credentials))
            _require(self.run_id == record.intent.run_id)
            object.__setattr__(self, '_record', record)
            object.__setattr__(self, '_credentials', credentials)
        except Exception:
            raise CapabilityError('Invalid private capability snapshot') from None

    def __repr__(self) -> str:
        return 'BackendGrant(<redacted>)'

    def to_wire(self) -> dict[str, object]:
        """Explicit private wire schema; client publications are not server IDs."""
        record = self._record
        resources = record.resources
        postgres, redis = record.postgres, record.redis
        return _private_wire({
            'protocol': self.protocol, 'run_id': self.run_id, 'active': True,
            'purpose': self.purpose, 'ownership_nonce': record.intent.ownership_nonce,
            'resources': {
                'daemon_id': resources.daemon_id, 'network_id': resources.network_id,
                'postgres_container_id': resources.postgres_container_id,
                'redis_container_id': resources.redis_container_id,
            },
            'postgres': {
                'client': {'host': postgres.client.host, 'port': postgres.client.port},
                'server': {
                    'address': postgres.server.address, 'port': postgres.server.port,
                    'database_name': postgres.server.database_name,
                    'user': postgres.server.user,
                    'instance_nonce': postgres.server.instance_nonce,
                },
                'password': self._credentials.postgres_password,
            },
            'redis': {
                'client': {'host': redis.client.host, 'port': redis.client.port},
                'server': {
                    'address': redis.server.address, 'port': redis.server.port,
                    'instance_id': redis.server.instance_id,
                },
                'selected_database': redis.selected_database,
                'password': self._credentials.redis_password,
            },
        })


def _validated_copy(owned: OwnedInfra) -> tuple[ResourceRecord, Credentials]:
    """Revalidate every nested contract, without converting a snapshot to authority."""
    _require(type(owned) is OwnedInfra)
    record, credentials = owned.record, owned.credentials
    _require(type(record) is ResourceRecord and type(credentials) is Credentials
             and record.state is ResourceState.VERIFIED)
    intent, resources = record.intent, record.resources
    postgres, redis = record.postgres, record.redis
    _require(type(intent) is ResourceIntent and type(resources) is ResourceIds
             and resources.complete and type(postgres) is PostgresBinding
             and type(redis) is RedisBinding)
    _require(type(intent.postgres_image) is ImagePin and type(intent.redis_image) is ImagePin
             and type(postgres.client) is ClientEndpoint
             and type(postgres.server) is PostgresServerIdentity
             and type(redis.client) is ClientEndpoint
             and type(redis.server) is RedisServerIdentity)
    # Reconstruct only from the retained live objects, never from a caller's
    # dictionary/journal. Each constructor checks exact types and invariants,
    # including run/nonce agreement, complete full IDs and distinct publications.
    snapshot = ResourceRecord(
        intent=replace(intent, postgres_image=replace(intent.postgres_image),
                       redis_image=replace(intent.redis_image)),
        state=record.state, resources=replace(resources),
        postgres=replace(postgres, client=replace(postgres.client), server=replace(postgres.server)),
        redis=replace(redis, client=replace(redis.client), server=replace(redis.server)),
        uncertainty=record.uncertainty,
    )
    return snapshot, replace(credentials)


def _references(owned: OwnedInfra) -> tuple[object, ...]:
    """Pin object identities as well as values; a replacement never rebases scope."""
    record = owned.record
    return (record, record.intent, record.intent.postgres_image, record.intent.redis_image,
            record.resources, record.postgres, record.postgres.client, record.postgres.server,
            record.redis, record.redis.client, record.redis.server, owned.credentials)


def _bind_owner(adapter: DockerInfraAdapter, owned: OwnedInfra) -> tuple[
    str, Callable[[], tuple[ResourceRecord, Credentials]], Callable[[], ResourceRecord],
]:
    """Bind the SAME successful owner and its original immutable scope in closures."""
    _require(type(adapter) is DockerInfraAdapter and type(owned) is OwnedInfra)
    baseline, baseline_credentials = _validated_copy(owned)
    references = _references(owned)

    def live() -> tuple[ResourceRecord, Credentials]:
        # The adapter currently exposes record but has no public ownership-check
        # method. These two narrow private seams also prevent substituting an
        # independently constructed OwnedInfra with different credentials. Keep
        # this dependency explicit until the adapter offers an equivalent API.
        _require(adapter.record is owned.record and adapter._usable is True
                 and adapter._credentials is owned.credentials)
        current, credentials = _validated_copy(owned)
        _require(all(actual is expected for actual, expected in zip(_references(owned), references))
                 and current == baseline and credentials == baseline_credentials)
        return current, credentials

    owner_cleanup = adapter.cleanup

    def cleanup() -> ResourceRecord:
        # Bound once to this owner, never an arbitrary callback supplied at
        # teardown. Cleanup must retain the entire original scope after removal.
        result = owner_cleanup()
        _require(type(result) is ResourceRecord
                 and adapter.record is result
                 and result == replace(baseline, state=ResourceState.REMOVED))
        return result

    live()  # Fail before publishing an authority for an incomplete/stale owner.
    return baseline.intent.run_id, live, cleanup


class LiveInfraAuthority:
    """Single-owner, monotonic revocation; no I/O or automatic resource cleanup.

    The non-reentrant lock serializes every live check/grant with revocation and
    optional bound cleanup. The adapter remains VERIFIED while grants are active:
    this class never transitions it to GRANTED or reconstructs it after a crash.
    A failed check permanently revokes this authority. A fresh valid-looking
    record, replacement bindings or later restoration cannot reopen it.
    """

    def __init__(self, adapter: DockerInfraAdapter, owned: OwnedInfra) -> None:
        self.__lock = threading.Lock()
        self.__revoked = False
        self.__cleanup_attempted = False
        with self.__lock:
            try:
                self.__run_id, self.__live, self.__cleanup = _bind_owner(adapter, owned)
            except Exception:
                raise CapabilityError('Live infrastructure authority was not established') from None

    def __repr__(self) -> str:
        return 'LiveInfraAuthority(<redacted>)'

    def __checked(self) -> tuple[ResourceRecord, Credentials]:
        # Caller holds __lock. Ordinary errors latch closed without exposing
        # contract fields, credentials or adapter/driver exception text.
        if self.__revoked:
            raise CapabilityError('Live infrastructure authority is revoked')
        try:
            return self.__live()
        except Exception:
            self.__revoked = True
            raise CapabilityError('Live infrastructure authority is no longer valid') from None

    def public_snapshot(self) -> PublicGrant:
        """Return only protocol/run_id/active; invalid owners become inactive forever."""
        with self.__lock:
            if not self.__revoked:
                try:
                    self.__checked()
                except CapabilityError:
                    pass
            return PublicGrant(self.__run_id, not self.__revoked)

    def backend_grant(self, purpose: BackendPurpose) -> BackendGrant:
        """Issue secrets only for an explicit runtime-checked backend purpose."""
        with self.__lock:
            if type(purpose) is not str or purpose not in _BACKEND_PURPOSES:
                raise CapabilityError('Only setup, api and worker may receive a private grant')
            record, credentials = self.__checked()
            return BackendGrant(self.__run_id, purpose, record, credentials)

    def revoke(self, *, cleanup: bool = False) -> ResourceRecord | None:
        """Permanently close first; optionally attempt the bound cleanup exactly once.

        A later revoke(cleanup=True) after revoke() is allowed, but cleanup is
        never retried, including after failure or an interrupted attempt. The
        original live owner/scope is rechecked before cleanup is called; UNKNOWN,
        stale or replaced owners are not cleaned. This method does not release a
        durable lease, establish descendant absence or authorize crash recovery.
        Only the explicit cleanup=True call may perform I/O. Adapter cleanup must
        not reenter this authority while the non-reentrant lock is held.
        """
        with self.__lock:
            self.__revoked = True
            if type(cleanup) is not bool:
                raise CapabilityError('Cleanup requires an explicit boolean choice')
            if not cleanup:
                return None
            if self.__cleanup_attempted:
                raise CapabilityError('Owned cleanup has already been attempted')
            self.__cleanup_attempted = True
            try:
                self.__live()
                result = self.__cleanup()
                _require(type(result) is ResourceRecord and result.state is ResourceState.REMOVED)
                return result
            except Exception:
                raise CapabilityError('Owned cleanup was not established; authority remains revoked') from None
