"""Offline checks of E2E configuration parsing; never start services or reset data.

These tests are not evidence of process, network, or database isolation.
"""
from argparse import Namespace
import importlib.util
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import e2e_round as owner_round  # noqa: E402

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

    def refuse_legacy_targets(self, **overrides):
        from unittest.mock import patch
        # There is no host-URL normalization/acceptance path anymore. Even an
        # otherwise valid matching local pair must stop before filesystem I/O.
        with patch.object(owner_round, '_absolute', side_effect=AssertionError('read preflight unexpectedly')):
            with self.assertRaisesRegex(owner_round.RoundError, 'Caller-supplied database and Redis targets'):
                owner_round.validate_options(arguments(**overrides), repo=CONTROL_PATH.parent.parent)

    def test_even_matching_loopback_targets_cannot_reuse_host_resources(self):
        self.refuse_legacy_targets()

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
            with self.subTest(url=url):
                self.refuse_legacy_targets(database_async=url)

    def test_mismatched_host_targets_and_credentials_also_cannot_enter_round(self):
        for url in (
            'postgresql+psycopg2://other:pass@127.0.0.1:15432/questionbank_e2e',
            'postgresql+psycopg2://test:other@127.0.0.1:15432/questionbank_e2e',
            'postgresql+psycopg2://test:pass@127.0.0.1:15433/questionbank_e2e',
        ):
            with self.subTest(url=url):
                self.refuse_legacy_targets(database_sync=url)

    def test_caller_redis_urls_are_refused_instead_of_normalized(self):
        for url in (
            'redis://127.0.0.1:16379/0',
            'redis://10.0.0.1:16379/15',
            'redis://127.0.0.1:16379/15?db=0',
            'rediss://127.0.0.1:16379/15',
            'redis://localhost/15',
        ):
            with self.subTest(url=url):
                self.refuse_legacy_targets(redis=url)

    # Port preflight is tested with real disposable dependency files in
    # test_e2e_round_offline.py. 15432/16379 are no longer fixed DB/Redis ports:
    # each Docker publication is allocated independently by its live owner.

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

    def test_darwin_fallback_requires_kernel_listening_state_not_just_bound_socket(self):
        import errno
        import socket
        import stat
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        listener = Mock(family=socket.AF_INET)
        listener.fileno.return_value = 42
        listener.getsockname.return_value = ('127.0.0.1', 8000)
        info = SimpleNamespace(st_mode=stat.S_IFSOCK, st_dev=7, st_ino=31)
        for state, accepted in ((b'\x01', True), (b'\x00', False), (b'\x04', False), (b'', False), (b'\x01\x00', False)):
            def query(level, option, *size):
                if (level, option) == (socket.SOL_SOCKET, socket.SO_TYPE):
                    return socket.SOCK_STREAM
                if (level, option) == (socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
                    raise OSError(errno.ENOPROTOOPT, 'synthetic unsupported option')
                self.assertEqual((level, option, size), (socket.IPPROTO_TCP, 0x106, (1,)))
                return state
            listener.getsockopt.side_effect = query
            with self.subTest(state=state), patch.object(control.sys, 'platform', 'darwin'), \
                    patch.object(socket, 'TCP_CONNECTION_INFO', 0x106, create=True), \
                    patch.object(control.os, 'fstat', return_value=info):
                if accepted:
                    self.assertEqual(control._api_listener_identity(listener), {'device': 7, 'inode': 31})
                else:
                    with self.assertRaisesRegex(RuntimeError, 'exact owned IPv4 listener'):
                        control._api_listener_identity(listener)

    def test_listener_option_fallback_never_swallows_other_platform_or_native_errors(self):
        import errno
        import socket
        from unittest.mock import Mock, patch

        for platform, error_number in (('linux', errno.ENOPROTOOPT), ('darwin', errno.EBADF), ('darwin', errno.EACCES)):
            listener = Mock()
            listener.getsockopt.side_effect = OSError(error_number, 'synthetic private error')
            with self.subTest(platform=platform, errno=error_number), patch.object(control.sys, 'platform', platform):
                with self.assertRaises(OSError) as caught:
                    control._socket_is_listening(listener)
                self.assertEqual(caught.exception.errno, error_number)
                listener.getsockopt.assert_called_once_with(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)

    def test_real_darwin_kernel_state_rejects_unbound_and_bound_only_socket(self):
        import socket
        import sys
        if sys.platform != 'darwin':
            self.skipTest('Darwin native TCP_CONNECTION_INFO compatibility')
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            self.assertFalse(control._socket_is_listening(listener))
            listener.bind(('127.0.0.1', 0))
            self.assertFalse(control._socket_is_listening(listener))
            listener.listen(1)
            self.assertTrue(control._socket_is_listening(listener))
            with socket.fromfd(listener.fileno(), socket.AF_INET, socket.SOCK_STREAM) as duplicate:
                self.assertTrue(control._socket_is_listening(duplicate))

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


class FrontendCopyWiringOfflineTests(unittest.TestCase):
    """The controller wires the frozen copy lazily and pins the source root."""

    def test_control_module_does_not_import_the_copy_at_import_time(self):
        import subprocess
        script = (
            'import sys; sys.path.insert(0, {!r}); import e2e_control; '
            "print('e2e_frontend_copy' in sys.modules)"
        ).format(str(control.REPO / 'scripts'))
        completed = subprocess.run(
            [sys.executable, '-I', '-B', '-c', script],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr[-500:])
        self.assertEqual(completed.stdout.strip(), 'False')

    def test_copy_frontend_pins_the_repository_source_and_destination(self):
        import e2e_frontend_copy
        from unittest.mock import patch
        destination = Path('/tmp/owned-frontend-destination')
        with patch.object(e2e_frontend_copy, 'copy_frontend') as fake:
            control._copy_frontend(destination)
        fake.assert_called_once_with(
            source=control.REPO / 'frontend', destination=destination
        )


if __name__ == '__main__':
    unittest.main()
