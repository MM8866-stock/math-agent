"""Owned initializer contracts; no live resources or application config are used.

A matching URL/env is NOT authorization. Only the no-context test uses the real
capability gate; the remaining cases substitute a grant to test local validation
and read-only catalog policy, not actual server/transport/resource ownership.
"""
import asyncio
from enum import Enum
import socket
import sys
from types import ModuleType
from unittest.mock import AsyncMock, Mock
import uuid

from asyncpg.pgproto.pgproto import UUID as DriverUUID

import pytest
from sqlalchemy.engine import make_url

from tests import e2e_setup


ASYNC_URL = 'postgresql+asyncpg://e2e_user:not-an-actual-password@127.0.0.1:15432/questionbank_e2e'
SYNC_URL = 'postgresql+psycopg2://e2e_user:not-an-actual-password@127.0.0.1:15432/questionbank_e2e'


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError('network I/O is forbidden in setup contract tests')
    for method in ('connect', 'connect_ex', 'bind'):
        monkeypatch.setattr(socket.socket, method, forbidden)


@pytest.fixture
def controlled_environment(monkeypatch):
    grant = {'database_async': ASYNC_URL, 'database_sync': SYNC_URL, 'metadata': False}
    monkeypatch.setattr(e2e_setup, 'require_controlled_runtime', lambda: grant)
    for key, value in {
        'ENV': 'testing', 'AUTH_BYPASS_FOR_TEST': '0', 'E2E_ALLOW_RESET': '1',
        'E2E_METADATA_ANALYSIS': '0', 'DATABASE_URL_ASYNC': ASYNC_URL, 'DATABASE_URL_SYNC': SYNC_URL,
    }.items():
        monkeypatch.setenv(key, value)
    return grant


def test_matching_host_urls_and_old_env_flags_do_not_grant_permission(monkeypatch):
    import e2e_backend
    monkeypatch.setattr(e2e_backend, '_CONTEXT', None)
    monkeypatch.setattr(e2e_backend, '_PURPOSE', None)
    for key, value in {
        'ENV': 'testing', 'AUTH_BYPASS_FOR_TEST': '1', 'E2E_ALLOW_RESET': '1',
        'E2E_METADATA_ANALYSIS': '0', 'DATABASE_URL_ASYNC': ASYNC_URL, 'DATABASE_URL_SYNC': SYNC_URL,
    }.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError, match='E2E_CONTROL'):
        e2e_setup._require_testing_environment()


def test_only_exact_granted_urls_are_accepted_with_real_auth_enabled(controlled_environment):
    async_url, sync_url = e2e_setup._require_testing_environment()
    assert async_url == make_url(ASYNC_URL)
    assert sync_url == make_url(SYNC_URL)
    assert async_url.database == e2e_setup.E2E_DATABASE_NAME
    assert sync_url.username == 'e2e_user'


@pytest.mark.parametrize(('variable', 'value'), [
    ('ENV', 'development'), ('E2E_ALLOW_RESET', '0'), ('E2E_METADATA_ANALYSIS', '1'),
])
def test_setup_requires_explicit_closed_environment(controlled_environment, monkeypatch, variable, value):
    monkeypatch.setenv(variable, value)
    with pytest.raises(RuntimeError, match='requires testing'):
        e2e_setup._require_testing_environment()


def test_metadata_grant_is_not_an_auth_slice(controlled_environment):
    controlled_environment['metadata'] = True
    with pytest.raises(RuntimeError, match='metadata disabled'):
        e2e_setup._require_testing_environment()


@pytest.mark.parametrize('value', [
    'postgresql+psycopg2://e2e_user:fake@127.0.0.1:15432/questionbank',
    'postgresql+psycopg2://e2e_user:fake@db.example.invalid:15432/questionbank_e2e',
    'postgresql+psycopg2://e2e_user:fake@localhost:15432/questionbank_e2e',
    'postgresql+psycopg2://e2e_user:fake@127.0.0.1:15432/questionbank_e2e?dbname=questionbank',
    'postgresql+psycopg2://e2e_user:fake@127.0.0.1:15432/questionbank_e2e?hostaddr=192.0.2.1',
    'postgresql+psycopg2://other:fake@127.0.0.1:15432/questionbank_e2e',
    'postgresql+psycopg2://e2e_user:fake@127.0.0.1:12/questionbank_e2e',
    'postgresql+asyncpg://e2e_user:fake@127.0.0.1:15432/questionbank_e2e',
    'sqlite:///tmp/questionbank_e2e.db',
])
def test_even_substituted_grants_cannot_select_invalid_targets(controlled_environment, monkeypatch, value):
    # Both values agree, so this exercises target validation, not only env equality.
    controlled_environment['database_sync'] = value
    monkeypatch.setenv('DATABASE_URL_SYNC', value)
    with pytest.raises(RuntimeError, match='exact owned database target'):
        e2e_setup._require_testing_environment()


def test_changed_or_unknown_url_selector_is_rejected(controlled_environment, monkeypatch):
    monkeypatch.setenv('DATABASE_URL_SYNC', SYNC_URL.replace('15432', '15433'))
    with pytest.raises(RuntimeError, match='differ from the exact private grant'):
        e2e_setup._require_testing_environment()
    with pytest.raises(RuntimeError, match='differ from the exact private grant'):
        e2e_setup._require_e2e_database_url('UNSUPPORTED_SELECTOR')


def fake_engine(monkeypatch, result):
    connection = Mock()
    connection.execute.return_value.scalar_one.return_value = result
    engine = Mock()
    manager = Mock()
    manager.__enter__ = Mock(return_value=connection)
    manager.__exit__ = Mock(return_value=False)
    engine.connect.return_value = manager
    creator = Mock(return_value=engine)
    monkeypatch.setattr(e2e_setup, 'create_engine', creator)
    return engine, connection, creator


@pytest.mark.parametrize('not_fresh', [False, None, 1])
def test_catalog_preflight_refuses_nonempty_or_ambiguous_database(
    controlled_environment, monkeypatch, not_fresh,
):
    engine, connection, _ = fake_engine(monkeypatch, not_fresh)
    with pytest.raises(RuntimeError, match='fresh owned database; no reset is permitted'):
        e2e_setup._require_fresh_e2e_database(make_url(SYNC_URL))
    sql = str(connection.execute.call_args.args[0]).strip().upper()
    assert sql.startswith('SELECT')
    assert 'DROP ' not in sql and 'CREATE ' not in sql and 'TRUNCATE ' not in sql
    engine.dispose.assert_called_once_with()


def test_fresh_catalog_preflight_is_read_only_and_disposes_engine(controlled_environment, monkeypatch):
    engine, connection, creator = fake_engine(monkeypatch, True)
    e2e_setup._require_fresh_e2e_database(make_url(SYNC_URL))
    connection.execute.assert_called_once()
    assert creator.call_args.kwargs['hide_parameters'] is True
    engine.begin.assert_not_called()
    engine.dispose.assert_called_once_with()


def test_ungranted_catalog_target_is_refused_before_engine_creation(controlled_environment, monkeypatch):
    creator = Mock(side_effect=AssertionError('no engine permitted'))
    monkeypatch.setattr(e2e_setup, 'create_engine', creator)
    with pytest.raises(RuntimeError, match='ungranted E2E initialization target'):
        e2e_setup._require_fresh_e2e_database(make_url(SYNC_URL.replace('15432', '15433')))
    creator.assert_not_called()


def test_migration_is_not_started_when_catalog_preflight_fails(controlled_environment, monkeypatch):
    preflight = Mock(side_effect=RuntimeError('PRECONDITION_FAILED'))
    upgrade = Mock()
    monkeypatch.setattr(e2e_setup, '_require_fresh_e2e_database', preflight)
    monkeypatch.setattr(e2e_setup.command, 'upgrade', upgrade)
    with pytest.raises(RuntimeError, match='PRECONDITION_FAILED'):
        e2e_setup._upgrade_e2e_database(make_url(SYNC_URL))
    upgrade.assert_not_called()


@pytest.mark.parametrize('identifier', [
    uuid.UUID('12345678-1234-4234-8234-123456789abc'),
    DriverUUID('12345678-1234-4234-8234-123456789abc'),
    None, '12345678-1234-4234-8234-123456789abc', 1,
])
def test_account_seed_accepts_native_uuid_contract_but_not_missing_or_non_uuid(
    controlled_environment, monkeypatch, identifier,
):
    # Exercise the actual initializer, with pinned-driver values but no DB/store
    # calls or app.config import. asyncpg UUID is a valid uuid.UUID subclass.
    controlled_environment['run_id'] = '7' * 32
    roles = Enum('UserRole', {'admin': 'admin', 'user': 'user'})
    identity = ModuleType('app.auth.identity')
    identity.UserRole = roles
    store = ModuleType('app.auth.store')
    store.create_user = AsyncMock(return_value=identifier)
    monkeypatch.setitem(sys.modules, 'app.auth.identity', identity)
    monkeypatch.setitem(sys.modules, 'app.auth.store', store)
    session = AsyncMock()
    session.__aenter__.return_value = session
    engine = Mock()
    engine.dispose = AsyncMock()
    monkeypatch.setattr('sqlalchemy.ext.asyncio.create_async_engine', Mock(return_value=engine))
    monkeypatch.setattr('sqlalchemy.ext.asyncio.AsyncSession', Mock(return_value=session))
    if isinstance(identifier, uuid.UUID):
        payload = asyncio.run(e2e_setup._create_auth_accounts(make_url(ASYNC_URL), '7' * 32))
        assert payload['run_id'] == '7' * 32
        assert set(payload['accounts']) == {'admin', 'user'}
        for role, account in payload['accounts'].items():
            assert account['id'] == str(identifier)
            assert account['role'] == role
            assert len(account['password']) >= 24
        assert store.create_user.await_count == 2
        session.commit.assert_awaited_once_with()
    else:
        with pytest.raises(RuntimeError, match='insertion was not fresh'):
            asyncio.run(e2e_setup._create_auth_accounts(make_url(ASYNC_URL), '7' * 32))
        session.commit.assert_not_awaited()
    engine.dispose.assert_awaited_once_with()


def _main_harness(monkeypatch, grant, calls, source):
    """Patch main()'s database steps; never touch a real database or storage."""
    monkeypatch.setattr(
        e2e_setup, '_require_testing_environment',
        lambda: (make_url(ASYNC_URL), make_url(SYNC_URL)),
    )
    monkeypatch.setattr(
        e2e_setup, '_upgrade_e2e_database',
        lambda url: calls.append(('upgrade', url)),
    )
    monkeypatch.setattr(
        e2e_setup, '_seed_auth_accounts',
        lambda url: calls.append(('seed', url)),
    )
    monkeypatch.setattr(e2e_setup, 'require_controlled_runtime', lambda: grant)
    module = ModuleType('e2e_import_source')
    module.write_import_source = source
    monkeypatch.setitem(sys.modules, 'e2e_import_source', module)
    return module


def test_main_supplies_fixed_source_only_after_accounts_for_exact_case(monkeypatch, capsys):
    calls = []
    source = Mock(side_effect=lambda: calls.append(('source', None)))
    _main_harness(monkeypatch, {'fake_cases': 'import_pipeline'}, calls, source)

    e2e_setup.main()

    assert calls == [
        ('upgrade', make_url(SYNC_URL)),
        ('seed', make_url(ASYNC_URL)),
        ('source', None),
    ]
    source.assert_called_once_with()
    assert capsys.readouterr().out == 'Owned browser E2E database initialization returned.\n'


@pytest.mark.parametrize('grant', [
    {}, {'fake_cases': None}, {'fake_cases': ''}, {'fake_cases': 'import'},
    {'fake_cases': 'IMPORT_PIPELINE'}, {'fake_cases': 'import_pipeline '},
    {'fake_cases': ['import_pipeline']},
])
def test_main_skips_fixed_source_for_every_other_case(monkeypatch, grant):
    calls = []
    source = Mock(side_effect=AssertionError('source must not be read'))
    _main_harness(monkeypatch, grant, calls, source)

    e2e_setup.main()

    assert calls == [('upgrade', make_url(SYNC_URL)), ('seed', make_url(ASYNC_URL))]
    source.assert_not_called()


def test_main_does_not_supply_source_when_account_seeding_fails(monkeypatch):
    calls = []
    source = Mock(side_effect=AssertionError('source must not be read'))
    _main_harness(monkeypatch, {'fake_cases': 'import_pipeline'}, calls, source)
    monkeypatch.setattr(
        e2e_setup, '_seed_auth_accounts',
        Mock(side_effect=RuntimeError('SEED_FAILED')),
    )

    with pytest.raises(RuntimeError, match='SEED_FAILED'):
        e2e_setup.main()

    source.assert_not_called()


def test_main_propagates_source_failure_and_reports_no_readiness(monkeypatch, capsys):
    calls = []
    source = Mock(side_effect=RuntimeError(
        'E2E_IMPORT_SOURCE: invalid or changed owned source context',
    ))
    _main_harness(monkeypatch, {'fake_cases': 'import_pipeline'}, calls, source)

    with pytest.raises(RuntimeError, match='E2E_IMPORT_SOURCE: invalid or changed owned source context'):
        e2e_setup.main()

    source.assert_called_once_with()
    assert capsys.readouterr().out == ''
