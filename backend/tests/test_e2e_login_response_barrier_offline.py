"""ASGI timing and private-file contracts only; no auth/DB/browser/owner proof."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))


class LoginResponseBarrierOfflineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.parent = Path(tempfile.mkdtemp(prefix='mathagent-login-barrier-')).resolve()
        self.addCleanup(self.cleanup)
        for name in ('connect', 'connect_ex', 'bind'):
            patcher = patch.object(socket.socket, name, side_effect=AssertionError('IP network forbidden'))
            patcher.start()
            self.addCleanup(patcher.stop)

    def cleanup(self):
        if (self.parent.resolve() != self.parent or not self.parent.name.startswith('mathagent-login-barrier-')
                or self.parent.parent != Path(tempfile.gettempdir()).resolve()):
            raise AssertionError('Refuse unsafe temporary cleanup')
        shutil.rmtree(self.parent)

    def make(self, *, timeout=0.5, status=200, session=True):
        from e2e_login_response_barrier import wrap_login_response_barrier
        run_id = uuid.uuid4().hex
        root = self.parent / ('math-agent-e2e-' + run_id)
        root.mkdir(mode=0o700)
        storage = root / 'storage'
        storage.mkdir(mode=0o700)
        grant = {'run_id': run_id, 'root': str(root), 'storage': str(storage), 'purpose': 'api'}
        live = {'active': True}

        def check():
            if not live['active']:
                raise RuntimeError('REVOKED_FIXTURE_ONLY')
            return grant

        start = {'type': 'http.response.start', 'status': status,
                 'headers': [(b'content-type', b'application/json')]}
        if session:
            start['headers'].append((b'set-cookie', b'math_session=PUBLIC_UNIT_VALUE; HttpOnly; Path=/api/v1'))
        body = {'type': 'http.response.body', 'body': b'{"unit":true}'}

        async def app(scope, receive, send):
            await send(start)
            await send(body)

        wrapped = wrap_login_response_barrier(app, grant, check, timeout=timeout)
        proof = json.loads((storage / 'browser-login-barrier.json').read_text())
        return wrapped, grant, proof, live, start, body

    @staticmethod
    def scope(proof=None, *, headers=None, path='/api/v1/auth/login', method='POST'):
        if headers is None:
            headers = [] if proof is None else [(b'x-e2e-hold-login-response', proof['token'].encode())]
        return {'type': 'http', 'path': path, 'method': method, 'headers': headers}

    @staticmethod
    async def receive():
        raise AssertionError('Timing layer must not read credentials or request body')

    @staticmethod
    def release(grant, proof, **changes):
        storage = Path(grant['storage'])
        temporary = storage / 'login-response-release.pending'
        target = storage / 'login-response-release.json'
        if temporary.resolve() != temporary or target.resolve() != target or target.exists():
            raise AssertionError('Unexpected marker target')
        payload = dict(proof, phase='release')
        payload.update(changes)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as output:
            output.write(json.dumps(payload).encode())
            output.flush()
            os.fsync(output.fileno())
        os.rename(temporary, target)

    async def invoke(self, app, scope, sent):
        async def send(message):
            sent.append(message)
        await app(scope, self.receive, send)

    async def held(self, grant, task):
        path = Path(grant['storage']) / 'login-response-held.json'
        for _ in range(100):
            if path.exists():
                return json.loads(path.read_text())
            if task.done():
                await task
                raise AssertionError('Response was not held')
            await asyncio.sleep(0.002)
        raise AssertionError('Held marker was not published')

    async def test_ordinary_requests_forward_original_asgi_objects(self):
        for path, method in (('/api/v1/auth/login', 'POST'), ('/api/v1/auth/me', 'GET')):
            with self.subTest(path=path):
                app, grant, _, _, start, body = self.make()
                sent = []
                await self.invoke(app, self.scope(path=path, method=method), sent)
                self.assertIs(sent[0], start)
                self.assertIs(sent[1], body)
                self.assertFalse((Path(grant['storage']) / 'login-response-held.json').exists())

    async def test_real_start_is_withheld_until_release_then_same_objects_are_forwarded(self):
        app, grant, proof, _, start, body = self.make()
        sent = []
        task = asyncio.create_task(self.invoke(app, self.scope(proof), sent))
        try:
            held = await self.held(grant, task)
            self.assertEqual(held, dict(proof, phase='held'))
            self.assertEqual(sent, [])
            self.assertEqual((Path(grant['storage']) / 'browser-login-barrier.json').stat().st_mode & 0o777, 0o600)
            self.release(grant, proof)
            await asyncio.wait_for(task, 1)
            self.assertIs(sent[0], start)
            self.assertIs(sent[1], body)
            self.assertNotIn('PUBLIC_UNIT_VALUE', json.dumps(held))
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_non_success_or_missing_session_is_not_fabricated_or_held(self):
        for status, session in ((401, False), (200, False), (409, True)):
            with self.subTest(status=status, session=session):
                app, grant, proof, _, start, body = self.make(status=status, session=session)
                sent = []
                await asyncio.wait_for(self.invoke(app, self.scope(proof), sent), 1)
                self.assertIs(sent[0], start)
                self.assertIs(sent[1], body)
                self.assertFalse((Path(grant['storage']) / 'login-response-held.json').exists())

    async def test_invalid_or_duplicate_header_cannot_be_mistaken_for_a_held_response(self):
        for kind in ('wrong', 'duplicate'):
            with self.subTest(kind=kind):
                app, _, proof, _, _, _ = self.make()
                headers = [(b'x-e2e-hold-login-response', b'INVALID_UNIT_VALUE')]
                if kind == 'duplicate':
                    headers = [(b'x-e2e-hold-login-response', proof['token'].encode())] * 2
                sent = []
                with self.assertRaises(RuntimeError):
                    await self.invoke(app, self.scope(headers=headers), sent)
                self.assertEqual(sent, [])

    async def test_timeout_or_cancellation_never_releases_headers(self):
        for mode in ('timeout', 'cancel'):
            with self.subTest(mode=mode):
                app, grant, proof, _, _, _ = self.make(timeout=0.05)
                sent = []
                task = asyncio.create_task(self.invoke(app, self.scope(proof), sent))
                await self.held(grant, task)
                if mode == 'cancel':
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                else:
                    with self.assertRaises((RuntimeError, TimeoutError)):
                        await asyncio.wait_for(task, 0.5)
                self.assertEqual(sent, [])

    async def test_revocation_and_malformed_release_fail_closed(self):
        for mode in ('revoked', 'wrong-token', 'wrong-run', 'mode', 'symlink'):
            with self.subTest(mode=mode):
                app, grant, proof, live, _, _ = self.make()
                sent = []
                task = asyncio.create_task(self.invoke(app, self.scope(proof), sent))
                try:
                    await self.held(grant, task)
                    if mode == 'revoked':
                        live['active'] = False
                        self.release(grant, proof)
                    elif mode == 'wrong-token':
                        self.release(grant, proof, token='0' * 64)
                    elif mode == 'wrong-run':
                        self.release(grant, proof, run_id='0' * 32)
                    elif mode == 'mode':
                        self.release(grant, proof)
                        (Path(grant['storage']) / 'login-response-release.json').chmod(0o644)
                    else:
                        target = Path(grant['storage']) / 'outside-release.json'
                        target.write_text(json.dumps(dict(proof, phase='release')))
                        target.chmod(0o600)
                        (target.parent / 'login-response-release.json').symlink_to(target)
                    with self.assertRaises(RuntimeError):
                        await asyncio.wait_for(task, 1)
                    self.assertEqual(sent, [])
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

    async def test_only_one_matching_request_can_consume_the_proof(self):
        app, grant, proof, _, _, _ = self.make()
        sent = []
        first = asyncio.create_task(self.invoke(app, self.scope(proof), sent))
        try:
            await self.held(grant, first)
            second_sent = []
            with self.assertRaises(RuntimeError):
                await self.invoke(app, self.scope(proof), second_sent)
            self.assertEqual(second_sent, [])
            self.release(grant, proof)
            await asyncio.wait_for(first, 1)
        finally:
            if not first.done():
                first.cancel()
                await asyncio.gather(first, return_exceptions=True)


if __name__ == '__main__':
    unittest.main()
