"""Lifecycle/SCM_RIGHTS over anonymous socketpairs and FakeEngine authority.

No real supervisor listener, API, database, Redis, or host port is started. The
lease/path/listener identity I/O is substituted; this is not isolation proof.
"""
import array
import json
import os
from pathlib import Path
import socket
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import e2e_capability as capability  # noqa: E402
import e2e_control as control  # noqa: E402
import e2e_infra_docker as docker  # noqa: E402
from tests.test_e2e_infra_docker_offline import FakeEngine, MemoryJournal, intent  # noqa: E402


class SupervisorOfflineTests(unittest.TestCase):
    def test_setup_and_api_claim_are_ordered_single_use_and_custody_loss_revokes(self):
        listener, peer = socket.socketpair()
        identity = {'inode': os.fstat(listener.fileno()).st_ino}
        adapter = docker.DockerInfraAdapter(FakeEngine(intent()), MemoryJournal(), sleep=lambda _: None)
        owned = adapter.create(intent())
        authority = capability.LiveInfraAuthority(adapter, owned)
        tokens = control._new_tokens()
        record = {'protocol': 2, 'run_id': owned.record.intent.run_id, 'repo': str(control.REPO),
                  'token_hashes': control._token_hashes(tokens)}
        context = {'repo': str(control.REPO), 'root': '/not-used/root', 'storage': '/not-used/root/storage',
                   'queue': 'offline-fixture', 'auth_bypass': '0', 'metadata': False,
                   'fake_url': 'http://127.0.0.1:28600/v1', 'fake_port': 28600,
                   'fake_cases': 'plain_with_source_tag', 'python': '/not-used/python', 'node': '/not-used/node'}
        supervisor = None

        def exchange(purpose, action, *, request_token=None, **kwargs):
            client, connection = socket.socketpair()
            supervisor.server = Mock()
            supervisor.server.accept.side_effect = [(connection, None), OSError('end')]
            worker = threading.Thread(target=supervisor._serve)
            worker.start()
            data = bytearray()
            descriptors = []
            try:
                client.settimeout(2)
                token = tokens[purpose] if request_token is None else request_token
                client.sendall((json.dumps({'protocol': 2, 'token': token, 'action': action, **kwargs}) + '\n').encode())
                while True:
                    block, anc, _, _ = client.recvmsg(8192, socket.CMSG_SPACE(16))
                    for level, kind, raw in anc:
                        if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                            received = array.array('i')
                            received.frombytes(raw[:len(raw) - len(raw) % received.itemsize])
                            descriptors.extend(received)
                    if not block:
                        break
                    data.extend(block)
                return (json.loads(data) if data else None), descriptors
            except BaseException:
                for fd in descriptors:
                    os.close(fd)
                raise
            finally:
                client.close()
                worker.join(timeout=2)
                self.assertFalse(worker.is_alive())

        try:
            with patch.object(control, '_api_listener_identity', return_value=identity), \
                    patch.object(control, '_read_record', return_value=record), \
                    patch.object(control, 'validate_owned_paths'):
                with patch.object(control.socket, 'socket', return_value=Mock()):
                    supervisor = control._Supervisor(context, tokens, listener, authority=authority)
                unauthorized, fds = exchange('setup', 'claim-setup', request_token='wrong')
                self.assertIsNone(unauthorized)
                self.assertEqual(fds, [])
                self.assertEqual(supervisor.phase, 'allocated')
                refused, fds = exchange('frontend', 'claim-setup')
                self.assertIsNone(refused)
                self.assertEqual(fds, [])
                response, fds = exchange('api', 'claim-api')
                self.assertIsNone(response)
                self.assertEqual(fds, [])
                setup, fds = exchange('setup', 'claim-setup')
                self.assertEqual(fds, [])
                self.assertEqual(setup['lifecycle_phase'], 'setting-up')
                duplicate, fds = exchange('setup', 'claim-setup')
                self.assertIsNone(duplicate)
                self.assertEqual(fds, [])
                wrong, fds = exchange('setup', 'finish-setup', ticket='incorrect')
                self.assertIsNone(wrong)
                self.assertEqual(fds, [])
                ready, fds = exchange('setup', 'finish-setup', ticket=setup['setup_ticket'])
                self.assertEqual(fds, [])
                self.assertEqual(ready['lifecycle_phase'], 'ready')
                public, fds = exchange('frontend', 'inspect')
                self.assertEqual(set(public), {'protocol', 'run_id', 'active'})
                self.assertEqual(fds, [])
                claimed, fds = exchange('api', 'claim-api')
                try:
                    self.assertEqual(claimed['authorized_action'], 'claim-api')
                    self.assertEqual(claimed['capability']['purpose'], 'api')
                    self.assertEqual(len(fds), 1)
                    self.assertEqual(os.fstat(fds[0]).st_ino, os.fstat(listener.fileno()).st_ino)
                finally:
                    for fd in fds:
                        os.close(fd)
                duplicate, fds = exchange('api', 'claim-api')
                self.assertIsNone(duplicate)
                self.assertEqual(fds, [])
                with patch.object(control, '_api_listener_identity', return_value={'inode': -1}):
                    lost, fds = exchange('api', 'check-backend')
                self.assertIsNone(lost)
                self.assertEqual(fds, [])
                inactive, fds = exchange('frontend', 'inspect')
                self.assertFalse(inactive['active'])
                self.assertEqual(set(inactive), {'protocol', 'run_id', 'active'})
                self.assertEqual(fds, [])
        finally:
            if supervisor is not None:
                supervisor.close()
            listener.close()
            peer.close()


if __name__ == '__main__':
    unittest.main()
