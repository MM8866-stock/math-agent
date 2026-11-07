"""Test-only host-publication probes for an explicitly supplied OwnedInfra.

Importing this module performs no I/O. There is no configuration discovery, URL
parsing, retry, resource creation/cleanup, supervisor integration or runtime grant.
Only the existing psycopg2, asyncpg and redis dependencies are used.

PRECONDITION: the caller must retain the SAME live DockerInfraAdapter that created
``owned``, check ``adapter.record is owned.record`` and its current VERIFIED state
before EVERY call, and serialize connection use against adapter cleanup. An
OwnedInfra is an immutable snapshot, NOT durable ownership or live-grant evidence;
this module cannot establish the caller's relationship to that live adapter.

Every PostgreSQL connection is checked before it reaches caller SQL. Returned raw
connections are usable only until closed; transparent reconnect/recovery is not
supported. Redis returns observations only and always disconnects before return.
The caller owns closing successful PostgreSQL connections and sealing its process
environment: the PG* rejection is not synchronization against concurrent mutation
of os.environ. No .env, URL, environment value or default port supplies a target.
"""
from __future__ import annotations

import asyncio
from contextlib import suppress
import os
import re
import socket

import asyncpg
import psycopg2
from psycopg2.extensions import connection as PostgresConnection
import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from e2e_infra import (
    PostgresBinding, RedisBinding, ResourceRecord, ResourceState,
)
from e2e_infra_docker import Credentials, OwnedInfra


_CONNECT_TIMEOUT = 5
_STATEMENT_TIMEOUT_MS = 5000
_LOCK_TIMEOUT_MS = 1000
_APPLICATION_NAME = 'e2e-owned-connections'
_POSTGRES_OPTIONS = (
    f'-c statement_timeout={_STATEMENT_TIMEOUT_MS} '
    f'-c lock_timeout={_LOCK_TIMEOUT_MS}'
)
_IDENTITY_SELECT = (
    'SELECT host(inet_server_addr()), inet_server_port(), current_database(), '
    "current_user, current_setting('e2e.run_nonce')"
)


class OwnedConnectionError(RuntimeError):
    """A redacted connection/identity failure; no driver error or response body."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise OwnedConnectionError(message) from None


def _record(owned: OwnedInfra) -> ResourceRecord:
    _require(type(owned) is OwnedInfra, 'An explicit OwnedInfra is required')
    record = owned.record
    _require(type(record) is ResourceRecord and type(owned.credentials) is Credentials,
             'Validated owned infrastructure and credentials are required')
    _require(record.state is ResourceState.VERIFIED,
             'Only currently VERIFIED owned infrastructure may be probed')
    _require(record.resources is not None and record.resources.complete
             and type(record.postgres) is PostgresBinding
             and type(record.redis) is RedisBinding,
             'Complete verified client and server bindings are required')
    _require(record.postgres.client.host == record.redis.client.host == '127.0.0.1'
             and record.redis.selected_database == 15,
             'Only explicit loopback publications and Redis database 15 are allowed')
    return record


def _reject_postgres_environment() -> None:
    # Presence, including an empty value, is forbidden. In particular PGSERVICE,
    # PGSERVICEFILE, PGHOSTADDR and PGOPTIONS must never influence the connection.
    _require(not any(name.upper().startswith('PG') for name in os.environ),
             'Inherited PostgreSQL environment is forbidden')


def _postgres_parameters(owned: OwnedInfra, record: ResourceRecord) -> dict:
    return {
        'host': '127.0.0.1', 'hostaddr': '127.0.0.1',
        'port': record.postgres.client.port,
        'dbname': record.postgres.server.database_name,
        'user': record.postgres.server.user,
        'password': owned.credentials.postgres_password,
        'connect_timeout': _CONNECT_TIMEOUT,
        'options': _POSTGRES_OPTIONS,
        'sslmode': 'disable', 'gssencmode': 'disable',
        'channel_binding': 'disable', 'target_session_attrs': 'any',
        'application_name': _APPLICATION_NAME, 'client_encoding': 'UTF8',
        # The explicit password is nonempty; also rule out implicit .pgpass use.
        'passfile': os.devnull,
    }


def _postgres_identity(row: object, record: ResourceRecord) -> None:
    server = record.postgres.server
    expected = (server.address, server.port, server.database_name,
                server.user, server.instance_nonce)
    _require(type(row) is tuple and len(row) == 5
             and all(type(actual) is type(wanted) and actual == wanted
                     for actual, wanted in zip(row, expected)),
             'PostgreSQL server identity differs from the owned binding')


def postgres_connect(owned: OwnedInfra) -> PostgresConnection:
    """Return an idle psycopg2 connection after a read-only identity SELECT.

    Suitable for a synchronous SQLAlchemy ``creator``. Host publication and
    server identity deliberately differ under NAT. No SQL writes or caller SQL
    run before verification; startup options bound statement and lock waits.
    The caller must satisfy the live-adapter precondition in the module docstring.
    """
    connection = None
    try:
        record = _record(owned)
        _reject_postgres_environment()
        parameters = _postgres_parameters(owned, record)
        connection = psycopg2.connect(**parameters)
        actual = connection.info.dsn_parameters
        # Check libpq's final parameters BEFORE even the identity SELECT. Do not
        # retain or expose this mapping: future libpq versions may include secrets.
        _require(type(actual) is dict
                 and all(actual.get(key) == str(parameters[key]) for key in (
                     'host', 'hostaddr', 'port', 'dbname', 'user',
                     'connect_timeout', 'options', 'sslmode', 'gssencmode',
                     'channel_binding', 'target_session_attrs',
                 )), 'PostgreSQL effective connection parameters differ')
        with connection.cursor() as cursor:
            cursor.execute(_IDENTITY_SELECT)
            _postgres_identity(cursor.fetchone(), record)
        # End the read-only probe transaction before the caller/SQLAlchemy takes
        # ownership; no caller statement can enter an unverified transaction.
        connection.rollback()
        return connection
    except BaseException as error:
        if connection is not None:
            with suppress(Exception):
                connection.close()
        if isinstance(error, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
            raise
        raise OwnedConnectionError('Owned PostgreSQL connection was not verified') from None


async def postgres_connect_async(owned: OwnedInfra) -> asyncpg.Connection:
    """Return an asyncpg connection verified before any caller SQL.

    Suitable for SQLAlchemy's ``async_creator`` with ``postgresql+asyncpg``.
    asyncpg has no hostaddr parameter: its single explicit numeric host avoids
    DNS and alternative hosts. It receives no DSN, service, TLS fallback or env
    configuration. The caller must satisfy the live-adapter precondition above.
    """
    connection = None
    try:
        record = _record(owned)
        _reject_postgres_environment()
        connection = await asyncpg.connect(
            dsn=None, host='127.0.0.1', port=record.postgres.client.port,
            user=record.postgres.server.user,
            password=owned.credentials.postgres_password,
            database=record.postgres.server.database_name,
            passfile=os.devnull, service=None, servicefile=None,
            timeout=_CONNECT_TIMEOUT, command_timeout=_CONNECT_TIMEOUT,
            ssl=False, direct_tls=False, target_session_attrs='any',
            statement_cache_size=0,
            server_settings={
                'application_name': _APPLICATION_NAME,
                'statement_timeout': str(_STATEMENT_TIMEOUT_MS),
                'lock_timeout': str(_LOCK_TIMEOUT_MS),
            },
        )
        row = await connection.fetchrow(_IDENTITY_SELECT, timeout=_CONNECT_TIMEOUT)
        _postgres_identity(tuple(row) if row is not None else None, record)
        return connection
    except BaseException as error:
        if connection is not None:
            # Immediate abort also handles cancellation: no await/retry or pending
            # graceful-close exchange may keep an unverified connection alive.
            with suppress(Exception):
                connection.terminate()
        if isinstance(error, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
            raise
        raise OwnedConnectionError('Owned async PostgreSQL connection was not verified') from None


def _redis_fields(payload: object, *, client: bool) -> dict[str, str]:
    _require(type(payload) is str and len(payload) <= 65536,
             'Invalid owned Redis identity observation')
    fields: dict[str, str] = {}
    items = payload.strip().split() if client else payload.splitlines()
    for item in items:
        if not item or (not client and item.startswith('#')):
            continue
        key, separator, value = item.partition('=' if client else ':')
        _require(bool(key) and bool(separator) and key not in fields,
                 'Invalid owned Redis identity observation')
        fields[key] = value
    return fields


def redis_probe(owned: OwnedInfra) -> dict[str, str | int]:
    """Verify Redis 7/run_id and CLIENT INFO db15, then always disconnect.

    This deliberately returns no reusable Redis client/pool: a normal redis-py
    client may transparently reconnect after its initial identity check. The raw
    Connection is local to this sequential, one-shot probe, has zero retries and
    no background health/maintenance commands, and is discarded on any failure.
    Only AUTH, SELECT 15, INFO server and CLIENT INFO are needed; no data writes,
    supervisor guards, live grant or cleanup authority are introduced.
    """
    connection = None
    try:
        record = _record(owned)
        connection = redis.Connection(
            host='127.0.0.1', port=record.redis.client.port,
            password=owned.credentials.redis_password, username=None, db=15,
            socket_type=socket.AF_INET,
            socket_connect_timeout=_CONNECT_TIMEOUT,
            socket_timeout=_CONNECT_TIMEOUT,
            protocol=2, decode_responses=True, encoding='utf-8',
            encoding_errors='strict', driver_info=None, client_name=None,
            retry=Retry(NoBackoff(), 0), retry_on_error=[],
            retry_on_timeout=False, health_check_interval=0,
        )
        connection.connect()
        connection.send_command('INFO', 'server', check_health=False)
        server = _redis_fields(connection.read_response(), client=False)
        _require(server.get('run_id') == record.redis.server.instance_id
                 and re.fullmatch(r'7\.[0-9]+\.[0-9]+', server.get('redis_version', '')) is not None,
                 'Redis server identity or required major version differs')
        connection.send_command('CLIENT', 'INFO', check_health=False)
        client = _redis_fields(connection.read_response(), client=True)
        _require(client.get('db') == '15', 'Redis actual selected database differs')
        return {'run_id': server['run_id'], 'redis_version': server['redis_version'],
                'database': 15}
    except BaseException as error:
        if isinstance(error, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
            raise
        raise OwnedConnectionError('Owned Redis connection was not verified') from None
    finally:
        if connection is not None:
            with suppress(Exception):
                connection.disconnect()
