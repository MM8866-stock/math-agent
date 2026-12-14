"""Real owned DB/Redis + in-process ASGI acceptance, NOT real-browser tests.

The caller supplies a guarded factory and sealed configuration. No configuration
is discovered or infrastructure created here. httpx does not enforce browser
SameSite/HttpOnly/IndexedDB behavior or exercise Next/Uvicorn's network boundary.
"""
import asyncio
import hashlib
import secrets
import uuid
from unittest.mock import patch

import httpx
from fastapi import Depends
from redis.asyncio import Redis


async def run_http_scenarios(factory) -> list[str]:
    from app.api import browser_auth
    from app.api import dependencies
    from app.auth import login_limits, store
    from app.auth.identity import UserRole
    from app.config import settings
    from app.main import app

    completed = []
    username = 'http_' + secrets.token_hex(6)
    password = secrets.token_urlsafe(24)
    async with factory.begin() as session:
        assert await store.create_user(session, username, 'Owned HTTP', UserRole.admin, password)

    async def admin_route(identity=Depends(dependencies.require_admin)):
        return {'role': identity.role.value}

    # Test-only route: exercises the real role dependency, not domain-object ACLs.
    route = '/api/v1/owned-acceptance/admin'
    app.add_api_route(route, admin_route, methods=['GET', 'POST'])
    origin = settings.BROWSER_AUTH_ORIGIN
    transport = httpx.ASGITransport(app=app, client=('127.0.0.1', 38123))
    headers = {'Origin': origin, 'X-CSRF-Request': '1',
               'X-Browser-Installation': secrets.token_urlsafe(32)}
    async with asyncio.timeout(45):
        with patch.object(browser_auth, 'AsyncSessionLocal', factory), patch.object(dependencies, 'AsyncSessionLocal', factory):
            async with httpx.AsyncClient(transport=transport, base_url=origin, headers=headers) as client:
                response = await client.post('/api/v1/auth/bootstrap')
                assert response.status_code == 204
                cookie = response.headers['set-cookie'].lower()
                assert 'math_family=' in cookie and 'max-age=2592000' in cookie and 'httponly' in cookie and 'path=/api/v1' in cookie
                response = await client.get('/api/v1/auth/context')
                assert response.status_code == 200 and response.json() == {'generation': '0'}
                response = await client.post('/api/v1/auth/login', json={
                    'username': username, 'password': 'wrong-owned-password', 'generation': '0'})
                assert response.status_code == 401 and 'set-cookie' not in response.headers
                response = await client.post('/api/v1/auth/login', json={
                    'username': username, 'password': password, 'generation': '0'})
                assert response.status_code == 200 and response.json()['role'] == 'admin'
                cookies = [value.lower() for value in response.headers.get_list('set-cookie')]
                session_set_cookie = next(value for value in cookies if 'math_session=' in value)
                family_set_cookie = next(value for value in cookies if 'math_family=' in value)
                for item in (session_set_cookie, family_set_cookie):
                    assert 'max-age=2592000' in item
                    assert 'httponly' in item and 'samesite=lax' in item and 'path=/api/v1' in item
                assert response.headers['cache-control'] == 'no-store'
                assert (await client.get('/api/v1/auth/me')).status_code == 200
                assert (await client.get(route)).status_code == 200
                completed.append('real password login and database-backed cookie identity; cookie attributes only')

                response = await client.post('/api/v1/auth/login', json={
                    'username': username, 'password': password, 'generation': '0'})
                assert response.status_code == 409 and 'set-cookie' not in response.headers
                assert (await client.get('/api/v1/auth/me')).status_code == 200
                response = await client.get(route, headers={'Authorization': 'Bearer explicit-invalid'})
                assert response.status_code == 401
                completed.append('stale login returns 409; invalid explicit Bearer cannot fall back to valid cookie')

                response = await client.post(route, headers={'X-CSRF-Request': '0'})
                assert response.status_code == 403
                response = await client.post(route, headers={'Origin': 'https://outside.example'})
                assert response.status_code == 403
                assert (await client.post(route)).status_code == 200
                completed.append('cookie mutation enforces exact Origin and CSRF header')

                logout_id = str(uuid.uuid4())
                response = await client.post('/api/v1/auth/logout', json={'request_id': logout_id})
                assert response.status_code == 204 and 'set-cookie' not in response.headers
                assert (await client.get('/api/v1/auth/me')).status_code == 401
                generation = (await client.get('/api/v1/auth/context')).json()['generation']
                response = await client.post('/api/v1/auth/login', json={
                    'username': username, 'password': password, 'generation': generation})
                assert response.status_code == 200
                response = await client.post('/api/v1/auth/logout', json={'request_id': logout_id})
                assert response.status_code == 204 and 'set-cookie' not in response.headers
                assert (await client.get('/api/v1/auth/me')).status_code == 200
                completed.append('committed logout and permanent HTTP request-id dedup preserve a later login')

                async with factory.begin() as session:
                    assert await store.set_role(session, username, UserRole.user)
                assert (await client.get('/api/v1/auth/me')).json()['role'] == 'user'
                assert (await client.get(route)).status_code == 403
                completed.append('real browser-role lookup refreshes role and enforces server 403')

                # Real Redis authentication failure: no mocked limiter/store. It
                # is not a process outage or a demonstration of socket timeouts.
                actual_url = settings.REDIS_URL
                from sqlalchemy.engine import make_url
                bad_url = make_url(actual_url).set(password=secrets.token_hex(32)).render_as_string(hide_password=False)
                with patch.object(settings, 'REDIS_URL', bad_url):
                    response = await client.post('/api/v1/auth/logout', json={'request_id': str(uuid.uuid4())})
                    assert response.status_code == 503 and 'set-cookie' not in response.headers
                assert (await client.get('/api/v1/auth/me')).status_code == 200
                completed.append('real Redis authentication error fails HTTP writes closed with 503')

        # These are real atomic Lua calls through independently created Redis
        # connections, not a mocked eval. Only this disposable Redis is touched;
        # no FLUSHDB, production key discovery, or blanket deletion is used.
        ip = '127.0.0.20'
        name = 'owned-limiter-' + secrets.token_hex(6)
        assert [await login_limits.login_retry_after(ip, name) for _ in range(5)] == [0] * 5
        assert 1 <= await login_limits.login_retry_after(ip, name) <= 600
        client = Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1, socket_timeout=1)
        try:
            pair = hashlib.sha256((ip + '\0' + name).encode()).hexdigest()
            assert 1 <= await client.ttl(f'math-agent:login:pair:{pair}') <= 600
            completed.append('real Redis Lua enforces five attempts per IP/account pair with expiring bucket')

            ip = '127.0.0.21'
            names = ['owned-' + secrets.token_hex(8) for _ in range(61)]
            retries = await asyncio.gather(*(login_limits.login_retry_after(ip, name) for name in names))
            assert sum(value == 0 for value in retries) == 60
            assert sum(value > 0 for value in retries) == 1
            denied = names[next(index for index, value in enumerate(retries) if value > 0)]
            denied_pair = hashlib.sha256((ip + '\0' + denied).encode()).hexdigest()
            assert await client.exists(f'math-agent:login:pair:{denied_pair}') == 0
            completed.append('concurrent Lua enforces shared 60-IP limit without allocating excess account keys')

            retries = await asyncio.gather(*(login_limits.write_retry_after('127.0.0.22') for _ in range(121)))
            assert sum(value == 0 for value in retries) == 120
            assert sum(1 <= value <= 60 for value in retries) == 1
            completed.append('concurrent Lua enforces shared 120-write limit with retry-after')
        finally:
            await client.aclose()
    return completed
