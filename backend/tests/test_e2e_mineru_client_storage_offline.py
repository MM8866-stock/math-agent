"""Real-seam offline check for the worker's MinerU client path under the storage guard.

The API child really creates, writes and promotes ``fixture.pdf_bytes`` with the
production helpers.  The worker child installs the real import transports seam
and the real storage guard, then drives the actual ``MinerUClient`` that the
installed ``dispatcher._RUNNERS['mineru']`` partial carries: real
``submit_file`` over the fixture transport, real ``tempfile`` directory, real
``poll_result`` unpack.  Nothing mocks client internals, the transport or the
HTTP boundary; the only simulated pieces are the live grant and the sealed
settings supplier.

The module also records, as an invariant, that a worker still cannot create
MinerU artifacts in ``uploads``: production artifact persistence calls
``_open_staging_readwrite``, whose ``_open_uploads_directory(create=True)``
mkdirs ``uploads`` and the guard only grants that to a live API publication.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]

UUID = "50ffdef9-171c-4286-81d8-a99bb66601e4"
STAGING = f".{UUID}.staging"
FINAL = f"{UUID}.pdf"

COMPONENT_ERROR = "E2E_CONTROL: storage target has unowned symlink/hardlink components"
FIXED_ERROR = "E2E_CONTROL: "


PRELUDE = r'''
import json
import os
import sys
from pathlib import Path

BASE = Path(os.path.realpath(os.environ["MINERU_TEST_ROOT"]))
REPO = Path(os.environ["MINERU_TEST_REPO"])
ROLE = os.environ["MINERU_TEST_ROLE"]
STORAGE = BASE / "storage"
TMP = BASE / "tmp"
UPLOADS = STORAGE / "uploads"
for directory in (STORAGE, TMP):
    directory.mkdir(mode=0o700, exist_ok=True)
sys.path[:0] = [str(REPO / "backend"), str(REPO / "scripts")]

UUID = "50ffdef9-171c-4286-81d8-a99bb66601e4"
STAGING = "." + UUID + ".staging"
FINAL = UUID + ".pdf"
RUN_ID = "a" * 32 if ROLE == "api" else "c" * 32

from app import _isolated_settings

VALUES = {
    "POSTGRES_USER": "fixture",
    "POSTGRES_PASSWORD": "a" * 64,
    "POSTGRES_DB": "questionbank",
    "DATABASE_URL_ASYNC": "postgresql+asyncpg://fixture:" + "a" * 64 + "@127.0.0.1:1/questionbank",
    "DATABASE_URL_SYNC": "postgresql+psycopg2://fixture:" + "a" * 64 + "@127.0.0.1:1/questionbank",
    "REDIS_URL": "redis://127.0.0.1:2/0",
    "STORAGE_ROOT": str(STORAGE),
    "JWT_SECRET": "j" * 32,
    "AUTH_BYPASS_FOR_TEST": "0",
    "ENV": "test",
    "MODEL_HUB_SPLIT_REDIS_URL": "redis://127.0.0.1:2/1",
    "MODEL_HUB_SPLIT_REDIS_PREFIX": "e2e:",
    "MODEL_SECRET_ENCRYPTION_KEY": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
}
_isolated_settings.arm(VALUES)

import e2e_backend as backend

backend._PURPOSE = ROLE
GRANT = {
    "run_id": RUN_ID,
    "purpose": ROLE,
    "storage": str(STORAGE),
    "root": str(BASE),
    "fake_cases": "import_pipeline",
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


def _live():
    return dict(GRANT)


backend.require_backend_context = _live
backend.require_setup_context = _live
backend._settings = lambda supplied: dict(VALUES)

REAL_OPEN = os.open
REAL_CLOSE = os.close
OPEN_FDS = []


def tracked_open(*args, **kwargs):
    descriptor = REAL_OPEN(*args, **kwargs)
    OPEN_FDS.append(descriptor)
    return descriptor


def tracked_close(descriptor):
    if descriptor in OPEN_FDS:
        OPEN_FDS.remove(descriptor)
    return REAL_CLOSE(descriptor)


os.open = tracked_open
os.close = tracked_close

backend._storage_guard(dict(GRANT))
if ROLE == "worker":
    import e2e_import_transports

    e2e_import_transports.install_import_transports()
'''


API_BODY = r'''
import hashlib
import json
import os

import app.services.imports.files as prod
from e2e_import_fixture import build_import_fixture

fixture = build_import_fixture()
staging_fd = prod._open_staging_file(STAGING)
try:
    prod._write_chunk(staging_fd, fixture.pdf_bytes)
finally:
    prod._sync_and_close(staging_fd)
prod._promote_staging_file(STAGING, FINAL)

stat = os.stat(UPLOADS / FINAL, follow_symlinks=False)
report = {
    "ok": True,
    "sha256": hashlib.sha256(fixture.pdf_bytes).hexdigest(),
    "size": len(fixture.pdf_bytes),
    "nlink": stat.st_nlink,
    "mode": stat.st_mode & 0o777,
    "open_fds": sorted(OPEN_FDS),
}
print(json.dumps(report))
'''


WORKER_BODY = r'''
import asyncio
import hashlib
import io
import json
import os
import tempfile
import traceback
import zipfile
from functools import partial
from pathlib import Path

from app.models import File
from app.pipeline.mineru_client import MinerUClient
from app.services.imports.stages import mineru, prepare_pdf
from app.tasks.import_pipeline import dispatcher
from app.utils.file_descriptors import verified_fd_path
from e2e_import_fixture import build_import_fixture

fixture = build_import_fixture()
with zipfile.ZipFile(io.BytesIO(fixture.archive_bytes)) as archive:
    expected_markdown = archive.read("full.md")
    expected_content_list = archive.read("content_list.json")

runner = dispatcher._RUNNERS["mineru"]
assert isinstance(runner, partial), type(runner).__name__
assert runner.func is mineru.run_mineru
assert set(runner.keywords) == {"client"}, sorted(runner.keywords)
client = runner.keywords["client"]
assert type(client) is MinerUClient, type(client).__name__

record = File(
    storage_key="uploads/" + FINAL,
    original_filename="fixture.pdf",
    mime_type="application/pdf",
    size_bytes=len(fixture.pdf_bytes),
    sha256=hashlib.sha256(fixture.pdf_bytes).hexdigest(),
    file_type="standard_pdf",
)
file_fd = prepare_pdf._open_file_record(record)
files = []
asset_dir_name = ""
markdown_matches = False
content_list_matches = False
pages = -1
model_json = None
try:
    with verified_fd_path(file_fd) as pdf_path:
        batch = asyncio.run(client.submit_file(
            pdf_path,
            content_factory=mineru._fd_content_factory(file_fd),
            cancel_requested=lambda: False,
        ))
        with tempfile.TemporaryDirectory(prefix="mineru-") as temp_dir:
            result = asyncio.run(client.poll_result(
                batch,
                Path(temp_dir) / "result",
                cancel_requested=lambda: False,
            ))
            files = sorted(path.relative_to(temp_dir).as_posix()
                           for path in Path(temp_dir).rglob("*") if path.is_file())
            asset_dir_name = result.asset_dir.name if result.asset_dir is not None else ""
            markdown_matches = result.markdown_path.read_bytes() == expected_markdown
            content_list_matches = result.content_list_path.read_bytes() == expected_content_list
            pages = result.total_pages
            model_json = result.model_json
finally:
    os.close(file_fd)

stat = os.stat(UPLOADS / FINAL, follow_symlinks=False)
final_bytes = (UPLOADS / FINAL).read_bytes()

try:
    asset = prepare_pdf._new_asset(".md")
    prepare_pdf._open_staging_readwrite(asset.staging_name)
except BaseException as error:
    artifact_error = type(error).__name__
    artifact_fixed = (isinstance(error, RuntimeError)
                      and str(error) == "E2E_CONTROL: storage target has unowned symlink/hardlink components")
    artifact_leak = str(BASE) in str(error) or UUID in str(error)
    artifact_frames = [
        (Path(frame.filename).name, frame.lineno, frame.name)
        for frame in traceback.extract_tb(error.__traceback__)
    ][-4:]
else:
    artifact_error = ""
    artifact_fixed = False
    artifact_leak = True

write_denied = False
try:
    os.open(UPLOADS / FINAL, os.O_WRONLY)
except RuntimeError:
    write_denied = True

uploads_files = sorted(path.name for path in UPLOADS.iterdir())
report = {
    "ok": True,
    "batch": batch,
    "asset_dir": asset_dir_name,
    "files": files,
    "markdown_matches": markdown_matches,
    "content_list_matches": content_list_matches,
    "pages": pages,
    "model_json": model_json,
    "final_sha": hashlib.sha256(final_bytes).hexdigest(),
    "final_size": len(final_bytes),
    "final_nlink": stat.st_nlink,
    "final_mode": stat.st_mode & 0o777,
    "final_bytes_ok": final_bytes == fixture.pdf_bytes,
    "uploads_files": uploads_files,
    "open_fds": sorted(OPEN_FDS),
    "tmp_leftovers": len(list(TMP.glob("mineru-*"))),
    "worker_write_denied": write_denied,
    "worker_artifact_denied": artifact_fixed,
    "worker_artifact_error": artifact_error,
    "worker_artifact_leak": artifact_leak,
    "worker_artifact_frames": artifact_frames,
}
print(json.dumps(report))
'''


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


class MineruClientStorageOfflineTests(unittest.TestCase):
    def _run_child(self, role: str, body: str, root: Path) -> dict:
        environment = {
            "PATH": os.environ["PATH"],
            "HOME": str(root),
            "TMPDIR": str(root / "tmp"),
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "MINERU_TEST_ROOT": str(root),
            "MINERU_TEST_REPO": str(ROOT),
            "MINERU_TEST_ROLE": role,
        }
        completed = subprocess.run(
            [sys.executable, "-I", "-B", "-c", PRELUDE + body],
            cwd=str(root),
            env=environment,
            capture_output=True,
            text=True,
            timeout=300,
        )
        self.assertEqual(
            completed.returncode,
            0,
            json.dumps(_failure_report(completed), sort_keys=True),
        )
        return json.loads(completed.stdout.strip().splitlines()[-1])

    def test_worker_mineru_client_roundtrip_under_the_real_storage_guard(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mathagent-mineru-client-") as directory:
            root = Path(os.path.realpath(directory))
            api = self._run_child("api", API_BODY, root)
            worker = self._run_child("worker", WORKER_BODY, root)

        self.assertTrue(api["ok"])
        self.assertEqual(api["nlink"], 1)
        self.assertEqual(api["mode"], 0o600)
        self.assertEqual(api["open_fds"], [])

        self.assertTrue(worker["ok"])
        self.assertEqual(worker["batch"], "e2e-fixture-batch")
        self.assertEqual(worker["asset_dir"], "result")
        self.assertEqual(worker["pages"], 1)
        self.assertEqual(worker["model_json"], [])
        self.assertTrue(worker["markdown_matches"])
        self.assertTrue(worker["content_list_matches"])
        for name in (
            "result/full.md",
            "result/content_list.json",
            "result/model.json",
            "result/layout.json",
        ):
            self.assertIn(name, worker["files"])

        self.assertEqual(worker["final_sha"], api["sha256"])
        self.assertEqual(worker["final_size"], api["size"])
        self.assertEqual(worker["final_nlink"], 1)
        self.assertEqual(worker["final_mode"], 0o600)
        self.assertTrue(worker["final_bytes_ok"])
        self.assertEqual(worker["uploads_files"], [FINAL])
        self.assertEqual(worker["open_fds"], [])
        self.assertEqual(worker["tmp_leftovers"], 0)

        self.assertTrue(worker["worker_write_denied"])
        self.assertTrue(worker["worker_artifact_denied"])
        self.assertEqual(worker["worker_artifact_error"], "RuntimeError")
        self.assertFalse(worker["worker_artifact_leak"])
        self.assertTrue(worker["worker_artifact_frames"])

    def test_child_failure_report_keeps_types_and_redacts_secrets(self) -> None:
        """Sentinel counterexample: a failing child must not leak its stderr text."""

        with tempfile.TemporaryDirectory(prefix="mathagent-mineru-client-") as directory:
            root = Path(os.path.realpath(directory))
            with self.assertRaises(AssertionError) as captured:
                self._run_child("probe", SENTINEL_BODY, root)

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


if __name__ == "__main__":
    unittest.main()
