"""Exclusive synthetic PDF supply for one live owned setup, never import results.

Import is inert. The setup caller installs the existing cooperative guards and
sealed configuration before calling the argument-free entry point below.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
from types import MappingProxyType


_SOURCE_NAME = 'import-source.pdf'
_MANIFEST_NAME = 'import-source.json'
_MAX_PDF_BYTES = 2 * 1024 * 1024
_MAX_MANIFEST_BYTES = 1024
_ERROR = 'E2E_IMPORT_SOURCE: invalid or changed owned source context'


def write_import_source() -> None:
    """Write only fixed input bytes and their non-secret, run-bound manifest.

    Failure retains any reserved/partial files. Never overwrite, truncate, repair
    or remove evidence, and never use a file or manifest as a capability.
    """
    descriptors: list[int] = []
    try:
        import e2e_backend as backend
        from e2e_import_transports import _scope_digest

        grant = backend.require_setup_context()
        if (backend._PURPOSE != 'setup' or grant.get('fake_cases') not in ('import_pipeline', 'import_worker_takeover')
                or grant.get('metadata') is not False or grant.get('auth_bypass') != '0'):
            raise RuntimeError(_ERROR)
        from app import _isolated_settings

        sealed = _isolated_settings.current()
        if type(sealed) is not MappingProxyType or sealed != backend._settings(grant):
            raise RuntimeError(_ERROR)
        scope = _scope_digest(grant)
        run_id = grant['run_id']
        if type(run_id) is not str or re.fullmatch(r'[0-9a-f]{32}', run_id) is None:
            raise RuntimeError(_ERROR)

        def live() -> None:
            renewed = backend.require_setup_context()
            if (backend._PURPOSE != 'setup' or _scope_digest(renewed) != scope
                    or _isolated_settings.current() is not sealed
                    or sealed != backend._settings(renewed)):
                raise RuntimeError(_ERROR)

        from e2e_control import _owned_directory
        from e2e_import_fixture import build_import_fixture

        live()
        pdf = build_import_fixture().pdf_bytes
        live()
        if (type(pdf) is not bytes or not 1 <= len(pdf) <= _MAX_PDF_BYTES
                or not pdf.startswith(b'%PDF-') or not pdf.rstrip().endswith(b'%%EOF')):
            raise RuntimeError(_ERROR)
        manifest = json.dumps({
            'protocol': 1, 'run_id': run_id, 'filename': _SOURCE_NAME,
            'media_type': 'application/pdf', 'size_bytes': len(pdf),
            'sha256': hashlib.sha256(pdf).hexdigest(),
        }, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('utf-8')
        if not 1 <= len(manifest) <= _MAX_MANIFEST_BYTES:
            raise RuntimeError(_ERROR)

        storage = Path(grant['storage'])
        live()
        _owned_directory(storage)
        directory = os.open(storage, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        descriptors.append(directory)
        original_directory = os.fstat(directory)

        def check_directory() -> None:
            live()
            _owned_directory(storage)
            current = os.fstat(directory)
            named = storage.lstat()
            for info in (current, named):
                if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                        or stat.S_IMODE(info.st_mode) != 0o700
                        or (info.st_dev, info.st_ino)
                        != (original_directory.st_dev, original_directory.st_ino)):
                    raise RuntimeError(_ERROR)

        def check_file(descriptor: int, name: str, original, size: int) -> None:
            check_directory()
            held = os.fstat(descriptor)
            named = os.stat(name, dir_fd=directory, follow_symlinks=False)
            for info in (held, named):
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                        or info.st_size != size
                        or (info.st_dev, info.st_ino) != (original.st_dev, original.st_ino)):
                    raise RuntimeError(_ERROR)

        def reserve(name: str) -> tuple[int, object]:
            check_directory()
            descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600, dir_fd=directory)
            descriptors.append(descriptor)
            original = os.fstat(descriptor)
            check_file(descriptor, name, original, 0)
            return descriptor, original

        check_directory()
        pdf_fd, pdf_info = reserve(_SOURCE_NAME)
        manifest_fd, manifest_info = reserve(_MANIFEST_NAME)
        # Both outputs are exclusively reserved before either gets content.
        for descriptor, name, original, data in (
            (pdf_fd, _SOURCE_NAME, pdf_info, pdf),
            (manifest_fd, _MANIFEST_NAME, manifest_info, manifest),
        ):
            offset = 0
            while offset < len(data):
                check_file(descriptor, name, original, offset)
                written = os.write(descriptor, memoryview(data)[offset:])
                if type(written) is not int or not 1 <= written <= len(data) - offset:
                    raise RuntimeError(_ERROR)
                offset += written
            check_file(descriptor, name, original, len(data))
            os.fsync(descriptor)
            check_file(descriptor, name, original, len(data))

        check_file(pdf_fd, _SOURCE_NAME, pdf_info, len(pdf))
        check_file(manifest_fd, _MANIFEST_NAME, manifest_info, len(manifest))
        check_directory()
        os.fsync(directory)
        check_file(pdf_fd, _SOURCE_NAME, pdf_info, len(pdf))
        check_file(manifest_fd, _MANIFEST_NAME, manifest_info, len(manifest))
        check_directory()
        live()
    except Exception:
        raise RuntimeError(_ERROR) from None
    finally:
        # Attempt every close, even if an earlier close itself fails. Neither
        # normal return nor failure may leave our descriptors behind.
        close_failed = False
        for descriptor in reversed(descriptors):
            try:
                os.close(descriptor)
            except OSError:
                close_failed = True
        if close_failed:
            raise RuntimeError(_ERROR) from None
