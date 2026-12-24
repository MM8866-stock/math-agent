"""Transport-helper contracts only; no live owner, network, database or browser."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest

from tests.offline_fork_runner import ModuleChildPrefetcher, run_isolated_python

REPO = Path(__file__).resolve().parents[2]
_PREFETCHER = ModuleChildPrefetcher(__file__)
if "pytest" in sys.modules:
    _prefetch_transport_children = _PREFETCHER.pytest_fixture()


def _execute_transport_child(body: str):
    prelude = f"""
import base64
import copy
from dataclasses import FrozenInstanceError
import importlib
import inspect
import json
import os
from pathlib import Path
import socket
import sys
sys.path[:0] = [{str(REPO / 'backend')!r}, {str(REPO / 'scripts')!r}]
def deny_mutation_and_network(event, args):
    if event in ('socket.connect', 'socket.bind', 'socket.getaddrinfo', 'subprocess.Popen',
                 'os.system', 'os.fork', 'os.mkdir', 'os.remove', 'os.rmdir', 'os.rename'):
        raise AssertionError('operational_io_forbidden')
    if event == 'open':
        mode, flags = args[1], args[2]
        if (isinstance(mode, str) and any(value in mode for value in 'wax+')) or (
            isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)):
            raise AssertionError('filesystem_write_forbidden')
sys.addaudithook(deny_mutation_and_network)
"""
    with tempfile.TemporaryDirectory(prefix="mathagent-import-transport-unit-") as directory:
        environment = {
            "PATH": "/usr/bin:/bin", "HOME": directory, "TMPDIR": directory,
            "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
            # Untrusted environment values must not authorize installation.
            "ENV": "testing", "AUTH_BYPASS_FOR_TEST": "1",
            "E2E_FAKE_CASES": "import_pipeline",
        }
        return run_isolated_python(
            textwrap.dedent(prelude) + "\n" + textwrap.dedent(body),
            cwd=directory, env=environment, timeout=30,
        )


def _child(body: str) -> dict:
    result = _PREFETCHER.run_cached((body,), lambda: _execute_transport_child(body))
    if result.returncode:
        raise AssertionError("Private unit child failed:\n" + result.stdout + result.stderr)
    return json.loads(result.stdout)


# The following layer deliberately simulates ONLY the context supplier/settings
# comparison. It uses the existing generic test seal, never arm_e2e or a forged
# supervisor. Real settings, gateway, model app, geometry and clients remain real.
# A later owned round must prove the actual supervisor/bootstrap authority chain.
_SIMULATED_CONTEXT = r'''
import asyncio
from dataclasses import replace
from types import SimpleNamespace
import e2e_backend as backend
import e2e_import_transports as module
from app import _isolated_settings as isolated
_GRANT = {'run_id': 'a' * 32, 'capability': {
    'ownership_nonce': 'b' * 64, 'postgres': {'password': 'c' * 64}, 'redis': {'password': 'd' * 64}},
    'fake_cases': 'import_pipeline', 'fake_port': 19090, 'fake_url': 'http://127.0.0.1:19090/v1',
    'metadata': False, 'auth_bypass': '0', 'db_host': '127.0.0.1', 'db_port': 1,
    'redis_host': '127.0.0.1', 'redis_port': 2}
secrets = module._derive_fixture_secrets(_GRANT)
VALUES = {
    'POSTGRES_USER': 'unused', 'POSTGRES_PASSWORD': 'unused', 'POSTGRES_DB': 'questionbank',
    'DATABASE_URL_SYNC': 'postgresql+psycopg2://unused:unused@127.0.0.1:1/questionbank',
    'DATABASE_URL_ASYNC': 'postgresql+asyncpg://unused:unused@127.0.0.1:1/questionbank',
    'REDIS_URL': 'redis://127.0.0.1:1/15', 'STORAGE_ROOT': str(Path.cwd() / 'never-created-storage'),
    'JWT_SECRET': 'unit-only-not-production-secret' * 2, 'AUTH_BYPASS_FOR_TEST': '0', 'ENV': 'test',
    'MODEL_HUB_SPLIT_REDIS_URL': 'redis://127.0.0.1:1/15',
    'MODEL_HUB_SPLIT_REDIS_PREFIX': 'unit-only-import-transports',
    'MODEL_SECRET_ENCRYPTION_KEY': secrets.fernet_key,
}
isolated.arm(VALUES)
backend._PURPOSE = 'api'
def context_supplier():
    return copy.deepcopy(_GRANT)
backend.require_backend_context = context_supplier
backend._settings = lambda supplied: dict(VALUES)
def offline_gateway():
    from app.services.settings import model_providers
    gateway = model_providers.get_model_http_gateway()
    # 安装的是全局 HTTP 工厂，网关无法据此判断是模拟请求。离线用例不写用量库。
    gateway._call_record_session_factory = None
    return gateway

def rejected(call):
    try:
        call()
    except RuntimeError:
        return
    raise AssertionError('operation_was_not_rejected')
'''


class ImportTransportOfflineTests(unittest.TestCase):
    def test_cold_import_has_no_configuration_consumer_or_installation_side_effect(self):
        result = _child("""
module = importlib.import_module('e2e_import_transports')
assert str(inspect.signature(module.install_import_transports)).startswith('()')
assert 'app.config' not in sys.modules
assert 'app.database' not in sys.modules
assert 'app.services.settings.model_providers' not in sys.modules
assert 'app.tasks.import_pipeline.dispatcher' not in sys.modules
print(json.dumps({'cold_import': True}))
""")
        self.assertEqual(result, {"cold_import": True})

    def test_direct_entry_and_caller_supplied_authority_remain_closed(self):
        result = _child("""
module = importlib.import_module('e2e_import_transports')
try:
    module.install_import_transports()
except RuntimeError:
    pass
else:
    raise AssertionError('direct_entry_was_authorized')
for kwargs in ({'purpose': 'worker'}, {'grant': {}}, {'purpose': 'setup', 'grant': {}}):
    try:
        module.install_import_transports(**kwargs)
    except TypeError:
        pass
    else:
        raise AssertionError('caller_authority_accepted')
assert 'app.config' not in sys.modules
assert 'app.services.settings.model_providers' not in sys.modules
print(json.dumps({'direct_entry_closed': True}))
""")
        self.assertEqual(result, {"direct_entry_closed": True})

    def test_private_credential_domains_are_stable_distinct_scope_bound_and_redacted(self):
        result = _child("""
module = importlib.import_module('e2e_import_transports')
grant = {'run_id': 'a' * 32, 'capability': {
    'ownership_nonce': 'b' * 64, 'postgres': {'password': 'c' * 64}, 'redis': {'password': 'd' * 64}}}
first = module._derive_fixture_secrets(grant)
fields = ('model_key', 'mineru_token', 'fernet_key')
values = tuple(getattr(first, field) for field in fields)
assert all(isinstance(value, str) and value for value in values)
assert len(set(values)) == 3
assert len(base64.urlsafe_b64decode(first.fernet_key)) == 32
assert not any(value in repr(first) + str(first) for value in values)
for role in ('setup', 'api', 'worker'):
    other = copy.deepcopy(grant)
    other['purpose'] = role
    other['capability']['purpose'] = role
    assert tuple(getattr(module._derive_fixture_secrets(other), field) for field in fields) == values
for path in (('run_id',), ('capability', 'ownership_nonce'),
             ('capability', 'postgres', 'password'), ('capability', 'redis', 'password')):
    other = copy.deepcopy(grant)
    target = other
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = 'e' * len(target[path[-1]])
    changed = module._derive_fixture_secrets(other)
    assert all(getattr(changed, field) != getattr(first, field) for field in fields)
try:
    first.model_key = 'changed'
except FrozenInstanceError:
    pass
else:
    raise AssertionError('credential_record_is_mutable')
assert 'app.config' not in sys.modules
print(json.dumps({'domain_derivation': True}))
""")
        self.assertEqual(result, {"domain_derivation": True})

    def test_simulated_admission_rejects_wrong_case_role_alias_and_unsealed_values_before_consumers(self):
        result = _child(_SIMULATED_CONTEXT + r'''
original = copy.deepcopy(_GRANT)
for key, value in (('fake_cases', 'plain_with_source_tag'), ('metadata', True), ('auth_bypass', '1'),
                   ('fake_port', 0), ('fake_url', _GRANT['fake_url'] + '/'),
                   ('db_port', 19090), ('redis_port', 19090)):
    _GRANT.clear()
    _GRANT.update(copy.deepcopy(original))
    _GRANT[key] = value
    rejected(module.install_import_transports)
    assert 'app.services.settings.model_providers' not in sys.modules
_GRANT.clear()
_GRANT.update(original)
for role in (None, 'frontend', 'unknown'):
    backend._PURPOSE = role
    rejected(module.install_import_transports)
backend._PURPOSE = 'api'
original_current = isolated.current
isolated.current = lambda: None
rejected(module.install_import_transports)
isolated.current = original_current
backend._settings = lambda supplied: dict(VALUES, ENV='different')
rejected(module.install_import_transports)
assert 'app.config' not in sys.modules
assert not module._installed
print(json.dumps({'admission_rejected': True}))
''')
        self.assertEqual(result, {"admission_rejected": True})

    def test_real_gateway_uses_installed_global_factory_across_fresh_event_loops_without_database_usage(self):
        result = _child(_SIMULATED_CONTEXT + r'''
module.install_import_transports()
from app.services.settings import model_providers
from e2e_fake_model_app import CHAT_MODEL, EMBEDDING_MODEL
factory = model_providers.PinnedAsyncHTTPTransport
assert factory.__name__ == 'ModelTransport'
gateway = offline_gateway()
import ast
import io
import zipfile
import e2e_import_fixture as materials
from app.services.imports.mineru_layout_adapter import adapt_mineru_layout, label_leaves
from app.services.imports.layout_labels import manifest_from_block_labels
from app.services.imports.layout_labels_v6 import V6_SOURCE_COMPLETE_INSTRUCTION
from app.services.imports.layout_text_semantics import binding_text
fixture = materials.build_import_fixture()
with zipfile.ZipFile(io.BytesIO(fixture.archive_bytes)) as archive:
    layout = json.loads(archive.read('layout.json'))
leaves = label_leaves(adapt_mineru_layout(layout, fixture.pdf_bytes))
layout_path = Path(materials.__file__).parent.parent / 'backend/app/services/imports/stages/layout.py'
selected = [node for node in ast.parse(layout_path.read_text(encoding='utf-8')).body
            if isinstance(node, ast.FunctionDef) and node.name in ('_label_blocks_payload', '_layout_content')]
assert len(selected) == 2
namespace = {'json': json, 'base64': base64, 'binding_text': binding_text}
exec(compile(ast.Module(body=selected, type_ignores=[]), str(layout_path), 'exec'), namespace)
messages = [{'role': 'system', 'content': V6_SOURCE_COMPLETE_INSTRUCTION}, {'role': 'user', 'content': [
    {'type': 'text', 'text': namespace['_label_blocks_payload'](leaves, max_chars=100000, text_bindings=True)},
    *namespace['_layout_content']([fixture.page_png])]}]
layout_config = json.loads(fixture.layout_config_json)
async def exercise():
    models = await gateway.list_models(api_url=_GRANT['fake_url'], api_key=secrets.model_key, timeout_seconds=2)
    assert models.status == 'success'
    assert {value.id for value in models.models} == {CHAT_MODEL, EMBEDDING_MODEL}
    vectors = await gateway.embed(api_url=_GRANT['fake_url'], api_key=secrets.model_key,
        model=EMBEDDING_MODEL, input_texts=['first unit input', 'different unit input'],
        dimensions=1024, encoding_format='float', timeout_seconds=2)
    assert len(vectors['data']) == 2
    assert all(len(value['embedding']) == 1024 for value in vectors['data'])
    assert vectors['data'][0]['embedding'] != vectors['data'][1]['embedding']
    reply = await gateway.chat(api_url=_GRANT['fake_url'], api_key=secrets.model_key,
        model=CHAT_MODEL, messages=messages, timeout_seconds=2)
    labelled = json.loads(reply['choices'][0]['message']['content'])
    manifest, extras = manifest_from_block_labels(labelled, leaves,
        label_schema_version=layout_config['label_schema_version'],
        label_contract_version=layout_config['label_contract_version'])
    assert manifest is not None and len(manifest['questions']) == 2, extras.get('invalid_reason')
    return [value['embedding'] for value in vectors['data']]
assert asyncio.run(exercise()) == asyncio.run(exercise())
rejected(module.install_import_transports)
assert model_providers.PinnedAsyncHTTPTransport is factory
print(json.dumps({'real_gateway': True, 'event_loops': 2, 'database_usage_tested': False}))
''')
        self.assertEqual(result, {"real_gateway": True, "event_loops": 2, "database_usage_tested": False})

    def test_both_real_target_types_and_complete_request_urls_are_strictly_registered(self):
        result = _child(_SIMULATED_CONTEXT + r'''
module.install_import_transports()
import httpx
from app.clients.provider_targets import ValidatedTarget
from app.services.settings import model_providers
factory = model_providers.PinnedAsyncHTTPTransport
good = model_providers.ResolvedProviderTarget(_GRANT['fake_url'], '127.0.0.1', 19090, ('127.0.0.1',))
expanded = ValidatedTarget(api_url=good.api_url, hostname=good.hostname, port=good.port,
    addresses=good.addresses, target_id=None, auth_mode='bearer',
    allowed_operations=('models', 'embedding', 'chat'), deployment_config=None)
for target in (good, expanded):
    transport = factory(target)
    async def allowed():
        request = httpx.Request('GET', good.api_url + '/models',
                               headers={'Authorization': 'Bearer ' + secrets.model_key})
        response = await transport.handle_async_request(request)
        assert response.status_code == 200
        await response.aclose()
    asyncio.run(allowed())
for target in (object(), SimpleNamespace(api_url=good.api_url, hostname=good.hostname,
                                        port=good.port, addresses=good.addresses),
               replace(good, api_url=good.api_url + '/'), replace(good, hostname='localhost'),
               replace(good, port=True), replace(good, addresses=['127.0.0.1']),
               replace(good, addresses=('127.0.0.2',)), replace(expanded, target_id='other'),
               replace(expanded, auth_mode='none'), replace(expanded, deployment_config={}),
               replace(expanded, allowed_operations=('chat',))):
    rejected(lambda: factory(target))
async def deny_paths():
    for method, url in (('POST', good.api_url + '/models'), ('GET', good.api_url + '/models?x=1'),
                        ('GET', good.api_url + '/models/'), ('GET', 'http://127.0.0.1:19091/v1/models'),
                        ('POST', good.api_url + '/unknown')):
        transport = factory(good)
        try:
            await transport.handle_async_request(httpx.Request(method, url))
        except RuntimeError:
            pass
        else:
            raise AssertionError('unregistered_request_was_accepted')
asyncio.run(deny_paths())
print(json.dumps({'target_and_url_registration': True}))
''')
        self.assertEqual(result, {"target_and_url_registration": True})

    def test_existing_transports_recheck_scope_role_seal_revocation_and_external_seam_changes(self):
        result = _child(_SIMULATED_CONTEXT + r'''
module.install_import_transports()
import httpx
from app.services.settings import model_providers
factory = model_providers.PinnedAsyncHTTPTransport
good = model_providers.ResolvedProviderTarget(_GRANT['fake_url'], '127.0.0.1', 19090, ('127.0.0.1',))
held = factory(good)
async def request():
    return await held.handle_async_request(httpx.Request('GET', good.api_url + '/models',
        headers={'Authorization': 'Bearer ' + secrets.model_key}))
def blocked():
    rejected(lambda: factory(good))
    rejected(lambda: asyncio.run(request()))
_GRANT['authorized_action'] = 'check_backend'
_GRANT['lifecycle_phase'] = 'ready'
assert asyncio.run(request()).status_code == 200
_GRANT['capability']['ownership_nonce'] = 'f' * 64
blocked()
_GRANT['capability']['ownership_nonce'] = 'b' * 64
backend._PURPOSE = 'worker'
blocked()
backend._PURPOSE = 'api'
old_current = isolated.current
isolated.current = lambda: dict(VALUES)
blocked()
isolated.current = old_current
backend.require_backend_context = lambda: (_ for _ in ()).throw(RuntimeError('unit_revoked'))
blocked()
backend.require_backend_context = context_supplier
foreign = object()
model_providers.PinnedAsyncHTTPTransport = foreign
blocked()
assert model_providers.PinnedAsyncHTTPTransport is foreign
print(json.dumps({'revalidation': True}))
''')
        self.assertEqual(result, {"revalidation": True})

    def test_preexisting_or_preparation_time_foreign_model_seams_are_not_replaced(self):
        result = _child(_SIMULATED_CONTEXT + r'''
from app.services.settings import model_providers
original = model_providers.PinnedAsyncHTTPTransport
foreign = object()
model_providers.PinnedAsyncHTTPTransport = foreign
rejected(module.install_import_transports)
assert model_providers.PinnedAsyncHTTPTransport is foreign
model_providers.PinnedAsyncHTTPTransport = original
import e2e_import_fixture as materials
build = materials.build_import_fixture
def changing_build():
    value = build()
    model_providers.PinnedAsyncHTTPTransport = foreign
    return value
materials.build_import_fixture = changing_build
rejected(module.install_import_transports)
assert model_providers.PinnedAsyncHTTPTransport is foreign
assert not module._installed
print(json.dumps({'foreign_seams_preserved': True}))
''')
        self.assertEqual(result, {"foreign_seams_preserved": True})

    def test_failed_final_check_rolls_back_only_own_assignment(self):
        result = _child(_SIMULATED_CONTEXT + r'''
from app.services.settings import model_providers
original = model_providers.PinnedAsyncHTTPTransport
calls = 0
def revoked_at_commit():
    global calls
    calls += 1
    if calls == 3:
        raise RuntimeError('unit_revoked_at_commit')
    return copy.deepcopy(_GRANT)
backend.require_backend_context = revoked_at_commit
rejected(module.install_import_transports)
assert calls == 3
assert model_providers.PinnedAsyncHTTPTransport is original
assert not module._installed
print(json.dumps({'own_assignment_rolled_back': True}))
''')
        self.assertEqual(result, {"own_assignment_rolled_back": True})

    def test_setup_and_api_leave_the_original_worker_runner_untouched(self):
        for purpose in ("setup", "api"):
            with self.subTest(purpose=purpose):
                result = _child(_SIMULATED_CONTEXT + f"\nbackend._PURPOSE = {purpose!r}\n" + r'''
module.install_import_transports()
from app.tasks.import_pipeline import dispatcher
from app.services.imports.stages import mineru
assert dispatcher._RUNNERS['mineru'] is mineru.run_mineru
print(json.dumps({'worker_runner_untouched': True}))
''')
                self.assertEqual(result, {"worker_runner_untouched": True})

    def test_worker_partial_and_live_wrapped_four_http_boundaries_without_stage_database_execution(self):
        result = _child(_SIMULATED_CONTEXT + r'''
backend._PURPOSE = 'worker'
module.install_import_transports()
from functools import partial
import httpx
from app.config import settings
from app.pipeline.mineru_client import MinerUClient
from app.services.imports.stages import mineru
from app.services.safe_http import resolve_public_https_target
from app.tasks.import_pipeline import dispatcher
from e2e_import_fixture import build_import_fixture
fixture = build_import_fixture()
runner = dispatcher._RUNNERS['mineru']
assert isinstance(runner, partial) and runner.func is mineru.run_mineru
assert set(runner.keywords) == {'client'}
client = runner.keywords['client']
assert type(client) is MinerUClient
async def exchange(method, url, **kwargs):
    target = await resolve_public_https_target(url, resolver=client._resolver)
    transport = client._transport_factory(target)
    async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False) as wire:
        return await wire.request(method, url, **kwargs)
async def four_boundaries():
    response = await exchange('POST', client.base_url + '/api/v4/file-urls/batch',
        headers={'Authorization': 'Bearer ' + secrets.mineru_token},
        json={'files': [{'name': '7', 'is_ocr': True}], 'model_version': settings.MINERU_MODEL_VERSION})
    assert response.status_code == 200
    batch = response.json()['data']
    uploaded = await exchange('PUT', batch['file_urls'][0], content=fixture.pdf_bytes)
    assert uploaded.status_code == 200
    polled = await exchange('GET', client.base_url + '/api/v4/extract-results/batch/' + batch['batch_id'],
        headers={'Authorization': 'Bearer ' + secrets.mineru_token})
    assert polled.status_code == 200
    result = polled.json()['data']['extract_result'][0]
    assert result['state'] == 'done'
    downloaded = await exchange('GET', result['full_zip_url'])
    assert downloaded.status_code == 200 and downloaded.content == fixture.archive_bytes
asyncio.run(four_boundaries())
# Existing resolver and held transport must both fail BEFORE reaching a fixture
# whose single four-request state machine has now finished.
async def held_transport():
    target = await resolve_public_https_target(client.base_url + '/api/v4/file-urls/batch',
                                               resolver=client._resolver)
    return client._transport_factory(target)
held = asyncio.run(held_transport())
backend.require_backend_context = lambda: (_ for _ in ()).throw(RuntimeError('unit_revoked'))
for call in (lambda: asyncio.run(client._resolver.resolve('mineru.fixture.invalid', 443)),
             lambda: asyncio.run(held.handle_async_request(httpx.Request('GET',
                 'https://archive.fixture.invalid/result.zip')))):
    try:
        call()
    except RuntimeError as error:
        assert str(error) == 'unit_revoked'
    else:
        raise AssertionError('held_mineru_wrapper_ignored_revocation')
backend.require_backend_context = context_supplier
foreign = object()
dispatcher._RUNNERS['mineru'] = foreign
rejected(lambda: asyncio.run(client._resolver.resolve('mineru.fixture.invalid', 443)))
assert dispatcher._RUNNERS['mineru'] is foreign
print(json.dumps({'worker_partial': True, 'wrapped_http_boundaries': 4,
                  'run_mineru_or_database_executed': False}))
''')
        self.assertEqual(result, {"worker_partial": True, "wrapped_http_boundaries": 4,
                                  "run_mineru_or_database_executed": False})

    def test_worker_second_assignment_failure_restores_model_without_changing_runner(self):
        result = _child(_SIMULATED_CONTEXT + r'''
backend._PURPOSE = 'worker'
from app.services.settings import model_providers
from app.services.imports.stages import mineru
from app.tasks.import_pipeline import dispatcher
original_model = model_providers.PinnedAsyncHTTPTransport
original_runner = mineru.run_mineru
class RejectAssignments(dict):
    def __setitem__(self, key, value):
        raise RuntimeError('unit_second_assignment_failed')
registry = RejectAssignments(dispatcher._RUNNERS)
dispatcher._RUNNERS = registry
rejected(module.install_import_transports)
assert model_providers.PinnedAsyncHTTPTransport is original_model
assert dispatcher._RUNNERS is registry and registry['mineru'] is original_runner
assert not module._installed
print(json.dumps({'second_assignment_rolled_back': True}))
''')
        self.assertEqual(result, {"second_assignment_rolled_back": True})

    def test_worker_install_budgets_exactly_one_embedding_503_for_the_real_client(self):
        result = _child(_SIMULATED_CONTEXT + "\nbackend._PURPOSE = 'worker'\n" + r'''
module.install_import_transports()
from app.clients.embedding import EmbeddingClient, EmbeddingClientConfig, EmbeddingError
from app.services.settings import model_providers
from e2e_fake_model_app import EMBEDDING_MODEL
assert model_providers.PinnedAsyncHTTPTransport.__name__ == 'ModelTransport'
client = EmbeddingClient(config=EmbeddingClientConfig(
    api_url=_GRANT['fake_url'], api_key=secrets.model_key, model_name=EMBEDDING_MODEL,
    api_path='/embeddings', max_input_tokens=4096, batch_token_budget=4096, batch_size=8,
    max_concurrency=1, timeout_seconds=5.0, max_attempts=1),
    gateway=offline_gateway())
async def exercise():
    try:
        await client.embed(['owned retry unit input'])
    except EmbeddingError as error:
        failure = {'code': error.code, 'retryable': error.retryable, 'message': str(error)}
    else:
        raise AssertionError('single_attempt_client_did_not_fail')
    vectors = await client.embed(['owned retry unit input'])
    return failure, vectors
failure, vectors = asyncio.run(exercise())
assert failure == {'code': 'EMBEDDING_REQUEST_FAILED', 'retryable': True,
                   'message': 'embedding HTTP 503'}, failure
assert len(vectors) == 1 and len(vectors[0]) == 1024
print(json.dumps({'code': failure['code'], 'retryable': failure['retryable'],
                  'vectors': len(vectors), 'dimensions': len(vectors[0])}))
''')
        self.assertEqual(result, {"code": "EMBEDDING_REQUEST_FAILED", "retryable": True,
                                  "vectors": 1, "dimensions": 1024})

    def test_setup_and_api_installs_never_budget_an_embedding_failure(self):
        body = r'''
module.install_import_transports()
from app.clients.embedding import EmbeddingClient, EmbeddingClientConfig, EmbeddingError
from app.services.settings import model_providers
from e2e_fake_model_app import EMBEDDING_MODEL
assert model_providers.PinnedAsyncHTTPTransport.__name__ == 'ModelTransport'
client = EmbeddingClient(config=EmbeddingClientConfig(
    api_url=_GRANT['fake_url'], api_key=secrets.model_key, model_name=EMBEDDING_MODEL,
    api_path='/embeddings', max_input_tokens=4096, batch_token_budget=4096, batch_size=8,
    max_concurrency=1, timeout_seconds=5.0, max_attempts=1),
    gateway=offline_gateway())
async def exercise():
    try:
        vectors = await client.embed(['owned api unit input'])
    except EmbeddingError as error:
        raise AssertionError('unexpected embedding failure: ' + error.code)
    return len(vectors), len(vectors[0])
count, dimensions = asyncio.run(exercise())
assert (count, dimensions) == (1, 1024), (count, dimensions)
print(json.dumps({'vectors': count, 'dimensions': dimensions}))
'''
        for purpose in ("setup", "api"):
            with self.subTest(purpose=purpose):
                result = _child(_SIMULATED_CONTEXT + f"\nbackend._PURPOSE = {purpose!r}\n" + body)
                self.assertEqual(result, {"vectors": 1, "dimensions": 1024})
