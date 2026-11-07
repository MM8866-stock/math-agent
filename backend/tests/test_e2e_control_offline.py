"""Offline checks of E2E configuration parsing; never start services or reset data.

These tests are not evidence of process, network, or database isolation.
"""
from argparse import Namespace
import importlib.util
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))

CONTROL_PATH = Path(__file__).resolve().parents[2] / 'scripts' / 'e2e_control.py'
SPEC = importlib.util.spec_from_file_location('interview_e2e_control', CONTROL_PATH)
assert SPEC and SPEC.loader
control = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(control)


def arguments(**overrides):
    values = {
        'database_async': 'postgresql+asyncpg://test:pass@localhost:15432/questionbank_e2e',
        'database_sync': 'postgresql+psycopg2://test:pass@127.0.0.1:15432/questionbank_e2e',
        'redis': 'redis://localhost:16379/15',
        'auth_bypass': '0',
        'metadata': False,
        'fake_port': 19090,
        'fake_cases': 'plain_with_source_tag',
    }
    values.update(overrides)
    return Namespace(**values)


class E2EConfigurationOfflineTests(unittest.TestCase):
    def test_disabled_runtime_fails_before_durable_lease_allocation(self):
        from unittest.mock import Mock, patch
        lease = Mock()
        with patch.object(control, 'RUNTIME_READY', False), patch.object(control, 'LEASE_ROOT', lease):
            with self.assertRaisesRegex(RuntimeError, 'not enabled'):
                control._run_owned(None)
        lease.mkdir.assert_not_called()

    def test_lifecycle_guard_rejects_concurrent_ownership_and_releases(self):
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory(prefix='math-agent-offline-gate-') as name:
            directory = Path(name).resolve()
            self.assertEqual(directory.parent, Path(tempfile.gettempdir()).resolve())
            self.assertTrue(directory.name.startswith('math-agent-offline-gate-'))
            with patch.object(control, 'TEMP_ROOT', directory):
                with control._lifecycle_gate():
                    with self.assertRaisesRegex(RuntimeError, 'another supervisor'):
                        with control._lifecycle_gate():
                            self.fail('concurrent owner entered')
                with control._lifecycle_gate():
                    pass

    def test_valid_explicit_loopback_is_normalized(self):
        value = control._configuration(arguments())
        self.assertEqual(value['db_host'], '127.0.0.1')
        self.assertEqual(value['db_port'], 15432)
        self.assertEqual(value['redis'], 'redis://127.0.0.1:16379/15')
        self.assertEqual(value['auth_bypass'], '0')
        self.assertTrue(value['database_async'].startswith('postgresql+asyncpg://test:pass@127.0.0.1:'))

    def test_database_target_override_and_wrong_destinations_are_rejected(self):
        invalid = (
            'postgresql+asyncpg://test:pass@127.0.0.1:15432/questionbank_e2e?hostaddr=10.0.0.1',
            'postgresql+asyncpg://test:pass@127.0.0.1:15432/questionbank_e2e?dbname=questionbank',
            'postgresql+asyncpg://test:pass@127.0.0.1:15432/questionbank',
            'postgresql+asyncpg://test:pass@10.0.0.1:15432/questionbank_e2e',
            'postgresql+asyncpg://test:pass@localhost/questionbank_e2e',
            'postgresql+psycopg2://test:pass@localhost:15432/questionbank_e2e',
        )
        for url in invalid:
            with self.subTest(url=url), self.assertRaises((ValueError, RuntimeError)):
                control._configuration(arguments(database_async=url))

    def test_async_and_sync_targets_or_credentials_must_match(self):
        for url in (
            'postgresql+psycopg2://other:pass@127.0.0.1:15432/questionbank_e2e',
            'postgresql+psycopg2://test:other@127.0.0.1:15432/questionbank_e2e',
            'postgresql+psycopg2://test:pass@127.0.0.1:15433/questionbank_e2e',
        ):
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                control._configuration(arguments(database_sync=url))

    def test_redis_is_explicit_loopback_db15_without_query(self):
        for url in (
            'redis://127.0.0.1:16379/0',
            'redis://10.0.0.1:16379/15',
            'redis://127.0.0.1:16379/15?db=0',
            'rediss://127.0.0.1:16379/15',
            'redis://localhost/15',
        ):
            with self.subTest(url=url), self.assertRaises((ValueError, RuntimeError)):
                control._configuration(arguments(redis=url))

    def test_fake_endpoint_must_not_conflict_with_reserved_ports(self):
        for port in (3000, 8000, 15432, 16379, 80, 65536):
            with self.subTest(port=port), self.assertRaises(RuntimeError):
                control._configuration(arguments(fake_port=port))

    def test_missing_capability_fails_before_touching_lease(self):
        from unittest.mock import patch
        with patch.dict(control.os.environ, {}, clear=True), \
             patch.object(control, '_read_record', side_effect=AssertionError('lease read unexpectedly')):
            with self.assertRaisesRegex(RuntimeError, 'exactly one purpose-specific'):
                control.require_controlled_runtime()
        with patch.dict(control.os.environ, {'E2E_CONTROL_TOKEN': 'a' * 64}, clear=True), \
             patch.object(control, '_read_record', side_effect=AssertionError('lease read unexpectedly')):
            with self.assertRaisesRegex(RuntimeError, 'obsolete shared'):
                control.require_controlled_runtime()


class ListenerCustodyOfflineTests(unittest.TestCase):
    def test_listener_identity_requires_exact_socket_properties(self):
        import socket
        import stat
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        listener = Mock()
        listener.family = socket.AF_INET
        listener.fileno.return_value = 42
        listener.getsockname.return_value = ('127.0.0.1', 8000)
        listener.getsockopt.side_effect = lambda level, option: {
            socket.SO_TYPE: socket.SOCK_STREAM,
            socket.SO_ACCEPTCONN: 1,
        }[option]
        info = SimpleNamespace(st_mode=stat.S_IFSOCK, st_dev=7, st_ino=31)
        with patch.object(control.os, 'fstat', return_value=info):
            self.assertEqual(control._api_listener_identity(listener), {'device': 7, 'inode': 31})
            listener.getsockname.return_value = ('0.0.0.0', 8000)
            with self.assertRaisesRegex(RuntimeError, 'exact owned IPv4 listener'):
                control._api_listener_identity(listener)
            listener.getsockname.return_value = ('127.0.0.1', 8000)
            listener.family = socket.AF_INET6
            with self.assertRaisesRegex(RuntimeError, 'exact owned IPv4 listener'):
                control._api_listener_identity(listener)
            listener.family = socket.AF_INET
            listener.getsockopt.side_effect = lambda level, option: {
                socket.SO_TYPE: socket.SOCK_STREAM,
                socket.SO_ACCEPTCONN: 0,
            }[option]
            with self.assertRaisesRegex(RuntimeError, 'exact owned IPv4 listener'):
                control._api_listener_identity(listener)

    def test_api_claim_cannot_drop_descriptor_custody(self):
        from unittest.mock import patch
        with patch.object(control, '_request', side_effect=AssertionError('control contacted')):
            with self.assertRaisesRegex(RuntimeError, 'must adopt'):
                control.claim_backend('api')
        with patch.object(control, '_read_record', side_effect=AssertionError('lease read')):
            with self.assertRaisesRegex(RuntimeError, 'descriptor custody'):
                control._request('claim-api')

    def test_occupied_api_port_prevents_listener_yield_and_setup(self):
        from unittest.mock import MagicMock, Mock, patch
        original_socket = control.socket.socket
        fake = MagicMock()
        fake.__enter__ = Mock(return_value=fake)
        fake.__exit__ = Mock(return_value=False)
        fake.bind.side_effect = OSError('synthetic occupied port')
        factory = Mock(return_value=fake)
        factory.sendmsg = original_socket.sendmsg
        factory.recvmsg = original_socket.recvmsg
        setup = Mock()
        with patch.object(control.socket, 'socket', factory):
            with self.assertRaisesRegex(OSError, 'synthetic occupied port'):
                with control._owned_api_listener():
                    setup()
        setup.assert_not_called()
        fake.listen.assert_not_called()
        fake.__exit__.assert_called_once()


if __name__ == '__main__':
    unittest.main()
