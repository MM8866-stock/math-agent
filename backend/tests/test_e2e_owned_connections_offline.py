"""Fake driver observations: no real NAT/database/Redis or ownership proof."""
import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

# Package import must also work when unittest discovery starts at backend/tests.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from tests.test_e2e_infra_docker_offline import FakeEngine, MemoryJournal, intent  # noqa: E402
from e2e_infra_docker import DockerInfraAdapter  # noqa: E402
import e2e_owned_connections as guard  # noqa: E402


def owned_fixture():
    value = intent()
    with patch('socket.socket', side_effect=AssertionError('network forbidden')):
        return DockerInfraAdapter(FakeEngine(value), MemoryJournal()).create(value)


def identity(owned):
    server = owned.record.postgres.server
    return (server.address, server.port, server.database_name, server.user, server.instance_nonce)


def db_connection(owned):
    connection = MagicMock()
    connection.info = SimpleNamespace(dsn_parameters={})
    connection.cursor.return_value.__enter__.return_value.fetchone.return_value = identity(owned)
    return connection


class OwnedConnectionsOfflineTests(unittest.TestCase):
    def setUp(self):
        self.owned = owned_fixture()
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_postgres_checks_final_target_before_select_and_allows_nat(self):
        connection = db_connection(self.owned)

        def connect(**parameters):
            self.assertEqual(parameters['hostaddr'], '127.0.0.1')
            self.assertEqual(parameters['port'], self.owned.record.postgres.client.port)
            self.assertNotEqual(parameters['port'], self.owned.record.postgres.server.port)
            self.assertIn('statement_timeout=', parameters['options'])
            self.assertEqual(parameters['passfile'], os.devnull)
            connection.info.dsn_parameters = {key: str(value) for key, value in parameters.items()}
            return connection

        with patch.object(guard.psycopg2, 'connect', side_effect=connect) as factory:
            self.assertIs(guard.postgres_connect(self.owned), connection)
            factory.assert_called_once()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.execute.assert_called_once_with(guard._IDENTITY_SELECT)
        connection.close.assert_not_called()
        connection.rollback.assert_called_once()

    def test_final_target_mismatch_never_runs_identity_sql(self):
        connection = db_connection(self.owned)
        with patch.object(guard.psycopg2, 'connect', return_value=connection):
            with self.assertRaises(guard.OwnedConnectionError):
                guard.postgres_connect(self.owned)
        connection.cursor.assert_not_called()
        connection.close.assert_called_once()

    def test_wrong_server_nonce_closes_connection_and_returns_no_driver_text(self):
        connection = db_connection(self.owned)

        def connect(**parameters):
            connection.info.dsn_parameters = {key: str(value) for key, value in parameters.items()}
            row = list(identity(self.owned))
            row[-1] = 'unexpected-secret-nonce'
            connection.cursor.return_value.__enter__.return_value.fetchone.return_value = tuple(row)
            return connection

        with patch.object(guard.psycopg2, 'connect', side_effect=connect):
            with self.assertRaises(guard.OwnedConnectionError) as caught:
                guard.postgres_connect(self.owned)
        self.assertNotIn('unexpected-secret-nonce', str(caught.exception))
        connection.close.assert_called_once()

    def test_environment_and_invalid_snapshot_rejected_before_driver(self):
        with patch.object(guard.psycopg2, 'connect') as connect:
            for key in ('PGHOSTADDR', 'PGSERVICE', 'PGPASSWORD', 'pgoptions'):
                with self.subTest(key=key), patch.dict(os.environ, {key: ''}):
                    with self.assertRaises(guard.OwnedConnectionError):
                        guard.postgres_connect(self.owned)
            with self.assertRaises(guard.OwnedConnectionError):
                guard.postgres_connect(None)
            connect.assert_not_called()

    def test_driver_error_is_redacted(self):
        private = self.owned.credentials.postgres_password
        with patch.object(guard.psycopg2, 'connect', side_effect=RuntimeError(private)):
            with self.assertRaises(guard.OwnedConnectionError) as caught:
                guard.postgres_connect(self.owned)
        self.assertNotIn(private, str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)

    def test_redis_probe_is_one_shot_and_closes_success(self):
        connection = MagicMock()
        expected = self.owned.record.redis.server.instance_id
        connection.read_response.side_effect = [
            f'# Server\r\nredis_version:7.4.2\r\nrun_id:{expected}\r\n', 'id=2 db=15 user=default',
        ]
        with patch.object(guard.redis, 'Connection', return_value=connection) as factory:
            observation = guard.redis_probe(self.owned)
        self.assertEqual(observation, {'run_id': expected, 'redis_version': '7.4.2', 'database': 15})
        self.assertEqual(factory.call_args.kwargs['retry']._retries, 0)
        self.assertEqual(connection.send_command.call_count, 2)
        connection.disconnect.assert_called_once()

    def test_redis_identity_failures_stop_and_close(self):
        expected = self.owned.record.redis.server.instance_id
        cases = [
            (['redis_version:7.4.2\r\nrun_id:wrong\r\n'], 1),
            ([f'redis_version:8.0.0\r\nrun_id:{expected}\r\n'], 1),
            ([f'redis_version:7.4.2\r\nrun_id:{expected}\r\n', 'id=2 db=0'], 2),
            ([f'redis_version:7.4.2\r\nrun_id:{expected}\r\nrun_id:{expected}\r\n'], 1),
        ]
        for replies, commands in cases:
            with self.subTest(replies=replies):
                connection = MagicMock()
                connection.read_response.side_effect = replies
                with patch.object(guard.redis, 'Connection', return_value=connection):
                    with self.assertRaises(guard.OwnedConnectionError):
                        guard.redis_probe(self.owned)
                self.assertEqual(connection.send_command.call_count, commands)
                connection.disconnect.assert_called_once()


class OwnedAsyncConnectionsOfflineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.owned = owned_fixture()
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    async def test_async_verified_connection_and_explicit_parameters(self):
        connection = MagicMock()
        connection.fetchrow = AsyncMock(return_value=identity(self.owned))
        with patch.object(guard.asyncpg, 'connect', AsyncMock(return_value=connection)) as connect:
            self.assertIs(await guard.postgres_connect_async(self.owned), connection)
            parameters = connect.call_args.kwargs
            self.assertIsNone(parameters['dsn'])
            self.assertFalse(parameters['ssl'])
            self.assertEqual(parameters['host'], '127.0.0.1')
            self.assertEqual(parameters['port'], self.owned.record.postgres.client.port)
            self.assertEqual(parameters['database'], 'questionbank_e2e')
            self.assertEqual(parameters['server_settings']['lock_timeout'], '1000')
        connection.terminate.assert_not_called()

    async def test_async_wrong_identity_and_cancellation_terminate(self):
        for failure in (None, asyncio.CancelledError()):
            with self.subTest(failure=type(failure).__name__):
                connection = MagicMock()
                connection.fetchrow = AsyncMock(return_value=None) if failure is None else AsyncMock(side_effect=failure)
                with patch.object(guard.asyncpg, 'connect', AsyncMock(return_value=connection)):
                    expected = guard.OwnedConnectionError if failure is None else asyncio.CancelledError
                    with self.assertRaises(expected):
                        await guard.postgres_connect_async(self.owned)
                connection.terminate.assert_called_once()

    async def test_async_environment_rejected_before_connect(self):
        with patch.dict(os.environ, {'PGSERVICEFILE': ''}):
            with patch.object(guard.asyncpg, 'connect', AsyncMock()) as connect:
                with self.assertRaises(guard.OwnedConnectionError):
                    await guard.postgres_connect_async(self.owned)
                connect.assert_not_called()


if __name__ == '__main__':
    unittest.main()
