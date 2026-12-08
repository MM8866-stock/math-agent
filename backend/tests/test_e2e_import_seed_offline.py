"""Offline regression for the owned import seed: admission gates and the
caller-owned transaction boundary.

Everything here is simulated and must not be read as owned acceptance:

* the "owned" grant is built from the in-memory Docker fake already used by the
  offline contract tests, never from a real daemon, PostgreSQL or Redis;
* the AsyncSession is a local recorder that deliberately exposes only
  ``get/scalar/scalars/add/flush`` -- it has no ``commit``, ``rollback``,
  ``execute`` or ``connection`` at all;
* ``create_model_provider``, ``update_model_price`` and the two freeze seams are
  replaced by stubs inside the child process.

The tests therefore prove the seed's own authorization ordering, its exact
settings scope, its revalidation and which session operations it performs. They
do NOT prove real provider creation, real snapshot freezing, real PostgreSQL
transaction semantics, or real resource ownership; those belong to the owned
acceptance round. Each scenario runs in a fresh ``-I -B`` child with an audit
hook that forbids sockets, subprocesses and file writes.
"""
import ast
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / 'scripts' / 'e2e_import_seed.py'

_CHILD = '''
import asyncio
import copy
import os
from pathlib import Path
import socket
import sys
import uuid
from types import MappingProxyType, SimpleNamespace
sys.path[:0] = [sys.argv[1], sys.argv[2]]

def no_io(event, args):
    if event == 'socket.connect' and isinstance(args[0], socket.socket):
        raise AssertionError('real socket connection forbidden')
    if event in ('socket.bind', 'socket.sendto', 'socket.getaddrinfo', 'subprocess.Popen',
                 'os.system', 'os.fork', 'os.mkdir', 'os.remove', 'os.rename', 'os.rmdir'):
        raise AssertionError('operational I/O forbidden')
    if event == 'open':
        mode, flags = args[1], args[2]
        if ((isinstance(mode, str) and any(c in mode for c in 'wax+'))
                or (isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))):
            raise AssertionError('file write forbidden')
sys.addaudithook(no_io)

import e2e_backend as backend
from e2e_capability import LiveInfraAuthority
from e2e_infra_docker import DockerInfraAdapter
from tests.test_e2e_infra_docker_offline import FakeEngine, MemoryJournal, intent


def import_grant(purpose='setup'):
    """Simulated ownership grant; FakeEngine never touches a real daemon."""
    adapter = DockerInfraAdapter(FakeEngine(intent()), MemoryJournal(), sleep=lambda _: None)
    owned = adapter.create(intent())
    authority = LiveInfraAuthority(adapter, owned)
    response = dict(protocol=2, run_id=owned.record.intent.run_id, active=True,
        purpose=purpose, authorized_action='claim-' + purpose,
        lifecycle_phase='setting-up' if purpose == 'setup' else 'ready',
        repo=str(backend.REPO), root='/offline/root', storage='/offline/root/storage',
        queue='offline-queue', auth_bypass='0',
        capability=authority.backend_grant(purpose).to_wire())
    grant = backend._backend_context(response, purpose)
    grant.update(metadata=False, fake_port=18765, fake_url='http://127.0.0.1:18765/v1',
                 fake_cases='import_pipeline')
    return grant


def claim(grant, purpose='setup'):
    """Replace live capability renewal with an explicit in-memory context."""
    backend._PURPOSE = purpose
    holder = {'grant': grant}
    backend.require_backend_context = lambda: holder['grant']
    backend.require_setup_context = lambda: holder['grant']
    return holder


class UntouchableSession:
    """Any attribute access proves the seed reached the caller session too early."""
    def __getattr__(self, name):
        raise AssertionError('session touched before authorization: ' + name)


class RecordingSession:
    """Caller-owned AsyncSession stand-in.

    Only the five operations the seed is allowed to use exist. A successful run
    therefore also proves the seed never commits, rolls back, opens a transaction
    or executes raw SQL through the caller session.
    """
    def __init__(self, user=None):
        self.user = user
        self.calls = []
        self.added = []
        self.revision = None
        self.rows = None
        self.after_get = None

    async def get(self, model, key):
        self.calls.append(('get', model, key))
        if self.after_get is not None:
            self.after_get()
        return self.user

    async def scalar(self, statement):
        self.calls.append(('scalar',))
        return self.revision

    async def scalars(self, statement):
        self.calls.append(('scalars',))
        return self.rows

    def add(self, instance):
        self.calls.append(('add',))
        self.added.append(instance)

    async def flush(self):
        self.calls.append(('flush',))


class AdminRow:
    """Simulated already-persisted user row returned by the caller session."""
    def __init__(self, role='admin', enabled=True):
        self.role = role
        self.enabled = enabled
'''

_ARM = '''
            import e2e_import_seed
            from app._isolated_settings import arm_e2e

            grant = import_grant()
            holder = claim(grant)
            arm_e2e(backend._settings(grant))

            from app.auth.identity import Identity, UserRole
            from app.models.browser_auth import User
'''


class ImportSeedOfflineTests(unittest.TestCase):
    def run_child(self, code):
        with tempfile.TemporaryDirectory(prefix='mathagent-import-seed-unit-') as directory:
            cwd = Path(directory)
            (cwd / '.env').write_text(
                'MINERU_TOKEN=HOST_POISON\nENV=production\nAUTH_BYPASS_FOR_TEST=1\n',
                encoding='utf-8')
            result = subprocess.run(
                [sys.executable, '-I', '-B', '-c', _CHILD + '\n' + textwrap.dedent(code),
                 str(ROOT / 'scripts'), str(ROOT / 'backend')],
                cwd=cwd, env={'PATH': os.defpath, 'HOME': directory, 'TMPDIR': directory,
                    'PYTHONDONTWRITEBYTECODE': '1', 'ENV': 'production',
                    'AUTH_BYPASS_FOR_TEST': '1', 'MINERU_TOKEN': 'HOST_POISON',
                    'MODEL_SECRET_ENCRYPTION_KEY': 'HOST_POISON'},
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual({item.name for item in cwd.iterdir()}, {'.env'})
            return result.stdout

    def test_setup_scope_gates_reject_before_app_config_or_session(self):
        self.run_child('''
            import e2e_import_seed
            from app import _isolated_settings

            # The gate must reject before the seal is even consulted: a sentinel
            # records any call, so a removed or widened gate check turns red here.
            consulted = []
            original_current = _isolated_settings.current
            _isolated_settings.current = lambda: consulted.append(1) or original_current()

            def rejected(purpose, mutate):
                grant = import_grant(purpose)
                backend._PURPOSE = purpose
                backend.require_setup_context = lambda: grant
                mutate(grant)
                try:
                    asyncio.run(e2e_import_seed.seed_import_configuration(
                        UntouchableSession(), actor=object()))
                except RuntimeError:
                    return
                raise AssertionError('seed admitted a non-setup context')

            rejected('api', lambda grant: None)
            rejected('worker', lambda grant: None)
            for value in (None, '', 'plain_with_source_tag', 'import_pipeline,plain_with_source_tag'):
                rejected('setup', lambda grant, value=value: grant.__setitem__('fake_cases', value))
            rejected('setup', lambda grant: grant.pop('fake_cases'))
            for value in (True, 0, 'false'):
                rejected('setup', lambda grant, value=value: grant.__setitem__('metadata', value))
            for value in ('1', 0, '0 ', 'true'):
                rejected('setup', lambda grant, value=value: grant.__setitem__('auth_bypass', value))
            assert consulted == [], consulted
            _isolated_settings.current = original_current

            # Correct gate values are still not authority: without a sealed
            # bootstrap the seed must reject and leave the session untouched.
            grant = import_grant()
            backend._PURPOSE = 'setup'
            backend.require_setup_context = lambda: grant
            try:
                asyncio.run(e2e_import_seed.seed_import_configuration(
                    UntouchableSession(), actor=object()))
            except RuntimeError:
                pass
            else:
                raise AssertionError('seed admitted an unsealed process')

            # The context is implicit: an explicit context argument is a TypeError.
            try:
                asyncio.run(e2e_import_seed.seed_import_configuration(
                    UntouchableSession(), actor=object(), context=grant))
            except TypeError:
                pass
            else:
                raise AssertionError('seed accepted an explicit context argument')

            assert 'app.config' not in sys.modules and 'app.database' not in sys.modules
            print('setup gates rejected before the seal, app config or session')
        ''')

    def test_seed_requires_exact_sealed_settings_before_any_app_import(self):
        self.run_child('''
            import e2e_import_seed
            from app import _isolated_settings

            grant = import_grant()
            backend._PURPOSE = 'setup'
            backend.require_setup_context = lambda: grant
            expected = backend._settings(grant)
            assert _isolated_settings.current() is None

            consulted = []

            def rejected(sealed):
                original = _isolated_settings.current
                _isolated_settings.current = lambda: (consulted.append(1), sealed)[1]
                try:
                    asyncio.run(e2e_import_seed.seed_import_configuration(
                        UntouchableSession(), actor=object()))
                except RuntimeError:
                    return
                finally:
                    _isolated_settings.current = original
                raise AssertionError('seed admitted a non-sealed settings value')

            rejected(None)
            rejected(dict(expected))
            rejected(MappingProxyType(dict(expected, MINERU_TOKEN='HOST_POISON')))
            rejected(MappingProxyType(dict(expected, AUTH_BYPASS_FOR_TEST='1')))
            # One seal consultation per rejected case proves the gate itself
            # passed and the rejection came from the exact-settings comparison.
            assert consulted == [1, 1, 1, 1], consulted
            assert 'app.config' not in sys.modules and 'app.database' not in sys.modules
            print('seal mismatches rejected after the gate, before app config load')
        ''')

    def test_actor_must_be_exact_admin_identity_before_user_read(self):
        self.run_child(_ARM + '''
            class SubIdentity(Identity):
                pass

            actors = [
                ('object', object()),
                ('role-user', Identity(user_id=uuid.uuid4(), role=UserRole.user)),
                ('string-id', Identity(user_id='not-a-uuid', role=UserRole.admin)),
                ('subclass', SubIdentity(user_id=uuid.uuid4(), role=UserRole.admin)),
                ('duck-typed', SimpleNamespace(user_id=uuid.uuid4(), role=UserRole.admin)),
            ]
            for label, actor in actors:
                try:
                    asyncio.run(e2e_import_seed.seed_import_configuration(
                        UntouchableSession(), actor=actor))
                except RuntimeError:
                    continue
                raise AssertionError('actor admitted: ' + label)
            # The actor check sits after the deep imports and before the user
            # read, so app.config is loaded while the session stays untouched.
            assert 'app.config' in sys.modules
            print('non-admin actors rejected after the imports, before the user read')
        ''')

    def test_seed_requires_live_admin_row_from_caller_session(self):
        self.run_child(_ARM + '''
            actor = Identity(user_id=uuid.uuid4(), role=UserRole.admin)
            for label, user in (('missing', None), ('role-user', AdminRow(role='user')),
                                ('disabled', AdminRow(enabled=False)),
                                ('role-upper', AdminRow(role='ADMIN'))):
                db = RecordingSession(user)
                try:
                    asyncio.run(e2e_import_seed.seed_import_configuration(db, actor=actor))
                except RuntimeError:
                    pass
                else:
                    raise AssertionError('user admitted: ' + label)
                assert db.calls == [('get', User, actor.user_id)], (label, db.calls)
            print('stale or non-admin rows rejected after exactly one user read')
        ''')

    def test_seed_writes_configuration_through_caller_session_without_commit_or_import_results(self):
        self.run_child(_ARM + '''
            import e2e_import_seed
            from app.models import ImportBatch, ImportJob, ModelBinding, ModelBindingStatus
            from app.services.imports import embedding_snapshot, recognition
            from app.services.settings import model_providers, model_usage, process_policies
            from e2e_fake_model_app import CHAT_MODEL, EMBEDDING_MODEL
            from e2e_import_transports import _derive_fixture_secrets

            calls = {}

            class Provider:
                id = uuid.uuid4()
                version = 3

            class Revision:
                id = uuid.uuid4()

            class ModelRow:
                def __init__(self, model_id):
                    self.model_id = model_id
                    self.id = uuid.uuid4()

            async def fake_create_provider(db, *, body, actor, gateway):
                calls['provider'] = (db, body, actor, gateway)
                return Provider()

            async def fake_update_price(db, *, provider_model_id, body, actor):
                calls.setdefault('prices', []).append((db, provider_model_id))

            async def fake_current_policy(db, purpose):
                calls['policy'] = (db, purpose)
                return SimpleNamespace(version=7)

            async def fake_patch_policy(db, purpose, body, actor):
                calls['policy_patch'] = (db, purpose, body.model_dump(), actor)

            async def fake_freeze(db, purpose, images, *, review_pipeline=None):
                calls.setdefault('freeze', []).append((db, purpose, images, review_pipeline))

            async def fake_snapshot(db):
                calls.setdefault('snapshot', []).append(db)

            model_providers.create_model_provider = fake_create_provider
            model_usage.update_model_price = fake_update_price
            process_policies.current_policy = fake_current_policy
            process_policies.patch_policy = fake_patch_policy
            recognition._freeze_binding = fake_freeze
            embedding_snapshot.freeze_embedding_binding_snapshot = fake_snapshot

            actor = Identity(user_id=uuid.uuid4(), role=UserRole.admin)
            db = RecordingSession(AdminRow())
            db.revision = Revision()
            rows = [ModelRow(CHAT_MODEL), ModelRow(EMBEDDING_MODEL)]
            db.rows = SimpleNamespace(all=lambda: rows)
            assert asyncio.run(e2e_import_seed.seed_import_configuration(db, actor=actor)) is None

            # The caller session is the only transaction owner: the seed uses the
            # five allowed operations and never commits or opens its own engine.
            assert db.calls == [('get', User, actor.user_id), ('scalar',), ('scalars',),
                                ('add',), ('add',), ('add',), ('flush',)], db.calls
            assert all(isinstance(item, ModelBinding) for item in db.added)
            assert [item.purpose for item in db.added] == [
                'question_layout', 'question_review', 'question_embedding']
            for item in db.added:
                assert item.status is ModelBindingStatus.active and item.is_enabled is True
                assert item.created_by == actor.user_id and item.updated_by == actor.user_id
                assert item.provider_id == Provider.id and item.provider_revision_id == Revision.id
                assert item.config_version == 1
            assert not any(isinstance(item, (ImportJob, ImportBatch)) for item in db.added)

            secrets = _derive_fixture_secrets(holder['grant'])
            provider_db, body, provider_actor, gateway = calls['provider']
            assert provider_db is db and provider_actor is actor and gateway is not None
            assert body.api_key == secrets.model_key and body.api_url == grant['fake_url']
            assert [item for item in calls['prices']] == [
                (db, rows[0].id), (db, rows[1].id)], calls['prices']
            assert calls['policy'] == (db, 'question_review')
            assert calls['policy_patch'] == (
                db, 'question_review', {'version': 7, 'parameters': {'pdf_thinking_level': 'off'}}, actor,
            )
            assert [item for item in calls['freeze']] == [
                (db, 'question_layout', False, None), (db, 'question_review', True, 'mineru-region-v1')]
            assert calls['snapshot'] == [db]

            # Hostile host environment and a poisoned .env never reach the sealed
            # settings or the derived fixture credentials.
            from app.config import settings
            assert settings.MINERU_TOKEN == secrets.mineru_token
            assert settings.MODEL_SECRET_ENCRYPTION_KEY == secrets.fernet_key
            assert settings.ENV == 'testing' and settings.AUTH_BYPASS_FOR_TEST == '0'
            assert 'HOST_POISON' not in repr(settings)
            print('configuration seeded through the caller session without commit or import results')
        ''')

    def test_seed_revalidates_full_scope_after_user_read_before_writes(self):
        self.run_child(_ARM + '''
            actor = Identity(user_id=uuid.uuid4(), role=UserRole.admin)
            for field, value in (('queue', 'other-queue'), ('root', '/other/root'),
                                 ('storage', '/other/storage'), ('run_id', 'f' * 32),
                                 ('fake_port', 18766), ('fake_url', 'http://127.0.0.1:18766/v1')):
                holder['grant'] = grant
                changed = copy.deepcopy(grant)
                changed[field] = value
                db = RecordingSession(AdminRow())
                db.after_get = lambda changed=changed: holder.__setitem__('grant', changed)
                try:
                    asyncio.run(e2e_import_seed.seed_import_configuration(db, actor=actor))
                except RuntimeError:
                    pass
                else:
                    raise AssertionError('changed scope admitted: ' + field)
                # The row is read, then the renewed context is compared before any
                # configuration write; nothing beyond that single read happens.
                assert db.calls == [('get', User, actor.user_id)], (field, db.calls)
                assert db.added == []
            print('full scope revalidated between the user read and the first write')
        ''')

    def test_seed_source_has_no_commit_engine_or_import_result_paths(self):
        tree = ast.parse(SEED.read_text(encoding='utf-8'))
        function = next(node for node in tree.body
                        if isinstance(node, ast.AsyncFunctionDef)
                        and node.name == 'seed_import_configuration')
        self.assertEqual([item.arg for item in function.args.args], ['db'])
        self.assertEqual([item.arg for item in function.args.kwonlyargs], ['actor'])
        self.assertIsNone(function.args.vararg)
        self.assertIsNone(function.args.kwarg)

        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
        attributes = {node.func.attr for node in calls if isinstance(node.func, ast.Attribute)}
        self.assertFalse(attributes & {'commit', 'rollback', 'begin', 'execute', 'connection'})
        names = {node.func.id for node in calls if isinstance(node.func, ast.Name)}
        self.assertFalse(names & {'create_engine', 'create_async_engine'})

        session_methods = {node.func.attr for node in calls
                           if isinstance(node.func, ast.Attribute)
                           and isinstance(node.func.value, ast.Name)
                           and node.func.value.id == 'db'}
        self.assertEqual(session_methods, {'get', 'scalar', 'scalars', 'add', 'flush'})

        source = SEED.read_text(encoding='utf-8')
        for forbidden in ('ImportJob', 'ImportBatch', 'ImportBatchItem', 'ProcessingArtifact',
                          'File('):
            self.assertNotIn(forbidden, source)

        module_imports = [node for node in tree.body
                          if isinstance(node, (ast.Import, ast.ImportFrom))]
        self.assertTrue(all(isinstance(node, ast.ImportFrom)
                            and node.module == '__future__' for node in module_imports))


if __name__ == '__main__':
    unittest.main()
