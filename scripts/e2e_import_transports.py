"""Cooperative, transport-only fixtures for an owned import E2E process.

Import is inert. Installation requires the canonical live backend authority and
already sealed settings. This is not a security boundary against arbitrary code
in the same process, and does not install or configure an owner, seed or guard.
The MinerU fixture supports only one initial four-request cycle for one PDF.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from functools import partial
import hashlib
import hmac
import json
from types import MappingProxyType


@dataclass(frozen=True, repr=False)
class FixtureSecrets:
    model_key: str
    mineru_token: str
    fernet_key: str


def _derive_fixture_secrets(grant: dict) -> FixtureSecrets:
    """Derive shared fixture credentials, not authority, from private resources."""
    capability = grant['capability']
    material = (bytes.fromhex(capability['postgres']['password'])
                + bytes.fromhex(capability['redis']['password']))
    scope = (grant['run_id'] + ':' + capability['ownership_nonce']).encode('ascii')

    def derive(domain: bytes) -> bytes:
        return hmac.new(material, b'math-agent:e2e-import-fixture:v1:' + domain + b'\0' + scope,
                        hashlib.sha256).digest()

    return FixtureSecrets(model_key=derive(b'model').hex(), mineru_token=derive(b'mineru').hex(),
                          fernet_key=base64.urlsafe_b64encode(derive(b'fernet')).decode('ascii'))


def _scope_digest(grant: dict) -> bytes:
    stable = {key: value for key, value in grant.items()
              if key not in ('authorized_action', 'lifecycle_phase')}
    return hashlib.sha256(json.dumps(stable, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=True, allow_nan=False).encode('ascii')).digest()


_installed = False


def install_import_transports() -> None:
    """Install the two narrow fixture seams after an owned bootstrap, once only."""
    global _installed
    import e2e_backend as backend

    def reject() -> None:
        raise RuntimeError('E2E_IMPORT_TRANSPORT: unauthorized or changed context') from None

    # Authorization and the endpoint alias check precede importing consumers or
    # building fixture materials, even when a second installation is attempted.
    grant = backend.require_backend_context()
    purpose = backend._PURPOSE
    if (purpose not in ('setup', 'api', 'worker')
            or grant.get('fake_cases') not in ('import_pipeline', 'import_worker_takeover')
            or grant.get('metadata') is not False or grant.get('auth_bypass') != '0'):
        reject()
    case = grant['fake_cases']
    port = grant.get('fake_port')
    if (type(port) is not int or not 1 <= port <= 65535
            or grant.get('fake_url') != f'http://127.0.0.1:{port}/v1'
            or ('127.0.0.1', port) in ((grant.get('db_host'), grant.get('db_port')),
                                      (grant.get('redis_host'), grant.get('redis_port')))):
        reject()

    from app import _isolated_settings
    sealed = _isolated_settings.current()
    if type(sealed) is not MappingProxyType or sealed != backend._settings(grant):
        reject()
    if _installed:
        reject()
    digest = _scope_digest(grant)
    endpoint = grant['fake_url']
    secrets = _derive_fixture_secrets(grant)

    import httpx
    from app.clients.provider_targets import ValidatedTarget
    from app.services.settings import model_providers, provider_transport
    from e2e_fake_model_app import make_model_app
    from e2e_import_fixture import build_import_fixture

    original_model = model_providers.PinnedAsyncHTTPTransport
    if (not isinstance(original_model, type) or original_model.__module__ != provider_transport.__name__
            or original_model.__name__ != 'PinnedAsyncHTTPTransport'
            or not issubclass(original_model, httpx.AsyncBaseTransport)
            or getattr(original_model.__init__, '__globals__', None) is not vars(provider_transport)
            or getattr(original_model.handle_async_request, '__globals__', None) is not vars(provider_transport)
            or getattr(original_model.__init__, '__qualname__', None) != 'PinnedAsyncHTTPTransport.__init__'
            or getattr(original_model.handle_async_request, '__qualname__', None)
            != 'PinnedAsyncHTTPTransport.handle_async_request'):
        reject()

    dispatcher = None
    original_runner = None
    runner = None
    model_factory = None
    takeover = None

    def live() -> None:
        renewed = backend.require_backend_context()
        if (backend._PURPOSE != purpose or _scope_digest(renewed) != digest
                or _isolated_settings.current() is not sealed
                or sealed != backend._settings(renewed)
                or model_providers.PinnedAsyncHTTPTransport is not model_factory
                or (dispatcher is not None and dispatcher._RUNNERS.get('mineru') is not runner)):
            reject()

    def check_target(target) -> None:
        if type(target) not in (ValidatedTarget, model_providers.ResolvedProviderTarget):
            reject()
        if (type(target.api_url) is not str or target.api_url != endpoint
                or type(target.hostname) is not str or target.hostname != '127.0.0.1'
                or type(target.port) is not int or target.port != port
                or type(target.addresses) is not tuple or target.addresses != ('127.0.0.1',)
                or type(target.addresses[0]) is not str):
            reject()
        if (type(target) is ValidatedTarget and
                (target.target_id is not None or target.auth_mode != 'bearer'
                 or target.deployment_config is not None
                 or target.allowed_operations != ('models', 'embedding', 'chat'))):
            reject()

    fixture = build_import_fixture()
    app = make_model_app(secrets.model_key, seed=fixture.model_seed,
                         review_scenario='second_needs_review',
                         embedding_failures=1 if purpose == 'worker' and case == 'import_pipeline' else 0)
    routes = {endpoint + '/models': 'GET', endpoint + '/chat/completions': 'POST',
              endpoint + '/embeddings': 'POST'}

    class ModelTransport(httpx.AsyncBaseTransport):
        def __init__(self, target):
            live()
            check_target(target)
            self._target = target
            self._delegate = httpx.ASGITransport(app=app)

        async def handle_async_request(self, request):
            live()
            check_target(self._target)
            if routes.get(str(request.url)) != request.method:
                reject()
            response = await self._delegate.handle_async_request(request)
            if case == 'import_worker_takeover' and purpose == 'worker' and str(request.url) == endpoint + '/embeddings':
                from e2e_import_takeover import embedding_payload, require_import_takeover
                current = require_import_takeover()
                if current is not takeover:
                    reject()
                encoded = await response.aread()
                live()
                # Synchronous by design: only A's own event loop is paused,
                # after the real in-memory fixture produced and validated 200.
                return current.embedding_response(request, response, embedding_payload(encoded))
            return response

        async def aclose(self):
            await self._delegate.aclose()

    model_factory = ModelTransport

    if purpose == 'worker':
        from app.pipeline.mineru_client import MinerUClient
        from app.services.imports.stages import mineru as mineru_stage
        from app.tasks.import_pipeline import dispatcher as worker_dispatcher
        from e2e_fake_mineru import FixtureMinerU

        dispatcher = worker_dispatcher
        original_runner = mineru_stage.run_mineru
        if (dispatcher._RUNNERS.get('mineru') is not original_runner
                or getattr(original_runner, '__globals__', None) is not vars(mineru_stage)
                or getattr(original_runner, '__qualname__', None) != 'run_mineru'):
            reject()
        from app.config import settings
        fake = FixtureMinerU(secrets.mineru_token,
                            pdf_sha256=hashlib.sha256(fixture.pdf_bytes).hexdigest(),
                            archive=fixture.archive_bytes, model_version=settings.MINERU_MODEL_VERSION,
                            filename_mode='fd_basename')

        class Resolver:
            async def resolve(self, hostname, port):
                live()
                return await fake.resolve(hostname, port)

        class MinerTransport(httpx.AsyncBaseTransport):
            def __init__(self, target):
                live()
                self._delegate = fake.transport_factory(target)

            async def handle_async_request(self, request):
                live()
                return await self._delegate.handle_async_request(request)

            async def aclose(self):
                await self._delegate.aclose()

        client = MinerUClient(base_url=fake.BASE_URL, token=secrets.mineru_token,
                              model_version=settings.MINERU_MODEL_VERSION,
                              resolver=Resolver(), transport_factory=MinerTransport)
        runner = partial(original_runner, client=client)

    # Recheck after preparation and before touching either seam. Roll back only
    # our own assignment if the second mutation or a final check fails.
    renewed = backend.require_backend_context()
    if (backend._PURPOSE != purpose or _scope_digest(renewed) != digest
            or _isolated_settings.current() is not sealed or sealed != backend._settings(renewed)
            or model_providers.PinnedAsyncHTTPTransport is not original_model
            or (dispatcher is not None and dispatcher._RUNNERS.get('mineru') is not original_runner)):
        reject()
    try:
        model_providers.PinnedAsyncHTTPTransport = model_factory
        if dispatcher is not None:
            dispatcher._RUNNERS['mineru'] = runner
        live()
        if case == 'import_worker_takeover' and purpose == 'worker':
            from e2e_import_takeover import install_import_takeover
            takeover = install_import_takeover(live=live)
        live()
        _installed = True
    except BaseException:
        try:
            if takeover is not None:
                from e2e_import_takeover import rollback_import_takeover
                rollback_import_takeover(takeover)
        finally:
            if dispatcher is not None and dispatcher._RUNNERS.get('mineru') is runner:
                dispatcher._RUNNERS['mineru'] = original_runner
            if model_providers.PinnedAsyncHTTPTransport is model_factory:
                model_providers.PinnedAsyncHTTPTransport = original_model
        raise
