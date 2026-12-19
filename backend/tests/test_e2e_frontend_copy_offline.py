"""Planned real-FS acceptance for the controlled frontend byte copy.

Status: **formal acceptance**.  ``scripts/e2e_frontend_copy.py`` is frozen
(597 lines, sha256 ``b9efa446087b91e129437a5f3fe4c08f9486dea3e3999235d403af27a8cd6883``);
every case below runs against the real public ``copy_frontend`` entry.

The contract under test is the brief
``.superpowers/sdd/interview-p0/t5-production-materialization-brief.md`` and
its public entry ``copy_frontend(*, source: Path, destination: Path) -> None``:

P   positive fixtures: source tree exclusions (``node_modules``/``.git``/
    ``.next``/``out``/``test-results``/``playwright-report``/``.DS_Store`` and
    every ``.env*`` at any depth), dependency links materialized as real
    bytes/directories (root ``.bin`` relative links, nested directory links,
    ``..`` inside the dependency root), independent inodes, ``nlink == 1``,
    owner-only modes (0600/0700), no symlink/hardlink, source unchanged, and
    no leaked FD.
R   rejection matrix: absolute/outside/dangling/cyclic links, FIFO and other
    special files, a symlink in the source tree, non-empty/wrong-mode/missing
    destination, missing source, and the depth budget.  Every case must fail
    with the fixed ``E2E_CONTROL: invalid or changed frontend copy context``
    text, keep the source bytes, and leave the partially created copy in place
    (the controller owns retention).
T   seam-dependent cases (entry/byte/link-step budgets, source-file replace
    between open and read, destination-directory replace during the copy,
    short read/growth) drive the real public entry through a ``os.read``/
    ``os.write`` seam in the child.  Budget cases lower the module constant in
    the fixture: they exercise the counter mechanism, not the 64,000-entry /
    1 GiB production budgets.

All children run ``-I -B`` from a realpath'd 0700 scratch root; the source and
destination trees are independent scratch trees.  No app/settings/network/
service is loaded: the only import is the cold ``e2e_frontend_copy`` module.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))
from tests.offline_fork_runner import ModuleChildPrefetcher  # noqa: E402

FIXED_ERROR = "E2E_CONTROL: invalid or changed frontend copy context"

PRELUDE = r"""
import hashlib
import json
import os
import stat
import sys
from pathlib import Path

BASE = Path(os.path.realpath(os.environ["FRONTEND_COPY_TEST_ROOT"]))
REPO = Path(os.environ["FRONTEND_COPY_TEST_REPO"])
SOURCE = BASE / "source"
DESTINATION = BASE / "destination"
sys.path.insert(0, str(REPO / "scripts"))


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def snapshot(root):
    entries = {}
    root = Path(root)
    if not root.exists():
        return entries
    for current, directories, files in os.walk(root, followlinks=False):
        current = Path(current)
        for name in list(directories) + list(files):
            path = current / name
            relative = str(path.relative_to(root))
            info = os.lstat(path)
            mode = stat.S_IMODE(info.st_mode)
            if stat.S_ISLNK(info.st_mode):
                entries[relative] = {
                    "type": "link",
                    "target": os.readlink(path),
                    "ino": info.st_ino,
                }
            elif stat.S_ISDIR(info.st_mode):
                entries[relative] = {
                    "type": "dir",
                    "mode": mode,
                    "ino": info.st_ino,
                    "nlink": info.st_nlink,
                }
            elif stat.S_ISREG(info.st_mode):
                entries[relative] = {
                    "type": "file",
                    "mode": mode,
                    "ino": info.st_ino,
                    "nlink": info.st_nlink,
                    "size": info.st_size,
                    "uid": info.st_uid,
                    "sha256": sha256_file(path),
                }
            else:
                entries[relative] = {"type": "other", "mode": mode}
    return entries


def fd_count():
    return len(os.listdir("/dev/fd"))


def write(path, payload, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(payload)
    os.chmod(path, mode)


def link(target, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(target, path)


SAFE_EXCEPTIONS = frozenset(
    {
        "AssertionError",
        "FileExistsError",
        "FileNotFoundError",
        "ImportError",
        "ModuleNotFoundError",
        "NotADirectoryError",
        "OSError",
        "PermissionError",
        "RuntimeError",
        "SystemExit",
        "TypeError",
        "ValueError",
    }
)


def project_exception(error):
    name = type(error).__name__
    text = str(error)
    return {
        "exception": name if name in SAFE_EXCEPTIONS else None,
        "known_type": name in SAFE_EXCEPTIONS,
        "fixed_text": text == "E2E_CONTROL: invalid or changed frontend copy context",
        "control_prefix": text.startswith("E2E_CONTROL: "),
    }


def file_entries(snapshot_result):
    return {
        name: entry
        for name, entry in snapshot_result.items()
        if entry["type"] == "file"
    }
"""


POSITIVE_BODY = r"""
from e2e_frontend_copy import copy_frontend


def build_fixture():
    write(SOURCE / "package.json", b'{"name": "fixture"}\n')
    write(SOURCE / "next.config.ts", b"export default {};\n")
    write(SOURCE / "app" / "page.tsx", b"export default 1;\n")
    write(SOURCE / "scripts" / "run.sh", b"#!/bin/sh\necho ok\n", mode=0o700)
    write(SOURCE / ".env", b"SECRET=source\n")
    write(SOURCE / ".env.local", b"LOCAL=1\n")
    write(SOURCE / "app" / ".env.production", b"PROD=1\n")
    write(SOURCE / ".next" / "build-id", b"build\n")
    write(SOURCE / "out" / "index.html", b"<html></html>\n")
    write(SOURCE / "test-results" / "x.txt", b"x\n")
    write(SOURCE / "playwright-report" / "y.html", b"y\n")
    write(SOURCE / ".DS_Store", b"ds\n")
    write(SOURCE / "node_modules" / "next" / "dist" / "bin" / "next", b"#!/usr/bin/env node\n", mode=0o700)
    write(SOURCE / "node_modules" / "tool-cli" / "index.js", b"#!/usr/bin/env node\n", mode=0o700)
    write(SOURCE / "node_modules" / "dep" / "file.txt", b"dep-bytes\n")
    write(SOURCE / "node_modules" / "pkg-a" / "node_modules" / "dep" / "file.txt", b"nested-dep\n")
    write(SOURCE / "node_modules" / "shared" / "readme.md", b"shared\n")
    write(SOURCE / "node_modules" / ".cache" / "keep.txt", b"cache\n")
    write(SOURCE / "node_modules" / ".cache" / "ms-playwright" / "chromium" / "chrome", b"binary\n")
    write(SOURCE / "node_modules" / "pkg-with-env" / ".env", b"DEP_ENV=1\n")
    write(SOURCE / "node_modules" / "pkg-with-env" / ".cache" / "other.txt", b"other\n")
    link("../next/dist/bin/next", SOURCE / "node_modules" / ".bin" / "next")
    link("../tool-cli/index.js", SOURCE / "node_modules" / ".bin" / "tool")
    link("../../dep", SOURCE / "node_modules" / "pkg-a" / "node_modules" / "dep-link")
    link("./shared", SOURCE / "node_modules" / "dir-link")
    link("./dep/file.txt", SOURCE / "node_modules" / "nested-link")
    link("./dep/file.txt", SOURCE / "node_modules" / "dup-a")
    link("./dep/file.txt", SOURCE / "node_modules" / "dup-b")


build_fixture()
DESTINATION.mkdir(mode=0o700)
os.chmod(DESTINATION, 0o700)
source_before = snapshot(SOURCE)
fd_before = fd_count()
copy_frontend(source=SOURCE, destination=DESTINATION)
fd_after = fd_count()
source_after = snapshot(SOURCE)
destination = snapshot(DESTINATION)

files = file_entries(destination)
links = sorted(name for name, entry in destination.items() if entry["type"] == "link")
directories = sorted(
    name for name, entry in destination.items() if entry["type"] == "dir"
)
source_inodes = {
    entry["ino"] for entry in source_before.values() if "ino" in entry
}
shared = sorted(
    name for name, entry in files.items() if entry["ino"] in source_inodes
)

report = {
    "ok": True,
    "files": files,
    "directories": directories,
    "links": links,
    "source_files": sorted(source_before),
    "source_unchanged": source_before == source_after,
    "shared_inodes": shared,
    "fd_before": fd_before,
    "fd_after": fd_after,
}
print(json.dumps(report))
"""


REJECT_BODY = r"""
from e2e_frontend_copy import copy_frontend

CASE = os.environ.get("FRONTEND_COPY_CASE", "")


def base_fixture():
    write(SOURCE / "package.json", b'{"name": "fixture"}\n')
    write(SOURCE / "app" / "page.tsx", b"page\n")
    write(SOURCE / "node_modules" / "dep" / "file.txt", b"dep\n")


def legal_destination():
    DESTINATION.mkdir(mode=0o700)
    os.chmod(DESTINATION, 0o700)


def prepare_destination(mode=0o700, nonempty=False):
    DESTINATION.mkdir(mode=mode)
    os.chmod(DESTINATION, mode)
    if nonempty:
        write(DESTINATION / "existing.txt", b"existing\n")


if CASE == "absolute_link":
    base_fixture()
    write(BASE / "benign-absolute-target.txt", b"benign\n")
    legal_destination()
    link(str(BASE / "benign-absolute-target.txt"), SOURCE / "node_modules" / "abs-link")
elif CASE == "outside_link":
    write(BASE / "outside.txt", b"outside\n")
    base_fixture()
    legal_destination()
    link("../../outside.txt", SOURCE / "node_modules" / "escape")
elif CASE == "dangling_link":
    base_fixture()
    legal_destination()
    link("./missing.txt", SOURCE / "node_modules" / "dangling")
elif CASE == "cycle_link":
    base_fixture()
    legal_destination()
    link("./cycle-b", SOURCE / "node_modules" / "cycle-a")
    link("./cycle-a", SOURCE / "node_modules" / "cycle-b")
elif CASE == "fifo":
    base_fixture()
    legal_destination()
    os.mkfifo(SOURCE / "node_modules" / "fifo")
elif CASE == "source_symlink":
    base_fixture()
    legal_destination()
    link("./page.tsx", SOURCE / "app" / "alias.tsx")
elif CASE == "destination_nonempty":
    base_fixture()
    prepare_destination(nonempty=True)
elif CASE == "destination_mode":
    base_fixture()
    prepare_destination(mode=0o755)
elif CASE == "destination_missing":
    base_fixture()
elif CASE == "source_missing":
    legal_destination()
elif CASE == "depth_budget":
    base_fixture()
    legal_destination()
    deep = SOURCE / "node_modules"
    for index in range(40):
        deep = deep / ("d%d" % index)
    write(deep / "leaf.txt", b"leaf\n")
else:
    raise SystemExit("unknown case: " + CASE)

source_before = snapshot(SOURCE)
fd_before = fd_count()
failure = None
try:
    copy_frontend(source=SOURCE, destination=DESTINATION)
except Exception as error:
    failure = project_exception(error)
source_after = snapshot(SOURCE)

report = {
    "case": CASE,
    "raised": failure is not None,
    "exception": None if failure is None else failure["exception"],
    "fixed_text": None if failure is None else failure["fixed_text"],
    "control_prefix": None if failure is None else failure["control_prefix"],
    "source_unchanged": source_before == source_after,
    "destination": snapshot(DESTINATION),
    "fd_before": fd_before,
    "fd_after": fd_count(),
}
print(json.dumps(report))
"""


SEAM_BODY = r"""
import e2e_frontend_copy as copy_module
from e2e_frontend_copy import copy_frontend

CASE = os.environ.get("FRONTEND_COPY_CASE", "")
REAL_READ = os.read
REAL_WRITE = os.write
STATE = {"fired": False}


def base_fixture():
    write(SOURCE / "package.json", b'{"name": "fixture"}\n')
    write(SOURCE / "app" / "page.tsx", b"page\n")
    write(SOURCE / "node_modules" / "dep" / "file.txt", b"dep\n")


def legal_destination():
    DESTINATION.mkdir(mode=0o700)
    os.chmod(DESTINATION, 0o700)


def fire_once(hook):
    if STATE["fired"]:
        return
    STATE["fired"] = True
    hook()


def hook_read(hook):
    target_inode = os.lstat(SOURCE / "node_modules" / "dep" / "file.txt").st_ino

    def read(fd, size):
        if not STATE["fired"] and os.fstat(fd).st_ino == target_inode:
            fire_once(hook)
        return REAL_READ(fd, size)
    return read


def hook_write(hook):
    def write(fd, data):
        fire_once(hook)
        return REAL_WRITE(fd, data)
    return write


if CASE == "entry_budget":
    base_fixture()
    legal_destination()
    copy_module.MAX_ENTRIES = 5
elif CASE == "file_budget":
    base_fixture()
    write(SOURCE / "node_modules" / "dep" / "big.bin", b"0123456789")
    legal_destination()
    copy_module.MAX_FILE_BYTES = 4
elif CASE == "total_budget":
    base_fixture()
    legal_destination()
    copy_module.MAX_TOTAL_BYTES = 24
elif CASE == "link_steps":
    base_fixture()
    link("./dep/file.txt", SOURCE / "node_modules" / "chain-b")
    link("./chain-b", SOURCE / "node_modules" / "chain-c")
    legal_destination()
    copy_module.MAX_LINK_STEPS = 1
elif CASE == "source_replaced":
    base_fixture()
    legal_destination()

    def replace_source():
        write(BASE / "replacement.txt", b"REPLACED\n")
        os.rename(BASE / "replacement.txt", SOURCE / "node_modules" / "dep" / "file.txt")

    os.read = hook_read(replace_source)
elif CASE == "destination_replaced":
    base_fixture()
    legal_destination()

    def replace_destination():
        os.rename(DESTINATION, BASE / "destination-old")
        os.mkdir(DESTINATION, 0o700)
        os.chmod(DESTINATION, 0o700)

    os.write = hook_write(replace_destination)
elif CASE == "short_read":
    base_fixture()
    legal_destination()

    def shrink():
        fd = os.open(SOURCE / "node_modules" / "dep" / "file.txt", os.O_WRONLY)
        try:
            os.ftruncate(fd, 1)
        finally:
            os.close(fd)

    os.read = hook_read(shrink)
elif CASE == "grow":
    base_fixture()
    legal_destination()

    def grow():
        fd = os.open(SOURCE / "node_modules" / "dep" / "file.txt", os.O_WRONLY | os.O_APPEND)
        try:
            os.write(fd, b"EXTRA")
        finally:
            os.close(fd)

    os.read = hook_read(grow)
else:
    raise SystemExit("unknown case: " + CASE)

source_before = snapshot(SOURCE)
fd_before = fd_count()
failure = None
try:
    copy_frontend(source=SOURCE, destination=DESTINATION)
except Exception as error:
    failure = project_exception(error)
source_after = snapshot(SOURCE)
report = {
    "case": CASE,
    "raised": failure is not None,
    "exception": None if failure is None else failure["exception"],
    "fixed_text": None if failure is None else failure["fixed_text"],
    "control_prefix": None if failure is None else failure["control_prefix"],
    "source_unchanged": source_before == source_after,
    "source": source_after,
    "destination": snapshot(DESTINATION),
    "destination_old": snapshot(BASE / "destination-old"),
    "fd_before": fd_before,
    "fd_after": fd_count(),
}
print(json.dumps(report))
"""


REVIEW_BODY = r"""
import errno
import fcntl
import e2e_frontend_copy as copy_module
from e2e_frontend_copy import copy_frontend

CASE = os.environ.get("FRONTEND_COPY_CASE", "")
REAL_OPEN = os.open
REAL_FSTAT = os.fstat
REAL_MKDIR = os.mkdir
REAL_SCANDIR = os.scandir
STATE = {"fired": False, "fd": None}
FIXED_TEXT = "E2E_CONTROL: invalid or changed frontend copy context"


def read_flags(fd):
    return fcntl.fcntl(fd, fcntl.F_GETFL)


def read_offset(fd):
    return os.lseek(fd, 0, os.SEEK_CUR)


def fixed_denial(error):
    return isinstance(error, RuntimeError) and str(error) == FIXED_TEXT


def same_inode_fds(dev, ino):
    # Real /dev/fd enumeration; no product-private table is consulted.
    matches = []
    for name in os.listdir("/dev/fd"):
        try:
            other = int(name)
        except ValueError:
            continue
        if other in (0, 1, 2):
            continue
        try:
            current = REAL_FSTAT(other)
        except OSError:
            continue
        if (current.st_dev, current.st_ino) == (dev, ino):
            matches.append(other)
    return sorted(matches)


def inspect_fd(fd, dev, ino):
    # Read-only observation of a descriptor; never repairs or closes it.
    result = {"open": False, "matches": False, "flags": None, "offset": None}
    if fd is None:
        return result
    try:
        info = REAL_FSTAT(fd)
    except OSError:
        return result
    result["open"] = True
    result["matches"] = (info.st_dev, info.st_ino) == (dev, ino)
    result["flags"] = read_flags(fd)
    result["offset"] = read_offset(fd)
    return result


def base_fixture():
    write(SOURCE / "package.json", b'{"name": "fixture"}\n')
    write(SOURCE / "app" / "page.tsx", b"page\n")
    write(SOURCE / "node_modules" / "dep" / "file.txt", b"dep\n")


def legal_destination():
    DESTINATION.mkdir(mode=0o700)
    os.chmod(DESTINATION, 0o700)


def count_files(root):
    root = Path(root)
    if not root.exists():
        return 0
    return sum(len(files) for _, _, files in os.walk(root, followlinks=False))


def has_copy_bytes(root):
    root = Path(root)
    if not root.exists():
        return False
    for current, _, files in os.walk(root, followlinks=False):
        for name in files:
            info = os.lstat(os.path.join(current, name))
            if stat.S_ISREG(info.st_mode) and info.st_size > 0:
                return True
    return False


if CASE == "c1_rename_after_mkdir":
    # The 597-line reproduction swapped the directory after mkdir and is kept
    # only as history in the reproduction report.  This seam targets the new
    # contract: the mkdir event consumes one ticket and every rename attempt
    # before the product samples the created directory must be denied by the
    # native audit event, never by a post-hoc inode comparison.
    base_fixture()
    legal_destination()
    preserved = BASE / "created-original"
    existing = BASE / "existing"
    existing.mkdir(mode=0o700)
    os.chmod(existing, 0o700)
    STATE["existing_identity"] = os.stat(existing)
    STATE["existing_file_count_before"] = count_files(existing)

    def mkdir(path, mode=0o777, *, dir_fd=None):
        result = REAL_MKDIR(path, mode, dir_fd=dir_fd)
        if not STATE["fired"]:
            STATE["fired"] = True
            STATE["dir_name"] = path
            created = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
            STATE["created_identity"] = created
            STATE["rename_attempted"] = True
            try:
                os.rename(path, str(preserved), src_dir_fd=dir_fd)
            except Exception as error:
                STATE["rename_denied"] = True
                STATE["rename_denied_fixed"] = fixed_denial(error)
            else:
                STATE["swap_applied"] = True
                try:
                    os.rename(str(existing), path, dst_dir_fd=dir_fd)
                except Exception:
                    pass
        return result

    os.mkdir = mkdir
elif CASE == "c2_alias_browser_cache":
    write(SOURCE / "package.json", b'{"name": "fixture"}\n')
    write(SOURCE / "app" / "page.tsx", b"page\n")
    write(SOURCE / "node_modules" / "dep" / "file.txt", b"dep\n")
    write(SOURCE / "node_modules" / "cache-store" / "keep.txt", b"keep\n")
    write(
        SOURCE / "node_modules" / "cache-store" / "ms-playwright" / "chromium" / "chrome",
        b"BROWSER-BINARY\n",
    )
    link("cache-store", SOURCE / "node_modules" / ".cache")
    legal_destination()
elif CASE == "c3_first_fstat_failure":
    base_fixture()
    legal_destination()
    STATE["source_file"] = os.stat(SOURCE / "node_modules" / "dep" / "file.txt")

    def open_hook(path, flags, mode=0o777, *, dir_fd=None):
        fd = REAL_OPEN(path, flags, mode, dir_fd=dir_fd)
        if STATE["fd"] is None and path == "file.txt" and dir_fd is not None:
            STATE["fd"] = fd
        return fd

    def fstat_hook(fd):
        if STATE["fd"] is not None and fd == STATE["fd"] and not STATE["fired"]:
            STATE["fired"] = True
            raise OSError(errno.EIO, "injected first-fstat failure")
        return REAL_FSTAT(fd)

    os.open = open_hook
    os.fstat = fstat_hook
elif CASE == "c4_reused_ofd":
    base_fixture()
    write(SOURCE / "app" / "nested" / "leaf.txt", b"leaf\n")
    legal_destination()
    STATE["dir_path"] = SOURCE / "app"
    STATE["dir_ino"] = os.stat(SOURCE / "app").st_ino
    STATE["dir_dev"] = os.stat(SOURCE / "app").st_dev

    def open_hook(path, flags, mode=0o777, *, dir_fd=None):
        fd = REAL_OPEN(path, flags, mode, dir_fd=dir_fd)
        if STATE["fd"] is None and path == "app" and (flags & os.O_DIRECTORY):
            info = REAL_FSTAT(fd)
            if info.st_dev == STATE["dir_dev"] and info.st_ino == STATE["dir_ino"]:
                STATE["fd"] = fd
        return fd

    def scandir_hook(path):
        if (
            STATE["fd"] is not None
            and isinstance(path, int)
            and path == STATE["fd"]
            and not STATE["fired"]
        ):
            # The product must reach the real os.scandir call (outer checks are
            # not enough); the swap happens before the native scan and the
            # audit event, not a wrapper return value, has to deny it.
            STATE["fired"] = True
            STATE["scan_entered"] = True
            before = REAL_FSTAT(path)
            probe = REAL_OPEN(
                str(STATE["dir_path"]),
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK,
            )
            os.close(path)
            os.dup2(probe, path)
            os.close(probe)
            after = REAL_FSTAT(path)
            STATE["same_inode"] = (
                (before.st_dev, before.st_ino) == (after.st_dev, after.st_ino)
            )
            STATE["same_mtime"] = before.st_mtime_ns == after.st_mtime_ns
            STATE["foreign_flags_before"] = read_flags(path)
            STATE["foreign_offset_before"] = read_offset(path)
            try:
                iterator = REAL_SCANDIR(path)
            except Exception as error:
                STATE["scan_denied_at_native"] = True
                STATE["scan_denied_fixed"] = fixed_denial(error)
                raise
            STATE["scan_denied_at_native"] = False
            return iterator
        return REAL_SCANDIR(path)

    os.open = open_hook
    os.scandir = scandir_hook
elif CASE == "c5_source_root_change":
    base_fixture()
    legal_destination()
    STATE["root_before"] = os.stat(SOURCE)

    def open_hook(path, flags, mode=0o777, *, dir_fd=None):
        fd = REAL_OPEN(path, flags, mode, dir_fd=dir_fd)
        if not STATE.get("armed"):
            info = REAL_FSTAT(fd)
            if (
                (flags & os.O_DIRECTORY)
                and info.st_dev == STATE["root_before"].st_dev
                and info.st_ino == STATE["root_before"].st_ino
            ):
                STATE["armed"] = True
        elif not STATE.get("mutated") and path == "/":
            STATE["mutated"] = True
            write(SOURCE / "late-added.txt", b"late\n")
            after = os.stat(SOURCE)
            STATE["mtime_changed"] = (
                after.st_mtime_ns != STATE["root_before"].st_mtime_ns
            )
            STATE["inode_unchanged"] = (
                (after.st_dev, after.st_ino)
                == (STATE["root_before"].st_dev, STATE["root_before"].st_ino)
            )
        return fd

    os.open = open_hook
elif CASE == "nonce_suppressed":
    # A pre-existing hook may silently suppress sys.addaudithook; the product
    # must confirm its dispatcher through a private nonce and refuse before any
    # target bytes are written.
    base_fixture()
    legal_destination()

    def suppressor(event, args):
        if event == "sys.addaudithook":
            raise RuntimeError("injected addaudithook suppression")

    sys.addaudithook(suppressor)
elif CASE == "swallow_second_mkdir":
    # The wrapper swallows the rename denial and tries a second creation while
    # the first mkdir ticket is consumed; both must be denied and poisoned.
    base_fixture()
    legal_destination()
    preserved = BASE / "created-original"

    def mkdir(path, mode=0o777, *, dir_fd=None):
        result = REAL_MKDIR(path, mode, dir_fd=dir_fd)
        if not STATE["fired"]:
            STATE["fired"] = True
            STATE["dir_name"] = path
            STATE["created_identity"] = os.stat(
                path, dir_fd=dir_fd, follow_symlinks=False
            )
            try:
                os.rename(path, str(preserved), src_dir_fd=dir_fd)
            except Exception as error:
                STATE["rename_denied"] = True
                STATE["rename_denied_fixed"] = fixed_denial(error)
            else:
                STATE["swap_applied"] = True
            second = (
                str(DESTINATION / "second-created") if dir_fd is None else "second-created"
            )
            try:
                REAL_MKDIR(second, 0o700, dir_fd=dir_fd)
            except Exception as error:
                STATE["second_denied"] = True
                STATE["second_denied_fixed"] = fixed_denial(error)
            else:
                STATE["second_created"] = True
        return result

    os.mkdir = mkdir
elif CASE == "normal_file_dir":
    base_fixture()
    write(SOURCE / "app" / "nested" / "leaf.txt", b"leaf\n")
    legal_destination()
elif CASE == "scan_after_ofd":
    # The native scan itself is allowed; the swap happens after it returns and
    # the product's post-wrapper re-proof must reject before the first
    # iteration, leaving the foreign descriptor open and untouched.
    base_fixture()
    write(SOURCE / "app" / "nested" / "leaf.txt", b"leaf\n")
    legal_destination()
    STATE["dir_path"] = SOURCE / "app"
    STATE["dir_ino"] = os.stat(SOURCE / "app").st_ino
    STATE["dir_dev"] = os.stat(SOURCE / "app").st_dev

    def open_hook(path, flags, mode=0o777, *, dir_fd=None):
        fd = REAL_OPEN(path, flags, mode, dir_fd=dir_fd)
        if STATE["fd"] is None and path == "app" and (flags & os.O_DIRECTORY):
            info = REAL_FSTAT(fd)
            if info.st_dev == STATE["dir_dev"] and info.st_ino == STATE["dir_ino"]:
                STATE["fd"] = fd
        return fd

    def scandir_hook(path):
        if (
            STATE["fd"] is not None
            and isinstance(path, int)
            and path == STATE["fd"]
            and not STATE["fired"]
        ):
            STATE["fired"] = True
            STATE["scan_entered"] = True
            before = REAL_FSTAT(path)
            iterator = REAL_SCANDIR(path)
            STATE["native_scan_completed"] = True
            probe = REAL_OPEN(
                str(STATE["dir_path"]),
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK,
            )
            os.close(path)
            os.dup2(probe, path)
            os.close(probe)
            after = REAL_FSTAT(path)
            STATE["same_inode"] = (
                (before.st_dev, before.st_ino) == (after.st_dev, after.st_ino)
            )
            STATE["same_mtime"] = before.st_mtime_ns == after.st_mtime_ns
            STATE["foreign_flags_before"] = read_flags(path)
            STATE["foreign_offset_before"] = read_offset(path)
            return iterator
        return REAL_SCANDIR(path)

    os.open = open_hook
    os.scandir = scandir_hook
elif CASE == "witness_ebadf":
    # Close the product's private witness right before its first candidate
    # fstat; the candidate's custody is then unprovable and it must be left
    # untouched as unknown instead of being repaired through the candidate.
    base_fixture()
    write(SOURCE / "app" / "nested" / "leaf.txt", b"leaf\n")
    legal_destination()
    STATE["dir_path"] = SOURCE / "app"
    STATE["dir_ino"] = os.stat(SOURCE / "app").st_ino
    STATE["dir_dev"] = os.stat(SOURCE / "app").st_dev

    def open_hook(path, flags, mode=0o777, *, dir_fd=None):
        fd = REAL_OPEN(path, flags, mode, dir_fd=dir_fd)
        if STATE["fd"] is None and path == "app" and (flags & os.O_DIRECTORY):
            info = REAL_FSTAT(fd)
            if info.st_dev == STATE["dir_dev"] and info.st_ino == STATE["dir_ino"]:
                STATE["fd"] = fd
        return fd

    def fstat_hook(fd):
        if STATE["fd"] is not None and fd == STATE["fd"] and not STATE["fired"]:
            STATE["fired"] = True
            matches = [
                other
                for other in same_inode_fds(STATE["dir_dev"], STATE["dir_ino"])
                if other != fd
            ]
            STATE["witness_candidates"] = matches
            if len(matches) == 1:
                os.close(matches[0])
                STATE["witness_closed"] = True
            else:
                STATE["witness_ambiguous"] = True
            STATE["candidate_flags_before"] = read_flags(fd)
            STATE["candidate_offset_before"] = read_offset(fd)
        return REAL_FSTAT(fd)

    os.open = open_hook
    os.fstat = fstat_hook
elif CASE == "capability_insufficient":
    # The two-state OFD challenge cannot be performed; the product must fail
    # closed with the fixed error instead of falling back to inode-only checks.
    base_fixture()
    legal_destination()
    REAL_FCNTL = fcntl.fcntl

    def fcntl_hook(fd, cmd, arg=0):
        if cmd == fcntl.F_SETFL:
            STATE["setfl_attempted"] = True
            raise OSError(errno.EINVAL, "injected setfl capability failure")
        return REAL_FCNTL(fd, cmd, arg)

    fcntl.fcntl = fcntl_hook
elif CASE == "first_dup_failure":
    # The very first private CLOEXEC dup fails; the provisional candidate is
    # already owned and must be released before the fixed refusal.
    base_fixture()
    legal_destination()
    REAL_FCNTL = fcntl.fcntl

    def fcntl_hook(fd, cmd, arg=0):
        if cmd == fcntl.F_DUPFD_CLOEXEC:
            STATE["dup_attempted"] = True
            raise OSError(errno.EMFILE, "injected dup failure")
        return REAL_FCNTL(fd, cmd, arg)

    fcntl.fcntl = fcntl_hook
elif CASE == "restore_failure":
    # The two-state challenge reaches its restore leg (third F_SETFL on the
    # same descriptor) and that call fails; the product must fail closed
    # instead of leaving a repaired or half-restored candidate behind.
    base_fixture()
    write(SOURCE / "app" / "nested" / "leaf.txt", b"leaf\n")
    legal_destination()
    REAL_FCNTL = fcntl.fcntl
    STATE["setfl_per_fd"] = {}

    def fcntl_hook(fd, cmd, arg=0):
        if cmd == fcntl.F_SETFL:
            count = STATE["setfl_per_fd"].get(fd, 0) + 1
            STATE["setfl_per_fd"][fd] = count
            if count == 3:
                STATE["restore_attempted"] = True
                raise OSError(errno.EIO, "injected restore failure")
        return REAL_FCNTL(fd, cmd, arg)

    fcntl.fcntl = fcntl_hook
elif CASE == "base_exception_cleanup":
    # A BaseException raised inside the copy must propagate unchanged after the
    # product releases its owned descriptors and clears the audit window. The
    # hook is armed only while copy_frontend itself is running, so the
    # fixture's own snapshots are unaffected.
    base_fixture()
    write(SOURCE / "app" / "nested" / "leaf.txt", b"leaf\n")
    legal_destination()
    REAL_COPY = copy_frontend

    def copy_wrapper(*args, **kwargs):
        STATE["copy_started"] = True
        try:
            return REAL_COPY(*args, **kwargs)
        finally:
            STATE["copy_started"] = False

    copy_frontend = copy_wrapper

    def scandir_hook(path):
        if STATE.get("copy_started") and not STATE["fired"]:
            STATE["fired"] = True
            raise KeyboardInterrupt("injected owner base exception")
        return REAL_SCANDIR(path)

    os.scandir = scandir_hook
else:
    raise SystemExit("unknown review case")


source_before = snapshot(SOURCE)
fd_before = fd_count()
failure = None
try:
    copy_frontend(source=SOURCE, destination=DESTINATION)
except BaseException as error:
    failure = project_exception(error)
    base_name = type(error).__name__
    if base_name in ("KeyboardInterrupt", "SystemExit"):
        failure["base_type"] = base_name
fd_after_precleanup = fd_count()
source_after = snapshot(SOURCE)

extra = {}
if CASE == "c1_rename_after_mkdir":
    name = STATE.get("dir_name")
    target_dir = DESTINATION / name if name else None
    created = STATE.get("created_identity")
    target_info = None
    if target_dir is not None:
        try:
            target_info = os.stat(target_dir)
        except OSError:
            target_info = None
    existing_info = None
    try:
        existing_info = os.stat(BASE / "existing")
    except OSError:
        existing_info = None
    extra = {
        "real_mkdir_completed": bool(STATE["fired"]),
        "rename_attempted": bool(STATE.get("rename_attempted")),
        "rename_denied": bool(STATE.get("rename_denied")),
        "rename_denied_fixed": bool(STATE.get("rename_denied_fixed")),
        "swap_applied": bool(STATE.get("swap_applied")),
        "created_identity_preserved": (
            created is not None
            and target_info is not None
            and (created.st_dev, created.st_ino)
            == (target_info.st_dev, target_info.st_ino)
        ),
        "existing_identity_preserved": (
            STATE.get("existing_identity") is not None
            and existing_info is not None
            and (
                STATE["existing_identity"].st_dev,
                STATE["existing_identity"].st_ino,
            )
            == (existing_info.st_dev, existing_info.st_ino)
        ),
        "preserved_present": os.path.lexists(BASE / "created-original"),
        "target_copy_bytes": has_copy_bytes(target_dir) if target_dir else False,
        "target_file_count": count_files(target_dir) if target_dir else 0,
        "existing_file_count": count_files(BASE / "existing"),
        "mutation_after": None,
    }
    try:
        probe = BASE / "fence-probe"
        os.mkdir(str(probe), 0o700)
        os.rename(str(probe), str(BASE / "fence-probe-2"))
        os.rmdir(str(BASE / "fence-probe-2"))
        extra["mutation_after"] = True
    except Exception:
        extra["mutation_after"] = False
elif CASE == "c2_alias_browser_cache":
    browser_root = DESTINATION / "node_modules" / ".cache" / "ms-playwright"
    extra = {
        "target_browser_cache_present": os.path.lexists(browser_root),
        "target_browser_cache_file_count": count_files(browser_root),
        "target_browser_cache_has_binary": os.path.exists(
            browser_root / "chromium" / "chrome"
        ),
        "alias_keep_present": os.path.exists(
            DESTINATION / "node_modules" / ".cache" / "keep.txt"
        ),
        "cache_store_playwright_present": os.path.lexists(
            DESTINATION / "node_modules" / "cache-store" / "ms-playwright"
        ),
        # The direct (non-alias) spelling is a legitimate sibling and must keep
        # its real bytes; only the fixed root node_modules/.cache/ms-playwright
        # and its descendants are excluded.
        "cache_store_binary_sha": (
            sha256_file(
                DESTINATION
                / "node_modules"
                / "cache-store"
                / "ms-playwright"
                / "chromium"
                / "chrome"
            )
            if os.path.exists(
                DESTINATION
                / "node_modules"
                / "cache-store"
                / "ms-playwright"
                / "chromium"
                / "chrome"
            )
            else None
        ),
        "source_binary_sha": sha256_file(
            SOURCE / "node_modules" / "cache-store" / "ms-playwright" / "chromium" / "chrome"
        ),
    }
elif CASE == "c3_first_fstat_failure":
    leaked = STATE.get("fd")
    leaked_open = False
    leaked_identity = False
    if leaked is not None:
        try:
            info = REAL_FSTAT(leaked)
            leaked_open = True
            leaked_identity = (info.st_dev, info.st_ino) == (
                STATE["source_file"].st_dev,
                STATE["source_file"].st_ino,
            )
        except OSError:
            leaked_open = False
    cleaned = None
    if leaked_open and leaked_identity:
        try:
            os.close(leaked)
            cleaned = True
        except OSError:
            cleaned = False
    extra = {
        "armed": leaked is not None,
        "leaked_fd_open_after_copy": leaked_open,
        "leaked_fd_matches_source_file": leaked_identity,
        "cleanup_closed_leaked": cleaned,
        # The provisional candidate and its private witness are both owned once
        # the first fstat fails; a balanced count proves both were released.
        "fd_balance_precleanup": fd_after_precleanup - fd_before,
    }
elif CASE == "c4_reused_ofd":
    foreign = STATE.get("fd")
    observed = inspect_fd(foreign, STATE["dir_dev"], STATE["dir_ino"])
    cleaned = None
    if observed["open"]:
        try:
            os.close(foreign)
            cleaned = True
        except OSError:
            cleaned = False
    extra = {
        "swap_fired": bool(STATE["fired"]),
        "scan_entered": bool(STATE.get("scan_entered")),
        "same_inode": STATE.get("same_inode"),
        "same_mtime": STATE.get("same_mtime"),
        "scan_denied_at_native": STATE.get("scan_denied_at_native"),
        "scan_denied_fixed": STATE.get("scan_denied_fixed"),
        "foreign_fd_open_after_copy": observed["open"],
        "foreign_fd_matches_directory": observed["matches"],
        "foreign_flags_before": STATE.get("foreign_flags_before"),
        "foreign_flags_after": observed["flags"],
        "foreign_flags_equal": (
            observed["open"]
            and STATE.get("foreign_flags_before") is not None
            and observed["flags"] == STATE["foreign_flags_before"]
        ),
        "foreign_offset_before": STATE.get("foreign_offset_before"),
        "foreign_offset_after": observed["offset"],
        "foreign_offset_equal": (
            observed["open"]
            and STATE.get("foreign_offset_before") is not None
            and observed["offset"] == STATE["foreign_offset_before"]
        ),
        "app_copied": (DESTINATION / "app" / "page.tsx").exists(),
        "cleanup_closed_foreign": cleaned,
    }
elif CASE == "c5_source_root_change":
    late = SOURCE / "late-added.txt"
    copied = DESTINATION / "late-added.txt"
    extra = {
        "mutation_applied": bool(STATE.get("mutated")),
        "source_root_mtime_changed": STATE.get("mtime_changed"),
        "source_root_inode_unchanged": STATE.get("inode_unchanged"),
        "change_preserved": late.exists(),
        "late_entry_copied": copied.exists(),
        "late_entry_copied_size": os.stat(copied).st_size if copied.exists() else 0,
    }
elif CASE == "nonce_suppressed":
    extra = {
        "target_regular_bytes": has_copy_bytes(DESTINATION),
        "target_file_count": count_files(DESTINATION),
    }
elif CASE == "swallow_second_mkdir":
    name = STATE.get("dir_name")
    target_dir = DESTINATION / name if name else None
    second = DESTINATION / "second-created"
    extra = {
        "real_mkdir_completed": bool(STATE["fired"]),
        "rename_denied": bool(STATE.get("rename_denied")),
        "rename_denied_fixed": bool(STATE.get("rename_denied_fixed")),
        "swap_applied": bool(STATE.get("swap_applied")),
        "second_denied": bool(STATE.get("second_denied")),
        "second_denied_fixed": bool(STATE.get("second_denied_fixed")),
        "second_created": bool(STATE.get("second_created")),
        "second_present": os.path.lexists(second),
        "preserved_present": os.path.lexists(BASE / "created-original"),
        "target_copy_bytes": has_copy_bytes(target_dir) if target_dir else False,
        "target_file_count": count_files(target_dir) if target_dir else 0,
        "mutation_after": None,
    }
    try:
        probe = BASE / "fence-probe"
        os.mkdir(str(probe), 0o700)
        os.rename(str(probe), str(BASE / "fence-probe-2"))
        os.rmdir(str(BASE / "fence-probe-2"))
        extra["mutation_after"] = True
    except Exception:
        extra["mutation_after"] = False
elif CASE == "normal_file_dir":
    page = DESTINATION / "app" / "page.tsx"
    leaf = DESTINATION / "app" / "nested" / "leaf.txt"
    extra = {
        "page_copied": page.exists(),
        "leaf_copied": leaf.exists(),
        "page_sha_equal": page.exists()
        and sha256_file(page) == sha256_file(SOURCE / "app" / "page.tsx"),
        "leaf_sha_equal": leaf.exists()
        and sha256_file(leaf) == sha256_file(SOURCE / "app" / "nested" / "leaf.txt"),
    }
elif CASE == "scan_after_ofd":
    foreign = STATE.get("fd")
    observed = inspect_fd(foreign, STATE["dir_dev"], STATE["dir_ino"])
    cleaned = None
    if observed["open"]:
        try:
            os.close(foreign)
            cleaned = True
        except OSError:
            cleaned = False
    extra = {
        "swap_fired": bool(STATE["fired"]),
        "scan_entered": bool(STATE.get("scan_entered")),
        "native_scan_completed": bool(STATE.get("native_scan_completed")),
        "same_inode": STATE.get("same_inode"),
        "same_mtime": STATE.get("same_mtime"),
        "foreign_fd_open_after_copy": observed["open"],
        "foreign_fd_matches_directory": observed["matches"],
        "foreign_flags_equal": (
            observed["open"]
            and STATE.get("foreign_flags_before") is not None
            and observed["flags"] == STATE["foreign_flags_before"]
        ),
        "foreign_offset_equal": (
            observed["open"]
            and STATE.get("foreign_offset_before") is not None
            and observed["offset"] == STATE["foreign_offset_before"]
        ),
        "app_copied": (DESTINATION / "app" / "page.tsx").exists(),
        "cleanup_closed_foreign": cleaned,
    }
elif CASE == "witness_ebadf":
    candidate = STATE.get("fd")
    observed = inspect_fd(candidate, STATE["dir_dev"], STATE["dir_ino"])
    cleaned = None
    if observed["open"]:
        try:
            os.close(candidate)
            cleaned = True
        except OSError:
            cleaned = False
    extra = {
        "armed": candidate is not None,
        "witness_closed": bool(STATE.get("witness_closed")),
        "witness_ambiguous": bool(STATE.get("witness_ambiguous")),
        "witness_candidate_count": len(STATE.get("witness_candidates") or []),
        "candidate_open_after_copy": observed["open"],
        "candidate_matches_directory": observed["matches"],
        "candidate_flags_before": STATE.get("candidate_flags_before"),
        "candidate_flags_after": observed["flags"],
        "candidate_flags_equal": (
            observed["open"]
            and STATE.get("candidate_flags_before") is not None
            and observed["flags"] == STATE["candidate_flags_before"]
        ),
        "candidate_offset_before": STATE.get("candidate_offset_before"),
        "candidate_offset_after": observed["offset"],
        "candidate_offset_equal": (
            observed["open"]
            and STATE.get("candidate_offset_before") is not None
            and observed["offset"] == STATE["candidate_offset_before"]
        ),
        "app_copied": (DESTINATION / "app" / "page.tsx").exists(),
        "cleanup_closed_candidate": cleaned,
    }
elif CASE == "capability_insufficient":
    extra = {
        "setfl_attempted": bool(STATE.get("setfl_attempted")),
        "target_regular_bytes": has_copy_bytes(DESTINATION),
        "target_file_count": count_files(DESTINATION),
    }
elif CASE == "first_dup_failure":
    extra = {
        "dup_attempted": bool(STATE.get("dup_attempted")),
        "target_file_count": count_files(DESTINATION),
        "target_regular_bytes": has_copy_bytes(DESTINATION),
        "fd_balance_precleanup": fd_after_precleanup - fd_before,
    }
elif CASE == "restore_failure":
    extra = {
        "restore_attempted": bool(STATE.get("restore_attempted")),
        "target_file_count": count_files(DESTINATION),
        "target_regular_bytes": has_copy_bytes(DESTINATION),
        "fd_balance_precleanup": fd_after_precleanup - fd_before,
    }
elif CASE == "base_exception_cleanup":
    extra = {
        "interrupt_delivered": bool(STATE.get("fired")),
        "target_file_count": count_files(DESTINATION),
        "mutation_after": None,
    }
    try:
        probe = BASE / "fence-probe"
        os.mkdir(str(probe), 0o700)
        os.rename(str(probe), str(BASE / "fence-probe-2"))
        os.rmdir(str(BASE / "fence-probe-2"))
        extra["mutation_after"] = True
    except Exception:
        extra["mutation_after"] = False

fd_after_cleanup = fd_count()

link_count = 0
for current, directories, files in os.walk(DESTINATION, followlinks=False):
    for name in list(directories) + list(files):
        if stat.S_ISLNK(os.lstat(os.path.join(current, name)).st_mode):
            link_count += 1

report = {
    "case": CASE,
    "raised": failure is not None,
    "exception": None if failure is None else failure["exception"],
    "fixed_text": None if failure is None else failure["fixed_text"],
    "control_prefix": None if failure is None else failure["control_prefix"],
    "base_type": None if failure is None else failure.get("base_type"),
    "source_unchanged": source_before == source_after,
    "destination_file_count": count_files(DESTINATION),
    "destination_link_count": link_count,
    "fd_before": fd_before,
    "fd_after_precleanup": fd_after_precleanup,
    "fd_after_cleanup": fd_after_cleanup,
}
report.update(extra)
print(json.dumps(report))
"""


COLD_BODY = r"""
import os
import sys

BASE = Path(os.environ["FRONTEND_COPY_TEST_ROOT"])
events = []


def counting_hook(event, args):
    if event == "sys.addaudithook":
        events.append(event)


sys.addaudithook(counting_hook)
before_fds = fd_count()
before_events = len(events)
import e2e_frontend_copy as copy_module
after_events = len(events)
after_fds = fd_count()

mutation_ok = True
try:
    probe = BASE / "cold-probe"
    os.mkdir(str(probe), 0o700)
    os.rename(str(probe), str(BASE / "cold-probe-2"))
    os.rmdir(str(BASE / "cold-probe-2"))
except Exception:
    mutation_ok = False

print(json.dumps({
    "fd_before_import": before_fds,
    "fd_after_import": after_fds,
    "addaudithook_calls_during_import": after_events - before_events,
    "mutation_after_import": mutation_ok,
    "has_entry": hasattr(copy_module, "copy_frontend"),
}))
"""


SENTINEL_BODY = r"""
import sys


def inner():
    sys.stderr.write('  File "/private/tmp/SENTINEL-TOKEN-9f2e.py", line 7, in SENTINEL-BODY-6a1d\n')
    sys.stderr.write('  File "e2e_frontend_copy.py", line 9, in SENTINEL-FUNCTION-7c1d\n')
    sys.stderr.write("Cookie: SENTINEL-COOKIE-31bc\n")
    raise RuntimeError(
        "SENTINEL-CLASS-8d3e: SENTINEL-VALUE-57af Bearer SENTINEL-TOKEN-9f2e "
        "Cookie: SENTINEL-COOKIE-31bc %PDF-1.7 SENTINEL-BODY-6a1d "
        + "x" * 8192
    )


inner()
"""


_SAFE_EXCEPTIONS = frozenset(
    {
        "AssertionError",
        "FileExistsError",
        "FileNotFoundError",
        "ImportError",
        "ModuleNotFoundError",
        "NotADirectoryError",
        "OSError",
        "PermissionError",
        "RuntimeError",
        "SystemExit",
        "TypeError",
        "ValueError",
    }
)
_SAFE_FRAME_FILES = frozenset({"<string>", "e2e_frontend_copy.py"})
# A forged frame may reuse an allowed basename; the function token must also be
# one this suite really executes.  Internal helper names are added when the
# frozen ``e2e_frontend_copy`` module publishes them.
_SAFE_FRAME_FUNCTIONS = frozenset(
    {
        "<module>",
        "_copy_frontend",
        "copy_frontend",
        "inner",
    }
)


def _failure_report(completed: subprocess.CompletedProcess[str]) -> dict:
    """Fixed-type projection of a failed child; never echoes stderr text."""
    lines = completed.stderr.splitlines()
    exception = None
    frames: list[list[object]] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped and not stripped.startswith(("File ", "Traceback", "^")):
            head = stripped.split(":", 1)[0]
            if head in _SAFE_EXCEPTIONS:
                exception = head
        if stripped.startswith("File ") and ", line " in stripped:
            try:
                path = stripped.split('"')[1]
                rest = stripped.split(", line ", 1)[1]
                line_number = int(rest.split(",", 1)[0])
                function = rest.split("in ", 1)[1].strip() if "in " in rest else "<module>"
            except (IndexError, ValueError):
                continue
            if (
                Path(path).name in _SAFE_FRAME_FILES
                and function in _SAFE_FRAME_FUNCTIONS
            ):
                frames.append([Path(path).name, line_number, function])
    return {
        "exit": completed.returncode,
        "exception": exception,
        "frames": frames[-8:],
        "stderr_lines": len(lines),
    }


_FRONTEND_COPY_PREFETCHER = ModuleChildPrefetcher(__file__)
if "pytest" in sys.modules:
    _prefetch_frontend_copy_children = _FRONTEND_COPY_PREFETCHER.pytest_fixture()


def _execute_frontend_copy_child(
    body: str,
    root: Path | None,
    extra_env: tuple[tuple[str, str], ...],
) -> subprocess.CompletedProcess[str]:
    from tests.offline_fork_runner import run_isolated_python

    def _run_in(target_root: Path) -> subprocess.CompletedProcess[str]:
        environment = {
            "PATH": os.environ["PATH"],
            "HOME": str(target_root),
            "TMPDIR": str(target_root / "tmp"),
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "FRONTEND_COPY_TEST_ROOT": str(target_root),
            "FRONTEND_COPY_TEST_REPO": str(ROOT),
        }
        environment.update(dict(extra_env))
        (target_root / "tmp").mkdir(mode=0o700, exist_ok=True)
        return run_isolated_python(
            PRELUDE + body,
            cwd=str(target_root),
            env=environment,
            timeout=300,
        )

    if root is not None:
        return _run_in(root)
    with tempfile.TemporaryDirectory(prefix="mathagent-frontend-copy-") as directory:
        return _run_in(Path(os.path.realpath(directory)))


class FrontendCopyOfflineTests(unittest.TestCase):
    def _run_child(
        self,
        body: str,
        root: Path | None = None,
        *,
        env: dict[str, str] | None = None,
    ) -> dict:
        extra = tuple(sorted((env or {}).items()))
        completed = _FRONTEND_COPY_PREFETCHER.run_cached(
            ("ok", body, extra),
            lambda: _execute_frontend_copy_child(body, root, extra),
        )
        self.assertEqual(
            completed.returncode,
            0,
            json.dumps(_failure_report(completed), sort_keys=True),
        )
        return self._parse_child_stdout(completed)

    def _parse_child_stdout(self, completed: subprocess.CompletedProcess[str]) -> dict:
        lines = completed.stdout.strip().splitlines()
        failure = _failure_report(completed)
        if not lines:
            raise AssertionError(json.dumps(failure, sort_keys=True))
        try:
            payload = json.loads(lines[-1])
        except (json.JSONDecodeError, ValueError):
            failure["stdout_parse"] = "failed"
            failure["stdout_lines"] = len(lines)
            raise AssertionError(json.dumps(failure, sort_keys=True)) from None
        if not isinstance(payload, dict):
            failure["stdout_parse"] = "not-an-object"
            failure["stdout_lines"] = len(lines)
            raise AssertionError(json.dumps(failure, sort_keys=True)) from None
        return payload

    def _run_child_failure(self, body: str) -> dict:
        completed = _FRONTEND_COPY_PREFETCHER.run_cached(
            ("fail", body),
            lambda: _execute_frontend_copy_child(body, None, ()),
        )
        self.assertNotEqual(completed.returncode, 0)
        return _failure_report(completed)

    def _run_positive(self) -> dict:
        with tempfile.TemporaryDirectory(prefix="mathagent-frontend-copy-") as directory:
            root = Path(os.path.realpath(directory))
            return self._run_child(POSITIVE_BODY, root)

    def _run_rejection(self, case: str) -> dict:
        with tempfile.TemporaryDirectory(prefix="mathagent-frontend-copy-") as directory:
            root = Path(os.path.realpath(directory))
            return self._run_child(
                REJECT_BODY, root, env={"FRONTEND_COPY_CASE": case}
            )

    # -- projection probes -------------------------------------------------

    def test_child_failure_report_keeps_types_and_redacts_forged_frames(self) -> None:
        report = self._run_child_failure(SENTINEL_BODY)
        rendered = json.dumps(report, sort_keys=True)
        for sentinel in ("SENTINEL-", "Cookie:", "%PDF", "x" * 64):
            self.assertNotIn(sentinel, rendered)
        self.assertEqual(report["exception"], "RuntimeError")
        self.assertNotEqual(report["exit"], 0)
        self.assertGreater(report["stderr_lines"], 0)
        self.assertTrue(report["frames"], report)
        for name, line_number, function in report["frames"]:
            self.assertIn(name, _SAFE_FRAME_FILES)
            self.assertIn(function, _SAFE_FRAME_FUNCTIONS)
            self.assertIsInstance(line_number, int)

    def test_unparsable_child_stdout_never_echoes_raw_text(self) -> None:
        body = "print('SENTINEL-STDOUT-0a1b ' + 'y' * 4096)"
        with tempfile.TemporaryDirectory(prefix="mathagent-frontend-copy-") as directory:
            root = Path(os.path.realpath(directory))
            with self.assertRaises(AssertionError) as caught:
                self._run_child(body, root)
        message = str(caught.exception)
        self.assertNotIn("SENTINEL-STDOUT", message)
        self.assertNotIn("y" * 64, message)

    # -- positive fixtures -------------------------------------------------

    def test_source_tree_is_copied_without_env_or_excluded_directories(self) -> None:
        report = self._run_positive()
        files = report["files"]
        self.assertTrue(report["ok"])
        for expected in (
            "package.json",
            "next.config.ts",
            "app/page.tsx",
            "scripts/run.sh",
        ):
            self.assertIn(expected, files, report)
        for excluded in (
            ".env",
            ".env.local",
            "app/.env.production",
            ".next/build-id",
            "out/index.html",
            "test-results/x.txt",
            "playwright-report/y.html",
            ".DS_Store",
            "node_modules/.cache/ms-playwright/chromium/chrome",
        ):
            self.assertNotIn(excluded, report["files"], report)
            self.assertNotIn(excluded, report["directories"], report)
        self.assertEqual(report["links"], [], report)

    def test_dependency_links_are_materialized_as_regular_bytes(self) -> None:
        report = self._run_positive()
        files = report["files"]
        # Root ``.bin`` relative links keep the target bytes.
        self.assertEqual(files["node_modules/.bin/next"]["sha256"], files["node_modules/next/dist/bin/next"]["sha256"])
        self.assertEqual(files["node_modules/.bin/tool"]["sha256"], files["node_modules/tool-cli/index.js"]["sha256"])
        # Nested directory link and a ``..`` link inside the dependency root.
        self.assertIn("node_modules/pkg-a/node_modules/dep-link/file.txt", files)
        self.assertIn("node_modules/dir-link/readme.md", files)
        self.assertEqual(
            files["node_modules/nested-link"]["sha256"],
            files["node_modules/dep/file.txt"]["sha256"],
        )
        self.assertEqual(report["links"], [], report)

    def test_dependency_env_and_cache_entries_are_not_subject_to_source_exclusions(self) -> None:
        report = self._run_positive()
        files = report["files"]
        # The dependency tree does not inherit the source exclusion set: a
        # package ``.env`` and other ``.cache`` content must be copied.
        self.assertIn("node_modules/pkg-with-env/.env", files)
        self.assertIn("node_modules/pkg-with-env/.cache/other.txt", files)
        self.assertIn("node_modules/.cache/keep.txt", files)

    def test_copied_files_are_independent_nlink1_and_mode_restricted(self) -> None:
        report = self._run_positive()
        files = report["files"]
        self.assertEqual(report["shared_inodes"], [], report)
        for name, entry in files.items():
            with self.subTest(name=name):
                self.assertEqual(entry["nlink"], 1, report)
                self.assertEqual(entry["uid"], os.getuid(), report)
                self.assertIn(entry["mode"], (0o600, 0o700), report)
        self.assertEqual(report["links"], [], report)

    def test_source_tree_bytes_and_links_are_unchanged_and_fds_are_closed(self) -> None:
        report = self._run_positive()
        self.assertTrue(report["source_unchanged"], report)
        self.assertEqual(report["fd_before"], report["fd_after"], report)
        self.assertIn("node_modules/.bin/next", report["source_files"])

    def test_same_link_target_through_two_entries_yields_two_independent_copies(self) -> None:
        report = self._run_positive()
        files = report["files"]
        self.assertEqual(files["node_modules/dup-a"]["sha256"], files["node_modules/dup-b"]["sha256"])
        self.assertNotEqual(files["node_modules/dup-a"]["ino"], files["node_modules/dup-b"]["ino"])

    def test_executable_bit_of_dependency_binaries_is_preserved(self) -> None:
        report = self._run_positive()
        files = report["files"]
        self.assertEqual(files["node_modules/.bin/next"]["mode"], 0o700)
        self.assertEqual(files["scripts/run.sh"]["mode"], 0o700)
        self.assertEqual(files["package.json"]["mode"], 0o600)

    # -- rejection matrix --------------------------------------------------

    def _assert_rejected(self, case: str) -> dict:
        report = self._run_rejection(case)
        self.assertEqual(report["case"], case)
        self.assertTrue(report["raised"], report)
        # The public contract fixes the error text, not the Python class.
        self.assertTrue(report["control_prefix"], report)
        self.assertTrue(report["fixed_text"], report)
        self.assertTrue(report["source_unchanged"], report)
        self.assertEqual(report["fd_before"], report["fd_after"], report)
        for name, entry in report["destination"].items():
            self.assertNotEqual(entry["type"], "link", report)
        return report

    def test_absolute_dependency_link_is_rejected(self) -> None:
        self._assert_rejected("absolute_link")

    def test_outside_dependency_link_is_rejected(self) -> None:
        self._assert_rejected("outside_link")

    def test_dangling_dependency_link_is_rejected(self) -> None:
        self._assert_rejected("dangling_link")

    def test_dependency_link_cycle_is_rejected(self) -> None:
        self._assert_rejected("cycle_link")

    def test_fifo_in_dependency_tree_is_rejected_without_hanging(self) -> None:
        self._assert_rejected("fifo")

    def test_symlink_in_source_tree_is_rejected(self) -> None:
        self._assert_rejected("source_symlink")

    def test_non_empty_destination_is_rejected(self) -> None:
        self._assert_rejected("destination_nonempty")

    def test_destination_with_wrong_mode_is_rejected(self) -> None:
        self._assert_rejected("destination_mode")

    def test_missing_destination_is_rejected(self) -> None:
        self._assert_rejected("destination_missing")

    def test_missing_source_is_rejected(self) -> None:
        self._assert_rejected("source_missing")

    def test_depth_budget_is_enforced(self) -> None:
        self._assert_rejected("depth_budget")

    # -- budget and TOCTOU seams (local fixtures, not production budgets) -----

    def _run_seam(self, case: str) -> dict:
        with tempfile.TemporaryDirectory(prefix="mathagent-frontend-copy-") as directory:
            root = Path(os.path.realpath(directory))
            return self._run_child(SEAM_BODY, root, env={"FRONTEND_COPY_CASE": case})

    def _assert_seam_rejected(self, case: str) -> dict:
        report = self._run_seam(case)
        self.assertEqual(report["case"], case)
        self.assertTrue(report["raised"], report)
        self.assertEqual(report["exception"], "RuntimeError", report)
        self.assertTrue(report["fixed_text"], report)
        self.assertEqual(report["fd_before"], report["fd_after"], report)
        for name, entry in report["destination"].items():
            self.assertNotEqual(entry["type"], "link", report)
        return report

    def test_entry_budget_is_enforced(self) -> None:
        # Local budget-mechanism test: the fixture lowers MAX_ENTRIES, so this
        # exercises the counter, not the 64,000-entry production budget.
        report = self._assert_seam_rejected("entry_budget")
        self.assertTrue(report["source_unchanged"], report)

    def test_single_file_byte_budget_is_enforced(self) -> None:
        report = self._assert_seam_rejected("file_budget")
        self.assertNotIn("node_modules/dep/big.bin", report["destination"])

    def test_total_byte_budget_is_enforced(self) -> None:
        report = self._assert_seam_rejected("total_budget")
        self.assertTrue(report["source_unchanged"], report)

    def test_link_resolution_step_budget_is_enforced(self) -> None:
        report = self._assert_seam_rejected("link_steps")
        self.assertNotIn("node_modules/chain-c", report["destination"])

    def test_source_file_replaced_between_open_and_read_is_rejected(self) -> None:
        report = self._assert_seam_rejected("source_replaced")
        source_file = report["source"]["node_modules/dep/file.txt"]
        self.assertEqual(
            source_file["sha256"], hashlib.sha256(b"REPLACED\n").hexdigest(), report
        )
        # Replacing the name drops the held inode's link count and changes its
        # ctime, so the copy refuses before writing any byte.  It must never
        # copy the replacement bytes.
        copied = report["destination"].get("node_modules/dep/file.txt")
        if copied is not None:
            self.assertEqual(copied["size"], 0, report)
            self.assertNotEqual(
                copied["sha256"], hashlib.sha256(b"REPLACED\n").hexdigest(), report
            )

    def test_destination_directory_replaced_during_copy_is_rejected(self) -> None:
        report = self._assert_seam_rejected("destination_replaced")
        self.assertTrue(report["destination_old"], report)
        self.assertEqual(report["destination"], {}, report)

    def test_short_read_and_growth_are_rejected(self) -> None:
        for case in ("short_read", "grow"):
            with self.subTest(case=case):
                report = self._assert_seam_rejected(case)
                self.assertFalse(report["source_unchanged"], report)

    # -- review-reproduction cases (real FS, real public entry) --------------
    #
    # These cases reproduce the gaps named by the limited review.  They are
    # expected to fail against the frozen product and must not be weakened to
    # accommodate the current implementation.  Each child reports only safe
    # booleans/counts; no path, stderr, header or body text is echoed.

    def _run_review(self, case: str) -> dict:
        with tempfile.TemporaryDirectory(prefix="mathagent-frontend-copy-") as directory:
            root = Path(os.path.realpath(directory))
            return self._run_child(REVIEW_BODY, root, env={"FRONTEND_COPY_CASE": case})

    def test_review_c1_rename_after_real_mkdir_is_denied_before_native(self) -> None:
        report = self._run_review("c1_rename_after_mkdir")
        # The real mkdir completed and consumed its ticket; the immediately
        # following real rename attempt must be denied by the native audit
        # event, not by a post-hoc inode comparison.
        self.assertTrue(report["real_mkdir_completed"], report)
        self.assertTrue(report["rename_attempted"], report)
        self.assertTrue(report["rename_denied"], report)
        self.assertTrue(report["rename_denied_fixed"], report)
        self.assertFalse(report["swap_applied"], report)
        # Both directories survive as distinct identities and stay empty: the
        # created one was never swapped away, the pre-existing one was never
        # used as the copy target.
        self.assertTrue(report["created_identity_preserved"], report)
        self.assertTrue(report["existing_identity_preserved"], report)
        self.assertFalse(report["preserved_present"], report)
        self.assertFalse(report["target_copy_bytes"], report)
        self.assertEqual(report["target_file_count"], 0, report)
        self.assertEqual(report["existing_file_count"], 0, report)
        self.assertTrue(report["raised"], report)
        self.assertTrue(report["fixed_text"], report)
        self.assertTrue(report["source_unchanged"], report)
        # The permanent hook stays installed but must be inactive after the
        # failed call: ordinary mutations work again.
        self.assertTrue(report["mutation_after"], report)
        self.assertEqual(report["fd_before"], report["fd_after_precleanup"], report)
        self.assertEqual(report["fd_before"], report["fd_after_cleanup"], report)

    def test_review_c2_alias_cannot_bypass_browser_cache_exclusion(self) -> None:
        report = self._run_review("c2_alias_browser_cache")
        # ``node_modules/.cache`` is a legal relative link to ``cache-store``.
        # The excluded target is the fixed root ``node_modules/.cache/
        # ms-playwright`` and its descendants, not the source alias spelling.
        self.assertFalse(report["target_browser_cache_present"], report)
        self.assertEqual(report["target_browser_cache_file_count"], 0, report)
        self.assertFalse(report["target_browser_cache_has_binary"], report)
        if report["raised"]:
            self.assertTrue(report["fixed_text"], report)
        else:
            # The sibling of the excluded subtree is legitimate and must still
            # be materialized through the alias.
            self.assertTrue(report["alias_keep_present"], report)
            # The direct spelling node_modules/cache-store/ms-playwright is a
            # different target path and must keep its real bytes; the precise
            # exclusion applies only to the fixed root namespace.
            self.assertTrue(report["cache_store_playwright_present"], report)
            self.assertIsNotNone(report["cache_store_binary_sha"], report)
            self.assertEqual(
                report["cache_store_binary_sha"], report["source_binary_sha"], report
            )
        self.assertTrue(report["source_unchanged"], report)
        self.assertEqual(report["destination_link_count"], 0, report)
        self.assertEqual(report["fd_before"], report["fd_after_cleanup"], report)

    def test_review_c3_first_fstat_failure_after_real_open_rejects_and_balances_fds(
        self,
    ) -> None:
        report = self._run_review("c3_first_fstat_failure")
        # The injected OSError fires only on the first fstat of the fd returned
        # by a real os.open; the descriptor is owned by the copy at that point.
        self.assertTrue(report["armed"], report)
        self.assertTrue(report["raised"], report)
        self.assertTrue(report["fixed_text"], report)
        # Measure the leak before any fixture-side cleanup: a fixed entry must
        # register/close the fd even when its first fstat fails.  The candidate
        # and its private witness are both owned at that point.
        self.assertEqual(report["fd_balance_precleanup"], 0, report)
        self.assertEqual(report["fd_before"], report["fd_after_precleanup"], report)
        if report["leaked_fd_open_after_copy"]:
            self.assertTrue(report["leaked_fd_matches_source_file"], report)
            self.assertTrue(report["cleanup_closed_leaked"], report)
        self.assertEqual(report["fd_before"], report["fd_after_cleanup"], report)
        self.assertTrue(report["source_unchanged"], report)

    def test_review_c4_reused_foreign_ofd_is_denied_before_native_scan(self) -> None:
        report = self._run_review("c4_reused_ofd")
        # The seam closes the copy's held directory fd and re-creates the exact
        # same number with dup2 over a fresh open of the same directory: same
        # dev/ino, same mtime, but a foreign open file description.  The swap
        # happens inside the real os.scandir call, so outer checks cannot see it.
        self.assertTrue(report["swap_fired"], report)
        self.assertTrue(report["scan_entered"], report)
        self.assertTrue(report["same_inode"], report)
        self.assertTrue(report["same_mtime"], report)
        # The audit event, before the native scan, must deny the foreign OFD.
        self.assertTrue(report["scan_denied_at_native"], report)
        self.assertTrue(report["scan_denied_fixed"], report)
        self.assertTrue(report["raised"], report)
        self.assertTrue(report["fixed_text"], report)
        # A fixed implementation must not close or repair the reused foreign
        # descriptor: it stays open with exactly the flags/offset it had.
        self.assertTrue(report["foreign_fd_open_after_copy"], report)
        self.assertTrue(report["foreign_fd_matches_directory"], report)
        self.assertTrue(report["foreign_flags_equal"], report)
        self.assertTrue(report["foreign_offset_equal"], report)
        self.assertFalse(report["app_copied"], report)
        self.assertTrue(report["source_unchanged"], report)
        # Exactly one leftover descriptor: the foreign one.  No owned witness
        # may leak; the fixture closes the foreign fd afterwards.
        self.assertEqual(report["fd_after_precleanup"], report["fd_before"] + 1, report)
        self.assertTrue(report["cleanup_closed_foreign"], report)
        self.assertEqual(report["fd_after_cleanup"], report["fd_before"], report)

    def test_review_c5_source_root_change_after_anchor_open_is_rejected(self) -> None:
        report = self._run_review("c5_source_root_change")
        # The source root is mutated after its anchor fd was opened and before
        # the target anchor is established: same inode, new mtime/ctime.  It
        # must not be absorbed as the initial canonical baseline.
        self.assertTrue(report["mutation_applied"], report)
        self.assertTrue(report["source_root_mtime_changed"], report)
        self.assertTrue(report["source_root_inode_unchanged"], report)
        self.assertTrue(report["change_preserved"], report)
        self.assertTrue(report["raised"], report)
        self.assertTrue(report["fixed_text"], report)
        self.assertFalse(report["late_entry_copied"], report)
        self.assertEqual(report["late_entry_copied_size"], 0, report)
        self.assertEqual(report["fd_before"], report["fd_after_cleanup"], report)

    # -- limited pending cases for the ownership remediation ------------------
    #
    # These are prepared against the frozen remediation contract but have not
    # been run: the product is not frozen yet.  Each case uses only public
    # seams (os.*, fcntl, sys.audit, /dev/fd); none mocks a product-private
    # table or claims a verdict.

    def _run_cold(self) -> dict:
        with tempfile.TemporaryDirectory(prefix="mathagent-frontend-copy-") as directory:
            root = Path(os.path.realpath(directory))
            return self._run_child(COLD_BODY, root)

    def test_review_limited_cold_import_has_no_hook_or_fd_effect(self) -> None:
        report = self._run_cold()
        self.assertEqual(report["fd_before_import"], report["fd_after_import"], report)
        self.assertEqual(report["addaudithook_calls_during_import"], 0, report)
        self.assertTrue(report["mutation_after_import"], report)
        self.assertTrue(report["has_entry"], report)

    def test_review_limited_suppressed_nonce_registration_rejects_before_target_bytes(
        self,
    ) -> None:
        report = self._run_review("nonce_suppressed")
        self.assertTrue(report["raised"], report)
        self.assertTrue(report["fixed_text"], report)
        self.assertEqual(report["target_file_count"], 0, report)
        self.assertFalse(report["target_regular_bytes"], report)
        self.assertTrue(report["source_unchanged"], report)
        self.assertEqual(report["fd_before"], report["fd_after_precleanup"], report)
        self.assertEqual(report["fd_before"], report["fd_after_cleanup"], report)

    def test_review_limited_swallowed_denial_and_second_mkdir_are_poisoned(self) -> None:
        report = self._run_review("swallow_second_mkdir")
        self.assertTrue(report["real_mkdir_completed"], report)
        self.assertTrue(report["rename_denied"], report)
        self.assertTrue(report["rename_denied_fixed"], report)
        self.assertFalse(report["swap_applied"], report)
        self.assertTrue(report["second_denied"], report)
        self.assertTrue(report["second_denied_fixed"], report)
        self.assertFalse(report["second_created"], report)
        self.assertFalse(report["second_present"], report)
        self.assertFalse(report["preserved_present"], report)
        self.assertFalse(report["target_copy_bytes"], report)
        self.assertEqual(report["target_file_count"], 0, report)
        self.assertTrue(report["raised"], report)
        self.assertTrue(report["fixed_text"], report)
        self.assertTrue(report["mutation_after"], report)
        self.assertEqual(report["fd_before"], report["fd_after_precleanup"], report)
        self.assertEqual(report["fd_before"], report["fd_after_cleanup"], report)

    def test_review_limited_normal_file_and_directory_roundtrip(self) -> None:
        report = self._run_review("normal_file_dir")
        self.assertFalse(report["raised"], report)
        self.assertTrue(report["page_copied"], report)
        self.assertTrue(report["leaf_copied"], report)
        self.assertTrue(report["page_sha_equal"], report)
        self.assertTrue(report["leaf_sha_equal"], report)
        self.assertTrue(report["source_unchanged"], report)
        self.assertEqual(report["destination_link_count"], 0, report)
        self.assertEqual(report["fd_before"], report["fd_after_cleanup"], report)

    def test_review_limited_scan_after_ofd_is_rejected_by_post_check(self) -> None:
        report = self._run_review("scan_after_ofd")
        self.assertTrue(report["scan_entered"], report)
        self.assertTrue(report["native_scan_completed"], report)
        self.assertTrue(report["same_inode"], report)
        self.assertTrue(report["same_mtime"], report)
        self.assertTrue(report["raised"], report)
        self.assertTrue(report["fixed_text"], report)
        # The post-wrapper re-proof must reject before the first iteration and
        # leave the foreign descriptor open with exact flags/offset.
        self.assertFalse(report["app_copied"], report)
        self.assertTrue(report["foreign_fd_open_after_copy"], report)
        self.assertTrue(report["foreign_fd_matches_directory"], report)
        self.assertTrue(report["foreign_flags_equal"], report)
        self.assertTrue(report["foreign_offset_equal"], report)
        self.assertTrue(report["cleanup_closed_foreign"], report)
        self.assertEqual(report["fd_after_precleanup"], report["fd_before"] + 1, report)
        self.assertEqual(report["fd_after_cleanup"], report["fd_before"], report)

    def test_review_limited_witness_ebadf_leaves_candidate_unknown(self) -> None:
        report = self._run_review("witness_ebadf")
        if report["witness_ambiguous"]:
            self.skipTest("witness descriptor not uniquely identifiable")
        self.assertTrue(report["armed"], report)
        self.assertTrue(report["witness_closed"], report)
        self.assertEqual(report["witness_candidate_count"], 1, report)
        self.assertTrue(report["raised"], report)
        self.assertTrue(report["fixed_text"], report)
        # Custody of the candidate cannot be proven: it must be left open and
        # untouched (no SETFL/seek/close) rather than repaired or closed.
        self.assertTrue(report["candidate_open_after_copy"], report)
        self.assertTrue(report["candidate_matches_directory"], report)
        self.assertTrue(report["candidate_flags_equal"], report)
        self.assertTrue(report["candidate_offset_equal"], report)
        self.assertFalse(report["app_copied"], report)
        self.assertEqual(report["fd_after_precleanup"], report["fd_before"] + 1, report)
        self.assertTrue(report["cleanup_closed_candidate"], report)
        self.assertEqual(report["fd_after_cleanup"], report["fd_before"], report)

    def test_review_limited_capability_insufficient_fails_closed(self) -> None:
        report = self._run_review("capability_insufficient")
        if not report["setfl_attempted"]:
            self.skipTest("F_SETFL seam not observed (fcntl may be bound at import)")
        self.assertTrue(report["raised"], report)
        self.assertTrue(report["fixed_text"], report)
        # No inode-only fallback: nothing is written to the target.
        self.assertEqual(report["target_file_count"], 0, report)
        self.assertFalse(report["target_regular_bytes"], report)
        self.assertTrue(report["source_unchanged"], report)
        self.assertEqual(report["fd_before"], report["fd_after_precleanup"], report)
        self.assertEqual(report["fd_before"], report["fd_after_cleanup"], report)

    def test_review_limited_first_dup_failure_releases_provisional(self) -> None:
        report = self._run_review("first_dup_failure")
        self.assertTrue(report["dup_attempted"], report)
        self.assertTrue(report["raised"], report)
        self.assertTrue(report["fixed_text"], report)
        self.assertEqual(report["target_file_count"], 0, report)
        self.assertFalse(report["target_regular_bytes"], report)
        self.assertTrue(report["source_unchanged"], report)
        self.assertEqual(report["fd_balance_precleanup"], 0, report)
        self.assertEqual(report["fd_before"], report["fd_after_cleanup"], report)

    def test_review_limited_restore_failure_fails_closed(self) -> None:
        report = self._run_review("restore_failure")
        self.assertTrue(report["restore_attempted"], report)
        self.assertTrue(report["raised"], report)
        self.assertTrue(report["fixed_text"], report)
        self.assertTrue(report["source_unchanged"], report)
        self.assertEqual(report["fd_before"], report["fd_after_precleanup"], report)
        self.assertEqual(report["fd_before"], report["fd_after_cleanup"], report)

    def test_review_limited_base_exception_cleanup_releases_owned_fds(self) -> None:
        report = self._run_review("base_exception_cleanup")
        self.assertTrue(report["interrupt_delivered"], report)
        self.assertTrue(report["raised"], report)
        self.assertEqual(report["base_type"], "KeyboardInterrupt", report)
        self.assertFalse(report["fixed_text"], report)
        self.assertTrue(report["source_unchanged"], report)
        self.assertEqual(report["fd_before"], report["fd_after_precleanup"], report)
        self.assertEqual(report["fd_before"], report["fd_after_cleanup"], report)
        self.assertTrue(report["mutation_after"], report)


if __name__ == "__main__":
    unittest.main()
