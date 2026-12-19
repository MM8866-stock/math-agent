"""Invoke captured DB hooks with fake drivers; never connect to PostgreSQL.

This verifies ordering and fail-closed creator contracts, NOT actual SQLAlchemy
initialization, greenlet adaptation, live owner transport, or database identity.
Those require the separately owned real runtime acceptance.
"""
import asyncio
import importlib
import os
from pathlib import Path
import socket
import sys
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import asyncpg
import psycopg2
import sqlalchemy
from sqlalchemy import event
from sqlalchemy.dialects.postgresql.asyncpg import AsyncAdapt_asyncpg_dbapi, PGDialect_asyncpg
from sqlalchemy.dialects.postgresql.psycopg2 import PGDialect_psycopg2
from sqlalchemy.dialects.sqlite.pysqlite import SQLiteDialect_pysqlite
from sqlalchemy.engine import Engine, make_url

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import e2e_backend as backend  # noqa: E402
import e2e_capability as capability  # noqa: E402
import e2e_infra_docker as docker  # noqa: E402
from tests.test_e2e_infra_docker_offline import FakeEngine, MemoryJournal, intent  # noqa: E402


class _DatabaseGuardFixture:
    def setUp(self):
        self.addCleanup(patch.stopall)
        # Allow an IsolatedAsyncioTestCase's anonymous self-pipe, never IP I/O.
        for method in ('connect', 'connect_ex', 'bind'):
            patch.object(socket.socket, method, side_effect=AssertionError('network I/O forbidden')).start()
        patch.dict(os.environ, {}, clear=True).start()
        adapter = docker.DockerInfraAdapter(FakeEngine(intent()), MemoryJournal(), sleep=lambda _: None)
        owned = adapter.create(intent())
        authority = capability.LiveInfraAuthority(adapter, owned)
        response = {
            'protocol': 2, 'run_id': owned.record.intent.run_id, 'active': True,
            'purpose': 'api', 'authorized_action': 'claim-api', 'lifecycle_phase': 'ready',
            'repo': str(backend.REPO), 'root': '/offline/root', 'storage': '/offline/root/storage',
            'queue': 'offline-queue', 'auth_bypass': '0',
            'capability': authority.backend_grant('api').to_wire(),
        }
        self.grant = backend._backend_context(response, 'api')
        self.live = patch.object(backend, 'require_backend_context', return_value=self.grant).start()
        self.hooks = {}

        def capture(_target, name, **_options):
            def decorator(callback):
                self.hooks[name] = callback
                return callback
            return decorator

        patch.object(event, 'listens_for', side_effect=capture).start()
        # The controlled child is a fresh process. This in-process callback unit
        # fixture must restore every global constructor alias it intentionally patches.
        create_module = importlib.import_module('sqlalchemy.engine.create')
        async_module = importlib.import_module('sqlalchemy.ext.asyncio.engine')
        for target, name in ((sqlalchemy, 'create_engine'), (sqlalchemy.engine, 'create_engine'),
                             (create_module, 'create_engine'), (async_module, '_create_engine'),
                             (Engine, '__init__')):
            self.addCleanup(setattr, target, name, getattr(target, name))
        backend._database_guards(self.grant, 'api')
        self.record = SimpleNamespace(info={})
        server = self.grant['capability']['postgres']['server']
        self.identity = (server['address'], server['port'], server['database_name'],
                         server['user'], server['instance_nonce'])

    def params(self, asynchronous=False):
        url = make_url(self.grant['database_async' if asynchronous else 'database_sync'])
        return {'host': url.host, 'port': url.port, 'user': url.username, 'password': url.password,
                'database' if asynchronous else 'dbname': url.database}

    def connect_sync(self):
        return self.hooks['do_connect'](PGDialect_psycopg2(), self.record, [], self.params())

    def fake_sync_driver(self, *, wrong_dsn=False, identity=None):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = self.identity if identity is None else identity

        def connect(**kwargs):
            final = {key: str(value) for key, value in kwargs.items() if key != 'password'}
            if wrong_dsn:
                final['hostaddr'] = '192.0.2.1'
            connection.info.dsn_parameters = final
            return connection

        driver = patch.object(psycopg2, 'connect', side_effect=connect).start()
        return connection, cursor, driver

    def async_creator(self):
        dbapi = AsyncAdapt_asyncpg_dbapi(asyncpg)
        dialect = PGDialect_asyncpg(dbapi=dbapi)
        captured = {}

        def connect(**kwargs):
            captured.update(kwargs)
            return object()  # Not real SQLAlchemy adaptation; callback capture only.

        with patch.object(dbapi, 'connect', side_effect=connect):
            self.hooks['do_connect'](dialect, self.record, [], self.params(True))
        self.assertEqual(set(captured), {'async_creator_fn'})
        return captured['async_creator_fn']

    def fake_async_connection(self, *, identity=None):
        settings = {'application_name': 'e2e-controlled-backend',
                    'statement_timeout': '5000', 'lock_timeout': '1000'}
        server = self.grant['capability']['postgres']['server']
        return SimpleNamespace(
            _addr=(self.grant['db_host'], self.grant['db_port']),
            _params=SimpleNamespace(user=server['user'], database=server['database_name'],
                password=self.grant['capability']['postgres']['password'], ssl=False,
                server_settings=settings),
            fetchrow=AsyncMock(return_value=self.identity if identity is None else identity),
            is_in_transaction=Mock(return_value=False), terminate=Mock(),
        )


class SyncDatabaseGuardOfflineTests(_DatabaseGuardFixture, unittest.TestCase):
    def test_sync_returns_only_after_final_params_identity_and_rollback(self):
        connection, cursor, driver = self.fake_sync_driver()
        self.assertIs(self.connect_sync(), connection)
        cursor.execute.assert_called_once_with(backend._DATABASE_IDENTITY_SQL)
        connection.rollback.assert_called_once_with()
        connection.close.assert_not_called()
        kwargs = driver.call_args.kwargs
        self.assertEqual(kwargs['host'], '127.0.0.1')
        self.assertEqual(kwargs['hostaddr'], '127.0.0.1')
        self.assertNotEqual(kwargs['port'], self.identity[1])  # NAT publication != internal5432.
        self.assertEqual(kwargs['passfile'], os.devnull)
        self.hooks['first_connect'](connection, self.record)
        self.hooks['connect'](connection, self.record)
        self.hooks['checkout'](connection, self.record, None)

    def test_unverified_pool_connections_are_refused_at_all_initialization_hooks(self):
        for name in ('first_connect', 'connect', 'checkout'):
            args = (object(), SimpleNamespace(info={})) + ((None,) if name == 'checkout' else ())
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, 'pre-initialization verification proof'):
                self.hooks[name](*args)

    def test_engine_construction_rejects_query_custom_wiring_and_echo_before_connecting(self):
        _, _, driver = self.fake_sync_driver()
        for kwargs in ({'creator': lambda: object()}, {'async_creator': lambda: object()},
                       {'connect_args': {'hostaddr': '192.0.2.1'}}, {'pool': Mock()},
                       {'module': Mock()}, {'plugins': []}, {'echo': True}, {'hide_parameters': 1}):
            with self.subTest(fields=tuple(kwargs)), self.assertRaises(RuntimeError):
                sqlalchemy.create_engine(self.grant['database_sync'], **kwargs)
        with self.assertRaisesRegex(RuntimeError, 'exact granted target'):
            sqlalchemy.create_engine(self.grant['database_sync'] + '?hostaddr=192.0.2.1')
        with self.assertRaisesRegex(RuntimeError, 'bypassed controlled construction'):
            Engine(Mock(), PGDialect_psycopg2(), make_url(self.grant['database_sync']))
        driver.assert_not_called()

    def test_caller_options_creator_dsn_and_dialect_changes_never_reach_driver(self):
        _, _, driver = self.fake_sync_driver()
        mutations = [
            {'hostaddr': '192.0.2.1'}, {'options': '-c search_path=public'},
            {'async_creator_fn': object()}, {'dsn': 'ungranted'}, {'dbname': 'questionbank'},
        ]
        for update in mutations:
            with self.subTest(fields=tuple(update)), self.assertRaises(RuntimeError):
                self.hooks['do_connect'](PGDialect_psycopg2(), self.record, [], self.params() | update)
        for dialect, args in ((SQLiteDialect_pysqlite(), []), (PGDialect_psycopg2(), ['ungranted'])):
            with self.subTest(dialect=type(dialect).__name__, positional=bool(args)), self.assertRaises(RuntimeError):
                self.hooks['do_connect'](dialect, self.record, args, self.params())
        driver.assert_not_called()

    def test_final_driver_override_is_closed_before_any_identity_sql(self):
        connection, cursor, _ = self.fake_sync_driver(wrong_dsn=True)
        with self.assertRaisesRegex(RuntimeError, 'PostgreSQL connection was not verified'):
            self.connect_sync()
        cursor.execute.assert_not_called()
        connection.close.assert_called_once_with()
        connection.rollback.assert_not_called()

    def test_wrong_server_nonce_address_or_typed_port_never_returns_connection(self):
        for column, value in ((0, '192.0.2.1'), (1, True), (2, 'questionbank'), (4, '0' * 64)):
            identity = list(self.identity)
            identity[column] = value
            connection, cursor, _ = self.fake_sync_driver(identity=tuple(identity))
            with self.subTest(column=column), self.assertRaisesRegex(RuntimeError, 'was not verified'):
                self.connect_sync()
            cursor.execute.assert_called_once()
            connection.close.assert_called_once_with()
            connection.rollback.assert_not_called()

    def test_ambient_libpq_variables_are_rejected_before_driver_calls(self):
        _, _, driver = self.fake_sync_driver()
        for name in ('PGHOSTADDR', 'PGSERVICE', 'PGSERVICEFILE', 'PGPASSWORD', 'pg_unknown'):
            with self.subTest(name=name), patch.dict(os.environ, {name: 'UNTRUSTED'}, clear=True):
                with self.assertRaisesRegex(RuntimeError, 'ambient PostgreSQL'):
                    self.connect_sync()
        driver.assert_not_called()

    def test_pool_requires_this_hook_proof_and_every_action_rechecks_live_scope(self):
        connection, _, driver = self.fake_sync_driver()
        self.connect_sync()
        with self.assertRaisesRegex(RuntimeError, 'verification proof'):
            self.hooks['checkout'](connection, SimpleNamespace(info={}), None)
        with self.assertRaisesRegex(RuntimeError, 'verification proof'):
            self.hooks['checkout'](object(), self.record, None)
        self.live.side_effect = RuntimeError('REVOKED_SCOPE')
        with self.assertRaisesRegex(RuntimeError, 'REVOKED_SCOPE'):
            self.hooks['before_cursor_execute'](None, None, None, None, None, False)
        with self.assertRaisesRegex(RuntimeError, 'REVOKED_SCOPE'):
            self.connect_sync()
        self.assertEqual(driver.call_count, 1)

    def test_engine_target_query_or_ungranted_url_is_rejected(self):
        for url in (make_url(self.grant['database_sync'] + '?hostaddr=192.0.2.1'),
                    make_url(self.grant['database_sync']).set(database='questionbank')):
            with self.subTest(query=bool(url.query)), self.assertRaisesRegex(RuntimeError, 'exact granted target'):
                self.hooks['engine_connect'](SimpleNamespace(engine=SimpleNamespace(url=url)))


class AsyncDatabaseGuardOfflineTests(_DatabaseGuardFixture, unittest.IsolatedAsyncioTestCase):
    async def test_async_verifies_chosen_address_final_params_and_idle_identity(self):
        creator = self.async_creator()
        connection = self.fake_async_connection()
        with patch.object(asyncpg, 'connect', new=AsyncMock(return_value=connection)) as connect:
            self.assertIs(await creator(), connection)
        connection.fetchrow.assert_awaited_once_with(backend._DATABASE_IDENTITY_SQL, timeout=5)
        connection.terminate.assert_not_called()
        self.assertIsNone(connect.call_args.kwargs['dsn'])
        self.assertEqual(connect.call_args.kwargs['passfile'], os.devnull)
        self.assertIsNone(connect.call_args.kwargs['servicefile'])
        self.assertIs(connect.call_args.kwargs['ssl'], False)

    async def test_async_final_endpoint_or_parameter_override_is_terminated_before_sql(self):
        creator = self.async_creator()
        for field in ('address', 'ssl', 'password', 'settings'):
            connection = self.fake_async_connection()
            if field == 'address':
                connection._addr = ('192.0.2.1', self.grant['db_port'])
            elif field == 'ssl':
                connection._params.ssl = True
            elif field == 'password':
                connection._params.password = 'STUB_SECRET'
            else:
                connection._params.server_settings = {}
            with self.subTest(field=field), patch.object(asyncpg, 'connect', new=AsyncMock(return_value=connection)):
                with self.assertRaisesRegex(RuntimeError, 'async PostgreSQL connection was not verified') as error:
                    await creator()
                self.assertNotIn('STUB_SECRET', str(error.exception))
            connection.fetchrow.assert_not_awaited()
            connection.terminate.assert_called_once_with()

    async def test_async_wrong_identity_or_open_probe_transaction_is_terminated(self):
        creator = self.async_creator()
        for in_transaction in (False, True):
            connection = self.fake_async_connection(identity=self.identity if in_transaction else ('wrong',))
            connection.is_in_transaction.return_value = in_transaction
            with self.subTest(in_transaction=in_transaction), patch.object(
                asyncpg, 'connect', new=AsyncMock(return_value=connection),
            ), self.assertRaisesRegex(RuntimeError, 'async PostgreSQL connection was not verified'):
                await creator()
            connection.terminate.assert_called_once_with()

    async def test_async_cancellation_terminates_native_connection_without_masking_cancel(self):
        creator = self.async_creator()
        connection = self.fake_async_connection()
        connection.fetchrow.side_effect = asyncio.CancelledError()
        with patch.object(asyncpg, 'connect', new=AsyncMock(return_value=connection)):
            with self.assertRaises(asyncio.CancelledError):
                await creator()
        connection.terminate.assert_called_once_with()


class RealPoolOrderOfflineTests(unittest.TestCase):
    def test_parent_pool_proof_precedes_instance_initializer_in_fresh_interpreter(self):
        program = textwrap.dedent('''
            import sys
            from pathlib import Path
            sys.path[:0] = [sys.argv[1], str(Path(sys.argv[1]).parent / 'backend')]
            import sqlalchemy
            from sqlalchemy import event
            from sqlalchemy.pool import NullPool
            from sqlalchemy.ext.asyncio import create_async_engine
            from unittest.mock import Mock
            import e2e_backend as backend
            from e2e_capability import LiveInfraAuthority
            from e2e_infra_docker import DockerInfraAdapter
            from tests.test_e2e_infra_docker_offline import FakeEngine, MemoryJournal, intent
            original_create = sqlalchemy.create_engine
            def audit(name, args):
                if name in ('socket.connect', 'socket.bind', 'socket.sendto', 'socket.getaddrinfo'):
                    raise AssertionError('network I/O forbidden')
            sys.addaudithook(audit)
            adapter = DockerInfraAdapter(FakeEngine(intent()), MemoryJournal(), sleep=lambda _: None)
            owned = adapter.create(intent())
            authority = LiveInfraAuthority(adapter, owned)
            response = {
                'protocol': 2, 'run_id': owned.record.intent.run_id, 'active': True,
                'purpose': 'api', 'authorized_action': 'claim-api', 'lifecycle_phase': 'ready',
                'repo': str(backend.REPO), 'root': '/offline/root', 'storage': '/offline/root/storage',
                'queue': 'offline-queue', 'auth_bypass': '0',
                'capability': authority.backend_grant('api').to_wire(),
            }
            grant = backend._backend_context(response, 'api')
            backend.require_backend_context = lambda: grant
            backend._database_guards(grant, 'api')
            engine = sqlalchemy.create_engine(grant['database_sync'])
            asynchronous = create_async_engine(grant['database_async'])
            assert engine.hide_parameters and asynchronous.sync_engine.hide_parameters
            try:
                original_create(grant['database_sync'])
            except RuntimeError:
                pass
            else:
                raise AssertionError('pre-imported constructor alias bypassed gate')
            calls = []
            pool = NullPool(lambda: Mock())
            event.listen(pool, 'first_connect', lambda dbapi, record: calls.append('initializer'))
            try:
                pool.connect()
            except RuntimeError as error:
                assert 'pre-initialization verification proof' in str(error)
            else:
                raise AssertionError('unverified connection reached initialization')
            assert calls == []
            engine.dispose()
            assert 'app.config' not in sys.modules
            print('real parent Pool ordering passed without DB/network')
        ''')
        from tests.offline_fork_runner import run_isolated_python

        result = run_isolated_python(
            program,
            cwd=Path(__file__).resolve().parent,
            env={'PATH': os.defpath, 'PYTHONDONTWRITEBYTECODE': '1'},
            argv=[str(Path(__file__).resolve().parents[2] / 'scripts')],
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('real parent Pool ordering passed', result.stdout)


if __name__ == '__main__':
    unittest.main()
