"""Opt-in real store/migration acceptance using NEW, dedicated Docker resources.

Not pytest-collected. No existing database URL is accepted. This process clears
inherited configuration, uses a private dotenv-free CWD, and only imports the app
after fresh owned resources exist. Cooperative socket auditing is not an OS
sandbox. On uncertainty resources/journal remain for manual inspection.

Example (pins must already be cached; no image pull occurs):
  backend/.venv/bin/python backend/tests/run_owned_browser_auth.py \
    --docker-socket /absolute/docker.sock --platform linux/arm64 \
    --postgres-image docker.io/pgvector/pgvector@sha256:... \
    --redis-image docker.io/library/redis@sha256:...
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
import importlib.util
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import traceback

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(ROOT / 'backend' / 'tests'))


def _emit(**values):
    print(json.dumps(values, ensure_ascii=False), flush=True)


def _isolate(owned, directory: Path, docker_socket: str):
    """Seal this dedicated CLI process; never modify another process's env."""
    from sqlalchemy.engine import URL

    pg = owned.record.postgres
    redis = owned.record.redis
    path = os.defpath
    os.environ.clear()
    os.environ.update({
        'PATH': path, 'LANG': 'en_US.UTF-8', 'ENV': 'testing', 'DEBUG': 'false',
        'AUTH_BYPASS_FOR_TEST': '0', 'PYTHONDONTWRITEBYTECODE': '1',
        'POSTGRES_USER': pg.server.user,
        'POSTGRES_PASSWORD': owned.credentials.postgres_password,
        'POSTGRES_DB': pg.server.database_name,
        'DATABASE_URL_SYNC': URL.create(
            'postgresql+psycopg2', username=pg.server.user,
            password=owned.credentials.postgres_password, host=pg.client.host,
            port=pg.client.port, database=pg.server.database_name,
        ).render_as_string(hide_password=False),
        'DATABASE_URL_ASYNC': URL.create(
            'postgresql+asyncpg', username=pg.server.user,
            password=owned.credentials.postgres_password, host=pg.client.host,
            port=pg.client.port, database=pg.server.database_name,
        ).render_as_string(hide_password=False),
        'REDIS_URL': URL.create(
            'redis', username='default', password=owned.credentials.redis_password, host=redis.client.host,
            port=redis.client.port, database='15',
        ).render_as_string(hide_password=False),
        'STORAGE_ROOT': str(directory / 'storage'),
        'JWT_SECRET': secrets.token_hex(32),
        'BROWSER_AUTH_FAMILY_KEY': secrets.token_urlsafe(32),
        'BROWSER_AUTH_ORIGIN': 'http://127.0.0.1:3000',
        'BROWSER_AUTH_ALLOW_LOCAL_HTTP': 'true',
    })
    os.chdir(directory)
    assert not (directory / '.env').exists()
    allowed = {(pg.client.host, pg.client.port), (redis.client.host, redis.client.port)}

    def audit(event, args):
        if event == 'socket.connect':
            address = args[1]
            if address == docker_socket:
                return
            if isinstance(address, tuple) and address[:2] in allowed:
                return
            raise RuntimeError('OWNED_RUNNER_NETWORK_TARGET')
        if event == 'socket.getaddrinfo' and args[0] not in {'127.0.0.1', None}:
            raise RuntimeError('OWNED_RUNNER_DNS_TARGET')

    sys.addaudithook(audit)


async def _store(owned, live):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool
    from e2e_owned_connections import postgres_connect_async
    from owned_browser_auth_scenarios import run_store_scenarios
    from owned_browser_http_scenarios import run_http_scenarios

    async def creator():
        live()
        return await postgres_connect_async(owned)

    engine = create_async_engine('postgresql+asyncpg://', async_creator=creator,
                                 poolclass=NullPool, hide_parameters=True)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        store_scenarios = await run_store_scenarios(factory)
        _emit(store_scenario_count=len(store_scenarios), stage='store-complete; starting real ASGI and Redis Lua')
        http_scenarios = await run_http_scenarios(factory)
        return store_scenarios, http_scenarios
    finally:
        await engine.dispose()


def _schema(engine, function):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            function()


def _table_names(engine):
    from sqlalchemy import inspect
    return set(inspect(engine).get_table_names(schema='public'))


def _check_schema(engine):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy import MetaData
    from app.models.browser_auth import BrowserFamily, BrowserLogoutRequest, BrowserSession, User
    expected = MetaData()
    for model in (User, BrowserFamily, BrowserLogoutRequest, BrowserSession):
        model.__table__.to_metadata(expected)
    with engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={'compare_type': True})
        assert compare_metadata(context, expected) == [], 'migration and auth model schema differ'


def main():
    if sys.flags.optimize:
        raise RuntimeError('OWNED_RUNNER_REQUIRES_ASSERTIONS')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--docker-socket', required=True)
    parser.add_argument('--platform', required=True, choices=['linux/amd64', 'linux/arm64'])
    parser.add_argument('--postgres-image', required=True)
    parser.add_argument('--redis-image', required=True)
    parser.add_argument('--full-history', action='store_true',
                        help='also check the entire revision graph in the same newly owned database')
    args = parser.parse_args()
    socket_path = os.path.abspath(args.docker_socket)
    if socket_path != args.docker_socket:
        parser.error('docker socket must be an explicit absolute path')
    if any(name.startswith('app.') for name in sys.modules):
        raise RuntimeError('APPLICATION_ALREADY_IMPORTED')
    from e2e_infra import ImagePin, Platform, ResourceIntent, ResourceState
    from e2e_infra_docker import DockerInfraAdapter, FileJournal, UnixDockerEngine

    platform = Platform(args.platform)
    intent = ResourceIntent(1, secrets.token_hex(16), secrets.token_hex(32), platform,
                            ImagePin(args.postgres_image, platform),
                            ImagePin(args.redis_image, platform), 'e2e_user', 'questionbank_e2e', 15)
    directory = Path(tempfile.mkdtemp(prefix='mathagent-owned-auth-')).resolve()
    directory.chmod(0o700)
    _emit(run_id=intent.run_id, journal_directory=str(directory), scope='new-owned-resources-only')
    with FileJournal(str(directory)) as journal:
        adapter = DockerInfraAdapter(UnixDockerEngine(socket_path), journal)
        engine = None
        stage = 'create-owned-infrastructure'
        try:
            owned = adapter.create(intent)

            def live():
                if adapter.record is not owned.record or adapter.record.state is not ResourceState.VERIFIED:
                    raise RuntimeError('OWNED_RUNNER_NOT_LIVE')

            _isolate(owned, directory, socket_path)
            from sqlalchemy import create_engine
            from sqlalchemy.pool import NullPool
            from e2e_owned_connections import postgres_connect, redis_probe

            def creator():
                live()
                return postgres_connect(owned)

            # Each fresh connection is checked BEFORE SQLAlchemy/application SQL.
            engine = create_engine('postgresql+psycopg2://', creator=creator,
                                   poolclass=NullPool, hide_parameters=True)
            stage = 'verify-host-connections'
            before = _table_names(engine)
            assert before == set(), 'owned database unexpectedly contains application tables'
            live()
            observation = redis_probe(owned)
            _emit(host_postgres_verified=True, host_redis_verified=True,
                  redis=observation, bindings={'postgres': asdict(owned.record.postgres),
                                               'redis': asdict(owned.record.redis)})
            migration_path = ROOT / 'backend/alembic/versions/0048_browser_auth.py'
            spec = importlib.util.spec_from_file_location('owned_auth_migration', migration_path)
            migration = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(migration)
            expected = {'users', 'browser_families', 'browser_logout_requests', 'browser_sessions'}
            stage = 'migration-upgrade-and-model-comparison'
            _schema(engine, migration.upgrade)
            assert _table_names(engine) == expected
            _check_schema(engine)
            stage = 'real-store-http-and-redis-scenarios'
            completed, http_completed = asyncio.run(_store(owned, live))
            stage = 'migration-downgrade-reupgrade'
            _schema(engine, migration.downgrade)
            assert _table_names(engine) == before
            _schema(engine, migration.upgrade)
            assert _table_names(engine) == expected
            _check_schema(engine)
            history_scenarios = []
            if args.full_history:
                stage = 'full-versioned-migration-history'
                from owned_migration_history_scenarios import run_migration_history
                # Remove ONLY the four auth tables this runner just created;
                # the guarded newly owned DB must be empty before full history.
                _schema(engine, migration.downgrade)
                assert _table_names(engine) == before
                history_scenarios = run_migration_history(engine, live)
            uncovered = ['HTTP network', 'browser cookies/IndexedDB', 'full E2E supervisor', 'model quality']
            if not args.full_history:
                uncovered.insert(0, 'full migration history')
            _emit(store_scenarios=completed, scenario_count=len(completed),
                  asgi_and_redis_scenarios=http_completed, asgi_and_redis_scenario_count=len(http_completed),
                  migration_0048='upgrade/downgrade/re-upgrade via Alembic Operations',
                  full_history_scenarios=history_scenarios, not_covered=uncovered)
            engine.dispose()
            engine = None
            live()
            stage = 'exact-owned-resource-cleanup'
            result = adapter.cleanup()
            _emit(cleanup_state=result.state.value)
            return 0
        except BaseException as error:
            # Locations only: never emit exception values, code, locals or SQL.
            frames = [{'file': Path(frame.filename).name, 'line': frame.lineno,
                       'function': frame.name} for frame in traceback.extract_tb(error.__traceback__)]
            _emit(failure_type=type(error).__name__, stage=stage, frames=frames,
                  policy='retain; no automatic recovery or foreign cleanup',
                  state=adapter.record.state.value if adapter.record else None,
                  resources=asdict(adapter.record.resources) if adapter.record and adapter.record.resources else None)
            return 1
        finally:
            if engine is not None:
                engine.dispose()


if __name__ == '__main__':
    raise SystemExit(main())
