"""Pure, versioned data contracts for a future E2E infrastructure adapter.

Nothing here connects to Docker, allocates resources, generates credentials,
reads configuration, persists records, or authorizes an E2E run. In particular,
VERIFIED and GRANTED describe caller-supplied claims, not evidence established by
this module. The existing supervisor and its runtime gate are not integrated.

Digest syntax cannot establish image existence, platform support or contents.
Resource IDs, nonces and server observations must eventually be checked against
an independently owned daemon/container; accepting these objects is not proof of
isolation. No threat model, cleanup authority or reconciliation policy is implied.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from ipaddress import ip_address
import re


CONTRACT_VERSION = 1
DATABASE_NAME = 'questionbank_e2e'
REDIS_DATABASE = 15


class ContractError(ValueError):
    """Invalid or incomplete contract data; messages never echo input values."""


class Platform(str, Enum):
    LINUX_AMD64 = 'linux/amd64'
    LINUX_ARM64 = 'linux/arm64'


class ResourceState(str, Enum):
    PREPARED = 'prepared'
    CREATING = 'creating'
    OWNED = 'owned'
    STARTING = 'starting'
    VERIFIED = 'verified'
    GRANTED = 'granted'
    REVOKING = 'revoking'
    REMOVING = 'removing'
    REMOVED = 'removed'
    UNKNOWN = 'unknown'
    QUARANTINED = 'quarantined'


class Uncertainty(str, Enum):
    CREATE_OUTCOME_UNKNOWN = 'create-outcome-unknown'
    DAEMON_UNAVAILABLE = 'daemon-unavailable'
    IDENTITY_MISMATCH = 'identity-mismatch'
    OBSERVATION_INCOMPLETE = 'observation-incomplete'
    INTERRUPTED = 'interrupted'
    POLICY_UNRESOLVED = 'policy-unresolved'


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ContractError(message)


def _hex(value: str, length: int) -> None:
    _require(type(value) is str and re.fullmatch(r'[0-9a-f]{' + str(length) + '}', value) is not None,
             'identity must be a full-length lowercase hexadecimal string')
    _require(value != '0' * length, 'zero identity is not allowed')


def _user(value: str) -> None:
    _require(type(value) is str and re.fullmatch(r'[a-z_][a-z0-9_]{0,62}', value) is not None,
             'database user must be an explicit bounded SQL identifier')


def _server_address(value: str) -> None:
    _require(type(value) is str and '%' not in value, 'server address must be numeric and unscoped')
    try:
        address = ip_address(value)
    except ValueError:
        raise ContractError('server address must be a numeric IP address') from None
    _require(str(address) == value and not address.is_unspecified and not address.is_multicast
             and value != '255.255.255.255',
             'server address must be canonical unicast, not a wildcard')


def _keys(value: dict, expected: set[str]) -> None:
    _require(type(value) is dict and set(value) == expected,
             'document must have exactly the required contract fields')


@dataclass(frozen=True, slots=True)
class ImagePin:
    """Explicit registry/repository@sha256 pin for one concrete Linux platform.

    No tags, shorthand names, credentials, platform inference or defaults. Obvious
    placeholders are rejected, but an apparently random digest is NOT verified.
    The reference can identify a manifest or index; a future adapter must resolve
    its platform and verify the actual image before treating it as usable.
    """

    reference: str
    platform: Platform

    def __post_init__(self) -> None:
        _require(type(self.platform) is Platform, 'image platform must be a supported Platform')
        _require(type(self.reference) is str and len(self.reference) <= 512,
                 'image reference must be an explicit bounded string')
        part = r'[a-z0-9]+(?:[._-][a-z0-9]+)*'
        host = r'[a-z0-9]+(?:[.-][a-z0-9]+)*\.[a-z]{2,63}'
        match = re.fullmatch(
            r'(' + host + r')/(' + part + r'(?:/' + part + r')*)@sha256:([0-9a-f]{64})',
            self.reference,
        )
        _require(match is not None, 'image must be a canonical registry/repository@sha256 reference')
        registry, repository, digest = match.groups()
        _require(not (registry in {'example.com', 'example.net', 'example.org'}
                      or registry.endswith(('.example', '.invalid', '.test', '.localhost'))
                      or any(registry.endswith('.' + domain)
                             for domain in ('example.com', 'example.net', 'example.org'))),
                 'placeholder image registry is not allowed')
        placeholders = {'example', 'placeholder', 'todo', 'tbd', 'changeme', 'dummy', 'your-image'}
        _require(not set(repository.split('/')) & placeholders,
                 'placeholder image repository is not allowed')
        _require(not any(digest == digest[:width] * (64 // width)
                         for width in (1, 2, 4, 8, 16, 32)),
                 'patterned placeholder image digest is not allowed')


@dataclass(frozen=True, slots=True)
class ResourceIntent:
    """Complete immutable intent; it contains no passwords, paths or endpoints."""

    version: int
    run_id: str
    ownership_nonce: str
    platform: Platform
    postgres_image: ImagePin
    redis_image: ImagePin
    postgres_user: str
    database_name: str
    redis_database: int

    def __post_init__(self) -> None:
        _require(type(self.version) is int and self.version == CONTRACT_VERSION,
                 'unsupported resource contract version')
        _hex(self.run_id, 32)
        _hex(self.ownership_nonce, 64)
        _require(type(self.platform) is Platform, 'intent platform must be a supported Platform')
        _require(type(self.postgres_image) is ImagePin and type(self.redis_image) is ImagePin,
                 'both pinned images are required')
        _require(self.postgres_image.platform is self.platform and self.redis_image.platform is self.platform,
                 'all images must match the explicit intent platform')
        _require(self.postgres_image.reference != self.redis_image.reference,
                 'PostgreSQL and Redis must have distinct image pins')
        _user(self.postgres_user)
        _require(type(self.database_name) is str and self.database_name == DATABASE_NAME,
                 'only the fixed E2E database is allowed')
        _require(type(self.redis_database) is int and self.redis_database == REDIS_DATABASE,
                 'only Redis logical database 15 is allowed')


def intent_from_dict(document: dict) -> ResourceIntent:
    """Decode an already parsed, exact-key document; never coerce input values.

    JSON decoding and persistence are intentionally outside this module. A future
    decoder must reject duplicate JSON keys before supplying a dictionary here.
    """
    _keys(document, {'version', 'run_id', 'ownership_nonce', 'platform', 'postgres_image',
                     'redis_image', 'postgres_user', 'database_name', 'redis_database'})

    def platform(value: str) -> Platform:
        _require(type(value) is str, 'platform must be an explicit string')
        try:
            return Platform(value)
        except ValueError:
            raise ContractError('unsupported image platform') from None

    def image(value: dict) -> ImagePin:
        _keys(value, {'reference', 'platform'})
        return ImagePin(value['reference'], platform(value['platform']))

    return ResourceIntent(
        version=document['version'], run_id=document['run_id'],
        ownership_nonce=document['ownership_nonce'], platform=platform(document['platform']),
        postgres_image=image(document['postgres_image']), redis_image=image(document['redis_image']),
        postgres_user=document['postgres_user'], database_name=document['database_name'],
        redis_database=document['redis_database'],
    )


def intent_to_dict(intent: ResourceIntent) -> dict:
    """Return a fresh document, without saving it or including any credentials."""
    _require(type(intent) is ResourceIntent, 'a validated ResourceIntent is required')
    return {
        'version': intent.version, 'run_id': intent.run_id, 'ownership_nonce': intent.ownership_nonce,
        'platform': intent.platform.value,
        'postgres_image': {'reference': intent.postgres_image.reference,
                           'platform': intent.postgres_image.platform.value},
        'redis_image': {'reference': intent.redis_image.reference,
                        'platform': intent.redis_image.platform.value},
        'postgres_user': intent.postgres_user, 'database_name': intent.database_name,
        'redis_database': intent.redis_database,
    }


@dataclass(frozen=True, slots=True)
class ResourceIds:
    """Caller-asserted ownership scope and exact full Engine IDs, never names.

    Partial IDs are valid only as a creation/failure journal, not as ownership of
    a complete infrastructure set. None means 'not recorded', NOT 'does not exist'.
    An unknown create outcome therefore cannot authorize a retry or cleanup.
    """

    run_id: str
    ownership_nonce: str
    daemon_id: str
    network_id: str | None = None
    postgres_container_id: str | None = None
    redis_container_id: str | None = None

    def __post_init__(self) -> None:
        _hex(self.run_id, 32)
        _hex(self.ownership_nonce, 64)
        # Accommodate full modern Engine UUID/hex and legacy colon-separated IDs,
        # but never accept a context nickname or truncated daemon identifier.
        daemon_pattern = (r'(?:[0-9a-f]{64}'
                          r'|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
                          r'|[A-Z2-7]{4}(?::[A-Z2-7]{4}){11})')
        _require(type(self.daemon_id) is str
                 and re.fullmatch(daemon_pattern, self.daemon_id) is not None,
                 'an explicit full Engine daemon identity is required')
        _require(any(character not in '0:-' for character in self.daemon_id),
                 'zero daemon identity is not allowed')
        ids = [value for value in (self.network_id, self.postgres_container_id, self.redis_container_id)
               if value is not None]
        for value in ids:
            _hex(value, 64)
        _require(len(ids) == len(set(ids)), 'resource IDs must be distinct')

    @property
    def complete(self) -> bool:
        return all(value is not None for value in (
            self.network_id, self.postgres_container_id, self.redis_container_id))

    @property
    def has_known_resource(self) -> bool:
        return any(value is not None for value in (
            self.network_id, self.postgres_container_id, self.redis_container_id))


@dataclass(frozen=True, slots=True)
class ClientEndpoint:
    """Host-side published endpoint; never reused as the server's SQL identity."""

    host: str
    port: int

    def __post_init__(self) -> None:
        _require(type(self.host) is str and self.host == '127.0.0.1',
                 'client endpoint must use the exact numeric IPv4 loopback')
        _require(type(self.port) is int and 1024 <= self.port <= 65535,
                 'client endpoint requires an explicit unprivileged port')


@dataclass(frozen=True, slots=True)
class PostgresServerIdentity:
    """Server-side observations, to be compared with independently owned resources.

    address/port describe the PostgreSQL server, not its host NAT publication.
    instance_nonce is the intended per-run cluster identity; supplying it is not
    evidence that a real SQL connection returned it.
    """

    address: str
    port: int
    database_name: str
    user: str
    instance_nonce: str

    def __post_init__(self) -> None:
        _server_address(self.address)
        _require(type(self.port) is int and self.port == 5432,
                 'PostgreSQL server port must be the explicit internal port')
        _require(type(self.database_name) is str and self.database_name == DATABASE_NAME,
                 'PostgreSQL server must identify the fixed E2E database')
        _user(self.user)
        _hex(self.instance_nonce, 64)


@dataclass(frozen=True, slots=True)
class RedisServerIdentity:
    """Server-side address/port and the observed Redis INFO server run_id."""

    address: str
    port: int
    instance_id: str

    def __post_init__(self) -> None:
        _server_address(self.address)
        _require(type(self.port) is int and self.port == 6379,
                 'Redis server port must be the explicit internal port')
        _hex(self.instance_id, 40)


@dataclass(frozen=True, slots=True)
class PostgresBinding:
    client: ClientEndpoint
    server: PostgresServerIdentity

    def __post_init__(self) -> None:
        _require(type(self.client) is ClientEndpoint and type(self.server) is PostgresServerIdentity,
                 'PostgreSQL requires separate validated client and server identities')


@dataclass(frozen=True, slots=True)
class RedisBinding:
    client: ClientEndpoint
    server: RedisServerIdentity
    selected_database: int

    def __post_init__(self) -> None:
        _require(type(self.client) is ClientEndpoint and type(self.server) is RedisServerIdentity,
                 'Redis requires separate validated client and server identities')
        _require(type(self.selected_database) is int and self.selected_database == REDIS_DATABASE,
                 'Redis binding requires the actual selected logical database 15')


@dataclass(frozen=True, slots=True)
class ResourceRecord:
    """Immutable lifecycle claim with IDs retained even after removal or failure.

    Only VERIFIED/GRANTED require complete observations. UNKNOWN records an
    uncertain outcome and permits no automatic recovery: its only next state is
    terminal QUARANTINED. Neither state proves absence or authorizes deletion.
    Direct construction validates a snapshot, not its history or provenance;
    transition() additionally validates edges. No state grants runtime authority.
    """

    intent: ResourceIntent
    state: ResourceState = ResourceState.PREPARED
    resources: ResourceIds | None = None
    postgres: PostgresBinding | None = None
    redis: RedisBinding | None = None
    uncertainty: Uncertainty | None = None

    def __post_init__(self) -> None:
        _require(type(self.intent) is ResourceIntent and type(self.state) is ResourceState,
                 'record requires a validated intent and an explicit ResourceState')
        if self.resources is not None:
            _require(type(self.resources) is ResourceIds, 'record requires validated resource IDs')
            _require(self.resources.run_id == self.intent.run_id
                     and self.resources.ownership_nonce == self.intent.ownership_nonce,
                     'resource IDs must belong to the exact intent scope')
        _require((self.postgres is None) == (self.redis is None),
                 'client/server bindings must be supplied as a complete pair')
        if self.postgres is not None:
            _require(type(self.postgres) is PostgresBinding and type(self.redis) is RedisBinding,
                     'record requires validated service bindings')
            _require(self.resources is not None and self.resources.complete,
                     'service observations require a complete resource set')
            _require(self.postgres.server.user == self.intent.postgres_user
                     and self.postgres.server.instance_nonce == self.intent.ownership_nonce,
                     'PostgreSQL server identity must match the exact intent')
            _require(self.postgres.client.port != self.redis.client.port,
                     'PostgreSQL and Redis client endpoints must be distinct')
        if self.state is ResourceState.PREPARED:
            _require(self.resources is None and self.postgres is None,
                     'prepared intent cannot already claim resources or observations')
        if self.state in {ResourceState.CREATING, ResourceState.OWNED, ResourceState.STARTING}:
            _require(self.postgres is None, 'service observations cannot precede verification')
        if self.state in {ResourceState.OWNED, ResourceState.STARTING,
                          ResourceState.VERIFIED, ResourceState.GRANTED}:
            _require(self.resources is not None and self.resources.complete,
                     'this state requires all exact owned resource IDs')
        if self.state in {ResourceState.VERIFIED, ResourceState.GRANTED}:
            _require(self.postgres is not None, 'this state requires both client/server bindings')
        if self.state in {ResourceState.REVOKING, ResourceState.REMOVING, ResourceState.REMOVED}:
            _require(self.resources is not None and self.resources.has_known_resource,
                     'resource teardown states require recorded exact resource IDs')
        if self.state in {ResourceState.UNKNOWN, ResourceState.QUARANTINED}:
            _require(type(self.uncertainty) is Uncertainty, 'uncertain states require an explicit reason')
        else:
            _require(self.uncertainty is None, 'uncertainty cannot be silently cleared into a normal state')


def record_resources(record: ResourceRecord, resources: ResourceIds) -> ResourceRecord:
    """Append known IDs during creation, never clear/reassign an ID or daemon.

    This does not discover resources or establish ownership. The caller must not
    call it with guessed IDs or treat a missing ID as a safe create retry.
    """
    _require(type(record) is ResourceRecord and type(resources) is ResourceIds,
             'validated record and resource IDs are required')
    _require(record.state is ResourceState.CREATING,
             'resource IDs can only be appended while creating')
    previous = record.resources
    if previous is not None:
        _require(previous.daemon_id == resources.daemon_id,
                 'resource journal cannot switch daemons')
        for name in ('network_id', 'postgres_container_id', 'redis_container_id'):
            value = getattr(previous, name)
            _require(value is None or value == getattr(resources, name),
                     'recorded resource identity cannot be cleared or replaced')
    return replace(record, resources=resources)


def transition(
    record: ResourceRecord,
    target: ResourceState,
    *,
    postgres: PostgresBinding | None = None,
    redis: RedisBinding | None = None,
    uncertainty: Uncertainty | None = None,
) -> ResourceRecord:
    """Return a new validated claim for one allowed edge; perform no action.

    Observations may only be introduced by STARTING -> VERIFIED and are retained
    thereafter. UNKNOWN cannot become owned/verified/removed, even with new IDs;
    reconciliation would require a separately specified future contract.
    """
    _require(type(record) is ResourceRecord and type(target) is ResourceState,
             'transition requires a validated record and an explicit target state')
    ordinary = {
        ResourceState.PREPARED: {ResourceState.CREATING},
        ResourceState.CREATING: {ResourceState.OWNED, ResourceState.REVOKING},
        ResourceState.OWNED: {ResourceState.STARTING, ResourceState.REVOKING},
        ResourceState.STARTING: {ResourceState.VERIFIED, ResourceState.REVOKING},
        ResourceState.VERIFIED: {ResourceState.GRANTED, ResourceState.REVOKING},
        ResourceState.GRANTED: {ResourceState.REVOKING},
        ResourceState.REVOKING: {ResourceState.REMOVING},
        ResourceState.REMOVING: {ResourceState.REMOVED},
    }
    allowed = ordinary.get(record.state, set())
    if record.state in ordinary:
        allowed = allowed | {ResourceState.UNKNOWN, ResourceState.QUARANTINED}
    elif record.state is ResourceState.UNKNOWN:
        allowed = {ResourceState.QUARANTINED}
    _require(target in allowed, 'resource state transition is not allowed')
    if target is ResourceState.VERIFIED:
        _require(type(postgres) is PostgresBinding and type(redis) is RedisBinding,
                 'verification transition requires both independent service observations')
    else:
        _require(postgres is None and redis is None,
                 'service observations cannot be replaced outside verification')
        postgres, redis = record.postgres, record.redis
    if record.state is ResourceState.UNKNOWN:
        _require(uncertainty is None or uncertainty is record.uncertainty,
                 'quarantine must preserve the original uncertainty reason')
        uncertainty = record.uncertainty
    return replace(record, state=target, postgres=postgres, redis=redis, uncertainty=uncertainty)
