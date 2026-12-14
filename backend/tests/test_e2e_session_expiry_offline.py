"""Offline contracts for the owned browser-session expiry fixture.

No socket, Docker, PostgreSQL, Redis, lease, uvicorn process, or real login is
used. The fixture is exercised against the real ORM model, the real store
primitive and a fake AsyncSession whose only pending object is a real
``BrowserSession``. These checks prove the local contract of the fixture and the
round's fixed spec mapping, NOT an end-to-end browser login.
"""
from datetime import datetime, timedelta, timezone
import asyncio
import socket
import sys
from pathlib import Path
import types
import unittest
import uuid
from unittest.mock import AsyncMock, Mock, patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND.parent / 'scripts'))

import e2e_backend as backend  # noqa: E402
from app.api import browser_auth  # noqa: E402
from app.auth import store  # noqa: E402
from app.models.browser_auth import BrowserFamily, BrowserSession, User  # noqa: E402
from sqlalchemy import Delete, Select, Update  # noqa: E402
from tests import test_e2e_round_offline as round_offline  # noqa: E402

RUN_ID = 'a' * 32
FIXTURE_USERNAME = 'e2e_admin_' + RUN_ID
OTHER_USERNAME = 'e2e_admin_' + 'b' * 32
SCOPE_ERROR = '^E2E_CONTROL: session expiry fixture requires the exact owned API case$'
ORIGINAL_ERROR = '^E2E_CONTROL: session expiry fixture requires the original store$'
MATCH_ERROR = '^E2E_CONTROL: pending test session did not match its issuance$'


class _Result:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class FakeSession:
    """Only the AsyncSession surface used by the real store primitive."""

    def __init__(self, family):
        self.family = family
        self.new = []
        self.added = []
        self.statements = []
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, statement):
        self.statements.append(statement)
        return _Result(self.family)

    def add(self, row):
        self.added.append(row)
        self.new.append(row)

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


class FakeSessionContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *_exc):
        return False


def make_user():
    return User(username=FIXTURE_USERNAME, display_name='E2E Admin', role='admin',
                password_hash='not-used', enabled=True)


def make_family(generation):
    return BrowserFamily(id='e2e-family-' + RUN_ID, generation=generation)


def make_row_and_issued(*, family_id, generation, now=None, role='admin'):
    now = now or datetime.now(timezone.utc)
    token = 't' * 43
    user_id = uuid.uuid4()
    row = BrowserSession(token_digest=store.token_digest(token), user_id=user_id,
                         family_id=family_id, generation=generation + 1, created_at=now,
                         expires_at=now + store.SESSION_LIFETIME)
    issued = store.IssuedSession(token, user_id, 'E2E Admin', role, row.expires_at)
    return row, issued


class SessionExpiryFixtureOfflineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        self.original_browser = browser_auth.authenticate_and_create_session
        self.original_store = store.authenticate_and_create_session
        self.addCleanup(self.restore_store_symbols)
        self.live = {'purpose': 'api', 'fake_cases': 'browser_session_expiry',
                     'run_id': RUN_ID, 'auth_bypass': '0', 'metadata': False}
        patch.object(backend, '_PURPOSE', 'api').start()
        patch.object(backend, 'require_backend_context', side_effect=lambda: self.live).start()
        patch.object(socket, 'socket', side_effect=AssertionError('network forbidden')).start()

    def restore_store_symbols(self):
        browser_auth.authenticate_and_create_session = self.original_browser
        store.authenticate_and_create_session = self.original_store

    def install(self, run_id=RUN_ID):
        backend._install_session_expiry_fixture(run_id)

    def install_with_original(self, original):
        store.authenticate_and_create_session = original
        browser_auth.authenticate_and_create_session = original
        self.install()

    def install_spy(self):
        captured = []

        async def spy(*args):
            result = await self.original_store(*args)
            captured.append(result)
            return result

        self.install_with_original(spy)
        return captured

    @staticmethod
    def cookie_snapshot():
        return (browser_auth.COOKIE_NAME, browser_auth.COOKIE_MAX_AGE,
                browser_auth.COOKIE_PATH, browser_auth.session_cookie,
                browser_auth._authenticate, browser_auth._user_payload,
                browser_auth.login, browser_auth.router)

    def test_scope_refusals_never_wrap_or_touch_the_store(self):
        cases = [
            ('module purpose', {'purpose': 'worker'}, None),
            ('live purpose', {}, {'purpose': 'worker'}),
            ('wrong case', {}, {'fake_cases': 'plain_with_source_tag'}),
            ('live run id', {}, {'run_id': 'b' * 32}),
            ('auth bypass', {}, {'auth_bypass': '1'}),
            ('metadata', {}, {'metadata': True}),
            ('metadata missing', {}, {'metadata': None}),
        ]
        for name, changes, live_changes in cases:
            with self.subTest(name=name):
                self.live = {'purpose': 'api', 'fake_cases': 'browser_session_expiry',
                             'run_id': RUN_ID, 'auth_bypass': '0', 'metadata': False}
                self.live.update(live_changes or {})
                with patch.object(backend, '_PURPOSE', changes.get('purpose', 'api')):
                    with self.assertRaisesRegex(RuntimeError, SCOPE_ERROR):
                        self.install()
                self.assertIs(browser_auth.authenticate_and_create_session, self.original_browser)
                self.assertIs(store.authenticate_and_create_session, self.original_store)

    def test_malformed_run_ids_are_refused_without_wrapping(self):
        for run_id in ('A' * 32, 'a' * 31, 'a' * 33, 'a' * 32 + ' ', 123, None, b'a' * 32):
            with self.subTest(run_id=run_id):
                with self.assertRaisesRegex(RuntimeError, SCOPE_ERROR):
                    self.install(run_id)
                self.assertIs(browser_auth.authenticate_and_create_session, self.original_browser)
                self.assertIs(store.authenticate_and_create_session, self.original_store)

    def test_already_replaced_login_symbol_is_refused(self):
        foreign = object()
        browser_auth.authenticate_and_create_session = foreign
        with self.assertRaisesRegex(RuntimeError, ORIGINAL_ERROR):
            self.install()
        self.assertIs(browser_auth.authenticate_and_create_session, foreign)
        self.assertIs(store.authenticate_and_create_session, self.original_store)

    def test_install_swaps_only_the_login_symbol_and_keeps_cookie_code_stable(self):
        before = self.cookie_snapshot()
        self.install()
        self.assertIsNot(browser_auth.authenticate_and_create_session,
                         store.authenticate_and_create_session)
        self.assertIs(store.authenticate_and_create_session, self.original_store)
        self.assertEqual(self.cookie_snapshot(), before)
        self.assertEqual(browser_auth.COOKIE_NAME, 'math_session')
        self.assertEqual(browser_auth.COOKIE_MAX_AGE, 2_592_000)
        self.assertEqual(store.SESSION_LIFETIME, timedelta(days=30))
        with self.assertRaisesRegex(RuntimeError, ORIGINAL_ERROR):
            self.install()
        self.assertIsNot(browser_auth.authenticate_and_create_session,
                         store.authenticate_and_create_session)

    async def test_nonmatching_username_delegates_to_original_with_full_ttl(self):
        captured = self.install_spy()
        family = make_family(3)
        session = FakeSession(family)
        user = make_user()
        with patch.object(store, 'lock_user', AsyncMock(return_value=user)) as lock, \
                patch.object(store, 'verify_password', return_value=True):
            issued = await browser_auth.authenticate_and_create_session(
                session, OTHER_USERNAME, 'pw', family.id, 3)
        self.assertEqual(len(captured), 1)
        self.assertIs(issued, captured[0])
        self.assertIs(type(issued), store.IssuedSession)
        self.assertEqual(len(session.added), 1)
        row = session.added[0]
        self.assertIs(type(row), BrowserSession)
        self.assertEqual(row.expires_at, row.created_at + store.SESSION_LIFETIME)
        self.assertEqual(issued.expires_at, row.expires_at)
        self.assertNotEqual(row.expires_at, row.created_at + timedelta(seconds=15))
        self.assertEqual(row.generation, 4)
        self.assertEqual(family.generation, 4)
        lock.assert_awaited_once_with(session, OTHER_USERNAME)

    async def test_matching_username_shortens_only_the_pending_row_to_15_seconds(self):
        captured = self.install_spy()
        family = make_family(7)
        session = FakeSession(family)
        user = make_user()
        with patch.object(store, 'lock_user', AsyncMock(return_value=user)), \
                patch.object(store, 'verify_password', return_value=True):
            issued = await browser_auth.authenticate_and_create_session(
                session, FIXTURE_USERNAME, 'pw', family.id, 7)
        self.assertEqual(len(captured), 1)
        original = captured[0]
        self.assertIsNot(issued, original)
        self.assertIs(type(issued), store.IssuedSession)
        self.assertEqual((issued.token, issued.user_id, issued.display_name, issued.role),
                         (original.token, original.user_id, original.display_name, original.role))
        self.assertEqual(original.expires_at, session.added[0].created_at + store.SESSION_LIFETIME)
        self.assertEqual(len(session.added), 1)
        row = session.added[0]
        self.assertIs(type(row), BrowserSession)
        self.assertIs(row, session.new[0])
        self.assertEqual(row.user_id, issued.user_id)
        self.assertEqual(row.family_id, family.id)
        self.assertEqual(row.generation, 8)
        self.assertEqual(row.token_digest, store.token_digest(issued.token))
        self.assertIsNotNone(row.created_at.tzinfo)
        self.assertEqual(row.expires_at, row.created_at + timedelta(seconds=15))
        self.assertEqual(issued.expires_at, row.expires_at)
        self.assertNotEqual(issued.expires_at, row.created_at + store.SESSION_LIFETIME)
        self.assertEqual(family.generation, 8)
        self.assertEqual(family.current_session_digest, row.token_digest)
        self.assertEqual(len(session.statements), 1)
        self.assertIsInstance(session.statements[0], Select)
        self.assertFalse(any(isinstance(item, (Update, Delete))
                             for item in session.statements))

    async def test_scope_drift_after_the_await_is_refused_without_altering_the_row(self):
        family = make_family(1)
        session = FakeSession(family)
        row, issued = make_row_and_issued(family_id=family.id, generation=1)

        async def original(_session, _username, _password, _family_id, _generation):
            session.add(row)
            self.live['auth_bypass'] = '1'
            return issued

        self.install_with_original(original)
        with self.assertRaisesRegex(RuntimeError, SCOPE_ERROR):
            await browser_auth.authenticate_and_create_session(
                session, FIXTURE_USERNAME, 'pw', family.id, 1)
        self.assertEqual(session.added, [row])
        self.assertEqual(row.expires_at, issued.expires_at)
        self.assertEqual(row.expires_at, row.created_at + store.SESSION_LIFETIME)
        self.assertNotEqual(row.expires_at, row.created_at + timedelta(seconds=15))

    async def test_scope_drift_before_the_original_call_adds_no_row(self):
        family = make_family(1)
        session = FakeSession(family)
        called = []

        async def original(*_args):
            called.append(True)
            raise AssertionError('original must not be reached after a refused scope')

        self.install_with_original(original)
        self.live['run_id'] = 'b' * 32
        with self.assertRaisesRegex(RuntimeError, SCOPE_ERROR):
            await browser_auth.authenticate_and_create_session(
                session, FIXTURE_USERNAME, 'pw', family.id, 1)
        self.assertEqual(called, [])
        self.assertEqual(session.added, [])
        self.assertEqual(session.new, [])

    async def test_pending_mismatch_is_refused_without_altering_the_row(self):
        family = make_family(2)
        session = FakeSession(family)

        def valid_pair():
            return make_row_and_issued(family_id=family.id, generation=2)

        cases = []

        row, issued = valid_pair()
        issued = store.IssuedSession(issued.token, issued.user_id, issued.display_name,
                                     'user', issued.expires_at)
        cases.append(('non-admin', [row], issued, row, MATCH_ERROR))

        row, issued = valid_pair()
        row.user_id = uuid.uuid4()
        cases.append(('wrong user', [row], issued, row, MATCH_ERROR))

        row, issued = valid_pair()
        row.family_id = 'other-family'
        cases.append(('wrong family', [row], issued, row, MATCH_ERROR))

        row, issued = valid_pair()
        row.generation = 4
        cases.append(('wrong generation', [row], issued, row, MATCH_ERROR))

        row, issued = valid_pair()
        issued = store.IssuedSession(issued.token, issued.user_id, issued.display_name,
                                     issued.role,
                                     issued.expires_at + timedelta(seconds=1))
        cases.append(('wrong expiry', [row], issued, row, MATCH_ERROR))

        row, issued = valid_pair()
        row.token_digest = '0' * 64
        cases.append(('wrong digest', [row], issued, row, MATCH_ERROR))

        row, issued = valid_pair()
        second, _ = make_row_and_issued(family_id=family.id, generation=2)
        cases.append(('two pending', [row, second], issued, row,
                      '^E2E_CONTROL: expected exactly one pending test session$'))

        row, issued = valid_pair()
        cases.append(('no pending', [], issued, None,
                      '^E2E_CONTROL: expected exactly one pending test session$'))

        family_row = BrowserFamily(id='pending-family', generation=1)
        _, issued = valid_pair()
        cases.append(('wrong row type', [family_row], issued, family_row, MATCH_ERROR))

        for name, rows, issued, observed, pattern in cases:
            with self.subTest(name=name):
                session.added.clear()
                session.new.clear()
                session.statements.clear()

                async def original(_session, _username, _password, _family_id, _generation,
                                   rows=tuple(rows), issued=issued):
                    for item in rows:
                        session.add(item)
                    return issued

                self.install_with_original(original)
                before = None if observed is None else getattr(observed, 'expires_at', None)
                before_rows = [(item, getattr(item, 'expires_at', None)) for item in rows]
                with self.assertRaisesRegex(RuntimeError, pattern):
                    await browser_auth.authenticate_and_create_session(
                        session, FIXTURE_USERNAME, 'pw', family.id, 2)
                self.assertEqual(session.added, list(rows))
                self.assertEqual(session.new, list(rows))
                for item, value in before_rows:
                    self.assertEqual(getattr(item, 'expires_at', None), value)
                if observed is not None:
                    self.assertEqual(getattr(observed, 'expires_at', None), before)

    async def test_production_login_helper_commits_the_wrapped_result(self):
        # browser_auth._authenticate is the actual login call site; it must reach
        # the installed wrapper and commit the row the wrapper shortened.
        captured = self.install_spy()
        user = make_user()
        sessions = []
        with patch.object(store, 'lock_user', AsyncMock(return_value=user)), \
                patch.object(store, 'verify_password', return_value=True):
            for username, generation in ((FIXTURE_USERNAME, 0), (OTHER_USERNAME, 5)):
                family = make_family(generation)
                session = FakeSession(family)
                sessions.append(session)
                with patch.object(browser_auth, 'AsyncSessionLocal',
                                  side_effect=lambda session=session: FakeSessionContext(session)):
                    issued = await browser_auth._authenticate(
                        username, 'pw', family.id, generation, asyncio.Event())
                self.assertIs(type(issued), store.IssuedSession)
                self.assertEqual(session.commits, 1)
                self.assertEqual(session.rollbacks, 0)
        self.assertEqual(len(captured), 2)
        short, full = sessions[0].added[0], sessions[1].added[0]
        self.assertEqual(short.expires_at, short.created_at + timedelta(seconds=15))
        self.assertEqual(full.expires_at, full.created_at + store.SESSION_LIFETIME)

    async def test_matching_login_without_issued_session_returns_none(self):
        family = make_family(0)
        session = FakeSession(family)

        async def original(*_args):
            return None

        self.install_with_original(original)
        issued = await browser_auth.authenticate_and_create_session(
            session, FIXTURE_USERNAME, 'pw', family.id, 0)
        self.assertIsNone(issued)
        self.assertEqual(session.added, [])
        self.assertEqual(session.new, [])


class SessionExpiryRunApiWiringOfflineTests(unittest.TestCase):
    """Only the exact case installs the fixture, before the response barrier."""

    def setUp(self):
        self.addCleanup(patch.stopall)
        self.addCleanup(self.restore_listener)
        self.listener = Mock()
        self.listener.close = Mock()
        self.saved_listener = backend._API_LISTENER
        backend._API_LISTENER = self.listener
        self.events = []
        self.servers = []
        self.grant = {'run_id': RUN_ID, 'fake_cases': 'browser_session_expiry',
                      'api_listener': {'unit': 'listener'}}
        patch.object(backend, '_PURPOSE', 'api').start()
        patch.object(backend, 'require_backend_context', side_effect=lambda: self.grant).start()
        patch.object(backend, '_api_listener_identity',
                     return_value={'unit': 'listener'}).start()
        self.install = patch.object(
            backend, '_install_session_expiry_fixture',
            side_effect=lambda run_id: self.events.append(('install', run_id))).start()

        events = self.events
        servers = self.servers
        uvicorn = types.ModuleType('uvicorn')

        class Config:
            def __init__(self, app, **kwargs):
                self.app = app
                self.kwargs = kwargs

        class Server:
            def __init__(self, config):
                self.config = config
                servers.append(self)

            def run(self, sockets):
                events.append(('run', sockets))

        uvicorn.Config = Config
        uvicorn.Server = Server
        main = types.ModuleType('app.main')
        main.app = object()
        barrier = types.ModuleType('e2e_login_response_barrier')

        def wrap(app, grant, check_live):
            events.append(('wrap', app, grant, check_live))
            return app

        barrier.wrap_login_response_barrier = wrap
        patch.dict(sys.modules, {'uvicorn': uvicorn, 'app.main': main,
                                 'e2e_login_response_barrier': barrier}).start()

    def restore_listener(self):
        backend._API_LISTENER = self.saved_listener

    def reset_run(self):
        self.events.clear()
        self.servers.clear()
        self.install.reset_mock()
        self.listener.close.reset_mock()
        backend._API_LISTENER = self.listener

    def test_exact_case_installs_before_the_barrier_and_serves_the_listener(self):
        backend.run_api()
        self.install.assert_called_once_with(RUN_ID)
        self.assertEqual([event[0] for event in self.events], ['install', 'wrap', 'run'])
        self.assertEqual(self.events[0], ('install', RUN_ID))
        self.assertEqual(self.events[2], ('run', [self.listener]))
        self.assertEqual(len(self.servers), 1)
        self.assertEqual(self.servers[0].config.kwargs,
                         {'host': '127.0.0.1', 'port': 8000, 'log_level': 'info',
                          'proxy_headers': False, 'loop': 'asyncio'})
        self.listener.close.assert_called_once_with()

    def test_other_or_missing_cases_leave_the_login_store_untouched(self):
        for case in ('plain_with_source_tag', 'import_pipeline',
                     'import_worker_takeover', 'browser_session_expiry_v2', None):
            with self.subTest(case=case):
                self.reset_run()
                self.grant['fake_cases'] = case
                backend.run_api()
                self.install.assert_not_called()
                self.assertEqual([event[0] for event in self.events], ['wrap', 'run'])
                self.assertEqual(self.events[1], ('run', [self.listener]))
                self.listener.close.assert_called_once_with()

    def test_refused_listener_or_identity_never_installs_the_fixture(self):
        backend._API_LISTENER = None
        with self.assertRaisesRegex(
                RuntimeError, '^E2E_CONTROL: API requires the single transferred supervisor listener$'):
            backend.run_api()
        self.install.assert_not_called()

        self.reset_run()
        with patch.object(backend, '_api_listener_identity',
                          return_value={'unit': 'other'}):
            with self.assertRaisesRegex(
                    RuntimeError, '^E2E_CONTROL: API listener no longer matches supervisor custody$'):
                backend.run_api()
        self.install.assert_not_called()
        self.assertEqual(self.events, [])


class SessionExpiryPlaywrightSpecOfflineTests(unittest.TestCase):
    """Reuse the existing substituted round harness; no process or socket starts."""

    setUp = round_offline.PlaywrightSpecSelectionOfflineTests.setUp
    launch = round_offline.PlaywrightSpecSelectionOfflineTests.launch
    playwright_spawn = round_offline.PlaywrightSpecSelectionOfflineTests.playwright_spawn

    def test_exact_case_selects_the_session_expiry_spec_with_fixed_argv(self):
        self.assertEqual(self.launch(fake_cases='browser_session_expiry'), 0)
        frontend = Path('/offline/root') / 'frontend'
        argv, kwargs = self.playwright_spawn()
        self.assertEqual(argv, [
            '/not-executed/node',
            str(frontend / 'node_modules' / '@playwright' / 'test' / 'cli.js'),
            'test', 'browser-session-expiry.spec.ts', '--project=chromium',
        ])
        self.assertEqual(kwargs['cwd'], frontend)
        self.assertEqual(kwargs['env'], {'PURPOSE': 'frontend'})
        self.assertEqual(self.events, ['revoke', 'supervisor-stop', 'children-stop', 'cleanup'])

    def test_default_and_other_cases_keep_their_existing_specs(self):
        cases = [
            (None, 'browser-auth.spec.ts'),
            ('plain_with_source_tag', 'browser-auth.spec.ts'),
            ('import_pipeline', 'import-pipeline.spec.ts'),
            ('import_worker_takeover', 'import-worker-takeover.spec.ts'),
            ('browser_session_expiry_v2', 'browser-auth.spec.ts'),
            ('Browser_Session_Expiry', 'browser-auth.spec.ts'),
            ('browser-session-expiry', 'browser-auth.spec.ts'),
            ('browser_session_expiry ', 'browser-auth.spec.ts'),
            ('xbrowser_session_expiry', 'browser-auth.spec.ts'),
            ('browser_session_expiry,plain_with_source_tag', 'browser-auth.spec.ts'),
            ('', 'browser-auth.spec.ts'),
            (['browser_session_expiry'], 'browser-auth.spec.ts'),
        ]
        for case, expected in cases:
            with self.subTest(case=case):
                self.children.spawn.reset_mock()
                self.events.clear()
                changes = {} if case is None else {'fake_cases': case}
                self.assertEqual(self.launch(**changes), 0)
                argv, kwargs = self.playwright_spawn()
                self.assertEqual(argv[3], expected)
                self.assertEqual(kwargs['cwd'], Path('/offline/root') / 'frontend')
                self.assertEqual(kwargs['env'], {'PURPOSE': 'frontend'})
                self.assertEqual(self.events,
                                 ['revoke', 'supervisor-stop', 'children-stop', 'cleanup'])


if __name__ == '__main__':
    unittest.main()
