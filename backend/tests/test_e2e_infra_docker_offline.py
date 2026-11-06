"""Synthetic Engine observations only: no Docker/NAT/entrypoint verification.

Every socket construction is forbidden. Digests are fixture hashes, not image pins.
"""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import e2e_infra as infra  # noqa: E402
import e2e_infra_docker as docker  # noqa: E402


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def intent():
    platform = infra.Platform.LINUX_ARM64
    return infra.ResourceIntent(
        1, digest('run')[:32], digest('nonce'), platform,
        infra.ImagePin('docker.io/pgvector/pgvector@sha256:' + digest('pg'), platform),
        infra.ImagePin('docker.io/library/redis@sha256:' + digest('redis'), platform),
        'e2e_user', 'questionbank_e2e', 15,
    )


class MemoryJournal:
    def __init__(self):
        self.entries = []
        self.fail_event = None

    def append(self, entry):
        if entry['event'] == self.fail_event:
            raise OSError('injected journal failure')
        self.entries.append(deepcopy(entry))


class FakeEngine:
    def __init__(self, value):
        self.intent = value
        self.calls = []
        self.daemon = digest('daemon')
        self.network = None
        self.containers = {}
        self.executions = {}
        self.fault = lambda method, path, body: None
        self.sessions = []
        self.active_sessions = 0

    @contextmanager
    def session(self):
        owner = self
        recorded = []
        self.sessions.append(recorded)

        class Session:
            closed = False

            def request(self, method, path, body=None, *, terminal=False):
                if self.closed:
                    raise AssertionError('session reused after terminal request')
                recorded.append((method, path, terminal))
                if terminal:
                    self.closed = True
                return owner.request(method, path, body)

        channel = Session()
        self.active_sessions += 1
        try:
            yield channel
        finally:
            channel.closed = True
            self.active_sessions -= 1

    def request(self, method, path, body=None):
        if method != 'GET':
            assert self.active_sessions == 1, 'mutation bypassed verified session'
        self.calls.append((method, path, deepcopy(body)))
        injected = self.fault(method, path, body)
        if injected is not None:
            return injected
        reply = docker.EngineResponse
        if path == '/info':
            return reply(200, {'ID': self.daemon, 'OSType': 'linux'})
        if path.startswith('/images/'):
            reference = unquote(path[len('/images/'):-len('/json')])
            return reply(200, {'Id': 'sha256:' + digest(reference), 'RepoDigests': [reference],
                               'Os': 'linux', 'Architecture': 'arm64'})
        if method == 'POST' and path == '/networks/create':
            self.network = dict(deepcopy(body), Id=digest('network'), Scope='local', Containers={})
            return reply(201, {'Id': self.network['Id']})
        if path.startswith('/networks/'):
            if method == 'DELETE':
                self.network = None
                return reply(204, b'')
            return reply(200, deepcopy(self.network)) if self.network else reply(404, {})
        if method == 'POST' and path.startswith('/containers/create?'):
            role = body['Labels']['io.math-agent.e2e.role']
            identifier = digest(role + '-container')
            port, address, published = ('5432/tcp', '172.19.0.2', '15432') if role == 'postgres' else ('6379/tcp', '172.19.0.3', '16379')
            self.containers[identifier] = {
                'Id': identifier, 'Image': body['Image'], 'Config': deepcopy(body),
                'HostConfig': deepcopy(body['HostConfig']), 'State': {'Running': False}, 'Mounts': [],
                'NetworkSettings': {'Networks': {'owned': {'NetworkID': self.network['Id'], 'IPAddress': address}},
                                    'Ports': {port: [{'HostIp': '127.0.0.1', 'HostPort': published}]}},
            }
            return reply(201, {'Id': identifier})
        if path.startswith('/containers/'):
            identifier = path.split('/')[2].split('?')[0]
            data = self.containers.get(identifier)
            if data is None:
                return reply(404, {})
            if method == 'DELETE':
                del self.containers[identifier]
                self.network['Containers'].pop(identifier, None)
                return reply(204, b'')
            if path.endswith('/start'):
                data['State']['Running'] = True
                self.network['Containers'][identifier] = {}
                return reply(204, b'')
            if path.endswith('/exec'):
                execution = digest('exec-' + str(len(self.executions)))
                self.executions[execution] = (identifier, deepcopy(body))
                return reply(201, {'Id': execution})
            return reply(200, deepcopy(data))
        if path.startswith('/exec/'):
            execution = path.split('/')[2]
            identifier, command = self.executions[execution]
            if path.endswith('/json'):
                return reply(200, {'ID': execution, 'ContainerID': identifier, 'Running': False, 'ExitCode': 0})
            if command['Cmd'][0] == 'psql':
                output = json.dumps({'address': '172.19.0.2', 'port': 5432, 'database': 'questionbank_e2e',
                                     'user': 'e2e_user', 'nonce': self.intent.ownership_nonce,
                                     'version': '160001', 'vector': '0.8.0', 'pg_trgm': True}).encode()
            elif command['Cmd'][-2:] == ['INFO', 'server']:
                output = ('redis_version:7.4.0\r\nrun_id:' + digest('redis-run')[:40] + '\r\n').encode()
            else:
                output = b'id=1 db=15\n'
            return reply(200, b'\x01\x00\x00\x00' + struct.pack('>I', len(output)) + output)
        raise AssertionError('Unexpected fake Engine route: ' + method + ' ' + path)


class DockerAdapterOfflineTests(unittest.TestCase):
    def setUp(self):
        self.no_network = patch('socket.socket', side_effect=AssertionError('network forbidden'))
        self.no_network.start()
        self.addCleanup(self.no_network.stop)
        self.value = intent()
        self.engine = FakeEngine(self.value)
        self.journal = MemoryJournal()
        self.adapter = docker.DockerInfraAdapter(self.engine, self.journal, sleep=lambda _: None)

    def deletes(self):
        return [path for method, path, _ in self.engine.calls if method == 'DELETE']

    def test_create_and_exact_cleanup_preserve_nat_distinction_and_redact_secrets(self):
        owned = self.adapter.create(self.value)
        self.assertEqual(owned.record.state, infra.ResourceState.VERIFIED)
        self.assertEqual(owned.record.postgres.client.host, '127.0.0.1')
        self.assertEqual(owned.record.postgres.server.address, '172.19.0.2')
        self.assertNotEqual(owned.credentials.postgres_password, owned.credentials.redis_password)
        pg_commands = [command['Cmd'] for _, command in self.engine.executions.values() if command['Cmd'][0] == 'psql']
        self.assertTrue(any('host(inet_server_addr())' in ' '.join(command) for command in pg_commands))
        for secret in (owned.credentials.postgres_password, owned.credentials.redis_password):
            self.assertNotIn(secret, repr(owned))
            self.assertNotIn(secret, repr(owned.credentials))
            self.assertNotIn(secret, json.dumps(self.journal.entries))
        self.assertEqual(self.adapter.cleanup().state, infra.ResourceState.REMOVED)
        self.assertEqual(self.deletes(), [
            '/containers/' + digest('redis-container') + '?force=1&v=0',
            '/containers/' + digest('postgres-container') + '?force=1&v=0',
            '/networks/' + digest('network'),
        ])
        with self.assertRaises(docker.InfraError):
            self.adapter.cleanup()

    def test_every_mutation_including_exec_start_uses_verified_terminal_session(self):
        self.adapter.create(self.value)
        self.adapter.cleanup()
        self.assertTrue(self.engine.sessions)
        for calls in self.engine.sessions:
            self.assertEqual(calls[0], ('GET', '/info', False))
            self.assertEqual(len(calls), 2)
            self.assertIn(calls[1][0], ('POST', 'DELETE'))
            self.assertTrue(calls[1][2])
        self.assertTrue(any('/exec/' in calls[-1][1] and calls[-1][1].endswith('/start')
                            for calls in self.engine.sessions))

    def test_missing_session_capability_never_falls_back_to_plain_request(self):
        self.engine.session = None
        with self.assertRaises(docker.InfraError):
            self.adapter.create(self.value)
        self.assertFalse(any(method != 'GET' for method, _, _ in self.engine.calls))
        self.assertEqual(self.adapter.record.state, infra.ResourceState.UNKNOWN)

    def test_unavailable_image_refuses_all_mutations(self):
        self.engine.fault = lambda m, p, b: docker.EngineResponse(404, {}) if p.startswith('/images/') else None
        with self.assertRaises(docker.InfraError):
            self.adapter.create(self.value)
        self.assertFalse(any(m != 'GET' for m, _, _ in self.engine.calls))
        self.assertEqual(self.adapter.record.state, infra.ResourceState.UNKNOWN)

    def test_wrong_platform_refuses_all_mutations(self):
        def fault(method, path, body):
            if path.startswith('/images/'):
                reference = unquote(path[len('/images/'):-len('/json')])
                return docker.EngineResponse(200, {'Id': 'sha256:' + digest('wrong'), 'RepoDigests': [reference],
                                                  'Os': 'linux', 'Architecture': 'amd64'})
        self.engine.fault = fault
        with self.assertRaises(docker.InfraError):
            self.adapter.create(self.value)
        self.assertFalse(any(m != 'GET' for m, _, _ in self.engine.calls))

    def test_journal_failure_before_mutation_prevents_request(self):
        self.journal.fail_event = 'create-network-pending'
        with self.assertRaises(docker.InfraError):
            self.adapter.create(self.value)
        self.assertFalse(any(m != 'GET' for m, _, _ in self.engine.calls))
        self.assertEqual(self.adapter.record.state, infra.ResourceState.UNKNOWN)

    def test_lost_create_response_retains_unknown_without_discovery_or_delete(self):
        def fault(method, path, body):
            if path == '/networks/create':
                raise OSError('response lost')
        self.engine.fault = fault
        with self.assertRaises(docker.InfraError):
            self.adapter.create(self.value)
        self.assertEqual(self.adapter.record.state, infra.ResourceState.UNKNOWN)
        with self.assertRaises(docker.InfraError):
            self.adapter.cleanup()
        self.assertEqual(self.deletes(), [])
        self.assertEqual(sum(m == 'POST' for m, _, _ in self.engine.calls), 1)

    def test_foreign_endpoint_refuses_cleanup_without_disconnect(self):
        self.adapter.create(self.value)
        self.engine.network['Containers'][digest('foreign')] = {}
        with self.assertRaises(docker.InfraError):
            self.adapter.cleanup()
        self.assertEqual(self.deletes(), [])
        self.assertEqual(self.adapter.record.state, infra.ResourceState.UNKNOWN)
        self.assertFalse(any('/disconnect' in path for _, path, _ in self.engine.calls))

    def test_changed_daemon_refuses_cleanup(self):
        self.adapter.create(self.value)
        self.engine.daemon = digest('other-daemon')
        with self.assertRaises(docker.InfraError):
            self.adapter.cleanup()
        self.assertEqual(self.deletes(), [])

    def test_changed_ownership_label_refuses_cleanup(self):
        self.adapter.create(self.value)
        self.engine.containers[digest('postgres-container')]['Config']['Labels']['io.math-agent.e2e.nonce'] = 'foreign'
        with self.assertRaises(docker.InfraError):
            self.adapter.cleanup()
        self.assertEqual(self.deletes(), [])

    def test_nonloopback_publication_refuses_cleanup(self):
        self.adapter.create(self.value)
        self.engine.containers[digest('redis-container')]['NetworkSettings']['Ports']['6379/tcp'][0]['HostIp'] = '0.0.0.0'
        with self.assertRaises(docker.InfraError):
            self.adapter.cleanup()
        self.assertEqual(self.deletes(), [])

    def test_lost_delete_response_stops_without_retry_or_other_deletions(self):
        self.adapter.create(self.value)
        def fault(method, path, body):
            if method == 'DELETE':
                raise OSError('response lost')
        self.engine.fault = fault
        with self.assertRaises(docker.InfraError):
            self.adapter.cleanup()
        self.assertEqual(len(self.deletes()), 1)
        self.assertEqual(self.adapter.record.state, infra.ResourceState.UNKNOWN)
        with self.assertRaises(docker.InfraError):
            self.adapter.cleanup()
        self.assertEqual(len(self.deletes()), 1)

    def test_exec_frames_reject_truncation_and_ignore_stderr(self):
        for data in [b'x', b'\x01\x00\x00\x00\x00\x00\x00\x02x', b'\x03\x00\x00\x00\x00\x00\x00\x00']:
            with self.subTest(data=data), self.assertRaises(docker.InfraError):
                self.adapter._stdout(data)
        self.assertEqual(self.adapter._stdout(b'\x02\x00\x00\x00\x00\x00\x00\x01x'), b'')

    def test_file_journal_exclusive_private_and_no_reopen(self):
        with tempfile.TemporaryDirectory(prefix='mathagent-adapter-offline-') as directory:
            with docker.FileJournal(directory) as journal:
                journal.append({'fixture': True})
                with self.assertRaises(docker.JournalError):
                    docker.FileJournal(directory)
            self.assertEqual(json.loads((Path(directory) / 'infra.jsonl').read_text()), {'fixture': True})
            with self.assertRaises(docker.JournalError):
                journal.append({'closed': True})


if __name__ == '__main__':
    unittest.main()
