"""Trusted E2E child bootstrap; invoked with -I -B, before importing app.config."""
from __future__ import annotations

import os
from pathlib import Path
import socket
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
        # separate in capability. U3d must consume them in SQL/Redis guards; this
        # protocol slice deliberately does not relax those still-strict guards.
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
    allowed = {(grant['db_host'], grant['db_port']), (grant['redis_host'], grant['redis_port']),
               ('127.0.0.1', grant['fake_port'])}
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


def _database_guards(grant, purpose):
    from sqlalchemy import event
    from sqlalchemy.engine import Engine, make_url
    expected = {make_url(grant['database_sync']), make_url(grant['database_async'])}
    if purpose == 'setup':
        expected.add(make_url(grant['database_sync']).set(database='postgres'))
    # psycopg's C connection bypasses Python's socket audit. Validate the final
    # dialect kwargs BEFORE connecting; query/hostaddr/service/options cannot
    # smuggle a different endpoint, database or session configuration through.
    @event.listens_for(Engine, 'do_connect')
    def connecting(dialect, record, args, params):
        require_backend_context()
        from sqlalchemy.dialects.postgresql.asyncpg import PGDialect_asyncpg
        from sqlalchemy.dialects.postgresql.psycopg2 import PGDialect_psycopg2
        if type(dialect) not in (PGDialect_asyncpg, PGDialect_psycopg2) or args:
            raise RuntimeError('E2E_CONTROL: ungranted DB dialect/connect arguments')
        for url in expected:
            driver = 'asyncpg' if type(dialect) is PGDialect_asyncpg else 'psycopg2'
            if url.drivername != 'postgresql+' + driver:
                continue
            wanted = {'host': url.host, 'port': url.port, 'user': url.username,
                      'password': url.password,
                      ('database' if driver == 'asyncpg' else 'dbname'): url.database}
            # A URL with no password omits the kwarg (an explicit empty password
            # is retained). Ambient libpq variables/HOME have already been shut.
            wanted = {key: value for key, value in wanted.items() if value is not None}
            if params == wanted:
                return
        raise RuntimeError('E2E_CONTROL: DB connect kwargs differ from exact grant')

    @event.listens_for(Engine, 'engine_connect')
    def connected(connection):
        require_backend_context()
        url = connection.engine.url
        if url.query or url not in expected:
            raise RuntimeError('E2E_CONTROL: DB engine is not an exact granted target')
        actual = connection.exec_driver_sql('SELECT current_database(), inet_server_addr()::text, inet_server_port(), current_user').one()
        if tuple(actual) != (url.database, grant['db_host'], grant['db_port'], grant['db_user']):
            raise RuntimeError('E2E_CONTROL: actual PostgreSQL identity differs from grant')
        # Identity SELECT begins a transaction. End only that read transaction
        # before caller enters engine.begin()/Alembic; no mutation has occurred.
        connection.rollback()

    @event.listens_for(Engine, 'before_cursor_execute')
    def before_statement(connection, cursor, statement, parameters, context, executemany):
        # A retained lease blocks new owners, but a dead supervisor must also
        # revoke new side effects in surviving trusted backend children.
        require_backend_context()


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
    from redis import connection as sync
    from redis.asyncio import connection as asynchronous
    maintenance_disabled = _redis_maintenance_guard(sync)
    def validate(connection):
        require_backend_context()
        if isinstance(connection, sync.MaintNotificationsAbstractConnection):
            maintenance_disabled(connection)
        if (connection.host != grant['redis_host'] or int(connection.port) != grant['redis_port']
                or int(connection.db) != 15):
            raise RuntimeError('E2E_CONTROL: Redis connection is not the exact DB15 grant')
    original_sync = sync.AbstractConnection.on_connect_check_health
    def guarded_sync(connection, check_health=True):
        validate(connection)
        original_sync(connection, check_health=check_health)
        # CLIENT INFO reports this actual connection's selected logical DB.
        connection.send_command('CLIENT', 'INFO', check_health=False)
        info = connection.read_response()
        if isinstance(info, bytes):
            info = info.decode('ascii')
        if 'db=15' not in info.split():
            raise RuntimeError('E2E_CONTROL: Redis actual selected DB is not 15')
    sync.AbstractConnection.on_connect_check_health = guarded_sync
    original_async = asynchronous.AbstractConnection.on_connect_check_health
    async def guarded_async(connection, check_health=True):
        validate(connection)
        await original_async(connection, check_health=check_health)
        await connection.send_command('CLIENT', 'INFO', check_health=False)
        info = await connection.read_response()
        if isinstance(info, bytes):
            info = info.decode('ascii')
        if 'db=15' not in info.split():
            raise RuntimeError('E2E_CONTROL: Redis actual selected DB is not 15')
    asynchronous.AbstractConnection.on_connect_check_health = guarded_async
    # Check the actual RESP stream, not send_command alone: pipelines and Kombu
    # can call send_packed_command directly. Unknown commands fail closed.
    from hashlib import sha1
    from redis.lock import Lock
    from app.services.settings import diagnostic_limits as diagnostic
    from app.services.imports import split_permits as split
    from app.auth.login_limits import _SCRIPT as login_script
    scripts = [login_script, Lock.LUA_RELEASE_SCRIPT, Lock.LUA_EXTEND_SCRIPT, Lock.LUA_REACQUIRE_SCRIPT,
               diagnostic._PERMIT_ACQUIRE_SCRIPT, diagnostic._PERMIT_REFRESH_SCRIPT,
               diagnostic._PERMIT_RELEASE_SCRIPT, diagnostic._RATE_LIMIT_SCRIPT,
               split._ACQUIRE, split._REFRESH, split._RELEASE]
    script_bytes = {script.encode() for script in scripts}
    script_hashes = {sha1(script, usedforsecurity=False).hexdigest().encode() for script in script_bytes}
    prefix = ('e2e:' + grant['run_id'] + ':').encode()
    def key(value):
        if not value.startswith(prefix):
            raise RuntimeError('E2E_CONTROL: Redis key/channel is not owned by this exact run')
    def command(args):
        name = args[0].upper()
        if name in {b'AUTH', b'HELLO', b'PING', b'ECHO', b'MULTI', b'EXEC', b'DISCARD', b'UNWATCH', b'QUIT'}:
            return
        if name == b'SELECT' and args[1:] == [b'15']:
            return
        if name == b'CLIENT' and args[1].upper() in {b'INFO', b'SETINFO', b'SETNAME'}:
            return
        if name in {b'EVAL', b'EVALSHA'}:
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
        commands = []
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
            # Prefix ONLY exact legacy login keys, and only for the exact login
            # script. Other accidental/non-owned keys remain a hard refusal.
            if args[0].upper() == b'EVAL' and args[1] == login_script.encode():
                if args[2] != b'2' or len(args) != 5:
                    raise RuntimeError('E2E_CONTROL: invalid login script arity')
                import re
                for index, kind in ((3, b'ip'), (4, b'pair')):
                    if re.fullmatch(b'math-agent:login:' + kind + b':[0-9a-f]{64}', args[index]) is None:
                        raise RuntimeError('E2E_CONTROL: invalid login limiter key')
                    args[index] = prefix + args[index]
            command(args)
            commands.extend(connection.pack_command(*args))
        return commands
    original_send = sync.AbstractConnection.send_packed_command
    def send(connection, packed, check_health=True):
        return original_send(connection, checked_wire(connection, packed), check_health=check_health)
    sync.AbstractConnection.send_packed_command = send
    original_async_send = asynchronous.AbstractConnection.send_packed_command
    async def async_send(connection, packed, check_health=True):
        return await original_async_send(connection, checked_wire(connection, packed), check_health=check_health)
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
    celery_app.Worker = ControlledWorker
    try:
        worker_leases.require_isolated_worker_lifetime()
        celery_app.worker_main(['worker', '-Q', grant['queue'], '--concurrency=1', '--pool=solo',
                               '--loglevel=INFO', '--without-gossip', '--without-mingle', '--without-heartbeat',
                               '-n', 'e2e-' + grant['run_id'] + '@localhost'])
    finally:
        celery_app.Worker = original_worker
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
    return {'POSTGRES_USER': grant['db_user'], 'POSTGRES_PASSWORD': '', 'POSTGRES_DB': 'questionbank_e2e',
            'DATABASE_URL_ASYNC': grant['database_async'], 'DATABASE_URL_SYNC': grant['database_sync'],
            'REDIS_URL': grant['redis'], 'STORAGE_ROOT': grant['storage'],
            'ENV': 'testing', 'AUTH_BYPASS_FOR_TEST': grant['auth_bypass'],
            'BROWSER_AUTH_ORIGIN': 'http://localhost:3000', 'BROWSER_AUTH_ALLOW_LOCAL_HTTP': True,
            'JWT_SECRET': 'e2e-only-signing-secret-not-a-host-credential',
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
        os.chdir(REPO / 'backend')
        sys.path.insert(0, str(REPO / 'backend'))
        _network_guard(grant)
        _storage_guard(grant)
        from app._isolated_settings import arm_e2e
        arm_e2e(_settings(grant))
        _database_guards(grant, purpose)
        _worker_lease_guard(grant)
        _redis_guards(grant)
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
        config = uvicorn.Config(app, host='127.0.0.1', port=8000, log_level='info',
                                proxy_headers=False, loop='asyncio')
        # Uvicorn adopts this socket object directly; there is no fresh bind,
        # --fd fallback, inherited fd number or close/rebind availability window.
        uvicorn.Server(config).run(sockets=[_API_LISTENER])
    finally:
        _close_api_listener()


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
    main()
