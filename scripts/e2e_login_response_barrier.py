"""Private, one-shot response timing control for the owned E2E API only.

This wrapper does not authenticate, create responses, or inspect request bodies.
The fixture reads the private descriptor and publishes a release marker only
once it has observed the held marker.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time


_DESCRIPTOR = 'browser-login-barrier.json'
_HELD = 'login-response-held.json'
_RELEASE = 'login-response-release.json'
_MAX_MARKER_BYTES = 1024
_ERROR = 'E2E_CONTROL: login response barrier failed'


def _fail():
    raise RuntimeError(_ERROR) from None


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


class _LoginResponseBarrier:
    def __init__(self, app, grant, check_live, timeout):
        if (not isinstance(grant, dict) or not callable(check_live)
                or type(grant.get('run_id')) is not str
                or re.fullmatch(r'[0-9a-f]{32}', grant['run_id']) is None
                or type(grant.get('root')) is not str
                or type(grant.get('storage')) is not str
                or isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                or not 0 < timeout <= 10):
            _fail()
        self._app = app
        self._check_live = check_live
        self._scope = {k: v for k, v in grant.items() if k not in ('authorized_action', 'lifecycle_phase')}
        self._run_id = grant['run_id']
        self._root = Path(grant['root'])
        self._storage = Path(grant['storage'])
        self._timeout = float(timeout)
        self._token = secrets.token_hex(32)
        self._used = False
        if (not self._root.is_absolute() or str(self._root) != grant['root']
                or self._root.resolve() != self._root
                or self._root.name != 'math-agent-e2e-' + self._run_id
                or self._storage != self._root / 'storage'
                or str(self._storage) != grant['storage']):
            _fail()
        self._live()
        self._directories()
        self._write(_DESCRIPTOR, {'protocol': 1, 'run_id': self._run_id, 'token': self._token})

    def _live(self):
        current = self._check_live()
        if (not isinstance(current, dict)
                or {k: v for k, v in current.items() if k not in ('authorized_action', 'lifecycle_phase')} != self._scope):
            _fail()

    def _directories(self):
        try:
            for path in (self._root, self._storage):
                info = path.lstat()
                if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                        or stat.S_IMODE(info.st_mode) != 0o700 or path.resolve() != path):
                    _fail()
        except OSError:
            _fail()

    def _write(self, name, value, *, publish=False):
        self._directories()
        encoded = json.dumps(value, separators=(',', ':'), ensure_ascii=True).encode('ascii')
        target = self._storage / name
        pending = self._storage / 'login-response-held.pending' if publish else target
        try:
            if publish and os.path.lexists(target):
                _fail()
            fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
                    _fail()
                view = memoryview(encoded)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        _fail()
                    view = view[written:]
                os.fsync(fd)
            finally:
                os.close(fd)
            if publish:
                self._directories()
                if os.path.lexists(target):
                    _fail()
                os.rename(pending, target)
        except OSError:
            _fail()

    def _release_present(self):
        self._directories()
        try:
            fd = os.open(self._storage / _RELEASE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return False
        except OSError:
            _fail()
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_size > _MAX_MARKER_BYTES):
                _fail()
            data = b''
            while len(data) <= _MAX_MARKER_BYTES:
                chunk = os.read(fd, _MAX_MARKER_BYTES + 1 - len(data))
                if not chunk:
                    break
                data += chunk
            if len(data) > _MAX_MARKER_BYTES or len(data) != info.st_size:
                _fail()
            try:
                value = json.loads(data.decode('utf-8'), object_pairs_hook=_strict_object)
            except (UnicodeDecodeError, ValueError, RecursionError):
                _fail()
            if (not isinstance(value, dict) or set(value) != {'protocol', 'run_id', 'token', 'phase'}
                    or type(value['protocol']) is not int or value['protocol'] != 1
                    or value['run_id'] != self._run_id or value['phase'] != 'release'
                    or type(value['token']) is not str
                    or re.fullmatch(r'[0-9a-f]{64}', value['token']) is None
                    or not hmac.compare_digest(value['token'], self._token)):
                _fail()
            return True
        except OSError:
            _fail()
        finally:
            os.close(fd)

    async def __call__(self, scope, receive, send):
        if (scope.get('type') != 'http' or scope.get('method') != 'POST'
                or scope.get('path') != '/api/v1/auth/login'):
            await self._app(scope, receive, send)
            return
        headers = [value for name, value in scope.get('headers', [])
                   if name.lower() == b'x-e2e-hold-login-response']
        if not headers:
            await self._app(scope, receive, send)
            return
        if (len(headers) != 1 or not isinstance(headers[0], bytes)
                or not hmac.compare_digest(headers[0], self._token.encode('ascii')) or self._used):
            _fail()
        self._used = True
        started = False

        async def hold_send(message):
            nonlocal started
            if message.get('type') == 'http.response.start':
                if started:
                    _fail()
                started = True
                has_cookie = any(name.lower() == b'set-cookie'
                                 and value.split(b';', 1)[0].strip().startswith(b'math_session=')
                                 for name, value in message.get('headers', []))
                if message.get('status') != 200 or not has_cookie:
                    await send(message)
                    return
                self._live()
                if self._release_present():
                    _fail()
                self._write(_HELD, {'protocol': 1, 'run_id': self._run_id,
                                    'token': self._token, 'phase': 'held'}, publish=True)
                deadline = time.monotonic() + self._timeout
                while True:
                    self._live()
                    if time.monotonic() >= deadline:
                        _fail()
                    if self._release_present():
                        self._live()
                        if time.monotonic() >= deadline:
                            _fail()
                        break
                    await asyncio.sleep(min(0.05, max(0, deadline - time.monotonic())))
            await send(message)

        await self._app(scope, receive, hold_send)


def wrap_login_response_barrier(app, grant, check_live, *, timeout=10.0):
    """Wrap an owned API app; timeout is injectable only for offline checks."""
    return _LoginResponseBarrier(app, grant, check_live, timeout)
