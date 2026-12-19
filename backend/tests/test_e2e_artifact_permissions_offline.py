"""Planned real-FS acceptance for the owned import-artifact producer contract.

Status: shared harness plus the invariants that already hold on the current
snapshot, and the three positive producer bodies written against the confirmed
public entry ``e2e_artifact_permissions.install_artifact_permissions()`` and
the real ``mineru._persist_bytes`` / ``artifacts.store_binary_asset`` functions.
The producer module itself is **not frozen yet**, so those three cases are
explicit skips: nothing here guesses an internal permit table or calls a
private ticket, and the formal acceptance run must not skip them.

Planned coverage (mirrors ``t5-owned-artifact-permit-brief.md``; details in
``.superpowers/sdd/interview-p0/t5-owned-artifact-permit-tests.md``):

P1  scoped worker, MinerU-like artifact: real
    ``prepare_pdf._open_staging_readwrite`` RDWR create/write/fsync, held FD
    freeze/promote/final read, then close; hash/0600/nlink1/原 PDF 不变.
P2  scoped worker, ``artifacts.store_binary_asset`` for .pdf/.png/.json.
P3  API material edit through the same producer.
N1  no producer / unscoped worker: mkdir/create/link/delete denied, bytes kept.
N2  wrong role/purpose/case/scope/seal/revoked: denied before any side effect;
    the public installer is called with a mutated live grant and must refuse
    without half-wiring either real producer or their already-loaded aliases.
C   cleanup entry: the real ``files.remove_stored_upload`` (cross-thread) and
    the real ``prepare_pdf._unlink_upload_names`` alias delete only registered
    artifact pairs; unknown/original/replaced/revoked/directory-changed scenes
    are refused with the scene preserved.
N3  existing destination, bad suffix/path, replaced stage/final/directory:
    denied, scene kept.
N4  late write/reopen/dup/dup2 after freeze: denied, bytes unchanged.
F1/F2 preserved: promoted final keeps cleanup identity; ENOTEMPTY; an existing
    final is never overwritten by a promotion.

The harness is the same shape as the other T5 modules: one ``-I -B`` child per
role, a shared realpath'd 0700 scratch root, the real ``_storage_guard`` and
sealed settings, and only the live-grant supplier simulated.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import traceback
import unittest

ROOT = Path(__file__).resolve().parents[2]

UUID = "50ffdef9-171c-4286-81d8-a99bb66601e4"
OTHER_UUID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
STAGING = f".{UUID}.staging"
FINAL = f"{UUID}.pdf"
OTHER_STAGING = f".{OTHER_UUID}.staging"
OTHER_FINAL = f"{OTHER_UUID}.pdf"

PDF_BYTES = b"%PDF-1.7\nARTIFACT\n%%EOF\n"

COMPONENT_ERROR = "E2E_CONTROL: storage target has unowned symlink/hardlink components"


PRELUDE = r'''
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import traceback
import uuid

BASE = Path(os.path.realpath(os.environ["ARTIFACT_TEST_ROOT"]))
REPO = Path(os.environ["ARTIFACT_TEST_REPO"])
ROLE = os.environ["ARTIFACT_TEST_ROLE"]
STORAGE = BASE / "storage"
UPLOADS = STORAGE / "uploads"
TMP = BASE / "tmp"
for directory in (STORAGE, UPLOADS, TMP):
    directory.mkdir(mode=0o700, exist_ok=True)

sys.path[:0] = [str(REPO / "backend"), str(REPO / "scripts")]

from app import _isolated_settings

VALUES = {
    "POSTGRES_USER": "questionbank",
    "POSTGRES_PASSWORD": "secret",
    "POSTGRES_DB": "questionbank",
    "DATABASE_URL_ASYNC": "postgresql+asyncpg://questionbank:secret@127.0.0.1:1/questionbank",
    "DATABASE_URL_SYNC": "postgresql+psycopg2://questionbank:secret@127.0.0.1:1/questionbank",
    "REDIS_URL": "redis://127.0.0.1:2/0",
    "STORAGE_ROOT": str(STORAGE),
    "JWT_SECRET": "j" * 64,
    "AUTH_BYPASS_FOR_TEST": "0",
    "ENV": "test",
    "MODEL_HUB_SPLIT_REDIS_URL": "redis://127.0.0.1:2/1",
    "MODEL_HUB_SPLIT_REDIS_PREFIX": "e2e:",
    "MODEL_SECRET_ENCRYPTION_KEY": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
}
_isolated_settings.arm(VALUES)

import e2e_backend as backend

GRANT = {
    "run_id": "a" * 32,
    "purpose": ROLE,
    "storage": str(STORAGE),
    "root": str(BASE),
    "fake_cases": os.environ.get("ARTIFACT_TEST_CASE", "import_pipeline"),
    "metadata": False,
    "auth_bypass": "0",
    "lifecycle_phase": "running",
    "fake_port": 18080,
    "fake_url": "http://127.0.0.1:18080/v1",
    "db_host": "127.0.0.1",
    "db_port": 1,
    "redis_host": "127.0.0.1",
    "redis_port": 2,
    "capability": {
        "ownership_nonce": "b" * 64,
        "postgres": {"password": "c" * 64},
        "redis": {"password": "d" * 64},
    },
}

backend.require_backend_context = lambda: dict(GRANT)
backend.require_setup_context = lambda: dict(GRANT)
backend._settings = lambda supplied=None: dict(VALUES)
backend._PURPOSE = ROLE

from contextlib import contextmanager


class RecordingSession:
    """Minimal ORM bookkeeping for the real producers; not a DB transaction.

    Only ``add``/``flush``/``delete``/``get``/``scalar``/``begin_nested`` are
    provided: they assign ids and record objects so the real producer
    functions can run without SQL.  This is not a commit or a transaction.
    """

    def __init__(self):
        self.added = []
        self.deleted = []
        self.flushes = 0

    def add(self, obj):
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        self.added.append(obj)

    def flush(self):
        self.flushes += 1
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    def delete(self, obj):
        self.deleted.append(obj)

    def get(self, model, key):
        for obj in self.added:
            if isinstance(obj, model) and getattr(obj, "id", None) == key:
                return obj
        return None

    def scalar(self, statement):
        return None

    @contextmanager
    def begin_nested(self):
        yield self


OPEN_FDS = []
REAL_OPEN = os.open
REAL_CLOSE = os.close
REAL_WRITE = os.write
REAL_DUP = os.dup
REAL_DUP2 = os.dup2
REAL_FSTAT = os.fstat
REAL_FSYNC = os.fsync


def tracked_open(*args, **kwargs):
    fd = REAL_OPEN(*args, **kwargs)
    OPEN_FDS.append(fd)
    return fd


def tracked_close(fd):
    if fd in OPEN_FDS:
        OPEN_FDS.remove(fd)
    return REAL_CLOSE(fd)


os.open = tracked_open
os.close = tracked_close

backend._storage_guard(dict(GRANT))

if ROLE == "worker":
    import e2e_import_transports

    e2e_import_transports.install_import_transports()

if os.environ.get("ARTIFACT_TEST_PRODUCER") == "1":
    # Confirmed public entry (cold module, lazy install after transports); the
    # producer cases stay skipped until the parent freezes the SHA.
    import e2e_artifact_permissions

    e2e_artifact_permissions.install_artifact_permissions()

if os.environ.get("ARTIFACT_TEST_LOAD_APP", "1") == "1":
    import app.services.imports.files as prod
    import app.services.imports.stages.prepare_pdf as prepare_pdf

# Single source of truth for the child-side failure projection: the parent
# module owns the allow-lists, the children import the same function.
sys.path.insert(0, str(REPO / "backend" / "tests"))
from test_e2e_artifact_permissions_offline import project_exception as _project_exception

PDF_BYTES = b"%PDF-1.7\nARTIFACT\n%%EOF\n"
UUID = "50ffdef9-171c-4286-81d8-a99bb66601e4"
STAGING = "." + UUID + ".staging"
FINAL = UUID + ".pdf"
OTHER_UUID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
OTHER_STAGING = "." + OTHER_UUID + ".staging"
OTHER_FINAL = OTHER_UUID + ".pdf"

import ctypes

LIBC = ctypes.CDLL(None, use_errno=True)


def external_rename(source, destination):
    if LIBC.rename(os.fsencode(str(source)), os.fsencode(str(destination))) != 0:
        raise OSError(ctypes.get_errno(), "rename")


def external_mkdir(path, mode=0o700):
    if LIBC.mkdir(os.fsencode(str(path)), mode) != 0:
        raise OSError(ctypes.get_errno(), "mkdir")


def external_rmdir(path):
    if LIBC.rmdir(os.fsencode(str(path))) != 0:
        raise OSError(ctypes.get_errno(), "rmdir")
'''

API_PROMOTE_BODY = r'''
fd = prod._open_staging_file(STAGING)
prod._write_chunk(fd, PDF_BYTES)
prod._sync_and_close(fd)
prod._promote_staging_file(STAGING, FINAL)
stat_final = os.stat(UPLOADS / FINAL, follow_symlinks=False)
report = {
    "ok": True,
    "sha256": hashlib.sha256(PDF_BYTES).hexdigest(),
    "size": len(PDF_BYTES),
    "nlink": stat_final.st_nlink,
    "mode": stat_final.st_mode & 0o777,
    "open_fds": sorted(OPEN_FDS),
}
print(json.dumps(report))
'''

API_LIFECYCLE_BODY = r'''
fd = prod._open_staging_file(STAGING)
prod._write_chunk(fd, PDF_BYTES)
prod._sync_and_close(fd)
prod._promote_staging_file(STAGING, FINAL)
stat_final = os.stat(UPLOADS / FINAL, follow_symlinks=False)
promoted = {
    "sha256": hashlib.sha256(PDF_BYTES).hexdigest(),
    "size": len(PDF_BYTES),
    "nlink": stat_final.st_nlink,
    "mode": stat_final.st_mode & 0o777,
}
prod._unlink_upload_names((STAGING, FINAL))
report = {
    "ok": True,
    "promoted": promoted,
    "files": sorted(path.name for path in UPLOADS.iterdir()) if UPLOADS.exists() else [],
    "uploads_exists": UPLOADS.exists(),
    "storage_exists": STORAGE.exists(),
    "open_fds": sorted(OPEN_FDS),
}
print(json.dumps(report))
'''

API_EXISTING_FINAL_BODY = r'''
fd = prod._open_staging_file(STAGING)
prod._write_chunk(fd, PDF_BYTES)
prod._sync_and_close(fd)
error_type = None
error_is_file_exists = False
error_frames = []
try:
    prod._promote_staging_file(STAGING, FINAL)
except Exception as error:
    failure = _project_exception(error)
    error_type = failure["exception"]
    error_is_file_exists = isinstance(error, FileExistsError)
    error_frames = failure["frames"]

final_stat = os.stat(UPLOADS / FINAL, follow_symlinks=False)
staging_stat = os.stat(UPLOADS / STAGING, follow_symlinks=False)
report = {
    "ok": True,
    "error_type": error_type,
    "error_is_file_exists": error_is_file_exists,
    "error_frames": error_frames,
    "final_sha": hashlib.sha256((UPLOADS / FINAL).read_bytes()).hexdigest(),
    "final_nlink": final_stat.st_nlink,
    "final_mode": final_stat.st_mode & 0o777,
    "staging_nlink": staging_stat.st_nlink,
    "staging_sha": hashlib.sha256((UPLOADS / STAGING).read_bytes()).hexdigest(),
    "open_fds": sorted(OPEN_FDS),
}
print(json.dumps(report))
'''

WORKER_BODY = r'''
from app.models.file import File

record = File(
    storage_key="uploads/" + FINAL,
    original_filename=FINAL,
    mime_type="application/pdf",
    size_bytes=len(PDF_BYTES),
    sha256=hashlib.sha256(PDF_BYTES).hexdigest(),
    file_type="standard_pdf",
)
read_fd = prepare_pdf._open_file_record(record)
try:
    read_bytes = os.read(read_fd, 65536)
finally:
    os.close(read_fd)

artifact = prepare_pdf._new_asset(".md")
artifact_error = None
artifact_is_runtime_error = False
artifact_frames = []
try:
    artifact_fd = prepare_pdf._open_staging_readwrite(artifact.staging_name)
except Exception as error:
    failure = _project_exception(error)
    artifact_error = failure["exception"]
    artifact_is_runtime_error = isinstance(error, RuntimeError)
    artifact_frames = failure["frames"]
else:
    os.close(artifact_fd)

mkdir_error = None
root_fd = os.open(STORAGE, os.O_RDONLY | os.O_DIRECTORY)
try:
    try:
        os.mkdir("uploads", 0o700, dir_fd=root_fd)
    except Exception as error:
        mkdir_error = _project_exception(error)["exception"]
finally:
    os.close(root_fd)

link_error = None
uploads_fd = prod._open_uploads_directory(create=False)
try:
    try:
        os.link(
            OTHER_STAGING,
            OTHER_FINAL,
            src_dir_fd=uploads_fd,
            dst_dir_fd=uploads_fd,
            follow_symlinks=False,
        )
    except Exception as error:
        link_error = _project_exception(error)["exception"]
finally:
    os.close(uploads_fd)

final_stat = os.stat(UPLOADS / FINAL, follow_symlinks=False)
report = {
    "ok": True,
    "read_ok": read_bytes == PDF_BYTES,
    "final_sha": hashlib.sha256((UPLOADS / FINAL).read_bytes()).hexdigest(),
    "final_nlink": final_stat.st_nlink,
    "final_mode": final_stat.st_mode & 0o777,
    "artifact_error": artifact_error,
    "artifact_is_runtime_error": artifact_is_runtime_error,
    "artifact_frames": artifact_frames,
    "mkdir_error": mkdir_error,
    "link_error": link_error,
    "uploads_files": sorted(path.name for path in UPLOADS.iterdir()),
    "open_fds": sorted(OPEN_FDS),
}
print(json.dumps(report))
'''

SENTINEL_BODY = r'''
SENTINEL_TOKEN = "SENTINEL-TOKEN-4f7c2b"
SENTINEL_PDF_BODY = "%PDF-1.7 SENTINEL-BODY-91ad"
SENTINEL_PATH = "/private/tmp/sentinel-secret-dir/raw-volume.pdf"
FORGED_FRAME = '  File "/private/tmp/SENTINEL-TOKEN-9f2e.py", line 7, in SENTINEL-BODY-6a1d'
FORGED_HEADER = "Cookie: SENTINEL-COOKIE-31bc"
FORGED_TYPE = "SENTINEL-CLASS-8d3e: SENTINEL-VALUE-57af"


def inner() -> None:
    raise RuntimeError(
        "Authorization: Bearer " + SENTINEL_TOKEN
        + " body=" + SENTINEL_PDF_BODY
        + " path=" + SENTINEL_PATH
        + "\n" + FORGED_FRAME
        + "\n" + FORGED_HEADER
        + "\n" + FORGED_TYPE
        + " padding=" + "x" * 8192
    )


inner()
'''

WORKER_PERSIST_BODY = r"""
import app.services.imports.stages.mineru as mineru
from app.models.file import File
from app.services.imports.stages.prepare_pdf import _open_file_record
from app.utils.file_descriptors import verified_fd_path

record = File(
    storage_key="uploads/" + FINAL,
    original_filename="fixture.pdf",
    mime_type="application/pdf",
    size_bytes=len(PDF_BYTES),
    sha256=hashlib.sha256(PDF_BYTES).hexdigest(),
    file_type="standard_pdf",
)
file_fd = _open_file_record(record)
try:
    with verified_fd_path(file_fd) as pdf_path:
        pdf_read_ok = pdf_path.read_bytes() == PDF_BYTES
finally:
    os.close(file_fd)


class Job:
    id = uuid.uuid4()


MD = b"# MinerU\n\nbody\n"
JSON = b'{"pages": 1}\n'
db = RecordingSession()
job = Job()
created_assets = []
markdown = mineru._persist_bytes(
    db,
    job,
    created_assets,
    MD,
    suffix=".md",
    artifact_type="mineru_markdown",
    artifact_version=mineru.DEFAULT_ARTIFACT_VERSION,
    filename="mineru.md",
    mime_type="text/markdown; charset=utf-8",
    file_type="mineru_markdown",
    metadata={"quality": "ok"},
)
content_list = mineru._persist_bytes(
    db,
    job,
    created_assets,
    JSON,
    suffix=".json",
    artifact_type="mineru_content_list",
    artifact_version=mineru.DEFAULT_ARTIFACT_VERSION,
    filename="content_list.json",
    mime_type="application/json",
    file_type="mineru_content_list",
    metadata={"pages": 1},
)
file_ids = {obj.id for obj in db.added if isinstance(obj, File)}


def describe(artifact, content):
    stored = [
        obj for obj in db.added if isinstance(obj, File) and obj.id == artifact.file_id
    ]
    if len(stored) != 1:
        raise AssertionError("artifact.file_id must resolve to exactly one real File")
    file_record = stored[0]
    if file_record.id != artifact.file_id:
        raise AssertionError("artifact.file_id must equal the File primary key")
    storage_key = file_record.storage_key
    name = storage_key.split("/", 1)[1]
    path = UPLOADS / name
    stat_result = os.stat(path, follow_symlinks=False)
    return {
        "storage_key": storage_key,
        "file_id_matches": file_record.id == artifact.file_id,
        "final_name": name,
        "artifact_type": artifact.artifact_type,
        "artifact_version": artifact.artifact_version,
        "checksum": artifact.checksum,
        "file_id_known": artifact.file_id in file_ids,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "expected_sha256": hashlib.sha256(content).hexdigest(),
        "size": stat_result.st_size,
        "mode": stat_result.st_mode & 0o777,
        "nlink": stat_result.st_nlink,
        "staging_exists": (UPLOADS / ("." + name + ".staging")).exists(),
    }


pdf_stat = os.stat(UPLOADS / FINAL, follow_symlinks=False)
report = {
    "ok": True,
    "pdf_read_ok": pdf_read_ok,
    "pdf_sha": hashlib.sha256((UPLOADS / FINAL).read_bytes()).hexdigest(),
    "pdf_mode": pdf_stat.st_mode & 0o777,
    "pdf_nlink": pdf_stat.st_nlink,
    "markdown": describe(markdown, MD),
    "content_list": describe(content_list, JSON),
    "created_assets": len(created_assets),
    "session_added": len(db.added),
    "session_deleted": len(db.deleted),
    "uploads_files": sorted(path.name for path in UPLOADS.iterdir()),
    "tmp_entries": sorted(path.name for path in TMP.iterdir()),
    "open_fds": sorted(OPEN_FDS),
}
print(json.dumps(report))
"""

FROZEN_FD_BODY = r"""
import builtins
import errno
import io

import app.services.imports.stages.mineru as mineru
from app.models.file import File
from app.utils.file_descriptors import verified_fd_path

CONTENT = b"# MinerU\n\nfrozen fd\n"
PDF_SHA = hashlib.sha256(PDF_BYTES).hexdigest()
STATE = {}


class Job:
    id = uuid.uuid4()


def fsync_hook(fd):
    # Runs inside the real _persist_bytes, after write+fsync and before the
    # real _OpenStagedAsset/_promote_open_asset freeze.  Every reference saved
    # here predates the freeze.
    if "writer_fd" not in STATE:
        STATE["writer_fd"] = fd
        STATE["python_write"] = os.write
        STATE["python_dup"] = os.dup
        STATE["python_dup2"] = os.dup2
        STATE["builtin_open"] = builtins.open
        STATE["io_open"] = io.open
        STATE["existing_dup"] = REAL_DUP(fd)
        info = os.fstat(fd)
        STATE["device"] = info.st_dev
        STATE["inode"] = info.st_ino
        STATE["offset"] = os.lseek(fd, 0, os.SEEK_CUR)
    return REAL_FSYNC(fd)


def fixed_runtime(action):
    try:
        action()
    except RuntimeError as error:
        return type(error).__name__, str(error).startswith("E2E_CONTROL: ")
    except BaseException as error:
        return type(error).__name__, False
    return None, False


def ebadf(action):
    try:
        action()
    except OSError as error:
        return type(error).__name__, error.errno == errno.EBADF
    except BaseException as error:
        return type(error).__name__, False
    return None, False


def sha_of(name):
    try:
        return hashlib.sha256((UPLOADS / name).read_bytes()).hexdigest()
    except OSError:
        return None


pdf_fd = prepare_pdf._open_file_record(
    File(
        storage_key="uploads/" + FINAL,
        original_filename="fixture.pdf",
        mime_type="application/pdf",
        size_bytes=len(PDF_BYTES),
        sha256=PDF_SHA,
        file_type="standard_pdf",
    )
)
try:
    with verified_fd_path(pdf_fd) as pdf_path:
        pdf_read_ok = pdf_path.read_bytes() == PDF_BYTES
finally:
    os.close(pdf_fd)

REAL_FSYNC_SAVED = os.fsync
os.fsync = fsync_hook
session = RecordingSession()
created = []
try:
    artifact = mineru._persist_bytes(
        session,
        Job(),
        created,
        CONTENT,
        suffix=".md",
        artifact_type="mineru_markdown",
        artifact_version=mineru.DEFAULT_ARTIFACT_VERSION,
        filename="frozen.md",
        mime_type="text/markdown; charset=utf-8",
        file_type="mineru_markdown",
        metadata={},
    )
    persist_error = None
except BaseException as error:
    artifact = None
    persist_error = _project_exception(error)
finally:
    os.fsync = REAL_FSYNC_SAVED

if artifact is None:
    report = {"ok": False, "persist_error": persist_error}
else:
    asset = created[0]
    final_name = asset.final_name
    staging_name = asset.staging_name
    writer = STATE["writer_fd"]
    duplicate = STATE["existing_dup"]
    info = os.fstat(duplicate)
    identity_ok = (info.st_dev, info.st_ino) == (STATE["device"], STATE["inode"])
    offset_ok = os.lseek(duplicate, 0, os.SEEK_CUR) == STATE["offset"]
    writer_closed = ebadf(lambda: REAL_FSTAT(writer))[1]
    python_write = fixed_runtime(lambda: STATE["python_write"](duplicate, b"X"))
    python_dup = fixed_runtime(lambda: STATE["python_dup"](duplicate))
    python_dup2 = fixed_runtime(lambda: STATE["python_dup2"](duplicate, duplicate))
    native_write = ebadf(lambda: REAL_WRITE(duplicate, b"X"))
    extra = REAL_DUP(duplicate)
    native_dup_write = ebadf(lambda: REAL_WRITE(extra, b"X"))
    spare = REAL_OPEN(str(TMP / "spare.bin"), os.O_CREAT | os.O_RDWR, 0o600)
    REAL_DUP2(duplicate, spare)
    native_dup2_write = ebadf(lambda: REAL_WRITE(spare, b"X"))
    REAL_CLOSE(spare)
    os.unlink(str(TMP / "spare.bin"))
    REAL_CLOSE(extra)
    builtin_deny = fixed_runtime(
        lambda: STATE["builtin_open"](str(UPLOADS / final_name), "wb")
    )
    io_deny = fixed_runtime(lambda: STATE["io_open"](str(UPLOADS / final_name), "wb"))
    final_sha = sha_of(final_name)
    REAL_CLOSE(duplicate)
    reuse_fd = REAL_OPEN(str(TMP / "reuse.bin"), os.O_CREAT | os.O_RDWR, 0o600)
    REAL_DUP2(reuse_fd, duplicate)
    REAL_CLOSE(reuse_fd)
    reuse_denied = False
    try:
        os.close(duplicate)
    except RuntimeError as error:
        reuse_denied = str(error).startswith("E2E_CONTROL: ")
    except BaseException:
        reuse_denied = False
    try:
        REAL_FSTAT(duplicate)
        reuse_kept = True
    except OSError:
        reuse_kept = False
    REAL_CLOSE(duplicate)
    os.unlink(str(TMP / "reuse.bin"))
    final_stat = os.stat(UPLOADS / final_name, follow_symlinks=False)
    pdf_stat = os.stat(UPLOADS / FINAL, follow_symlinks=False)
    report = {
        "ok": True,
        "pdf_read_ok": pdf_read_ok,
        "pdf_sha": sha_of(FINAL),
        "pdf_expected": PDF_SHA,
        "pdf_mode": pdf_stat.st_mode & 0o777,
        "pdf_nlink": pdf_stat.st_nlink,
        "final_name": final_name,
        "staging_name": staging_name,
        "final_sha": final_sha,
        "final_expected": hashlib.sha256(CONTENT).hexdigest(),
        "final_mode": final_stat.st_mode & 0o777,
        "final_nlink": final_stat.st_nlink,
        "staging_exists": (UPLOADS / staging_name).exists(),
        "created_assets": len(created),
        "identity_ok": identity_ok,
        "offset_ok": offset_ok,
        "writer_closed": writer_closed,
        "python_write": python_write,
        "python_dup": python_dup,
        "python_dup2": python_dup2,
        "native_write": native_write,
        "native_dup_write": native_dup_write,
        "native_dup2_write": native_dup2_write,
        "builtin_deny": builtin_deny,
        "io_deny": io_deny,
        "reuse_denied": reuse_denied,
        "reuse_kept": reuse_kept,
        "uploads_files": sorted(path.name for path in UPLOADS.iterdir()),
        "tmp_entries": sorted(path.name for path in TMP.iterdir()),
        "open_fds": sorted(OPEN_FDS),
    }
print(json.dumps(report))
"""

PARTIAL_FREEZE_BODY = r"""
import app.services.imports.stages.mineru as mineru

LIBC = ctypes.CDLL(None, use_errno=True)

CONTENT = b"# MinerU\n\npartial freeze\n"
STATE = {}


class Job:
    id = uuid.uuid4()


def fsync_hook(fd):
    if "foreign" not in STATE:
        staging_name = next(
            entry for entry in os.listdir(UPLOADS) if entry.endswith(".md.staging")
        )
        STATE["staging_name"] = staging_name
        # An independent writable open description (its own offset) is outside
        # the bounded producer contract: the freeze must refuse, not downgrade.
        # It is created through libc so the guard's Python audit does not deny the
        # open itself; this models an out-of-band same-UID writer.
        foreign = LIBC.open(os.fsencode(str(UPLOADS / staging_name)), os.O_WRONLY)
        if foreign < 0:
            raise OSError(ctypes.get_errno(), "foreign open failed")
        STATE["foreign"] = foreign
    return REAL_FSYNC(fd)


REAL_FSYNC_SAVED = os.fsync
os.fsync = fsync_hook
created = []
error_type = None
error_fixed = None
try:
    mineru._persist_bytes(
        RecordingSession(),
        Job(),
        created,
        CONTENT,
        suffix=".md",
        artifact_type="mineru_markdown",
        artifact_version=mineru.DEFAULT_ARTIFACT_VERSION,
        filename="partial.md",
        mime_type="text/markdown; charset=utf-8",
        file_type="mineru_markdown",
        metadata={},
    )
except BaseException as error:
    error_type = type(error).__name__
    error_fixed = isinstance(error, RuntimeError) and str(error).startswith("E2E_CONTROL: ")
finally:
    os.fsync = REAL_FSYNC_SAVED

staging_name = STATE.get("staging_name")
foreign = STATE.get("foreign")
foreign_open = False
foreign_size = None
if foreign is not None:
    try:
        foreign_size = os.fstat(foreign).st_size
        foreign_open = True
    except OSError:
        foreign_open = False
staging_sha = None
staging_expected = hashlib.sha256(CONTENT).hexdigest()
if staging_name is not None:
    try:
        staging_sha = hashlib.sha256((UPLOADS / staging_name).read_bytes()).hexdigest()
    except OSError:
        staging_sha = None
pdf_stat = os.stat(UPLOADS / FINAL, follow_symlinks=False)
uploads = sorted(path.name for path in UPLOADS.iterdir())
final_absent = not any(not name.startswith(".") and name.endswith(".md") for name in uploads)
if foreign is not None:
    LIBC.close(foreign)
report = {
    "refused": error_type is not None,
    "error_type": error_type,
    "error_fixed": error_fixed,
    "staging_name": staging_name,
    "staging_exists": staging_name is not None and (UPLOADS / staging_name).exists(),
    "staging_sha": staging_sha,
    "staging_expected": staging_expected,
    "staging_size": len(CONTENT),
    "foreign_open": foreign_open,
    "foreign_size": foreign_size,
    "final_absent": final_absent,
    "pdf_sha": hashlib.sha256((UPLOADS / FINAL).read_bytes()).hexdigest(),
    "pdf_expected": hashlib.sha256(PDF_BYTES).hexdigest(),
    "pdf_mode": pdf_stat.st_mode & 0o777,
    "pdf_nlink": pdf_stat.st_nlink,
    "created_assets": len(created),
    "uploads_files": uploads,
    "tmp_entries": sorted(path.name for path in TMP.iterdir()),
    "open_fds": sorted(OPEN_FDS),
}
print(json.dumps(report))
"""

BINARY_BODY = r"""
from app.services.imports import artifacts as artifact_store

CASES = [
    (b"%PDF-1.7\nGENERATED\n%%EOF\n", ".pdf", "generated.pdf", "application/pdf"),
    (b"\x89PNG\r\n\x1a\nGENERATED", ".png", "generated.png", "image/png"),
    (b'{"generated": true}\n', ".json", "generated.json", "application/json"),
]
results = []
for content, suffix, filename, mime in CASES:
    upload = artifact_store.store_binary_asset(
        content,
        suffix=suffix,
        filename=filename,
        mime_type=mime,
        max_bytes=1024 * 1024,
    )
    path = UPLOADS / upload.final_name
    stat_result = os.stat(path, follow_symlinks=False)
    results.append(
        {
            "suffix": suffix,
            "storage_key": upload.storage_key,
            "final_name": upload.final_name,
            "original_filename": upload.original_filename,
            "mime_type": upload.mime_type,
            "size_bytes": upload.size_bytes,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "expected_sha256": hashlib.sha256(content).hexdigest(),
            "mode": stat_result.st_mode & 0o777,
            "nlink": stat_result.st_nlink,
            "staging_exists": (UPLOADS / upload.staging_name).exists(),
        }
    )

pdf_stat = os.stat(UPLOADS / FINAL, follow_symlinks=False)
report = {
    "ok": True,
    "results": results,
    "pdf_sha": hashlib.sha256((UPLOADS / FINAL).read_bytes()).hexdigest(),
    "pdf_mode": pdf_stat.st_mode & 0o777,
    "pdf_nlink": pdf_stat.st_nlink,
    "uploads_files": sorted(path.name for path in UPLOADS.iterdir()),
    "tmp_entries": sorted(path.name for path in TMP.iterdir()),
    "open_fds": sorted(OPEN_FDS),
}
print(json.dumps(report))
"""

WORKER_BINARY_BODY = BINARY_BODY
API_BINARY_BODY = r"""
fd = prod._open_staging_file(STAGING)
prod._write_chunk(fd, PDF_BYTES)
prod._sync_and_close(fd)
prod._promote_staging_file(STAGING, FINAL)
""" + BINARY_BODY

TAKEOVER_API_UPLOAD_BODY = r'''
from app.models.file import File

fd = prod._open_staging_file(STAGING)
prod._write_chunk(fd, PDF_BYTES)
prod._sync_and_close(fd)
prod._promote_staging_file(STAGING, FINAL)
final_stat = os.stat(UPLOADS / FINAL, follow_symlinks=False)
record = File(
    storage_key="uploads/" + FINAL,
    original_filename=FINAL,
    mime_type="application/pdf",
    size_bytes=len(PDF_BYTES),
    sha256=hashlib.sha256(PDF_BYTES).hexdigest(),
    file_type="standard_pdf",
)
read_fd = prepare_pdf._open_file_record(record)
try:
    data = os.read(read_fd, 65536)
    read_ino = os.fstat(read_fd).st_ino
finally:
    os.close(read_fd)
prod._unlink_upload_names((STAGING, FINAL))
report = {
    "ok": True,
    "case": GRANT["fake_cases"],
    "read_sha": hashlib.sha256(data).hexdigest(),
    "read_size": len(data),
    "final_ino": final_stat.st_ino,
    "read_ino": read_ino,
    "mode": final_stat.st_mode & 0o777,
    "nlink": final_stat.st_nlink,
    "files": sorted(path.name for path in UPLOADS.iterdir()) if UPLOADS.exists() else [],
    "uploads_exists": UPLOADS.exists(),
    "storage_exists": STORAGE.exists(),
    "open_fds": sorted(OPEN_FDS),
}
print(json.dumps(report))
'''

TAKEOVER_API_PRODUCER_BODY = r'''
import asyncio

from app.services.imports import artifacts as artifact_store

# 与 API 一样复用同一个事件循环，避免 Linux 在每次清理前重新探测 pidfd。
runner = asyncio.Runner()
runner.get_loop()
fd = prod._open_staging_file(STAGING)
prod._write_chunk(fd, PDF_BYTES)
prod._sync_and_close(fd)
prod._promote_staging_file(STAGING, FINAL)
pdf_stat = os.stat(UPLOADS / FINAL, follow_symlinks=False)

CASES = [
    (b"%PDF-1.7\nGENERATED\n%%EOF\n", ".pdf", "generated.pdf", "application/pdf"),
    (b"\x89PNG\r\n\x1a\nGENERATED", ".png", "generated.png", "image/png"),
    (b'{"generated": true}\n', ".json", "generated.json", "application/json"),
]
created = []
results = []
for content, suffix, filename, mime in CASES:
    upload = artifact_store.store_binary_asset(
        content,
        suffix=suffix,
        filename=filename,
        mime_type=mime,
        max_bytes=1024 * 1024,
    )
    path = UPLOADS / upload.final_name
    info = os.stat(path, follow_symlinks=False)
    results.append(
        {
            "suffix": suffix,
            "storage_key": upload.storage_key,
            "final_name": upload.final_name,
            "original_filename": upload.original_filename,
            "mime_type": upload.mime_type,
            "size_bytes": upload.size_bytes,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "expected_sha256": hashlib.sha256(content).hexdigest(),
            "ino": info.st_ino,
            "mode": info.st_mode & 0o777,
            "nlink": info.st_nlink,
            "staging_exists": (UPLOADS / upload.staging_name).exists(),
        }
    )
    created.append(upload)

before_cleanup = sorted(path.name for path in UPLOADS.iterdir())
try:
    for upload in created:
        runner.run(prod.remove_stored_upload(upload))
finally:
    runner.close()
report = {
    "ok": True,
    "case": GRANT["fake_cases"],
    "results": results,
    "pdf_sha": hashlib.sha256((UPLOADS / FINAL).read_bytes()).hexdigest(),
    "pdf_ino": pdf_stat.st_ino,
    "pdf_mode": pdf_stat.st_mode & 0o777,
    "pdf_nlink": pdf_stat.st_nlink,
    "before_cleanup": before_cleanup,
    "files": sorted(path.name for path in UPLOADS.iterdir()) if UPLOADS.exists() else [],
    "tmp_entries": sorted(path.name for path in TMP.iterdir()),
    "open_fds": sorted(OPEN_FDS),
}
print(json.dumps(report))
'''

TAKEOVER_CASE_GATE_BODY = r'''
import e2e_artifact_permissions as permissions
import e2e_storage_guard as storage_guard

VARIANTS = (
    "import_worker_takeover_v2",
    "import_worker_takeover,plain_with_source_tag",
    "Import_Worker_Takeover",
    "import_worker_takeover ",
    "ximport_worker_takeover",
    "import_worker_takeover/import_pipeline",
    ["import_worker_takeover"],
    None,
)
GUARD = storage_guard._INSTALLED
BASE_GRANT = dict(GRANT)
BASE_SETTINGS = backend._settings


def listing():
    return sorted(path.name for path in UPLOADS.iterdir()) if UPLOADS.exists() else []


def attempt_case(value):
    if value is None:
        GRANT.pop("fake_cases", None)
    else:
        GRANT["fake_cases"] = value
    error_type = None
    leaked = False
    try:
        permissions.install_artifact_permissions()
    except Exception as exc:
        error_type = type(exc).__name__
        text = str(exc)
        leaked = any(marker in text for marker in (str(BASE), "b" * 64, "SENTINEL"))
    finally:
        GRANT.clear()
        GRANT.update(BASE_GRANT)
        backend._settings = BASE_SETTINGS
    return {
        "case": repr(value),
        "error_type": error_type,
        "leaked": leaked,
        "installed": permissions._INSTALLED,
        "authority": GUARD._artifact_live is not None,
        "files": listing(),
    }


rejected = [attempt_case(value) for value in VARIANTS]
GRANT["fake_cases"] = "import_worker_takeover"
permissions.install_artifact_permissions()
installed = {
    "installed": permissions._INSTALLED,
    "authority": GUARD._artifact_live is not None,
}

from app.services.imports import artifacts as artifact_store
from app.services.imports import files as files_module
from app.services.imports.stages import mineru, prepare_pdf

SAVED = {
    "store": artifact_store.store_binary_asset,
    "persist": mineru._persist_bytes,
    "promote": files_module._promote_staging_file,
    "unlink": files_module._unlink_upload_names,
    "promote_open": prepare_pdf._promote_open_asset,
}


def produce(content, filename):
    result = {}
    try:
        upload = artifact_store.store_binary_asset(
            content,
            suffix=".json",
            filename=filename,
            mime_type="application/json",
            max_bytes=1024 * 1024,
        )
    except BaseException as exc:
        result["error_type"] = type(exc).__name__
        result["error"] = str(exc)
    else:
        path = UPLOADS / upload.final_name
        info = os.stat(path, follow_symlinks=False)
        result["final_name"] = upload.final_name
        result["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        result["expected_sha256"] = hashlib.sha256(content).hexdigest()
        result["ino"] = info.st_ino
        result["mode"] = info.st_mode & 0o777
        result["nlink"] = info.st_nlink
    result["files"] = listing()
    return result


first = produce(b'{"takeover": 1}\n', "first.json")
GRANT["fake_cases"] = "import_worker_takeover_v2"
revoked = produce(b'{"takeover": 2}\n', "second.json")
GRANT["fake_cases"] = "import_worker_takeover"
backend._settings = lambda supplied=None: {**VALUES, "JWT_SECRET": "k" * 64}
seal_replaced = produce(b'{"takeover": 3}\n', "third.json")
backend._settings = BASE_SETTINGS
recovered = produce(b'{"takeover": 4}\n', "fourth.json")
first_path = UPLOADS / first["final_name"]
first_after_stat = os.stat(first_path, follow_symlinks=False)
first_after = {
    "ino": first_after_stat.st_ino,
    "nlink": first_after_stat.st_nlink,
    "mode": first_after_stat.st_mode & 0o777,
    "sha256": hashlib.sha256(first_path.read_bytes()).hexdigest(),
}

identities = {
    "store": artifact_store.store_binary_asset is SAVED["store"],
    "persist": mineru._persist_bytes is SAVED["persist"],
    "promote": files_module._promote_staging_file is SAVED["promote"],
    "unlink": files_module._unlink_upload_names is SAVED["unlink"],
    "promote_open": prepare_pdf._promote_open_asset is SAVED["promote_open"],
}
print(
    json.dumps(
        {
            "ok": True,
            "rejected": rejected,
            "installed": installed,
            "first": first,
            "revoked": revoked,
            "seal_replaced": seal_replaced,
            "recovered": recovered,
            "first_after": first_after,
            "identities": identities,
            "files": listing(),
            "tmp_entries": sorted(path.name for path in TMP.iterdir()),
            "open_fds": sorted(OPEN_FDS),
        },
        sort_keys=True,
    )
)
'''

TAKEOVER_INSTALL_CASE_ONLY_BODY = r'''
import e2e_artifact_permissions as permissions
import e2e_storage_guard as storage_guard

GUARD = storage_guard._INSTALLED
result = {}
try:
    permissions.install_artifact_permissions()
except Exception as exc:
    result["error_type"] = type(exc).__name__
    result["error"] = str(exc)
else:
    result["ok"] = True
result["installed"] = permissions._INSTALLED
result["authority"] = GUARD._artifact_live is not None
result["scope_matches"] = GUARD._scope == storage_guard._scope(GRANT)
result["files"] = sorted(path.name for path in UPLOADS.iterdir()) if UPLOADS.exists() else []
print(json.dumps(result))
'''

INSTALL_REJECT_BODY = r"""
import app.services.imports.artifacts as artifact_store
import app.services.imports.files as files_module
import app.services.imports.stages.mineru as mineru
import app.services.imports.stages.prepare_pdf as prepare_pdf
import e2e_artifact_permissions

SAVED = {
    "persist": mineru._persist_bytes,
    "store": artifact_store.store_binary_asset,
    "open_rw": prepare_pdf._open_staging_readwrite,
    "promote_open": prepare_pdf._promote_open_asset,
    "new_asset": prepare_pdf._new_asset,
    "promote": files_module._promote_staging_file,
}
ALIASED = {
    "open_rw": (mineru._open_staging_readwrite, prepare_pdf._open_staging_readwrite),
    "promote_open": (mineru._promote_open_asset, prepare_pdf._promote_open_asset),
    "new_asset": (mineru._new_asset, prepare_pdf._new_asset),
    "write_chunk": (mineru._write_chunk, prepare_pdf._write_chunk),
    "cleanup_asset": (mineru._cleanup_asset, prepare_pdf._cleanup_asset),
    "open_file_record": (mineru._open_file_record, prepare_pdf._open_file_record),
}

BASE_GRANT = dict(GRANT)
BASE_VALUES = dict(VALUES)
NONCE = BASE_GRANT["capability"]["ownership_nonce"]
TOKEN_MARKERS = (str(BASE), NONCE, "SENTINEL")


def identities():
    current = {
        "persist": mineru._persist_bytes,
        "store": artifact_store.store_binary_asset,
        "open_rw": prepare_pdf._open_staging_readwrite,
        "promote_open": prepare_pdf._promote_open_asset,
        "new_asset": prepare_pdf._new_asset,
        "promote": files_module._promote_staging_file,
    }
    return {name: value is SAVED[name] for name, value in current.items()}


def aliases_intact():
    current = {
        "open_rw": (mineru._open_staging_readwrite, prepare_pdf._open_staging_readwrite),
        "promote_open": (mineru._promote_open_asset, prepare_pdf._promote_open_asset),
        "new_asset": (mineru._new_asset, prepare_pdf._new_asset),
        "write_chunk": (mineru._write_chunk, prepare_pdf._write_chunk),
        "cleanup_asset": (mineru._cleanup_asset, prepare_pdf._cleanup_asset),
        "open_file_record": (mineru._open_file_record, prepare_pdf._open_file_record),
    }
    return {name: left is right for name, (left, right) in current.items()}


def restore():
    backend._PURPOSE = ROLE
    backend.require_backend_context = lambda: dict(BASE_GRANT)
    backend.require_setup_context = lambda: dict(BASE_GRANT)
    backend._settings = lambda supplied=None: dict(BASE_VALUES)


def attempt(grant, purpose, settings):
    backend._PURPOSE = purpose
    backend.require_backend_context = lambda: dict(grant)
    backend.require_setup_context = lambda: dict(grant)
    backend._settings = lambda supplied=None: dict(settings)
    error_type = None
    leaked = False
    try:
        e2e_artifact_permissions.install_artifact_permissions()
    except Exception as exc:
        error_type = type(exc).__name__
        text = str(exc)
        leaked = any(marker in text for marker in TOKEN_MARKERS)
    return error_type, leaked, identities(), aliases_intact()


cases = []


def run_case(name, *, purpose=None, overrides=None, settings=None):
    grant = dict(BASE_GRANT, **(overrides or {}))
    try:
        error_type, leaked, idmap, aliases = attempt(
            grant, purpose or ROLE, settings or BASE_VALUES
        )
    finally:
        restore()
    cases.append(
        {
            "name": name,
            "rejected": error_type is not None,
            "error_type": error_type,
            "leaked": leaked,
            "identities": idmap,
            "aliases": aliases,
        }
    )


run_case("purpose_setup", purpose="setup", overrides={"purpose": "setup"})
run_case("purpose_frontend", purpose="frontend", overrides={"purpose": "frontend"})
run_case("fake_cases_extra", overrides={"fake_cases": "import_pipeline_extra"})
run_case("metadata_true", overrides={"metadata": True})
run_case("auth_bypass_one", overrides={"auth_bypass": "1"})
run_case("run_id_changed", overrides={"run_id": "e" * 32})
run_case(
    "nonce_changed",
    overrides={
        "capability": {
            "ownership_nonce": "f" * 64,
            "postgres": BASE_GRANT["capability"]["postgres"],
            "redis": BASE_GRANT["capability"]["redis"],
        }
    },
)
run_case("storage_changed", overrides={"storage": str(BASE / "other-storage")})
run_case("seal_mismatch", settings={**BASE_VALUES, "JWT_SECRET": "k" * 64})

real_store = artifact_store.store_binary_asset
artifact_store.store_binary_asset = object()
try:
    atomic_error, atomic_leaked, atomic_identities, atomic_aliases = attempt(
        dict(BASE_GRANT), ROLE, BASE_VALUES
    )
finally:
    artifact_store.store_binary_asset = real_store
    restore()
atomic_restored = artifact_store.store_binary_asset is real_store

final_error = None
try:
    e2e_artifact_permissions.install_artifact_permissions()
except Exception as exc:
    final_error = type(exc).__name__
final_callable = callable(mineru._persist_bytes) and callable(
    artifact_store.store_binary_asset
)
final_aliases = aliases_intact()

pdf_stat = os.stat(UPLOADS / FINAL)
pdf_bytes = (UPLOADS / FINAL).read_bytes()
print(
    json.dumps(
        {
            "ok": True,
            "pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
            "pdf_size": len(pdf_bytes),
            "pdf_mode": stat.S_IMODE(pdf_stat.st_mode),
            "pdf_nlink": pdf_stat.st_nlink,
            "uploads_files": sorted(os.listdir(UPLOADS)),
            "tmp_entries": sorted(os.listdir(TMP)),
            "open_fds": OPEN_FDS,
            "cases": cases,
            "atomic": {
                "rejected": atomic_error is not None,
                "error_type": atomic_error,
                "leaked": atomic_leaked,
                "identities": atomic_identities,
                "aliases": atomic_aliases,
                "restored": atomic_restored,
            },
            "final_error": final_error,
            "final_callable": final_callable,
            "final_aliases": final_aliases,
        },
        sort_keys=True,
    )
)
"""

CLEANUP_POSITIVE_BODY = r"""
import asyncio
import errno

import app.services.imports.artifacts as artifact_store
if os.environ.get("ARTIFACT_TEST_LOAD_APP", "1") == "1":
    import app.services.imports.files as prod
    import app.services.imports.stages.prepare_pdf as prepare_pdf


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def listing():
    return sorted(path.name for path in UPLOADS.iterdir())


first = artifact_store.store_binary_asset(
    b'{"cleanup": 1}\n',
    suffix=".json",
    filename="first.json",
    mime_type="application/json",
    max_bytes=1024 * 1024,
)
second = artifact_store.store_binary_asset(
    b"\x89PNG\r\n\x1a\nCLEANUP",
    suffix=".png",
    filename="second.png",
    mime_type="image/png",
    max_bytes=1024 * 1024,
)
before = listing()

# Single-final seam: the real production call site in prepare_pdf passes only
# the final name of a registered artifact pair.
prepare_pdf._unlink_upload_names((first.final_name,))
after_single = listing()

# Full pair cleanup through the real async entry (it runs the helper in a
# worker thread via anyio.to_thread.run_sync).
asyncio.run(prod.remove_stored_upload(second))
after_pair = listing()

root_fd = os.open(STORAGE, os.O_RDONLY | os.O_DIRECTORY)
try:
    try:
        os.rmdir("uploads", dir_fd=root_fd)
        rmdir_ok = True
        rmdir_enotempty = False
    except OSError as error:
        rmdir_ok = False
        rmdir_enotempty = error.errno == errno.ENOTEMPTY
finally:
    os.close(root_fd)

report = {
    "ok": True,
    "pdf_sha": sha(UPLOADS / FINAL),
    "pdf_kept": (UPLOADS / FINAL).exists(),
    "first_final": first.final_name,
    "second_final": second.final_name,
    "before": before,
    "after_single": after_single,
    "after_pair": after_pair,
    "rmdir_ok": rmdir_ok,
    "rmdir_enotempty": rmdir_enotempty,
    "uploads_files": listing(),
    "tmp_entries": sorted(path.name for path in TMP.iterdir()),
    "open_fds": sorted(OPEN_FDS),
}
print(json.dumps(report))
"""

CLEANUP_REJECT_BODY = r"""
import asyncio

import app.services.imports.artifacts as artifact_store
import app.services.imports.files as prod
from app.services.imports.files import StoredUpload

# One case per worker process: the test runs every case in its own scratch
# root so a tampered scene cannot poison the next one.
CASE = os.environ.get("CLEANUP_CASE", "")
REPLACED = b"%PDF-1.7\nREPLACED-FINAL\n%%EOF\n"
# Valid UUID4, different from the promoted original upload and from every
# artifact created below; this pair is never registered in this process.
UNREGISTERED_UUID = "0f0e0d0c-0b0a-4c0b-8c0b-0a0908070605"


def listing():
    return sorted(path.name for path in UPLOADS.iterdir())


def scene():
    return {
        name: hashlib.sha256((UPLOADS / name).read_bytes()).hexdigest()
        for name in listing()
    }


def attempt(action):
    before = scene()
    error_type = None
    error_is_runtime = False
    try:
        action()
    except Exception as error:
        failure = _project_exception(error)
        error_type = failure["exception"]
        error_is_runtime = isinstance(error, RuntimeError)
    after = scene()
    return {
        "refused": error_type is not None,
        "error_type": error_type,
        "error_is_runtime": error_is_runtime,
        "unchanged": before == after,
        "files": sorted(after),
    }


def forged(staging_name, final_name, payload):
    return StoredUpload(
        storage_key="uploads/" + final_name,
        staging_name=staging_name,
        final_name=final_name,
        original_filename=final_name,
        mime_type="application/json",
        size_bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
    )


report = {
    "case": CASE,
    "ok": True,
    "pdf_sha": hashlib.sha256((UPLOADS / FINAL).read_bytes()).hexdigest(),
    "pdf_kept": (UPLOADS / FINAL).exists(),
}

if CASE == "unregistered_pair":
    payload = b'{"unregistered": 1}\n'
    source = artifact_store.store_binary_asset(
        payload,
        suffix=".json",
        filename="unregistered.json",
        mime_type="application/json",
        max_bytes=1024 * 1024,
    )
    forged_final = UNREGISTERED_UUID + ".json"
    forged_staging = "." + forged_final + ".staging"
    external_rename(UPLOADS / source.final_name, UPLOADS / forged_final)
    result = attempt(
        lambda: asyncio.run(
            prod.remove_stored_upload(forged(forged_staging, forged_final, payload))
        )
    )
    report.update(result)
    report["forged_final_kept"] = (UPLOADS / forged_final).exists()
    report["forged_sha"] = (
        hashlib.sha256((UPLOADS / forged_final).read_bytes()).hexdigest()
        if (UPLOADS / forged_final).exists()
        else None
    )
    report["forged_expected"] = hashlib.sha256(payload).hexdigest()

elif CASE == "original_upload_final":
    result = attempt(
        lambda: asyncio.run(
            prod.remove_stored_upload(forged(STAGING, FINAL, PDF_BYTES))
        )
    )
    report.update(result)

elif CASE == "replaced_final":
    target = artifact_store.store_binary_asset(
        b'{"replaced": 1}\n',
        suffix=".json",
        filename="replaced.json",
        mime_type="application/json",
        max_bytes=1024 * 1024,
    )
    replacement = TMP / "replacement"
    replacement.write_bytes(REPLACED)
    external_rename(replacement, UPLOADS / target.final_name)
    result = attempt(lambda: asyncio.run(prod.remove_stored_upload(target)))
    report.update(result)
    report["target_final"] = target.final_name
    report["replaced_sha"] = (
        hashlib.sha256((UPLOADS / target.final_name).read_bytes()).hexdigest()
        if (UPLOADS / target.final_name).exists()
        else None
    )
    report["replaced_expected"] = hashlib.sha256(REPLACED).hexdigest()

elif CASE == "revoked":
    payload = b'{"revoked": 1}\n'
    target = artifact_store.store_binary_asset(
        payload,
        suffix=".json",
        filename="revoked.json",
        mime_type="application/json",
        max_bytes=1024 * 1024,
    )
    expected = hashlib.sha256(payload).hexdigest()
    saved_context = backend.require_backend_context
    backend.require_backend_context = lambda: dict(GRANT, run_id="e" * 32)
    try:
        result = attempt(lambda: asyncio.run(prod.remove_stored_upload(target)))
    finally:
        backend.require_backend_context = saved_context
    report.update(result)
    report["target_final"] = target.final_name
    report["artifact_sha"] = (
        hashlib.sha256((UPLOADS / target.final_name).read_bytes()).hexdigest()
        if (UPLOADS / target.final_name).exists()
        else None
    )
    report["artifact_expected"] = expected

elif CASE == "directory_changed":
    payload = b'{"changed": 1}\n'
    target = artifact_store.store_binary_asset(
        payload,
        suffix=".json",
        filename="changed.json",
        mime_type="application/json",
        max_bytes=1024 * 1024,
    )
    expected = hashlib.sha256(payload).hexdigest()
    external_rename(UPLOADS, STORAGE / "uploads-old")
    external_mkdir(UPLOADS)
    try:
        result = attempt(lambda: asyncio.run(prod.remove_stored_upload(target)))
        report.update(result)
        report["old_scene"] = sorted(
            path.name for path in (STORAGE / "uploads-old").iterdir()
        )
        old_path = STORAGE / "uploads-old" / target.final_name
        report["old_sha"] = (
            hashlib.sha256(old_path.read_bytes()).hexdigest()
            if old_path.exists()
            else None
        )
    finally:
        external_rmdir(UPLOADS)
        external_rename(STORAGE / "uploads-old", UPLOADS)
    report["target_final"] = target.final_name
    report["artifact_sha"] = (
        hashlib.sha256((UPLOADS / target.final_name).read_bytes()).hexdigest()
        if (UPLOADS / target.final_name).exists()
        else None
    )
    report["artifact_expected"] = expected

else:
    report["ok"] = False
    report["unknown_case"] = True

report["uploads_files"] = listing()
report["tmp_entries"] = sorted(path.name for path in TMP.iterdir())
report["open_fds"] = sorted(OPEN_FDS)
print(json.dumps(report))
"""



LATE_FROM_IMPORT_BODY = r'''
import dis
import sys
import threading
import time

import e2e_artifact_permissions as artifact_permissions
import e2e_storage_guard as storage_guard
import app.services.imports.artifacts as artifacts

CANONICAL = dict(GRANT)
ORIGINAL = artifacts.store_binary_asset
GRAB = {}
STATE = {}
START = threading.Event()
GRABBED = threading.Event()
RELEASE = threading.Event()
CALLS = {"n": 0}
STORE_OPS = frozenset((dis.opmap["STORE_FAST"], dis.opmap["STORE_NAME"]))


def _importer_parked_on_audit_lock(ident):
    if ident is None:
        return False
    current = sys._current_frames().get(ident)
    saw_grab = False
    saw_guard_audit = False
    while current is not None:
        code = current.f_code
        if code.co_name == "grab":
            saw_grab = True
        elif code.co_name == "audit" and code.co_filename.endswith("e2e_storage_guard.py"):
            saw_guard_audit = True
        current = current.f_back
    return saw_grab and saw_guard_audit


def require():
    CALLS["n"] += 1
    if CALLS["n"] == 3:
        START.set()
        deadline = time.monotonic() + 5.0
        stable_hits = 0
        while time.monotonic() < deadline and not GRABBED.is_set():
            if _importer_parked_on_audit_lock(thread.ident):
                stable_hits += 1
                if stable_hits >= 2:
                    break
            else:
                stable_hits = 0
            time.sleep(0.001)
        STATE["parked_on_audit_lock"] = stable_hits >= 2
        STATE["grabbed"] = GRABBED.wait(0.02)
        return dict(CANONICAL, run_id="b" * 32)
    return dict(CANONICAL)


backend.require_backend_context = require

FRAME = {"frame": None}


def tracer(frame, event, arg):
    if frame is not FRAME["frame"]:
        return None
    if event == "opcode":
        if frame.f_code.co_code[frame.f_lasti] in STORE_OPS and "value" not in GRAB:
            GRABBED.set()
            RELEASE.wait(20)
    return tracer


def grab():
    sys.settrace(tracer)
    frame = sys._getframe()
    FRAME["frame"] = frame
    frame.f_trace = tracer
    frame.f_trace_opcodes = True
    START.wait(20)
    from app.services.imports.stages.layout import store_binary_asset

    GRAB["value"] = store_binary_asset


thread = threading.Thread(target=grab, daemon=True)
thread.start()

install_error = None
try:
    artifact_permissions.install_artifact_permissions()
except BaseException as error:
    install_error = type(error).__name__
RELEASE.set()
thread.join(20)

layout = sys.modules.get("app.services.imports.stages.layout")
captured = GRAB.get("value")
guard = storage_guard._INSTALLED
rollback = {
    "installed": artifact_permissions._INSTALLED,
    "authority": guard._artifact_live is not None,
    "artifacts_original": getattr(artifacts, "store_binary_asset", None) is ORIGINAL,
    "module_original": getattr(layout, "store_binary_asset", None) is ORIGINAL,
    "captured_is_original": captured is ORIGINAL,
}

backend.require_backend_context = lambda: dict(CANONICAL)
second_error = None
second_ok = False
try:
    artifact_permissions.install_artifact_permissions()
    second_ok = True
except BaseException as error:
    second_error = type(error).__name__

report = {
    "install_error": install_error,
    "parked_on_audit_lock": bool(STATE.get("parked_on_audit_lock")),
    "grabbed": bool(STATE.get("grabbed")),
    "captured_is_original": captured is ORIGINAL,
    "captured_is_current": captured is not None and captured is getattr(artifacts, "store_binary_asset", None),
    "rollback": rollback,
    "second_ok": second_ok,
    "second_error": second_error,
    "second_alias_ok": (getattr(layout, "store_binary_asset", None) is not None
                        and getattr(layout, "store_binary_asset", None)
                        is getattr(artifacts, "store_binary_asset", None)
                        and getattr(artifacts, "store_binary_asset", None) is not ORIGINAL),
    "open_fds": sorted(OPEN_FDS),
}
print(json.dumps(report))
'''

PARTIAL_FREEZE_WRITER_REUSE_BODY = r'''
import threading
import uuid

import app.services.imports.stages.mineru as mineru
from app.services.imports import artifacts as artifact_store
from e2e_import_fixture import build_import_fixture

PDF = build_import_fixture().pdf_bytes
CONTENT = b"# mineru markdown\n"
STATE = {
    "a_fd": None,
    "b_fd": None,
    "paused": False,
    "lseeks": 0,
    "a_paused": threading.Event(),
    "b_created": threading.Event(),
    "b_release": threading.Event(),
    "b_hold": threading.Event(),
}
DUMMIES = []
FREE_SLOTS = 2


def occupy():
    DUMMIES.append(REAL_OPEN("/dev/null", os.O_RDONLY))


def free_below(limit):
    return [number for number in range(3, limit) if not os.path.exists(f"/dev/fd/{number}")]


ORIGINAL_FSYNC = os.fsync
ORIGINAL_LSEEK = os.lseek
GUARD_CLOSE = os.close


def lseek_hook(fd, offset, whence):
    result = ORIGINAL_LSEEK(fd, offset, whence)
    if fd == STATE["a_fd"]:
        STATE["lseeks"] += 1
        if STATE["lseeks"] == 2:
            # A saved duplicate sharing this description wrote one byte after
            # the freeze snapshot, so the re-check sees a moved offset.
            return result + 1
    return result


def a_fsync_hook(fd):
    if STATE["a_fd"] is None:
        STATE["a_fd"] = fd
    return ORIGINAL_FSYNC(fd)


def a_work():
    session = RecordingSession()
    job = type("Job", (), {"id": uuid.uuid4()})()
    try:
        mineru._persist_bytes(
            session, job, [], CONTENT, suffix=".md",
            artifact_type="mineru_markdown",
            artifact_version=mineru.DEFAULT_ARTIFACT_VERSION,
            filename="result.md", mime_type="text/markdown; charset=utf-8",
            file_type="mineru_markdown", metadata={})
        STATE["a_error"] = None
    except BaseException as error:
        STATE["a_error"] = type(error).__name__
        STATE["a_control"] = (str(error).startswith("E2E_CONTROL: ")
                              or str(error).startswith("E2E_ARTIFACT_PERMIT: "))


def close_hook(fd):
    if fd == STATE["a_fd"] and not STATE["paused"]:
        STATE["paused"] = True
        STATE["a_paused"].set()
        STATE["b_release"].wait(20)
    try:
        return GUARD_CLOSE(fd)
    except BaseException as error:
        STATE["a_close_error"] = type(error).__name__
        STATE["a_close_control"] = (str(error).startswith("E2E_CONTROL: ")
                                    or str(error).startswith("E2E_ARTIFACT_PERMIT: "))
        raise


def b_work():
    try:
        stored = artifact_store.store_binary_asset(
            PDF, suffix=".pdf", filename="b.pdf",
            mime_type="application/pdf", max_bytes=1 << 20)
        STATE["b_ok"] = True
        STATE["b_sha"] = stored.sha256
        STATE["b_final"] = stored.final_name
    except BaseException as error:
        STATE["b_ok"] = False
        STATE["b_error"] = type(error).__name__


def b_fsync_hook(fd):
    if STATE["b_fd"] is None:
        STATE["b_fd"] = fd
        STATE["b_created"].set()
        STATE["b_hold"].wait(20)
    return ORIGINAL_FSYNC(fd)


for _ in range(20):
    occupy()

os.fsync = a_fsync_hook
os.lseek = lseek_hook
os.close = close_hook
a_thread = threading.Thread(target=a_work, daemon=True)
a_thread.start()
STATE["a_paused"].wait(30)

if STATE["a_fd"] is not None:
    free = free_below(STATE["a_fd"])
    while len(free) < FREE_SLOTS and DUMMIES:
        REAL_CLOSE(DUMMIES.pop(0))
        free = free_below(STATE["a_fd"])
    while len(free) > FREE_SLOTS:
        occupy()
        free = free_below(STATE["a_fd"])

os.fsync = b_fsync_hook
b_thread = threading.Thread(target=b_work, daemon=True)
b_thread.start()
STATE["b_created"].wait(30)
STATE["b_release"].set()
a_thread.join(30)
STATE["b_hold"].set()
b_thread.join(30)
os.close = GUARD_CLOSE
os.fsync = ORIGINAL_FSYNC
os.lseek = ORIGINAL_LSEEK

uploads = sorted(path.name for path in UPLOADS.iterdir()) if UPLOADS.exists() else []
staging_names = [name for name in uploads if name.endswith(".md.staging")]
report = {
    "a_error": STATE.get("a_error"),
    "a_control": STATE.get("a_control"),
    "a_fd": STATE.get("a_fd"),
    "b_fd": STATE.get("b_fd"),
    "reused": STATE.get("b_fd") is not None and STATE.get("b_fd") == STATE.get("a_fd"),
    "b_ok": STATE.get("b_ok"),
    "b_error": STATE.get("b_error"),
    "b_sha": STATE.get("b_sha"),
    "b_bytes_ok": bool(
        STATE.get("b_final")
        and (UPLOADS / STATE["b_final"]).is_file()
        and (UPLOADS / STATE["b_final"]).read_bytes() == PDF
    ),
    "a_close_error": STATE.get("a_close_error"),
    "a_close_control": STATE.get("a_close_control"),
    "pdf_sha": hashlib.sha256(PDF).hexdigest(),
    "uploads_files": uploads,
    "staging_present": len(staging_names) == 1 and (UPLOADS / staging_names[0]).exists(),
    "open_fds": sorted(OPEN_FDS),
}
print(json.dumps(report))
'''

API_UPLOAD_WRITER_REUSE_BODY = r'''
import asyncio
import io

from starlette.datastructures import Headers, UploadFile

import app.services.imports.files as files
from app.services.imports import artifacts as artifact_store
from e2e_import_fixture import build_import_fixture

PDF = build_import_fixture().pdf_bytes
STATE = {}
DUMMIES = []
FREE_SLOTS = 5


def occupy():
    DUMMIES.append(REAL_OPEN("/dev/null", os.O_RDONLY))


def free_below(limit):
    return [number for number in range(3, limit) if not os.path.exists(f"/dev/fd/{number}")]


ORIGINAL_STAGING = files._open_staging_file
ORIGINAL_CHUNK = files._write_chunk
ORIGINAL_FSYNC = os.fsync


def fsync_hook(fd):
    if "saved" not in STATE:
        STATE["a_fd"] = fd
        STATE["saved"] = REAL_DUP(fd)
    return ORIGINAL_FSYNC(fd)


def staging_hook(name):
    fd = ORIGINAL_STAGING(name)
    STATE["b_staging"] = fd
    return fd


def chunk_hook(fd, chunk):
    if "late" not in STATE:
        try:
            os.close(STATE["saved"])
            STATE["late"] = "returned"
        except BaseException as error:
            STATE["late"] = type(error).__name__
            STATE["late_control"] = (str(error).startswith("E2E_CONTROL: ")
                                     or str(error).startswith("E2E_ARTIFACT_PERMIT: "))
    return ORIGINAL_CHUNK(fd, chunk)


for _ in range(20):
    occupy()

os.fsync = fsync_hook
a_error = None
a_sha = None
try:
    stored_a = artifact_store.store_binary_asset(
        PDF, suffix=".pdf", filename="a.pdf",
        mime_type="application/pdf", max_bytes=1 << 20)
    a_sha = stored_a.sha256
except BaseException as error:
    a_error = type(error).__name__
finally:
    os.fsync = ORIGINAL_FSYNC

if "saved" in STATE:
    REAL_CLOSE(STATE["saved"])
    free = free_below(STATE["saved"])
    while len(free) < FREE_SLOTS and DUMMIES:
        REAL_CLOSE(DUMMIES.pop(0))
        free = free_below(STATE["saved"])
    while len(free) > FREE_SLOTS:
        occupy()
        free = free_below(STATE["saved"])

files._open_staging_file = staging_hook
files._write_chunk = chunk_hook
b_error = None
b_ok = False
b_final = None
b_sha = None
stored_b = None
runner = asyncio.Runner()
try:
    upload = UploadFile(file=io.BytesIO(PDF), filename="b.pdf",
                        headers=Headers({"content-type": "application/pdf"}))
    stored_b = runner.run(files.save_pdf_upload(upload))
except BaseException as error:
    b_error = type(error).__name__
finally:
    files._open_staging_file = ORIGINAL_STAGING
    files._write_chunk = ORIGINAL_CHUNK

if b_error is None and stored_b is not None:
    try:
        runner.run(files.promote_stored_upload(stored_b))
        b_ok = True
        b_final = stored_b.final_name
        b_sha = stored_b.sha256
    except BaseException as error:
        b_error = type(error).__name__

runner.close()
final_path = UPLOADS / b_final if b_final else None
uploads = sorted(path.name for path in UPLOADS.iterdir()) if UPLOADS.exists() else []
report = {
    "a_error": a_error,
    "a_sha": a_sha,
    "a_fd": STATE.get("a_fd"),
    "saved_d": STATE.get("saved"),
    "b_staging": STATE.get("b_staging"),
    "reused": STATE.get("b_staging") is not None and STATE.get("b_staging") == STATE.get("saved"),
    "late": STATE.get("late"),
    "late_control": STATE.get("late_control"),
    "b_ok": b_ok,
    "b_error": b_error,
    "b_final": b_final,
    "b_sha": b_sha,
    "b_bytes_ok": bool(final_path and final_path.is_file() and final_path.read_bytes() == PDF),
    "pdf_sha": hashlib.sha256(PDF).hexdigest(),
    "uploads_files": uploads,
    "open_fds": sorted(OPEN_FDS),
}
print(json.dumps(report))
'''

GENERATION_TOKEN_BODY = r"""
DUMMIES = []
for _ in range(12):
    DUMMIES.append(REAL_OPEN("/dev/null", os.O_RDONLY))

TOKEN_FILE = TMP / "token.txt"
NEW_FILE = TMP / "token-new.txt"
fd = os.open(TOKEN_FILE, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
os.write(fd, b"first")
dup = os.dup(fd)
dup2 = os.dup2(dup, fd)
state = {
    "open_is_int": isinstance(fd, int),
    "open_plain_int": type(fd) is int,
    "dup_is_int": isinstance(dup, int),
    "dup_plain_int": type(dup) is int,
    "dup2_is_int": isinstance(dup2, int),
    "dup2_plain_int": type(dup2) is int,
    "open_number": int(fd),
}
# ``os.dup2`` returns the current token for the target descriptor; the token
# captured before the call must not be used to close the current occupant.
current = dup2 if isinstance(dup2, int) else fd
state["current_number"] = int(current)
state["current_writable"] = os.write(current, b"second") == 6
os.close(dup)
os.close(current)
new_fd = os.open(NEW_FILE, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
state["new_number"] = int(new_fd)
state["reused"] = int(new_fd) == state["open_number"]
try:
    os.close(fd)
    state["stale_close"] = "returned"
except BaseException as error:
    state["stale_close"] = type(error).__name__
    state["stale_control"] = (str(error).startswith("E2E_CONTROL: ")
                              or str(error).startswith("E2E_ARTIFACT_PERMIT: "))
try:
    os.fstat(new_fd)
    state["new_still_open"] = True
except BaseException:
    state["new_still_open"] = False
state["new_writable"] = os.write(new_fd, b"third") == 5
raw = int(new_fd)
try:
    state["int_write"] = "returned" if os.write(raw, b"!") == 1 else "short"
except BaseException as error:
    state["int_write"] = type(error).__name__
os.close(new_fd)
state["open_fds"] = sorted(OPEN_FDS)
print(json.dumps(state))
"""

INT_DROP_TAINTED_BODY = r"""
import uuid

import app.services.imports.stages.mineru as mineru

CONTENT = b"# int drop\n"
STATE = {}
ORIGINAL_FSYNC = os.fsync


def fsync_hook(fd):
    if "saved" not in STATE:
        # Capture the *public* ``os.dup`` result: the generation-carrying,
        # int-compatible token, not a native plain-int duplicate.
        saved = os.dup(fd)
        STATE["saved"] = saved
        STATE["saved_is_int"] = isinstance(saved, int)
        STATE["saved_plain_int"] = type(saved) is int
    return ORIGINAL_FSYNC(fd)


os.fsync = fsync_hook
try:
    session = RecordingSession()
    job = type("Job", (), {"id": uuid.uuid4()})()
    mineru._persist_bytes(
        session, job, [], CONTENT, suffix=".md",
        artifact_type="mineru_markdown",
        artifact_version=mineru.DEFAULT_ARTIFACT_VERSION,
        filename="result.md", mime_type="text/markdown; charset=utf-8",
        file_type="mineru_markdown", metadata={})
    STATE["ok"] = True
except BaseException as error:
    STATE["ok"] = False
    STATE["error"] = type(error).__name__
finally:
    os.fsync = ORIGINAL_FSYNC

final_name = None
for name in sorted(path.name for path in UPLOADS.iterdir()):
    if name.endswith(".md"):
        final_name = name
STATE["final_name"] = final_name
STATE["final_sha_before"] = (
    hashlib.sha256((UPLOADS / final_name).read_bytes()).hexdigest()
    if final_name else None
)
saved = STATE.get("saved")
try:
    os.write(saved, b"Y")
    STATE["token_write"] = "returned"
except BaseException as error:
    STATE["token_write"] = type(error).__name__
    STATE["token_control"] = (str(error).startswith("E2E_CONTROL: ")
                              or str(error).startswith("E2E_ARTIFACT_PERMIT: "))
raw = int(saved) if saved is not None else None
try:
    os.write(raw, b"X")
    STATE["int_write"] = "returned"
except BaseException as error:
    STATE["int_write"] = type(error).__name__
    STATE["int_control"] = (str(error).startswith("E2E_CONTROL: ")
                            or str(error).startswith("E2E_ARTIFACT_PERMIT: "))
# The final artifact is read only *after* both rejected write attempts, so a
# refusal code cannot mask a byte change.
STATE["final_sha_after"] = (
    hashlib.sha256((UPLOADS / final_name).read_bytes()).hexdigest()
    if final_name else None
)
STATE["final_sha_ok"] = bool(
    STATE["final_sha_before"]
    and STATE["final_sha_after"]
    and STATE["final_sha_before"] == STATE["final_sha_after"]
    == hashlib.sha256(CONTENT).hexdigest()
)
STATE["open_fds"] = sorted(OPEN_FDS)
print(json.dumps(STATE))
"""

_SAFE_EXCEPTIONS = frozenset(
    {
        "AssertionError",
        "FileExistsError",
        "FileNotFoundError",
        "ImportError",
        "ImportStageError",
        "IndexError",
        "KeyError",
        "ModuleNotFoundError",
        "NameError",
        "NotADirectoryError",
        "NotImplementedError",
        "OSError",
        "PermissionError",
        "RuntimeError",
        "SystemExit",
        "TypeError",
        "UnicodeDecodeError",
        "ValueError",
    }
)
# Only repository files this suite really executes may appear in a failure
# frame, plus the fixed ``<string>`` marker for the ``-c`` probe bodies.  Any
# other basename (including one forged inside an exception message) is dropped.
_SAFE_FRAME_FILES = frozenset(
    {
        "<string>",
        "artifacts.py",
        "dispatcher.py",
        "e2e_backend.py",
        "e2e_import_transports.py",
        "e2e_storage_guard.py",
        "file_descriptors.py",
        "files.py",
        "mineru.py",
        "mineru_client.py",
        "prepare_pdf.py",
    }
)
# Likewise the function label must be a real symbol from those modules (or the
# fixed probe markers ``inner``/``<module>``/``tracked_open``/``tracked_close``).
_SAFE_FRAME_FUNCTIONS = frozenset(
    {
        "<module>",
        "audit",
        "inner",
        "link",
        "open",
        "store_binary_asset",
        "tracked_close",
        "tracked_open",
        "unlink",
        "_check_publication_rmdir",
        "_create_upload",
        "_deny",
        "_directory",
        "_live",
        "_new_asset",
        "_open_file_record",
        "_open_staging_file",
        "_open_staging_readwrite",
        "_open_uploads_directory",
        "_persist_bytes",
        "_promote_open_asset",
        "_promote_staging_file",
        "_sync_and_close",
        "_unlink_name",
        "_unlink_upload_names",
        "_verify_final",
        "_verify_link",
        "_verify_pair",
        "_write_chunk",
    }
)
_FRAME_PATTERN = re.compile(r'^  File "(?P<path>[^"]*)", line (?P<line>\d+), in (?P<function>.+)$')
_EXCEPTION_PATTERN = re.compile(r"^(?P<type>[A-Za-z_][A-Za-z0-9_.]*)(?::|$)")


def project_exception(error: BaseException) -> dict:
    """Fixed-type projection of an in-process exception (same safety contract).

    Only an allow-listed exception class name and allow-listed
    ``(basename, line, function)`` frames survive; messages, paths, tokens,
    headers, bodies and errno text are dropped.
    """

    frames: list[list[object]] = []
    for frame in traceback.extract_tb(error.__traceback__):
        name = Path(frame.filename).name
        if name in _SAFE_FRAME_FILES and frame.name in _SAFE_FRAME_FUNCTIONS:
            frames.append([name, frame.lineno, frame.name])
    exception = type(error).__name__
    if exception not in _SAFE_EXCEPTIONS:
        exception = "Exception"
    return {"exception": exception, "frames": frames[-8:]}


def _failure_report(completed: subprocess.CompletedProcess[str]) -> dict:
    """Fixed-type summary of a failed child: never the raw stderr text.

    Only the exception class name (allow-listed), integer line numbers with an
    allow-listed source basename/function pair, and counts are kept.  Messages,
    headers, tokens, bodies, errno text and full paths are dropped; a forged
    traceback line inside an exception message cannot smuggle a value through.
    """

    frames: list[list[object]] = []
    exception = "<unclassified>"
    lines = completed.stderr.splitlines()
    for line in lines:
        match = _FRAME_PATTERN.match(line)
        if match is not None:
            name = Path(match.group("path")).name
            function = match.group("function")
            if name in _SAFE_FRAME_FILES and function in _SAFE_FRAME_FUNCTIONS:
                frames.append([name, int(match.group("line")), function])
            continue
        stripped = line.strip()
        match = _EXCEPTION_PATTERN.match(stripped)
        if match is None:
            continue
        name = match.group("type").rsplit(".", 1)[-1]
        if name in _SAFE_EXCEPTIONS:
            exception = name
    return {
        "exit": completed.returncode,
        "exception": exception,
        "frames": frames[-8:],
        "stderr_lines": len(lines),
    }


_MAX_WORKERS = min(4, max(1, os.cpu_count() or 1))
_TEMPLATE_LOCK = threading.Lock()
_PROMOTED_TEMPLATE: tuple[dict, bytes] | None = None
_GENERATION_LOCK = threading.Lock()
_GENERATION_REPORT: dict | None = None
_PREFETCHED: dict[tuple, subprocess.CompletedProcess[str]] = {}


def _execute_child_process(
    role: str,
    body: str,
    root: Path,
    *,
    producer: bool = False,
    env: dict[str, str] | None = None,
    case: str = "import_pipeline",
    load_app: bool = True,
) -> subprocess.CompletedProcess[str]:
    environment = {
        "PATH": os.environ["PATH"],
        "HOME": str(root),
        "TMPDIR": str(root / "tmp"),
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "ARTIFACT_TEST_ROOT": str(root),
        "ARTIFACT_TEST_REPO": str(ROOT),
        "ARTIFACT_TEST_ROLE": role,
        "ARTIFACT_TEST_PRODUCER": "1" if producer else "0",
        "ARTIFACT_TEST_CASE": case,
        "ARTIFACT_TEST_LOAD_APP": "1" if load_app else "0",
    }
    if env:
        environment.update(env)
    from tests.offline_fork_runner import run_isolated_python

    return run_isolated_python(
        PRELUDE + body,
        cwd=str(root),
        env=environment,
        timeout=300,
    )


def _seed_promoted_upload(root: Path, payload: bytes) -> None:
    storage = root / "storage"
    storage.mkdir(mode=0o700, exist_ok=True)
    uploads = storage / "uploads"
    uploads.mkdir(mode=0o700, exist_ok=True)
    destination = uploads / FINAL
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(payload)


def _get_promoted_api_template() -> tuple[dict, bytes]:
    """Run one real -I -B API promotion child and cache its verified report + promoted bytes."""
    global _PROMOTED_TEMPLATE
    with _TEMPLATE_LOCK:
        if _PROMOTED_TEMPLATE is None:
            with tempfile.TemporaryDirectory(prefix="mathagent-artifact-seed-") as directory:
                root = Path(os.path.realpath(directory))
                completed = _execute_child_process("api", API_PROMOTE_BODY, root)
                if completed.returncode != 0:
                    raise AssertionError(json.dumps(_failure_report(completed), sort_keys=True))
                report = json.loads(completed.stdout.strip().splitlines()[-1])
                assert report["ok"] is True
                assert report["nlink"] == 1
                assert report["mode"] == 0o600
                assert report["open_fds"] == []
                promoted_bytes = (root / "storage" / "uploads" / FINAL).read_bytes()
                assert hashlib.sha256(promoted_bytes).hexdigest() == report["sha256"]
                _PROMOTED_TEMPLATE = (report, promoted_bytes)
        report, promoted_bytes = _PROMOTED_TEMPLATE
        return copy.deepcopy(report), promoted_bytes


def _run_isolated_child(
    role: str,
    body: str,
    *,
    producer: bool = False,
    env: dict[str, str] | None = None,
    case: str = "import_pipeline",
    load_app: bool = True,
    prefix: str = "mathagent-artifact-",
    seed_promoted: bool = False,
    existing_final: bytes | None = None,
) -> subprocess.CompletedProcess[str]:
    promoted_bytes = _get_promoted_api_template()[1] if seed_promoted else None
    with tempfile.TemporaryDirectory(prefix=prefix) as directory:
        root = Path(os.path.realpath(directory))
        if promoted_bytes is not None:
            _seed_promoted_upload(root, promoted_bytes)
        elif existing_final is not None:
            _seed_promoted_upload(root, existing_final)
        return _execute_child_process(
            role,
            body,
            root,
            producer=producer,
            env=env,
            case=case,
            load_app=load_app,
        )


def _run_live_api_then_worker() -> tuple[subprocess.CompletedProcess[str], subprocess.CompletedProcess[str]]:
    with tempfile.TemporaryDirectory(prefix="mathagent-artifact-") as directory:
        root = Path(os.path.realpath(directory))
        api_completed = _execute_child_process("api", API_PROMOTE_BODY, root)
        if api_completed.returncode != 0:
            return api_completed, api_completed
        worker_completed = _execute_child_process("worker", WORKER_BODY, root)
        return api_completed, worker_completed


_CLEANUP_REJECT_CASES = (
    "unregistered_pair",
    "original_upload_final",
    "replaced_final",
    "revoked",
    "directory_changed",
)
_TAKEOVER_CASES = ("import_pipeline", "import_worker_takeover")


def _prefetch_tasks_for(test_names: set[str]) -> list[tuple[tuple, object]]:
    # Schedule independent isolated child probes concurrently across bounded workers.
    tasks: list[tuple[tuple, object]] = []
    if "test_a_concurrent_import_cannot_observe_the_wrapper_in_the_window" in test_names:
        tasks.append((
            ("late_from_import",),
            lambda: _run_isolated_child("api", LATE_FROM_IMPORT_BODY),
        ))
    if "test_worker_reads_a_promoted_upload_and_has_no_artifact_scope" in test_names:
        tasks.append((("worker_reads_live",), _run_live_api_then_worker))
    if "test_api_upload_promotes_then_cleans_up" in test_names:
        tasks.append((("api_lifecycle",), lambda: _run_isolated_child("api", API_LIFECYCLE_BODY)))
    if "test_existing_final_is_preserved_when_a_promotion_collides" in test_names:
        tasks.append((
            ("api_existing_final",),
            lambda: _run_isolated_child("api", API_EXISTING_FINAL_BODY, existing_final=b"EXISTING"),
        ))
    if "test_child_failure_report_keeps_types_and_redacts_secrets" in test_names:
        tasks.append((
            ("sentinel",),
            lambda: _run_isolated_child("probe", SENTINEL_BODY, load_app=False),
        ))
    if "test_worker_persists_markdown_and_json_through_the_real_producer" in test_names:
        tasks.append((
            ("worker_persist",),
            lambda: _run_isolated_child(
                "worker", WORKER_PERSIST_BODY, producer=True, seed_promoted=True
            ),
        ))
    if "test_worker_stores_binary_assets_through_the_real_producer" in test_names:
        tasks.append((
            ("worker_binary",),
            lambda: _run_isolated_child(
                "worker", WORKER_BINARY_BODY, producer=True, seed_promoted=True
            ),
        ))
    if "test_api_material_edit_uses_the_same_producer" in test_names:
        tasks.append((
            ("api_binary",),
            lambda: _run_isolated_child("api", API_BINARY_BODY, producer=True),
        ))
    if "test_takeover_case_promotes_reads_and_cleans_up_an_api_upload" in test_names:
        for case in _TAKEOVER_CASES:
            tasks.append((
                ("takeover_api_upload", case),
                lambda case=case: _run_isolated_child(
                    "api", TAKEOVER_API_UPLOAD_BODY, producer=True, case=case
                ),
            ))
    if "test_takeover_case_api_producer_writes_publishes_reads_and_cleans_up" in test_names:
        for case in _TAKEOVER_CASES:
            tasks.append((
                ("takeover_api_producer", case),
                lambda case=case: _run_isolated_child(
                    "api", TAKEOVER_API_PRODUCER_BODY, producer=True, case=case
                ),
            ))
    if "test_takeover_case_gate_rejects_approximate_cases_without_mutation" in test_names:
        tasks.append((
            ("takeover_case_gate",),
            lambda: _run_isolated_child(
                "api", TAKEOVER_CASE_GATE_BODY, case="import_worker_takeover"
            ),
        ))
    if "test_takeover_case_gate_rejects_a_matching_scope_with_a_non_exact_case" in test_names:
        tasks.append((
            ("takeover_install_case_only",),
            lambda: _run_isolated_child(
                "api",
                TAKEOVER_INSTALL_CASE_ONLY_BODY,
                case="import_worker_takeover_v2",
                load_app=False,
            ),
        ))
    if "test_installer_rejects_noncanonical_scope_and_stays_atomic" in test_names:
        tasks.append((
            ("install_reject",),
            lambda: _run_isolated_child("worker", INSTALL_REJECT_BODY, seed_promoted=True),
        ))
    if "test_cleanup_entry_deletes_only_the_registered_pair" in test_names:
        tasks.append((
            ("cleanup_positive",),
            lambda: _run_isolated_child(
                "worker", CLEANUP_POSITIVE_BODY, producer=True, seed_promoted=True
            ),
        ))
    if "test_cleanup_entry_refuses_unknown_or_replaced_scenes" in test_names:
        for case in _CLEANUP_REJECT_CASES:
            tasks.append((
                ("cleanup_reject", case),
                lambda case=case: _run_isolated_child(
                    "worker",
                    CLEANUP_REJECT_BODY,
                    producer=True,
                    env={"CLEANUP_CASE": case},
                    prefix="mathagent-artifact-cleanup-",
                    seed_promoted=True,
                ),
            ))
    if "test_frozen_artifact_fd_cannot_change_bytes_after_promotion" in test_names:
        tasks.append((
            ("frozen_fd",),
            lambda: _run_isolated_child(
                "worker", FROZEN_FD_BODY, producer=True, seed_promoted=True
            ),
        ))
    if "test_partial_freeze_failure_keeps_the_scene_and_the_foreign_fd" in test_names:
        tasks.append((
            ("partial_freeze",),
            lambda: _run_isolated_child(
                "worker", PARTIAL_FREEZE_BODY, producer=True, seed_promoted=True
            ),
        ))
    if "test_a_tombstoned_duplicate_cannot_close_a_new_binary_writer" in test_names:
        tasks.append((
            ("partial_freeze_writer_reuse",),
            lambda: _run_isolated_child(
                "worker", PARTIAL_FREEZE_WRITER_REUSE_BODY, producer=True
            ),
        ))
    if "test_a_late_close_of_a_frozen_duplicate_cannot_close_a_new_upload_writer" in test_names:
        tasks.append((
            ("api_upload_writer_reuse",),
            lambda: _run_isolated_child(
                "api", API_UPLOAD_WRITER_REUSE_BODY, producer=True
            ),
        ))
    if test_names & {
        "test_public_descriptors_are_int_compatible_owned_objects",
        "test_a_numerically_equal_stale_token_is_routed_by_identity",
    }:
        tasks.append((
            ("generation_token",),
            lambda: _run_isolated_child("api", GENERATION_TOKEN_BODY, load_app=False),
        ))
    if "test_an_explicit_int_drops_the_generation_and_fails_closed" in test_names:
        tasks.append((
            ("int_drop_tainted",),
            lambda: _run_isolated_child("api", INT_DROP_TAINTED_BODY, producer=True),
        ))
    return tasks


if "pytest" in sys.modules:
    import pytest as _pytest

    @_pytest.fixture(scope="module", autouse=True)
    def _prefetch_selected_artifact_children(request):
        global _PROMOTED_TEMPLATE, _GENERATION_REPORT
        this_file = Path(__file__).resolve()
        selected = {
            item.originalname
            for item in request.session.items
            if Path(item.path).resolve() == this_file
        }
        if len(selected) > 1:
            tasks = _prefetch_tasks_for(selected)
            if tasks:
                with ThreadPoolExecutor(max_workers=min(len(tasks), _MAX_WORKERS)) as pool:
                    futures = [(key, pool.submit(runner)) for key, runner in tasks]
                    for key, future in futures:
                        try:
                            _PREFETCHED[key] = (future.result(), None)
                        except Exception as exc:
                            _PREFETCHED[key] = (None, exc)
        try:
            yield
        finally:
            _PREFETCHED.clear()
            _PROMOTED_TEMPLATE = None
            _GENERATION_REPORT = None


class ArtifactPermissionsOfflineTests(unittest.TestCase):
    def _parse_completed(self, completed: subprocess.CompletedProcess[str]) -> dict:
        self.assertEqual(
            completed.returncode,
            0,
            json.dumps(_failure_report(completed), sort_keys=True),
        )
        return json.loads(completed.stdout.strip().splitlines()[-1])

    def _run_child(
        self,
        role: str,
        body: str,
        root: Path,
        *,
        producer: bool = False,
        env: dict[str, str] | None = None,
        case: str = "import_pipeline",
        load_app: bool = True,
    ) -> dict:
        completed = _execute_child_process(
            role,
            body,
            root,
            producer=producer,
            env=env,
            case=case,
            load_app=load_app,
        )
        return self._parse_completed(completed)

    def _pop_prefetched(self, key: tuple):
        entry = _PREFETCHED.pop(key, None)
        if entry is None:
            return None
        value, error = entry
        if error is not None:
            raise error
        return value

    def _consume_child(self, key: tuple, fallback) -> dict:
        completed = self._pop_prefetched(key)
        if completed is None:
            completed = fallback()
        return self._parse_completed(completed)

    def _generation_token_report(self) -> dict:
        global _GENERATION_REPORT
        with _GENERATION_LOCK:
            if _GENERATION_REPORT is None:
                completed = self._pop_prefetched(("generation_token",))
                if completed is None:
                    completed = _run_isolated_child("api", GENERATION_TOKEN_BODY, load_app=False)
                _GENERATION_REPORT = self._parse_completed(completed)
            return copy.deepcopy(_GENERATION_REPORT)

    def test_api_upload_promotes_then_cleans_up(self) -> None:
        result = self._consume_child(
            ("api_lifecycle",),
            lambda: _run_isolated_child("api", API_LIFECYCLE_BODY),
        )

        promoted = result["promoted"]
        self.assertTrue(result["ok"])
        self.assertEqual(promoted["nlink"], 1)
        self.assertEqual(promoted["mode"], 0o600)
        self.assertEqual(result["files"], [])
        self.assertFalse(result["uploads_exists"])
        self.assertFalse(result["storage_exists"])
        self.assertEqual(result["open_fds"], [])

    def test_existing_final_is_preserved_when_a_promotion_collides(self) -> None:
        result = self._consume_child(
            ("api_existing_final",),
            lambda: _run_isolated_child("api", API_EXISTING_FINAL_BODY, existing_final=b"EXISTING"),
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["error_type"], "FileExistsError")
        self.assertTrue(result["error_is_file_exists"])
        frame_files = [frame[0] for frame in result["error_frames"]]
        self.assertIn("e2e_storage_guard.py", frame_files)
        self.assertEqual(result["final_sha"], hashlib_sha(b"EXISTING"))
        self.assertEqual(result["final_nlink"], 1)
        self.assertEqual(result["final_mode"], 0o600)
        self.assertEqual(result["staging_nlink"], 1)
        self.assertEqual(result["staging_sha"], hashlib_sha(PDF_BYTES))
        self.assertEqual(result["open_fds"], [])

    def test_worker_reads_a_promoted_upload_and_has_no_artifact_scope(self) -> None:
        pair = self._pop_prefetched(("worker_reads_live",))
        if pair is None:
            pair = _run_live_api_then_worker()
        api_completed, worker_completed = pair
        promoted = self._parse_completed(api_completed)
        worker = self._parse_completed(worker_completed)

        self.assertTrue(worker["ok"])
        self.assertTrue(worker["read_ok"])
        self.assertEqual(worker["final_sha"], promoted["sha256"])
        self.assertEqual(worker["final_nlink"], 1)
        self.assertEqual(worker["final_mode"], 0o600)
        self.assertEqual(worker["artifact_error"], "RuntimeError")
        self.assertTrue(worker["artifact_is_runtime_error"])
        artifact_frame_files = [frame[0] for frame in worker["artifact_frames"]]
        self.assertIn("files.py", artifact_frame_files)
        self.assertIn("e2e_storage_guard.py", artifact_frame_files)
        self.assertEqual(worker["mkdir_error"], "RuntimeError")
        self.assertEqual(worker["link_error"], "RuntimeError")
        self.assertEqual(worker["uploads_files"], [FINAL])
        self.assertEqual(worker["open_fds"], [])

    def test_child_failure_report_keeps_types_and_redacts_secrets(self) -> None:
        with self.assertRaises(AssertionError) as captured:
            self._consume_child(
                ("sentinel",),
                lambda: _run_isolated_child("probe", SENTINEL_BODY, load_app=False),
            )

        message = str(captured.exception)
        for secret in (
            "SENTINEL-TOKEN-4f7c2b",
            "SENTINEL-BODY-91ad",
            "SENTINEL-TOKEN-9f2e",
            "SENTINEL-BODY-6a1d",
            "SENTINEL-COOKIE-31bc",
            "SENTINEL-CLASS-8d3e",
            "SENTINEL-VALUE-57af",
            "SENTINEL-PATH-c0ffee",
            "/private/tmp/sentinel-secret-dir",
            "raw-volume.pdf",
            "Authorization",
            "Bearer",
            "Cookie",
            "x" * 64,
        ):
            self.assertNotIn(secret, message)
        self.assertIn("RuntimeError", message)
        self.assertIn('"exit": 1', message)
        self.assertIn("inner", message)
        self.assertIn("stderr_lines", message)

    def test_worker_persists_markdown_and_json_through_the_real_producer(self) -> None:
        api, _ = _get_promoted_api_template()
        worker = self._consume_child(
            ("worker_persist",),
            lambda: _run_isolated_child(
                "worker", WORKER_PERSIST_BODY, producer=True, seed_promoted=True
            ),
        )

        self.assertEqual(api["nlink"], 1)
        self.assertEqual(api["mode"], 0o600)
        self.assertTrue(worker["ok"])
        self.assertTrue(worker["pdf_read_ok"])
        self.assertEqual(worker["pdf_sha"], hashlib.sha256(PDF_BYTES).hexdigest())
        self.assertEqual(worker["pdf_mode"], 0o600)
        self.assertEqual(worker["pdf_nlink"], 1)
        self.assertEqual(worker["created_assets"], 2)
        self.assertEqual(worker["open_fds"], [])
        self.assertEqual(worker["tmp_entries"], [])
        names = set(worker["uploads_files"])
        self.assertEqual(len(names), 3)
        for key, suffix, content in (
            ("markdown", ".md", b"# MinerU\n\nbody\n"),
            ("content_list", ".json", b'{"pages": 1}\n'),
        ):
            artifact = worker[key]
            self.assertTrue(artifact["final_name"].endswith(suffix))
            self.assertTrue(artifact["storage_key"].startswith("uploads/"))
            self.assertTrue(artifact["file_id_known"])
            self.assertTrue(artifact["file_id_matches"])
            self.assertEqual(artifact["checksum"], hashlib.sha256(content).hexdigest())
            self.assertEqual(artifact["sha256"], hashlib.sha256(content).hexdigest())
            self.assertEqual(artifact["expected_sha256"], hashlib.sha256(content).hexdigest())
            self.assertEqual(artifact["size"], len(content))
            self.assertEqual(artifact["mode"], 0o600)
            self.assertEqual(artifact["nlink"], 1)
            self.assertFalse(artifact["staging_exists"])
            self.assertIn(artifact["final_name"], names)

    def test_worker_stores_binary_assets_through_the_real_producer(self) -> None:
        api, _ = _get_promoted_api_template()
        worker = self._consume_child(
            ("worker_binary",),
            lambda: _run_isolated_child(
                "worker", WORKER_BINARY_BODY, producer=True, seed_promoted=True
            ),
        )

        self.assertEqual(api["nlink"], 1)
        self.assertEqual(api["mode"], 0o600)
        self._assert_binary_results(worker)

    def test_api_material_edit_uses_the_same_producer(self) -> None:
        report = self._consume_child(
            ("api_binary",),
            lambda: _run_isolated_child("api", API_BINARY_BODY, producer=True),
        )

        self._assert_binary_results(report)

    def _assert_binary_results(self, report: dict) -> None:
        self.assertTrue(report["ok"])
        self.assertEqual(report["pdf_sha"], hashlib.sha256(PDF_BYTES).hexdigest())
        self.assertEqual(report["pdf_mode"], 0o600)
        self.assertEqual(report["pdf_nlink"], 1)
        self.assertEqual(report["open_fds"], [])
        self.assertEqual(report["tmp_entries"], [])
        results = report["results"]
        self.assertEqual([item["suffix"] for item in results], [".pdf", ".png", ".json"])
        self.assertEqual(
            [item["original_filename"] for item in results],
            ["generated.pdf", "generated.png", "generated.json"],
        )
        self.assertEqual(
            [item["mime_type"] for item in results],
            ["application/pdf", "image/png", "application/json"],
        )
        names = set(report["uploads_files"])
        self.assertEqual(len(names), 4)
        for item, size in zip(results, (len(b"%PDF-1.7\nGENERATED\n%%EOF\n"), len(b"\x89PNG\r\n\x1a\nGENERATED"), len(b'{"generated": true}\n'))):
            self.assertTrue(item["storage_key"].startswith("uploads/"))
            self.assertEqual(item["sha256"], item["expected_sha256"])
            self.assertEqual(item["size_bytes"], size)
            self.assertEqual(item["mode"], 0o600)
            self.assertEqual(item["nlink"], 1)
            self.assertFalse(item["staging_exists"])
            self.assertIn(item["final_name"], names)

    def test_takeover_case_promotes_reads_and_cleans_up_an_api_upload(self) -> None:
        missing = [
            case for case in _TAKEOVER_CASES if ("takeover_api_upload", case) not in _PREFETCHED
        ]
        if len(missing) > 1:
            with ThreadPoolExecutor(max_workers=min(len(missing), _MAX_WORKERS)) as pool:
                futures = {
                    case: pool.submit(
                        _run_isolated_child,
                        "api",
                        TAKEOVER_API_UPLOAD_BODY,
                        producer=True,
                        case=case,
                    )
                    for case in missing
                }
                for case, future in futures.items():
                    try:
                        _PREFETCHED[("takeover_api_upload", case)] = (future.result(), None)
                    except Exception as exc:
                        _PREFETCHED[("takeover_api_upload", case)] = (None, exc)

        for case in _TAKEOVER_CASES:
            with self.subTest(case=case):
                result = self._consume_child(
                    ("takeover_api_upload", case),
                    lambda case=case: _run_isolated_child(
                        "api", TAKEOVER_API_UPLOAD_BODY, producer=True, case=case
                    ),
                )

                self.assertTrue(result["ok"], result)
                self.assertEqual(result["case"], case, result)
                self.assertEqual(
                    result["read_sha"], hashlib.sha256(PDF_BYTES).hexdigest(), result
                )
                self.assertEqual(result["read_size"], len(PDF_BYTES), result)
                self.assertEqual(result["final_ino"], result["read_ino"], result)
                self.assertEqual(result["nlink"], 1, result)
                self.assertEqual(result["mode"], 0o600, result)
                self.assertEqual(result["files"], [], result)
                self.assertFalse(result["uploads_exists"], result)
                self.assertFalse(result["storage_exists"], result)
                self.assertEqual(result["open_fds"], [], result)

    def test_takeover_case_api_producer_writes_publishes_reads_and_cleans_up(self) -> None:
        missing = [
            case for case in _TAKEOVER_CASES if ("takeover_api_producer", case) not in _PREFETCHED
        ]
        if len(missing) > 1:
            with ThreadPoolExecutor(max_workers=min(len(missing), _MAX_WORKERS)) as pool:
                futures = {
                    case: pool.submit(
                        _run_isolated_child,
                        "api",
                        TAKEOVER_API_PRODUCER_BODY,
                        producer=True,
                        case=case,
                    )
                    for case in missing
                }
                for case, future in futures.items():
                    try:
                        _PREFETCHED[("takeover_api_producer", case)] = (future.result(), None)
                    except Exception as exc:
                        _PREFETCHED[("takeover_api_producer", case)] = (None, exc)

        for case in _TAKEOVER_CASES:
            with self.subTest(case=case):
                report = self._consume_child(
                    ("takeover_api_producer", case),
                    lambda case=case: _run_isolated_child(
                        "api", TAKEOVER_API_PRODUCER_BODY, producer=True, case=case
                    ),
                )

                self.assertTrue(report["ok"], report)
                self.assertEqual(report["case"], case, report)
                self.assertEqual(
                    report["pdf_sha"], hashlib.sha256(PDF_BYTES).hexdigest(), report
                )
                self.assertEqual(report["pdf_mode"], 0o600, report)
                self.assertEqual(report["pdf_nlink"], 1, report)
                results = report["results"]
                self.assertEqual(
                    [item["suffix"] for item in results], [".pdf", ".png", ".json"], report
                )
                self.assertEqual(
                    [item["mime_type"] for item in results],
                    ["application/pdf", "image/png", "application/json"],
                    report,
                )
                finals = {item["final_name"] for item in results}
                self.assertEqual(report["before_cleanup"], sorted(finals | {FINAL}), report)
                self.assertEqual(report["files"], [FINAL], report)
                self.assertEqual(report["tmp_entries"], [], report)
                self.assertEqual(report["open_fds"], [], report)
                inodes = {report["pdf_ino"]}
                sizes = (
                    len(b"%PDF-1.7\nGENERATED\n%%EOF\n"),
                    len(b"\x89PNG\r\n\x1a\nGENERATED"),
                    len(b'{"generated": true}\n'),
                )
                for item, size in zip(results, sizes):
                    self.assertTrue(item["storage_key"].startswith("uploads/"), report)
                    self.assertEqual(item["sha256"], item["expected_sha256"], report)
                    self.assertEqual(item["size_bytes"], size, report)
                    self.assertEqual(item["mode"], 0o600, report)
                    self.assertEqual(item["nlink"], 1, report)
                    self.assertFalse(item["staging_exists"], report)
                    inodes.add(item["ino"])
                self.assertEqual(len(inodes), 4, report)

    def test_takeover_case_gate_rejects_approximate_cases_without_mutation(self) -> None:
        report = self._consume_child(
            ("takeover_case_gate",),
            lambda: _run_isolated_child(
                "api", TAKEOVER_CASE_GATE_BODY, case="import_worker_takeover"
            ),
        )

        self.assertTrue(report["ok"], report)
        self.assertEqual(len(report["rejected"]), 8, report)
        for case in report["rejected"]:
            with self.subTest(case=case["case"]):
                self.assertEqual(case["error_type"], "RuntimeError", case)
                self.assertFalse(case["leaked"], case)
                self.assertFalse(case["installed"], case)
                self.assertFalse(case["authority"], case)
                self.assertEqual(case["files"], [], case)

        self.assertTrue(report["installed"]["installed"], report)
        self.assertTrue(report["installed"]["authority"], report)

        first = report["first"]
        self.assertEqual(first["sha256"], first["expected_sha256"], first)
        self.assertEqual(first["nlink"], 1, first)
        self.assertEqual(first["mode"], 0o600, first)
        self.assertEqual(first["files"], [first["final_name"]], first)
        for label in ("revoked", "seal_replaced"):
            with self.subTest(rejection=label):
                rejected = report[label]
                self.assertEqual(rejected["error_type"], "RuntimeError", rejected)
                self.assertEqual(
                    rejected["error"],
                    "E2E_ARTIFACT_PERMIT: unauthorized or changed context",
                    rejected,
                )
                self.assertEqual(rejected["files"], first["files"], rejected)
        recovered = report["recovered"]
        self.assertEqual(recovered["sha256"], recovered["expected_sha256"], recovered)
        self.assertEqual(recovered["nlink"], 1, recovered)
        self.assertNotEqual(recovered["final_name"], first["final_name"], recovered)
        first_after = report["first_after"]
        self.assertEqual(first_after["ino"], first["ino"], first_after)
        self.assertEqual(first_after["nlink"], 1, first_after)
        self.assertEqual(first_after["mode"], 0o600, first_after)
        self.assertEqual(first_after["sha256"], first["sha256"], first_after)
        self.assertEqual(
            report["files"], sorted({first["final_name"], recovered["final_name"]}), report
        )
        self.assertTrue(all(report["identities"].values()), report["identities"])
        self.assertEqual(report["tmp_entries"], [], report)
        self.assertEqual(report["open_fds"], [], report)

    def test_takeover_case_gate_rejects_a_matching_scope_with_a_non_exact_case(self) -> None:
        report = self._consume_child(
            ("takeover_install_case_only",),
            lambda: _run_isolated_child(
                "api",
                TAKEOVER_INSTALL_CASE_ONLY_BODY,
                case="import_worker_takeover_v2",
                load_app=False,
            ),
        )

        self.assertNotIn("ok", report, report)
        self.assertTrue(report["scope_matches"], report)
        self.assertEqual(report["error_type"], "RuntimeError", report)
        self.assertEqual(
            report["error"],
            "E2E_ARTIFACT_PERMIT: unauthorized or changed context",
            report,
        )
        self.assertFalse(report["installed"], report)
        self.assertFalse(report["authority"], report)
        self.assertEqual(report["files"], [], report)

    def test_installer_rejects_noncanonical_scope_and_stays_atomic(self) -> None:
        api, _ = _get_promoted_api_template()
        report = self._consume_child(
            ("install_reject",),
            lambda: _run_isolated_child("worker", INSTALL_REJECT_BODY, seed_promoted=True),
        )

        self.assertTrue(api["ok"])
        self.assertEqual(report["pdf_sha256"], api["sha256"])
        self.assertEqual(report["pdf_size"], len(PDF_BYTES))
        self.assertEqual(report["pdf_mode"], 0o600)
        self.assertEqual(report["pdf_nlink"], 1)
        self.assertEqual(report["uploads_files"], [FINAL])
        self.assertEqual(report["open_fds"], [])
        self.assertEqual(report["tmp_entries"], [])

        self.assertEqual(
            [case["name"] for case in report["cases"]],
            [
                "purpose_setup",
                "purpose_frontend",
                "fake_cases_extra",
                "metadata_true",
                "auth_bypass_one",
                "run_id_changed",
                "nonce_changed",
                "storage_changed",
                "seal_mismatch",
            ],
        )
        for case in report["cases"]:
            with self.subTest(case=case["name"]):
                self.assertTrue(case["rejected"], case)
                self.assertFalse(case["leaked"], case)
                self.assertTrue(all(case["identities"].values()), case)
                self.assertTrue(all(case["aliases"].values()), case)

        atomic = report["atomic"]
        self.assertTrue(atomic["rejected"], atomic)
        self.assertFalse(atomic["leaked"], atomic)
        self.assertTrue(atomic["restored"], atomic)
        self.assertTrue(
            all(
                intact
                for name, intact in atomic["identities"].items()
                if name != "store"
            ),
            atomic,
        )
        self.assertTrue(all(atomic["aliases"].values()), atomic)

        self.assertIsNone(report["final_error"])
        self.assertTrue(report["final_callable"])
        self.assertTrue(all(report["final_aliases"].values()), report["final_aliases"])

    def test_cleanup_entry_deletes_only_the_registered_pair(self) -> None:
        api, _ = _get_promoted_api_template()
        report = self._consume_child(
            ("cleanup_positive",),
            lambda: _run_isolated_child(
                "worker", CLEANUP_POSITIVE_BODY, producer=True, seed_promoted=True
            ),
        )

        self.assertTrue(report["ok"])
        self.assertEqual(report["pdf_sha"], api["sha256"])
        self.assertTrue(report["pdf_kept"])
        self.assertEqual(
            set(report["before"]),
            {FINAL, report["first_final"], report["second_final"]},
        )
        self.assertEqual(set(report["after_single"]), {FINAL, report["second_final"]})
        self.assertEqual(set(report["after_pair"]), {FINAL})
        self.assertFalse(report["rmdir_ok"])
        self.assertTrue(report["rmdir_enotempty"])
        self.assertEqual(report["uploads_files"], [FINAL])
        self.assertEqual(report["tmp_entries"], [])
        self.assertEqual(report["open_fds"], [])

    def test_cleanup_entry_refuses_unknown_or_replaced_scenes(self) -> None:
        # Every case gets its own worker process and its own scratch root: the
        # replaced/revoked/directory-changed tampering must not poison the next
        # scene, and no invalid record is force-restored.
        api, _ = _get_promoted_api_template()
        missing = [
            case for case in _CLEANUP_REJECT_CASES if ("cleanup_reject", case) not in _PREFETCHED
        ]
        if len(missing) > 1:
            with ThreadPoolExecutor(max_workers=min(len(missing), _MAX_WORKERS)) as pool:
                futures = {
                    case: pool.submit(
                        _run_isolated_child,
                        "worker",
                        CLEANUP_REJECT_BODY,
                        producer=True,
                        env={"CLEANUP_CASE": case},
                        prefix="mathagent-artifact-cleanup-",
                        seed_promoted=True,
                    )
                    for case in missing
                }
                for case, future in futures.items():
                    try:
                        _PREFETCHED[("cleanup_reject", case)] = (future.result(), None)
                    except Exception as exc:
                        _PREFETCHED[("cleanup_reject", case)] = (None, exc)

        for case in _CLEANUP_REJECT_CASES:
            with self.subTest(case=case):
                report = self._consume_child(
                    ("cleanup_reject", case),
                    lambda case=case: _run_isolated_child(
                        "worker",
                        CLEANUP_REJECT_BODY,
                        producer=True,
                        env={"CLEANUP_CASE": case},
                        prefix="mathagent-artifact-cleanup-",
                        seed_promoted=True,
                    ),
                )
                self.assertTrue(report["ok"], report)
                self.assertEqual(report["case"], case)
                self.assertEqual(report["pdf_sha"], api["sha256"])
                self.assertTrue(report["pdf_kept"], report)
                self.assertTrue(report["refused"], report)
                self.assertIsNotNone(report["error_type"])
                self.assertTrue(report["unchanged"], report)
                if case == "unregistered_pair":
                    # Canonical UUID4 names whose pair was never registered:
                    # the refusal must keep the existing bytes, not just the
                    # original upload.
                    self.assertTrue(report["forged_final_kept"], report)
                    self.assertEqual(report["forged_sha"], report["forged_expected"])
                elif case == "replaced_final":
                    self.assertEqual(
                        report["replaced_sha"], report["replaced_expected"]
                    )
                elif case in ("revoked", "directory_changed"):
                    self.assertEqual(
                        report["artifact_sha"], report["artifact_expected"]
                    )
                if case == "directory_changed":
                    self.assertIn(report["target_final"], report["old_scene"])
                    self.assertEqual(report["old_sha"], report["artifact_expected"])
                self.assertEqual(report["tmp_entries"], [])
                self.assertEqual(report["open_fds"], [])

    def test_frozen_artifact_fd_cannot_change_bytes_after_promotion(self) -> None:
        # The child saves os.write/os.dup/os.dup2 and an existing raw duplicate
        # inside the real producer's fsync, i.e. before the held-RDWR freeze.
        api, _ = _get_promoted_api_template()
        report = self._consume_child(
            ("frozen_fd",),
            lambda: _run_isolated_child(
                "worker", FROZEN_FD_BODY, producer=True, seed_promoted=True
            ),
        )

        self.assertTrue(report["ok"], report)
        self.assertTrue(report["pdf_read_ok"])
        self.assertEqual(report["pdf_sha"], api["sha256"])
        self.assertEqual(report["pdf_mode"], 0o600)
        self.assertEqual(report["pdf_nlink"], 1)
        self.assertEqual(report["final_sha"], report["final_expected"])
        self.assertEqual(report["final_mode"], 0o600)
        self.assertEqual(report["final_nlink"], 1)
        self.assertFalse(report["staging_exists"])
        self.assertEqual(report["created_assets"], 1)
        self.assertTrue(report["identity_ok"])
        self.assertTrue(report["offset_ok"])
        self.assertTrue(report["writer_closed"])
        for key in ("python_write", "python_dup", "python_dup2", "builtin_deny", "io_deny"):
            self.assertEqual(report[key], ["RuntimeError", True], (key, report[key]))
        for key in ("native_write", "native_dup_write", "native_dup2_write"):
            self.assertEqual(report[key], ["OSError", True], (key, report[key]))
        self.assertTrue(report["reuse_denied"])
        self.assertTrue(report["reuse_kept"])
        self.assertEqual(report["tmp_entries"], [])
        self.assertEqual(report["open_fds"], [])
        self.assertEqual(set(report["uploads_files"]), {FINAL, report["final_name"]})
        self.assertEqual(report["final_sha"], report["final_expected"])

    def test_partial_freeze_failure_keeps_the_scene_and_the_foreign_fd(self) -> None:
        api, _ = _get_promoted_api_template()
        report = self._consume_child(
            ("partial_freeze",),
            lambda: _run_isolated_child(
                "worker", PARTIAL_FREEZE_BODY, producer=True, seed_promoted=True
            ),
        )

        self.assertTrue(report["refused"], report)
        self.assertEqual(report["error_type"], "RuntimeError", report)
        self.assertTrue(report["error_fixed"], report)
        self.assertEqual(report["pdf_sha"], api["sha256"])
        self.assertEqual(report["pdf_mode"], 0o600)
        self.assertEqual(report["pdf_nlink"], 1)
        self.assertTrue(report["staging_exists"], report)
        self.assertEqual(report["staging_sha"], report["staging_expected"])
        self.assertTrue(report["foreign_open"], report)
        self.assertEqual(report["foreign_size"], report["staging_size"], report)
        self.assertTrue(report["final_absent"], report)
        self.assertEqual(
            set(report["uploads_files"]), {FINAL, report["staging_name"]}
        )
        self.assertEqual(report["created_assets"], 0)
        self.assertEqual(report["tmp_entries"], [])
        self.assertEqual(report["open_fds"], [])

    def test_a_concurrent_import_cannot_observe_the_wrapper_in_the_window(self) -> None:
        report = self._consume_child(
            ("late_from_import",),
            lambda: _run_isolated_child("api", LATE_FROM_IMPORT_BODY),
        )

        self.assertEqual(report["install_error"], "RuntimeError", report)
        # The importer is serialized by the guard audit lock: it reaches the audit
        # hook lock while the installer holds the window, cannot reach the binding
        # store opcode, and completes the import only after the rollback.
        self.assertTrue(report["parked_on_audit_lock"], report)
        self.assertFalse(report["grabbed"], report)
        rollback = report["rollback"]
        self.assertFalse(rollback["installed"], report)
        self.assertFalse(rollback["authority"], report)
        self.assertTrue(rollback["artifacts_original"], report)
        self.assertTrue(rollback["module_original"], report)
        self.assertTrue(report["second_ok"], report)
        self.assertTrue(report["second_alias_ok"], report)
        self.assertTrue(report["captured_is_original"], report)

    def test_a_tombstoned_duplicate_cannot_close_a_new_binary_writer(self) -> None:
        report = self._consume_child(
            ("partial_freeze_writer_reuse",),
            lambda: _run_isolated_child(
                "worker", PARTIAL_FREEZE_WRITER_REUSE_BODY, producer=True
            ),
        )

        self.assertEqual(report["a_error"], "RuntimeError", report)
        self.assertTrue(report["a_control"], report)
        self.assertTrue(report["reused"], report)
        self.assertTrue(report["staging_present"], report)
        self.assertIsNone(report["b_error"], report)
        self.assertTrue(report["b_ok"], report)
        self.assertEqual(report["b_sha"], report["pdf_sha"])
        self.assertTrue(report["b_bytes_ok"], report)
        self.assertEqual(report["open_fds"], [])

    def test_a_late_close_of_a_frozen_duplicate_cannot_close_a_new_upload_writer(self) -> None:
        report = self._consume_child(
            ("api_upload_writer_reuse",),
            lambda: _run_isolated_child(
                "api", API_UPLOAD_WRITER_REUSE_BODY, producer=True
            ),
        )

        self.assertIsNone(report["a_error"], report)
        self.assertEqual(report["a_sha"], report["pdf_sha"])
        self.assertTrue(report["reused"], report)
        self.assertNotEqual(report["late"], "returned", report)
        self.assertTrue(report["late_control"], report)
        self.assertIsNone(report["b_error"], report)
        self.assertTrue(report["b_ok"], report)
        self.assertEqual(report["b_sha"], report["pdf_sha"])
        self.assertTrue(report["b_bytes_ok"], report)
        self.assertEqual(report["open_fds"], [])

    def test_public_descriptors_are_int_compatible_owned_objects(self) -> None:
        report = self._generation_token_report()

        self.assertTrue(report["open_is_int"], report)
        self.assertFalse(report["open_plain_int"], report)
        self.assertTrue(report["dup_is_int"], report)
        self.assertTrue(report["dup2_is_int"], report)
        self.assertTrue(report["new_still_open"], report)
        self.assertTrue(report["new_writable"], report)
        self.assertEqual(report["open_fds"], [])

    def test_a_numerically_equal_stale_token_is_routed_by_identity(self) -> None:
        report = self._generation_token_report()

        self.assertTrue(report["reused"], report)
        self.assertNotEqual(report["stale_close"], "returned", report)
        self.assertTrue(report["stale_control"], report)
        self.assertTrue(report["new_still_open"], report)
        self.assertTrue(report["new_writable"], report)

    def test_an_explicit_int_drops_the_generation_and_fails_closed(self) -> None:
        report = self._consume_child(
            ("int_drop_tainted",),
            lambda: _run_isolated_child("api", INT_DROP_TAINTED_BODY, producer=True),
        )

        self.assertTrue(report["ok"], report)
        self.assertTrue(report["saved_is_int"], report)
        self.assertFalse(report["saved_plain_int"], report)
        self.assertNotEqual(report["token_write"], "returned", report)
        self.assertNotEqual(report["int_write"], "returned", report)
        self.assertEqual(
            report["final_sha_before"], report["final_sha_after"], report
        )
        self.assertTrue(report["final_sha_ok"], report)
        self.assertEqual(report["open_fds"], [])


def hashlib_sha(payload: bytes) -> str:
    import hashlib

    return hashlib.sha256(payload).hexdigest()


if __name__ == "__main__":
    unittest.main()
