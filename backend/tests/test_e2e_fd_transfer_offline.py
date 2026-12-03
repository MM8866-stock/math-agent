"""Socketpair-only FD-transfer tests; no listener, DB or service is started.

The guard's path validation and socket identity validation are substituted; these
checks do not prove that a supervisor or real TCP listener is isolated.
"""
import array
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))

CONTROL_PATH = Path(__file__).resolve().parents[2] / 'scripts' / 'e2e_control.py'
SPEC = importlib.util.spec_from_file_location('interview_fd_e2e_control', CONTROL_PATH)
assert SPEC and SPEC.loader
control = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(control)


class ConnectedClient:
    """Adopt a connected local socketpair; connect never opens a network socket."""
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.connection.close()

    def connect(self, _path):
        pass

    def settimeout(self, timeout):
        self.connection.settimeout(timeout)

    def sendall(self, data):
        self.connection.sendall(data)

    def recvmsg(self, size, ancillary_size):
        return self.connection.recvmsg(size, ancillary_size)

    def recv(self, size):
        return self.connection.recv(size)


class FDTransferOfflineTests(unittest.TestCase):
    def exercise(self, descriptor_count, *, wrong_identity=False, capability_version=1):
        token = 'a' * 64
        run_id = 'b' * 32
        tokens = {'frontend': 'b' * 64, 'setup': 'c' * 64, 'api': token, 'worker': 'd' * 64}
        record = {'protocol': 2, 'repo': str(control.REPO), 'run_id': run_id,
                  'token_hashes': {purpose: hashlib.sha256(value.encode()).hexdigest()
                                   for purpose, value in tokens.items()}}
        client_socket, server_socket = socket.socketpair()
        source, source_peer = socket.socketpair()
        source_identity = {'inode': os.fstat(source.fileno()).st_ino}
        grant = {'protocol': control.PROTOCOL, 'run_id': run_id, 'repo': str(control.REPO),
                 'active': True, 'authorized_action': 'claim-api', 'purpose': 'api',
                 # Deliberately only a protocol-shaped fake capability: transport
                 # tests do not prove actual owner binding or private DTO guards.
                 'capability': {'protocol': capability_version, 'run_id': run_id, 'purpose': 'api', 'active': True},
                 'api_listener': {'inode': -1} if wrong_identity else source_identity}
        server_errors = []
        inspected = []

        def server():
            try:
                with server_socket:
                    server_socket.recv(4096)
                    descriptors = array.array('i', [source.fileno()] * descriptor_count)
                    ancillary = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, descriptors)] if descriptors else []
                    server_socket.sendmsg([json.dumps(grant).encode()], ancillary)
            except BaseException as exc:
                server_errors.append(exc)

        thread = threading.Thread(target=server)
        thread.start()
        real_socket = socket.socket
        real_close = os.close
        closed = []

        def make_socket(*args, **kwargs):
            if args == (socket.AF_UNIX, socket.SOCK_STREAM) and not kwargs:
                return ConnectedClient(client_socket)
            return real_socket(*args, **kwargs)

        def close_fd(fd):
            closed.append(fd)
            real_close(fd)

        def inspect_identity(sock):
            inspected.append(sock.fileno())
            return {'inode': os.fstat(sock.fileno()).st_ino}

        try:
            with patch.dict(os.environ, {'E2E_BACKEND_TOKEN': token, 'E2E_BACKEND_PURPOSE': 'api'}, clear=True), \
                 patch.object(control, '_read_record', return_value=record), \
                 patch.object(control, 'validate_owned_paths'), \
                 patch.object(control, '_api_listener_identity', side_effect=inspect_identity), \
                 patch.object(control.socket, 'socket', side_effect=make_socket), \
                 patch.object(control.os, 'close', side_effect=close_fd):
                if type(capability_version) is not int:
                    with self.assertRaisesRegex(RuntimeError, 'private capability does not match'):
                        control.claim_api_listener()
                    self.assertEqual(len(closed), descriptor_count)
                    for fd in closed:
                        with self.assertRaises(OSError):
                            os.fstat(fd)
                elif wrong_identity:
                    with self.assertRaisesRegex(RuntimeError, 'differs from supervisor custody'):
                        control.claim_api_listener()
                    self.assertEqual(len(inspected), 1)
                    with self.assertRaises(OSError):
                        os.fstat(inspected[0])
                elif descriptor_count == 1:
                    result, adopted = control.claim_api_listener()
                    try:
                        self.assertEqual(result, grant)
                        self.assertEqual(os.fstat(adopted.fileno()).st_ino, source_identity['inode'])
                        self.assertFalse(os.get_inheritable(adopted.fileno()))
                    finally:
                        adopted.close()
                    self.assertGreaterEqual(source.fileno(), 0)  # owning copy survives adopted close
                else:
                    message = 'truncated listener' if descriptor_count > 4 else 'exactly one listener'
                    with self.assertRaisesRegex(RuntimeError, message):
                        control.claim_api_listener()
                    if descriptor_count <= 4:
                        self.assertEqual(len(closed), descriptor_count)
                    else:
                        self.assertGreater(len(closed), 0)
                    for fd in closed:
                        with self.assertRaises(OSError):
                            os.fstat(fd)
        finally:
            thread.join(timeout=2)
            client_socket.close()
            source.close()
            source_peer.close()
        self.assertFalse(thread.is_alive())
        self.assertEqual(server_errors, [])

    def test_public_inspection_transport_rejects_private_or_obsolete_response_fields(self):
        token, run_id = 'a' * 64, 'b' * 32
        hashes = {purpose: 'f' * 64 for purpose in ('frontend', 'setup', 'api', 'worker')}
        hashes['frontend'] = hashlib.sha256(token.encode()).hexdigest()
        record = {'protocol': 2, 'run_id': run_id, 'repo': str(control.REPO), 'token_hashes': hashes}
        public = {'protocol': 2, 'run_id': run_id, 'active': True}
        responses = [public, dict(public, database_sync='STUB_PRIVATE_URL'),
                     dict(public, redis='STUB_PRIVATE_URL'), dict(public, capability={'secret': 'STUB_SECRET'}),
                     dict(public, protocol=1), dict(public, active=1)]
        for response in responses:
            with self.subTest(keys=set(response)):
                client, server = socket.socketpair()
                server.settimeout(2)
                requests = []
                failures = []

                def serve():
                    try:
                        with server:
                            requests.append(json.loads(server.recv(4096)))
                            server.sendall(json.dumps(response).encode())
                    except BaseException as error:
                        failures.append(type(error).__name__)

                worker = threading.Thread(target=serve)
                worker.start()
                try:
                    with patch.dict(os.environ, {'E2E_FRONTEND_TOKEN': token}, clear=True), \
                            patch.object(control, '_read_record', return_value=record), \
                            patch.object(control.socket, 'socket', return_value=ConnectedClient(client)):
                        if response is public:
                            self.assertEqual(control.require_controlled_runtime(), public)
                        else:
                            with self.assertRaises(RuntimeError):
                                control.require_controlled_runtime()
                finally:
                    client.close()
                    worker.join(timeout=3)
                self.assertFalse(worker.is_alive())
                self.assertEqual(failures, [])
                self.assertEqual(len(requests), 1)
                self.assertEqual(set(requests[0]), {'protocol', 'token', 'action'})
                self.assertEqual(requests[0]['protocol'], 2)
                self.assertEqual(requests[0]['action'], 'inspect')

    def test_adopts_the_same_socket_noninheritable(self):
        self.exercise(1)

    def test_missing_or_multiple_descriptors_fail_closed(self):
        for count in (0, 2, 8):
            with self.subTest(descriptor_count=count):
                self.exercise(count)

    def test_bool_or_float_private_version_is_rejected_and_transferred_fd_closed(self):
        for version in (True, 1.0):
            with self.subTest(version_type=type(version).__name__):
                self.exercise(1, capability_version=version)

    def test_mismatched_identity_closes_adopted_descriptor(self):
        self.exercise(1, wrong_identity=True)


if __name__ == '__main__':
    unittest.main()
