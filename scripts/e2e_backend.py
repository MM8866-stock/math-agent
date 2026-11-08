"""Trusted E2E child bootstrap; invoked with -I -B, before importing app.config."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import socket
import stat
import sys
import re
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e_control import (FERNET_KEY, REPO, CAPABILITY_PROTOCOL, PROTOCOL, check_backend,
                         validate_owned_paths, _environment, claim_backend, finish_setup,
                         claim_api_listener, _api_listener_identity, _private_response)
from e2e_infra import (ClientEndpoint, PostgresServerIdentity, RedisServerIdentity,
                       ResourceIds, REDIS_DATABASE)

_CONTEXT = None
_PURPOSE = None
_SETUP_TICKET = None
_API_LISTENER = None


def _close_api_listener() -> None:
    global _API_LISTENER
    listener, _API_LISTENER = _API_LISTENER, None
    if listener is not None:
        # close only this process's duplicate; never shutdown the shared socket.
        listener.close()


def _backend_context(response: dict, purpose: str) -> dict:
    """Validate a private response and adapt only for the existing local guards.

    This DTO parser is NOT an ownership constructor. Authority comes from the
    live purpose-token exchange; every operation must renew it with check-backend.
    Never call this with inspect, a journal or frontend context as a fallback.
    """
    try:
        capability = response['capability']
        if (type(purpose) is not str or purpose not in ('setup', 'api', 'worker')
                or response['protocol'] != PROTOCOL or response['active'] is not True
                or response['purpose'] != purpose
                or response['authorized_action'] not in ('claim-' + purpose, 'check-backend')
                or type(capability['protocol']) is not int or capability['protocol'] != CAPABILITY_PROTOCOL
                or capability['active'] is not True
                or capability['purpose'] != purpose or capability['run_id'] != response['run_id']
                or set(capability) != {'protocol', 'run_id', 'active', 'purpose', 'ownership_nonce',
                                       'resources', 'postgres', 'redis'}):
            raise ValueError
        resources = ResourceIds(response['run_id'], capability['ownership_nonce'], **capability['resources'])
        if not resources.complete:
            raise ValueError
        postgres, redis = capability['postgres'], capability['redis']
        if (set(postgres) != {'client', 'server', 'password'}
                or set(redis) != {'client', 'server', 'password', 'selected_database'}):
            raise ValueError
        pg_client, pg_server = ClientEndpoint(**postgres['client']), PostgresServerIdentity(**postgres['server'])
        redis_client = ClientEndpoint(**redis['client'])
        RedisServerIdentity(**redis['server'])  # Validate the independent server identity schema.
        if (pg_client == redis_client or pg_server.instance_nonce != resources.ownership_nonce
                or type(redis['selected_database']) is not int or redis['selected_database'] != REDIS_DATABASE
                or any(type(value) is not str or re.fullmatch(r'[0-9a-f]{64}', value) is None
                       for value in (postgres['password'], redis['password']))):
            raise ValueError
        grant = dict(response)
        grant.pop('setup_ticket', None)
        pg_auth = quote(pg_server.user, safe='') + ':' + quote(postgres['password'], safe='')
        pg_target = f'{pg_auth}@{pg_client.host}:{pg_client.port}/{pg_server.database_name}'
        grant.update(database_sync='postgresql+psycopg2://' + pg_target,
                     database_async='postgresql+asyncpg://' + pg_target,
                     db_host=pg_client.host, db_port=pg_client.port, db_user=pg_server.user,
                     redis=f'redis://default:{quote(redis["password"], safe="")}@{redis_client.host}:{redis_client.port}/{REDIS_DATABASE}',
                     redis_host=redis_client.host, redis_port=redis_client.port)
        # Keep client publication and independently observed server identities
        # separate. DB/Redis creators consume both: a NAT publication is never
        # substituted for the independently verified internal server identity.
        return _private_response(grant)
    except (KeyError, TypeError, ValueError):
        raise RuntimeError('E2E_CONTROL: invalid private backend capability') from None


def require_backend_context() -> dict:
    if _CONTEXT is None or _PURPOSE not in ('setup', 'api', 'worker'):
        raise RuntimeError('E2E_CONTROL: direct backend entry is closed; use trusted bootstrap')
    grant = _backend_context(check_backend(_PURPOSE), _PURPOSE)
    # Authorization/lifecycle envelope fields legitimately vary after claim;
    # the complete private resource/runtime scope must never silently rebase.
    def stable(value):
        return {key: item for key, item in value.items()
                if key not in ('authorized_action', 'lifecycle_phase')}
    if stable(grant) != stable(_CONTEXT):
        raise RuntimeError('E2E_CONTROL: backend ownership or private scope changed')
    validate_owned_paths(grant)
    if os.environ.get('ENV') != 'testing' or os.environ.get('E2E_ALLOW_RESET') != '1':
        raise RuntimeError('E2E_CONTROL: reset requires ENV=testing and explicit E2E_ALLOW_RESET=1')
    if os.environ.get('AUTH_BYPASS_FOR_TEST') != grant['auth_bypass']:
        raise RuntimeError('E2E_CONTROL: process authentication setting differs from grant')
    return grant


def require_setup_context() -> dict:
    grant = require_backend_context()
    if _PURPOSE != 'setup' or grant.get('lifecycle_phase') != 'setting-up':
        raise RuntimeError('E2E_CONTROL: reset/seed belongs only to the single claimed setup process')
    return grant


def _network_guard(grant):
    allowed = {(grant['db_host'], grant['db_port']), (grant['redis_host'], grant['redis_port'])}
    fake_endpoint = ('127.0.0.1', grant['fake_port'])
    if grant.get('fake_cases') == 'import_pipeline':
        if fake_endpoint in allowed:
            raise RuntimeError('E2E_CONTROL: fixture endpoint aliases a private resource')
    else:
        allowed.add(fake_endpoint)
    def audit(event, args):
        if event != 'socket.connect':
            return
        sock, address = args
        if sock.family == socket.AF_UNIX:
            from e2e_control import SOCKET_PATH
            valid = address == str(SOCKET_PATH)
        else:
            valid = isinstance(address, tuple) and tuple(address[:2]) in allowed
        if not valid:
            raise RuntimeError('E2E_CONTROL: outbound target is not in the exact runtime allowlist')
    sys.addaudithook(audit)


def _storage_guard(grant):
    """Confine Python-side mutations to owned storage/tmp; never clean host paths.

    This is a cooperative harness guard, not an OS sandbox for arbitrary native
    code. Backend subprocess creation is closed because a new executable would
    otherwise lose these process-local guards.
    """
    import fcntl
    import stat
    roots = (Path(grant['storage']), Path(grant['root']) / 'tmp')
    def fd_path(fd):
        if sys.platform == 'darwin':
            return Path(os.fsdecode(fcntl.fcntl(fd, 50, bytes(1024)).split(b'\0', 1)[0]))
        if sys.platform.startswith('linux'):
            return Path(os.readlink('/proc/self/fd/' + str(fd)))
        raise RuntimeError('E2E_CONTROL: unsupported descriptor ownership platform')
    def checked(value, directory_fd=-1):
        if isinstance(value, int):
            candidate = fd_path(value)
        else:
            candidate = Path(os.fsdecode(value))
            if not candidate.is_absolute():
                candidate = (fd_path(directory_fd) if directory_fd not in (-1, None) else Path.cwd()) / candidate
        candidate = Path(os.path.abspath(candidate))
        root = next((root for root in roots if candidate == root or candidate.is_relative_to(root)), None)
        if root is None:
            raise RuntimeError('E2E_CONTROL: storage mutation is outside owned storage/tmp')
        # Refuse symlinks and multiply linked files at every existing component;
        # lexical containment alone does not establish storage ownership.
        current = root
        for part in ('', *candidate.relative_to(root).parts):
            current = current / part if part else current
            try:
                info = current.lstat()
            except FileNotFoundError:
                continue
            if (stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid()
                    or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)):
                raise RuntimeError('E2E_CONTROL: storage target has unowned symlink/hardlink components')
        return candidate
    original_open = os.open
    def guarded_open(path, flags, mode=0o777, *, dir_fd=None):
        # Python's open audit event omits dir_fd. Resolve that information here,
        # then feed the exact checked absolute path to the underlying syscall.
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            require_backend_context()
            path = checked(path, dir_fd)
            dir_fd = None
            flags |= os.O_NOFOLLOW
        return original_open(path, flags, mode, dir_fd=dir_fd)
    os.open = guarded_open
    def audit(event, args):
        if event in ('subprocess.Popen', 'os.system', 'os.fork', 'os.forkpty', 'os.posix_spawn', 'os.exec'):
            raise RuntimeError('E2E_CONTROL: backend child executables are not granted')
        targets = []
        if event == 'open':
            flags = args[2]
            if isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                targets = [(args[0], -1)]
        elif event in ('os.remove', 'os.rmdir', 'os.mkdir', 'os.chmod', 'os.chown', 'os.utime'):
            targets = [(args[0], args[-1])]
        elif event in ('os.rename', 'os.link'):
            targets = [(args[0], args[2]), (args[1], args[3])]
        elif event in ('os.symlink', 'os.truncate', 'os.ftruncate'):
            # No symlink creation; truncate APIs vary in audit arity and are not
            # needed by this harness. Ordinary checked open(..., 'w') is enough.
            raise RuntimeError('E2E_CONTROL: unsupported storage mutation primitive')
        if targets:
            require_backend_context()
            for value, directory_fd in targets:
                checked(value, directory_fd)
    sys.addaudithook(audit)


_DATABASE_IDENTITY_SQL = (
    'SELECT host(inet_server_addr()), inet_server_port(), current_database(), '
    "current_user, current_setting('e2e.run_nonce')"
)


def _database_guards(grant, purpose):
    """Return only verified DBAPI connections, before dialect initialization SQL.

    Client publication (127.0.0.1:random) is NOT the server's NAT identity. No
    admin target, caller creator/options, or ambient libpq service is granted.
    The probe owns only its own read transaction, never Alembic's transaction.
    """
    import asyncio
    from contextlib import suppress
    from functools import wraps
    import importlib
    import inspect
    import asyncpg
    import psycopg2
    import sqlalchemy
    from sqlalchemy import event
    from sqlalchemy.engine import Engine, make_url
    from sqlalchemy.pool import Pool, NullPool, QueuePool, AsyncAdaptedQueuePool
    from sqlalchemy.dialects.postgresql.asyncpg import PGDialect_asyncpg, AsyncAdapt_asyncpg_dbapi
    from sqlalchemy.dialects.postgresql.psycopg2 import PGDialect_psycopg2
    create_module = importlib.import_module('sqlalchemy.engine.create')
    async_engine_module = importlib.import_module('sqlalchemy.ext.asyncio.engine')
    original_create = create_module.create_engine
    original_init = Engine.__init__
    from sqlalchemy.pool.base import _ConnectionRecord
    contracts = (
        (original_create, ('url', 'kwargs')),
        (original_init, ('self', 'pool', 'dialect', 'url', 'logging_name', 'echo',
                         'query_cache_size', 'execution_options', 'hide_parameters')),
        (_ConnectionRecord._ConnectionRecord__connect, ('self',)),
        (AsyncAdapt_asyncpg_dbapi.connect, ('self', 'arg', 'kw')),
        (asyncpg.connect, ('dsn', 'host', 'port', 'user', 'password', 'passfile', 'service',
                          'servicefile', 'database', 'loop', 'timeout', 'statement_cache_size',
                          'max_cached_statement_lifetime', 'max_cacheable_statement_size',
                          'command_timeout', 'ssl', 'direct_tls', 'connection_class',
                          'record_class', 'server_settings', 'target_session_attrs',
                          'krbsrvname', 'gsslib')),
    )
    if (asyncpg.__version__ != '0.31.0' or sqlalchemy.__version__ != '2.0.51'
            or not psycopg2.__version__.startswith('2.9.12 ')
            or any(tuple(inspect.signature(function).parameters) != names
                   for function, names in contracts)
            or getattr(original_create, '_e2e_controlled', False)
            or getattr(original_init, '_e2e_controlled', False)
            or sqlalchemy.create_engine is not original_create
            or sqlalchemy.engine.create_engine is not original_create
            or async_engine_module._create_engine is not original_create):
        raise RuntimeError('E2E_CONTROL: unreviewed database driver/SQLAlchemy guard contract')
    expected = {make_url(grant['database_sync']), make_url(grant['database_async'])}
    binding = grant['capability']['postgres']
    server = PostgresServerIdentity(**binding['server'])
    identity = (server.address, server.port, server.database_name, server.user, server.instance_nonce)
    proof_key = object()

    def live():
        require_backend_context()
        if any(name.upper().startswith('PG') for name in os.environ):
            raise RuntimeError('E2E_CONTROL: ambient PostgreSQL configuration is forbidden')

    # SQLAlchemy runs dialect on-connect/initialization before checkout. Gate
    # construction before URL plugins/DBAPI/pool hooks, and require our creator's
    # private connection proof in parent Pool events before instance listeners.
    # The explicit Engine signature is load-bearing: SQLAlchemy inspects its
    # __code__ (not __wrapped__) when consuming create_engine keyword arguments.
    from contextvars import ContextVar
    construction = ContextVar('e2e_database_construction', default=None)
    construction_key = object()
    pool_types = (NullPool, QueuePool, AsyncAdaptedQueuePool)

    def exact_url(value):
        live()
        if type(value) not in (str, sqlalchemy.engine.URL):
            raise RuntimeError('E2E_CONTROL: DB URL is not a trusted value type')
        try:
            url = make_url(value)
        except Exception:
            raise RuntimeError('E2E_CONTROL: DB URL is invalid') from None
        if url.query or url not in expected:
            raise RuntimeError('E2E_CONTROL: DB engine is not an exact granted target')
        return url

    @wraps(original_create)
    def controlled_create(url, **kwargs):
        exact_url(url)
        allowed = {'echo', 'hide_parameters', 'poolclass', 'pool_size', 'max_overflow',
                   'pool_timeout', 'pool_recycle', 'pool_pre_ping', '_is_async', '_coerce_config'}
        if set(kwargs) - allowed:
            raise RuntimeError('E2E_CONTROL: unsupported DB engine construction option')
        for name, value in kwargs.items():
            if name == 'poolclass':
                valid = any(value is candidate for candidate in pool_types)
            elif name in ('pool_size', 'max_overflow', 'pool_timeout', 'pool_recycle'):
                valid = type(value) is int
            else:
                valid = type(value) is bool
            if not valid or name == 'echo' and value is not False:
                raise RuntimeError('E2E_CONTROL: DB engine option differs from reviewed contract')
        kwargs['hide_parameters'] = True
        token = construction.set(construction_key)
        try:
            return original_create(url, **kwargs)
        finally:
            construction.reset(token)

    @wraps(original_init)
    def controlled_init(self, pool, dialect, url, logging_name=None, echo=None,
                        query_cache_size=500, execution_options=None, hide_parameters=False):
        exact_url(url)
        if (construction.get() is not construction_key or type(pool) not in pool_types
                or type(dialect) not in (PGDialect_asyncpg, PGDialect_psycopg2)):
            raise RuntimeError('E2E_CONTROL: DB engine bypassed controlled construction')
        original_init(self, pool, dialect, url, logging_name=logging_name, echo=echo,
                      query_cache_size=query_cache_size, execution_options=execution_options,
                      hide_parameters=True)

    controlled_create._e2e_controlled = True
    controlled_init._e2e_controlled = True
    sqlalchemy.create_engine = controlled_create
    sqlalchemy.engine.create_engine = controlled_create
    create_module.create_engine = controlled_create
    async_engine_module._create_engine = controlled_create
    Engine.__init__ = controlled_init

    def verify(row):
        if (type(row) is not tuple or len(row) != len(identity)
                or any(type(value) is not type(wanted) or value != wanted
                       for value, wanted in zip(row, identity))):
            raise RuntimeError('E2E_CONTROL: actual PostgreSQL identity differs from private binding')
        live()

    def sync_connect():
        connection = None
        try:
            live()
            fixed = dict(host=grant['db_host'], hostaddr=grant['db_host'], port=grant['db_port'],
                         dbname=server.database_name, user=server.user, password=binding['password'],
                         connect_timeout=5, options='-c statement_timeout=5000 -c lock_timeout=1000',
                         sslmode='disable', gssencmode='disable', channel_binding='disable',
                         target_session_attrs='any', application_name='e2e-controlled-backend',
                         client_encoding='UTF8', passfile=os.devnull)
            connection = psycopg2.connect(**fixed)
            actual = connection.info.dsn_parameters
            if type(actual) is not dict or any(actual.get(key) != str(value)
                    for key, value in fixed.items() if key != 'password'):
                raise RuntimeError('E2E_CONTROL: final libpq parameters differ from private binding')
            with connection.cursor() as cursor:
                cursor.execute(_DATABASE_IDENTITY_SQL)
                verify(cursor.fetchone())
            connection.rollback()
            return connection
        except BaseException as exc:
            if connection is not None:
                with suppress(Exception):
                    connection.close()
            if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                raise
            raise RuntimeError('E2E_CONTROL: PostgreSQL connection was not verified') from None

    async def async_connect():
        connection = None
        try:
            live()
            settings = {'application_name': 'e2e-controlled-backend',
                        'statement_timeout': '5000', 'lock_timeout': '1000'}
            connection = await asyncpg.connect(
                dsn=None, host=grant['db_host'], port=grant['db_port'], user=server.user,
                password=binding['password'], database=server.database_name,
                passfile=os.devnull, service=None, servicefile=None, ssl=False, direct_tls=False,
                timeout=5, command_timeout=5, target_session_attrs='any',
                statement_cache_size=0, server_settings=settings)
            # Pinned asyncpg records the chosen endpoint separately from parsed
            # final parameters. Check both before even our identity SELECT.
            actual = connection._params
            if (connection._addr != (grant['db_host'], grant['db_port'])
                    or actual.user != server.user or actual.database != server.database_name
                    or actual.password != binding['password'] or actual.ssl is not False
                    or actual.server_settings != settings):
                raise RuntimeError('E2E_CONTROL: final asyncpg parameters differ from private binding')
            row = await connection.fetchrow(_DATABASE_IDENTITY_SQL, timeout=5)
            verify(tuple(row) if row is not None else None)
            if connection.is_in_transaction():
                raise RuntimeError('E2E_CONTROL: async identity probe did not return an idle connection')
            return connection
        except BaseException as exc:
            if connection is not None:
                with suppress(Exception):
                    connection.terminate()
            if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                raise
            raise RuntimeError('E2E_CONTROL: async PostgreSQL connection was not verified') from None

    @event.listens_for(Engine, 'do_connect')
    def connecting(dialect, record, args, params):
        live()
        record.info.pop(proof_key, None)
        if type(dialect) not in (PGDialect_asyncpg, PGDialect_psycopg2) or args:
            raise RuntimeError('E2E_CONTROL: ungranted DB dialect/connect arguments')
        driver = 'asyncpg' if type(dialect) is PGDialect_asyncpg else 'psycopg2'
        url = next(url for url in expected if url.drivername == 'postgresql+' + driver)
        wanted = {'host': url.host, 'port': url.port, 'user': url.username,
                  'password': url.password, ('database' if driver == 'asyncpg' else 'dbname'): url.database}
        if params != wanted or url.query:
            raise RuntimeError('E2E_CONTROL: DB connect kwargs differ from exact grant')
        if driver == 'psycopg2':
            connection = sync_connect()
        else:
            if type(dialect.loaded_dbapi) is not AsyncAdapt_asyncpg_dbapi:
                raise RuntimeError('E2E_CONTROL: unreviewed SQLAlchemy asyncpg adapter')
            # Internally supplied ONLY after exact final caller kwargs validation.
            # The adapter awaits and wraps our verified, idle native connection.
            connection = dialect.loaded_dbapi.connect(async_creator_fn=async_connect)
        record.info[proof_key] = connection
        return connection

    @event.listens_for(Pool, 'first_connect', insert=True)
    @event.listens_for(Pool, 'connect', insert=True)
    def before_pool_initialization(dbapi_connection, record):
        live()
        if record.info.get(proof_key) is not dbapi_connection:
            raise RuntimeError('E2E_CONTROL: DB connection lacks pre-initialization verification proof')

    @event.listens_for(Pool, 'checkout')
    def checked_out(dbapi_connection, record, proxy):
        before_pool_initialization(dbapi_connection, record)

    @event.listens_for(Engine, 'engine_connect')
    def connected(connection):
        live()
        if connection.engine.url.query or connection.engine.url not in expected:
            raise RuntimeError('E2E_CONTROL: DB engine is not an exact granted target')

    @event.listens_for(Engine, 'before_cursor_execute')
    def before_statement(connection, cursor, statement, parameters, context, executemany):
        live()


def _redis_maintenance_guard(sync):
    """Keep pinned redis-py sync clients on the granted, non-migrating endpoint.

    RESP3 pools in redis-py 8 otherwise enable maintenance notifications by
    default. Disable at BOTH maintenance constructor seams, before application
    imports, so Redis/from_url, Kombu pools and direct connections agree. This
    policy is local to the controlled child; redis.asyncio has no such option.
    """
    import inspect
    import redis
    from redis.maint_notifications import MaintNotificationsConfig, MaintenanceState

    connection_type = sync.MaintNotificationsAbstractConnection
    pool_type = sync.MaintNotificationsAbstractConnectionPool
    contracts = (
        (connection_type, '__init__', ('self', 'maint_notifications_config',
         'maint_notifications_pool_handler', 'maintenance_state', 'maintenance_notification_hash',
         'orig_host_address', 'orig_socket_timeout', 'orig_socket_connect_timeout',
         'oss_cluster_maint_notifications_handler', 'parser', 'event_dispatcher')),
        (pool_type, '__init__', ('self', 'maint_notifications_config',
         'oss_cluster_maint_notifications_handler', 'kwargs')),
        (connection_type, '_configure_maintenance_notifications', ('self',
         'maint_notifications_pool_handler', 'orig_host_address', 'orig_socket_timeout',
         'orig_socket_connect_timeout', 'oss_cluster_maint_notifications_handler', 'parser')),
        (connection_type, 'set_maint_notifications_pool_handler_for_connection',
         ('self', 'maint_notifications_pool_handler')),
        (connection_type, 'set_maint_notifications_cluster_handler_for_connection',
         ('self', 'oss_cluster_maint_notifications_handler')),
        (connection_type, '_enable_maintenance_notifications',
         ('self', 'maint_notifications_config', 'check_health')),
        (pool_type, 'update_maint_notifications_config',
         ('self', 'maint_notifications_config', 'oss_cluster_maint_notifications_handler')),
    )
    if redis.__version__ != '8.0.1' or any(
            tuple(inspect.signature(getattr(owner, name)).parameters) != parameters
            for owner, name, parameters in contracts):
        raise RuntimeError('E2E_CONTROL: unreviewed redis-py maintenance contract')

    handler_names = ('_maint_notifications_pool_handler', '_maint_notifications_connection_handler',
                     '_oss_cluster_maint_notifications_handler')
    def disabled(connection):
        config = connection.maint_notifications_config
        if (type(config) is not MaintNotificationsConfig or config.enabled is not False
                or connection.maintenance_state is not MaintenanceState.NONE
                or connection.maintenance_notification_hash is not None
                or any(getattr(connection, name) is not None for name in handler_names)):
            raise RuntimeError('E2E_CONTROL: Redis maintenance must remain disabled')

    original_connection_init = connection_type.__init__
    connection_signature = inspect.signature(original_connection_init)
    def connection_init(connection, *args, **kwargs):
        bound = connection_signature.bind(connection, *args, **kwargs)
        bound.apply_defaults()
        if (bound.arguments['maint_notifications_pool_handler'] is not None
                or bound.arguments['oss_cluster_maint_notifications_handler'] is not None
                or bound.arguments['maintenance_state'] is not MaintenanceState.NONE
                or bound.arguments['maintenance_notification_hash'] is not None):
            raise RuntimeError('E2E_CONTROL: Redis maintenance state/handlers are forbidden')
        # A fresh object, never a caller-owned mutable config, fixes even an
        # explicit enabled=True/auto constructor request to the controlled policy.
        bound.arguments['maint_notifications_config'] = MaintNotificationsConfig(enabled=False)
        original_connection_init(*bound.args, **bound.kwargs)
        disabled(connection)

    original_pool_init = pool_type.__init__
    pool_signature = inspect.signature(original_pool_init)
    def pool_init(pool, *args, **kwargs):
        bound = pool_signature.bind(pool, *args, **kwargs)
        bound.apply_defaults()
        if bound.arguments['oss_cluster_maint_notifications_handler'] is not None:
            raise RuntimeError('E2E_CONTROL: Redis maintenance handlers are forbidden')
        bound.arguments['maint_notifications_config'] = MaintNotificationsConfig(enabled=False)
        original_pool_init(*bound.args, **bound.kwargs)
        if (pool._maint_notifications_pool_handler is not None
                or pool._oss_cluster_maint_notifications_handler is not None):
            raise RuntimeError('E2E_CONTROL: Redis pool maintenance must remain disabled')

    original_configure = connection_type._configure_maintenance_notifications
    configure_signature = inspect.signature(original_configure)
    def configure(connection, *args, **kwargs):
        bound = configure_signature.bind(connection, *args, **kwargs)
        bound.apply_defaults()
        if (type(connection.maint_notifications_config) is not MaintNotificationsConfig
                or connection.maint_notifications_config.enabled is not False
                or bound.arguments['maint_notifications_pool_handler'] is not None
                or bound.arguments['oss_cluster_maint_notifications_handler'] is not None):
            raise RuntimeError('E2E_CONTROL: Redis maintenance reconfiguration is forbidden')
        original_configure(*bound.args, **bound.kwargs)
        disabled(connection)

    def forbidden(*args, **kwargs):
        raise RuntimeError('E2E_CONTROL: Redis maintenance cannot be enabled in a controlled child')

    # Install only after checking the complete private API contract. No CLIENT
    # command is added to the wire allowlist, and RESP3 itself is unchanged.
    connection_type.__init__ = connection_init
    pool_type.__init__ = pool_init
    connection_type._configure_maintenance_notifications = configure
    connection_type.set_maint_notifications_pool_handler_for_connection = forbidden
    connection_type.set_maint_notifications_cluster_handler_for_connection = forbidden
    connection_type._enable_maintenance_notifications = forbidden
    pool_type.update_maint_notifications_config = forbidden
    return disabled


def _redis_guards(grant):
    """Every Redis reconnect selects only DB15; global pubsub is run-owned too."""
    import inspect
    from redis import connection as sync
    from redis.asyncio import connection as asynchronous
    contracts = (('on_connect_check_health', ('self', 'check_health')),
                 ('send_packed_command', ('self', 'command', 'check_health')),
                 ('connect_check_health', ('self', 'check_health', 'retry_socket_connect')),
                 ('check_health', ('self',)))
    if any(tuple(inspect.signature(getattr(module.AbstractConnection, name)).parameters) != parameters
           for module in (sync, asynchronous) for name, parameters in contracts):
        raise RuntimeError('E2E_CONTROL: unreviewed Redis handshake/wire contract')
    maintenance_disabled = _redis_maintenance_guard(sync)
    binding = grant['capability']['redis']
    server_identity = RedisServerIdentity(**binding['server'])
    state_key = object()

    def transport(connection):
        return connection._sock if isinstance(connection, sync.AbstractConnection) else connection._writer

    def validate(connection):
        require_backend_context()
        if isinstance(connection, sync.MaintNotificationsAbstractConnection):
            maintenance_disabled(connection)
        if (connection.host != grant['redis_host'] or type(connection.port) is not int
                or connection.port != grant['redis_port'] or type(connection.db) is not int
                or connection.db != REDIS_DATABASE or connection.password != binding['password']
                or connection.username not in (None, 'default')
                or connection.credential_provider is not None
                or connection.redis_connect_func is not None
                or connection.protocol not in (2, 3)):
            raise RuntimeError('E2E_CONTROL: Redis connection differs from exact private DB15 binding')

    def fields(payload, *, client):
        if isinstance(payload, bytes):
            payload = payload.decode('ascii', errors='strict')
        if type(payload) is not str or not payload or not payload.isascii() or len(payload) > 65536:
            raise RuntimeError('E2E_CONTROL: invalid Redis identity observation')
        result = {}
        for item in (payload.split() if client else payload.splitlines()):
            if not item or (not client and item.startswith('#')):
                continue
            key, separator, value = item.partition('=' if client else ':')
            if not key or not separator or key in result:
                raise RuntimeError('E2E_CONTROL: ambiguous Redis identity observation')
            result[key] = value
        return result

    def verify_server(payload):
        actual = fields(payload, client=False)
        if (actual.get('run_id') != server_identity.instance_id
                or re.fullmatch(r'7\.[0-9]+\.[0-9]+', actual.get('redis_version', '')) is None):
            raise RuntimeError('E2E_CONTROL: actual Redis server differs from private binding')

    def verify_client(payload):
        if fields(payload, client=True).get('db') != '15':
            raise RuntimeError('E2E_CONTROL: Redis actual selected DB is not 15')

    def actor(connection):
        if isinstance(connection, sync.AbstractConnection):
            import threading
            return threading.get_ident()
        import asyncio
        return asyncio.current_task()

    def handshake_state(connection):
        password = binding['password'].encode('ascii')
        pending = ([[b'HELLO', b'3', b'AUTH', b'default', password]] if connection.protocol == 3
                   else [[b'AUTH', *([b'default'] if connection.username else []), password]])
        if connection.client_name:
            pending.append([b'CLIENT', b'SETNAME', connection.encoder.encode(connection.client_name)])
        driver = connection.driver_info
        if driver and driver.formatted_name:
            pending.append([b'CLIENT', b'SETINFO', b'LIB-NAME', connection.encoder.encode(driver.formatted_name)])
        if driver and driver.lib_version:
            pending.append([b'CLIENT', b'SETINFO', b'LIB-VER', connection.encoder.encode(driver.lib_version)])
        pending.append([b'SELECT', b'15'])
        return {'phase': 'handshake', 'transport': transport(connection),
                'actor': actor(connection), 'pending': pending}

    def probe(state, phase, args):
        if state['pending']:
            raise RuntimeError('E2E_CONTROL: incomplete Redis private handshake')
        state.update(phase=phase, pending=[args])

    original_sync = sync.AbstractConnection.on_connect_check_health
    def guarded_sync(connection, check_health=True):
        validate(connection)
        state = handshake_state(connection)
        connection.__dict__[state_key] = state
        try:
            original_sync(connection, check_health=False)
            probe(state, 'server-probe', [b'INFO', b'server'])
            connection.send_command('INFO', 'server', check_health=False)
            verify_server(connection.read_response())
            probe(state, 'client-probe', [b'CLIENT', b'INFO'])
            connection.send_command('CLIENT', 'INFO', check_health=False)
            verify_client(connection.read_response())
            validate(connection)
            if state['transport'] is None or state['transport'] is not transport(connection):
                raise RuntimeError('E2E_CONTROL: Redis transport changed during identity verification')
            if state['pending']:
                raise RuntimeError('E2E_CONTROL: incomplete Redis identity probes')
            state['phase'] = 'ready'
        except BaseException:
            connection.__dict__.pop(state_key, None)
            connection.disconnect()
            raise
    sync.AbstractConnection.on_connect_check_health = guarded_sync
    original_async = asynchronous.AbstractConnection.on_connect_check_health
    async def guarded_async(connection, check_health=True):
        validate(connection)
        state = handshake_state(connection)
        connection.__dict__[state_key] = state
        try:
            await original_async(connection, check_health=False)
            probe(state, 'server-probe', [b'INFO', b'server'])
            await connection.send_command('INFO', 'server', check_health=False)
            verify_server(await connection.read_response())
            probe(state, 'client-probe', [b'CLIENT', b'INFO'])
            await connection.send_command('CLIENT', 'INFO', check_health=False)
            verify_client(await connection.read_response())
            validate(connection)
            if state['transport'] is None or state['transport'] is not transport(connection):
                raise RuntimeError('E2E_CONTROL: Redis transport changed during identity verification')
            if state['pending']:
                raise RuntimeError('E2E_CONTROL: incomplete Redis identity probes')
            state['phase'] = 'ready'
        except BaseException:
            connection.__dict__.pop(state_key, None)
            await connection.disconnect()
            raise
    asynchronous.AbstractConnection.on_connect_check_health = guarded_async
    # Check the actual RESP stream, not send_command alone: pipelines and Kombu
    # can call send_packed_command directly. Unknown commands fail closed.
    from hashlib import sha1
    from redis.lock import Lock
    from app.services.settings import diagnostic_limits as diagnostic
    from app.services.imports import split_permits as split
    from app.auth.login_limits import _SCRIPT as login_script, _WRITE_SCRIPT as write_script
    scripts = [login_script, write_script, Lock.LUA_RELEASE_SCRIPT, Lock.LUA_EXTEND_SCRIPT, Lock.LUA_REACQUIRE_SCRIPT,
               diagnostic._PERMIT_ACQUIRE_SCRIPT, diagnostic._PERMIT_REFRESH_SCRIPT,
               diagnostic._PERMIT_RELEASE_SCRIPT, diagnostic._RATE_LIMIT_SCRIPT,
               split._ACQUIRE, split._REFRESH, split._RELEASE]
    script_bytes = {script.encode() for script in scripts}
    script_hashes = {sha1(script, usedforsecurity=False).hexdigest().encode() for script in script_bytes}
    prefix = ('e2e:' + grant['run_id'] + ':').encode()
    def key(value):
        if not value.startswith(prefix):
            raise RuntimeError('E2E_CONTROL: Redis key/channel is not owned by this exact run')
    auth_scripts = {script.encode() for script in (login_script, write_script)}
    auth_hashes = {sha1(script, usedforsecurity=False).hexdigest().encode() for script in auth_scripts}
    def command(args):
        name = args[0].upper()
        # Handshake-only commands are never a business escape hatch. In ready
        # phase even exact INFO/CLIENT INFO/AUTH/HELLO/SELECT remain forbidden.
        if name in {b'PING', b'MULTI', b'EXEC', b'DISCARD', b'UNWATCH', b'QUIT'} and len(args) == 1:
            return
        if name in {b'EVAL', b'EVALSHA'}:
            if name == b'EVALSHA' and args[1] in auth_hashes:
                raise RuntimeError('E2E_CONTROL: auth Lua requires exact text and exact raw-key adaptation')
            if args[1] not in (script_bytes if name == b'EVAL' else script_hashes):
                raise RuntimeError('E2E_CONTROL: Redis script is not an exact reviewed application script')
            count = int(args[2])
            if count < 1 or len(args) < 3 + count:
                raise RuntimeError('E2E_CONTROL: Redis script must declare owned keys')
            for value in args[3:3 + count]:
                # Existing auth product keys have no settings prefix. Scope
                # their wire representation without changing product auth code.
                key(value)
            return
        if name == b'SCRIPT' and args[1].upper() in {b'LOAD', b'EXISTS'}:
            allowed = script_bytes if args[1].upper() == b'LOAD' else script_hashes
            if all(value in allowed for value in args[2:]) and len(args) > 2:
                return
        if name in {b'DEL', b'UNLINK', b'EXISTS', b'MGET', b'WATCH', b'SUBSCRIBE', b'PSUBSCRIBE', b'UNSUBSCRIBE', b'PUNSUBSCRIBE'}:
            for value in args[1:]:
                key(value)
            return
        if name in {b'BRPOP', b'BLPOP'}:
            for value in args[1:-1]:
                key(value)
            return
        if name in {b'GET', b'SET', b'SETEX', b'PSETEX', b'INCR', b'INCRBY', b'DECR', b'EXPIRE', b'PEXPIRE', b'TTL', b'PTTL',
                    b'HDEL', b'HGET', b'HSET', b'HLEN', b'HGETALL', b'LLEN', b'LPUSH', b'RPUSH', b'RPOP', b'LPOP', b'LRANGE',
                    b'SADD', b'SREM', b'SMEMBERS', b'ZADD', b'ZREM', b'ZCARD', b'ZCOUNT', b'ZRANGE', b'ZSCORE',
                    b'ZREVRANGEBYSCORE', b'ZREMRANGEBYSCORE', b'PUBLISH'}:
            key(args[1])
            return
        raise RuntimeError('E2E_CONTROL: Redis command is outside the exact E2E allowlist')
    def checked_wire(connection, packed):
        validate(connection)
        parts = [packed] if isinstance(packed, (str, bytes, memoryview)) else list(packed)
        wire = b''.join(part.encode() if isinstance(part, str) else bytes(part) for part in parts)
        offset = 0
        commands, parsed = [], []
        def line():
            nonlocal offset
            end = wire.find(b'\r\n', offset)
            if end < 0:
                raise RuntimeError('E2E_CONTROL: invalid Redis RESP framing')
            result = wire[offset:end]
            offset = end + 2
            return result
        while offset < len(wire):
            header = line()
            if not header.startswith(b'*') or int(header[1:]) < 1:
                raise RuntimeError('E2E_CONTROL: only RESP command arrays are allowed')
            args = []
            for _ in range(int(header[1:])):
                size = line()
                if not size.startswith(b'$') or int(size[1:]) < 0:
                    raise RuntimeError('E2E_CONTROL: only RESP bulk arguments are allowed')
                count = int(size[1:])
                value = wire[offset:offset + count]
                offset += count
                if wire[offset:offset + 2] != b'\r\n' or len(value) != count:
                    raise RuntimeError('E2E_CONTROL: truncated Redis RESP argument')
                offset += 2
                args.append(value)
            if not args:
                raise RuntimeError('E2E_CONTROL: empty Redis command')
            parsed.append(args)
        if not parsed:
            raise RuntimeError('E2E_CONTROL: empty Redis wire payload')
        state = connection.__dict__.get(state_key)
        if state is None or state['transport'] is None or state['transport'] is not transport(connection):
            raise RuntimeError('E2E_CONTROL: Redis transport lacks current identity proof')
        if state['phase'] != 'ready':
            # redis.asyncio pipelines the exact SETINFO/SELECT tail. Validate
            # the WHOLE submitted prefix before consuming any pending command.
            if (state['actor'] != actor(connection) or len(parsed) > len(state['pending'])
                    or parsed != state['pending'][:len(parsed)]):
                raise RuntimeError('E2E_CONTROL: command is not the exact private Redis handshake/probe')
            del state['pending'][:len(parsed)]
        else:
            for args in parsed:
                # Only the two exact product scripts may translate their exact
                # raw SHA256 keys. No ARGV, pre-prefixed key, or SHA alias admits
                # a wider auth-script surface.
                if args[0].upper() == b'EVAL' and args[1] in auth_scripts:
                    login = args[1] == login_script.encode()
                    shapes = ([b'math-agent:login:ip:', b'math-agent:login:pair:'] if login
                              else [b'math-agent:auth-write:ip:'])
                    if args[2] != str(len(shapes)).encode() or len(args) != 3 + len(shapes):
                        raise RuntimeError('E2E_CONTROL: invalid exact auth script arity')
                    for index, pattern in enumerate(shapes, 3):
                        if re.fullmatch(pattern + b'[0-9a-f]{64}', args[index]) is None:
                            raise RuntimeError('E2E_CONTROL: invalid exact auth limiter key')
                        args[index] = prefix + args[index]
                command(args)
        for args in parsed:
            commands.extend(connection.pack_command(*args))
        return commands
    original_send = sync.AbstractConnection.send_packed_command
    def send(connection, packed, check_health=True):
        validate(connection)
        if transport(connection) is None:
            connection.__dict__.pop(state_key, None)
            connection.connect_check_health(check_health=False)
        if check_health:
            state = connection.__dict__.get(state_key)
            if state is not None and state['phase'] == 'ready':
                connection.check_health()
        # Health checking can disconnect/reconnect. Revalidate AFTER it and stop
        # the original sender from opening a post-proof reconnect window.
        return original_send(connection, checked_wire(connection, packed), check_health=False)
    sync.AbstractConnection.send_packed_command = send
    original_async_send = asynchronous.AbstractConnection.send_packed_command
    async def async_send(connection, packed, check_health=True):
        validate(connection)
        if transport(connection) is None:
            connection.__dict__.pop(state_key, None)
            await connection.connect_check_health(check_health=False)
        if check_health:
            state = connection.__dict__.get(state_key)
            if state is not None and state['phase'] == 'ready':
                await connection.check_health()
        return await original_async_send(connection, checked_wire(connection, packed), check_health=False)
    asynchronous.AbstractConnection.send_packed_command = async_send


def _worker_lease_guard(grant):
    """Pin every registry consumer to this run without a new environment source."""
    from e2e_control import _owned_directory
    from app.services.imports import worker_leases
    directory = Path(grant['storage']) / 'worker-leases'
    def owned_directory():
        current = require_backend_context()
        if (current['run_id'] != grant['run_id'] or current['storage'] != grant['storage']
                or directory != Path(current['storage']) / 'worker-leases'):
            raise RuntimeError('E2E_CONTROL: worker lease root differs from exact run')
        for path in (directory, directory / 'ai-review-executors'):
            _owned_directory(path)
        return directory
    # No recursive mkdir with default parent permissions. The exact storage root
    # was checked by the live grant; each direct child is created/verified0700.
    current = require_backend_context()
    if current['run_id'] != grant['run_id'] or current['storage'] != grant['storage']:
        raise RuntimeError('E2E_CONTROL: worker lease bootstrap ownership changed')
    for path in (directory, directory / 'ai-review-executors'):
        path.mkdir(mode=0o700, exist_ok=True)
        _owned_directory(path)
    worker_leases.arm_isolated_directory(directory, validate=owned_directory)


def run_worker(celery_app, grant):
    """Initialize outside Celery's swallowed signals and recheck before ready."""
    if _PURPOSE != 'worker' or require_backend_context()['run_id'] != grant['run_id']:
        raise RuntimeError('E2E_CONTROL: worker requires the single controlled worker claim')
    from app.services.imports import worker_leases
    worker_leases.initialize_worker()
    worker_leases.require_isolated_worker_lifetime()
    original_worker = celery_app.Worker
    def require_ready_lifetime():
        try:
            worker_leases.require_isolated_worker_lifetime()
        except Exception as exc:
            _record_failure_evidence(exc)
            # Consumer.start may classify OSError/EBADF as a recoverable broker
            # error, clear its one-shot init callback, then resume without it.
            # A failed credential must stop the worker, never enter that retry.
            raise SystemExit('E2E_CONTROL: controlled worker lifetime readiness failed') from exc
    class ControlledWorker(original_worker):
        def on_consumer_ready(self, consumer):
            from celery import signals
            from celery.apps.worker import logger, safe_str
            require_ready_lifetime()
            # Preserve Celery's ready signal/log order, but check again AFTER
            # receivers (Signal.send swallows their ordinary exceptions) before
            # the exact ready log consumed by the frontend launcher.
            signals.worker_ready.send(sender=consumer)
            require_ready_lifetime()
            logger.info('%s ready.', safe_str(self.hostname))
            # Log formatters may append trace fields. Emit a separate exact,
            # non-secret lifecycle marker only AFTER both live-FD checks and
            # the real consumer-ready signal; never infer ready from loose logs.
            # Celery replaces sys.stdout with LoggingProxy before this callback.
            # The original owner-provided pipe is not a logger or message sink.
            print('e2e-' + grant['run_id'] + '@localhost ready.', file=sys.__stdout__, flush=True)
    from celery import signals
    signals.after_setup_logger.connect(_attach_failure_evidence_logger, weak=False)
    signals.after_setup_task_logger.connect(_attach_failure_evidence_logger, weak=False)
    celery_app.Worker = ControlledWorker
    try:
        worker_leases.require_isolated_worker_lifetime()
        # The banner invokes platform.platform(), which can spawn uname on
        # Python/macOS. Suppress only that banner; never permit extra subprocesses.
        celery_app.worker_main(['--quiet', 'worker', '-Q', grant['queue'], '--concurrency=1', '--pool=solo',
                               '--loglevel=INFO', '--without-gossip', '--without-mingle', '--without-heartbeat',
                               '-n', 'e2e-' + grant['run_id'] + '@localhost'])
    finally:
        celery_app.Worker = original_worker
        signals.after_setup_logger.disconnect(_attach_failure_evidence_logger)
        signals.after_setup_task_logger.disconnect(_attach_failure_evidence_logger)
    # Keep both credential descriptors held until process exit, even on failure;
    # never LOCK_UN or remove the evidence used by crash recovery.


def _queue_configuration(grant):
    from kombu import Exchange, Queue
    from app.tasks.celery_app import celery_app
    from app.services.settings.runtime_selection import runtime_selection_cache
    queue = grant['queue']
    prefix = 'e2e:' + grant['run_id'] + ':'
    celery_app.conf.update(
        task_default_queue=queue, task_default_exchange=queue, task_default_routing_key=queue,
        task_queues=(Queue(queue, Exchange(queue, type='direct'), routing_key=queue),),
        task_routes={'*': {'queue': queue, 'exchange': queue, 'routing_key': queue}},
        task_create_missing_queues=False, worker_enable_remote_control=False,
        worker_send_task_events=False, task_send_sent_event=False,
        broker_transport_options={'global_keyprefix': prefix, 'fanout_prefix': '/' + prefix,
                                  'unacked_key': prefix + 'unacked', 'unacked_index_key': prefix + 'unacked_index',
                                  'unacked_mutex_key': prefix + 'unacked_mutex'},
        result_backend_transport_options={'global_keyprefix': prefix},
        beat_schedule={},
    )
    # Redis Pub/Sub ignores logical DB numbers. Never publish/subscribe to the
    # product's fixed invalidation channel from an isolated E2E process.
    runtime_selection_cache._channel = prefix + 'model-purpose-invalidation'
    return celery_app


def _settings(grant):
    # These are TEST-ONLY derived signing domains, not production configuration
    # coupling. All three purposes receive the same private resource credentials;
    # neither the role token nor any host environment contributes to the keys.
    import base64
    import hashlib
    import hmac
    capability = grant['capability']
    material = bytes.fromhex(capability['postgres']['password']) + bytes.fromhex(capability['redis']['password'])
    scope = (grant['run_id'] + ':' + capability['ownership_nonce']).encode('ascii')
    def signing_key(domain):
        return hmac.new(material, b'math-agent:e2e-signing:v1:' + domain + b'\0' + scope, hashlib.sha256).digest()
    family_key = base64.urlsafe_b64encode(signing_key(b'browser-family')).rstrip(b'=').decode('ascii')
    jwt_key = signing_key(b'jwt-access-token').hex()
    values = {'POSTGRES_USER': grant['db_user'], 'POSTGRES_PASSWORD': '', 'POSTGRES_DB': 'questionbank_e2e',
            'DATABASE_URL_ASYNC': grant['database_async'], 'DATABASE_URL_SYNC': grant['database_sync'],
            'REDIS_URL': grant['redis'], 'STORAGE_ROOT': grant['storage'],
            'ENV': 'testing', 'DEBUG': False, 'AUTH_BYPASS_FOR_TEST': grant['auth_bypass'],
            'BROWSER_AUTH_ORIGIN': 'http://127.0.0.1:3000', 'BROWSER_AUTH_ALLOW_LOCAL_HTTP': True,
            'BROWSER_AUTH_FAMILY_KEY': family_key, 'JWT_SECRET': jwt_key,
            'MODEL_SECRET_ENCRYPTION_KEY': FERNET_KEY, 'MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS': [],
            'MODEL_HUB_TEST_REDIS_URL': '', 'MODEL_HUB_DIAGNOSTIC_REDIS_URL': '',
            'MODEL_HUB_SPLIT_REDIS_URL': '', 'MODEL_HUB_SPLIT_REDIS_PREFIX': 'e2e:' + grant['run_id'],
            'MODEL_HUB_DIAGNOSTIC_REDIS_PREFIX': 'e2e:' + grant['run_id'] + ':diagnostic',
            'MODEL_METRICS_MAINTENANCE_DATABASE_URL': '', 'ZJW_COOKIE_FILE': '', 'ZJW_COOKIE_OWNER_ID': '',
            'MINERU_BASE_URL': '', 'MINERU_TOKEN': '', 'SILICONFLOW_API_KEY': '', 'SILICONFLOW_API_URL': '',
            'LLM_API_URL': '', 'LLM_API_KEY': '', 'LLM_ANALYZER_API_URL': '', 'LLM_ANALYZER_API_KEY': '',
            'LLM_AUDITOR_API_URL': '', 'LLM_AUDITOR_API_KEY': '', 'LIBREOFFICE_PATH': '',
            'METADATA_ANALYSIS_ENABLED': grant['metadata'],
            'MATH_AGENT_INTRANET_ALLOWLIST': ([{'target_id': 'e2e-fake-model', 'scheme': 'http',
              'hostname': '127.0.0.1', 'port': grant['fake_port'], 'base_path': '/v1',
              'allowed_operations': ['chat'], 'resolver': 'system', 'allowed_addresses': ['127.0.0.1'],
              'auth_mode': 'bearer'}] if grant['metadata'] else [])}
    if grant.get('fake_cases') == 'import_pipeline':
        from e2e_import_transports import _derive_fixture_secrets
        from e2e_fake_mineru import FixtureMinerU
        secrets = _derive_fixture_secrets(grant)
        values.update(MODEL_SECRET_ENCRYPTION_KEY=secrets.fernet_key,
                      MINERU_BASE_URL=FixtureMinerU.BASE_URL, MINERU_TOKEN=secrets.mineru_token,
                      MINERU_REGION_ENABLED=True)
    return values


def bootstrap(purpose: str):
    global _CONTEXT, _PURPOSE, _SETUP_TICKET, _API_LISTENER
    if purpose not in ('setup', 'api', 'worker') or _CONTEXT is not None:
        raise RuntimeError('E2E_CONTROL: unsupported bootstrap purpose')
    if purpose == 'api':
        response, _API_LISTENER = claim_api_listener()
    else:
        response = claim_backend(purpose)
    try:
        grant = _backend_context(response, purpose)
        if grant['metadata']:
            raise RuntimeError('E2E_CONTROL: metadata runtime is disabled until its owned lifecycle is implemented')
        _PURPOSE = purpose
        _SETUP_TICKET = response.get('setup_ticket')
        # Replace even direct os.environ consumers. Preserve ONLY this backend's
        # private capability, never the frontend or another purpose's token.
        closed = _environment(grant, os.environ['E2E_BACKEND_TOKEN'], grant['node'], grant['python'],
                              purpose=purpose)
        os.environ.clear()
        os.environ.update(closed)
        os.environ.update(DATABASE_URL_ASYNC=grant['database_async'], DATABASE_URL_SYNC=grant['database_sync'],
                          REDIS_URL=grant['redis'], STORAGE_ROOT=grant['storage'],
                          MODEL_SECRET_ENCRYPTION_KEY=FERNET_KEY)
        _CONTEXT = grant
        validate_owned_paths(grant)
        _network_guard(grant)
        _storage_guard(grant)
        # Exclusive per-purpose cwd: no source .env, preexisting artifact, or
        # writable code directory can become an implicit configuration source.
        from e2e_control import _owned_directory
        cwd = Path(grant['root']) / 'tmp' / ('backend-cwd-' + purpose)
        cwd.mkdir(mode=0o700)
        _owned_directory(cwd)
        if any(cwd.iterdir()):
            raise RuntimeError('E2E_CONTROL: backend cwd must be a fresh private empty directory')
        os.chdir(cwd)
        sys.path.insert(0, str(REPO / 'backend'))
        from app._isolated_settings import arm_e2e
        arm_e2e(_settings(grant))
        _database_guards(grant, purpose)
        _worker_lease_guard(grant)
        _redis_guards(grant)
        if grant.get('fake_cases') == 'import_pipeline':
            from e2e_import_transports import install_import_transports
            install_import_transports()
        return grant
    except BaseException:
        _close_api_listener()
        raise


def run_api() -> None:
    try:
        grant = require_backend_context()
        if _PURPOSE != 'api' or _API_LISTENER is None:
            raise RuntimeError('E2E_CONTROL: API requires the single transferred supervisor listener')
        if _api_listener_identity(_API_LISTENER) != grant.get('api_listener'):
            raise RuntimeError('E2E_CONTROL: API listener no longer matches supervisor custody')
        import uvicorn
        from app.main import app
        from e2e_login_response_barrier import wrap_login_response_barrier
        app = wrap_login_response_barrier(app, grant, check_live=require_backend_context)
        config = uvicorn.Config(app, host='127.0.0.1', port=8000, log_level='info',
                                proxy_headers=False, loop='asyncio')
        # Uvicorn adopts this socket object directly; there is no fresh bind,
        # --fd fallback, inherited fd number or close/rebind availability window.
        uvicorn.Server(config).run(sockets=[_API_LISTENER])
    finally:
        _close_api_listener()


def _record_failure_evidence(error: BaseException) -> None:
    """Best-effort private metadata; never retain raw child output or error values."""
    try:
        if (not isinstance(_CONTEXT, dict) or _PURPOSE not in ('setup', 'api', 'worker')
                or re.fullmatch(r'[0-9a-f]{32}', _CONTEXT.get('run_id', '')) is None):
            return
        root, storage = Path(_CONTEXT['root']), Path(_CONTEXT['storage'])
        if (not root.is_absolute() or root.resolve() != root or storage != root / 'storage'
                or root.name != 'math-agent-e2e-' + _CONTEXT['run_id']):
            return
        for directory in (root, storage):
            info = directory.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o700):
                return
        frames, frame = [], error.__traceback__
        while frame is not None:
            name = Path(frame.tb_frame.f_code.co_filename).name
            function = frame.tb_frame.f_code.co_name
            frames.append({
                'file': name if re.fullmatch(r'[A-Za-z0-9_.-]{1,96}', name) else 'unknown',
                'function': function if re.fullmatch(r'[A-Za-z_<>][A-Za-z0-9_<>]{0,79}', function) else 'unknown',
                'line': frame.tb_lineno,
            })
            frame = frame.tb_next
        name = type(error).__name__
        value = {'protocol': 1, 'run_id': _CONTEXT['run_id'], 'purpose': _PURPOSE,
                 'error_type': name if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,79}', name) else 'Exception',
                 'frames': frames[-12:]}
        encoded = json.dumps(value, ensure_ascii=True).encode('ascii')
        if len(encoded) > 8192:
            return
        path = storage / ('backend-' + _PURPOSE + '-failure.json')
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            offset = 0
            while offset < len(encoded):
                written = os.write(descriptor, encoded[offset:])
                if written <= 0:
                    raise OSError('diagnostic write incomplete')
                offset += written
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except BaseException:
        # Diagnostics may not bypass revoked capability, replace prior evidence,
        # alter the original exit status, or prevent the owner's teardown.
        pass


class _FailureMetadataHandler(logging.Handler):
    def emit(self, record):
        information = record.exc_info
        if (isinstance(information, tuple) and len(information) == 3
                and isinstance(information[1], BaseException)):
            _record_failure_evidence(information[1])
        elif isinstance(error := sys.exception(), BaseException):
            # Broker retry errbacks log ERROR without exc_info while handling
            # their exception. Read only thread-local exception metadata, never
            # record.args, getMessage(), message text, or formatted values.
            _record_failure_evidence(error)


def _attach_failure_evidence_logger(logger=None, **_kwargs):
    # Celery can catch a boot failure and return normally from worker_main.
    # Capture only exception metadata after its logger configuration, never a
    # formatted log message, arguments, traceback source, or child output.
    if isinstance(logger, logging.Logger) and not any(
        isinstance(handler, _FailureMetadataHandler) for handler in logger.handlers
    ):
        logger.addHandler(_FailureMetadataHandler(level=logging.ERROR))


def main():
    purpose = sys.argv[1] if len(sys.argv) == 2 else ''
    grant = bootstrap(purpose)
    if purpose == 'setup':
        from tests.e2e_setup import main as setup
        setup()
        finish_setup(_SETUP_TICKET)
    else:
        try:
            celery_app = _queue_configuration(grant)
            if purpose == 'api':
                run_api()
            else:
                run_worker(celery_app, grant)
        finally:
            # Includes queue configuration/app import failures before run_api.
            _close_api_listener()


if __name__ == '__main__':
    # Imports of e2e_backend by reset/seed modules must share the one armed module.
    sys.modules['e2e_backend'] = sys.modules[__name__]
    try:
        main()
    except BaseException as error:
        if not isinstance(error, SystemExit) or error.code not in (None, 0):
            _record_failure_evidence(error)
        raise
