"""Explicit, single-pair permissions for the real owned import producers.

Cold import is inert: no application/configuration import, ambient grant, fixture
material, or filesystem change. Installation is cooperative Python adaptation,
not a native-code sandbox. Production functions retain their own validation,
bytes, ORM bookkeeping, deletion decisions, and call counts.
"""
from __future__ import annotations

from functools import wraps
import os
import sys
import threading
from types import FunctionType, MappingProxyType


_INSTALLED = False
_INSTALL_LOCK = threading.RLock()
_STORE_ALIASES = (
    'app.services.imports.stages.layout',
    'app.services.imports.question_source_bundle_io',
    'app.services.imports.recognition_execution',
    'app.services.imports.recognition_eval',
    'app.services.questions.source_review',
    'app.services.zjw.question_llm',
)


def _reject() -> None:
    raise RuntimeError('E2E_ARTIFACT_PERMIT: unauthorized or changed context') from None


def _original(module, name: str):
    function = getattr(module, name, None)
    if (type(function) is not FunctionType or function.__module__ != module.__name__
            or function.__qualname__ != name or function.__globals__ is not vars(module)
            or function.__code__.co_name != name
            or os.path.abspath(function.__code__.co_filename) != os.path.abspath(module.__file__)):
        _reject()
    return function


def install_artifact_permissions() -> None:
    """Install only after a canonical api/worker bootstrap and settings seal."""
    global _INSTALLED
    import e2e_backend as backend
    import e2e_storage_guard as storage_guard

    with _INSTALL_LOCK:
        # Check authority before importing any application consumer, even on a
        # repeated/rejected attempt. Never grant authority from a supplied path.
        grant = backend.require_backend_context()
        purpose = backend._PURPOSE
        guard = storage_guard._INSTALLED
        if (purpose not in ('api', 'worker') or grant.get('purpose') != purpose
                or grant.get('fake_cases') not in ('import_pipeline', 'import_worker_takeover')
                or grant.get('metadata') is not False or grant.get('auth_bypass') != '0'
                or type(guard) is not storage_guard._StorageGuard
                or guard._scope != storage_guard._scope(grant)):
            _reject()
        guard._live()
        from app import _isolated_settings

        sealed = _isolated_settings.current()
        if (type(sealed) is not MappingProxyType or sealed != backend._settings(grant)
                or _INSTALLED or guard._artifact_live is not None):
            _reject()
        scope = storage_guard._scope(grant)

        # These are the two real producers and their actual filesystem seams.
        # Other business modules are never imported merely to repair an alias.
        from app.services.imports import artifacts, files
        from app.services.imports.stages import mineru, prepare_pdf

        original_store = _original(artifacts, 'store_binary_asset')
        original_persist = _original(mineru, '_persist_bytes')
        original_promote = _original(files, '_promote_staging_file')
        original_unlink = _original(files, '_unlink_upload_names')
        original_promote_open = _original(prepare_pdf, '_promote_open_asset')
        original_cleanup = _original(prepare_pdf, '_cleanup_asset')
        watched = []
        for name in ('_new_asset', '_open_staging_readwrite', '_open_file_record',
                     '_rollback_and_cleanup_created_assets'):
            original = _original(prepare_pdf, name)
            watched.extend(((prepare_pdf, name, original), (mineru, name, original)))
        for name in ('_open_uploads_directory', '_open_staging_file', '_write_chunk', '_sync_and_close'):
            original = _original(files, name)
            watched.append((files, name, original))
            if name == '_open_uploads_directory':
                watched.append((prepare_pdf, name, original))
            if name == '_write_chunk':
                watched.extend(((prepare_pdf, name, original), (mineru, name, original)))
        staged_type, open_type = prepare_pdf._StagedAsset, prepare_pdf._OpenStagedAsset
        for cls in (staged_type, open_type):
            if not isinstance(cls, type) or cls.__module__ != prepare_pdf.__name__:
                _reject()
        watched.extend(((prepare_pdf, '_StagedAsset', staged_type),
                        (mineru, '_StagedAsset', staged_type),
                        (prepare_pdf, '_OpenStagedAsset', open_type),
                        (mineru, '_OpenStagedAsset', open_type)))
        patches = []
        authority_ready = False

        def context() -> None:
            renewed = backend.require_backend_context()
            if (backend._PURPOSE != purpose or renewed.get('purpose') != purpose
                    or renewed.get('fake_cases') not in ('import_pipeline', 'import_worker_takeover')
                    or renewed.get('metadata') is not False or renewed.get('auth_bypass') != '0'
                    or storage_guard._scope(renewed) != scope
                    or _isolated_settings.current() is not sealed
                    or sealed != backend._settings(renewed)
                    or storage_guard._INSTALLED is not guard or guard._scope != scope):
                _reject()
            guard._live()

        def aliases(expected):
            result = []
            for module_name in _STORE_ALIASES:
                module = sys.modules.get(module_name)
                if module is not None:
                    if getattr(module, 'store_binary_asset', None) is not expected:
                        _reject()
                    result.append((module, 'store_binary_asset', expected))
            return result

        def check_bindings(installed: bool) -> None:
            for module, name, original in watched:
                if (sys.modules.get(module.__name__) is not module
                        or getattr(module, name, None) is not original):
                    _reject()
            for module, name, original, replacement in patches:
                if (sys.modules.get(module.__name__) is not module
                        or getattr(module, name, None) is not (replacement if installed else original)):
                    _reject()
            aliases(store_binary_asset if installed else original_store)

        def live() -> None:
            context()
            check_bindings(True)
            if authority_ready and guard._artifact_live is not live:
                _reject()

        @wraps(original_store)
        def store_binary_asset(content: bytes, *, suffix: str, filename: str,
                               mime_type: str, max_bytes: int):
            live()
            with guard._artifact_producer('binary', suffix):
                return original_store(content, suffix=suffix, filename=filename,
                                      mime_type=mime_type, max_bytes=max_bytes)

        @wraps(original_persist)
        def persist_bytes(db, job, created_assets, content: bytes, *, suffix: str,
                          artifact_type: str, artifact_version: str, filename: str,
                          mime_type: str, file_type: str, metadata: dict):
            live()
            with guard._artifact_producer('mineru', suffix):
                return original_persist(db, job, created_assets, content, suffix=suffix,
                                        artifact_type=artifact_type, artifact_version=artifact_version,
                                        filename=filename, mime_type=mime_type,
                                        file_type=file_type, metadata=metadata)

        @wraps(original_promote_open)
        def promote_open(open_asset) -> None:
            live()
            call = getattr(guard._local, 'artifact', None)
            if call is not None:
                guard._artifact_ticket()
                if (call.producer != 'mineru' or call.cleanup or type(open_asset) is not open_type
                        or type(open_asset.asset) is not staged_type
                        or open_asset.asset.storage_key != 'uploads/' + open_asset.asset.final_name):
                    _reject()
                guard._freeze_artifact(open_asset.asset.staging_name, open_asset.asset.final_name,
                                       file_fd=open_asset.file_fd, device=open_asset.device,
                                       inode=open_asset.inode)
            return original_promote_open(open_asset)

        @wraps(original_promote)
        def promote(staging_name: str, final_name: str) -> None:
            live()
            call = getattr(guard._local, 'artifact', None)
            if call is not None:
                guard._artifact_ticket()
                if call.cleanup:
                    _reject()
                # Binary's real finally-close has already run; MinerU's held
                # RDWR has already been downgraded by promote_open above.
                guard._freeze_artifact(staging_name, final_name)
            return original_promote(staging_name, final_name)

        @wraps(original_unlink)
        def unlink_names(names: tuple[str, ...]) -> None:
            live()
            pair = guard._artifact_cleanup_pair(names)
            if pair is None:
                # A missing directory must not make an unscoped worker cleanup
                # appear authorized. Only the API keeps its original protocol.
                if purpose != 'api':
                    _reject()
                return original_unlink(names)
            with guard._artifact_cleanup(*pair):
                return original_unlink(names)

        @wraps(original_cleanup)
        def cleanup_asset(asset) -> None:
            live()
            # The real function, including its deletion decision/call count,
            # delegates to unlink_names; that seam acquires a fresh ticket in
            # the calling thread, including anyio's remove_stored_upload path.
            return original_cleanup(asset)

        patches.extend((
            (artifacts, 'store_binary_asset', original_store, store_binary_asset),
            (mineru, '_persist_bytes', original_persist, persist_bytes),
            (prepare_pdf, '_promote_open_asset', original_promote_open, promote_open),
            (mineru, '_promote_open_asset', original_promote_open, promote_open),
            (files, '_promote_staging_file', original_promote, promote),
            (prepare_pdf, '_promote_staging_file', original_promote, promote),
            (files, '_unlink_upload_names', original_unlink, unlink_names),
            (prepare_pdf, '_unlink_upload_names', original_unlink, unlink_names),
            (prepare_pdf, '_cleanup_asset', original_cleanup, cleanup_asset),
            (mineru, '_cleanup_asset', original_cleanup, cleanup_asset),
        ))
        patches.extend((module, name, original, store_binary_asset)
                       for module, name, original in aliases(original_store))
        # Guard operations cannot observe a half-installed mutation authority.
        # Roll back only identities still belonging to this installation.
        with guard._lock:
            context()
            check_bindings(False)
            try:
                for module, name, _original_function, replacement in patches:
                    setattr(module, name, replacement)
                guard._install_artifact_authority(live)
                authority_ready = True
                live()
                _INSTALLED = True
            except BaseException:
                authority_ready = False
                if guard._artifact_live is live:
                    guard._artifact_live = None
                for module, name, original, replacement in reversed(patches):
                    if getattr(module, name, None) is replacement:
                        setattr(module, name, original)
                # A concurrent from-import during wiring may have copied our
                # wrapper into a newly loaded, known alias. Revoke only that
                # exact identity too; never import or replace another callable.
                for module_name in _STORE_ALIASES:
                    module = sys.modules.get(module_name)
                    if module is not None and getattr(module, 'store_binary_asset', None) is store_binary_asset:
                        setattr(module, 'store_binary_asset', original_store)
                raise
