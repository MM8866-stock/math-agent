"""Real http.client parsing on in-memory socket wires, never a Docker connection.

Checks connection custody and HTTP framing only. It cannot prove Unix daemon
identity, Docker exec completion, or runtime compatibility.
"""
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import e2e_infra_docker as docker  # noqa: E402


def response(body=b'{}', *, close=False, length=None, content_type='application/json', status=200):
    length = len(body) if length is None else length
    headers = [f'HTTP/1.1 {status} OK', f'Content-Type: {content_type}', f'Content-Length: {length}']
    if close:
        headers.append('Connection: close')
    return ('\r\n'.join(headers) + '\r\n\r\n').encode() + body


class WireSocket:
    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []
        self.connects = []
        self.closed = False

    def fileno(self):
        return -1 if self.closed else 1234

    def settimeout(self, value):
        self.timeout = value

    def connect(self, path):
        if self.closed:
            raise OSError('closed fake wire')
        self.connects.append(path)

    def sendall(self, data):
        if self.closed:
            raise OSError('closed fake wire')
        self.sent.append(bytes(data))

    def makefile(self, mode, *args):
        if self.closed or not self.replies:
            raise OSError('no reply on fake wire')
        return io.BytesIO(self.replies.pop(0))

    def close(self):
        self.closed = True


class DockerTransportOfflineTests(unittest.TestCase):
    def channel(self, replies):
        wire = WireSocket(replies)
        socket_patch = patch('socket.socket', return_value=wire)
        constructor = socket_patch.start()
        self.addCleanup(socket_patch.stop)
        return docker.UnixDockerEngine('/not-a-real-docker.sock'), wire, constructor

    def test_verified_exchange_and_terminal_close_use_one_connection(self):
        engine, wire, constructor = self.channel([response(), response(b'{"Id":"created"}', close=True, status=201)])
        with engine.session() as session:
            self.assertEqual(session.request('GET', '/info').body, {})
            result = session.request('POST', '/networks/create', {'Name': 'fixture'}, terminal=True)
            self.assertEqual(result.status, 201)
            self.assertEqual(result.body, {'Id': 'created'})
            with self.assertRaises(docker.InfraError):
                session.request('GET', '/info')
        self.assertEqual(constructor.call_count, 1)
        self.assertEqual(wire.connects, ['/not-a-real-docker.sock'])
        self.assertTrue(wire.closed)
        self.assertEqual(sum(b'POST /v1.47/networks/create' in data for data in wire.sent), 1)

    def test_info_close_refuses_mutation_without_reconnect(self):
        engine, wire, constructor = self.channel([response(close=True)])
        with engine.session() as session:
            with self.assertRaises(docker.InfraError):
                session.request('GET', '/info')
            with self.assertRaises(docker.InfraError):
                session.request('POST', '/networks/create', {}, terminal=True)
        self.assertEqual(constructor.call_count, 1)
        self.assertFalse(any(b'POST ' in data for data in wire.sent))

    def test_terminal_keepalive_also_seals_session(self):
        engine, wire, constructor = self.channel([response(), response(status=204, body=b'')])
        with engine.session() as session:
            session.request('GET', '/info')
            self.assertEqual(session.request('DELETE', '/networks/fixture', terminal=True).status, 204)
            with self.assertRaises(docker.InfraError):
                session.request('GET', '/info')
        self.assertEqual(constructor.call_count, 1)
        self.assertTrue(wire.closed)

    def test_short_content_length_is_not_accepted_even_if_json_is_valid(self):
        engine, _, constructor = self.channel([response(), response(b'{}', length=20, close=True)])
        with engine.session() as session:
            session.request('GET', '/info')
            with self.assertRaises(docker.InfraError):
                session.request('POST', '/networks/create', {}, terminal=True)
        self.assertEqual(constructor.call_count, 1)

    def test_early_disconnect_does_not_open_another_socket(self):
        engine, wire, constructor = self.channel([response()])
        with engine.session() as session:
            session.request('GET', '/info')
            wire.close()
            with self.assertRaises(docker.InfraError):
                session.request('POST', '/networks/create', {}, terminal=True)
        self.assertEqual(constructor.call_count, 1)
        self.assertFalse(any(b'POST ' in data for data in wire.sent))

    def test_close_delimited_terminal_raw_stream_is_only_transport_success(self):
        raw = b'HTTP/1.1 200 OK\r\nContent-Type: application/vnd.docker.raw-stream\r\nConnection: close\r\n\r\nwire-data'
        engine, _, constructor = self.channel([response(), raw])
        with engine.session() as session:
            session.request('GET', '/info')
            result = session.request('POST', '/exec/fixture/start', {}, terminal=True)
            self.assertEqual(result.body, b'wire-data')
        self.assertEqual(constructor.call_count, 1)

    def test_incomplete_chunked_terminal_response_is_rejected(self):
        raw = b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Type: application/json\r\n\r\n2\r\n{}\r\n'
        engine, _, constructor = self.channel([response(), raw])
        with engine.session() as session:
            session.request('GET', '/info')
            with self.assertRaises(docker.InfraError):
                session.request('POST', '/networks/create', {}, terminal=True)
        self.assertEqual(constructor.call_count, 1)

    def test_invalid_json_closes_session_and_blocks_subsequent_mutation(self):
        engine, wire, constructor = self.channel([response(b'{')])
        with engine.session() as session:
            with self.assertRaises(docker.InfraError):
                session.request('GET', '/info')
            with self.assertRaises(docker.InfraError):
                session.request('POST', '/networks/create', {}, terminal=True)
        self.assertEqual(constructor.call_count, 1)
        self.assertFalse(any(b'POST ' in data for data in wire.sent))


if __name__ == '__main__':
    unittest.main()
